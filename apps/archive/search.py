"""Zero-Leak FTS5/BM25 Archive Search enforcing SQL-level 3D RBAC before result retrieval."""

from __future__ import annotations

import re
import uuid
from typing import Any

from apps.core.authz import Role, UserPrincipal, build_visible_where_clause
from apps.core.phi_gate import scan_text_for_phi
from apps.db.store import DatabaseStore, utc_iso

_TOKEN_RE = re.compile(r"[0-9A-Za-z가-힣_]+")
_INTERNAL_SIGNAL_ROLES = {
    Role.SUPER_ADMIN,
    Role.EXECUTIVE,
    Role.CLINIC_LEAD,
    Role.HQ_MANAGER,
    Role.STAFF,
}


def _build_fts_match(query: str) -> str:
    tokens = _TOKEN_RE.findall(query.strip())
    if not tokens:
        return ""
    return " AND ".join('"' + tok.replace('"', "") + '"' for tok in tokens)


def search_archive(
    store: DatabaseStore,
    user: UserPrincipal,
    query: str = "",
    *,
    source_type: str | None = None,
    dept_code: str | None = None,
    limit: int = 25,
    log_zero_hit: bool = False,
) -> list[dict[str, Any]]:
    """Run SQL-level RBAC-filtered FTS5 search with LIKE fallback and fail-closed PHI check."""
    where_sql, base_params = build_visible_where_clause(user)
    params: dict[str, object] = dict(base_params)
    params["limit"] = max(1, min(int(limit), 100))

    scoped_where = where_sql
    if source_type and source_type != "all":
        scoped_where = scoped_where + " AND archive_items.source_type = :source_type"
        params["source_type"] = source_type
    if dept_code and dept_code != "all":
        scoped_where = scoped_where + (
            " AND EXISTS (SELECT 1 FROM collector_registry cr "
            "WHERE cr.archive_item_id = archive_items.id AND cr.owner_dept_code = :dept_code)"
        )
        params["dept_code"] = dept_code.strip().lower()

    clean_query = query.strip()
    rows: list[Any] = []

    with store.connection() as conn:
        if not clean_query:
            list_sql = "".join(
                [
                    "SELECT archive_items.id, archive_items.source_type, archive_items.domain, ",
                    "archive_items.entity_id, archive_items.sensitivity, archive_items.title, ",
                    "archive_items.summary, archive_items.bronze_path, archive_items.silver_path, ",
                    "archive_items.lineage_sha256, archive_items.is_locked, archive_items.is_ir_published, ",
                    "archive_items.updated_at ",
                    "FROM archive_items WHERE ",
                    scoped_where,
                    " ORDER BY archive_items.updated_at DESC LIMIT :limit",
                ]
            )
            rows = conn.execute(list_sql, params).fetchall()
        else:
            fts_expr = _build_fts_match(clean_query)
            if fts_expr:
                fts_params = dict(params)
                fts_params["fts_query"] = fts_expr
                fts_sql = "".join(
                    [
                        "SELECT archive_items.id, archive_items.source_type, archive_items.domain, ",
                        "archive_items.entity_id, archive_items.sensitivity, archive_items.title, ",
                        "archive_items.summary, archive_items.bronze_path, archive_items.silver_path, ",
                        "archive_items.lineage_sha256, archive_items.is_locked, archive_items.is_ir_published, ",
                        "archive_items.updated_at ",
                        "FROM archive_items ",
                        "JOIN archive_fts ON archive_fts.item_id = archive_items.id ",
                        "WHERE ",
                        scoped_where,
                        " AND archive_fts MATCH :fts_query ",
                        "ORDER BY bm25(archive_fts), archive_items.updated_at DESC LIMIT :limit",
                    ]
                )
                rows = conn.execute(fts_sql, fts_params).fetchall()

            if not rows:
                escaped_like = (
                    clean_query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                )
                like_params = dict(params)
                like_params["like_pat"] = "%" + escaped_like + "%"
                like_sql = "".join(
                    [
                        "SELECT archive_items.id, archive_items.source_type, archive_items.domain, ",
                        "archive_items.entity_id, archive_items.sensitivity, archive_items.title, ",
                        "archive_items.summary, archive_items.bronze_path, archive_items.silver_path, ",
                        "archive_items.lineage_sha256, archive_items.is_locked, archive_items.is_ir_published, ",
                        "archive_items.updated_at ",
                        "FROM archive_items WHERE ",
                        scoped_where,
                        " AND (archive_items.title LIKE :like_pat ESCAPE '\\' OR archive_items.summary LIKE :like_pat ESCAPE '\\' OR archive_items.body_clean LIKE :like_pat ESCAPE '\\') ",
                        "ORDER BY archive_items.updated_at DESC LIMIT :limit",
                    ]
                )
                rows = conn.execute(like_sql, like_params).fetchall()

        results: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            if scan_text_for_phi(f"{item['title']}\n{item['summary']}"):
                raise ValueError(f"phi_leak_blocked_on_read:{item['id']}")
            results.append(item)

        if log_zero_hit and clean_query and not results and user.role in _INTERNAL_SIGNAL_ROLES:
            from apps.core.phi_gate import _redact_inline_phi

            safe_q, _ = _redact_inline_phi(clean_query[:120])
            sig_id = f"sig_{uuid.uuid4().hex[:12]}"
            sig_sql = (
                "INSERT INTO evolve_signals (id, source, tag, report_id, domain, author_user_id, note, status, created_at) "
                "VALUES (:id, 'zero_hit_search', 'item_add', NULL, 'archive', :uid, :note, 'open', :created_at)"
            )
            conn.execute(
                sig_sql,
                {
                    "id": sig_id,
                    "uid": user.user_id,
                    "note": f"Zero-hit search query: {safe_q}",
                    "created_at": utc_iso(),
                },
            )

    store.log_audit(
        user.user_id,
        "archive_search",
        "archive_items",
        clean_query[:60] or "*",
        "allow:search",
        {"count": len(results), "source_type": source_type or "all"},
    )
    return results


def get_archive_item(
    store: DatabaseStore,
    user: UserPrincipal,
    item_id: str,
) -> dict[str, Any] | None:
    """Fetch a single archive item enforcing SQL-level 3D RBAC, 2nd PHI scan, and audit logging."""
    clean_id = item_id.strip()
    if not clean_id:
        return None
    where_sql, base_params = build_visible_where_clause(user)
    params: dict[str, object] = dict(base_params)
    params["item_id"] = clean_id

    sql = "".join(
        [
            "SELECT archive_items.id, archive_items.source_type, archive_items.domain, ",
            "archive_items.entity_id, archive_items.sensitivity, archive_items.title, ",
            "archive_items.summary, archive_items.body_clean, archive_items.bronze_path, ",
            "archive_items.silver_path, archive_items.lineage_sha256, ",
            "archive_items.is_locked, archive_items.is_ir_published, ",
            "archive_items.created_at, archive_items.updated_at ",
            "FROM archive_items WHERE ",
            where_sql,
            " AND archive_items.id = :item_id LIMIT 1",
        ]
    )
    with store.connection() as conn:
        row = conn.execute(sql, params).fetchone()

    if row is None:
        store.log_audit(
            user.user_id,
            "archive_read",
            "archive_item",
            clean_id[:64],
            "deny:not_found_or_unauthorized",
            {},
        )
        return None

    item = dict(row)
    if scan_text_for_phi(f"{item['title']}\n{item['summary']}\n{item['body_clean']}"):
        raise ValueError(f"phi_leak_blocked_on_read:{item['id']}")

    store.log_audit(
        user.user_id,
        "archive_read",
        "archive_item",
        str(item["id"]),
        "allow:read",
        {"sensitivity": item["sensitivity"]},
    )
    return item
