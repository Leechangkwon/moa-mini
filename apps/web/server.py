"""Stdlib HTTP server + strict-CSP router with in-process dispatch for testing."""

from __future__ import annotations

import hmac
import json
import os
from dataclasses import dataclass, field
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from apps.archive.scanner import ingest_raw_file
from apps.archive.search import get_archive_item, search_archive
from apps.connectors.base import list_connector_statuses, list_messenger_events
from apps.connectors.collector import (
    collect_documents_for_department,
    ensure_default_departments,
    extract_documents_from_upload,
    get_collector_run,
    get_collector_stats,
    get_department,
    list_collector_runs,
    list_departments,
    list_registry_items,
    normalize_notion_id,
    upsert_department,
)
from apps.connectors.daou import build_synthetic_daou_messages, sync_daou_messages
from apps.connectors.figma import build_synthetic_figma_files, sync_figma_designs
from apps.connectors.jandi import handle_jandi_webhook, list_jandi_topics
from apps.connectors.kakao import handle_kakao_biz_webhook, parse_kakao_txt_export
from apps.connectors.notion import (
    DEFAULT_NOTION_OAUTH_REDIRECT,
    build_notion_oauth_authorize_url,
    build_synthetic_notion_pages,
    exchange_notion_oauth_code,
    fetch_notion_accessible_pages_live,
    fetch_notion_tree_live,
    get_notion_oauth_app_status,
    get_notion_token_status,
    load_notion_oauth_app,
    load_notion_token,
    save_notion_oauth_app,
    save_notion_token,
    sync_notion_pages,
    test_notion_token_live,
)
from apps.connectors.otp import issue_messenger_otp, list_bound_identities
from apps.connectors.telegram import (
    bind_telegram_chat_department,
    flush_telegram_chat_to_archive,
    get_telegram_bot_status,
    import_telegram_export_for_department,
    list_telegram_chats,
    load_telegram_bot_token,
    save_telegram_bot_token,
    sync_telegram_updates,
    test_telegram_bot_live,
)
from apps.connectors.user_connections import (
    consume_notion_oauth_state,
    create_notion_oauth_state,
    create_user_connection,
    delete_user_connection,
    get_user_connection,
    list_user_connections,
    load_connection_secret,
    mark_connection_synced,
    mark_connection_test_result,
    peek_notion_oauth_state_for_user,
    peek_notion_oauth_state_host,
)
from apps.core.authz import ResourceContext, Role, Sensitivity, UserPrincipal, decide_access
from apps.core.paths import AppPaths, safe_join
from apps.core.phi_gate import scan_text_for_phi
from apps.db.seed import DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore, generate_temp_password
from apps.evolve.engine import (
    decide_proposal,
    list_memories,
    list_proposals,
    list_signals,
    submit_signal,
)
from apps.mcp.oauth import create_authorization_code, exchange_code_for_token
from apps.mcp.server import dispatch_mcp_rpc
from apps.mcp.tools import MCP_TOOL_SPECS
from apps.reports.builder import (
    build_ir_pack_snapshot,
    compute_dental_kpis,
    compute_mso_kpis,
    list_snapshots,
    lock_ir_snapshot,
)
from apps.reports.charts import (
    render_growth_trajectory_svg,
    render_mix_donut_svg,
    render_mso_pl_svg,
    render_provider_bar_svg,
)
from apps.web.views import (
    render_account_page,
    render_archive_detail_page,
    render_archive_page,
    render_collector_page,
    render_error_page,
    render_evolve_page,
    render_force_password_change_page,
    render_home_page,
    render_invite_page,
    render_ir_page,
    render_login_page,
    render_messenger_page,
    render_notion_oauth_launch_page,
    render_reports_page,
    render_users_page,
)

MAX_UPLOAD_BYTES = 25 * 1024 * 1024

SESSION_COOKIE_NAME = "moa_session"
HOST_SESSION_COOKIE_NAME = "__Host-moa_session"
STRICT_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "font-src 'self'; "
    "img-src 'self' data:; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)


@dataclass
class WebResponse:
    status: int
    content_type: str
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)


def _security_headers(*, cache_no_store: bool = True) -> dict[str, str]:
    headers = {
        "Content-Security-Policy": STRICT_CSP,
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
    }
    if cache_no_store:
        headers["Cache-Control"] = "no-store"
    return headers


def _parse_cookie(headers: dict[str, str], name: str) -> str | None:
    raw_cookie = ""
    for k, v in headers.items():
        if k.lower() == "cookie":
            raw_cookie = v
            break
    if not raw_cookie:
        return None
    jar = cookies.SimpleCookie()
    try:
        jar.load(raw_cookie)
    except cookies.CookieError:
        return None
    morsel = jar.get(name)
    return morsel.value if morsel else None


def _parse_form(body: bytes) -> dict[str, str]:
    parsed = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
    return {k: v[0] if v else "" for k, v in parsed.items()}


def _parse_json_body(body: bytes) -> dict[str, Any]:
    if not body:
        return {}
    parsed = json.loads(body.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("json_object_required")
    return parsed


def _parse_multipart_form(
    content_type: str,
    body: bytes,
) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
    """Parse RFC 7578 multipart/form-data without deprecated stdlib cgi."""
    if len(body) > MAX_UPLOAD_BYTES:
        raise ValueError("upload_too_large")
    boundary: bytes | None = None
    for part in content_type.split(";"):
        part_s = part.strip()
        if part_s.lower().startswith("boundary="):
            raw_b = part_s[len("boundary=") :].strip().strip('"')
            if raw_b:
                boundary = raw_b.encode("latin-1", errors="ignore")
                break
    if not boundary:
        raise ValueError("missing_multipart_boundary")

    fields: dict[str, str] = {}
    files: dict[str, tuple[str, bytes]] = {}
    delim = b"--" + boundary
    chunks = body.split(delim)
    for chunk in chunks[1:]:
        if chunk.startswith(b"--"):
            break
        if chunk.startswith(b"\r\n"):
            chunk = chunk[2:]
        elif chunk.startswith(b"\n"):
            chunk = chunk[1:]
        if chunk.endswith(b"\r\n"):
            chunk = chunk[:-2]
        elif chunk.endswith(b"\n"):
            chunk = chunk[:-1]

        sep_idx = chunk.find(b"\r\n\r\n")
        sep_len = 4
        if sep_idx == -1:
            sep_idx = chunk.find(b"\n\n")
            sep_len = 2
        if sep_idx == -1:
            continue

        raw_hdrs = chunk[:sep_idx].decode("utf-8", errors="replace")
        part_body = chunk[sep_idx + sep_len :]
        disp_line = ""
        for hline in raw_hdrs.splitlines():
            if hline.lower().startswith("content-disposition:"):
                disp_line = hline
                break
        if not disp_line:
            continue

        field_name = ""
        file_name: str | None = None
        for attr in disp_line.split(";"):
            attr_s = attr.strip()
            low_attr = attr_s.lower()
            if low_attr.startswith("name="):
                field_name = attr_s[5:].strip().strip('"')
            elif low_attr.startswith("filename*="):
                val = attr_s[10:].strip().strip('"')
                if "''" in val:
                    val = val.split("''", 1)[1]
                file_name = unquote(val)
            elif low_attr.startswith("filename=") and file_name is None:
                file_name = unquote(attr_s[9:].strip().strip('"'))

        if not field_name:
            continue
        if file_name is not None:
            files[field_name] = (file_name, part_body)
        else:
            fields[field_name] = part_body.decode("utf-8", errors="replace")

    return fields, files


def _can_collect_for_department(user: UserPrincipal, dept: dict[str, Any]) -> bool:
    """Verify user may archive documents into the target department's sensitivity & entity scope."""
    if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
        return False
    sens = str(dept.get("default_sensitivity") or Sensitivity.L3_INTERNAL.value)
    if sens == Sensitivity.L1_CONFIDENTIAL.value:
        if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE):
            return True
        return user.role == Role.HQ_MANAGER and "confidential" in user.allowed_domains
    if sens == Sensitivity.L2_ENTITY_RESTRICTED.value:
        if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE):
            return True
        ent = dept.get("default_entity_id")
        return "*" in user.allowed_entities or (ent is not None and ent in user.allowed_entities)
    return True


def _get_header(headers: dict[str, str], name: str) -> str | None:
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return v
    return None


def _session_cookie_name() -> str:
    """Enforce __Host- cookie prefix in HTTPS/production mode (MOA_DEV_LOCALHOST=0)."""
    if os.environ.get("MOA_DEV_LOCALHOST", "1") == "0" or os.environ.get("MOA_COOKIE_SECURE") == "1":
        return HOST_SESSION_COOKIE_NAME
    return SESSION_COOKIE_NAME


def _is_cross_site_mutation(req_headers: dict[str, str]) -> bool:
    """Block cross-site POST mutations via Sec-Fetch-Site and Origin vs Host check (ASVS-06)."""
    sec_fetch = (_get_header(req_headers, "Sec-Fetch-Site") or "").strip().lower()
    if sec_fetch == "cross-site":
        return True
    origin = (_get_header(req_headers, "Origin") or "").strip()
    host = (_get_header(req_headers, "Host") or "").strip().lower()
    if origin and host:
        origin_host = (urlparse(origin).netloc or "").strip().lower()
        if origin_host and origin_host != host:
            return True
    return False


def _cookie_header(value: str, *, clear: bool = False) -> str:
    cookie_name = _session_cookie_name()
    is_secure = os.environ.get("MOA_DEV_LOCALHOST", "1") == "0" or os.environ.get("MOA_COOKIE_SECURE") == "1"
    secure_flag = "; Secure" if is_secure else ""
    if clear:
        return f"{cookie_name}=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0{secure_flag}"
    return f"{cookie_name}={value}; HttpOnly; SameSite=Lax; Path=/; Max-Age=43200{secure_flag}"


class MoaWebApp:
    """Testable in-process WSGI/HTTP dispatcher enforcing session, CSRF, RBAC, and CSP."""

    def __init__(
        self,
        store: DatabaseStore,
        paths: AppPaths,
        contracts_dir: Path,
        web_dir: Path,
        *,
        phi_salt: bytes = DEFAULT_DEMO_SALT,
        jandi_webhook_token: str | None = None,
        kakao_webhook_token: str | None = None,
        notion_transport: Any = None,
        telegram_transport: Any = None,
    ) -> None:
        self.store = store
        self.paths = paths
        self.contracts_dir = contracts_dir
        self.web_dir = web_dir
        self.phi_salt = phi_salt
        self.jandi_webhook_token = jandi_webhook_token
        self.kakao_webhook_token = kakao_webhook_token
        self.notion_transport = notion_transport
        self.telegram_transport = telegram_transport

    def handle_request(
        self,
        method: str,
        raw_path: str,
        headers: dict[str, str] | None = None,
        body: bytes = b"",
    ) -> WebResponse:
        req_headers = headers or {}
        parsed_url = urlparse(raw_path)
        path = parsed_url.path or "/"
        qs = parse_qs(parsed_url.query, keep_blank_values=True)
        norm_method = method.upper()

        # 1. Static asset serving with strict traversal guard
        if norm_method == "GET" and path.startswith("/assets/"):
            return self._serve_asset(path[len("/assets/") :])

        # 2. Public login routes & token-authenticated API endpoints
        if path == "/api/webhooks/jandi" and norm_method == "POST":
            try:
                payload = _parse_json_body(body)
            except (ValueError, UnicodeDecodeError):
                return self._json(400, {"error": "invalid_json_payload"})
            res = handle_jandi_webhook(
                self.store,
                self.paths,
                payload,
                salt=self.phi_salt,
                expected_token=self.jandi_webhook_token,
            )
            return self._json(int(res.get("status", 200)), res)

        if path == "/api/webhooks/kakao" and norm_method == "POST":
            try:
                payload = _parse_json_body(body)
            except (ValueError, UnicodeDecodeError):
                return self._json(400, {"error": "invalid_json_payload"})
            res = handle_kakao_biz_webhook(
                self.store,
                payload,
                expected_token=self.kakao_webhook_token,
            )
            return self._json(int(res.get("status", 200)), res)

        if path == "/api/oauth/token" and norm_method == "POST":
            ctype = (_get_header(req_headers, "Content-Type") or "").lower()
            try:
                if "application/json" in ctype:
                    tok_req = _parse_json_body(body)
                else:
                    tok_req = _parse_form(body)
            except (ValueError, UnicodeDecodeError):
                return self._json(400, {"error": "invalid_request"})
            ok, code, tok_payload = exchange_code_for_token(
                self.store,
                client_id=str(tok_req.get("client_id") or ""),
                code=str(tok_req.get("code") or ""),
                code_verifier=str(tok_req.get("code_verifier") or ""),
            )
            if not ok or tok_payload is None:
                return self._json(400, {"error": "invalid_grant", "code": code})
            return self._json(200, tok_payload)

        if path == "/api/mcp/rpc" and norm_method == "POST":
            try:
                rpc_req = _parse_json_body(body)
            except (ValueError, UnicodeDecodeError):
                return self._json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse_error"}})
            auth_hdr = _get_header(req_headers, "Authorization")
            status_code, rpc_resp = dispatch_mcp_rpc(self.store, auth_hdr, rpc_req)
            return self._json(status_code, rpc_resp)

        if path == "/login":
            if norm_method == "GET":
                next_q = qs.get("next", [""])[0]
                return self._html(200, render_login_page(next_path=next_q))
            if norm_method == "POST":
                return self._handle_login(body)
            return self._error(405, "지원하지 않는 HTTP 메서드입니다.")

        if path == "/invite":
            if norm_method == "GET":
                return self._html(200, render_invite_page())
            if norm_method == "POST":
                form = _parse_form(body)
                ok, code = self.store.redeem_invite_token(
                    raw_invite_token=form.get("invite_token", ""),
                    user_id=form.get("user_id", ""),
                    display_name=form.get("display_name", ""),
                    password=form.get("password", ""),
                )
                if not ok:
                    return self._html(400, render_invite_page(error_message=f"초대 등록 실패 ({code})"))
                return self._html(200, render_invite_page(success_message="초대 계정 등록이 완료되었습니다. 로그인해 주세요."))
            return self._error(405, "지원하지 않는 HTTP 메서드입니다.")

        # 3. Resolve authenticated session
        cookie_name = _session_cookie_name()
        raw_token = _parse_cookie(req_headers, cookie_name)
        if raw_token is None and cookie_name != SESSION_COOKIE_NAME:
            raw_token = None
        session = self.store.get_session(raw_token)
        if session is None:
            if path == "/account/oauth/notion/callback" and norm_method == "GET":
                raw_state = qs.get("state", [""])[0].strip()
                ret_host = peek_notion_oauth_state_host(self.store, raw_state) or ""
                cur_host = (_get_header(req_headers, "Host") or "").strip().lower()
                if (
                    ret_host
                    and ret_host != cur_host
                    and (ret_host.startswith("127.0.0.1:") or ret_host.startswith("localhost:") or ret_host in ("127.0.0.1", "localhost"))
                ):
                    return self._redirect(f"http://{ret_host}{raw_path}", status=302)
            if path.startswith("/api/"):
                return self._json(401, {"error": "authentication_required"})
            return self._redirect("/login", status=302)

        user: UserPrincipal = session["user"]
        display_name: str = session["display_name"]
        csrf_token: str = session["csrf_token"]
        reauth_fresh: bool = bool(session["reauth_fresh"])
        must_change_pw: bool = bool(session.get("must_change_password"))

        # 4. Origin & CSRF verification on all authenticated POST routes
        form_data: dict[str, str] = {}
        uploaded_files: dict[str, tuple[str, bytes]] = {}
        json_data: dict[str, Any] = {}
        if norm_method == "POST":
            if _is_cross_site_mutation(req_headers):
                self.store.log_audit(user.user_id, "origin_check", "route", path, "deny:cross_site_origin")
                if path.startswith("/api/"):
                    return self._json(403, {"error": "cross_site_origin_blocked"})
                return self._error(403, "교차 출처(Cross-Site) 요청이 차단되었습니다.", user, display_name, csrf_token, reauth_fresh)
            ctype = (_get_header(req_headers, "Content-Type") or "").lower()
            if "application/json" in ctype:
                try:
                    json_data = _parse_json_body(body)
                except (ValueError, UnicodeDecodeError):
                    return self._json(400, {"error": "invalid_json_payload"})
                provided_csrf = str(json_data.get("csrf_token") or _get_header(req_headers, "X-CSRF-Token") or "")
            elif "multipart/form-data" in ctype:
                try:
                    form_data, uploaded_files = _parse_multipart_form(
                        _get_header(req_headers, "Content-Type") or "",
                        body,
                    )
                except ValueError as exc:
                    status_code = 413 if "too_large" in str(exc) else 400
                    return self._error(status_code, f"업로드 형식 오류 ({exc})", user, display_name, csrf_token, reauth_fresh)
                provided_csrf = form_data.get("csrf_token", "")
            else:
                form_data = _parse_form(body)
                provided_csrf = form_data.get("csrf_token", "")
            if not hmac.compare_digest(provided_csrf, csrf_token):
                self.store.log_audit(user.user_id, "csrf_check", "route", path, "deny:csrf_mismatch")
                if path.startswith("/api/"):
                    return self._json(403, {"error": "csrf_mismatch"})
                return self._error(403, "보안 토큰(CSRF)이 일치하지 않습니다.", user, display_name, csrf_token, reauth_fresh)

        if path == "/logout" and norm_method == "POST":
            self.store.delete_session(raw_token)
            hdrs = _security_headers()
            hdrs["Location"] = "/login"
            hdrs["Set-Cookie"] = _cookie_header("", clear=True)
            return WebResponse(303, "text/plain; charset=utf-8", b"", hdrs)

        if path == "/account/change-password":
            if not must_change_pw:
                if norm_method == "GET":
                    return self._redirect("/account", status=302)
                return self._error(403, "일반 비밀번호 변경은 내 계정(/account)에서 현재 비밀번호 확인 후 이용해 주세요.", user, display_name, csrf_token, reauth_fresh)
            if norm_method == "GET":
                return self._html(
                    200,
                    render_force_password_change_page(
                        user=user,
                        display_name=display_name,
                        csrf_token=csrf_token,
                    ),
                )
            if norm_method == "POST":
                new_pw = form_data.get("new_password", "")
                cfm_pw = form_data.get("confirm_password", "")
                if new_pw != cfm_pw:
                    return self._html(
                        400,
                        render_force_password_change_page(
                            user=user,
                            display_name=display_name,
                            csrf_token=csrf_token,
                            error_message="새 비밀번호와 확인 입력이 일치하지 않습니다.",
                        ),
                    )
                ok, code = self.store.complete_first_login_password_change(
                    user.user_id,
                    new_password=new_pw,
                )
                if not ok:
                    if code == "deny:same_as_current_password":
                        err_msg = "초기 비밀번호와 다른 새 비밀번호를 입력해 주세요."
                    elif code == "deny:password_too_short":
                        err_msg = "새 비밀번호는 8자 이상이어야 합니다."
                    else:
                        err_msg = f"비밀번호 변경을 완료할 수 없습니다 ({code})."
                    return self._html(
                        400,
                        render_force_password_change_page(
                            user=user,
                            display_name=display_name,
                            csrf_token=csrf_token,
                            error_message=err_msg,
                        ),
                    )
                if user.role == Role.INVESTOR:
                    return self._redirect("/ir", status=303)
                if user.role == Role.EXTERNAL_PARTNER:
                    return self._redirect("/archive", status=303)
                return self._redirect("/?pw_initialized=1", status=303)
            return self._error(405, "지원하지 않는 HTTP 메서드입니다.", user, display_name, csrf_token, reauth_fresh)

        if must_change_pw and path not in ("/account/change-password", "/account/password", "/logout"):
            if path.startswith("/api/"):
                return self._json(403, {"error": "password_change_required"})
            return self._redirect("/account/change-password", status=302)

        if path == "/" and norm_method == "GET":
            if user.role == Role.INVESTOR:
                return self._redirect("/ir", status=302)
            if user.role == Role.EXTERNAL_PARTNER:
                return self._redirect("/archive", status=302)
            return self._render_home_route(user, display_name, csrf_token, reauth_fresh)

        if path == "/reauth" and norm_method == "POST":
            ok = self.store.mark_reauth(str(raw_token), form_data.get("password", ""))
            next_path = form_data.get("next", "/archive")
            if not next_path.startswith("/") or next_path.startswith("//"):
                next_path = "/archive"
            if not ok:
                return self._error(401, "비밀번호 확인에 실패했습니다.", user, display_name, csrf_token, reauth_fresh)
            return self._redirect(next_path, status=303)

        if path == "/archive" and norm_method == "GET":
            query = qs.get("q", [""])[0]
            source = qs.get("source", ["all"])[0]
            dept_filter = qs.get("dept", ["all"])[0]
            items = search_archive(
                self.store,
                user,
                query,
                source_type=None if source == "all" else source,
                dept_code=None if dept_filter == "all" else dept_filter,
                log_zero_hit=True,
            )
            banner = "새 문서가 개인정보(PHI) 마스킹 검사를 거쳐 안전하게 등록되었습니다." if qs.get("uploaded") else None
            html_body = render_archive_page(
                user=user,
                display_name=display_name,
                csrf_token=csrf_token,
                reauth_fresh=reauth_fresh,
                query=query,
                source_type=source,
                items=items,
                banner_message=banner,
            )
            return self._html(200, html_body)

        if path == "/collector" and norm_method == "GET":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "부서별 자료 수집기 접근 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            return self._render_collector_route(user, display_name, csrf_token, reauth_fresh, qs)

        if path == "/collector/departments" and norm_method == "POST":
            if user.role not in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER):
                return self._error(403, "부서 및 Notion 루트 설정 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            dept_code = form_data.get("dept_code", "").strip().lower()
            dept_name = form_data.get("dept_name", "").strip()
            domain = form_data.get("domain", "ops").strip().lower()
            default_entity_id = form_data.get("default_entity_id", "").strip() or None
            default_sens = form_data.get("default_sensitivity", Sensitivity.L3_INTERNAL.value).strip()
            notion_root_raw = form_data.get("notion_root_id", "").strip()
            notion_root_label = form_data.get("notion_root_label", "").strip()
            raw_kw = form_data.get("exclude_keywords", "")
            exclude_kw = [x.strip() for x in raw_kw.split(",") if x.strip()]
            try:
                upsert_department(
                    self.store,
                    dept_code=dept_code,
                    dept_name=dept_name,
                    domain=domain,
                    default_entity_id=default_entity_id,
                    default_sensitivity=default_sens,
                    notion_root_id=notion_root_raw or None,
                    notion_root_label=notion_root_label,
                    exclude_keywords=exclude_kw,
                    actor_user_id=user.user_id,
                )
            except ValueError as exc:
                return self._render_collector_route(
                    user,
                    display_name,
                    csrf_token,
                    reauth_fresh,
                    qs,
                    banner_message=f"부서 저장 거부: {exc}",
                    banner_kind="danger",
                    status_code=400,
                )
            return self._redirect("/collector?dept_saved=1", status=303)

        if path == "/collector/upload-zip" and norm_method == "POST":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "자료 수집 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            dept_code = form_data.get("dept_code", "").strip().lower()
            dept = get_department(self.store, dept_code)
            if dept is None:
                return self._error(400, "존재하지 않는 부서 코드입니다.", user, display_name, csrf_token, reauth_fresh)
            if not _can_collect_for_department(user, dept):
                return self._error(403, f"해당 부서({dept['dept_name']})에 수집할 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            file_entry = uploaded_files.get("archive_file")
            if file_entry is None or not file_entry[1]:
                return self._render_collector_route(
                    user,
                    display_name,
                    csrf_token,
                    reauth_fresh,
                    qs,
                    banner_message="업로드할 Notion 내보내기(.zip / .md / .csv) 파일을 선택해 주세요.",
                    banner_kind="danger",
                    status_code=400,
                )
            up_filename, up_bytes = file_entry
            try:
                docs = extract_documents_from_upload(up_filename or "notion_export.zip", up_bytes)
                if not docs:
                    return self._render_collector_route(
                        user,
                        display_name,
                        csrf_token,
                        reauth_fresh,
                        qs,
                        banner_message="파일 안에 수집 가능한 본문(.md/.txt/.csv)이 없습니다.",
                        banner_kind="danger",
                        status_code=400,
                    )
                run_res = collect_documents_for_department(
                    self.store,
                    self.paths,
                    dept_code=dept_code,
                    source_mode="notion_export_upload",
                    actor_user_id=user.user_id,
                    documents=docs,
                    salt=self.phi_salt,
                )
            except ValueError as exc:
                return self._render_collector_route(
                    user,
                    display_name,
                    csrf_token,
                    reauth_fresh,
                    qs,
                    banner_message=f"파일 수집 실패: {exc}",
                    banner_kind="danger",
                    status_code=400,
                )
            return self._redirect(f"/collector?run={run_res['run_id']}", status=303)

        if path == "/collector/manual" and norm_method == "POST":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "자료 수집 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            dept_code = form_data.get("dept_code", "").strip().lower()
            dept = get_department(self.store, dept_code)
            if dept is None:
                return self._error(400, "존재하지 않는 부서 코드입니다.", user, display_name, csrf_token, reauth_fresh)
            if not _can_collect_for_department(user, dept):
                return self._error(403, f"해당 부서({dept['dept_name']})에 수집할 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            title_val = form_data.get("title", "").strip()
            body_val = form_data.get("body", "").strip()
            notion_url = form_data.get("notion_url", "").strip()
            if not title_val or not body_val:
                return self._error(400, "문서 제목과 본문을 모두 입력해 주세요.", user, display_name, csrf_token, reauth_fresh)
            ext_id = normalize_notion_id(notion_url)
            run_res = collect_documents_for_department(
                self.store,
                self.paths,
                dept_code=dept_code,
                source_mode="manual_batch",
                actor_user_id=user.user_id,
                documents=[
                    {
                        "external_id": ext_id,
                        "source_type": "notion",
                        "title": title_val,
                        "body": body_val,
                        "url": notion_url or None,
                    }
                ],
                salt=self.phi_salt,
            )
            return self._redirect(f"/collector?run={run_res['run_id']}", status=303)

        if path == "/collector/token" and norm_method == "POST":
            if user.role != Role.SUPER_ADMIN:
                return self._error(403, "Notion API 토큰 관리는 최고관리자(SuperAdmin)만 가능합니다.", user, display_name, csrf_token, reauth_fresh)
            raw_tok = form_data.get("notion_token", "").strip()
            save_notion_token(self.paths, raw_tok)
            self.store.log_audit(
                user.user_id,
                "collector_token_update",
                "connector",
                "notion",
                "allow:token_saved" if raw_tok else "allow:token_cleared",
                {"configured": bool(raw_tok)},
            )
            return self._redirect("/collector?token_saved=1", status=303)

        if path == "/collector/notion-api-sync" and norm_method == "POST":
            conn_id = form_data.get("connection_id", "").strip()
            if conn_id:
                if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                    return self._error(403, "자료 수집 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
                uconn = get_user_connection(self.store, user.user_id, conn_id)
                if uconn is None:
                    return self._error(404, "본인 계정의 연동을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                target_dept = str(uconn.get("dept_code") or "").strip().lower()
                dept = get_department(self.store, target_dept) if target_dept else None
                if dept is None:
                    return self._render_collector_route(
                        user, display_name, csrf_token, reauth_fresh, qs,
                        banner_message="선택한 연동에 수집 대상 부서가 지정되지 않았습니다. /account에서 수정해 주세요.",
                        banner_kind="danger", status_code=400,
                    )
                if not _can_collect_for_department(user, dept):
                    return self._error(403, f"해당 부서({dept['dept_name']})에 수집할 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
                root_id = str(uconn.get("root_resource_id") or "").strip()
                token = load_connection_secret(self.paths, user.user_id, conn_id) or load_notion_token(self.paths)
                if not token:
                    return self._render_collector_route(
                        user, display_name, csrf_token, reauth_fresh, qs,
                        banner_message="해당 연동에 Notion API 토큰이 등록되지 않았습니다. /account에서 토큰 또는 OAuth 연동을 등록해 주세요.",
                        banner_kind="danger", status_code=400,
                    )
                cfg = uconn.get("config") or {}
                max_pages = max(1, min(int(form_data.get("max_pages") or cfg.get("max_pages") or 30), 100))
                try:
                    if root_id:
                        live_docs = fetch_notion_tree_live(
                            root_id,
                            token=token,
                            max_pages=max_pages,
                            transport=self.notion_transport,
                        )
                    else:
                        live_docs = fetch_notion_accessible_pages_live(
                            token=token,
                            max_pages=max_pages,
                            transport=self.notion_transport,
                        )
                    run_res = collect_documents_for_department(
                        self.store,
                        self.paths,
                        dept_code=target_dept,
                        source_mode=f"user_conn:{uconn['provider']}",
                        actor_user_id=user.user_id,
                        documents=live_docs,
                        salt=self.phi_salt,
                    )
                    mark_connection_synced(self.store, user.user_id, conn_id, ok=True)
                except (ValueError, RuntimeError) as exc:
                    mark_connection_synced(self.store, user.user_id, conn_id, ok=False, error=str(exc))
                    return self._render_collector_route(
                        user, display_name, csrf_token, reauth_fresh, qs,
                        banner_message=f"개인 Notion 연동 수집 오류: {exc}",
                        banner_kind="danger", status_code=502,
                    )
                return self._redirect(f"/collector?run={run_res['run_id']}", status=303)

            if user.role not in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER):
                return self._error(403, "Notion API 동기화 실행 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            dept_code = form_data.get("dept_code", "").strip().lower()
            dept = get_department(self.store, dept_code)
            if dept is None:
                return self._error(400, "존재하지 않는 부서 코드입니다.", user, display_name, csrf_token, reauth_fresh)
            if not _can_collect_for_department(user, dept):
                return self._error(403, f"해당 부서({dept['dept_name']})에 수집할 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            root_id = dept.get("notion_root_id")
            if not root_id:
                return self._render_collector_route(
                    user,
                    display_name,
                    csrf_token,
                    reauth_fresh,
                    qs,
                    banner_message=f"'{dept['dept_name']}' 부서에 전용 Notion 루트 페이지 ID가 연결되지 않았습니다.",
                    banner_kind="danger",
                    status_code=400,
                )
            token = load_notion_token(self.paths)
            if not token:
                return self._render_collector_route(
                    user,
                    display_name,
                    csrf_token,
                    reauth_fresh,
                    qs,
                    banner_message="공용 Notion API 토큰이 없습니다. 상단 '내 계정·연동(/account)'에서 개인 토큰 연동을 등록하거나 .zip 업로드를 이용하세요.",
                    banner_kind="danger",
                    status_code=400,
                )
            max_pages = max(1, min(int(form_data.get("max_pages") or "30"), 100))
            try:
                live_docs = fetch_notion_tree_live(
                    str(root_id),
                    token=token,
                    max_pages=max_pages,
                    transport=self.notion_transport,
                )
                run_res = collect_documents_for_department(
                    self.store,
                    self.paths,
                    dept_code=dept_code,
                    source_mode="notion_api",
                    actor_user_id=user.user_id,
                    documents=live_docs,
                    salt=self.phi_salt,
                )
            except (ValueError, RuntimeError) as exc:
                return self._render_collector_route(
                    user,
                    display_name,
                    csrf_token,
                    reauth_fresh,
                    qs,
                    banner_message=f"Notion API 수집 오류: {exc}",
                    banner_kind="danger",
                    status_code=502,
                )
            return self._redirect(f"/collector?run={run_res['run_id']}", status=303)

        if path == "/collector/telegram/bot-token" and norm_method == "POST":
            if user.role != Role.SUPER_ADMIN:
                return self._error(403, "텔레그램 봇 토큰 관리는 최고관리자(SuperAdmin)만 가능합니다.", user, display_name, csrf_token, reauth_fresh)
            raw_tok = form_data.get("bot_token", "").strip()
            save_telegram_bot_token(self.paths, raw_tok)
            self.store.log_audit(
                user.user_id,
                "collector_telegram_token_update",
                "connector",
                "telegram",
                "allow:token_saved" if raw_tok else "allow:token_cleared",
                {"configured": bool(raw_tok)},
            )
            return self._redirect("/collector?tg_token_saved=1", status=303)

        if path == "/collector/telegram/sync" and norm_method == "POST":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "자료 수집 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            conn_id = form_data.get("connection_id", "").strip()
            if conn_id:
                uconn = get_user_connection(self.store, user.user_id, conn_id)
                if uconn is None or uconn.get("provider") != "telegram":
                    return self._error(404, "본인 계정의 텔레그램 연동을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                target_dept = str(uconn.get("dept_code") or "").strip().lower()
                dept = get_department(self.store, target_dept) if target_dept else None
                if dept is None:
                    return self._render_collector_route(
                        user, display_name, csrf_token, reauth_fresh, qs,
                        banner_message="선택한 텔레그램 연동에 수집 대상 부서가 지정되지 않았습니다. /account에서 수정해 주세요.",
                        banner_kind="danger", status_code=400,
                    )
                if not _can_collect_for_department(user, dept):
                    return self._error(403, f"해당 부서({dept['dept_name']})에 수집할 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
                tok = load_connection_secret(self.paths, user.user_id, conn_id) or load_telegram_bot_token(self.paths)
                if not tok:
                    return self._render_collector_route(
                        user, display_name, csrf_token, reauth_fresh, qs,
                        banner_message="선택한 연동에 Telegram Bot 토큰이 등록되지 않았습니다.",
                        banner_kind="danger", status_code=400,
                    )
                flt_chat = str(uconn.get("root_resource_id") or "").strip() or None
                try:
                    tg_res = sync_telegram_updates(
                        self.store,
                        self.paths,
                        token=tok,
                        actor_user_id=user.user_id,
                        salt=self.phi_salt,
                        cursor_name=f"telegram_conn:{conn_id}",
                        default_dept_code=target_dept,
                        auto_bind_dept=True,
                        filter_chat_id=flt_chat,
                        source_conn_id=conn_id,
                        transport=self.telegram_transport,
                    )
                    mark_connection_synced(self.store, user.user_id, conn_id, ok=True)
                except (ValueError, RuntimeError) as exc:
                    mark_connection_synced(self.store, user.user_id, conn_id, ok=False, error=str(exc))
                    return self._render_collector_route(
                        user, display_name, csrf_token, reauth_fresh, qs,
                        banner_message=f"개인 텔레그램 연동 수집 오류: {exc}",
                        banner_kind="danger", status_code=502,
                    )
            else:
                if user.role not in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER):
                    return self._error(403, "전사 텔레그램 봇 동기화 실행 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
                tok = load_telegram_bot_token(self.paths)
                if not tok:
                    return self._render_collector_route(
                        user, display_name, csrf_token, reauth_fresh, qs,
                        banner_message="전사 Telegram Bot 토큰이 설정되지 않았습니다. 아래 설정란 또는 /account 개인 연동에 Bot 토큰을 등록해 주세요.",
                        banner_kind="danger", status_code=400,
                    )
                default_dept = form_data.get("default_dept_code", "").strip().lower() or None
                if default_dept:
                    dept = get_department(self.store, default_dept)
                    if dept is None:
                        return self._error(400, "존재하지 않는 부서 코드입니다.", user, display_name, csrf_token, reauth_fresh)
                    if not _can_collect_for_department(user, dept):
                        return self._error(403, f"해당 부서({dept['dept_name']})에 수집할 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
                try:
                    tg_res = sync_telegram_updates(
                        self.store,
                        self.paths,
                        token=tok,
                        actor_user_id=user.user_id,
                        salt=self.phi_salt,
                        cursor_name="telegram_bot",
                        default_dept_code=default_dept,
                        auto_bind_dept=bool(default_dept),
                        transport=self.telegram_transport,
                    )
                except (ValueError, RuntimeError) as exc:
                    return self._render_collector_route(
                        user, display_name, csrf_token, reauth_fresh, qs,
                        banner_message=f"텔레그램 Bot API 동기화 오류: {exc}",
                        banner_kind="danger", status_code=502,
                    )
            if tg_res.get("runs"):
                return self._redirect(f"/collector?run={tg_res['runs'][-1]['run_id']}", status=303)
            return self._redirect(
                f"/collector?tg_synced=1&tg_chats={tg_res['chats_discovered']}&tg_msgs={tg_res['messages_saved']}",
                status=303,
            )

        if path == "/collector/telegram/bind" and norm_method == "POST":
            if user.role not in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER):
                return self._error(403, "텔레그램 채팅방 부서 매핑 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            chat_key = form_data.get("chat_key", "").strip()
            dept_code = form_data.get("dept_code", "").strip().lower()
            dept = get_department(self.store, dept_code)
            if dept is None:
                return self._error(400, "존재하지 않는 부서 코드입니다.", user, display_name, csrf_token, reauth_fresh)
            if not _can_collect_for_department(user, dept):
                return self._error(403, f"해당 부서({dept['dept_name']})에 채팅방을 연결할 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            pseudo = form_data.get("pseudonymize_speakers") == "1"
            try:
                bind_telegram_chat_department(
                    self.store,
                    chat_key=chat_key,
                    dept_code=dept_code,
                    actor_user_id=user.user_id,
                    pseudonymize_speakers=pseudo,
                )
                run_res = flush_telegram_chat_to_archive(
                    self.store,
                    self.paths,
                    chat_key=chat_key,
                    actor_user_id=user.user_id,
                    salt=self.phi_salt,
                )
            except ValueError as exc:
                return self._render_collector_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message=f"텔레그램 방 매핑 실패: {exc}",
                    banner_kind="danger", status_code=400,
                )
            if run_res:
                return self._redirect(f"/collector?run={run_res['run_id']}", status=303)
            return self._redirect("/collector?tg_bound=1", status=303)

        if path == "/collector/telegram/upload-export" and norm_method == "POST":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "자료 수집 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            dept_code = form_data.get("dept_code", "").strip().lower()
            dept = get_department(self.store, dept_code)
            if dept is None:
                return self._error(400, "존재하지 않는 부서 코드입니다.", user, display_name, csrf_token, reauth_fresh)
            if not _can_collect_for_department(user, dept):
                return self._error(403, f"해당 부서({dept['dept_name']})에 수집할 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            file_entry = uploaded_files.get("telegram_export")
            if file_entry is None or not file_entry[1]:
                return self._render_collector_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message="업로드할 Telegram Desktop 내보내기(.json / .zip) 파일을 선택해 주세요.",
                    banner_kind="danger", status_code=400,
                )
            up_filename, up_bytes = file_entry
            pseudo = form_data.get("pseudonymize_speakers") == "1"
            try:
                exp_res = import_telegram_export_for_department(
                    self.store,
                    self.paths,
                    filename=up_filename or "result.json",
                    raw_bytes=up_bytes,
                    dept_code=dept_code,
                    actor_user_id=user.user_id,
                    salt=self.phi_salt,
                    pseudonymize_speakers=pseudo,
                )
            except ValueError as exc:
                return self._render_collector_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message=f"텔레그램 내보내기 수집 실패: {exc}",
                    banner_kind="danger", status_code=400,
                )
            if exp_res.get("runs"):
                return self._redirect(f"/collector?run={exp_res['runs'][-1]['run_id']}", status=303)
            return self._redirect(
                f"/collector?tg_synced=1&tg_chats={exp_res['chats_imported']}&tg_msgs={exp_res['messages_saved']}",
                status=303,
            )

        if path == "/account" and norm_method == "GET":
            return self._render_account_route(user, display_name, csrf_token, reauth_fresh, qs)

        if path == "/account/profile" and norm_method == "POST":
            new_name = form_data.get("display_name", "").strip()
            email = form_data.get("email", "").strip()
            job_title = form_data.get("job_title", "").strip()
            dept_code = form_data.get("dept_code", "").strip().lower()
            try:
                self.store.update_own_profile(
                    user.user_id,
                    display_name=new_name,
                    email=email,
                    job_title=job_title,
                    dept_code=dept_code,
                )
            except ValueError as exc:
                return self._render_account_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message=f"프로필 저장 오류: {exc}", banner_kind="danger", status_code=400,
                )
            return self._redirect("/account?profile_saved=1", status=303)

        if path == "/account/password" and norm_method == "POST":
            cur_pw = form_data.get("current_password", "")
            new_pw = form_data.get("new_password", "")
            cfm_pw = form_data.get("confirm_password", "")
            if new_pw != cfm_pw:
                return self._render_account_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message="새 비밀번호와 확인 입력이 일치하지 않습니다.", banner_kind="danger", status_code=400,
                )
            ok, code = self.store.change_own_password(user.user_id, current_password=cur_pw, new_password=new_pw)
            if not ok:
                err_txt = (
                    "현재 비밀번호가 올바르지 않습니다."
                    if code == "deny:wrong_current_password"
                    else "새 비밀번호는 8자 이상이어야 합니다."
                )
                return self._render_account_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message=err_txt, banner_kind="danger", status_code=400,
                )
            return self._redirect("/account?pw_changed=1", status=303)

        if path == "/account/totp" and norm_method == "POST":
            totp_info = self.store.enroll_user_totp(user.user_id)
            return self._render_account_route(
                user, display_name, csrf_token, reauth_fresh, qs,
                totp_setup=totp_info,
                banner_message="TOTP 2차 인증 시크릿이 발급되었습니다. 아래 코드를 인증 앱에 등록하세요.",
            )

        if path == "/account/connections" and norm_method == "POST":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "외부 계정은 개인 수집 연동을 등록할 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
            dept_code = form_data.get("dept_code", "").strip().lower()
            dept = get_department(self.store, dept_code)
            if dept is None:
                return self._render_account_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message="유효한 수집 대상 부서를 선택해 주세요.", banner_kind="danger", status_code=400,
                )
            if not _can_collect_for_department(user, dept):
                return self._error(403, f"해당 부서({dept['dept_name']})에 연동을 연결할 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            max_pages = max(1, min(int(form_data.get("max_pages") or "30"), 100))
            try:
                create_user_connection(
                    self.store,
                    self.paths,
                    user_id=user.user_id,
                    provider=form_data.get("provider", "notion"),
                    connection_label=form_data.get("connection_label", ""),
                    dept_code=dept_code,
                    account_hint=form_data.get("account_hint", ""),
                    root_resource_id=form_data.get("root_resource_id", ""),
                    root_resource_label=form_data.get("root_resource_label", ""),
                    secret_value=form_data.get("secret_value", ""),
                    max_pages=max_pages,
                )
            except ValueError as exc:
                return self._render_account_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message=f"연동 저장 오류: {exc}", banner_kind="danger", status_code=400,
                )
            return self._redirect("/account?conn_saved=1", status=303)

        if path.startswith("/account/connections/") and norm_method == "POST":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "외부 계정은 연동을 제어할 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
            parts = [p for p in path.split("/") if p]
            if len(parts) != 4:
                return self._error(404, "잘못된 연동 요청 경로입니다.", user, display_name, csrf_token, reauth_fresh)
            conn_id = unquote(parts[2])
            action_seg = parts[3]
            uconn = get_user_connection(self.store, user.user_id, conn_id)
            if uconn is None:
                return self._error(404, "본인 계정의 연동을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)

            if action_seg == "delete":
                delete_user_connection(self.store, self.paths, user_id=user.user_id, conn_id=conn_id)
                return self._redirect("/account?conn_deleted=1", status=303)

            if action_seg == "test":
                tok = load_connection_secret(self.paths, user.user_id, conn_id)
                if not tok:
                    mark_connection_test_result(self.store, user.user_id, conn_id, ok=False, error="missing_token")
                    return self._render_account_route(
                        user, display_name, csrf_token, reauth_fresh, qs,
                        banner_message="연결 테스트 실패: 이 연동에 개인 API 토큰이 입력되지 않았습니다.",
                        banner_kind="danger", status_code=400,
                    )
                if uconn["provider"] == "telegram":
                    try:
                        info = test_telegram_bot_live(tok, transport=self.telegram_transport)
                        priv_note = "그룹 전체 읽기 허용" if info.get("can_read_all_group_messages") else "Privacy 해제 권장"
                        hint = f"@{info.get('username') or info.get('first_name')} ({priv_note})"
                        mark_connection_test_result(self.store, user.user_id, conn_id, ok=True, account_hint=hint)
                    except (ValueError, RuntimeError) as exc:
                        mark_connection_test_result(self.store, user.user_id, conn_id, ok=False, error=str(exc))
                        return self._render_account_route(
                            user, display_name, csrf_token, reauth_fresh, qs,
                            banner_message=f"Telegram Bot 연결 테스트 실패: {exc}", banner_kind="danger", status_code=502,
                        )
                    return self._redirect("/account?conn_tested=1", status=303)
                if uconn["provider"] != "notion":
                    mark_connection_test_result(self.store, user.user_id, conn_id, ok=True)
                    return self._redirect("/account?conn_tested=1", status=303)
                try:
                    info = test_notion_token_live(tok, transport=self.notion_transport)
                    hint = f"{info.get('workspace_name') or 'Notion'} ({info.get('bot_name')})"
                    mark_connection_test_result(self.store, user.user_id, conn_id, ok=True, account_hint=hint)
                except (ValueError, RuntimeError) as exc:
                    mark_connection_test_result(self.store, user.user_id, conn_id, ok=False, error=str(exc))
                    return self._render_account_route(
                        user, display_name, csrf_token, reauth_fresh, qs,
                        banner_message=f"Notion 연결 테스트 실패: {exc}", banner_kind="danger", status_code=502,
                    )
                return self._redirect("/account?conn_tested=1", status=303)

            if action_seg == "collect":
                target_dept = str(uconn.get("dept_code") or "").strip().lower()
                dept = get_department(self.store, target_dept) if target_dept else None
                if dept is None:
                    return self._render_account_route(
                        user, display_name, csrf_token, reauth_fresh, qs,
                        banner_message="수집 대상 부서가 지정되지 않았습니다.", banner_kind="danger", status_code=400,
                    )
                if not _can_collect_for_department(user, dept):
                    return self._error(403, f"해당 부서({dept['dept_name']})에 수집할 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
                if uconn["provider"] == "telegram":
                    tok = load_connection_secret(self.paths, user.user_id, conn_id)
                    if not tok:
                        return self._render_account_route(
                            user, display_name, csrf_token, reauth_fresh, qs,
                            banner_message="Telegram Bot 토큰이 필요합니다.", banner_kind="danger", status_code=400,
                        )
                    flt_chat = str(uconn.get("root_resource_id") or "").strip() or None
                    try:
                        tg_res = sync_telegram_updates(
                            self.store,
                            self.paths,
                            token=tok,
                            actor_user_id=user.user_id,
                            salt=self.phi_salt,
                            cursor_name=f"telegram_conn:{conn_id}",
                            default_dept_code=target_dept,
                            auto_bind_dept=True,
                            filter_chat_id=flt_chat,
                            source_conn_id=conn_id,
                            transport=self.telegram_transport,
                        )
                        mark_connection_synced(self.store, user.user_id, conn_id, ok=True)
                    except (ValueError, RuntimeError) as exc:
                        mark_connection_synced(self.store, user.user_id, conn_id, ok=False, error=str(exc))
                        return self._render_account_route(
                            user, display_name, csrf_token, reauth_fresh, qs,
                            banner_message=f"텔레그램 수집 실패: {exc}", banner_kind="danger", status_code=502,
                        )
                    if tg_res.get("runs"):
                        return self._redirect(f"/collector?run={tg_res['runs'][-1]['run_id']}", status=303)
                    return self._redirect(
                        f"/collector?tg_synced=1&tg_chats={tg_res['chats_discovered']}&tg_msgs={tg_res['messages_saved']}",
                        status=303,
                    )
                if uconn["provider"] != "notion":
                    return self._render_account_route(
                        user, display_name, csrf_token, reauth_fresh, qs,
                        banner_message="현재 원클릭 실시간 API 수집은 Notion 연동을 지원합니다.", banner_kind="danger", status_code=400,
                    )
                tok = load_connection_secret(self.paths, user.user_id, conn_id)
                root_id = str(uconn.get("root_resource_id") or "").strip()
                if not tok:
                    return self._render_account_route(
                        user, display_name, csrf_token, reauth_fresh, qs,
                        banner_message="개인 Notion 토큰 또는 OAuth 인증 토큰이 필요합니다.", banner_kind="danger", status_code=400,
                    )
                cfg = uconn.get("config") or {}
                max_pages = max(1, min(int(cfg.get("max_pages") or 30), 100))
                try:
                    if root_id:
                        live_docs = fetch_notion_tree_live(root_id, token=tok, max_pages=max_pages, transport=self.notion_transport)
                    else:
                        live_docs = fetch_notion_accessible_pages_live(token=tok, max_pages=max_pages, transport=self.notion_transport)
                    run_res = collect_documents_for_department(
                        self.store,
                        self.paths,
                        dept_code=target_dept,
                        source_mode=f"user_conn:{uconn['provider']}",
                        actor_user_id=user.user_id,
                        documents=live_docs,
                        salt=self.phi_salt,
                    )
                    mark_connection_synced(self.store, user.user_id, conn_id, ok=True)
                except (ValueError, RuntimeError) as exc:
                    mark_connection_synced(self.store, user.user_id, conn_id, ok=False, error=str(exc))
                    return self._render_account_route(
                        user, display_name, csrf_token, reauth_fresh, qs,
                        banner_message=f"수집 실패: {exc}", banner_kind="danger", status_code=502,
                    )
                return self._redirect(f"/collector?run={run_res['run_id']}", status=303)

            return self._error(404, "알 수 없는 연동 액션입니다.", user, display_name, csrf_token, reauth_fresh)

        if path == "/account/oauth/notion/app" and norm_method == "POST":
            if user.role != Role.SUPER_ADMIN:
                return self._error(403, "Notion OAuth 앱 설정은 최고관리자만 변경할 수 있습니다.", user, display_name, csrf_token, reauth_fresh)
            try:
                save_notion_oauth_app(
                    self.paths,
                    client_id=form_data.get("client_id", ""),
                    client_secret=form_data.get("client_secret", ""),
                    redirect_uri=form_data.get("redirect_uri", "") or DEFAULT_NOTION_OAUTH_REDIRECT,
                )
            except ValueError as exc:
                return self._render_account_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message=f"OAuth 앱 설정 오류: {exc}", banner_kind="danger", status_code=400,
                )
            self.store.log_audit(user.user_id, "notion_oauth_app_save", "connector", "notion", "allow:oauth_app_saved", {})
            return self._redirect("/account?oauth_app_saved=1", status=303)

        if path == "/account/oauth/notion/start" and norm_method == "POST":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "외부 계정은 Notion 연동을 연결할 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
            app_cfg = load_notion_oauth_app(self.paths)
            if not app_cfg:
                return self._render_account_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message="먼저 최고관리자 화면에서 Notion OAuth 클라이언트 ID와 시크릿을 등록해 주세요.",
                    banner_kind="danger", status_code=400,
                )
            dept_code = form_data.get("dept_code", "").strip().lower()
            dept = get_department(self.store, dept_code)
            if dept is None:
                return self._render_account_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message="유효한 수집 대상 부서를 선택해 주세요.", banner_kind="danger", status_code=400,
                )
            if not _can_collect_for_department(user, dept):
                return self._error(403, f"해당 부서({dept['dept_name']})에 연동을 연결할 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)

            raw_root = form_data.get("root_resource_id", "").strip()
            norm_root = normalize_notion_id(raw_root) or "" if raw_root else ""
            if raw_root and not norm_root:
                return self._render_account_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message="유효하지 않은 Notion 페이지 URL/ID입니다. 비워두면 OAuth 승인 페이지 전체가 수집됩니다.",
                    banner_kind="danger", status_code=400,
                )
            conn_label = form_data.get("connection_label", "").strip() or f"{display_name} Notion ({dept['dept_name']})"
            max_pages = max(1, min(int(form_data.get("max_pages") or "30"), 100))
            return_host = (_get_header(req_headers, "Host") or "").strip().lower()
            raw_state = create_notion_oauth_state(
                self.store,
                user_id=user.user_id,
                dept_code=dept_code,
                connection_label=conn_label,
                root_resource_id=norm_root,
                root_resource_label=form_data.get("root_resource_label", "").strip(),
                max_pages=max_pages,
                return_host=return_host,
            )
            return self._redirect(f"/account/oauth/notion/launch?state={raw_state}", status=303)

        if path == "/account/oauth/notion/launch" and norm_method == "GET":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "외부 계정은 Notion 연동을 연결할 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
            raw_state = qs.get("state", [""])[0].strip()
            st_row = peek_notion_oauth_state_for_user(self.store, raw_state=raw_state, user_id=user.user_id)
            if st_row is None:
                return self._render_account_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message="OAuth 요청 상태가 만료되었거나 유효하지 않습니다. 다시 시도해 주세요.",
                    banner_kind="danger", status_code=400,
                )
            app_cfg = load_notion_oauth_app(self.paths)
            if not app_cfg:
                return self._redirect("/account", status=302)
            auth_url = build_notion_oauth_authorize_url(
                client_id=app_cfg["client_id"],
                redirect_uri=app_cfg["redirect_uri"],
                state=raw_state,
            )
            dept = get_department(self.store, str(st_row["dept_code"]))
            dept_name = str(dept["dept_name"]) if dept else str(st_row["dept_code"])
            return self._html(
                200,
                render_notion_oauth_launch_page(
                    user=user,
                    display_name=display_name,
                    csrf_token=csrf_token,
                    reauth_fresh=reauth_fresh,
                    auth_url=auth_url,
                    connection_label=str(st_row["connection_label"]),
                    dept_name=dept_name,
                ),
            )

        if path == "/account/oauth/notion/callback" and norm_method == "GET":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "외부 계정은 Notion 연동을 연결할 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
            err_param = qs.get("error", [""])[0].strip()
            if err_param:
                return self._render_account_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message=f"Notion 인증이 취소되었거나 거부되었습니다 ({err_param}).",
                    banner_kind="danger", status_code=400,
                )
            raw_state = qs.get("state", [""])[0].strip()
            code_param = qs.get("code", [""])[0].strip()
            if not raw_state or not code_param:
                return self._render_account_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message="Notion OAuth 응답에 code 또는 state 값이 없습니다.",
                    banner_kind="danger", status_code=400,
                )
            st_row = consume_notion_oauth_state(self.store, raw_state=raw_state, user_id=user.user_id)
            if st_row is None:
                self.store.log_audit(user.user_id, "notion_oauth_cb", "user_connection", "oauth", "deny:invalid_or_expired_state", {})
                return self._error(403, "Notion OAuth 보안 상태값(state)이 만료되었거나 다른 계정의 요청입니다.", user, display_name, csrf_token, reauth_fresh)
            app_cfg = load_notion_oauth_app(self.paths)
            if not app_cfg:
                return self._render_account_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message="Notion OAuth 앱 설정이 누락되어 토큰 교환을 진행할 수 없습니다.",
                    banner_kind="danger", status_code=400,
                )
            try:
                tok_info = exchange_notion_oauth_code(
                    client_id=app_cfg["client_id"],
                    client_secret=app_cfg["client_secret"],
                    code=code_param,
                    redirect_uri=app_cfg["redirect_uri"],
                    transport=self.notion_transport,
                )
            except (ValueError, RuntimeError) as exc:
                return self._render_account_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message=f"Notion OAuth 토큰 교환 실패: {exc}",
                    banner_kind="danger", status_code=502,
                )

            ws_name = tok_info.get("workspace_name") or "Notion"
            owner_hint = tok_info.get("owner_email") or tok_info.get("owner_name") or ""
            hint_str = f"{ws_name} (OAuth: {owner_hint})" if owner_hint else f"{ws_name} (OAuth)"
            create_user_connection(
                self.store,
                self.paths,
                user_id=user.user_id,
                provider="notion",
                connection_label=str(st_row["connection_label"]),
                dept_code=str(st_row["dept_code"]),
                account_hint=hint_str,
                root_resource_id=str(st_row.get("root_resource_id") or ""),
                root_resource_label=str(st_row.get("root_resource_label") or ""),
                secret_value=str(tok_info["access_token"]),
                max_pages=int(st_row.get("max_pages") or 30),
            )
            return self._redirect("/account?oauth_ok=1", status=303)

        if path == "/users" and norm_method == "GET":
            if user.role not in (Role.SUPER_ADMIN, Role.EXECUTIVE):
                return self._error(403, "사용자·권한 관리는 관리자 또는 경영진만 접근할 수 있습니다.", user, display_name, csrf_token, reauth_fresh)
            return self._render_users_route(user, display_name, csrf_token, reauth_fresh, qs)

        if path == "/users/create" and norm_method == "POST":
            if user.role not in (Role.SUPER_ADMIN, Role.EXECUTIVE):
                return self._error(403, "계정 생성 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            try:
                target_role = Role(form_data.get("role", Role.STAFF.value).strip())
            except ValueError:
                return self._render_users_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message="유효하지 않은 권한(Role)입니다.", banner_kind="danger", status_code=400,
                )
            ents = tuple(x.strip() for x in form_data.get("allowed_entities", "").split(",") if x.strip())
            doms = tuple(x.strip() for x in form_data.get("allowed_domains", "").split(",") if x.strip())
            ok, code = self.store.admin_create_user(
                user,
                user_id=form_data.get("user_id", ""),
                display_name=form_data.get("display_name", ""),
                role=target_role,
                password=form_data.get("password", ""),
                dept_code=form_data.get("dept_code", ""),
                email=form_data.get("email", ""),
                job_title=form_data.get("job_title", ""),
                allowed_entities=ents,
                allowed_domains=doms,
                must_change_password=(form_data.get("must_change_password") == "1"),
            )
            if not ok:
                status_c = 403 if "only" in code or "permitted" in code else 400
                return self._render_users_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message=f"사용자 생성 실패 ({code})", banner_kind="danger", status_code=status_c,
                )
            return self._redirect("/users?created=1", status=303)

        if path == "/users/invite" and norm_method == "POST":
            if user.role != Role.SUPER_ADMIN:
                return self._error(403, "초대 토큰 발급은 최고관리자만 가능합니다.", user, display_name, csrf_token, reauth_fresh)
            try:
                target_role = Role(form_data.get("role", Role.STAFF.value).strip())
            except ValueError:
                return self._error(400, "유효하지 않은 역할입니다.", user, display_name, csrf_token, reauth_fresh)
            ents = tuple(x.strip() for x in form_data.get("allowed_entities", "").split(",") if x.strip())
            doms = tuple(x.strip() for x in form_data.get("allowed_domains", "").split(",") if x.strip())
            ok, code, inv_payload = self.store.create_invite_token(
                user,
                role=target_role,
                allowed_entities=ents,
                allowed_domains=doms,
                max_uses=max(1, min(int(form_data.get("max_uses") or "1"), 20)),
            )
            if not ok or inv_payload is None:
                return self._render_users_route(
                    user, display_name, csrf_token, reauth_fresh, qs,
                    banner_message=f"초대 발급 거부 ({code}) — 상단 '대외비 재인증' 후 다시 시도해 주세요.",
                    banner_kind="danger",
                    status_code=403,
                )
            return self._render_users_route(
                user, display_name, csrf_token, reauth_fresh, qs,
                issued_invite=inv_payload,
                banner_message="1회용 초대 토큰이 발급되었습니다.",
            )

        if path.startswith("/users/") and norm_method == "POST":
            if user.role not in (Role.SUPER_ADMIN, Role.EXECUTIVE):
                return self._error(403, "사용자 수정 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            parts = [p for p in path.split("/") if p]
            if len(parts) != 3:
                return self._error(404, "잘못된 사용자 관리 경로입니다.", user, display_name, csrf_token, reauth_fresh)
            target_uid = unquote(parts[1])
            action_seg = parts[2]
            if action_seg == "update":
                try:
                    target_role = Role(form_data.get("role", Role.STAFF.value).strip())
                except ValueError:
                    return self._error(400, "유효하지 않은 역할입니다.", user, display_name, csrf_token, reauth_fresh)
                ents = tuple(x.strip() for x in form_data.get("allowed_entities", "").split(",") if x.strip())
                doms = tuple(x.strip() for x in form_data.get("allowed_domains", "").split(",") if x.strip())
                ok, code = self.store.admin_update_user(
                    user,
                    target_user_id=target_uid,
                    display_name=form_data.get("display_name", target_uid),
                    role=target_role,
                    dept_code=form_data.get("dept_code", ""),
                    email=form_data.get("email", ""),
                    job_title=form_data.get("job_title", ""),
                    allowed_entities=ents,
                    allowed_domains=doms,
                    is_active=form_data.get("is_active", "1") == "1",
                )
                if not ok:
                    status_c = 403 if "only" in code or "permitted" in code else 400
                    return self._render_users_route(
                        user, display_name, csrf_token, reauth_fresh, qs,
                        banner_message=f"사용자 수정 거부 ({code})", banner_kind="danger", status_code=status_c,
                    )
                return self._redirect("/users?updated=1", status=303)

            if action_seg == "reset-password":
                rec = self.store.get_user_record(target_uid)
                if rec is None:
                    return self._error(404, "사용자를 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                is_random = form_data.get("mode") == "random_temp"
                new_pw = generate_temp_password() if is_random else form_data.get("new_password", "")
                force_pw_chg = True if (is_random or form_data.get("must_change_password") == "1") else None
                ok, code = self.store.admin_update_user(
                    user,
                    target_user_id=target_uid,
                    display_name=str(rec["display_name"]),
                    role=Role(str(rec["role"])),
                    dept_code=str(rec.get("dept_code") or ""),
                    email=str(rec.get("email") or ""),
                    job_title=str(rec.get("job_title") or ""),
                    allowed_entities=tuple(rec.get("allowed_entities") or ()),
                    allowed_domains=tuple(rec.get("allowed_domains") or ()),
                    is_active=bool(rec.get("is_active", True)),
                    reset_password=new_pw if new_pw else None,
                    unlock=True,
                    must_change_password=force_pw_chg,
                )
                if not ok:
                    status_c = 403 if "only" in code or "permitted" in code else 400
                    return self._render_users_route(
                        user, display_name, csrf_token, reauth_fresh, qs,
                        banner_message=f"비밀번호 초기화/잠금 해제 실패 ({code})", banner_kind="danger", status_code=status_c,
                    )
                if is_random:
                    self.store.delete_user_sessions(target_uid)
                    return self._render_users_route(
                        user, display_name, csrf_token, reauth_fresh, qs,
                        issued_temp_pw={"user_id": target_uid, "temp_password": new_pw},
                        banner_message=f"{target_uid} 계정의 임시 비밀번호가 무작위로 초기화되었습니다. 최초 로그인 시 새 비밀번호 지정 화면이 열립니다.",
                    )
                return self._redirect("/users?pw_reset=1", status=303)

            return self._error(404, "알 수 없는 사용자 관리 액션입니다.", user, display_name, csrf_token, reauth_fresh)

        if path == "/archive/upload" and norm_method == "POST":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "외부 계정은 자료실에 문서를 등록할 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
            title_val = form_data.get("title", "").strip()
            body_val = form_data.get("body", "").strip()
            if not title_val or not body_val:
                return self._error(400, "문서 제목과 본문을 모두 입력하세요.", user, display_name, csrf_token, reauth_fresh)
            raw_sens = form_data.get("sensitivity", Sensitivity.L3_INTERNAL.value)
            sens = Sensitivity.L2_ENTITY_RESTRICTED if raw_sens == Sensitivity.L2_ENTITY_RESTRICTED.value else Sensitivity.L3_INTERNAL
            target_entity: str | None = None
            if sens == Sensitivity.L2_ENTITY_RESTRICTED:
                if user.allowed_entities and "*" not in user.allowed_entities:
                    target_entity = sorted(user.allowed_entities)[0]
                else:
                    target_entity = "KR_TU_GANGNAM"
            item_id = f"upload_{abs(hash((user.user_id, title_val, body_val[:40]))) % 10**10}"
            ingest_raw_file(
                self.store,
                self.paths,
                item_id=item_id,
                source_type="file",
                domain="dental" if target_entity else "ops",
                entity_id=target_entity,
                sensitivity=sens,
                title=title_val[:120],
                filename=f"{item_id}.md",
                raw_bytes=body_val.encode("utf-8"),
                salt=self.phi_salt,
            )
            self.store.log_audit(user.user_id, "archive_upload", "archive_item", item_id, "allow:uploaded", {"sensitivity": sens.value})
            return self._redirect("/archive?uploaded=1", status=303)

        if path.startswith("/archive/") and norm_method == "GET":
            parts = [p for p in path.split("/") if p]
            if len(parts) == 3 and parts[0] == "archive" and parts[2] == "download":
                item_id = unquote(parts[1])
                item = get_archive_item(self.store, user, item_id)
                if item is None:
                    return self._error(404, "열람 권한이 없거나 문서를 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                md_text = f"# {item['title']}\n\n{item['body_clean']}\n"
                if scan_text_for_phi(md_text):
                    return self._error(403, "개인정보(PHI) 보안 정책에 의해 다운로드가 차단되었습니다.", user, display_name, csrf_token, reauth_fresh)
                safe_fname = "".join(ch if (ch.isalnum() or ch in ("-", "_")) else "_" for ch in str(item["id"]))[:48] + ".md"
                hdrs = _security_headers()
                hdrs["Content-Disposition"] = f'attachment; filename="{safe_fname}"'
                return WebResponse(200, "text/markdown; charset=utf-8", md_text.encode("utf-8"), hdrs)
            if len(parts) == 2 and parts[0] == "archive":
                item_id = unquote(parts[1])
                item = get_archive_item(self.store, user, item_id)
                if item is None:
                    return self._error(404, "열람 권한이 없거나 문서를 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                html_body = render_archive_detail_page(
                    user=user,
                    display_name=display_name,
                    csrf_token=csrf_token,
                    reauth_fresh=reauth_fresh,
                    item=item,
                )
                return self._html(200, html_body)

        if path == "/api/archive/search" and norm_method == "GET":
            query = qs.get("q", [""])[0]
            source = qs.get("source", ["all"])[0]
            items = search_archive(
                self.store,
                user,
                query,
                source_type=None if source == "all" else source,
                log_zero_hit=True,
            )
            return self._json(200, {"count": len(items), "items": items})

        if path == "/reports" and norm_method == "GET":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "외부 투자자 또는 파트너는 내부 보고서에 접근할 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
            return self._render_reports_route(user, display_name, csrf_token, reauth_fresh, banner_message=qs.get("msg", [""])[0] or None)

        if path == "/reports/feedback" and norm_method == "POST":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "보고서 피드백 등록 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            try:
                submit_signal(
                    self.store,
                    user,
                    source="report_feedback",
                    tag=form_data.get("tag", "narrative"),
                    report_id=form_data.get("report_id") or None,
                    domain=form_data.get("domain", "dental"),
                    note=form_data.get("note", ""),
                )
            except ValueError as exc:
                return self._error(400, f"입력 오류: {exc}", user, display_name, csrf_token, reauth_fresh)
            return self._redirect("/evolve?saved=1", status=303)

        if path == "/evolve" and norm_method == "GET":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "자가발전 콘솔 접근 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            msg = "피드백 신호가 자가발전 큐에 등록되었습니다." if qs.get("saved") else (
                "제안 심의 결과가 메모리에 반영되었습니다." if qs.get("decided") else None
            )
            html_body = render_evolve_page(
                user=user,
                display_name=display_name,
                csrf_token=csrf_token,
                reauth_fresh=reauth_fresh,
                signals=list_signals(self.store),
                proposals=list_proposals(self.store),
                memories=list_memories(self.store),
                banner_message=msg,
            )
            return self._html(200, html_body)

        if path.startswith("/evolve/proposals/") and path.endswith("/decide") and norm_method == "POST":
            parts = [p for p in path.split("/") if p]
            if len(parts) != 4:
                return self._error(404, "제안을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
            proposal_id = unquote(parts[2])
            approve = form_data.get("action") == "promote"
            ok, code = decide_proposal(
                self.store,
                user,
                proposal_id=proposal_id,
                approve=approve,
                decision_note=form_data.get("decision_note", ""),
            )
            if not ok:
                status = 404 if code == "error:proposal_not_found" else 403
                return self._error(status, f"제안 심의 거부 ({code})", user, display_name, csrf_token, reauth_fresh)
            return self._redirect("/evolve?decided=1", status=303)

        if path == "/admin/invites" and norm_method == "POST":
            req_data = json_data if json_data else form_data
            try:
                target_role = Role(str(req_data.get("role") or Role.STAFF.value))
            except ValueError:
                return self._json(400, {"error": "invalid_role"})
            raw_ents = str(req_data.get("allowed_entities") or "")
            raw_doms = str(req_data.get("allowed_domains") or "")
            ents = tuple(x.strip() for x in raw_ents.split(",") if x.strip()) if isinstance(req_data.get("allowed_entities"), str) else tuple(req_data.get("allowed_entities") or ())
            doms = tuple(x.strip() for x in raw_doms.split(",") if x.strip()) if isinstance(req_data.get("allowed_domains"), str) else tuple(req_data.get("allowed_domains") or ())
            ok, code, inv_payload = self.store.create_invite_token(
                user,
                role=target_role,
                allowed_entities=ents,
                allowed_domains=doms,
                max_uses=int(req_data.get("max_uses") or 1),
            )
            if not ok or inv_payload is None:
                return self._json(403, {"error": code})
            return self._json(200, inv_payload)

        if path == "/api/oauth/authorize" and norm_method == "POST":
            req_data: dict[str, Any] = json_data if json_data else form_data
            raw_scope = str(req_data.get("scope") or "archive.read")
            scopes = [s for s in raw_scope.replace(",", " ").split() if s]
            try:
                auth_code = create_authorization_code(
                    self.store,
                    user,
                    client_id=str(req_data.get("client_id") or ""),
                    scopes=scopes,
                    code_challenge=str(req_data.get("code_challenge") or ""),
                    code_challenge_method=str(req_data.get("code_challenge_method") or "S256"),
                )
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
            return self._json(200, auth_code)

        if path == "/messenger" and norm_method == "GET":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "메신저·커넥터 콘솔 접근 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            banner = None
            if qs.get("synced"):
                banner = "Notion · Figma(Loop D) · 다우오피스 커넥터 증분 동기화가 완료되었습니다."
            elif qs.get("jandi"):
                banner = "잔디 웹훅 시뮬레이션이 실행되고 인박스에 기록되었습니다."
            elif qs.get("kakao"):
                banner = "카카오톡 대화 내보내기(.txt) 파싱 및 PHI 마스킹 적재가 완료되었습니다."
            return self._render_messenger_route(
                user,
                display_name,
                csrf_token,
                reauth_fresh,
                banner_message=banner,
            )

        if path == "/messenger/sync" and norm_method == "POST":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "커넥터 동기화 실행 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            sync_notion_pages(self.store, self.paths, build_synthetic_notion_pages(), salt=self.phi_salt)
            sync_figma_designs(self.store, self.paths, build_synthetic_figma_files(), salt=self.phi_salt)
            sync_daou_messages(self.store, self.paths, build_synthetic_daou_messages(), salt=self.phi_salt)
            return self._redirect("/messenger?synced=1", status=303)

        if path == "/messenger/otp" and norm_method == "POST":
            if user.role == Role.EXTERNAL_PARTNER:
                return self._error(403, "외부 파트너는 메신저 OTP를 발급할 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
            channel = form_data.get("channel", "jandi").strip().lower()
            try:
                otp_info = issue_messenger_otp(self.store, user, channel)
            except ValueError as exc:
                return self._error(400, f"OTP 발급 오류: {exc}", user, display_name, csrf_token, reauth_fresh)
            return self._render_messenger_route(
                user,
                display_name,
                csrf_token,
                reauth_fresh,
                issued_otp=otp_info,
                banner_message=f"{channel.upper()} 1회용 OTP가 발급되었습니다.",
            )

        if path == "/messenger/jandi-sim" and norm_method == "POST":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "잔디 시뮬레이션 실행 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            handle_jandi_webhook(
                self.store,
                self.paths,
                {
                    "topicId": form_data.get("topic_id", "topic_all_hands"),
                    "writerEmail": form_data.get("external_user_id", f"{user.user_id}@zeronate.local"),
                    "text": form_data.get("text", ""),
                    "token": self.jandi_webhook_token or "",
                },
                salt=self.phi_salt,
                expected_token=self.jandi_webhook_token,
            )
            return self._redirect("/messenger?jandi=1", status=303)

        if path == "/messenger/kakao-import" and norm_method == "POST":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "카카오 내보내기 적재 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            raw_text = form_data.get("raw_text", "").strip()
            if not raw_text:
                return self._error(400, "대화 본문이 비어 있습니다.", user, display_name, csrf_token, reauth_fresh)
            parse_kakao_txt_export(
                self.store,
                self.paths,
                filename=form_data.get("filename", "kakao_export.txt") or "kakao_export.txt",
                raw_text=raw_text,
                domain="dental",
                entity_id=sorted(user.allowed_entities)[0] if (user.allowed_entities and "*" not in user.allowed_entities) else "KR_TU_GANGNAM",
                sensitivity=Sensitivity.L2_ENTITY_RESTRICTED,
                salt=self.phi_salt,
            )
            return self._redirect("/messenger?kakao=1", status=303)

        if path == "/ir" and norm_method == "GET":
            return self._render_ir_route(user, display_name, csrf_token, reauth_fresh, qs)

        if path.startswith("/ir/snapshots/") and path.endswith("/lock") and norm_method == "POST":
            parts = [p for p in path.split("/") if p]
            if len(parts) != 4:
                return self._error(404, "스냅샷을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
            snapshot_id = unquote(parts[2])
            ok, code = lock_ir_snapshot(self.store, user, snapshot_id)
            if not ok:
                status = 404 if code == "error:snapshot_not_found" else 403
                return self._error(status, f"스냅샷 잠금 거부 ({code})", user, display_name, csrf_token, reauth_fresh)
            return self._redirect("/ir?locked=1", status=303)

        return self._error(404, "요청한 페이지를 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)

    def _serve_asset(self, raw_rel: str) -> WebResponse:
        decoded_rel = unquote(raw_rel)
        if not decoded_rel or "/" in decoded_rel or "\\" in decoded_rel:
            return WebResponse(400, "text/plain; charset=utf-8", b"Invalid asset path", _security_headers())
        ext = Path(decoded_rel).suffix.lower()
        if ext not in (".css", ".js", ".woff", ".svg", ".png"):
            return WebResponse(403, "text/plain; charset=utf-8", b"Forbidden asset type", _security_headers())
        assets_root = self.web_dir / "assets"
        try:
            target = safe_join(assets_root, decoded_rel)
        except ValueError:
            return WebResponse(400, "text/plain; charset=utf-8", b"Path traversal blocked", _security_headers())
        if not target.is_file():
            return WebResponse(404, "text/plain; charset=utf-8", b"Asset not found", _security_headers())
        ctype_map = {
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".woff": "font/woff",
            ".svg": "image/svg+xml; charset=utf-8",
            ".png": "image/png",
        }
        hdrs = _security_headers(cache_no_store=False)
        hdrs["Cache-Control"] = "public, max-age=86400" if ext in (".woff", ".svg", ".png") else "public, max-age=300"
        return WebResponse(200, ctype_map[ext], target.read_bytes(), hdrs)

    def _handle_login(self, body: bytes) -> WebResponse:
        form = _parse_form(body)
        uid = form.get("user_id", "").strip()
        pw = form.get("password", "")
        totp = form.get("totp_code", "").strip() or None
        raw_next = form.get("next", "").strip()
        ok, code, tokens = self.store.authenticate_user(uid, pw, totp_code=totp)
        if not ok or tokens is None:
            if code == "deny:account_locked":
                msg = "5회 로그인 실패로 계정이 10분간 잠금되었습니다. 관리자에게 잠금 해제를 요청하세요."
            elif code == "deny:account_inactive":
                msg = "비활성화된 계정입니다. 관리자에게 문의하세요."
            elif code == "deny:account_expired":
                msg = "사용 기한이 만료된 계정입니다."
            elif code == "deny:totp_required":
                msg = "등록된 TOTP 2차 인증 6자리 코드를 입력해 주세요."
            elif code == "deny:totp_invalid_or_replayed":
                msg = "TOTP 인증 코드가 올바르지 않거나 이미 사용되었습니다."
            else:
                msg = "아이디 또는 비밀번호가 올바르지 않습니다."
            status = 429 if code == "deny:account_locked" else 401
            return self._html(status, render_login_page(error_message=msg, next_path=raw_next))

        principal = self.store.get_user_principal(uid)
        rec = self.store.get_user_record(uid)
        if rec and rec.get("must_change_password"):
            dest = "/account/change-password"
        elif raw_next.startswith("/") and not raw_next.startswith("//") and raw_next != "/login":
            dest = raw_next
        elif principal and principal.role == Role.INVESTOR:
            dest = "/ir"
        elif principal and principal.role == Role.EXTERNAL_PARTNER:
            dest = "/archive"
        else:
            dest = "/"
        hdrs = _security_headers()
        hdrs["Location"] = dest
        hdrs["Set-Cookie"] = _cookie_header(tokens["session_token"])
        return WebResponse(303, "text/plain; charset=utf-8", b"", hdrs)

    def _render_home_route(
        self,
        user: UserPrincipal,
        display_name: str,
        csrf_token: str,
        reauth_fresh: bool,
    ) -> WebResponse:
        visible_docs = search_archive(self.store, user, "", limit=100, log_zero_hit=False)
        snapshots = list_snapshots(self.store)
        pending_props = [p for p in list_proposals(self.store) if p["status"] == "pending_hitl"]
        connectors = list_connector_statuses(self.store)
        locked_ir = [s for s in snapshots if s["report_type"] == "ir_pack" and s["is_locked"] and s["is_ir_published"]]

        is_exec = user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER)
        if is_exec:
            mso = compute_mso_kpis(self.store)
            dental_all = compute_dental_kpis(self.store, entity_id=None)
            kpi_tiles = [
                {"label": "MSO 연결 매출", "value": f"₩{mso['revenue_krw']:,.0f}", "sub": f"USD ${mso['revenue_usd']:,.0f}"},
                {"label": "MSO EBITDA", "value": f"₩{mso['ebitda_krw']:,.0f}", "sub": f"매출총이익률 {mso['gross_margin_pct']:.1f}%"},
                {"label": "전사 비급여 비중", "value": f"{dental_all['non_covered_ratio']:.1f}%", "sub": f"코호트 {dental_all['unique_patients']:,}명"},
                {"label": "보유 현금성 자산", "value": f"₩{mso['cash_balance_krw']:,.0f}", "sub": f"연체 미수금 ₩{mso['ar_overdue_30d_krw']:,.0f}"},
            ]
            chart_left_title = "최근 6기간 매출 · EBITDA 성장 추이"
            chart_left_svg = render_growth_trajectory_svg(mso["revenue_krw"], mso["ebitda_krw"])
            chart_right_title = "MSO 월간 손익 및 현금 구조"
            chart_right_svg = render_mso_pl_svg(mso)
            scope_mode = "executive"
        else:
            entity = sorted(user.allowed_entities)[0] if user.allowed_entities else "KR_TU_GANGNAM"
            dk = compute_dental_kpis(self.store, entity_id=entity)
            kpi_tiles = [
                {"label": f"{entity} 순매출", "value": f"₩{dk['net_revenue_krw']:,.0f}", "sub": f"USD ${dk['net_revenue_usd']:,.0f}"},
                {"label": "비급여 매출 비중", "value": f"{dk['non_covered_ratio']:.1f}%", "sub": "보철·심미 진료 비중"},
                {"label": "수납 영수증 건수", "value": f"{dk['receipt_count']:,}건", "sub": "ODCS 정합성 검증 완료"},
                {"label": "가명화 코호트 환자", "value": f"{dk['unique_patients']:,}명", "sub": "원본 개인정보 0% 노출"},
            ]
            chart_left_title = f"{entity} 의료진별 순매출 분포"
            chart_left_svg = render_provider_bar_svg(dk["provider_breakdown"])
            chart_right_title = f"{entity} 비급여 대 급여 비중"
            chart_right_svg = render_mix_donut_svg(dk["covered_amount"], dk["non_covered_amount"])
            scope_mode = "clinic"

        html_body = render_home_page(
            user=user,
            display_name=display_name,
            csrf_token=csrf_token,
            reauth_fresh=reauth_fresh,
            scope_mode=scope_mode,
            kpi_tiles=kpi_tiles,
            chart_left_title=chart_left_title,
            chart_left_svg=chart_left_svg,
            chart_right_title=chart_right_title,
            chart_right_svg=chart_right_svg,
            counts={
                "visible_docs": len(visible_docs),
                "snapshots": len(snapshots),
                "pending_proposals": len(pending_props),
                "connectors": len(connectors),
                "locked_ir": len(locked_ir),
            },
            audit_chain=self.store.verify_audit_chain(),
        )
        return self._html(200, html_body)

    def _render_messenger_route(
        self,
        user: UserPrincipal,
        display_name: str,
        csrf_token: str,
        reauth_fresh: bool,
        *,
        issued_otp: dict[str, Any] | None = None,
        banner_message: str | None = None,
    ) -> WebResponse:
        html_body = render_messenger_page(
            user=user,
            display_name=display_name,
            csrf_token=csrf_token,
            reauth_fresh=reauth_fresh,
            connectors=list_connector_statuses(self.store),
            topics=list_jandi_topics(self.store),
            identities=list_bound_identities(self.store),
            events=list_messenger_events(self.store, limit=25),
            mcp_tools=MCP_TOOL_SPECS,
            audit_chain=self.store.verify_audit_chain(),
            issued_otp=issued_otp,
            banner_message=banner_message,
        )
        return self._html(200, html_body)

    def _render_collector_route(
        self,
        user: UserPrincipal,
        display_name: str,
        csrf_token: str,
        reauth_fresh: bool,
        qs: dict[str, list[str]],
        *,
        banner_message: str | None = None,
        banner_kind: str = "ok",
        status_code: int = 200,
    ) -> WebResponse:
        ensure_default_departments(self.store)
        depts = list_departments(self.store)
        allowed_depts = [d for d in depts if _can_collect_for_department(user, d)]
        stats = get_collector_stats(self.store)
        runs = list_collector_runs(self.store, limit=12)
        active_run = None
        run_id_qs = qs.get("run", [""])[0].strip()
        if run_id_qs:
            active_run = get_collector_run(self.store, run_id_qs)

        msg = banner_message
        if msg is None:
            if active_run is not None:
                msg = (
                    f"[{active_run['dept_name']}] 수집 완료 — "
                    f"신규 {active_run['inserted_count']}건 · "
                    f"갱신 {active_run['updated_count']}건 · "
                    f"타부서 중복차단 {active_run['skipped_cross_dept']}건 · "
                    f"본문중복 차단 {active_run['skipped_duplicate_content']}건 · "
                    f"변경없음 {active_run['skipped_unchanged']}건 · "
                    f"보안제외 {active_run['skipped_security']}건"
                )
            elif qs.get("dept_saved"):
                msg = "부서 및 전용 Notion 루트 매핑이 저장되었습니다."
            elif qs.get("token_saved"):
                msg = "Read-Only Notion API 로컬 토큰 설정이 갱신되었습니다."
            elif qs.get("tg_token_saved"):
                msg = "Telegram Bot API 로컬 토큰 설정이 갱신되었습니다."
            elif qs.get("tg_bound"):
                msg = "텔레그램 채팅방의 수집 부서 매핑이 저장되었습니다."
            elif qs.get("tg_synced"):
                ch_cnt = qs.get("tg_chats", ["0"])[0]
                msg_cnt = qs.get("tg_msgs", ["0"])[0]
                msg = f"텔레그램 동기화 완료 — 감지된 채팅방 {ch_cnt}개 · 신규/갱신 메시지 {msg_cnt}건 (부서 미지정 방은 아래 표에서 매핑해 주세요)."

        filter_dept = qs.get("dept", [""])[0].strip().lower() or None
        registry_items = list_registry_items(self.store, dept_code=filter_dept, limit=40)
        user_notion_conns = list_user_connections(self.store, user.user_id, provider="notion")
        user_tg_conns = list_user_connections(self.store, user.user_id, provider="telegram")
        html_body = render_collector_page(
            user=user,
            display_name=display_name,
            csrf_token=csrf_token,
            reauth_fresh=reauth_fresh,
            departments=depts,
            collectable_departments=allowed_depts,
            stats=stats,
            runs=runs,
            active_run=active_run,
            registry_items=registry_items,
            filter_dept=filter_dept,
            token_status=get_notion_token_status(self.paths),
            user_notion_connections=user_notion_conns,
            telegram_bot_status=get_telegram_bot_status(self.paths),
            telegram_chats=list_telegram_chats(self.store),
            user_telegram_connections=user_tg_conns,
            banner_message=msg,
            banner_kind=banner_kind,
        )
        return self._html(status_code, html_body)

    def _render_account_route(
        self,
        user: UserPrincipal,
        display_name: str,
        csrf_token: str,
        reauth_fresh: bool,
        qs: dict[str, list[str]],
        *,
        totp_setup: dict[str, str] | None = None,
        banner_message: str | None = None,
        banner_kind: str = "ok",
        status_code: int = 200,
    ) -> WebResponse:
        ensure_default_departments(self.store)
        depts = [d for d in list_departments(self.store) if _can_collect_for_department(user, d)]
        profile = self.store.get_user_record(user.user_id) or {"user_id": user.user_id, "display_name": display_name}
        connections = list_user_connections(self.store, user.user_id) if user.role not in (Role.INVESTOR, Role.EXTERNAL_PARTNER) else []
        msg = banner_message
        if msg is None:
            if qs.get("profile_saved"):
                msg = "내 프로필 및 소속 부서 정보가 저장되었습니다."
            elif qs.get("pw_changed"):
                msg = "비밀번호가 안전하게 변경되었습니다."
            elif qs.get("conn_saved"):
                msg = "개인 수집 연동이 등록되었습니다. '연결 테스트' 또는 '지금 수집'을 실행해 보세요."
            elif qs.get("conn_tested"):
                msg = "연동 인증 연결 테스트가 정상 완료되었습니다."
            elif qs.get("conn_deleted"):
                msg = "선택한 개인 연동과 로컬 시크릿이 삭제되었습니다."
            elif qs.get("oauth_app_saved"):
                msg = "Notion OAuth 앱(Client ID / Secret)이 저장되었습니다. 이제 'Notion 계정으로 원클릭 연결하기'를 바로 사용할 수 있습니다."
            elif qs.get("oauth_ok"):
                msg = "Notion OAuth 인증과 개인 연동 등록이 완료되었습니다! 아래 목록에서 '수집 실행'을 눌러 자료를 가져오세요."
        tab_qs = qs.get("tab", [""])[0].strip().lower()
        if tab_qs in ("hub", "profile", "security"):
            active_tab = tab_qs
        elif totp_setup is not None or qs.get("pw_changed"):
            active_tab = "security"
        elif qs.get("profile_saved"):
            active_tab = "profile"
        else:
            active_tab = "hub"
        html_body = render_account_page(
            user=user,
            display_name=display_name,
            csrf_token=csrf_token,
            reauth_fresh=reauth_fresh,
            profile=profile,
            departments=depts,
            connections=connections,
            oauth_app_status=get_notion_oauth_app_status(self.paths),
            totp_setup=totp_setup,
            active_tab=active_tab,
            banner_message=msg,
            banner_kind=banner_kind,
        )
        return self._html(status_code, html_body)

    def _render_users_route(
        self,
        user: UserPrincipal,
        display_name: str,
        csrf_token: str,
        reauth_fresh: bool,
        qs: dict[str, list[str]],
        *,
        issued_invite: dict[str, Any] | None = None,
        issued_temp_pw: dict[str, str] | None = None,
        banner_message: str | None = None,
        banner_kind: str = "ok",
        status_code: int = 200,
    ) -> WebResponse:
        ensure_default_departments(self.store)
        msg = banner_message
        if msg is None:
            if qs.get("created"):
                msg = "새 개인 사용자 계정이 생성되었습니다."
            elif qs.get("updated"):
                msg = "사용자 계정 정보 · 부서 · 권한이 저장되었습니다."
            elif qs.get("pw_reset"):
                msg = "비밀번호 재설정 및 로그인 잠금 해제가 완료되었습니다."
        html_body = render_users_page(
            user=user,
            display_name=display_name,
            csrf_token=csrf_token,
            reauth_fresh=reauth_fresh,
            users_list=self.store.list_users(),
            departments=list_departments(self.store),
            invites=self.store.list_invite_tokens(),
            issued_invite=issued_invite,
            issued_temp_pw=issued_temp_pw,
            banner_message=msg,
            banner_kind=banner_kind,
        )
        return self._html(status_code, html_body)

    def _render_reports_route(
        self,
        user: UserPrincipal,
        display_name: str,
        csrf_token: str,
        reauth_fresh: bool,
        banner_message: str | None = None,
    ) -> WebResponse:
        daily_snaps = list_snapshots(self.store, report_type="daily_flash")
        visible_daily = None
        for snap in daily_snaps:
            dec = decide_access(
                user,
                ResourceContext(Sensitivity.L2_ENTITY_RESTRICTED, entity_id=snap.get("entity_id"), domain="dental"),
            )
            if dec.allowed:
                visible_daily = snap
                break

        monthly_snaps = list_snapshots(self.store, report_type="monthly_board")
        visible_monthly = None
        for snap in monthly_snaps:
            dec = decide_access(
                user,
                ResourceContext(Sensitivity.L2_ENTITY_RESTRICTED, entity_id=snap.get("entity_id"), domain="mso"),
            )
            if dec.allowed:
                visible_monthly = snap
                break

        html_body = render_reports_page(
            user=user,
            display_name=display_name,
            csrf_token=csrf_token,
            reauth_fresh=reauth_fresh,
            daily_snapshot=visible_daily,
            monthly_snapshot=visible_monthly,
            banner_message=banner_message,
        )
        return self._html(200, html_body)

    def _render_ir_route(
        self,
        user: UserPrincipal,
        display_name: str,
        csrf_token: str,
        reauth_fresh: bool,
        qs: dict[str, list[str]],
    ) -> WebResponse:
        if user.role in (Role.CLINIC_LEAD, Role.STAFF, Role.EXTERNAL_PARTNER):
            return self._error(403, "IR Data Room 열람 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)

        lang = qs.get("lang", ["ko"])[0]
        if lang not in ("ko", "en", "ja"):
            lang = "ko"
        curr = "USD" if qs.get("curr", ["KRW"])[0].upper() == "USD" else "KRW"

        all_ir = list_snapshots(self.store, report_type="ir_pack")
        visible_ir = [
            s for s in all_ir
            if decide_access(
                user,
                ResourceContext(
                    Sensitivity.L4_IR_PUBLISHED,
                    is_locked=bool(s["is_locked"]),
                    is_ir_published=bool(s["is_ir_published"]),
                ),
            ).allowed
        ]

        selected = None
        for s in visible_ir:
            meta = s.get("kpis", {})
            if meta.get("lang") == lang and meta.get("currency") == curr:
                selected = s
                break

        if selected is None and user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER):
            selected = build_ir_pack_snapshot(
                self.store,
                period="2026-04",
                lang=lang,
                currency=curr,
                is_locked=False,
                is_ir_published=False,
            )
            visible_ir = list_snapshots(self.store, report_type="ir_pack")
        elif selected is None and visible_ir:
            selected = visible_ir[0]

        banner = "IR 스냅샷이 확정 잠금 및 공개되었습니다." if qs.get("locked") else None
        html_body = render_ir_page(
            user=user,
            display_name=display_name,
            csrf_token=csrf_token,
            reauth_fresh=reauth_fresh,
            lang=lang,
            currency=curr,
            active_snapshot=selected,
            all_snapshots=visible_ir,
            banner_message=banner,
        )
        return self._html(200, html_body)

    def _html(self, status: int, content: str) -> WebResponse:
        return WebResponse(status, "text/html; charset=utf-8", content.encode("utf-8"), _security_headers())

    def _json(self, status: int, payload: Any) -> WebResponse:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return WebResponse(status, "application/json; charset=utf-8", raw, _security_headers())

    def _redirect(self, location: str, *, status: int = 302) -> WebResponse:
        hdrs = _security_headers()
        hdrs["Location"] = location
        return WebResponse(status, "text/plain; charset=utf-8", b"", hdrs)

    def _error(
        self,
        status: int,
        message: str,
        user: UserPrincipal | None = None,
        display_name: str = "",
        csrf_token: str = "",
        reauth_fresh: bool = False,
    ) -> WebResponse:
        html_body = render_error_page(
            status_code=status,
            message=message,
            user=user,
            display_name=display_name,
            csrf_token=csrf_token,
            reauth_fresh=reauth_fresh,
        )
        return self._html(status, html_body)


def _make_handler(app: MoaWebApp) -> type[BaseHTTPRequestHandler]:
    class RequestHandler(BaseHTTPRequestHandler):
        def _dispatch(self, method: str) -> None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length > MAX_UPLOAD_BYTES:
                msg = b"Request payload exceeds maximum upload size (25MB)"
                self.send_response(413)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(msg)))
                self.end_headers()
                self.wfile.write(msg)
                return
            body = self.rfile.read(length) if length > 0 else b""
            hdrs = {k: v for k, v in self.headers.items()}
            resp = app.handle_request(method, self.path, hdrs, body)
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.content_type)
            self.send_header("Content-Length", str(len(resp.body)))
            for k, v in resp.headers.items():
                self.send_header(k, v)
            self.end_headers()
            if resp.body:
                self.wfile.write(resp.body)

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._dispatch("POST")

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    return RequestHandler


class _ExclusiveHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = False


def run_server(host: str = "127.0.0.1", port: int = 8787) -> None:
    """Bootstrap local SQLite database with synthetic demo seed and start ThreadingHTTPServer."""
    project_root = Path(__file__).resolve().parents[2]
    paths = AppPaths.from_env()
    db_path = paths.storage_dir / "moa_mini.db"
    store = DatabaseStore(db_path)
    store.init_schema()

    if store.get_user_principal("ceo") is None:
        salt = (os.environ.get("MOA_PHI_SALT") or "").encode("utf-8")
        if len(salt) < 16:
            salt = DEFAULT_DEMO_SALT
        seed_demo_workspace(store, paths, project_root / "contracts", phi_salt=salt)

    env_admin_uid = (os.environ.get("MOA_ADMIN_USER") or "").strip()
    env_admin_pw = os.environ.get("MOA_ADMIN_PASSWORD") or ""
    if env_admin_uid and env_admin_pw:
        store.upsert_user(
            user_id=env_admin_uid,
            display_name=f"관리자 ({env_admin_uid})",
            role=Role.SUPER_ADMIN,
            password=env_admin_pw,
            allowed_entities=("*",),
            allowed_domains=("*",),
        )

    app = MoaWebApp(
        store=store,
        paths=paths,
        contracts_dir=project_root / "contracts",
        web_dir=project_root / "web",
    )
    httpd = _ExclusiveHTTPServer((host, port), _make_handler(app))
    print(f"MOA-Mini local server listening on http://{host}:{port} (db={db_path})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down MOA-Mini server...")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    run_server()
