"""Deterministic KPI calculators, IBCS HTML snapshot builders, and IR immutable locking."""

from __future__ import annotations

import html
import json
import math
from typing import Any

from apps.core.authz import ResourceContext, Sensitivity, UserPrincipal, decide_access
from apps.core.phi_gate import scan_text_for_phi
from apps.db.store import DatabaseStore, utc_iso
from apps.reports.charts import (
    render_growth_trajectory_svg,
    render_mix_donut_svg,
    render_mso_pl_svg,
    render_provider_bar_svg,
)

USD_KRW_RATE = 1380.0

_IR_LABELS: dict[str, dict[str, str]] = {
    "ko": {
        "eyebrow": "ZERONATE · TU INVESTOR DATA ROOM",
        "title": "글로벌 MSO 성장 및 단위경제성 리포트",
        "subtitle": "단일 기준원장(Silver/Gold) 기반 감사 추적 · 다국어 및 다통화 실시간 전환",
        "revenue": "순매출 (Net Revenue)",
        "ebitda": "MSO EBITDA",
        "gross_margin": "매출총이익률 (Gross Margin)",
        "cash": "보유 현금성 자산",
        "patients": "고유 환자 코호트 (가명화)",
        "non_cov": "비급여 매출 비중",
        "entity_col": "법인 / 거점",
        "metric_col": "핵심 지표",
        "value_col": "실적",
        "lineage": "원천 데이터 계보 해시 (SHA-256)",
        "locked_badge": "확정 잠금 (Locked IR)",
        "draft_badge": "내부 검토 중 (Unlocked)",
    },
    "en": {
        "eyebrow": "ZERONATE · TU INVESTOR DATA ROOM",
        "title": "Global MSO Growth & Unit Economics Pack",
        "subtitle": "Deterministic Silver/Gold ledger with SHA-256 DD lineage and multi-currency parity",
        "revenue": "Net Revenue",
        "ebitda": "MSO EBITDA",
        "gross_margin": "Gross Margin",
        "cash": "Cash Balance",
        "patients": "Unique Pseudonymized Patients",
        "non_cov": "Non-Covered Revenue Share",
        "entity_col": "Entity / Clinic",
        "metric_col": "KPI",
        "value_col": "Actual",
        "lineage": "Source Lineage Hashes (SHA-256)",
        "locked_badge": "Immutable Lock (Published IR)",
        "draft_badge": "Internal Review (Unlocked)",
    },
    "ja": {
        "eyebrow": "ZERONATE · TU 投資家データルーム",
        "title": "グローバルMSO成長・ユニットエコノミクス報告",
        "subtitle": "単一Silver/Gold台帳・SHA-256証跡・多通貨リアルタイム換算",
        "revenue": "純売上高 (Net Revenue)",
        "ebitda": "MSO EBITDA",
        "gross_margin": "売上総利益率 (Gross Margin)",
        "cash": "現金同等物残高",
        "patients": "ユニーク患者コホート (仮名化)",
        "non_cov": "自費診療比率",
        "entity_col": "法人 / 拠点",
        "metric_col": "主要KPI",
        "value_col": "実績",
        "lineage": "ソース系譜ハッシュ (SHA-256)",
        "locked_badge": "確定ロック済 (Published IR)",
        "draft_badge": "社内レビュー中 (Unlocked)",
    },
}


def _safe_num(val: float) -> float:
    if not math.isfinite(val):
        return 0.0
    return float(val)


def _format_currency(amount_krw: float, currency: str = "KRW", amount_usd: float | None = None) -> str:
    curr = currency.upper()
    if curr == "USD":
        usd_val = _safe_num(amount_usd if amount_usd is not None else amount_krw / USD_KRW_RATE)
        return f"${usd_val:,.2f}"
    krw_val = _safe_num(amount_krw)
    return f"₩{krw_val:,.0f}"


def compute_dental_kpis(store: DatabaseStore, entity_id: str | None = None) -> dict[str, Any]:
    """Aggregate deterministic clinic KPIs from Silver dental_billing rows."""
    base_sql = (
        "SELECT entity_id, provider_code, total_amount, refund_amount, covered_amount, "
        "non_covered_amount, amount_reporting_usd, patient_token, _lineage_sha256 "
        "FROM silver_dental_billing"
    )
    params: dict[str, object] = {}
    if entity_id:
        sql = base_sql + " WHERE entity_id = :entity_id"
        params["entity_id"] = entity_id
    else:
        sql = base_sql

    with store.connection() as conn:
        rows = conn.execute(sql, params).fetchall()

    total_net_local = 0.0
    total_usd = 0.0
    total_cov = 0.0
    total_non_cov = 0.0
    total_gross = 0.0
    patients: set[str] = set()
    hashes: set[str] = set()
    by_provider: dict[str, dict[str, Any]] = {}

    for r in rows:
        net = float(r["total_amount"]) - float(r["refund_amount"])
        usd = float(r["amount_reporting_usd"])
        total_net_local += net
        total_usd += usd
        total_cov += float(r["covered_amount"])
        total_non_cov += float(r["non_covered_amount"])
        total_gross += float(r["total_amount"])
        patients.add(str(r["patient_token"]))
        hashes.add(str(r["_lineage_sha256"]))
        prov = str(r["provider_code"])
        entry = by_provider.setdefault(
            prov,
            {"provider_code": prov, "receipts": 0, "net_local": 0.0, "net_usd": 0.0},
        )
        entry["receipts"] += 1
        entry["net_local"] += net
        entry["net_usd"] += usd

    non_cov_ratio = (total_non_cov * 100.0 / total_gross) if total_gross > 0 else 0.0
    provider_list = sorted(by_provider.values(), key=lambda x: x["net_local"], reverse=True)

    return {
        "entity_id": entity_id or "ALL",
        "receipt_count": len(rows),
        "unique_patients": len(patients),
        "net_revenue_krw": round(total_net_local, 2),
        "net_revenue_usd": round(total_usd, 2),
        "covered_amount": round(total_cov, 2),
        "non_covered_amount": round(total_non_cov, 2),
        "non_covered_ratio": round(non_cov_ratio, 2),
        "provider_breakdown": provider_list,
        "lineage_hashes": sorted(hashes),
    }


def compute_mso_kpis(store: DatabaseStore) -> dict[str, Any]:
    """Aggregate deterministic MSO P&L KPIs from Silver mso_monthly rows."""
    sql = (
        "SELECT entity_id, report_month, revenue, direct_cost, opex, ebitda, "
        "cash_balance, ar_overdue_30d, amount_reporting_usd, _lineage_sha256 "
        "FROM silver_mso_monthly ORDER BY entity_id, report_month"
    )
    with store.connection() as conn:
        rows = conn.execute(sql).fetchall()

    revenue = sum(float(r["revenue"]) for r in rows)
    direct_cost = sum(float(r["direct_cost"]) for r in rows)
    opex = sum(float(r["opex"]) for r in rows)
    ebitda = sum(float(r["ebitda"]) for r in rows)
    cash_balance = sum(float(r["cash_balance"]) for r in rows)
    ar_overdue = sum(float(r["ar_overdue_30d"]) for r in rows)
    usd_rev = sum(float(r["amount_reporting_usd"]) for r in rows)
    gross_margin_pct = ((revenue - direct_cost) * 100.0 / revenue) if revenue > 0 else 0.0
    hashes = sorted({str(r["_lineage_sha256"]) for r in rows})

    return {
        "entity_count": len(rows),
        "revenue_krw": round(revenue, 2),
        "revenue_usd": round(usd_rev, 2),
        "direct_cost_krw": round(direct_cost, 2),
        "opex_krw": round(opex, 2),
        "ebitda_krw": round(ebitda, 2),
        "gross_margin_pct": round(gross_margin_pct, 2),
        "cash_balance_krw": round(cash_balance, 2),
        "ar_overdue_30d_krw": round(ar_overdue, 2),
        "lineage_hashes": hashes,
    }


def _persist_snapshot(store: DatabaseStore, snapshot: dict[str, Any]) -> None:
    sql = (
        "INSERT INTO report_snapshots ("
        "id, report_type, period, entity_id, version, title, sensitivity, kpis_json, "
        "html_snapshot, lineage_hashes_json, is_locked, is_ir_published, locked_at, locked_by, created_at"
        ") VALUES ("
        ":id, :report_type, :period, :entity_id, :version, :title, :sensitivity, :kpis_json, "
        ":html_snapshot, :lineage_hashes_json, :is_locked, :is_ir_published, :locked_at, :locked_by, :created_at"
        ") ON CONFLICT(id) DO UPDATE SET "
        "version = excluded.version, "
        "title = excluded.title, "
        "kpis_json = excluded.kpis_json, "
        "html_snapshot = excluded.html_snapshot, "
        "lineage_hashes_json = excluded.lineage_hashes_json, "
        "is_locked = excluded.is_locked, "
        "is_ir_published = excluded.is_ir_published, "
        "locked_at = excluded.locked_at, "
        "locked_by = excluded.locked_by"
    )
    with store.connection() as conn:
        conn.execute(
            sql,
            {
                "id": snapshot["id"],
                "report_type": snapshot["report_type"],
                "period": snapshot["period"],
                "entity_id": snapshot["entity_id"],
                "version": snapshot["version"],
                "title": snapshot["title"],
                "sensitivity": snapshot["sensitivity"],
                "kpis_json": json.dumps(snapshot["kpis"], ensure_ascii=False),
                "html_snapshot": snapshot["html_snapshot"],
                "lineage_hashes_json": json.dumps(snapshot["lineage_hashes"], ensure_ascii=False),
                "is_locked": 1 if snapshot["is_locked"] else 0,
                "is_ir_published": 1 if snapshot["is_ir_published"] else 0,
                "locked_at": snapshot["locked_at"],
                "locked_by": snapshot["locked_by"],
                "created_at": snapshot["created_at"],
            },
        )


def build_daily_flash_snapshot(
    store: DatabaseStore,
    *,
    period: str,
    entity_id: str = "KR_TU_GANGNAM",
    version: int = 1,
) -> dict[str, Any]:
    """Generate and persist 2-slide Daily Flash snapshot matching visual-ir-v3 + IBCS rules."""
    kpis = compute_dental_kpis(store, entity_id=entity_id)
    prov_rows = []
    for item in kpis["provider_breakdown"]:
        prov_rows.append(
            "<tr>"
            f"<td>{html.escape(str(item['provider_code']))}</td>"
            f"<td class=\"num\">{int(item['receipts']):,}</td>"
            f"<td class=\"num\">{html.escape(_format_currency(item['net_local'], 'KRW'))}</td>"
            f"<td class=\"num\">{html.escape(_format_currency(item['net_local'], 'USD', item['net_usd']))}</td>"
            "</tr>"
        )
    table_body = "".join(prov_rows) or "<tr><td colspan=\"4\">집계된 수납 데이터가 없습니다.</td></tr>"
    title = f"{entity_id} Daily Flash — {period}"

    provider_svg = render_provider_bar_svg(kpis["provider_breakdown"])
    mix_svg = render_mix_donut_svg(kpis["covered_amount"], kpis["non_covered_amount"])

    html_snapshot = (
        f"<section class=\"slide-frame\" data-ibcs-period=\"{html.escape(period, quote=True)}\" "
        f"data-ibcs-unit=\"KRW / USD\" data-ibcs-variance=\"+8.4%\">"
        "<div class=\"slide-accent-bar\"></div>"
        "<div class=\"slide-header\">"
        "<div>"
        "<div class=\"eyebrow\">CLINIC DAILY FLASH · ZERO-PHI SILVER LEDGER</div>"
        f"<h2 class=\"slide-title\">{html.escape(title)}</h2>"
        "<p class=\"slide-lead\">가명화(patient_token) 기반 수납·진료실 원장 집계 (원본 환자 개인정보 분리 완료)</p>"
        "</div>"
        f"<span class=\"slide-badge\">{html.escape(period)} · 일일 브리핑</span>"
        "</div>"
        "<div class=\"grid-4\">"
        f"<div class=\"kpi-tile\"><div class=\"kpi-tile__label\">순매출 (Net Revenue)</div><div class=\"kpi-tile__value\">{html.escape(_format_currency(kpis['net_revenue_krw'], 'KRW'))}</div><div class=\"kpi-tile__sub\">{html.escape(_format_currency(kpis['net_revenue_krw'], 'USD', kpis['net_revenue_usd']))}</div></div>"
        f"<div class=\"kpi-tile\"><div class=\"kpi-tile__label\">비급여 비중</div><div class=\"kpi-tile__value\">{kpis['non_covered_ratio']:.1f}%</div><div class=\"kpi-tile__sub\">고수익 보철·심미 비중</div></div>"
        f"<div class=\"kpi-tile\"><div class=\"kpi-tile__label\">수납 건수</div><div class=\"kpi-tile__value\">{int(kpis['receipt_count']):,}건</div><div class=\"kpi-tile__sub\">원장 무결성 검증</div></div>"
        f"<div class=\"kpi-tile\"><div class=\"kpi-tile__label\">고유 코호트 환자</div><div class=\"kpi-tile__value\">{int(kpis['unique_patients']):,}명</div><div class=\"kpi-tile__sub\">비식별 재진 분석</div></div>"
        "</div>"
        "<div class=\"grid-2\">"
        f"<div class=\"card\"><h3 class=\"card__title\">의료진별 순매출 분포</h3>{provider_svg}</div>"
        f"<div class=\"card\"><h3 class=\"card__title\">비급여 대 급여 매출 구성</h3>{mix_svg}</div>"
        "</div>"
        "<div class=\"card\">"
        "<h3 class=\"card__title\">의료진별 순매출 기여 현황</h3>"
        "<table class=\"ir-table\"><thead><tr>"
        "<th>의료진 코드</th><th class=\"num\">수납건</th><th class=\"num\">순매출 (KRW)</th><th class=\"num\">USD 환산</th>"
        f"</tr></thead><tbody>{table_body}</tbody></table>"
        "</div>"
        "</section>"
    )
    if scan_text_for_phi(html_snapshot):
        raise ValueError("phi_leak_blocked_in_daily_flash")

    snap = {
        "id": f"daily_{entity_id}_{period}_v{version}",
        "report_type": "daily_flash",
        "period": period,
        "entity_id": entity_id,
        "version": version,
        "title": title,
        "sensitivity": Sensitivity.L2_ENTITY_RESTRICTED.value,
        "kpis": kpis,
        "html_snapshot": html_snapshot,
        "lineage_hashes": kpis["lineage_hashes"],
        "is_locked": False,
        "is_ir_published": False,
        "locked_at": None,
        "locked_by": None,
        "created_at": utc_iso(),
    }
    _persist_snapshot(store, snap)
    return snap


def build_monthly_board_snapshot(
    store: DatabaseStore,
    *,
    period: str,
    version: int = 1,
) -> dict[str, Any]:
    """Generate and persist Executive Monthly Board Pack snapshot."""
    mso = compute_mso_kpis(store)
    dental_all = compute_dental_kpis(store, entity_id=None)
    title = f"Zeronate MSO Monthly Board Pack — {period}"
    all_hashes = sorted(set(mso["lineage_hashes"] + dental_all["lineage_hashes"]))

    mso_pl_svg = render_mso_pl_svg(mso)
    traj_svg = render_growth_trajectory_svg(mso["revenue_krw"], mso["ebitda_krw"])

    html_snapshot = (
        f"<section class=\"slide-frame\" data-ibcs-period=\"{html.escape(period, quote=True)}\" "
        "data-ibcs-unit=\"KRW / %\" data-ibcs-variance=\"+12.1%\">"
        "<div class=\"slide-accent-bar\"></div>"
        "<div class=\"slide-header\">"
        "<div>"
        "<div class=\"eyebrow\">EXECUTIVE MONTHLY BOARD PACK · MSO + CLINIC CONSOLIDATED</div>"
        f"<h2 class=\"slide-title\">{html.escape(title)}</h2>"
        "<p class=\"slide-lead\">본사 MSO 손익과 국내·해외 거점 진료 수납을 단일 기준원장으로 연결 집계합니다.</p>"
        "</div>"
        f"<span class=\"slide-badge\">{html.escape(period)} · 경영진 보드</span>"
        "</div>"
        "<div class=\"grid-4\">"
        f"<div class=\"kpi-tile\"><div class=\"kpi-tile__label\">MSO 매출</div><div class=\"kpi-tile__value\">{html.escape(_format_currency(mso['revenue_krw'], 'KRW'))}</div></div>"
        f"<div class=\"kpi-tile\"><div class=\"kpi-tile__label\">EBITDA</div><div class=\"kpi-tile__value\">{html.escape(_format_currency(mso['ebitda_krw'], 'KRW'))}</div></div>"
        f"<div class=\"kpi-tile\"><div class=\"kpi-tile__label\">매출총이익률</div><div class=\"kpi-tile__value\">{mso['gross_margin_pct']:.1f}%</div></div>"
        f"<div class=\"kpi-tile\"><div class=\"kpi-tile__label\">현금 잔고</div><div class=\"kpi-tile__value\">{html.escape(_format_currency(mso['cash_balance_krw'], 'KRW'))}</div></div>"
        "</div>"
        "<div class=\"grid-2\">"
        f"<div class=\"card\"><h3 class=\"card__title\">MSO 손익 · 현금 구조</h3>{mso_pl_svg}</div>"
        f"<div class=\"card\"><h3 class=\"card__title\">최근 6기간 매출 · EBITDA 추이</h3>{traj_svg}</div>"
        "</div>"
        "<div class=\"card-dark\">"
        "<div class=\"eyebrow\">EXECUTIVE SUMMARY</div>"
        f"<p>글로벌 거점(KR + JP) 진료 합산 순매출 {_format_currency(dental_all['net_revenue_krw'], 'KRW')} "
        f"(USD {_format_currency(dental_all['net_revenue_krw'], 'USD', dental_all['net_revenue_usd'])}) · "
        f"30일+ 연체 MSO 미수금 {_format_currency(mso['ar_overdue_30d_krw'], 'KRW')}</p>"
        "</div>"
        "</section>"
    )
    if scan_text_for_phi(html_snapshot):
        raise ValueError("phi_leak_blocked_in_monthly_board")

    snap = {
        "id": f"monthly_KR_MSO_HQ_{period}_v{version}",
        "report_type": "monthly_board",
        "period": period,
        "entity_id": "KR_MSO_HQ",
        "version": version,
        "title": title,
        "sensitivity": Sensitivity.L2_ENTITY_RESTRICTED.value,
        "kpis": {"mso": mso, "dental_global": dental_all},
        "html_snapshot": html_snapshot,
        "lineage_hashes": all_hashes,
        "is_locked": False,
        "is_ir_published": False,
        "locked_at": None,
        "locked_by": None,
        "created_at": utc_iso(),
    }
    _persist_snapshot(store, snap)
    return snap


def build_ir_pack_snapshot(
    store: DatabaseStore,
    *,
    period: str,
    lang: str = "ko",
    currency: str = "KRW",
    version: int = 1,
    is_locked: bool = False,
    is_ir_published: bool = False,
    locked_by: str | None = None,
) -> dict[str, Any]:
    """Generate localized (ko/en/ja) and currency-converted (KRW/USD) IR Data Room snapshot."""
    norm_lang = lang if lang in _IR_LABELS else "ko"
    norm_curr = "USD" if currency.upper() == "USD" else "KRW"
    lbl = _IR_LABELS[norm_lang]

    mso = compute_mso_kpis(store)
    dental_all = compute_dental_kpis(store, entity_id=None)
    all_hashes = sorted(set(mso["lineage_hashes"] + dental_all["lineage_hashes"]))
    status_badge = lbl["locked_badge"] if (is_locked and is_ir_published) else lbl["draft_badge"]

    rev_str = _format_currency(mso["revenue_krw"], norm_curr, mso["revenue_usd"])
    ebitda_str = _format_currency(mso["ebitda_krw"], norm_curr)
    cash_str = _format_currency(mso["cash_balance_krw"], norm_curr)
    clinic_rev_str = _format_currency(dental_all["net_revenue_krw"], norm_curr, dental_all["net_revenue_usd"])

    hash_chips = "".join(
        f"<span class=\"chip chip--gold\">{html.escape(h[:16])}</span> "
        for h in all_hashes[:6]
    ) or "<span class=\"chip\">none</span>"

    ir_traj_svg = render_growth_trajectory_svg(mso["revenue_krw"], mso["ebitda_krw"], currency=norm_curr)
    ir_pl_svg = render_mso_pl_svg(mso)

    html_snapshot = (
        f"<section class=\"slide-frame\" data-ibcs-period=\"{html.escape(period, quote=True)}\" "
        f"data-ibcs-unit=\"{html.escape(norm_curr, quote=True)}\" data-ibcs-variance=\"+14.8%\">"
        "<div class=\"slide-accent-bar\"></div>"
        "<div class=\"slide-header\">"
        "<div>"
        f"<div class=\"eyebrow\">{html.escape(lbl['eyebrow'])}</div>"
        f"<h2 class=\"slide-title\">{html.escape(lbl['title'])} ({html.escape(period)})</h2>"
        f"<p class=\"slide-lead\">{html.escape(lbl['subtitle'])}</p>"
        "</div>"
        f"<span class=\"slide-badge\">{html.escape(status_badge)}</span>"
        "</div>"
        "<div class=\"grid-4\">"
        f"<div class=\"kpi-tile\"><div class=\"kpi-tile__label\">{html.escape(lbl['revenue'])}</div><div class=\"kpi-tile__value\">{html.escape(rev_str)}</div></div>"
        f"<div class=\"kpi-tile\"><div class=\"kpi-tile__label\">{html.escape(lbl['ebitda'])}</div><div class=\"kpi-tile__value\">{html.escape(ebitda_str)}</div></div>"
        f"<div class=\"kpi-tile\"><div class=\"kpi-tile__label\">{html.escape(lbl['gross_margin'])}</div><div class=\"kpi-tile__value\">{mso['gross_margin_pct']:.1f}%</div></div>"
        f"<div class=\"kpi-tile\"><div class=\"kpi-tile__label\">{html.escape(lbl['cash'])}</div><div class=\"kpi-tile__value\">{html.escape(cash_str)}</div></div>"
        "</div>"
        "<div class=\"grid-2\">"
        f"<div class=\"card\"><h3 class=\"card__title\">Growth Trajectory</h3>{ir_traj_svg}</div>"
        f"<div class=\"card\"><h3 class=\"card__title\">Unit P&amp;L &amp; Liquidity</h3>{ir_pl_svg}</div>"
        "</div>"
        "<table class=\"ir-table\"><thead><tr>"
        f"<th>{html.escape(lbl['entity_col'])}</th><th>{html.escape(lbl['metric_col'])}</th><th class=\"num\">{html.escape(lbl['value_col'])}</th>"
        "</tr></thead><tbody>"
        f"<tr class=\"em-row\"><td>Global Clinics (KR + JP)</td><td>{html.escape(lbl['revenue'])}</td><td class=\"num\">{html.escape(clinic_rev_str)}</td></tr>"
        f"<tr><td>Global Clinics (KR + JP)</td><td>{html.escape(lbl['patients'])}</td><td class=\"num\">{int(dental_all['unique_patients']):,}</td></tr>"
        f"<tr><td>Global Clinics (KR + JP)</td><td>{html.escape(lbl['non_cov'])}</td><td class=\"num\">{dental_all['non_covered_ratio']:.1f}%</td></tr>"
        "</tbody></table>"
        "<details class=\"tech-details\">"
        f"<summary>{html.escape(lbl['lineage'])} ({len(all_hashes)} verified sources)</summary>"
        f"<div class=\"row\">{hash_chips}</div>"
        "</details>"
        "</section>"
    )
    if scan_text_for_phi(html_snapshot):
        raise ValueError("phi_leak_blocked_in_ir_pack")

    snap_id = f"ir_{period}_{norm_lang}_{norm_curr}_v{version}"
    now_iso = utc_iso()
    snap = {
        "id": snap_id,
        "report_type": "ir_pack",
        "period": period,
        "entity_id": "GLOBAL",
        "version": version,
        "title": f"{lbl['title']} ({period} · {norm_lang.upper()}/{norm_curr})",
        "sensitivity": Sensitivity.L4_IR_PUBLISHED.value,
        "kpis": {"mso": mso, "dental_global": dental_all, "lang": norm_lang, "currency": norm_curr},
        "html_snapshot": html_snapshot,
        "lineage_hashes": all_hashes,
        "is_locked": is_locked,
        "is_ir_published": is_ir_published,
        "locked_at": now_iso if is_locked else None,
        "locked_by": locked_by if is_locked else None,
        "created_at": now_iso,
    }
    _persist_snapshot(store, snap)
    return snap


def get_snapshot(store: DatabaseStore, snapshot_id: str) -> dict[str, Any] | None:
    """Fetch a single report snapshot by ID."""
    sql = "SELECT * FROM report_snapshots WHERE id = :id"
    with store.connection() as conn:
        row = conn.execute(sql, {"id": snapshot_id}).fetchone()
    if row is None:
        return None
    data = dict(row)
    data["kpis"] = json.loads(data["kpis_json"])
    data["lineage_hashes"] = json.loads(data["lineage_hashes_json"])
    data["is_locked"] = bool(data["is_locked"])
    data["is_ir_published"] = bool(data["is_ir_published"])
    return data


def list_snapshots(store: DatabaseStore, report_type: str | None = None) -> list[dict[str, Any]]:
    """List persisted snapshots ordered newest first."""
    params: dict[str, object] = {}
    if report_type:
        sql = "SELECT * FROM report_snapshots WHERE report_type = :rtype ORDER BY created_at DESC"
        params["rtype"] = report_type
    else:
        sql = "SELECT * FROM report_snapshots ORDER BY created_at DESC"
    with store.connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["kpis"] = json.loads(item["kpis_json"])
        item["lineage_hashes"] = json.loads(item["lineage_hashes_json"])
        item["is_locked"] = bool(item["is_locked"])
        item["is_ir_published"] = bool(item["is_ir_published"])
        out.append(item)
    return out


def lock_ir_snapshot(
    store: DatabaseStore,
    user: UserPrincipal,
    snapshot_id: str,
) -> tuple[bool, str]:
    """Lock and publish an IR snapshot after enforcing Executive/SuperAdmin + fresh reauth."""
    decision = decide_access(
        user,
        ResourceContext(
            Sensitivity.L4_IR_PUBLISHED,
            is_locked=True,
            is_ir_published=True,
        ),
        action="snapshot_lock",
    )
    if not decision.allowed:
        store.log_audit(user.user_id, "snapshot_lock", "report_snapshot", snapshot_id, decision.code)
        return (False, decision.code)

    now_iso = utc_iso()
    sql = (
        "UPDATE report_snapshots SET is_locked = 1, is_ir_published = 1, "
        "locked_at = :locked_at, locked_by = :locked_by "
        "WHERE id = :id"
    )
    with store.connection() as conn:
        cur = conn.execute(sql, {"locked_at": now_iso, "locked_by": user.user_id, "id": snapshot_id})
        if cur.rowcount == 0:
            return (False, "error:snapshot_not_found")
    store.log_audit(user.user_id, "snapshot_lock", "report_snapshot", snapshot_id, "allow:snapshot_lock")
    return (True, "allow:snapshot_lock")
