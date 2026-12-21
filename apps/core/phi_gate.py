"""PHI/PII 3-Tier Isolation Gate: deterministic HMAC pseudonymization and fail-closed scanning."""

from __future__ import annotations

import hashlib
import hmac
import re

DEFAULT_DROP_COLUMNS: frozenset[str] = frozenset(
    {
        "patient_name",
        "rrn",
        "resident_no",
        "phone",
        "mobile",
        "email",
        "birth_date",
        "diagnosis_name",
        "bank_account",
        "address",
        "passport",
        "license_no",
        "ssn",
        "dob",
        "card_no",
        "환자명",
        "성명",
        "주민번호",
        "주민등록번호",
        "휴대전화",
        "전화번호",
        "연락처",
        "이메일",
        "생년월일",
        "진단명",
        "계좌번호",
        "주소",
        "여권번호",
        "면허번호",
    }
)

DEFAULT_PSEUDO_COLUMNS: frozenset[str] = frozenset(
    {
        "patient_id",
        "chart_no",
        "chart_id",
        "환자번호",
        "차트번호",
        "vendor_contact_id",
    }
)

_RRN_RE = re.compile(r"(?<!\d)(\d{6})[- ]?([1-8]\d{6})(?!\d)")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+82[-.\s]?|0)(?:1[016789]|2|[3-6][1-5])[-.\s]?\d{3,4}[-.\s]?\d{4}(?!\d)"
)
_EMAIL_RE = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9-])")
_CARD_RE = re.compile(r"(?<![A-Za-z0-9_])(?:\d[ -]?){13,19}(?![A-Za-z0-9_])")
_CHART_RE = re.compile(r"(?<![A-Za-z0-9])(?:CHT|MRN|PT)-\d{4,10}(?![A-Za-z0-9])")


def is_valid_korean_rrn(value: str) -> bool:
    """Validate 13-digit Korean RRN (pre-2020 checksum or valid post-2020 calendar date)."""
    digits_only = re.sub(r"\D", "", value)
    if len(digits_only) != 13:
        return False
    if digits_only[6] not in ("1", "2", "3", "4", "5", "6", "7", "8"):
        return False
    month = int(digits_only[2:4])
    day = int(digits_only[4:6])
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return False
    weights = [2, 3, 4, 5, 6, 7, 8, 9, 2, 3, 4, 5]
    total = sum(int(digits_only[i]) * weights[i] for i in range(12))
    check = (11 - (total % 11)) % 10
    if digits_only[6] in ("5", "6", "7", "8"):
        check = (check + 2) % 10
    return check == int(digits_only[12])


def is_valid_luhn_card(value: str) -> bool:
    """Validate 13-19 digit payment card number using Luhn checksum."""
    digits = re.sub(r"\D", "", value)
    if not (13 <= len(digits) <= 19):
        return False
    total = 0
    reverse_digits = digits[::-1]
    for idx, ch in enumerate(reverse_digits):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def scan_text_for_phi(text: str) -> list[dict[str, str]]:
    """Detect PHI patterns in arbitrary text without returning raw sensitive values in findings."""
    findings: list[dict[str, str]] = []
    for match in _RRN_RE.finditer(text):
        raw = match.group(1) + match.group(2)
        if is_valid_korean_rrn(raw):
            findings.append({"kind": "korean_rrn", "span": f"{match.start()}:{match.end()}"})

    for match in _PHONE_RE.finditer(text):
        findings.append({"kind": "kr_mobile_phone", "span": f"{match.start()}:{match.end()}"})

    for match in _EMAIL_RE.finditer(text):
        findings.append({"kind": "email", "span": f"{match.start()}:{match.end()}"})

    for match in _CARD_RE.finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and is_valid_luhn_card(digits):
            findings.append({"kind": "card_luhn", "span": f"{match.start()}:{match.end()}"})

    for match in _CHART_RE.finditer(text):
        findings.append({"kind": "chart_number", "span": f"{match.start()}:{match.end()}"})

    return findings


def _redact_inline_phi(text: str) -> tuple[str, list[str]]:
    """Replace inline PHI occurrences with [REDACTED_PHI] and return finding kinds."""
    kinds: list[str] = []
    out = text

    def _rrn_sub(match: re.Match[str]) -> str:
        raw = match.group(1) + match.group(2)
        if is_valid_korean_rrn(raw):
            kinds.append("korean_rrn")
            return "[REDACTED_PHI]"
        return match.group(0)

    out = _RRN_RE.sub(_rrn_sub, out)

    if _PHONE_RE.search(out):
        kinds.append("kr_mobile_phone")
        out = _PHONE_RE.sub("[REDACTED_PHI]", out)

    if _EMAIL_RE.search(out):
        kinds.append("email")
        out = _EMAIL_RE.sub("[REDACTED_PHI]", out)

    def _card_sub(match: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and is_valid_luhn_card(digits):
            kinds.append("card_luhn")
            return "[REDACTED_PHI]"
        return match.group(0)

    out = _CARD_RE.sub(_card_sub, out)

    if _CHART_RE.search(out):
        kinds.append("chart_number")
        out = _CHART_RE.sub("[REDACTED_PHI]", out)

    return out, kinds


def pseudonymize_id(raw_id: str, salt: bytes) -> str:
    """Create deterministic join-safe pseudonym token (pt_<16hex>) using HMAC-SHA256."""
    if not salt or len(salt) < 16:
        raise ValueError("PHI salt must be at least 16 bytes")
    digest = hmac.new(salt, raw_id.strip().encode("utf-8"), hashlib.sha256).hexdigest()
    return f"pt_{digest[:16]}"


def sanitize_record_for_silver(
    row: dict[str, object],
    salt: bytes,
    drop_columns: set[str] | None = None,
    pseudo_columns: set[str] | None = None,
) -> tuple[dict[str, object], list[str]]:
    """Strip direct PII columns, pseudonymize join keys, and redact inline PHI strings."""
    drops = {c.lower() for c in DEFAULT_DROP_COLUMNS}
    if drop_columns:
        drops.update(c.lower() for c in drop_columns)

    pseudos = {c.lower() for c in DEFAULT_PSEUDO_COLUMNS}
    if pseudo_columns:
        pseudos.update(c.lower() for c in pseudo_columns)

    clean: dict[str, object] = {}
    events: list[str] = []

    for key, val in row.items():
        low_key = key.lower()
        if low_key in drops:
            events.append(f"dropped:{key}")
            continue

        if low_key in pseudos:
            target_key = "patient_token" if low_key in ("patient_id", "chart_no", "환자번호", "차트번호") else f"{key}_token"
            if val is not None and str(val).strip() != "":
                clean[target_key] = pseudonymize_id(str(val), salt)
                events.append(f"pseudonymized:{key}")
            else:
                clean[target_key] = ""
            continue

        if isinstance(val, str):
            redacted, inline_kinds = _redact_inline_phi(val)
            clean[key] = redacted
            for k in inline_kinds:
                events.append(f"redacted_inline:{key}:{k}")
        elif isinstance(val, dict):
            nested_clean, nested_events = sanitize_record_for_silver(val, salt, drop_columns, pseudo_columns)
            clean[key] = nested_clean
            events.extend(f"{key}.{ev}" for ev in nested_events)
        elif isinstance(val, list):
            out_list: list[object] = []
            for item in val:
                if isinstance(item, str):
                    r_str, r_kinds = _redact_inline_phi(item)
                    out_list.append(r_str)
                    events.extend(f"redacted_inline:{key}:{k}" for k in r_kinds)
                elif isinstance(item, dict):
                    nc, ne = sanitize_record_for_silver(item, salt, drop_columns, pseudo_columns)
                    out_list.append(nc)
                    events.extend(f"{key}.{ev}" for ev in ne)
                else:
                    out_list.append(item)
            clean[key] = out_list
        else:
            clean[key] = val

    return clean, events
