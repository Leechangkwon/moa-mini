"""SQLite DatabaseStore: WAL management, scrypt password hashing, 5-strike lockout, and audit logs."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from apps.core.authz import ResourceContext, Role, Sensitivity, UserPrincipal, decide_access
from apps.core.totp import build_otpauth_uri, generate_totp_secret, verify_totp_code
from apps.db.schema import SCHEMA_SQL

MAX_FAILED_ATTEMPTS = 5
LOCKOUT_MINUTES = 10
SESSION_TTL_HOURS = 12
REAUTH_TTL_MINUTES = 15
_DUMMY_SALT_HEX = "00" * 16
_USER_ID_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,40}$")


def utc_now() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def utc_iso(dt: datetime | None = None) -> str:
    """Format a UTC datetime in ISO-8601 format."""
    target = dt or utc_now()
    if target.tzinfo is None:
        target = target.replace(tzinfo=timezone.utc)
    return target.astimezone(timezone.utc).isoformat()


def parse_iso(raw: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp safely."""
    if not raw:
        return None
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def hash_password(password: str, salt_hex: str | None = None) -> tuple[str, str]:
    """Hash a password using stdlib hashlib.scrypt (N=16384, r=8, p=1)."""
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=2**14,
        r=8,
        p=1,
        dklen=32,
    )
    return salt.hex(), derived.hex()


def verify_password(password: str, salt_hex: str, expected_hash_hex: str) -> bool:
    """Constant-time verification for scrypt password hashes."""
    _, derived_hex = hash_password(password, salt_hex=salt_hex)
    return hmac.compare_digest(derived_hex, expected_hash_hex)


def generate_temp_password(length: int = 12) -> str:
    """Generate a high-entropy unambiguous temporary password (CSPRNG)."""
    uppers = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    lowers = "abcdefghjkmnpqrstuvwxyz"
    digits = "23456789"
    symbols = "!@#$"
    pool = uppers + lowers + digits + symbols
    chars = [
        secrets.choice(uppers),
        secrets.choice(lowers),
        secrets.choice(digits),
        secrets.choice(symbols),
    ]
    chars.extend(secrets.choice(pool) for _ in range(max(8, length) - len(chars)))
    # Fisher-Yates shuffle via secrets.randbelow
    for i in range(len(chars) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        chars[i], chars[j] = chars[j], chars[i]
    return "".join(chars)


def hash_session_token(raw_token: str) -> str:
    """Hash opaque session token with SHA-256 before storing in SQLite."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class DatabaseStore:
    """Transactional SQLite store backed by FTS5 and 3D RBAC metadata."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._write_lock = threading.RLock()

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Open a SQLite connection with busy timeout, commit/rollback atomically, and always close."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA busy_timeout = 30000;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def write_connection(self) -> Iterator[sqlite3.Connection]:
        """Open a serialized BEGIN IMMEDIATE write transaction (prevents audit chain & OTP races)."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._write_lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0, isolation_level=None)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA foreign_keys = ON;")
                conn.execute("PRAGMA busy_timeout = 30000;")
                conn.execute("PRAGMA synchronous = NORMAL;")
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def init_schema(self) -> None:
        """Create tables, FTS5 virtual table, triggers, and indexes idempotently."""
        with self.connection() as conn:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.executescript(SCHEMA_SQL)
            audit_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(audit_logs)").fetchall()
            }
            if "prev_hash" not in audit_cols:
                conn.execute("ALTER TABLE audit_logs ADD COLUMN prev_hash TEXT NOT NULL DEFAULT ''")
            if "entry_hash" not in audit_cols:
                conn.execute("ALTER TABLE audit_logs ADD COLUMN entry_hash TEXT NOT NULL DEFAULT ''")
            user_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(users)").fetchall()
            }
            if "dept_code" not in user_cols:
                conn.execute("ALTER TABLE users ADD COLUMN dept_code TEXT NOT NULL DEFAULT ''")
            if "email" not in user_cols:
                conn.execute("ALTER TABLE users ADD COLUMN email TEXT NOT NULL DEFAULT ''")
            if "job_title" not in user_cols:
                conn.execute("ALTER TABLE users ADD COLUMN job_title TEXT NOT NULL DEFAULT ''")
            if "must_change_password" not in user_cols:
                conn.execute("ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0")
            if "last_login_at" not in user_cols:
                conn.execute("ALTER TABLE users ADD COLUMN last_login_at TEXT")
            otp_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(messenger_otp_challenges)").fetchall()
            }
            if "attempts" not in otp_cols:
                conn.execute("ALTER TABLE messenger_otp_challenges ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
            mkt_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(market_datasets)").fetchall()
            }
            if mkt_cols:
                if "category_code" not in mkt_cols:
                    conn.execute(
                        "ALTER TABLE market_datasets ADD COLUMN category_code TEXT NOT NULL DEFAULT 'clinical_billing'"
                    )
                if "source_channel" not in mkt_cols:
                    conn.execute(
                        "ALTER TABLE market_datasets ADD COLUMN source_channel TEXT NOT NULL DEFAULT 'CSV·원장'"
                    )
                if "refresh_cycle" not in mkt_cols:
                    conn.execute(
                        "ALTER TABLE market_datasets ADD COLUMN refresh_cycle TEXT NOT NULL DEFAULT '일별'"
                    )
                if "tags_json" not in mkt_cols:
                    conn.execute(
                        "ALTER TABLE market_datasets ADD COLUMN tags_json TEXT NOT NULL DEFAULT '[]'"
                    )
                if "lifecycle_status" not in mkt_cols:
                    conn.execute(
                        "ALTER TABLE market_datasets ADD COLUMN lifecycle_status TEXT NOT NULL DEFAULT 'active'"
                    )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_market_datasets_taxonomy "
                    "ON market_datasets(lifecycle_status, category_code, owner_dept_code)"
                )
            node_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(archive_nodes)").fetchall()
            }
            if node_cols:
                if "file_ext" not in node_cols:
                    conn.execute("ALTER TABLE archive_nodes ADD COLUMN file_ext TEXT NOT NULL DEFAULT ''")
                if "bronze_rel_path" not in node_cols:
                    conn.execute("ALTER TABLE archive_nodes ADD COLUMN bronze_rel_path TEXT NOT NULL DEFAULT ''")
                if "is_trashed" not in node_cols:
                    conn.execute("ALTER TABLE archive_nodes ADD COLUMN is_trashed INTEGER NOT NULL DEFAULT 0")
                if "trashed_at" not in node_cols:
                    conn.execute("ALTER TABLE archive_nodes ADD COLUMN trashed_at TEXT")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_archive_nodes_trash "
                    "ON archive_nodes(is_trashed, parent_id, updated_at DESC)"
                )
                ordered_node_cols = [
                    str(r["name"])
                    for r in conn.execute("PRAGMA table_info(archive_nodes)").fetchall()
                ]
                if ordered_node_cols and ordered_node_cols[-1] != "content_json":
                    conn.commit()
                    conn.execute("PRAGMA foreign_keys = OFF;")
                    conn.execute("BEGIN IMMEDIATE;")
                    conn.execute(
                        "CREATE TABLE archive_nodes_reordered ("
                        "id TEXT PRIMARY KEY, "
                        "parent_id TEXT REFERENCES archive_nodes(id) ON DELETE CASCADE, "
                        "node_kind TEXT NOT NULL, "
                        "name TEXT NOT NULL, "
                        "summary TEXT NOT NULL DEFAULT '', "
                        "owner_user_id TEXT NOT NULL, "
                        "visibility TEXT NOT NULL DEFAULT 'restricted', "
                        "dept_code TEXT NOT NULL DEFAULT '', "
                        "sensitivity TEXT NOT NULL DEFAULT 'L3_INTERNAL', "
                        "mime_type TEXT NOT NULL DEFAULT '', "
                        "size_bytes INTEGER NOT NULL DEFAULT 0, "
                        "current_version INTEGER NOT NULL DEFAULT 1, "
                        "is_locked INTEGER NOT NULL DEFAULT 0, "
                        "lineage_sha256 TEXT NOT NULL DEFAULT '', "
                        "file_ext TEXT NOT NULL DEFAULT '', "
                        "bronze_rel_path TEXT NOT NULL DEFAULT '', "
                        "is_trashed INTEGER NOT NULL DEFAULT 0, "
                        "trashed_at TEXT, "
                        "created_at TEXT NOT NULL, "
                        "updated_at TEXT NOT NULL, "
                        "content_json TEXT NOT NULL DEFAULT '{}'"
                        ")"
                    )
                    conn.execute(
                        "INSERT INTO archive_nodes_reordered ("
                        "id, parent_id, node_kind, name, summary, owner_user_id, visibility, dept_code, "
                        "sensitivity, mime_type, size_bytes, current_version, is_locked, lineage_sha256, "
                        "file_ext, bronze_rel_path, is_trashed, trashed_at, created_at, updated_at, content_json"
                        ") SELECT "
                        "id, parent_id, node_kind, name, summary, owner_user_id, visibility, dept_code, "
                        "sensitivity, mime_type, size_bytes, current_version, is_locked, lineage_sha256, "
                        "file_ext, bronze_rel_path, is_trashed, trashed_at, created_at, updated_at, content_json "
                        "FROM archive_nodes"
                    )
                    conn.execute("DROP TABLE archive_nodes")
                    conn.execute("ALTER TABLE archive_nodes_reordered RENAME TO archive_nodes")
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_archive_nodes_parent "
                        "ON archive_nodes(parent_id, node_kind, name)"
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_archive_nodes_owner "
                        "ON archive_nodes(owner_user_id, visibility, updated_at DESC)"
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_archive_nodes_trash "
                        "ON archive_nodes(is_trashed, parent_id, updated_at DESC)"
                    )
                    conn.commit()
                    conn.execute("PRAGMA foreign_keys = ON;")

    def upsert_user(
        self,
        *,
        user_id: str,
        display_name: str,
        role: Role,
        password: str,
        allowed_entities: tuple[str, ...] = (),
        allowed_domains: tuple[str, ...] = (),
        dept_code: str = "",
        email: str = "",
        job_title: str = "",
        is_active: bool = True,
        must_change_password: bool = False,
        expires_at: datetime | None = None,
    ) -> None:
        """Insert or update a user principal with scrypt password credentials."""
        salt_hex, pw_hash_hex = hash_password(password)
        now_str = utc_iso()
        exp_str = utc_iso(expires_at) if expires_at else None
        entities_json = json.dumps(list(allowed_entities), ensure_ascii=False)
        domains_json = json.dumps(list(allowed_domains), ensure_ascii=False)
        sql = (
            "INSERT INTO users ("
            "user_id, display_name, role, dept_code, email, job_title, "
            "allowed_entities_json, allowed_domains_json, "
            "is_active, expires_at, password_salt, password_hash, failed_attempts, locked_until, must_change_password, created_at"
            ") VALUES ("
            ":user_id, :display_name, :role, :dept_code, :email, :job_title, "
            ":entities_json, :domains_json, "
            ":is_active, :expires_at, :salt, :pw_hash, 0, NULL, :must_change_pw, :created_at"
            ") ON CONFLICT(user_id) DO UPDATE SET "
            "display_name = excluded.display_name, "
            "role = excluded.role, "
            "dept_code = excluded.dept_code, "
            "email = excluded.email, "
            "job_title = excluded.job_title, "
            "allowed_entities_json = excluded.allowed_entities_json, "
            "allowed_domains_json = excluded.allowed_domains_json, "
            "is_active = excluded.is_active, "
            "expires_at = excluded.expires_at, "
            "password_salt = excluded.password_salt, "
            "password_hash = excluded.password_hash, "
            "failed_attempts = 0, "
            "locked_until = NULL, "
            "must_change_password = excluded.must_change_password"
        )
        with self.connection() as conn:
            conn.execute(
                sql,
                {
                    "user_id": user_id,
                    "display_name": display_name,
                    "role": role.value,
                    "dept_code": dept_code.strip().lower(),
                    "email": email.strip(),
                    "job_title": job_title.strip(),
                    "entities_json": entities_json,
                    "domains_json": domains_json,
                    "is_active": 1 if is_active else 0,
                    "expires_at": exp_str,
                    "salt": salt_hex,
                    "pw_hash": pw_hash_hex,
                    "must_change_pw": 1 if must_change_password else 0,
                    "created_at": now_str,
                },
            )

    def get_user_principal(
        self,
        user_id: str,
        *,
        reauth_fresh: bool = False,
    ) -> UserPrincipal | None:
        """Load a UserPrincipal from SQLite for server-side 3D authorization."""
        sql = (
            "SELECT user_id, role, allowed_entities_json, allowed_domains_json, is_active, expires_at "
            "FROM users WHERE user_id = :uid"
        )
        with self.connection() as conn:
            row = conn.execute(sql, {"uid": user_id}).fetchone()
        if row is None:
            return None
        return UserPrincipal(
            user_id=row["user_id"],
            role=Role(row["role"]),
            allowed_entities=frozenset(json.loads(row["allowed_entities_json"])),
            allowed_domains=frozenset(json.loads(row["allowed_domains_json"])),
            is_active=bool(row["is_active"]),
            expires_at=parse_iso(row["expires_at"]),
            reauth_fresh=reauth_fresh,
        )

    def get_user_display(self, user_id: str) -> str:
        """Fetch display_name safely for UI headers."""
        sql = "SELECT display_name FROM users WHERE user_id = :uid"
        with self.connection() as conn:
            row = conn.execute(sql, {"uid": user_id}).fetchone()
        return str(row["display_name"]) if row else user_id

    def authenticate_user(
        self,
        user_id: str,
        password: str,
        *,
        totp_code: str | None = None,
        now: datetime | None = None,
    ) -> tuple[bool, str, dict[str, str] | None]:
        """Verify credentials with dummy timing guard, 5-strike lockout, and optional monotonic TOTP."""
        current = now or utc_now()
        select_sql = (
            "SELECT user_id, role, is_active, expires_at, password_salt, password_hash, "
            "failed_attempts, locked_until FROM users WHERE user_id = :uid"
        )
        with self.connection() as conn:
            row = conn.execute(select_sql, {"uid": user_id}).fetchone()
            if row is None:
                # Timing-equalized dummy scrypt check to prevent user enumeration (ASVS-01)
                hash_password(password, salt_hex=_DUMMY_SALT_HEX)
                self._insert_audit(conn, user_id, "login", "user", user_id, "deny:invalid_credentials", {})
                return (False, "deny:invalid_credentials", None)

            if not bool(row["is_active"]):
                self._insert_audit(conn, user_id, "login", "user", user_id, "deny:account_inactive", {})
                return (False, "deny:account_inactive", None)

            exp_dt = parse_iso(row["expires_at"])
            if exp_dt is not None and current >= exp_dt:
                self._insert_audit(conn, user_id, "login", "user", user_id, "deny:account_expired", {})
                return (False, "deny:account_expired", None)

            locked_until = parse_iso(row["locked_until"])
            if locked_until is not None and current < locked_until:
                self._insert_audit(conn, user_id, "login", "user", user_id, "deny:account_locked", {})
                return (False, "deny:account_locked", None)

            if not verify_password(password, row["password_salt"], row["password_hash"]):
                attempts = int(row["failed_attempts"]) + 1
                lock_until_iso = (
                    utc_iso(current + timedelta(minutes=LOCKOUT_MINUTES))
                    if attempts >= MAX_FAILED_ATTEMPTS
                    else None
                )
                fail_sql = (
                    "UPDATE users SET failed_attempts = :attempts, locked_until = :locked_until "
                    "WHERE user_id = :uid"
                )
                conn.execute(
                    fail_sql,
                    {"attempts": attempts, "locked_until": lock_until_iso, "uid": user_id},
                )
                code = "deny:account_locked" if lock_until_iso else "deny:invalid_credentials"
                self._insert_audit(conn, user_id, "login", "user", user_id, code, {"attempts": attempts})
                return (False, code, None)

            totp_row = conn.execute(
                "SELECT secret_b32, last_used_step, is_enabled FROM totp_secrets WHERE user_id = :uid",
                {"uid": user_id},
            ).fetchone()
            if totp_row is not None and bool(totp_row["is_enabled"]):
                if not totp_code or not totp_code.strip():
                    self._insert_audit(conn, user_id, "login", "user", user_id, "deny:totp_required", {})
                    return (False, "deny:totp_required", None)
                totp_ok, new_step = verify_totp_code(
                    str(totp_row["secret_b32"]),
                    totp_code,
                    last_used_step=int(totp_row["last_used_step"]),
                    now=current,
                )
                if not totp_ok:
                    self._insert_audit(
                        conn,
                        user_id,
                        "login",
                        "user",
                        user_id,
                        "deny:totp_invalid_or_replayed",
                        {},
                    )
                    return (False, "deny:totp_invalid_or_replayed", None)
                conn.execute(
                    "UPDATE totp_secrets SET last_used_step = :step WHERE user_id = :uid",
                    {"step": new_step, "uid": user_id},
                )

            now_iso = utc_iso(current)
            reset_sql = (
                "UPDATE users SET failed_attempts = 0, locked_until = NULL, last_login_at = :now_iso "
                "WHERE user_id = :uid"
            )
            conn.execute(reset_sql, {"now_iso": now_iso, "uid": user_id})

            raw_token = secrets.token_urlsafe(32)
            token_hash = hash_session_token(raw_token)
            csrf_token = secrets.token_urlsafe(24)
            expires_at = current + timedelta(hours=SESSION_TTL_HOURS)
            session_sql = (
                "INSERT INTO sessions (token_hash, user_id, csrf_token, reauth_at, expires_at, created_at) "
                "VALUES (:token_hash, :uid, :csrf_token, :reauth_at, :expires_at, :created_at)"
            )
            conn.execute(
                session_sql,
                {
                    "token_hash": token_hash,
                    "uid": user_id,
                    "csrf_token": csrf_token,
                    "reauth_at": None,
                    "expires_at": utc_iso(expires_at),
                    "created_at": now_iso,
                },
            )
            self._insert_audit(conn, user_id, "login", "session", token_hash[:12], "allow:login", {})
            return (True, "allow:login", {"session_token": raw_token, "csrf_token": csrf_token})

    def enroll_user_totp(self, user_id: str, secret_b32: str | None = None) -> dict[str, str]:
        """Enroll or rotate monotonic single-use TOTP secret for a user."""
        secret = (secret_b32 or generate_totp_secret()).strip().upper()
        now_str = utc_iso()
        sql = (
            "INSERT INTO totp_secrets (user_id, secret_b32, last_used_step, is_enabled, created_at) "
            "VALUES (:uid, :secret, -1, 1, :created_at) "
            "ON CONFLICT(user_id) DO UPDATE SET "
            "secret_b32 = excluded.secret_b32, "
            "last_used_step = -1, "
            "is_enabled = 1"
        )
        with self.connection() as conn:
            conn.execute(sql, {"uid": user_id, "secret": secret, "created_at": now_str})
            self._insert_audit(conn, user_id, "totp_enroll", "user", user_id, "allow:totp_enrolled", {})
        return {
            "user_id": user_id,
            "secret_b32": secret,
            "otpauth_uri": build_otpauth_uri(secret, user_id),
        }

    def create_invite_token(
        self,
        admin_user: UserPrincipal,
        *,
        role: Role,
        allowed_entities: tuple[str, ...] = (),
        allowed_domains: tuple[str, ...] = (),
        max_uses: int = 1,
        ttl_hours: int = 48,
        now: datetime | None = None,
    ) -> tuple[bool, str, dict[str, Any] | None]:
        """Issue an invite-only registration token (SuperAdmin + fresh reauth required)."""
        dec = decide_access(
            admin_user,
            ResourceContext(Sensitivity.L1_CONFIDENTIAL),
            action="admin_manage",
            now=now,
        )
        if not dec.allowed:
            self.log_audit(admin_user.user_id, "invite_create", "role", role.value, dec.code, {})
            return (False, dec.code, None)

        current = now or utc_now()
        raw_tok = "inv_" + secrets.token_urlsafe(24)
        tok_hash = hash_session_token(raw_tok)
        exp_dt = current + timedelta(hours=max(1, int(ttl_hours)))
        sql = (
            "INSERT INTO invite_tokens "
            "(token_hash, role, allowed_entities_json, allowed_domains_json, max_uses, used_count, expires_at, created_by, created_at) "
            "VALUES (:tok_hash, :role, :entities, :domains, :max_uses, 0, :expires_at, :created_by, :created_at)"
        )
        with self.connection() as conn:
            conn.execute(
                sql,
                {
                    "tok_hash": tok_hash,
                    "role": role.value,
                    "entities": json.dumps(list(allowed_entities), ensure_ascii=False),
                    "domains": json.dumps(list(allowed_domains), ensure_ascii=False),
                    "max_uses": max(1, int(max_uses)),
                    "expires_at": utc_iso(exp_dt),
                    "created_by": admin_user.user_id,
                    "created_at": utc_iso(current),
                },
            )
            self._insert_audit(
                conn,
                admin_user.user_id,
                "invite_create",
                "invite_token",
                tok_hash[:12],
                "allow:invite_created",
                {"role": role.value, "max_uses": max_uses},
            )
        return (
            True,
            "allow:invite_created",
            {
                "invite_token": raw_tok,
                "role": role.value,
                "expires_at": utc_iso(exp_dt),
                "max_uses": max(1, int(max_uses)),
            },
        )

    def redeem_invite_token(
        self,
        *,
        raw_invite_token: str,
        user_id: str,
        display_name: str,
        password: str,
        now: datetime | None = None,
    ) -> tuple[bool, str]:
        """Redeem a valid invite token to create a new least-privilege account (no open signup)."""
        clean_uid = user_id.strip()
        clean_name = display_name.strip() or clean_uid
        if not _USER_ID_RE.match(clean_uid):
            return (False, "deny:invalid_user_id")
        if len(password) < 10:
            return (False, "deny:password_too_short")

        current = now or utc_now()
        tok_hash = hash_session_token(raw_invite_token.strip())
        sel_sql = (
            "SELECT token_hash, role, allowed_entities_json, allowed_domains_json, "
            "max_uses, used_count, expires_at FROM invite_tokens WHERE token_hash = :tok_hash"
        )
        with self.connection() as conn:
            inv = conn.execute(sel_sql, {"tok_hash": tok_hash}).fetchone()
            if inv is None:
                self._insert_audit(conn, clean_uid, "invite_redeem", "invite_token", "invalid", "deny:invalid_invite", {})
                return (False, "deny:invalid_invite")
            exp_dt = parse_iso(inv["expires_at"])
            if exp_dt is None or current >= exp_dt or int(inv["used_count"]) >= int(inv["max_uses"]):
                self._insert_audit(conn, clean_uid, "invite_redeem", "invite_token", tok_hash[:12], "deny:invite_expired_or_exhausted", {})
                return (False, "deny:invite_expired_or_exhausted")

            exists = conn.execute("SELECT 1 FROM users WHERE user_id = :uid", {"uid": clean_uid}).fetchone()
            if exists is not None:
                return (False, "deny:user_already_exists")

            salt_hex, pw_hash_hex = hash_password(password)
            ins_user = (
                "INSERT INTO users "
                "(user_id, display_name, role, allowed_entities_json, allowed_domains_json, "
                "is_active, expires_at, password_salt, password_hash, failed_attempts, locked_until, created_at) "
                "VALUES (:uid, :name, :role, :entities, :domains, 1, NULL, :salt, :pw_hash, 0, NULL, :created_at)"
            )
            conn.execute(
                ins_user,
                {
                    "uid": clean_uid,
                    "name": clean_name,
                    "role": str(inv["role"]),
                    "entities": str(inv["allowed_entities_json"]),
                    "domains": str(inv["allowed_domains_json"]),
                    "salt": salt_hex,
                    "pw_hash": pw_hash_hex,
                    "created_at": utc_iso(current),
                },
            )
            conn.execute(
                "UPDATE invite_tokens SET used_count = used_count + 1 WHERE token_hash = :tok_hash",
                {"tok_hash": tok_hash},
            )
            self._insert_audit(
                conn,
                clean_uid,
                "invite_redeem",
                "user",
                clean_uid,
                "allow:invite_redeemed",
                {"role": str(inv["role"])},
            )
        return (True, "allow:invite_redeemed")

    def get_session(
        self,
        raw_token: str | None,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        """Resolve an opaque session token into principal + CSRF + reauth freshness."""
        if not raw_token:
            return None
        current = now or utc_now()
        token_hash = hash_session_token(raw_token)
        sql = (
            "SELECT s.token_hash, s.user_id, s.csrf_token, s.reauth_at, s.expires_at, "
            "u.display_name, u.role, u.allowed_entities_json, u.allowed_domains_json, "
            "u.is_active, u.expires_at AS user_expires_at, u.must_change_password "
            "FROM sessions s "
            "JOIN users u ON u.user_id = s.user_id "
            "WHERE s.token_hash = :token_hash"
        )
        with self.connection() as conn:
            row = conn.execute(sql, {"token_hash": token_hash}).fetchone()
            if row is None:
                return None
            exp_dt = parse_iso(row["expires_at"])
            if exp_dt is not None and current >= exp_dt:
                conn.execute("DELETE FROM sessions WHERE token_hash = :token_hash", {"token_hash": token_hash})
                return None

        reauth_dt = parse_iso(row["reauth_at"])
        reauth_fresh = (
            reauth_dt is not None and (current - reauth_dt) < timedelta(minutes=REAUTH_TTL_MINUTES)
        )
        principal = UserPrincipal(
            user_id=str(row["user_id"]),
            role=Role(str(row["role"])),
            allowed_entities=frozenset(json.loads(str(row["allowed_entities_json"]))),
            allowed_domains=frozenset(json.loads(str(row["allowed_domains_json"]))),
            is_active=bool(row["is_active"]),
            expires_at=parse_iso(row["user_expires_at"]),
            reauth_fresh=reauth_fresh,
        )
        if not principal.is_active:
            return None
        if principal.expires_at is not None and current >= principal.expires_at:
            return None

        return {
            "token_hash": row["token_hash"],
            "user": principal,
            "display_name": str(row["display_name"]),
            "csrf_token": str(row["csrf_token"]),
            "reauth_fresh": reauth_fresh,
            "must_change_password": bool(row["must_change_password"]),
        }

    def mark_reauth(
        self,
        raw_token: str,
        password: str,
        *,
        now: datetime | None = None,
    ) -> bool:
        """Upgrade session with 15-minute fresh re-authentication after password verification."""
        current = now or utc_now()
        token_hash = hash_session_token(raw_token)
        with self.connection() as conn:
            s_row = conn.execute(
                "SELECT user_id FROM sessions WHERE token_hash = :token_hash",
                {"token_hash": token_hash},
            ).fetchone()
            if s_row is None:
                return False
            u_row = conn.execute(
                "SELECT password_salt, password_hash FROM users WHERE user_id = :uid",
                {"uid": s_row["user_id"]},
            ).fetchone()
            if u_row is None or not verify_password(password, u_row["password_salt"], u_row["password_hash"]):
                self._insert_audit(conn, str(s_row["user_id"]), "reauth", "session", token_hash[:12], "deny:invalid_password", {})
                return False
            conn.execute(
                "UPDATE sessions SET reauth_at = :reauth_at WHERE token_hash = :token_hash",
                {"reauth_at": utc_iso(current), "token_hash": token_hash},
            )
            self._insert_audit(conn, str(s_row["user_id"]), "reauth", "session", token_hash[:12], "allow:reauth", {})
            return True

    def delete_session(self, raw_token: str | None) -> None:
        """Revoke an active session token."""
        if not raw_token:
            return
        token_hash = hash_session_token(raw_token)
        with self.connection() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = :token_hash", {"token_hash": token_hash})

    @staticmethod
    def _compute_audit_hash(
        prev_hash: str,
        actor_user_id: str,
        action: str,
        target_type: str,
        target_id: str,
        decision_code: str,
        detail_json: str,
        created_at: str,
    ) -> str:
        canonical = "|".join(
            [
                prev_hash,
                actor_user_id,
                action,
                target_type,
                target_id,
                decision_code,
                detail_json,
                created_at,
            ]
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _insert_audit(
        self,
        conn: sqlite3.Connection,
        actor_user_id: str,
        action: str,
        target_type: str,
        target_id: str,
        decision_code: str,
        detail: dict[str, Any],
    ) -> None:
        last_row = conn.execute("SELECT entry_hash FROM audit_logs ORDER BY id DESC LIMIT 1").fetchone()
        prev_hash = str(last_row["entry_hash"]) if last_row and last_row["entry_hash"] else "GENESIS"
        detail_json = json.dumps(detail, ensure_ascii=False, default=str, sort_keys=True)
        created_at = utc_iso()
        entry_hash = self._compute_audit_hash(
            prev_hash,
            actor_user_id,
            action,
            target_type,
            target_id,
            decision_code,
            detail_json,
            created_at,
        )
        sql = (
            "INSERT INTO audit_logs "
            "(actor_user_id, action, target_type, target_id, decision_code, detail_json, created_at, prev_hash, entry_hash) "
            "VALUES (:actor, :action, :target_type, :target_id, :code, :detail, :created_at, :prev_hash, :entry_hash)"
        )
        conn.execute(
            sql,
            {
                "actor": actor_user_id,
                "action": action,
                "target_type": target_type,
                "target_id": target_id,
                "code": decision_code,
                "detail": detail_json,
                "created_at": created_at,
                "prev_hash": prev_hash,
                "entry_hash": entry_hash,
            },
        )

    def log_audit(
        self,
        actor_user_id: str,
        action: str,
        target_type: str,
        target_id: str,
        decision_code: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        """Persist an immutable audit log record under a serialized write transaction."""
        with self.write_connection() as conn:
            self._insert_audit(conn, actor_user_id, action, target_type, target_id, decision_code, detail or {})

    def verify_audit_chain(self) -> dict[str, Any]:
        """Verify SHA-256 hash chain integrity across audit_logs via bounded streaming fetch."""
        sql = (
            "SELECT id, actor_user_id, action, target_type, target_id, decision_code, "
            "detail_json, created_at, prev_hash, entry_hash "
            "FROM audit_logs ORDER BY id ASC"
        )
        expected_prev = "GENESIS"
        checked = 0
        with self.connection() as conn:
            cur = conn.execute(sql)
            while True:
                batch = cur.fetchmany(500)
                if not batch:
                    break
                for r in batch:
                    checked += 1
                    row_id = int(r["id"])
                    if str(r["prev_hash"]) != expected_prev:
                        return {"valid": False, "count": checked, "broken_id": row_id}
                    expected_hash = self._compute_audit_hash(
                        expected_prev,
                        str(r["actor_user_id"]),
                        str(r["action"]),
                        str(r["target_type"]),
                        str(r["target_id"]),
                        str(r["decision_code"]),
                        str(r["detail_json"]),
                        str(r["created_at"]),
                    )
                    if not hmac.compare_digest(str(r["entry_hash"]), expected_hash):
                        return {"valid": False, "count": checked, "broken_id": row_id}
                    expected_prev = expected_hash

        return {"valid": True, "count": checked, "broken_id": None}

    def list_recent_audits(self, limit: int = 20) -> list[dict[str, Any]]:
        """Read latest audit entries for executive/admin observability."""
        sql = (
            "SELECT id, actor_user_id, action, target_type, target_id, decision_code, "
            "detail_json, created_at, prev_hash, entry_hash "
            "FROM audit_logs ORDER BY id DESC LIMIT :limit"
        )
        with self.connection() as conn:
            rows = conn.execute(sql, {"limit": limit}).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _row_to_user_record(row: sqlite3.Row) -> dict[str, Any]:
        keys = set(row.keys())
        raw_provs = str(row["connected_providers"] or "") if "connected_providers" in keys else ""
        prov_list = sorted({p.strip().lower() for p in raw_provs.split(",") if p.strip()})
        return {
            "user_id": str(row["user_id"]),
            "display_name": str(row["display_name"]),
            "role": str(row["role"]),
            "dept_code": str(row["dept_code"] or ""),
            "email": str(row["email"] or ""),
            "job_title": str(row["job_title"] or ""),
            "allowed_entities": json.loads(row["allowed_entities_json"] or "[]"),
            "allowed_domains": json.loads(row["allowed_domains_json"] or "[]"),
            "is_active": bool(row["is_active"]),
            "expires_at": row["expires_at"],
            "failed_attempts": int(row["failed_attempts"] or 0),
            "locked_until": row["locked_until"],
            "must_change_password": bool(row["must_change_password"]) if "must_change_password" in keys else False,
            "last_login_at": row["last_login_at"],
            "created_at": str(row["created_at"]),
            "totp_enabled": bool(row["totp_enabled"]) if "totp_enabled" in keys else False,
            "connection_count": int(row["connection_count"] or 0) if "connection_count" in keys else 0,
            "connected_providers": prov_list,
        }

    def get_user_record(self, user_id: str) -> dict[str, Any] | None:
        """Fetch full non-secret user profile record including dept, TOTP status, and connections count."""
        sql = (
            "SELECT u.user_id, u.display_name, u.role, u.dept_code, u.email, u.job_title, "
            "u.allowed_entities_json, u.allowed_domains_json, u.is_active, u.expires_at, "
            "u.failed_attempts, u.locked_until, u.must_change_password, u.last_login_at, u.created_at, "
            "COALESCE(t.is_enabled, 0) AS totp_enabled, "
            "(SELECT COUNT(*) FROM user_connections uc WHERE uc.user_id = u.user_id AND uc.status = 'active') AS connection_count, "
            "(SELECT COALESCE(GROUP_CONCAT(DISTINCT uc2.provider), '') FROM user_connections uc2 WHERE uc2.user_id = u.user_id AND uc2.status = 'active') AS connected_providers "
            "FROM users u "
            "LEFT JOIN totp_secrets t ON t.user_id = u.user_id "
            "WHERE u.user_id = :uid LIMIT 1"
        )
        with self.connection() as conn:
            row = conn.execute(sql, {"uid": user_id}).fetchone()
        return self._row_to_user_record(row) if row is not None else None

    def list_users(self) -> list[dict[str, Any]]:
        """List all registered users without password material for user management UI."""
        sql = (
            "SELECT u.user_id, u.display_name, u.role, u.dept_code, u.email, u.job_title, "
            "u.allowed_entities_json, u.allowed_domains_json, u.is_active, u.expires_at, "
            "u.failed_attempts, u.locked_until, u.must_change_password, u.last_login_at, u.created_at, "
            "COALESCE(t.is_enabled, 0) AS totp_enabled, "
            "COUNT(uc.id) AS connection_count, "
            "COALESCE(GROUP_CONCAT(DISTINCT uc.provider), '') AS connected_providers "
            "FROM users u "
            "LEFT JOIN totp_secrets t ON t.user_id = u.user_id "
            "LEFT JOIN user_connections uc ON uc.user_id = u.user_id AND uc.status = 'active' "
            "GROUP BY u.user_id "
            "ORDER BY u.created_at DESC, u.user_id ASC"
        )
        with self.connection() as conn:
            rows = conn.execute(sql).fetchall()
        return [self._row_to_user_record(r) for r in rows]

    def update_own_profile(
        self,
        user_id: str,
        *,
        display_name: str,
        email: str = "",
        job_title: str = "",
        dept_code: str = "",
    ) -> dict[str, Any]:
        """Update caller's own profile fields (cannot self-escalate role or scopes)."""
        clean_name = display_name.strip()
        if not clean_name:
            raise ValueError("empty_display_name")
        sql = (
            "UPDATE users SET display_name = :name, email = :email, job_title = :job, dept_code = :dept "
            "WHERE user_id = :uid"
        )
        with self.connection() as conn:
            conn.execute(
                sql,
                {
                    "name": clean_name[:80],
                    "email": email.strip()[:120],
                    "job": job_title.strip()[:80],
                    "dept": dept_code.strip().lower()[:32],
                    "uid": user_id,
                },
            )
            self._insert_audit(
                conn,
                user_id,
                "profile_update",
                "user",
                user_id,
                "allow:self_profile_updated",
                {"dept_code": dept_code.strip().lower()},
            )
        return self.get_user_record(user_id) or {}

    def change_own_password(
        self,
        user_id: str,
        *,
        current_password: str,
        new_password: str,
    ) -> tuple[bool, str]:
        """Verify current password, rotate scrypt hash, clear must_change_password, and log audit."""
        if len(new_password) < 8:
            return (False, "deny:password_too_short")
        with self.connection() as conn:
            row = conn.execute(
                "SELECT password_salt, password_hash, must_change_password FROM users WHERE user_id = :uid",
                {"uid": user_id},
            ).fetchone()
            if row is None or not verify_password(current_password, row["password_salt"], row["password_hash"]):
                self._insert_audit(conn, user_id, "password_change", "user", user_id, "deny:wrong_current_password", {})
                return (False, "deny:wrong_current_password")
            if hmac.compare_digest(current_password, new_password):
                self._insert_audit(conn, user_id, "password_change", "user", user_id, "deny:same_as_current_password", {})
                return (False, "deny:same_as_current_password")
            salt_hex, pw_hash_hex = hash_password(new_password)
            conn.execute(
                "UPDATE users SET password_salt = :salt, password_hash = :pw_hash, must_change_password = 0 WHERE user_id = :uid",
                {"salt": salt_hex, "pw_hash": pw_hash_hex, "uid": user_id},
            )
            self._insert_audit(conn, user_id, "password_change", "user", user_id, "allow:password_changed", {})
        return (True, "allow:password_changed")

    def complete_first_login_password_change(
        self,
        user_id: str,
        *,
        new_password: str,
    ) -> tuple[bool, str]:
        """Rotate password directly during a mandatory first-login session without redundant temp password entry."""
        if len(new_password) < 8:
            return (False, "deny:password_too_short")
        with self.connection() as conn:
            row = conn.execute(
                "SELECT password_salt, password_hash, must_change_password FROM users WHERE user_id = :uid",
                {"uid": user_id},
            ).fetchone()
            if row is None or not bool(row["must_change_password"]):
                self._insert_audit(conn, user_id, "password_change", "user", user_id, "deny:not_required", {})
                return (False, "deny:not_required")
            if verify_password(new_password, row["password_salt"], row["password_hash"]):
                self._insert_audit(conn, user_id, "password_change", "user", user_id, "deny:same_as_current_password", {})
                return (False, "deny:same_as_current_password")
            salt_hex, pw_hash_hex = hash_password(new_password)
            conn.execute(
                "UPDATE users SET password_salt = :salt, password_hash = :pw_hash, must_change_password = 0 WHERE user_id = :uid",
                {"salt": salt_hex, "pw_hash": pw_hash_hex, "uid": user_id},
            )
            self._insert_audit(conn, user_id, "password_change", "user", user_id, "allow:first_login_password_changed", {})
        return (True, "allow:first_login_password_changed")

    def set_must_change_password(self, user_id: str, required: bool) -> None:
        """Toggle the first-login password change requirement for a user."""
        with self.connection() as conn:
            conn.execute(
                "UPDATE users SET must_change_password = :req WHERE user_id = :uid",
                {"req": 1 if required else 0, "uid": user_id},
            )

    def clear_all_sessions(self) -> None:
        """Revoke all active web sessions so users must re-authenticate cleanly."""
        with self.connection() as conn:
            conn.execute("DELETE FROM sessions")

    def delete_user_sessions(self, user_id: str) -> None:
        """Revoke all active sessions belonging to one specific user."""
        with self.connection() as conn:
            conn.execute("DELETE FROM sessions WHERE user_id = :uid", {"uid": user_id})

    def admin_create_user(
        self,
        actor: UserPrincipal,
        *,
        user_id: str,
        display_name: str,
        role: Role,
        password: str,
        dept_code: str = "",
        email: str = "",
        job_title: str = "",
        allowed_entities: tuple[str, ...] = (),
        allowed_domains: tuple[str, ...] = (),
        must_change_password: bool = False,
    ) -> tuple[bool, str]:
        """Create a real internal or external user account from the Admin Console."""
        if actor.role not in (Role.SUPER_ADMIN, Role.EXECUTIVE):
            self.log_audit(actor.user_id, "admin_create_user", "user", user_id, "deny:role_not_permitted", {})
            return (False, "deny:role_not_permitted")
        if role == Role.SUPER_ADMIN and actor.role != Role.SUPER_ADMIN:
            self.log_audit(actor.user_id, "admin_create_user", "user", user_id, "deny:super_admin_only", {})
            return (False, "deny:super_admin_only")
        if actor.role != Role.SUPER_ADMIN:
            if "*" in allowed_entities and "*" not in actor.allowed_entities:
                self.log_audit(actor.user_id, "admin_create_user", "user", user_id, "deny:privilege_escalation", {})
                return (False, "deny:privilege_escalation")
            if ("confidential" in allowed_domains or "*" in allowed_domains) and (
                "*" not in actor.allowed_domains and "confidential" not in actor.allowed_domains
            ):
                self.log_audit(actor.user_id, "admin_create_user", "user", user_id, "deny:privilege_escalation", {})
                return (False, "deny:privilege_escalation")

        clean_uid = user_id.strip()
        clean_name = display_name.strip() or clean_uid
        if not _USER_ID_RE.match(clean_uid):
            return (False, "deny:invalid_user_id")
        if len(password) < 8:
            return (False, "deny:password_too_short")

        salt_hex, pw_hash_hex = hash_password(password)
        now_str = utc_iso()
        ins_sql = (
            "INSERT INTO users ("
            "user_id, display_name, role, dept_code, email, job_title, "
            "allowed_entities_json, allowed_domains_json, "
            "is_active, expires_at, password_salt, password_hash, failed_attempts, locked_until, must_change_password, created_at"
            ") VALUES ("
            ":uid, :name, :role, :dept, :email, :job, :entities, :domains, "
            "1, NULL, :salt, :pw_hash, 0, NULL, :must_change_pw, :created_at"
            ")"
        )
        with self.connection() as conn:
            exists = conn.execute("SELECT 1 FROM users WHERE user_id = :uid", {"uid": clean_uid}).fetchone()
            if exists is not None:
                return (False, "deny:user_already_exists")
            conn.execute(
                ins_sql,
                {
                    "uid": clean_uid,
                    "name": clean_name[:80],
                    "role": role.value,
                    "dept": dept_code.strip().lower()[:32],
                    "email": email.strip()[:120],
                    "job": job_title.strip()[:80],
                    "entities": json.dumps(list(allowed_entities), ensure_ascii=False),
                    "domains": json.dumps(list(allowed_domains), ensure_ascii=False),
                    "salt": salt_hex,
                    "pw_hash": pw_hash_hex,
                    "must_change_pw": 1 if must_change_password else 0,
                    "created_at": now_str,
                },
            )
            self._insert_audit(
                conn,
                actor.user_id,
                "admin_create_user",
                "user",
                clean_uid,
                "allow:user_created",
                {"role": role.value, "dept_code": dept_code.strip().lower(), "must_change_password": must_change_password},
            )
        return (True, "allow:user_created")

    def admin_update_user(
        self,
        actor: UserPrincipal,
        *,
        target_user_id: str,
        display_name: str,
        role: Role,
        dept_code: str = "",
        email: str = "",
        job_title: str = "",
        allowed_entities: tuple[str, ...] = (),
        allowed_domains: tuple[str, ...] = (),
        is_active: bool = True,
        reset_password: str | None = None,
        unlock: bool = False,
        must_change_password: bool | None = None,
    ) -> tuple[bool, str]:
        """Update user role/department/scope, unlock lockout, or reset password."""
        if actor.role not in (Role.SUPER_ADMIN, Role.EXECUTIVE):
            self.log_audit(actor.user_id, "admin_update_user", "user", target_user_id, "deny:role_not_permitted", {})
            return (False, "deny:role_not_permitted")

        clean_uid = target_user_id.strip()
        if clean_uid == actor.user_id and not is_active:
            return (False, "deny:cannot_deactivate_self")
        if reset_password is not None and reset_password != "" and len(reset_password) < 8:
            return (False, "deny:password_too_short")

        with self.write_connection() as conn:
            cur_row = conn.execute(
                "SELECT role, password_salt, password_hash, failed_attempts, locked_until, must_change_password FROM users WHERE user_id = :uid",
                {"uid": clean_uid},
            ).fetchone()
            if cur_row is None:
                return (False, "deny:user_not_found")
            cur_role = Role(str(cur_row["role"]))
            if (cur_role == Role.SUPER_ADMIN or role == Role.SUPER_ADMIN) and actor.role != Role.SUPER_ADMIN:
                self._insert_audit(conn, actor.user_id, "admin_update_user", "user", clean_uid, "deny:super_admin_only", {})
                return (False, "deny:super_admin_only")
            if actor.role != Role.SUPER_ADMIN:
                if "*" in allowed_entities and "*" not in actor.allowed_entities:
                    self._insert_audit(conn, actor.user_id, "admin_update_user", "user", clean_uid, "deny:privilege_escalation", {})
                    return (False, "deny:privilege_escalation")
                if ("confidential" in allowed_domains or "*" in allowed_domains) and (
                    "*" not in actor.allowed_domains and "confidential" not in actor.allowed_domains
                ):
                    self._insert_audit(conn, actor.user_id, "admin_update_user", "user", clean_uid, "deny:privilege_escalation", {})
                    return (False, "deny:privilege_escalation")

            salt_hex = str(cur_row["password_salt"])
            pw_hash_hex = str(cur_row["password_hash"])
            if reset_password:
                salt_hex, pw_hash_hex = hash_password(reset_password)

            failed = 0 if (unlock or reset_password) else int(cur_row["failed_attempts"] or 0)
            locked = None if (unlock or reset_password) else cur_row["locked_until"]
            must_chg_val = int(cur_row["must_change_password"] or 0) if must_change_password is None else (1 if must_change_password else 0)

            upd_sql = (
                "UPDATE users SET "
                "display_name = :name, role = :role, dept_code = :dept, email = :email, job_title = :job, "
                "allowed_entities_json = :entities, allowed_domains_json = :domains, "
                "is_active = :is_active, password_salt = :salt, password_hash = :pw_hash, "
                "failed_attempts = :failed, locked_until = :locked, must_change_password = :must_chg "
                "WHERE user_id = :uid"
            )
            conn.execute(
                upd_sql,
                {
                    "name": (display_name.strip() or clean_uid)[:80],
                    "role": role.value,
                    "dept": dept_code.strip().lower()[:32],
                    "email": email.strip()[:120],
                    "job": job_title.strip()[:80],
                    "entities": json.dumps(list(allowed_entities), ensure_ascii=False),
                    "domains": json.dumps(list(allowed_domains), ensure_ascii=False),
                    "is_active": 1 if is_active else 0,
                    "salt": salt_hex,
                    "pw_hash": pw_hash_hex,
                    "failed": failed,
                    "locked": locked,
                    "must_chg": must_chg_val,
                    "uid": clean_uid,
                },
            )
            if reset_password or not is_active:
                conn.execute("DELETE FROM sessions WHERE user_id = :uid", {"uid": clean_uid})
            self._insert_audit(
                conn,
                actor.user_id,
                "admin_update_user",
                "user",
                clean_uid,
                "allow:user_updated",
                {"role": role.value, "is_active": is_active, "unlocked": unlock, "pw_reset": bool(reset_password)},
            )
        return (True, "allow:user_updated")

    def list_invite_tokens(self, limit: int = 20) -> list[dict[str, Any]]:
        """List recent invite token records without exposing full raw hashes."""
        sql = (
            "SELECT substr(token_hash, 1, 12) AS token_prefix, role, "
            "allowed_entities_json, allowed_domains_json, max_uses, used_count, "
            "expires_at, created_by, created_at "
            "FROM invite_tokens ORDER BY created_at DESC LIMIT :limit"
        )
        with self.connection() as conn:
            rows = conn.execute(sql, {"limit": max(1, min(int(limit), 50))}).fetchall()
        return [dict(r) for r in rows]
