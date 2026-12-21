"""Stdlib HTTP server + strict-CSP router with in-process dispatch for testing."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import threading
from dataclasses import dataclass, field
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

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
    get_incremental_sync_status,
    list_collector_runs,
    list_departments,
    list_registry_items,
    normalize_notion_id,
    run_incremental_sync_cycle,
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
from apps.market.drive_vault import (
    build_drive_node_quick_peek,
    clone_drive_node,
    convert_binary_node_to_document,
    create_blank_drive_file,
    create_drive_folder,
    ensure_department_shared_folder,
    ensure_vault_search_index_backfilled,
    export_node_to_markdown_bytes,
    export_workbook_sheet_to_csv_bytes,
    export_workbook_to_xlsx_bytes,
    get_archive_node,
    get_node_ancestors,
    ingest_drive_file,
    is_drive_node_pinned,
    list_accessible_drive_browser,
    list_node_permissions,
    list_node_revisions,
    list_sibling_drive_nodes,
    load_drive_node_raw_bytes,
    load_pdf_reader_pages,
    move_drive_nodes,
    purge_trashed_nodes,
    record_drive_node_recent,
    rename_drive_node,
    resolve_node_access,
    restore_drive_node_revision,
    restore_trashed_nodes,
    save_drive_node_content,
    toggle_drive_node_pin,
    trash_drive_nodes,
    update_node_sharing,
)
from apps.market.hub import (
    build_contract_csv_template,
    build_market_catalog_context,
    ensure_default_market_datasets,
    export_dataset_slice,
    fetch_custom_dataset_sheet_payload,
    get_market_dataset,
    grant_dataset_access,
    ingest_structured_upload,
    list_accessible_datasets,
    list_dataset_ingest_runs,
    list_market_categories,
    query_collection_explorer,
    query_structured_explorer,
    record_dataset_view,
    save_custom_dataset_rows,
    toggle_dataset_pin,
    update_dataset_classification,
    upsert_market_category,
)
from apps.market.smart_engine import (
    normalize_workbook_sheet,
    run_smart_query,
    save_smart_deliverable,
)
from apps.mcp.oauth import create_authorization_code, exchange_code_for_token
from apps.mcp.server import dispatch_mcp_rpc
from apps.mcp.tools import MCP_TOOL_SPECS
from apps.ops.ai_guideline_scorecard import record_ai_telemetry_event
from apps.reports.builder import (
    build_daily_flash_snapshot,
    build_ir_pack_snapshot,
    build_monthly_board_snapshot,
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
from apps.web.collab_ws import (
    DriveCollabHub,
    compute_ws_accept,
    serve_drive_websocket_connection,
)
from apps.web.drive_views import (
    render_drive_browser_page,
    render_drive_file_editor_page,
)
from apps.web.market_views import (
    render_chat_explorer_page,
    render_market_catalog_page,
    render_market_collect_page,
    render_structured_explorer_page,
    render_wiki_explorer_page,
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

MAX_UPLOAD_BYTES = 100 * 1024 * 1024

SESSION_COOKIE_NAME = "moa_session"
HOST_SESSION_COOKIE_NAME = "__Host-moa_session"
STRICT_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "font-src 'self'; "
    "img-src 'self' data: blob:; "
    "connect-src 'self' ws: wss:; "
    "frame-src 'self'; "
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


def _parse_multipart_form_multi(
    content_type: str,
    body: bytes,
) -> tuple[dict[str, list[str]], dict[str, list[tuple[str, bytes]]]]:
    """Parse RFC 7578 multipart/form-data preserving multi-file uploads and repeated fields."""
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

    fields: dict[str, list[str]] = {}
    files: dict[str, list[tuple[str, bytes]]] = {}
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
            files.setdefault(field_name, []).append((file_name, part_body))
        else:
            fields.setdefault(field_name, []).append(part_body.decode("utf-8", errors="replace"))

    return fields, files


def _parse_multipart_form(
    content_type: str,
    body: bytes,
) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
    """Single-value wrapper around `_parse_multipart_form_multi` for existing endpoints."""
    multi_fields, multi_files = _parse_multipart_form_multi(content_type, body)
    fields = {k: vals[-1] for k, vals in multi_fields.items() if vals}
    files = {k: vals[-1] for k, vals in multi_files.items() if vals}
    return fields, files


def _can_collect_for_department(user: UserPrincipal, dept: dict[str, Any]) -> bool:
    """Verify user may archive/inspect documents for the target department's 3D scope."""
    if not user.is_active or user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
        return False
    sens = str(dept.get("default_sensitivity") or Sensitivity.L3_INTERNAL.value)
    dept_domain = str(dept.get("domain") or "").strip().lower() or None
    if sens == Sensitivity.L0_BRONZE_PHI.value:
        return False
    if sens == Sensitivity.L1_CONFIDENTIAL.value:
        if not user.reauth_fresh:
            return False
        if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE):
            return True
        return user.role == Role.HQ_MANAGER and "confidential" in user.allowed_domains
    if sens == Sensitivity.L2_ENTITY_RESTRICTED.value:
        if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE):
            return True
        ent = dept.get("default_entity_id")
        ent_ok = "*" in user.allowed_entities or (ent is not None and ent in user.allowed_entities)
        dom_ok = (
            user.role == Role.CLINIC_LEAD
            or dept_domain is None
            or "*" in user.allowed_domains
            or dept_domain in user.allowed_domains
        )
        return ent_ok and dom_ok
    return True


def _is_safe_local_next(raw_next: str) -> bool:
    val = (raw_next or "").strip()
    if not val or not val.startswith("/") or val.startswith("//"):
        return False
    if "\\" in val or any(ord(ch) < 32 for ch in val):
        return False
    parsed = urlparse(val)
    return parsed.scheme == "" and parsed.netloc == ""


_LOOPBACK_HOST_RE = re.compile(r"^(?:127\.0\.0\.1|localhost)(?::\d{1,5})?$")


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
    """Block cross-site POST mutations via Sec-Fetch-Site, Origin, and Referer vs Host (ASVS-06)."""
    sec_fetch = (_get_header(req_headers, "Sec-Fetch-Site") or "").strip().lower()
    if sec_fetch == "cross-site":
        return True
    host = (_get_header(req_headers, "Host") or "").strip().lower()
    origin = (_get_header(req_headers, "Origin") or "").strip()
    if origin and host:
        origin_host = (urlparse(origin).netloc or "").strip().lower()
        if origin_host and origin_host != host:
            return True
    referer = (_get_header(req_headers, "Referer") or "").strip()
    if not origin and referer and host:
        ref_host = (urlparse(referer).netloc or "").strip().lower()
        if ref_host and ref_host != host:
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
        self.collab_hub = DriveCollabHub()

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
                if _is_cross_site_mutation(req_headers):
                    return self._error(403, "교차 출처(Cross-Site) 로그인 요청이 차단되었습니다.")
                return self._handle_login(body)
            return self._error(405, "지원하지 않는 HTTP 메서드입니다.")

        if path == "/invite":
            if norm_method == "GET":
                return self._html(200, render_invite_page())
            if norm_method == "POST":
                if _is_cross_site_mutation(req_headers):
                    return self._error(403, "교차 출처(Cross-Site) 초대 등록 요청이 차단되었습니다.")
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
                    and _LOOPBACK_HOST_RE.match(ret_host)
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
        uploaded_file_lists: dict[str, list[tuple[str, bytes]]] = {}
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
                    multi_fields, uploaded_file_lists = _parse_multipart_form_multi(
                        _get_header(req_headers, "Content-Type") or "",
                        body,
                    )
                    form_data = {k: vals[-1] for k, vals in multi_fields.items() if vals}
                    uploaded_files = {k: vals[-1] for k, vals in uploaded_file_lists.items() if vals}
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
                return self._redirect("/market?pw_initialized=1", status=303)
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
            return self._redirect("/market", status=302)

        if path == "/dashboard" and norm_method == "GET":
            if user.role == Role.INVESTOR:
                return self._redirect("/ir", status=302)
            if user.role == Role.EXTERNAL_PARTNER:
                return self._redirect("/archive", status=302)
            return self._render_home_route(user, display_name, csrf_token, reauth_fresh)

        if path == "/api/market/datasets" and norm_method == "GET":
            ds_items = list_accessible_datasets(
                self.store,
                user,
                kind_filter=qs.get("kind", ["all"])[0],
                domain_filter=qs.get("domain", ["all"])[0],
                entity_filter=qs.get("entity_id", ["all"])[0],
                category_filter=qs.get("category", ["all"])[0],
                dept_filter=qs.get("dept", ["all"])[0],
                source_filter=qs.get("source", ["all"])[0],
                tag_filter=qs.get("tag", [""])[0],
                scope_filter=qs.get("scope", ["all"])[0],
                query=qs.get("q", [""])[0],
            )
            return self._json(200, {"count": len(ds_items), "datasets": ds_items})

        if path == "/api/smart/query" and norm_method == "POST":
            mode = str(json_data.get("mode") or "search").strip().lower()
            try:
                if mode == "normalize_sheet":
                    payload = normalize_workbook_sheet(
                        self.store,
                        user,
                        node_id=str(json_data.get("node_id") or ""),
                        sheet_idx=int(json_data.get("sheet_idx") or 0),
                    )
                else:
                    payload = run_smart_query(
                        self.store,
                        self.paths,
                        user,
                        str(json_data.get("query") or ""),
                        limit=int(json_data.get("limit") or 12),
                    )
            except KeyError as exc:
                return self._json(404, {"error": str(exc)})
            except PermissionError as exc:
                return self._json(403, {"error": str(exc)})
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
            row_cnt = len((payload.get("base_table") or {}).get("rows") or [])
            exc_cnt = len(payload.get("excerpts") or [])
            src_cnt = len(payload.get("sources") or [])
            record_ai_telemetry_event(
                self.web_dir.parent,
                "smart_query",
                mode=mode,
                hit=bool(row_cnt + exc_cnt + src_cnt > 0),
                rows=row_cnt,
                sources=src_cnt,
                elapsed_ms=int(payload.get("elapsed_ms") or 0),
            )
            return self._json(200, payload)

        if path == "/api/smart/save" and norm_method == "POST":
            try:
                result = save_smart_deliverable(
                    self.store,
                    self.paths,
                    user,
                    save_mode=str(json_data.get("save_mode") or ""),
                    title=str(json_data.get("title") or ""),
                    table_obj=json_data.get("table") if isinstance(json_data.get("table"), dict) else None,
                    briefing_markdown=str(json_data.get("briefing_markdown") or ""),
                    target_node_id=str(json_data.get("target_node_id") or ""),
                    parent_id=str(json_data.get("parent_id") or ""),
                )
            except KeyError as exc:
                return self._json(404, {"error": str(exc)})
            except PermissionError as exc:
                return self._json(403, {"error": str(exc)})
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
            record_ai_telemetry_event(
                self.web_dir.parent,
                "smart_save",
                save_mode=str(json_data.get("save_mode") or ""),
                ok=bool(result.get("ok", True)),
            )
            return self._json(200, result)

        if path == "/market" and norm_method == "GET":
            catalog_ctx = build_market_catalog_context(
                self.store,
                user,
                view_mode="list" if qs.get("view", ["grid"])[0] == "list" else "grid",
                group_by=qs.get("group_by", ["category"])[0],
                nav_axis=qs.get("nav_axis", [""])[0],
                scope_filter=qs.get("scope", ["all"])[0],
                category_filter=qs.get("category", ["all"])[0],
                dept_filter=qs.get("dept", ["all"])[0],
                kind_filter=qs.get("kind", ["all"])[0],
                source_filter=qs.get("source", ["all"])[0],
                domain_filter=qs.get("domain", ["all"])[0],
                entity_filter=qs.get("entity_id", ["all"])[0],
                tag_filter=qs.get("tag", [""])[0],
                query=qs.get("q", [""])[0],
            )
            banner_mkt: str | None = None
            if qs.get("cat_saved"):
                banner_mkt = "업무 분류 폴더가 저장되었습니다."
            elif qs.get("classified"):
                banner_mkt = "데이터셋 분류·태그·상태가 업데이트되었습니다."
            return self._html(
                200,
                render_market_catalog_page(
                    user=user,
                    display_name=display_name,
                    csrf_token=csrf_token,
                    reauth_fresh=reauth_fresh,
                    catalog_ctx=catalog_ctx,
                    banner_message=banner_mkt,
                ),
            )

        if path == "/market/categories" and norm_method == "POST":
            try:
                upsert_market_category(
                    self.store,
                    user,
                    category_code=form_data.get("category_code", ""),
                    name=form_data.get("name", ""),
                    description=form_data.get("description", ""),
                    sort_order=int(form_data.get("sort_order", "100") or "100"),
                    is_archived=form_data.get("is_archived", "") in ("1", "true", "on"),
                )
            except PermissionError:
                return self._error(403, "업무 분류 폴더 관리는 본사 운영팀 이상만 수행할 수 있습니다.", user, display_name, csrf_token, reauth_fresh)
            except ValueError as exc:
                return self._error(400, f"폴더 입력값 오류: {exc}", user, display_name, csrf_token, reauth_fresh)
            next_url = form_data.get("next", "/market")
            if not _is_safe_local_next(next_url):
                next_url = "/market"
            sep = "&" if "?" in next_url else "?"
            return self._redirect(f"{next_url}{sep}cat_saved=1", status=303)

        if path == "/market/collect" and norm_method == "GET":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "외부 계정은 데이터 수집 화면에 접근할 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
            ensure_default_market_datasets(self.store)
            collect_banner: str | None = None
            if qs.get("synced_all"):
                sc = qs.get("synced_cnt", ["0"])[0]
                sk = qs.get("skipped_cnt", ["0"])[0]
                collect_banner = f"증분 동기화 완료: 신규·갱신 {sc}건 반영, 변경없음 {sk}건 건너뜀."
            return self._html(
                200,
                render_market_collect_page(
                    user=user,
                    display_name=display_name,
                    csrf_token=csrf_token,
                    reauth_fresh=reauth_fresh,
                    recent_runs=list_dataset_ingest_runs(self.store, limit=12),
                    categories=list_market_categories(self.store),
                    departments=list_departments(self.store),
                    sync_status=get_incremental_sync_status(self.store, self.paths),
                    banner_message=collect_banner,
                ),
            )

        if path == "/market/collect/structured" and norm_method == "POST":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "외부 계정은 데이터를 업로드할 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
            contract_id = form_data.get("contract_id", "dental_billing").strip()
            file_entry = uploaded_files.get("data_file")
            if file_entry is None:
                return self._error(400, "업로드할 CSV 또는 XLSX 파일을 선택해 주세요.", user, display_name, csrf_token, reauth_fresh)
            fname, raw_bytes = file_entry
            ok, msg, detail = ingest_structured_upload(
                self.store,
                self.paths,
                user,
                contracts_dir=self.contracts_dir,
                contract_id=contract_id,
                filename=fname,
                raw_bytes=raw_bytes,
                phi_salt=self.phi_salt,
                custom_title=form_data.get("custom_title", ""),
                custom_summary=form_data.get("custom_summary", ""),
                category_code=form_data.get("category_code", ""),
                owner_dept_code=form_data.get("owner_dept_code", ""),
                source_channel=form_data.get("source_channel", ""),
                refresh_cycle=form_data.get("refresh_cycle", ""),
                tags_raw=form_data.get("tags", ""),
                sensitivity_raw=form_data.get("sensitivity", ""),
            )
            if not ok:
                status_c = 403 if str(detail.get("code") or "").startswith("deny:") else 400
                return self._html(
                    status_c,
                    render_market_collect_page(
                        user=user,
                        display_name=display_name,
                        csrf_token=csrf_token,
                        reauth_fresh=reauth_fresh,
                        recent_runs=list_dataset_ingest_runs(self.store, limit=12),
                        categories=list_market_categories(self.store),
                        departments=list_departments(self.store),
                        banner_message=msg,
                        banner_kind="danger",
                    ),
                )
            return self._redirect(f"/market/{detail['dataset_id']}?ingested=1", status=303)

        if path.startswith("/market/templates/") and path.endswith(".csv") and norm_method == "GET":
            contract_slug = path[len("/market/templates/") : -len(".csv")].strip()
            try:
                dl_name, csv_bytes = build_contract_csv_template(self.contracts_dir, contract_slug)
            except KeyError:
                return self._error(404, "요청한 데이터 계약 템플릿을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
            hdrs = _security_headers()
            hdrs["Content-Disposition"] = f'attachment; filename="{dl_name}"'
            return WebResponse(200, "text/csv; charset=utf-8", csv_bytes, hdrs)

        if path == "/market/drive" and norm_method == "GET":
            trash_mode = qs.get("trash", ["0"])[0] == "1"
            try:
                browser_ctx = list_accessible_drive_browser(
                    self.store,
                    user,
                    folder_id="" if trash_mode else qs.get("folder", [""])[0],
                    query=qs.get("q", [""])[0],
                    kind_filter=qs.get("kind", ["all"])[0],
                    visibility_filter=qs.get("visibility", ["all"])[0],
                    sort_by=qs.get("sort_by", ["name"])[0],
                    sort_dir=qs.get("sort_dir", ["asc"])[0],
                    trash_mode=trash_mode,
                )
            except PermissionError:
                return self._error(403, "해당 폴더에 대한 열람 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)

            act_fld = browser_ctx["active_folder"]
            can_share_fld = act_fld is not None and (
                act_fld.get("access_level") == "owner" or user.role == Role.SUPER_ADMIN
            )
            fld_perms = (
                list_node_permissions(self.store, str(act_fld["id"]))
                if (can_share_fld and act_fld is not None)
                else []
            )
            cand_users = (
                [u for u in self.store.list_users() if str(u.get("user_id")) != user.user_id]
                if can_share_fld
                else []
            )
            drv_banner: str | None = None
            if qs.get("folder_created"):
                drv_banner = "새 폴더가 생성되었습니다."
            elif qs.get("uploaded_count"):
                drv_banner = f"파일 {qs['uploaded_count'][0]}건이 현재 폴더에 안전하게 아카이빙되었습니다."
            elif qs.get("renamed"):
                drv_banner = "이름 및 설명이 변경되었습니다."
            elif qs.get("moved"):
                drv_banner = "선택한 항목이 지정한 폴더로 이동되었습니다."
            elif qs.get("trashed"):
                drv_banner = "선택한 항목이 휴지통으로 이동되었습니다."
            elif qs.get("restored_trash"):
                drv_banner = "선택한 항목이 휴지통에서 복원되었습니다."
            elif qs.get("purged"):
                drv_banner = "선택한 항목이 영구 삭제되었습니다."
            elif qs.get("shared"):
                drv_banner = "폴더 공유 및 열람·편집 권한 설정이 업데이트되었습니다."
            return self._html(
                200,
                render_drive_browser_page(
                    user=user,
                    display_name=display_name,
                    csrf_token=csrf_token,
                    reauth_fresh=reauth_fresh,
                    browser_ctx=browser_ctx,
                    active_folder_permissions=fld_perms,
                    candidate_users=cand_users,
                    departments=list_departments(self.store),
                    banner_message=drv_banner,
                ),
            )

        if path == "/market/drive/folder" and norm_method == "POST":
            try:
                created_fld = create_drive_folder(
                    self.store,
                    user,
                    name=form_data.get("name", ""),
                    parent_id=form_data.get("parent_id", ""),
                    summary=form_data.get("summary", ""),
                    visibility=form_data.get("visibility", "restricted"),
                    dept_code=form_data.get("dept_code", ""),
                )
            except KeyError:
                return self._error(404, "상위 폴더를 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
            except PermissionError:
                return self._error(403, "이 폴더 아래에 새 폴더를 만들 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            except ValueError as exc:
                return self._error(400, f"폴더 생성 입력 오류: {exc}", user, display_name, csrf_token, reauth_fresh)
            return self._redirect(f"/market/drive?folder={quote(str(created_fld['id']))}&folder_created=1", status=303)

        if path == "/market/drive/create" and norm_method == "POST":
            try:
                created_file = create_blank_drive_file(
                    self.store,
                    self.paths,
                    user,
                    kind=form_data.get("kind", "workbook"),
                    name=form_data.get("name", ""),
                    parent_id=form_data.get("parent_id", ""),
                )
            except KeyError:
                return self._error(404, "대상 폴더를 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
            except PermissionError:
                return self._error(403, "이 폴더에 새 문서를 생성할 편집 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            except ValueError as exc:
                return self._error(400, f"새 문서 생성 오류: {exc}", user, display_name, csrf_token, reauth_fresh)
            return self._redirect(f"/market/drive/{quote(str(created_file['id']))}?created=1", status=303)

        if path == "/market/drive/bulk" and norm_method == "POST":
            action = form_data.get("action", "").strip().lower()
            raw_ids = form_data.get("node_ids", "")
            node_ids = [x.strip() for x in raw_ids.split(",") if x.strip()]
            next_url = form_data.get("next", "/market/drive")
            if not _is_safe_local_next(next_url):
                next_url = "/market/drive"
            sep = "&" if "?" in next_url else "?"
            try:
                if action == "move":
                    move_drive_nodes(
                        self.store,
                        user,
                        node_ids=node_ids,
                        target_parent_id=form_data.get("target_parent_id", ""),
                    )
                    return self._redirect(f"{next_url}{sep}moved=1", status=303)
                if action == "trash":
                    trash_drive_nodes(self.store, user, node_ids=node_ids)
                    return self._redirect(f"{next_url}{sep}trashed=1", status=303)
                if action == "restore":
                    restore_trashed_nodes(self.store, user, node_ids=node_ids)
                    return self._redirect(f"{next_url}{sep}restored_trash=1", status=303)
                if action == "purge":
                    purge_trashed_nodes(self.store, self.paths, user, node_ids=node_ids)
                    return self._redirect(f"{next_url}{sep}purged=1", status=303)
                return self._error(400, "지원하지 않는 일괄 작업입니다.", user, display_name, csrf_token, reauth_fresh)
            except KeyError:
                return self._error(404, "대상 파일 또는 폴더를 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
            except PermissionError:
                return self._error(403, "선택한 항목에 대한 작업 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            except ValueError as exc:
                return self._error(400, f"일괄 작업 오류: {exc}", user, display_name, csrf_token, reauth_fresh)

        if path == "/market/drive/upload" and norm_method == "POST":
            entries = [
                (fn, raw)
                for fn, raw in uploaded_file_lists.get("drive_file", [])
                if raw
            ]
            if not entries:
                single = uploaded_files.get("drive_file")
                if single and single[1]:
                    entries = [single]
            if not entries:
                return self._error(400, "아카이빙할 파일을 선택해 주세요.", user, display_name, csrf_token, reauth_fresh)
            parent_id = form_data.get("parent_id", "")
            vis = form_data.get("visibility", "")
            sum_ovr = form_data.get("summary", "")
            ingested_nodes: list[dict[str, Any]] = []
            try:
                for fname, raw_bytes in entries:
                    ingested_nodes.append(
                        ingest_drive_file(
                            self.store,
                            self.paths,
                            user,
                            filename=fname,
                            raw_bytes=raw_bytes,
                            parent_id=parent_id,
                            visibility=vis,
                            summary_override=sum_ovr if len(entries) == 1 else "",
                        )
                    )
            except KeyError:
                return self._error(404, "업로드 대상 폴더를 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
            except PermissionError:
                return self._error(403, "해당 폴더에 파일을 아카이빙할 편집 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            except ValueError as exc:
                return self._error(400, f"파일 파싱 또는 PHI 검증 오류: {exc}", user, display_name, csrf_token, reauth_fresh)
            if len(ingested_nodes) == 1:
                return self._redirect(f"/market/drive/{quote(str(ingested_nodes[0]['id']))}?uploaded=1", status=303)
            return self._redirect(
                f"/market/drive?folder={quote(parent_id)}&uploaded_count={len(ingested_nodes)}",
                status=303,
            )

        if path.startswith("/api/drive/") and path.endswith("/presence") and norm_method == "GET":
            segs = [unquote(s) for s in path.split("/") if s]
            if len(segs) == 4:
                node_id = segs[2]
                acc = resolve_node_access(self.store, user, node_id)
                if not acc:
                    return self._json(403, {"error": "acl_denied"})
                return self._json(200, {"node_id": node_id, "peers": self.collab_hub.list_peers(node_id)})

        if path.startswith("/api/drive/") and path.endswith("/peek") and norm_method == "GET":
            segs = [unquote(s) for s in path.split("/") if s]
            if len(segs) == 4:
                node_id = segs[2]
                try:
                    peek_data = build_drive_node_quick_peek(self.store, user, node_id)
                except KeyError:
                    return self._json(404, {"error": "node_not_found"})
                except PermissionError:
                    return self._json(403, {"error": "acl_denied"})
                return self._json(200, peek_data)

        if path.startswith("/market/drive/") and norm_method in ("GET", "POST"):
            drv_segs = [unquote(s) for s in path[len("/market/drive/") :].strip("/").split("/") if s]
            if len(drv_segs) == 1 and norm_method == "GET":
                node_id = drv_segs[0]
                node = get_archive_node(self.store, node_id, include_content=True)
                if node is None:
                    return self._error(404, "요청한 아카이브 파일 또는 폴더를 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                acc = resolve_node_access(self.store, user, node_id)
                if not acc:
                    self.store.log_audit(user.user_id, "drive_view", "archive_node", node_id, "deny:acl_denied", {})
                    return self._error(403, "이 자료는 소유자 및 공유 권한을 부여받은 사용자만 열람할 수 있습니다.", user, display_name, csrf_token, reauth_fresh)
                if str(node["node_kind"]) == "folder":
                    return self._redirect(f"/market/drive?folder={quote(node_id)}", status=302)

                can_share_node = acc == "owner" or user.role == Role.SUPER_ADMIN
                node_banner: str | None = None
                if qs.get("uploaded"):
                    node_banner = "원본 파일이 아카이빙되어 최초 원본 스냅샷(v1)과 함께 인앱 뷰어·편집기로 열렸습니다."
                elif qs.get("created"):
                    node_banner = "새 문서가 생성되었습니다. 내용을 입력한 뒤 저장하세요."
                elif qs.get("saved"):
                    node_banner = "변경사항이 새 버전으로 저장되었습니다 (최초 원본 스냅샷은 언제든 복원 가능합니다)."
                elif qs.get("restored"):
                    node_banner = "선택한 이전 버전 스냅샷으로 복원되었습니다."
                elif qs.get("cloned"):
                    node_banner = "원본을 보존한 새 사본 파일이 생성되었습니다."
                elif qs.get("renamed"):
                    node_banner = "파일 이름이 변경되었습니다."
                elif qs.get("shared"):
                    node_banner = "공유 범위 및 열람·편집 권한 설정이 저장되었습니다."

                record_drive_node_recent(self.store, user, node_id)
                is_pdf_node = str(node["node_kind"]) == "pdf"
                try:
                    init_pdf_page = max(1, int(qs.get("page", ["1"])[0] or "1"))
                except ValueError:
                    init_pdf_page = 1
                pdf_pages = load_pdf_reader_pages(self.store, self.paths, node_id) if is_pdf_node else None
                resp = self._html(
                    200,
                    render_drive_file_editor_page(
                        user=user,
                        display_name=display_name,
                        csrf_token=csrf_token,
                        reauth_fresh=reauth_fresh,
                        node=node,
                        access_level=acc,
                        ancestors=get_node_ancestors(self.store, node_id),
                        revisions=list_node_revisions(self.store, node_id),
                        permissions=list_node_permissions(self.store, node_id) if can_share_node else [],
                        candidate_users=(
                            [u for u in self.store.list_users() if str(u.get("user_id")) != user.user_id]
                            if can_share_node
                            else []
                        ),
                        departments=list_departments(self.store),
                        sibling_nodes=list_sibling_drive_nodes(self.store, user, node),
                        is_pinned=is_drive_node_pinned(self.store, user.user_id, node_id),
                        pdf_pages=pdf_pages,
                        initial_pdf_page=init_pdf_page,
                        banner_message=node_banner,
                    ),
                )
                if is_pdf_node:
                    resp.headers["Content-Security-Policy"] = STRICT_CSP.replace("object-src 'none'", "object-src 'self'")
                return resp

            if len(drv_segs) == 2 and drv_segs[1] == "pin" and norm_method == "POST":
                node_id = drv_segs[0]
                wants_json = "application/json" in (_get_header(req_headers, "Accept") or "")
                try:
                    pinned = toggle_drive_node_pin(self.store, user, node_id)
                except KeyError:
                    return self._json(404, {"ok": False, "error": "node_not_found"}) if wants_json else self._error(404, "항목을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                except PermissionError:
                    return self._json(403, {"ok": False, "error": "acl_denied"}) if wants_json else self._error(403, "접근 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
                if wants_json:
                    return self._json(200, {"ok": True, "node_id": node_id, "pinned": pinned})
                next_url = form_data.get("next", "").strip()
                if not next_url.startswith("/") or next_url.startswith("//"):
                    next_url = f"/market/drive/{quote(node_id)}"
                return self._redirect(next_url, status=303)

            if len(drv_segs) == 2 and drv_segs[1] == "promote-sheet" and norm_method == "POST":
                node_id = drv_segs[0]
                wants_json = "application/json" in (_get_header(req_headers, "Accept") or "")
                if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                    return self._json(403, {"ok": False, "error": "forbidden"}) if wants_json else self._error(403, "내부 구성원만 발행할 수 있습니다.", user, display_name, csrf_token, reauth_fresh)
                node = get_archive_node(self.store, node_id, include_content=True)
                if node is None or str(node["node_kind"]) != "workbook":
                    return self._json(404, {"ok": False, "error": "workbook_not_found"}) if wants_json else self._error(404, "엑셀 워크북을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                if not resolve_node_access(self.store, user, node_id):
                    return self._json(403, {"ok": False, "error": "acl_denied"}) if wants_json else self._error(403, "열람 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
                sheets = (node.get("content") or {}).get("sheets") or []
                if not sheets:
                    return self._json(400, {"ok": False, "error": "empty_sheets"}) if wants_json else self._error(400, "시트가 비어 있습니다.", user, display_name, csrf_token, reauth_fresh)
                try:
                    sh_idx = max(0, min(int(form_data.get("sheet_idx", "0") or "0"), len(sheets) - 1))
                except ValueError:
                    sh_idx = 0
                sh_obj = sheets[sh_idx]
                sh_name = str(sh_obj.get("name") or f"Sheet{sh_idx + 1}")
                sh_rows = [r for r in (sh_obj.get("rows") or []) if isinstance(r, list) and any(str(c or "").strip() for c in r)]
                if not sh_rows:
                    return self._json(400, {"ok": False, "error": "empty_rows"}) if wants_json else self._error(400, "시트에 유효한 행이 없습니다.", user, display_name, csrf_token, reauth_fresh)
                try:
                    hdr_1 = int(form_data.get("header_row", "0") or "0")
                except ValueError:
                    hdr_1 = 0
                if hdr_1 > 0:
                    hdr_idx = max(0, min(hdr_1 - 1, len(sh_rows) - 1))
                else:
                    hdr_idx = 0
                    for ri, rr in enumerate(sh_rows[:12]):
                        if sum(1 for c in rr if str(c or "").strip()) >= 2:
                            hdr_idx = ri
                            break
                hdr_row = sh_rows[hdr_idx]
                col_n = max(len(r) for r in sh_rows[hdr_idx:])
                clean_hdrs = [
                    str(hdr_row[ci] if ci < len(hdr_row) else "").strip() or f"col_{ci + 1}"
                    for ci in range(col_n)
                ]
                import csv as _csv
                import io as _io
                buf_csv = _io.StringIO()
                w_csv = _csv.writer(buf_csv)
                w_csv.writerow(clean_hdrs)
                for dr in sh_rows[hdr_idx + 1 :]:
                    padded = [str(dr[ci] if ci < len(dr) and dr[ci] is not None else "") for ci in range(col_n)]
                    if any(x.strip() for x in padded):
                        w_csv.writerow(padded)
                custom_title = form_data.get("custom_title", "").strip() or f"{Path(str(node['name'])).stem} ({sh_name})"
                ok_ing, msg_ing, meta_ing = ingest_structured_upload(
                    self.store,
                    self.paths,
                    user,
                    contracts_dir=self.contracts_dir,
                    contract_id="custom_table",
                    filename=f"{sh_name}.csv",
                    raw_bytes=buf_csv.getvalue().encode("utf-8"),
                    phi_salt=self.phi_salt,
                    custom_title=custom_title,
                    custom_summary=f"폴더 자료함 '{node['name']}' [{sh_name}] 시트에서 발행된 정형 테이블",
                    category_code=form_data.get("category_code", "").strip() or "strategy_ir",
                    owner_dept_code=form_data.get("owner_dept_code", "").strip() or "strategy",
                    source_channel="폴더 자료함 · 시트 발행",
                    refresh_cycle="수시",
                    tags_raw="시트발행,인앱엑셀",
                )
                if not ok_ing:
                    return self._json(400, {"ok": False, "error": msg_ing}) if wants_json else self._error(400, msg_ing, user, display_name, csrf_token, reauth_fresh)
                ds_id = str(meta_ing["dataset_id"])
                if wants_json:
                    return self._json(200, {"ok": True, "dataset_id": ds_id, "redirect": f"/market/{ds_id}"})
                return self._redirect(f"/market/{quote(ds_id)}?created=1", status=303)

            if len(drv_segs) == 2 and drv_segs[1] == "convert-md" and norm_method == "POST":
                node_id = drv_segs[0]
                try:
                    new_doc = convert_binary_node_to_document(
                        self.store,
                        self.paths,
                        user,
                        node_id=node_id,
                    )
                except KeyError:
                    return self._error(404, "변환할 파일을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                except PermissionError:
                    return self._error(403, "문서 변환은 편집자(Editor/Owner) 권한이 필요합니다.", user, display_name, csrf_token, reauth_fresh)
                except ValueError as exc:
                    return self._error(400, f"문서 변환 오류: {exc}", user, display_name, csrf_token, reauth_fresh)
                return self._redirect(f"/market/drive/{quote(str(new_doc['id']))}?created=1", status=303)

            if len(drv_segs) == 2 and drv_segs[1] == "save" and norm_method == "POST":
                node_id = drv_segs[0]
                wants_json = "application/json" in (_get_header(req_headers, "Accept") or "")
                try:
                    if form_data.get("editor_mode") == "document":
                        new_content: dict[str, Any] = {"body": form_data.get("doc_body", "")}
                    elif json_data and isinstance(json_data.get("content"), dict):
                        new_content = json_data["content"]
                    else:
                        new_content = json.loads(form_data.get("content_json", "{}") or "{}")
                        if not isinstance(new_content, dict):
                            raise ValueError("invalid_content_json")
                    raw_bv = form_data.get("base_version", "").strip()
                    base_ver = int(raw_bv) if raw_bv.isdigit() else None
                    saved_node = save_drive_node_content(
                        self.store,
                        user,
                        node_id=node_id,
                        new_name=form_data.get("name", ""),
                        new_content=new_content,
                        change_note=form_data.get("change_note", ""),
                        base_version=base_ver,
                    )
                    self.collab_hub.notify_saved(node_id, int(saved_node.get("current_version") or 1), user.user_id)
                except KeyError:
                    return self._json(404, {"ok": False, "error": "node_not_found"}) if wants_json else self._error(404, "저장할 파일을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                except PermissionError:
                    return self._json(403, {"ok": False, "error": "editor_required"}) if wants_json else self._error(403, "이 파일을 수정할 편집자(Editor/Owner) 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
                except (ValueError, json.JSONDecodeError) as exc:
                    err_str = str(exc)
                    if err_str.startswith("version_conflict:"):
                        return (
                            self._json(409, {"ok": False, "error": "version_conflict"})
                            if wants_json
                            else self._error(
                                409,
                                "다른 사용자가 먼저 새 버전을 저장했습니다. 페이지를 새로고침하여 최신본을 확인하거나 '사본 복제'로 저장해 주세요.",
                                user,
                                display_name,
                                csrf_token,
                                reauth_fresh,
                            )
                        )
                    return self._json(400, {"ok": False, "error": str(exc)}) if wants_json else self._error(400, f"저장 데이터 검증 오류: {exc}", user, display_name, csrf_token, reauth_fresh)
                if wants_json:
                    return self._json(
                        200,
                        {
                            "ok": True,
                            "node_id": node_id,
                            "name": str(saved_node["name"]),
                            "version_no": int(saved_node.get("current_version") or 1),
                            "updated_at": str(saved_node.get("updated_at") or ""),
                        },
                    )
                return self._redirect(f"/market/drive/{quote(node_id)}?saved=1", status=303)

            if len(drv_segs) == 2 and drv_segs[1] == "restore" and norm_method == "POST":
                node_id = drv_segs[0]
                try:
                    restore_drive_node_revision(
                        self.store,
                        user,
                        node_id=node_id,
                        revision_id=form_data.get("revision_id", ""),
                    )
                except KeyError:
                    return self._error(404, "복원할 버전 스냅샷을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                except PermissionError:
                    return self._error(403, "버전 복원은 편집자(Editor/Owner) 권한이 필요합니다.", user, display_name, csrf_token, reauth_fresh)
                except ValueError as exc:
                    return self._error(400, f"버전 복원 오류: {exc}", user, display_name, csrf_token, reauth_fresh)
                return self._redirect(f"/market/drive/{quote(node_id)}?restored=1", status=303)

            if len(drv_segs) == 2 and drv_segs[1] == "clone" and norm_method == "POST":
                node_id = drv_segs[0]
                try:
                    cloned = clone_drive_node(
                        self.store,
                        user,
                        node_id=node_id,
                        target_parent_id=form_data.get("target_parent_id", ""),
                        new_name=form_data.get("new_name", ""),
                    )
                except KeyError:
                    return self._error(404, "복제할 원본 파일을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                except PermissionError:
                    return self._error(403, "이 파일을 복제할 열람 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
                return self._redirect(f"/market/drive/{quote(str(cloned['id']))}?cloned=1", status=303)

            if len(drv_segs) == 2 and drv_segs[1] == "share" and norm_method == "POST":
                node_id = drv_segs[0]
                try:
                    days_val = int(form_data.get("days", "0") or "0")
                except ValueError:
                    days_val = 0
                try:
                    update_node_sharing(
                        self.store,
                        user,
                        node_id=node_id,
                        visibility=form_data.get("visibility", ""),
                        dept_code=form_data.get("dept_code", ""),
                        subject_type=form_data.get("subject_type", ""),
                        subject_id=form_data.get("subject_id", ""),
                        access_level=form_data.get("access_level", ""),
                        days=days_val,
                        note=form_data.get("note", ""),
                        revoke_subject_type=form_data.get("revoke_subject_type", ""),
                        revoke_subject_id=form_data.get("revoke_subject_id", ""),
                    )
                except KeyError:
                    return self._error(404, "공유 설정할 대상을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                except PermissionError:
                    return self._error(403, "공유 및 권한 관리는 소유자(Owner)만 변경할 수 있습니다.", user, display_name, csrf_token, reauth_fresh)
                next_url = form_data.get("next", f"/market/drive/{quote(node_id)}")
                if not _is_safe_local_next(next_url):
                    next_url = f"/market/drive/{quote(node_id)}"
                sep = "&" if "?" in next_url else "?"
                return self._redirect(f"{next_url}{sep}shared=1", status=303)

            if len(drv_segs) == 2 and drv_segs[1] == "rename" and norm_method == "POST":
                node_id = drv_segs[0]
                raw_sum = form_data.get("summary")
                try:
                    rename_drive_node(
                        self.store,
                        user,
                        node_id=node_id,
                        new_name=form_data.get("name", ""),
                        new_summary=raw_sum if raw_sum is not None else None,
                    )
                except KeyError:
                    return self._error(404, "이름을 변경할 대상을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                except PermissionError:
                    return self._error(403, "이름 변경은 편집자(Editor/Owner) 권한이 필요합니다.", user, display_name, csrf_token, reauth_fresh)
                except ValueError as exc:
                    return self._error(400, f"이름 변경 오류: {exc}", user, display_name, csrf_token, reauth_fresh)
                next_url = form_data.get("next", "/market/drive")
                if not _is_safe_local_next(next_url):
                    next_url = "/market/drive"
                sep = "&" if "?" in next_url else "?"
                return self._redirect(f"{next_url}{sep}renamed=1", status=303)

            if len(drv_segs) == 2 and drv_segs[1] == "raw" and norm_method == "GET":
                node_id = drv_segs[0]
                acc = resolve_node_access(self.store, user, node_id)
                if not acc:
                    self.store.log_audit(user.user_id, "drive_raw", "archive_node", node_id, "deny:acl_denied", {})
                    return self._error(403, "이 파일에 대한 열람 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
                try:
                    node_obj, raw_bytes = load_drive_node_raw_bytes(self.store, self.paths, node_id)
                except KeyError:
                    return self._error(404, "요청한 파일을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                kind_n = str(node_obj["node_kind"])
                is_inline = kind_n in ("pdf", "image") and qs.get("download", ["0"])[0] != "1"
                disp = "inline" if is_inline else "attachment"
                fname = str(node_obj["name"]) or f"archive_{node_id}"
                ascii_name = re.sub(r"[^A-Za-z0-9._-]+", "_", fname).strip("_") or f"archive_{node_id}"
                utf8_quoted = quote(fname)
                hdrs = _security_headers()
                hdrs["Accept-Ranges"] = "bytes"
                if is_inline:
                    hdrs["X-Frame-Options"] = "SAMEORIGIN"
                    csp_val = STRICT_CSP.replace("frame-ancestors 'none'", "frame-ancestors 'self'")
                    if kind_n == "pdf":
                        csp_val = csp_val.replace("object-src 'none'", "object-src 'self'")
                        hdrs["Cache-Control"] = "private, max-age=60"
                    hdrs["Content-Security-Policy"] = csp_val
                hdrs["Content-Disposition"] = f"{disp}; filename=\"{ascii_name}\"; filename*=UTF-8''{utf8_quoted}"
                ctype_out = str(node_obj.get("mime_type") or "application/octet-stream")
                range_hdr = (_get_header(req_headers, "Range") or "").strip()
                m_rng = re.fullmatch(r"bytes=(\d*)-(\d*)", range_hdr)
                if m_rng and len(raw_bytes) > 0:
                    total = len(raw_bytes)
                    s_raw, e_raw = m_rng.group(1), m_rng.group(2)
                    if not s_raw and not e_raw:
                        hdrs["Content-Range"] = f"bytes */{total}"
                        return WebResponse(416, ctype_out, b"", hdrs)
                    if not s_raw:
                        suf = int(e_raw)
                        if suf <= 0:
                            hdrs["Content-Range"] = f"bytes */{total}"
                            return WebResponse(416, ctype_out, b"", hdrs)
                        start = max(0, total - suf)
                        end = total - 1
                    else:
                        start = int(s_raw)
                        end = int(e_raw) if e_raw else total - 1
                    if start >= total or start > end:
                        hdrs["Content-Range"] = f"bytes */{total}"
                        return WebResponse(416, ctype_out, b"", hdrs)
                    end = min(end, total - 1)
                    chunk = raw_bytes[start : end + 1]
                    hdrs["Content-Range"] = f"bytes {start}-{end}/{total}"
                    self.store.log_audit(user.user_id, "drive_raw", "archive_node", node_id, f"allow:{disp}:range", {"kind": kind_n, "start": start, "end": end})
                    return WebResponse(206, ctype_out, chunk, hdrs)
                self.store.log_audit(user.user_id, "drive_raw", "archive_node", node_id, f"allow:{disp}", {"kind": kind_n})
                return WebResponse(200, ctype_out, raw_bytes, hdrs)

            if len(drv_segs) == 2 and drv_segs[1] == "export" and norm_method == "GET":
                node_id = drv_segs[0]
                node = get_archive_node(self.store, node_id, include_content=True)
                if node is None or str(node["node_kind"]) == "folder":
                    return self._error(404, "다운로드할 파일을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                acc = resolve_node_access(self.store, user, node_id)
                if not acc:
                    self.store.log_audit(user.user_id, "drive_export", "archive_node", node_id, "deny:acl_denied", {})
                    return self._error(403, "이 파일을 다운로드할 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)

                kind_n = str(node["node_kind"])
                default_fmt = "xlsx" if kind_n == "workbook" else "md"
                fmt = qs.get("format", [default_fmt])[0].strip().lower()
                content_obj = node.get("content") or {}
                try:
                    if fmt == "xlsx" and kind_n == "workbook":
                        ext_out = "xlsx"
                        ctype_out = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                        raw_out = export_workbook_to_xlsx_bytes(content_obj)
                    elif fmt == "csv" and kind_n == "workbook":
                        try:
                            sh_idx = int(qs.get("sheet", ["0"])[0] or "0")
                        except ValueError:
                            sh_idx = 0
                        ext_out = "csv"
                        ctype_out = "text/csv; charset=utf-8"
                        raw_out = export_workbook_sheet_to_csv_bytes(content_obj, sheet_index=sh_idx)
                    else:
                        ext_out = "md"
                        ctype_out = "text/markdown; charset=utf-8"
                        raw_out = export_node_to_markdown_bytes(node, content_obj)
                except ValueError as exc:
                    return self._error(400, f"파일 추출 검증 오류: {exc}", user, display_name, csrf_token, reauth_fresh)

                stem = Path(str(node["name"])).stem or f"archive_{node_id}"
                ascii_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("_") or f"archive_{node_id}"
                ascii_name = f"{ascii_stem}.{ext_out}"
                utf8_quoted = quote(f"{stem}.{ext_out}")
                hdrs = _security_headers()
                hdrs["Content-Disposition"] = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{utf8_quoted}"
                self.store.log_audit(
                    user.user_id,
                    "drive_export",
                    "archive_node",
                    node_id,
                    "allow:exported",
                    {"format": ext_out, "bytes": len(raw_out)},
                )
                return WebResponse(200, ctype_out, raw_out, hdrs)

            return self._error(404, "지원하지 않는 폴더 자료함 경로입니다.", user, display_name, csrf_token, reauth_fresh)

        if path.startswith("/market/") and norm_method in ("GET", "POST"):
            tail = path[len("/market/") :].strip("/")
            segs = [s for s in tail.split("/") if s]
            if len(segs) == 2 and segs[1] == "pin" and norm_method == "POST":
                ds_id = segs[0]
                try:
                    toggle_dataset_pin(self.store, user, ds_id)
                except KeyError:
                    return self._error(404, "데이터셋을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                except PermissionError:
                    return self._error(403, "데이터셋 접근 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
                next_url = form_data.get("next", "/market")
                if not _is_safe_local_next(next_url):
                    next_url = "/market"
                return self._redirect(next_url, status=303)

            if len(segs) == 2 and segs[1] == "classify" and norm_method == "POST":
                ds_id = segs[0]
                try:
                    update_dataset_classification(
                        self.store,
                        user,
                        dataset_id=ds_id,
                        title=form_data.get("title", ""),
                        summary=form_data.get("summary", ""),
                        category_code=form_data.get("category_code", ""),
                        owner_dept_code=form_data.get("owner_dept_code", ""),
                        source_channel=form_data.get("source_channel", ""),
                        refresh_cycle=form_data.get("refresh_cycle", ""),
                        tags_raw=form_data.get("tags", ""),
                        lifecycle_status=form_data.get("lifecycle_status", ""),
                    )
                except KeyError:
                    return self._error(404, "데이터셋을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                except PermissionError:
                    return self._error(403, "분류 및 메타데이터 편집 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
                next_url = form_data.get("next", f"/market/{ds_id}")
                if not _is_safe_local_next(next_url):
                    next_url = f"/market/{ds_id}"
                sep = "&" if "?" in next_url else "?"
                return self._redirect(f"{next_url}{sep}classified=1", status=303)

            if len(segs) == 2 and segs[1] == "export" and norm_method == "GET":
                ds_id = segs[0]
                try:
                    ctype_out, dl_name, raw_out = export_dataset_slice(
                        self.store,
                        user,
                        ds_id,
                        contracts_dir=self.contracts_dir,
                        export_format=qs.get("format", ["csv"])[0],
                        entity_id=qs.get("entity_id", [""])[0],
                        date_from=qs.get("date_from", [""])[0],
                        date_to=qs.get("date_to", [""])[0],
                        provider_code=qs.get("provider_code", [""])[0],
                        query=qs.get("q", [""])[0],
                        source_type=qs.get("source_type", ["all"])[0],
                        dept_code=qs.get("dept_code", ["all"])[0],
                        only_decisions=qs.get("only_decisions", [""])[0] in ("1", "true", "yes"),
                    )
                except KeyError:
                    return self._error(404, "데이터셋을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                except PermissionError:
                    return self._error(403, "해당 데이터셋 추출 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
                except ValueError as exc:
                    return self._error(400, f"추출 요청 오류: {exc}", user, display_name, csrf_token, reauth_fresh)
                hdrs = _security_headers()
                hdrs["Content-Disposition"] = f'attachment; filename="{dl_name}"'
                return WebResponse(200, ctype_out, raw_out, hdrs)

            if len(segs) == 2 and segs[1] == "grant" and norm_method == "POST":
                ds_id = segs[0]
                try:
                    grant_dataset_access(
                        self.store,
                        user,
                        dataset_id=ds_id,
                        target_user_id=form_data.get("target_user_id", ""),
                        days=int(form_data.get("days", "7") or "7"),
                        note=form_data.get("note", ""),
                    )
                except KeyError:
                    return self._error(404, "대상 데이터셋 또는 사용자를 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                except PermissionError:
                    return self._error(403, "데이터셋 열람 권한 부여는 관리자/경영진만 수행할 수 있습니다.", user, display_name, csrf_token, reauth_fresh)
                except ValueError:
                    return self._error(400, "유효 기간 입력값이 올바르지 않습니다.", user, display_name, csrf_token, reauth_fresh)
                return self._redirect(f"/market/{ds_id}?granted=1", status=303)

            if len(segs) == 3 and segs[1] == "rows" and segs[2] == "save" and norm_method == "POST":
                ds_id = segs[0]
                try:
                    wb_payload = json.loads(form_data.get("content_json", "{}") or "{}")
                    if not isinstance(wb_payload, dict):
                        raise ValueError("invalid_workbook_payload")
                    save_custom_dataset_rows(
                        self.store,
                        user,
                        dataset_id=ds_id,
                        workbook_payload=wb_payload,
                        phi_salt=self.phi_salt,
                    )
                except KeyError:
                    return self._error(404, "수정할 사용자 정의 테이블을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
                except PermissionError:
                    return self._error(403, "테이블 직접 편집 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
                except (ValueError, json.JSONDecodeError) as exc:
                    return self._error(400, f"테이블 저장 검증 오류: {exc}", user, display_name, csrf_token, reauth_fresh)
                return self._redirect(f"/market/{ds_id}?rows_saved=1", status=303)

            if len(segs) == 1 and segs[0] not in ("collect", "templates", "categories", "drive") and norm_method == "GET":
                ds_id = segs[0]
                legacy_gdrive_redirects = {
                    "ds_gdrive_strategy_index": "/market/drive?folder=fld_ref_planning_docs",
                    "ds_gdrive_ir_hospital_kpi": "/market/drive/fil_ref_200_hospital_kpi",
                    "ds_gdrive_maestro_kpi_dict": "/market/drive/fil_ref_190_kpi_dict",
                    "ds_gdrive_investor_ir_log": "/market/drive/fil_ref_204_investor_ir",
                    "ds_gdrive_strategy_docs": "/market/drive?folder=fld_ref_planning_docs",
                }
                if ds_id in legacy_gdrive_redirects:
                    return self._redirect(legacy_gdrive_redirects[ds_id], status=302)
                ds = get_market_dataset(self.store, ds_id)
                if ds is None:
                    return self._error(404, "요청한 데이터셋을 찾을 수 없습니다.", user, display_name, csrf_token, reauth_fresh)

                banner_msg: str | None = None
                if qs.get("ingested"):
                    banner_msg = "새 정형 데이터가 PHI 가명화 및 검증을 통과해 데이터 마켓에 즉시 반영되었습니다."
                elif qs.get("granted"):
                    banner_msg = "한시 열람 권한(Grant)이 발급되어 감사 로그에 기록되었습니다."
                elif qs.get("classified"):
                    banner_msg = "데이터셋 분류·담당 부서·태그 정보가 저장되었습니다."
                elif qs.get("rows_saved"):
                    banner_msg = "엑셀형 직접 편집 내용이 PHI 스캔을 통과해 데이터셋에 즉시 저장되었습니다."

                candidate_users = (
                    [u for u in self.store.list_users() if str(u.get("user_id")) != user.user_id]
                    if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE)
                    else []
                )
                all_cats = list_market_categories(self.store, include_archived=True)
                all_depts = list_departments(self.store)
                can_tax = user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER, Role.CLINIC_LEAD)
                with self.store.connection() as conn:
                    is_pinned = (
                        conn.execute(
                            "SELECT 1 FROM market_user_pins WHERE user_id = :u AND dataset_id = :d",
                            {"u": user.user_id, "d": ds_id},
                        ).fetchone()
                        is not None
                    )
                try:
                    kind = str(ds["dataset_kind"])
                    if kind == "structured_table":
                        try:
                            page_num = int(qs.get("page", ["1"])[0] or "1")
                        except ValueError:
                            page_num = 1
                        try:
                            per_num = int(qs.get("per_page", ["25"])[0] or "25")
                        except ValueError:
                            per_num = 25
                        exp = query_structured_explorer(
                            self.store,
                            user,
                            ds_id,
                            contracts_dir=self.contracts_dir,
                            entity_id=qs.get("entity_id", [""])[0],
                            date_from=qs.get("date_from", [""])[0],
                            date_to=qs.get("date_to", [""])[0],
                            provider_code=qs.get("provider_code", [""])[0],
                            query=qs.get("q", [""])[0],
                            sort_by=qs.get("sort_by", [""])[0],
                            sort_dir=qs.get("sort_dir", ["desc"])[0],
                            page=page_num,
                            per_page=per_num,
                            metric_col=qs.get("metric", [""])[0],
                        )
                        has_row_filter = any(
                            bool(qs.get(k, [""])[0].strip())
                            for k in ("entity_id", "date_from", "date_to", "provider_code", "q")
                        )
                        editable_wb: dict[str, Any] | None = None
                        if str(ds.get("contract_id")) == "custom_table" and can_tax and not has_row_filter:
                            try:
                                editable_wb = fetch_custom_dataset_sheet_payload(self.store, user, ds_id)
                            except (KeyError, PermissionError):
                                editable_wb = None
                        record_dataset_view(self.store, user, ds_id)
                        return self._html(
                            200,
                            render_structured_explorer_page(
                                user=user,
                                display_name=display_name,
                                csrf_token=csrf_token,
                                reauth_fresh=reauth_fresh,
                                explorer=exp,
                                candidate_users=candidate_users,
                                categories=all_cats,
                                departments=all_depts,
                                is_pinned=is_pinned,
                                can_manage_taxonomy=can_tax,
                                editable_workbook=editable_wb,
                                banner_message=banner_msg,
                            ),
                        )
                    if kind == "wiki_collection":
                        col = query_collection_explorer(
                            self.store,
                            user,
                            ds_id,
                            query=qs.get("q", [""])[0],
                            source_type=qs.get("source_type", ["all"])[0],
                            dept_code=qs.get("dept_code", ["all"])[0],
                            selected_doc_id=qs.get("doc", [""])[0],
                        )
                        record_dataset_view(self.store, user, ds_id)
                        return self._html(
                            200,
                            render_wiki_explorer_page(
                                user=user,
                                display_name=display_name,
                                csrf_token=csrf_token,
                                reauth_fresh=reauth_fresh,
                                explorer=col,
                                departments=all_depts,
                                candidate_users=candidate_users,
                                categories=all_cats,
                                is_pinned=is_pinned,
                                can_manage_taxonomy=can_tax,
                                banner_message=banner_msg,
                            ),
                        )
                    col = query_collection_explorer(
                        self.store,
                        user,
                        ds_id,
                        query=qs.get("q", [""])[0],
                        only_decisions=qs.get("only_decisions", [""])[0] in ("1", "true", "yes"),
                    )
                    record_dataset_view(self.store, user, ds_id)
                    return self._html(
                        200,
                        render_chat_explorer_page(
                            user=user,
                            display_name=display_name,
                            csrf_token=csrf_token,
                            reauth_fresh=reauth_fresh,
                            explorer=col,
                            candidate_users=candidate_users,
                            categories=all_cats,
                            departments=all_depts,
                            is_pinned=is_pinned,
                            can_manage_taxonomy=can_tax,
                            banner_message=banner_msg,
                        ),
                    )
                except PermissionError:
                    return self._error(403, "해당 데이터셋 열람 권한이 없습니다. 관리자에게 한시 권한 부여를 요청해 주세요.", user, display_name, csrf_token, reauth_fresh)

        if path == "/reauth" and norm_method == "POST":
            ok = self.store.mark_reauth(str(raw_token), form_data.get("password", ""))
            next_path = form_data.get("next", "/archive")
            if not _is_safe_local_next(next_path):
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

        if path == "/collector/sync-all" and norm_method == "POST":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "증분 동기화 실행 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            sync_res = run_incremental_sync_cycle(
                self.store,
                self.paths,
                actor_user_id=user.user_id,
                phi_salt=self.phi_salt,
                notion_transport=self.notion_transport,
                telegram_transport=self.telegram_transport,
            )
            next_url = form_data.get("next", "/market/collect")
            if not _is_safe_local_next(next_url):
                next_url = "/market/collect"
            sep = "&" if "?" in next_url else "?"
            return self._redirect(
                f"{next_url}{sep}synced_all=1&synced_cnt={sync_res['total_synced']}&skipped_cnt={sync_res['inbox_skipped']}",
                status=303,
            )

        if path == "/collector/departments" and norm_method == "POST":
            if user.role not in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER):
                return self._error(403, "부서 및 Notion 루트 설정 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            dept_code = form_data.get("dept_code", "").strip().lower()
            dept_name = form_data.get("dept_name", "").strip()
            domain = form_data.get("domain", "ops").strip().lower()
            default_entity_id = form_data.get("default_entity_id", "").strip() or None
            default_sens = form_data.get("default_sensitivity", Sensitivity.L3_INTERNAL.value).strip()
            existing_dept = get_department(self.store, dept_code)
            if (
                default_sens in (Sensitivity.L0_BRONZE_PHI.value, Sensitivity.L1_CONFIDENTIAL.value)
                or (existing_dept and str(existing_dept.get("default_sensitivity")) == Sensitivity.L1_CONFIDENTIAL.value)
            ) and (user.role != Role.SUPER_ADMIN or not user.reauth_fresh):
                return self._error(
                    403,
                    "대외비(L1) 부서 설정/변경은 최고관리자의 최근 재인증 후 가능합니다.",
                    user,
                    display_name,
                    csrf_token,
                    reauth_fresh,
                )
            if existing_dept and user.role == Role.HQ_MANAGER and str(existing_dept.get("default_sensitivity")) != default_sens:
                return self._error(403, "본부 매니저는 부서 민감도 등급을 변경할 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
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
            d_code = form_data.get("dept_code", "").strip().lower()
            if d_code and form_data.get("auto_dept_folder", "1") == "1":
                dept_obj = get_department(self.store, d_code)
                d_name = str(dept_obj["dept_name"]) if dept_obj else d_code
                try:
                    ensure_department_shared_folder(self.store, dept_code=d_code, dept_name=d_name, owner_user_id=user.user_id)
                except ValueError:
                    pass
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
                d_code = form_data.get("dept_code", "").strip().lower()
                if d_code:
                    dept_obj = get_department(self.store, d_code)
                    d_name = str(dept_obj["dept_name"]) if dept_obj else d_code
                    try:
                        ensure_department_shared_folder(self.store, dept_code=d_code, dept_name=d_name, owner_user_id=user.user_id)
                    except ValueError:
                        pass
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
                concrete_ents = sorted(e for e in user.allowed_entities if e != "*")
                if concrete_ents:
                    target_entity = concrete_ents[0]
                elif user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE):
                    target_entity = "KR_TU_GANGNAM"
                else:
                    return self._error(403, "할당된 거점 법인 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            upload_digest = hashlib.sha256(f"{user.user_id}:{title_val}:{body_val[:120]}".encode("utf-8")).hexdigest()[:12]
            item_id = f"upload_{upload_digest}"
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
            safe_items = [
                {k: v for k, v in it.items() if k != "bronze_path"}
                for it in items
            ]
            return self._json(200, {"count": len(safe_items), "items": safe_items})

        if path == "/reports" and norm_method == "GET":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "외부 투자자 또는 파트너는 내부 보고서에 접근할 수 없습니다.", user, display_name, csrf_token, reauth_fresh)
            rpt_banner = (
                "데이터 마켓 최신 Silver 원장 기준으로 일일·월간 경영 보고서가 갱신되었습니다."
                if qs.get("refreshed")
                else (qs.get("msg", [""])[0] or None)
            )
            return self._render_reports_route(user, display_name, csrf_token, reauth_fresh, banner_message=rpt_banner)

        if path == "/reports/refresh" and norm_method == "POST":
            if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                return self._error(403, "보고서 최신화 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
            with self.store.connection() as conn:
                day_row = conn.execute("SELECT COALESCE(MAX(paid_date), '2026-04-29') AS p FROM silver_dental_billing").fetchone()
                ent_rows = conn.execute("SELECT DISTINCT entity_id FROM silver_dental_billing ORDER BY entity_id").fetchall()
                mon_row = conn.execute("SELECT COALESCE(MAX(report_month), '2026-04') AS p FROM silver_mso_monthly").fetchone()
            latest_day = str(day_row["p"] or "2026-04-29") if day_row else "2026-04-29"
            latest_month = str(mon_row["p"] or "2026-04") if mon_row else "2026-04"
            entities = [str(r["entity_id"]) for r in ent_rows if str(r["entity_id"] or "").strip()] or ["KR_TU_GANGNAM"]
            for ent in entities:
                build_daily_flash_snapshot(self.store, period=latest_day, entity_id=ent)
            build_monthly_board_snapshot(self.store, period=latest_month)
            self.store.log_audit(
                user.user_id,
                "reports_refresh",
                "report_snapshots",
                latest_month,
                "allow:refreshed_from_market",
                {"daily_entities": entities, "period": latest_month},
            )
            return self._redirect("/reports?refreshed=1", status=303)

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
            all_signals = list_signals(self.store)
            all_proposals = list_proposals(self.store)
            if user.role not in (Role.SUPER_ADMIN, Role.EXECUTIVE) and "*" not in user.allowed_domains:
                signals = [
                    s for s in all_signals
                    if s.get("author_user_id") == user.user_id or str(s.get("domain") or "") in user.allowed_domains
                ]
                proposals = [
                    p for p in all_proposals
                    if str(p.get("domain") or "") in user.allowed_domains
                ]
            else:
                signals = all_signals
                proposals = all_proposals
            html_body = render_evolve_page(
                user=user,
                display_name=display_name,
                csrf_token=csrf_token,
                reauth_fresh=reauth_fresh,
                signals=signals,
                proposals=proposals,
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
            sim_email = f"{user.user_id}@zeronate.local"
            handle_jandi_webhook(
                self.store,
                self.paths,
                {
                    "topicId": form_data.get("topic_id", "topic_all_hands"),
                    "writerEmail": sim_email,
                    "text": form_data.get("text", ""),
                    "token": self.jandi_webhook_token or "",
                },
                salt=self.phi_salt,
                expected_token=self.jandi_webhook_token,
                allow_unsigned_local_sim=(os.environ.get("MOA_DEV_LOCALHOST", "1") == "1" and not self.jandi_webhook_token),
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
        elif _is_safe_local_next(raw_next) and raw_next != "/login":
            dest = raw_next
        elif principal and principal.role == Role.INVESTOR:
            dest = "/ir"
        elif principal and principal.role == Role.EXTERNAL_PARTNER:
            dest = "/archive"
        else:
            dest = "/market"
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
            chart_left_title = "단일 기간 매출 · EBITDA 비교 (AC)"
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
        allowed_dept_codes = {str(d["dept_code"]) for d in allowed_depts}
        dept_map = {str(d["dept_code"]): d for d in depts}
        stats = get_collector_stats(self.store)
        raw_runs = list_collector_runs(self.store, limit=30)
        runs = [r for r in raw_runs if str(r.get("dept_code")) in allowed_dept_codes][:12]
        active_run = None
        run_id_qs = qs.get("run", [""])[0].strip()
        if run_id_qs:
            candidate_run = get_collector_run(self.store, run_id_qs)
            if candidate_run is not None:
                c_dept = dept_map.get(str(candidate_run.get("dept_code")))
                if c_dept is None or not _can_collect_for_department(user, c_dept):
                    self.store.log_audit(
                        user.user_id,
                        "collector_run_read",
                        "collector_run",
                        run_id_qs,
                        "deny:department_scope_mismatch",
                    )
                    return self._error(403, "해당 부서의 수집 실행 내역 열람 권한이 없습니다.", user, display_name, csrf_token, reauth_fresh)
                active_run = candidate_run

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
            departments=allowed_depts,
            collectable_departments=allowed_depts,
            stats=stats,
            runs=runs,
            active_run=active_run,
            registry_items=[
                item for item in registry_items
                if str(item.get("owner_dept_code")) in allowed_dept_codes
            ],
            filter_dept=filter_dept,
            token_status=get_notion_token_status(self.paths),
            user_notion_connections=user_notion_conns,
            telegram_bot_status=get_telegram_bot_status(self.paths),
            telegram_chats=[
                ch for ch in list_telegram_chats(self.store)
                if not ch.get("dept_code") or str(ch.get("dept_code")) in allowed_dept_codes
            ],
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

        accessible_ds = list_accessible_datasets(self.store, user, kind_filter="structured_table")
        promoted_ds = [
            d
            for d in accessible_ds
            if not d.get("is_drive_vault") and str(d.get("contract_id") or "") == "custom_table"
        ]

        html_body = render_reports_page(
            user=user,
            display_name=display_name,
            csrf_token=csrf_token,
            reauth_fresh=reauth_fresh,
            daily_snapshot=visible_daily,
            monthly_snapshot=visible_monthly,
            promoted_datasets=promoted_ds,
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
        def _dispatch(self, method: str, *, send_body: bool = True) -> None:
            raw_len = (self.headers.get("Content-Length") or "0").strip()
            try:
                length = int(raw_len)
            except ValueError:
                msg = b"Invalid Content-Length header"
                hdrs = _security_headers()
                self.send_response(400)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(msg)))
                for k, v in hdrs.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(msg)
                return
            if length < 0 or length > MAX_UPLOAD_BYTES:
                msg = b"Request payload exceeds maximum upload size (100MB)"
                status = 400 if length < 0 else 413
                hdrs = _security_headers()
                self.send_response(status)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(msg)))
                for k, v in hdrs.items():
                    self.send_header(k, v)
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
            if send_body and resp.body:
                self.wfile.write(resp.body)

        def do_HEAD(self) -> None:  # noqa: N802
            self._dispatch("GET", send_body=False)

        def do_GET(self) -> None:  # noqa: N802
            upgrade = (self.headers.get("Upgrade") or "").strip().lower()
            ws_path = urlparse(self.path).path or ""
            if upgrade == "websocket" and ws_path.startswith("/ws/drive/"):
                self._handle_drive_ws(ws_path[len("/ws/drive/") :].strip("/"))
                return
            self._dispatch("GET")

        def _handle_drive_ws(self, raw_node_id: str) -> None:
            hdrs = {k: v for k, v in self.headers.items()}
            if _is_cross_site_mutation(hdrs):
                self.send_error(403, "Cross-site WebSocket blocked")
                return
            cookie_name = _session_cookie_name()
            raw_token = _parse_cookie(hdrs, cookie_name)
            session = app.store.get_session(raw_token)
            if session is None or session.get("must_change_password"):
                self.send_error(401, "Authentication required")
                return
            node_id = unquote(raw_node_id)
            if not node_id or "/" in node_id:
                self.send_error(400, "Invalid node id")
                return
            acc = resolve_node_access(app.store, session["user"], node_id)
            if not acc:
                self.send_error(403, "Access denied")
                return
            sec_key = (self.headers.get("Sec-WebSocket-Key") or "").strip()
            if not sec_key:
                self.send_error(400, "Missing Sec-WebSocket-Key")
                return
            accept_val = compute_ws_accept(sec_key)
            resp_raw = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept_val}\r\n\r\n"
            ).encode("ascii")
            self.wfile.write(resp_raw)
            self.wfile.flush()
            self.close_connection = True
            serve_drive_websocket_connection(
                self.request,
                app.collab_hub,
                node_id=node_id,
                user_id=session["user"].user_id,
                display_name=session["display_name"],
                access_level=acc,
            )

        def do_POST(self) -> None:  # noqa: N802
            self._dispatch("POST")

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    return RequestHandler


class _ExclusiveHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


def _load_runtime_phi_salt(dev_mode: bool) -> bytes:
    """Load PHI pseudonymization salt from PHI_SALT_HEX (fail closed in production)."""
    raw_hex = (os.environ.get("PHI_SALT_HEX") or "").strip()
    if raw_hex:
        try:
            decoded = bytes.fromhex(raw_hex)
        except ValueError as exc:
            raise RuntimeError("PHI_SALT_HEX must be valid hex") from exc
        if len(decoded) < 32:
            raise RuntimeError("PHI_SALT_HEX must decode to at least 32 bytes")
        return decoded
    if dev_mode:
        legacy = (os.environ.get("MOA_PHI_SALT") or "").encode("utf-8")
        return legacy if len(legacy) >= 16 else DEFAULT_DEMO_SALT
    raise RuntimeError("PHI_SALT_HEX is required when MOA_DEV_LOCALHOST=0")


def start_background_sync_scheduler(app: MoaWebApp, interval_minutes: int = 30) -> threading.Thread | None:
    """Start a low-overhead daemon thread for periodic incremental sync across inbox_drop & connectors."""
    if interval_minutes <= 0:
        return None
    interval_sec = max(60, interval_minutes * 60)

    def _loop() -> None:
        while not threading.Event().wait(interval_sec):
            try:
                run_incremental_sync_cycle(
                    app.store,
                    app.paths,
                    actor_user_id="ceo",
                    phi_salt=app.phi_salt,
                    notion_transport=app.notion_transport,
                    telegram_transport=app.telegram_transport,
                )
            except Exception:
                pass

    t = threading.Thread(target=_loop, name="moa-incremental-sync", daemon=True)
    t.start()
    return t


def run_server(host: str = "127.0.0.1", port: int = 8787) -> None:
    """Bootstrap SQLite database (demo seed only when MOA_DEV_LOCALHOST=1) and start HTTP server."""
    host = (os.environ.get("MOA_HOST") or host).strip() or "127.0.0.1"
    try:
        port = int(os.environ.get("MOA_PORT") or port)
    except ValueError:
        port = 8787
    project_root = Path(__file__).resolve().parents[2]
    dev_mode = os.environ.get("MOA_DEV_LOCALHOST", "1") == "1"
    phi_salt = _load_runtime_phi_salt(dev_mode)
    jandi_tok = (os.environ.get("JANDI_WEBHOOK_TOKEN") or "").strip() or None
    kakao_tok = (os.environ.get("KAKAO_WEBHOOK_TOKEN") or "").strip() or None

    paths = AppPaths.from_env()
    db_path = paths.storage_dir / "moa_mini.db"
    store = DatabaseStore(db_path)
    store.init_schema()

    if dev_mode and store.get_user_principal("ceo") is None:
        seed_demo_workspace(store, paths, project_root / "contracts", phi_salt=phi_salt)
    ensure_default_market_datasets(store)
    ensure_vault_search_index_backfilled(store)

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
        phi_salt=phi_salt,
        jandi_webhook_token=jandi_tok,
        kakao_webhook_token=kakao_tok,
    )
    httpd = _ExclusiveHTTPServer((host, port), _make_handler(app))
    try:
        auto_sync_mins = int(os.environ.get("MOA_AUTO_SYNC_MINUTES", "30") or "30")
    except ValueError:
        auto_sync_mins = 30
    start_background_sync_scheduler(app, interval_minutes=auto_sync_mins)
    print(f"MOA-Mini local server listening on http://{host}:{port} (db={db_path})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down MOA-Mini server...")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    run_server()
