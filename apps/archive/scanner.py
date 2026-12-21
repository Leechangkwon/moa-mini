"""Medallion Bronze -> Silver/Vault ingestion with NFC paths, ODCS DQ, and 3-tier PHI gate."""

from __future__ import annotations

import hashlib
import html
import io
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from apps.core.authz import Sensitivity
from apps.core.odcs import load_odcs_contract, run_dq_checks
from apps.core.paths import AppPaths, nfc_name, safe_join
from apps.core.phi_gate import sanitize_record_for_silver, scan_text_for_phi
from apps.db.store import DatabaseStore, utc_iso

_SCRIPT_STYLE_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")


def extract_text_from_bytes(filename: str, raw_bytes: bytes) -> str:
    """Extract readable UTF-8 text from supported document formats (.txt/.md/.csv/.json/.html/.xlsx)."""
    ext = Path(nfc_name(filename)).suffix.lower()
    if ext == ".xlsx":
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes), mode="r") as zf:
                infos = zf.infolist()
                if len(infos) > 200:
                    raise ValueError("xlsx_too_many_entries")
                total_uncompressed = 0
                for info in infos:
                    if (info.external_attr >> 16) & 0o170000 == 0o120000:
                        raise ValueError("xlsx_symlink_blocked")
                    if info.filename.lower().endswith("vbaproject.bin"):
                        raise ValueError("xlsx_macro_payload_blocked")
                    total_uncompressed += info.file_size
                    if total_uncompressed > 25 * 1024 * 1024:
                        raise ValueError("xlsx_uncompressed_limit_exceeded")
        except ValueError:
            raise
        except zipfile.BadZipFile:
            return ""
        try:
            import openpyxl  # type: ignore

            wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
            lines: list[str] = []
            for sheet in wb.worksheets:
                lines.append(f"[Sheet: {sheet.title}]")
                for row in sheet.iter_rows(values_only=True):
                    cells = [str(c) for c in row if c is not None and str(c).strip() != ""]
                    if cells:
                        lines.append(" | ".join(cells))
            return "\n".join(lines)
        except Exception:
            pass

    for encoding in ("utf-8", "cp949"):
        try:
            decoded = raw_bytes.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        decoded = raw_bytes.decode("utf-8", errors="replace")

    if ext in (".html", ".htm"):
        no_scripts = _SCRIPT_STYLE_RE.sub(" ", decoded)
        plain = _TAG_RE.sub(" ", no_scripts)
        return re.sub(r"\s+", " ", html.unescape(plain)).strip()

    if ext == ".json":
        try:
            parsed = json.loads(decoded)
            return json.dumps(parsed, ensure_ascii=False, indent=2)
        except Exception:
            return decoded

    return decoded


def ingest_raw_file(
    store: DatabaseStore,
    paths: AppPaths,
    *,
    item_id: str,
    source_type: str,
    domain: str,
    entity_id: str | None,
    sensitivity: Sensitivity,
    title: str,
    filename: str,
    raw_bytes: bytes,
    salt: bytes,
    is_locked: bool = False,
    is_ir_published: bool = False,
    granted_user_ids: tuple[str, ...] = (),
    period_ym: str | None = None,
) -> dict[str, Any]:
    """Archive immutable Bronze file, strip PHI into Markdown Vault, and index into FTS5."""
    if sensitivity == Sensitivity.L0_BRONZE_PHI:
        raise ValueError("bronze_phi_archive_forbidden")
    with store.connection() as conn:
        existing = conn.execute(
            "SELECT is_locked FROM archive_items WHERE id = :id",
            {"id": item_id},
        ).fetchone()
        if existing is not None and int(existing["is_locked"] or 0) == 1:
            raise ValueError(f"locked_archive_item_immutable:{item_id}")

    ym = period_ym or datetime.now(timezone.utc).strftime("%Y-%m")
    norm_filename = nfc_name(filename)
    lineage_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    entity_seg = nfc_name(entity_id) if entity_id else "global"
    domain_seg = nfc_name(domain)

    bronze_rel = f"{domain_seg}/{entity_seg}/{ym}/{lineage_sha256[:12]}_{norm_filename}"
    bronze_path = safe_join(paths.bronze_dir, bronze_rel)
    bronze_path.parent.mkdir(parents=True, exist_ok=True)
    bronze_path.write_bytes(raw_bytes)

    raw_text = extract_text_from_bytes(norm_filename, raw_bytes)
    clean_record, events = sanitize_record_for_silver(
        {"title": nfc_name(title), "body": nfc_name(raw_text)},
        salt,
    )
    clean_title = str(clean_record.get("title", "")).strip()
    clean_body = str(clean_record.get("body", "")).strip()
    clean_summary = re.sub(r"\s+", " ", clean_body)[:180]

    # Fail-closed 2nd PHI scan before writing Vault or SQLite/FTS5
    second_scan = scan_text_for_phi(f"{clean_title}\n{clean_summary}\n{clean_body}")
    if second_scan:
        raise ValueError(f"phi_leak_blocked:{second_scan[0]['kind']}")

    vault_rel = f"{domain_seg}/{entity_seg}/{nfc_name(item_id)}.md"
    vault_path = safe_join(paths.vault_dir, vault_rel)
    vault_path.parent.mkdir(parents=True, exist_ok=True)
    vault_doc = (
        f"---\n"
        f"item_id: {item_id}\n"
        f"source_type: {source_type}\n"
        f"domain: {domain}\n"
        f"entity_id: {entity_id or 'global'}\n"
        f"sensitivity: {sensitivity.value}\n"
        f"lineage_sha256: {lineage_sha256}\n"
        f"---\n\n"
        f"# {clean_title}\n\n"
        f"{clean_body}\n"
    )
    vault_path.write_text(vault_doc, encoding="utf-8", newline="\n")

    now_iso = utc_iso()
    upsert_sql = (
        "INSERT INTO archive_items ("
        "id, source_type, domain, entity_id, sensitivity, title, summary, body_clean, "
        "bronze_path, silver_path, lineage_sha256, is_locked, is_ir_published, created_at, updated_at"
        ") VALUES ("
        ":id, :source_type, :domain, :entity_id, :sensitivity, :title, :summary, :body_clean, "
        ":bronze_path, :silver_path, :lineage_sha256, :is_locked, :is_ir_published, :created_at, :updated_at"
        ") ON CONFLICT(id) DO UPDATE SET "
        "source_type = excluded.source_type, "
        "domain = excluded.domain, "
        "entity_id = excluded.entity_id, "
        "sensitivity = excluded.sensitivity, "
        "title = excluded.title, "
        "summary = excluded.summary, "
        "body_clean = excluded.body_clean, "
        "bronze_path = excluded.bronze_path, "
        "silver_path = excluded.silver_path, "
        "lineage_sha256 = excluded.lineage_sha256, "
        "is_locked = excluded.is_locked, "
        "is_ir_published = excluded.is_ir_published, "
        "updated_at = excluded.updated_at "
        "WHERE archive_items.is_locked = 0"
    )
    del_fts_sql = "DELETE FROM archive_fts WHERE item_id = :id"
    ins_fts_sql = (
        "INSERT INTO archive_fts (item_id, title, summary, body_clean) "
        "VALUES (:id, :title, :summary, :body_clean)"
    )
    del_acl_sql = "DELETE FROM item_acl_grants WHERE item_id = :id"
    ins_acl_sql = (
        "INSERT INTO item_acl_grants (item_id, user_id, granted_by, created_at) "
        "VALUES (:item_id, :user_id, :granted_by, :created_at)"
    )

    with store.connection() as conn:
        conn.execute(
            upsert_sql,
            {
                "id": item_id,
                "source_type": source_type,
                "domain": domain,
                "entity_id": entity_id,
                "sensitivity": sensitivity.value,
                "title": clean_title,
                "summary": clean_summary,
                "body_clean": clean_body,
                "bronze_path": bronze_rel,
                "silver_path": vault_rel,
                "lineage_sha256": lineage_sha256,
                "is_locked": 1 if is_locked else 0,
                "is_ir_published": 1 if is_ir_published else 0,
                "created_at": now_iso,
                "updated_at": now_iso,
            },
        )
        conn.execute(del_fts_sql, {"id": item_id})
        conn.execute(
            ins_fts_sql,
            {
                "id": item_id,
                "title": clean_title,
                "summary": clean_summary,
                "body_clean": clean_body,
            },
        )
        conn.execute(del_acl_sql, {"id": item_id})
        for uid in granted_user_ids:
            conn.execute(
                ins_acl_sql,
                {
                    "item_id": item_id,
                    "user_id": uid,
                    "granted_by": "system_ingest",
                    "created_at": now_iso,
                },
            )

    return {
        "item_id": item_id,
        "lineage_sha256": lineage_sha256,
        "bronze_path": bronze_rel,
        "silver_path": vault_rel,
        "redaction_events": events,
    }


def ingest_dental_rows(
    store: DatabaseStore,
    rows: list[dict[str, Any]],
    *,
    salt: bytes,
    contract_path: Path,
) -> dict[str, Any]:
    """Strip/pseudonymize PHI, enforce ODCS dental_billing contract, and upsert Silver billing rows."""
    clean_rows: list[dict[str, Any]] = []
    all_events: list[str] = []
    for raw in rows:
        sanitized, events = sanitize_record_for_silver(raw, salt)
        clean_rows.append(sanitized)
        all_events.extend(events)

    contract = load_odcs_contract(contract_path)
    dq = run_dq_checks(clean_rows, contract)
    if dq["failed"] > 0:
        raise ValueError(f"odcs_dq_failed:{dq['failures'][:3]}")

    serialized = json.dumps(clean_rows, ensure_ascii=False, default=str)
    phi_hits = scan_text_for_phi(serialized)
    if phi_hits:
        raise ValueError(f"phi_leak_blocked:{phi_hits[0]['kind']}")

    upsert_sql = (
        "INSERT INTO silver_dental_billing ("
        "entity_id, country_code, currency_code, fx_rate_date, amount_local, amount_reporting_usd, "
        "_lineage_sha256, paid_date, receipt_no, patient_token, provider_code, "
        "covered_amount, non_covered_amount, total_amount, refund_amount"
        ") VALUES ("
        ":entity_id, :country_code, :currency_code, :fx_rate_date, :amount_local, :amount_reporting_usd, "
        ":_lineage_sha256, :paid_date, :receipt_no, :patient_token, :provider_code, "
        ":covered_amount, :non_covered_amount, :total_amount, :refund_amount"
        ") ON CONFLICT(entity_id, paid_date, receipt_no) DO UPDATE SET "
        "country_code = excluded.country_code, "
        "currency_code = excluded.currency_code, "
        "fx_rate_date = excluded.fx_rate_date, "
        "amount_local = excluded.amount_local, "
        "amount_reporting_usd = excluded.amount_reporting_usd, "
        "_lineage_sha256 = excluded._lineage_sha256, "
        "patient_token = excluded.patient_token, "
        "provider_code = excluded.provider_code, "
        "covered_amount = excluded.covered_amount, "
        "non_covered_amount = excluded.non_covered_amount, "
        "total_amount = excluded.total_amount, "
        "refund_amount = excluded.refund_amount"
    )
    with store.connection() as conn:
        for row in clean_rows:
            conn.execute(
                upsert_sql,
                {
                    "entity_id": row["entity_id"],
                    "country_code": row["country_code"],
                    "currency_code": row["currency_code"],
                    "fx_rate_date": row["fx_rate_date"],
                    "amount_local": float(row["amount_local"]),
                    "amount_reporting_usd": float(row["amount_reporting_usd"]),
                    "_lineage_sha256": row["_lineage_sha256"],
                    "paid_date": row["paid_date"],
                    "receipt_no": row["receipt_no"],
                    "patient_token": row["patient_token"],
                    "provider_code": row["provider_code"],
                    "covered_amount": float(row["covered_amount"]),
                    "non_covered_amount": float(row["non_covered_amount"]),
                    "total_amount": float(row["total_amount"]),
                    "refund_amount": float(row["refund_amount"]),
                },
            )

    return {
        "rows_ingested": len(clean_rows),
        "dq_passed": dq["passed"],
        "redaction_event_count": len(all_events),
    }


def ingest_mso_rows(
    store: DatabaseStore,
    rows: list[dict[str, Any]],
    *,
    contract_path: Path,
) -> dict[str, Any]:
    """Validate against ODCS mso_monthly contract and upsert Silver MSO rows."""
    contract = load_odcs_contract(contract_path)
    dq = run_dq_checks(rows, contract)
    if dq["failed"] > 0:
        raise ValueError(f"odcs_dq_failed:{dq['failures'][:3]}")

    serialized = json.dumps(rows, ensure_ascii=False, default=str)
    phi_hits = scan_text_for_phi(serialized)
    if phi_hits:
        raise ValueError(f"phi_leak_blocked:{phi_hits[0]['kind']}")

    upsert_sql = (
        "INSERT INTO silver_mso_monthly ("
        "entity_id, country_code, currency_code, fx_rate_date, amount_local, amount_reporting_usd, "
        "_lineage_sha256, report_month, revenue, direct_cost, opex, ebitda, cash_balance, ar_overdue_30d"
        ") VALUES ("
        ":entity_id, :country_code, :currency_code, :fx_rate_date, :amount_local, :amount_reporting_usd, "
        ":_lineage_sha256, :report_month, :revenue, :direct_cost, :opex, :ebitda, :cash_balance, :ar_overdue_30d"
        ") ON CONFLICT(entity_id, report_month) DO UPDATE SET "
        "country_code = excluded.country_code, "
        "currency_code = excluded.currency_code, "
        "fx_rate_date = excluded.fx_rate_date, "
        "amount_local = excluded.amount_local, "
        "amount_reporting_usd = excluded.amount_reporting_usd, "
        "_lineage_sha256 = excluded._lineage_sha256, "
        "revenue = excluded.revenue, "
        "direct_cost = excluded.direct_cost, "
        "opex = excluded.opex, "
        "ebitda = excluded.ebitda, "
        "cash_balance = excluded.cash_balance, "
        "ar_overdue_30d = excluded.ar_overdue_30d"
    )
    with store.connection() as conn:
        for row in rows:
            conn.execute(
                upsert_sql,
                {
                    "entity_id": row["entity_id"],
                    "country_code": row["country_code"],
                    "currency_code": row["currency_code"],
                    "fx_rate_date": row["fx_rate_date"],
                    "amount_local": float(row["amount_local"]),
                    "amount_reporting_usd": float(row["amount_reporting_usd"]),
                    "_lineage_sha256": row["_lineage_sha256"],
                    "report_month": row["report_month"],
                    "revenue": float(row["revenue"]),
                    "direct_cost": float(row["direct_cost"]),
                    "opex": float(row["opex"]),
                    "ebitda": float(row["ebitda"]),
                    "cash_balance": float(row["cash_balance"]),
                    "ar_overdue_30d": float(row["ar_overdue_30d"]),
                },
            )

    return {"rows_ingested": len(rows), "dq_passed": dq["passed"]}
