"""Self-Evolution 5-Gate Shadow Eval Scorecard and 3-Strike Circuit Breaker."""

from __future__ import annotations

import html
import json
import math
import re
from dataclasses import dataclass, field
from typing import Any

from apps.core.odcs import run_dq_checks
from apps.core.phi_gate import scan_text_for_phi

_FORBIDDEN_SQL_RE = re.compile(
    r"\b(DROP|DELETE|UPDATE|INSERT|ALTER|TRUNCATE|ATTACH|DETACH|COPY|PRAGMA|CREATE|REPLACE|"
    r"READ_CSV\w*|READ_JSON\w*|READ_PARQUET\w*|READ_TEXT\w*|GLOB|SNIFF_CSV|SQLITE_SCAN|POSTGRES_SCAN|"
    r"HTTPFS|LOAD|INSTALL|EXPORT|CALL|EXECUTE|PREPARE|GETENV|CURRENT_SETTING|SET_CONFIG|SUMMARIZE)\b",
    re.IGNORECASE,
)
_FILE_OR_URL_LITERAL_RE = re.compile(
    r"\b(?:FROM|JOIN)\s+['\"](?:/|[a-zA-Z]:\\|https?://|file://|s3://)",
    re.IGNORECASE,
)
_UNSAFE_HTML_RE = re.compile(
    r"(<script\b|<iframe\b|<object\b|<embed\b|<svg\b|<style\b|\bsrcdoc\s*=|\bon[a-z]+\s*=|"
    r"innerHTML|outerHTML|document\.write\s*\(|\beval\s*\(|\bFunction\s*\(|"
    r"expression\s*\(|javascript:|data\s*:\s*text/html)",
    re.IGNORECASE,
)
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_FORBIDDEN_TEXT_RE = re.compile(r"(?<![A-Za-z0-9_])(NaN|Infinity|undefined)(?![A-Za-z0-9_])")


@dataclass
class CircuitBreaker:
    """Halts self-evolution auto-repair after max_strikes consecutive failures per key."""

    max_strikes: int = 3
    strikes: dict[str, int] = field(default_factory=dict)

    def record_failure(self, key: str, reason: str) -> dict[str, Any]:
        count = self.strikes.get(key, 0) + 1
        self.strikes[key] = count
        tripped = count >= self.max_strikes
        return {
            "key": key,
            "strikes": count,
            "max_strikes": self.max_strikes,
            "tripped": tripped,
            "reason": reason,
        }

    def record_success(self, key: str) -> None:
        self.strikes[key] = 0

    def is_open(self, key: str) -> bool:
        return self.strikes.get(key, 0) >= self.max_strikes


@dataclass(frozen=True)
class GateResult:
    gate: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class EvalScorecard:
    overall_passed: bool
    gates: tuple[GateResult, ...]
    golden_deltas: dict[str, float]


def _strip_sql_comments(sql_text: str) -> str:
    no_block = re.sub(r"/\*[\s\S]*?\*/", " ", sql_text)
    return re.sub(r"--[^\n]*", " ", no_block).strip()


def _check_g1_sql(sql_text: str) -> GateResult:
    stripped = _strip_sql_comments(sql_text)
    if not stripped:
        return GateResult("G1_sql_safety", False, "empty_sql")
    # Block stacked statements (allow optional single trailing semicolon)
    body = stripped[:-1].strip() if stripped.endswith(";") else stripped
    if ";" in body:
        return GateResult("G1_sql_safety", False, "multiple_sql_statements_forbidden")
    upper = body.upper()
    if not (upper.startswith("SELECT") or upper.startswith("WITH")):
        return GateResult("G1_sql_safety", False, "sql_must_start_with_select_or_with")
    bad = _FORBIDDEN_SQL_RE.search(body)
    if bad:
        return GateResult("G1_sql_safety", False, f"forbidden_sql_keyword:{bad.group(1)}")
    if _FILE_OR_URL_LITERAL_RE.search(body):
        return GateResult("G1_sql_safety", False, "forbidden_external_sql_source")
    return GateResult("G1_sql_safety", True, "read_only_sql_ok")


def _check_g2_dq(candidate_rows: list[dict[str, Any]], contract: dict[str, Any]) -> GateResult:
    dq = run_dq_checks(candidate_rows, contract)
    if dq["failed"] > 0:
        return GateResult(
            "G2_odcs_dq",
            False,
            f"dq_failed:{dq['failed']}:sample={dq['failures'][:3]}",
        )
    return GateResult("G2_odcs_dq", True, f"dq_passed:{dq['passed']}")


def _check_g3_phi_security(
    candidate_rows: list[dict[str, Any]],
    html_output: str,
) -> GateResult:
    serialized_rows = json.dumps(candidate_rows, ensure_ascii=False, default=str)
    phi_hits = scan_text_for_phi(serialized_rows) + scan_text_for_phi(html_output)
    if phi_hits:
        return GateResult("G3_phi_security", False, f"phi_detected:{len(phi_hits)}")
    decoded_html = html.unescape(html_output)
    unsafe_html = _UNSAFE_HTML_RE.search(decoded_html) or _UNSAFE_HTML_RE.search(html_output)
    if unsafe_html:
        return GateResult("G3_phi_security", False, f"unsafe_html:{unsafe_html.group(1)}")
    return GateResult("G3_phi_security", True, "phi_0_and_safe_html")


def _check_g4_golden(
    candidate_metrics: dict[str, float],
    golden_metrics: dict[str, float],
    modified_kpi_keys: set[str],
    tolerance: float = 0.0001,
) -> tuple[GateResult, dict[str, float]]:
    deltas: dict[str, float] = {}
    drift_errors: list[str] = []
    for kpi, expected in golden_metrics.items():
        if kpi not in candidate_metrics:
            drift_errors.append(f"missing_kpi:{kpi}")
            continue
        try:
            actual = float(candidate_metrics[kpi])
            expected_f = float(expected)
        except (TypeError, ValueError):
            drift_errors.append(f"non_numeric_kpi:{kpi}")
            continue
        if not math.isfinite(actual) or not math.isfinite(expected_f):
            drift_errors.append(f"non_finite_kpi:{kpi}")
            continue
        base = abs(expected_f) if abs(expected_f) > 1e-9 else 1.0
        rel_delta = abs(actual - expected_f) / base
        deltas[kpi] = round(rel_delta, 6)
        if kpi not in modified_kpi_keys and rel_delta > tolerance:
            drift_errors.append(f"unrequested_drift:{kpi}:{rel_delta:.6f}")

    if drift_errors:
        return GateResult("G4_golden_regression", False, ",".join(drift_errors)), deltas
    return GateResult("G4_golden_regression", True, "golden_regression_ok"), deltas


def _check_g5_ibcs(html_output: str) -> GateResult:
    cleaned = _HTML_COMMENT_RE.sub("", html_output)
    bad_val = _FORBIDDEN_TEXT_RE.search(cleaned)
    if bad_val:
        return GateResult("G5_ibcs_output", False, f"invalid_number_token:{bad_val.group(1)}")
    required_markers = ("data-ibcs-period", "data-ibcs-unit", "data-ibcs-variance")
    missing = [m for m in required_markers if not re.search(rf'\b{re.escape(m)}\s*=\s*["\'][^"\']+["\']', cleaned)]
    if missing:
        return GateResult("G5_ibcs_output", False, f"missing_ibcs_markers:{missing}")
    return GateResult("G5_ibcs_output", True, "ibcs_markers_ok")


def evaluate_proposal(
    *,
    candidate_rows: list[dict[str, Any]],
    candidate_metrics: dict[str, float],
    golden_metrics: dict[str, float],
    modified_kpi_keys: set[str],
    contract: dict[str, Any],
    html_output: str,
    sql_text: str,
) -> EvalScorecard:
    """Run deterministic 5-Gate Shadow Eval before any self-evolution proposal can enter HITL."""
    g1 = _check_g1_sql(sql_text)
    g2 = _check_g2_dq(candidate_rows, contract)
    g3 = _check_g3_phi_security(candidate_rows, html_output)
    g4, deltas = _check_g4_golden(candidate_metrics, golden_metrics, modified_kpi_keys)
    g5 = _check_g5_ibcs(html_output)

    gates = (g1, g2, g3, g4, g5)
    return EvalScorecard(
        overall_passed=all(g.passed for g in gates),
        gates=gates,
        golden_deltas=deltas,
    )
