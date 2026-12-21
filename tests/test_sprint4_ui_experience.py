"""Sprint 4 UI/UX & visualization tests: Home Command Dashboard, Pure-SVG charts, What-If simulator, Archive upload, Strict CSP."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlencode

from apps.archive.search import search_archive
from apps.core.paths import AppPaths
from apps.core.phi_gate import scan_text_for_phi
from apps.db.seed import DEFAULT_DEMO_PASSWORD, DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
from apps.web.server import MoaWebApp
from harness.fixtures.synthetic_pack import _make_valid_rrn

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
    return set_cookie_val.split(";", 1)[0].split("=", 1)[1]


def _extract_csrf(html_text: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html_text)
    assert match is not None
    return match.group(1)


def _login_app(app: MoaWebApp, user_id: str, password: str = DEFAULT_DEMO_PASSWORD) -> str:
    payload = urlencode({"user_id": user_id, "password": password}).encode("utf-8")
    resp = app.handle_request("POST", "/login", body=payload)
    assert resp.status == 303
    return _extract_cookie_token(resp.headers["Set-Cookie"])


def test_executive_home_dashboard_rbac_and_svg_charts(tmp_path: Path) -> None:
    _, _, app = _setup_workspace(tmp_path)

    # CEO root (/) redirects to /market; legacy dashboard (/dashboard) shows MSO metrics + SVG charts
    ceo_tok = _login_app(app, "ceo")
    ceo_root = app.handle_request("GET", "/", headers={"Cookie": f"moa_session={ceo_tok}"})
    assert ceo_root.status == 302
    assert ceo_root.headers["Location"] == "/market"
    ceo_home = app.handle_request("GET", "/dashboard", headers={"Cookie": f"moa_session={ceo_tok}"})
    assert ceo_home.status == 200
    ceo_html = ceo_home.body.decode("utf-8")
    assert "exec-hero" in ceo_html
    assert "<svg " in ceo_html
    assert "MSO 연결 매출" in ceo_html
    assert "MOA-Mini에서 바로 할 수 있는 5가지 핵심 업무" in ceo_html
    assert scan_text_for_phi(ceo_html) == []

    # ClinicLead dashboard (/dashboard) shows KR_TU_GANGNAM only, zero MSO HQ or JP_TOKYO_01
    gn_tok = _login_app(app, "gangnam_lead")
    gn_home = app.handle_request("GET", "/dashboard", headers={"Cookie": f"moa_session={gn_tok}"})
    assert gn_home.status == 200
    gn_html = gn_home.body.decode("utf-8")
    assert "KR_TU_GANGNAM 순매출" in gn_html
    assert "MSO 연결 매출" not in gn_html
    assert "JP_TOKYO_01" not in gn_html
    assert "<svg " in gn_html

    # Investor / ExternalPartner redirected cleanly away from internal dashboard
    inv_tok = _login_app(app, "investor_vc")
    inv_home = app.handle_request("GET", "/", headers={"Cookie": f"moa_session={inv_tok}"})
    assert inv_home.status == 302
    assert inv_home.headers["Location"] == "/ir"

    partner_tok = _login_app(app, "partner_design")
    p_home = app.handle_request("GET", "/", headers={"Cookie": f"moa_session={partner_tok}"})
    assert p_home.status == 302
    assert p_home.headers["Location"] == "/archive"


def test_reports_tabs_whatif_simulator_and_svg_charts(tmp_path: Path) -> None:
    _, _, app = _setup_workspace(tmp_path)
    ceo_tok = _login_app(app, "ceo")

    rep_resp = app.handle_request("GET", "/reports", headers={"Cookie": f"moa_session={ceo_tok}"})
    assert rep_resp.status == 200
    rep_html = rep_resp.body.decode("utf-8")
    assert 'data-sim-root="true"' in rep_html
    assert 'data-feedback-tag="kpi_formula"' in rep_html
    assert 'data-copy-target="report-share-summary"' in rep_html
    assert 'data-tab-target="sim"' in rep_html
    assert "<svg " in rep_html
    assert 'style="' not in rep_html.lower()


def test_archive_web_upload_redacts_phi_and_indexes_fts(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_tok = _login_app(app, "ceo")
    ceo_cookie = {"Cookie": f"moa_session={ceo_tok}"}
    archive_page = app.handle_request("GET", "/archive", headers=ceo_cookie)
    csrf = _extract_csrf(archive_page.body.decode("utf-8"))

    rrn = _make_valid_rrn(5)
    up_resp = app.handle_request(
        "POST",
        "/archive/upload",
        headers=ceo_cookie,
        body=urlencode(
            {
                "csrf_token": csrf,
                "title": "강남점 5월 신규 상담 메모",
                "sensitivity": "L2_ENTITY_RESTRICTED",
                "body": f"상담 핵심 정리. 환자 주민번호 {rrn} 및 전화 010-0000-2222 제외 필수.",
            }
        ).encode("utf-8"),
    )
    assert up_resp.status == 303
    assert up_resp.headers["Location"] == "/archive?uploaded=1"

    ceo_user = store.get_user_principal("ceo")
    assert ceo_user is not None
    hits = search_archive(store, ceo_user, "신규 상담 메모")
    assert len(hits) == 1
    assert "[REDACTED_PHI]" in hits[0]["summary"]
    assert rrn not in hits[0]["summary"]
    assert scan_text_for_phi(hits[0]["summary"]) == []

    # External users blocked from uploading
    inv_tok = _login_app(app, "investor_vc")
    inv_page = app.handle_request("GET", "/ir", headers={"Cookie": f"moa_session={inv_tok}"})
    inv_csrf = _extract_csrf(inv_page.body.decode("utf-8"))
    inv_up = app.handle_request(
        "POST",
        "/archive/upload",
        headers={"Cookie": f"moa_session={inv_tok}"},
        body=urlencode({"csrf_token": inv_csrf, "title": "x", "body": "y"}).encode("utf-8"),
    )
    assert inv_up.status == 403


def test_strict_csp_no_inline_style_across_all_views(tmp_path: Path) -> None:
    _, _, app = _setup_workspace(tmp_path)

    for public_route in ("/login", "/invite"):
        r = app.handle_request("GET", public_route)
        assert r.status == 200
        text = r.body.decode("utf-8")
        assert 'style="' not in text.lower()
        assert "default-src 'self'" in r.headers["Content-Security-Policy"]

    ceo_tok = _login_app(app, "ceo")
    hdrs = {"Cookie": f"moa_session={ceo_tok}"}
    for route in ("/dashboard", "/market", "/market/drive", "/archive", "/reports", "/evolve", "/messenger", "/ir"):
        r = app.handle_request("GET", route, headers=hdrs)
        assert r.status == 200
        text = r.body.decode("utf-8")
        assert 'style="' not in text.lower(), f"Inline style attribute found on {route}"
        assert "<script>" not in text.lower(), f"Inline script found on {route}"
        assert "default-src 'self'" in r.headers["Content-Security-Policy"]


def test_archive_document_detail_read_download_and_rbac(tmp_path: Path) -> None:
    _, _, app = _setup_workspace(tmp_path)

    # 1. CEO reads & downloads L2 Gangnam doc; L1 doc blocked until /reauth
    ceo_tok = _login_app(app, "ceo")
    ceo_cookie = {"Cookie": f"moa_session={ceo_tok}"}
    detail_ok = app.handle_request("GET", "/archive/doc_daou_gangnam_01", headers=ceo_cookie)
    assert detail_ok.status == 200
    detail_html = detail_ok.body.decode("utf-8")
    assert "강남점 4월 기공소 정산 내역" in detail_html
    assert "[REDACTED_PHI]" in detail_html
    assert 'style="' not in detail_html.lower()
    assert scan_text_for_phi(detail_html) == []

    dl_ok = app.handle_request("GET", "/archive/doc_daou_gangnam_01/download", headers=ceo_cookie)
    assert dl_ok.status == 200
    assert dl_ok.content_type.startswith("text/markdown")
    assert "attachment;" in dl_ok.headers["Content-Disposition"]

    # L1 confidential doc blocked before step-up reauth
    l1_stale = app.handle_request("GET", "/archive/doc_kakao_exec_01", headers=ceo_cookie)
    assert l1_stale.status == 404

    csrf = _extract_csrf(detail_html)
    reauth = app.handle_request(
        "POST",
        "/reauth",
        headers=ceo_cookie,
        body=urlencode({"csrf_token": csrf, "password": DEFAULT_DEMO_PASSWORD, "next": "/archive"}).encode("utf-8"),
    )
    assert reauth.status == 303
    l1_fresh = app.handle_request("GET", "/archive/doc_kakao_exec_01", headers=ceo_cookie)
    assert l1_fresh.status == 200

    # 2. ClinicLead reads own Gangnam doc, blocked from JP_TOKYO_01 & L1
    gn_tok = _login_app(app, "gangnam_lead")
    gn_cookie = {"Cookie": f"moa_session={gn_tok}"}
    assert app.handle_request("GET", "/archive/doc_daou_gangnam_01", headers=gn_cookie).status == 200
    assert app.handle_request("GET", "/archive/doc_jandi_tokyo_01", headers=gn_cookie).status == 404
    assert app.handle_request("GET", "/archive/doc_kakao_exec_01", headers=gn_cookie).status == 404

    # 3. Investor reads ONLY locked IR doc
    inv_tok = _login_app(app, "investor_vc")
    inv_cookie = {"Cookie": f"moa_session={inv_tok}"}
    assert app.handle_request("GET", "/archive/doc_ir_published_01", headers=inv_cookie).status == 200
    assert app.handle_request("GET", "/archive/doc_ir_draft_02", headers=inv_cookie).status == 404
    assert app.handle_request("GET", "/archive/doc_daou_gangnam_01", headers=inv_cookie).status == 404
