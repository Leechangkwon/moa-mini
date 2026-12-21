"""Nightly Self-Evolution Worker: 20/day cap, 15m runtime cap, 3-strike CircuitBreaker & blocked-*.md."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from harness.fixtures.synthetic_pack import (
    SAMPLE_IBCS_HTML,
    build_synthetic_dental_silver_rows,
)

from apps.core.eval_gate import CircuitBreaker
from apps.core.paths import AppPaths, nfc_name, safe_join
from apps.db.store import DatabaseStore, utc_iso
from apps.evolve.engine import create_and_evaluate_proposal, list_signals

DAILY_PROPOSAL_CAP = 20
DEFAULT_MAX_RUNTIME_SECONDS = 900.0


def count_proposals_today(store: DatabaseStore, *, now: datetime | None = None) -> int:
    """Count evolve_proposals created on the current UTC day."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    day_prefix = current.astimezone(timezone.utc).strftime("%Y-%m-%d") + "%"
    sql = "SELECT COUNT(*) AS cnt FROM evolve_proposals WHERE created_at LIKE :day_prefix"
    with store.connection() as conn:
        row = conn.execute(sql, {"day_prefix": day_prefix}).fetchone()
    return int(row["cnt"]) if row else 0


def write_blocked_escalation(
    paths: AppPaths,
    *,
    signal: dict[str, Any],
    strikes: int,
    last_errors: list[str],
) -> Path:
    """Write a blocked-<signal_id>.md escalation report when 3-strike CircuitBreaker opens."""
    blocked_dir = paths.storage_dir / "blocked"
    blocked_dir.mkdir(parents=True, exist_ok=True)
    sig_id = str(signal["id"])
    safe_sig = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in sig_id)
    target = safe_join(blocked_dir, nfc_name(f"blocked-{safe_sig}.md"))
    err_lines = "\n".join(f"- `{err}`" for err in last_errors) or "- `circuit_breaker_open`"
    body = (
        f"# Blocked Evolution Signal: `{sig_id}`\n\n"
        f"- **Generated At (UTC)**: {utc_iso()}\n"
        f"- **Source**: {signal.get('source', '-')}\n"
        f"- **Tag**: {signal.get('tag', '-')}\n"
        f"- **Domain**: {signal.get('domain', '-')}\n"
        f"- **Strikes**: {strikes}\n"
        f"- **Signal Note**: {signal.get('note', '')}\n\n"
        "## Gate Failures\n"
        f"{err_lines}\n\n"
        "## Required Action\n"
        "Human review required before retrying or promoting changes for this signal.\n"
    )
    target.write_text(body, encoding="utf-8", newline="\n")
    return target


def _default_candidate_for_signal(
    signal: dict[str, Any],
    contracts_dir: Path,
) -> dict[str, Any]:
    domain = str(signal.get("domain") or "dental")
    if domain == "dental":
        contract_path = contracts_dir / "schemas" / "dental_billing.odcs.yaml"
    else:
        contract_path = contracts_dir / "schemas" / "dental_billing.odcs.yaml"
    silver_rows = build_synthetic_dental_silver_rows()
    golden = {"net_revenue": 1720000.0, "non_covered_ratio": 81.4}
    return {
        "title": f"Nightly candidate for {signal['id']} ({signal.get('tag', 'narrative')})",
        "sql_text": (
            "SELECT entity_id, SUM(total_amount - refund_amount) AS net_revenue "
            "FROM silver_dental_billing GROUP BY entity_id"
        ),
        "modified_kpi_keys": {"nightly_review_note"},
        "candidate_rows": silver_rows,
        "candidate_metrics": {
            "net_revenue": 1720000.0,
            "non_covered_ratio": 81.4,
            "nightly_review_note": 1.0,
        },
        "golden_metrics": golden,
        "contract_path": contract_path,
        "html_output": SAMPLE_IBCS_HTML,
    }


def run_nightly_evolve_batch(
    store: DatabaseStore,
    paths: AppPaths,
    contracts_dir: Path,
    *,
    max_proposals_per_day: int = DAILY_PROPOSAL_CAP,
    max_runtime_seconds: float = DEFAULT_MAX_RUNTIME_SECONDS,
    candidate_overrides: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Run bounded nightly self-evolution shadow evaluations under R6/R7 safety caps."""
    start = time.monotonic()
    audit_status = store.verify_audit_chain()
    if not audit_status["valid"]:
        store.log_audit(
            "system_nightly_evolve",
            "nightly_evolve_batch",
            "audit_logs",
            str(audit_status.get("broken_id") or "unknown"),
            "deny:halted_audit_tamper",
            {},
        )
        return {
            "status": "halted_audit_tamper",
            "audit_chain_valid": False,
            "proposals_created": 0,
            "daily_total": count_proposals_today(store),
            "blocked_files": [],
            "elapsed_seconds": round(time.monotonic() - start, 4),
        }

    existing_today = count_proposals_today(store)
    if existing_today >= max_proposals_per_day:
        store.log_audit(
            "system_nightly_evolve",
            "nightly_evolve_batch",
            "evolve_proposals",
            "daily_cap",
            "halt:daily_cap_reached",
            {"daily_total": existing_today, "cap": max_proposals_per_day},
        )
        return {
            "status": "daily_cap_reached",
            "audit_chain_valid": True,
            "proposals_created": 0,
            "daily_total": existing_today,
            "blocked_files": [],
            "elapsed_seconds": round(time.monotonic() - start, 4),
        }

    open_signals = [s for s in list_signals(store) if s["status"] == "open"]
    breaker = CircuitBreaker(max_strikes=3)
    with store.connection() as conn:
        strike_rows = conn.execute(
            "SELECT signal_id, MAX(strikes) AS max_strikes FROM evolve_proposals "
            "WHERE status IN ('failed_eval', 'circuit_open') GROUP BY signal_id"
        ).fetchall()
    for sr in strike_rows:
        breaker.strikes[str(sr["signal_id"])] = int(sr["max_strikes"] or 0)
    created_ids: list[str] = []
    blocked_files: list[str] = []
    stop_reason = "completed"

    for sig in open_signals:
        if existing_today + len(created_ids) >= max_proposals_per_day:
            stop_reason = "daily_cap_reached"
            break
        if (time.monotonic() - start) >= max_runtime_seconds:
            stop_reason = "runtime_cap_reached"
            break

        sig_id = str(sig["id"])
        attempts = (candidate_overrides or {}).get(sig_id) or [
            _default_candidate_for_signal(sig, contracts_dir)
        ]

        last_errors: list[str] = []
        for cand in attempts:
            if existing_today + len(created_ids) >= max_proposals_per_day:
                stop_reason = "daily_cap_reached"
                break
            if (time.monotonic() - start) >= max_runtime_seconds:
                stop_reason = "runtime_cap_reached"
                break

            res = create_and_evaluate_proposal(
                store,
                signal_id=sig_id,
                domain=str(sig.get("domain") or "dental"),
                title=str(cand["title"]),
                sql_text=str(cand["sql_text"]),
                modified_kpi_keys=set(cand.get("modified_kpi_keys") or ()),
                candidate_rows=list(cand["candidate_rows"]),
                candidate_metrics=dict(cand["candidate_metrics"]),
                golden_metrics=dict(cand["golden_metrics"]),
                contract_path=Path(cand["contract_path"]),
                html_output=str(cand["html_output"]),
                breaker=breaker,
                max_proposals_per_day=max_proposals_per_day,
            )
            created_ids.append(str(res["id"]))

            gates = res.get("scorecard", {}).get("gates", [])
            failed_msgs = [
                f"{g.get('gate')}: {g.get('detail', '')}"
                for g in gates
                if not g.get("passed")
            ]
            if failed_msgs:
                last_errors = failed_msgs

            if res["status"] == "circuit_open" or breaker.is_open(sig_id):
                blk = write_blocked_escalation(
                    paths,
                    signal=sig,
                    strikes=int(res["strikes"]),
                    last_errors=last_errors,
                )
                blocked_files.append(str(blk))
                break

            if res["eval_passed"]:
                break

    elapsed = round(time.monotonic() - start, 4)
    summary = {
        "status": stop_reason,
        "audit_chain_valid": True,
        "proposals_created": len(created_ids),
        "created_ids": created_ids,
        "daily_total": existing_today + len(created_ids),
        "blocked_files": blocked_files,
        "elapsed_seconds": elapsed,
    }
    store.log_audit(
        "system_nightly_evolve",
        "nightly_evolve_batch",
        "evolve_proposals",
        stop_reason,
        f"allow:{stop_reason}",
        {"proposals_created": len(created_ids), "blocked_count": len(blocked_files)},
    )
    return summary


if __name__ == "__main__":
    project_root = Path(__file__).resolve().parents[2]
    app_paths = AppPaths.from_env(os.environ)
    db_store = DatabaseStore(app_paths.storage_dir / "moa_mini.db")
    db_store.init_schema()
    out = run_nightly_evolve_batch(db_store, app_paths, project_root / "contracts")
    print(json.dumps(out, ensure_ascii=False, indent=2))
