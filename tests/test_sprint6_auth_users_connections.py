"""Sprint 6 Auth re-implementation, User/Dept Management (/users), and Per-User Connections (/account)."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from urllib.parse import urlencode

from apps.connectors.user_connections import list_user_connections, load_connection_secret
from apps.core.paths import AppPaths
from apps.core.phi_gate import scan_text_for_phi
from apps.db.seed import DEFAULT_DEMO_PASSWORD, DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
from apps.web.server import STRICT_CSP, MoaWebApp

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONTRACTS_DIR = PROJECT_ROOT / "contracts"
WEB_DIR = PROJECT_ROOT / "web"


def _setup_workspace(tmp_path: Path, *, notion_transport=None) -> tuple[DatabaseStore, AppPaths, MoaWebApp]:
    paths = AppPaths.from_env({"MOA_DATA_ROOT": str(tmp_path / "moa_data")})
    store = DatabaseStore(paths.storage_dir / "moa_mini.db")
    seed_demo_workspace(store, paths, CONTRACTS_DIR, phi_salt=DEFAULT_DEMO_SALT)
    app = MoaWebApp(
        store=store,
        paths=paths,
        contracts_dir=CONTRACTS_DIR,
        web_dir=WEB_DIR,
        notion_transport=notion_transport,
    )
    return store, paths, app


def _extract_cookie_token(set_cookie_val: str) -> str:
    return set_cookie_val.split(";", 1)[0].split("=", 1)[1]


def _extract_csrf(html_text: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html_text)
    assert match is not None
    return match.group(1)


def _login_app(app: MoaWebApp, user_id: str, password: str = DEFAULT_DEMO_PASSWORD, next_path: str = "") -> str:
    data = {"user_id": user_id, "password": password}
    if next_path:
        data["next"] = next_path
    resp = app.handle_request("POST", "/login", body=urlencode(data).encode("utf-8"))
    assert resp.status == 303
    return _extract_cookie_token(resp.headers["Set-Cookie"])


def test_clean_login_no_demo_presets_next_redirect_and_lockout(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)

    login_get = app.handle_request("GET", "/login?next=/account")
    assert login_get.status == 200
    assert login_get.headers["Content-Security-Policy"] == STRICT_CSP
    login_html = login_get.body.decode("utf-8")
    assert "data-demo-user" not in login_html
    assert DEFAULT_DEMO_PASSWORD not in login_html
    assert 'style="' not in login_html.lower()
    assert 'name="next" value="/account"' in login_html

    app_js = (WEB_DIR / "assets" / "app.js").read_text(encoding="utf-8")
    assert DEFAULT_DEMO_PASSWORD not in app_js
    assert "initDemoPresets" not in app_js

    # Login with next=/account redirects cleanly and updates last_login_at
    tok = _login_app(app, "ceo", next_path="/account")
    assert tok
    rec = store.get_user_record("ceo")
    assert rec is not None and rec["last_login_at"] is not None

    # Open redirect attempt in next must be ignored safely
    evil_resp = app.handle_request(
        "POST",
        "/login",
        body=urlencode({"user_id": "ceo", "password": DEFAULT_DEMO_PASSWORD, "next": "https://evil.example/"}).encode("utf-8"),
    )
    assert evil_resp.status == 303
    assert evil_resp.headers["Location"] == "/market"


def test_user_management_rbac_provisioning_reset_and_self_password(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)

    # Non-admins denied /users
    for uid in ("hq_ops", "gangnam_lead", "staff_gn", "investor_vc", "partner_design"):
        tok = _login_app(app, uid)
        r = app.handle_request("GET", "/users", headers={"Cookie": f"moa_session={tok}"})
        assert r.status == 403

    # Admin accesses /users & creates real user lee_strategy
    adm_tok = _login_app(app, "admin")
    adm_hdr = {"Cookie": f"moa_session={adm_tok}"}
    users_get = app.handle_request("GET", "/users", headers=adm_hdr)
    assert users_get.status == 200
    u_html = users_get.body.decode("utf-8")
    assert 'style="' not in u_html.lower()
    csrf = _extract_csrf(u_html)

    create_resp = app.handle_request(
        "POST",
        "/users/create",
        headers=adm_hdr,
        body=urlencode(
            {
                "csrf_token": csrf,
                "user_id": "lee_strategy",
                "display_name": "이창권",
                "job_title": "전략기획팀",
                "email": "lee@example.invalid",
                "dept_code": "strategy",
                "role": "HqManager",
                "allowed_entities": "*",
                "allowed_domains": "ops,mso,dental",
                "password": "StratUser!2026",
            }
        ).encode("utf-8"),
    )
    assert create_resp.status == 303
    assert create_resp.headers["Location"] == "/users?created=1"

    # Executive cannot create SuperAdmin
    exec_tok = _login_app(app, "ceo")
    exec_hdr = {"Cookie": f"moa_session={exec_tok}"}
    exec_csrf = _extract_csrf(app.handle_request("GET", "/users", headers=exec_hdr).body.decode("utf-8"))
    esc_resp = app.handle_request(
        "POST",
        "/users/create",
        headers=exec_hdr,
        body=urlencode(
            {
                "csrf_token": exec_csrf,
                "user_id": "rogue_super",
                "display_name": "Rogue",
                "role": "SuperAdmin",
                "password": "StratUser!2026",
            }
        ).encode("utf-8"),
    )
    assert esc_resp.status == 403

    # New user logs in with own credentials, updates profile, changes own password
    lee_tok = _login_app(app, "lee_strategy", "StratUser!2026")
    lee_hdr = {"Cookie": f"moa_session={lee_tok}"}
    acc_resp = app.handle_request("GET", "/account", headers=lee_hdr)
    assert acc_resp.status == 200
    acc_html = acc_resp.body.decode("utf-8")
    assert "lee_strategy" in acc_html
    assert 'style="' not in acc_html.lower()
    lee_csrf = _extract_csrf(acc_html)

    pw_bad = app.handle_request(
        "POST",
        "/account/password",
        headers=lee_hdr,
        body=urlencode(
            {
                "csrf_token": lee_csrf,
                "current_password": "WrongPassword1",
                "new_password": "NewStratPw!2026",
                "confirm_password": "NewStratPw!2026",
            }
        ).encode("utf-8"),
    )
    assert pw_bad.status == 400

    pw_ok = app.handle_request(
        "POST",
        "/account/password",
        headers=lee_hdr,
        body=urlencode(
            {
                "csrf_token": lee_csrf,
                "current_password": "StratUser!2026",
                "new_password": "NewStratPw!2026",
                "confirm_password": "NewStratPw!2026",
            }
        ).encode("utf-8"),
    )
    assert pw_ok.status == 303

    # Login with new password works; 5 wrong logins trigger lockout; admin resets & unlocks
    _login_app(app, "lee_strategy", "NewStratPw!2026")
    for _ in range(5):
        bad_login = app.handle_request(
            "POST",
            "/login",
            body=urlencode({"user_id": "lee_strategy", "password": "BadAttempt!99"}).encode("utf-8"),
        )
    assert bad_login.status == 429

    reset_resp = app.handle_request(
        "POST",
        "/users/lee_strategy/reset-password",
        headers=adm_hdr,
        body=urlencode({"csrf_token": csrf, "new_password": "UnlockedPw!2026"}).encode("utf-8"),
    )
    assert reset_resp.status == 303
    _login_app(app, "lee_strategy", "UnlockedPw!2026")
    assert store.get_user_record("lee_strategy")["locked_until"] is None


def test_per_user_connections_idor_protection_test_and_dedup_collect(tmp_path: Path) -> None:
    root_uuid = "1987d303-5205-806d-9d8d-de2a3fb73473"
    secret_a = "ntn_personal_secret_token_alpha_998877"
    secret_b = "ntn_personal_secret_token_beta_112233"

    def mock_notion(method: str, url: str, headers: dict[str, str], payload: dict | None) -> dict:
        assert url.startswith("https://api.notion.com/v1/")
        if url.endswith("/users/me"):
            return {
                "name": "TU 전략기획 봇",
                "bot": {"workspace_name": "티유치과/티유게더", "owner": {"user": {"person": {"email": "lee@example.invalid"}}}},
            }
        if url.endswith(f"/pages/{root_uuid}"):
            return {
                "id": root_uuid,
                "url": f"https://www.notion.so/{root_uuid.replace('-', '')}",
                "last_edited_time": "2026-12-16T10:00:00Z",
                "properties": {"title": {"type": "title", "title": [{"plain_text": "전략기획본부 허브"}]}},
            }
        if f"/blocks/{root_uuid}/children" in url:
            return {
                "has_more": False,
                "results": [
                    {"id": "b1", "type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "2027 사업 계획 및 제로네이트 원가 관리."}]}},
                ],
            }
        raise AssertionError(f"Unexpected Notion API call: {method} {url}")

    store, paths, app = _setup_workspace(tmp_path, notion_transport=mock_notion)
    adm_tok = _login_app(app, "admin")
    adm_hdr = {"Cookie": f"moa_session={adm_tok}"}
    adm_csrf = _extract_csrf(app.handle_request("GET", "/users", headers=adm_hdr).body.decode("utf-8"))

    # Provision User A (strategy) & User B (brand_mkt)
    for uid, name, dept in (
        ("user_a", "전략기획 A", "strategy"),
        ("user_b", "마케팅 B", "brand_mkt"),
    ):
        r = app.handle_request(
            "POST",
            "/users/create",
            headers=adm_hdr,
            body=urlencode(
                {
                    "csrf_token": adm_csrf,
                    "user_id": uid,
                    "display_name": name,
                    "dept_code": dept,
                    "role": "HqManager",
                    "allowed_entities": "*",
                    "allowed_domains": "ops,mso,dental",
                    "password": "ConnUser!2026",
                }
            ).encode("utf-8"),
        )
        assert r.status == 303

    tok_a = _login_app(app, "user_a", "ConnUser!2026")
    hdr_a = {"Cookie": f"moa_session={tok_a}"}
    csrf_a = _extract_csrf(app.handle_request("GET", "/account", headers=hdr_a).body.decode("utf-8"))

    # User A saves personal Notion connection
    c_resp = app.handle_request(
        "POST",
        "/account/connections",
        headers=hdr_a,
        body=urlencode(
            {
                "csrf_token": csrf_a,
                "provider": "notion",
                "connection_label": "내 전략기획 노션",
                "dept_code": "strategy",
                "account_hint": "user_a@example.invalid",
                "root_resource_id": f"https://www.notion.so/{root_uuid}",
                "root_resource_label": "전략기획본부 허브",
                "secret_value": secret_a,
                "max_pages": "25",
            }
        ).encode("utf-8"),
    )
    assert c_resp.status == 303

    conns_a = list_user_connections(store, "user_a")
    assert len(conns_a) == 1
    conn_a_id = conns_a[0]["id"]
    assert load_connection_secret(paths, "user_a", conn_a_id) == secret_a

    # Secret must NEVER appear in SQLite database or rendered HTML
    with sqlite3.connect(str(paths.storage_dir / "moa_mini.db")) as raw_conn:
        dumped = "\n".join(str(row) for row in raw_conn.execute("SELECT config_json, account_hint FROM user_connections").fetchall())
    assert secret_a not in dumped
    acc_page_a = app.handle_request("GET", "/account", headers=hdr_a).body.decode("utf-8")
    assert secret_a not in acc_page_a
    assert "ntn_****" in acc_page_a

    # IDOR guard: User B cannot test, collect, or delete User A's connection
    tok_b = _login_app(app, "user_b", "ConnUser!2026")
    hdr_b = {"Cookie": f"moa_session={tok_b}"}
    csrf_b = _extract_csrf(app.handle_request("GET", "/account", headers=hdr_b).body.decode("utf-8"))
    for act in ("test", "collect", "delete"):
        idor_r = app.handle_request(
            "POST",
            f"/account/connections/{conn_a_id}/{act}",
            headers=hdr_b,
            body=urlencode({"csrf_token": csrf_b}).encode("utf-8"),
        )
        assert idor_r.status == 404

    # User A tests connection -> verifies /users/me cleanly
    test_r = app.handle_request(
        "POST",
        f"/account/connections/{conn_a_id}/test",
        headers=hdr_a,
        body=urlencode({"csrf_token": csrf_a}).encode("utf-8"),
    )
    assert test_r.status == 303
    assert test_r.headers["Location"] == "/account?conn_tested=1"

    # User A sees own connection in /collector and executes personal collect -> inserted 1
    col_a = app.handle_request("GET", "/collector", headers=hdr_a)
    assert col_a.status == 200
    assert conn_a_id in col_a.body.decode("utf-8")
    sync_a = app.handle_request(
        "POST",
        "/collector/notion-api-sync",
        headers=hdr_a,
        body=urlencode({"csrf_token": csrf_a, "connection_id": conn_a_id}).encode("utf-8"),
    )
    assert sync_a.status == 303
    run_a_html = app.handle_request("GET", sync_a.headers["Location"], headers=hdr_a).body.decode("utf-8")
    assert "신규 1건" in run_a_html
    assert scan_text_for_phi(run_a_html) == []

    # User B adds their own connection pointing to the SAME Notion page under brand_mkt -> blocked cross-dept!
    c_resp_b = app.handle_request(
        "POST",
        "/account/connections",
        headers=hdr_b,
        body=urlencode(
            {
                "csrf_token": csrf_b,
                "provider": "notion",
                "connection_label": "마케팅 B 노션",
                "dept_code": "brand_mkt",
                "root_resource_id": root_uuid,
                "secret_value": secret_b,
            }
        ).encode("utf-8"),
    )
    assert c_resp_b.status == 303
    conn_b_id = list_user_connections(store, "user_b")[0]["id"]
    sync_b = app.handle_request(
        "POST",
        f"/account/connections/{conn_b_id}/collect",
        headers=hdr_b,
        body=urlencode({"csrf_token": csrf_b}).encode("utf-8"),
    )
    assert sync_b.status == 303
    run_b_html = app.handle_request("GET", sync_b.headers["Location"], headers=hdr_b).body.decode("utf-8")
    assert "타부서 중복차단 1건" in run_b_html

    # Delete User A's connection also scrubs secret from disk
    del_r = app.handle_request(
        "POST",
        f"/account/connections/{conn_a_id}/delete",
        headers=hdr_a,
        body=urlencode({"csrf_token": csrf_a}).encode("utf-8"),
    )
    assert del_r.status == 303
    assert load_connection_secret(paths, "user_a", conn_a_id) is None


def test_first_login_force_password_change_gate(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    adm_tok = _login_app(app, "admin")
    adm_hdr = {"Cookie": f"moa_session={adm_tok}"}
    adm_csrf = _extract_csrf(app.handle_request("GET", "/users", headers=adm_hdr).body.decode("utf-8"))

    # Provision a SuperAdmin with forced first-login password change
    c_resp = app.handle_request(
        "POST",
        "/users/create",
        headers=adm_hdr,
        body=urlencode(
            {
                "csrf_token": adm_csrf,
                "user_id": "pkdkak_test",
                "display_name": "관리자 (pkdkak_test)",
                "dept_code": "strategy",
                "role": "SuperAdmin",
                "allowed_entities": "*",
                "allowed_domains": "*",
                "password": "InitTempPw!2026",
                "must_change_password": "1",
            }
        ).encode("utf-8"),
    )
    assert c_resp.status == 303
    rec = store.get_user_record("pkdkak_test")
    assert rec is not None and rec["must_change_password"] is True

    # First login must land on /account/change-password even if next=/archive was passed
    login_r = app.handle_request(
        "POST",
        "/login",
        body=urlencode({"user_id": "pkdkak_test", "password": "InitTempPw!2026", "next": "/archive"}).encode("utf-8"),
    )
    assert login_r.status == 303
    assert login_r.headers["Location"] == "/account/change-password"
    tok = _extract_cookie_token(login_r.headers["Set-Cookie"])
    hdr = {"Cookie": f"moa_session={tok}"}

    # Navigation to normal workspaces & API must be blocked until password is changed
    for blocked_route in ("/", "/archive", "/collector", "/users"):
        r = app.handle_request("GET", blocked_route, headers=hdr)
        assert r.status == 302
        assert r.headers["Location"] == "/account/change-password"
    api_r = app.handle_request("GET", "/api/archive/search", headers=hdr)
    assert api_r.status == 403

    gate_get = app.handle_request("GET", "/account/change-password", headers=hdr)
    assert gate_get.status == 200
    assert gate_get.headers["Content-Security-Policy"] == STRICT_CSP
    gate_html = gate_get.body.decode("utf-8")
    assert 'style="' not in gate_html.lower()
    assert 'name="current_password"' not in gate_html
    assert 'data-toggle-pw="fc-new,fc-cfm"' in gate_html
    csrf = _extract_csrf(gate_html)

    # Reusing exact initial password must be rejected
    same_r = app.handle_request(
        "POST",
        "/account/change-password",
        headers=hdr,
        body=urlencode(
            {
                "csrf_token": csrf,
                "new_password": "InitTempPw!2026",
                "confirm_password": "InitTempPw!2026",
            }
        ).encode("utf-8"),
    )
    assert same_r.status == 400

    # Changing to a distinct password unlocks full access
    ok_r = app.handle_request(
        "POST",
        "/account/change-password",
        headers=hdr,
        body=urlencode(
            {
                "csrf_token": csrf,
                "new_password": "RotatedSuperPw!2026",
                "confirm_password": "RotatedSuperPw!2026",
            }
        ).encode("utf-8"),
    )
    assert ok_r.status == 303
    assert ok_r.headers["Location"] == "/market?pw_initialized=1"
    assert store.get_user_record("pkdkak_test")["must_change_password"] is False

    # Re-visiting /account/change-password after completion redirects to /account
    done_get = app.handle_request("GET", "/account/change-password", headers=hdr)
    assert done_get.status == 302
    assert done_get.headers["Location"] == "/account"

    for allowed_route in ("/market", "/users", "/account", "/collector"):
        r = app.handle_request("GET", allowed_route, headers=hdr)
        assert r.status == 200

    # Admin triggers 1-click random temporary password reset -> displays generated temp pw & enforces rotation
    rand_resp = app.handle_request(
        "POST",
        "/users/pkdkak_test/reset-password",
        headers=adm_hdr,
        body=urlencode({"csrf_token": adm_csrf, "mode": "random_temp"}).encode("utf-8"),
    )
    assert rand_resp.status == 200
    rand_html = rand_resp.body.decode("utf-8")
    m_tmp = re.search(r'id="issued-temp-pw">([^<]+)</code>', rand_html)
    assert m_tmp is not None
    temp_pw = m_tmp.group(1)
    assert len(temp_pw) >= 12
    assert store.get_user_record("pkdkak_test")["must_change_password"] is True

    # Old session was revoked cleanly
    stale_r = app.handle_request("GET", "/", headers=hdr)
    assert stale_r.status == 302
    assert stale_r.headers["Location"] == "/login"

    # Login with random temp password -> lands directly on /account/change-password
    relogin = app.handle_request(
        "POST",
        "/login",
        body=urlencode({"user_id": "pkdkak_test", "password": temp_pw}).encode("utf-8"),
    )
    assert relogin.status == 303
    assert relogin.headers["Location"] == "/account/change-password"


def test_notion_oauth_app_config_and_full_callback_flow(tmp_path: Path) -> None:
    from urllib.parse import parse_qs, urlparse

    from apps.connectors.notion import get_notion_oauth_app_status

    oauth_access_token = "ntn_oauth_access_token_tugether_777"
    mock_client_id = "438d872b-594c-8154-9e47-003705a06cb3"
    mock_client_secret = "secret_example_synthetic_99887766"
    page_uuid = "1987d303-5205-806d-9d8d-de2a3fb73473"

    def mock_notion_oauth(method: str, url: str, headers: dict[str, str], payload: dict | None) -> dict:
        if url == "https://api.notion.com/v1/oauth/token":
            assert headers["Authorization"].startswith("Basic ")
            assert payload is not None and payload["code"] == "oauth_code_123"
            return {
                "access_token": oauth_access_token,
                "workspace_name": "티유치과/티유게더",
                "workspace_id": "cdc820c2-40b0-4dbb-87cc-d53afebedf0a",
                "bot_id": "bot_1",
                "owner": {"user": {"name": "이창권", "person": {"email": "pkdkak@example.invalid"}}},
            }
        if url == "https://api.notion.com/v1/search":
            assert headers["Authorization"] == f"Bearer {oauth_access_token}"
            return {
                "results": [
                    {
                        "id": page_uuid,
                        "url": f"https://www.notion.so/{page_uuid.replace('-', '')}",
                        "last_edited_time": "2026-12-16T12:00:00Z",
                        "properties": {"title": {"type": "title", "title": [{"plain_text": "전략기획본부 회의록"}]}},
                    }
                ]
            }
        if f"/blocks/{page_uuid}/children" in url:
            return {
                "has_more": False,
                "results": [
                    {"id": "b1", "type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "OAuth 승인 페이지 본문."}]}}
                ],
            }
        raise AssertionError(f"Unexpected call: {method} {url}")

    store, paths, app = _setup_workspace(tmp_path, notion_transport=mock_notion_oauth)
    adm_tok = _login_app(app, "admin")
    adm_hdr = {"Cookie": f"moa_session={adm_tok}"}
    adm_csrf = _extract_csrf(app.handle_request("GET", "/account", headers=adm_hdr).body.decode("utf-8"))

    # Non-SuperAdmin cannot overwrite OAuth app credentials
    ceo_tok = _login_app(app, "ceo")
    ceo_hdr = {"Cookie": f"moa_session={ceo_tok}", "Host": "127.0.0.1:8787"}
    ceo_csrf = _extract_csrf(app.handle_request("GET", "/account", headers=ceo_hdr).body.decode("utf-8"))
    deny_app = app.handle_request(
        "POST",
        "/account/oauth/notion/app",
        headers=ceo_hdr,
        body=urlencode({"csrf_token": ceo_csrf, "client_id": "x", "client_secret": "y"}).encode("utf-8"),
    )
    assert deny_app.status == 403

    # SuperAdmin saves OAuth app credentials cleanly in config_dir (not .env, not HTML)
    save_app = app.handle_request(
        "POST",
        "/account/oauth/notion/app",
        headers=adm_hdr,
        body=urlencode(
            {
                "csrf_token": adm_csrf,
                "client_id": mock_client_id,
                "client_secret": mock_client_secret,
                "redirect_uri": "http://localhost:8787/account/oauth/notion/callback",
            }
        ).encode("utf-8"),
    )
    assert save_app.status == 303
    assert save_app.headers["Location"] == "/account?oauth_app_saved=1"
    st = get_notion_oauth_app_status(paths)
    assert st["configured"] is True
    assert not (PROJECT_ROOT / ".env").exists()
    acc_html = app.handle_request("GET", "/account", headers=ceo_hdr).body.decode("utf-8")
    assert mock_client_secret not in acc_html

    # CEO initiates OAuth on Host 127.0.0.1:8787 -> same-origin /account/oauth/notion/launch (CSP form-action 'self' safe)
    start_resp = app.handle_request(
        "POST",
        "/account/oauth/notion/start",
        headers=ceo_hdr,
        body=urlencode(
            {
                "csrf_token": ceo_csrf,
                "connection_label": "CEO 티유게더 OAuth",
                "dept_code": "strategy",
                "root_resource_id": "",
                "max_pages": "20",
            }
        ).encode("utf-8"),
    )
    assert start_resp.status == 303
    launch_loc = start_resp.headers["Location"]
    assert launch_loc.startswith("/account/oauth/notion/launch?state=")
    raw_state = parse_qs(urlparse(launch_loc).query)["state"][0]

    launch_get = app.handle_request("GET", launch_loc, headers=ceo_hdr)
    assert launch_get.status == 200
    assert launch_get.headers["Content-Security-Policy"] == STRICT_CSP
    launch_html = launch_get.body.decode("utf-8")
    assert 'style="' not in launch_html.lower()
    assert 'data-auto-redirect="true"' in launch_html
    assert "https://api.notion.com/v1/oauth/authorize?" in launch_html

    # Loopback host hop: callback lands on localhost:8787 without 127.0.0.1 cookie -> hops to 127.0.0.1:8787
    hop_resp = app.handle_request(
        "GET",
        f"/account/oauth/notion/callback?code=oauth_code_123&state={raw_state}",
        headers={"Host": "localhost:8787"},
    )
    assert hop_resp.status == 302
    assert hop_resp.headers["Location"].startswith("http://127.0.0.1:8787/account/oauth/notion/callback?")

    # Cross-user state replay attempt by admin must be rejected cleanly (403)
    cross_user_cb = app.handle_request(
        "GET",
        f"/account/oauth/notion/callback?code=oauth_code_123&state={raw_state}",
        headers=adm_hdr,
    )
    assert cross_user_cb.status == 403

    # Original user (CEO) callback succeeds, exchanges token, saves connection
    cb_ok = app.handle_request(
        "GET",
        f"/account/oauth/notion/callback?code=oauth_code_123&state={raw_state}",
        headers=ceo_hdr,
    )
    assert cb_ok.status == 303
    assert cb_ok.headers["Location"] == "/account?oauth_ok=1"

    ceo_conns = list_user_connections(store, "ceo", provider="notion")
    assert len(ceo_conns) == 1
    conn_id = ceo_conns[0]["id"]
    assert load_connection_secret(paths, "ceo", conn_id) == oauth_access_token
    assert "티유치과/티유게더" in ceo_conns[0]["account_hint"]

    # Collect with empty root_resource_id uses /v1/search across authorized pages!
    col_r = app.handle_request(
        "POST",
        f"/account/connections/{conn_id}/collect",
        headers=ceo_hdr,
        body=urlencode({"csrf_token": ceo_csrf}).encode("utf-8"),
    )
    assert col_r.status == 303
    run_html = app.handle_request("GET", col_r.headers["Location"], headers=ceo_hdr).body.decode("utf-8")
    assert "신규 1건" in run_html
