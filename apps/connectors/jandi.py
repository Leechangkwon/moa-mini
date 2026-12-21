"""Official JANDI bi-directional webhook handler with 5 slash commands and Topic Ceiling."""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

from apps.archive.scanner import ingest_raw_file
from apps.archive.search import search_archive
from apps.connectors.base import assert_no_phi_outbound, record_messenger_event
from apps.connectors.otp import consume_messenger_otp, resolve_bound_user
from apps.core.authz import (
    SENSITIVITY_RESTRICTIVENESS,
    ResourceContext,
    Role,
    Sensitivity,
    UserPrincipal,
    decide_access,
    decide_jandi_topic_output,
)
from apps.core.paths import AppPaths
from apps.db.store import DatabaseStore, utc_iso
from apps.evolve.engine import list_proposals, submit_signal
from apps.reports.builder import compute_dental_kpis, compute_mso_kpis

DEFAULT_JANDI_TOPICS: tuple[tuple[str, str, str, str | None], ...] = (
    ("topic_all_hands", "전사 공지 토픽 (L3)", Sensitivity.L3_INTERNAL.value, None),
    ("topic_gangnam_ops", "강남점 운영 토픽 (L2)", Sensitivity.L2_ENTITY_RESTRICTED.value, "KR_TU_GANGNAM"),
    ("topic_exec_board", "경영진 브리핑 토픽 (L2)", Sensitivity.L2_ENTITY_RESTRICTED.value, None),
)

_INTERNAL_ROLES = {
    Role.SUPER_ADMIN,
    Role.EXECUTIVE,
    Role.CLINIC_LEAD,
    Role.HQ_MANAGER,
    Role.STAFF,
}
_APPROVER_ROLES = {Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER}


def seed_default_jandi_topics(store: DatabaseStore) -> None:
    """Idempotently register default JANDI topic ceilings."""
    sql = (
        "INSERT INTO jandi_topics (topic_id, topic_name, max_sensitivity, allowed_entity_id, updated_at) "
        "VALUES (:topic_id, :topic_name, :max_sens, :entity_id, :updated_at) "
        "ON CONFLICT(topic_id) DO UPDATE SET "
        "topic_name = excluded.topic_name, "
        "max_sensitivity = excluded.max_sensitivity, "
        "allowed_entity_id = excluded.allowed_entity_id, "
        "updated_at = excluded.updated_at"
    )
    now_iso = utc_iso()
    with store.connection() as conn:
        for tid, name, sens, entity_id in DEFAULT_JANDI_TOPICS:
            conn.execute(
                sql,
                {
                    "topic_id": tid,
                    "topic_name": name,
                    "max_sens": sens,
                    "entity_id": entity_id,
                    "updated_at": now_iso,
                },
            )


def list_jandi_topics(store: DatabaseStore) -> list[dict[str, Any]]:
    """Return all configured JANDI topics and their ceilings."""
    sql = (
        "SELECT topic_id, topic_name, max_sensitivity, allowed_entity_id, updated_at "
        "FROM jandi_topics ORDER BY topic_id ASC"
    )
    with store.connection() as conn:
        rows = conn.execute(sql).fetchall()
    return [dict(r) for r in rows]


def get_jandi_topic(store: DatabaseStore, topic_id: str) -> dict[str, Any] | None:
    """Fetch a single JANDI topic ceiling config."""
    sql = (
        "SELECT topic_id, topic_name, max_sensitivity, allowed_entity_id, updated_at "
        "FROM jandi_topics WHERE topic_id = :tid"
    )
    with store.connection() as conn:
        row = conn.execute(sql, {"tid": topic_id}).fetchone()
    return dict(row) if row else None


def _parse_jandi_command(raw_text: str) -> tuple[str, str]:
    text = raw_text.strip()
    if not text:
        return ("", "")
    parts = text.split(None, 1)
    cmd = parts[0].strip()
    arg = parts[1].strip() if len(parts) > 1 else ""
    return (cmd, arg)


def _format_jandi_reply(
    store: DatabaseStore,
    *,
    topic_id: str,
    external_user_id: str,
    user_id: str | None,
    command: str,
    request_text: str,
    body: str,
    decision_code: str,
    status: int = 200,
) -> dict[str, Any]:
    safe_body = assert_no_phi_outbound(body, channel="jandi")
    record_messenger_event(
        store,
        channel="jandi",
        direction="bi",
        topic_id=topic_id,
        external_user_id=external_user_id,
        user_id=user_id,
        command=command,
        request_text=request_text,
        response_text=safe_body,
        decision_code=decision_code,
    )
    store.log_audit(
        user_id or f"ext:{external_user_id}",
        "jandi_command",
        "jandi_topic",
        topic_id,
        decision_code,
        {"command": command},
    )
    return {
        "status": status,
        "body": safe_body,
        "connectColor": "#1a1612" if status == 200 else "#c23a00",
        "decision_code": decision_code,
    }


def _handle_jandi_search(
    store: DatabaseStore,
    user: UserPrincipal,
    query: str,
    topic_max: Sensitivity,
    topic_entity: str | None,
) -> tuple[str, str]:
    if not query:
        return ("사용법: /찾기 <검색어>", "deny:empty_query")

    hits = search_archive(store, user, query, limit=5, log_zero_hit=True)
    if not hits:
        return (
            f"'{query}' 검색 결과가 없습니다. (사내 검색 0건 신호가 기록되었습니다.)",
            "allow:search_zero_hit",
        )

    lines: list[str] = []
    any_ceiling_blocked = False
    for hit in hits:
        sens = Sensitivity(str(hit["sensitivity"]))
        res_ctx = ResourceContext(
            sensitivity=sens,
            entity_id=hit.get("entity_id"),
            domain=hit.get("domain"),
            is_locked=bool(hit.get("is_locked")),
            is_ir_published=bool(hit.get("is_ir_published")),
        )
        dec = decide_jandi_topic_output(user, res_ctx, topic_max)
        entity_mismatch = (
            topic_entity is not None
            and sens == Sensitivity.L2_ENTITY_RESTRICTED
            and hit.get("entity_id") not in (None, topic_entity)
        )
        if not dec.allowed or entity_mismatch:
            any_ceiling_blocked = True
            lines.append(
                f"- [토픽 권한 상한 초과 — 웹 콘솔에서 확인: /archive?q={query}] ({hit['id']})"
            )
        else:
            lines.append(f"- [{hit['source_type'].upper()}] {hit['title']} — {hit['summary'][:90]}")

    code = "topic_ceiling_exceeded_link_only" if any_ceiling_blocked else "allow:jandi_search"
    return ("\n".join(lines), code)


def _handle_jandi_summary(
    store: DatabaseStore,
    user: UserPrincipal,
    arg: str,
    topic_max: Sensitivity,
    topic_entity: str | None,
) -> tuple[str, str]:
    if user.role not in _INTERNAL_ROLES:
        return ("외부 계정은 /요약 명령을 실행할 수 없습니다.", "deny:role_not_permitted")

    requested_entity = arg.strip() or topic_entity
    target_entity = requested_entity
    if user.role in (Role.CLINIC_LEAD, Role.STAFF):
        if target_entity is None and len(user.allowed_entities) == 1:
            target_entity = next(iter(user.allowed_entities))

    # Financial/operational KPIs are L2_ENTITY_RESTRICTED
    res_ctx = ResourceContext(
        sensitivity=Sensitivity.L2_ENTITY_RESTRICTED,
        entity_id=target_entity,
        domain="dental" if target_entity else "mso",
    )
    dec = decide_jandi_topic_output(user, res_ctx, topic_max)
    if not dec.allowed:
        if dec.code == "topic_ceiling_exceeded_link_only":
            return (
                "[토픽 권한 상한 초과] 본 토픽(L3)에서는 재무 수치를 출력할 수 없습니다. 웹 콘솔(/reports)에서 확인하세요.",
                "topic_ceiling_exceeded_link_only",
            )
        return (f"권한이 없습니다 ({dec.code}).", dec.code)

    if topic_entity and target_entity != topic_entity:
        return (
            "[토픽 권한 상한 초과] 본 토픽 지정 법인 외의 수치는 웹 콘솔(/reports)에서 확인하세요.",
            "topic_ceiling_exceeded_link_only",
        )

    if target_entity:
        kpi = compute_dental_kpis(store, entity_id=target_entity)
        text = (
            f"[{kpi['entity_id']} 일일/누적 요약]\n"
            f"- 순매출: ₩{kpi['net_revenue_krw']:,.0f} (${kpi['net_revenue_usd']:,.2f})\n"
            f"- 비급여 비중: {kpi['non_covered_ratio']}%\n"
            f"- 가명화 환자 코호트: {kpi['unique_patients']}명 / 영수증 {kpi['receipt_count']}건"
        )
        return (text, "allow:jandi_summary_dental")

    mso = compute_mso_kpis(store)
    text = (
        "[MSO 전사 경영 요약]\n"
        f"- 매출: ₩{mso['revenue_krw']:,.0f} (${mso['revenue_usd']:,.2f})\n"
        f"- EBITDA: ₩{mso['ebitda_krw']:,.0f} (매출총이익률 {mso['gross_margin_pct']}%)\n"
        f"- 보유 현금: ₩{mso['cash_balance_krw']:,.0f}"
    )
    return (text, "allow:jandi_summary_mso")


def handle_jandi_webhook(
    store: DatabaseStore,
    paths: AppPaths,
    payload: dict[str, Any],
    *,
    salt: bytes,
    expected_token: str | None = None,
    allow_unsigned_local_sim: bool = False,
) -> dict[str, Any]:
    """Process JANDI Outgoing Webhook slash commands under 3D RBAC + Topic Ceiling."""
    topic_id = str(payload.get("topicId") or payload.get("topic_id") or "topic_all_hands").strip()
    external_user_id = str(
        payload.get("writerEmail") or payload.get("user_id") or "anonymous_jandi"
    ).strip()
    raw_text = str(payload.get("text") or payload.get("data") or "").strip()

    if not expected_token:
        if not allow_unsigned_local_sim:
            return _format_jandi_reply(
                store,
                topic_id=topic_id,
                external_user_id=external_user_id,
                user_id=None,
                command="auth",
                request_text=raw_text,
                body="웹훅 인증 토큰이 서버에 설정되지 않았습니다.",
                decision_code="deny:webhook_token_unconfigured",
                status=401,
            )
    else:
        provided = str(payload.get("token") or "")
        if not hmac.compare_digest(provided, expected_token):
            return _format_jandi_reply(
                store,
                topic_id=topic_id,
                external_user_id=external_user_id,
                user_id=None,
                command="auth",
                request_text=raw_text,
                body="웹훅 인증 토큰이 유효하지 않습니다.",
                decision_code="deny:invalid_webhook_token",
                status=401,
            )

    cmd, arg = _parse_jandi_command(raw_text)

    if cmd == "/인증":
        ok, code, uid = consume_messenger_otp(
            store,
            channel="jandi",
            external_user_id=external_user_id,
            otp_code=arg,
            display_label=str(payload.get("writerName") or ""),
        )
        msg = (
            f"잔디 계정이 MOA-Mini 사용자({uid})와 안전하게 바인딩되었습니다."
            if ok
            else f"OTP 인증에 실패했습니다 ({code}). 웹 콘솔 /messenger에서 6자리 OTP를 재발급하세요."
        )
        return _format_jandi_reply(
            store,
            topic_id=topic_id,
            external_user_id=external_user_id,
            user_id=uid,
            command=cmd,
            request_text=raw_text,
            body=msg,
            decision_code=code,
            status=200 if ok else 401,
        )

    user = resolve_bound_user(store, channel="jandi", external_user_id=external_user_id)
    if user is None:
        return _format_jandi_reply(
            store,
            topic_id=topic_id,
            external_user_id=external_user_id,
            user_id=None,
            command=cmd or "unbound",
            request_text=raw_text,
            body="미인증 잔디 계정입니다. 웹 콘솔(/messenger)에서 1회용 OTP를 발급한 뒤 `/인증 <6자리코드>`를 입력하세요.",
            decision_code="deny:unbound_identity",
            status=401,
        )

    topic_cfg = get_jandi_topic(store, topic_id)
    topic_max = (
        Sensitivity(str(topic_cfg["max_sensitivity"]))
        if topic_cfg
        else Sensitivity.L3_INTERNAL
    )
    topic_entity = topic_cfg.get("allowed_entity_id") if topic_cfg else None

    liveness = decide_access(user, ResourceContext(Sensitivity.L3_INTERNAL, domain="ops"), action="read")
    if not liveness.allowed and liveness.code == "deny:account_inactive_or_expired":
        return _format_jandi_reply(
            store,
            topic_id=topic_id,
            external_user_id=external_user_id,
            user_id=user.user_id,
            command=cmd or "auth",
            request_text=raw_text,
            body="비활성화되었거나 만료된 계정입니다.",
            decision_code=liveness.code,
            status=403,
        )

    if cmd == "/찾기":
        body, code = _handle_jandi_search(store, user, arg, topic_max, topic_entity)
        return _format_jandi_reply(
            store,
            topic_id=topic_id,
            external_user_id=external_user_id,
            user_id=user.user_id,
            command=cmd,
            request_text=raw_text,
            body=body,
            decision_code=code,
        )

    if cmd == "/기록":
        if user.role not in _INTERNAL_ROLES:
            return _format_jandi_reply(
                store,
                topic_id=topic_id,
                external_user_id=external_user_id,
                user_id=user.user_id,
                command=cmd,
                request_text=raw_text,
                body="외부 계정은 아카이브 기록 권한이 없습니다.",
                decision_code="deny:role_not_permitted",
                status=403,
            )
        if not arg:
            return _format_jandi_reply(
                store,
                topic_id=topic_id,
                external_user_id=external_user_id,
                user_id=user.user_id,
                command=cmd,
                request_text=raw_text,
                body="사용법: /기록 <아카이브할 결정/메모>",
                decision_code="deny:empty_note",
            )
        target_entity = topic_entity
        if target_entity is None and user.role in (Role.CLINIC_LEAD, Role.STAFF) and user.allowed_entities:
            target_entity = sorted(user.allowed_entities)[0]
        # Never downgrade sensitive topics (e.g., L1 -> L3); clamp L0 out and L4 IR notes to L3.
        if topic_max == Sensitivity.L0_BRONZE_PHI:
            rec_sens = Sensitivity.L1_CONFIDENTIAL
        elif topic_max == Sensitivity.L4_IR_PUBLISHED:
            rec_sens = Sensitivity.L3_INTERNAL
        else:
            rec_sens = topic_max
        digest = hashlib.sha256(f"{user.user_id}:{raw_text}:{utc_iso()}".encode("utf-8")).hexdigest()[:12]
        item_id = f"jandi_note_{digest}"
        res = ingest_raw_file(
            store,
            paths,
            item_id=item_id,
            source_type="jandi",
            domain="dental" if target_entity else "ops",
            entity_id=target_entity,
            sensitivity=rec_sens,
            title=f"잔디 기록 — {arg[:48]}",
            filename=f"{item_id}.md",
            raw_bytes=arg.encode("utf-8"),
            salt=salt,
        )
        return _format_jandi_reply(
            store,
            topic_id=topic_id,
            external_user_id=external_user_id,
            user_id=user.user_id,
            command=cmd,
            request_text=raw_text,
            body=f"아카이브 기록 완료 (item={res['item_id']}, sha256={res['lineage_sha256'][:12]}).",
            decision_code="allow:jandi_recorded",
        )

    if cmd == "/요약":
        body, code = _handle_jandi_summary(store, user, arg, topic_max, topic_entity)
        return _format_jandi_reply(
            store,
            topic_id=topic_id,
            external_user_id=external_user_id,
            user_id=user.user_id,
            command=cmd,
            request_text=raw_text,
            body=body,
            decision_code=code,
        )

    if cmd == "/피드백":
        if user.role not in _INTERNAL_ROLES:
            return _format_jandi_reply(
                store,
                topic_id=topic_id,
                external_user_id=external_user_id,
                user_id=user.user_id,
                command=cmd,
                request_text=raw_text,
                body="외부 계정은 피드백을 등록할 수 없습니다.",
                decision_code="deny:role_not_permitted",
                status=403,
            )
        if not arg:
            return _format_jandi_reply(
                store,
                topic_id=topic_id,
                external_user_id=external_user_id,
                user_id=user.user_id,
                command=cmd,
                request_text=raw_text,
                body="사용법: /피드백 [태그] <개선 요청 내용>",
                decision_code="deny:empty_feedback",
            )
        parts = arg.split(None, 1)
        valid_tags = {"kpi_formula", "item_add", "narrative", "task", "approve_golden"}
        if len(parts) == 2 and parts[0] in valid_tags:
            tag, note = parts[0], parts[1]
        else:
            tag, note = "narrative", arg
        sig = submit_signal(
            store,
            user,
            source="messenger_diff",
            tag=tag,
            report_id=None,
            domain="dental" if topic_entity else "mso",
            note=note,
        )
        return _format_jandi_reply(
            store,
            topic_id=topic_id,
            external_user_id=external_user_id,
            user_id=user.user_id,
            command=cmd,
            request_text=raw_text,
            body=f"자가발전 피드백 신호가 등록되었습니다 (signal={sig['id']}, tag={tag}).",
            decision_code="allow:jandi_feedback",
        )

    if cmd == "/승인목록":
        if user.role not in _APPROVER_ROLES:
            return _format_jandi_reply(
                store,
                topic_id=topic_id,
                external_user_id=external_user_id,
                user_id=user.user_id,
                command=cmd,
                request_text=raw_text,
                body="승인 대기 목록 조회 권한이 없습니다.",
                decision_code="deny:role_not_permitted",
                status=403,
            )
        if SENSITIVITY_RESTRICTIVENESS[topic_max] < SENSITIVITY_RESTRICTIVENESS[Sensitivity.L2_ENTITY_RESTRICTED]:
            return _format_jandi_reply(
                store,
                topic_id=topic_id,
                external_user_id=external_user_id,
                user_id=user.user_id,
                command=cmd,
                request_text=raw_text,
                body="[토픽 권한 상한 초과] 승인 대기 목록은 웹 콘솔(/evolve)에서 확인하세요.",
                decision_code="topic_ceiling_exceeded_link_only",
            )
        pending = [
            p for p in list_proposals(store)
            if p["status"] == "pending_hitl"
            and (
                user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE)
                or "*" in user.allowed_domains
                or str(p.get("domain") or "") in user.allowed_domains
            )
        ]
        if not pending:
            msg = "현재 승인 대기 중인 자가발전 제안이 없습니다."
        else:
            msg = "\n".join(f"- [{p['id']}] {p['title']} (domain={p['domain']})" for p in pending[:5])
        return _format_jandi_reply(
            store,
            topic_id=topic_id,
            external_user_id=external_user_id,
            user_id=user.user_id,
            command=cmd,
            request_text=raw_text,
            body=msg,
            decision_code="allow:jandi_approval_list",
        )

    return _format_jandi_reply(
        store,
        topic_id=topic_id,
        external_user_id=external_user_id,
        user_id=user.user_id,
        command=cmd or "unknown",
        request_text=raw_text,
        body="지원 명령: /인증 <OTP>, /찾기 <검색어>, /기록 <내용>, /요약 [법인], /피드백 [태그] <내용>, /승인목록",
        decision_code="deny:unknown_command",
    )
