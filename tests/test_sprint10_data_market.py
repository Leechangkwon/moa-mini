"""Sprint 10 TDD suite: Self-Service Data Market (Catalog, Table/Chart/Wiki/Chat Views, Ingest, Export, Grants, MCP)."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlencode

from apps.core.paths import AppPaths
from apps.db.seed import DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore, utc_now
from apps.mcp.oauth import create_authorization_code, exchange_code_for_token
from apps.web.server import MoaWebApp

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS_DIR = ROOT / "contracts"
WEB_DIR = ROOT / "web"


def _setup_workspace(tmp_path: Path) -> tuple[DatabaseStore, AppPaths, MoaWebApp]:
    paths = AppPaths.from_env({"MOA_DATA_ROOT": str(tmp_path / "data")})
    store = DatabaseStore(paths.storage_dir / "moa_mini.db")
    seed_demo_workspace(store, paths, CONTRACTS_DIR, phi_salt=DEFAULT_DEMO_SALT)
    app = MoaWebApp(
        store=store,
        paths=paths,
        contracts_dir=CONTRACTS_DIR,
        web_dir=WEB_DIR,
        phi_salt=DEFAULT_DEMO_SALT,
        jandi_webhook_token="jandi-secret-test",
        kakao_webhook_token="kakao-secret-test",
    )
    return store, paths, app


def _auth(store: DatabaseStore, uid: str, pw: str = "MoaMiniDemo!2026") -> tuple[dict[str, str], str]:
    ok, code, toks = store.authenticate_user(uid, pw)
    assert ok and toks is not None, f"login failed: {uid}: {code}"
    sess = store.get_session(toks["session_token"])
    assert sess is not None
    return {"Cookie": f"moa_session={toks['session_token']}"}, str(sess["csrf_token"])


def _multipart_body(fields: dict[str, str], file_field: str, filename: str, content: bytes) -> tuple[str, bytes]:
    boundary = "----MoaMarketBoundary987654"
    parts: list[bytes] = []
    for k, v in fields.items():
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8")
        )
    parts.append(
        (
            f"--{boundary}\r\n"
            f"Content-Disposition: form-data; name=\"{file_field}\"; filename=\"{filename}\"\r\n"
            "Content-Type: text/csv\r\n\r\n"
        ).encode("utf-8")
        + content
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return f"multipart/form-data; boundary={boundary}", b"".join(parts)


def test_market_catalog_grid_list_and_entity_slice_isolation(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, _ = _auth(store, "ceo")

    grid_resp = app.handle_request("GET", "/market", headers=ceo_hdr)
    assert grid_resp.status == 200
    grid_html = grid_resp.body.decode("utf-8")
    assert "container--fluid" in grid_html
    assert "market-workspace-rail" in grid_html
    assert 'data-action="toggle-market-sidebar"' in grid_html
    assert "slide-frame" not in grid_html
    assert "market-dir-row" in grid_html
    assert "컬럼:" in grid_html
    assert "ds_dental_billing" in grid_html
    assert "ds_mso_monthly" in grid_html
    assert "ds_wiki_collection" in grid_html
    assert "ds_chat_collection" in grid_html

    list_resp = app.handle_request("GET", "/market?view=list", headers=ceo_hdr)
    assert list_resp.status == 200
    assert 'class="ir-table"' in list_resp.body.decode("utf-8")

    # Gangnam clinic lead sees ONLY KR_TU_GANGNAM rows in explorer and CSV export (zero JP_TOKYO_01 leak)
    gn_hdr, _ = _auth(store, "gangnam_lead")
    gn_view = app.handle_request("GET", "/market/ds_dental_billing", headers=gn_hdr)
    assert gn_view.status == 200
    gn_html = gn_view.body.decode("utf-8")
    assert "KR_TU_GANGNAM" in gn_html
    assert "JP_TOKYO_01" not in gn_html

    gn_csv = app.handle_request("GET", "/market/ds_dental_billing/export?format=csv", headers=gn_hdr)
    assert gn_csv.status == 200
    assert gn_csv.body.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM for Excel Korean compatibility
    csv_text = gn_csv.body.decode("utf-8-sig")
    assert "KR_TU_GANGNAM" in csv_text
    assert "JP_TOKYO_01" not in csv_text

    # Clinic lead cannot view MSO HQ monthly ledger
    gn_mso = app.handle_request("GET", "/market/ds_mso_monthly", headers=gn_hdr)
    assert gn_mso.status == 403


def test_structured_csv_ingest_phi_pseudonymization_odcs_gate_and_3_tab_views(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, csrf = _auth(store, "ceo")

    # 1. Template download works
    tpl_resp = app.handle_request("GET", "/market/templates/dental_billing.csv", headers=ceo_hdr)
    assert tpl_resp.status == 200
    assert "receipt_no" in tpl_resp.body.decode("utf-8-sig")

    # 2. Invalid ODCS formula (total != covered + non_covered) rejected fail-closed
    bad_csv = (
        "entity_id,paid_date,receipt_no,patient_id,patient_name,phone,provider_code,covered_amount,non_covered_amount,total_amount,refund_amount\n"
        "KR_TU_GANGNAM,2026-05-02,RCP-BAD-01,CHT-77777,홍길동,010-2222-3333,DR_KIM,100000,200000,999999,0\n"
    ).encode("utf-8")
    ctype_bad, body_bad = _multipart_body(
        {"csrf_token": csrf, "contract_id": "dental_billing"},
        "data_file",
        "bad_dental.csv",
        bad_csv,
    )
    bad_resp = app.handle_request(
        "POST",
        "/market/collect/structured",
        headers={**ceo_hdr, "Content-Type": ctype_bad},
        body=body_bad,
    )
    assert bad_resp.status == 400
    assert "billing_total_identity" in bad_resp.body.decode("utf-8")

    # 3. Valid CSV with raw patient PII strips PII, pseudonymizes patient_id -> pt_, and updates Explorer views
    good_csv = (
        "entity_id,paid_date,receipt_no,patient_id,patient_name,phone,provider_code,covered_amount,non_covered_amount,total_amount,refund_amount\n"
        "KR_TU_GANGNAM,2026-05-03,RCP-NEW-501,CHT-88888,김환자,010-5555-7777,DR_PARK,150000,850000,1000000,0\n"
    ).encode("utf-8")
    ctype_ok, body_ok = _multipart_body(
        {"csrf_token": csrf, "contract_id": "dental_billing"},
        "data_file",
        "may_dental.csv",
        good_csv,
    )
    ok_resp = app.handle_request(
        "POST",
        "/market/collect/structured",
        headers={**ceo_hdr, "Content-Type": ctype_ok},
        body=body_ok,
    )
    assert ok_resp.status in (200, 303)

    # Verify Grid View, Pivot Chart View, Schema/History View, and Row Drawer contain RCP-NEW-501 with 0% raw PII
    exp_resp = app.handle_request(
        "GET",
        "/market/ds_dental_billing?entity_id=KR_TU_GANGNAM&q=RCP-NEW-501",
        headers=ceo_hdr,
    )
    assert exp_resp.status == 200
    exp_html = exp_resp.body.decode("utf-8")
    assert "RCP-NEW-501" in exp_html
    assert "pt_" in exp_html
    assert "김환자" not in exp_html
    assert "010-5555-7777" not in exp_html
    assert "CHT-88888" not in exp_html
    assert "<svg" in exp_html
    assert "may_dental.csv" in exp_html
    assert 'class="moa-drawer"' in exp_html

    json_exp = app.handle_request(
        "GET",
        "/market/ds_dental_billing/export?format=json&q=RCP-NEW-501",
        headers=ceo_hdr,
    )
    assert json_exp.status == 200
    payload = json.loads(json_exp.body.decode("utf-8"))
    assert payload["count"] == 1
    assert payload["rows"][0]["receipt_no"] == "RCP-NEW-501"
    assert "김환자" not in json_exp.body.decode("utf-8")


def test_wiki_split_view_chat_timeline_decisions_and_md_bundle_export(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, _ = _auth(store, "ceo")

    # Wiki Master-Detail View
    wiki_resp = app.handle_request("GET", "/market/ds_wiki_collection", headers=ceo_hdr)
    assert wiki_resp.status == 200
    wiki_html = wiki_resp.body.decode("utf-8")
    assert "market-split-view" in wiki_html
    assert "md-prose" in wiki_html

    md_bundle = app.handle_request("GET", "/market/ds_wiki_collection/export?format=md", headers=ceo_hdr)
    assert md_bundle.status == 200
    assert "# " in md_bundle.body.decode("utf-8")

    # Chat Timeline & Decisions Filter View
    chat_all = app.handle_request("GET", "/market/ds_chat_collection", headers=ceo_hdr)
    assert chat_all.status == 200
    chat_all_html = chat_all.body.decode("utf-8")
    assert "chat-bubble" in chat_all_html

    chat_dec = app.handle_request("GET", "/market/ds_chat_collection?only_decisions=1", headers=ceo_hdr)
    assert chat_dec.status == 200
    assert "확정" in chat_dec.body.decode("utf-8") or "결정" in chat_dec.body.decode("utf-8")


def test_time_bounded_dataset_grant_mcp_tools_and_audit_chain(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    partner_hdr, _ = _auth(store, "partner_design")

    # Before grant: ExternalPartner cannot access MSO monthly dataset
    denied = app.handle_request("GET", "/market/ds_mso_monthly", headers=partner_hdr)
    assert denied.status == 403

    # Admin grants 7-day access
    admin_hdr, admin_csrf = _auth(store, "admin")
    grant_resp = app.handle_request(
        "POST",
        "/market/ds_mso_monthly/grant",
        headers={**admin_hdr, "Content-Type": "application/x-www-form-urlencoded"},
        body=urlencode(
            {
                "csrf_token": admin_csrf,
                "target_user_id": "partner_design",
                "days": "7",
                "note": "외부 IR 디자인 리뷰용 한시 공유",
            }
        ).encode("utf-8"),
    )
    assert grant_resp.status in (200, 303)

    allowed = app.handle_request("GET", "/market/ds_mso_monthly", headers=partner_hdr)
    assert allowed.status == 200

    # Expire the grant -> immediately blocked again
    past_iso = (utc_now() - timedelta(minutes=5)).isoformat()
    with store.write_connection() as conn:
        conn.execute(
            "UPDATE market_dataset_grants SET expires_at = :exp WHERE dataset_id = 'ds_mso_monthly' AND user_id = 'partner_design'",
            {"exp": past_iso},
        )
    expired_resp = app.handle_request("GET", "/market/ds_mso_monthly", headers=partner_hdr)
    assert expired_resp.status == 403

    # MCP market.read tools work cleanly with PKCE token
    verifier = "v" * 48
    import base64

    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    ceo = store.get_user_principal("ceo")
    assert ceo is not None
    code_info = create_authorization_code(
        store,
        ceo,
        client_id="claude-desktop",
        scopes=["market.read"],
        code_challenge=challenge,
        code_challenge_method="S256",
    )
    ok_tok, tok_msg, tok_info = exchange_code_for_token(
        store,
        code=code_info["code"],
        client_id="claude-desktop",
        code_verifier=verifier,
    )
    assert ok_tok and tok_info is not None, tok_msg
    mcp_hdrs = {"Authorization": f"Bearer {tok_info['access_token']}", "Content-Type": "application/json"}
    mcp_list = app.handle_request(
        "POST",
        "/api/mcp/rpc",
        headers=mcp_hdrs,
        body=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "market_datasets_list", "arguments": {}}}).encode("utf-8"),
    )
    assert mcp_list.status == 200
    assert "ds_dental_billing" in mcp_list.body.decode("utf-8")

    mcp_q = app.handle_request(
        "POST",
        "/api/mcp/rpc",
        headers=mcp_hdrs,
        body=json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "market_dataset_query", "arguments": {"dataset_id": "ds_dental_billing", "limit": 5}},
            }
        ).encode("utf-8"),
    )
    assert mcp_q.status == 200
    assert "KR_TU_GANGNAM" in mcp_q.body.decode("utf-8")

    assert store.verify_audit_chain()["valid"] is True
    sqlite_src = (ROOT / "apps" / "db" / "schema.py").read_text(encoding="utf-8")
    pg_src = (ROOT / "deploy" / "macmini" / "postgres_schema.sql").read_text(encoding="utf-8")
    assert set(re.findall(r"CREATE TABLE IF NOT EXISTS\s+(\w+)", sqlite_src)) == set(
        re.findall(r"CREATE TABLE IF NOT EXISTS\s+(\w+)", pg_src)
    )


def test_multi_axis_taxonomy_folders_pins_custom_table_and_lifecycle(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, csrf = _auth(store, "ceo")

    # 1. Create a custom business folder category
    cat_resp = app.handle_request(
        "POST",
        "/market/categories",
        headers={**ceo_hdr, "Content-Type": "application/x-www-form-urlencoded"},
        body=urlencode(
            {
                "csrf_token": csrf,
                "category_code": "marketing_crm",
                "name": "마케팅 · 상담 퍼널",
                "description": "채널별 초진 유입 및 상담 동의 퍼널 데이터",
                "sort_order": "25",
            }
        ).encode("utf-8"),
    )
    assert cat_resp.status == 303

    # 2. Register a custom-column CSV dataset under the new folder + department + tags (with PHI auto-redaction)
    custom_csv = (
        "entity_id,일자,유입채널,초진예약건수,상담동의건수,담당메모\n"
        "KR_TU_GANGNAM,2026-05-01,인스타그램,18,13,문의자 010-8888-9999 콜백완료\n"
        "KR_TU_GANGNAM,2026-05-02,네이버예약,24,19,상담 동의 완료\n"
    ).encode("utf-8")
    ctype, body = _multipart_body(
        {
            "csrf_token": csrf,
            "contract_id": "custom_table",
            "custom_title": "강남점 5월 상담 유입 퍼널",
            "custom_summary": "채널별 예약·상담 동의 건수 추적표",
            "category_code": "marketing_crm",
            "owner_dept_code": "brand_mkt",
            "source_channel": "CRM 엑셀 업로드",
            "refresh_cycle": "주간",
            "tags": "상담퍼널, 마케팅",
            "sensitivity": "L3_INTERNAL",
        },
        "data_file",
        "gangnam_funnel_may.csv",
        custom_csv,
    )
    up_resp = app.handle_request(
        "POST",
        "/market/collect/structured",
        headers={**ceo_hdr, "Content-Type": ctype},
        body=body,
    )
    assert up_resp.status == 303
    loc = up_resp.headers["Location"]
    new_ds_id = loc.split("/market/", 1)[1].split("?", 1)[0]
    assert new_ds_id.startswith("ds_custom_")

    # 3. Open the new custom table in 3-Tab Explorer -> records Recent view & blocks raw phone number
    view_resp = app.handle_request("GET", f"/market/{new_ds_id}", headers=ceo_hdr)
    assert view_resp.status == 200
    v_html = view_resp.body.decode("utf-8")
    assert "강남점 5월 상담 유입 퍼널" in v_html
    assert "인스타그램" in v_html
    assert "010-8888-9999" not in v_html
    assert "<svg" in v_html

    # 4. Verify 3-axis catalog filtering (by folder, by department, by tag) + Pinning + Recent
    by_cat = app.handle_request("GET", "/market?category=marketing_crm", headers=ceo_hdr).body.decode("utf-8")
    assert new_ds_id in by_cat
    assert "ds_mso_monthly" not in by_cat

    by_dept = app.handle_request("GET", "/market?dept=brand_mkt&group_by=dept", headers=ceo_hdr).body.decode("utf-8")
    assert new_ds_id in by_dept

    by_tag = app.handle_request("GET", "/market?tag=마케팅", headers=ceo_hdr).body.decode("utf-8")
    assert new_ds_id in by_tag

    recent_html = app.handle_request("GET", "/market?scope=recent", headers=ceo_hdr).body.decode("utf-8")
    assert new_ds_id in recent_html

    pin_resp = app.handle_request(
        "POST",
        f"/market/{new_ds_id}/pin",
        headers={**ceo_hdr, "Content-Type": "application/x-www-form-urlencoded"},
        body=urlencode({"csrf_token": csrf, "next": "/market"}).encode("utf-8"),
    )
    assert pin_resp.status == 303
    pinned_html = app.handle_request("GET", "/market?scope=pinned", headers=ceo_hdr).body.decode("utf-8")
    assert new_ds_id in pinned_html

    # 5. Archive lifecycle: hides from active catalog, remains accessible in Archived scope
    arch_resp = app.handle_request(
        "POST",
        f"/market/{new_ds_id}/classify",
        headers={**ceo_hdr, "Content-Type": "application/x-www-form-urlencoded"},
        body=urlencode(
            {
                "csrf_token": csrf,
                "title": "강남점 5월 상담 유입 퍼널",
                "summary": "채널별 예약·상담 동의 건수 추적표",
                "category_code": "marketing_crm",
                "owner_dept_code": "brand_mkt",
                "source_channel": "CRM 엑셀 업로드",
                "refresh_cycle": "주간",
                "tags": "상담퍼널, 마케팅, 보관테스트",
                "lifecycle_status": "archived",
            }
        ).encode("utf-8"),
    )
    assert arch_resp.status == 303
    active_html = app.handle_request("GET", "/market", headers=ceo_hdr).body.decode("utf-8")
    assert new_ds_id not in active_html
    archived_html = app.handle_request("GET", "/market?scope=archived", headers=ceo_hdr).body.decode("utf-8")
    assert new_ds_id in archived_html
    assert store.verify_audit_chain()["valid"] is True


def test_strategy_custom_table_status_pills_and_wiki_reader_comfort_controls(tmp_path: Path) -> None:
    from apps.connectors.collector import collect_documents_for_department

    store, paths, app = _setup_workspace(tmp_path)
    ceo_hdr, csrf = _auth(store, "ceo")

    # 1. Upload a Strategy project table with status & Notion URL columns
    proj_csv = (
        "프로젝트명,진행_상태,시작일,연결_작업수,원본_노션\n"
        "제로네이트 PL 사업,진행 중,2026-11-01,14,https://www.notion.so/6ca7d303520582b8a7b481de5dafa239\n"
        "벤처기업인증 실사,완료,2026-10-15,9,https://www.notion.so/4237d30352058121a547eb9f5fc14e5d\n"
    ).encode("utf-8")
    ctype, body = _multipart_body(
        {
            "csrf_token": csrf,
            "contract_id": "custom_table",
            "custom_title": "전략기획실 프로젝트 포트폴리오 테스트",
            "custom_summary": "상태별 원클릭 필터 및 노션 링크 버튼 검증",
            "category_code": "strategy_ir",
            "owner_dept_code": "strategy",
            "source_channel": "Notion DB · 프로젝트",
            "refresh_cycle": "주간",
            "tags": "프로젝트, 전략기획실",
            "sensitivity": "L3_INTERNAL",
        },
        "data_file",
        "strategy_projects_test.csv",
        proj_csv,
    )
    up_resp = app.handle_request(
        "POST",
        "/market/collect/structured",
        headers={**ceo_hdr, "Content-Type": ctype},
        body=body,
    )
    assert up_resp.status == 303
    ds_id = up_resp.headers["Location"].split("/market/", 1)[1].split("?", 1)[0]

    # Status quick-filter pills + clickable Notion link button render cleanly
    tbl_html = app.handle_request("GET", f"/market/{ds_id}", headers=ceo_hdr).body.decode("utf-8")
    assert "진행_상태 빠른 보기:" in tbl_html
    assert "원본 노션 열기 ↗" in tbl_html
    assert 'class="chip chip--gold">진행 중</span>' in tbl_html
    assert 'class="chip chip--ok">완료</span>' in tbl_html

    # Filtering by status via provider_code returns only matching rows
    filtered_html = app.handle_request(
        "GET",
        f"/market/{ds_id}?" + urlencode({"provider_code": "진행 중"}),
        headers=ceo_hdr,
    ).body.decode("utf-8")
    assert "제로네이트 PL 사업" in filtered_html
    assert "벤처기업인증 실사" not in filtered_html

    # 2. Collect Strategy docs & verify upgraded Wiki Reader comfort toolbar, sub-category filters, and clean excerpts
    collect_documents_for_department(
        store,
        paths,
        dept_code="strategy",
        source_mode="notion_mcp_archive",
        actor_user_id="ceo",
        documents=[
            {
                "external_id": "2097d3035205800fbd60cdb03b688e67",
                "source_type": "notion",
                "title": "[BRD] 전략기획실 운영 안정화 방안",
                "body": "## 1. 추진 배경\n\n전략기획실 업무 프로세스 표준화\n\n## 2. 체크리스트\n\n- [x] 인수인계 표준안 확정\n- [ ] 주간 리포트 자동화",
                "url": "https://www.notion.so/2097d3035205800fbd60cdb03b688e67",
            },
            {
                "external_id": "4367d303520580569642c95b1c071bc5",
                "source_type": "notion",
                "title": "전략기획팀 실무 인수인계",
                "body": "## 1. 담당 업무\n\n기공료 정산 및 데이터 마감 실무 매뉴얼",
                "url": "https://www.notion.so/4367d303520580569642c95b1c071bc5",
            },
        ],
        salt=DEFAULT_DEMO_SALT,
    )
    wiki_resp = app.handle_request("GET", "/market/ds_wiki_collection?dept_code=strategy", headers=ceo_hdr)
    assert wiki_resp.status == 200
    w_html = wiki_resp.body.decode("utf-8")
    assert 'data-action="toggle-wiki-focus"' in w_html
    assert 'data-action="toggle-wiki-large"' in w_html
    assert 'data-wiki-quick-search="true"' in w_html
    assert 'data-wiki-subfilter=' in w_html
    assert "다음 문서 →" in w_html
    assert "원본 Notion ↗" in w_html
    assert "[소속 부서:" not in w_html

