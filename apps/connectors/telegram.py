"""Official Telegram Bot API & Desktop Export connector for zero-duplicate team chat archiving."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import urllib.error
import urllib.request
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from apps.connectors.base import get_cursor, save_cursor, validate_official_url
from apps.connectors.collector import (
    DEFAULT_SECURITY_KEYWORDS,
    collect_documents_for_department,
    ensure_default_departments,
    get_department,
)
from apps.core.paths import AppPaths, nfc_name
from apps.core.phi_gate import _redact_inline_phi, pseudonymize_id
from apps.db.store import DatabaseStore, utc_iso


def _redact_phi(text: str) -> str:
    return _redact_inline_phi(text)[0]

TELEGRAM_API_BASE = "https://api.telegram.org"
_BOT_CONFIG_FILENAME = "telegram_bot.json"
_KST = timezone(timedelta(hours=9))
_URL_RE = re.compile(r"https?://[^\s<>()\]\"']+")
_CHAT_KEY_RE = re.compile(r"^-?\d{3,20}(?::\d{1,12})?$")
_DECISION_KEYWORDS: tuple[str, ...] = (
    "확정",
    "결론",
    "승인",
    "진행",
    "합의",
    "결정",
    "공지",
    "마감",
    "TODO",
    "DECISION",
)
_MAX_ZIP_FILES = 500
_MAX_ZIP_TOTAL_BYTES = 50 * 1024 * 1024

TransportFn = Callable[[str, str, dict[str, str], dict[str, Any] | None], dict[str, Any]]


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


def _scrub_token(text: str, token: str | None) -> str:
    clean = str(text or "")
    tok = (token or "").strip()
    if tok:
        clean = clean.replace(tok, "[REDACTED_TOKEN]")
    return re.sub(r"/bot\d+:[^/\s]+", "/bot[REDACTED_TOKEN]", clean)


def _bot_config_path(paths: AppPaths) -> Path:
    return paths.config_dir / _BOT_CONFIG_FILENAME


def load_telegram_bot_token(paths: AppPaths) -> str | None:
    """Load workspace Telegram Bot token from TELEGRAM_BOT_TOKEN env or gitignored config JSON."""
    env_tok = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if env_tok:
        return env_tok
    cfg_path = _bot_config_path(paths)
    if not cfg_path.is_file():
        return None
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        tok = str(data.get("bot_token") or "").strip()
        return tok or None
    except Exception:
        return None


def save_telegram_bot_token(paths: AppPaths, token: str) -> None:
    """Persist or clear workspace Telegram Bot token inside gitignored config_dir (never .env)."""
    clean = token.strip()
    cfg_path = _bot_config_path(paths)
    if not clean:
        if cfg_path.exists():
            cfg_path.unlink()
        return
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg_path.with_name(f".{cfg_path.name}.{hashlib.sha256(clean.encode('utf-8')).hexdigest()[:8]}.tmp")
    tmp_path.write_text(json.dumps({"bot_token": clean}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    try:
        os.chmod(tmp_path, 0o600)
    except OSError:
        pass
    os.replace(tmp_path, cfg_path)


def get_telegram_bot_status(paths: AppPaths) -> dict[str, Any]:
    """Return non-secret masked status of the workspace Telegram Bot token."""
    env_tok = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if env_tok:
        masked = f"{env_tok[:5]}****{env_tok[-4:]}" if len(env_tok) >= 12 else "configured"
        return {"configured": True, "source": "env", "masked": masked}
    cfg_path = _bot_config_path(paths)
    if cfg_path.is_file():
        try:
            tok = str(json.loads(cfg_path.read_text(encoding="utf-8")).get("bot_token") or "").strip()
            if tok:
                masked = f"{tok[:5]}****{tok[-4:]}" if len(tok) >= 12 else "configured"
                return {"configured": True, "source": "local_config", "masked": masked}
        except Exception:
            pass
    return {"configured": False, "source": "none", "masked": ""}


def _default_telegram_transport(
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
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"telegram_http_error:{exc.code}:{err_body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"telegram_network_error:{exc.reason}") from exc


def _telegram_api_post(
    method_name: str,
    token: str,
    payload: dict[str, Any] | None = None,
    *,
    transport: TransportFn | None = None,
) -> dict[str, Any]:
    clean_tok = (token or "").strip()
    if not clean_tok:
        raise ValueError("missing_telegram_bot_token")
    url = validate_official_url(f"{TELEGRAM_API_BASE}/bot{clean_tok}/{method_name}")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    fn = transport or _default_telegram_transport
    try:
        res = fn("POST", url, headers, payload)
    except Exception as exc:
        raise RuntimeError(_scrub_token(str(exc), clean_tok)) from None
    if not isinstance(res, dict) or not res.get("ok"):
        desc = _scrub_token(str((res or {}).get("description") or "unknown_api_error"), clean_tok)
        raise RuntimeError(f"telegram_api_error:{desc}")
    return res


def test_telegram_bot_live(
    token: str,
    *,
    transport: TransportFn | None = None,
) -> dict[str, Any]:
    """Verify Telegram Bot token via official POST https://api.telegram.org/bot<token>/getMe."""
    res = _telegram_api_post("getMe", token, {}, transport=transport)
    bot_info = res.get("result") if isinstance(res.get("result"), dict) else {}
    return {
        "ok": True,
        "bot_id": str(bot_info.get("id") or ""),
        "username": str(bot_info.get("username") or ""),
        "first_name": str(bot_info.get("first_name") or "Telegram Bot"),
        "can_read_all_group_messages": bool(bot_info.get("can_read_all_group_messages")),
    }


def fetch_telegram_updates_live(
    token: str,
    *,
    offset: int | None = None,
    limit: int = 100,
    transport: TransportFn | None = None,
) -> tuple[list[dict[str, Any]], int | None]:
    """Fetch official Bot API updates without auto-confirming past uncollected messages."""
    payload: dict[str, Any] = {
        "limit": max(1, min(int(limit), 100)),
        "timeout": 0,
        "allowed_updates": [
            "message",
            "edited_message",
            "channel_post",
            "edited_channel_post",
            "my_chat_member",
        ],
    }
    if offset is not None:
        payload["offset"] = int(offset)
    res = _telegram_api_post("getUpdates", token, payload, transport=transport)
    raw_updates = res.get("result") if isinstance(res.get("result"), list) else []
    updates = [u for u in raw_updates if isinstance(u, dict)]
    max_uid: int | None = None
    for upd in updates:
        uid = upd.get("update_id")
        if isinstance(uid, int) and (max_uid is None or uid > max_uid):
            max_uid = uid
    next_offset = (max_uid + 1) if max_uid is not None else offset
    return updates, next_offset


def make_chat_key(chat_id: str | int, thread_id: str | int | None = None) -> str:
    """Build canonical chat key ('<chat_id>' or '<chat_id>:<thread_id>' for Forum Topics)."""
    cid = str(chat_id).strip()
    tid = str(thread_id or "").strip()
    key = f"{cid}:{tid}" if tid else cid
    if not _CHAT_KEY_RE.match(key):
        raise ValueError(f"invalid_telegram_chat_key:{key}")
    return key


def list_telegram_chats(store: DatabaseStore) -> list[dict[str, Any]]:
    """List discovered Telegram chats and forum topics with bound department metadata."""
    ensure_default_departments(store)
    sql = (
        "SELECT tc.chat_key, tc.chat_id, tc.thread_id, tc.chat_title, tc.chat_type, "
        "tc.dept_code, tc.pseudonymize_speakers, tc.source_conn_id, "
        "tc.message_count, tc.last_message_at, tc.updated_at, "
        "COALESCE(cd.dept_name, '') AS dept_name, "
        "COALESCE(cd.default_sensitivity, '') AS default_sensitivity "
        "FROM telegram_chats tc "
        "LEFT JOIN collector_departments cd ON cd.dept_code = tc.dept_code "
        "ORDER BY COALESCE(tc.last_message_at, tc.updated_at) DESC, tc.chat_key ASC"
    )
    with store.connection() as conn:
        rows = conn.execute(sql).fetchall()
    return [dict(r) for r in rows]


def get_telegram_chat(store: DatabaseStore, chat_key: str) -> dict[str, Any] | None:
    """Return a single registered Telegram chat record with department metadata."""
    sql = (
        "SELECT tc.chat_key, tc.chat_id, tc.thread_id, tc.chat_title, tc.chat_type, "
        "tc.dept_code, tc.pseudonymize_speakers, tc.source_conn_id, "
        "tc.message_count, tc.last_message_at, tc.updated_at, "
        "COALESCE(cd.dept_name, '') AS dept_name "
        "FROM telegram_chats tc "
        "LEFT JOIN collector_departments cd ON cd.dept_code = tc.dept_code "
        "WHERE tc.chat_key = :ckey"
    )
    with store.connection() as conn:
        row = conn.execute(sql, {"ckey": chat_key.strip()}).fetchone()
    return dict(row) if row is not None else None


def upsert_telegram_chat(
    store: DatabaseStore,
    *,
    chat_id: str | int,
    chat_title: str,
    chat_type: str = "supergroup",
    thread_id: str | int | None = None,
    dept_code: str | None = None,
    pseudonymize_speakers: bool | None = None,
    source_conn_id: str = "",
) -> dict[str, Any]:
    """Register or update a Telegram chat/topic without clobbering an existing dept binding."""
    ensure_default_departments(store)
    cid = str(chat_id).strip()
    tid = str(thread_id or "").strip()
    ckey = make_chat_key(cid, tid)
    clean_title = nfc_name(chat_title or f"Telegram {cid}").strip()[:140] or f"Telegram {cid}"
    clean_type = str(chat_type or "supergroup").strip()[:32]
    clean_dept = dept_code.strip().lower() if dept_code and dept_code.strip() else None
    now_iso = utc_iso()

    existing = get_telegram_chat(store, ckey)
    if existing is None:
        sql = (
            "INSERT INTO telegram_chats ("
            "chat_key, chat_id, thread_id, chat_title, chat_type, dept_code, "
            "pseudonymize_speakers, source_conn_id, message_count, last_message_at, updated_at"
            ") VALUES ("
            ":ckey, :cid, :tid, :title, :ctype, :dept, :pseudo, :conn_id, 0, NULL, :now_iso"
            ")"
        )
        with store.connection() as conn:
            conn.execute(
                sql,
                {
                    "ckey": ckey,
                    "cid": cid,
                    "tid": tid,
                    "title": clean_title,
                    "ctype": clean_type,
                    "dept": clean_dept,
                    "pseudo": 1 if pseudonymize_speakers else 0,
                    "conn_id": source_conn_id.strip()[:40],
                    "now_iso": now_iso,
                },
            )
    else:
        next_dept = existing.get("dept_code") or clean_dept
        next_pseudo = (
            existing.get("pseudonymize_speakers", 0)
            if pseudonymize_speakers is None
            else (1 if pseudonymize_speakers else 0)
        )
        next_conn = source_conn_id.strip()[:40] or str(existing.get("source_conn_id") or "")
        upd_sql = (
            "UPDATE telegram_chats SET "
            "chat_title = :title, chat_type = :ctype, dept_code = :dept, "
            "pseudonymize_speakers = :pseudo, source_conn_id = :conn_id, updated_at = :now_iso "
            "WHERE chat_key = :ckey"
        )
        with store.connection() as conn:
            conn.execute(
                upd_sql,
                {
                    "ckey": ckey,
                    "title": clean_title,
                    "ctype": clean_type,
                    "dept": next_dept,
                    "pseudo": next_pseudo,
                    "conn_id": next_conn,
                    "now_iso": now_iso,
                },
            )
    return get_telegram_chat(store, ckey) or {}


def bind_telegram_chat_department(
    store: DatabaseStore,
    *,
    chat_key: str,
    dept_code: str,
    actor_user_id: str,
    pseudonymize_speakers: bool = False,
) -> dict[str, Any]:
    """Bind a discovered Telegram team chat to a single destination department."""
    ensure_default_departments(store)
    clean_key = chat_key.strip()
    chat = get_telegram_chat(store, clean_key)
    if chat is None:
        raise ValueError(f"unknown_telegram_chat:{clean_key}")
    clean_dept = dept_code.strip().lower()
    dept = get_department(store, clean_dept)
    if dept is None:
        raise ValueError(f"unknown_department:{clean_dept}")

    sql = (
        "UPDATE telegram_chats SET "
        "dept_code = :dept, pseudonymize_speakers = :pseudo, updated_at = :now_iso "
        "WHERE chat_key = :ckey"
    )
    with store.connection() as conn:
        conn.execute(
            sql,
            {
                "ckey": clean_key,
                "dept": clean_dept,
                "pseudo": 1 if pseudonymize_speakers else 0,
                "now_iso": utc_iso(),
            },
        )
    store.log_audit(
        actor_user_id,
        "telegram_chat_bind",
        "telegram_chat",
        clean_key,
        "allow:bound",
        {"dept_code": clean_dept, "pseudonymize_speakers": bool(pseudonymize_speakers)},
    )
    return get_telegram_chat(store, clean_key) or {}


def _scrub_credential_lines(text: str) -> str:
    """Replace any line mentioning credential/password keywords before persisting chat messages."""
    out_lines: list[str] = []
    for raw_line in (text or "").splitlines():
        low = raw_line.lower()
        if any(kw in low for kw in DEFAULT_SECURITY_KEYWORDS):
            out_lines.append("[보안 정책상 계정/비밀번호 포함 라인 자동 가림]")
        else:
            out_lines.append(raw_line)
    return "\n".join(out_lines)


def _sanitize_chat_text(text: str) -> str:
    clean = nfc_name(text or "").strip()
    if not clean:
        return ""
    scrubbed = _scrub_credential_lines(clean)
    return _redact_phi(scrubbed)


def _extract_safe_links(text: str, entities: list[dict[str, Any]] | None = None) -> list[str]:
    found: list[str] = []
    for match in _URL_RE.findall(text or ""):
        clean = match.rstrip(".,;:)")
        if (clean.startswith("https://") or clean.startswith("http://")) and clean not in found:
            found.append(clean)
    for ent in entities or []:
        if not isinstance(ent, dict):
            continue
        url = str(ent.get("url") or "").strip()
        if url and (url.startswith("https://") or url.startswith("http://")) and url not in found:
            found.append(url)
    return found[:20]


def _unix_to_kst(unix_ts: int | float) -> tuple[str, str]:
    dt = datetime.fromtimestamp(float(unix_ts), tz=timezone.utc).astimezone(_KST)
    return dt.strftime("%Y-%m-%d"), dt.isoformat(timespec="seconds")


def _extract_media_label(msg: dict[str, Any]) -> str:
    if msg.get("photo"):
        return "사진 첨부"
    doc = msg.get("document")
    if isinstance(doc, dict):
        fname = nfc_name(str(doc.get("file_name") or "")).strip()
        return f"파일: {fname}" if fname else "파일 첨부"
    if msg.get("video"):
        return "동영상 첨부"
    if msg.get("voice"):
        return "음성 메시지"
    if msg.get("audio"):
        return "오디오 첨부"
    if msg.get("sticker"):
        emoji = str((msg.get("sticker") or {}).get("emoji") or "").strip()
        return f"스티커 {emoji}".strip()
    poll = msg.get("poll")
    if isinstance(poll, dict):
        q = _redact_phi(str(poll.get("question") or "").strip())
        return f"투표: {q}" if q else "투표"
    return ""


def _normalize_bot_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    chat = msg.get("chat")
    if not isinstance(chat, dict):
        return None
    chat_id_raw = chat.get("id")
    msg_id = msg.get("message_id")
    if chat_id_raw is None or not isinstance(msg_id, int):
        return None

    chat_type = str(chat.get("type") or "supergroup")
    thread_id = str(msg.get("message_thread_id") or "").strip()
    base_title = str(
        chat.get("title")
        or chat.get("username")
        or " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x)
        or f"Telegram {chat_id_raw}"
    )
    topic_created = msg.get("forum_topic_created")
    reply_msg = msg.get("reply_to_message")
    if not isinstance(topic_created, dict) and isinstance(reply_msg, dict):
        topic_created = reply_msg.get("forum_topic_created")
    if isinstance(topic_created, dict) and topic_created.get("name"):
        base_title = f"{base_title} — {topic_created['name']}"

    chat_key = make_chat_key(chat_id_raw, thread_id)
    from_user = msg.get("from") if isinstance(msg.get("from"), dict) else {}
    sender_chat = msg.get("sender_chat") if isinstance(msg.get("sender_chat"), dict) else {}
    sender_name = (
        " ".join(x for x in (from_user.get("first_name"), from_user.get("last_name")) if x).strip()
        or str(from_user.get("username") or "").strip()
        or str(sender_chat.get("title") or msg.get("author_signature") or "팀원").strip()
    )
    sender_username = str(from_user.get("username") or sender_chat.get("username") or "").strip()

    raw_body = str(msg.get("text") or msg.get("caption") or "").strip()
    entities = msg.get("entities") or msg.get("caption_entities") or []
    media_label = _extract_media_label(msg)
    if not raw_body and not media_label:
        return None

    links = _extract_safe_links(raw_body, entities if isinstance(entities, list) else None)
    clean_text = _sanitize_chat_text(raw_body)
    if not clean_text and media_label:
        clean_text = f"[{media_label}]"

    if msg.get("forward_origin") or msg.get("forward_date"):
        clean_text = f"[전달됨] {clean_text}"

    unix_ts = int(msg.get("edit_date") or msg.get("date") or datetime.now(_KST).timestamp())
    msg_date, msg_ts = _unix_to_kst(unix_ts)
    reply_to = None
    if isinstance(reply_msg, dict) and isinstance(reply_msg.get("message_id"), int):
        reply_to = int(reply_msg["message_id"])

    return {
        "chat_key": chat_key,
        "chat_id": str(chat_id_raw),
        "thread_id": thread_id,
        "chat_title": nfc_name(base_title).strip(),
        "chat_type": chat_type,
        "message_id": msg_id,
        "msg_date": msg_date,
        "msg_ts": msg_ts,
        "sender_name": _redact_phi(nfc_name(sender_name).strip() or "팀원"),
        "sender_username": _redact_phi(sender_username),
        "reply_to_message_id": reply_to,
        "text_clean": clean_text,
        "media_label": _redact_phi(media_label),
        "links": links,
        "is_decision": 1 if any(kw in clean_text for kw in _DECISION_KEYWORDS) else 0,
    }


def _render_daily_markdown(
    *,
    chat: dict[str, Any],
    msg_date: str,
    day_messages: list[dict[str, Any]],
    salt: bytes,
) -> tuple[str, str]:
    """Render one Telegram room's messages for a single KST date into structured Markdown."""
    chat_title = str(chat.get("chat_title") or chat["chat_key"])
    pseudo = bool(chat.get("pseudonymize_speakers"))

    def _speaker_label(row: dict[str, Any]) -> str:
        raw_name = str(row.get("sender_name") or "팀원")
        if pseudo:
            return pseudonymize_id(raw_name, salt)
        uname = str(row.get("sender_username") or "").strip()
        return f"{raw_name} (@{uname})" if uname and f"@{uname}" not in raw_name else raw_name

    speakers: set[str] = set()
    decisions: list[str] = []
    links: list[str] = []
    timeline_lines: list[str] = []

    for row in day_messages:
        spk = _speaker_label(row)
        speakers.add(spk)
        hhmm = str(row.get("msg_ts") or "")[11:16] or "--:--"
        reply_id = row.get("reply_to_message_id")
        reply_note = f" *(↩ #{reply_id})*" if reply_id else ""
        body_oneline = " ".join(part.strip() for part in str(row.get("text_clean") or "").splitlines() if part.strip())
        media = str(row.get("media_label") or "").strip()
        media_suffix = f" `[{media}]`" if media and f"[{media}]" not in body_oneline else ""
        timeline_lines.append(f"- **{hhmm} · {spk}**{reply_note}: {body_oneline}{media_suffix}")

        if int(row.get("is_decision") or 0) == 1:
            decisions.append(f"> - **{hhmm} · {spk}**: {body_oneline}")

        try:
            row_links = json.loads(row.get("links_json") or "[]")
        except json.JSONDecodeError:
            row_links = []
        if isinstance(row_links, list):
            for url in row_links:
                u = str(url).strip()
                if u and u not in links:
                    links.append(u)

    sections: list[str] = [
        f"- **채팅방**: {chat_title} (`{chat['chat_key']}`)",
        f"- **대화 날짜 (KST)**: {msg_date}",
        f"- **집계**: 메시지 {len(day_messages)}건 · 참여자 {len(speakers)}명"
        + (" · 화자 가명화 적용" if pseudo else ""),
    ]

    if decisions:
        sections.append("")
        sections.append("> [!NOTE]")
        sections.append("> **주요 결정·승인·공지 자동 추출**")
        sections.extend(decisions)

    if links:
        sections.append("")
        sections.append("## 공유된 링크")
        sections.extend(f"- [{url}]({url})" for url in links)

    sections.append("")
    sections.append("## 대화 타임라인")
    sections.extend(timeline_lines)

    title = f"텔레그램 [{chat_title}] — {msg_date}"
    return title, "\n".join(sections)


def ingest_telegram_messages(
    store: DatabaseStore,
    paths: AppPaths,
    *,
    messages: list[dict[str, Any]],
    actor_user_id: str,
    source_mode: str,
    salt: bytes,
    target_dept_override: str | None = None,
) -> dict[str, Any]:
    """Upsert deduplicated Telegram messages and flush daily Markdown docs into bound depts."""
    ensure_default_departments(store)
    now_iso = utc_iso()
    touched_days: dict[str, set[str]] = defaultdict(set)
    saved_count = 0

    upsert_msg_sql = (
        "INSERT INTO telegram_messages ("
        "chat_key, message_id, msg_date, msg_ts, sender_name, sender_username, "
        "reply_to_message_id, text_clean, media_label, links_json, is_decision, created_at"
        ") VALUES ("
        ":ckey, :mid, :mdate, :mts, :sname, :suname, :reply_id, :text_clean, :media, :links, :is_dec, :now_iso"
        ") ON CONFLICT(chat_key, message_id) DO UPDATE SET "
        "msg_date = excluded.msg_date, "
        "msg_ts = excluded.msg_ts, "
        "sender_name = excluded.sender_name, "
        "sender_username = excluded.sender_username, "
        "reply_to_message_id = excluded.reply_to_message_id, "
        "text_clean = excluded.text_clean, "
        "media_label = excluded.media_label, "
        "links_json = excluded.links_json, "
        "is_decision = excluded.is_decision"
    )
    recount_sql = (
        "UPDATE telegram_chats SET "
        "message_count = (SELECT COUNT(*) FROM telegram_messages WHERE chat_key = :ckey), "
        "last_message_at = (SELECT MAX(msg_ts) FROM telegram_messages WHERE chat_key = :ckey), "
        "updated_at = :now_iso "
        "WHERE chat_key = :ckey"
    )

    with store.connection() as conn:
        for msg in messages:
            ckey = str(msg["chat_key"])
            conn.execute(
                upsert_msg_sql,
                {
                    "ckey": ckey,
                    "mid": int(msg["message_id"]),
                    "mdate": str(msg["msg_date"]),
                    "mts": str(msg["msg_ts"]),
                    "sname": str(msg["sender_name"]),
                    "suname": str(msg.get("sender_username") or ""),
                    "reply_id": msg.get("reply_to_message_id"),
                    "text_clean": str(msg["text_clean"]),
                    "media": str(msg.get("media_label") or ""),
                    "links": json.dumps(msg.get("links") or [], ensure_ascii=False),
                    "is_dec": int(msg.get("is_decision") or 0),
                    "now_iso": now_iso,
                },
            )
            touched_days[ckey].add(str(msg["msg_date"]))
            saved_count += 1

        for ckey in touched_days:
            conn.execute(recount_sql, {"ckey": ckey, "now_iso": now_iso})

    docs_by_dept: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unbound_chats: list[str] = []

    for ckey, date_set in touched_days.items():
        chat = get_telegram_chat(store, ckey)
        if chat is None:
            continue
        dept_code = (chat.get("dept_code") or target_dept_override or "").strip().lower()
        if not dept_code:
            unbound_chats.append(ckey)
            continue
        for mdate in sorted(date_set):
            with store.connection() as conn:
                day_rows = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT chat_key, message_id, msg_date, msg_ts, sender_name, sender_username, "
                        "reply_to_message_id, text_clean, media_label, links_json, is_decision "
                        "FROM telegram_messages "
                        "WHERE chat_key = :ckey AND msg_date = :mdate "
                        "ORDER BY msg_ts ASC, message_id ASC",
                        {"ckey": ckey, "mdate": mdate},
                    ).fetchall()
                ]
            if not day_rows:
                continue
            title, md_body = _render_daily_markdown(
                chat=chat,
                msg_date=mdate,
                day_messages=day_rows,
                salt=salt,
            )
            docs_by_dept[dept_code].append(
                {
                    "source_type": "telegram",
                    "external_id": f"tg_{ckey}_{mdate}",
                    "title": title,
                    "body": md_body,
                    "last_edited_time": day_rows[-1]["msg_ts"],
                }
            )

    runs: list[dict[str, Any]] = []
    for dept_code, docs in docs_by_dept.items():
        if docs:
            run_res = collect_documents_for_department(
                store,
                paths,
                dept_code=dept_code,
                source_mode=source_mode,
                actor_user_id=actor_user_id,
                documents=docs,
                salt=salt,
            )
            runs.append(run_res)

    return {
        "messages_saved": saved_count,
        "runs": runs,
        "unbound_chats": sorted(set(unbound_chats)),
    }


def flush_telegram_chat_to_archive(
    store: DatabaseStore,
    paths: AppPaths,
    *,
    chat_key: str,
    actor_user_id: str,
    salt: bytes,
    source_mode: str = "telegram_bind_flush",
) -> dict[str, Any] | None:
    """Archive all existing days stored in telegram_messages for a newly bound chat."""
    chat = get_telegram_chat(store, chat_key)
    if chat is None or not chat.get("dept_code"):
        return None
    dept_code = str(chat["dept_code"]).strip().lower()
    with store.connection() as conn:
        dates = [
            str(r["msg_date"])
            for r in conn.execute(
                "SELECT DISTINCT msg_date FROM telegram_messages WHERE chat_key = :ckey ORDER BY msg_date ASC",
                {"ckey": chat_key},
            ).fetchall()
        ]
    if not dates:
        return None
    docs: list[dict[str, Any]] = []
    for mdate in dates:
        with store.connection() as conn:
            day_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT chat_key, message_id, msg_date, msg_ts, sender_name, sender_username, "
                    "reply_to_message_id, text_clean, media_label, links_json, is_decision "
                    "FROM telegram_messages "
                    "WHERE chat_key = :ckey AND msg_date = :mdate "
                    "ORDER BY msg_ts ASC, message_id ASC",
                    {"ckey": chat_key, "mdate": mdate},
                ).fetchall()
            ]
        if not day_rows:
            continue
        title, md_body = _render_daily_markdown(
            chat=chat,
            msg_date=mdate,
            day_messages=day_rows,
            salt=salt,
        )
        docs.append(
            {
                "source_type": "telegram",
                "external_id": f"tg_{chat_key}_{mdate}",
                "title": title,
                "body": md_body,
                "last_edited_time": day_rows[-1]["msg_ts"],
            }
        )
    if not docs:
        return None
    return collect_documents_for_department(
        store,
        paths,
        dept_code=dept_code,
        source_mode=source_mode,
        actor_user_id=actor_user_id,
        documents=docs,
        salt=salt,
    )


def _match_chat_filter(chat_id: str, chat_key: str, filter_chat_id: str | None) -> bool:
    if not filter_chat_id:
        return True
    flt = filter_chat_id.strip()
    return chat_key == flt or chat_id == flt


def sync_telegram_updates(
    store: DatabaseStore,
    paths: AppPaths,
    *,
    token: str,
    actor_user_id: str,
    salt: bytes,
    cursor_name: str = "telegram_bot",
    default_dept_code: str | None = None,
    auto_bind_dept: bool = False,
    filter_chat_id: str | None = None,
    source_conn_id: str = "",
    transport: TransportFn | None = None,
) -> dict[str, Any]:
    """Fetch official Telegram Bot API updates, discover team chats, and archive daily docs."""
    ensure_default_departments(store)
    raw_cursor = get_cursor(store, cursor_name)
    offset: int | None = int(raw_cursor) if raw_cursor and raw_cursor.isdigit() else None

    updates, next_offset = fetch_telegram_updates_live(token, offset=offset, transport=transport)
    discovered_keys: set[str] = set()
    normalized_msgs: list[dict[str, Any]] = []

    bind_target = default_dept_code.strip().lower() if (auto_bind_dept and default_dept_code) else None

    for upd in updates:
        member_evt = upd.get("my_chat_member")
        if isinstance(member_evt, dict) and isinstance(member_evt.get("chat"), dict):
            chat_obj = member_evt["chat"]
            cid_raw = chat_obj.get("id")
            if cid_raw is not None:
                ckey = make_chat_key(cid_raw)
                if _match_chat_filter(str(cid_raw), ckey, filter_chat_id):
                    ctitle = str(chat_obj.get("title") or chat_obj.get("username") or f"Telegram {cid_raw}")
                    upsert_telegram_chat(
                        store,
                        chat_id=cid_raw,
                        chat_title=ctitle,
                        chat_type=str(chat_obj.get("type") or "supergroup"),
                        dept_code=bind_target,
                        source_conn_id=source_conn_id,
                    )
                    discovered_keys.add(ckey)

        for key_name in ("message", "edited_message", "channel_post", "edited_channel_post"):
            raw_msg = upd.get(key_name)
            if not isinstance(raw_msg, dict):
                continue
            norm = _normalize_bot_message(raw_msg)
            if norm is None:
                continue
            if not _match_chat_filter(norm["chat_id"], norm["chat_key"], filter_chat_id):
                continue
            upsert_telegram_chat(
                store,
                chat_id=norm["chat_id"],
                chat_title=norm["chat_title"],
                chat_type=norm["chat_type"],
                thread_id=norm["thread_id"],
                dept_code=bind_target,
                source_conn_id=source_conn_id,
            )
            discovered_keys.add(norm["chat_key"])
            normalized_msgs.append(norm)

    ingest_res = ingest_telegram_messages(
        store,
        paths,
        messages=normalized_msgs,
        actor_user_id=actor_user_id,
        source_mode="telegram_bot_api",
        salt=salt,
    )

    if next_offset is not None:
        save_cursor(
            store,
            cursor_name,
            cursor_value=str(next_offset),
            items_synced=ingest_res["messages_saved"],
            status="ok",
        )
    else:
        save_cursor(
            store,
            cursor_name,
            cursor_value=raw_cursor,
            items_synced=0,
            status="ok",
        )

    unbound_all = [
        c["chat_key"]
        for c in list_telegram_chats(store)
        if not c.get("dept_code") and c["chat_key"] in discovered_keys
    ]
    store.log_audit(
        actor_user_id,
        "telegram_bot_sync",
        "connector",
        cursor_name,
        "allow:synced",
        {
            "updates_fetched": len(updates),
            "chats_discovered": len(discovered_keys),
            "messages_saved": ingest_res["messages_saved"],
            "runs_count": len(ingest_res["runs"]),
        },
    )
    return {
        "updates_fetched": len(updates),
        "chats_discovered": len(discovered_keys),
        "messages_saved": ingest_res["messages_saved"],
        "runs": ingest_res["runs"],
        "unbound_chats": unbound_all,
        "next_offset": next_offset,
    }


def _flatten_desktop_text(raw_text: Any) -> tuple[str, list[str]]:
    """Flatten Telegram Desktop JSON 'text' field (plain str or mixed entity list)."""
    if isinstance(raw_text, str):
        return raw_text, _extract_safe_links(raw_text)
    if not isinstance(raw_text, list):
        return "", []
    parts: list[str] = []
    links: list[str] = []
    for seg in raw_text:
        if isinstance(seg, str):
            parts.append(seg)
        elif isinstance(seg, dict):
            txt = str(seg.get("text") or "")
            href = str(seg.get("href") or "").strip()
            parts.append(txt)
            if href and (href.startswith("https://") or href.startswith("http://")) and href not in links:
                links.append(href)
            elif seg.get("type") == "link" and (txt.startswith("https://") or txt.startswith("http://")):
                if txt not in links:
                    links.append(txt)
    joined = "".join(parts)
    for url in _extract_safe_links(joined):
        if url not in links:
            links.append(url)
    return joined, links[:20]


def _normalize_desktop_chat_id(raw_id: Any, chat_type: str) -> str:
    sid = str(raw_id or "").strip()
    if not sid:
        raise ValueError("missing_telegram_export_chat_id")
    if sid.startswith("-"):
        return sid
    low_type = chat_type.lower()
    if "supergroup" in low_type or "channel" in low_type:
        return f"-100{sid}"
    if "group" in low_type:
        return f"-{sid}"
    return sid


def _parse_desktop_timestamp(msg: dict[str, Any]) -> tuple[str, str]:
    raw_unix = msg.get("date_unixtime")
    if raw_unix is not None and str(raw_unix).strip().isdigit():
        return _unix_to_kst(int(str(raw_unix).strip()))
    raw_iso = str(msg.get("date") or "").strip()
    if raw_iso:
        try:
            dt = datetime.fromisoformat(raw_iso.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=_KST)
            else:
                dt = dt.astimezone(_KST)
            return dt.strftime("%Y-%m-%d"), dt.isoformat(timespec="seconds")
        except ValueError:
            pass
    now_dt = datetime.now(_KST)
    return now_dt.strftime("%Y-%m-%d"), now_dt.isoformat(timespec="seconds")


def _parse_single_desktop_chat(chat_obj: dict[str, Any]) -> dict[str, Any] | None:
    raw_id = chat_obj.get("id")
    if raw_id is None:
        return None
    ctype = str(chat_obj.get("type") or "private_supergroup")
    chat_id = _normalize_desktop_chat_id(raw_id, ctype)
    chat_title = nfc_name(str(chat_obj.get("name") or f"Telegram {chat_id}")).strip() or f"Telegram {chat_id}"
    raw_msgs = chat_obj.get("messages")
    if not isinstance(raw_msgs, list):
        return None

    parsed_msgs: list[dict[str, Any]] = []
    for item in raw_msgs:
        if not isinstance(item, dict):
            continue
        if str(item.get("type") or "message") != "message":
            continue
        mid = item.get("id")
        if not isinstance(mid, int):
            continue
        plain_text, links = _flatten_desktop_text(item.get("text"))
        media_hint = str(item.get("media_type") or item.get("file") or item.get("photo") or "").strip()
        media_label = f"첨부: {Path(media_hint).name}" if media_hint else ""
        clean_text = _sanitize_chat_text(plain_text)
        if not clean_text and media_label:
            clean_text = f"[{media_label}]"
        if not clean_text:
            continue
        msg_date, msg_ts = _parse_desktop_timestamp(item)
        sender_raw = str(item.get("from") or "팀원").strip()
        reply_id = item.get("reply_to_message_id")
        parsed_msgs.append(
            {
                "chat_key": make_chat_key(chat_id),
                "chat_id": chat_id,
                "thread_id": "",
                "chat_title": chat_title,
                "chat_type": ctype,
                "message_id": mid,
                "msg_date": msg_date,
                "msg_ts": msg_ts,
                "sender_name": _redact_phi(nfc_name(sender_raw) or "팀원"),
                "sender_username": "",
                "reply_to_message_id": int(reply_id) if isinstance(reply_id, int) else None,
                "text_clean": clean_text,
                "media_label": _redact_phi(media_label),
                "links": links,
                "is_decision": 1 if any(kw in clean_text for kw in _DECISION_KEYWORDS) else 0,
            }
        )
    return {
        "chat_id": chat_id,
        "chat_key": make_chat_key(chat_id),
        "chat_title": chat_title,
        "chat_type": ctype,
        "messages": parsed_msgs,
    }


def extract_telegram_export_upload(filename: str, raw_bytes: bytes) -> list[dict[str, Any]]:
    """Parse Telegram Desktop result.json (or .zip export) with ZIP-slip & size guards."""
    lower_name = nfc_name(filename).strip().lower()
    json_blobs: list[bytes] = []

    if lower_name.endswith(".json"):
        if len(raw_bytes) > _MAX_ZIP_TOTAL_BYTES:
            raise ValueError("telegram_export_too_large")
        json_blobs.append(raw_bytes)
    elif lower_name.endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                infos = zf.infolist()
                if len(infos) > _MAX_ZIP_FILES:
                    raise ValueError("zip_too_many_entries")
                total_uncompressed = 0
                for info in infos:
                    if info.is_dir():
                        continue
                    unix_mode = (info.external_attr >> 16) & 0o170000
                    if unix_mode == 0o120000:
                        raise ValueError("zip_symlink_blocked")
                    raw_member = nfc_name(info.filename).replace("\\", "/")
                    if "\x00" in raw_member or ":" in raw_member or raw_member.startswith("/"):
                        raise ValueError("zip_path_traversal_blocked")
                    pure = PurePosixPath(raw_member)
                    if pure.is_absolute() or ".." in pure.parts:
                        raise ValueError("zip_path_traversal_blocked")
                    remaining = _MAX_ZIP_TOTAL_BYTES - total_uncompressed
                    if remaining <= 0:
                        raise ValueError("zip_uncompressed_limit_exceeded")
                    if pure.suffix.lower() == ".json":
                        chunks: list[bytes] = []
                        read_size = 0
                        with zf.open(info, mode="r") as member_fh:
                            while True:
                                chunk = member_fh.read(min(65536, remaining - read_size + 1))
                                if not chunk:
                                    break
                                read_size += len(chunk)
                                if read_size > remaining:
                                    raise ValueError("zip_uncompressed_limit_exceeded")
                                chunks.append(chunk)
                        total_uncompressed += read_size
                        json_blobs.append(b"".join(chunks))
        except zipfile.BadZipFile as exc:
            raise ValueError("invalid_zip_archive") from exc
    else:
        raise ValueError("unsupported_telegram_export_format")

    chats_out: list[dict[str, Any]] = []
    for blob in json_blobs:
        try:
            parsed = json.loads(blob.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise ValueError("invalid_telegram_json") from exc
        if not isinstance(parsed, dict):
            continue
        if isinstance(parsed.get("chats"), dict) and isinstance(parsed["chats"].get("list"), list):
            for ch in parsed["chats"]["list"]:
                if isinstance(ch, dict):
                    res = _parse_single_desktop_chat(ch)
                    if res and res["messages"]:
                        chats_out.append(res)
        elif isinstance(parsed.get("messages"), list):
            res = _parse_single_desktop_chat(parsed)
            if res and res["messages"]:
                chats_out.append(res)
    return chats_out


def import_telegram_export_for_department(
    store: DatabaseStore,
    paths: AppPaths,
    *,
    filename: str,
    raw_bytes: bytes,
    dept_code: str,
    actor_user_id: str,
    salt: bytes,
    pseudonymize_speakers: bool = False,
) -> dict[str, Any]:
    """Import Telegram Desktop result.json/.zip export into one department with dedup & cross-dept block."""
    ensure_default_departments(store)
    clean_dept = dept_code.strip().lower()
    if get_department(store, clean_dept) is None:
        raise ValueError(f"unknown_department:{clean_dept}")

    parsed_chats = extract_telegram_export_upload(filename, raw_bytes)
    if not parsed_chats:
        raise ValueError("empty_telegram_export")

    all_messages: list[dict[str, Any]] = []
    for ch in parsed_chats:
        existing = get_telegram_chat(store, ch["chat_key"])
        if existing and existing.get("dept_code") and str(existing["dept_code"]).lower() != clean_dept:
            raise ValueError(f"cross_dept_telegram_chat:{ch['chat_key']}:{existing['dept_code']}")
        upsert_telegram_chat(
            store,
            chat_id=ch["chat_id"],
            chat_title=ch["chat_title"],
            chat_type=ch["chat_type"],
            dept_code=clean_dept,
            pseudonymize_speakers=pseudonymize_speakers if existing is None else None,
        )
        all_messages.extend(ch["messages"])

    ingest_res = ingest_telegram_messages(
        store,
        paths,
        messages=all_messages,
        actor_user_id=actor_user_id,
        source_mode="telegram_desktop_export",
        salt=salt,
        target_dept_override=clean_dept,
    )
    store.log_audit(
        actor_user_id,
        "telegram_export_import",
        "collector_department",
        clean_dept,
        "allow:imported",
        {
            "filename": nfc_name(filename),
            "chats_count": len(parsed_chats),
            "messages_saved": ingest_res["messages_saved"],
        },
    )
    return {
        "chats_imported": len(parsed_chats),
        "messages_saved": ingest_res["messages_saved"],
        "runs": ingest_res["runs"],
    }
