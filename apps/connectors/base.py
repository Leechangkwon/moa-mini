"""Shared connector boundaries: official host allowlist, outbound PHI gate, cursors, and inbox events."""

from __future__ import annotations

import uuid
from typing import Any
from urllib.parse import urlparse

from apps.core.phi_gate import scan_text_for_phi
from apps.db.store import DatabaseStore, utc_iso

OFFICIAL_ALLOWED_HOSTS: frozenset[str] = frozenset(
    {
        "api.notion.com",
        "api.telegram.org",
        "api.figma.com",
        "wh.jandi.com",
        "kapi.kakao.com",
    }
)


def validate_official_url(url: str) -> str:
    """Enforce HTTPS and official vendor host allowlist (R5 boundary, anti-SSRF)."""
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() != "https":
        raise ValueError(f"unofficial_or_insecure_scheme:{parsed.scheme or 'none'}")
    host = (parsed.hostname or "").lower()
    if host not in OFFICIAL_ALLOWED_HOSTS:
        raise ValueError(f"unofficial_connector_host:{host or 'empty'}")
    return url.strip()


def assert_no_phi_outbound(text: str, *, channel: str) -> str:
    """Fail-closed 2nd PHI scan before any outbound messenger/SMTP/MCP emission."""
    hits = scan_text_for_phi(text)
    if hits:
        raise ValueError(f"phi_leak_blocked_outbound:{channel}:{hits[0]['kind']}")
    return text


def get_cursor(store: DatabaseStore, connector_name: str) -> str | None:
    """Read last incremental sync cursor for a connector."""
    sql = "SELECT cursor_value FROM connector_cursors WHERE connector_name = :name"
    with store.connection() as conn:
        row = conn.execute(sql, {"name": connector_name}).fetchone()
    if row is None:
        return None
    val = row["cursor_value"]
    return str(val) if val is not None else None


def save_cursor(
    store: DatabaseStore,
    connector_name: str,
    *,
    cursor_value: str | None,
    items_synced: int,
    status: str = "ok",
    last_error: str | None = None,
) -> None:
    """Upsert connector sync cursor and observability status."""
    sql = (
        "INSERT INTO connector_cursors "
        "(connector_name, cursor_value, last_synced_at, items_synced, status, last_error) "
        "VALUES (:name, :cursor_val, :synced_at, :items_synced, :status, :last_error) "
        "ON CONFLICT(connector_name) DO UPDATE SET "
        "cursor_value = excluded.cursor_value, "
        "last_synced_at = excluded.last_synced_at, "
        "items_synced = excluded.items_synced, "
        "status = excluded.status, "
        "last_error = excluded.last_error"
    )
    with store.connection() as conn:
        conn.execute(
            sql,
            {
                "name": connector_name,
                "cursor_val": cursor_value,
                "synced_at": utc_iso(),
                "items_synced": int(items_synced),
                "status": status,
                "last_error": last_error,
            },
        )


def list_connector_statuses(store: DatabaseStore) -> list[dict[str, Any]]:
    """List all registered connector cursor states ordered by name."""
    sql = (
        "SELECT connector_name, cursor_value, last_synced_at, items_synced, status, last_error "
        "FROM connector_cursors ORDER BY connector_name ASC"
    )
    with store.connection() as conn:
        rows = conn.execute(sql).fetchall()
    return [dict(r) for r in rows]


def record_messenger_event(
    store: DatabaseStore,
    *,
    channel: str,
    direction: str,
    topic_id: str | None,
    external_user_id: str | None,
    user_id: str | None,
    command: str | None,
    request_text: str,
    response_text: str,
    decision_code: str,
) -> dict[str, Any]:
    """Run fail-closed outbound PHI check and persist unified messenger inbox event."""
    assert_no_phi_outbound(response_text, channel=channel)
    evt_id = f"msg_{uuid.uuid4().hex[:12]}"
    created_at = utc_iso()
    sql = (
        "INSERT INTO messenger_events "
        "(id, channel, direction, topic_id, external_user_id, user_id, command, "
        "request_text, response_text, decision_code, created_at) "
        "VALUES (:id, :channel, :direction, :topic_id, :ext_uid, :uid, :cmd, "
        ":req_text, :resp_text, :code, :created_at)"
    )
    with store.connection() as conn:
        conn.execute(
            sql,
            {
                "id": evt_id,
                "channel": channel,
                "direction": direction,
                "topic_id": topic_id,
                "ext_uid": external_user_id,
                "uid": user_id,
                "cmd": command,
                "req_text": request_text[:500],
                "resp_text": response_text[:2000],
                "code": decision_code,
                "created_at": created_at,
            },
        )
    return {
        "id": evt_id,
        "channel": channel,
        "direction": direction,
        "topic_id": topic_id,
        "external_user_id": external_user_id,
        "user_id": user_id,
        "command": command,
        "request_text": request_text[:500],
        "response_text": response_text[:2000],
        "decision_code": decision_code,
        "created_at": created_at,
    }


def list_messenger_events(store: DatabaseStore, limit: int = 30) -> list[dict[str, Any]]:
    """List recent unified messenger events newest first."""
    sql = (
        "SELECT id, channel, direction, topic_id, external_user_id, user_id, command, "
        "request_text, response_text, decision_code, created_at "
        "FROM messenger_events ORDER BY created_at DESC, id DESC LIMIT :limit"
    )
    with store.connection() as conn:
        rows = conn.execute(sql, {"limit": max(1, min(int(limit), 100))}).fetchall()
    return [dict(r) for r in rows]
