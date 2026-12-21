"""Self-Evolution Loop: Feedback Signals -> 5-Gate Shadow Eval -> HITL Promote/Reject -> Memories."""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from apps.core.authz import ResourceContext, Sensitivity, UserPrincipal, decide_access
from apps.core.eval_gate import CircuitBreaker, evaluate_proposal
from apps.core.odcs import load_odcs_contract
from apps.db.store import DatabaseStore, utc_iso

ALLOWED_SIGNAL_TAGS: frozenset[str] = frozenset(
    {"kpi_formula", "item_add", "narrative", "task", "approve_golden"}
)
ALLOWED_SIGNAL_SOURCES: frozenset[str] = frozenset(
    {"report_feedback", "figma_mismatch", "odcs_drift", "zero_hit_search", "messenger_diff"}
)


def submit_signal(
    store: DatabaseStore,
    user: UserPrincipal,
    *,
    source: str,
    tag: str,
    report_id: str | None,
    domain: str,
    note: str,
) -> dict[str, Any]:
    """Record a validated evolution signal from report feedback, Figma drift, or search."""
    if source not in ALLOWED_SIGNAL_SOURCES:
        raise ValueError(f"invalid_signal_source:{source}")
    if tag not in ALLOWED_SIGNAL_TAGS:
        raise ValueError(f"invalid_signal_tag:{tag}")
    clean_note = note.strip()
    if not clean_note:
        raise ValueError("empty_signal_note")

    sig_id = f"sig_{uuid.uuid4().hex[:12]}"
    created_at = utc_iso()
    sql = (
        "INSERT INTO evolve_signals (id, source, tag, report_id, domain, author_user_id, note, status, created_at) "
        "VALUES (:id, :source, :tag, :report_id, :domain, :author_user_id, :note, 'open', :created_at)"
    )
    with store.connection() as conn:
        conn.execute(
            sql,
            {
                "id": sig_id,
                "source": source,
                "tag": tag,
                "report_id": report_id,
                "domain": domain,
                "author_user_id": user.user_id,
                "note": clean_note[:500],
                "created_at": created_at,
            },
        )
    store.log_audit(user.user_id, "evolve_signal", "evolve_signal", sig_id, "allow:signal_recorded", {"tag": tag})
    return {
        "id": sig_id,
        "source": source,
        "tag": tag,
        "report_id": report_id,
        "domain": domain,
        "author_user_id": user.user_id,
        "note": clean_note[:500],
        "status": "open",
        "created_at": created_at,
    }


def create_and_evaluate_proposal(
    store: DatabaseStore,
    *,
    signal_id: str,
    domain: str,
    title: str,
    sql_text: str,
    modified_kpi_keys: set[str],
    candidate_rows: list[dict[str, Any]],
    candidate_metrics: dict[str, float],
    golden_metrics: dict[str, float],
    contract_path: Path,
    html_output: str,
    breaker: CircuitBreaker,
    proposal_id: str | None = None,
    max_proposals_per_day: int = 20,
) -> dict[str, Any]:
    """Run 5-Gate Shadow Eval on a candidate SQL/report proposal under CircuitBreaker & daily cap."""
    prop_id = proposal_id or f"prop_{uuid.uuid4().hex[:12]}"
    created_at = utc_iso()
    day_prefix = created_at[:10] + "%"
    with store.connection() as conn:
        cnt_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM evolve_proposals WHERE created_at LIKE :day_prefix",
            {"day_prefix": day_prefix},
        ).fetchone()
    if cnt_row and int(cnt_row["cnt"]) >= max_proposals_per_day:
        raise ValueError(f"daily_proposal_cap_reached:{max_proposals_per_day}")

    if breaker.is_open(signal_id):
        strikes = breaker.strikes.get(signal_id, breaker.max_strikes)
        scorecard_payload: dict[str, Any] = {
            "overall_passed": False,
            "gates": [],
            "golden_deltas": {},
            "circuit_breaker": "open",
        }
        status = "circuit_open"
        eval_passed = False
        signal_status = "blocked"
    else:
        contract = load_odcs_contract(contract_path)
        scorecard = evaluate_proposal(
            candidate_rows=candidate_rows,
            candidate_metrics=candidate_metrics,
            golden_metrics=golden_metrics,
            modified_kpi_keys=modified_kpi_keys,
            contract=contract,
            html_output=html_output,
            sql_text=sql_text,
        )
        scorecard_payload = {
            "overall_passed": scorecard.overall_passed,
            "gates": [asdict(g) for g in scorecard.gates],
            "golden_deltas": scorecard.golden_deltas,
        }
        eval_passed = scorecard.overall_passed
        if eval_passed:
            breaker.record_success(signal_id)
            strikes = 0
            status = "pending_hitl"
            signal_status = "proposed"
        else:
            failed_reason = ",".join(g.gate for g in scorecard.gates if not g.passed)
            cb_state = breaker.record_failure(signal_id, failed_reason)
            strikes = int(cb_state["strikes"])
            if cb_state["tripped"]:
                status = "circuit_open"
                signal_status = "blocked"
            else:
                status = "failed_eval"
                signal_status = "open"

    ins_prop = (
        "INSERT INTO evolve_proposals ("
        "id, signal_id, domain, title, sql_text, modified_kpis_json, before_metrics_json, after_metrics_json, "
        "eval_passed, eval_scorecard_json, status, strikes, decision_note, decided_by, decided_at, created_at"
        ") VALUES ("
        ":id, :signal_id, :domain, :title, :sql_text, :mod_kpis, :before_m, :after_m, "
        ":eval_passed, :scorecard, :status, :strikes, NULL, NULL, NULL, :created_at"
        ")"
    )
    upd_sig = "UPDATE evolve_signals SET status = :status WHERE id = :signal_id"

    with store.connection() as conn:
        conn.execute(
            ins_prop,
            {
                "id": prop_id,
                "signal_id": signal_id,
                "domain": domain,
                "title": title,
                "sql_text": sql_text,
                "mod_kpis": json.dumps(sorted(modified_kpi_keys), ensure_ascii=False),
                "before_m": json.dumps(golden_metrics, ensure_ascii=False),
                "after_m": json.dumps(candidate_metrics, ensure_ascii=False),
                "eval_passed": 1 if eval_passed else 0,
                "scorecard": json.dumps(scorecard_payload, ensure_ascii=False),
                "status": status,
                "strikes": strikes,
                "created_at": created_at,
            },
        )
        conn.execute(upd_sig, {"status": signal_status, "signal_id": signal_id})

    store.log_audit(
        "evolve_engine",
        "evolve_shadow_eval",
        "evolve_proposal",
        prop_id,
        "allow:shadow_pass" if eval_passed else f"block:{status}",
        {"signal_id": signal_id, "strikes": strikes},
    )

    return {
        "id": prop_id,
        "signal_id": signal_id,
        "domain": domain,
        "title": title,
        "eval_passed": eval_passed,
        "status": status,
        "strikes": strikes,
        "scorecard": scorecard_payload,
        "created_at": created_at,
    }


def decide_proposal(
    store: DatabaseStore,
    user: UserPrincipal,
    *,
    proposal_id: str,
    approve: bool,
    decision_note: str = "",
) -> tuple[bool, str]:
    """Promote (golden_rule) or reject (anti_pattern) a proposal after enforcing RBAC & eval pass."""
    with store.connection() as conn:
        prop = conn.execute(
            "SELECT * FROM evolve_proposals WHERE id = :id",
            {"id": proposal_id},
        ).fetchone()
    if prop is None:
        return (False, "error:proposal_not_found")

    auth = decide_access(
        user,
        ResourceContext(Sensitivity.L2_ENTITY_RESTRICTED, domain=str(prop["domain"])),
        action="evolve_promote",
    )
    if not auth.allowed:
        store.log_audit(user.user_id, "evolve_decide", "evolve_proposal", proposal_id, auth.code)
        return (False, auth.code)

    if approve and not bool(prop["eval_passed"]):
        store.log_audit(user.user_id, "evolve_decide", "evolve_proposal", proposal_id, "deny:eval_not_passed")
        return (False, "deny:eval_not_passed")

    now_iso = utc_iso()
    new_status = "promoted" if approve else "rejected"
    mem_type = "golden_rule" if approve else "anti_pattern"
    note_clean = decision_note.strip() or ("Approved via HITL console" if approve else "Rejected via HITL console")
    mem_id = f"mem_{uuid.uuid4().hex[:12]}"

    status_guard = (
        "status = 'pending_hitl'"
        if approve
        else "status IN ('pending_hitl', 'failed_eval', 'circuit_open')"
    )
    upd_prop = (
        "UPDATE evolve_proposals SET status = :status, decision_note = :note, "
        f"decided_by = :uid, decided_at = :decided_at WHERE id = :id AND {status_guard}"
    )
    upd_sig = "UPDATE evolve_signals SET status = :status WHERE id = :signal_id"
    ins_mem = (
        "INSERT INTO evolve_memories (id, memory_type, domain, key, content, source_proposal_id, created_at) "
        "VALUES (:id, :mtype, :domain, :key, :content, :prop_id, :created_at)"
    )

    with store.write_connection() as conn:
        cur = conn.execute(
            upd_prop,
            {
                "status": new_status,
                "note": note_clean,
                "uid": user.user_id,
                "decided_at": now_iso,
                "id": proposal_id,
            },
        )
        if cur.rowcount != 1:
            return (False, "deny:proposal_not_pending")
        conn.execute(upd_sig, {"status": new_status, "signal_id": prop["signal_id"]})
        conn.execute(
            ins_mem,
            {
                "id": mem_id,
                "mtype": mem_type,
                "domain": prop["domain"],
                "key": prop["title"],
                "content": f"{note_clean} | SQL: {prop['sql_text']}",
                "prop_id": proposal_id,
                "created_at": now_iso,
            },
        )

    code = "allow:evolve_promoted" if approve else "allow:evolve_rejected"
    store.log_audit(user.user_id, "evolve_decide", "evolve_proposal", proposal_id, code, {"memory_id": mem_id})
    return (True, code)


def seed_baseline_memories(store: DatabaseStore, memories_json_path: Path) -> int:
    """Load baseline golden/anti-pattern memories from contracts/memories/baseline_memories.json."""
    if not memories_json_path.exists():
        return 0
    payload = json.loads(memories_json_path.read_text(encoding="utf-8"))
    items = payload.get("memories", [])
    sql = (
        "INSERT INTO evolve_memories (id, memory_type, domain, key, content, source_proposal_id, created_at) "
        "VALUES (:id, :mtype, :domain, :key, :content, NULL, :created_at) "
        "ON CONFLICT(id) DO NOTHING"
    )
    now_iso = utc_iso()
    count = 0
    with store.connection() as conn:
        for item in items:
            if item.get("is_active") is False:
                continue
            mtype = str(item.get("memory_kind") or item.get("type") or "rule")
            domain = str(item.get("scope") or item.get("domain") or "general")
            key = str(item.get("title") or item.get("key") or item["id"])
            content = str(item.get("content") or item.get("rule") or "")
            conn.execute(
                sql,
                {
                    "id": str(item["id"]),
                    "mtype": mtype,
                    "domain": domain,
                    "key": key,
                    "content": content,
                    "created_at": now_iso,
                },
            )
            count += 1
    return count


def list_signals(store: DatabaseStore) -> list[dict[str, Any]]:
    sql = "SELECT * FROM evolve_signals ORDER BY created_at DESC"
    with store.connection() as conn:
        return [dict(r) for r in conn.execute(sql).fetchall()]


def list_proposals(store: DatabaseStore) -> list[dict[str, Any]]:
    sql = "SELECT * FROM evolve_proposals ORDER BY created_at DESC"
    with store.connection() as conn:
        rows = conn.execute(sql).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["modified_kpis"] = json.loads(item["modified_kpis_json"])
        item["before_metrics"] = json.loads(item["before_metrics_json"])
        item["after_metrics"] = json.loads(item["after_metrics_json"])
        item["scorecard"] = json.loads(item["eval_scorecard_json"])
        item["eval_passed"] = bool(item["eval_passed"])
        out.append(item)
    return out


def list_memories(store: DatabaseStore) -> list[dict[str, Any]]:
    sql = "SELECT * FROM evolve_memories ORDER BY created_at DESC"
    with store.connection() as conn:
        return [dict(r) for r in conn.execute(sql).fetchall()]
