"""Sprint 17: Zero-LLM Deterministic Smart Data Finder, Normalizer & Table Assembler Tests."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import openpyxl
from apps.core.authz import Role, UserPrincipal
from apps.core.paths import AppPaths
from apps.db.seed import DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
from apps.market.drive_vault import create_drive_folder, get_archive_node, ingest_drive_file
from apps.market.smart_engine import (
    normalize_workbook_sheet,
    parse_smart_intent,
    run_smart_query,
    save_smart_deliverable,
)
from apps.mcp.tools import call_mcp_tool
from apps.web.server import MoaWebApp

_CONTRACTS_DIR = Path(__file__).resolve().parents[1] / "contracts"
_WEB_DIR = Path(__file__).resolve().parents[1] / "web"


def _setup_workspace(tmp_path: Path) -> tuple[AppPaths, DatabaseStore, MoaWebApp, UserPrincipal, UserPrincipal]:
    paths = AppPaths.from_env({"MOA_DATA_ROOT": str(tmp_path / "data")})
    paths.storage_dir.mkdir(parents=True, exist_ok=True)
    paths.bronze_dir.mkdir(parents=True, exist_ok=True)
    store = DatabaseStore(paths.storage_dir / "moa_mini.db")
    store.init_schema()
    seed_demo_workspace(store, paths, _CONTRACTS_DIR, phi_salt=DEFAULT_DEMO_SALT)
    app = MoaWebApp(
        store=store,
        paths=paths,
        contracts_dir=_CONTRACTS_DIR,
        web_dir=_WEB_DIR,
        phi_salt=DEFAULT_DEMO_SALT,
    )

    admin = UserPrincipal(
        user_id="ceo",
        role=Role.SUPER_ADMIN,
        allowed_entities=frozenset({"*"}),
        allowed_domains=frozenset({"*"}),
        reauth_fresh=True,
    )
    staff = UserPrincipal(
        user_id="staff_gangnam",
        role=Role.STAFF,
        allowed_entities=frozenset({"gangnam"}),
        allowed_domains=frozenset({"clinic"}),
        reauth_fresh=False,
    )
    return paths, store, app, admin, staff


def _make_merged_kpi_xlsx_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "지점매출"
    ws["A1"] = "연간 병원별 매출 현황"
    ws.append(["병원명", "지점명", "실적", "실적"])
    ws.append(["병원명", "지점명", "FY2024", "FY2025"])
    ws.append(["리팅", "서울", 18236, 10468])
    ws.append(["", "부산", 9588, 10317])
    ws.append(["플랜", "서울", 7526, 4273])
    ws.append(["합계", "", 35350, 25058])
    ws.merge_cells("A4:A5")
    ws.merge_cells("C2:D2")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_sample_pdf_bytes(text_line: str) -> bytes:
    # Minimal valid PDF containing a readable Helvetica text stream
    safe_txt = text_line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream_bytes = f"BT /F1 12 Tf 72 720 Td ({safe_txt}) Tj ET".encode("latin-1", errors="ignore")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream_bytes)} >> stream\n".encode("ascii") + stream_bytes + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    return bytes(out)


def test_smart_intent_parser_and_workbook_normalization(tmp_path: Path) -> None:
    paths, store, _app, admin, _staff = _setup_workspace(tmp_path)
    intent = parse_smart_intent("리팅 플랜 24~25년 지점별 매출 합계 비교")
    assert "리팅" in intent["entities"]
    assert "FY2024" in intent["periods"]
    assert "FY2025" in intent["periods"]
    assert intent["filters"]["exclude_totals"] is True
    assert intent["operation"] == "pivot_summary"

    fld = create_drive_folder(store, admin, name="기획실_테스트", visibility="internal")
    node = ingest_drive_file(
        store,
        paths,
        admin,
        filename="병원별_매출_테스트.xlsx",
        raw_bytes=_make_merged_kpi_xlsx_bytes(),
        parent_id=str(fld["id"]),
        visibility="internal",
    )

    res = run_smart_query(store, paths, admin, "리팅 24~25년 지점별 매출 합계 비교")
    assert res["base_table"]["row_count"] >= 2
    # Merged cell fill-down should populate 부산 row with 리팅
    assert any(r[0] == "리팅" and "부산" in r[1] for r in res["base_table"]["rows"])
    assert res["base_table"]["sum_row"]
    assert len(res["pivot_table"]["rows"]) >= 1

    norm = normalize_workbook_sheet(store, admin, node_id=str(node["id"]), sheet_idx=0)
    assert norm["base_table"]["row_count"] >= 3
    assert any("리팅" in r[0] and "부산" in r[1] for r in norm["base_table"]["rows"])


def test_smart_multi_format_pdf_and_3d_rbac_isolation(tmp_path: Path) -> None:
    paths, store, _app, admin, staff = _setup_workspace(tmp_path)
    secret_fld = create_drive_folder(store, admin, name="대외비_계약폴더", visibility="restricted")
    ingest_drive_file(
        store,
        paths,
        admin,
        filename="Deloitte_NDA_Summary.pdf",
        raw_bytes=_make_sample_pdf_bytes("Deloitte NDA clause 2025 exclusivity 30 days"),
        parent_id=str(secret_fld["id"]),
        visibility="restricted",
    )
    public_fld = create_drive_folder(store, admin, name="전사_매뉴얼", visibility="internal")
    ingest_drive_file(
        store,
        paths,
        admin,
        filename="2025_운영가이드.md",
        raw_bytes="# RFI 대응\n\n| 구분 | 상태 |\n| --- | --- |\n| 1차 | 완료 |\n".encode("utf-8"),
        parent_id=str(public_fld["id"]),
        visibility="internal",
    )

    admin_pdf = run_smart_query(store, paths, admin, "Deloitte NDA exclusivity")
    assert any(ex["format_badge"] == "PDF 쪽" for ex in admin_pdf["excerpts"])

    # Staff user lacks access to restricted folder -> zero leakage
    staff_pdf = run_smart_query(store, paths, staff, "Deloitte NDA exclusivity")
    assert not any("Deloitte_NDA_Summary" in s["file_name"] for s in staff_pdf["sources"])
    assert not any("Deloitte_NDA_Summary" in ex["title"] for ex in staff_pdf["excerpts"])

    # Staff can query org-visible doc table
    staff_doc = run_smart_query(store, paths, staff, "RFI 대응")
    assert staff_doc["base_table"]["row_count"] >= 1


def test_smart_api_endpoints_save_deliverables_and_mcp(tmp_path: Path) -> None:
    paths, store, app, admin, _staff = _setup_workspace(tmp_path)
    fld = create_drive_folder(store, admin, name="참조_저장테스트", visibility="internal")
    wb_node = ingest_drive_file(
        store,
        paths,
        admin,
        filename="원본_집계.xlsx",
        raw_bytes=_make_merged_kpi_xlsx_bytes(),
        parent_id=str(fld["id"]),
        visibility="internal",
    )

    # Authenticate HTTP session as ceo
    login_page = app.handle_request("GET", "/login")
    assert login_page.status == 200
    resp_login = app.handle_request(
        "POST",
        "/login",
        headers={"Content-Type": "application/x-www-form-urlencoded", "Origin": "http://127.0.0.1:8787"},
        body=b"user_id=ceo&password=MoaMiniDemo!2026&totp_code=",
    )
    assert resp_login.status == 303
    cookie = resp_login.headers["Set-Cookie"].split(";", 1)[0]
    sess = store.get_session(cookie.split("=", 1)[1])
    assert sess is not None
    csrf = sess["csrf_token"]

    hdrs = {
        "Cookie": cookie,
        "Content-Type": "application/json",
        "X-CSRF-Token": csrf,
        "Origin": "http://127.0.0.1:8787",
    }

    q_resp = app.handle_request(
        "POST",
        "/api/smart/query",
        headers=hdrs,
        body=json.dumps({"mode": "search", "query": "리팅 24~25년 매출 비교"}).encode("utf-8"),
    )
    assert q_resp.status == 200
    q_data = json.loads(q_resp.body.decode("utf-8"))
    assert q_data["base_table"]["row_count"] >= 2

    # 1) Save as new workbook (.xlsx compatible with =SUM formula)
    s1 = app.handle_request(
        "POST",
        "/api/smart/save",
        headers=hdrs,
        body=json.dumps(
            {
                "save_mode": "new_workbook",
                "title": "리팅_정제본",
                "table": q_data["base_table"],
                "parent_id": str(fld["id"]),
            }
        ).encode("utf-8"),
    )
    assert s1.status == 200
    s1_data: dict[str, Any] = json.loads(s1.body.decode("utf-8"))
    saved_wb = get_archive_node(store, s1_data["node_id"], include_content=True)
    assert saved_wb is not None
    assert saved_wb["content"]["sheets"][0]["formulas"]

    # 2) Append sheet to existing workbook without mutating Sheet 0
    s2 = app.handle_request(
        "POST",
        "/api/smart/save",
        headers=hdrs,
        body=json.dumps(
            {
                "save_mode": "append_sheet",
                "title": "정제_비교표",
                "table": q_data["base_table"],
                "target_node_id": str(wb_node["id"]),
            }
        ).encode("utf-8"),
    )
    assert s2.status == 200
    s2_data = json.loads(s2.body.decode("utf-8"))
    reloaded = get_archive_node(store, str(wb_node["id"]), include_content=True)
    assert reloaded is not None
    assert len(reloaded["content"]["sheets"]) == 2
    assert reloaded["content"]["sheets"][0]["name"] == "지점매출"
    assert s2_data["sheet"]["name"] == reloaded["content"]["sheets"][1]["name"]

    # 3) Save briefing markdown
    s3 = save_smart_deliverable(
        store,
        paths,
        admin,
        save_mode="new_briefing_md",
        title="리팅_요약브리핑",
        briefing_markdown=q_data["briefing_markdown"],
        parent_id=str(fld["id"]),
    )
    assert s3["ok"] is True

    # 4) MCP smart_data_query tool
    mcp_res = call_mcp_tool(
        store,
        admin,
        frozenset({"market.read"}),
        "smart_data_query",
        {"query": "리팅 매출"},
    )
    assert mcp_res["base_table"]["row_count"] >= 2


def test_smart_header_guard_banner_skip_brand_alias_and_series_dedup(tmp_path: Path) -> None:
    paths, store, _app, admin, _staff = _setup_workspace(tmp_path)
    fld = create_drive_folder(store, admin, name="고도화_검증", visibility="internal")

    # 1. Workbook with 1-row text headers (must NOT merge row 1 data into header) + sibling sheet
    wb_old = openpyxl.Workbook()
    ws_old = wb_old.active
    ws_old.title = "앵커_딜로이트"
    ws_old.append(["진척현황", "항목", "날짜", "담당자"])
    ws_old.append(["완료", "NDA 체결", "2024-03-01", "홍길동"])
    buf_old = io.BytesIO()
    wb_old.save(buf_old)
    ingest_drive_file(
        store,
        paths,
        admin,
        filename="204 투자사별 IR 현황_240726.xlsx",
        raw_bytes=buf_old.getvalue(),
        parent_id=str(fld["id"]),
        visibility="internal",
    )

    wb_new = openpyxl.Workbook()
    ws_new1 = wb_new.active
    ws_new1.title = "앵커_딜로이트"
    ws_new1.append(["진척현황", "항목", "날짜", "딜로이트 담당자"])
    ws_new1.append(["완료", "NDA 체결", "2024-03-01", "홍길동"])
    ws_new2 = wb_new.create_sheet("TPG")
    ws_new2.append(["진척현황", "항목", "날짜", "TPG 담당자"])
    ws_new2.append(["진행중", "3차 RFI 검토", "2025-07-02", "김담당"])
    buf_new = io.BytesIO()
    wb_new.save(buf_new)
    ingest_drive_file(
        store,
        paths,
        admin,
        filename="204 투자사별 IR 현황_250708.xlsx",
        raw_bytes=buf_new.getvalue(),
        parent_id=str(fld["id"]),
        visibility="internal",
    )

    # 2. Second distinct IR workbook with banner row + brand "플란" (alias of "플랜")
    wb_kpi = openpyxl.Workbook()
    ws_kpi = wb_kpi.active
    ws_kpi.title = "시나리오"
    ws_kpi.append(["■ 시나리오별 산출 근거", "", "", ""])
    ws_kpi.append(["", "", "", ""])
    ws_kpi.append(["Scenario", "리팅", "플란", "FY2025"])
    ws_kpi.append(["보통", "5천", "5천", "39049"])
    ws_kpi.append(["공격적", "2억", "2억", "45000"])
    buf_kpi = io.BytesIO()
    wb_kpi.save(buf_kpi)
    ingest_drive_file(
        store,
        paths,
        admin,
        filename="(IR)시나리오_KPI_260528_v2.xlsx",
        raw_bytes=buf_kpi.getvalue(),
        parent_id=str(fld["id"]),
        visibility="internal",
    )

    # Verify IR query deduplicates 240726, consolidates sibling sheets, keeps clean 1-row headers, and provides candidate_tables
    ir_res = run_smart_query(store, paths, admin, "IR")
    assert "진척현황" in ir_res["base_table"]["columns"]
    assert "진척현황_완료" not in ir_res["base_table"]["columns"]
    assert ir_res["base_table"]["row_count"] == 2  # 1 from 앵커_딜로이트 + 1 from TPG (no duplicate from 240726!)
    assert not any("240726" in s["file_name"] for s in ir_res["sources"])
    assert len(ir_res["candidate_tables"]) >= 2

    # Verify status-aware query surfaces TPG 진행중 row
    ing_res = run_smart_query(store, paths, admin, "IR 진행 중")
    assert any("진행중" in r for r in ing_res["base_table"]["rows"])

    # Verify banner row skipped & brand alias "플랜" matches "플란"
    sc_res = run_smart_query(store, paths, admin, "플랜 시나리오별 산출 근거")
    assert "Scenario" in sc_res["base_table"]["columns"]
    assert "■ 시나리오별 산출 근거" not in sc_res["base_table"]["columns"]
    assert sc_res["base_table"]["row_count"] >= 2


def test_smart_document_catalog_mode_compound_korean_and_aux_ref_guard(tmp_path: Path) -> None:
    paths, store, _app, admin, _staff = _setup_workspace(tmp_path)
    rep_fld = create_drive_folder(store, admin, name="970 재무실", visibility="internal")

    ingest_drive_file(
        store,
        paths,
        admin,
        filename="[연결]위버랩스_FY2025감사보고서.pdf",
        raw_bytes=_make_sample_pdf_bytes("Audit report FY2025 revenue summary"),
        parent_id=str(rep_fld["id"]),
        visibility="internal",
    )
    ingest_drive_file(
        store,
        paths,
        admin,
        filename="Maestro_실적보고_인계서.md",
        raw_bytes="# 실적보고 가이드\n\n월간 실적 보고 절차 요약".encode("utf-8"),
        parent_id=str(rep_fld["id"]),
        visibility="internal",
    )

    wb_rep = openpyxl.Workbook()
    ws_ref = wb_rep.active
    ws_ref.title = "Ref."
    ws_ref.append(["No.", "출처", "URL"])
    ws_ref.append(["1", "참고 보고서 각주", "링크"])
    ws_main = wb_rep.create_sheet("주간보고")
    ws_main.append(["부서", "업무구분", "마감기한", "담당자"])
    ws_main.append(["기획실", "정기 보고", "2026-12-21", "홍길동"])
    ws_main.append(["63주", "", "", ""])  # blank spacer row that must be filtered
    buf_rep = io.BytesIO()
    wb_rep.save(buf_rep)
    ingest_drive_file(
        store,
        paths,
        admin,
        filename="MSO_주간보고_250619.xlsx",
        raw_bytes=buf_rep.getvalue(),
        parent_id=str(rep_fld["id"]),
        visibility="internal",
    )

    res = run_smart_query(store, paths, admin, "보고서")
    assert res["intent"]["is_doc_catalog"] is True
    assert "자료 · 보고서명" in res["base_table"]["columns"]
    assert res["base_table"]["row_urls"]
    names = [r[2] for r in res["base_table"]["rows"]]
    assert any("FY2025감사보고서" in nm for nm in names)
    assert any("실적보고_인계서" in nm for nm in names)
    assert any("MSO_주간보고" in nm for nm in names)
    # Candidate 2 should be the real MSO_주간보고 table (not the Ref. footnote!) with blank spacer row removed
    assert len(res["candidate_tables"]) >= 2
    assert "Ref." not in res["candidate_tables"][1]["base_table"]["title"]
    assert all(len([c for c in r[:-1] if c]) >= 2 for r in res["candidate_tables"][1]["base_table"]["rows"])


def test_pdf_universal_reader_range_streaming_and_quick_peek(tmp_path: Path) -> None:
    from apps.market.drive_vault import build_drive_node_quick_peek, load_pdf_reader_pages

    paths, store, app, admin, _staff = _setup_workspace(tmp_path)
    fld = create_drive_folder(store, admin, name="970 재무실", visibility="internal")
    raw_pdf = _make_sample_pdf_bytes("WeberLabs FY2025 Audit Report Revenue 12345")
    pdf_node = ingest_drive_file(
        store,
        paths,
        admin,
        filename="[연결]위버랩스_FY2025감사보고서.pdf",
        raw_bytes=raw_pdf,
        parent_id=str(fld["id"]),
        visibility="internal",
    )
    pdf_id = str(pdf_node["id"])

    pages = load_pdf_reader_pages(store, paths, pdf_id)
    assert len(pages) >= 1
    assert "WeberLabs" in pages[0]["text"]

    peek = build_drive_node_quick_peek(store, admin, pdf_id)
    assert "WeberLabs" in peek["preview_text"]

    tok, _ = store.create_session(admin.user_id, ip_addr="127.0.0.1", user_agent="pytest") if hasattr(store, "create_session") else (None, None)
    if tok is None:
        ok, _code, toks = store.authenticate_user(admin.user_id, "MoaMiniDemo!2026")
        assert ok and toks is not None
        tok = str(toks["session_token"])
    hdrs = {"Cookie": f"moa_session={tok}"}

    view_resp = app.handle_request("GET", f"/market/drive/{pdf_id}?page=1", headers=hdrs)
    assert view_resp.status == 200
    body_html = view_resp.body.decode("utf-8")
    assert 'data-pdf-panel="reader"' in body_html
    assert 'class="pdf-viewer-frame"' in body_html
    assert "WeberLabs" in body_html
    assert "object-src 'self'" in view_resp.headers["Content-Security-Policy"]

    rng_resp = app.handle_request(
        "GET",
        f"/market/drive/{pdf_id}/raw",
        headers={**hdrs, "Range": "bytes=0-7"},
    )
    assert rng_resp.status == 206
    assert rng_resp.body == raw_pdf[:8]
    assert rng_resp.headers["Accept-Ranges"] == "bytes"
    assert rng_resp.headers["Content-Range"] == f"bytes 0-7/{len(raw_pdf)}"
    assert "object-src 'self'" in rng_resp.headers["Content-Security-Policy"]
    assert rng_resp.headers["Cache-Control"] == "private, max-age=60"
