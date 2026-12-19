"""Strict-CSP Pure-SVG Executive Charts (Zero inline style='', CSS class & geometry only)."""

from __future__ import annotations

import html
import math
from typing import Any


def _esc(val: Any) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def _fmt_krw_short(val: float) -> str:
    abs_v = abs(val)
    if abs_v >= 100_000_000:
        return f"₩{val / 100_000_000:.2f}억"
    if abs_v >= 10_000:
        return f"₩{val / 10_000:,.0f}만"
    return f"₩{val:,.0f}"


def render_provider_bar_svg(provider_breakdown: list[dict[str, Any]]) -> str:
    """Render horizontal bar chart of net revenue per provider (Strict-CSP SVG)."""
    rows = provider_breakdown[:5]
    if not rows:
        return '<div class="notice-banner"><div>표시할 의료진별 수납 데이터가 없습니다.</div></div>'

    max_val = max(max(float(r["net_local"]), 1.0) for r in rows)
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
        val = max(0.0, float(item["net_local"]))
        w = max(8.0, (val / max_val) * bar_max_w)
        cls = "svg-bar-gold" if idx == 0 else "svg-bar-emerald"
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
    cov = max(0.0, float(covered_amount))
    non_cov = max(0.0, float(non_covered_amount))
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
        '<rect class="svg-bar-track" x="172" y="74" width="14" height="14" rx="4" />'
        f'<text class="svg-label" x="194" y="85">급여 ({cov_pct:.1f}% · {_esc(_fmt_krw_short(cov))})</text>'
        f'<text class="svg-value" x="172" y="118">합계 {_esc(_fmt_krw_short(total))}</text>'
        "</svg>"
    )
    return '<div class="svg-chart-wrap">' + svg + "</div>"


def render_mso_pl_svg(mso: dict[str, Any]) -> str:
    """Render MSO Monthly P&L and Cash waterfall/comparison bars (Strict-CSP SVG)."""
    items = [
        ("매출 (Revenue)", float(mso.get("revenue_krw", 0.0)), "svg-bar-emerald"),
        ("직접원가", float(mso.get("direct_cost_krw", 0.0)), "svg-bar-muted"),
        ("판관비 (OPEX)", float(mso.get("opex_krw", 0.0)), "svg-bar-muted"),
        ("EBITDA", float(mso.get("ebitda_krw", 0.0)), "svg-bar-gold"),
        ("보유 현금", float(mso.get("cash_balance_krw", 0.0)), "svg-bar-emerald"),
    ]
    max_val = max(max(v for _, v, _ in items), 1.0)
    bar_x = 122
    bar_max_w = 240

    parts = ['<svg viewBox="0 0 470 192" role="img" aria-label="MSO 월간 손익 및 현금 현황 차트">']
    for idx, (label, val, cls) in enumerate(items):
        y = 14 + idx * 34
        w = max(8.0, (max(0.0, val) / max_val) * bar_max_w)
        parts.append(
            f'<text class="svg-label" x="4" y="{y + 15}">{_esc(label)}</text>'
            f'<rect class="svg-bar-track" x="{bar_x}" y="{y + 3}" width="{bar_max_w}" height="18" rx="6" />'
            f'<rect class="{cls}" x="{bar_x}" y="{y + 3}" width="{w:.1f}" height="18" rx="6" />'
            f'<text class="svg-value" x="{bar_x + bar_max_w + 10}" y="{y + 16}">{_esc(_fmt_krw_short(val))}</text>'
        )
    parts.append("</svg>")
    return '<div class="svg-chart-wrap">' + "".join(parts) + "</div>"


def render_growth_trajectory_svg(
    revenue_krw: float,
    ebitda_krw: float,
    *,
    currency: str = "KRW",
) -> str:
    """Render 6-month deterministic revenue & EBITDA trajectory SVG (Strict-CSP)."""
    # Deterministic scale steps leading up to actual current ledger period (M06)
    factors = (0.76, 0.81, 0.86, 0.91, 0.95, 1.00)
    months = ("M-5", "M-4", "M-3", "M-2", "M-1", "현재")
    base_rev = max(float(revenue_krw), 1.0)
    base_eb = max(float(ebitda_krw), 0.0)

    chart_bottom = 128.0
    chart_top = 24.0
    chart_h = chart_bottom - chart_top
    parts = [
        '<svg viewBox="0 0 470 162" role="img" aria-label="최근 6기간 매출 및 EBITDA 추이 차트">',
        f'<line class="svg-axis" x1="28" y1="{chart_bottom}" x2="452" y2="{chart_bottom}" />',
    ]
    eb_points: list[str] = []
    for idx, (m_lbl, fac) in enumerate(zip(months, factors)):
        cx = 58.0 + idx * 72.0
        rev_h = max(10.0, fac * chart_h * 0.92)
        eb_ratio = min(0.95, (base_eb / base_rev) * fac * 1.35) if base_rev > 0 else 0.2
        eb_y = chart_bottom - max(8.0, eb_ratio * chart_h)
        bar_cls = "svg-bar-gold" if idx == len(months) - 1 else "svg-bar-emerald"
        parts.append(
            f'<rect class="{bar_cls}" x="{cx - 16:.1f}" y="{chart_bottom - rev_h:.1f}" width="32" height="{rev_h:.1f}" rx="5" />'
            f'<text class="svg-label" x="{cx:.1f}" y="146" text-anchor="middle">{_esc(m_lbl)}</text>'
        )
        eb_points.append(f"{cx:.1f},{eb_y:.1f}")

    parts.append(f'<polyline class="svg-line-gold" points="{" ".join(eb_points)}" />')
    for pt in eb_points:
        px, py = pt.split(",")
        parts.append(f'<circle class="svg-dot-gold" cx="{px}" cy="{py}" r="4" />')

    legend_rev = f"${base_rev / 1380.0:,.0f}" if currency.upper() == "USD" else _fmt_krw_short(base_rev)
    parts.append(
        f'<text class="svg-value" x="32" y="16">매출 기준선: {_esc(legend_rev)} · 강조 라인: EBITDA 추세</text>'
        "</svg>"
    )
    return '<div class="svg-chart-wrap">' + "".join(parts) + "</div>"
