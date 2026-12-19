"""Self-Evolution 5-Gate Shadow Eval Scorecard and 3-Strike Circuit Breaker."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from apps.core.odcs import run_dq_checks
from apps.core.phi_gate import scan_text_for_phi

_FORBIDDEN_SQL_RE = re.compile(
    r"\b(DROP|DELETE|UPDATE|INSERT|ALTER|TRUNCATE|ATTACH|DETACH|COPY|PRAGMA|CREATE|REPLACE|READ_CSV|READ_PARQUET|HTTPFS|LOAD|INSTALL)\b",
    re.IGNORECASE,
)
_UNSAFE_HTML_RE = re.compile(
    r"(<script\b|on[a-z]+\s*=|innerHTML|outerHTML|document\.write\s*\(|javascript:)",
    re.IGNORECASE,
)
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


def _check_g1_sql(sql_text: str) -> GateResult:
    stripped = sql_text.strip()
    if not stripped:
        return GateResult("G1_sql_safety", False, "empty_sql")
    upper = stripped.upper()
    if not (upper.startswith("SELECT") or upper.startswith("WITH")):
        return GateResult("G1_sql_safety", False, "sql_must_start_with_select_or_with")
    bad = _FORBIDDEN_SQL_RE.search(stripped)
    if bad:
        return GateResult("G1_sql_safety", False, f"forbidden_sql_keyword:{bad.group(1)}")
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
    unsafe_html = _UNSAFE_HTML_RE.search(html_output)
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
        actual = float(candidate_metrics[kpi])
        base = abs(float(expected)) if abs(float(expected)) > 1e-9 else 1.0
        rel_delta = abs(actual - float(expected)) / base
        deltas[kpi] = round(rel_delta, 6)
        if kpi not in modified_kpi_keys and rel_delta > tolerance:
            drift_errors.append(f"unrequested_drift:{kpi}:{rel_delta:.6f}")

    if drift_errors:
        return GateResult("G4_golden_regression", False, ",".join(drift_errors)), deltas
    return GateResult("G4_golden_regression", True, "golden_regression_ok"), deltas


def _check_g5_ibcs(html_output: str) -> GateResult:
    bad_val = _FORBIDDEN_TEXT_RE.search(html_output)
    if bad_val:
        return GateResult("G5_ibcs_output", False, f"invalid_number_token:{bad_val.group(1)}")
    required_markers = ("data-ibcs-period", "data-ibcs-unit", "data-ibcs-variance")
    missing = [m for m in required_markers if m not in html_output]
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
