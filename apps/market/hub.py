"""Self-Service Data Market core engine enforcing SQL-level 3D RBAC, Multi-Axis Taxonomy, ODCS DQ, and Zero-PHI exports."""

from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import math
import re
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from apps.archive.search import get_archive_item, search_archive
from apps.connectors.collector import ensure_default_departments, list_departments
from apps.core.authz import (
    ResourceContext,
    Role,
    Sensitivity,
    UserPrincipal,
    build_visible_where_clause,
    decide_access,
)
from apps.core.odcs import load_odcs_contract, run_dq_checks
from apps.core.paths import AppPaths, nfc_name, safe_join
from apps.core.phi_gate import sanitize_record_for_silver, scan_text_for_phi
from apps.db.store import DatabaseStore, utc_iso, utc_now
from apps.reports.builder import build_daily_flash_snapshot, build_monthly_board_snapshot
from apps.reports.charts import (
    render_mix_donut_svg,
    render_mso_pl_svg,
    render_provider_bar_svg,
)

_INTERNAL_UPLOAD_ROLES = {
    Role.SUPER_ADMIN,
    Role.EXECUTIVE,
    Role.HQ_MANAGER,
    Role.CLINIC_LEAD,
    Role.STAFF,
}

_TAXONOMY_MANAGE_ROLES = {
    Role.SUPER_ADMIN,
    Role.EXECUTIVE,
    Role.HQ_MANAGER,
    Role.CLINIC_LEAD,
}

_CATEGORY_ADMIN_ROLES = {
    Role.SUPER_ADMIN,
    Role.EXECUTIVE,
    Role.HQ_MANAGER,
}

_GRANT_ADMIN_ROLES = {
    Role.SUPER_ADMIN,
    Role.EXECUTIVE,
}

VALID_REFRESH_CYCLES: tuple[str, ...] = ("실시간", "일별", "주간", "월별", "분기·연간", "수시")

_DECISION_KEYWORDS: tuple[str, ...] = (
    "확정",
    "결론",
    "승인",
    "합의",
    "결정",
    "공지",
    "마감",
    "변경",
    "DECISION",
)

_DENTAL_SORT_COLUMNS: dict[str, str] = {
    "paid_date": "paid_date",
    "entity_id": "entity_id",
    "receipt_no": "receipt_no",
    "provider_code": "provider_code",
    "total_amount": "total_amount",
    "non_covered_amount": "non_covered_amount",
    "covered_amount": "covered_amount",
    "amount_reporting_usd": "amount_reporting_usd",
}

_MSO_SORT_COLUMNS: dict[str, str] = {
    "report_month": "report_month",
    "entity_id": "entity_id",
    "revenue": "revenue",
    "ebitda": "ebitda",
    "cash_balance": "cash_balance",
    "ar_overdue_30d": "ar_overdue_30d",
    "amount_reporting_usd": "amount_reporting_usd",
}

DEFAULT_MARKET_CATEGORIES: tuple[dict[str, Any], ...] = (
    {
        "category_code": "clinical_billing",
        "name": "진료 · 수납 원장",
        "description": "거점별 일일 수납, 급여·비급여 실적 및 의료진별 정형 원장",
        "sort_order": 10,
    },
    {
        "category_code": "finance_mso",
        "name": "재무 · 손익 · 정산",
        "description": "MSO 월간 손익, 보유 현금, 기공소·거래처 비용 정산 데이터",
        "sort_order": 20,
    },
    {
        "category_code": "clinical_sop",
        "name": "임상 · 운영 매뉴얼",
        "description": "초진 상담 표준진료 SOP, 임상 프로토콜, 지점 운영 문서 위키",
        "sort_order": 30,
    },
    {
        "category_code": "decision_comm",
        "name": "회의 · 의사결정 채널",
        "description": "텔레그램·카카오톡·잔디 주요 확정·승인 의사결정 로그",
        "sort_order": 40,
    },
    {
        "category_code": "strategy_ir",
        "name": "전략 · 브랜드 · IR",
        "description": "투자자 데이터룸(IR), 브랜드 비주얼 가이드 및 신규 거점 기획",
        "sort_order": 50,
    },
)

DEFAULT_MARKET_DATASETS: tuple[dict[str, Any], ...] = (
    {
        "id": "ds_dental_billing",
        "title": "치과 거점별 가명화 수납 원장",
        "summary": "거점별 일일 급여·비급여·환불 수납 내역 (환자 식별자 pt_ 가명화 및 ODCS 수식 검증 완료)",
        "dataset_kind": "structured_table",
        "category_code": "clinical_billing",
        "source_channel": "EMR · CSV/XLSX",
        "refresh_cycle": "일별",
        "tags": ["수납원장", "비급여", "가명화pt", "일일마감"],
        "domain": "dental",
        "entity_id": None,
        "sensitivity": Sensitivity.L2_ENTITY_RESTRICTED.value,
        "contract_id": "dental_billing",
        "source_config": {"table": "silver_dental_billing", "primary_date": "paid_date"},
        "owner_dept_code": "ops_support",
    },
    {
        "id": "ds_mso_monthly",
        "title": "전사 MSO 월간 손익·현금 원장",
        "summary": "본부 월간 매출·직접원가·판관비·EBITDA·보유 현금 및 30일 이상 연체 채권 정산 원장",
        "dataset_kind": "structured_table",
        "category_code": "finance_mso",
        "source_channel": "ERP · 월마감 CSV",
        "refresh_cycle": "월별",
        "tags": ["손익원장", "EBITDA", "현금흐름", "MSO본사"],
        "domain": "mso",
        "entity_id": "KR_MSO_HQ",
        "sensitivity": Sensitivity.L2_ENTITY_RESTRICTED.value,
        "contract_id": "mso_monthly",
        "source_config": {"table": "silver_mso_monthly", "primary_date": "report_month"},
        "owner_dept_code": "data_team",
    },
    {
        "id": "ds_ops_settlement_docs",
        "title": "지점 기공·원가 결재 문서함",
        "summary": "기공소 정산 내역, 비급여 보철 원가 검토 품의 및 지점 비용 결재 문서 컬렉션",
        "dataset_kind": "wiki_collection",
        "category_code": "finance_mso",
        "source_channel": "다우오피스 · 결재",
        "refresh_cycle": "월별",
        "tags": ["기공정산", "다우결재", "보철원가"],
        "domain": "dental",
        "entity_id": None,
        "sensitivity": Sensitivity.L2_ENTITY_RESTRICTED.value,
        "contract_id": "",
        "source_config": {"sources": ["daou"]},
        "owner_dept_code": "ops_support",
    },
    {
        "id": "ds_wiki_collection",
        "title": "임상·운영·IR 노션 & 문서 컬렉션",
        "summary": "부서별 노션 페이지, 표준진료 SOP, 기공 정산 품의, 비주얼 가이드 및 IR 문서 통합 위키",
        "dataset_kind": "wiki_collection",
        "category_code": "clinical_sop",
        "source_channel": "Notion · 사내문서",
        "refresh_cycle": "수시",
        "tags": ["표준SOP", "노션위키", "초진상담", "통합문서"],
        "domain": "ops",
        "entity_id": None,
        "sensitivity": Sensitivity.L3_INTERNAL.value,
        "contract_id": "",
        "source_config": {"sources": ["notion", "gdrive", "figma", "daou", "file"]},
        "owner_dept_code": "common_hq",
    },
    {
        "id": "ds_chat_collection",
        "title": "부서별 텔레그램·카카오톡 의사결정 채널",
        "summary": "진료·운영·개원 채널 대화 타임라인 및 확정·승인·결정 키워드 태깅 스트림",
        "dataset_kind": "chat_collection",
        "category_code": "decision_comm",
        "source_channel": "텔레그램 · 카톡 · 잔디",
        "refresh_cycle": "실시간",
        "tags": ["의사결정", "텔레그램", "단가확정", "회의로그"],
        "domain": "dental",
        "entity_id": None,
        "sensitivity": Sensitivity.L3_INTERNAL.value,
        "contract_id": "",
        "source_config": {"sources": ["telegram", "kakao", "jandi"]},
        "owner_dept_code": "ops_support",
    },
    {
        "id": "ds_strategy_ir_docs",
        "title": "전략 · 브랜드 · 글로벌 IR 문서함",
        "summary": "제로네이트 비주얼 시스템(TU & MARTH v1.9) 및 시리즈 A 투자자 데이터룸 공식 문서",
        "dataset_kind": "wiki_collection",
        "category_code": "strategy_ir",
        "source_channel": "Notion · Figma · IR",
        "refresh_cycle": "월별",
        "tags": ["IR데이터룸", "브랜드v1.9", "시리즈A", "전략기획"],
        "domain": "ir",
        "entity_id": None,
        "sensitivity": Sensitivity.L3_INTERNAL.value,
        "contract_id": "",
        "source_config": {"sources": ["figma", "file"], "domains": ["design", "ir"]},
        "owner_dept_code": "strategy",
    },
)

_SYNTHETIC_CHAT_MESSAGES: tuple[tuple[int, str, str, str, str, int], ...] = (
    (
        101,
        "2026-04-29",
        "2026-04-29T09:15:00+09:00",
        "강남원장",
        "4월 마지막 주 제로네이트 초진 상담 브리핑 체크리스트 공유합니다.",
        0,
    ),
    (
        102,
        "2026-04-29",
        "2026-04-29T11:40:00+09:00",
        "본사 운영팀장",
        "[결정] 강남점 5월 비급여 보철 기공소 단가 동결 및 당일 세팅 슬롯 하루 4건으로 확정합니다.",
        1,
    ),
    (
        103,
        "2026-04-30",
        "2026-04-30T10:05:00+09:00",
        "강남 코디네이터",
        "오전 예약 환자 12명 내원 완료했고 상담실 동선 점검 마쳤습니다.",
        0,
    ),
    (
        104,
        "2026-04-30",
        "2026-04-30T16:20:00+09:00",
        "서재훈 대표",
        "[승인] 2026-04 월간 마감 원장 검증 완료되어 주간 브리핑 기준 수납 목표 확정했습니다.",
        1,
    ),
)


def parse_tags_input(raw_tags: str | list[str] | None) -> list[str]:
    """Normalize comma/hash-separated tag input into a deduplicated NFC tag list."""
    if raw_tags is None:
        return []
    tokens = raw_tags if isinstance(raw_tags, list) else re.split(r"[,;\n]+", str(raw_tags))
    seen: set[str] = set()
    clean_tags: list[str] = []
    for tok in tokens:
        t = nfc_name(str(tok)).strip().lstrip("#").strip()
        t = re.sub(r"\s+", "_", t)[:24]
        if not t:
            continue
        low = t.lower()
        if low not in seen:
            seen.add(low)
            clean_tags.append(t)
        if len(clean_tags) >= 10:
            break
    return clean_tags


def _decode_tags(raw_json: Any) -> list[str]:
    if isinstance(raw_json, list):
        return [str(x) for x in raw_json if str(x).strip()]
    try:
        loaded = json.loads(str(raw_json or "[]"))
        if isinstance(loaded, list):
            return [str(x) for x in loaded if str(x).strip()]
    except Exception:
        pass
    return []


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or str(val).strip() == "":
        return default
    cleaned = str(val).strip().replace(",", "")
    num = float(cleaned)
    if not math.isfinite(num):
        raise ValueError("non_finite_number")
    return num


_ACCT_NEG_RE = re.compile(r"^\((.+)\)$")


def _try_float(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        num_f = float(val)
        return num_f if math.isfinite(num_f) else None
    raw = str(val).strip()
    if not raw or raw in ("-", "—", "N/A", "n/a", "NA"):
        return None
    neg = False
    m_neg = _ACCT_NEG_RE.match(raw)
    if m_neg:
        neg = True
        raw = m_neg.group(1).strip()
    cleaned = raw.replace(",", "").replace(" ", "")
    for sym in ("₩", "$", "¥", "€", "원", "%p", "%"):
        cleaned = cleaned.replace(sym, "")
    if not cleaned:
        return None
    try:
        num = float(cleaned)
    except ValueError:
        return None
    if not math.isfinite(num):
        return None
    return -num if neg else num


def _is_decision_text(text: str, flag: int | bool = False) -> bool:
    if bool(flag):
        return True
    upper = text.upper()
    return any(kw.upper() in upper for kw in _DECISION_KEYWORDS)


_DAILY_TITLE_RE = re.compile(r"^(?:20\d{6}|\d{6})$")
_MEETING_HINT_RE = re.compile(r"(?:회의|미팅|스크럼|싱크|컨설팅|피드백|\(\d{4}-\d{2}-\d{2}\))")
_HANDOVER_HINT_RE = re.compile(
    r"(?:인수인계|매뉴얼|메뉴얼|SOP|가이드|DAILY|WEEKLY|MONTHLY|업무정리|문서 활용|Templete|템플릿)",
    re.IGNORECASE,
)

DOC_SUBKIND_LABELS: dict[str, str] = {
    "project": "기획·프로젝트",
    "handover": "인수인계·매뉴얼",
    "meeting": "회의록·미팅",
    "daily": "일일·정기업무",
}


def classify_doc_subkind(title: str, body_clean: str = "") -> str:
    """Classify an archived document into a reader-friendly sub-category."""
    t = title.strip()
    if _DAILY_TITLE_RE.match(t) or t.startswith(("[매월]", "[월초]", "[매년]", "[주간]")):
        return "daily"
    if _HANDOVER_HINT_RE.search(t):
        return "handover"
    if _MEETING_HINT_RE.search(t) or "## Action Items" in body_clean or "회의록 작성 원칙" in body_clean:
        return "meeting"
    return "project"


def _render_period_trend_svg(series: list[dict[str, Any]], *, title_label: str, unit_hint: str = "KRW") -> str:
    """Render pure-SVG period trend horizontal bar chart without inline styles."""
    rows = series[:8]
    if not rows:
        return '<div class="notice-banner"><div>선택한 조건에 해당하는 기간별 집계 데이터가 없습니다.</div></div>'

    max_val = max(max(float(r.get("primary_sum") or 0.0), 1.0) for r in rows)
    row_h = 32
    top_pad = 14
    height = top_pad + len(rows) * row_h + 14
    bar_x = 112
    bar_max_w = 228

    parts = [
        f'<svg viewBox="0 0 470 {height}" role="img" aria-label="{html.escape(title_label, quote=True)}">',
    ]
    for idx, item in enumerate(rows):
        y = top_pad + idx * row_h
        val = max(0.0, float(item.get("primary_sum") or 0.0))
        w = max(8.0, (val / max_val) * bar_max_w)
        cls = "svg-bar-gold" if idx == 0 else "svg-bar-primary"
        period_txt = f"{item.get('period', '-')} ({int(item.get('row_count') or 0)}건)"
        if unit_hint == "USD":
            val_txt = f"${val:,.0f}"
        elif unit_hint == "COUNT":
            val_txt = f"{val:,.0f}"
        elif abs(val) >= 100_000_000:
            val_txt = f"₩{val / 100_000_000:.2f}억"
        elif abs(val) >= 10_000:
            val_txt = f"₩{val / 10_000:,.0f}만"
        else:
            val_txt = f"{val:,.0f}"
        parts.append(
            f'<text class="svg-label" x="4" y="{y + 16}">{html.escape(period_txt, quote=True)}</text>'
            f'<rect class="svg-bar-track" x="{bar_x}" y="{y + 4}" width="{bar_max_w}" height="17" rx="5" />'
            f'<rect class="{cls}" x="{bar_x}" y="{y + 4}" width="{w:.1f}" height="17" rx="5" />'
            f'<text class="svg-value" x="{bar_x + bar_max_w + 10}" y="{y + 16}">{html.escape(val_txt, quote=True)}</text>'
        )
    parts.append("</svg>")
    return '<div class="svg-chart-wrap">' + "".join(parts) + "</div>"


def ensure_default_market_datasets(store: DatabaseStore) -> None:
    """Idempotently register built-in categories, core datasets, and synthetic chat stream."""
    store.init_schema()
    ensure_default_departments(store)
    now_iso = utc_iso()

    with store.write_connection() as conn:
        ins_cat = (
            "INSERT INTO market_categories ("
            "category_code, name, description, sort_order, is_archived, created_at, updated_at"
            ") VALUES (:code, :name, :desc, :ord, 0, :ts, :ts) "
            "ON CONFLICT(category_code) DO NOTHING"
        )
        for cat in DEFAULT_MARKET_CATEGORIES:
            conn.execute(
                ins_cat,
                {
                    "code": cat["category_code"],
                    "name": cat["name"],
                    "desc": cat["description"],
                    "ord": int(cat["sort_order"]),
                    "ts": now_iso,
                },
            )

        tg_count = int(conn.execute("SELECT COUNT(*) AS cnt FROM telegram_messages").fetchone()["cnt"] or 0)
        if tg_count == 0:
            chat_key = "-10020260401"
            ins_chat = (
                "INSERT INTO telegram_chats ("
                "chat_key, chat_id, thread_id, chat_title, chat_type, dept_code, "
                "pseudonymize_speakers, source_conn_id, message_count, last_message_at, updated_at"
                ") VALUES ("
                ":chat_key, :chat_id, '', :chat_title, 'supergroup', 'ops_support', "
                "0, 'seed_demo', :msg_cnt, :last_at, :updated_at"
                ") ON CONFLICT(chat_key) DO NOTHING"
            )
            conn.execute(
                ins_chat,
                {
                    "chat_key": chat_key,
                    "chat_id": chat_key,
                    "chat_title": "강남점 진료·운영 의사결정 채널",
                    "msg_cnt": len(_SYNTHETIC_CHAT_MESSAGES),
                    "last_at": _SYNTHETIC_CHAT_MESSAGES[-1][2],
                    "updated_at": now_iso,
                },
            )
            ins_msg = (
                "INSERT INTO telegram_messages ("
                "chat_key, message_id, msg_date, msg_ts, sender_name, sender_username, "
                "reply_to_message_id, text_clean, media_label, links_json, is_decision, created_at"
                ") VALUES ("
                ":chat_key, :mid, :mdate, :mts, :sender, '', NULL, :txt, '', '[]', :is_dec, :created_at"
                ") ON CONFLICT(chat_key, message_id) DO NOTHING"
            )
            for mid, mdate, mts, sender, txt, is_dec in _SYNTHETIC_CHAT_MESSAGES:
                conn.execute(
                    ins_msg,
                    {
                        "chat_key": chat_key,
                        "mid": mid,
                        "mdate": mdate,
                        "mts": mts,
                        "sender": sender,
                        "txt": txt,
                        "is_dec": is_dec,
                        "created_at": now_iso,
                    },
                )

        dental_row = conn.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(MAX(_lineage_sha256), '') AS sha FROM silver_dental_billing"
        ).fetchone()
        mso_row = conn.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(MAX(_lineage_sha256), '') AS sha FROM silver_mso_monthly"
        ).fetchone()
        wiki_row = conn.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(MAX(lineage_sha256), '') AS sha FROM archive_items "
            "WHERE sensitivity <> 'L0_BRONZE_PHI' AND source_type NOT IN ('kakao', 'telegram')"
        ).fetchone()
        daou_row = conn.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(MAX(lineage_sha256), '') AS sha FROM archive_items "
            "WHERE sensitivity <> 'L0_BRONZE_PHI' AND source_type = 'daou'"
        ).fetchone()
        ir_row = conn.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(MAX(lineage_sha256), '') AS sha FROM archive_items "
            "WHERE sensitivity <> 'L0_BRONZE_PHI' AND domain IN ('design', 'ir')"
        ).fetchone()
        chat_doc_cnt = int(
            conn.execute(
                "SELECT COUNT(*) AS cnt FROM archive_items "
                "WHERE sensitivity <> 'L0_BRONZE_PHI' AND source_type IN ('kakao', 'jandi', 'telegram')"
            ).fetchone()["cnt"]
            or 0
        )
        chat_msg_cnt = int(conn.execute("SELECT COUNT(*) AS cnt FROM telegram_messages").fetchone()["cnt"] or 0)

        live_stats: dict[str, tuple[int, str]] = {
            "ds_dental_billing": (int(dental_row["cnt"] or 0), str(dental_row["sha"] or "")),
            "ds_mso_monthly": (int(mso_row["cnt"] or 0), str(mso_row["sha"] or "")),
            "ds_ops_settlement_docs": (int(daou_row["cnt"] or 0), str(daou_row["sha"] or "")),
            "ds_wiki_collection": (int(wiki_row["cnt"] or 0), str(wiki_row["sha"] or "")),
            "ds_chat_collection": (
                chat_doc_cnt + chat_msg_cnt,
                hashlib.sha256(f"chat:{chat_doc_cnt}:{chat_msg_cnt}".encode("utf-8")).hexdigest(),
            ),
            "ds_strategy_ir_docs": (int(ir_row["cnt"] or 0), str(ir_row["sha"] or "")),
        }

        upsert_ds = (
            "INSERT INTO market_datasets ("
            "id, title, summary, dataset_kind, category_code, source_channel, refresh_cycle, tags_json, "
            "lifecycle_status, domain, entity_id, sensitivity, contract_id, "
            "source_config_json, owner_dept_code, row_or_doc_count, dq_pass_rate, last_ingested_at, "
            "lineage_sha256, created_at, updated_at"
            ") VALUES ("
            ":id, :title, :summary, :dataset_kind, :category_code, :source_channel, :refresh_cycle, :tags_json, "
            "'active', :domain, :entity_id, :sensitivity, :contract_id, "
            ":source_config_json, :owner_dept_code, :row_or_doc_count, 100.0, :last_ingested_at, "
            ":lineage_sha256, :created_at, :updated_at"
            ") ON CONFLICT(id) DO UPDATE SET "
            "row_or_doc_count = excluded.row_or_doc_count, "
            "category_code = CASE WHEN market_datasets.tags_json = '[]' "
            "THEN excluded.category_code ELSE market_datasets.category_code END, "
            "source_channel = CASE WHEN market_datasets.tags_json = '[]' "
            "THEN excluded.source_channel ELSE market_datasets.source_channel END, "
            "refresh_cycle = CASE WHEN market_datasets.tags_json = '[]' "
            "THEN excluded.refresh_cycle ELSE market_datasets.refresh_cycle END, "
            "owner_dept_code = CASE WHEN market_datasets.tags_json = '[]' "
            "THEN excluded.owner_dept_code ELSE market_datasets.owner_dept_code END, "
            "tags_json = CASE WHEN market_datasets.tags_json = '[]' "
            "THEN excluded.tags_json ELSE market_datasets.tags_json END, "
            "lineage_sha256 = CASE WHEN market_datasets.lineage_sha256 = '' "
            "THEN excluded.lineage_sha256 ELSE market_datasets.lineage_sha256 END, "
            "updated_at = excluded.updated_at"
        )
        for spec in DEFAULT_MARKET_DATASETS:
            cnt, sha = live_stats.get(spec["id"], (0, ""))
            conn.execute(
                upsert_ds,
                {
                    "id": spec["id"],
                    "title": spec["title"],
                    "summary": spec["summary"],
                    "dataset_kind": spec["dataset_kind"],
                    "category_code": spec["category_code"],
                    "source_channel": spec["source_channel"],
                    "refresh_cycle": spec["refresh_cycle"],
                    "tags_json": json.dumps(spec["tags"], ensure_ascii=False),
                    "domain": spec["domain"],
                    "entity_id": spec["entity_id"],
                    "sensitivity": spec["sensitivity"],
                    "contract_id": spec["contract_id"],
                    "source_config_json": json.dumps(spec["source_config"], ensure_ascii=False),
                    "owner_dept_code": spec["owner_dept_code"],
                    "row_or_doc_count": cnt,
                    "last_ingested_at": now_iso,
                    "lineage_sha256": sha,
                    "created_at": now_iso,
                    "updated_at": now_iso,
                },
            )

        run_cnt = int(conn.execute("SELECT COUNT(*) AS cnt FROM market_ingest_runs").fetchone()["cnt"] or 0)
        if run_cnt == 0:
            ins_run = (
                "INSERT INTO market_ingest_runs ("
                "id, dataset_id, actor_user_id, filename, rows_accepted, rows_rejected, "
                "phi_redactions, dq_passed, dq_failed, lineage_sha256, detail_json, created_at"
                ") VALUES ("
                ":id, :ds_id, 'system_seed', :fname, :acc, 0, :phi, :acc, 0, :sha, :detail, :created_at"
                ")"
            )
            for ds_id, fname, phi_cnt in (
                ("ds_dental_billing", "seed_dental_billing_2026_04.csv", 50),
                ("ds_mso_monthly", "seed_mso_monthly_2026_04.csv", 0),
            ):
                cnt, sha = live_stats[ds_id]
                if cnt > 0:
                    conn.execute(
                        ins_run,
                        {
                            "id": f"mrun_seed_{ds_id}",
                            "ds_id": ds_id,
                            "fname": fname,
                            "acc": cnt,
                            "phi": phi_cnt,
                            "sha": sha,
                            "detail": json.dumps({"mode": "initial_silver_seed"}, ensure_ascii=False),
                            "created_at": now_iso,
                        },
                    )


def list_market_categories(store: DatabaseStore, *, include_archived: bool = False) -> list[dict[str, Any]]:
    """Return ordered Data Market category folders."""
    ensure_default_market_datasets(store)
    sql = (
        "SELECT category_code, name, description, sort_order, is_archived, created_at, updated_at "
        "FROM market_categories "
        + ("" if include_archived else "WHERE is_archived = 0 ")
        + "ORDER BY sort_order ASC, name ASC"
    )
    with store.connection() as conn:
        rows = conn.execute(sql).fetchall()
    return [dict(r) for r in rows]


def upsert_market_category(
    store: DatabaseStore,
    actor: UserPrincipal,
    *,
    category_code: str = "",
    name: str,
    description: str = "",
    sort_order: int = 100,
    is_archived: bool = False,
) -> dict[str, Any]:
    """Create, rename, reorder, or archive a Data Market folder category."""
    ensure_default_market_datasets(store)
    if actor.role not in _CATEGORY_ADMIN_ROLES:
        store.log_audit(actor.user_id, "market_category", "market_category", category_code or "new", "deny:role_not_permitted", {})
        raise PermissionError("deny:role_not_permitted")

    clean_name = nfc_name(name).strip()[:60]
    if not clean_name:
        raise ValueError("missing_category_name")

    raw_code = category_code.strip().lower()
    if raw_code:
        if not re.fullmatch(r"[a-z0-9_-]{2,40}", raw_code):
            raise ValueError("invalid_category_code")
        clean_code = raw_code
    else:
        digest = hashlib.sha256(f"{clean_name}:{utc_iso()}".encode("utf-8")).hexdigest()[:8]
        clean_code = f"cat_{digest}"

    clean_desc = nfc_name(description).strip()[:160]
    safe_order = max(1, min(int(sort_order), 999))
    now_iso = utc_iso()

    with store.write_connection() as conn:
        conn.execute(
            "INSERT INTO market_categories ("
            "category_code, name, description, sort_order, is_archived, created_at, updated_at"
            ") VALUES (:code, :name, :desc, :ord, :arch, :ts, :ts) "
            "ON CONFLICT(category_code) DO UPDATE SET "
            "name = excluded.name, description = excluded.description, "
            "sort_order = excluded.sort_order, is_archived = excluded.is_archived, updated_at = excluded.updated_at",
            {
                "code": clean_code,
                "name": clean_name,
                "desc": clean_desc,
                "ord": safe_order,
                "arch": 1 if is_archived else 0,
                "ts": now_iso,
            },
        )

    store.log_audit(
        actor.user_id,
        "market_category",
        "market_category",
        clean_code,
        "allow:category_upserted",
        {"name": clean_name, "is_archived": is_archived},
    )
    return {
        "category_code": clean_code,
        "name": clean_name,
        "description": clean_desc,
        "sort_order": safe_order,
        "is_archived": is_archived,
    }


def toggle_dataset_pin(store: DatabaseStore, user: UserPrincipal, dataset_id: str) -> bool:
    """Toggle personal favorite/pin status for a dataset; returns True if now pinned."""
    ds = get_market_dataset(store, dataset_id)
    if ds is None:
        raise KeyError(f"dataset_not_found:{dataset_id}")
    allowed, code, _ = check_dataset_access(store, user, ds)
    if not allowed:
        raise PermissionError(code)

    now_iso = utc_iso()
    with store.write_connection() as conn:
        existing = conn.execute(
            "SELECT 1 FROM market_user_pins WHERE user_id = :uid AND dataset_id = :ds_id",
            {"uid": user.user_id, "ds_id": dataset_id},
        ).fetchone()
        if existing is not None:
            conn.execute(
                "DELETE FROM market_user_pins WHERE user_id = :uid AND dataset_id = :ds_id",
                {"uid": user.user_id, "ds_id": dataset_id},
            )
            return False
        conn.execute(
            "INSERT INTO market_user_pins (user_id, dataset_id, created_at) VALUES (:uid, :ds_id, :ts)",
            {"uid": user.user_id, "ds_id": dataset_id, "ts": now_iso},
        )
        return True


def record_dataset_view(store: DatabaseStore, user: UserPrincipal, dataset_id: str) -> None:
    """Record per-user recent view timestamp for the left navigator's Recent view."""
    now_iso = utc_iso()
    with store.write_connection() as conn:
        conn.execute(
            "INSERT INTO market_recent_views (user_id, dataset_id, view_count, last_viewed_at) "
            "VALUES (:uid, :ds_id, 1, :ts) "
            "ON CONFLICT(user_id, dataset_id) DO UPDATE SET "
            "view_count = market_recent_views.view_count + 1, last_viewed_at = excluded.last_viewed_at",
            {"uid": user.user_id, "ds_id": dataset_id, "ts": now_iso},
        )


def update_dataset_classification(
    store: DatabaseStore,
    actor: UserPrincipal,
    *,
    dataset_id: str,
    title: str = "",
    summary: str = "",
    category_code: str = "",
    owner_dept_code: str = "",
    source_channel: str = "",
    refresh_cycle: str = "",
    tags_raw: str | list[str] | None = None,
    lifecycle_status: str = "",
) -> dict[str, Any]:
    """Update dataset taxonomy folder, department owner, source label, refresh cycle, tags, or archive status."""
    if actor.role not in _TAXONOMY_MANAGE_ROLES:
        store.log_audit(actor.user_id, "market_classify", "market_dataset", dataset_id, "deny:role_not_permitted", {})
        raise PermissionError("deny:role_not_permitted")

    ds = get_market_dataset(store, dataset_id)
    if ds is None:
        raise KeyError(f"dataset_not_found:{dataset_id}")

    allowed, code, _ = check_dataset_access(store, actor, ds)
    if not allowed:
        raise PermissionError(code)

    new_title = nfc_name(title).strip()[:120] if title.strip() else str(ds["title"])
    new_summary = nfc_name(summary).strip()[:240] if summary.strip() else str(ds["summary"])
    new_cat = category_code.strip() or str(ds.get("category_code") or "clinical_billing")
    new_dept = owner_dept_code.strip() or str(ds.get("owner_dept_code") or "ops_support")
    new_source = nfc_name(source_channel).strip()[:40] if source_channel.strip() else str(ds.get("source_channel") or "CSV·원장")
    new_cycle = refresh_cycle.strip() if refresh_cycle.strip() in VALID_REFRESH_CYCLES else str(ds.get("refresh_cycle") or "수시")
    new_tags = parse_tags_input(tags_raw) if tags_raw is not None else _decode_tags(ds.get("tags_json"))
    new_status = (
        lifecycle_status.strip()
        if lifecycle_status.strip() in ("active", "archived")
        else str(ds.get("lifecycle_status") or "active")
    )
    now_iso = utc_iso()

    with store.write_connection() as conn:
        cat_exists = conn.execute(
            "SELECT 1 FROM market_categories WHERE category_code = :c",
            {"c": new_cat},
        ).fetchone()
        if cat_exists is None:
            new_cat = "clinical_billing"
        conn.execute(
            "UPDATE market_datasets SET "
            "title = :title, summary = :summary, category_code = :cat, owner_dept_code = :dept, "
            "source_channel = :src, refresh_cycle = :cyc, tags_json = :tags, "
            "lifecycle_status = :st, updated_at = :ts WHERE id = :id",
            {
                "title": new_title,
                "summary": new_summary,
                "cat": new_cat,
                "dept": new_dept,
                "src": new_source,
                "cyc": new_cycle,
                "tags": json.dumps(new_tags, ensure_ascii=False),
                "st": new_status,
                "ts": now_iso,
                "id": dataset_id,
            },
        )

    store.log_audit(
        actor.user_id,
        "market_classify",
        "market_dataset",
        dataset_id,
        "allow:classification_updated",
        {
            "category_code": new_cat,
            "owner_dept_code": new_dept,
            "refresh_cycle": new_cycle,
            "tags": new_tags,
            "lifecycle_status": new_status,
        },
    )
    updated = get_market_dataset(store, dataset_id)
    if updated is None:
        raise RuntimeError(f"failed_to_load_dataset:{dataset_id}")
    return updated


def _get_active_grant_users(store: DatabaseStore, dataset_id: str, now_iso: str | None = None) -> frozenset[str]:
    ts = now_iso or utc_iso()
    sql = (
        "SELECT user_id FROM market_dataset_grants "
        "WHERE dataset_id = :ds_id AND expires_at > :now_iso"
    )
    with store.connection() as conn:
        rows = conn.execute(sql, {"ds_id": dataset_id, "now_iso": ts}).fetchall()
    return frozenset(str(r["user_id"]) for r in rows)


def get_market_dataset(store: DatabaseStore, dataset_id: str) -> dict[str, Any] | None:
    """Fetch a single registered dataset metadata row with decoded tags and source_config."""
    ensure_default_market_datasets(store)
    sql = (
        "SELECT id, title, summary, dataset_kind, category_code, source_channel, refresh_cycle, "
        "tags_json, lifecycle_status, domain, entity_id, sensitivity, contract_id, "
        "source_config_json, owner_dept_code, row_or_doc_count, dq_pass_rate, last_ingested_at, "
        "lineage_sha256, created_at, updated_at "
        "FROM market_datasets WHERE id = :id"
    )
    with store.connection() as conn:
        row = conn.execute(sql, {"id": dataset_id.strip()}).fetchone()
    if row is None:
        return None
    out = dict(row)
    try:
        out["source_config"] = json.loads(str(out.get("source_config_json") or "{}"))
    except Exception:
        out["source_config"] = {}
    out["tags"] = _decode_tags(out.get("tags_json"))
    return out


def check_dataset_access(
    store: DatabaseStore,
    user: UserPrincipal,
    dataset: dict[str, Any],
    *,
    now: datetime | None = None,
) -> tuple[bool, str, tuple[str, ...] | None]:
    """Evaluate 3D RBAC + time-bounded grants and return (allowed, code, sql_scoped_entities)."""
    current = now or utc_now()
    now_iso = utc_iso(current)
    ds_id = str(dataset["id"])
    sens = Sensitivity(str(dataset["sensitivity"]))
    ds_entity = dataset.get("entity_id")
    ds_domain = str(dataset.get("domain") or "") or None
    active_grants = _get_active_grant_users(store, ds_id, now_iso=now_iso)

    if sens == Sensitivity.L0_BRONZE_PHI:
        return (False, "deny:bronze_phi_never_exposed", None)

    if ds_entity is None and sens == Sensitivity.L2_ENTITY_RESTRICTED:
        if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE):
            dec = decide_access(user, ResourceContext(sens, entity_id=None, domain=ds_domain), now=current)
            return (dec.allowed, dec.code, None)

        if user.user_id in active_grants and user.role != Role.INVESTOR:
            if user.role == Role.EXTERNAL_PARTNER:
                dec = decide_access(
                    user,
                    ResourceContext(sens, entity_id=None, domain=ds_domain, granted_user_ids=active_grants),
                    now=current,
                )
                scoped = (
                    tuple(sorted(user.allowed_entities))
                    if user.allowed_entities and "*" not in user.allowed_entities
                    else None
                )
                return (dec.allowed, dec.code, scoped)
            if user.is_active:
                scoped = (
                    tuple(sorted(user.allowed_entities))
                    if user.allowed_entities and "*" not in user.allowed_entities
                    else None
                )
                return (True, "allow:dataset_time_grant", scoped)

        if "*" in user.allowed_entities:
            eff_dom = ds_domain if "*" not in user.allowed_domains else None
            dec = decide_access(
                user,
                ResourceContext(sens, entity_id="*", domain=eff_dom, granted_user_ids=active_grants),
                now=current,
            )
            return (dec.allowed, dec.code, None)

        concrete_entities = tuple(sorted(e for e in user.allowed_entities if e and e != "*"))
        if not concrete_entities:
            return (False, "deny:entity_mismatch", None)

        sample_dec = decide_access(
            user,
            ResourceContext(sens, entity_id=concrete_entities[0], domain=ds_domain, granted_user_ids=active_grants),
            now=current,
        )
        return (sample_dec.allowed, sample_dec.code, concrete_entities if sample_dec.allowed else None)

    effective_dom = ds_domain if "*" not in user.allowed_domains else None
    dec = decide_access(
        user,
        ResourceContext(
            sens,
            entity_id=str(ds_entity) if ds_entity else None,
            domain=effective_dom,
            granted_user_ids=active_grants,
        ),
        now=current,
    )
    if not dec.allowed and user.user_id in active_grants and user.role in _INTERNAL_UPLOAD_ROLES:
        if sens != Sensitivity.L1_CONFIDENTIAL or user.reauth_fresh:
            dec = decide_access(user, ResourceContext(Sensitivity.L3_INTERNAL), now=current)

    if not dec.allowed:
        return (False, dec.code, None)

    scoped_ents: tuple[str, ...] | None = None
    if ds_entity:
        scoped_ents = (str(ds_entity),)
    elif user.role in (Role.CLINIC_LEAD, Role.STAFF) and "*" not in user.allowed_entities:
        scoped_ents = tuple(sorted(e for e in user.allowed_entities if e))
    return (True, dec.code, scoped_ents)


def _build_entity_predicate(
    column_expr: str,
    scoped_entities: tuple[str, ...] | None,
    params: dict[str, Any],
    prefix: str = "sc_ent_",
) -> str:
    if scoped_entities is None:
        return "1 = 1"
    if not scoped_entities:
        return "1 = 0"
    placeholders: list[str] = []
    for idx, ent in enumerate(scoped_entities):
        key = f"{prefix}{idx}"
        params[key] = ent
        placeholders.append(f":{key}")
    return f"{column_expr} IN (" + ", ".join(placeholders) + ")"


def _enrich_archive_items_with_registry(store: DatabaseStore, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not items:
        return []
    ids = [str(it["id"]) for it in items]
    params: dict[str, Any] = {}
    ph: list[str] = []
    for idx, item_id in enumerate(ids):
        k = f"aid_{idx}"
        params[k] = item_id
        ph.append(f":{k}")
    in_clause = ", ".join(ph)
    with store.connection() as conn:
        body_rows = conn.execute(
            "".join(["SELECT id, body_clean FROM archive_items WHERE id IN (", in_clause, ")"]),
            params,
        ).fetchall()
        reg_rows = conn.execute(
            "".join(["SELECT archive_item_id, owner_dept_code FROM collector_registry WHERE archive_item_id IN (", in_clause, ")"]),
            params,
        ).fetchall()
    body_map = {str(r["id"]): str(r["body_clean"] or "") for r in body_rows}
    dept_map = {str(r["archive_item_id"]): str(r["owner_dept_code"] or "") for r in reg_rows}

    out: list[dict[str, Any]] = []
    for raw in items:
        it = dict(raw)
        b_txt = body_map.get(str(it["id"]), str(it.get("summary") or ""))
        it["_body_clean"] = b_txt
        it["owner_dept_code"] = dept_map.get(str(it["id"]), "")
        subk = classify_doc_subkind(str(it.get("title") or ""), b_txt)
        it["doc_subkind"] = subk
        it["doc_subkind_label"] = DOC_SUBKIND_LABELS.get(subk, "기획·프로젝트")
        out.append(it)
    return out


def _filter_wiki_items_for_dataset(items: list[dict[str, Any]], ds: dict[str, Any], explicit_source: str = "all") -> list[dict[str, Any]]:
    cfg = ds.get("source_config") if isinstance(ds.get("source_config"), dict) else {}
    allowed_sources = [str(s) for s in cfg.get("sources", []) if s]
    allowed_domains = [str(d) for d in cfg.get("domains", []) if d]
    allowed_depts = [str(d) for d in cfg.get("owner_dept_codes", []) if d]
    allowed_subkinds = [str(k) for k in cfg.get("doc_subkinds", []) if k]
    exclude_subkinds = [str(k) for k in cfg.get("exclude_subkinds", []) if k]
    filtered: list[dict[str, Any]] = []
    for it in items:
        st = str(it.get("source_type") or "")
        if explicit_source in ("", "all"):
            if allowed_sources and st not in allowed_sources:
                continue
            if not allowed_sources and st in ("kakao", "telegram"):
                continue
        if allowed_domains and str(it.get("domain") or "") not in allowed_domains:
            continue
        if allowed_depts and str(it.get("owner_dept_code") or "") not in allowed_depts:
            continue
        if allowed_subkinds and str(it.get("doc_subkind") or "") not in allowed_subkinds:
            continue
        if exclude_subkinds and str(it.get("doc_subkind") or "") in exclude_subkinds:
            continue
        filtered.append(it)
    return filtered


def _compute_scoped_catalog_snapshot(
    store: DatabaseStore,
    user: UserPrincipal,
    ds: dict[str, Any],
    scoped_entities: tuple[str, ...] | None,
) -> dict[str, Any]:
    ds_id = str(ds["id"])
    kind = str(ds["dataset_kind"])
    contract_id = str(ds.get("contract_id") or "")

    with store.connection() as conn:
        if kind == "structured_table" and contract_id == "dental_billing":
            params: dict[str, Any] = {}
            ent_pred = _build_entity_predicate("entity_id", scoped_entities, params)
            sql = "".join(
                [
                    "SELECT COUNT(*) AS cnt, COALESCE(MIN(paid_date), '') AS min_p, ",
                    "COALESCE(MAX(paid_date), '') AS max_p, ",
                    "COALESCE(SUM(total_amount - refund_amount), 0.0) AS net_sum ",
                    "FROM silver_dental_billing WHERE ",
                    ent_pred,
                ]
            )
            row = conn.execute(sql, params).fetchone()
            ent_rows = conn.execute(
                "".join(["SELECT DISTINCT entity_id FROM silver_dental_billing WHERE ", ent_pred, " ORDER BY entity_id"]),
                params,
            ).fetchall()
            min_p = str(row["min_p"] or "")
            max_p = str(row["max_p"] or "")
            return {
                "scoped_count": int(row["cnt"] or 0),
                "unit_label": "행",
                "period_range": f"{min_p} ~ {max_p}" if min_p and max_p else "적재 대기",
                "headline_metric": f"순수납 합계 ₩{float(row['net_sum'] or 0.0):,.0f}",
                "content_hint": "컬럼: 수납일 · 거점 · 영수증번호 · 가명토큰(pt_) · 의료진 · 급여 · 비급여 · 총수납액",
                "entities": [str(r["entity_id"]) for r in ent_rows],
            }

        if kind == "structured_table" and contract_id == "mso_monthly":
            params = {}
            ent_pred = _build_entity_predicate("entity_id", scoped_entities, params)
            sql = "".join(
                [
                    "SELECT COUNT(*) AS cnt, COALESCE(MIN(report_month), '') AS min_p, ",
                    "COALESCE(MAX(report_month), '') AS max_p, ",
                    "COALESCE(SUM(revenue), 0.0) AS rev_sum ",
                    "FROM silver_mso_monthly WHERE ",
                    ent_pred,
                ]
            )
            row = conn.execute(sql, params).fetchone()
            min_p = str(row["min_p"] or "")
            max_p = str(row["max_p"] or "")
            return {
                "scoped_count": int(row["cnt"] or 0),
                "unit_label": "월",
                "period_range": f"{min_p} ~ {max_p}" if min_p and max_p else "적재 대기",
                "headline_metric": f"누적 매출 ₩{float(row['rev_sum'] or 0.0):,.0f}",
                "content_hint": "컬럼: 정산월 · 법인거점 · 매출 · 직접원가 · 판관비 · EBITDA · 보유현금 · 연체채권",
                "entities": ["KR_MSO_HQ"],
            }

        if kind == "structured_table" and contract_id == "custom_table":
            params = {"ds_id": ds_id}
            ent_pred = _build_entity_predicate("entity_id", scoped_entities, params)
            if scoped_entities is not None:
                ent_pred = f"({ent_pred} OR entity_id = 'GLOBAL')"
            sql = "".join(
                [
                    "SELECT COUNT(*) AS cnt, COALESCE(MIN(NULLIF(period_key, '')), '') AS min_p, ",
                    "COALESCE(MAX(NULLIF(period_key, '')), '') AS max_p, ",
                    "COALESCE(SUM(primary_amount), 0.0) AS amt_sum ",
                    "FROM market_custom_rows WHERE dataset_id = :ds_id AND ",
                    ent_pred,
                ]
            )
            row = conn.execute(sql, params).fetchone()
            ent_rows = conn.execute(
                "".join(
                    [
                        "SELECT DISTINCT entity_id FROM market_custom_rows WHERE dataset_id = :ds_id AND ",
                        ent_pred,
                        " ORDER BY entity_id",
                    ]
                ),
                params,
            ).fetchall()
            min_p = str(row["min_p"] or "")
            max_p = str(row["max_p"] or "")
            amt_sum = float(row["amt_sum"] or 0.0)
            cfg = ds.get("source_config") if isinstance(ds.get("source_config"), dict) else {}
            raw_cols = [str(c).replace("_", " ") for c in cfg.get("columns", []) if c and str(c) != "_lineage_sha256"]
            if raw_cols:
                shown_cols = " · ".join(raw_cols[:6])
                extra_cols = f" 외 {len(raw_cols) - 6}개" if len(raw_cols) > 6 else ""
                col_hint = f"컬럼: {shown_cols}{extra_cols}"
            else:
                col_hint = "자유 컬럼 정형 테이블"
            return {
                "scoped_count": int(row["cnt"] or 0),
                "unit_label": "행",
                "period_range": f"{min_p} ~ {max_p}" if min_p and max_p else "상시 테이블",
                "headline_metric": f"수치 합계 {amt_sum:,.0f}" if amt_sum else col_hint,
                "content_hint": col_hint,
                "entities": [str(r["entity_id"]) for r in ent_rows] or ["GLOBAL"],
            }

    if kind == "wiki_collection":
        docs = _enrich_archive_items_with_registry(
            store,
            search_archive(store, user, "", limit=100, log_zero_hit=False),
        )
        wiki_docs = _filter_wiki_items_for_dataset(docs, ds)
        ents = sorted({str(d["entity_id"]) for d in wiki_docs if d.get("entity_id")})
        latest = str(wiki_docs[0]["updated_at"])[:10] if wiki_docs else "수집 대기"
        sample_titles = [str(d["title"]).strip() for d in wiki_docs[:3] if str(d.get("title") or "").strip()]
        if sample_titles:
            joined = " · ".join(t[:32] + ("…" if len(t) > 32 else "") for t in sample_titles)
            rem = f" 외 {len(wiki_docs) - len(sample_titles)}건" if len(wiki_docs) > len(sample_titles) else ""
            doc_hint = f"수록 문서: {joined}{rem}"
        else:
            doc_hint = "수록 문서 없음 (동기화 대기)"
        return {
            "scoped_count": len(wiki_docs),
            "unit_label": "문서",
            "period_range": f"최신 {latest}",
            "headline_metric": "노션형 2단 위키 리더 · 통합 .md 추출",
            "content_hint": doc_hint,
            "entities": ents or ["GLOBAL"],
        }

    chat_data = _collect_permitted_chat_messages(store, user, scoped_entities=scoped_entities)
    dec_cnt = sum(1 for m in chat_data if m["is_decision"])
    dates = sorted({m["msg_date"] for m in chat_data if m.get("msg_date")})
    p_range = f"{dates[0]} ~ {dates[-1]}" if dates else "수집 대기"
    ch_names = list(dict.fromkeys(str(m.get("channel_title") or "").strip() for m in chat_data if m.get("channel_title")))
    if ch_names:
        ch_preview = " · ".join(ch_names[:3])
        chat_hint = f"수록 채널: {ch_preview} (주요 결정사항 {dec_cnt}건)"
    else:
        chat_hint = f"주요 결정사항 {dec_cnt}건 태깅됨"
    return {
        "scoped_count": len(chat_data),
        "unit_label": "메시지",
        "period_range": p_range,
        "headline_metric": f"주요 결정사항 {dec_cnt}건 태깅됨",
        "content_hint": chat_hint,
        "entities": list(scoped_entities) if scoped_entities else ["KR_TU_GANGNAM", "GLOBAL"],
    }


def _fetch_all_accessible_enriched(store: DatabaseStore, user: UserPrincipal) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    ensure_default_market_datasets(store)
    categories = list_market_categories(store, include_archived=True)
    cat_map = {str(c["category_code"]): c for c in categories}
    departments = list_departments(store)
    dept_map = {str(d["dept_code"]): str(d["dept_name"]) for d in departments}

    sql = (
        "SELECT id, title, summary, dataset_kind, category_code, source_channel, refresh_cycle, "
        "tags_json, lifecycle_status, domain, entity_id, sensitivity, contract_id, "
        "source_config_json, owner_dept_code, row_or_doc_count, dq_pass_rate, last_ingested_at, "
        "lineage_sha256, created_at, updated_at "
        "FROM market_datasets "
        "ORDER BY CASE dataset_kind WHEN 'structured_table' THEN 1 WHEN 'wiki_collection' THEN 2 ELSE 3 END, id ASC"
    )
    with store.connection() as conn:
        rows = conn.execute(sql).fetchall()
        pinned_ids = {
            str(r["dataset_id"])
            for r in conn.execute(
                "SELECT dataset_id FROM market_user_pins WHERE user_id = :uid",
                {"uid": user.user_id},
            ).fetchall()
        }
        recent_map = {
            str(r["dataset_id"]): str(r["last_viewed_at"])
            for r in conn.execute(
                "SELECT dataset_id, last_viewed_at FROM market_recent_views WHERE user_id = :uid",
                {"uid": user.user_id},
            ).fetchall()
        }

    accessible: list[dict[str, Any]] = []
    for raw in rows:
        ds = dict(raw)
        try:
            ds["source_config"] = json.loads(str(ds.get("source_config_json") or "{}"))
        except Exception:
            ds["source_config"] = {}
        allowed, decision_code, scoped_entities = check_dataset_access(store, user, ds)
        if not allowed:
            continue
        snap = _compute_scoped_catalog_snapshot(store, user, ds, scoped_entities)
        cat_code = str(ds.get("category_code") or "clinical_billing")
        cat_obj = cat_map.get(cat_code) or {"name": cat_code, "sort_order": 999, "description": ""}
        dept_code = str(ds.get("owner_dept_code") or "ops_support")

        ds.update(snap)
        ds["tags"] = _decode_tags(ds.get("tags_json"))
        ds["category_name"] = str(cat_obj.get("name") or cat_code)
        ds["category_order"] = int(cat_obj.get("sort_order") or 999)
        ds["category_desc"] = str(cat_obj.get("description") or "")
        ds["owner_dept_name"] = dept_map.get(dept_code, dept_code or "전사 공통")
        ds["is_pinned"] = str(ds["id"]) in pinned_ids
        ds["last_viewed_at"] = recent_map.get(str(ds["id"]), "")
        ds["access_code"] = decision_code
        accessible.append(ds)

    # Also surface permission-accessible Folder Vault files (.xlsx/.csv/.docx/.pptx/.md) under their own dedicated Reference category
    from apps.market.drive_vault import (
        ensure_vault_search_index_backfilled,
        resolve_bulk_node_access,
    )

    ensure_vault_search_index_backfilled(store)
    with store.connection() as conn:
        vault_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT id, parent_id, node_kind, name, summary, owner_user_id, visibility, dept_code, "
                "sensitivity, current_version, is_trashed, updated_at "
                "FROM archive_nodes ORDER BY name ASC"
            ).fetchall()
        ]
        drive_search_map = {
            str(sr["node_id"]): str(sr["search_text"] or "")
            for sr in conn.execute("SELECT node_id, search_text FROM archive_node_search_index").fetchall()
        }
        drive_pin_set = {
            str(pr["node_id"])
            for pr in conn.execute("SELECT node_id FROM archive_node_pins WHERE user_id = :u", {"u": user.user_id}).fetchall()
        }
    if vault_rows:
        vault_by_id = {str(r["id"]): r for r in vault_rows}
        now_ts = utc_iso()
        access_map = resolve_bulk_node_access(store, user, vault_by_id, now_iso=now_ts)
        for vraw in vault_rows:
            if int(vraw.get("is_trashed") or 0) == 1:
                continue
            nkind = str(vraw["node_kind"])
            if nkind == "folder":
                continue
            nid = str(vraw["id"])
            acc = access_map.get(nid, "")
            if not acc:
                continue

            # Reconstruct folder chain for clear path display & top folder tag
            chain_names: list[str] = []
            cur_pid = str(vraw.get("parent_id") or "")
            seen_pids: set[str] = set()
            while cur_pid and cur_pid in vault_by_id and cur_pid not in seen_pids and len(chain_names) < 12:
                seen_pids.add(cur_pid)
                p_obj = vault_by_id[cur_pid]
                chain_names.append(str(p_obj["name"]))
                cur_pid = str(p_obj.get("parent_id") or "")
            chain_names.reverse()
            folder_path_txt = " / ".join(chain_names) if chain_names else "폴더 자료함"

            summary_txt = str(vraw.get("summary") or "")
            unit_cnt = max(1, int(vraw.get("current_version") or 1))
            unit_lbl = "버전"
            if nkind == "workbook":
                m_cnt = re.search(r"시트\s*(\d+)개", summary_txt)
                unit_cnt = int(m_cnt.group(1)) if m_cnt else 1
                unit_lbl = "시트"
            elif nkind == "presentation":
                m_cnt = re.search(r"슬라이드\s*(\d+)장", summary_txt)
                unit_cnt = int(m_cnt.group(1)) if m_cnt else 1
                unit_lbl = "슬라이드"
            elif nkind == "pdf":
                m_cnt = re.search(r"(\d+)쪽", summary_txt)
                unit_cnt = int(m_cnt.group(1)) if m_cnt else 1
                unit_lbl = "쪽"

            top_tag = "참조아카이브"
            for seg_nm in reversed(chain_names):
                m_num = re.match(r"^(\d{3})\b", seg_nm.strip())
                if m_num:
                    top_tag = f"폴더{m_num.group(1)}"
                    break

            parent_fid = str(vraw.get("parent_id") or "")
            accessible.append(
                {
                    "id": nid,
                    "is_drive_vault": True,
                    "vault_node_kind": nkind,
                    "open_href": f"/market/drive/{nid}",
                    "export_href": (
                        f"/market/drive/{nid}/export?format=xlsx"
                        if nkind == "workbook"
                        else f"/market/drive/{nid}/export?format=md"
                    ),
                    "export_label": ".XLSX" if nkind == "workbook" else ".MD",
                    "folder_href": f"/market/drive?folder={parent_fid}" if parent_fid else "/market/drive",
                    "folder_path": folder_path_txt,
                    "title": str(vraw["name"]),
                    "summary": str(vraw.get("summary") or "앱 내 직접 열람·편집 아카이브"),
                    "dataset_kind": "structured_table" if nkind == "workbook" else "wiki_collection",
                    "category_code": "ref_drive_vault",
                    "category_name": "참조 자료함 (이전 직장 · Google Drive)",
                    "category_order": 8,
                    "category_desc": "원본 000~900 폴더 넘버링 규칙 보존 · 외부 링크 없이 앱 내 엑셀 시트/문서/슬라이드 직접 열람·편집",
                    "source_channel": "Google Drive · 폴더 아카이브",
                    "refresh_cycle": "인앱 편집",
                    "tags": [top_tag, "인앱편집", "GoogleDrive"],
                    "lifecycle_status": "active",
                    "domain": "reference",
                    "entity_id": "GLOBAL",
                    "entities": ["GLOBAL"],
                    "sensitivity": str(vraw.get("sensitivity") or "L3_INTERNAL"),
                    "contract_id": "drive_vault",
                    "owner_dept_code": "ref_personal",
                    "owner_dept_name": f"참조 자료 ({vraw['owner_user_id']})",
                    "scoped_count": unit_cnt,
                    "unit_label": unit_lbl,
                    "period_range": f"v{int(vraw.get('current_version') or 1)} · {str(vraw.get('updated_at') or '')[:10]}",
                    "headline_metric": f"원본 경로: {folder_path_txt}",
                    "content_hint": f"폴더: {folder_path_txt}",
                    "search_text": drive_search_map.get(nid, ""),
                    "is_pinned": nid in drive_pin_set,
                    "last_viewed_at": "",
                    "access_code": f"allow:drive_{acc}",
                }
            )

    return accessible, categories, departments


def list_accessible_datasets(
    store: DatabaseStore,
    user: UserPrincipal,
    *,
    kind_filter: str = "all",
    domain_filter: str = "all",
    entity_filter: str = "all",
    category_filter: str = "all",
    dept_filter: str = "all",
    source_filter: str = "all",
    tag_filter: str = "",
    scope_filter: str = "all",
    query: str = "",
    preloaded_accessible: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return filtered Data Market datasets accessible to the caller with role-scoped live stats."""
    if preloaded_accessible is not None:
        accessible = preloaded_accessible
    else:
        accessible, _, _ = _fetch_all_accessible_enriched(store, user)
    q_low = query.strip().lower()
    clean_kind = kind_filter.strip() or "all"
    clean_dom = domain_filter.strip() or "all"
    clean_ent = entity_filter.strip() or "all"
    clean_cat = category_filter.strip() or "all"
    clean_dept = dept_filter.strip() or "all"
    clean_src = source_filter.strip() or "all"
    clean_tag = tag_filter.strip().lstrip("#").lower()
    clean_scope = scope_filter.strip() or "all"

    out: list[dict[str, Any]] = []
    for ds in accessible:
        status = str(ds.get("lifecycle_status") or "active")
        if clean_scope == "archived":
            if status != "archived":
                continue
        else:
            if status == "archived":
                continue
            if clean_scope == "pinned" and not ds["is_pinned"]:
                continue
            if clean_scope == "recent" and not ds["last_viewed_at"]:
                continue

        if clean_kind != "all" and str(ds["dataset_kind"]) != clean_kind:
            continue
        if clean_dom != "all" and str(ds["domain"]) != clean_dom:
            continue
        if clean_cat != "all" and str(ds.get("category_code")) != clean_cat:
            continue
        if clean_dept != "all" and str(ds.get("owner_dept_code")) != clean_dept:
            continue
        if clean_src != "all" and str(ds.get("source_channel")) != clean_src:
            continue
        if clean_tag and all(t.lower() != clean_tag for t in ds.get("tags", [])):
            continue
        if clean_ent != "all":
            ds_ents = set(ds.get("entities") or [])
            if ds.get("entity_id"):
                ds_ents.add(str(ds["entity_id"]))
            if clean_ent not in ds_ents:
                continue
        if q_low:
            tag_str = " ".join(ds.get("tags", []))
            hay = (
                f"{ds['id']} {ds['title']} {ds['summary']} {ds['domain']} "
                f"{ds['category_name']} {ds['owner_dept_name']} {ds.get('source_channel', '')} "
                f"{ds.get('content_hint', '')} {ds.get('search_text', '')} {tag_str}"
            ).lower()
            if q_low not in hay:
                continue
        out.append(ds)

    if clean_scope == "recent":
        out.sort(key=lambda d: str(d.get("last_viewed_at") or ""), reverse=True)
    else:
        out.sort(
            key=lambda d: (
                0 if d.get("is_pinned") else 1,
                int(d.get("category_order", 999)),
                str(d.get("id", "")),
            )
        )
    return out


def build_market_catalog_context(
    store: DatabaseStore,
    user: UserPrincipal,
    *,
    view_mode: str = "grid",
    group_by: str = "category",
    nav_axis: str = "",
    scope_filter: str = "all",
    category_filter: str = "all",
    dept_filter: str = "all",
    kind_filter: str = "all",
    source_filter: str = "all",
    domain_filter: str = "all",
    entity_filter: str = "all",
    tag_filter: str = "",
    query: str = "",
) -> dict[str, Any]:
    """Build complete multi-axis taxonomy sidebar facets, pinned strip, and grouped dataset sections."""
    accessible, all_categories, all_departments = _fetch_all_accessible_enriched(store, user)
    active_ds = [d for d in accessible if str(d.get("lifecycle_status") or "active") != "archived"]
    archived_ds = [d for d in accessible if str(d.get("lifecycle_status") or "active") == "archived"]

    cat_counts: dict[str, int] = {}
    dept_counts: dict[str, int] = {}
    kind_counts: dict[str, int] = {}
    src_counts: dict[str, int] = {}
    tag_counts: dict[str, int] = {}
    entities_set: set[str] = set()

    for d in active_ds:
        c_code = str(d.get("category_code") or "clinical_billing")
        cat_counts[c_code] = cat_counts.get(c_code, 0) + 1
        dp_code = str(d.get("owner_dept_code") or "ops_support")
        dept_counts[dp_code] = dept_counts.get(dp_code, 0) + 1
        kd = str(d["dataset_kind"])
        kind_counts[kd] = kind_counts.get(kd, 0) + 1
        sc = str(d.get("source_channel") or "CSV·원장")
        src_counts[sc] = src_counts.get(sc, 0) + 1
        for tg in d.get("tags", []):
            tag_counts[tg] = tag_counts.get(tg, 0) + 1
        for ent in d.get("entities", []):
            if ent:
                entities_set.add(ent)

    facets_category = [
        {
            "code": str(c["category_code"]),
            "name": str(c["name"]),
            "description": str(c["description"]),
            "sort_order": int(c["sort_order"]),
            "count": cat_counts.get(str(c["category_code"]), 0),
        }
        for c in all_categories
        if not int(c.get("is_archived") or 0)
    ]
    if cat_counts.get("ref_drive_vault", 0) > 0 or category_filter == "ref_drive_vault":
        facets_category.append(
            {
                "code": "ref_drive_vault",
                "name": "참조 자료함 (이전 직장 · Google Drive)",
                "description": "원본 000~900 폴더 넘버링 규칙 보존 · 인앱 엑셀/문서/슬라이드 직접 열람·편집",
                "sort_order": 8,
                "count": cat_counts.get("ref_drive_vault", 0),
            }
        )
        facets_category.sort(key=lambda c: (int(c["sort_order"]), str(c["name"])))

    facets_dept = [
        {
            "code": str(dp["dept_code"]),
            "name": str(dp["dept_name"]),
            "count": dept_counts.get(str(dp["dept_code"]), 0),
        }
        for dp in all_departments
        if dept_counts.get(str(dp["dept_code"]), 0) > 0 or str(dp["dept_code"]) == dept_filter
    ]
    if dept_counts.get("ref_personal", 0) > 0 or dept_filter == "ref_personal":
        facets_dept.append(
            {
                "code": "ref_personal",
                "name": "참조 자료함 (개인 · 공유)",
                "count": dept_counts.get("ref_personal", 0),
            }
        )
    facets_source = [
        {"name": src_name, "count": cnt}
        for src_name, cnt in sorted(src_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    facets_tags = [
        {"tag": tg, "count": cnt}
        for tg, cnt in sorted(tag_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:14]
    ]

    filtered = list_accessible_datasets(
        store,
        user,
        kind_filter=kind_filter,
        domain_filter=domain_filter,
        entity_filter=entity_filter,
        category_filter=category_filter,
        dept_filter=dept_filter,
        source_filter=source_filter,
        tag_filter=tag_filter,
        scope_filter=scope_filter,
        query=query,
        preloaded_accessible=accessible,
    )

    clean_group = group_by if group_by in ("category", "dept", "kind", "source", "none") else "category"
    resolved_axis = nav_axis if nav_axis in ("category", "dept", "source") else ""
    if not resolved_axis:
        if dept_filter not in ("", "all") or clean_group == "dept":
            resolved_axis = "dept"
        elif kind_filter not in ("", "all") or source_filter not in ("", "all") or clean_group in ("kind", "source"):
            resolved_axis = "source"
        else:
            resolved_axis = "category"

    kind_titles = {
        "structured_table": ("정형 원장 · 테이블 데이터", "엑셀·CSV 수납/손익 및 커스텀 수치 테이블 (그리드·피벗 차트·행 상세)"),
        "wiki_collection": ("문서 · 노션 · 결재 위키", "표준진료 SOP, 다우 결재, 브랜드 가이드 및 IR 문서 (2단 위키 리더)"),
        "chat_collection": ("메신저 · 의사결정 채널", "텔레그램·카카오톡·잔디 대화 스레드 및 확정·승인 결정사항 타임라인"),
    }

    grouped_sections: list[dict[str, Any]] = []
    if clean_group == "none":
        grouped_sections.append(
            {
                "key": "all",
                "title": "전체 데이터셋 목록",
                "subtitle": f"현재 필터 결과 {len(filtered)}종",
                "items": filtered,
            }
        )
    else:
        buckets: dict[str, dict[str, Any]] = {}
        for ds in filtered:
            if clean_group == "dept":
                g_key = str(ds.get("owner_dept_code") or "ops_support")
                g_title = str(ds.get("owner_dept_name") or g_key)
                g_sub = f"담당 조직 코드: {g_key}"
                g_ord = 100
            elif clean_group == "kind":
                g_key = str(ds["dataset_kind"])
                g_title, g_sub = kind_titles.get(g_key, (g_key, ""))
                g_ord = 10 if g_key == "structured_table" else (20 if g_key == "wiki_collection" else 30)
            elif clean_group == "source":
                g_key = str(ds.get("source_channel") or "CSV·원장")
                g_title = g_key
                g_sub = "동일 원본 수집 채널 데이터셋 묶음"
                g_ord = 100
            else:
                g_key = str(ds.get("category_code") or "clinical_billing")
                g_title = str(ds.get("category_name") or g_key)
                g_sub = str(ds.get("category_desc") or "")
                g_ord = int(ds.get("category_order") or 999)

            if g_key not in buckets:
                buckets[g_key] = {
                    "key": g_key,
                    "title": g_title,
                    "subtitle": g_sub,
                    "order": g_ord,
                    "items": [],
                }
            buckets[g_key]["items"].append(ds)

        grouped_sections = sorted(buckets.values(), key=lambda b: (int(b["order"]), str(b["title"])))

    from apps.market.drive_vault import list_pinned_and_recent_drive_nodes

    pinned_active = [d for d in active_ds if d.get("is_pinned")]
    recent_active = [d for d in active_ds if d.get("last_viewed_at")]
    drive_quick = list_pinned_and_recent_drive_nodes(store, user, limit=6)

    return {
        "view_mode": "list" if view_mode == "list" else "grid",
        "group_by": clean_group,
        "nav_axis": resolved_axis,
        "filters": {
            "scope": scope_filter.strip() or "all",
            "category": category_filter.strip() or "all",
            "dept": dept_filter.strip() or "all",
            "kind": kind_filter.strip() or "all",
            "source": source_filter.strip() or "all",
            "domain": domain_filter.strip() or "all",
            "entity_id": entity_filter.strip() or "all",
            "tag": tag_filter.strip().lstrip("#"),
            "q": query.strip(),
        },
        "scope_counts": {
            "all": len(active_ds),
            "pinned": len(pinned_active),
            "recent": len(recent_active),
            "archived": len(archived_ds),
        },
        "facets": {
            "categories": facets_category,
            "all_categories": all_categories,
            "departments": facets_dept,
            "all_departments": all_departments,
            "kinds": [
                {"code": "structured_table", "label": "정형 원장 · 테이블", "badge": "TBL", "count": kind_counts.get("structured_table", 0)},
                {"code": "wiki_collection", "label": "문서 · 노션 위키", "badge": "DOC", "count": kind_counts.get("wiki_collection", 0)},
                {"code": "chat_collection", "label": "메신저 · 의사결정", "badge": "MSG", "count": kind_counts.get("chat_collection", 0)},
            ],
            "sources": facets_source,
            "tags": facets_tags,
            "entities": sorted(entities_set),
        },
        "pinned_datasets": pinned_active,
        "drive_quick_access": drive_quick,
        "datasets": filtered,
        "grouped_sections": grouped_sections,
        "can_manage_taxonomy": user.role in _TAXONOMY_MANAGE_ROLES,
        "can_manage_categories": user.role in _CATEGORY_ADMIN_ROLES,
    }


def list_dataset_grants(store: DatabaseStore, dataset_id: str) -> list[dict[str, Any]]:
    """List active and recent grants for a dataset."""
    sql = (
        "SELECT g.dataset_id, g.user_id, COALESCE(u.display_name, g.user_id) AS display_name, "
        "COALESCE(u.role, '') AS user_role, g.granted_by, g.expires_at, g.note, g.created_at "
        "FROM market_dataset_grants g "
        "LEFT JOIN users u ON u.user_id = g.user_id "
        "WHERE g.dataset_id = :ds_id "
        "ORDER BY g.expires_at DESC"
    )
    now_iso = utc_iso()
    with store.connection() as conn:
        rows = conn.execute(sql, {"ds_id": dataset_id}).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["is_active"] = str(item["expires_at"]) > now_iso
        out.append(item)
    return out


def list_dataset_ingest_runs(store: DatabaseStore, dataset_id: str = "", limit: int = 15) -> list[dict[str, Any]]:
    lim = max(1, min(int(limit), 50))
    with store.connection() as conn:
        if dataset_id.strip():
            sql = (
                "SELECT id, dataset_id, actor_user_id, filename, rows_accepted, rows_rejected, "
                "phi_redactions, dq_passed, dq_failed, lineage_sha256, detail_json, created_at "
                "FROM market_ingest_runs WHERE dataset_id = :ds_id "
                "ORDER BY created_at DESC LIMIT :lim"
            )
            rows = conn.execute(sql, {"ds_id": dataset_id.strip(), "lim": lim}).fetchall()
        else:
            sql = (
                "SELECT id, dataset_id, actor_user_id, filename, rows_accepted, rows_rejected, "
                "phi_redactions, dq_passed, dq_failed, lineage_sha256, detail_json, created_at "
                "FROM market_ingest_runs ORDER BY created_at DESC LIMIT :lim"
            )
            rows = conn.execute(sql, {"lim": lim}).fetchall()
    return [dict(r) for r in rows]


def _build_structured_where(
    *,
    contract_id: str,
    scoped_entities: tuple[str, ...] | None,
    entity_id: str,
    date_from: str,
    date_to: str,
    provider_code: str,
    query: str,
) -> tuple[str, dict[str, Any]]:
    params: dict[str, Any] = {}
    clauses: list[str] = [_build_entity_predicate("entity_id", scoped_entities, params)]

    clean_ent = entity_id.strip()
    if clean_ent and clean_ent != "all":
        clauses.append("entity_id = :f_entity")
        params["f_entity"] = clean_ent

    date_col = "paid_date" if contract_id == "dental_billing" else "report_month"
    if date_from.strip():
        clauses.append(f"{date_col} >= :f_date_from")
        params["f_date_from"] = date_from.strip()
    if date_to.strip():
        clauses.append(f"{date_col} <= :f_date_to")
        params["f_date_to"] = date_to.strip()

    if contract_id == "dental_billing" and provider_code.strip() and provider_code.strip() != "all":
        clauses.append("provider_code = :f_provider")
        params["f_provider"] = provider_code.strip()

    clean_q = query.strip()
    if clean_q:
        esc = clean_q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params["f_like"] = f"%{esc}%"
        if contract_id == "dental_billing":
            clauses.append(
                "(receipt_no LIKE :f_like ESCAPE '\\' "
                "OR patient_token LIKE :f_like ESCAPE '\\' "
                "OR provider_code LIKE :f_like ESCAPE '\\' "
                "OR entity_id LIKE :f_like ESCAPE '\\' "
                "OR paid_date LIKE :f_like ESCAPE '\\')"
            )
        else:
            clauses.append(
                "(entity_id LIKE :f_like ESCAPE '\\' "
                "OR report_month LIKE :f_like ESCAPE '\\' "
                "OR currency_code LIKE :f_like ESCAPE '\\')"
            )

    return " AND ".join(clauses), params


def _build_schema_profile(
    conn: Any,
    *,
    table_name: str,
    contract_path: Path,
    where_sql: str,
    params: dict[str, Any],
) -> dict[str, Any]:
    contract = load_odcs_contract(contract_path)
    columns_spec = [c for c in contract.get("schema", {}).get("columns", []) if isinstance(c, dict)]
    allowed_cols = {str(c.get("name")) for c in columns_spec if c.get("name")}
    total_cnt = int(
        conn.execute("".join(["SELECT COUNT(*) AS cnt FROM ", table_name, " WHERE ", where_sql]), params).fetchone()["cnt"]
        or 0
    )

    profile_cols: list[dict[str, Any]] = []
    for col in columns_spec:
        cname = str(col.get("name") or "")
        if not cname or cname not in allowed_cols or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", cname):
            continue
        stat_sql = "".join(
            [
                "SELECT SUM(CASE WHEN ",
                cname,
                " IS NULL OR CAST(",
                cname,
                " AS TEXT) = '' THEN 1 ELSE 0 END) AS null_cnt, ",
                "MIN(",
                cname,
                ") AS min_v, MAX(",
                cname,
                ") AS max_v FROM ",
                table_name,
                " WHERE ",
                where_sql,
            ]
        )
        st = conn.execute(stat_sql, params).fetchone()
        null_cnt = int(st["null_cnt"] or 0) if total_cnt > 0 else 0
        null_pct = (null_cnt * 100.0 / total_cnt) if total_cnt > 0 else 0.0
        profile_cols.append(
            {
                "name": cname,
                "type": str(col.get("type") or "string"),
                "required": bool(col.get("required")),
                "non_negative": bool(col.get("non_negative")),
                "null_pct": round(null_pct, 1),
                "min_val": "" if st["min_v"] is None else str(st["min_v"]),
                "max_val": "" if st["max_v"] is None else str(st["max_v"]),
            }
        )

    phi_pol = contract.get("phi_policy") if isinstance(contract.get("phi_policy"), dict) else {}
    dq_rules = contract.get("dq_rules") if isinstance(contract.get("dq_rules"), dict) else {}
    return {
        "contract_id": str(contract.get("id") or ""),
        "version": str(contract.get("version") or "1.0.0"),
        "primary_key": [str(k) for k in contract.get("primary_key", [])],
        "drop_columns": [str(c) for c in phi_pol.get("drop_columns", [])],
        "pseudonymize_columns": [str(c) for c in phi_pol.get("pseudonymize_columns", [])],
        "formulas": [f for f in dq_rules.get("formulas", []) if isinstance(f, dict)],
        "columns": profile_cols,
    }


_PCT_COL_RE = re.compile(r"(비율|비중|율|마진|성장|pct|ratio|rate|margin)", re.IGNORECASE)
_CUR_COL_RE = re.compile(
    r"(매출|금액|수납|원가|비용|이익|현금|단가|잔액|예산|ebitda|revenue|cost|amount|price|krw|usd)",
    re.IGNORECASE,
)
_DATE_COL_NAMES: tuple[str, ...] = (
    "회의_날짜",
    "업무_마감일",
    "최종_편집일",
    "시작일",
    "paid_date",
    "report_month",
    "일자",
    "날짜",
    "기준월",
    "정산월",
    "기간",
    "date",
    "month",
    "period",
)
_DATE_VAL_RE = re.compile(r"^\d{4}[-./](?:0?[1-9]|1[0-2])(?:[-./](?:0?[1-9]|[12]\d|3[01]))?")
_DIM_PRIORITY_COLS: tuple[str, ...] = (
    "진행_상태",
    "진행 상태",
    "상태",
    "구분",
    "유형",
    "분류",
    "카테고리",
    "병원명",
    "브랜드",
    "지점명",
    "거점",
    "부서",
    "담당_주체",
    "지원_단계",
    "Scenario",
    "시나리오",
    "항목",
)


def _infer_custom_table_schema(
    col_names: list[str],
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """Infer semantic metric columns, period column, and primary grouping dimension."""
    metric_columns: list[dict[str, Any]] = []
    metric_names: set[str] = set()
    for cname in col_names:
        if not cname or cname == "_lineage_sha256":
            continue
        low = cname.lower()
        if low.endswith("_id") or low in ("year", "month", "연도"):
            continue
        non_empty_raw = [str(r.get(cname) or "").strip() for r in rows if str(r.get(cname) or "").strip() != ""]
        if not non_empty_raw:
            continue
        parsed_nums: list[float] = []
        for rv in non_empty_raw:
            nv = _try_float(rv)
            if nv is not None:
                parsed_nums.append(nv)
        if len(parsed_nums) / len(non_empty_raw) < 0.6:
            continue

        has_pct_sym = any("%" in rv for rv in non_empty_raw[:25])
        has_cur_sym = any(any(sym in rv for sym in ("₩", "$", "¥", "€")) for rv in non_empty_raw[:25])
        if has_pct_sym or _PCT_COL_RE.search(cname):
            sem_type = "percent"
        elif has_cur_sym or _CUR_COL_RE.search(cname):
            sem_type = "currency"
        else:
            sem_type = "number"

        cnt = len(parsed_nums)
        s_val = round(sum(parsed_nums), 2)
        metric_columns.append(
            {
                "name": cname,
                "semantic_type": sem_type,
                "count": cnt,
                "sum": s_val,
                "avg": round(s_val / cnt, 2) if cnt else 0.0,
                "min": round(min(parsed_nums), 2),
                "max": round(max(parsed_nums), 2),
            }
        )
        metric_names.add(cname)

    period_col = ""
    for cand in col_names:
        if not cand or cand == "_lineage_sha256" or cand in metric_names:
            continue
        cand_low = cand.lower()
        if any(dk in cand_low for dk in _DATE_COL_NAMES):
            period_col = cand
            break
    if not period_col:
        for cand in col_names:
            if not cand or cand == "_lineage_sha256" or cand in metric_names:
                continue
            vals = [str(r.get(cand) or "").strip() for r in rows[:40] if str(r.get(cand) or "").strip() != ""]
            if vals and sum(1 for v in vals if _DATE_VAL_RE.match(v)) / len(vals) >= 0.5:
                period_col = cand
                break

    status_col = ""
    for cand in _DIM_PRIORITY_COLS:
        if cand in col_names and cand not in metric_names:
            status_col = cand
            break
    if not status_col:
        fallback_one = ""
        for cand in col_names:
            if not cand or cand == "_lineage_sha256" or cand in metric_names or cand == period_col:
                continue
            distinct_vals = {str(r.get(cand) or "").strip() for r in rows if str(r.get(cand) or "").strip() != ""}
            if 2 <= len(distinct_vals) <= 30:
                status_col = cand
                break
            if len(distinct_vals) == 1 and not fallback_one:
                fallback_one = cand
        if not status_col:
            status_col = fallback_one

    return {
        "status_col": status_col,
        "period_col": period_col,
        "metric_columns": metric_columns,
    }


def _query_custom_table_explorer(
    store: DatabaseStore,
    user: UserPrincipal,
    ds: dict[str, Any],
    *,
    scoped_entities: tuple[str, ...] | None,
    entity_id: str,
    date_from: str,
    date_to: str,
    provider_code: str,
    query: str,
    sort_by: str,
    sort_dir: str,
    page: int,
    per_page: int,
    export_all: bool,
    metric_col: str = "",
) -> dict[str, Any]:
    ds_id = str(ds["id"])
    cfg = ds.get("source_config") if isinstance(ds.get("source_config"), dict) else {}
    col_names = [str(c) for c in cfg.get("columns", []) if c]
    primary_metric_col = str(cfg.get("primary_metric_col") or "")

    params: dict[str, Any] = {"ds_id": ds_id}
    ent_pred = _build_entity_predicate("entity_id", scoped_entities, params)
    if scoped_entities is not None:
        ent_pred = f"({ent_pred} OR entity_id = 'GLOBAL')"

    clauses = ["dataset_id = :ds_id", ent_pred]
    if entity_id.strip() and entity_id.strip() != "all":
        clauses.append("entity_id = :f_ent")
        params["f_ent"] = entity_id.strip()
    if date_from.strip():
        clauses.append("period_key >= :f_from")
        params["f_from"] = date_from.strip()
    if date_to.strip():
        clauses.append("period_key <= :f_to")
        params["f_to"] = date_to.strip()
    if query.strip():
        esc = query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        clauses.append("row_json LIKE :f_q ESCAPE '\\'")
        params["f_q"] = f"%{esc}%"

    where_sql = " AND ".join(clauses)
    with store.connection() as conn:
        raw_rows = conn.execute(
            "".join(
                [
                    "SELECT row_index, entity_id, period_key, primary_amount, row_json, _lineage_sha256 ",
                    "FROM market_custom_rows WHERE ",
                    where_sql,
                    " ORDER BY row_index ASC",
                ]
            ),
            params,
        ).fetchall()

    all_decoded_rows: list[dict[str, Any]] = []
    for r in raw_rows:
        try:
            obj = json.loads(str(r["row_json"]))
        except Exception:
            obj = {}
        if not isinstance(obj, dict):
            obj = {}
        obj.setdefault("_lineage_sha256", str(r["_lineage_sha256"]))
        all_decoded_rows.append(obj)

    if not col_names and all_decoded_rows:
        col_names = [k for k in all_decoded_rows[0].keys() if k != "_lineage_sha256"] + ["_lineage_sha256"]
    elif "_lineage_sha256" not in col_names:
        col_names = col_names + ["_lineage_sha256"]

    inferred_all = _infer_custom_table_schema(col_names, all_decoded_rows)
    status_col = str(inferred_all["status_col"] or "")
    period_col = str(inferred_all["period_col"] or "")

    status_counts: dict[str, int] = {}
    if status_col:
        for r in all_decoded_rows:
            sv = str(r.get(status_col) or "미지정").strip() or "미지정"
            status_counts[sv] = status_counts.get(sv, 0) + 1
    status_facets = [
        {"value": k, "count": v}
        for k, v in sorted(status_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    status_filter = provider_code.strip()
    if status_col and status_filter and status_filter != "all":
        decoded_rows = [
            r for r in all_decoded_rows if (str(r.get(status_col) or "미지정").strip() or "미지정") == status_filter
        ]
    else:
        status_filter = ""
        decoded_rows = all_decoded_rows

    safe_sort = sort_by.strip() if sort_by.strip() in col_names else (col_names[0] if col_names else "")
    reverse_dir = sort_dir.strip().lower() != "asc"
    if safe_sort:
        def _mixed_sort_key(item: dict[str, Any]) -> tuple[int, float, str]:
            raw_v = item.get(safe_sort)
            num_v = _try_float(raw_v)
            if num_v is not None:
                return (1, num_v, "")
            return (0, 0.0, str(raw_v or ""))

        decoded_rows.sort(key=_mixed_sort_key, reverse=reverse_dir)

    total_rows = len(decoded_rows)
    safe_per_page = 5000 if export_all else (per_page if per_page in (25, 50, 100) else 25)
    total_pages = max(1, (total_rows + safe_per_page - 1) // safe_per_page)
    safe_page = 1 if export_all else max(1, min(int(page), total_pages))
    start = (safe_page - 1) * safe_per_page
    paged_rows = decoded_rows[start : start + safe_per_page]

    inferred_filtered = _infer_custom_table_schema(col_names, decoded_rows)
    metric_columns = inferred_filtered["metric_columns"] or [
        {**m, "count": 0, "sum": 0.0, "avg": 0.0, "min": 0.0, "max": 0.0}
        for m in inferred_all["metric_columns"]
    ]
    metric_map = {str(m["name"]): m for m in metric_columns}
    metric_names = list(metric_map.keys())
    if metric_col.strip() in metric_map:
        selected_metric = metric_col.strip()
    elif primary_metric_col in metric_map:
        selected_metric = primary_metric_col
    elif metric_names:
        selected_metric = metric_names[0]
    else:
        selected_metric = primary_metric_col

    metric_vals = [
        nv
        for r in decoded_rows
        if selected_metric and (nv := _try_float(r.get(selected_metric))) is not None
    ]
    metric_sum = sum(metric_vals)
    metric_avg = (metric_sum / len(metric_vals)) if metric_vals else 0.0

    ent_agg: dict[str, dict[str, Any]] = {}
    per_agg: dict[str, dict[str, Any]] = {}
    for r in decoded_rows:
        e_key = str(
            r.get(status_col)
            if status_col
            else (r.get("entity_id") or r.get("거점") or "GLOBAL")
        ).strip() or "미지정"
        raw_p = (
            r.get(period_col)
            if period_col
            else (
                r.get("회의_날짜")
                or r.get("업무_마감일")
                or r.get("최종_편집일")
                or r.get("시작일")
                or r.get("paid_date")
                or r.get("report_month")
                or r.get("일자")
                or "전체"
            )
        )
        p_key = str(raw_p or "전체").strip()[:7] or "전체"
        v = (_try_float(r.get(selected_metric)) or 0.0) if selected_metric else 1.0
        eb = ent_agg.setdefault(e_key, {"entity_id": e_key, "currency_code": "-", "row_count": 0, "primary_sum": 0.0, "usd_sum": 0.0})
        eb["row_count"] += 1
        eb["primary_sum"] += v
        pb = per_agg.setdefault(p_key, {"period": p_key, "row_count": 0, "primary_sum": 0.0, "usd_sum": 0.0})
        pb["row_count"] += 1
        pb["primary_sum"] += v

    by_entity = sorted(ent_agg.values(), key=lambda x: (float(x["primary_sum"]), int(x["row_count"])), reverse=True)
    by_period = sorted(per_agg.values(), key=lambda x: str(x["period"]), reverse=True)[:12]

    profile_cols: list[dict[str, Any]] = []
    for cname in col_names:
        vals = [str(r.get(cname) or "").strip() for r in decoded_rows]
        non_empty = [v for v in vals if v != ""]
        null_cnt = total_rows - len(non_empty)
        null_pct = (null_cnt * 100.0 / total_rows) if total_rows > 0 else 0.0
        m_meta = metric_map.get(cname)
        if m_meta is not None:
            col_type = str(m_meta["semantic_type"])
            min_str = f"{m_meta['min']:,.2f}".rstrip("0").rstrip(".") if int(m_meta["count"]) > 0 else ""
            max_str = f"{m_meta['max']:,.2f}".rstrip("0").rstrip(".") if int(m_meta["count"]) > 0 else ""
        else:
            col_type = "string"
            min_str = min(non_empty) if non_empty else ""
            max_str = max(non_empty) if non_empty else ""
        profile_cols.append(
            {
                "name": cname,
                "type": col_type,
                "required": False,
                "non_negative": False,
                "null_pct": round(null_pct, 1),
                "min_val": min_str,
                "max_val": max_str,
            }
        )

    sel_meta = metric_map.get(selected_metric)
    unit_hint = "KRW" if (sel_meta and sel_meta["semantic_type"] == "currency") else "COUNT"
    status_count_series = [{"period": x["entity_id"], "row_count": x["row_count"], "primary_sum": float(x["row_count"])} for x in by_entity]
    entity_metric_series = [{"period": x["entity_id"], "row_count": x["row_count"], "primary_sum": float(x["primary_sum"])} for x in by_entity]
    period_metric_series = [
        {
            "period": x["period"],
            "row_count": x["row_count"],
            "primary_sum": float(x["primary_sum"]) if selected_metric else float(x["row_count"]),
        }
        for x in by_period
    ]
    charts_svg = {
        "primary_svg": _render_period_trend_svg(
            entity_metric_series if selected_metric else status_count_series,
            title_label=f"{status_col or '구분'}별 {selected_metric or '건수'} 합계",
            unit_hint=unit_hint if selected_metric else "COUNT",
        ),
        "primary_title": f"{status_col or '구분'}별 {selected_metric or '건수'} 합계",
        "secondary_svg": _render_period_trend_svg(status_count_series, title_label="구분별 건수 분포", unit_hint="COUNT"),
        "secondary_title": f"{status_col or '구분'}별 건수 분포",
        "trend_svg": _render_period_trend_svg(
            period_metric_series,
            title_label="기간별 추이",
            unit_hint=unit_hint if selected_metric else "COUNT",
        ),
        "trend_title": f"{period_col or '기간'}별 {selected_metric or '건수'} 추이",
    }

    phi_hits = scan_text_for_phi(json.dumps(paged_rows, ensure_ascii=False, default=str))
    if phi_hits:
        raise ValueError(f"phi_leak_blocked_custom:{phi_hits[0]['kind']}")

    return {
        "dataset": ds,
        "contract_id": "custom_table",
        "is_dental": False,
        "is_custom": True,
        "custom_columns": [c for c in col_names if c != "_lineage_sha256"],
        "primary_metric_col": selected_metric,
        "selected_metric": selected_metric,
        "metric_columns": metric_columns,
        "period_col": period_col,
        "status_col": status_col,
        "status_facets": status_facets,
        "all_rows_count": len(all_decoded_rows),
        "filters": {
            "entity_id": entity_id.strip(),
            "date_from": date_from.strip(),
            "date_to": date_to.strip(),
            "provider_code": status_filter,
            "q": query.strip(),
            "sort_by": safe_sort,
            "sort_dir": "asc" if not reverse_dir else "desc",
            "page": safe_page,
            "per_page": safe_per_page,
            "metric": selected_metric,
        },
        "facets": {
            "entities": sorted({str(r["entity_id"] or "GLOBAL") for r in raw_rows}) or ["GLOBAL"],
            "providers": [],
            "sort_columns": [c for c in col_names if c != "_lineage_sha256"],
        },
        "summary_kpis": {
            "total_rows": total_rows,
            "primary_sum_local": round(metric_sum, 2),
            "primary_sum_usd": round(metric_avg, 2),
            "ebitda_sum": 0.0,
            "ebitda_margin_pct": 0.0,
            "cash_balance": 0.0,
            "ar_overdue_30d": 0.0,
        },
        "rows": paged_rows,
        "pagination": {
            "page": safe_page,
            "per_page": safe_per_page,
            "total_rows": total_rows,
            "total_pages": total_pages,
        },
        "pivots": {
            "by_entity": by_entity,
            "by_period": by_period,
        },
        "charts_svg": charts_svg,
        "schema_profile": {
            "contract_id": "custom_table",
            "version": "1.0.0",
            "primary_key": ["row_index"],
            "drop_columns": ["patient_name", "rrn", "phone", "email", "address"],
            "pseudonymize_columns": ["patient_id", "chart_no"],
            "formulas": [],
            "columns": profile_cols,
        },
        "ingest_runs": list_dataset_ingest_runs(store, ds_id),
        "grants": list_dataset_grants(store, ds_id) if user.role in _GRANT_ADMIN_ROLES else [],
    }


def query_structured_explorer(
    store: DatabaseStore,
    user: UserPrincipal,
    dataset_id: str,
    *,
    contracts_dir: Path,
    entity_id: str = "",
    date_from: str = "",
    date_to: str = "",
    provider_code: str = "",
    query: str = "",
    sort_by: str = "",
    sort_dir: str = "desc",
    page: int = 1,
    per_page: int = 25,
    export_all: bool = False,
    metric_col: str = "",
) -> dict[str, Any]:
    """Query a structured Silver or Custom table with 3D RBAC, live KPIs, pivot charts, and schema profile."""
    ds = get_market_dataset(store, dataset_id)
    if ds is None or str(ds["dataset_kind"]) != "structured_table":
        raise KeyError(f"dataset_not_found:{dataset_id}")

    allowed, code, scoped_entities = check_dataset_access(store, user, ds)
    if not allowed:
        store.log_audit(user.user_id, "market_view", "market_dataset", dataset_id, code, {})
        raise PermissionError(code)

    contract_id = str(ds["contract_id"])
    if contract_id == "custom_table":
        return _query_custom_table_explorer(
            store,
            user,
            ds,
            scoped_entities=scoped_entities,
            entity_id=entity_id,
            date_from=date_from,
            date_to=date_to,
            provider_code=provider_code,
            query=query,
            sort_by=sort_by,
            sort_dir=sort_dir,
            page=page,
            per_page=per_page,
            export_all=export_all,
            metric_col=metric_col,
        )

    is_dental = contract_id == "dental_billing"
    table_name = "silver_dental_billing" if is_dental else "silver_mso_monthly"
    sort_map = _DENTAL_SORT_COLUMNS if is_dental else _MSO_SORT_COLUMNS
    default_sort = "paid_date" if is_dental else "report_month"
    safe_sort_col = sort_map.get(sort_by.strip(), default_sort)
    safe_sort_dir = "ASC" if sort_dir.strip().lower() == "asc" else "DESC"
    tie_col = ", receipt_no ASC" if is_dental else ", entity_id ASC"

    safe_per_page = 5000 if export_all else (per_page if per_page in (25, 50, 100) else 25)
    safe_page = 1 if export_all else max(1, int(page))

    where_sql, params = _build_structured_where(
        contract_id=contract_id,
        scoped_entities=scoped_entities,
        entity_id=entity_id,
        date_from=date_from,
        date_to=date_to,
        provider_code=provider_code,
        query=query,
    )

    facet_params: dict[str, Any] = {}
    scope_only_where = _build_entity_predicate("entity_id", scoped_entities, facet_params)

    with store.connection() as conn:
        ent_facets = [
            str(r["entity_id"])
            for r in conn.execute(
                "".join(["SELECT DISTINCT entity_id FROM ", table_name, " WHERE ", scope_only_where, " ORDER BY entity_id"]),
                facet_params,
            ).fetchall()
        ]
        prov_facets: list[str] = []
        if is_dental:
            prov_facets = [
                str(r["provider_code"])
                for r in conn.execute(
                    "".join(
                        [
                            "SELECT DISTINCT provider_code FROM silver_dental_billing WHERE ",
                            scope_only_where,
                            " ORDER BY provider_code",
                        ]
                    ),
                    facet_params,
                ).fetchall()
            ]

        if is_dental:
            sum_sql = "".join(
                [
                    "SELECT COUNT(*) AS cnt, ",
                    "COALESCE(SUM(total_amount - refund_amount), 0.0) AS net_local, ",
                    "COALESCE(SUM(amount_reporting_usd), 0.0) AS net_usd, ",
                    "COALESCE(AVG(total_amount - refund_amount), 0.0) AS avg_local, ",
                    "COALESCE(SUM(covered_amount), 0.0) AS cov_sum, ",
                    "COALESCE(SUM(non_covered_amount), 0.0) AS non_cov_sum, ",
                    "COALESCE(SUM(refund_amount), 0.0) AS ref_sum ",
                    "FROM silver_dental_billing WHERE ",
                    where_sql,
                ]
            )
            srow = conn.execute(sum_sql, params).fetchone()
            total_rows = int(srow["cnt"] or 0)
            cov_sum = float(srow["cov_sum"] or 0.0)
            non_cov_sum = float(srow["non_cov_sum"] or 0.0)
            gross_sum = cov_sum + non_cov_sum
            non_cov_pct = (non_cov_sum * 100.0 / gross_sum) if gross_sum > 0 else 0.0
            summary_kpis = {
                "total_rows": total_rows,
                "primary_sum_local": round(float(srow["net_local"] or 0.0), 2),
                "primary_sum_usd": round(float(srow["net_usd"] or 0.0), 2),
                "avg_local": round(float(srow["avg_local"] or 0.0), 2),
                "non_covered_ratio_pct": round(non_cov_pct, 1),
                "covered_sum": round(cov_sum, 2),
                "non_covered_sum": round(non_cov_sum, 2),
                "refund_sum": round(float(srow["ref_sum"] or 0.0), 2),
            }

            total_pages = max(1, (total_rows + safe_per_page - 1) // safe_per_page)
            safe_page = min(safe_page, total_pages)
            page_params = {**params, "lim": safe_per_page, "off": (safe_page - 1) * safe_per_page}
            row_sql = "".join(
                [
                    "SELECT entity_id, country_code, currency_code, fx_rate_date, paid_date, receipt_no, ",
                    "patient_token, provider_code, covered_amount, non_covered_amount, total_amount, ",
                    "refund_amount, amount_local, amount_reporting_usd, _lineage_sha256 ",
                    "FROM silver_dental_billing WHERE ",
                    where_sql,
                    " ORDER BY ",
                    safe_sort_col,
                    " ",
                    safe_sort_dir,
                    tie_col,
                    " LIMIT :lim OFFSET :off",
                ]
            )
            data_rows = [dict(r) for r in conn.execute(row_sql, page_params).fetchall()]

            by_entity = [
                dict(r)
                for r in conn.execute(
                    "".join(
                        [
                            "SELECT entity_id, currency_code, COUNT(*) AS row_count, ",
                            "COALESCE(SUM(total_amount - refund_amount), 0.0) AS primary_sum, ",
                            "COALESCE(SUM(amount_reporting_usd), 0.0) AS usd_sum, ",
                            "COALESCE(SUM(non_covered_amount), 0.0) AS non_cov_sum ",
                            "FROM silver_dental_billing WHERE ",
                            where_sql,
                            " GROUP BY entity_id, currency_code ORDER BY usd_sum DESC",
                        ]
                    ),
                    params,
                ).fetchall()
            ]
            by_period = [
                dict(r)
                for r in conn.execute(
                    "".join(
                        [
                            "SELECT SUBSTR(paid_date, 1, 7) AS period, COUNT(*) AS row_count, ",
                            "COALESCE(SUM(total_amount - refund_amount), 0.0) AS primary_sum, ",
                            "COALESCE(SUM(amount_reporting_usd), 0.0) AS usd_sum ",
                            "FROM silver_dental_billing WHERE ",
                            where_sql,
                            " GROUP BY SUBSTR(paid_date, 1, 7) ORDER BY period DESC LIMIT 12",
                        ]
                    ),
                    params,
                ).fetchall()
            ]
            by_provider = [
                dict(r)
                for r in conn.execute(
                    "".join(
                        [
                            "SELECT provider_code, COUNT(*) AS receipts, ",
                            "COALESCE(SUM(total_amount - refund_amount), 0.0) AS net_local ",
                            "FROM silver_dental_billing WHERE ",
                            where_sql,
                            " GROUP BY provider_code ORDER BY net_local DESC LIMIT 8",
                        ]
                    ),
                    params,
                ).fetchall()
            ]
            charts_svg = {
                "primary_svg": render_provider_bar_svg(by_provider),
                "primary_title": "의료진별 순수납 금액 비교",
                "secondary_svg": render_mix_donut_svg(cov_sum, non_cov_sum),
                "secondary_title": "비급여 대 급여 수납 구성비",
                "trend_svg": _render_period_trend_svg(by_period, title_label="월별 순수납 추이"),
                "trend_title": "기간(월)별 순수납 집계 추이",
            }
        else:
            sum_sql = "".join(
                [
                    "SELECT COUNT(*) AS cnt, ",
                    "COALESCE(SUM(revenue), 0.0) AS rev_sum, ",
                    "COALESCE(SUM(direct_cost), 0.0) AS dc_sum, ",
                    "COALESCE(SUM(opex), 0.0) AS opex_sum, ",
                    "COALESCE(SUM(ebitda), 0.0) AS ebitda_sum, ",
                    "COALESCE(SUM(amount_reporting_usd), 0.0) AS usd_sum, ",
                    "COALESCE(MAX(cash_balance), 0.0) AS cash_max, ",
                    "COALESCE(MAX(ar_overdue_30d), 0.0) AS ar_max ",
                    "FROM silver_mso_monthly WHERE ",
                    where_sql,
                ]
            )
            srow = conn.execute(sum_sql, params).fetchone()
            total_rows = int(srow["cnt"] or 0)
            rev_sum = float(srow["rev_sum"] or 0.0)
            ebitda_sum = float(srow["ebitda_sum"] or 0.0)
            margin_pct = (ebitda_sum * 100.0 / rev_sum) if rev_sum > 0 else 0.0
            summary_kpis = {
                "total_rows": total_rows,
                "primary_sum_local": round(rev_sum, 2),
                "primary_sum_usd": round(float(srow["usd_sum"] or 0.0), 2),
                "ebitda_sum": round(ebitda_sum, 2),
                "ebitda_margin_pct": round(margin_pct, 1),
                "cash_balance": round(float(srow["cash_max"] or 0.0), 2),
                "ar_overdue_30d": round(float(srow["ar_max"] or 0.0), 2),
            }

            total_pages = max(1, (total_rows + safe_per_page - 1) // safe_per_page)
            safe_page = min(safe_page, total_pages)
            page_params = {**params, "lim": safe_per_page, "off": (safe_page - 1) * safe_per_page}
            row_sql = "".join(
                [
                    "SELECT entity_id, country_code, currency_code, fx_rate_date, report_month, ",
                    "revenue, direct_cost, opex, ebitda, cash_balance, ar_overdue_30d, ",
                    "amount_local, amount_reporting_usd, _lineage_sha256 ",
                    "FROM silver_mso_monthly WHERE ",
                    where_sql,
                    " ORDER BY ",
                    safe_sort_col,
                    " ",
                    safe_sort_dir,
                    tie_col,
                    " LIMIT :lim OFFSET :off",
                ]
            )
            data_rows = [dict(r) for r in conn.execute(row_sql, page_params).fetchall()]

            by_entity = [
                dict(r)
                for r in conn.execute(
                    "".join(
                        [
                            "SELECT entity_id, currency_code, COUNT(*) AS row_count, ",
                            "COALESCE(SUM(revenue), 0.0) AS primary_sum, ",
                            "COALESCE(SUM(amount_reporting_usd), 0.0) AS usd_sum, ",
                            "COALESCE(SUM(ebitda), 0.0) AS ebitda_sum ",
                            "FROM silver_mso_monthly WHERE ",
                            where_sql,
                            " GROUP BY entity_id, currency_code ORDER BY usd_sum DESC",
                        ]
                    ),
                    params,
                ).fetchall()
            ]
            by_period = [
                dict(r)
                for r in conn.execute(
                    "".join(
                        [
                            "SELECT report_month AS period, COUNT(*) AS row_count, ",
                            "COALESCE(SUM(revenue), 0.0) AS primary_sum, ",
                            "COALESCE(SUM(amount_reporting_usd), 0.0) AS usd_sum ",
                            "FROM silver_mso_monthly WHERE ",
                            where_sql,
                            " GROUP BY report_month ORDER BY period DESC LIMIT 12",
                        ]
                    ),
                    params,
                ).fetchall()
            ]
            pl_payload = {
                "revenue_krw": rev_sum,
                "direct_cost_krw": float(srow["dc_sum"] or 0.0),
                "opex_krw": float(srow["opex_sum"] or 0.0),
                "ebitda_krw": ebitda_sum,
                "cash_balance_krw": float(srow["cash_max"] or 0.0),
            }
            charts_svg = {
                "primary_svg": render_mso_pl_svg(pl_payload, lang="ko", currency="KRW"),
                "primary_title": "MSO 손익 구조 및 현금 잔액 비교 (KRW)",
                "secondary_svg": render_mso_pl_svg(pl_payload, lang="en", currency="USD"),
                "secondary_title": "MSO 손익 구조 (USD 환산 뷰)",
                "trend_svg": _render_period_trend_svg(by_period, title_label="월별 MSO 매출 추이"),
                "trend_title": "기간(월)별 매출 집계 추이",
            }

        contract_path = contracts_dir / "schemas" / f"{contract_id}.odcs.yaml"
        schema_profile = _build_schema_profile(
            conn,
            table_name=table_name,
            contract_path=contract_path,
            where_sql=where_sql,
            params=params,
        )

    phi_hits = scan_text_for_phi(json.dumps(data_rows, ensure_ascii=False, default=str))
    if phi_hits:
        raise ValueError(f"phi_leak_blocked_market:{phi_hits[0]['kind']}")

    return {
        "dataset": ds,
        "contract_id": contract_id,
        "is_dental": is_dental,
        "is_custom": False,
        "filters": {
            "entity_id": entity_id.strip(),
            "date_from": date_from.strip(),
            "date_to": date_to.strip(),
            "provider_code": provider_code.strip(),
            "q": query.strip(),
            "sort_by": safe_sort_col,
            "sort_dir": safe_sort_dir.lower(),
            "page": safe_page,
            "per_page": safe_per_page,
        },
        "facets": {
            "entities": ent_facets,
            "providers": prov_facets,
            "sort_columns": list(sort_map.keys()),
        },
        "summary_kpis": summary_kpis,
        "rows": data_rows,
        "pagination": {
            "page": safe_page,
            "per_page": safe_per_page,
            "total_rows": total_rows,
            "total_pages": total_pages,
        },
        "pivots": {
            "by_entity": by_entity,
            "by_period": by_period,
        },
        "charts_svg": charts_svg,
        "schema_profile": schema_profile,
        "ingest_runs": list_dataset_ingest_runs(store, dataset_id),
        "grants": list_dataset_grants(store, dataset_id) if user.role in _GRANT_ADMIN_ROLES else [],
    }


def _collect_permitted_chat_messages(
    store: DatabaseStore,
    user: UserPrincipal,
    *,
    scoped_entities: tuple[str, ...] | None = None,
    query: str = "",
    only_decisions: bool = False,
) -> list[dict[str, Any]]:
    q_low = query.strip().lower()
    messages: list[dict[str, Any]] = []

    with store.connection() as conn:
        tg_params: dict[str, Any] = {}
        tg_where = "1 = 1"
        if scoped_entities is not None:
            ent_pred = _build_entity_predicate("COALESCE(d.default_entity_id, '')", scoped_entities, tg_params, prefix="tg_e_")
            tg_where = f"({ent_pred} OR d.default_entity_id IS NULL OR d.default_entity_id = '')"

        tg_sql = "".join(
            [
                "SELECT m.chat_key, m.message_id, m.msg_date, m.msg_ts, m.sender_name, ",
                "m.text_clean, m.is_decision, COALESCE(c.chat_title, '텔레그램 채널') AS chat_title, ",
                "COALESCE(c.dept_code, 'ops_support') AS dept_code, COALESCE(d.default_entity_id, 'GLOBAL') AS entity_id ",
                "FROM telegram_messages m ",
                "LEFT JOIN telegram_chats c ON c.chat_key = m.chat_key ",
                "LEFT JOIN collector_departments d ON d.dept_code = c.dept_code ",
                "WHERE ",
                tg_where,
                " ORDER BY m.msg_date DESC, m.msg_ts ASC, m.message_id ASC LIMIT 300",
            ]
        )
        for r in conn.execute(tg_sql, tg_params).fetchall():
            txt = str(r["text_clean"] or "").strip()
            if not txt:
                continue
            is_dec = _is_decision_text(txt, int(r["is_decision"] or 0))
            if only_decisions and not is_dec:
                continue
            speaker = str(r["sender_name"] or "참여자")
            ch_title = str(r["chat_title"] or "텔레그램 채널")
            if q_low and q_low not in f"{txt} {speaker} {ch_title}".lower():
                continue
            ts_str = str(r["msg_ts"] or "")
            time_part = ts_str[11:16] if len(ts_str) >= 16 and "T" in ts_str else ts_str[-5:]
            messages.append(
                {
                    "msg_date": str(r["msg_date"] or ts_str[:10] or "2026-04-30"),
                    "msg_time": time_part or "09:00",
                    "channel": "telegram",
                    "channel_title": ch_title,
                    "dept_code": str(r["dept_code"] or "ops_support"),
                    "entity_id": str(r["entity_id"] or "GLOBAL"),
                    "speaker": speaker,
                    "text": txt,
                    "is_decision": is_dec,
                }
            )

        vis_where, vis_params = build_visible_where_clause(user)
        arch_sql = "".join(
            [
                "SELECT id, source_type, domain, COALESCE(entity_id, 'GLOBAL') AS entity_id, ",
                "title, body_clean, updated_at FROM archive_items WHERE ",
                vis_where,
                " AND source_type IN ('kakao', 'jandi', 'telegram') ",
                "ORDER BY updated_at DESC LIMIT 60",
            ]
        )
        line_re = re.compile(r"^\[(?P<sp>[^\]]+)\]\s*(?:\[(?P<tm>[^\]]+)\])?\s*(?P<tx>.+)$")
        from apps.web.markdown_view import extract_doc_metadata

        for doc in conn.execute(arch_sql, vis_params).fetchall():
            doc_date = str(doc["updated_at"] or "")[:10] or "2026-04-30"
            ch_type = str(doc["source_type"])
            ch_title = str(doc["title"])
            _, clean_body = extract_doc_metadata(str(doc["body_clean"] or ""), ch_title)
            raw_lines = [ln.strip() for ln in clean_body.splitlines() if ln.strip() and not ln.strip().startswith("#")]
            if not raw_lines:
                continue
            for idx, ln in enumerate(raw_lines[:30]):
                m = line_re.match(ln)
                if m:
                    speaker = m.group("sp").strip()
                    tm = (m.group("tm") or f"10:{idx % 60:02d}").strip()
                    tx = m.group("tx").strip()
                else:
                    speaker = "채널 기록"
                    tm = f"10:{idx % 60:02d}"
                    tx = ln
                is_dec = _is_decision_text(tx, False)
                if only_decisions and not is_dec:
                    continue
                if q_low and q_low not in f"{tx} {speaker} {ch_title}".lower():
                    continue
                messages.append(
                    {
                        "msg_date": doc_date,
                        "msg_time": tm[:8],
                        "channel": ch_type,
                        "channel_title": ch_title,
                        "dept_code": str(doc["domain"] or "ops"),
                        "entity_id": str(doc["entity_id"] or "GLOBAL"),
                        "speaker": speaker,
                        "text": tx,
                        "is_decision": is_dec,
                    }
                )

    phi_hits = scan_text_for_phi(json.dumps(messages, ensure_ascii=False))
    if phi_hits:
        raise ValueError(f"phi_leak_blocked_chat:{phi_hits[0]['kind']}")
    return messages


def query_collection_explorer(
    store: DatabaseStore,
    user: UserPrincipal,
    dataset_id: str,
    *,
    query: str = "",
    source_type: str = "all",
    dept_code: str = "all",
    selected_doc_id: str = "",
    only_decisions: bool = False,
) -> dict[str, Any]:
    """Query either the Master-Detail Wiki collection or the Chat Timeline collection under 3D RBAC."""
    ds = get_market_dataset(store, dataset_id)
    if ds is None or str(ds["dataset_kind"]) not in ("wiki_collection", "chat_collection"):
        raise KeyError(f"dataset_not_found:{dataset_id}")

    allowed, code, scoped_entities = check_dataset_access(store, user, ds)
    if not allowed:
        store.log_audit(user.user_id, "market_view", "market_dataset", dataset_id, code, {})
        raise PermissionError(code)

    kind = str(ds["dataset_kind"])
    grants = list_dataset_grants(store, dataset_id) if user.role in _GRANT_ADMIN_ROLES else []

    if kind == "wiki_collection":
        from apps.web.markdown_view import (
            extract_doc_metadata,
            plain_markdown_excerpt,
            render_markdown_to_safe_html,
        )

        raw_items = _enrich_archive_items_with_registry(
            store,
            search_archive(
                store,
                user,
                query.strip(),
                source_type=source_type if source_type and source_type != "all" else None,
                dept_code=dept_code if dept_code and dept_code != "all" else None,
                limit=100,
                log_zero_hit=False,
            ),
        )
        items = _filter_wiki_items_for_dataset(raw_items, ds, explicit_source=source_type)

        subkind_counts: dict[str, int] = {}
        for it in items:
            it["clean_excerpt"] = plain_markdown_excerpt(str(it.get("_body_clean") or it.get("summary") or ""), max_len=125)
            it.pop("_body_clean", None)
            sk = str(it.get("doc_subkind") or "project")
            subkind_counts[sk] = subkind_counts.get(sk, 0) + 1

        selected_detail: dict[str, Any] | None = None
        rendered_doc: dict[str, Any] = {
            "html": "",
            "toc": [],
            "meta": {},
            "todo_done": 0,
            "todo_total": 0,
            "reading_minutes": 1,
        }
        target_id = selected_doc_id.strip()
        id_list = [str(it["id"]) for it in items]
        if not target_id or target_id not in id_list:
            target_id = id_list[0] if id_list else ""

        prev_doc_id = ""
        next_doc_id = ""
        cur_index = 0
        if target_id and target_id in id_list:
            cur_index = id_list.index(target_id)
            if cur_index > 0:
                prev_doc_id = id_list[cur_index - 1]
            if cur_index + 1 < len(id_list):
                next_doc_id = id_list[cur_index + 1]

        if target_id:
            selected_detail = get_archive_item(store, user, target_id)
            if selected_detail is not None:
                meta, stripped_md = extract_doc_metadata(
                    str(selected_detail.get("body_clean") or ""),
                    str(selected_detail.get("title") or ""),
                )
                md_out = render_markdown_to_safe_html(stripped_md)
                rendered_doc = {
                    "html": md_out["html"],
                    "toc": md_out["toc"],
                    "meta": meta,
                    "todo_done": md_out.get("todo_done", 0),
                    "todo_total": md_out.get("todo_total", 0),
                    "reading_minutes": md_out.get("reading_minutes", 1),
                }

        return {
            "dataset": ds,
            "filters": {
                "q": query.strip(),
                "source_type": source_type.strip() or "all",
                "dept_code": dept_code.strip() or "all",
                "doc": target_id,
            },
            "items": items,
            "subkind_counts": subkind_counts,
            "selected_doc": selected_detail,
            "selected_index": cur_index + 1 if id_list else 0,
            "prev_doc_id": prev_doc_id,
            "next_doc_id": next_doc_id,
            "rendered_doc": rendered_doc,
            "grants": grants,
        }

    messages = _collect_permitted_chat_messages(
        store,
        user,
        scoped_entities=scoped_entities,
        query=query,
        only_decisions=only_decisions,
    )
    grouped: dict[str, list[dict[str, Any]]] = {}
    for msg in messages:
        grouped.setdefault(msg["msg_date"], []).append(msg)
    date_groups = [{"msg_date": d, "messages": grouped[d]} for d in sorted(grouped.keys(), reverse=True)]
    decision_count = sum(1 for m in messages if m["is_decision"])

    return {
        "dataset": ds,
        "filters": {
            "q": query.strip(),
            "only_decisions": bool(only_decisions),
        },
        "messages": messages,
        "date_groups": date_groups,
        "total_messages": len(messages),
        "decision_count": decision_count,
        "grants": grants,
    }


def build_contract_csv_template(contracts_dir: Path, contract_id: str) -> tuple[str, bytes]:
    """Return (download_filename, utf8_sig_csv_bytes) for an ODCS structured upload template."""
    clean_id = contract_id.strip().lower()
    if clean_id == "dental_billing":
        lines = [
            "entity_id,paid_date,receipt_no,patient_id,provider_code,covered_amount,non_covered_amount,total_amount,refund_amount",
            "KR_TU_GANGNAM,2026-05-01,RCP-202605-001,CHT-90001,DR_01,150000,850000,1000000,0",
        ]
        return ("dental_billing_template.csv", b"\xef\xbb\xbf" + "\n".join(lines).encode("utf-8"))

    if clean_id == "mso_monthly":
        lines = [
            "entity_id,report_month,revenue,direct_cost,opex,ebitda,cash_balance,ar_overdue_30d",
            "KR_MSO_HQ,2026-05,480000000,190000000,155000000,135000000,1810000000,54000000",
        ]
        return ("mso_monthly_template.csv", b"\xef\xbb\xbf" + "\n".join(lines).encode("utf-8"))

    raise KeyError(f"unknown_contract_template:{contract_id}")


def _parse_tabular_upload(filename: str, raw_bytes: bytes) -> list[dict[str, Any]]:
    ext = Path(nfc_name(filename)).suffix.lower()
    if ext == ".xlsx":
        with zipfile.ZipFile(io.BytesIO(raw_bytes), mode="r") as zf:
            infos = zf.infolist()
            if len(infos) > 200:
                raise ValueError("xlsx_too_many_entries")
            total_uncompressed = 0
            for info in infos:
                if (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ValueError("xlsx_symlink_blocked")
                if info.filename.lower().endswith("vbaproject.bin"):
                    raise ValueError("xlsx_macro_payload_blocked")
                total_uncompressed += info.file_size
                if total_uncompressed > 25 * 1024 * 1024:
                    raise ValueError("xlsx_uncompressed_limit_exceeded")
        import openpyxl  # type: ignore

        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
        sheet = wb.worksheets[0]
        raw_iter = sheet.iter_rows(values_only=True)
        header_row = next(raw_iter, None)
        if not header_row:
            return []
        headers = [str(h or "").strip() for h in header_row]
        rows: list[dict[str, Any]] = []
        for values in raw_iter:
            if values is None or all(v is None or str(v).strip() == "" for v in values):
                continue
            item: dict[str, Any] = {}
            for idx, h in enumerate(headers):
                if h and idx < len(values):
                    item[h] = "" if values[idx] is None else values[idx]
            rows.append(item)
        return rows

    decoded = ""
    for enc in ("utf-8-sig", "utf-8", "cp949"):
        try:
            decoded = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not decoded:
        decoded = raw_bytes.decode("utf-8", errors="replace")

    reader = csv.DictReader(io.StringIO(decoded))
    parsed: list[dict[str, Any]] = []
    for row in reader:
        if not row or all(v is None or str(v).strip() == "" for v in row.values()):
            continue
        parsed.append({str(k).strip(): ("" if v is None else str(v).strip()) for k, v in row.items() if k})
    return parsed


def _ingest_custom_table_upload(
    store: DatabaseStore,
    paths: AppPaths,
    user: UserPrincipal,
    *,
    raw_rows: list[dict[str, Any]],
    norm_filename: str,
    raw_bytes: bytes,
    phi_salt: bytes,
    custom_title: str,
    custom_summary: str,
    category_code: str,
    owner_dept_code: str,
    source_channel: str,
    refresh_cycle: str,
    tags_raw: str,
    sensitivity_raw: str,
    explicit_dataset_id: str = "",
) -> tuple[bool, str, dict[str, Any]]:
    title_clean = nfc_name(custom_title).strip()[:120] or Path(norm_filename).stem
    summary_clean = (
        nfc_name(custom_summary).strip()[:240]
        or f"{norm_filename} 기반 가명화 정형 데이터셋 ({len(raw_rows)}행)"
    )
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    ym = datetime.now(timezone.utc).strftime("%Y-%m")
    bronze_rel = f"market/custom_table/{ym}/{file_sha256[:12]}_{norm_filename}"
    bronze_path = safe_join(paths.bronze_dir, bronze_rel)
    bronze_path.parent.mkdir(parents=True, exist_ok=True)
    bronze_path.write_bytes(raw_bytes)

    clean_rows: list[dict[str, Any]] = []
    redaction_events: list[str] = []
    for raw in raw_rows[:5000]:
        sanitized, events = sanitize_record_for_silver(raw, phi_salt)
        redaction_events.extend(events)
        clean_rows.append({str(k): v for k, v in sanitized.items()})

    phi_hits = scan_text_for_phi(json.dumps(clean_rows, ensure_ascii=False, default=str))
    if phi_hits:
        return (
            False,
            f"가명화 후 잔여 개인식별정보 패턴({phi_hits[0]['kind']})이 감지되어 적재가 차단되었습니다.",
            {"code": "phi_leak_blocked"},
        )

    col_order: list[str] = []
    for r in clean_rows:
        for k in r.keys():
            if k not in col_order:
                col_order.append(k)

    inferred_ingest = _infer_custom_table_schema(col_order, clean_rows)
    inferred_metrics = inferred_ingest["metric_columns"]
    primary_metric_col = str(inferred_metrics[0]["name"]) if inferred_metrics else ""
    inferred_period_col = str(inferred_ingest["period_col"] or "")

    ds_slug = hashlib.sha256(f"{title_clean}:{owner_dept_code}".encode("utf-8")).hexdigest()[:10]
    clean_explicit = explicit_dataset_id.strip().lower()
    dataset_id = (
        clean_explicit
        if clean_explicit and re.fullmatch(r"ds_[a-z0-9_]{3,40}", clean_explicit)
        else f"ds_custom_{ds_slug}"
    )
    sens_val = (
        Sensitivity.L2_ENTITY_RESTRICTED.value
        if sensitivity_raw == Sensitivity.L2_ENTITY_RESTRICTED.value
        else Sensitivity.L3_INTERNAL.value
    )
    default_ent: str | None = None
    if sens_val == Sensitivity.L2_ENTITY_RESTRICTED.value and "*" not in user.allowed_entities:
        concrete = sorted(e for e in user.allowed_entities if e and e != "*")
        default_ent = concrete[0] if concrete else None

    cat_clean = category_code.strip() or "clinical_billing"
    dept_clean = owner_dept_code.strip() or "ops_support"
    src_clean = nfc_name(source_channel).strip()[:40] or "CSV·XLSX 직접 등록"
    cyc_clean = refresh_cycle.strip() if refresh_cycle.strip() in VALID_REFRESH_CYCLES else "수시"
    tags_list = parse_tags_input(tags_raw) or ["커스텀테이블", Path(norm_filename).suffix.lstrip(".").upper() or "CSV"]
    now_iso = utc_iso()
    run_id = f"mrun_{uuid.uuid4().hex[:12]}"

    with store.write_connection() as conn:
        cat_ok = conn.execute("SELECT 1 FROM market_categories WHERE category_code = :c", {"c": cat_clean}).fetchone()
        if cat_ok is None:
            cat_clean = "clinical_billing"
        conn.execute(
            "INSERT INTO market_datasets ("
            "id, title, summary, dataset_kind, category_code, source_channel, refresh_cycle, tags_json, "
            "lifecycle_status, domain, entity_id, sensitivity, contract_id, source_config_json, "
            "owner_dept_code, row_or_doc_count, dq_pass_rate, last_ingested_at, lineage_sha256, created_at, updated_at"
            ") VALUES ("
            ":id, :title, :summary, 'structured_table', :cat, :src, :cyc, :tags, "
            "'active', 'ops', :ent, :sens, 'custom_table', :cfg, "
            ":dept, :cnt, 100.0, :ts, :sha, :ts, :ts"
            ") ON CONFLICT(id) DO UPDATE SET "
            "summary = excluded.summary, category_code = excluded.category_code, "
            "source_channel = excluded.source_channel, refresh_cycle = excluded.refresh_cycle, "
            "tags_json = excluded.tags_json, owner_dept_code = excluded.owner_dept_code, "
            "source_config_json = excluded.source_config_json, row_or_doc_count = excluded.row_or_doc_count, "
            "last_ingested_at = excluded.last_ingested_at, lineage_sha256 = excluded.lineage_sha256, updated_at = excluded.updated_at",
            {
                "id": dataset_id,
                "title": title_clean,
                "summary": summary_clean,
                "cat": cat_clean,
                "src": src_clean,
                "cyc": cyc_clean,
                "tags": json.dumps(tags_list, ensure_ascii=False),
                "ent": default_ent,
                "sens": sens_val,
                "cfg": json.dumps({"columns": col_order, "primary_metric_col": primary_metric_col}, ensure_ascii=False),
                "dept": dept_clean,
                "cnt": len(clean_rows),
                "ts": now_iso,
                "sha": file_sha256,
            },
        )
        conn.execute("DELETE FROM market_custom_rows WHERE dataset_id = :ds_id", {"ds_id": dataset_id})
        ins_row = (
            "INSERT INTO market_custom_rows ("
            "dataset_id, row_index, entity_id, period_key, primary_amount, row_json, _lineage_sha256, created_at"
            ") VALUES (:ds_id, :ridx, :ent, :per, :amt, :rjson, :sha, :ts)"
        )
        for ridx, r in enumerate(clean_rows):
            row_ent = str(r.get("entity_id") or r.get("거점") or default_ent or "GLOBAL").strip() or "GLOBAL"
            row_per = str(
                (r.get(inferred_period_col) if inferred_period_col else "")
                or r.get("회의_날짜")
                or r.get("업무_마감일")
                or r.get("시작일")
                or r.get("최종_편집일")
                or r.get("paid_date")
                or r.get("report_month")
                or r.get("date")
                or r.get("일자")
                or ""
            ).strip()[:10]
            row_amt = (_try_float(r.get(primary_metric_col)) or 0.0) if primary_metric_col else 0.0
            conn.execute(
                ins_row,
                {
                    "ds_id": dataset_id,
                    "ridx": ridx,
                    "ent": row_ent,
                    "per": row_per,
                    "amt": row_amt,
                    "rjson": json.dumps(r, ensure_ascii=False, default=str),
                    "sha": file_sha256,
                    "ts": now_iso,
                },
            )
        conn.execute(
            "INSERT INTO market_ingest_runs ("
            "id, dataset_id, actor_user_id, filename, rows_accepted, rows_rejected, "
            "phi_redactions, dq_passed, dq_failed, lineage_sha256, detail_json, created_at"
            ") VALUES (:id, :ds_id, :uid, :fname, :acc, 0, :phi, :acc, 0, :sha, :det, :ts)",
            {
                "id": run_id,
                "ds_id": dataset_id,
                "uid": user.user_id,
                "fname": norm_filename,
                "acc": len(clean_rows),
                "phi": len(redaction_events),
                "sha": file_sha256,
                "det": json.dumps({"bronze_path": bronze_rel, "columns": col_order}, ensure_ascii=False),
                "ts": now_iso,
            },
        )

    store.log_audit(
        user.user_id,
        "market_ingest",
        "market_dataset",
        dataset_id,
        "allow:custom_dataset_ingested",
        {"title": title_clean, "category_code": cat_clean, "rows": len(clean_rows)},
    )
    return (
        True,
        f"새 데이터셋 '{title_clean}' 등록 및 {len(clean_rows)}행 적재 완료 (PHI 가명화·제거 {len(redaction_events)}건)",
        {"dataset_id": dataset_id, "run_id": run_id, "rows_accepted": len(clean_rows)},
    )


def ingest_structured_upload(
    store: DatabaseStore,
    paths: AppPaths,
    user: UserPrincipal,
    *,
    contracts_dir: Path,
    contract_id: str,
    filename: str,
    raw_bytes: bytes,
    phi_salt: bytes,
    custom_title: str = "",
    custom_summary: str = "",
    category_code: str = "",
    owner_dept_code: str = "",
    source_channel: str = "",
    refresh_cycle: str = "",
    tags_raw: str = "",
    sensitivity_raw: str = "",
) -> tuple[bool, str, dict[str, Any]]:
    """Sanitize PII/PHI, enforce ODCS DQ or register a categorized custom table, and refresh Data Market."""
    ensure_default_market_datasets(store)
    if user.role not in _INTERNAL_UPLOAD_ROLES:
        return (False, "권한 부족: 내부 구성원만 정형 데이터를 적재할 수 있습니다.", {"code": "deny:role_not_permitted"})

    clean_contract = contract_id.strip().lower()
    if clean_contract not in ("dental_billing", "mso_monthly", "custom_table"):
        return (False, f"지원하지 않는 데이터 계약입니다: {clean_contract}", {"code": "invalid_contract"})

    if clean_contract == "mso_monthly" and user.role in (Role.CLINIC_LEAD, Role.STAFF):
        return (False, "권한 부족: 본사 MSO 원장은 본사 운영팀 이상만 적재할 수 있습니다.", {"code": "deny:mso_upload_forbidden"})

    norm_filename = nfc_name(filename or f"{clean_contract}.csv")
    if not raw_bytes:
        return (False, "업로드된 파일이 비어 있습니다.", {"code": "empty_file"})

    try:
        raw_rows = _parse_tabular_upload(norm_filename, raw_bytes)
    except Exception as exc:
        return (False, f"파일 파싱 실패: {exc}", {"code": "parse_error"})

    if not raw_rows:
        return (False, "유효한 데이터 행이 없습니다. 헤더와 최소 1개 이상의 행을 확인해 주세요.", {"code": "empty_rows"})

    if clean_contract == "custom_table":
        return _ingest_custom_table_upload(
            store,
            paths,
            user,
            raw_rows=raw_rows,
            norm_filename=norm_filename,
            raw_bytes=raw_bytes,
            phi_salt=phi_salt,
            custom_title=custom_title,
            custom_summary=custom_summary,
            category_code=category_code,
            owner_dept_code=owner_dept_code,
            source_channel=source_channel,
            refresh_cycle=refresh_cycle,
            tags_raw=tags_raw,
            sensitivity_raw=sensitivity_raw,
        )

    dataset_id = "ds_dental_billing" if clean_contract == "dental_billing" else "ds_mso_monthly"
    contract_path = contracts_dir / "schemas" / f"{clean_contract}.odcs.yaml"
    contract = load_odcs_contract(contract_path)
    phi_pol = contract.get("phi_policy") if isinstance(contract.get("phi_policy"), dict) else {}
    drop_cols = {str(c) for c in phi_pol.get("drop_columns", [])}
    pseudo_cols = {str(c) for c in phi_pol.get("pseudonymize_columns", [])}

    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    ym = datetime.now(timezone.utc).strftime("%Y-%m")
    bronze_rel = f"market/{clean_contract}/{ym}/{file_sha256[:12]}_{norm_filename}"
    bronze_path = safe_join(paths.bronze_dir, bronze_rel)
    bronze_path.parent.mkdir(parents=True, exist_ok=True)
    bronze_path.write_bytes(raw_bytes)

    prepared_rows: list[dict[str, Any]] = []
    redaction_events: list[str] = []

    try:
        for idx, raw in enumerate(raw_rows):
            sanitized, events = sanitize_record_for_silver(
                raw,
                phi_salt,
                drop_columns=drop_cols,
                pseudo_columns=pseudo_cols,
            )
            redaction_events.extend(events)

            ent_id = str(sanitized.get("entity_id") or "").strip()
            if not ent_id:
                return (False, f"{idx + 1}번째 행에 entity_id가 누락되었습니다.", {"code": "missing_entity_id"})
            if "*" not in user.allowed_entities and ent_id not in user.allowed_entities:
                return (
                    False,
                    f"권한 범위 밖 거점({ent_id}) 데이터는 업로드할 수 없습니다.",
                    {"code": "deny:entity_scope_violation"},
                )

            country = str(sanitized.get("country_code") or ("JP" if ent_id.startswith("JP_") else "KR")).strip().upper()
            currency = str(sanitized.get("currency_code") or ("JPY" if country == "JP" else "KRW")).strip().upper()
            fx_div = 155.0 if currency == "JPY" else 1380.0

            if clean_contract == "dental_billing":
                paid_date = str(sanitized.get("paid_date") or "").strip()
                receipt_no = str(sanitized.get("receipt_no") or "").strip()
                patient_tok = str(sanitized.get("patient_token") or "").strip()
                provider = str(sanitized.get("provider_code") or "").strip()
                cov = _safe_float(sanitized.get("covered_amount"), 0.0)
                non_cov = _safe_float(sanitized.get("non_covered_amount"), 0.0)
                tot = _safe_float(sanitized.get("total_amount"), 0.0)
                ref = _safe_float(sanitized.get("refund_amount"), 0.0)
                amt_local = (
                    _safe_float(sanitized.get("amount_local"))
                    if str(sanitized.get("amount_local") or "").strip()
                    else (tot - ref)
                )
                amt_usd = (
                    _safe_float(sanitized.get("amount_reporting_usd"))
                    if str(sanitized.get("amount_reporting_usd") or "").strip()
                    else round(amt_local / fx_div, 2)
                )
                fx_date = str(sanitized.get("fx_rate_date") or paid_date or "2026-04-30").strip()
                prepared_rows.append(
                    {
                        "entity_id": ent_id,
                        "country_code": country,
                        "currency_code": currency,
                        "fx_rate_date": fx_date,
                        "amount_local": amt_local,
                        "amount_reporting_usd": amt_usd,
                        "_lineage_sha256": file_sha256,
                        "paid_date": paid_date,
                        "receipt_no": receipt_no,
                        "patient_token": patient_tok,
                        "provider_code": provider,
                        "covered_amount": cov,
                        "non_covered_amount": non_cov,
                        "total_amount": tot,
                        "refund_amount": ref,
                    }
                )
            else:
                rep_month = str(sanitized.get("report_month") or "").strip()
                rev = _safe_float(sanitized.get("revenue"), 0.0)
                dc = _safe_float(sanitized.get("direct_cost"), 0.0)
                opex = _safe_float(sanitized.get("opex"), 0.0)
                ebitda = _safe_float(sanitized.get("ebitda"), 0.0)
                cash = _safe_float(sanitized.get("cash_balance"), 0.0)
                ar_ov = _safe_float(sanitized.get("ar_overdue_30d"), 0.0)
                amt_local = (
                    _safe_float(sanitized.get("amount_local"))
                    if str(sanitized.get("amount_local") or "").strip()
                    else rev
                )
                amt_usd = (
                    _safe_float(sanitized.get("amount_reporting_usd"))
                    if str(sanitized.get("amount_reporting_usd") or "").strip()
                    else round(amt_local / fx_div, 2)
                )
                fx_date = str(sanitized.get("fx_rate_date") or f"{rep_month}-28").strip()
                prepared_rows.append(
                    {
                        "entity_id": ent_id,
                        "country_code": country,
                        "currency_code": currency,
                        "fx_rate_date": fx_date,
                        "amount_local": amt_local,
                        "amount_reporting_usd": amt_usd,
                        "_lineage_sha256": file_sha256,
                        "report_month": rep_month,
                        "revenue": rev,
                        "direct_cost": dc,
                        "opex": opex,
                        "ebitda": ebitda,
                        "cash_balance": cash,
                        "ar_overdue_30d": ar_ov,
                    }
                )
    except ValueError as exc:
        return (False, f"숫자 형식 오류: {exc}", {"code": "invalid_numeric"})

    dq = run_dq_checks(prepared_rows, contract)
    now_iso = utc_iso()
    run_id = f"mrun_{uuid.uuid4().hex[:12]}"

    if int(dq["failed"]) > 0:
        failures = [str(f) for f in dq.get("failures", [])]
        with store.write_connection() as conn:
            conn.execute(
                "INSERT INTO market_ingest_runs ("
                "id, dataset_id, actor_user_id, filename, rows_accepted, rows_rejected, "
                "phi_redactions, dq_passed, dq_failed, lineage_sha256, detail_json, created_at"
                ") VALUES (:id, :ds_id, :uid, :fname, 0, :rej, :phi, :dqp, :dqf, :sha, :det, :ts)",
                {
                    "id": run_id,
                    "ds_id": dataset_id,
                    "uid": user.user_id,
                    "fname": norm_filename,
                    "rej": len(prepared_rows),
                    "phi": len(redaction_events),
                    "dqp": int(dq["passed"]),
                    "dqf": int(dq["failed"]),
                    "sha": file_sha256,
                    "det": json.dumps({"failures": failures[:10]}, ensure_ascii=False),
                    "ts": now_iso,
                },
            )
        store.log_audit(
            user.user_id,
            "market_ingest",
            "market_dataset",
            dataset_id,
            "deny:odcs_dq_failed",
            {"filename": norm_filename, "failures": failures[:5]},
        )
        joined_fail = ", ".join(failures[:3])
        return (
            False,
            f"ODCS 데이터 품질 검증 실패 ({joined_fail}): 수식 정합성 및 필수 컬럼을 확인해 주세요.",
            {"run_id": run_id, "failures": failures},
        )

    phi_hits = scan_text_for_phi(json.dumps(prepared_rows, ensure_ascii=False, default=str))
    if phi_hits:
        return (
            False,
            f"가명화 후 잔여 개인식별정보 패턴({phi_hits[0]['kind']})이 감지되어 적재가 차단되었습니다.",
            {"code": "phi_leak_blocked"},
        )

    with store.write_connection() as conn:
        if clean_contract == "dental_billing":
            upsert_sql = (
                "INSERT INTO silver_dental_billing ("
                "entity_id, country_code, currency_code, fx_rate_date, amount_local, amount_reporting_usd, "
                "_lineage_sha256, paid_date, receipt_no, patient_token, provider_code, "
                "covered_amount, non_covered_amount, total_amount, refund_amount"
                ") VALUES ("
                ":entity_id, :country_code, :currency_code, :fx_rate_date, :amount_local, :amount_reporting_usd, "
                ":_lineage_sha256, :paid_date, :receipt_no, :patient_token, :provider_code, "
                ":covered_amount, :non_covered_amount, :total_amount, :refund_amount"
                ") ON CONFLICT(entity_id, paid_date, receipt_no) DO UPDATE SET "
                "country_code = excluded.country_code, "
                "currency_code = excluded.currency_code, "
                "fx_rate_date = excluded.fx_rate_date, "
                "amount_local = excluded.amount_local, "
                "amount_reporting_usd = excluded.amount_reporting_usd, "
                "_lineage_sha256 = excluded._lineage_sha256, "
                "patient_token = excluded.patient_token, "
                "provider_code = excluded.provider_code, "
                "covered_amount = excluded.covered_amount, "
                "non_covered_amount = excluded.non_covered_amount, "
                "total_amount = excluded.total_amount, "
                "refund_amount = excluded.refund_amount"
            )
            for row in prepared_rows:
                conn.execute(upsert_sql, row)
            new_cnt = int(conn.execute("SELECT COUNT(*) AS cnt FROM silver_dental_billing").fetchone()["cnt"] or 0)
        else:
            upsert_sql = (
                "INSERT INTO silver_mso_monthly ("
                "entity_id, country_code, currency_code, fx_rate_date, amount_local, amount_reporting_usd, "
                "_lineage_sha256, report_month, revenue, direct_cost, opex, ebitda, cash_balance, ar_overdue_30d"
                ") VALUES ("
                ":entity_id, :country_code, :currency_code, :fx_rate_date, :amount_local, :amount_reporting_usd, "
                ":_lineage_sha256, :report_month, :revenue, :direct_cost, :opex, :ebitda, :cash_balance, :ar_overdue_30d"
                ") ON CONFLICT(entity_id, report_month) DO UPDATE SET "
                "country_code = excluded.country_code, "
                "currency_code = excluded.currency_code, "
                "fx_rate_date = excluded.fx_rate_date, "
                "amount_local = excluded.amount_local, "
                "amount_reporting_usd = excluded.amount_reporting_usd, "
                "_lineage_sha256 = excluded._lineage_sha256, "
                "revenue = excluded.revenue, "
                "direct_cost = excluded.direct_cost, "
                "opex = excluded.opex, "
                "ebitda = excluded.ebitda, "
                "cash_balance = excluded.cash_balance, "
                "ar_overdue_30d = excluded.ar_overdue_30d"
            )
            for row in prepared_rows:
                conn.execute(upsert_sql, row)
            new_cnt = int(conn.execute("SELECT COUNT(*) AS cnt FROM silver_mso_monthly").fetchone()["cnt"] or 0)

        conn.execute(
            "INSERT INTO market_ingest_runs ("
            "id, dataset_id, actor_user_id, filename, rows_accepted, rows_rejected, "
            "phi_redactions, dq_passed, dq_failed, lineage_sha256, detail_json, created_at"
            ") VALUES (:id, :ds_id, :uid, :fname, :acc, 0, :phi, :dqp, 0, :sha, :det, :ts)",
            {
                "id": run_id,
                "ds_id": dataset_id,
                "uid": user.user_id,
                "fname": norm_filename,
                "acc": len(prepared_rows),
                "phi": len(redaction_events),
                "dqp": int(dq["passed"]),
                "sha": file_sha256,
                "det": json.dumps({"bronze_path": bronze_rel}, ensure_ascii=False),
                "ts": now_iso,
            },
        )
        conn.execute(
            "UPDATE market_datasets SET row_or_doc_count = :cnt, last_ingested_at = :ts, "
            "lineage_sha256 = :sha, updated_at = :ts WHERE id = :ds_id",
            {"cnt": new_cnt, "ts": now_iso, "sha": file_sha256, "ds_id": dataset_id},
        )

    if any([category_code.strip(), owner_dept_code.strip(), refresh_cycle.strip(), tags_raw.strip()]) and user.role in _TAXONOMY_MANAGE_ROLES:
        try:
            extra_tags: list[str] | None = None
            if tags_raw.strip():
                cur_ds = get_market_dataset(store, dataset_id)
                merged = (cur_ds.get("tags", []) if cur_ds else []) + parse_tags_input(tags_raw)
                extra_tags = parse_tags_input(merged)
            update_dataset_classification(
                store,
                user,
                dataset_id=dataset_id,
                category_code=category_code,
                owner_dept_code=owner_dept_code,
                source_channel=source_channel,
                refresh_cycle=refresh_cycle,
                tags_raw=extra_tags,
            )
        except Exception:
            pass

    try:
        if clean_contract == "dental_billing":
            sample_row = prepared_rows[-1]
            build_daily_flash_snapshot(
                store,
                period=str(sample_row["paid_date"]),
                entity_id=str(sample_row["entity_id"]),
            )
        else:
            sample_row = prepared_rows[-1]
            build_monthly_board_snapshot(store, period=str(sample_row["report_month"]))
    except Exception:
        pass

    store.log_audit(
        user.user_id,
        "market_ingest",
        "market_dataset",
        dataset_id,
        "allow:structured_ingested",
        {
            "filename": norm_filename,
            "rows_accepted": len(prepared_rows),
            "phi_redactions": len(redaction_events),
            "lineage_sha256": file_sha256,
        },
    )
    msg = (
        f"{norm_filename} 적재 완료: {len(prepared_rows)}행 반영 "
        f"(개인식별정보 가명화·제거 {len(redaction_events)}건, ODCS 검증 통과)"
    )
    return (
        True,
        msg,
        {
            "dataset_id": dataset_id,
            "run_id": run_id,
            "rows_accepted": len(prepared_rows),
            "phi_redactions": len(redaction_events),
            "lineage_sha256": file_sha256,
        },
    )


def export_dataset_slice(
    store: DatabaseStore,
    user: UserPrincipal,
    dataset_id: str,
    *,
    contracts_dir: Path,
    export_format: str = "csv",
    entity_id: str = "",
    date_from: str = "",
    date_to: str = "",
    provider_code: str = "",
    query: str = "",
    source_type: str = "all",
    dept_code: str = "all",
    only_decisions: bool = False,
) -> tuple[str, str, bytes]:
    """Serialize the caller's exact filtered view into UTF-8-SIG CSV, JSON+Schema, or Markdown bundle."""
    ds = get_market_dataset(store, dataset_id)
    if ds is None:
        raise KeyError(f"dataset_not_found:{dataset_id}")

    fmt = export_format.strip().lower() or "csv"
    if fmt not in ("csv", "json", "md"):
        raise ValueError(f"unsupported_export_format:{fmt}")

    kind = str(ds["dataset_kind"])
    date_tag = datetime.now(timezone.utc).strftime("%Y%m%d")

    if kind == "structured_table":
        exp = query_structured_explorer(
            store,
            user,
            dataset_id,
            contracts_dir=contracts_dir,
            entity_id=entity_id,
            date_from=date_from,
            date_to=date_to,
            provider_code=provider_code,
            query=query,
            export_all=True,
        )
        rows = exp["rows"]
        col_order = [c["name"] for c in exp["schema_profile"]["columns"]]

        if fmt == "json":
            payload = {
                "dataset_id": dataset_id,
                "title": ds["title"],
                "category_code": ds.get("category_code", ""),
                "tags": ds.get("tags", []),
                "exported_at": utc_iso(),
                "count": len(rows),
                "lineage_sha256": ds.get("lineage_sha256", ""),
                "filters": exp["filters"],
                "summary_kpis": exp["summary_kpis"],
                "schema": exp["schema_profile"],
                "rows": rows,
            }
            text_out = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
            ctype = "application/json; charset=utf-8"
            raw_out = text_out.encode("utf-8")
            ext = "json"
        elif fmt == "md":
            md_lines = [
                f"# {ds['title']}",
                "",
                f"- 데이터셋 ID: `{dataset_id}` | 분류: `{ds.get('category_code', '')}`",
                f"- 추출 행 수: {len(rows)}행",
                f"- 리니지 해시: `{ds.get('lineage_sha256', '')[:16]}`",
                "",
                "| " + " | ".join(col_order[:8]) + " |",
                "| " + " | ".join("---" for _ in col_order[:8]) + " |",
            ]
            for r in rows[:200]:
                md_lines.append("| " + " | ".join(str(r.get(c, "")) for c in col_order[:8]) + " |")
            text_out = "\n".join(md_lines) + "\n"
            ctype = "text/markdown; charset=utf-8"
            raw_out = text_out.encode("utf-8")
            ext = "md"
        else:
            buf = io.StringIO()
            writer = csv.DictWriter(buf, fieldnames=col_order, extrasaction="ignore")
            writer.writeheader()
            for r in rows:
                writer.writerow({k: r.get(k, "") for k in col_order})
            text_out = buf.getvalue()
            ctype = "text/csv; charset=utf-8"
            raw_out = b"\xef\xbb\xbf" + text_out.encode("utf-8")
            ext = "csv"

    elif kind == "wiki_collection":
        col = query_collection_explorer(
            store,
            user,
            dataset_id,
            query=query,
            source_type=source_type,
            dept_code=dept_code,
        )
        items = col["items"]
        if fmt == "csv":
            fields = ["id", "source_type", "domain", "entity_id", "sensitivity", "title", "updated_at", "lineage_sha256"]
            buf = io.StringIO()
            writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            for it in items:
                writer.writerow({k: it.get(k, "") for k in fields})
            text_out = buf.getvalue()
            ctype = "text/csv; charset=utf-8"
            raw_out = b"\xef\xbb\xbf" + text_out.encode("utf-8")
            ext = "csv"
        elif fmt == "json":
            docs_full = []
            for it in items[:50]:
                full = get_archive_item(store, user, str(it["id"]))
                if full is not None:
                    docs_full.append(full)
            text_out = json.dumps(
                {"dataset_id": dataset_id, "count": len(docs_full), "items": docs_full},
                ensure_ascii=False,
                indent=2,
                default=str,
            )
            ctype = "application/json; charset=utf-8"
            raw_out = text_out.encode("utf-8")
            ext = "json"
        else:
            from apps.web.markdown_view import extract_doc_metadata

            md_parts = [
                f"# {ds['title']} — 통합 브리핑 번들",
                "",
                f"- 포함 문서 수: {len(items)}건",
                f"- 추출 시각: {utc_iso()}",
                "",
                "## 목차",
            ]
            bodies: list[str] = []
            for idx, it in enumerate(items[:50], start=1):
                full = get_archive_item(store, user, str(it["id"]))
                if full is None:
                    continue
                md_parts.append(f"{idx}. {full['title']} (`{full['source_type']}` · `{full['sensitivity']}`)")
                _, clean_md = extract_doc_metadata(str(full.get("body_clean") or ""), str(full.get("title") or ""))
                bodies.append(
                    f"\n---\n\n## {idx}. {full['title']}\n\n"
                    f"- 원본 유형: `{full['source_type']}` | 거점: `{full.get('entity_id') or 'GLOBAL'}` "
                    f"| 리니지: `{str(full.get('lineage_sha256') or '')[:16]}`\n\n"
                    f"{clean_md.strip()}\n"
                )
            text_out = "\n".join(md_parts) + "\n" + "".join(bodies)
            ctype = "text/markdown; charset=utf-8"
            raw_out = text_out.encode("utf-8")
            ext = "md"

    else:
        col = query_collection_explorer(
            store,
            user,
            dataset_id,
            query=query,
            only_decisions=only_decisions,
        )
        msgs = col["messages"]
        if fmt == "json":
            text_out = json.dumps(
                {"dataset_id": dataset_id, "count": len(msgs), "only_decisions": only_decisions, "messages": msgs},
                ensure_ascii=False,
                indent=2,
            )
            ctype = "application/json; charset=utf-8"
            raw_out = text_out.encode("utf-8")
            ext = "json"
        elif fmt == "md":
            md_lines = [
                f"# {ds['title']}",
                "",
                f"- 메시지 수: {len(msgs)}건 (결정사항 필터: {'켜짐' if only_decisions else '전체'})",
                "",
            ]
            for grp in col["date_groups"]:
                md_lines.append(f"## {grp['msg_date']}")
                for m in grp["messages"]:
                    badge = "[결정] " if m["is_decision"] else ""
                    md_lines.append(f"- `{m['msg_time']}` **{m['speaker']}** ({m['channel_title']}): {badge}{m['text']}")
                md_lines.append("")
            text_out = "\n".join(md_lines)
            ctype = "text/markdown; charset=utf-8"
            raw_out = text_out.encode("utf-8")
            ext = "md"
        else:
            fields = ["msg_date", "msg_time", "channel", "channel_title", "entity_id", "speaker", "is_decision", "text"]
            buf = io.StringIO()
            writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            for m in msgs:
                writer.writerow(m)
            text_out = buf.getvalue()
            ctype = "text/csv; charset=utf-8"
            raw_out = b"\xef\xbb\xbf" + text_out.encode("utf-8")
            ext = "csv"

    phi_hits = scan_text_for_phi(text_out)
    if phi_hits:
        raise ValueError(f"phi_leak_blocked_export:{phi_hits[0]['kind']}")

    store.log_audit(
        user.user_id,
        "market_export",
        "market_dataset",
        dataset_id,
        f"allow:export_{ext}",
        {"format": ext, "bytes": len(raw_out)},
    )
    return (ctype, f"{dataset_id}_{date_tag}.{ext}", raw_out)


def grant_dataset_access(
    store: DatabaseStore,
    actor: UserPrincipal,
    *,
    dataset_id: str,
    target_user_id: str,
    days: int = 7,
    note: str = "",
) -> dict[str, Any]:
    """Create or extend a time-bounded dataset read grant (1..90 days) for cross-dept or partner users."""
    if actor.role not in _GRANT_ADMIN_ROLES:
        store.log_audit(actor.user_id, "market_grant", "market_dataset", dataset_id, "deny:role_not_permitted", {})
        raise PermissionError("deny:role_not_permitted")

    ds = get_market_dataset(store, dataset_id)
    if ds is None:
        raise KeyError(f"dataset_not_found:{dataset_id}")

    sens = Sensitivity(str(ds["sensitivity"]))
    if sens in (Sensitivity.L0_BRONZE_PHI, Sensitivity.L1_CONFIDENTIAL):
        raise PermissionError("deny:grant_sensitivity_forbidden")

    clean_target = target_user_id.strip()
    target_principal = store.get_user_principal(clean_target)
    if target_principal is None:
        raise KeyError(f"target_user_not_found:{clean_target}")
    if target_principal.role == Role.INVESTOR and sens != Sensitivity.L4_IR_PUBLISHED:
        raise PermissionError("deny:investor_ir_only")

    clamped_days = max(1, min(int(days), 90))
    now = utc_now()
    expires_at = utc_iso(now + timedelta(days=clamped_days))
    created_at = utc_iso(now)
    clean_note = note.strip()[:200]

    with store.write_connection() as conn:
        conn.execute(
            "INSERT INTO market_dataset_grants (dataset_id, user_id, granted_by, expires_at, note, created_at) "
            "VALUES (:ds_id, :uid, :by, :exp, :note, :ts) "
            "ON CONFLICT(dataset_id, user_id) DO UPDATE SET "
            "granted_by = excluded.granted_by, expires_at = excluded.expires_at, "
            "note = excluded.note, created_at = excluded.created_at",
            {
                "ds_id": dataset_id,
                "uid": clean_target,
                "by": actor.user_id,
                "exp": expires_at,
                "note": clean_note,
                "ts": created_at,
            },
        )

    store.log_audit(
        actor.user_id,
        "market_grant",
        "market_dataset",
        dataset_id,
        "allow:dataset_grant_issued",
        {"target_user_id": clean_target, "days": clamped_days, "expires_at": expires_at},
    )
    return {
        "dataset_id": dataset_id,
        "user_id": clean_target,
        "days": clamped_days,
        "expires_at": expires_at,
    }


def fetch_custom_dataset_sheet_payload(store: DatabaseStore, user: UserPrincipal, dataset_id: str) -> dict[str, Any]:
    """Return full 2D sheet matrix for a custom_table dataset so it can be edited in the Excel grid editor."""
    ds = get_market_dataset(store, dataset_id)
    if ds is None or str(ds.get("contract_id")) != "custom_table":
        raise KeyError("custom_dataset_not_found")
    allowed, code, scoped_entities = check_dataset_access(store, user, ds)
    if not allowed or scoped_entities is not None:
        raise PermissionError(code or "deny:full_scope_required_for_edit")

    cfg = ds.get("source_config") if isinstance(ds.get("source_config"), dict) else {}
    cols = [str(c) for c in cfg.get("columns", []) if c and str(c) != "_lineage_sha256"]
    with store.connection() as conn:
        raw_rows = conn.execute(
            "SELECT row_json FROM market_custom_rows WHERE dataset_id = :d ORDER BY row_index ASC LIMIT 600",
            {"d": dataset_id},
        ).fetchall()
    parsed_dicts: list[dict[str, Any]] = []
    for r in raw_rows:
        try:
            obj = json.loads(str(r["row_json"]))
            if isinstance(obj, dict):
                parsed_dicts.append(obj)
        except Exception:
            pass
    if not cols and parsed_dicts:
        cols = [str(k) for k in parsed_dicts[0].keys() if str(k) != "_lineage_sha256"]
    if not cols:
        cols = ["항목", "상태", "일자", "비고"]
    matrix: list[list[str]] = [cols]
    for d in parsed_dicts:
        matrix.append([str(d.get(c, "") if d.get(c) is not None else "") for c in cols])
    return {"sheets": [{"name": str(ds["title"])[:31] or "Sheet1", "rows": matrix}]}


def save_custom_dataset_rows(
    store: DatabaseStore,
    actor: UserPrincipal,
    *,
    dataset_id: str,
    workbook_payload: dict[str, Any],
    phi_salt: bytes,
) -> dict[str, Any]:
    """Save edited 2D grid rows back into a custom_table dataset with full PHI sanitization."""
    if actor.role not in _TAXONOMY_MANAGE_ROLES:
        raise PermissionError("deny:editor_role_required")
    ds = get_market_dataset(store, dataset_id)
    if ds is None or str(ds.get("contract_id")) != "custom_table":
        raise KeyError("custom_dataset_not_found")
    allowed, code, scoped_entities = check_dataset_access(store, actor, ds)
    if not allowed or scoped_entities is not None:
        raise PermissionError(code or "deny:full_scope_required_for_edit")

    sheets = workbook_payload.get("sheets") if isinstance(workbook_payload.get("sheets"), list) else []
    if not sheets or not isinstance(sheets[0], dict):
        raise ValueError("missing_sheet_data")
    matrix = sheets[0].get("rows") if isinstance(sheets[0].get("rows"), list) else []
    if not matrix or not isinstance(matrix[0], list):
        raise ValueError("missing_header_row")

    headers: list[str] = []
    for idx, h in enumerate(matrix[0][:40]):
        clean_h = nfc_name(str(h or "").strip()) or f"컬럼_{idx + 1}"
        while clean_h in headers:
            clean_h = f"{clean_h}_2"
        headers.append(clean_h)

    clean_rows: list[dict[str, Any]] = []
    redaction_events: list[str] = []
    for raw_r in matrix[1:601]:
        if not isinstance(raw_r, list) or not any(str(c or "").strip() for c in raw_r):
            continue
        row_dict = {
            headers[c_i]: str(raw_r[c_i] if c_i < len(raw_r) and raw_r[c_i] is not None else "").strip()
            for c_i in range(len(headers))
        }
        sanitized, events = sanitize_record_for_silver(row_dict, phi_salt)
        redaction_events.extend(events)
        clean_rows.append({str(k): v for k, v in sanitized.items()})

    serialized = json.dumps(clean_rows, ensure_ascii=False, default=str)
    phi_hits = scan_text_for_phi(serialized)
    if phi_hits:
        raise ValueError(f"phi_leak_blocked:{phi_hits[0]['kind']}")

    col_order: list[str] = []
    for r in clean_rows:
        for k in r.keys():
            if k not in col_order:
                col_order.append(k)
    if not col_order:
        col_order = headers

    inferred_ingest = _infer_custom_table_schema(col_order, clean_rows)
    inferred_metrics = inferred_ingest["metric_columns"]
    primary_metric_col = str(inferred_metrics[0]["name"]) if inferred_metrics else ""
    inferred_period_col = str(inferred_ingest["period_col"] or "")

    sha = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    now_str = utc_iso()
    with store.write_connection() as conn:
        conn.execute(
            "UPDATE market_datasets SET source_config_json = :cfg, row_or_doc_count = :cnt, "
            "lineage_sha256 = :sha, updated_at = :ts WHERE id = :id",
            {
                "cfg": json.dumps({"columns": col_order, "primary_metric_col": primary_metric_col}, ensure_ascii=False),
                "cnt": len(clean_rows),
                "sha": sha,
                "ts": now_str,
                "id": dataset_id,
            },
        )
        conn.execute("DELETE FROM market_custom_rows WHERE dataset_id = :id", {"id": dataset_id})
        ins_sql = (
            "INSERT INTO market_custom_rows ("
            "dataset_id, row_index, entity_id, period_key, primary_amount, row_json, _lineage_sha256, created_at"
            ") VALUES (:ds_id, :ridx, :ent, :per, :amt, :rjson, :sha, :ts)"
        )
        for ridx, r in enumerate(clean_rows):
            row_ent = str(r.get("entity_id") or r.get("거점") or "GLOBAL").strip() or "GLOBAL"
            row_per = str(
                (r.get(inferred_period_col) if inferred_period_col else "")
                or r.get("회의_날짜")
                or r.get("업무_마감일")
                or r.get("시작일")
                or r.get("최종_편집일")
                or r.get("일자")
                or ""
            ).strip()[:10]
            row_amt = (_try_float(r.get(primary_metric_col)) or 0.0) if primary_metric_col else 0.0
            conn.execute(
                ins_sql,
                {
                    "ds_id": dataset_id,
                    "ridx": ridx,
                    "ent": row_ent,
                    "per": row_per,
                    "amt": row_amt,
                    "rjson": json.dumps(r, ensure_ascii=False, default=str),
                    "sha": sha,
                    "ts": now_str,
                },
            )

    store.log_audit(
        actor.user_id,
        "market_grid_edit",
        "market_dataset",
        dataset_id,
        "allow:rows_saved",
        {"rows": len(clean_rows), "phi_redactions": len(redaction_events)},
    )
    return {"rows_saved": len(clean_rows), "phi_redactions": len(redaction_events)}
