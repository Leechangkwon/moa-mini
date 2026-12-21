"""Read-only Figma connector + Loop D (Figma frame claims vs Gold KPI mismatch detector)."""

from __future__ import annotations

import uuid
from typing import Any

from apps.archive.scanner import ingest_raw_file
from apps.connectors.base import get_cursor, save_cursor
from apps.core.authz import Sensitivity
from apps.core.paths import AppPaths
from apps.db.store import DatabaseStore, utc_iso
from apps.reports.builder import compute_dental_kpis, compute_mso_kpis

FIGMA_API_BASE = "https://api.figma.com/v1"


def build_synthetic_figma_files() -> list[dict[str, Any]]:
    """Return synthetic Figma design frames including a deliberate KPI claim drift for Loop D."""
    return [
        {
            "id": "fg_ir_deck_slide04",
            "title": "피그마 IR 티저 슬라이드 04 — MSO 재무 하이라이트",
            "text_layers": [
                "ZERONATE TU & MARTH v1.9 Design System",
                "MSO Net Revenue 표기값: ₩1,950,000,000 (디자이너 수기 초안)",
                "EBITDA Margin & Unit Economics",
            ],
            "domain": "ir",
            "entity_id": None,
            "sensitivity": Sensitivity.L3_INTERNAL.value,
            "last_modified": "2026-04-21T14:00:00Z",
            "numeric_claims": {
                "mso_revenue_krw": 1_950_000_000.0,
            },
        },
        {
            "id": "fg_dental_flash_ui",
            "title": "피그마 병원 일일 플래시 UI 컴포넌트 시트",
            "text_layers": [
                "A4 Landscape 7mm margin, tabular-nums 11px~32px",
                "Zero inline styles, strict CSP ready",
            ],
            "domain": "design",
            "entity_id": None,
            "sensitivity": Sensitivity.L3_INTERNAL.value,
            "last_modified": "2026-04-21T14:05:00Z",
            "numeric_claims": {},
        },
    ]


def _gold_metric_lookup(store: DatabaseStore) -> dict[str, float]:
    mso = compute_mso_kpis(store)
    dental = compute_dental_kpis(store)
    return {
        "mso_revenue_krw": float(mso["revenue_krw"]),
        "mso_ebitda_krw": float(mso["ebitda_krw"]),
        "dental_net_revenue_krw": float(dental["net_revenue_krw"]),
        "dental_non_covered_ratio": float(dental["non_covered_ratio"]),
    }


def sync_figma_designs(
    store: DatabaseStore,
    paths: AppPaths,
    design_files: list[dict[str, Any]],
    *,
    salt: bytes,
    mismatch_threshold_pct: float = 0.5,
) -> dict[str, Any]:
    """Incrementally sync Figma text layers and emit Loop D mismatch signals vs Silver/Gold."""
    prev_cursor = get_cursor(store, "figma") or ""
    sorted_files = sorted(design_files, key=lambda d: str(d.get("last_modified", "")))

    gold_metrics = _gold_metric_lookup(store)
    synced_ids: list[str] = []
    mismatches: list[dict[str, Any]] = []
    max_cursor = prev_cursor

    for item in sorted_files:
        modified = str(item.get("last_modified", ""))
        if prev_cursor and modified and modified <= prev_cursor:
            continue
        file_id = str(item["id"])
        sens = Sensitivity(str(item.get("sensitivity", Sensitivity.L3_INTERNAL.value)))
        if sens == Sensitivity.L0_BRONZE_PHI:
            raise ValueError("bronze_phi_forbidden_in_figma_sync")
        title = str(item.get("title", file_id))
        layers = [str(x) for x in item.get("text_layers", [])]
        body_text = "\n".join(layers)

        ingest_raw_file(
            store,
            paths,
            item_id=f"figma_{file_id}",
            source_type="figma",
            domain=str(item.get("domain", "design")),
            entity_id=item.get("entity_id"),
            sensitivity=sens,
            title=title,
            filename=f"figma_{file_id}.md",
            raw_bytes=f"# {title}\n\n{body_text}\n".encode("utf-8"),
            salt=salt,
        )
        synced_ids.append(f"figma_{file_id}")

        claims = item.get("numeric_claims") or {}
        if isinstance(claims, dict):
            for metric_key, claimed_raw in claims.items():
                if metric_key not in gold_metrics:
                    continue
                gold_val = gold_metrics[metric_key]
                claimed_val = float(claimed_raw)
                if gold_val == 0.0:
                    diff_pct = 100.0 if claimed_val != 0.0 else 0.0
                else:
                    diff_pct = abs(claimed_val - gold_val) / abs(gold_val) * 100.0
                if diff_pct > mismatch_threshold_pct:
                    sig_id = f"sig_{uuid.uuid4().hex[:12]}"
                    note = (
                        f"Loop D Figma mismatch on {file_id} ({metric_key}): "
                        f"figma={claimed_val:,.2f} vs gold={gold_val:,.2f} (diff={diff_pct:.2f}%)"
                    )
                    sig_sql = (
                        "INSERT INTO evolve_signals "
                        "(id, source, tag, report_id, domain, author_user_id, note, status, created_at) "
                        "VALUES (:id, 'figma_mismatch', 'narrative', :report_id, 'ir', "
                        "'system_figma_sync', :note, 'open', :created_at)"
                    )
                    with store.connection() as conn:
                        conn.execute(
                            sig_sql,
                            {
                                "id": sig_id,
                                "report_id": f"figma_{file_id}",
                                "note": note[:500],
                                "created_at": utc_iso(),
                            },
                        )
                    mismatches.append(
                        {
                            "signal_id": sig_id,
                            "file_id": file_id,
                            "metric": metric_key,
                            "figma_value": claimed_val,
                            "gold_value": gold_val,
                            "diff_pct": round(diff_pct, 2),
                        }
                    )

        if modified > max_cursor:
            max_cursor = modified

    save_cursor(
        store,
        "figma",
        cursor_value=max_cursor or prev_cursor or None,
        items_synced=len(synced_ids),
        status="ok",
    )
    store.log_audit(
        "system_figma_sync",
        "connector_sync",
        "figma",
        max_cursor or "initial",
        "allow:figma_synced",
        {"items_synced": len(synced_ids), "loop_d_mismatches": len(mismatches)},
    )
    return {
        "connector": "figma",
        "items_synced": len(synced_ids),
        "synced_ids": synced_ids,
        "mismatches": mismatches,
        "cursor": max_cursor or prev_cursor,
    }
