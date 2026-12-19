"""1-time OTP identity binding for JANDI and official Kakao Biz Channel."""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from apps.core.authz import UserPrincipal
from apps.db.store import DatabaseStore, parse_iso, utc_iso, utc_now

OTP_TTL_MINUTES = 10
SUPPORTED_OTP_CHANNELS: frozenset[str] = frozenset({"jandi", "kakao"})


def _hash_otp(otp_code: str) -> str:
    return hashlib.sha256(otp_code.strip().encode("utf-8")).hexdigest()


def issue_messenger_otp(
    store: DatabaseStore,
    user: UserPrincipal,
    channel: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Generate a single-use 6-digit OTP (10m TTL) for messenger identity binding."""
    clean_channel = channel.strip().lower()
    if clean_channel not in SUPPORTED_OTP_CHANNELS:
        raise ValueError(f"unsupported_otp_channel:{channel}")

    current = now or utc_now()
    if not user.is_active:
        raise ValueError("deny:account_inactive")
    if user.expires_at is not None:
        exp = user.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if current >= exp:
            raise ValueError("deny:account_expired")

    otp_code = f"{secrets.randbelow(1_000_000):06d}"
    code_hash = _hash_otp(otp_code)
    expires_at = current + timedelta(minutes=OTP_TTL_MINUTES)

    sql = (
        "INSERT INTO messenger_otp_challenges "
        "(code_hash, user_id, channel, expires_at, used_at, created_at) "
        "VALUES (:code_hash, :user_id, :channel, :expires_at, NULL, :created_at)"
    )
    with store.connection() as conn:
        conn.execute(
            sql,
            {
                "code_hash": code_hash,
                "user_id": user.user_id,
                "channel": clean_channel,
                "expires_at": utc_iso(expires_at),
                "created_at": utc_iso(current),
            },
        )
    store.log_audit(
        user.user_id,
        "messenger_otp_issue",
        "messenger_channel",
        clean_channel,
        "allow:otp_issued",
        {"ttl_minutes": OTP_TTL_MINUTES},
    )
    return {
        "otp_code": otp_code,
        "channel": clean_channel,
        "user_id": user.user_id,
        "expires_at": utc_iso(expires_at),
    }


def consume_messenger_otp(
    store: DatabaseStore,
    *,
    channel: str,
    external_user_id: str,
    otp_code: str,
    display_label: str = "",
    now: datetime | None = None,
) -> tuple[bool, str, str | None]:
    """Verify and consume a single-use OTP, binding external_user_id -> internal user_id."""
    clean_channel = channel.strip().lower()
    clean_ext_id = external_user_id.strip()
    clean_otp = otp_code.strip()
    if clean_channel not in SUPPORTED_OTP_CHANNELS or not clean_ext_id or not clean_otp:
        return (False, "deny:invalid_otp_request", None)

    current = now or utc_now()
    code_hash = _hash_otp(clean_otp)

    select_sql = (
        "SELECT code_hash, user_id, channel, expires_at, used_at "
        "FROM messenger_otp_challenges WHERE code_hash = :code_hash"
    )
    with store.connection() as conn:
        row = conn.execute(select_sql, {"code_hash": code_hash}).fetchone()
        if row is None or str(row["channel"]) != clean_channel:
            return (False, "deny:invalid_or_expired_otp", None)
        if row["used_at"] is not None:
            return (False, "deny:otp_already_used", None)
        exp_dt = parse_iso(row["expires_at"])
        if exp_dt is None or current >= exp_dt:
            return (False, "deny:invalid_or_expired_otp", None)

        user_id = str(row["user_id"])
        conn.execute(
            "UPDATE messenger_otp_challenges SET used_at = :used_at WHERE code_hash = :code_hash",
            {"used_at": utc_iso(current), "code_hash": code_hash},
        )
        upsert_sql = (
            "INSERT INTO messenger_identities "
            "(channel, external_user_id, user_id, display_label, bound_at) "
            "VALUES (:channel, :ext_uid, :uid, :label, :bound_at) "
            "ON CONFLICT(channel, external_user_id) DO UPDATE SET "
            "user_id = excluded.user_id, "
            "display_label = excluded.display_label, "
            "bound_at = excluded.bound_at"
        )
        conn.execute(
            upsert_sql,
            {
                "channel": clean_channel,
                "ext_uid": clean_ext_id,
                "uid": user_id,
                "label": display_label.strip()[:120],
                "bound_at": utc_iso(current),
            },
        )

    store.log_audit(
        user_id,
        "messenger_otp_bind",
        "messenger_identity",
        f"{clean_channel}:{clean_ext_id}",
        "allow:otp_bound",
        {"channel": clean_channel},
    )
    return (True, "allow:otp_bound", user_id)


def resolve_bound_user(
    store: DatabaseStore,
    *,
    channel: str,
    external_user_id: str,
) -> UserPrincipal | None:
    """Resolve a bound messenger external ID into a server-side UserPrincipal (reauth_fresh=False)."""
    clean_channel = channel.strip().lower()
    clean_ext = external_user_id.strip()
    if not clean_ext:
        return None
    sql = (
        "SELECT user_id FROM messenger_identities "
        "WHERE channel = :channel AND external_user_id = :ext_uid"
    )
    with store.connection() as conn:
        row = conn.execute(sql, {"channel": clean_channel, "ext_uid": clean_ext}).fetchone()
    if row is None:
        return None
    return store.get_user_principal(str(row["user_id"]), reauth_fresh=False)


def list_bound_identities(store: DatabaseStore, user_id: str | None = None) -> list[dict[str, Any]]:
    """List bound messenger identities for observability."""
    if user_id:
        sql = (
            "SELECT channel, external_user_id, user_id, display_label, bound_at "
            "FROM messenger_identities WHERE user_id = :uid ORDER BY bound_at DESC"
        )
        params: dict[str, object] = {"uid": user_id}
    else:
        sql = (
            "SELECT channel, external_user_id, user_id, display_label, bound_at "
            "FROM messenger_identities ORDER BY bound_at DESC"
        )
        params = {}
    with store.connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]
