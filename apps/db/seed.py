"""100% synthetic workspace seed for local Windows verification and Mac mini onboarding."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from harness.fixtures.synthetic_pack import (
    SAMPLE_IBCS_HTML,
    build_synthetic_mso_rows,
    build_synthetic_phi_records,
)

from apps.archive.scanner import ingest_dental_rows, ingest_mso_rows, ingest_raw_file
from apps.connectors.base import save_cursor
from apps.connectors.jandi import seed_default_jandi_topics
from apps.core.authz import Role, Sensitivity
from apps.core.eval_gate import CircuitBreaker
from apps.core.paths import AppPaths
from apps.db.store import DatabaseStore
from apps.evolve.engine import (
    create_and_evaluate_proposal,
    seed_baseline_memories,
    submit_signal,
)
from apps.reports.builder import (
    build_daily_flash_snapshot,
    build_ir_pack_snapshot,
    build_monthly_board_snapshot,
)

DEFAULT_DEMO_PASSWORD = "MoaMiniDemo!2026"
DEFAULT_DEMO_SALT = b"moa-mini-local-synthetic-salt-32"


def seed_demo_workspace(
    store: DatabaseStore,
    paths: AppPaths,
    contracts_dir: Path,
    *,
    phi_salt: bytes = DEFAULT_DEMO_SALT,
    demo_password: str = DEFAULT_DEMO_PASSWORD,
) -> dict[str, Any]:
    """Populate synthetic users, Bronze/Silver/FTS5 archive items, snapshots, and initial evolve loop."""
    store.init_schema()

    future_exp = datetime.now(timezone.utc) + timedelta(days=90)
    demo_users = [
        ("admin", "시스템 관리자", Role.SUPER_ADMIN, ("*",), ("*",), None),
        ("ceo", "서재훈 대표", Role.EXECUTIVE, ("*",), ("*",), None),
        ("gangnam_lead", "강남원장", Role.CLINIC_LEAD, ("KR_TU_GANGNAM",), ("dental",), None),
        ("hq_ops", "본사 운영팀장", Role.HQ_MANAGER, ("*",), ("dental", "mso", "ir", "ops"), None),
        ("staff_gn", "강남 코디네이터", Role.STAFF, ("KR_TU_GANGNAM",), ("dental",), None),
        ("investor_vc", "글로벌 VC 심사역", Role.INVESTOR, (), ("ir",), future_exp),
        ("partner_design", "외부 디자인 파트너", Role.EXTERNAL_PARTNER, (), ("design",), None),
    ]
    for uid, name, role, ents, doms, exp in demo_users:
        store.upsert_user(
            user_id=uid,
            display_name=name,
            role=role,
            password=demo_password,
            allowed_entities=ents,
            allowed_domains=doms,
            is_active=True,
            expires_at=exp,
        )

    dental_contract = contracts_dir / "schemas" / "dental_billing.odcs.yaml"
    mso_contract = contracts_dir / "schemas" / "mso_monthly.odcs.yaml"

    dental_res = ingest_dental_rows(
        store,
        build_synthetic_phi_records(50),
        salt=phi_salt,
        contract_path=dental_contract,
    )
    mso_res = ingest_mso_rows(
        store,
        build_synthetic_mso_rows(),
        contract_path=mso_contract,
    )

    synthetic_docs = [
        {
            "item_id": "doc_notion_sop_01",
            "source_type": "notion",
            "domain": "dental",
            "entity_id": "KR_TU_GANGNAM",
            "sensitivity": Sensitivity.L3_INTERNAL,
            "title": "노션 표준진료 SOP — 초진 상담 및 제로네이트 브리핑",
            "filename": "notion_초진상담_SOP.md",
            "raw_bytes": (
                "강남점 초진 상담 표준 매뉴얼. 상담 동의율 목표 72% 이상 유지. "
                "환자 개인식별정보는 브론즈 금고에만 보관한다."
            ).encode("utf-8"),
            "is_locked": False,
            "is_ir_published": False,
            "granted": (),
        },
        {
            "item_id": "doc_figma_design_01",
            "source_type": "figma",
            "domain": "design",
            "entity_id": None,
            "sensitivity": Sensitivity.L3_INTERNAL,
            "title": "피그마 제로네이트 비주얼 시스템 v1.9 (TU & MARTH)",
            "filename": "figma_zeronate_visual_v19.md",
            "raw_bytes": (
                "TU Orange #ff4d00, Warm Black #1a1612, Canvas #f4f4f4, MARTH Gold #c69371, "
                "로컬 Pretendard/Condor 및 tabular-nums 적용. A4 가로 IR 덱 규격."
            ).encode("utf-8"),
            "is_locked": False,
            "is_ir_published": False,
            "granted": ("partner_design",),
        },
        {
            "item_id": "doc_daou_gangnam_01",
            "source_type": "daou",
            "domain": "dental",
            "entity_id": "KR_TU_GANGNAM",
            "sensitivity": Sensitivity.L2_ENTITY_RESTRICTED,
            "title": "다우오피스 결재 — 강남점 4월 기공소 정산 내역",
            "filename": "daou_gangnam_lab_settlement.md",
            "raw_bytes": (
                "강남점 4월 기공료 정산 및 비급여 보철 원가 검토 품의. "
                "담당 문의 010-0000-1234 확인 요청."
            ).encode("utf-8"),
            "is_locked": False,
            "is_ir_published": False,
            "granted": (),
        },
        {
            "item_id": "doc_jandi_tokyo_01",
            "source_type": "jandi",
            "domain": "dental",
            "entity_id": "JP_TOKYO_01",
            "sensitivity": Sensitivity.L2_ENTITY_RESTRICTED,
            "title": "잔디 도쿄점 개원 준비 토픽 — JPY 수가 및 인력 계획",
            "filename": "jandi_tokyo_opening.md",
            "raw_bytes": (
                "JP_TOKYO_01 도쿄 거점 비급여 보철 단가표 및 현지 치위생사 채용 진행 상황."
            ).encode("utf-8"),
            "is_locked": False,
            "is_ir_published": False,
            "granted": (),
        },
        {
            "item_id": "doc_kakao_exec_01",
            "source_type": "kakao",
            "domain": "mso",
            "entity_id": "KR_MSO_HQ",
            "sensitivity": Sensitivity.L1_CONFIDENTIAL,
            "title": "카카오톡 임원방 — MSO 임원 급여 및 지분 M&A 초안",
            "filename": "kakao_exec_confidential.txt",
            "raw_bytes": (
                "임원 보상 체계 개편 및 일본 법인 투자 지분 구조 협상 대외비 메모."
            ).encode("utf-8"),
            "is_locked": False,
            "is_ir_published": False,
            "granted": (),
        },
        {
            "item_id": "doc_ir_published_01",
            "source_type": "file",
            "domain": "ir",
            "entity_id": "GLOBAL",
            "sensitivity": Sensitivity.L4_IR_PUBLISHED,
            "title": "Zeronate Series A Investor Data Room Summary (2026-04 Locked)",
            "filename": "zeronate_ir_2026_04_locked.md",
            "raw_bytes": (
                "Zeronate Global MSO Unit Economics (KR + JP). Revenue 450M KRW, "
                "Gross Margin 60.0%, EBITDA 120M KRW. Immutable snapshot locked for DD."
            ).encode("utf-8"),
            "is_locked": True,
            "is_ir_published": True,
            "granted": (),
        },
        {
            "item_id": "doc_ir_draft_02",
            "source_type": "file",
            "domain": "ir",
            "entity_id": "GLOBAL",
            "sensitivity": Sensitivity.L4_IR_PUBLISHED,
            "title": "Zeronate 2026-05 IR 초안 (미잠금 내부 검토본)",
            "filename": "zeronate_ir_2026_05_draft.md",
            "raw_bytes": (
                "2026-05 IR 데이터룸 초안. 대표이사 최종 잠금 승인 전까지 외부 투자자 비공개."
            ).encode("utf-8"),
            "is_locked": False,
            "is_ir_published": False,
            "granted": (),
        },
    ]

    for doc in synthetic_docs:
        ingest_raw_file(
            store,
            paths,
            item_id=str(doc["item_id"]),
            source_type=str(doc["source_type"]),
            domain=str(doc["domain"]),
            entity_id=doc["entity_id"],
            sensitivity=doc["sensitivity"],
            title=str(doc["title"]),
            filename=str(doc["filename"]),
            raw_bytes=bytes(doc["raw_bytes"]),
            salt=phi_salt,
            is_locked=bool(doc["is_locked"]),
            is_ir_published=bool(doc["is_ir_published"]),
            granted_user_ids=tuple(doc["granted"]),
            period_ym="2026-04",
        )

    daily_snap = build_daily_flash_snapshot(store, period="2026-04-30", entity_id="KR_TU_GANGNAM")
    monthly_snap = build_monthly_board_snapshot(store, period="2026-04")
    build_ir_pack_snapshot(
        store,
        period="2026-04",
        lang="ko",
        currency="KRW",
        is_locked=True,
        is_ir_published=True,
        locked_by="ceo",
    )
    build_ir_pack_snapshot(
        store,
        period="2026-04",
        lang="en",
        currency="USD",
        is_locked=True,
        is_ir_published=True,
        locked_by="ceo",
    )
    build_ir_pack_snapshot(
        store,
        period="2026-04",
        lang="ja",
        currency="USD",
        is_locked=True,
        is_ir_published=True,
        locked_by="ceo",
    )

    memories_count = seed_baseline_memories(store, contracts_dir / "memories" / "baseline_memories.json")
    seed_default_jandi_topics(store)
    for conn_name in ("notion", "figma", "daou", "jandi", "kakao_export"):
        save_cursor(store, conn_name, cursor_value=None, items_synced=0, status="ready")
    from apps.market.hub import ensure_default_market_datasets

    ensure_default_market_datasets(store)

    ceo_user = store.get_user_principal("ceo")
    if ceo_user is not None:
        sig = submit_signal(
            store,
            ceo_user,
            source="report_feedback",
            tag="kpi_formula",
            report_id=daily_snap["id"],
            domain="dental",
            note="강남점 비급여 매출 비중과 환자 1인당 객단가 추이를 함께 비교 표기해 주세요.",
        )
        breaker = CircuitBreaker(max_strikes=3)
        golden = {"net_revenue": 1720000.0, "non_covered_ratio": 81.4}
        candidate = {"net_revenue": 1720000.0, "non_covered_ratio": 81.4, "asp_usd": 1253.15}
        from harness.fixtures.synthetic_pack import build_synthetic_dental_silver_rows

        create_and_evaluate_proposal(
            store,
            signal_id=sig["id"],
            domain="dental",
            title="비급여 비중 + 환자 객단가(ASP USD) 병기 개선안 v2",
            sql_text=(
                "SELECT entity_id, SUM(total_amount - refund_amount) AS net_revenue, "
                "SUM(amount_reporting_usd) / NULLIF(COUNT(DISTINCT patient_token), 0) AS asp_usd "
                "FROM silver_dental_billing GROUP BY entity_id"
            ),
            modified_kpi_keys={"asp_usd"},
            candidate_rows=build_synthetic_dental_silver_rows(),
            candidate_metrics=candidate,
            golden_metrics=golden,
            contract_path=dental_contract,
            html_output=SAMPLE_IBCS_HTML,
            breaker=breaker,
        )

    return {
        "users_seeded": len(demo_users),
        "dental_rows": dental_res["rows_ingested"],
        "mso_rows": mso_res["rows_ingested"],
        "archive_docs": len(synthetic_docs),
        "daily_snapshot": daily_snap["id"],
        "monthly_snapshot": monthly_snap["id"],
        "baseline_memories": memories_count,
    }
