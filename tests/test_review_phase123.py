"""Phase 1-3 regression tests: eval gate, ODCS AST, evolve worker, PHI gate, ZIP, SSRF, LF, PG parity."""

from __future__ import annotations

import io
import math
import re
import zipfile
from pathlib import Path

import pytest
from apps.connectors.base import validate_official_url
from apps.connectors.collector import _extract_from_zip_bytes
from apps.core.eval_gate import evaluate_proposal
from apps.core.odcs import load_odcs_contract, run_dq_checks
from apps.core.paths import AppPaths
from apps.core.phi_gate import sanitize_record_for_silver, scan_text_for_phi
from apps.db.seed import DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
from apps.evolve.engine import submit_signal
from apps.evolve.worker import run_nightly_evolve_batch
from apps.ops.backup import create_verified_sqlite_backup
from harness.fixtures.synthetic_pack import SAMPLE_IBCS_HTML, build_synthetic_dental_silver_rows

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS_DIR = ROOT / "contracts"


def test_eval_gate_blocks_bypass_vectors_and_nan() -> None:
    contract = load_odcs_contract(CONTRACTS_DIR / "schemas" / "dental_billing.odcs.yaml")
    rows = build_synthetic_dental_silver_rows()
    golden = {"net_revenue": 1500000.0, "consent_rate": 64.5}

    for bad_sql in (
        "SELECT * FROM read_csv_auto('/etc/passwd')",
        "SELECT 1; DROP TABLE users;",
        "SELECT * FROM 'https://evil.example/data.parquet'",
        "SELECT getenv('PHI_SALT_HEX')",
    ):
        sc = evaluate_proposal(
            candidate_rows=rows,
            candidate_metrics={"net_revenue": 1500000.0, "consent_rate": 64.5},
            golden_metrics=golden,
            modified_kpi_keys=set(),
            contract=contract,
            html_output=SAMPLE_IBCS_HTML,
            sql_text=bad_sql,
        )
        assert not sc.gates[0].passed, f"expected G1 fail for: {bad_sql}"

    nan_sc = evaluate_proposal(
        candidate_rows=rows,
        candidate_metrics={"net_revenue": 1500000.0, "consent_rate": math.nan},
        golden_metrics=golden,
        modified_kpi_keys=set(),
        contract=contract,
        html_output=SAMPLE_IBCS_HTML,
        sql_text="SELECT 1",
    )
    assert not nan_sc.gates[3].passed

    iframe_sc = evaluate_proposal(
        candidate_rows=rows,
        candidate_metrics={"net_revenue": 1500000.0, "consent_rate": 64.5},
        golden_metrics=golden,
        modified_kpi_keys=set(),
        contract=contract,
        html_output=SAMPLE_IBCS_HTML + '<iframe srcdoc="x"></iframe>',
        sql_text="SELECT 1",
    )
    assert not iframe_sc.gates[2].passed

    comment_only_html = '<!-- data-ibcs-period="x" data-ibcs-unit="KRW" data-ibcs-variance="0%" --><p>ok</p>'
    ibcs_sc = evaluate_proposal(
        candidate_rows=rows,
        candidate_metrics={"net_revenue": 1500000.0, "consent_rate": 64.5},
        golden_metrics=golden,
        modified_kpi_keys=set(),
        contract=contract,
        html_output=comment_only_html,
        sql_text="SELECT 1",
    )
    assert not ibcs_sc.gates[4].passed


def test_odcs_rejects_nan_and_checks_exact_ast_formula() -> None:
    contract = load_odcs_contract(CONTRACTS_DIR / "schemas" / "dental_billing.odcs.yaml")
    rows = build_synthetic_dental_silver_rows()
    bad_nan_row = dict(rows[0])
    bad_nan_row["total_amount"] = float("nan")
    dq_nan = run_dq_checks([bad_nan_row], contract)
    assert dq_nan["failed"] > 0

    custom = {
        "schema": {"columns": []},
        "dq_rules": {
            "non_negative_columns": [],
            "formulas": [{"name": "exact", "expr": "a == b * 2", "tolerance": 0.01}],
        },
    }
    assert run_dq_checks([{"a": 10, "b": 5}], custom)["failed"] == 0
    assert run_dq_checks([{"a": 10, "b": 10}], custom)["failed"] == 1


def test_phi_gate_hangul_adjacent_mrn_and_nested_dict() -> None:
    assert scan_text_for_phi("전화010-1234-5678로 연락")
    assert scan_text_for_phi("차트 MRN-987654 확인")
    clean, events = sanitize_record_for_silver(
        {"meta": {"phone": "010-9999-8888", "note": "문의02-1234-5678바람"}},
        DEFAULT_DEMO_SALT,
    )
    assert "010-9999-8888" not in str(clean)
    assert "02-1234-5678" not in str(clean)
    assert events


def test_collector_zip_blocks_macro_and_symlink() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("doc/vbaProject.bin", b"macro")
    with pytest.raises(ValueError, match="zip_macro_payload_blocked"):
        _extract_from_zip_bytes(buf.getvalue(), max_files=10, max_uncompressed_bytes=1024 * 1024)

    sym_buf = io.BytesIO()
    with zipfile.ZipFile(sym_buf, "w") as zf:
        zi = zipfile.ZipInfo("link.md")
        zi.external_attr = 0o120777 << 16
        zf.writestr(zi, "/etc/passwd")
    with pytest.raises(ValueError, match="zip_symlink_blocked"):
        _extract_from_zip_bytes(sym_buf.getvalue(), max_files=10, max_uncompressed_bytes=1024 * 1024)


def test_validate_official_url_blocks_userinfo_port_and_private_ip() -> None:
    with pytest.raises(ValueError, match="url_userinfo_forbidden"):
        validate_official_url("https://user:pass@api.notion.com/v1/pages")
    with pytest.raises(ValueError, match="disallowed_connector_port"):
        validate_official_url("https://api.notion.com:8443/v1/pages")
    with pytest.raises(ValueError, match="private_ip_forbidden"):
        validate_official_url("https://127.0.0.1/v1/pages")


def test_backup_uses_per_snapshot_manifest_and_lf(tmp_path: Path) -> None:
    paths = AppPaths.from_env({"MOA_DATA_ROOT": str(tmp_path / "data")})
    store = DatabaseStore(paths.storage_dir / "moa_mini.db")
    seed_demo_workspace(store, paths, CONTRACTS_DIR, phi_salt=DEFAULT_DEMO_SALT)
    res = create_verified_sqlite_backup(store, paths.backups_dir)
    assert res["verified"] is True
    mp = Path(res["manifest_path"])
    assert b"\r\n" not in mp.read_bytes()
    per_mp = paths.backups_dir / f"{Path(res['backup_path']).stem}.manifest.json"
    assert per_mp.is_file()


def test_worker_writes_real_gate_detail_into_blocked_report(tmp_path: Path) -> None:
    paths = AppPaths.from_env({"MOA_DATA_ROOT": str(tmp_path / "data")})
    store = DatabaseStore(paths.storage_dir / "moa_mini.db")
    seed_demo_workspace(store, paths, CONTRACTS_DIR, phi_salt=DEFAULT_DEMO_SALT)
    ceo = store.get_user_principal("ceo")
    assert ceo is not None
    sig = submit_signal(store, ceo, source="report_feedback", tag="kpi_formula", report_id=None, domain="dental", note="bad")
    rows = build_synthetic_dental_silver_rows()
    bad_cand = {
        "title": "Bad SQL candidate",
        "sql_text": "SELECT * FROM read_csv_auto('/etc/passwd')",
        "modified_kpi_keys": set(),
        "candidate_rows": rows,
        "candidate_metrics": {"net_revenue": 1720000.0},
        "golden_metrics": {"net_revenue": 1720000.0},
        "contract_path": CONTRACTS_DIR / "schemas" / "dental_billing.odcs.yaml",
        "html_output": SAMPLE_IBCS_HTML,
    }
    out = run_nightly_evolve_batch(
        store, paths, CONTRACTS_DIR, candidate_overrides={sig["id"]: [bad_cand, bad_cand, bad_cand]}
    )
    assert len(out["blocked_files"]) == 1
    blk_path = Path(out["blocked_files"][0])
    txt = blk_path.read_text(encoding="utf-8")
    assert "forbidden_sql_keyword" in txt
    assert b"\r\n" not in blk_path.read_bytes()


def test_postgres_schema_parity_with_sqlite_tables() -> None:
    sqlite_src = (ROOT / "apps" / "db" / "schema.py").read_text(encoding="utf-8")
    pg_src = (ROOT / "deploy" / "macmini" / "postgres_schema.sql").read_text(encoding="utf-8")
    sqlite_tables = set(re.findall(r"CREATE TABLE IF NOT EXISTS\s+(\w+)", sqlite_src))
    pg_tables = set(re.findall(r"CREATE TABLE IF NOT EXISTS\s+(\w+)", pg_src))
    assert sqlite_tables == pg_tables, f"missing in pg: {sqlite_tables - pg_tables}, extra in pg: {pg_tables - sqlite_tables}"
    assert "NUMERIC(18, 2)" in pg_src
    assert "DOUBLE PRECISION" not in pg_src


def test_ibcs_deck_slide_counts_lang_and_table_wrap(tmp_path: Path) -> None:
    from apps.reports.builder import (
        build_daily_flash_snapshot,
        build_ir_pack_snapshot,
        build_monthly_board_snapshot,
    )
    from apps.web.server import MoaWebApp

    paths = AppPaths.from_env({"MOA_DATA_ROOT": str(tmp_path / "data")})
    store = DatabaseStore(paths.storage_dir / "moa_mini.db")
    seed_demo_workspace(store, paths, CONTRACTS_DIR, phi_salt=DEFAULT_DEMO_SALT)

    daily = build_daily_flash_snapshot(store, period="2026-04", entity_id="KR_TU_GANGNAM")
    assert daily["html_snapshot"].count('class="slide-frame"') == 2
    assert 'class="table-wrap"' in daily["html_snapshot"]
    assert "+8.4%" not in daily["html_snapshot"]

    monthly = build_monthly_board_snapshot(store, period="2026-04")
    assert monthly["html_snapshot"].count('class="slide-frame"') == 4
    assert "+12.1%" not in monthly["html_snapshot"]

    ir_ko = build_ir_pack_snapshot(store, period="2026-04", lang="ko", currency="KRW")
    assert "Growth Trajectory" not in ir_ko["html_snapshot"]
    assert "Global Clinics" not in ir_ko["html_snapshot"]
    assert "+14.8%" not in ir_ko["html_snapshot"]

    app = MoaWebApp(store=store, paths=paths, contracts_dir=CONTRACTS_DIR, web_dir=ROOT / "web", phi_salt=DEFAULT_DEMO_SALT)
    ok, _, toks = store.authenticate_user("ceo", "MoaMiniDemo!2026")
    assert ok and toks is not None
    hdr = {"Cookie": f"moa_session={toks['session_token']}"}

    ir_en_resp = app.handle_request("GET", "/ir?lang=en&curr=USD", headers=hdr)
    assert ir_en_resp.status == 200
    ir_en_html = ir_en_resp.body.decode("utf-8")
    assert '<html lang="en"' in ir_en_html
    assert "Actual Revenue (AC)" in ir_en_html
    assert "직접원가" not in ir_en_html
    assert "₩4.50억" not in ir_en_html

    srch_resp = app.handle_request("GET", "/api/archive/search?q=", headers=hdr)
    assert srch_resp.status == 200
    assert "bronze_path" not in srch_resp.body.decode("utf-8")


def test_xlsx_macro_block_and_evolve_daily_cap(tmp_path: Path) -> None:
    from apps.archive.scanner import extract_text_from_bytes
    from apps.core.eval_gate import CircuitBreaker
    from apps.evolve.engine import create_and_evaluate_proposal

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xl/vbaProject.bin", b"macro")
    with pytest.raises(ValueError, match="xlsx_macro_payload_blocked"):
        extract_text_from_bytes("evil.xlsx", buf.getvalue())

    paths = AppPaths.from_env({"MOA_DATA_ROOT": str(tmp_path / "data")})
    store = DatabaseStore(paths.storage_dir / "moa_mini.db")
    seed_demo_workspace(store, paths, CONTRACTS_DIR, phi_salt=DEFAULT_DEMO_SALT)
    ceo = store.get_user_principal("ceo")
    assert ceo is not None
    sig = submit_signal(store, ceo, source="report_feedback", tag="narrative", report_id=None, domain="dental", note="cap test")
    rows = build_synthetic_dental_silver_rows()
    with pytest.raises(ValueError, match="daily_proposal_cap_reached"):
        create_and_evaluate_proposal(
            store,
            signal_id=sig["id"],
            domain="dental",
            title="Cap blocked",
            sql_text="SELECT 1",
            modified_kpi_keys=set(),
            candidate_rows=rows,
            candidate_metrics={"net_revenue": 1720000.0},
            golden_metrics={"net_revenue": 1720000.0},
            contract_path=CONTRACTS_DIR / "schemas" / "dental_billing.odcs.yaml",
            html_output=SAMPLE_IBCS_HTML,
            breaker=CircuitBreaker(max_strikes=3),
            max_proposals_per_day=0,
        )


def test_launchd_env_wrapper_exists_and_lf() -> None:
    wrapper = ROOT / "deploy" / "macmini" / "run-with-env.sh"
    assert wrapper.is_file()
    raw = wrapper.read_bytes()
    assert b"\r\n" not in raw
    server_plist = (ROOT / "deploy" / "macmini" / "com.zeronate.moamini.server.plist").read_text(encoding="utf-8")
    nightly_plist = (ROOT / "deploy" / "macmini" / "com.zeronate.moamini.nightly.plist").read_text(encoding="utf-8")
    assert "run-with-env.sh" in server_plist
    assert "run-with-env.sh" in nightly_plist

