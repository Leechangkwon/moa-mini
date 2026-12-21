"""Scoped 6-tool MCP execution engine enforcing 3D RBAC, deterministic KPIs, and PHI gates."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from apps.archive.search import search_archive
from apps.core.authz import ResourceContext, Role, Sensitivity, UserPrincipal, decide_access
from apps.core.paths import AppPaths
from apps.core.phi_gate import scan_text_for_phi
from apps.db.store import DatabaseStore
from apps.evolve.engine import list_memories, list_proposals, list_signals, submit_signal
from apps.market.hub import (
    get_market_dataset,
    list_accessible_datasets,
    query_collection_explorer,
    query_structured_explorer,
)
from apps.market.smart_engine import run_smart_query
from apps.reports.builder import compute_dental_kpis, compute_mso_kpis, list_snapshots

_CONTRACTS_DIR = Path(__file__).resolve().parents[2] / "contracts"

_INTERNAL_ROLES = {
    Role.SUPER_ADMIN,
    Role.EXECUTIVE,
    Role.CLINIC_LEAD,
    Role.HQ_MANAGER,
    Role.STAFF,
}

MCP_TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "archive_search",
        "required_scope": "archive.read",
        "description": "Search sanitized archive items under SQL-level 3D RBAC (L0_BRONZE_PHI excluded).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "source_type": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            },
        },
    },
    {
        "name": "kpi_query",
        "required_scope": "reports.read",
        "description": "Query deterministic Silver/Gold KPIs for dental clinics or MSO entities.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["dental", "mso"]},
                "entity_id": {"type": "string"},
            },
            "required": ["kind"],
        },
    },
    {
        "name": "report_snapshot_get",
        "required_scope": "reports.read",
        "description": "Retrieve a role-permitted report snapshot (metadata + deterministic KPIs).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "snapshot_id": {"type": "string"},
                "report_type": {"type": "string"},
            },
        },
    },
    {
        "name": "feedback_submit",
        "required_scope": "evolve.write",
        "description": "Submit a structured self-evolution feedback signal for internal users.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tag": {"type": "string"},
                "domain": {"type": "string"},
                "note": {"type": "string"},
                "report_id": {"type": "string"},
            },
            "required": ["note"],
        },
    },
    {
        "name": "evolve_status_list",
        "required_scope": "evolve.read",
        "description": "List open evolution signals, 5-Gate Shadow Eval proposals, and memories.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "ir_lineage_verify",
        "required_scope": "ir.read",
        "description": "Verify SHA-256 Silver/Gold lineage hashes and audit hash chain for an IR snapshot.",
        "inputSchema": {
            "type": "object",
            "properties": {"snapshot_id": {"type": "string"}},
        },
    },
    {
        "name": "market_datasets_list",
        "required_scope": "market.read",
        "description": "List Self-Service Data Market datasets accessible under the caller's 3D RBAC and active grants.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string"},
                "domain": {"type": "string"},
                "query": {"type": "string"},
            },
        },
    },
    {
        "name": "market_dataset_query",
        "required_scope": "market.read",
        "description": "Query rows, summary KPIs, wiki docs, or chat decisions from an authorized Data Market dataset.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dataset_id": {"type": "string"},
                "entity_id": {"type": "string"},
                "query": {"type": "string"},
                "only_decisions": {"type": "boolean"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": ["dataset_id"],
        },
    },
    {
        "name": "smart_data_query",
        "required_scope": "market.read",
        "description": "Search Drive workbooks/PPTX/PDF/docs and Market datasets, returning normalized tables and excerpts under 3D RBAC.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 25},
            },
            "required": ["query"],
        },
    },
]

_TOOL_BY_NAME = {spec["name"]: spec for spec in MCP_TOOL_SPECS}


def list_tools_for_scopes(granted_scopes: frozenset[str]) -> list[dict[str, Any]]:
    """Return MCP tool definitions visible under the token's granted OAuth scopes."""
    visible: list[dict[str, Any]] = []
    for spec in MCP_TOOL_SPECS:
        if spec["required_scope"] in granted_scopes:
            visible.append(
                {
                    "name": spec["name"],
                    "description": spec["description"],
                    "inputSchema": spec["inputSchema"],
                }
            )
    return visible


def _collect_silver_hashes(store: DatabaseStore) -> set[str]:
    hashes: set[str] = set()
    queries = (
        "SELECT DISTINCT _lineage_sha256 FROM silver_dental_billing",
        "SELECT DISTINCT _lineage_sha256 FROM silver_mso_monthly",
    )
    with store.connection() as conn:
        for sql in queries:
            rows = conn.execute(sql).fetchall()
            for r in rows:
                hashes.add(str(r["_lineage_sha256"]))
    return hashes


def call_mcp_tool(
    store: DatabaseStore,
    user: UserPrincipal,
    granted_scopes: frozenset[str],
    tool_name: str,
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute one of the 6 scoped MCP tools under strict 3D RBAC + fail-closed PHI gate."""
    args = arguments or {}
    spec = _TOOL_BY_NAME.get(tool_name)
    if spec is None:
        raise ValueError(f"unknown_mcp_tool:{tool_name}")

    req_scope = str(spec["required_scope"])
    if req_scope not in granted_scopes:
        store.log_audit(
            user.user_id,
            "mcp_tool_call",
            "mcp_tool",
            tool_name,
            "deny:insufficient_scope",
            {"required_scope": req_scope},
        )
        raise PermissionError(f"deny:insufficient_scope:{req_scope}")

    result: dict[str, Any]

    if tool_name == "archive_search":
        query = str(args.get("query", ""))
        source_type = args.get("source_type")
        limit = int(args.get("limit", 10))
        items = search_archive(
            store,
            user,
            query,
            source_type=str(source_type) if source_type else None,
            limit=max(1, min(limit, 50)),
            log_zero_hit=False,
        )
        result = {"count": len(items), "items": items}

    elif tool_name == "kpi_query":
        kind = str(args.get("kind", "dental")).lower()
        if kind not in ("dental", "mso"):
            raise ValueError(f"invalid_kpi_kind:{kind}")
        entity_id = args.get("entity_id")
        if entity_id is None and user.role in (Role.CLINIC_LEAD, Role.STAFF) and len(user.allowed_entities) == 1:
            entity_id = next(iter(user.allowed_entities))

        dec = decide_access(
            user,
            ResourceContext(
                Sensitivity.L2_ENTITY_RESTRICTED,
                entity_id=str(entity_id) if entity_id else None,
                domain=kind,
            ),
        )
        if not dec.allowed:
            store.log_audit(user.user_id, "mcp_tool_call", "mcp_tool", tool_name, dec.code, {"kind": kind})
            raise PermissionError(dec.code)

        if kind == "dental":
            result = {"kind": "dental", "kpis": compute_dental_kpis(store, entity_id=str(entity_id) if entity_id else None)}
        else:
            result = {"kind": "mso", "kpis": compute_mso_kpis(store)}

    elif tool_name == "report_snapshot_get":
        snap_id = args.get("snapshot_id")
        rtype = args.get("report_type")
        candidates = list_snapshots(store, report_type=str(rtype) if rtype else None)
        target = None
        for c in candidates:
            if snap_id and c["id"] != snap_id:
                continue
            sens = Sensitivity(str(c["sensitivity"]))
            dom = "ir" if c["report_type"] == "ir_pack" else ("dental" if c["report_type"] == "daily_flash" else "mso")
            dec = decide_access(
                user,
                ResourceContext(
                    sens,
                    entity_id=c.get("entity_id"),
                    domain=dom,
                    is_locked=bool(c["is_locked"]),
                    is_ir_published=bool(c["is_ir_published"]),
                ),
            )
            if dec.allowed:
                target = c
                break
        if target is None:
            store.log_audit(user.user_id, "mcp_tool_call", "mcp_tool", tool_name, "deny:snapshot_not_accessible", {})
            raise PermissionError("deny:snapshot_not_accessible")
        result = {
            "id": target["id"],
            "report_type": target["report_type"],
            "period": target["period"],
            "entity_id": target["entity_id"],
            "sensitivity": target["sensitivity"],
            "is_locked": bool(target["is_locked"]),
            "is_ir_published": bool(target["is_ir_published"]),
            "kpis": target["kpis"],
            "lineage_hashes": target["lineage_hashes"],
        }

    elif tool_name == "feedback_submit":
        if user.role not in _INTERNAL_ROLES:
            store.log_audit(user.user_id, "mcp_tool_call", "mcp_tool", tool_name, "deny:role_not_permitted", {})
            raise PermissionError("deny:role_not_permitted")
        sig = submit_signal(
            store,
            user,
            source="messenger_diff",
            tag=str(args.get("tag", "narrative")),
            report_id=str(args["report_id"]) if args.get("report_id") else None,
            domain=str(args.get("domain", "mso")),
            note=str(args.get("note", "")),
        )
        result = {"signal": sig}

    elif tool_name == "evolve_status_list":
        if user.role not in _INTERNAL_ROLES:
            store.log_audit(user.user_id, "mcp_tool_call", "mcp_tool", tool_name, "deny:role_not_permitted", {})
            raise PermissionError("deny:role_not_permitted")
        result = {
            "signals": list_signals(store)[:15],
            "proposals": list_proposals(store)[:15],
            "memories": list_memories(store)[:20],
        }

    elif tool_name == "market_datasets_list":
        ds_items = list_accessible_datasets(
            store,
            user,
            kind_filter=str(args.get("kind", "all")),
            domain_filter=str(args.get("domain", "all")),
            query=str(args.get("query", "")),
        )
        result = {"count": len(ds_items), "datasets": ds_items}

    elif tool_name == "market_dataset_query":
        ds_id = str(args.get("dataset_id", "")).strip()
        if not ds_id:
            raise ValueError("missing_dataset_id")
        ds = get_market_dataset(store, ds_id)
        if ds is None:
            raise ValueError(f"dataset_not_found:{ds_id}")
        limit = max(1, min(int(args.get("limit", 25)), 100))
        if str(ds["dataset_kind"]) == "structured_table":
            exp = query_structured_explorer(
                store,
                user,
                ds_id,
                contracts_dir=_CONTRACTS_DIR,
                entity_id=str(args.get("entity_id", "")),
                query=str(args.get("query", "")),
                per_page=25 if limit <= 25 else (50 if limit <= 50 else 100),
            )
            result = {
                "dataset_id": ds_id,
                "dataset_kind": ds["dataset_kind"],
                "summary_kpis": exp["summary_kpis"],
                "rows": exp["rows"][:limit],
            }
        else:
            col = query_collection_explorer(
                store,
                user,
                ds_id,
                query=str(args.get("query", "")),
                only_decisions=bool(args.get("only_decisions", False)),
            )
            if str(ds["dataset_kind"]) == "wiki_collection":
                result = {
                    "dataset_id": ds_id,
                    "dataset_kind": ds["dataset_kind"],
                    "count": len(col["items"][:limit]),
                    "items": col["items"][:limit],
                }
            else:
                result = {
                    "dataset_id": ds_id,
                    "dataset_kind": ds["dataset_kind"],
                    "count": len(col["messages"][:limit]),
                    "messages": col["messages"][:limit],
                }

    elif tool_name == "smart_data_query":
        q_text = str(args.get("query", "")).strip()
        if not q_text:
            raise ValueError("empty_smart_query")
        limit = max(1, min(int(args.get("limit", 12)), 25))
        result = run_smart_query(store, AppPaths.from_env(), user, q_text, limit=limit)

    else:  # ir_lineage_verify
        snap_id = args.get("snapshot_id")
        ir_snaps = list_snapshots(store, report_type="ir_pack")
        target_ir = None
        for s in ir_snaps:
            if snap_id and s["id"] != snap_id:
                continue
            dec = decide_access(
                user,
                ResourceContext(
                    Sensitivity.L4_IR_PUBLISHED,
                    domain="ir",
                    is_locked=bool(s["is_locked"]),
                    is_ir_published=bool(s["is_ir_published"]),
                ),
            )
            if dec.allowed:
                target_ir = s
                break
        if target_ir is None:
            store.log_audit(user.user_id, "mcp_tool_call", "mcp_tool", tool_name, "deny:ir_not_accessible", {})
            raise PermissionError("deny:ir_not_accessible")

        silver_hashes = _collect_silver_hashes(store)
        snap_hashes = [str(h) for h in target_ir.get("lineage_hashes", [])]
        matched = [h for h in snap_hashes if h in silver_hashes]
        missing = [h for h in snap_hashes if h not in silver_hashes]
        audit_status = store.verify_audit_chain()
        verified = bool(target_ir["is_locked"]) and len(matched) > 0 and not missing and bool(audit_status["valid"])
        result = {
            "snapshot_id": target_ir["id"],
            "is_locked": bool(target_ir["is_locked"]),
            "is_ir_published": bool(target_ir["is_ir_published"]),
            "locked_at": target_ir["locked_at"],
            "matched_hashes": matched,
            "missing_hashes": missing,
            "audit_chain_valid": bool(audit_status["valid"]),
            "verified": verified,
        }

    serialized = json.dumps(result, ensure_ascii=False, default=str)
    phi_hits = scan_text_for_phi(serialized)
    if phi_hits:
        raise ValueError(f"phi_leak_blocked_mcp:{phi_hits[0]['kind']}")

    store.log_audit(user.user_id, "mcp_tool_call", "mcp_tool", tool_name, "allow:mcp_tool", {})
    return result
