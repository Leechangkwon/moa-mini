"""OAuth 2.1 + PKCE (S256 required) for scoped FastMCP AI clients."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from apps.core.authz import UserPrincipal
from apps.db.store import DatabaseStore, parse_iso, utc_iso, utc_now

VALID_MCP_SCOPES: frozenset[str] = frozenset(
    {
        "archive.read",
        "reports.read",
        "evolve.read",
        "evolve.write",
        "ir.read",
        "market.read",
    }
)
AUTH_CODE_TTL_MINUTES = 5
ACCESS_TOKEN_TTL_MINUTES = 60


def compute_pkce_s256(code_verifier: str) -> str:
    """Compute RFC 7636 S256 code_challenge from a code_verifier."""
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _hash_secret(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def create_authorization_code(
    store: DatabaseStore,
    user: UserPrincipal,
    *,
    client_id: str,
    scopes: list[str],
    code_challenge: str,
    code_challenge_method: str = "S256",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Issue a short-lived PKCE authorization code bound to user, client, and scopes."""
    if code_challenge_method.upper() != "S256":
        raise ValueError("deny:pkce_s256_required")
    clean_client = client_id.strip()
    clean_challenge = code_challenge.strip()
    if not clean_client or len(clean_challenge) < 32:
        raise ValueError("deny:invalid_pkce_challenge")

    clean_scopes = sorted({s.strip() for s in scopes if s.strip()})
    if not clean_scopes or any(s not in VALID_MCP_SCOPES for s in clean_scopes):
        raise ValueError("deny:invalid_mcp_scope")

    current = now or utc_now()
    if not user.is_active:
        raise ValueError("deny:account_inactive")
    if user.expires_at is not None:
        exp = user.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if current >= exp:
            raise ValueError("deny:account_expired")

    raw_code = "mcpa_" + secrets.token_urlsafe(24)
    code_hash = _hash_secret(raw_code)
    expires_at = current + timedelta(minutes=AUTH_CODE_TTL_MINUTES)

    sql = (
        "INSERT INTO oauth_auth_codes "
        "(code_hash, client_id, user_id, scopes_json, code_challenge, code_challenge_method, expires_at, used_at, created_at) "
        "VALUES (:code_hash, :client_id, :user_id, :scopes_json, :challenge, 'S256', :expires_at, NULL, :created_at)"
    )
    with store.connection() as conn:
        conn.execute(
            sql,
            {
                "code_hash": code_hash,
                "client_id": clean_client,
                "user_id": user.user_id,
                "scopes_json": json.dumps(clean_scopes),
                "challenge": clean_challenge,
                "expires_at": utc_iso(expires_at),
                "created_at": utc_iso(current),
            },
        )
    store.log_audit(
        user.user_id,
        "oauth_authorize",
        "oauth_client",
        clean_client,
        "allow:auth_code_issued",
        {"scopes": clean_scopes},
    )
    return {
        "code": raw_code,
        "client_id": clean_client,
        "scopes": clean_scopes,
        "expires_at": utc_iso(expires_at),
    }


def exchange_code_for_token(
    store: DatabaseStore,
    *,
    client_id: str,
    code: str,
    code_verifier: str,
    now: datetime | None = None,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Verify PKCE S256 verifier and exchange single-use code for scoped Bearer token."""
    clean_client = client_id.strip()
    clean_code = code.strip()
    clean_verifier = code_verifier.strip()
    if not clean_client or not clean_code or len(clean_verifier) < 32:
        return (False, "deny:invalid_token_request", None)

    current = now or utc_now()
    code_hash = _hash_secret(clean_code)

    select_sql = (
        "SELECT code_hash, client_id, user_id, scopes_json, code_challenge, expires_at, used_at "
        "FROM oauth_auth_codes WHERE code_hash = :code_hash"
    )
    with store.connection() as conn:
        row = conn.execute(select_sql, {"code_hash": code_hash}).fetchone()
        if row is None or str(row["client_id"]) != clean_client:
            return (False, "deny:invalid_auth_code", None)
        if row["used_at"] is not None:
            return (False, "deny:auth_code_replayed", None)
        exp_dt = parse_iso(row["expires_at"])
        if exp_dt is None or current >= exp_dt:
            return (False, "deny:auth_code_expired", None)

        try:
            computed = compute_pkce_s256(clean_verifier)
        except UnicodeEncodeError:
            return (False, "deny:invalid_code_verifier", None)
        if not hmac.compare_digest(computed, str(row["code_challenge"])):
            return (False, "deny:pkce_verification_failed", None)

        user_id = str(row["user_id"])
        scopes = json.loads(str(row["scopes_json"]))
        conn.execute(
            "UPDATE oauth_auth_codes SET used_at = :used_at WHERE code_hash = :code_hash",
            {"used_at": utc_iso(current), "code_hash": code_hash},
        )

        raw_token = "moa_mcp_" + secrets.token_urlsafe(32)
        token_hash = _hash_secret(raw_token)
        tok_exp = current + timedelta(minutes=ACCESS_TOKEN_TTL_MINUTES)
        ins_sql = (
            "INSERT INTO oauth_tokens "
            "(token_hash, client_id, user_id, scopes_json, expires_at, revoked_at, created_at) "
            "VALUES (:token_hash, :client_id, :user_id, :scopes_json, :expires_at, NULL, :created_at)"
        )
        conn.execute(
            ins_sql,
            {
                "token_hash": token_hash,
                "client_id": clean_client,
                "user_id": user_id,
                "scopes_json": json.dumps(scopes),
                "expires_at": utc_iso(tok_exp),
                "created_at": utc_iso(current),
            },
        )

    store.log_audit(
        user_id,
        "oauth_token",
        "oauth_client",
        clean_client,
        "allow:token_issued",
        {"scopes": scopes},
    )
    return (
        True,
        "allow:token_issued",
        {
            "access_token": raw_token,
            "token_type": "Bearer",
            "expires_in": ACCESS_TOKEN_TTL_MINUTES * 60,
            "scope": " ".join(scopes),
        },
    )


def authenticate_bearer_token(
    store: DatabaseStore,
    raw_token: str | None,
    *,
    now: datetime | None = None,
) -> tuple[UserPrincipal, frozenset[str]] | None:
    """Resolve a Bearer token into (UserPrincipal with reauth_fresh=False, granted_scopes)."""
    if not raw_token:
        return None
    current = now or utc_now()
    token_hash = _hash_secret(raw_token.strip())
    sql = (
        "SELECT user_id, scopes_json, expires_at, revoked_at "
        "FROM oauth_tokens WHERE token_hash = :token_hash"
    )
    with store.connection() as conn:
        row = conn.execute(sql, {"token_hash": token_hash}).fetchone()
    if row is None or row["revoked_at"] is not None:
        return None
    exp_dt = parse_iso(row["expires_at"])
    if exp_dt is None or current >= exp_dt:
        return None

    principal = store.get_user_principal(str(row["user_id"]), reauth_fresh=False)
    if principal is None or not principal.is_active:
        return None
    if principal.expires_at is not None:
        u_exp = principal.expires_at
        if u_exp.tzinfo is None:
            u_exp = u_exp.replace(tzinfo=timezone.utc)
        if current >= u_exp:
            return None

    scopes = frozenset(json.loads(str(row["scopes_json"])))
    return (principal, scopes)


def revoke_oauth_token(store: DatabaseStore, raw_token: str) -> bool:
    """Revoke an active OAuth Bearer token."""
    token_hash = _hash_secret(raw_token.strip())
    with store.connection() as conn:
        cur = conn.execute(
            "UPDATE oauth_tokens SET revoked_at = :revoked_at WHERE token_hash = :token_hash AND revoked_at IS NULL",
            {"revoked_at": utc_iso(), "token_hash": token_hash},
        )
    return cur.rowcount > 0
