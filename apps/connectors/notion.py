"""Read-only Notion connector: incremental sync + live HTTPS v1 API tree fetcher."""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode, urlparse

from apps.archive.scanner import ingest_raw_file
from apps.connectors.base import get_cursor, save_cursor, validate_official_url
from apps.connectors.collector import format_notion_uuid, normalize_notion_id
from apps.core.authz import Sensitivity
from apps.core.paths import AppPaths
from apps.db.store import DatabaseStore

NOTION_API_BASE = "https://api.notion.com/v1"
NOTION_API_VERSION = "2022-06-28"
_TOKEN_CONFIG_FILENAME = "notion_collector.json"
_OAUTH_APP_CONFIG_FILENAME = "notion_oauth_app.json"
DEFAULT_NOTION_OAUTH_REDIRECT = "http://localhost:8787/account/oauth/notion/callback"


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Fail-closed redirect blocker satisfying ASVS R5/07 without allow_redirects."""

    def redirect_request(  # noqa: PLR0913
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


def _token_config_path(paths: AppPaths) -> Path:
    return paths.config_dir / _TOKEN_CONFIG_FILENAME


def load_notion_token(paths: AppPaths) -> str | None:
    """Load Notion token from NOTION_TOKEN env var or gitignored local config JSON."""
    env_tok = (os.environ.get("NOTION_TOKEN") or "").strip()
    if env_tok:
        return env_tok
    cfg_path = _token_config_path(paths)
    if not cfg_path.is_file():
        return None
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        tok = str(data.get("notion_token") or "").strip()
        return tok or None
    except Exception:
        return None


def _atomic_write_notion_json(cfg_path: Path, data: dict[str, str]) -> None:
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg_path.with_name(f".{cfg_path.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    try:
        os.chmod(tmp_path, 0o600)
    except OSError:
        pass
    os.replace(tmp_path, cfg_path)


def save_notion_token(paths: AppPaths, token: str) -> None:
    """Persist or clear Read-Only Notion Integration token inside gitignored config_dir."""
    clean = token.strip()
    cfg_path = _token_config_path(paths)
    if not clean:
        if cfg_path.exists():
            cfg_path.unlink()
        return
    _atomic_write_notion_json(cfg_path, {"notion_token": clean})


def get_notion_token_status(paths: AppPaths) -> dict[str, Any]:
    """Return non-secret masked status of the configured Notion API token."""
    env_tok = (os.environ.get("NOTION_TOKEN") or "").strip()
    if env_tok:
        masked = f"{env_tok[:4]}****{env_tok[-4:]}" if len(env_tok) >= 10 else "configured"
        return {"configured": True, "source": "env", "masked": masked}
    cfg_path = _token_config_path(paths)
    if cfg_path.is_file():
        try:
            tok = str(json.loads(cfg_path.read_text(encoding="utf-8")).get("notion_token") or "").strip()
            if tok:
                masked = f"{tok[:4]}****{tok[-4:]}" if len(tok) >= 10 else "configured"
                return {"configured": True, "source": "local_config", "masked": masked}
        except Exception:
            pass
    return {"configured": False, "source": "none", "masked": ""}


def _oauth_app_config_path(paths: AppPaths) -> Path:
    return paths.config_dir / _OAUTH_APP_CONFIG_FILENAME


def save_notion_oauth_app(
    paths: AppPaths,
    *,
    client_id: str,
    client_secret: str,
    redirect_uri: str = DEFAULT_NOTION_OAUTH_REDIRECT,
) -> None:
    """Persist Notion OAuth Client ID & Secret inside gitignored config_dir (never .env)."""
    cid = client_id.strip()
    csec = client_secret.strip()
    redir = (redirect_uri or DEFAULT_NOTION_OAUTH_REDIRECT).strip()
    cfg_path = _oauth_app_config_path(paths)
    if not cid and not csec:
        if cfg_path.exists():
            cfg_path.unlink()
        return
    if not cid or not csec:
        raise ValueError("client_id_and_secret_required")
    parsed_redir = urlparse(redir)
    host = (parsed_redir.hostname or "").lower()
    if parsed_redir.scheme.lower() != "https" and not (
        parsed_redir.scheme.lower() == "http" and host in ("127.0.0.1", "localhost")
    ):
        raise ValueError("oauth_redirect_uri_must_be_https_or_loopback")
    _atomic_write_notion_json(
        cfg_path,
        {
            "client_id": cid,
            "client_secret": csec,
            "redirect_uri": redir,
        },
    )


def load_notion_oauth_app(paths: AppPaths) -> dict[str, str] | None:
    """Load Notion OAuth app config from environment or gitignored JSON config."""
    env_id = (os.environ.get("NOTION_OAUTH_CLIENT_ID") or "").strip()
    env_sec = (os.environ.get("NOTION_OAUTH_CLIENT_SECRET") or "").strip()
    env_redir = (os.environ.get("NOTION_OAUTH_REDIRECT_URI") or "").strip()
    if env_id and env_sec:
        return {
            "client_id": env_id,
            "client_secret": env_sec,
            "redirect_uri": env_redir or DEFAULT_NOTION_OAUTH_REDIRECT,
            "source": "env",
        }
    cfg_path = _oauth_app_config_path(paths)
    if not cfg_path.is_file():
        return None
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        cid = str(data.get("client_id") or "").strip()
        csec = str(data.get("client_secret") or "").strip()
        redir = str(data.get("redirect_uri") or DEFAULT_NOTION_OAUTH_REDIRECT).strip()
        if cid and csec:
            return {
                "client_id": cid,
                "client_secret": csec,
                "redirect_uri": redir,
                "source": "local_config",
            }
    except Exception:
        pass
    return None


def get_notion_oauth_app_status(paths: AppPaths) -> dict[str, Any]:
    """Return non-secret Notion OAuth app status for UI display."""
    cfg = load_notion_oauth_app(paths)
    if not cfg:
        return {
            "configured": False,
            "source": "none",
            "client_id": "",
            "redirect_uri": DEFAULT_NOTION_OAUTH_REDIRECT,
            "masked_secret": "",
        }
    sec = cfg["client_secret"]
    masked = f"{sec[:6]}****{sec[-4:]}" if len(sec) >= 12 else "****"
    return {
        "configured": True,
        "source": cfg["source"],
        "client_id": cfg["client_id"],
        "redirect_uri": cfg["redirect_uri"],
        "masked_secret": masked,
    }


def build_notion_oauth_authorize_url(
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
) -> str:
    """Build official HTTPS Notion OAuth 2.0 authorization URL."""
    qs = urlencode(
        {
            "client_id": client_id.strip(),
            "response_type": "code",
            "owner": "user",
            "redirect_uri": redirect_uri.strip(),
            "state": state,
        }
    )
    return validate_official_url(f"{NOTION_API_BASE}/oauth/authorize?{qs}")


def exchange_notion_oauth_code(
    *,
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
    transport: Callable[[str, str, dict[str, str], dict[str, Any] | None], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Exchange OAuth authorization code for user-scoped Notion access_token via Basic auth."""
    url = validate_official_url(f"{NOTION_API_BASE}/oauth/token")
    basic_raw = f"{client_id.strip()}:{client_secret.strip()}".encode("utf-8")
    basic_b64 = base64.b64encode(basic_raw).decode("ascii")
    headers = {
        "Authorization": f"Basic {basic_b64}",
        "Notion-Version": NOTION_API_VERSION,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    payload = {
        "grant_type": "authorization_code",
        "code": code.strip(),
        "redirect_uri": redirect_uri.strip(),
    }
    fn = transport or _default_notion_transport
    res = fn("POST", url, headers, payload)
    access_token = str(res.get("access_token") or "").strip()
    if not access_token:
        raise RuntimeError("notion_oauth_missing_access_token")
    owner = res.get("owner") if isinstance(res.get("owner"), dict) else {}
    owner_user = owner.get("user") if isinstance(owner.get("user"), dict) else {}
    person = owner_user.get("person") if isinstance(owner_user.get("person"), dict) else {}
    return {
        "access_token": access_token,
        "workspace_name": str(res.get("workspace_name") or ""),
        "workspace_id": str(res.get("workspace_id") or ""),
        "bot_id": str(res.get("bot_id") or ""),
        "owner_name": str(owner_user.get("name") or ""),
        "owner_email": str(person.get("email") or ""),
    }


def _default_notion_transport(
    method: str,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any] | None,
) -> dict[str, Any]:
    validate_official_url(url)
    body_bytes = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method.upper())
    opener = urllib.request.build_opener(_NoRedirectHandler)
    try:
        with opener.open(req, timeout=20) as resp:
            raw_bytes = resp.read(10 * 1024 * 1024 + 1)
            if len(raw_bytes) > 10 * 1024 * 1024:
                raise RuntimeError("notion_response_too_large")
            raw = raw_bytes.decode("utf-8", errors="replace")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        err_body = exc.read(512).decode("utf-8", errors="replace")[:300]
        auth_hdr = headers.get("Authorization") or ""
        tok_part = auth_hdr.split()[-1] if auth_hdr.split() else ""
        if tok_part and len(tok_part) >= 8:
            err_body = err_body.replace(tok_part, "[REDACTED]")
        raise RuntimeError(f"notion_http_error:{exc.code}:{err_body}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"notion_network_error:{exc.reason}") from None


def _notion_api_json(
    method: str,
    path: str,
    token: str,
    payload: dict[str, Any] | None = None,
    *,
    transport: Callable[[str, str, dict[str, str], dict[str, Any] | None], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    url = validate_official_url(f"{NOTION_API_BASE}{path}")
    headers = {
        "Authorization": f"Bearer {token.strip()}",
        "Notion-Version": NOTION_API_VERSION,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    fn = transport or _default_notion_transport
    return fn(method.upper(), url, headers, payload)


def test_notion_token_live(
    token: str,
    *,
    transport: Callable[[str, str, dict[str, str], dict[str, Any] | None], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Verify Read-Only Notion Integration token via GET https://api.notion.com/v1/users/me."""
    if not token or not token.strip():
        raise ValueError("missing_notion_token")
    res = _notion_api_json("GET", "/users/me", token, transport=transport)
    bot_info = res.get("bot") if isinstance(res.get("bot"), dict) else {}
    owner = bot_info.get("owner") if isinstance(bot_info.get("owner"), dict) else {}
    owner_user = owner.get("user") if isinstance(owner.get("user"), dict) else {}
    person = owner_user.get("person") if isinstance(owner_user.get("person"), dict) else {}
    workspace_name = str(bot_info.get("workspace_name") or "")
    bot_name = str(res.get("name") or "Notion Integration")
    owner_email = str(person.get("email") or "")
    return {
        "ok": True,
        "bot_name": bot_name,
        "workspace_name": workspace_name,
        "owner_email": owner_email,
    }


def _rich_text_plain(rich_list: list[dict[str, Any]] | None) -> str:
    if not rich_list:
        return ""
    parts: list[str] = []
    for seg in rich_list:
        txt = str(seg.get("plain_text") or "")
        if not txt and isinstance(seg.get("text"), dict):
            txt = str(seg["text"].get("content") or "")
        parts.append(txt)
    return "".join(parts)


def _rich_text_to_markdown(rich_list: list[dict[str, Any]] | None) -> str:
    """Convert Notion rich_text spans preserving bold, italic, strike, code, and safe links."""
    if not rich_list:
        return ""
    parts: list[str] = []
    for seg in rich_list:
        txt = str(seg.get("plain_text") or "")
        if not txt and isinstance(seg.get("text"), dict):
            txt = str(seg["text"].get("content") or "")
        if not txt:
            continue
        ann = seg.get("annotations") if isinstance(seg.get("annotations"), dict) else {}
        href = str(seg.get("href") or "").strip()
        lead = txt[: len(txt) - len(txt.lstrip())]
        trail = txt[len(txt.rstrip()) :]
        core = txt.strip()
        if core:
            if ann.get("code"):
                core = f"`{core}`"
            else:
                if ann.get("bold"):
                    core = f"**{core}**"
                if ann.get("italic"):
                    core = f"*{core}*"
                if ann.get("strikethrough"):
                    core = f"~~{core}~~"
            if href and (href.startswith("https://") or href.startswith("http://")):
                core = f"[{core}]({href})"
        parts.append(f"{lead}{core}{trail}")
    return "".join(parts)


def _extract_page_properties_md(page_obj: dict[str, Any]) -> str:
    """Render safe non-PII Notion database item properties as a compact Markdown summary."""
    props = page_obj.get("properties")
    if not isinstance(props, dict) or not props:
        return ""
    items: list[str] = []
    for key, val in props.items():
        if not isinstance(val, dict):
            continue
        ptype = str(val.get("type") or "")
        if ptype == "title":
            continue
        low_key = str(key).lower()
        if any(p in low_key for p in ("phone", "email", "연락처", "이메일", "전화", "주민", "환자")):
            continue
        rendered_val = ""
        if ptype in ("select", "status") and isinstance(val.get(ptype), dict):
            rendered_val = str(val[ptype].get("name") or "").strip()
        elif ptype == "multi_select" and isinstance(val.get("multi_select"), list):
            rendered_val = ", ".join(str(x.get("name") or "") for x in val["multi_select"] if isinstance(x, dict) and x.get("name"))
        elif ptype == "date" and isinstance(val.get("date"), dict):
            start = str(val["date"].get("start") or "").strip()
            end = str(val["date"].get("end") or "").strip()
            rendered_val = f"{start} ~ {end}" if (start and end) else start
        elif ptype == "number" and val.get("number") is not None:
            rendered_val = str(val["number"])
        elif ptype == "checkbox":
            rendered_val = "완료" if val.get("checkbox") else "미완료"
        elif ptype == "url" and val.get("url"):
            u = str(val["url"]).strip()
            if u.startswith("https://") or u.startswith("http://"):
                rendered_val = u
        if rendered_val:
            items.append(f"- **{key}**: {rendered_val}")
    return "\n".join(items[:8])


def _extract_page_title(page_obj: dict[str, Any]) -> str:
    props = page_obj.get("properties") or {}
    if isinstance(props, dict):
        for prop_val in props.values():
            if isinstance(prop_val, dict) and prop_val.get("type") == "title":
                title_txt = _rich_text_plain(prop_val.get("title")).strip()
                if title_txt:
                    return title_txt
    if "title" in page_obj and isinstance(page_obj["title"], list):
        db_title = _rich_text_plain(page_obj["title"]).strip()
        if db_title:
            return db_title
    return str(page_obj.get("id") or "Untitled")


def _blocks_to_markdown(
    blocks: list[dict[str, Any]],
    *,
    token: str | None = None,
    transport: Callable[[str, str, dict[str, str], dict[str, Any] | None], dict[str, Any]] | None = None,
    indent: int = 0,
    nested_depth: int = 0,
    budget: list[int] | None = None,
) -> tuple[str, list[str], list[str]]:
    """Convert Notion block tree into rich Markdown plus child page/database IDs."""
    lines: list[str] = []
    child_pages: list[str] = []
    child_dbs: list[str] = []
    rem_budget = budget if budget is not None else [24]
    prefix_indent = "  " * indent

    def _fetch_nested(blk: dict[str, Any]) -> list[dict[str, Any]]:
        if not token or not blk.get("has_children") or nested_depth >= 3 or rem_budget[0] <= 0:
            return []
        bid_norm = normalize_notion_id(blk.get("id"))
        if not bid_norm:
            return []
        rem_budget[0] -= 1
        try:
            return _fetch_all_block_children(
                format_notion_uuid(bid_norm),
                token=token,
                transport=transport,
                max_pages_pagination=2,
            )
        except Exception:
            return []

    for blk in blocks:
        btype = str(blk.get("type") or "")
        data = blk.get(btype) or {}
        bid = str(blk.get("id") or "")

        if btype == "child_page":
            title = str(data.get("title") or bid)
            lines.append(f"{prefix_indent}- [하위 페이지] {title}")
            norm = normalize_notion_id(bid)
            if norm:
                child_pages.append(norm)
        elif btype == "child_database":
            title = str(data.get("title") or bid)
            lines.append(f"{prefix_indent}- [하위 데이터베이스] {title}")
            norm = normalize_notion_id(bid)
            if norm:
                child_dbs.append(norm)
        elif btype in ("column_list", "column", "synced_block"):
            nested = _fetch_nested(blk)
            if nested:
                n_md, n_cp, n_cd = _blocks_to_markdown(
                    nested,
                    token=token,
                    transport=transport,
                    indent=indent,
                    nested_depth=nested_depth + 1,
                    budget=rem_budget,
                )
                if n_md:
                    lines.append(n_md)
                child_pages.extend(n_cp)
                child_dbs.extend(n_cd)
        elif btype == "table":
            nested_rows = _fetch_nested(blk)
            if nested_rows:
                table_lines: list[str] = []
                for r_idx, r_blk in enumerate(nested_rows):
                    if str(r_blk.get("type") or "") != "table_row":
                        continue
                    cells = (r_blk.get("table_row") or {}).get("cells") or []
                    rendered_cells = [_rich_text_to_markdown(c).strip().replace("|", "\\|") for c in cells]
                    if not rendered_cells:
                        continue
                    table_lines.append("| " + " | ".join(rendered_cells) + " |")
                    if r_idx == 0:
                        table_lines.append("| " + " | ".join(["---"] * len(rendered_cells)) + " |")
                if table_lines:
                    lines.append("\n".join(table_lines))
        elif btype == "table_row":
            cells = data.get("cells") or []
            row_txt = " | ".join(_rich_text_to_markdown(cell).strip() for cell in cells)
            if row_txt.strip(" |"):
                lines.append(f"| {row_txt} |")
        elif btype in ("paragraph", "quote"):
            txt = _rich_text_to_markdown(data.get("rich_text")).strip()
            if txt:
                lines.append(f"{prefix_indent}> {txt}" if btype == "quote" else f"{prefix_indent}{txt}")
        elif btype in ("heading_1", "heading_2", "heading_3"):
            hashes = "#" * int(btype[-1])
            txt = _rich_text_to_markdown(data.get("rich_text")).strip()
            if txt:
                lines.append(f"{hashes} {txt}")
                if data.get("is_toggleable") and blk.get("has_children"):
                    nested = _fetch_nested(blk)
                    if nested:
                        n_md, n_cp, n_cd = _blocks_to_markdown(
                            nested,
                            token=token,
                            transport=transport,
                            indent=indent,
                            nested_depth=nested_depth + 1,
                            budget=rem_budget,
                        )
                        if n_md:
                            lines.append(n_md)
                        child_pages.extend(n_cp)
                        child_dbs.extend(n_cd)
        elif btype == "bulleted_list_item":
            txt = _rich_text_to_markdown(data.get("rich_text")).strip()
            if txt:
                lines.append(f"{prefix_indent}- {txt}")
                nested = _fetch_nested(blk)
                if nested:
                    n_md, n_cp, n_cd = _blocks_to_markdown(
                        nested,
                        token=token,
                        transport=transport,
                        indent=indent + 1,
                        nested_depth=nested_depth + 1,
                        budget=rem_budget,
                    )
                    if n_md:
                        lines.append(n_md)
                    child_pages.extend(n_cp)
                    child_dbs.extend(n_cd)
        elif btype == "numbered_list_item":
            txt = _rich_text_to_markdown(data.get("rich_text")).strip()
            if txt:
                lines.append(f"{prefix_indent}1. {txt}")
                nested = _fetch_nested(blk)
                if nested:
                    n_md, n_cp, n_cd = _blocks_to_markdown(
                        nested,
                        token=token,
                        transport=transport,
                        indent=indent + 1,
                        nested_depth=nested_depth + 1,
                        budget=rem_budget,
                    )
                    if n_md:
                        lines.append(n_md)
                    child_pages.extend(n_cp)
                    child_dbs.extend(n_cd)
        elif btype == "to_do":
            txt = _rich_text_to_markdown(data.get("rich_text")).strip()
            mark = "x" if data.get("checked") else " "
            if txt:
                lines.append(f"{prefix_indent}- [{mark}] {txt}")
                nested = _fetch_nested(blk)
                if nested:
                    n_md, n_cp, n_cd = _blocks_to_markdown(
                        nested,
                        token=token,
                        transport=transport,
                        indent=indent + 1,
                        nested_depth=nested_depth + 1,
                        budget=rem_budget,
                    )
                    if n_md:
                        lines.append(n_md)
                    child_pages.extend(n_cp)
                    child_dbs.extend(n_cd)
        elif btype in ("toggle", "callout"):
            txt = _rich_text_to_markdown(data.get("rich_text")).strip()
            tag = "[콜아웃]" if btype == "callout" else "[토글]"
            block_out = f"{prefix_indent}{tag} {txt}".rstrip()
            nested = _fetch_nested(blk)
            if nested:
                n_md, n_cp, n_cd = _blocks_to_markdown(
                    nested,
                    token=token,
                    transport=transport,
                    indent=indent + 1,
                    nested_depth=nested_depth + 1,
                    budget=rem_budget,
                )
                if n_md:
                    block_out = f"{block_out}\n{n_md}" if block_out else n_md
                child_pages.extend(n_cp)
                child_dbs.extend(n_cd)
            if block_out:
                lines.append(block_out)
        elif btype == "code":
            lang = str(data.get("language") or "")
            txt = _rich_text_plain(data.get("rich_text"))
            lines.append(f"```{lang}\n{txt}\n```")
        elif btype in ("bookmark", "embed", "link_preview"):
            burl = str(data.get("url") or "").strip()
            if burl:
                lines.append(f"{prefix_indent}- [링크]({burl})" if (burl.startswith("https://") or burl.startswith("http://")) else f"{prefix_indent}- [링크] {burl}")
        elif btype == "equation":
            expr = str(data.get("expression") or "").strip()
            if expr:
                lines.append(f"```math\n{expr}\n```")
        elif btype in ("image", "pdf", "file"):
            cap = _rich_text_plain(data.get("caption")).strip()
            label = f"첨부 {btype}: {cap}" if cap else f"첨부 {btype} (Notion 원본에서 확인)"
            lines.append(f"{prefix_indent}> [{label}]")
        elif btype == "divider":
            lines.append("---")

    return "\n\n".join(lines).strip(), child_pages, child_dbs


def _fetch_all_block_children(
    block_id_uuid: str,
    *,
    token: str,
    transport: Callable[[str, str, dict[str, str], dict[str, Any] | None], dict[str, Any]] | None = None,
    max_pages_pagination: int = 5,
) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(max_pages_pagination):
        q: dict[str, str] = {"page_size": "100"}
        if cursor:
            q["start_cursor"] = cursor
        suffix = f"?{urlencode(q)}"
        res = _notion_api_json(
            "GET",
            f"/blocks/{block_id_uuid}/children{suffix}",
            token,
            transport=transport,
        )
        collected.extend(res.get("results") or [])
        if not res.get("has_more") or not res.get("next_cursor"):
            break
        cursor = str(res["next_cursor"])
    return collected


def fetch_notion_tree_live(
    root_id: str,
    *,
    token: str,
    max_pages: int = 50,
    max_depth: int = 4,
    transport: Callable[[str, str, dict[str, str], dict[str, Any] | None], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Traverse a Notion page/database subtree read-only via official API v1."""
    clean_root = normalize_notion_id(root_id)
    if not clean_root:
        raise ValueError("invalid_notion_root_id")
    if not token.strip():
        raise ValueError("missing_notion_token")

    docs: list[dict[str, Any]] = []
    visited_pages: set[str] = set()
    visited_dbs: set[str] = set()
    queue: deque[tuple[str, str, int]] = deque([("page", clean_root, 0)])

    while queue and len(docs) < max_pages:
        kind, norm_id, depth = queue.popleft()
        if depth > max_depth:
            continue
        uuid_str = format_notion_uuid(norm_id)

        if kind == "database":
            if norm_id in visited_dbs:
                continue
            visited_dbs.add(norm_id)
            db_res = _notion_api_json(
                "POST",
                f"/databases/{uuid_str}/query",
                token,
                payload={"page_size": min(50, max_pages)},
                transport=transport,
            )
            for row in db_res.get("results") or []:
                row_id = normalize_notion_id(row.get("id"))
                if row_id and row_id not in visited_pages:
                    queue.append(("page", row_id, depth + 1))
            continue

        if norm_id in visited_pages:
            continue
        visited_pages.add(norm_id)

        try:
            page_obj = _notion_api_json("GET", f"/pages/{uuid_str}", token, transport=transport)
        except RuntimeError as exc:
            # If the user configured a Database ID as department root, transparently query it.
            if depth == 0 and ("is a database" in str(exc) or "validation_error" in str(exc) or ":404:" in str(exc)):
                queue.appendleft(("database", norm_id, 0))
                continue
            raise

        title = _extract_page_title(page_obj)
        blocks = _fetch_all_block_children(uuid_str, token=token, transport=transport)
        md_body, child_pages, child_dbs = _blocks_to_markdown(blocks, token=token, transport=transport)
        props_md = _extract_page_properties_md(page_obj)
        combined_parts = [p for p in (f"## 속성 요약\n\n{props_md}" if props_md else "", md_body) if p]
        full_body = "\n\n".join(combined_parts)

        docs.append(
            {
                "external_id": norm_id,
                "source_type": "notion",
                "title": title,
                "body": full_body or f"{title} (내용 블록 없음)",
                "edited_at": page_obj.get("last_edited_time"),
                "url": page_obj.get("url") or f"https://www.notion.so/{norm_id}",
            }
        )

        if depth < max_depth:
            for cp in child_pages:
                if cp not in visited_pages:
                    queue.append(("page", cp, depth + 1))
            for cd in child_dbs:
                if cd not in visited_dbs:
                    queue.append(("database", cd, depth + 1))

    return docs


def fetch_notion_accessible_pages_live(
    *,
    token: str,
    max_pages: int = 30,
    transport: Callable[[str, str, dict[str, str], dict[str, Any] | None], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Fetch pages accessible to an OAuth or integration token via POST /v1/search."""
    if not token.strip():
        raise ValueError("missing_notion_token")
    limit = max(1, min(int(max_pages), 100))
    res = _notion_api_json(
        "POST",
        "/search",
        token,
        payload={"filter": {"value": "page", "property": "object"}, "page_size": min(limit, 50)},
        transport=transport,
    )
    docs: list[dict[str, Any]] = []
    visited: set[str] = set()
    for page_obj in (res.get("results") or [])[:limit]:
        norm_id = normalize_notion_id(page_obj.get("id"))
        if not norm_id or norm_id in visited:
            continue
        visited.add(norm_id)
        uuid_str = format_notion_uuid(norm_id)
        title = _extract_page_title(page_obj)
        blocks = _fetch_all_block_children(uuid_str, token=token, transport=transport)
        md_body, _, _ = _blocks_to_markdown(blocks, token=token, transport=transport)
        props_md = _extract_page_properties_md(page_obj)
        combined_parts = [p for p in (f"## 속성 요약\n\n{props_md}" if props_md else "", md_body) if p]
        full_body = "\n\n".join(combined_parts)
        docs.append(
            {
                "external_id": norm_id,
                "source_type": "notion",
                "title": title,
                "body": full_body or f"{title} (내용 블록 없음)",
                "edited_at": page_obj.get("last_edited_time"),
                "url": page_obj.get("url") or f"https://www.notion.so/{norm_id}",
            }
        )
    return docs


def build_synthetic_notion_pages() -> list[dict[str, Any]]:
    """Return synthetic Notion pages for local Sprint 2 verification (0% real data)."""
    return [
        {
            "id": "nt_gangnam_consult_v2",
            "title": "노션 임상 위키 — 강남점 제로네이트 상담 스크립트 v2",
            "body": (
                "초진 내원 시 비급여 보철 설명 및 동의율 관리 표준 안내. "
                "강남점 코디네이터 담당 문의: 010-0000-4321 / clinic-gn@example.invalid. "
                "유효기간 내 상담 후 72% 이상 동의 목표."
            ),
            "domain": "dental",
            "entity_id": "KR_TU_GANGNAM",
            "sensitivity": Sensitivity.L2_ENTITY_RESTRICTED.value,
            "last_edited_time": "2026-04-20T09:15:00Z",
        },
        {
            "id": "nt_global_sop_onboarding",
            "title": "노션 전사 위키 — 2026 글로벌 클리닉 온보딩 표준 가이드",
            "body": (
                "신규 거점 오픈 시 데이터 주권 규정에 따라 원시 PHI는 로컬 브론즈 금고에만 보관하고, "
                "본사 허브에는 비식별 Silver/Gold 지표만 동기화한다."
            ),
            "domain": "ops",
            "entity_id": None,
            "sensitivity": Sensitivity.L3_INTERNAL.value,
            "last_edited_time": "2026-04-21T10:30:00Z",
        },
    ]


def sync_notion_pages(
    store: DatabaseStore,
    paths: AppPaths,
    pages: list[dict[str, Any]],
    *,
    salt: bytes,
) -> dict[str, Any]:
    """Incrementally ingest read-only Notion pages filtered by saved cursor."""
    prev_cursor = get_cursor(store, "notion") or ""
    sorted_pages = sorted(pages, key=lambda p: str(p.get("last_edited_time", "")))

    synced_ids: list[str] = []
    max_cursor = prev_cursor
    for page in sorted_pages:
        edited = str(page.get("last_edited_time", ""))
        if prev_cursor and edited and edited <= prev_cursor:
            continue
        page_id = str(page["id"])
        sens = Sensitivity(str(page.get("sensitivity", Sensitivity.L3_INTERNAL.value)))
        if sens == Sensitivity.L0_BRONZE_PHI:
            raise ValueError("deny:notion_cannot_ingest_l0_phi")

        title = str(page.get("title", page_id))
        body = str(page.get("body", ""))
        raw_md = f"# {title}\n\n{body}\n".encode("utf-8")
        ingest_raw_file(
            store,
            paths,
            item_id=f"notion_{page_id}",
            source_type="notion",
            domain=str(page.get("domain", "ops")),
            entity_id=page.get("entity_id"),
            sensitivity=sens,
            title=title,
            filename=f"notion_{page_id}.md",
            raw_bytes=raw_md,
            salt=salt,
        )
        synced_ids.append(f"notion_{page_id}")
        if edited > max_cursor:
            max_cursor = edited

    save_cursor(
        store,
        "notion",
        cursor_value=max_cursor or prev_cursor or None,
        items_synced=len(synced_ids),
        status="ok",
    )
    store.log_audit(
        "system_notion_sync",
        "connector_sync",
        "notion",
        max_cursor or "initial",
        "allow:notion_synced",
        {"items_synced": len(synced_ids)},
    )
    return {
        "connector": "notion",
        "items_synced": len(synced_ids),
        "synced_ids": synced_ids,
        "cursor": max_cursor or prev_cursor,
    }
