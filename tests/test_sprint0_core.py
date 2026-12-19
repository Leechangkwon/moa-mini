"""Deterministic Sprint 0 unit & security boundary tests."""

from __future__ import annotations

import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from apps.core.authz import (
    ResourceContext,
    Role,
    Sensitivity,
    UserPrincipal,
    build_visible_where_clause,
    decide_access,
    decide_jandi_topic_output,
)
from apps.core.eval_gate import CircuitBreaker, evaluate_proposal
from apps.core.odcs import (
    REQUIRED_GLOBAL_COLUMNS,
    load_odcs_contract,
    run_dq_checks,
    validate_odcs_contract,
)
from apps.core.paths import AppPaths, nfc_name, safe_join
from apps.core.phi_gate import (
    is_valid_korean_rrn,
    is_valid_luhn_card,
    pseudonymize_id,
    sanitize_record_for_silver,
    scan_text_for_phi,
)
from harness.fixtures.synthetic_pack import (
    SAMPLE_IBCS_HTML,
    build_synthetic_dental_silver_rows,
    build_synthetic_mso_rows,
    build_synthetic_phi_records,
)

MOA_MINI_ROOT = Path(__file__).resolve().parents[1]


def test_paths_nfc_normalization_and_traversal_guards(tmp_path: Path) -> None:
    nfd = unicodedata.normalize("NFD", "강남점_매출보고서.xlsx")
    nfc = nfc_name(nfd)
    assert nfc == unicodedata.normalize("NFC", "강남점_매출보고서.xlsx")
    assert nfc != nfd

    joined = safe_join(tmp_path, f"bronze/{nfd}")
    assert joined.parent == (tmp_path / "bronze").resolve()
    assert joined.name == nfc

    for bad in ("../secret.txt", "/etc/passwd", "C:\\Windows\\win.ini", "a/../../b", "x\x00y"):
        with pytest.raises(ValueError):
            safe_join(tmp_path, bad)

    paths = AppPaths.from_env({"MOA_DATA_ROOT": str(tmp_path)})
    assert paths.bronze_dir == tmp_path.resolve() / "archive" / "bronze"
    assert paths.config_dir == tmp_path.resolve() / "config"


def test_authz_matrix_boundaries_and_topic_ceiling() -> None:
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    exec_fresh = UserPrincipal("u_exec", Role.EXECUTIVE, reauth_fresh=True)
    exec_stale = UserPrincipal("u_exec", Role.EXECUTIVE, reauth_fresh=False)
    clinic_gn = UserPrincipal("u_gn", Role.CLINIC_LEAD, allowed_entities=frozenset({"KR_TU_GANGNAM"}))
    investor = UserPrincipal("u_inv", Role.INVESTOR, expires_at=now + timedelta(days=3))
    expired_inv = UserPrincipal("u_inv2", Role.INVESTOR, expires_at=now - timedelta(seconds=1))

    l0 = ResourceContext(Sensitivity.L0_BRONZE_PHI, entity_id="KR_TU_GANGNAM")
    l1 = ResourceContext(Sensitivity.L1_CONFIDENTIAL, entity_id="KR_MSO_HQ")
    l2_gn = ResourceContext(Sensitivity.L2_ENTITY_RESTRICTED, entity_id="KR_TU_GANGNAM", domain="dental")
    l2_jp = ResourceContext(Sensitivity.L2_ENTITY_RESTRICTED, entity_id="JP_TOKYO_01", domain="dental")
    l4_locked = ResourceContext(Sensitivity.L4_IR_PUBLISHED, is_locked=True, is_ir_published=True)
    l4_unlocked = ResourceContext(Sensitivity.L4_IR_PUBLISHED, is_locked=False, is_ir_published=True)

    assert not decide_access(exec_fresh, l0, "read", now).allowed
    assert decide_access(exec_fresh, l1, "read", now).allowed
    assert not decide_access(exec_stale, l1, "read", now).allowed
    assert decide_access(clinic_gn, l2_gn, "read", now).allowed
    assert not decide_access(clinic_gn, l2_jp, "read", now).allowed
    assert decide_access(investor, l4_locked, "read", now).allowed
    assert not decide_access(investor, l4_unlocked, "read", now).allowed
    assert not decide_access(expired_inv, l4_locked, "read", now).allowed

    # JANDI Topic Ceiling: L1 item inside L3 shared topic must only allow link notice
    topic_res = decide_jandi_topic_output(exec_fresh, l1, Sensitivity.L3_INTERNAL, now)
    assert not topic_res.allowed
    assert topic_res.code == "topic_ceiling_exceeded_link_only"

    where_sql, params = build_visible_where_clause(clinic_gn)
    assert "sensitivity <> :bronze_phi" in where_sql
    assert params["bronze_phi"] == Sensitivity.L0_BRONZE_PHI.value
    assert "KR_TU_GANGNAM" not in where_sql


def test_phi_gate_sanitizes_500_synthetic_records() -> None:
    salt = b"unit-test-phi-salt-32-bytes-0001"
    rows = build_synthetic_phi_records(500)
    assert is_valid_korean_rrn(rows[0]["rrn"])
    assert is_valid_luhn_card("4000-0010-0000-0015") or is_valid_luhn_card(rows[0]["memo"].split("카드 ")[1].split(" ")[0])

    for row in rows[:50]:
        clean, events = sanitize_record_for_silver(row, salt)
        assert "patient_name" not in clean
        assert "rrn" not in clean
        assert clean["patient_token"].startswith("pt_")
        assert "[REDACTED_PHI]" in str(clean["memo"])
        assert events
        assert scan_text_for_phi(str(clean)) == []

    assert pseudonymize_id("CHT-10001", salt) == pseudonymize_id("CHT-10001", salt)


def test_odcs_contracts_and_safe_dq_runner() -> None:
    dental_contract = load_odcs_contract(MOA_MINI_ROOT / "contracts" / "schemas" / "dental_billing.odcs.yaml")
    mso_contract = load_odcs_contract(MOA_MINI_ROOT / "contracts" / "schemas" / "mso_monthly.odcs.yaml")

    assert validate_odcs_contract(dental_contract) == []
    assert validate_odcs_contract(mso_contract) == []
    assert len(REQUIRED_GLOBAL_COLUMNS) == 7

    dental_rows = build_synthetic_dental_silver_rows()
    mso_rows = build_synthetic_mso_rows()
    assert run_dq_checks(dental_rows, dental_contract)["failed"] == 0
    assert run_dq_checks(mso_rows, mso_contract)["failed"] == 0

    broken = [dict(dental_rows[0], total_amount=999999.0)]
    dq_fail = run_dq_checks(broken, dental_contract)
    assert dq_fail["failed"] >= 1
    assert any("formula_mismatch:billing_total_identity" in f for f in dq_fail["failures"])


def test_eval_gate_and_circuit_breaker() -> None:
    dental_contract = load_odcs_contract(MOA_MINI_ROOT / "contracts" / "schemas" / "dental_billing.odcs.yaml")
    dental_rows = build_synthetic_dental_silver_rows()

    ok_card = evaluate_proposal(
        candidate_rows=dental_rows,
        candidate_metrics={"net_revenue": 1400000.0, "consent_rate": 65.0},
        golden_metrics={"net_revenue": 1500000.0, "consent_rate": 65.0},
        modified_kpi_keys={"net_revenue"},
        contract=dental_contract,
        html_output=SAMPLE_IBCS_HTML,
        sql_text="WITH base AS (SELECT 1) SELECT * FROM base",
    )
    assert ok_card.overall_passed

    bad_card = evaluate_proposal(
        candidate_rows=dental_rows,
        candidate_metrics={"net_revenue": 1500000.0, "consent_rate": 61.0},
        golden_metrics={"net_revenue": 1500000.0, "consent_rate": 65.0},
        modified_kpi_keys=set(),
        contract=dental_contract,
        html_output=SAMPLE_IBCS_HTML.replace("1,500,000원", "NaN원"),
        sql_text="DROP TABLE silver_dental_billing",
    )
    assert not bad_card.overall_passed
    assert not bad_card.gates[0].passed  # G1 SQL safety
    assert not bad_card.gates[3].passed  # G4 Golden regression
    assert not bad_card.gates[4].passed  # G5 IBCS NaN check

    cb = CircuitBreaker(max_strikes=3)
    assert not cb.record_failure("k1", "f1")["tripped"]
    assert not cb.record_failure("k1", "f2")["tripped"]
    assert cb.record_failure("k1", "f3")["tripped"]
    assert cb.is_open("k1")
