"""Sprint 11 TDD suite: Collapsible Color-Coded Filters, Folder Vault ACL Inheritance, and In-App Excel/Doc/PPTX Editors."""

from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import openpyxl  # type: ignore
from apps.core.paths import AppPaths
from apps.db.schema import SCHEMA_SQL
from apps.db.seed import DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
from apps.web.server import MoaWebApp

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS_DIR = ROOT / "contracts"
WEB_DIR = ROOT / "web"
PG_SCHEMA_PATH = ROOT / "deploy" / "macmini" / "postgres_schema.sql"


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


def _form_post(
    app: MoaWebApp,
    path: str,
    headers: dict[str, str],
    fields: dict[str, str],
):
    hdrs = {**headers, "Content-Type": "application/x-www-form-urlencoded"}
    return app.handle_request("POST", path, headers=hdrs, body=urlencode(fields).encode("utf-8"))


def _multipart_body(
    fields: dict[str, str],
    file_field: str,
    filename: str,
    content: bytes,
    mime_type: str = "application/octet-stream",
) -> tuple[str, bytes]:
    boundary = "----MoaSprint11Boundary778899"
    parts: list[bytes] = []
    for k, v in fields.items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8")
        )
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
            f"Content-Type: {mime_type}\r\n\r\n"
        ).encode("utf-8")
        + content
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return f"multipart/form-data; boundary={boundary}", b"".join(parts)


def _build_multisheet_xlsx_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws0 = wb.active
    ws0.title = "개요"
    ws0.append(["폴더코드", "분류명", "보관원칙"])
    ws0.append(["100", "Maestro_KPI", "월간 실적보고 및 지표정의서"])
    ws0.append(["200", "MHG IR", "투자사별 반출현황 및 마스터"])

    ws1 = wb.create_sheet("190 지표정의서")
    ws1.append(["지표명", "산식", "단위"])
    ws1.append(["신규환자 동의율", "동의 건수 / 초진 상담 건수", "%"])

    ws2 = wb.create_sheet("204 투자사현황")
    ws2.append(["투자사", "진행단계", "비고"])
    ws2.append(["앵커_딜로이트", "NDA 체결", "초기 실사 자료"])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _build_minimal_docx_bytes(paragraph_text: str) -> bytes:
    buf = io.BytesIO()
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        "<w:p><w:pPr><w:pStyle w:val=\"Heading1\"/></w:pPr><w:r><w:t>Maestro 실적보고 인계서</w:t></w:r></w:p>"
        f"<w:p><w:r><w:t>{paragraph_text}</w:t></w:r></w:p>"
        "</w:body></w:document>"
    )
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", doc_xml)
    return buf.getvalue()


def _build_minimal_pptx_bytes(slide_title: str, slide_bullet: str) -> bytes:
    buf = io.BytesIO()
    slide1_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        "<p:cSld><p:spTree>"
        f"<p:sp><p:txBody><a:p><a:r><a:t>{slide_title}</a:t></a:r></a:p></p:txBody></p:sp>"
        f"<p:sp><p:txBody><a:p><a:r><a:t>{slide_bullet}</a:t></a:r></a:p></p:txBody></p:sp>"
        "</p:spTree></p:cSld></p:sld>"
    )
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("ppt/slides/slide1.xml", slide1_xml)
    return buf.getvalue()


def test_collapsible_detailed_filter_and_active_color_badges(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, _ = _auth(store, "ceo")

    # 1. Default unfiltered state: compact search visible, detailed panel hidden, idle badge shown
    idle_resp = app.handle_request("GET", "/market/ds_dental_billing", headers=ceo_hdr)
    assert idle_resp.status == 200
    idle_html = idle_resp.body.decode("utf-8")
    assert 'data-action="toggle-adv-filter"' in idle_html
    assert 'data-adv-filter-panel="true" hidden' in idle_html
    assert "filter-idle-badge" in idle_html
    assert "전체 조회" in idle_html
    assert "filter-box--active" not in idle_html

    # 2. Filtered state: active orange/gold box class, active badge count, active reset button
    active_resp = app.handle_request(
        "GET",
        "/market/ds_dental_billing?q=RCP&entity_id=KR_TU_GANGNAM",
        headers=ceo_hdr,
    )
    assert active_resp.status == 200
    active_html = active_resp.body.decode("utf-8")
    assert "filter-box--active" in active_html
    assert "filter-active-badge" in active_html
    assert "● 필터 적용중 (2)" in active_html
    assert "btn--filter-on" in active_html
    assert "is-filtered-ctl" in active_html
    assert "btn--reset-active" in active_html


def test_google_drive_style_folder_inheritance_acl_and_sharing(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, ceo_csrf = _auth(store, "ceo")
    gn_hdr, gn_csrf = _auth(store, "gangnam_lead")

    # Owner creates root folder -> child folder -> uploads workbook
    r_root = _form_post(
        app,
        "/market/drive/folder",
        ceo_hdr,
        {"csrf_token": ceo_csrf, "name": "참조 자료함 (이전 직장)", "visibility": "restricted"},
    )
    assert r_root.status == 303
    root_fid = parse_qs(urlparse(r_root.headers["Location"]).query)["folder"][0]

    r_sub = _form_post(
        app,
        "/market/drive/folder",
        ceo_hdr,
        {"csrf_token": ceo_csrf, "parent_id": root_fid, "name": "200 (주)MHG IR", "visibility": "restricted"},
    )
    assert r_sub.status == 303
    sub_fid = parse_qs(urlparse(r_sub.headers["Location"]).query)["folder"][0]

    ctype, body = _multipart_body(
        {"csrf_token": ceo_csrf, "parent_id": sub_fid, "summary": "IR 참조 원본"},
        "drive_file",
        "204_투자사별_IR_현황.xlsx",
        _build_multisheet_xlsx_bytes(),
    )
    up_resp = app.handle_request("POST", "/market/drive/upload", headers={**ceo_hdr, "Content-Type": ctype}, body=body)
    assert up_resp.status == 303
    file_id = urlparse(up_resp.headers["Location"]).path.rsplit("/", 1)[-1]

    # Unshared user cannot see folder or open/export child file (neither in /market/drive nor /market)
    gn_list = app.handle_request("GET", "/market/drive", headers=gn_hdr)
    assert gn_list.status == 200
    assert "참조 자료함 (이전 직장)" not in gn_list.body.decode("utf-8")
    assert "204_투자사별_IR_현황.xlsx" not in app.handle_request("GET", "/market", headers=gn_hdr).body.decode("utf-8")
    assert app.handle_request("GET", f"/market/drive/{file_id}", headers=gn_hdr).status == 403
    assert app.handle_request("GET", f"/market/drive/{file_id}/export?format=xlsx", headers=gn_hdr).status == 403

    # Owner immediately sees nested file at /market/drive root AND under dedicated Reference category in /market
    ceo_drive_root = app.handle_request("GET", "/market/drive", headers=ceo_hdr).body.decode("utf-8")
    assert "204_투자사별_IR_현황.xlsx" in ceo_drive_root
    ceo_market_html = app.handle_request("GET", "/market", headers=ceo_hdr).body.decode("utf-8")
    assert "참조 자료함 (이전 직장 · Google Drive)" in ceo_market_html
    assert "204_투자사별_IR_현황.xlsx" in ceo_market_html

    # Owner shares ROOT folder with gangnam_lead as 'viewer' -> inherited down to child folder & file
    sh_view = _form_post(
        app,
        f"/market/drive/{root_fid}/share",
        ceo_hdr,
        {
            "csrf_token": ceo_csrf,
            "visibility": "restricted",
            "subject_type": "user",
            "subject_id": "gangnam_lead",
            "access_level": "viewer",
            "days": "30",
            "note": "IR 양식 열람 공유",
        },
    )
    assert sh_view.status == 303

    assert app.handle_request("GET", f"/market/drive/{file_id}", headers=gn_hdr).status == 200
    assert app.handle_request("GET", f"/market/drive/{file_id}/export?format=xlsx", headers=gn_hdr).status == 200

    # Viewer cannot save edits (403)
    deny_save = _form_post(
        app,
        f"/market/drive/{file_id}/save",
        gn_hdr,
        {
            "csrf_token": gn_csrf,
            "name": "무단수정.xlsx",
            "content_json": json.dumps({"sheets": [{"name": "개요", "rows": [["A", "B"]]}]}),
        },
    )
    assert deny_save.status == 403

    # Upgrade gangnam_lead on ROOT folder to 'editor' -> child file edit now succeeds
    sh_edit = _form_post(
        app,
        f"/market/drive/{root_fid}/share",
        ceo_hdr,
        {
            "csrf_token": ceo_csrf,
            "visibility": "restricted",
            "subject_type": "user",
            "subject_id": "gangnam_lead",
            "access_level": "editor",
            "days": "30",
        },
    )
    assert sh_edit.status == 303

    allow_save = _form_post(
        app,
        f"/market/drive/{file_id}/save",
        gn_hdr,
        {
            "csrf_token": gn_csrf,
            "name": "204_투자사별_IR_현황.xlsx",
            "change_note": "공동 편집 반영",
            "content_json": json.dumps(
                {"sheets": [{"name": "개요", "rows": [["폴더코드", "분류명"], ["100", "공동편집완료"]]}]}
            ),
        },
    )
    assert allow_save.status == 303

    # Revoke permission -> 403 again
    sh_rev = _form_post(
        app,
        f"/market/drive/{root_fid}/share",
        ceo_hdr,
        {
            "csrf_token": ceo_csrf,
            "revoke_subject_type": "user",
            "revoke_subject_id": "gangnam_lead",
        },
    )
    assert sh_rev.status == 303
    assert app.handle_request("GET", f"/market/drive/{file_id}", headers=gn_hdr).status == 403


def test_in_app_multisheet_xlsx_edit_export_restore_and_clone(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, ceo_csrf = _auth(store, "ceo")

    ctype, body = _multipart_body(
        {"csrf_token": ceo_csrf},
        "drive_file",
        "000_파일_아카이빙_체계.xlsx",
        _build_multisheet_xlsx_bytes(),
    )
    up = app.handle_request("POST", "/market/drive/upload", headers={**ceo_hdr, "Content-Type": ctype}, body=body)
    assert up.status == 303
    file_id = urlparse(up.headers["Location"]).path.rsplit("/", 1)[-1]

    # Open in-app: all 3 sheet tabs present, no external Google Drive redirect
    view1 = app.handle_request("GET", f"/market/drive/{file_id}", headers=ceo_hdr)
    assert view1.status == 200
    html1 = view1.body.decode("utf-8")
    assert 'data-wb-editor="true"' in html1
    assert "개요" in html1
    assert "190 지표정의서" in html1
    assert "204 투자사현황" in html1
    assert "drive.google.com" not in html1

    # Save v2 edit modifying cells & adding a row
    edited_payload = {
        "sheets": [
            {
                "name": "개요",
                "rows": [
                    ["폴더코드", "분류명", "보관원칙"],
                    ["100", "Maestro_KPI_개정", "2026년 신규 기준 반영"],
                    ["300", "회사소개서", "신규 행 추가"],
                ],
            },
            {
                "name": "190 지표정의서",
                "rows": [["지표명", "산식", "단위"], ["재진율", "재진 / 전체내원", "%"]],
            },
        ]
    }
    sv = _form_post(
        app,
        f"/market/drive/{file_id}/save",
        ceo_hdr,
        {
            "csrf_token": ceo_csrf,
            "name": "000_파일_아카이빙_체계_v2.xlsx",
            "change_note": "300번 폴더 행 추가 및 산식 보정",
            "content_json": json.dumps(edited_payload, ensure_ascii=False),
        },
    )
    assert sv.status == 303

    # Export as real .xlsx and verify modified sheets & cell values via openpyxl
    exp_xlsx = app.handle_request("GET", f"/market/drive/{file_id}/export?format=xlsx", headers=ceo_hdr)
    assert exp_xlsx.status == 200
    wb_out = openpyxl.load_workbook(io.BytesIO(exp_xlsx.body), data_only=True)
    assert wb_out.sheetnames == ["개요", "190 지표정의서"]
    assert wb_out["개요"]["B2"].value == "Maestro_KPI_개정"
    assert wb_out["개요"]["A3"].value == 300
    assert wb_out["190 지표정의서"]["A2"].value == "재진율"

    # Restore v1 original snapshot -> brings back all 3 original sheets & original cell values
    rst = _form_post(
        app,
        f"/market/drive/{file_id}/restore",
        ceo_hdr,
        {"csrf_token": ceo_csrf, "revision_id": f"rev_{file_id}_v1"},
    )
    assert rst.status == 303
    exp_restored = app.handle_request("GET", f"/market/drive/{file_id}/export?format=xlsx", headers=ceo_hdr)
    wb_rst = openpyxl.load_workbook(io.BytesIO(exp_restored.body), data_only=True)
    assert wb_rst.sheetnames == ["개요", "190 지표정의서", "204 투자사현황"]
    assert wb_rst["개요"]["B2"].value == "Maestro_KPI"

    # Clone file -> creates independent editable copy
    cln = _form_post(app, f"/market/drive/{file_id}/clone", ceo_hdr, {"csrf_token": ceo_csrf})
    assert cln.status == 303
    clone_id = urlparse(cln.headers["Location"]).path.rsplit("/", 1)[-1]
    assert clone_id != file_id
    clone_view = app.handle_request("GET", f"/market/drive/{clone_id}", headers=ceo_hdr)
    assert clone_view.status == 200
    assert "(사본)" in clone_view.body.decode("utf-8")


def test_docx_and_pptx_in_app_editors_and_phi_redaction(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, ceo_csrf = _auth(store, "ceo")

    # 1. DOCX upload & in-app edit with PHI auto-redaction
    ctype_d, body_d = _multipart_body(
        {"csrf_token": ceo_csrf},
        "drive_file",
        "Maestro_실적보고_인계서.docx",
        _build_minimal_docx_bytes("매월 5일 전 지점 KPI 마감 후 검증을 수행합니다."),
    )
    up_d = app.handle_request("POST", "/market/drive/upload", headers={**ceo_hdr, "Content-Type": ctype_d}, body=body_d)
    assert up_d.status == 303
    doc_id = urlparse(up_d.headers["Location"]).path.rsplit("/", 1)[-1]

    doc_view = app.handle_request("GET", f"/market/drive/{doc_id}", headers=ceo_hdr)
    assert doc_view.status == 200
    assert "Maestro 실적보고 인계서" in doc_view.body.decode("utf-8")
    assert 'data-tab-target="doc-edit"' in doc_view.body.decode("utf-8")

    sv_d = _form_post(
        app,
        f"/market/drive/{doc_id}/save",
        ceo_hdr,
        {
            "csrf_token": ceo_csrf,
            "editor_mode": "document",
            "name": "Maestro_실적보고_인계서.docx",
            "doc_body": "# 인계 요약\n담당 연락처 010-9988-7766 및 주민번호 900101-1234568 자동 마스킹 검증",
        },
    )
    assert sv_d.status == 303
    md_exp = app.handle_request("GET", f"/market/drive/{doc_id}/export?format=md", headers=ceo_hdr)
    assert md_exp.status == 200
    md_txt = md_exp.body.decode("utf-8")
    assert "010-9988-7766" not in md_txt
    assert "900101-1234568" not in md_txt
    assert "[REDACTED_PHI]" in md_txt

    # 2. PPTX upload & slide-by-slide editor save
    ctype_p, body_p = _multipart_body(
        {"csrf_token": ceo_csrf},
        "drive_file",
        "병원소개서_초안.pptx",
        _build_minimal_pptx_bytes("2026 전사 비전", "글로벌 MSO 표준화 로드맵"),
    )
    up_p = app.handle_request("POST", "/market/drive/upload", headers={**ceo_hdr, "Content-Type": ctype_p}, body=body_p)
    assert up_p.status == 303
    ppt_id = urlparse(up_p.headers["Location"]).path.rsplit("/", 1)[-1]

    ppt_view = app.handle_request("GET", f"/market/drive/{ppt_id}", headers=ceo_hdr)
    assert ppt_view.status == 200
    assert 'data-ppt-editor="true"' in ppt_view.body.decode("utf-8")
    assert "2026 전사 비전" in ppt_view.body.decode("utf-8")

    sv_p = _form_post(
        app,
        f"/market/drive/{ppt_id}/save",
        ceo_hdr,
        {
            "csrf_token": ceo_csrf,
            "name": "병원소개서_초안.pptx",
            "content_json": json.dumps(
                {
                    "slides": [
                        {"slide_no": 1, "title": "2026 전사 비전 (개정)", "body": "- 핵심 전략 수정 완료", "notes": "발표 2분"}
                    ]
                },
                ensure_ascii=False,
            ),
        },
    )
    assert sv_p.status == 303
    ppt_md = app.handle_request("GET", f"/market/drive/{ppt_id}/export?format=md", headers=ceo_hdr)
    assert "2026 전사 비전 (개정)" in ppt_md.body.decode("utf-8")


def test_custom_table_dataset_in_app_excel_grid_edit(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, ceo_csrf = _auth(store, "ceo")

    csv_raw = "과제명,상태,담당,목표월\n데이터마켓 고도화,진행 중,전략기획팀,2026-06\n".encode("utf-8")
    ctype, body = _multipart_body(
        {
            "csrf_token": ceo_csrf,
            "contract_id": "custom_table",
            "custom_title": "전략 과제 트래커",
            "category_code": "strategy_brand",
            "owner_dept_code": "strategy",
        },
        "data_file",
        "tasks.csv",
        csv_raw,
        mime_type="text/csv",
    )
    ing = app.handle_request("POST", "/market/collect/structured", headers={**ceo_hdr, "Content-Type": ctype}, body=body)
    assert ing.status == 303
    ds_id = urlparse(ing.headers["Location"]).path.rsplit("/", 1)[-1]

    ds_page = app.handle_request("GET", f"/market/{ds_id}", headers=ceo_hdr)
    assert ds_page.status == 200
    assert "엑셀형 직접 편집" in ds_page.body.decode("utf-8")

    save_rows = _form_post(
        app,
        f"/market/{ds_id}/rows/save",
        ceo_hdr,
        {
            "csrf_token": ceo_csrf,
            "content_json": json.dumps(
                {
                    "sheets": [
                        {
                            "name": "전략 과제 트래커",
                            "rows": [
                                ["과제명", "상태", "담당", "목표월"],
                                ["데이터마켓 고도화", "완료", "전략기획팀", "2026-06"],
                                ["인앱 엑셀 편집기 도입", "완료", "전략기획팀", "2026-07"],
                            ],
                        }
                    ]
                },
                ensure_ascii=False,
            ),
        },
    )
    assert save_rows.status == 303
    updated_page = app.handle_request("GET", f"/market/{ds_id}", headers=ceo_hdr)
    assert updated_page.status == 200
    assert "인앱 엑셀 편집기 도입" in updated_page.body.decode("utf-8")


def test_sqlite_and_postgres_schema_table_parity() -> None:
    table_re = re.compile(r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+([a-zA-Z0-9_]+)", re.IGNORECASE)
    sqlite_tables = set(table_re.findall(SCHEMA_SQL))
    pg_tables = set(table_re.findall(PG_SCHEMA_PATH.read_text(encoding="utf-8")))
    for required in ("archive_nodes", "archive_node_permissions", "archive_node_revisions"):
        assert required in sqlite_tables
        assert required in pg_tables
    assert sqlite_tables == pg_tables


def test_excel_merged_cells_visual_formatting_and_formula_roundtrip(tmp_path: Path) -> None:
    from openpyxl.styles import Alignment, Font, PatternFill  # type: ignore

    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, ceo_csrf = _auth(store, "ceo")

    # Build a rich .xlsx with merged header, dark fill, comma/percent formats, and cached formula results
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "시뮬레이터"
    ws["A1"] = "2026 손익 시뮬레이션 요약"
    ws.merge_cells("A1:C1")
    ws["A1"].font = Font(bold=True, color="FFFFFF")
    ws["A1"].fill = PatternFill("solid", fgColor="002060")
    ws["A1"].alignment = Alignment(horizontal="center")

    ws["A2"] = "항목"
    ws["B2"] = "금액"
    ws["C2"] = "비중"
    ws["A3"] = "매출"
    ws["B3"] = 1250000
    ws["B3"].number_format = "#,##0"
    ws["A4"] = "원가"
    ws["B4"] = 500000
    ws["B4"].number_format = "#,##0"
    ws["A5"] = "합계"
    ws["B5"] = "=SUM(B3:B4)"
    ws["B5"].number_format = "#,##0"
    ws["C4"] = "=B4/B3"
    ws["C4"].number_format = "0.0%"

    buf = io.BytesIO()
    wb.save(buf)

    ctype, body = _multipart_body(
        {"csrf_token": ceo_csrf},
        "drive_file",
        "손익_시뮬레이터_서식수식검증.xlsx",
        buf.getvalue(),
    )
    up = app.handle_request("POST", "/market/drive/upload", headers={**ceo_hdr, "Content-Type": ctype}, body=body)
    assert up.status == 303
    file_id = urlparse(up.headers["Location"]).path.rsplit("/", 1)[-1]

    view = app.handle_request("GET", f"/market/drive/{file_id}", headers=ceo_hdr)
    assert view.status == 200
    html_txt = view.body.decode("utf-8")
    assert 'colspan="3"' in html_txt
    assert "wb-st-bg-dark" in html_txt
    assert "wb-st-b" in html_txt
    assert "wb-cell--formula" in html_txt
    assert "1,250,000" in html_txt
    assert "=SUM(B3:B4)" in html_txt

    exp = app.handle_request("GET", f"/market/drive/{file_id}/export?format=xlsx", headers=ceo_hdr)
    assert exp.status == 200
    wb_exp = openpyxl.load_workbook(io.BytesIO(exp.body), data_only=False)
    ws_exp = wb_exp["시뮬레이터"]
    assert ws_exp["B5"].value == "=SUM(B3:B4)"
    assert ws_exp["C4"].value == "=B4/B3"
    assert any(str(rng) == "A1:C1" for rng in ws_exp.merged_cells.ranges)

