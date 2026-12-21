"""Official KakaoTalk connector: .txt export parser + Kakao Biz Channel 1:1 OTP skill."""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

from apps.archive.scanner import ingest_raw_file
from apps.archive.search import search_archive
from apps.connectors.base import assert_no_phi_outbound, record_messenger_event, save_cursor
from apps.connectors.otp import consume_messenger_otp, resolve_bound_user
from apps.core.authz import ResourceContext, Role, Sensitivity, decide_access
from apps.core.paths import AppPaths
from apps.core.phi_gate import pseudonymize_id
from apps.db.store import DatabaseStore
from apps.evolve.engine import submit_signal
from apps.reports.builder import compute_dental_kpis, compute_mso_kpis, list_snapshots

_KAKAO_PC_LINE_RE = re.compile(r"^\[([^\]]+)\]\s+\[([^\]]+)\]\s+(.*)$")
_KAKAO_MOBILE_LINE_RE = re.compile(r"^(\d{4}\.\s*\d{1,2}\.\s*\d{1,2}\.\s*[^,]+),\s*([^:]+?)\s*:\s*(.*)$")
_DECISION_KEYWORDS = ("확정", "결론", "승인", "진행", "DECISION", "합의")

_INTERNAL_ROLES = {
    Role.SUPER_ADMIN,
    Role.EXECUTIVE,
    Role.CLINIC_LEAD,
    Role.HQ_MANAGER,
    Role.STAFF,
}


def parse_kakao_txt_export(
    store: DatabaseStore,
    paths: AppPaths,
    *,
    filename: str,
    raw_text: str,
    domain: str,
    entity_id: str | None,
    sensitivity: Sensitivity,
    salt: bytes,
    item_id: str | None = None,
) -> dict[str, Any]:
    """Parse official KakaoTalk .txt chat exports, pseudonymize speakers, and ingest cleanly."""
    if sensitivity == Sensitivity.L0_BRONZE_PHI:
        raise ValueError("deny:kakao_cannot_ingest_l0_phi")

    messages: list[tuple[str, str]] = []
    decisions: list[str] = []
    speakers: set[str] = set()

    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        m_pc = _KAKAO_PC_LINE_RE.match(stripped)
        m_mob = _KAKAO_MOBILE_LINE_RE.match(stripped)
        if m_pc:
            speaker, body = m_pc.group(1).strip(), m_pc.group(3).strip()
        elif m_mob:
            speaker, body = m_mob.group(2).strip(), m_mob.group(3).strip()
        else:
            continue
        speaker_tok = pseudonymize_id(speaker, salt)
        speakers.add(speaker_tok)
        messages.append((speaker_tok, body))
        if any(kw in body for kw in _DECISION_KEYWORDS):
            decisions.append(f"- {speaker_tok}: {body}")

    structured_lines = [
        f"KakaoTalk Export Summary (messages={len(messages)}, speakers={len(speakers)})",
        "",
        "## Decision Lines",
        *(decisions or ["- (주요 결정 키워드 없음)"]),
        "",
        "## Conversation Transcript (Pseudonymized Speakers)",
        *(f"- {spk}: {msg}" for spk, msg in messages),
    ]
    if not messages:
        structured_lines.append(raw_text.strip())

    digest = hashlib.sha256(f"{filename}:{raw_text[:200]}".encode("utf-8")).hexdigest()[:12]
    clean_item_id = item_id or f"kakao_exp_{digest}"
    ing = ingest_raw_file(
        store,
        paths,
        item_id=clean_item_id,
        source_type="kakao",
        domain=domain,
        entity_id=entity_id,
        sensitivity=sensitivity,
        title=f"카카오톡 내보내기 — {filename}",
        filename=filename,
        raw_bytes="\n".join(structured_lines).encode("utf-8"),
        salt=salt,
    )
    save_cursor(
        store,
        "kakao_export",
        cursor_value=clean_item_id,
        items_synced=1,
        status="ok",
    )
    store.log_audit(
        "system_kakao_export",
        "connector_sync",
        "kakao_export",
        clean_item_id,
        "allow:kakao_export_ingested",
        {"messages_parsed": len(messages), "decisions_found": len(decisions)},
    )
    return {
        "item_id": ing["item_id"],
        "messages_parsed": len(messages),
        "speakers_pseudonymized": len(speakers),
        "decisions_found": len(decisions),
        "lineage_sha256": ing["lineage_sha256"],
    }


def _skill_response(
    store: DatabaseStore,
    *,
    external_user_id: str,
    user_id: str | None,
    command: str,
    utterance: str,
    reply_text: str,
    decision_code: str,
    status: int = 200,
) -> dict[str, Any]:
    safe_reply = assert_no_phi_outbound(reply_text, channel="kakao_biz")
    record_messenger_event(
        store,
        channel="kakao",
        direction="bi",
        topic_id="kakao_biz_1on1",
        external_user_id=external_user_id,
        user_id=user_id,
        command=command,
        request_text=utterance,
        response_text=safe_reply,
        decision_code=decision_code,
    )
    store.log_audit(
        user_id or f"ext:{external_user_id}",
        "kakao_biz_skill",
        "kakao_channel",
        external_user_id,
        decision_code,
        {"command": command},
    )
    return {
        "status": status,
        "version": "2.0",
        "template": {
            "outputs": [
                {"simpleText": {"text": safe_reply}},
            ]
        },
        "meta": {"decision_code": decision_code},
    }


def handle_kakao_biz_webhook(
    store: DatabaseStore,
    payload: dict[str, Any],
    *,
    expected_token: str | None = None,
) -> dict[str, Any]:
    """Handle official Kakao i OpenBuilder 1:1 Biz Channel Skill v2.0 webhook."""
    user_req = payload.get("userRequest") or {}
    user_obj = user_req.get("user") or {}
    external_user_id = str(user_obj.get("id") or payload.get("user_id") or "kakao_anon").strip()
    utterance = str(user_req.get("utterance") or payload.get("utterance") or "").strip()

    if not expected_token:
        return _skill_response(
            store,
            external_user_id=external_user_id,
            user_id=None,
            command="auth",
            utterance=utterance,
            reply_text="카카오 스킬 인증 토큰이 서버에 설정되지 않았습니다.",
            decision_code="deny:webhook_token_unconfigured",
            status=401,
        )
    provided = str(payload.get("token") or "")
    if not hmac.compare_digest(provided, expected_token):
        return _skill_response(
            store,
            external_user_id=external_user_id,
            user_id=None,
            command="auth",
            utterance=utterance,
            reply_text="카카오 스킬 인증 토큰이 유효하지 않습니다.",
            decision_code="deny:invalid_webhook_token",
            status=401,
        )

    parts = utterance.split(None, 1)
    raw_cmd = parts[0].lstrip("/").strip() if parts else ""
    arg = parts[1].strip() if len(parts) > 1 else ""

    if raw_cmd == "인증":
        ok, code, uid = consume_messenger_otp(
            store,
            channel="kakao",
            external_user_id=external_user_id,
            otp_code=arg,
        )
        msg = (
            f"카카오 비즈니스 채널이 MOA-Mini 계정({uid})에 연결되었습니다."
            if ok
            else f"OTP 확인 실패 ({code}). 웹 콘솔에서 새 OTP를 발급하세요."
        )
        return _skill_response(
            store,
            external_user_id=external_user_id,
            user_id=uid,
            command="인증",
            utterance=utterance,
            reply_text=msg,
            decision_code=code,
            status=200 if ok else 401,
        )

    user = resolve_bound_user(store, channel="kakao", external_user_id=external_user_id)
    if user is None:
        return _skill_response(
            store,
            external_user_id=external_user_id,
            user_id=None,
            command=raw_cmd or "unbound",
            utterance=utterance,
            reply_text="미인증 계정입니다. MOA-Mini 웹 콘솔(/messenger)에서 OTP 발급 후 `인증 <6자리코드>`를 입력하세요.",
            decision_code="deny:unbound_identity",
            status=401,
        )

    liveness = decide_access(user, ResourceContext(Sensitivity.L3_INTERNAL, domain="ops"), action="read")
    if not liveness.allowed and liveness.code == "deny:account_inactive_or_expired":
        return _skill_response(
            store,
            external_user_id=external_user_id,
            user_id=user.user_id,
            command=raw_cmd or "auth",
            utterance=utterance,
            reply_text="비활성화되었거나 만료된 계정입니다.",
            decision_code=liveness.code,
            status=403,
        )

    if raw_cmd == "찾기":
        if not arg:
            return _skill_response(
                store,
                external_user_id=external_user_id,
                user_id=user.user_id,
                command="찾기",
                utterance=utterance,
                reply_text="사용법: 찾기 <검색어>",
                decision_code="deny:empty_query",
            )
        hits = search_archive(store, user, arg, limit=3, log_zero_hit=True)
        if not hits:
            reply = f"권한 범위 내에서 '{arg}' 검색 결과가 없습니다."
        else:
            reply = "\n".join(f"- {h['title']}: {h['summary'][:80]}" for h in hits)
        return _skill_response(
            store,
            external_user_id=external_user_id,
            user_id=user.user_id,
            command="찾기",
            utterance=utterance,
            reply_text=reply,
            decision_code="allow:kakao_search",
        )

    if raw_cmd == "요약":
        if user.role == Role.INVESTOR:
            locked_ir = [
                s
                for s in list_snapshots(store, report_type="ir_pack")
                if s["is_locked"] and s["is_ir_published"]
            ]
            if not locked_ir:
                return _skill_response(
                    store,
                    external_user_id=external_user_id,
                    user_id=user.user_id,
                    command="요약",
                    utterance=utterance,
                    reply_text="현재 공개 잠금된 IR 스냅샷이 없습니다.",
                    decision_code="allow:kakao_ir_empty",
                )
            snap = locked_ir[0]
            k = snap["kpis"]
            reply = (
                f"[공개 IR 요약 · {snap['period']}]\n"
                f"- Revenue: ₩{k.get('revenue_krw', 0):,.0f} (${k.get('revenue_usd', 0):,.2f})\n"
                f"- EBITDA: ₩{k.get('ebitda_krw', 0):,.0f}"
            )
            return _skill_response(
                store,
                external_user_id=external_user_id,
                user_id=user.user_id,
                command="요약",
                utterance=utterance,
                reply_text=reply,
                decision_code="allow:kakao_ir_summary",
            )

        if user.role == Role.EXTERNAL_PARTNER:
            return _skill_response(
                store,
                external_user_id=external_user_id,
                user_id=user.user_id,
                command="요약",
                utterance=utterance,
                reply_text="외부 파트너 계정은 KPI 요약을 조회할 수 없습니다.",
                decision_code="deny:role_not_permitted",
                status=403,
            )

        if user.role in (Role.CLINIC_LEAD, Role.STAFF):
            concrete_entities = sorted(e for e in user.allowed_entities if e != "*")
            entity = concrete_entities[0] if concrete_entities else None
            if not entity:
                return _skill_response(
                    store,
                    external_user_id=external_user_id,
                    user_id=user.user_id,
                    command="요약",
                    utterance=utterance,
                    reply_text="할당된 거점 권한이 없습니다.",
                    decision_code="deny:entity_mismatch",
                    status=403,
                )
            kpi = compute_dental_kpis(store, entity_id=entity)
            reply = (
                f"[{kpi['entity_id']} KPI 요약]\n"
                f"- 순매출: ₩{kpi['net_revenue_krw']:,.0f}\n"
                f"- 비급여 비중: {kpi['non_covered_ratio']}%"
            )
            return _skill_response(
                store,
                external_user_id=external_user_id,
                user_id=user.user_id,
                command="요약",
                utterance=utterance,
                reply_text=reply,
                decision_code="allow:kakao_clinic_summary",
            )

        mso = compute_mso_kpis(store)
        reply = (
            "[MSO 경영 요약]\n"
            f"- 매출: ₩{mso['revenue_krw']:,.0f}\n"
            f"- EBITDA: ₩{mso['ebitda_krw']:,.0f}"
        )
        return _skill_response(
            store,
            external_user_id=external_user_id,
            user_id=user.user_id,
            command="요약",
            utterance=utterance,
            reply_text=reply,
            decision_code="allow:kakao_mso_summary",
        )

    if raw_cmd == "피드백":
        if user.role not in _INTERNAL_ROLES:
            return _skill_response(
                store,
                external_user_id=external_user_id,
                user_id=user.user_id,
                command="피드백",
                utterance=utterance,
                reply_text="외부 계정은 피드백을 등록할 수 없습니다.",
                decision_code="deny:role_not_permitted",
                status=403,
            )
        if not arg:
            return _skill_response(
                store,
                external_user_id=external_user_id,
                user_id=user.user_id,
                command="피드백",
                utterance=utterance,
                reply_text="사용법: 피드백 <개선 요청 내용>",
                decision_code="deny:empty_feedback",
            )
        sig = submit_signal(
            store,
            user,
            source="messenger_diff",
            tag="narrative",
            report_id=None,
            domain="mso",
            note=arg,
        )
        return _skill_response(
            store,
            external_user_id=external_user_id,
            user_id=user.user_id,
            command="피드백",
            utterance=utterance,
            reply_text=f"피드백 신호가 접수되었습니다 ({sig['id']}).",
            decision_code="allow:kakao_feedback",
        )

    return _skill_response(
        store,
        external_user_id=external_user_id,
        user_id=user.user_id,
        command=raw_cmd or "help",
        utterance=utterance,
        reply_text="지원 명령: 인증 <OTP>, 찾기 <검색어>, 요약, 피드백 <내용>",
        decision_code="allow:kakao_help",
    )
