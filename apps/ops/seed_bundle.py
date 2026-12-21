"""Portable Windows <-> Mac mini seed bundle (0% synthetic patient/billing data, SHA-256 verified)."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
from pathlib import Path
from typing import Any

from apps.core.paths import AppPaths
from apps.core.phi_gate import scan_text_for_phi
from apps.db.store import DatabaseStore, utc_iso


def _canonical_payload_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def export_seed_bundle(
    store: DatabaseStore,
    contracts_dir: Path,
    output_path: Path,
) -> dict[str, Any]:
    """Export contracts, compound memories, and JANDI topic rules (0% PHI/billing/archive rows)."""
    contracts_map: dict[str, str] = {}
    if contracts_dir.exists():
        for file_path in sorted(contracts_dir.rglob("*")):
            if file_path.is_file() and file_path.suffix.lower() in (".yaml", ".yml", ".json"):
                rel = file_path.relative_to(contracts_dir).as_posix()
                contracts_map[rel] = file_path.read_text(encoding="utf-8")

    with store.connection() as conn:
        mem_rows = conn.execute(
            "SELECT id, memory_type, domain, key, content, source_proposal_id, created_at "
            "FROM evolve_memories WHERE memory_type IN ('golden_rule', 'anti_pattern', 'rule') "
            "ORDER BY id ASC"
        ).fetchall()
        topic_rows = conn.execute(
            "SELECT topic_id, topic_name, max_sensitivity, allowed_entity_id, updated_at "
            "FROM jandi_topics ORDER BY topic_id ASC"
        ).fetchall()

    memories = [dict(r) for r in mem_rows]
    topics = [dict(r) for r in topic_rows]

    payload: dict[str, Any] = {
        "schema_version": "moa-seed-bundle/v1",
        "exported_at": utc_iso(),
        "contracts": contracts_map,
        "memories": memories,
        "jandi_topics": topics,
    }
    manifest_sha256 = _canonical_payload_hash(payload)
    bundle = {
        "manifest_sha256": manifest_sha256,
        "payload": payload,
    }
    serialized = json.dumps(bundle, ensure_ascii=False, indent=2) + "\n"
    phi_hits = scan_text_for_phi(serialized)
    if phi_hits:
        raise ValueError(f"phi_leak_blocked_seed_bundle:{phi_hits[0]['kind']}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(serialized, encoding="utf-8", newline="\n")
    store.log_audit(
        "system_ops",
        "seed_bundle_export",
        "seed_bundle",
        output_path.name,
        "allow:seed_exported",
        {
            "contracts": len(contracts_map),
            "memories": len(memories),
            "jandi_topics": len(topics),
            "manifest_sha256": manifest_sha256,
        },
    )
    return {
        "output_path": str(output_path),
        "manifest_sha256": manifest_sha256,
        "contracts_count": len(contracts_map),
        "memories_count": len(memories),
        "jandi_topics_count": len(topics),
    }


def import_seed_bundle(store: DatabaseStore, bundle_path: Path) -> dict[str, Any]:
    """Verify size, SHA-256 manifest, enums + PHI check and idempotently import seed bundle."""
    if bundle_path.stat().st_size > 10 * 1024 * 1024:
        raise ValueError("seed_bundle_too_large")
    raw = bundle_path.read_text(encoding="utf-8")
    phi_hits = scan_text_for_phi(raw)
    if phi_hits:
        raise ValueError(f"phi_leak_blocked_seed_import:{phi_hits[0]['kind']}")

    doc = json.loads(raw)
    expected_sha = str(doc.get("manifest_sha256") or "")
    payload = doc.get("payload")
    if not isinstance(payload, dict) or not expected_sha:
        raise ValueError("seed_bundle_invalid_format")

    actual_sha = _canonical_payload_hash(payload)
    if not hmac.compare_digest(expected_sha, actual_sha):
        raise ValueError("seed_bundle_tampered")

    memories = payload.get("memories") or []
    topics = payload.get("jandi_topics") or []

    ins_mem = (
        "INSERT INTO evolve_memories (id, memory_type, domain, key, content, source_proposal_id, created_at) "
        "VALUES (:id, :mtype, :domain, :key, :content, :src, :created_at) "
        "ON CONFLICT(id) DO UPDATE SET "
        "memory_type = excluded.memory_type, "
        "domain = excluded.domain, "
        "key = excluded.key, "
        "content = excluded.content"
    )
    ins_topic = (
        "INSERT INTO jandi_topics (topic_id, topic_name, max_sensitivity, allowed_entity_id, updated_at) "
        "VALUES (:tid, :tname, :sens, :ent, :updated_at) "
        "ON CONFLICT(topic_id) DO UPDATE SET "
        "topic_name = excluded.topic_name, "
        "max_sensitivity = excluded.max_sensitivity, "
        "allowed_entity_id = excluded.allowed_entity_id, "
        "updated_at = excluded.updated_at"
    )
    allowed_mem_types = {"golden_rule", "anti_pattern", "glossary_term", "preference", "rule", "exception"}
    allowed_sens = {
        "L1_CONFIDENTIAL",
        "L2_ENTITY_RESTRICTED",
        "L3_INTERNAL",
        "L4_IR_PUBLISHED",
    }
    with store.connection() as conn:
        for m in memories:
            mtype = str(m["memory_type"])
            if mtype not in allowed_mem_types:
                raise ValueError(f"invalid_seed_memory_type:{mtype}")
            conn.execute(
                ins_mem,
                {
                    "id": str(m["id"]),
                    "mtype": mtype,
                    "domain": str(m["domain"]),
                    "key": str(m["key"]),
                    "content": str(m["content"]),
                    "src": m.get("source_proposal_id"),
                    "created_at": str(m.get("created_at") or utc_iso()),
                },
            )
        for t in topics:
            sens_val = str(t["max_sensitivity"])
            if sens_val not in allowed_sens:
                raise ValueError(f"invalid_seed_topic_sensitivity:{sens_val}")
            conn.execute(
                ins_topic,
                {
                    "tid": str(t["topic_id"]),
                    "tname": str(t["topic_name"]),
                    "sens": sens_val,
                    "ent": t.get("allowed_entity_id"),
                    "updated_at": str(t.get("updated_at") or utc_iso()),
                },
            )

    store.log_audit(
        "system_ops",
        "seed_bundle_import",
        "seed_bundle",
        bundle_path.name,
        "allow:seed_imported",
        {"memories": len(memories), "jandi_topics": len(topics), "manifest_sha256": actual_sha},
    )
    return {
        "manifest_sha256": actual_sha,
        "memories_imported": len(memories),
        "jandi_topics_imported": len(topics),
    }


if __name__ == "__main__":
    project_root = Path(__file__).resolve().parents[2]
    app_paths = AppPaths.from_env(os.environ)
    db_store = DatabaseStore(app_paths.storage_dir / "moa_mini.db")
    db_store.init_schema()
    action = sys.argv[1] if len(sys.argv) > 1 else "export"
    target = Path(sys.argv[2]) if len(sys.argv) > 2 else (app_paths.storage_dir / "moa-seed-bundle.json")
    if action == "import":
        print(json.dumps(import_seed_bundle(db_store, target), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(export_seed_bundle(db_store, project_root / "contracts", target), ensure_ascii=False, indent=2))
