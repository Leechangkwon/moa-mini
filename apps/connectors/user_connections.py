"""Per-user connector profile & gitignored secret storage for individualized collection."""

from __future__ import annotations

import json
import os
import re
import secrets
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

from apps.connectors.collector import ensure_default_departments, normalize_notion_id
from apps.core.paths import AppPaths, nfc_name, safe_join
from apps.db.store import DatabaseStore, hash_session_token, parse_iso, utc_iso, utc_now

SUPPORTED_PROVIDERS: tuple[str, ...] = ("notion", "telegram", "figma", "daou", "jandi", "kakao")
_SAFE_UID_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,40}$")


def mask_secret(raw: str | None) -> str:
    """Return non-recoverable masked token preview for UI tables."""
    clean = (raw or "").strip()
    if not clean:
        return ""
    if len(clean) >= 10:
        return f"{clean[:4]}****{clean[-4:]}"
    return "****"


def _secret_file_for_user(paths: AppPaths, user_id: str) -> Path:
    clean_uid = user_id.strip()
    if not _SAFE_UID_RE.match(clean_uid):
        raise ValueError("invalid_user_id_for_secret_path")
    secrets_root = paths.config_dir / "user_secrets"
    secrets_root.mkdir(parents=True, exist_ok=True)
    return safe_join(secrets_root, f"{clean_uid}.json")


def _atomic_write_json(target: Path, payload: dict[str, str]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    try:
        os.chmod(tmp_path, 0o600)
    except OSError:
        pass
    os.replace(tmp_path, target)


def _read_user_secret_map(paths: AppPaths, user_id: str) -> dict[str, str]:
    target = _secret_file_for_user(paths, user_id)
    if not target.is_file():
        return {}
    try:
        parsed = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"corrupt_user_secrets_store:{user_id}") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError(f"corrupt_user_secrets_store:{user_id}")
    return {str(k): str(v) for k, v in parsed.items() if str(v).strip()}


def _write_user_secret_map(paths: AppPaths, user_id: str, mapping: dict[str, str]) -> None:
    target = _secret_file_for_user(paths, user_id)
    if not mapping:
        if target.exists():
            target.unlink()
        return
    _atomic_write_json(target, mapping)


def save_connection_secret(paths: AppPaths, user_id: str, conn_id: str, secret_value: str) -> None:
    """Persist per-user connector token in gitignored user_secrets/<user_id>.json."""
    clean_secret = secret_value.strip()
    mapping = _read_user_secret_map(paths, user_id)
    if clean_secret:
        mapping[conn_id] = clean_secret
    else:
        mapping.pop(conn_id, None)
    _write_user_secret_map(paths, user_id, mapping)


def load_connection_secret(paths: AppPaths, user_id: str, conn_id: str) -> str | None:
    """Load per-user connector token for execution inside server routes."""
    mapping = _read_user_secret_map(paths, user_id)
    val = mapping.get(conn_id)
    return val.strip() if val else None


def delete_connection_secret(paths: AppPaths, user_id: str, conn_id: str) -> None:
    """Remove a deleted connection's secret from disk."""
    mapping = _read_user_secret_map(paths, user_id)
    if conn_id in mapping:
        mapping.pop(conn_id, None)
        _write_user_secret_map(paths, user_id, mapping)


def create_user_connection(
    store: DatabaseStore,
    paths: AppPaths,
    *,
    user_id: str,
    provider: str,
    connection_label: str,
    dept_code: str = "",
    account_hint: str = "",
    root_resource_id: str = "",
    root_resource_label: str = "",
    secret_value: str = "",
    max_pages: int = 30,
) -> dict[str, Any]:
    """Create a per-user collection connection with masked config in SQLite and token in config_dir."""
    ensure_default_departments(store)
    clean_provider = provider.strip().lower()
    if clean_provider not in SUPPORTED_PROVIDERS:
        raise ValueError(f"unsupported_provider:{clean_provider}")
    clean_label = nfc_name(connection_label).strip()
    if not clean_label:
        raise ValueError("empty_connection_label")

    clean_root = root_resource_id.strip()
    if clean_provider == "notion" and clean_root:
        norm_nt = normalize_notion_id(clean_root)
        if not norm_nt:
            raise ValueError("invalid_notion_root_id")
        clean_root = norm_nt
    elif clean_provider == "telegram" and clean_root:
        if not re.match(r"^-?\d{4,20}(?::\d{1,12})?$", clean_root):
            raise ValueError("invalid_telegram_chat_id")

    conn_id = f"uconn_{uuid.uuid4().hex[:12]}"
    clean_secret = secret_value.strip()
    config = {
        "max_pages": max(1, min(int(max_pages), 100)),
        "masked_secret": mask_secret(clean_secret),
    }
    now_iso = utc_iso()
    sql = (
        "INSERT INTO user_connections ("
        "id, user_id, provider, connection_label, dept_code, account_hint, "
        "root_resource_id, root_resource_label, config_json, has_secret, "
        "status, last_tested_at, last_synced_at, last_error, created_at, updated_at"
        ") VALUES ("
        ":id, :uid, :provider, :label, :dept, :hint, "
        ":root_id, :root_label, :cfg, :has_secret, "
        "'active', NULL, NULL, NULL, :now_iso, :now_iso"
        ")"
    )
    with store.connection() as conn:
        conn.execute(
            sql,
            {
                "id": conn_id,
                "uid": user_id,
                "provider": clean_provider,
                "label": clean_label[:80],
                "dept": dept_code.strip().lower()[:32],
                "hint": nfc_name(account_hint).strip()[:120],
                "root_id": clean_root[:120],
                "root_label": nfc_name(root_resource_label).strip()[:100],
                "cfg": json.dumps(config, ensure_ascii=False),
                "has_secret": 1 if clean_secret else 0,
                "now_iso": now_iso,
            },
        )

    if clean_secret:
        save_connection_secret(paths, user_id, conn_id, clean_secret)

    store.log_audit(
        user_id,
        "user_connection_create",
        "user_connection",
        conn_id,
        "allow:created",
        {"provider": clean_provider, "dept_code": dept_code.strip().lower(), "has_secret": bool(clean_secret)},
    )
    return get_user_connection(store, user_id, conn_id) or {}


def _row_to_conn(row: Any) -> dict[str, Any]:
    item = dict(row)
    try:
        item["config"] = json.loads(item.pop("config_json", "{}") or "{}")
    except json.JSONDecodeError:
        item["config"] = {}
    item["has_secret"] = bool(item.get("has_secret"))
    return item


def list_user_connections(
    store: DatabaseStore,
    user_id: str,
    *,
    provider: str | None = None,
) -> list[dict[str, Any]]:
    """List personal collection connections owned exclusively by user_id."""
    ensure_default_departments(store)
    params: dict[str, Any] = {"uid": user_id}
    where_sql = "WHERE uc.user_id = :uid AND uc.status = 'active'"
    if provider:
        where_sql += " AND uc.provider = :provider"
        params["provider"] = provider.strip().lower()

    sql = "".join(
        [
            "SELECT uc.id, uc.user_id, uc.provider, uc.connection_label, uc.dept_code, ",
            "COALESCE(d.dept_name, uc.dept_code) AS dept_name, uc.account_hint, ",
            "uc.root_resource_id, uc.root_resource_label, uc.config_json, uc.has_secret, ",
            "uc.status, uc.last_tested_at, uc.last_synced_at, uc.last_error, ",
            "uc.created_at, uc.updated_at ",
            "FROM user_connections uc ",
            "LEFT JOIN collector_departments d ON d.dept_code = uc.dept_code ",
            where_sql,
            " ORDER BY uc.updated_at DESC, uc.created_at DESC",
        ]
    )
    with store.connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_conn(r) for r in rows]


def get_user_connection(store: DatabaseStore, user_id: str, conn_id: str) -> dict[str, Any] | None:
    """Load one personal connection strictly scoped to user_id (anti-IDOR)."""
    ensure_default_departments(store)
    sql = (
        "SELECT uc.id, uc.user_id, uc.provider, uc.connection_label, uc.dept_code, "
        "COALESCE(d.dept_name, uc.dept_code) AS dept_name, uc.account_hint, "
        "uc.root_resource_id, uc.root_resource_label, uc.config_json, uc.has_secret, "
        "uc.status, uc.last_tested_at, uc.last_synced_at, uc.last_error, "
        "uc.created_at, uc.updated_at "
        "FROM user_connections uc "
        "LEFT JOIN collector_departments d ON d.dept_code = uc.dept_code "
        "WHERE uc.user_id = :uid AND uc.id = :cid LIMIT 1"
    )
    with store.connection() as conn:
        row = conn.execute(sql, {"uid": user_id, "cid": conn_id.strip()}).fetchone()
    return _row_to_conn(row) if row is not None else None


def delete_user_connection(
    store: DatabaseStore,
    paths: AppPaths,
    *,
    user_id: str,
    conn_id: str,
) -> bool:
    """Delete a user connection owned by user_id and scrub its secret entry."""
    clean_cid = conn_id.strip()
    sql = "DELETE FROM user_connections WHERE user_id = :uid AND id = :cid"
    with store.connection() as conn:
        cur = conn.execute(sql, {"uid": user_id, "cid": clean_cid})
        deleted = cur.rowcount > 0
    if deleted:
        delete_connection_secret(paths, user_id, clean_cid)
        store.log_audit(user_id, "user_connection_delete", "user_connection", clean_cid, "allow:deleted", {})
    return deleted


def mark_connection_test_result(
    store: DatabaseStore,
    user_id: str,
    conn_id: str,
    *,
    ok: bool,
    account_hint: str | None = None,
    error: str | None = None,
) -> None:
    """Record connection health test timestamp and optional error/account hint."""
    now_iso = utc_iso()
    if account_hint:
        sql = (
            "UPDATE user_connections SET "
            "last_tested_at = :now_iso, last_error = :err, account_hint = :hint, updated_at = :now_iso "
            "WHERE user_id = :uid AND id = :cid"
        )
        params = {
            "now_iso": now_iso,
            "err": None if ok else (error or "test_failed")[:240],
            "hint": account_hint[:120],
            "uid": user_id,
            "cid": conn_id,
        }
    else:
        sql = (
            "UPDATE user_connections SET "
            "last_tested_at = :now_iso, last_error = :err, updated_at = :now_iso "
            "WHERE user_id = :uid AND id = :cid"
        )
        params = {
            "now_iso": now_iso,
            "err": None if ok else (error or "test_failed")[:240],
            "uid": user_id,
            "cid": conn_id,
        }
    with store.connection() as conn:
        conn.execute(sql, params)


def mark_connection_synced(
    store: DatabaseStore,
    user_id: str,
    conn_id: str,
    *,
    ok: bool,
    error: str | None = None,
) -> None:
    """Record last collection timestamp or failure message on a user connection."""
    now_iso = utc_iso()
    sql = (
        "UPDATE user_connections SET "
        "last_synced_at = CASE WHEN :ok = 1 THEN :now_iso ELSE last_synced_at END, "
        "last_error = :err, updated_at = :now_iso "
        "WHERE user_id = :uid AND id = :cid"
    )
    with store.connection() as conn:
        conn.execute(
            sql,
            {
                "ok": 1 if ok else 0,
                "now_iso": now_iso,
                "err": None if ok else (error or "sync_failed")[:240],
                "uid": user_id,
                "cid": conn_id,
            },
        )


def create_notion_oauth_state(
    store: DatabaseStore,
    *,
    user_id: str,
    dept_code: str,
    connection_label: str,
    root_resource_id: str = "",
    root_resource_label: str = "",
    max_pages: int = 30,
    return_host: str = "",
) -> str:
    """Create 10-minute single-use Notion OAuth CSRF state bound to the authenticated user."""
    raw_state = "ntoauth_" + secrets.token_urlsafe(24)
    state_hash = hash_session_token(raw_state)
    now_dt = utc_now()
    exp_iso = utc_iso(now_dt + timedelta(minutes=10))
    sql = (
        "INSERT INTO notion_oauth_states ("
        "state_hash, user_id, dept_code, connection_label, root_resource_id, "
        "root_resource_label, max_pages, return_host, expires_at, used_at, created_at"
        ") VALUES ("
        ":shash, :uid, :dept, :label, :root_id, :root_label, :max_pages, :rhost, :exp, NULL, :created_at"
        ")"
    )
    with store.connection() as conn:
        conn.execute(
            sql,
            {
                "shash": state_hash,
                "uid": user_id,
                "dept": dept_code.strip().lower()[:32],
                "label": nfc_name(connection_label).strip()[:80],
                "root_id": root_resource_id.strip()[:120],
                "root_label": nfc_name(root_resource_label).strip()[:100],
                "max_pages": max(1, min(int(max_pages), 100)),
                "rhost": return_host.strip().lower()[:120],
                "exp": exp_iso,
                "created_at": utc_iso(now_dt),
            },
        )
    return raw_state


def peek_notion_oauth_state_host(store: DatabaseStore, raw_state: str) -> str | None:
    """Return originating loopback host for an unused, unexpired OAuth state."""
    clean = raw_state.strip()
    if not clean:
        return None
    sql = (
        "SELECT return_host, expires_at, used_at FROM notion_oauth_states "
        "WHERE state_hash = :shash LIMIT 1"
    )
    with store.connection() as conn:
        row = conn.execute(sql, {"shash": hash_session_token(clean)}).fetchone()
    if row is None or row["used_at"] is not None:
        return None
    exp_dt = parse_iso(row["expires_at"])
    if exp_dt is None or utc_now() >= exp_dt:
        return None
    rhost = str(row["return_host"] or "").strip().lower()
    return rhost or None


def consume_notion_oauth_state(
    store: DatabaseStore,
    *,
    raw_state: str,
    user_id: str,
) -> dict[str, Any] | None:
    """Validate and atomically mark a user-bound Notion OAuth state as used."""
    clean = raw_state.strip()
    if not clean:
        return None
    shash = hash_session_token(clean)
    now_iso = utc_iso()
    sel_sql = (
        "SELECT state_hash, user_id, dept_code, connection_label, root_resource_id, "
        "root_resource_label, max_pages, return_host, expires_at, used_at "
        "FROM notion_oauth_states WHERE state_hash = :shash LIMIT 1"
    )
    upd_sql = "UPDATE notion_oauth_states SET used_at = :now_iso WHERE state_hash = :shash AND used_at IS NULL"
    with store.connection() as conn:
        row = conn.execute(sel_sql, {"shash": shash}).fetchone()
        if row is None or row["used_at"] is not None:
            return None
        if str(row["user_id"]) != user_id:
            return None
        exp_dt = parse_iso(row["expires_at"])
        if exp_dt is None or utc_now() >= exp_dt:
            return None
        cur = conn.execute(upd_sql, {"now_iso": now_iso, "shash": shash})
        if cur.rowcount == 0:
            return None
    return dict(row)


def peek_notion_oauth_state_for_user(
    store: DatabaseStore,
    *,
    raw_state: str,
    user_id: str,
) -> dict[str, Any] | None:
    """Validate an unused, unexpired OAuth state for user_id without consuming it."""
    clean = raw_state.strip()
    if not clean:
        return None
    shash = hash_session_token(clean)
    sql = (
        "SELECT state_hash, user_id, dept_code, connection_label, root_resource_id, "
        "root_resource_label, max_pages, return_host, expires_at, used_at "
        "FROM notion_oauth_states WHERE state_hash = :shash LIMIT 1"
    )
    with store.connection() as conn:
        row = conn.execute(sql, {"shash": shash}).fetchone()
    if row is None or row["used_at"] is not None:
        return None
    if str(row["user_id"]) != user_id:
        return None
    exp_dt = parse_iso(row["expires_at"])
    if exp_dt is None or utc_now() >= exp_dt:
        return None
    return dict(row)
