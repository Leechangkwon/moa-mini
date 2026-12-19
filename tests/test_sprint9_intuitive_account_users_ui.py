"""Sprint 9: Concept A (Notion/Linear Settings Shell + Slide-Over Drawers) on /account and /users."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlencode

from apps.core.paths import AppPaths
from apps.db.seed import DEFAULT_DEMO_PASSWORD, DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
from apps.web.server import STRICT_CSP, MoaWebApp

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
    resp = app.handle_request("POST", "/login", body=urlencode({"user_id": user_id, "password": password}).encode("utf-8"))
    assert resp.status == 303
    return _extract_cookie_token(resp.headers["Set-Cookie"])


def test_concept_a_account_settings_drawer_and_users_directory(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    adm_tok = _login_app(app, "admin")
    adm_hdr = {"Cookie": f"moa_session={adm_tok}"}

    # 1. Empty state /account renders Concept A shell + sidebar + 3 tabs + slide-over wizard drawer
    acc_resp = app.handle_request("GET", "/account", headers=adm_hdr)
    assert acc_resp.status == 200
    assert acc_resp.headers["Content-Security-Policy"] == STRICT_CSP
    acc_html = acc_resp.body.decode("utf-8")
    assert 'style="' not in acc_html.lower()
    assert "settings-shell" in acc_html
    assert "settings-sidebar" in acc_html
    assert "settings-list" in acc_html
    assert "0 / 6개 연결됨" in acc_html
    assert 'class="moa-drawer" id="connect-wizard-dialog"' in acc_html
    assert 'data-wiz-panel="1"' in acc_html
    assert 'data-wiz-panel="2"' in acc_html
    assert 'data-wiz-panel="3"' in acc_html
    assert 'data-tab-target="hub"' in acc_html
    assert 'data-tab-target="profile"' in acc_html
    assert 'data-tab-target="security"' in acc_html

    # Check ?tab=profile query sets active tab properly
    prof_html = app.handle_request("GET", "/account?tab=profile", headers=adm_hdr).body.decode("utf-8")
    assert 'data-tab-target="profile" aria-selected="true"' in prof_html

    csrf = _extract_csrf(acc_html)

    # 2. Add a Notion & a Telegram connection -> Concept A shows connected rows + slide-over manage drawers
    for prov, label, sec in (
        ("notion", "전략기획 노션", "ntn_secret_1234567890"),
        ("telegram", "강남 운영 텔레그램", "123456:AAFakeTgSecret9999"),
    ):
        r = app.handle_request(
            "POST",
            "/account/connections",
            headers=adm_hdr,
            body=urlencode(
                {
                    "csrf_token": csrf,
                    "provider": prov,
                    "connection_label": label,
                    "dept_code": "strategy",
                    "account_hint": f"{prov}@example.invalid",
                    "secret_value": sec,
                }
            ).encode("utf-8"),
        )
        assert r.status == 303

    acc_after = app.handle_request("GET", "/account", headers=adm_hdr).body.decode("utf-8")
    assert "2 / 6개 연결됨" in acc_after
    assert "● 연결됨" in acc_after
    assert "미연동" in acc_after
    assert 'id="manage-drawer-notion"' in acc_after
    assert 'id="manage-drawer-telegram"' in acc_after
    assert 'data-dialog-open="manage-drawer-notion"' in acc_after
    assert 'data-dialog-open="manage-drawer-telegram"' in acc_after

    # 3. Store record exposes distinct connected_providers for /users directory
    admin_rec = store.get_user_record("admin")
    assert admin_rec is not None
    assert admin_rec["connection_count"] == 2
    assert admin_rec["connected_providers"] == ["notion", "telegram"]

    # 4. /users renders Concept A shared sidebar + clean member rows + slide-over drawers
    users_resp = app.handle_request("GET", "/users", headers=adm_hdr)
    assert users_resp.status == 200
    users_html = users_resp.body.decode("utf-8")
    assert 'style="' not in users_html.lower()
    assert "settings-shell" in users_html
    assert "settings-sidebar" in users_html
    assert 'data-user-row="true"' in users_html
    assert 'data-user-search="true"' in users_html
    assert 'data-user-filter="connected"' in users_html
    assert 'class="moa-drawer" id="create-user-dialog"' in users_html
    assert 'class="moa-drawer" id="invite-user-dialog"' in users_html
    assert 'class="moa-drawer" id="user-edit-dialog-admin"' in users_html
    assert "Notion 연동" in users_html
    assert "Telegram 연동" in users_html
    assert "총 2건" in users_html
