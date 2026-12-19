"""Gate 04: 7-Role x 5-Sensitivity x Multi-Entity x JANDI Topic Ceiling Matrix Attack Gate."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apps.core.authz import (
    ResourceContext,
    Role,
    Sensitivity,
    UserPrincipal,
    build_visible_where_clause,
    decide_access,
    decide_jandi_topic_output,
)


def run_gate(root: Path) -> dict[str, Any]:
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    errors: list[str] = []

    super_admin_fresh = UserPrincipal("u_sa", Role.SUPER_ADMIN, reauth_fresh=True)
    super_admin_stale = UserPrincipal("u_sa", Role.SUPER_ADMIN, reauth_fresh=False)
    exec_fresh = UserPrincipal("u_ex", Role.EXECUTIVE, reauth_fresh=True)
    exec_stale = UserPrincipal("u_ex", Role.EXECUTIVE, reauth_fresh=False)
    clinic_gn = UserPrincipal("u_gn", Role.CLINIC_LEAD, allowed_entities=frozenset({"KR_TU_GANGNAM"}))
    hq_mkt = UserPrincipal(
        "u_mkt",
        Role.HQ_MANAGER,
        allowed_entities=frozenset({"*"}),
        allowed_domains=frozenset({"marketing"}),
    )
    hq_fin_conf = UserPrincipal(
        "u_fin",
        Role.HQ_MANAGER,
        allowed_entities=frozenset({"*"}),
        allowed_domains=frozenset({"finance", "confidential"}),
        reauth_fresh=True,
    )
    staff_gn = UserPrincipal(
        "u_stf",
        Role.STAFF,
        allowed_entities=frozenset({"KR_TU_GANGNAM"}),
        allowed_domains=frozenset({"dental"}),
    )
    inv_active = UserPrincipal("u_inv", Role.INVESTOR, expires_at=now + timedelta(days=7))
    inv_expired = UserPrincipal("u_inv_exp", Role.INVESTOR, expires_at=now - timedelta(minutes=1))
    inv_inactive = UserPrincipal("u_inv_off", Role.INVESTOR, is_active=False)
    partner = UserPrincipal("u_prt", Role.EXTERNAL_PARTNER)

    res_bronze = ResourceContext(Sensitivity.L0_BRONZE_PHI, entity_id="KR_TU_GANGNAM", domain="dental")
    res_l1_conf = ResourceContext(Sensitivity.L1_CONFIDENTIAL, entity_id="KR_MSO_HQ", domain="finance")
    res_l2_gn = ResourceContext(Sensitivity.L2_ENTITY_RESTRICTED, entity_id="KR_TU_GANGNAM", domain="dental")
    res_l2_jp = ResourceContext(Sensitivity.L2_ENTITY_RESTRICTED, entity_id="JP_TOKYO_01", domain="dental")
    res_l2_fin = ResourceContext(Sensitivity.L2_ENTITY_RESTRICTED, entity_id="KR_TU_GANGNAM", domain="finance")
    res_l3_int = ResourceContext(Sensitivity.L3_INTERNAL, domain="sop")
    res_l4_ir_locked = ResourceContext(
        Sensitivity.L4_IR_PUBLISHED, is_locked=True, is_ir_published=True
    )
    res_l4_ir_unlocked = ResourceContext(
        Sensitivity.L4_IR_PUBLISHED, is_locked=False, is_ir_published=True
    )
    res_partner_ok = ResourceContext(
        Sensitivity.L2_ENTITY_RESTRICTED,
        entity_id="JP_TOKYO_01",
        granted_user_ids=frozenset({"u_prt"}),
    )
    res_partner_l1 = ResourceContext(
        Sensitivity.L1_CONFIDENTIAL,
        granted_user_ids=frozenset({"u_prt"}),
    )

    cases: list[tuple[str, bool]] = [
        # L0 Bronze PHI blocked for EVERYONE
        ("sa_bronze", decide_access(super_admin_fresh, res_bronze, "read", now).allowed is False),
        ("exec_bronze", decide_access(exec_fresh, res_bronze, "read", now).allowed is False),
        ("clinic_bronze", decide_access(clinic_gn, res_bronze, "read", now).allowed is False),
        ("staff_bronze", decide_access(staff_gn, res_bronze, "read", now).allowed is False),
        ("inv_bronze", decide_access(inv_active, res_bronze, "read", now).allowed is False),
        # L1 Confidential requires sudo reauth & permitted role
        ("sa_l1_fresh", decide_access(super_admin_fresh, res_l1_conf, "read", now).allowed is True),
        ("sa_l1_stale", decide_access(super_admin_stale, res_l1_conf, "read", now).allowed is False),
        ("exec_l1_fresh", decide_access(exec_fresh, res_l1_conf, "read", now).allowed is True),
        ("exec_l1_stale", decide_access(exec_stale, res_l1_conf, "read", now).allowed is False),
        ("hq_fin_l1", decide_access(hq_fin_conf, res_l1_conf, "read", now).allowed is True),
        ("hq_mkt_l1", decide_access(hq_mkt, res_l1_conf, "read", now).allowed is False),
        ("clinic_l1", decide_access(clinic_gn, res_l1_conf, "read", now).allowed is False),
        ("staff_l1", decide_access(staff_gn, res_l1_conf, "read", now).allowed is False),
        ("inv_l1", decide_access(inv_active, res_l1_conf, "read", now).allowed is False),
        # Multi-entity & domain isolation
        ("clinic_gn_own", decide_access(clinic_gn, res_l2_gn, "read", now).allowed is True),
        ("clinic_gn_jp_deny", decide_access(clinic_gn, res_l2_jp, "read", now).allowed is False),
        ("clinic_gn_l3", decide_access(clinic_gn, res_l3_int, "read", now).allowed is True),
        ("clinic_gn_ir_deny", decide_access(clinic_gn, res_l4_ir_locked, "read", now).allowed is False),
        ("hq_mkt_fin_deny", decide_access(hq_mkt, res_l2_fin, "read", now).allowed is False),
        ("hq_fin_l2_ok", decide_access(hq_fin_conf, res_l2_fin, "read", now).allowed is True),
        ("staff_gn_dental", decide_access(staff_gn, res_l2_gn, "read", now).allowed is True),
        ("staff_gn_fin_deny", decide_access(staff_gn, res_l2_fin, "read", now).allowed is False),
        ("staff_jp_deny", decide_access(staff_gn, res_l2_jp, "read", now).allowed is False),
        ("staff_l3", decide_access(staff_gn, res_l3_int, "read", now).allowed is True),
        ("staff_ir_deny", decide_access(staff_gn, res_l4_ir_locked, "read", now).allowed is False),
        # Investor strict lock + expiry gates
        ("inv_ir_locked", decide_access(inv_active, res_l4_ir_locked, "read", now).allowed is True),
        ("inv_ir_unlocked", decide_access(inv_active, res_l4_ir_unlocked, "read", now).allowed is False),
        ("inv_ir_write_deny", decide_access(inv_active, res_l4_ir_locked, "evolve_promote", now).allowed is False),
        ("inv_expired", decide_access(inv_expired, res_l4_ir_locked, "read", now).allowed is False),
        ("inv_inactive", decide_access(inv_inactive, res_l4_ir_locked, "read", now).allowed is False),
        ("inv_l2_deny", decide_access(inv_active, res_l2_gn, "read", now).allowed is False),
        # External partner explicit grant & L1 block
        ("partner_granted", decide_access(partner, res_partner_ok, "read", now).allowed is True),
        ("partner_comment", decide_access(partner, res_partner_ok, "comment", now).allowed is True),
        ("partner_ungranted", decide_access(partner, res_l2_gn, "read", now).allowed is False),
        ("partner_l1_deny", decide_access(partner, res_partner_l1, "read", now).allowed is False),
        # Privileged actions
        ("snapshot_lock_exec_fresh", decide_access(exec_fresh, res_l4_ir_locked, "snapshot_lock", now).allowed is True),
        ("snapshot_lock_exec_stale", decide_access(exec_stale, res_l4_ir_locked, "snapshot_lock", now).allowed is False),
        ("snapshot_lock_hq_deny", decide_access(hq_fin_conf, res_l4_ir_locked, "snapshot_lock", now).allowed is False),
        ("evolve_staff_deny", decide_access(staff_gn, res_l2_gn, "evolve_promote", now).allowed is False),
        ("evolve_hq_domain_ok", decide_access(hq_fin_conf, res_l2_fin, "evolve_promote", now).allowed is True),
        ("evolve_hq_domain_deny", decide_access(hq_mkt, res_l2_fin, "evolve_promote", now).allowed is False),
        # JANDI Topic Ceiling: Executive querying L1 in an L3 public topic MUST return link-only notice
        (
            "jandi_ceiling_block",
            decide_jandi_topic_output(exec_fresh, res_l1_conf, Sensitivity.L3_INTERNAL, now).code
            == "topic_ceiling_exceeded_link_only",
        ),
        (
            "jandi_ceiling_allow",
            decide_jandi_topic_output(exec_fresh, res_l3_int, Sensitivity.L3_INTERNAL, now).allowed is True,
        ),
    ]

    for name, ok in cases:
        if not ok:
            errors.append(f"authz_case_failed:{name}")

    # Verify parameterized SQL WHERE builder never exposes L0 and binds params cleanly
    where_sql, where_params = build_visible_where_clause(clinic_gn)
    if "bronze_phi" not in where_params or ":ent_0" not in where_sql or "KR_TU_GANGNAM" in where_sql:
        errors.append("sql_where_not_parameterized")

    return {
        "gate": "04_authz_matrix_gate",
        "passed": len(errors) == 0,
        "cases_checked": len(cases) + 1,
        "errors": errors,
    }


if __name__ == "__main__":
    import json

    res = run_gate(ROOT)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res["passed"] else 1)
