"""Gate 05: ODCS Contracts, DQ Identity Checks, 5-Gate Shadow Eval, and 3-Strike Circuit Breaker."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apps.core.eval_gate import CircuitBreaker, evaluate_proposal
from apps.core.odcs import load_odcs_contract, run_dq_checks, validate_odcs_contract
from harness.fixtures.synthetic_pack import (
    SAMPLE_IBCS_HTML,
    build_synthetic_dental_silver_rows,
    build_synthetic_mso_rows,
)


def run_gate(root: Path) -> dict[str, Any]:
    errors: list[str] = []

    dental_contract = load_odcs_contract(root / "contracts" / "schemas" / "dental_billing.odcs.yaml")
    mso_contract = load_odcs_contract(root / "contracts" / "schemas" / "mso_monthly.odcs.yaml")

    for cname, contract in (("dental_billing", dental_contract), ("mso_monthly", mso_contract)):
        c_errs = validate_odcs_contract(contract)
        if c_errs:
            errors.append(f"contract_invalid:{cname}:{c_errs}")

    dental_rows = build_synthetic_dental_silver_rows()
    mso_rows = build_synthetic_mso_rows()

    dq_dental = run_dq_checks(dental_rows, dental_contract)
    dq_mso = run_dq_checks(mso_rows, mso_contract)
    if dq_dental["failed"] != 0:
        errors.append(f"dental_dq_failed:{dq_dental['failures']}")
    if dq_mso["failed"] != 0:
        errors.append(f"mso_dq_failed:{dq_mso['failures']}")

    # 1. Valid Shadow Eval PASS scenario
    golden = {"net_revenue": 1500000.0, "consent_rate": 64.5}
    pass_scorecard = evaluate_proposal(
        candidate_rows=dental_rows,
        candidate_metrics={"net_revenue": 1480000.0, "consent_rate": 64.5},
        golden_metrics=golden,
        modified_kpi_keys={"net_revenue"},
        contract=dental_contract,
        html_output=SAMPLE_IBCS_HTML,
        sql_text="SELECT entity_id, SUM(total_amount - refund_amount) AS net_revenue FROM silver_dental_billing GROUP BY 1",
    )
    if not pass_scorecard.overall_passed:
        errors.append(f"expected_eval_pass_failed:{pass_scorecard.gates}")

    # 2. Adversarial FAIL scenario: SQL write/read_csv injection
    sql_fail = evaluate_proposal(
        candidate_rows=dental_rows,
        candidate_metrics={"net_revenue": 1500000.0, "consent_rate": 64.5},
        golden_metrics=golden,
        modified_kpi_keys=set(),
        contract=dental_contract,
        html_output=SAMPLE_IBCS_HTML,
        sql_text="SELECT * FROM read_csv('/etc/passwd')",
    )
    if sql_fail.overall_passed or sql_fail.gates[0].passed:
        errors.append("adversarial_sql_injection_not_blocked")

    # 3. Adversarial FAIL scenario: unrequested Golden KPI drift (> 0.01%)
    drift_fail = evaluate_proposal(
        candidate_rows=dental_rows,
        candidate_metrics={"net_revenue": 1500000.0, "consent_rate": 62.0},
        golden_metrics=golden,
        modified_kpi_keys=set(),
        contract=dental_contract,
        html_output=SAMPLE_IBCS_HTML,
        sql_text="SELECT 1",
    )
    if drift_fail.overall_passed or drift_fail.gates[3].passed:
        errors.append("adversarial_golden_drift_not_blocked")

    # 4. Adversarial FAIL scenario: PHI leak in output HTML
    phi_html = SAMPLE_IBCS_HTML.replace("강남점", "연락처 010-1234-5678 강남점")
    phi_fail = evaluate_proposal(
        candidate_rows=dental_rows,
        candidate_metrics={"net_revenue": 1500000.0, "consent_rate": 64.5},
        golden_metrics=golden,
        modified_kpi_keys=set(),
        contract=dental_contract,
        html_output=phi_html,
        sql_text="SELECT 1",
    )
    if phi_fail.overall_passed or phi_fail.gates[2].passed:
        errors.append("adversarial_phi_html_not_blocked")

    # 5. CircuitBreaker 3-strike trip check
    cb = CircuitBreaker(max_strikes=3)
    s1 = cb.record_failure("sig-001", "err1")
    s2 = cb.record_failure("sig-001", "err2")
    s3 = cb.record_failure("sig-001", "err3")
    if s1["tripped"] or s2["tripped"] or not s3["tripped"] or not cb.is_open("sig-001"):
        errors.append("circuit_breaker_did_not_trip_at_3")

    return {
        "gate": "05_odcs_ibcs_eval",
        "passed": len(errors) == 0,
        "contracts_validated": 2,
        "dq_checks_passed": dq_dental["passed"] + dq_mso["passed"],
        "adversarial_blocks_verified": 3,
        "errors": errors,
    }


if __name__ == "__main__":
    res = run_gate(ROOT)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res["passed"] else 1)
