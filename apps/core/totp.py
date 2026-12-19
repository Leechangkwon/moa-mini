"""RFC 6238 TOTP with strict monotonic single-use step anti-replay (ASVS-02)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
from datetime import datetime, timezone
from urllib.parse import quote

TOTP_PERIOD_SECONDS = 30
TOTP_DIGITS = 6


def generate_totp_secret() -> str:
    """Generate a 160-bit Base32 secret without padding."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _normalize_step(now: datetime | None = None) -> int:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return int(current.timestamp()) // TOTP_PERIOD_SECONDS


def compute_totp_code(
    secret_b32: str,
    *,
    step: int | None = None,
    now: datetime | None = None,
) -> str:
    """Compute a 6-digit RFC 6238 TOTP code for a given 30-second time step."""
    padded = secret_b32.strip().upper()
    rem = len(padded) % 8
    if rem:
        padded += "=" * (8 - rem)
    key = base64.b32decode(padded, casefold=True)
    counter = step if step is not None else _normalize_step(now)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{code_int % (10**TOTP_DIGITS):0{TOTP_DIGITS}d}"


def verify_totp_code(
    secret_b32: str,
    code: str,
    *,
    last_used_step: int = -1,
    now: datetime | None = None,
    window: int = 1,
) -> tuple[bool, int]:
    """Verify TOTP code with strict monotonic step check (rejects replay on same/older step)."""
    clean_code = code.strip()
    if len(clean_code) != TOTP_DIGITS or not clean_code.isdigit():
        return (False, last_used_step)

    current_step = _normalize_step(now)
    for offset in range(-window, window + 1):
        candidate_step = current_step + offset
        if candidate_step < 0 or candidate_step <= last_used_step:
            continue
        expected = compute_totp_code(secret_b32, step=candidate_step)
        if hmac.compare_digest(clean_code, expected):
            return (True, candidate_step)
    return (False, last_used_step)


def build_otpauth_uri(
    secret_b32: str,
    account_name: str,
    issuer: str = "MOA-Mini",
) -> str:
    """Build standard otpauth:// URI for authenticator QR/manual enrollment."""
    label = quote(f"{issuer}:{account_name}")
    iss = quote(issuer)
    return f"otpauth://totp/{label}?secret={secret_b32}&issuer={iss}&digits={TOTP_DIGITS}&period={TOTP_PERIOD_SECONDS}"
