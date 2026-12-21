"""Sprint 13 TDD suite: 100dvh Workbench App Shell, Zero-Reload Save, Quick Peek, Sheet Search Index & Sheet Promotion."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

from apps.core.paths import AppPaths
from apps.db.seed import DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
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


def test_100dvh_app_shell_compact_topbar_and_sibling_switcher(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, ceo_csrf = _auth(store, "ceo")

    fld = _form_post(app, "/market/drive/folder", ceo_hdr, {"csrf_token": ceo_csrf, "name": "100 기획실", "visibility": "restricted"})
    assert fld.status == 303
    fid = parse_qs(urlparse(fld.headers["Location"]).query)["folder"][0]

    wb1 = _form_post(app, "/market/drive/create", ceo_hdr, {"csrf_token": ceo_csrf, "parent_id": fid, "kind": "workbook", "name": "기준파일"})
    wb2 = _form_post(app, "/market/drive/create", ceo_hdr, {"csrf_token": ceo_csrf, "parent_id": fid, "kind": "workbook", "name": "형제파일_비교용"})
    assert wb1.status == 303 and wb2.status == 303
    nid1 = urlparse(wb1.headers["Location"]).path.rsplit("/", 1)[-1]

    ed = app.handle_request("GET", f"/market/drive/{nid1}", headers=ceo_hdr)
    assert ed.status == 200
    html_txt = ed.body.decode("utf-8")
    assert 'class="moa-app-body"' in html_txt
    assert "wb-app-topbar" in html_txt
    assert "wb-command-strip" in html_txt
    assert 'data-action="toggle-editor-files"' in html_txt
    assert 'data-action="toggle-data-util"' in html_txt
    assert 'data-wb-action="autofit-cols"' in html_txt
    assert "형제파일_비교용.xlsx" in html_txt


def test_zero_reload_json_save_and_version_conflict_json(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, ceo_csrf = _auth(store, "ceo")

    cr = _form_post(app, "/market/drive/create", ceo_hdr, {"csrf_token": ceo_csrf, "kind": "workbook", "name": "무리로드_저장"})
    assert cr.status == 303
    nid = urlparse(cr.headers["Location"]).path.rsplit("/", 1)[-1]

    payload = {"sheets": [{"name": "손익요약", "rows": [["구분", "매출"], ["강남", "12000"]]}]}
    save_ok = _form_post(
        app,
        f"/market/drive/{nid}/save",
        {**ceo_hdr, "Accept": "application/json"},
        {
            "csrf_token": ceo_csrf,
            "base_version": "1",
            "name": "무리로드_저장_v2.xlsx",
            "content_json": json.dumps(payload, ensure_ascii=False),
        },
    )
    assert save_ok.status == 200
    res_json = json.loads(save_ok.body.decode("utf-8"))
    assert res_json["ok"] is True
    assert res_json["version_no"] == 2
    assert res_json["name"] == "무리로드_저장_v2.xlsx"

    # Stale base_version returns 409 JSON without crashing
    save_conflict = _form_post(
        app,
        f"/market/drive/{nid}/save",
        {**ceo_hdr, "Accept": "application/json"},
        {
            "csrf_token": ceo_csrf,
            "base_version": "1",
            "name": "무리로드_저장_v2.xlsx",
            "content_json": json.dumps(payload, ensure_ascii=False),
        },
    )
    assert save_conflict.status == 409
    assert json.loads(save_conflict.body.decode("utf-8"))["error"] == "version_conflict"


def test_quick_peek_api_and_3d_acl_isolation(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, ceo_csrf = _auth(store, "ceo")
    gn_hdr, _ = _auth(store, "gangnam_lead")

    cr = _form_post(app, "/market/drive/create", ceo_hdr, {"csrf_token": ceo_csrf, "kind": "workbook", "name": "비공개_프리뷰"})
    nid = urlparse(cr.headers["Location"]).path.rsplit("/", 1)[-1]

    _form_post(
        app,
        f"/market/drive/{nid}/save",
        {**ceo_hdr, "Accept": "application/json"},
        {
            "csrf_token": ceo_csrf,
            "base_version": "1",
            "name": "비공개_프리뷰.xlsx",
            "content_json": json.dumps({"sheets": [{"name": "Liting_KPI", "rows": [["지점", "매출"], ["서울", "500"]]}]}),
        },
    )

    peek_owner = app.handle_request("GET", f"/api/drive/{nid}/peek", headers=ceo_hdr)
    assert peek_owner.status == 200
    pdata = json.loads(peek_owner.body.decode("utf-8"))
    assert pdata["sheet_names"] == ["Liting_KPI"]
    assert pdata["preview_rows"][0] == ["지점", "매출"]

    # Unshared user is denied 403
    assert app.handle_request("GET", f"/api/drive/{nid}/peek", headers=gn_hdr).status == 403


def test_sheet_name_and_column_header_deep_search_across_drive_and_market(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, ceo_csrf = _auth(store, "ceo")

    cr = _form_post(app, "/market/drive/create", ceo_hdr, {"csrf_token": ceo_csrf, "kind": "workbook", "name": "2026_월간보고"})
    nid = urlparse(cr.headers["Location"]).path.rsplit("/", 1)[-1]

    _form_post(
        app,
        f"/market/drive/{nid}/save",
        {**ceo_hdr, "Accept": "application/json"},
        {
            "csrf_token": ceo_csrf,
            "base_version": "1",
            "name": "2026_월간보고.xlsx",
            "content_json": json.dumps(
                {
                    "sheets": [
                        {"name": "Brand_Liting_Special", "rows": [["유니크컬럼_EBITDA마진율", "비고"], ["32.5%", "정상"]]}
                    ]
                },
                ensure_ascii=False,
            ),
        },
    )

    # Search by internal sheet name on /market/drive
    drv_hit = app.handle_request("GET", "/market/drive?q=Brand_Liting_Special", headers=ceo_hdr)
    assert drv_hit.status == 200
    drv_html = drv_hit.body.decode("utf-8")
    assert "2026_월간보고.xlsx" in drv_html
    assert "Brand_Liting_Special" in drv_html

    # Search by internal column header on /market
    mkt_hit = app.handle_request("GET", "/market?q=유니크컬럼_EBITDA마진율", headers=ceo_hdr)
    assert mkt_hit.status == 200
    assert "2026_월간보고.xlsx" in mkt_hit.body.decode("utf-8")


def test_pin_recent_workbench_strip_and_promote_sheet_to_market_dataset(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, ceo_csrf = _auth(store, "ceo")

    cr = _form_post(app, "/market/drive/create", ceo_hdr, {"csrf_token": ceo_csrf, "kind": "workbook", "name": "지점별_목표달성"})
    nid = urlparse(cr.headers["Location"]).path.rsplit("/", 1)[-1]

    _form_post(
        app,
        f"/market/drive/{nid}/save",
        {**ceo_hdr, "Accept": "application/json"},
        {
            "csrf_token": ceo_csrf,
            "base_version": "1",
            "name": "지점별_목표달성.xlsx",
            "content_json": json.dumps(
                {
                    "sheets": [
                        {"name": "요약", "rows": [["지점명", "목표매출", "달성률"], ["강남점", "500000000", "108%"], ["부산점", "320000000", "96%"]]}
                    ]
                },
                ensure_ascii=False,
            ),
        },
    )

    # Pin file and open file (records recent)
    pin_res = _form_post(app, f"/market/drive/{nid}/pin", {**ceo_hdr, "Accept": "application/json"}, {"csrf_token": ceo_csrf})
    assert pin_res.status == 200
    assert json.loads(pin_res.body.decode("utf-8"))["pinned"] is True
    assert app.handle_request("GET", f"/market/drive/{nid}", headers=ceo_hdr).status == 200

    mkt_home = app.handle_request("GET", "/market", headers=ceo_hdr)
    assert mkt_home.status == 200
    mkt_html = mkt_home.body.decode("utf-8")
    assert "workbench-strip" in mkt_html
    assert "지점별_목표달성.xlsx" in mkt_html

    # Promote sheet to Data Market structured dataset
    prom = _form_post(
        app,
        f"/market/drive/{nid}/promote-sheet",
        {**ceo_hdr, "Accept": "application/json"},
        {"csrf_token": ceo_csrf, "sheet_idx": "0", "header_row": "1", "custom_title": "지점별_목표달성_마켓발행"},
    )
    assert prom.status == 200
    prom_json = json.loads(prom.body.decode("utf-8"))
    assert prom_json["ok"] is True
    ds_id = prom_json["dataset_id"]

    ds_view = app.handle_request("GET", f"/market/{ds_id}", headers=ceo_hdr)
    assert ds_view.status == 200
    ds_html = ds_view.body.decode("utf-8")
    assert "지점별_목표달성_마켓발행" in ds_html
    assert "강남점" in ds_html


def test_zero_cls_locked_bottom_dock_and_action_stability_markers(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, ceo_csrf = _auth(store, "ceo")

    cr = _form_post(app, "/market/drive/create", ceo_hdr, {"csrf_token": ceo_csrf, "kind": "workbook", "name": "무흔들림_하단도크"})
    nid = urlparse(cr.headers["Location"]).path.rsplit("/", 1)[-1]

    ed = app.handle_request("GET", f"/market/drive/{nid}", headers=ceo_hdr)
    assert ed.status == 200
    html_txt = ed.body.decode("utf-8")
    for marker in (
        'class="wb-bottom-left"',
        "action-menu--up",
        'data-wb-sheet-jump-list="true"',
        'data-wb-tab-scroll="prev"',
        'data-wb-tab-scroll="next"',
        "wb-status-dock",
        "셀 A1 · 시트 1/",
        'data-preserve-label="true"',
    ):
        assert marker in html_txt

    tokens_css = Path(__file__).resolve().parents[1].joinpath("web", "assets", "tokens.css").read_text(encoding="utf-8")
    assert ".wb-status-dock" in tokens_css
    assert ".action-menu--up" in tokens_css
    assert "--rng-t: inset 0 2px 0 0 var(--accent);" in tokens_css
    assert ".wb-cell--range-top {\n  border-top: 2px solid var(--accent);" not in tokens_css
