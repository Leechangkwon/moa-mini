"""3-Dimensional Authorization Engine (Role x EntityScope x Sensitivity) + JANDI Topic Ceiling."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum


class Role(str, Enum):
    SUPER_ADMIN = "SuperAdmin"
    EXECUTIVE = "Executive"
    CLINIC_LEAD = "ClinicLead"
    HQ_MANAGER = "HqManager"
    STAFF = "Staff"
    INVESTOR = "Investor"
    EXTERNAL_PARTNER = "ExternalPartner"


class Sensitivity(str, Enum):
    L0_BRONZE_PHI = "L0_BRONZE_PHI"
    L1_CONFIDENTIAL = "L1_CONFIDENTIAL"
    L2_ENTITY_RESTRICTED = "L2_ENTITY_RESTRICTED"
    L3_INTERNAL = "L3_INTERNAL"
    L4_IR_PUBLISHED = "L4_IR_PUBLISHED"


# Higher rank = strictly MORE sensitive / restricted.
SENSITIVITY_RESTRICTIVENESS: dict[Sensitivity, int] = {
    Sensitivity.L0_BRONZE_PHI: 5,
    Sensitivity.L1_CONFIDENTIAL: 4,
    Sensitivity.L2_ENTITY_RESTRICTED: 3,
    Sensitivity.L3_INTERNAL: 2,
    Sensitivity.L4_IR_PUBLISHED: 1,
}


@dataclass(frozen=True)
class UserPrincipal:
    user_id: str
    role: Role
    allowed_entities: frozenset[str] = field(default_factory=frozenset)
    allowed_domains: frozenset[str] = field(default_factory=frozenset)
    is_active: bool = True
    expires_at: datetime | None = None
    reauth_fresh: bool = False


@dataclass(frozen=True)
class ResourceContext:
    sensitivity: Sensitivity
    entity_id: str | None = None
    domain: str | None = None
    is_locked: bool = False
    is_ir_published: bool = False
    granted_user_ids: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True)
class AuthzDecision:
    allowed: bool
    code: str


def _is_expired(user: UserPrincipal, now: datetime) -> bool:
    if user.expires_at is None:
        return False
    exp = user.expires_at
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    cmp_now = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    return cmp_now >= exp


def decide_access(
    user: UserPrincipal,
    resource: ResourceContext,
    action: str = "read",
    now: datetime | None = None,
) -> AuthzDecision:
    """Single source of truth for 3D server authorization."""
    current_time = now or datetime.now(timezone.utc)
    if not user.is_active or _is_expired(user, current_time):
        return AuthzDecision(False, "deny:account_inactive_or_expired")

    if resource.sensitivity == Sensitivity.L0_BRONZE_PHI:
        return AuthzDecision(False, "deny:bronze_phi_never_exposed")

    if action == "admin_manage":
        if user.role != Role.SUPER_ADMIN:
            return AuthzDecision(False, "deny:role_not_permitted")
        if not user.reauth_fresh:
            return AuthzDecision(False, "deny:reauth_required")
        return AuthzDecision(True, "allow:admin_sudo")

    if action == "snapshot_lock":
        if user.role not in (Role.SUPER_ADMIN, Role.EXECUTIVE):
            return AuthzDecision(False, "deny:role_not_permitted")
        if not user.reauth_fresh:
            return AuthzDecision(False, "deny:reauth_required")
        return AuthzDecision(True, "allow:snapshot_lock")

    if action == "evolve_promote":
        if user.role == Role.SUPER_ADMIN:
            return AuthzDecision(True, "allow:evolve_super_admin")
        if user.role == Role.EXECUTIVE:
            return AuthzDecision(True, "allow:evolve_executive")
        if user.role == Role.HQ_MANAGER:
            if not resource.domain or resource.domain in user.allowed_domains:
                return AuthzDecision(True, "allow:evolve_domain_manager")
            return AuthzDecision(False, "deny:domain_mismatch")
        return AuthzDecision(False, "deny:role_not_permitted")

    # Role-specific resource sensitivity & scope evaluation
    if user.role == Role.INVESTOR:
        if (
            action == "read"
            and resource.sensitivity == Sensitivity.L4_IR_PUBLISHED
            and resource.is_locked
            and resource.is_ir_published
        ):
            return AuthzDecision(True, "allow:investor_ir_published")
        return AuthzDecision(False, "deny:investor_scope_only")

    if user.role == Role.EXTERNAL_PARTNER:
        if resource.sensitivity == Sensitivity.L1_CONFIDENTIAL:
            return AuthzDecision(False, "deny:role_not_permitted")
        if action in ("read", "comment") and user.user_id in resource.granted_user_ids:
            return AuthzDecision(True, "allow:partner_explicit_grant")
        return AuthzDecision(False, "deny:partner_not_granted")

    if user.role == Role.SUPER_ADMIN:
        if resource.sensitivity == Sensitivity.L1_CONFIDENTIAL and not user.reauth_fresh:
            return AuthzDecision(False, "deny:reauth_required")
        return AuthzDecision(True, "allow:super_admin")

    if user.role == Role.EXECUTIVE:
        if resource.sensitivity == Sensitivity.L1_CONFIDENTIAL and not user.reauth_fresh:
            return AuthzDecision(False, "deny:reauth_required")
        return AuthzDecision(True, "allow:executive")

    if user.role == Role.CLINIC_LEAD:
        if resource.sensitivity in (Sensitivity.L1_CONFIDENTIAL, Sensitivity.L4_IR_PUBLISHED):
            return AuthzDecision(False, "deny:role_not_permitted")
        if resource.sensitivity == Sensitivity.L2_ENTITY_RESTRICTED:
            if resource.entity_id and resource.entity_id in user.allowed_entities:
                return AuthzDecision(True, "allow:clinic_entity_scope")
            return AuthzDecision(False, "deny:entity_mismatch")
        return AuthzDecision(True, "allow:internal")

    if user.role == Role.HQ_MANAGER:
        if resource.sensitivity == Sensitivity.L1_CONFIDENTIAL:
            if "confidential" in user.allowed_domains and user.reauth_fresh:
                return AuthzDecision(True, "allow:hq_confidential_grant")
            if "confidential" in user.allowed_domains:
                return AuthzDecision(False, "deny:reauth_required")
            return AuthzDecision(False, "deny:role_not_permitted")
        if resource.sensitivity == Sensitivity.L2_ENTITY_RESTRICTED:
            entity_ok = (
                "*" in user.allowed_entities
                or (resource.entity_id is not None and resource.entity_id in user.allowed_entities)
            )
            domain_ok = resource.domain is None or resource.domain in user.allowed_domains
            if not entity_ok:
                return AuthzDecision(False, "deny:entity_mismatch")
            if not domain_ok:
                return AuthzDecision(False, "deny:domain_mismatch")
            return AuthzDecision(True, "allow:hq_entity_domain")
        return AuthzDecision(True, "allow:hq_manager")

    if user.role == Role.STAFF:
        if resource.sensitivity in (Sensitivity.L1_CONFIDENTIAL, Sensitivity.L4_IR_PUBLISHED):
            return AuthzDecision(False, "deny:role_not_permitted")
        if resource.sensitivity == Sensitivity.L2_ENTITY_RESTRICTED:
            entity_ok = resource.entity_id is not None and resource.entity_id in user.allowed_entities
            domain_ok = resource.domain is None or resource.domain in user.allowed_domains
            if not entity_ok:
                return AuthzDecision(False, "deny:entity_mismatch")
            if not domain_ok:
                return AuthzDecision(False, "deny:domain_mismatch")
            return AuthzDecision(True, "allow:staff_entity_domain")
        return AuthzDecision(True, "allow:internal")

    return AuthzDecision(False, "deny:unknown_role")


def decide_jandi_topic_output(
    user: UserPrincipal,
    resource: ResourceContext,
    topic_max_sensitivity: Sensitivity,
    now: datetime | None = None,
) -> AuthzDecision:
    """Enforce Topic Ceiling = min(caller_access, topic_max_sensitivity) on JANDI shared rooms."""
    base = decide_access(user, resource, action="read", now=now)
    if not base.allowed:
        return base

    item_rank = SENSITIVITY_RESTRICTIVENESS[resource.sensitivity]
    ceiling_rank = SENSITIVITY_RESTRICTIVENESS[topic_max_sensitivity]
    if item_rank > ceiling_rank:
        return AuthzDecision(False, "topic_ceiling_exceeded_link_only")
    return AuthzDecision(True, "allow:jandi_topic_output")


def build_visible_where_clause(
    user: UserPrincipal,
    now: datetime | None = None,
) -> tuple[str, dict[str, object]]:
    """Build a strictly parameterized SQL predicate excluding L0_BRONZE_PHI and out-of-scope rows."""
    current_time = now or datetime.now(timezone.utc)
    if not user.is_active or _is_expired(user, current_time):
        return ("1 = 0", {})

    base_exclude = "sensitivity <> :bronze_phi"
    params: dict[str, object] = {
        "bronze_phi": Sensitivity.L0_BRONZE_PHI.value,
        "uid": user.user_id,
    }

    if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE):
        if user.reauth_fresh:
            return (base_exclude, params)
        params["l1_conf"] = Sensitivity.L1_CONFIDENTIAL.value
        return (f"{base_exclude} AND sensitivity <> :l1_conf", params)

    if user.role == Role.INVESTOR:
        params["l4_ir"] = Sensitivity.L4_IR_PUBLISHED.value
        return (
            f"{base_exclude} AND sensitivity = :l4_ir AND is_locked = 1 AND is_ir_published = 1",
            params,
        )

    if user.role == Role.EXTERNAL_PARTNER:
        params["l1_conf"] = Sensitivity.L1_CONFIDENTIAL.value
        return (
            f"{base_exclude} AND sensitivity <> :l1_conf AND EXISTS ("
            "SELECT 1 FROM item_acl_grants g WHERE g.item_id = archive_items.id AND g.user_id = :uid)",
            params,
        )

    # CLINIC_LEAD / HQ_MANAGER / STAFF
    params["l3_internal"] = Sensitivity.L3_INTERNAL.value
    params["l2_entity"] = Sensitivity.L2_ENTITY_RESTRICTED.value
    params["l4_ir"] = Sensitivity.L4_IR_PUBLISHED.value

    entity_list = sorted(user.allowed_entities)
    if not entity_list:
        allowed_l3 = "sensitivity = :l3_internal"
        if user.role == Role.HQ_MANAGER:
            return (f"{base_exclude} AND ({allowed_l3} OR sensitivity = :l4_ir)", params)
        return (f"{base_exclude} AND {allowed_l3}", params)

    entity_placeholders: list[str] = []
    for idx, ent in enumerate(entity_list):
        key = f"ent_{idx}"
        params[key] = ent
        entity_placeholders.append(f":{key}")
    in_clause = ", ".join(entity_placeholders)

    l2_clause = f"(sensitivity = :l2_entity AND entity_id IN ({in_clause}))"
    if user.role == Role.HQ_MANAGER and "*" in user.allowed_entities:
        l2_clause = "sensitivity = :l2_entity"

    if user.role in (Role.HQ_MANAGER, Role.STAFF):
        domain_list = sorted(user.allowed_domains)
        if "*" not in user.allowed_domains:
            if not domain_list:
                l2_clause = f"({l2_clause} AND domain IS NULL)"
            else:
                dom_placeholders: list[str] = []
                for idx, dom in enumerate(domain_list):
                    dkey = f"dom_{idx}"
                    params[dkey] = dom
                    dom_placeholders.append(f":{dkey}")
                dom_in = ", ".join(dom_placeholders)
                l2_clause = f"({l2_clause} AND (domain IS NULL OR domain IN ({dom_in})))"

    if user.role == Role.HQ_MANAGER:
        if "confidential" in user.allowed_domains and user.reauth_fresh:
            params["l1_conf"] = Sensitivity.L1_CONFIDENTIAL.value
            return (
                f"{base_exclude} AND (sensitivity IN (:l1_conf, :l3_internal, :l4_ir) OR {l2_clause})",
                params,
            )
        return (
            f"{base_exclude} AND (sensitivity IN (:l3_internal, :l4_ir) OR {l2_clause})",
            params,
        )
    return (
        f"{base_exclude} AND (sensitivity = :l3_internal OR {l2_clause})",
        params,
    )
