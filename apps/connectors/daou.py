"""DaouOffice IMAP/SMTP official boundary connector with monotonic UID cursor and PHI gate."""

from __future__ import annotations

from email import message_from_bytes, policy
from typing import Any

from apps.archive.scanner import ingest_raw_file
from apps.connectors.base import assert_no_phi_outbound, get_cursor, save_cursor
from apps.core.authz import Sensitivity
from apps.core.paths import AppPaths
from apps.db.store import DatabaseStore


def build_synthetic_daou_messages() -> list[dict[str, Any]]:
    """Return synthetic DaouOffice approval/email payloads for local verification."""
    return [
        {
            "uid": 1001,
            "subject": "다우오피스 결재 완료 — 강남점 5월 기공소 단가 협약",
            "sender": "lab-desk@example.invalid",
            "body": (
                "강남점 기공소 단가 4% 절감 협약 품의 완료. "
                "담당 연락처 010-0000-5555 및 결재 회계 코드 KRG-LAB-05."
            ),
            "domain": "dental",
            "entity_id": "KR_TU_GANGNAM",
            "sensitivity": Sensitivity.L2_ENTITY_RESTRICTED.value,
            "received_at": "2026-04-21T11:00:00Z",
        },
        {
            "uid": 1002,
            "subject": "다우오피스 전사 공지 — 2026 보안 및 개인정보 처리 지침",
            "sender": "sec-ops@example.invalid",
            "body": (
                "모든 임직원은 원시 환자 차트를 사내 메신저로 직접 전달하지 말고 "
                "MOA-Mini 아카이브 링크만 공유한다."
            ),
            "domain": "ops",
            "entity_id": None,
            "sensitivity": Sensitivity.L3_INTERNAL.value,
            "received_at": "2026-04-21T11:30:00Z",
        },
    ]


def _extract_eml_fields(raw_eml: bytes) -> tuple[str, str, str]:
    msg = message_from_bytes(raw_eml, policy=policy.default)
    subject = str(msg.get("Subject") or "Untitled Mail")
    sender = str(msg.get("From") or "unknown@example.invalid")
    body_text = ""
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain":
                body_text = str(part.get_content())
                break
    else:
        body_text = str(msg.get_content())
    return subject, sender, body_text


def sync_daou_messages(
    store: DatabaseStore,
    paths: AppPaths,
    messages: list[dict[str, Any]],
    *,
    salt: bytes,
) -> dict[str, Any]:
    """Incrementally ingest DaouOffice IMAP messages using monotonic integer UID cursor."""
    raw_cursor = get_cursor(store, "daou")
    last_uid = int(raw_cursor) if raw_cursor and raw_cursor.isdigit() else 0

    sorted_msgs = sorted(messages, key=lambda m: int(m["uid"]))
    synced_ids: list[str] = []
    max_uid = last_uid

    for msg in sorted_msgs:
        uid = int(msg["uid"])
        if uid <= last_uid:
            continue
        sens = Sensitivity(str(msg.get("sensitivity", Sensitivity.L2_ENTITY_RESTRICTED.value)))
        if sens == Sensitivity.L0_BRONZE_PHI:
            raise ValueError("deny:daou_cannot_ingest_l0_phi")

        if "raw_eml" in msg and isinstance(msg["raw_eml"], (bytes, bytearray)):
            subject, sender, body_text = _extract_eml_fields(bytes(msg["raw_eml"]))
        else:
            subject = str(msg.get("subject", f"Daou UID {uid}"))
            sender = str(msg.get("sender", "unknown@example.invalid"))
            body_text = str(msg.get("body", ""))

        raw_doc = f"Subject: {subject}\nFrom: {sender}\n\n{body_text}\n".encode("utf-8")
        item_id = f"daou_uid_{uid}"
        ingest_raw_file(
            store,
            paths,
            item_id=item_id,
            source_type="daou",
            domain=str(msg.get("domain", "ops")),
            entity_id=msg.get("entity_id"),
            sensitivity=sens,
            title=subject,
            filename=f"daou_uid_{uid}.md",
            raw_bytes=raw_doc,
            salt=salt,
        )
        synced_ids.append(item_id)
        if uid > max_uid:
            max_uid = uid

    save_cursor(
        store,
        "daou",
        cursor_value=str(max_uid),
        items_synced=len(synced_ids),
        status="ok",
    )
    store.log_audit(
        "system_daou_sync",
        "connector_sync",
        "daou",
        str(max_uid),
        "allow:daou_synced",
        {"items_synced": len(synced_ids)},
    )
    return {
        "connector": "daou",
        "items_synced": len(synced_ids),
        "synced_ids": synced_ids,
        "cursor": str(max_uid),
    }


def format_daou_smtp_notice(
    *,
    recipient_email: str,
    subject: str,
    summary_lines: list[str],
    report_link: str,
    sensitivity: Sensitivity,
) -> dict[str, Any]:
    """Prepare a fail-closed, PHI-free SMTP approval/report notice (link-only for L1)."""
    if sensitivity == Sensitivity.L0_BRONZE_PHI:
        raise ValueError("deny:smtp_l0_phi_blocked")

    assert_no_phi_outbound(subject, channel="daou_smtp")
    if sensitivity == Sensitivity.L1_CONFIDENTIAL:
        body = (
            "대외비(L1) 보고서가 업데이트되었습니다. 보안 정책에 따라 본문 수치는 생략됩니다.\n"
            f"확인 경로 (재인증 필요): {report_link}"
        )
    else:
        joined = "\n".join(f"- {line.strip()}" for line in summary_lines if line.strip())
        assert_no_phi_outbound(joined, channel="daou_smtp")
        body = f"{joined}\n\n상세 확인: {report_link}".strip()

    return {
        "to": recipient_email.strip(),
        "subject": subject.strip(),
        "body": body,
        "sensitivity": sensitivity.value,
        "link_only": sensitivity == Sensitivity.L1_CONFIDENTIAL,
    }
