"""Sprint 1 end-to-end tests: Medallion FTS5, 3D RBAC, Auth/CSRF, IBCS/IR, Evolve Loop, Strict CSP."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlencode

import pytest

from apps.archive.scanner import ingest_dental_rows, ingest_raw_file
from apps.archive.search import search_archive
from apps.core.authz import Sensitivity
from apps.core.eval_gate import CircuitBreaker
from apps.core.paths import AppPaths
from apps.core.phi_gate import scan_text_for_phi
from apps.db.seed import DEFAULT_DEMO_PASSWORD, DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
from apps.evolve.engine import (
    create_and_evaluate_proposal,
    decide_proposal,
    list_memories,
    list_signals,
    submit_signal,
)
from apps.reports.builder import build_ir_pack_snapshot, lock_ir_snapshot
from apps.web.server import MoaWebApp
from harness.fixtures.synthetic_pack import (
    SAMPLE_IBCS_HTML,
    _make_valid_luhn_card,
    _make_valid_rrn,
    build_synthetic_dental_silver_rows,
    build_synthetic_phi_records,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONTRACTS_DIR = PROJECT_ROOT / "contracts"
WEB_DIR = PROJECT_ROOT / "web"


def _setup_workspace(tmp_path: Path) -> tuple[DatabaseStore, AppPaths, MoaWebApp]:
    paths = AppPaths.from_env({"MOA_DATA_ROOT": str(tmp_path / "moa_data")})
    store = DatabaseStore(paths.storage_dir / "moa_mini.db")
    seed_demo_workspace(store, paths, CONTRACTS_DIR, phi_salt=DEFAULT_DEMO_SALT)
    app = MoaWebApp(store=store, paths=paths, contracts_dir=CONTRACTS_DIR, web_dir=WEB_DIR)
    return store, paths, app


def _extract_cookie_token(set_cookie_val: str) -> str:
    part = set_cookie_val.split(";", 1)[0]
    return part.split("=", 1)[1]


def _extract_csrf(html_text: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html_text)
    assert match is not None, "Expected csrf_token hidden input in HTML"
    return match.group(1)


def _login_app(app: MoaWebApp, user_id: str, password: str = DEFAULT_DEMO_PASSWORD) -> str:
    payload = urlencode({"user_id": user_id, "password": password}).encode("utf-8")
    resp = app.handle_request("POST", "/login", body=payload)
    assert resp.status == 303
    return _extract_cookie_token(resp.headers["Set-Cookie"])


def test_medallion_phi_ingestion_and_zero_leak_fts(tmp_path: Path) -> None:
    paths = AppPaths.from_env({"MOA_DATA_ROOT": str(tmp_path / "medallion")})
    store = DatabaseStore(paths.storage_dir / "medallion.db")
    store.init_schema()

    rrn = _make_valid_rrn(7)
    card = _make_valid_luhn_card(7)
    raw_doc = (
        f"상담 기록: 환자 주민번호 {rrn}, 전화 010-0000-7777, "
        f"이메일 test7@example.invalid, 카드 {card}, 차트 CHT-10007. 제로네이트 시술 문의."
    ).encode("utf-8")

    # Test macOS NFD Korean filename normalization into NFC Bronze storage
    nfd_name = "강남_상담.md"
    ing = ingest_raw_file(
        store,
        paths,
        item_id="doc_phi_test",
        source_type="notion",
        domain="dental",
        entity_id="KR_TU_GANGNAM",
        sensitivity=Sensitivity.L2_ENTITY_RESTRICTED,
        title="강남점 상담원장 제로네이트 테스트",
        filename=nfd_name,
        raw_bytes=raw_doc,
        salt=DEFAULT_DEMO_SALT,
    )
    bronze_file = paths.bronze_dir / ing["bronze_path"]
    vault_file = paths.vault_dir / ing["silver_path"]
    assert bronze_file.is_file()
    assert vault_file.is_file()

    vault_text = vault_file.read_text(encoding="utf-8")
    assert scan_text_for_phi(vault_text) == []
    assert "[REDACTED_PHI]" in vault_text
    assert rrn not in vault_text
    assert card not in vault_text

    # Ingest 50 synthetic dental billing records and verify fail-closed ODCS DQ
    res = ingest_dental_rows(
        store,
        build_synthetic_phi_records(50),
        salt=DEFAULT_DEMO_SALT,
        contract_path=CONTRACTS_DIR / "schemas" / "dental_billing.odcs.yaml",
    )
    assert res["rows_ingested"] == 50

    bad_row = dict(build_synthetic_phi_records(1)[0])
    bad_row["covered_amount"] = -100.0
    with pytest.raises(ValueError, match="odcs_dq_failed"):
        ingest_dental_rows(
            store,
            [bad_row],
            salt=DEFAULT_DEMO_SALT,
            contract_path=CONTRACTS_DIR / "schemas" / "dental_billing.odcs.yaml",
        )


def test_zero_leak_search_matrix_all_7_roles(tmp_path: Path) -> None:
    store, _, _ = _setup_workspace(tmp_path)

    # 1. ClinicLead (KR_TU_GANGNAM): sees Gangnam L2 + L3, never JP_TOKYO_01, L1, or L4 IR
    gn_lead = store.get_user_principal("gangnam_lead")
    assert gn_lead is not None
    gn_items = {it["id"] for it in search_archive(store, gn_lead, "")}
    assert "doc_daou_gangnam_01" in gn_items
    assert "doc_notion_sop_01" in gn_items
    assert "doc_jandi_tokyo_01" not in gn_items
    assert "doc_kakao_exec_01" not in gn_items
    assert "doc_ir_published_01" not in gn_items

    # 2. Investor: sees ONLY locked & published L4 IR items
    investor = store.get_user_principal("investor_vc")
    assert investor is not None
    inv_items = {it["id"] for it in search_archive(store, investor, "")}
    assert inv_items == {"doc_ir_published_01"}
    assert "doc_ir_draft_02" not in inv_items

    # 3. ExternalPartner: sees ONLY explicitly granted item via item_acl_grants
    partner = store.get_user_principal("partner_design")
    assert partner is not None
    partner_items = {it["id"] for it in search_archive(store, partner, "")}
    assert partner_items == {"doc_figma_design_01"}

    # 4. Executive: L1_CONFIDENTIAL requires reauth_fresh=True
    ceo_stale = store.get_user_principal("ceo", reauth_fresh=False)
    assert ceo_stale is not None
    assert "doc_kakao_exec_01" not in {it["id"] for it in search_archive(store, ceo_stale, "")}

    ceo_fresh = store.get_user_principal("ceo", reauth_fresh=True)
    assert ceo_fresh is not None
    ceo_items = {it["id"] for it in search_archive(store, ceo_fresh, "임원 급여")}
    assert "doc_kakao_exec_01" in ceo_items

    # 5. Zero-hit search creates evolve signal only for internal users
    before_sigs = len(list_signals(store))
    assert search_archive(store, investor, "존재하지않는투자자쿼리999", log_zero_hit=True) == []
    assert len(list_signals(store)) == before_sigs

    assert search_archive(store, gn_lead, "없는신규장비키워드888", log_zero_hit=True) == []
    sigs_after = list_signals(store)
    assert len(sigs_after) == before_sigs + 1
    assert sigs_after[0]["source"] == "zero_hit_search"


def test_login_5_strike_lockout_and_csrf_protection(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)

    # Unauthenticated redirect & API 401
    assert app.handle_request("GET", "/archive").status == 302
    assert app.handle_request("GET", "/api/archive/search").status == 401

    # 5-strike lockout on gangnam_lead
    bad_payload = urlencode({"user_id": "gangnam_lead", "password": "WrongPassword!"}).encode("utf-8")
    for _ in range(4):
        r = app.handle_request("POST", "/login", body=bad_payload)
        assert r.status == 401
    r5 = app.handle_request("POST", "/login", body=bad_payload)
    assert r5.status == 429

    # Even correct password is blocked while locked
    good_payload = urlencode({"user_id": "gangnam_lead", "password": DEFAULT_DEMO_PASSWORD}).encode("utf-8")
    r_locked = app.handle_request("POST", "/login", body=good_payload)
    assert r_locked.status == 429

    # Login as ceo and test CSRF check on /reports/feedback
    token = _login_app(app, "ceo")
    reports_resp = app.handle_request("GET", "/reports", headers={"Cookie": f"moa_session={token}"})
    assert reports_resp.status == 200
    csrf = _extract_csrf(reports_resp.body.decode("utf-8"))

    forged_post = urlencode({"csrf_token": "forged-token", "tag": "narrative", "domain": "dental", "note": "x"}).encode("utf-8")
    forged_resp = app.handle_request(
        "POST",
        "/reports/feedback",
        headers={"Cookie": f"moa_session={token}"},
        body=forged_post,
    )
    assert forged_resp.status == 403

    valid_post = urlencode(
        {"csrf_token": csrf, "tag": "item_add", "domain": "dental", "note": "재진율 지표 추가"}
    ).encode("utf-8")
    ok_resp = app.handle_request(
        "POST",
        "/reports/feedback",
        headers={"Cookie": f"moa_session={token}"},
        body=valid_post,
    )
    assert ok_resp.status == 303
    assert store.list_recent_audits(limit=5)[0]["action"] == "evolve_signal"


def test_reports_and_multilingual_ir_room(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)

    # Create unlocked draft IR snapshot for 2026-05
    draft = build_ir_pack_snapshot(
        store,
        period="2026-05",
        lang="en",
        currency="USD",
        is_locked=False,
        is_ir_published=False,
    )
    assert scan_text_for_phi(draft["html_snapshot"]) == []
    assert "data-ibcs-period" in draft["html_snapshot"]
    assert "Global MSO Growth &amp; Unit Economics Pack" in draft["html_snapshot"]

    # Lock denied without fresh reauth or insufficient role
    ceo_stale = store.get_user_principal("ceo", reauth_fresh=False)
    hq_user = store.get_user_principal("hq_ops", reauth_fresh=True)
    assert ceo_stale is not None and hq_user is not None

    ok_stale, code_stale = lock_ir_snapshot(store, ceo_stale, draft["id"])
    assert not ok_stale and code_stale == "deny:reauth_required"
    ok_hq, code_hq = lock_ir_snapshot(store, hq_user, draft["id"])
    assert not ok_hq and code_hq == "deny:role_not_permitted"

    # Re-authenticate via HTTP /reauth then lock snapshot via HTTP POST
    ceo_token = _login_app(app, "ceo")
    ir_page = app.handle_request("GET", "/ir?lang=ja&curr=USD", headers={"Cookie": f"moa_session={ceo_token}"})
    assert ir_page.status == 200
    ir_html = ir_page.body.decode("utf-8")
    assert "グローバルMSO成長・ユニットエコノミクス報告" in ir_html
    assert scan_text_for_phi(ir_html) == []

    csrf = _extract_csrf(ir_html)
    reauth_resp = app.handle_request(
        "POST",
        "/reauth",
        headers={"Cookie": f"moa_session={ceo_token}"},
        body=urlencode({"csrf_token": csrf, "password": DEFAULT_DEMO_PASSWORD, "next": "/ir"}).encode("utf-8"),
    )
    assert reauth_resp.status == 303

    lock_resp = app.handle_request(
        "POST",
        f"/ir/snapshots/{draft['id']}/lock",
        headers={"Cookie": f"moa_session={ceo_token}"},
        body=urlencode({"csrf_token": csrf}).encode("utf-8"),
    )
    assert lock_resp.status == 303

    # Investor blocked from /reports and /evolve, allowed on /ir
    inv_token = _login_app(app, "investor_vc")
    assert app.handle_request("GET", "/reports", headers={"Cookie": f"moa_session={inv_token}"}).status == 403
    assert app.handle_request("GET", "/evolve", headers={"Cookie": f"moa_session={inv_token}"}).status == 403
    inv_ir = app.handle_request("GET", "/ir?lang=en&curr=USD", headers={"Cookie": f"moa_session={inv_token}"})
    assert inv_ir.status == 200
    assert draft["id"] in inv_ir.body.decode("utf-8")


def test_evolve_closed_loop_eval_breaker_and_memories(tmp_path: Path) -> None:
    store, _, _ = _setup_workspace(tmp_path)
    ceo = store.get_user_principal("ceo")
    assert ceo is not None

    dental_contract = CONTRACTS_DIR / "schemas" / "dental_billing.odcs.yaml"
    silver_rows = build_synthetic_dental_silver_rows()
    golden = {"net_revenue": 1720000.0, "non_covered_ratio": 81.4}

    # 1. Passing proposal -> promote creates golden_rule memory
    sig_ok = submit_signal(
        store,
        ceo,
        source="report_feedback",
        tag="kpi_formula",
        report_id="rep-1",
        domain="dental",
        note="Add ASP USD calculation",
    )
    breaker = CircuitBreaker(max_strikes=3)
    prop_ok = create_and_evaluate_proposal(
        store,
        signal_id=sig_ok["id"],
        domain="dental",
        title="Add ASP USD metric cleanly",
        sql_text="SELECT entity_id, SUM(total_amount - refund_amount) AS net_revenue FROM silver_dental_billing GROUP BY entity_id",
        modified_kpi_keys={"asp_usd"},
        candidate_rows=silver_rows,
        candidate_metrics={"net_revenue": 1720000.0, "non_covered_ratio": 81.4, "asp_usd": 1253.0},
        golden_metrics=golden,
        contract_path=dental_contract,
        html_output=SAMPLE_IBCS_HTML,
        breaker=breaker,
    )
    assert prop_ok["eval_passed"] is True
    assert prop_ok["status"] == "pending_hitl"

    promoted, p_code = decide_proposal(store, ceo, proposal_id=prop_ok["id"], approve=True)
    assert promoted and p_code == "allow:evolve_promoted"
    assert any(m["memory_type"] == "golden_rule" and m["source_proposal_id"] == prop_ok["id"] for m in list_memories(store))

    # 2. Failing proposal -> cannot promote; rejecting records anti_pattern; 3 strikes trip CircuitBreaker
    sig_bad = submit_signal(
        store,
        ceo,
        source="odcs_drift",
        tag="kpi_formula",
        report_id=None,
        domain="dental",
        note="Unsafe SQL strike test",
    )
    p1 = create_and_evaluate_proposal(
        store,
        signal_id=sig_bad["id"],
        domain="dental",
        title="Bad SQL attempt 1",
        sql_text="DROP TABLE silver_dental_billing",
        modified_kpi_keys=set(),
        candidate_rows=silver_rows,
        candidate_metrics=golden,
        golden_metrics=golden,
        contract_path=dental_contract,
        html_output=SAMPLE_IBCS_HTML,
        breaker=breaker,
    )
    assert p1["eval_passed"] is False
    assert p1["status"] == "failed_eval"
    bad_promote, bp_code = decide_proposal(store, ceo, proposal_id=p1["id"], approve=True)
    assert not bad_promote and bp_code == "deny:eval_not_passed"

    rejected, r_code = decide_proposal(store, ceo, proposal_id=p1["id"], approve=False)
    assert rejected and r_code == "allow:evolve_rejected"
    assert any(m["memory_type"] == "anti_pattern" and m["source_proposal_id"] == p1["id"] for m in list_memories(store))

    p2 = create_and_evaluate_proposal(
        store,
        signal_id=sig_bad["id"],
        domain="dental",
        title="Bad SQL attempt 2",
        sql_text="DELETE FROM silver_dental_billing",
        modified_kpi_keys=set(),
        candidate_rows=silver_rows,
        candidate_metrics=golden,
        golden_metrics=golden,
        contract_path=dental_contract,
        html_output=SAMPLE_IBCS_HTML,
        breaker=breaker,
    )
    assert p2["status"] == "failed_eval"

    p3 = create_and_evaluate_proposal(
        store,
        signal_id=sig_bad["id"],
        domain="dental",
        title="Bad SQL attempt 3",
        sql_text="SELECT * FROM silver_dental_billing WHERE total_amount = 1; COPY silver_dental_billing TO 'x'",
        modified_kpi_keys=set(),
        candidate_rows=silver_rows,
        candidate_metrics=golden,
        golden_metrics=golden,
        contract_path=dental_contract,
        html_output=SAMPLE_IBCS_HTML,
        breaker=breaker,
    )
    assert p3["status"] == "circuit_open"
    assert p3["strikes"] == 3


def test_http_csp_headers_and_asset_traversal_guard(tmp_path: Path) -> None:
    _, _, app = _setup_workspace(tmp_path)
    token = _login_app(app, "ceo")
    cookie_hdr = {"Cookie": f"moa_session={token}"}

    for route in ("/archive", "/reports", "/evolve", "/ir"):
        resp = app.handle_request("GET", route, headers=cookie_hdr)
        assert resp.status == 200
        assert "default-src 'self'" in resp.headers["Content-Security-Policy"]
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["X-Frame-Options"] == "DENY"
        assert resp.headers["Referrer-Policy"] == "no-referrer"

    css_resp = app.handle_request("GET", "/assets/tokens.css")
    assert css_resp.status == 200
    css_text = css_resp.body.decode("utf-8")
    assert "#ff4d00" in css_text
    assert "#1a1612" in css_text
    assert "Pretendard" in css_text

    js_resp = app.handle_request("GET", "/assets/app.js")
    assert js_resp.status == 200
    assert "openNativeDialog" in js_resp.body.decode("utf-8")

    # Traversal and forbidden extensions must be rejected cleanly
    assert app.handle_request("GET", "/assets/..%2F.env").status in (400, 403)
    assert app.handle_request("GET", "/assets/..%2Fpyproject.toml").status in (400, 403)
    assert app.handle_request("GET", "/assets/evil.py").status == 403
