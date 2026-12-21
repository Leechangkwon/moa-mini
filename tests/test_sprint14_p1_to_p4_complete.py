"""Sprint 14 TDD suite: P1-P4 completion (XLSM macro-strip, legacy preview/convert, native dialog, windowing CSS, inbox sync, dept auto-folder, multi-metric inference, live /reports<->/ir)."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import openpyxl
from apps.core.authz import Role
from apps.core.paths import AppPaths
from apps.db.seed import DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
from apps.market.drive_vault import get_archive_node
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


def _form_post(app: MoaWebApp, path: str, headers: dict[str, str], fields: dict[str, str]):
    hdrs = {**headers, "Content-Type": "application/x-www-form-urlencoded"}
    return app.handle_request("POST", path, headers=hdrs, body=urlencode(fields).encode("utf-8"))


def _multipart_post(
    app: MoaWebApp,
    path: str,
    headers: dict[str, str],
    fields: dict[str, str],
    files: list[tuple[str, str, bytes, str]],
):
    boundary = "----MoaSprint14Boundary778899"
    parts: list[bytes] = []
    for k, v in fields.items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8")
        )
    for field_name, filename, content, mime_type in files:
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
                f"Content-Type: {mime_type}\r\n\r\n"
            ).encode("utf-8")
            + content
            + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    hdrs = {**headers, "Content-Type": f"multipart/form-data; boundary={boundary}"}
    return app.handle_request("POST", path, headers=hdrs, body=b"".join(parts))


def _make_xlsx_bytes(rows: list[list[object]], sheet_title: str = "Sheet1") -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_title
    for r in rows:
        ws.append(list(r))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_p1_xlsm_macro_strip_legacy_convert_and_zero_prompt_windowing(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, ceo_csrf = _auth(store, "ceo")

    # 1. Synthetic .xlsm (valid .xlsx + xl/vbaProject.bin inside zip)
    base_xlsx = _make_xlsx_bytes(
        [["병원명", "지점명", "FY2024", "FY2025", "성장률"], ["리팅", "서울", 18236, 21500, "17.9%"]],
        sheet_title="대시보드",
    )
    xlsm_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base_xlsx), "r") as zin, zipfile.ZipFile(xlsm_buf, "w") as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("xl/vbaProject.bin", b"FAKE_VBA_MACRO_PAYLOAD")

    up_xlsm = _multipart_post(
        app,
        "/market/drive/upload",
        ceo_hdr,
        {"csrf_token": ceo_csrf, "visibility": "restricted"},
        [("drive_file", "인건비_대시보드.xlsm", xlsm_buf.getvalue(), "application/vnd.ms-excel.sheet.macroEnabled.12")],
    )
    assert up_xlsm.status == 303
    loc_xlsm = up_xlsm.headers["Location"]
    nid_xlsm = loc_xlsm.split("/market/drive/")[1].split("?")[0]
    node_xlsm = get_archive_node(store, nid_xlsm, include_content=True)
    assert node_xlsm is not None
    assert node_xlsm["node_kind"] == "workbook"
    assert node_xlsm["content"]["sheets"][0]["rows"][1][0] == "리팅"

    # Exported .xlsx must not contain vbaProject.bin
    exp_resp = app.handle_request("GET", f"/market/drive/{nid_xlsm}/export?format=xlsx", headers=ceo_hdr)
    assert exp_resp.status == 200
    with zipfile.ZipFile(io.BytesIO(exp_resp.body), "r") as zexp:
        assert all("vbaproject.bin" not in n.lower() for n in zexp.namelist())

    # Workbook editor page must expose native <dialog> for sheet add/rename (zero window.prompt)
    ed_resp = app.handle_request("GET", f"/market/drive/{nid_xlsm}", headers=ceo_hdr)
    assert ed_resp.status == 200
    ed_html = ed_resp.body.decode("utf-8")
    assert 'data-wb-sheet-dialog="true"' in ed_html

    tokens_css = (WEB_DIR / "assets" / "tokens.css").read_text(encoding="utf-8")
    assert ".wb-sp-1024" in tokens_css
    for js_file in (WEB_DIR / "assets").glob("*.js"):
        assert "window.prompt" not in js_file.read_text(encoding="utf-8")

    # 2. Legacy .svg binary preview extraction & 1-click convert-md
    svg_bytes = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        "<title>제로네이트 거점 분포도</title><text>강남 본점 · 부산점</text></svg>"
    ).encode("utf-8")
    up_svg = _multipart_post(
        app,
        "/market/drive/upload",
        ceo_hdr,
        {"csrf_token": ceo_csrf, "visibility": "restricted"},
        [("drive_file", "branch_map.svg", svg_bytes, "image/svg+xml")],
    )
    assert up_svg.status == 303
    nid_svg = up_svg.headers["Location"].split("/market/drive/")[1].split("?")[0]
    node_svg = get_archive_node(store, nid_svg, include_content=True)
    assert node_svg is not None
    assert node_svg["node_kind"] == "binary"
    assert "제로네이트 거점 분포도" in str(node_svg["content"].get("preview_text") or "")

    conv_resp = _form_post(app, f"/market/drive/{nid_svg}/convert-md", ceo_hdr, {"csrf_token": ceo_csrf})
    assert conv_resp.status == 303
    new_doc_id = conv_resp.headers["Location"].split("/market/drive/")[1].split("?")[0]
    doc_node = get_archive_node(store, new_doc_id, include_content=True)
    assert doc_node is not None
    assert doc_node["node_kind"] == "document"
    assert "강남 본점" in str(doc_node["content"].get("body") or "")


def test_p2_inbox_incremental_sync_and_dept_auto_folder(tmp_path: Path) -> None:
    store, paths, app = _setup_workspace(tmp_path)
    ceo_hdr, ceo_csrf = _auth(store, "ceo")

    # 1. Drop a file in inbox_drop and run incremental sync twice
    drop_dir = paths.data_root / "inbox_drop"
    drop_dir.mkdir(parents=True, exist_ok=True)
    (drop_dir / "전략메모_2026Q2.md").write_text("# 2026 Q2 전략\n\n강남점 상담 동의율 목표 75%\n", encoding="utf-8")

    sync1 = _form_post(app, "/collector/sync-all", ceo_hdr, {"csrf_token": ceo_csrf, "next": "/market/collect"})
    assert sync1.status == 303
    q1 = parse_qs(urlparse(sync1.headers["Location"]).query)
    assert int(q1["synced_cnt"][0]) >= 1

    sync2 = _form_post(app, "/collector/sync-all", ceo_hdr, {"csrf_token": ceo_csrf, "next": "/market/collect"})
    assert sync2.status == 303
    q2 = parse_qs(urlparse(sync2.headers["Location"]).query)
    assert int(q2["skipped_cnt"][0]) >= 1

    # 2. Creating a user with dept_code provisions fld_dept_{dept_code}
    cu_resp = _form_post(
        app,
        "/users/create",
        ceo_hdr,
        {
            "csrf_token": ceo_csrf,
            "user_id": "planner01",
            "display_name": "전략기획 신규",
            "role": Role.HQ_MANAGER.value,
            "password": "TempPass!2026Strong",
            "dept_code": "strategy",
            "allowed_entities": "*",
            "allowed_domains": "*",
            "auto_dept_folder": "1",
        },
    )
    assert cu_resp.status == 303
    dept_fld = get_archive_node(store, "fld_dept_strategy", include_content=False)
    assert dept_fld is not None
    assert dept_fld["node_kind"] == "folder"
    assert dept_fld["visibility"] == "department"


def test_p3_multi_metric_inference_and_live_reports_ir_links(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, ceo_csrf = _auth(store, "ceo")

    # 1. Upload & promote multi-metric workbook sheet
    wb_bytes = _make_xlsx_bytes(
        [
            ["병원명", "지점명", "FY2024", "FY2025", "성장률"],
            ["리팅", "서울", "18,236", "21,500", "17.9%"],
            ["플란", "부평", "6,487", "8,920", "37.5%"],
            ["다이트", "강남", "15,285", "19,100", "25.0%"],
        ],
        sheet_title="KPI요약",
    )
    up_wb = _multipart_post(
        app,
        "/market/drive/upload",
        ceo_hdr,
        {"csrf_token": ceo_csrf, "visibility": "restricted"},
        [("drive_file", "병원별_다중KPI.xlsx", wb_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")],
    )
    assert up_wb.status == 303
    nid_wb = up_wb.headers["Location"].split("/market/drive/")[1].split("?")[0]

    promo = _form_post(
        app,
        f"/market/drive/{nid_wb}/promote-sheet",
        ceo_hdr,
        {
            "csrf_token": ceo_csrf,
            "sheet_idx": "0",
            "header_row": "1",
            "custom_title": "병원별 다중 KPI 요약",
        },
    )
    assert promo.status == 303
    ds_id = promo.headers["Location"].split("/market/")[1].split("?")[0]

    # Query with ?metric=FY2025 and verify multi-metric table & selected metric
    exp_resp = app.handle_request("GET", f"/market/{ds_id}?metric=FY2025", headers=ceo_hdr)
    assert exp_resp.status == 200
    exp_html = exp_resp.body.decode("utf-8")
    assert "다중 수치 지표 자동 요약" in exp_html
    assert "FY2025" in exp_html
    assert "성장률" in exp_html
    assert "병원명별 FY2025 합계" in exp_html

    # 2. Live /reports/refresh & /reports <-> /ir cross-links while preserving G1 /market constraint
    ref_resp = _form_post(app, "/reports/refresh", ceo_hdr, {"csrf_token": ceo_csrf})
    assert ref_resp.status == 303
    assert ref_resp.headers["Location"] == "/reports?refreshed=1"

    rpt_resp = app.handle_request("GET", "/reports?refreshed=1", headers=ceo_hdr)
    assert rpt_resp.status == 200
    rpt_html = rpt_resp.body.decode("utf-8")
    assert "데이터 마켓 발행 정형 테이블 요약" in rpt_html
    assert "병원별 다중 KPI 요약" in rpt_html
    assert 'href="/ir"' in rpt_html

    ir_resp = app.handle_request("GET", "/ir", headers=ceo_hdr)
    assert ir_resp.status == 200
    ir_html = ir_resp.body.decode("utf-8")
    assert 'href="/reports"' in ir_html

    mkt_resp = app.handle_request("GET", "/market", headers=ceo_hdr)
    assert mkt_resp.status == 200
    mkt_html = mkt_resp.body.decode("utf-8")
    assert 'href="/ir"' in mkt_html
    assert 'href="/reports"' not in mkt_html
