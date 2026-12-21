"""Strict-CSP Pure-SVG Executive Charts (Zero inline style='', CSS class & geometry only)."""

from __future__ import annotations

import html
import math
from typing import Any


def _esc(val: Any) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def _safe_num(val: Any) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return 0.0
    return num if math.isfinite(num) else 0.0


def _fmt_krw_short(val: float) -> str:
    safe = _safe_num(val)
    abs_v = abs(safe)
    if abs_v >= 100_000_000:
        return f"₩{safe / 100_000_000:.2f}억"
    if abs_v >= 10_000:
        return f"₩{safe / 10_000:,.0f}만"
    return f"₩{safe:,.0f}"


def render_provider_bar_svg(provider_breakdown: list[dict[str, Any]]) -> str:
    """Render horizontal bar chart of net revenue per provider (Strict-CSP SVG)."""
    rows = provider_breakdown[:5]
    if not rows:
        return '<div class="notice-banner"><div>표시할 의료진별 수납 데이터가 없습니다.</div></div>'

    max_val = max(max(_safe_num(r.get("net_local")), 1.0) for r in rows)
    row_h = 34
    top_pad = 16
    height = top_pad + len(rows) * row_h + 14
    bar_x = 110
    bar_max_w = 240

    svg_parts = [
        f'<svg viewBox="0 0 470 {height}" role="img" aria-label="의료진별 순매출 막대 차트">',
    ]
    for idx, item in enumerate(rows):
        y = top_pad + idx * row_h
        val = max(0.0, _safe_num(item.get("net_local")))
        w = max(8.0, (val / max_val) * bar_max_w)
        cls = "svg-bar-gold" if idx == 0 else "svg-bar-primary"
        label = f"{item['provider_code']} ({int(item['receipts'])}건)"
        val_txt = _fmt_krw_short(val)
        svg_parts.append(
            f'<text class="svg-label" x="4" y="{y + 16}">{_esc(label)}</text>'
            f'<rect class="svg-bar-track" x="{bar_x}" y="{y + 4}" width="{bar_max_w}" height="18" rx="6" />'
            f'<rect class="{cls}" x="{bar_x}" y="{y + 4}" width="{w:.1f}" height="18" rx="6" />'
            f'<text class="svg-value" x="{bar_x + bar_max_w + 10}" y="{y + 17}">{_esc(val_txt)}</text>'
        )
    svg_parts.append("</svg>")
    return '<div class="svg-chart-wrap">' + "".join(svg_parts) + "</div>"


def render_mix_donut_svg(covered_amount: float, non_covered_amount: float) -> str:
    """Render circular donut chart showing Non-Covered vs Covered ratio (Strict-CSP SVG)."""
    cov = max(0.0, _safe_num(covered_amount))
    non_cov = max(0.0, _safe_num(non_covered_amount))
    total = cov + non_cov
    non_cov_pct = (non_cov * 100.0 / total) if total > 0 else 0.0
    cov_pct = 100.0 - non_cov_pct if total > 0 else 0.0

    radius = 48.0
    circumference = 2.0 * math.pi * radius
    non_cov_len = circumference * (non_cov_pct / 100.0)
    rest_len = max(0.0, circumference - non_cov_len)

    svg = (
        '<svg viewBox="0 0 360 150" role="img" aria-label="비급여 대 급여 매출 비중 도넛 차트">'
        '<circle class="svg-donut-ring" cx="85" cy="75" r="48" />'
        f'<circle class="svg-donut-arc" cx="85" cy="75" r="48" '
        f'stroke-dasharray="{non_cov_len:.1f} {rest_len:.1f}" '
        'transform="rotate(-90 85 75)" />'
        f'<text class="svg-value" x="85" y="72" text-anchor="middle">{non_cov_pct:.1f}%</text>'
        '<text class="svg-label" x="85" y="88" text-anchor="middle">비급여 비중</text>'
        '<rect class="svg-bar-gold" x="172" y="42" width="14" height="14" rx="4" />'
        f'<text class="svg-label" x="194" y="53">비급여 ({non_cov_pct:.1f}% · {_esc(_fmt_krw_short(non_cov))})</text>'
        '<rect class="svg-bar-muted" x="172" y="74" width="14" height="14" rx="4" />'
        f'<text class="svg-label" x="194" y="85">급여 ({cov_pct:.1f}% · {_esc(_fmt_krw_short(cov))})</text>'
        f'<text class="svg-value" x="172" y="118">합계 {_esc(_fmt_krw_short(total))}</text>'
        "</svg>"
    )
    return '<div class="svg-chart-wrap">' + svg + "</div>"


def render_mso_pl_svg(
    mso: dict[str, Any],
    *,
    lang: str = "ko",
    currency: str = "KRW",
    fx_rate: float = 1380.0,
) -> str:
    """Render MSO Monthly P&L and Cash waterfall/comparison bars (Strict-CSP SVG)."""
    labels_by_lang = {
        "ko": ("매출 (Revenue)", "직접원가", "판관비 (OPEX)", "EBITDA", "보유 현금", "MSO 월간 손익 및 현금 현황 차트"),
        "en": ("Revenue", "Direct Cost", "OPEX", "EBITDA", "Cash Balance", "MSO Monthly P&L and Cash Structure"),
        "ja": ("売上高 (Revenue)", "直接原価", "販管費 (OPEX)", "EBITDA", "現金残高", "MSO 月次損益・現金構造"),
    }
    lbls = labels_by_lang.get(lang, labels_by_lang["ko"])
    rate = fx_rate if math.isfinite(fx_rate) and fx_rate > 0 else 1380.0
    use_usd = currency.upper() == "USD"
    items = [
        (lbls[0], _safe_num(mso.get("revenue_krw", 0.0)), "svg-bar-primary"),
        (lbls[1], _safe_num(mso.get("direct_cost_krw", 0.0)), "svg-bar-muted"),
        (lbls[2], _safe_num(mso.get("opex_krw", 0.0)), "svg-bar-muted"),
        (lbls[3], _safe_num(mso.get("ebitda_krw", 0.0)), "svg-bar-gold"),
        (lbls[4], _safe_num(mso.get("cash_balance_krw", 0.0)), "svg-bar-primary"),
    ]
    max_val = max(max(v for _, v, _ in items), 1.0)
    bar_x = 122
    bar_max_w = 240

    parts = [f'<svg viewBox="0 0 470 192" role="img" aria-label="{_esc(lbls[5])}">']
    for idx, (label, val, cls) in enumerate(items):
        y = 14 + idx * 34
        w = max(8.0, (max(0.0, val) / max_val) * bar_max_w)
        val_txt = f"${val / rate:,.0f}" if use_usd else _fmt_krw_short(val)
        parts.append(
            f'<text class="svg-label" x="4" y="{y + 15}">{_esc(label)}</text>'
            f'<rect class="svg-bar-track" x="{bar_x}" y="{y + 3}" width="{bar_max_w}" height="18" rx="6" />'
            f'<rect class="{cls}" x="{bar_x}" y="{y + 3}" width="{w:.1f}" height="18" rx="6" />'
            f'<text class="svg-value" x="{bar_x + bar_max_w + 10}" y="{y + 16}">{_esc(val_txt)}</text>'
        )
    parts.append("</svg>")
    return '<div class="svg-chart-wrap">' + "".join(parts) + "</div>"


def render_growth_trajectory_svg(
    revenue_krw: float,
    ebitda_krw: float,
    *,
    currency: str = "KRW",
    fx_rate: float = 1380.0,
    lang: str = "ko",
) -> str:
    """Render deterministic single-period Actual Revenue vs EBITDA chart (no synthetic series, R3)."""
    base_rev = max(0.0, _safe_num(revenue_krw))
    base_eb = max(0.0, _safe_num(ebitda_krw))
    t_map = {
        "ko": ("표시할 실제 기간 매출·EBITDA 원장 데이터가 없습니다.", "단일 기간 실제 매출 및 EBITDA 비교 차트", "실제 매출 (AC)", "실제 EBITDA (AC)", "실제 EBITDA 마진: {m:.1f}% · 다기간 추이는 월 원장 누적 후 표시"),
        "en": ("No actual Revenue/EBITDA ledger data available yet.", "Single-period Actual Revenue vs EBITDA comparison", "Actual Revenue (AC)", "Actual EBITDA (AC)", "Actual EBITDA Margin: {m:.1f}% · Multi-period trend unlocks as ledgers accumulate"),
        "ja": ("表示可能な実績売上・EBITDA台帳データがありません。", "単一期間 実績売上高・EBITDA 比較チャート", "実績売上高 (AC)", "実績EBITDA (AC)", "実績EBITDAマージン: {m:.1f}% · 複数期間推移は月次蓄積後に表示"),
    }
    tx = t_map.get(lang, t_map["ko"])
    if base_rev <= 0.0 and base_eb <= 0.0:
        return f'<div class="notice-banner"><div>{_esc(tx[0])}</div></div>'

    max_val = max(base_rev, base_eb, 1.0)
    margin_pct = (base_eb * 100.0 / base_rev) if base_rev > 0 else 0.0
    rate = fx_rate if math.isfinite(fx_rate) and fx_rate > 0 else 1380.0
    rev_lbl = f"${base_rev / rate:,.0f}" if currency.upper() == "USD" else _fmt_krw_short(base_rev)
    eb_lbl = f"${base_eb / rate:,.0f}" if currency.upper() == "USD" else _fmt_krw_short(base_eb)

    rev_w = max(8.0, (base_rev / max_val) * 240.0)
    eb_w = max(8.0, (base_eb / max_val) * 240.0)

    parts = [
        f'<svg viewBox="0 0 470 132" role="img" aria-label="{_esc(tx[1])}">',
        f'<text class="svg-label" x="4" y="42">{_esc(tx[2])}</text>',
        '<rect class="svg-bar-track" x="122" y="28" width="240" height="20" rx="6" />',
        f'<rect class="svg-bar-primary" x="122" y="28" width="{rev_w:.1f}" height="20" rx="6" />',
        f'<text class="svg-value" x="372" y="43">{_esc(rev_lbl)}</text>',
        f'<text class="svg-label" x="4" y="78">{_esc(tx[3])}</text>',
        '<rect class="svg-bar-track" x="122" y="64" width="240" height="20" rx="6" />',
        f'<rect class="svg-bar-gold" x="122" y="64" width="{eb_w:.1f}" height="20" rx="6" />',
        f'<text class="svg-value" x="372" y="79">{_esc(eb_lbl)}</text>',
        f'<text class="svg-label" x="4" y="114">{_esc(tx[4].format(m=margin_pct))}</text>',
        "</svg>",
    ]
    return '<div class="svg-chart-wrap">' + "".join(parts) + "</div>"
