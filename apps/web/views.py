"""Pure escaped HTML5 view templates matching ZERONATE TU & MARTH v1.9 design system."""

from __future__ import annotations

import hashlib
import html
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from apps.core.authz import Role, UserPrincipal
from apps.web.markdown_view import (
    extract_doc_metadata,
    plain_markdown_excerpt,
    render_markdown_to_safe_html,
)

_ASSETS_DIR = Path(__file__).resolve().parents[2] / "web" / "assets"

_SENSITIVITY_LABELS: dict[str, str] = {
    "L0_BRONZE_PHI": "원본 PHI (접근 차단)",
    "L1_CONFIDENTIAL": "대외비 (경영진 재인증)",
    "L2_ENTITY_RESTRICTED": "지점·경영 전용",
    "L3_INTERNAL": "사내 공유",
    "L4_IR_PUBLISHED": "투자자 공개",
}

_EVOLVE_STATUS_LABELS: dict[str, str] = {
    "pending_hitl": "승인 대기",
    "promoted": "운영 반영 완료",
    "rejected": "반려 (주의 패턴 저장)",
    "failed_eval": "검증 미통과",
    "circuit_open": "자동중단 (수동 확인)",
}


@lru_cache(maxsize=8)
def _asset_version(filename: str) -> str:
    path = _ASSETS_DIR / filename
    if not path.is_file():
        return "dev"
    return hashlib.sha256(path.read_bytes()).hexdigest()[:8]


def _esc(val: Any) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def _sens_label(code: Any) -> str:
    s = str(code or "")
    return _SENSITIVITY_LABELS.get(s, s)


def _status_label(code: Any) -> str:
    s = str(code or "")
    return _EVOLVE_STATUS_LABELS.get(s, s)


def _fmt_krw(val: float) -> str:
    return f"₩{val:,.0f}"


def _nav_links_for_role(role: Role) -> list[tuple[str, str]]:
    if role == Role.INVESTOR:
        return [("/ir", "IR Data Room"), ("/archive", "공개 자료")]
    if role == Role.EXTERNAL_PARTNER:
        return [("/market", "데이터 마켓"), ("/market/drive", "폴더 자료함")]
    links = [
        ("/market", "데이터 마켓"),
        ("/market/drive", "폴더 자료함"),
        ("/market/collect", "데이터 수집"),
    ]
    if role in (Role.SUPER_ADMIN, Role.EXECUTIVE):
        links.append(("/users", "계정 · 권한"))
    return links


def render_shell(
    *,
    title: str,
    active_path: str,
    user: UserPrincipal | None,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    body_html: str,
    banner_message: str | None = None,
    banner_kind: str = "ok",
    lang: str = "ko",
    fluid: bool = False,
    app_shell: bool = False,
    slim_nav: bool = False,
) -> str:
    """Wrap page content in strict-CSP accessible MOA-Mini shell (ZERONATE TU & MARTH v1.9)."""
    nav_links_html = ""
    actions_html = ""
    reauth_dialog_html = ""
    fab_html = ""

    if user is not None:
        link_tags: list[str] = []
        for href, label in _nav_links_for_role(user.role):
            current_attr = ' aria-current="page"' if active_path == href else ""
            link_tags.append(
                f'<a class="nav-link" href="{_esc(href)}"{current_attr}>{_esc(label)}</a>'
            )
        nav_links_html = '<div class="moa-nav__links">' + "".join(link_tags) + "</div>"

        reauth_label = "● 대외비 인증됨 (15분 연장)" if reauth_fresh else "🔒 대외비(L1) 재인증"
        reauth_menu_item = (
            f'<button type="button" class="nav-popover-item" data-dialog-open="reauth-dialog" role="menuitem">{_esc(reauth_label)}</button>'
            if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER)
            else ""
        )
        reauth_dot = (
            '<span class="status-dot status-dot--ok" title="대외비 재인증 활성"></span>'
            if (reauth_fresh and user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER))
            else ""
        )
        initial_ch = (display_name or user.user_id or "U").strip()[:1].upper()
        users_shortcut = (
            '<a class="nav-popover-item" href="/users" role="menuitem">전사 사용자 · 초대 관리</a>'
            if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE)
            else ""
        )
        ir_shortcut = (
            '<a class="nav-popover-item" href="/ir" role="menuitem">경영 · IR 브리핑 덱</a>'
            if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE)
            else ""
        )
        actions_html = (
            '<div class="moa-nav__actions">'
            '<button type="button" class="btn btn--compact no-print" data-action="open-smart-assistant" aria-haspopup="dialog" title="스마트 데이터 찾기·정리 (Ctrl+K)">✦ <span class="nav-label-full">데이터 찾기·정리</span><span class="nav-label-short">검색</span></button>'
            + '<details class="nav-profile-menu no-print" data-popover-menu="true">'
            + f'<summary class="btn btn--compact nav-profile-trigger" aria-label="{_esc(display_name)} 계정 및 화면 설정">'
            + f'<span class="monogram monogram--sm" aria-hidden="true">{_esc(initial_ch)}</span>'
            + f'<span class="nav-profile-name">{_esc(display_name)}</span>'
            + reauth_dot
            + '<span aria-hidden="true">▾</span>'
            + "</summary>"
            + '<div class="nav-popover-panel" role="menu">'
            + '<div class="nav-popover-head">'
            + f'<strong>{_esc(display_name)}</strong>'
            + f'<span class="status-meta">{_esc(user.user_id)} · {_esc(user.role.value)}</span>'
            + "</div>"
            + reauth_menu_item
            + '<button type="button" class="nav-popover-item" data-action="toggle-theme" aria-pressed="false" role="menuitem">테마: MARTH 다크로 전환</button>'
            + '<button type="button" class="nav-popover-item" data-action="toggle-contrast" aria-pressed="false" role="menuitem">접근성: 고대비 모드</button>'
            + '<a class="nav-popover-item" href="/account" role="menuitem">내 계정 · 개인 노션 연동</a>'
            + ir_shortcut
            + users_shortcut
            + '<hr class="nav-popover-sep">'
            + '<form method="post" action="/logout">'
            + f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            + '<button type="submit" class="nav-popover-item nav-popover-item--danger" role="menuitem">로그아웃</button>'
            + "</form>"
            + "</div></details>"
            + "</div>"
        )

        reauth_dialog_html = (
            '<dialog class="moa-dialog" id="reauth-dialog" aria-labelledby="reauth-title">'
            '<div class="eyebrow">STEP-UP AUTHENTICATION</div>'
            '<h3 id="reauth-title" class="card__title">대외비(L1) 열람 및 IR 확정 잠금 재인증</h3>'
            '<p class="slide-lead">민감 문서 열람이나 IR 스냅샷 영구 잠금을 위해 비밀번호를 한 번 더 확인합니다 (15분 유지).</p>'
            '<form method="post" action="/reauth" class="stack" data-ime-safe="true">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            f'<input type="hidden" name="next" value="{_esc(active_path)}">'
            '<div class="field"><label for="reauth-pw">비밀번호 확인</label>'
            '<input id="reauth-pw" name="password" type="password" required autocomplete="current-password"></div>'
            '<div class="row">'
            '<button type="submit" class="btn btn--primary">재인증 승인</button>'
            '<button type="button" class="btn" data-dialog-close="true">닫기</button>'
            "</div></form></dialog>"
        )
        fab_html = (
            f'<dialog class="smart-drawer no-print" id="smart-assistant-drawer" aria-labelledby="smart-drawer-title" data-csrf="{_esc(csrf_token)}">'
            '<div class="smart-drawer__head">'
            '<div class="smart-drawer__title-wrap">'
            '<h2 id="smart-drawer-title" class="smart-drawer__title">스마트 데이터 탐색 · 표 조립</h2>'
            "</div>"
            '<div class="smart-drawer__head-btns">'
            '<button type="button" class="btn btn--quiet btn--compact" data-smart-action="toggle-wide" aria-pressed="false">⤢ 넓게</button>'
            '<button type="button" class="btn btn--quiet btn--compact" data-dialog-close="true">닫기</button>'
            "</div>"
            "</div>"
            '<form class="smart-drawer__form" data-smart-form="true" data-ime-safe="true">'
            '<label for="smart-q-input" class="sr-only">찾거나 정리할 데이터 조건 입력</label>'
            '<input id="smart-q-input" type="search" placeholder="예: 리팅 플랜 24~25년 지점별 매출 비교, IR 진행 중 투자사">'
            '<button type="submit" class="btn btn--primary btn--compact" data-smart-submit="true">찾아 정리</button>'
            "</form>"
            '<div class="smart-drawer__presets" data-smart-presets="true">'
            '<button type="button" class="chip smart-preset-chip" data-smart-preset="리팅 플랜 24~25년 지점별 매출 비교">리팅·플랜 매출 비교</button>'
            '<button type="button" class="chip smart-preset-chip" data-smart-preset="IR 반출 이력 중 진행 중 투자사">IR 진행 중 건</button>'
            '<button type="button" class="chip smart-preset-chip" data-smart-preset="2028 시나리오별 개원월 매출 요약">2028 시나리오 요약</button>'
            '<button type="button" class="chip chip--gold smart-preset-chip" data-smart-action="normalize-active-sheet" hidden>현재 시트 병합 해제·1단 정제</button>'
            "</div>"
            '<div class="smart-slot-bar" data-smart-pipeline="true" aria-live="polite"></div>'
            '<div class="smart-view-tabs" role="tablist" aria-label="결과 보기 전환">'
            '<button type="button" class="tab-btn" role="tab" data-smart-tab="base" aria-selected="true" aria-pressed="true">기본 정제 표</button>'
            '<button type="button" class="tab-btn" role="tab" data-smart-tab="pivot" aria-selected="false" aria-pressed="false">피벗 · 요약</button>'
            '<button type="button" class="tab-btn" role="tab" data-smart-tab="excerpts" aria-selected="false" aria-pressed="false">문서 · PDF 발췌</button>'
            '<button type="button" class="tab-btn" role="tab" data-smart-tab="sources" aria-selected="false" aria-pressed="false">식별된 출처</button>'
            "</div>"
            '<div class="smart-drawer__body" data-smart-results="true">'
            '<div class="smart-empty-state">찾고 싶은 키워드나 정리 조건을 입력하면 엑셀·PPT·PDF·문서·마켓 원장을 0.1초 내에 식별해 표준 표로 조립합니다.</div>'
            "</div>"
            '<div class="smart-dock" data-smart-dock="true">'
            '<div class="smart-dock__actions">'
            '<button type="button" class="btn btn--primary btn--compact" data-smart-save="new_workbook" disabled>새 엑셀 파일로 저장</button>'
            '<button type="button" class="btn btn--compact" data-smart-save="append_sheet" hidden disabled>+ 현재 엑셀 새 시트 삽입</button>'
            '<button type="button" class="btn btn--compact" data-smart-save="new_briefing_md" disabled>브리핑 문서(.md) 저장</button>'
            '<button type="button" class="btn btn--quiet btn--compact" data-smart-action="copy-tsv" disabled>표 복사</button>'
            "</div>"
            '<div class="smart-dock__feedback" data-smart-feedback="true" aria-live="polite" hidden></div>'
            "</div>"
            "</dialog>"
        )
    else:
        actions_html = (
            '<div class="moa-nav__actions">'
            '<details class="nav-profile-menu no-print" data-popover-menu="true">'
            '<summary class="btn btn--quiet btn--compact">화면 설정 ▾</summary>'
            '<div class="nav-popover-panel" role="menu">'
            '<button type="button" class="nav-popover-item" data-action="toggle-theme" aria-pressed="false" role="menuitem">테마: MARTH 다크로 전환</button>'
            '<button type="button" class="nav-popover-item" data-action="toggle-contrast" aria-pressed="false" role="menuitem">접근성: 고대비 모드</button>'
            "</div></details>"
            "</div>"
        )

    banner_html = ""
    if banner_message:
        cls = "alert alert--danger" if banner_kind == "danger" else "alert alert--ok"
        aria_role = "alert" if banner_kind == "danger" else "status"
        banner_html = f'<div class="{cls}" role="{aria_role}">{_esc(banner_message)}</div>'

    footer_meta = (
        f"로그인: {_esc(display_name)} ({_esc(user.role.value)})"
        if user is not None
        else "로컬 합성 데모 모드 (비운영 격리 환경)"
    )

    brand_href = "/ir" if (user and user.role == Role.INVESTOR) else ("/market" if user else "/login")
    main_cls = "container container--fluid stack" if fluid else "container stack"
    is_slim = app_shell or slim_nav
    body_cls = ' class="moa-app-body"' if app_shell else (' class="moa-viewer-body"' if slim_nav else "")
    nav_cls = "moa-nav moa-nav--slim" if is_slim else "moa-nav"
    footer_html = (
        ""
        if is_slim
        else (
            '<footer class="moa-footer--quiet no-print" role="contentinfo">'
            "<span>MOA-Mini · Mac mini Standalone Edition · Zero-PHI Silver/Gold Ledger</span>"
            f"<span>{_esc(footer_meta)}</span>"
            "</footer>"
        )
    )

    return (
        "<!DOCTYPE html>"
        f'<html lang="{_esc(lang if lang in ("ko", "en", "ja") else "ko")}" data-theme="light" data-contrast="normal">'
        "<head>"
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{_esc(title)} — MOA-Mini</title>"
        f'<link rel="icon" type="image/png" href="/assets/favicon-32x32.png?v={_asset_version("favicon-32x32.png")}">'
        f'<link rel="stylesheet" href="/assets/tokens.css?v={_asset_version("tokens.css")}">'
        f'<script type="module" src="/assets/app.js?v={_asset_version("app.js")}"></script>'
        "</head>"
        f"<body{body_cls}>"
        f'<header class="{nav_cls}" role="banner">'
        f'<a class="moa-nav__brand" href="{_esc(brand_href)}">'
        f'<img class="brand-logo-tu" src="/assets/logo-tu.svg?v={_asset_version("logo-tu.svg")}" alt="TU Dental Clinic">'
        f'<img class="brand-logo-marth" src="/assets/logo-marth.svg?v={_asset_version("logo-marth.svg")}" alt="MARTH">'
        '<span class="brand-divider" aria-hidden="true"></span>'
        '<span><span class="brand-wordmark">ZERONATE</span><span class="moa-nav__brand-sub">MOA-MINI</span></span>'
        "</a>"
        f"{nav_links_html}"
        f"{actions_html}"
        "</header>"
        f'<main class="{main_cls}" role="main">'
        f"{banner_html}"
        f"{body_html}"
        "</main>"
        f"{fab_html}"
        f"{reauth_dialog_html}"
        f"{footer_html}"
        "</body>"
        "</html>"
    )


def render_login_page(
    *,
    error_message: str | None = None,
    info_message: str | None = None,
    next_path: str = "",
) -> str:
    """Render unified, compact enterprise authentication card (zero dead hero card or redundant copy)."""
    banner = error_message or info_message
    banner_kind = "danger" if error_message else "ok"
    next_hidden = (
        f'<input type="hidden" name="next" value="{_esc(next_path)}">'
        if (next_path and next_path.startswith("/") and not next_path.startswith("//"))
        else ""
    )
    body = (
        '<section class="auth-unified-card" aria-labelledby="auth-login-heading">'
        '<div class="auth-unified-card__brand">'
        '<div class="auth-unified-card__brand-top">'
        '<div class="auth-unified-card__logos">'
        f'<img class="brand-logo-tu" src="/assets/logo-tu.svg?v={_asset_version("logo-tu.svg")}" alt="TU">'
        f'<img class="brand-logo-marth" src="/assets/logo-marth.svg?v={_asset_version("logo-marth.svg")}" alt="MARTH">'
        '<span class="brand-divider" aria-hidden="true"></span>'
        '<span class="auth-unified-card__wordmark">ZERONATE</span>'
        "</div>"
        '<span class="auth-unified-card__badge">MOA-MINI</span>'
        "</div>"
        '<h1 id="auth-login-heading" class="auth-unified-card__title">로그인</h1>'
        "</div>"
        '<form method="post" action="/login" class="auth-unified-card__body stack" data-ime-safe="true">'
        f"{next_hidden}"
        '<div class="field">'
        '<label for="login-uid">아이디</label>'
        '<input id="login-uid" name="user_id" type="text" required autofocus autocomplete="username" placeholder="아이디 입력">'
        "</div>"
        '<div class="field">'
        '<label for="login-pw">비밀번호</label>'
        '<input id="login-pw" name="password" type="password" required autocomplete="current-password" placeholder="비밀번호 입력">'
        "</div>"
        '<details class="auth-totp-details">'
        '<summary class="auth-totp-summary">2차 인증(TOTP) 코드 입력</summary>'
        '<div class="field auth-totp-field">'
        '<label for="login-totp" class="sr-only">TOTP 6자리 인증 코드</label>'
        '<input id="login-totp" name="totp_code" type="text" inputmode="numeric" autocomplete="one-time-code" placeholder="6자리 인증 코드 (설정된 계정만)">'
        "</div>"
        "</details>"
        '<button type="submit" class="btn btn--primary auth-submit-btn">로그인</button>'
        '<div class="auth-unified-card__foot">'
        '<button type="button" class="btn btn--quiet" data-toggle-pw="login-pw">비밀번호 보기</button>'
        '<a class="btn btn--quiet" href="/invite">초대 토큰 등록</a>'
        "</div>"
        "</form>"
        "</section>"
    )
    return render_shell(
        title="로그인",
        active_path="/login",
        user=None,
        display_name="",
        csrf_token="",
        reauth_fresh=False,
        body_html=body,
        banner_message=banner,
        banner_kind=banner_kind,
    )


def render_invite_page(
    *,
    error_message: str | None = None,
    success_message: str | None = None,
) -> str:
    """Render unified invite-only onboarding card (open self-signup is strictly prohibited)."""
    banner = error_message or success_message
    kind = "danger" if error_message else "ok"
    body = (
        '<section class="auth-unified-card" aria-labelledby="auth-invite-heading">'
        '<div class="auth-unified-card__brand">'
        '<div class="auth-unified-card__brand-top">'
        '<div class="auth-unified-card__logos">'
        f'<img class="brand-logo-tu" src="/assets/logo-tu.svg?v={_asset_version("logo-tu.svg")}" alt="TU">'
        f'<img class="brand-logo-marth" src="/assets/logo-marth.svg?v={_asset_version("logo-marth.svg")}" alt="MARTH">'
        '<span class="brand-divider" aria-hidden="true"></span>'
        '<span class="auth-unified-card__wordmark">ZERONATE</span>'
        "</div>"
        '<span class="auth-unified-card__badge">INVITE ONLY</span>'
        "</div>"
        '<h1 id="auth-invite-heading" class="auth-unified-card__title">초대 계정 등록</h1>'
        "</div>"
        '<form method="post" action="/invite" class="auth-unified-card__body stack" data-ime-safe="true">'
        '<div class="field"><label for="inv-token">초대 토큰</label>'
        '<input id="inv-token" name="invite_token" type="text" required placeholder="발급받은 초대 토큰 (inv_...)"></div>'
        '<div class="field"><label for="inv-uid">아이디</label>'
        '<input id="inv-uid" name="user_id" type="text" required autocomplete="username" placeholder="영문·숫자 3~40자"></div>'
        '<div class="field"><label for="inv-name">이름</label>'
        '<input id="inv-name" name="display_name" type="text" required placeholder="표시 이름 입력"></div>'
        '<div class="field"><label for="inv-pw">비밀번호</label>'
        '<input id="inv-pw" name="password" type="password" required minlength="10" autocomplete="new-password" placeholder="10자 이상 입력"></div>'
        '<button type="submit" class="btn btn--primary auth-submit-btn">계정 등록 완료</button>'
        '<div class="auth-unified-card__foot">'
        '<a class="btn btn--quiet" href="/login">← 로그인으로 돌아가기</a>'
        "</div>"
        "</form>"
        "</section>"
    )
    return render_shell(
        title="초대 계정 등록",
        active_path="/invite",
        user=None,
        display_name="",
        csrf_token="",
        reauth_fresh=False,
        body_html=body,
        banner_message=banner,
        banner_kind=kind,
    )


def render_home_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    scope_mode: str,
    kpi_tiles: list[dict[str, str]],
    chart_left_title: str,
    chart_left_svg: str,
    chart_right_title: str,
    chart_right_svg: str,
    counts: dict[str, int],
    audit_chain: dict[str, Any],
) -> str:
    """Render Executive & Clinic Command Dashboard (/) with live KPIs, SVG charts, and 5 feature cards."""
    tiles_html = "".join(
        '<div class="kpi-tile">'
        f'<div class="kpi-tile__label">{_esc(t["label"])}</div>'
        f'<div class="kpi-tile__value">{_esc(t["value"])}</div>'
        f'<div class="kpi-tile__sub">{_esc(t["sub"])}</div>'
        "</div>"
        for t in kpi_tiles
    )

    audit_chip = (
        f"감사 무결성 정상 ({int(audit_chain.get('count', 0))}건)"
        if audit_chain.get("valid")
        else "감사 체인 확인 필요"
    )
    scope_desc = (
        "전사 MSO + 국내외 클리닉 통합 관제 뷰"
        if scope_mode == "executive"
        else f"담당 거점({', '.join(sorted(user.allowed_entities)) or '사내'}) 격리 뷰 — 타 지점·대외비 자동 차단"
    )

    ir_card = (
        '<a class="feature-card" href="/ir">'
        '<div class="feature-card__top">'
        '<h3 class="card__title">5. 글로벌 IR Data Room</h3>'
        f'<span class="chip chip--gold">확정 {int(counts.get("locked_ir", 0))}팩</span>'
        "</div>"
        '<p class="feature-card__desc">한·영·일(KO/EN/JA) 및 KRW/USD 실시간 전환, 원장 해시 기반 투자자 실사(DD) 스냅샷을 제공합니다.</p>'
        '<span class="chip">IR 룸 열기 →</span>'
        "</a>"
        if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER)
        else '<div class="feature-card">'
        '<div class="feature-card__top">'
        '<h3 class="card__title">5. 내 권한 범위 안내</h3>'
        f'<span class="chip">{_esc(user.role.value)}</span>'
        "</div>"
        f'<p class="feature-card__desc">{_esc(scope_desc)}</p>'
        '<span class="chip chip--ok">3D 서버 권한 적용 중</span>'
        "</div>"
    )

    body = (
        '<div class="stack">'
        '<section class="exec-hero">'
        '<div class="row">'
        f'<span class="hero-kicker">{_esc(scope_desc)}</span>'
        '<span class="brand-seq">0 → 1 → 8 → ∞</span>'
        "</div>"
        '<div class="brand-display">ZERONATE</div>'
        f'<h1 class="hero-title">안녕하세요, {_esc(display_name)}님</h1>'
        '<p class="hero-sub">환자 개인정보(PHI)는 브론즈 금고에 자동 격리하고, 검증된 매출·문서·메신저·AI 개선 현황만 권한 범위 내에서 한눈에 보여드립니다.</p>'
        '<div class="row">'
        '<span class="chip">개인정보 외부 유출 0건</span>'
        '<span class="chip">보안·품질 6관문 통과</span>'
        f'<span class="chip">{_esc(audit_chip)}</span>'
        "</div>"
        '<div class="row">'
        '<a class="btn btn--gold" href="/market">데이터 마켓 탐색</a>'
        '<a class="btn" href="/market/collect">새 데이터 수집</a>'
        '<a class="btn" href="/reports">병원·경영 보고서</a>'
        "</div>"
        "</section>"
        f'<section class="grid-4">{tiles_html}</section>'
        '<section class="grid-2">'
        f'<article class="card stack"><h3 class="card__title">{_esc(chart_left_title)}</h3>{chart_left_svg}</article>'
        f'<article class="card stack"><h3 class="card__title">{_esc(chart_right_title)}</h3>{chart_right_svg}</article>'
        "</section>"
        '<section class="slide-frame stack">'
        '<div class="slide-accent-bar"></div>'
        '<div class="slide-header">'
        '<div>'
        '<div class="eyebrow">PLATFORM WORKSPACES</div>'
        '<h2 class="slide-title">MOA-Mini에서 바로 할 수 있는 5가지 핵심 업무</h2>'
        '<p class="slide-lead">데이터 수집부터 웹 내 전용 뷰 탐색·추출·보고서까지 한 흐름으로 이동합니다.</p>'
        "</div>"
        '<span class="slide-badge">3D 권한 · Zero-PHI 가동 중</span>'
        "</div>"
        '<div class="feature-grid">'
        '<a class="feature-card" href="/market">'
        '<div class="feature-card__top">'
        '<h3 class="card__title">1. 데이터 마켓 (뷰 탐색 · 추출)</h3>'
        f'<span class="chip chip--gold">열람 가능 {int(counts.get("visible_docs", 0))}건+</span>'
        "</div>"
        '<p class="feature-card__desc">수납·손익 테이블 그리드와 피벗 차트, 노션 위키 리더, 텔레그램·카톡 결정사항 타임라인을 웹에서 바로 보고 CSV·JSON·.md로 꺼냅니다.</p>'
        '<span class="chip">데이터 마켓 열기 →</span>'
        "</a>"
        '<a class="feature-card" href="/market/collect">'
        '<div class="feature-card__top">'
        '<h3 class="card__title">2. 통합 데이터 수집</h3>'
        '<span class="chip chip--gold">ODCS · PHI 자동검증</span>'
        "</div>"
        '<p class="feature-card__desc">엑셀·CSV 원장 업로드(환자 ID 자동 pt_ 가명화)부터 Notion·텔레그램·카톡 수집까지 한 입구에서 적재합니다.</p>'
        '<span class="chip">데이터 수집 이동 →</span>'
        "</a>"
        '<a class="feature-card" href="/reports">'
        '<div class="feature-card__top">'
        '<h3 class="card__title">3. 병원·경영 보고서 &amp; 시뮬레이터</h3>'
        f'<span class="chip chip--gold">스냅샷 {int(counts.get("snapshots", 0))}건</span>'
        "</div>"
        '<p class="feature-card__desc">병원 Daily Flash · MSO 월간 보드를 차트와 함께 보고, 단가·동의율·원가 슬라이더로 손익을 시뮬레이션합니다.</p>'
        '<span class="chip">보고서 이동 →</span>'
        "</a>"
        '<a class="feature-card" href="/evolve">'
        '<div class="feature-card__top">'
        '<h3 class="card__title">4. AI 자동개선 · 운영 도구</h3>'
        f'<span class="chip chip--gold">승인 대기 {int(counts.get("pending_proposals", 0))}건</span>'
        "</div>"
        '<p class="feature-card__desc">보고서·데이터 개선 제안을 5관문 샌드박스 검증 후 승인 반영합니다.</p>'
        '<span class="chip">개선 콘솔 이동 →</span>'
        "</a>"
        f"{ir_card}"
        "</div>"
        "</section>"
        "</div>"
    )
    return render_shell(
        title="홈 대시보드",
        active_path="/",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
    )


def render_archive_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    query: str,
    source_type: str,
    items: list[dict[str, Any]],
    banner_message: str | None = None,
) -> str:
    """Render unified multi-source search with readable badges, direct upload, and collapsible lineage."""
    source_options = [
        ("all", "전체 소스"),
        ("notion", "Notion"),
        ("telegram", "텔레그램 팀채팅"),
        ("figma", "Figma"),
        ("daou", "다우오피스"),
        ("jandi", "잔디 (JANDI)"),
        ("kakao", "카카오톡"),
        ("file", "문서 / IR 파일"),
    ]
    opts_html = "".join(
        f'<option value="{_esc(val)}"{" selected" if val == source_type else ""}>{_esc(label)}</option>'
        for val, label in source_options
    )

    cards: list[str] = []
    for item in items:
        entity_badge = item.get("entity_id") or "전사 공통"
        lock_chip = (
            '<span class="chip chip--ok">확정 공개 IR</span>'
            if (item.get("is_locked") and item.get("is_ir_published"))
            else ""
        )
        cards.append(
            '<article class="card archive-list-item stack">'
            '<div class="row">'
            f'<span class="chip chip--gold">{_esc(str(item["source_type"]).upper())}</span>'
            f'<span class="chip">{_esc(_sens_label(item["sensitivity"]))}</span>'
            f'<span class="chip">{_esc(entity_badge)}</span>'
            f"{lock_chip}"
            "</div>"
            f'<h3 class="card__title"><a class="archive-title-link" href="/archive/{_esc(item["id"])}">{_esc(item["title"])}</a></h3>'
            f'<p class="slide-lead">{_esc(plain_markdown_excerpt(str(item["summary"]), 180) or item["summary"])}</p>'
            '<div class="row">'
            f'<a class="btn" href="/archive/{_esc(item["id"])}">문서 열람 →</a>'
            f'<a class="btn" href="/archive/{_esc(item["id"])}/download">정제본(.md) 저장</a>'
            "</div>"
            '<details class="tech-details">'
            "<summary>원천 계보 · 저장 경로 상세 보기</summary>"
            '<div class="row">'
            f'<span class="chip">원본(Bronze): {_esc(item["bronze_path"])}</span>'
            f'<span class="chip">SHA-256: {_esc(str(item["lineage_sha256"])[:16])}</span>'
            "</div>"
            "</details>"
            "</article>"
        )

    results_html = "".join(cards) if cards else (
        '<div class="notice-banner">'
        "<div>현재 권한 범위 내에서 검색 결과가 없습니다. 검색어는 AI 자동개선(<code>zero_hit_search</code>) 신호로 기록되어 다음 자료 보강에 반영됩니다.</div>"
        "</div>"
    )

    upload_section = ""
    if user.role not in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
        upload_section = (
            '<details class="card stack no-print">'
            '<summary class="card__title">+ 새 문서·회의 메모 직접 올리기 (개인정보 자동 마스킹 체험)</summary>'
            '<p class="slide-lead">메모 안에 전화번호(010-...)나 주민번호가 포함되어 있어도 저장·검색 인덱스에는 자동으로 <code>[REDACTED_PHI]</code> 처리됩니다.</p>'
            '<form method="post" action="/archive/upload" class="stack" data-ime-safe="true">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            '<div class="form-grid">'
            '<div class="field"><label for="up-title">문서 제목</label>'
            '<input id="up-title" name="title" type="text" required placeholder="예: 강남점 5월 상담 프로토콜 회의록"></div>'
            '<div class="field"><label for="up-sens">보안 등급</label>'
            '<select id="up-sens" name="sensitivity">'
            '<option value="L3_INTERNAL">사내 공유 (L3)</option>'
            '<option value="L2_ENTITY_RESTRICTED">지점·경영 전용 (L2)</option>'
            "</select></div>"
            "</div>"
            '<div class="field"><label for="up-body">문서 본문 (개인정보 포함 시 자동 가명·마스킹 검증)</label>'
            '<textarea id="up-body" name="body" rows="3" required placeholder="예: 상담 매뉴얼 확정. 담당 문의 010-0000-1234 -> 자동 마스킹됨"></textarea></div>'
            '<div class="row"><button type="submit" class="btn btn--primary">자료실에 안전하게 저장</button></div>'
            "</form>"
            "</details>"
        )

    body = (
        '<section class="slide-frame stack">'
        '<div class="slide-accent-bar"></div>'
        '<div class="slide-header">'
        '<div>'
        '<div class="eyebrow">ZERO-LEAK SQL+FTS5 ARCHIVE · BRONZE TO VAULT</div>'
        '<h1 class="slide-title">전사 통합 자료실 검색</h1>'
        '<p class="slide-lead">Notion · 텔레그램 팀채팅 · Figma · 다우오피스 · 잔디 · 카카오톡 · 문서 원천을 3차원 권한 조건으로 사전 격리하여 검색합니다.</p>'
        "</div>"
        f'<span class="slide-badge">검색 결과 {len(items)}건</span>'
        "</div>"
        '<form method="get" action="/archive" class="toolbar" data-ime-safe="true">'
        f'<input class="ctl" type="search" name="q" value="{_esc(query)}" placeholder="키워드 검색 (예: 제로네이트, 기공료, 매출)">'
        '<select class="ctl" name="source" aria-label="소스 필터">' + opts_html + "</select>"
        '<button type="submit" class="btn btn--primary">검색 실행</button>'
        '<a class="btn btn--gold no-print" href="/collector">부서별 수집기 →</a>'
        "</form>"
        f"{upload_section}"
        f'<div class="stack">{results_html}</div>'
        "</section>"
    )
    return render_shell(
        title="통합 자료실",
        active_path="/archive",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
        banner_message=banner_message,
    )


def render_archive_detail_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    item: dict[str, Any],
) -> str:
    """Render Notion-style Markdown document viewer with TOC, properties bar, download, and lineage."""
    entity_badge = item.get("entity_id") or "전사 공통"
    lock_chip = (
        '<span class="chip chip--ok">확정 공개 IR</span>'
        if (item.get("is_locked") and item.get("is_ir_published"))
        else ""
    )
    doc_meta, md_body = extract_doc_metadata(str(item.get("body_clean") or ""), title=str(item.get("title") or ""))
    rendered = render_markdown_to_safe_html(md_body)
    rendered_html = rendered["html"] or '<p class="slide-lead">표시할 본문 내용이 없습니다.</p>'

    meta_chips: list[str] = []
    if doc_meta.get("dept"):
        meta_chips.append(f'<span class="chip">소속: {_esc(doc_meta["dept"])}</span>')
    if doc_meta.get("source_mode"):
        meta_chips.append(f'<span class="chip">수집: {_esc(doc_meta["source_mode"])}</span>')
    if doc_meta.get("external_id"):
        meta_chips.append(f'<span class="chip">원본 ID: <code>{_esc(doc_meta["external_id"][:16])}</code></span>')
    props_bar = f'<div class="doc-props-bar">{"".join(meta_chips)}</div>' if meta_chips else ""

    source_url = doc_meta.get("source_url", "")
    notion_origin_btn = (
        f'<a class="btn btn--gold" href="{_esc(source_url)}" target="_blank" rel="noopener noreferrer">Notion 원본 열기 ↗</a>'
        if source_url
        else ""
    )

    toc_entries = rendered.get("toc") or []
    toc_box = ""
    if len(toc_entries) >= 2:
        toc_links = "".join(
            f'<a class="md-toc__link md-toc__l{int(entry["level"])}" href="#{_esc(entry["id"])}">{_esc(entry["text"])}</a>'
            for entry in toc_entries
        )
        toc_box = (
            '<nav class="md-toc no-print" aria-label="문서 목차">'
            '<div class="eyebrow">TABLE OF CONTENTS</div>'
            f'<div class="md-toc__list">{toc_links}</div>'
            "</nav>"
        )

    feedback_box = ""
    if user.role not in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
        feedback_box = (
            '<section class="card stack no-print">'
            '<h3 class="card__title">이 문서에 개선 의견 남기기</h3>'
            '<form method="post" action="/reports/feedback" class="stack" data-ime-safe="true">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            f'<input type="hidden" name="report_id" value="{_esc(item["id"])}">'
            f'<input type="hidden" name="domain" value="{_esc(item.get("domain") or "ops")}">'
            '<input type="hidden" name="tag" value="narrative">'
            '<div class="field"><label for="doc-fb-note">보완 또는 수정 요청</label>'
            '<textarea id="doc-fb-note" name="note" rows="2" required placeholder="예: 최신 단가표 기준으로 본문 수치를 업데이트해 주세요."></textarea></div>'
            '<div class="row"><button type="submit" class="btn btn--primary">AI 자동개선 신호 등록</button></div>'
            "</form></section>"
        )

    body = (
        '<div class="stack">'
        '<div class="row no-print">'
        '<a class="btn" href="/archive">← 자료실 목록으로</a>'
        f"{notion_origin_btn}"
        f'<a class="btn btn--primary" href="/archive/{_esc(item["id"])}/download">정제본(.md) 다운로드</a>'
        '<button type="button" class="btn" data-copy-target="archive-doc-body">마크다운 복사</button>'
        '<button type="button" class="btn" data-action="print-deck">인쇄</button>'
        "</div>"
        '<section class="slide-frame stack">'
        '<div class="slide-accent-bar"></div>'
        '<div class="slide-header">'
        '<div>'
        '<div class="eyebrow">ZERO-PHI NOTION MARKDOWN VAULT</div>'
        f'<h1 class="slide-title">{_esc(item["title"])}</h1>'
        '<div class="row">'
        f'<span class="chip chip--gold">{_esc(str(item["source_type"]).upper())}</span>'
        f'<span class="chip">{_esc(_sens_label(item["sensitivity"]))}</span>'
        f'<span class="chip">{_esc(entity_badge)}</span>'
        f"{lock_chip}"
        "</div>"
        "</div>"
        f'<span class="slide-badge">갱신: {_esc(str(item.get("updated_at") or "")[:19])}</span>'
        "</div>"
        f"{props_bar}"
        f"{toc_box}"
        f'<article id="archive-doc-rendered" class="md-prose">{rendered_html}</article>'
        '<details class="tech-details no-print">'
        "<summary>마크다운(.md) 원문 보기</summary>"
        f'<pre id="archive-doc-body" class="code-block">{_esc(item["body_clean"])}</pre>'
        "</details>"
        '<details class="tech-details">'
        "<summary>원본(Bronze) 분리 경로 및 무결성 해시(SHA-256) 확인</summary>"
        '<div class="stack">'
        f'<div class="chip">문서 ID: {_esc(item["id"])}</div>'
        f'<div class="chip">Bronze 격리 경로: {_esc(item["bronze_path"])}</div>'
        f'<div class="chip">Silver Vault 경로: {_esc(item["silver_path"])}</div>'
        f'<div class="chip">SHA-256: {_esc(item["lineage_sha256"])}</div>'
        "</div>"
        "</details>"
        "</section>"
        f"{feedback_box}"
        "</div>"
    )
    return render_shell(
        title=str(item["title"]),
        active_path="/archive",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
    )


def render_reports_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    daily_snapshot: dict[str, Any] | None,
    monthly_snapshot: dict[str, Any] | None,
    promoted_datasets: list[dict[str, Any]] | None = None,
    banner_message: str | None = None,
) -> str:
    """Render Clinic Daily Flash, Monthly Board, Live What-If Simulator, and 10s Feedback Chips."""
    daily_html = (
        daily_snapshot["html_snapshot"]
        if daily_snapshot is not None
        else '<div class="notice-banner"><div>표시 가능한 지점 Daily Flash 스냅샷이 없습니다.</div></div>'
    )
    monthly_html = (
        monthly_snapshot["html_snapshot"]
        if monthly_snapshot is not None
        else '<div class="notice-banner"><div>전사 MSO 월간 보드(KR_MSO_HQ)는 본사 경영진 권한 범위에서만 열람됩니다.</div></div>'
    )
    target_report_id = (daily_snapshot or monthly_snapshot or {}).get("id", "")

    # Deterministic baseline values for What-If Simulator
    if monthly_snapshot is not None:
        mso_k = monthly_snapshot.get("kpis", {}).get("mso", {})
        base_rev = float(mso_k.get("revenue_krw", 1_500_000_000.0))
        base_ebitda = float(mso_k.get("ebitda_krw", 320_000_000.0))
        base_noncov = float(monthly_snapshot.get("kpis", {}).get("dental_global", {}).get("non_covered_ratio", 80.0))
        sim_label = "전사 MSO 월간 실적 기준"
    elif daily_snapshot is not None:
        dk = daily_snapshot.get("kpis", {})
        base_rev = float(dk.get("net_revenue_krw", 1_720_000.0))
        base_ebitda = round(base_rev * 0.24, 2)
        base_noncov = float(dk.get("non_covered_ratio", 81.4))
        sim_label = f"{daily_snapshot.get('entity_id', '클리닉')} 기준"
    else:
        base_rev, base_ebitda, base_noncov = 100_000_000.0, 22_000_000.0, 75.0
        sim_label = "기본 시뮬레이션 기준"

    base_margin = (base_ebitda * 100.0 / base_rev) if base_rev > 0 else 0.0
    summary_text = (
        f"[MOA-Mini 경영 요약 · {sim_label}] "
        f"매출 {_fmt_krw(base_rev)} / EBITDA {_fmt_krw(base_ebitda)} (이익률 {base_margin:.1f}%) / "
        f"비급여 비중 {base_noncov:.1f}%"
    )

    sim_section = (
        '<section class="slide-frame stack no-print" data-tab-panel="sim" hidden>'
        '<div class="slide-accent-bar"></div>'
        '<div class="slide-header">'
        '<div>'
        '<div class="eyebrow">INTERACTIVE WHAT-IF SIMULATOR</div>'
        '<h2 class="slide-title">단가 · 상담 동의율 · 기공 원가 What-If 시뮬레이터</h2>'
        f'<p class="slide-lead">{_esc(sim_label)}에서 주요 경영 레버 변화에 따른 예상 매출과 EBITDA 변화를 즉시 계산합니다.</p>'
        "</div>"
        '<span class="slide-badge">브라우저 실시간 계산</span>'
        "</div>"
        f'<div class="sim-panel" data-sim-root="true" data-base-rev="{base_rev:.2f}" data-base-ebitda="{base_ebitda:.2f}">'
        '<div class="grid-3">'
        '<div class="card field">'
        '<label for="sim-price">비급여 평균 단가 변동 (<span id="sim-price-val">0%</span>)</label>'
        '<input id="sim-price" class="sim-range" type="range" min="-20" max="30" step="1" value="0">'
        "</div>"
        '<div class="card field">'
        '<label for="sim-consent">초진 상담 동의율 변화 (<span id="sim-consent-val">0%p</span>)</label>'
        '<input id="sim-consent" class="sim-range" type="range" min="-15" max="20" step="1" value="0">'
        "</div>"
        '<div class="card field">'
        '<label for="sim-cost">기공·직접원가 절감률 (<span id="sim-cost-val">0%</span>)</label>'
        '<input id="sim-cost" class="sim-range" type="range" min="0" max="25" step="1" value="0">'
        "</div>"
        "</div>"
        '<div class="grid-3">'
        f'<div class="kpi-tile"><div class="kpi-tile__label">예상 매출 (Projected Revenue)</div><div class="kpi-tile__value" id="sim-out-rev">{_esc(_fmt_krw(base_rev))}</div></div>'
        f'<div class="kpi-tile"><div class="kpi-tile__label">예상 EBITDA</div><div class="kpi-tile__value" id="sim-out-ebitda">{_esc(_fmt_krw(base_ebitda))}</div></div>'
        f'<div class="kpi-tile"><div class="kpi-tile__label">예상 영업이익률</div><div class="kpi-tile__value" id="sim-out-margin">{base_margin:.1f}%</div></div>'
        "</div>"
        "</div>"
        "</section>"
    )

    feedback_form = (
        '<section class="card stack no-print">'
        '<div class="eyebrow">10-SECOND FEEDBACK LOOP → /EVOLVE</div>'
        '<h3 class="card__title">10초 보고서 피드백 &amp; 메신저 공유</h3>'
        '<div class="quick-chip-row">'
        '<button type="button" class="btn quick-chip" data-feedback-tag="kpi_formula" aria-pressed="false">KPI 산식 보정</button>'
        '<button type="button" class="btn quick-chip" data-feedback-tag="item_add" aria-pressed="false">새 지표/항목 추가</button>'
        '<button type="button" class="btn quick-chip" data-feedback-tag="narrative" aria-pressed="false">요약 문구 다듬기</button>'
        '<button type="button" class="btn quick-chip" data-feedback-tag="task" aria-pressed="false">후속 업무 지시</button>'
        '<button type="button" class="btn quick-chip" data-feedback-tag="approve_golden" aria-pressed="false">이번 버전 골든셋 확정</button>'
        "</div>"
        '<form method="post" action="/reports/feedback" class="stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        f'<input type="hidden" name="report_id" value="{_esc(target_report_id)}">'
        '<div class="form-grid">'
        '<div class="field">'
        '<label for="fb-tag">피드백 태그</label>'
        '<select id="fb-tag" name="tag">'
        '<option value="kpi_formula">kpi_formula (산식·지표 보정)</option>'
        '<option value="item_add">item_add (항목·코호트 추가)</option>'
        '<option value="narrative">narrative (요약 문구 개선)</option>'
        '<option value="task">task (후속 액션 지정)</option>'
        '<option value="approve_golden">approve_golden (골든셋 승인)</option>'
        "</select></div>"
        '<div class="field">'
        '<label for="fb-domain">도메인</label>'
        '<select id="fb-domain" name="domain">'
        '<option value="dental">dental (병원 진료·수납)</option>'
        '<option value="mso">mso (MSO 경영·원가)</option>'
        '<option value="ir">ir (글로벌 IR)</option>'
        "</select></div>"
        "</div>"
        '<div class="field">'
        '<label for="fb-note">개선 요청 내용</label>'
        '<textarea id="fb-note" name="note" rows="2" required placeholder="예: 초진 상담 동의율과 비급여 객단가를 함께 보여주세요."></textarea>'
        "</div>"
        '<div class="row">'
        '<button type="submit" class="btn btn--primary">AI 자동개선 신호 등록</button>'
        '<button type="button" class="btn btn--gold" data-copy-target="report-share-summary">카톡/잔디용 요약 복사</button>'
        '<button type="button" class="btn" data-action="print-deck">A4 가로 인쇄</button>'
        "</div>"
        f'<p id="report-share-summary" class="slide-lead">{_esc(summary_text)}</p>'
        "</form></section>"
    )

    ir_link_btn = (
        '<a class="btn btn--gold" href="/ir">글로벌 IR Data Room →</a>'
        if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER)
        else ""
    )
    refresh_bar = (
        '<div class="card toolbar no-print">'
        '<div class="row">'
        '<form method="post" action="/reports/refresh" class="no-print">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<button type="submit" class="btn btn--primary">실시간 마켓 원장으로 보고서 최신화</button>'
        "</form>"
        f"{ir_link_btn}"
        "</div>"
        '<span class="status-meta">Silver 수납·MSO 원장 및 데이터 마켓 발행 시트 기준</span>'
        "</div>"
    )

    promo_list = promoted_datasets or []
    if promo_list:
        promo_rows = "".join(
            "<tr>"
            f'<td><strong>{_esc(ds["title"])}</strong></td>'
            f'<td>{_esc(ds.get("owner_dept_name") or ds.get("owner_dept_code") or "-")} · {_esc(ds.get("source_channel") or "-")}</td>'
            f'<td class="num">{int(ds.get("scoped_count") or ds.get("row_or_doc_count") or 0):,}행</td>'
            f'<td>{_esc(ds.get("headline_metric") or "-")}</td>'
            f'<td><a class="btn btn--compact" href="/market/{_esc(ds["id"])}">탐색기 열기 →</a></td>'
            "</tr>"
            for ds in promo_list
        )
        promoted_section = (
            '<section class="card stack">'
            '<div class="eyebrow">DATA MARKET · PROMOTED CUSTOM TABLES</div>'
            '<h3 class="card__title">데이터 마켓 발행 정형 테이블 요약</h3>'
            '<div class="table-wrap"><table class="ir-table">'
            '<thead><tr><th>데이터셋</th><th>담당 · 출처</th><th class="num">규모</th><th>핵심 요약</th><th class="no-print">탐색</th></tr></thead>'
            f"<tbody>{promo_rows}</tbody></table></div>"
            "</section>"
        )
    else:
        promoted_section = (
            '<section class="card stack">'
            '<div class="eyebrow">DATA MARKET · PROMOTED CUSTOM TABLES</div>'
            '<h3 class="card__title">데이터 마켓 발행 정형 테이블 요약</h3>'
            '<div class="notice-banner"><div>아직 데이터 마켓에 발행된 사용자 정의 정형 테이블이 없습니다. 폴더 자료함 시트에서 [데이터 활용 → 마켓 테이블로 발행]을 실행해 보세요.</div></div>'
            "</section>"
        )

    tabs_bar = (
        '<div class="tab-bar no-print" role="tablist" aria-label="보고서 보기 전환">'
        '<button type="button" class="btn tab-btn" role="tab" data-tab-target="all" aria-selected="true">전체 한눈에 보기</button>'
        '<button type="button" class="btn tab-btn" role="tab" data-tab-target="daily" aria-selected="false">병원 일일 브리핑</button>'
        '<button type="button" class="btn tab-btn" role="tab" data-tab-target="monthly" aria-selected="false">MSO 월간 보드</button>'
        '<button type="button" class="btn tab-btn" role="tab" data-tab-target="sim" aria-selected="false">What-If 손익 시뮬레이터</button>'
        "</div>"
    )

    body = (
        '<div class="stack">'
        f"{refresh_bar}"
        f"{tabs_bar}"
        f'<div data-tab-panel="daily">{daily_html}</div>'
        f'<div data-tab-panel="monthly">{monthly_html}</div>'
        f"{promoted_section}"
        f"{sim_section}"
        f"{feedback_form}"
        "</div>"
    )
    return render_shell(
        title="병원·경영 보고서",
        active_path="/reports",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
        banner_message=banner_message,
    )


def _format_metric_cards(raw_json: str, label: str) -> str:
    try:
        data = json.loads(raw_json)
    except Exception:
        data = {}
    if not isinstance(data, dict) or not data:
        return f'<div class="card"><div class="eyebrow">{_esc(label)}</div><p class="slide-lead">-</p></div>'
    rows = "".join(
        f'<div class="row"><strong>{_esc(k)}</strong><span>{_esc(f"{v:,.2f}" if isinstance(v, (int, float)) else v)}</span></div>'
        for k, v in data.items()
    )
    return f'<div class="card stack"><div class="eyebrow">{_esc(label)}</div>{rows}</div>'


def render_evolve_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    signals: list[dict[str, Any]],
    proposals: list[dict[str, Any]],
    memories: list[dict[str, Any]],
    banner_message: str | None = None,
) -> str:
    """Render Self-Evolution Console with plain-Korean status, metric comparison, and collapsible tech diffs."""
    prop_cards: list[str] = []
    for p in proposals:
        scorecard = p.get("scorecard", {})
        gates = scorecard.get("gates", [])
        gate_chips = "".join(
            f'<span class="chip {"chip--ok" if g.get("passed") else "chip--danger"}">'
            f'{_esc(g.get("gate"))}: {"통과" if g.get("passed") else "실패"}</span> '
            for g in gates
        )
        can_decide = p["status"] in ("pending_hitl", "failed_eval")
        action_html = ""
        if can_decide and user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER):
            action_html = (
                '<div class="row">'
                f'<form method="post" action="/evolve/proposals/{_esc(p["id"])}/decide">'
                f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
                '<input type="hidden" name="action" value="promote">'
                '<input type="hidden" name="decision_note" value="5관문 Eval 통과 및 운영 규칙 승격">'
                '<button type="submit" class="btn btn--primary">운영 반영 승인 (v+1)</button>'
                "</form>"
                f'<form method="post" action="/evolve/proposals/{_esc(p["id"])}/decide">'
                f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
                '<input type="hidden" name="action" value="reject">'
                '<input type="hidden" name="decision_note" value="실무 기준 불일치로 anti_pattern 기록">'
                '<button type="submit" class="btn">반려 (주의 패턴 저장)</button>'
                "</form>"
                "</div>"
            )
        before_card = _format_metric_cards(p["before_metrics_json"], "변경 전 (기준 원장)")
        after_card = _format_metric_cards(p["after_metrics_json"], "변경 후 (개선안)")

        prop_cards.append(
            '<article class="card stack">'
            '<div class="row">'
            f'<span class="chip chip--gold">{_esc(p["domain"])}</span>'
            f'<span class="chip {"chip--ok" if p["eval_passed"] else "chip--danger"}">{_esc(_status_label(p["status"]))}</span>'
            f'<span class="chip">자동 재시도 {int(p["strikes"])}/3</span>'
            "</div>"
            f'<h3 class="card__title">{_esc(p["title"])}</h3>'
            f'<div class="row">{gate_chips}</div>'
            f'<div class="grid-2">{before_card}{after_card}</div>'
            '<details class="tech-details">'
            "<summary>후보 SQL 및 검증 원문 보기</summary>"
            f'<pre class="code-block">{_esc(p["sql_text"])}</pre>'
            "</details>"
            f"{action_html}"
            "</article>"
        )

    sig_rows = "".join(
        "<tr>"
        f"<td><span class=\"chip chip--gold\">{_esc(s['tag'])}</span></td>"
        f"<td>{_esc(s['source'])}</td>"
        f"<td>{_esc(s['author_user_id'])}</td>"
        f"<td>{_esc(s['note'])}</td>"
        f"<td>{_esc(s['status'])}</td>"
        "</tr>"
        for s in signals[:15]
    ) or '<tr><td colspan="5">접수된 개선 신호가 없습니다. 보고서 피드백이나 검색 0건 신호가 여기에 모입니다.</td></tr>'

    mem_rows = "".join(
        "<tr>"
        f"<td><span class=\"chip\">{_esc(m['memory_type'])}</span></td>"
        f"<td>{_esc(m['domain'])}</td>"
        f"<td>{_esc(m['key'])}</td>"
        f"<td>{_esc(m['content'])}</td>"
        "</tr>"
        for m in memories[:20]
    ) or '<tr><td colspan="4">누적 학습 메모리가 아직 없습니다.</td></tr>'

    body = (
        '<div class="stack">'
        '<section class="slide-frame stack">'
        '<div class="slide-accent-bar"></div>'
        '<div class="slide-header">'
        '<div>'
        '<div class="eyebrow">CLOSED-LOOP SELF-EVOLUTION · 5-GATE SHADOW EVAL</div>'
        '<h1 class="slide-title">AI 자동개선 (자가발전) 승인 콘솔</h1>'
        '<p class="slide-lead">보고서 피드백·검색 누락·디자인 수치 불일치 신호를 읽기 전용 샌드박스에서 5관문 검증한 뒤, 사람 승인 후 운영 규칙으로 승격합니다.</p>'
        "</div>"
        f'<span class="slide-badge">제안 {len(proposals)}건 · 누적 규칙 {len(memories)}건</span>'
        "</div>"
        f'<div class="stack">{"".join(prop_cards) or "<p class=slide-lead>등록된 개선 제안이 없습니다.</p>"}</div>'
        "</section>"
        '<section class="card stack">'
        '<h3 class="card__title">최근 접수된 개선 신호 (Feedback / Loop D / Zero-Hit)</h3>'
        '<div class="table-wrap"><table class="ir-table"><thead><tr>'
        "<th>태그</th><th>유입 경로</th><th>요청자</th><th>내용</th><th>상태</th>"
        f"</tr></thead><tbody>{sig_rows}</tbody></table></div>"
        "</section>"
        '<section class="card stack">'
        '<h3 class="card__title">누적 학습 메모리 (승인된 규칙 &amp; 반려된 주의 패턴)</h3>'
        '<div class="table-wrap"><table class="ir-table"><thead><tr>'
        "<th>유형</th><th>도메인</th><th>규칙명</th><th>내용</th>"
        f"</tr></thead><tbody>{mem_rows}</tbody></table></div>"
        "</section>"
        "</div>"
    )
    return render_shell(
        title="AI 자동개선",
        active_path="/evolve",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
        banner_message=banner_message,
    )


def render_ir_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    lang: str,
    currency: str,
    active_snapshot: dict[str, Any] | None,
    all_snapshots: list[dict[str, Any]],
    banner_message: str | None = None,
) -> str:
    """Render Multilingual & Multi-Currency IR Data Room with immutable lock controls."""
    ui_txt = {
        "ko": {
            "page_title": "글로벌 IR Data Room",
            "krw": "원화 (KRW)",
            "usd": "달러 (USD)",
            "print": "A4 가로 인쇄 / PDF 저장",
            "empty": "현재 조건에 해당하는 확정(Locked) IR 스냅샷이 없습니다.",
            "lock": "스냅샷 영구 잠금 및 투자자 공개 (대외비 재인증 필요)",
            "hist_title": "IR 스냅샷 잠금 및 실사(DD) 이력",
            "col_id": "Snapshot ID",
            "col_period": "기간",
            "col_title": "제목",
            "col_status": "상태",
            "col_by": "승인자",
            "st_locked": "확정 공개 (LOCKED)",
            "st_draft": "초안 (DRAFT)",
            "hist_empty": "생성된 IR 스냅샷 이력이 없습니다.",
        },
        "en": {
            "page_title": "Global IR Data Room",
            "krw": "KRW (₩)",
            "usd": "USD ($)",
            "print": "Print A4 Landscape / Save PDF",
            "empty": "No locked IR snapshot matches the current selection.",
            "lock": "Lock Permanently & Publish to Investors (Re-auth Required)",
            "hist_title": "IR Snapshot Lock & Due Diligence History",
            "col_id": "Snapshot ID",
            "col_period": "Period",
            "col_title": "Title",
            "col_status": "Status",
            "col_by": "Approved By",
            "st_locked": "Published (LOCKED)",
            "st_draft": "Draft (UNLOCKED)",
            "hist_empty": "No IR snapshots recorded yet.",
        },
        "ja": {
            "page_title": "グローバル IR データルーム",
            "krw": "韓国ウォン (KRW)",
            "usd": "米ドル (USD)",
            "print": "A4横印刷 / PDF保存",
            "empty": "現在の条件に一致する確定(LOCKED) IRスナップショットがありません。",
            "lock": "永久ロックして投資家へ公開 (再認証必須)",
            "hist_title": "IRスナップショット確定・DD履歴",
            "col_id": "Snapshot ID",
            "col_period": "期間",
            "col_title": "タイトル",
            "col_status": "状態",
            "col_by": "承認者",
            "st_locked": "確定公開 (LOCKED)",
            "st_draft": "下書き (DRAFT)",
            "hist_empty": "IRス냅ショット履歴がありません。",
        },
    }[lang if lang in ("ko", "en", "ja") else "ko"]
    lang_links = "".join(
        f'<a class="btn{" btn--gold" if lang == code else ""}"{" aria-current=\"page\"" if lang == code else ""} href="/ir?lang={code}&amp;curr={_esc(currency)}">{label}</a>'
        for code, label in (("ko", "한국어 (KO)"), ("en", "English (EN)"), ("ja", "日本語 (JA)"))
    )
    curr_links = "".join(
        f'<a class="btn{" btn--gold" if currency == code else ""}"{" aria-current=\"page\"" if currency == code else ""} href="/ir?lang={_esc(lang)}&amp;curr={code}">{label}</a>'
        for code, label in (("KRW", ui_txt["krw"]), ("USD", ui_txt["usd"]))
    )

    reports_link = (
        '<a class="btn" href="/reports">내부 경영 보고서 (Daily · Monthly) →</a>'
        if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER)
        else ""
    )
    toolbar = (
        '<div class="card toolbar no-print">'
        f'<div class="row">{lang_links}</div>'
        f'<div class="row">{curr_links}</div>'
        f'<div class="row">{reports_link}<button type="button" class="btn" data-action="print-deck">{_esc(ui_txt["print"])}</button></div>'
        "</div>"
    )

    snap_html = (
        active_snapshot["html_snapshot"]
        if active_snapshot is not None
        else f'<div class="notice-banner"><div>{_esc(ui_txt["empty"])}</div></div>'
    )

    lock_controls = ""
    if (
        active_snapshot is not None
        and not active_snapshot["is_locked"]
        and user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE)
    ):
        lock_controls = (
            f'<form method="post" action="/ir/snapshots/{_esc(active_snapshot["id"])}/lock" class="row no-print">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            f'<button type="submit" class="btn btn--primary">{_esc(ui_txt["lock"])}</button>'
            "</form>"
        )

    history_rows = "".join(
        "<tr>"
        f"<td>{_esc(s['id'])}</td>"
        f"<td>{_esc(s['period'])}</td>"
        f"<td>{_esc(s['title'])}</td>"
        f"<td><span class=\"chip {'chip--ok' if (s['is_locked'] and s['is_ir_published']) else 'chip--gold'}\">{_esc(ui_txt['st_locked'] if (s['is_locked'] and s['is_ir_published']) else ui_txt['st_draft'])}</span></td>"
        f"<td>{_esc(s.get('locked_by') or '-')}</td>"
        "</tr>"
        for s in all_snapshots
    ) or f'<tr><td colspan="5">{_esc(ui_txt["hist_empty"])}</td></tr>'

    body = (
        '<div class="stack">'
        f"{toolbar}"
        f"{snap_html}"
        f"{lock_controls}"
        '<section class="card stack">'
        f'<h3 class="card__title">{_esc(ui_txt["hist_title"])}</h3>'
        '<div class="table-wrap"><table class="ir-table"><thead><tr>'
        f"<th>{_esc(ui_txt['col_id'])}</th><th>{_esc(ui_txt['col_period'])}</th><th>{_esc(ui_txt['col_title'])}</th><th>{_esc(ui_txt['col_status'])}</th><th>{_esc(ui_txt['col_by'])}</th>"
        f"</tr></thead><tbody>{history_rows}</tbody></table></div>"
        "</section>"
        "</div>"
    )
    return render_shell(
        title=ui_txt["page_title"],
        active_path="/ir",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
        banner_message=banner_message,
        lang=lang,
    )


def render_messenger_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    connectors: list[dict[str, Any]],
    topics: list[dict[str, Any]],
    identities: list[dict[str, Any]],
    events: list[dict[str, Any]],
    mcp_tools: list[dict[str, Any]],
    audit_chain: dict[str, Any],
    issued_otp: dict[str, Any] | None = None,
    banner_message: str | None = None,
) -> str:
    """Render unified messenger inbox (chat bubbles), official connector sync, OTP binding, and FastMCP view."""
    connector_rows = "".join(
        "<tr>"
        f"<td><strong>{_esc(c['connector_name'])}</strong></td>"
        f"<td><span class=\"chip chip--ok\">{_esc(c['status'])}</span></td>"
        f"<td>{_esc(c.get('cursor_value') or '-')}</td>"
        f"<td>{_esc(c.get('items_synced', 0))}</td>"
        f"<td>{_esc(str(c.get('last_synced_at') or '-')[:19])}</td>"
        "</tr>"
        for c in connectors
    ) or '<tr><td colspan="5">동기화된 커넥터 이력이 없습니다.</td></tr>'

    topic_rows = "".join(
        "<tr>"
        f"<td><code>{_esc(t['topic_id'])}</code></td>"
        f"<td>{_esc(t['topic_name'])}</td>"
        f"<td><span class=\"chip chip--gold\">{_esc(_sens_label(t['max_sensitivity']))}</span></td>"
        f"<td>{_esc(t.get('allowed_entity_id') or '전사')}</td>"
        "</tr>"
        for t in topics
    ) or '<tr><td colspan="4">등록된 잔디 토픽이 없습니다.</td></tr>'

    identity_rows = "".join(
        "<tr>"
        f"<td>{_esc(i['channel'])}</td>"
        f"<td><code>{_esc(i['external_user_id'])}</code></td>"
        f"<td>{_esc(i['user_id'])}</td>"
        f"<td>{_esc(str(i['bound_at'])[:19])}</td>"
        "</tr>"
        for i in identities
    ) or '<tr><td colspan="4">아직 연결된 메신저 계정이 없습니다.</td></tr>'

    chat_cards = "".join(
        '<div class="chat-pair">'
        '<div class="row">'
        f'<span class="chip chip--gold">{_esc(str(e["channel"]).upper())}</span>'
        f'<span class="chip">{_esc(e.get("user_id") or e.get("external_user_id") or "미인증")}</span>'
        f'<span class="chip">{_esc(e["decision_code"])}</span>'
        "</div>"
        f'<div class="chat-bubble chat-bubble--user">{_esc(e["request_text"])}</div>'
        f'<div class="chat-bubble chat-bubble--bot">{_esc(e["response_text"])}</div>'
        "</div>"
        for e in events[:12]
    ) or '<div class="notice-banner"><div>아직 수신된 메신저 대화가 없습니다. 오른쪽 시뮬레이터에서 잔디 명령을 실행해 보세요.</div></div>'

    mcp_rows = "".join(
        "<tr>"
        f"<td><code>{_esc(t['name'])}</code></td>"
        f"<td><span class=\"chip chip--gold\">{_esc(t['required_scope'])}</span></td>"
        f"<td>{_esc(t['description'])}</td>"
        "</tr>"
        for t in mcp_tools
    ) or '<tr><td colspan="3">등록된 MCP 도구가 없습니다.</td></tr>'

    otp_banner = ""
    if issued_otp is not None:
        otp_banner = (
            '<div class="notice-banner">'
            f"<div><strong>1회용 메신저 OTP 발급 완료 ({_esc(issued_otp['channel'])})</strong>: "
            f"<code>{_esc(issued_otp['otp_code'])}</code> "
            f"(만료: {_esc(str(issued_otp['expires_at'])[:19])}) — "
            "잔디에서는 <code>/인증 코드</code>, 카카오 채널에서는 <code>인증 코드</code>를 입력하세요.</div>"
            "</div>"
        )

    chain_badge_cls = "chip chip--ok" if audit_chain.get("valid") else "chip chip--danger"
    chain_text = (
        f"SHA-256 감사 체인 무결성: 정상 ({audit_chain.get('count', 0)}건)"
        if audit_chain.get("valid")
        else f"감사 체인 경고 (broken_id={audit_chain.get('broken_id')})"
    )

    body = (
        '<div class="stack">'
        '<section class="slide-frame stack">'
        '<div class="slide-accent-bar"></div>'
        '<div class="slide-header">'
        '<div>'
        '<div class="eyebrow">OFFICIAL CONNECTORS · TOPIC CEILING · FASTMCP 6 TOOLS</div>'
        '<h1 class="slide-title">메신저 통합 인박스 &amp; 공식 커넥터 콘솔</h1>'
        '<p class="slide-lead">Notion · Figma(수치 불일치 감지) · 다우오피스 · 잔디(방별 권한 상한) · 카카오톡(.txt/비즈채널 OTP) · AI(MCP)를 통합 관리합니다.</p>'
        "</div>"
        f'<span class="{chain_badge_cls}">{_esc(chain_text)}</span>'
        "</div>"
        '<div class="row">'
        '<form method="post" action="/messenger/sync" class="no-print">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<button type="submit" class="btn btn--primary">사내 커넥터 증분 동기화 실행</button>'
        "</form>"
        '<a class="btn btn--gold no-print" href="/collector">부서별 Notion · 텔레그램 웹 수집기 열기 →</a>'
        "</div>"
        '<div class="table-wrap"><table class="ir-table"><thead><tr>'
        "<th>커넥터</th><th>상태</th><th>커서</th><th>최근 동기화</th><th>마지막 실행</th>"
        f"</tr></thead><tbody>{connector_rows}</tbody></table></div>"
        "</section>"
        '<section class="grid-2">'
        '<article class="card stack">'
        '<h3 class="card__title">1회용 메신저 신원 연결 (OTP)</h3>'
        f"{otp_banner}"
        '<form method="post" action="/messenger/otp" class="stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<div class="field"><label for="otp-channel">채널 선택</label>'
        '<select id="otp-channel" name="channel">'
        '<option value="jandi">잔디 (JANDI)</option>'
        '<option value="kakao">카카오 비즈니스 채널 (1:1)</option>'
        "</select></div>"
        '<button type="submit" class="btn btn--gold">6자리 1회용 OTP 발급</button>'
        "</form>"
        '<div class="table-wrap"><table class="ir-table"><thead><tr>'
        "<th>채널</th><th>외부 ID</th><th>내부 계정</th><th>연결 시각</th>"
        f"</tr></thead><tbody>{identity_rows}</tbody></table></div>"
        "</article>"
        '<article class="card stack">'
        '<h3 class="card__title">잔디 토픽 상한(Topic Ceiling) &amp; 명령 체험</h3>'
        '<div class="table-wrap"><table class="ir-table"><thead><tr>'
        "<th>Topic ID</th><th>토픽명</th><th>최대 등급</th><th>법인 제한</th>"
        f"</tr></thead><tbody>{topic_rows}</tbody></table></div>"
        '<form method="post" action="/messenger/jandi-sim" class="stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<div class="field"><label for="sim-topic">대상 토픽</label>'
        '<select id="sim-topic" name="topic_id">'
        '<option value="topic_all_hands">topic_all_hands (전사 방 — 재무 수치 자동 차단)</option>'
        '<option value="topic_gangnam_ops">topic_gangnam_ops (강남점 방 — 강남 KPI 허용)</option>'
        '<option value="topic_exec_board">topic_exec_board (경영진 방 — 승인목록 허용)</option>'
        "</select></div>"
        '<div class="field"><label for="sim-ext">외부 작성자 ID (writerEmail)</label>'
        '<input id="sim-ext" name="external_user_id" type="text" required value="ceo@zeronate.local"></div>'
        '<div class="field"><label for="sim-text">슬래시 명령 (/인증, /찾기, /기록, /요약, /피드백, /승인목록)</label>'
        '<input id="sim-text" name="text" type="text" required placeholder="/요약 KR_TU_GANGNAM"></div>'
        '<button type="submit" class="btn btn--primary">잔디 명령 테스트 실행</button>'
        "</form>"
        "</article>"
        "</section>"
        '<section class="card stack">'
        '<h3 class="card__title">카카오톡 대화 내보내기(.txt) 공식 적재 (비공식 봇 0건)</h3>'
        '<form method="post" action="/messenger/kakao-import" class="stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<div class="field"><label for="kk-file">파일명</label>'
        '<input id="kk-file" name="filename" type="text" required value="kakao_decision_export.txt"></div>'
        '<div class="field"><label for="kk-text">대화 내보내기 본문 (화자 자동 가명화 · 개인정보 자동 마스킹)</label>'
        '<textarea id="kk-text" name="raw_text" rows="3" required>[원장] [오전 9:10] 강남점 5월 비급여 보철 패키지 확정 진행합니다.</textarea></div>'
        '<button type="submit" class="btn">카카오톡 .txt 파싱 및 자료실 적재</button>'
        "</form>"
        "</section>"
        '<section class="card stack">'
        '<h3 class="card__title">통합 메신저 인박스 대화 내역 (개인정보 유출 자동 차단)</h3>'
        f'<div class="chat-feed">{chat_cards}</div>'
        "</section>"
        '<details class="card stack">'
        '<summary class="card__title">AI 클라이언트 연동 규격 (OAuth 2.1 + PKCE 스코프 제한 6대 FastMCP 도구)</summary>'
        '<div class="table-wrap"><table class="ir-table"><thead><tr>'
        "<th>도구명</th><th>필수 Scope</th><th>기능 및 서버 권한 경계</th>"
        f"</tr></thead><tbody>{mcp_rows}</tbody></table></div>"
        "</details>"
        "</div>"
    )
    return render_shell(
        title="메신저·연동",
        active_path="/messenger",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
        banner_message=banner_message,
    )


def _outcome_chip(outcome: str) -> str:
    if outcome == "inserted":
        return '<span class="chip chip--ok">신규 수집</span>'
    if outcome == "updated":
        return '<span class="chip chip--gold">본문 갱신</span>'
    if outcome == "skipped_cross_dept":
        return '<span class="chip chip--danger">타부서 중복 차단</span>'
    if outcome == "skipped_duplicate_content":
        return '<span class="chip chip--danger">동일 본문 차단</span>'
    if outcome == "skipped_security":
        return '<span class="chip chip--danger">보안 키워드 제외</span>'
    return '<span class="chip">변경 없음 (유지)</span>'


def render_collector_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    departments: list[dict[str, Any]],
    collectable_departments: list[dict[str, Any]],
    stats: dict[str, int],
    runs: list[dict[str, Any]],
    active_run: dict[str, Any] | None,
    registry_items: list[dict[str, Any]],
    filter_dept: str | None,
    token_status: dict[str, Any],
    user_notion_connections: list[dict[str, Any]] | None = None,
    telegram_bot_status: dict[str, Any] | None = None,
    telegram_chats: list[dict[str, Any]] | None = None,
    user_telegram_connections: list[dict[str, Any]] | None = None,
    banner_message: str | None = None,
    banner_kind: str = "ok",
) -> str:
    """Render Department-Scoped Zero-Duplicate Notion Web Collector console."""
    dept_options_html = "".join(
        f'<option value="{_esc(d["dept_code"])}">'
        f'{_esc(d["dept_name"])} [{_esc(_sens_label(d["default_sensitivity"]))}]'
        f" — 보유 {int(d.get('doc_count', 0))}건</option>"
        for d in collectable_departments
    ) or '<option value="">수집 가능한 부서 권한 없음</option>'

    api_dept_options = "".join(
        f'<option value="{_esc(d["dept_code"])}">'
        f'{_esc(d["dept_name"])}'
        f' ({_esc(d.get("notion_root_label") or d["notion_root_id"])})</option>'
        for d in collectable_departments
        if d.get("notion_root_id")
    )

    dept_rows = "".join(
        "<tr>"
        f"<td><strong>{_esc(d['dept_name'])}</strong><br><code>{_esc(d['dept_code'])}</code></td>"
        f"<td><span class=\"chip\">{_esc(_sens_label(d['default_sensitivity']))}</span></td>"
        f"<td>{_esc(d.get('default_entity_id') or '전사 공통')}</td>"
        f"<td>{('<code>' + _esc(str(d['notion_root_id'])[:12]) + '...</code> ' + _esc(d.get('notion_root_label') or '')) if d.get('notion_root_id') else '미지정 (.zip/수동)'}</td>"
        f"<td><strong>{int(d.get('doc_count', 0))}건</strong></td>"
        f"<td>{_esc(str(d.get('last_collected_at') or '-')[:19])}</td>"
        f'<td><a class="btn" href="/archive?dept={_esc(d["dept_code"])}">자료실 필터</a></td>'
        "</tr>"
        for d in departments
    )

    tok_badge = (
        f'<span class="chip chip--ok">토큰 연결됨 ({_esc(token_status["source"])}: {_esc(token_status["masked"])})</span>'
        if token_status.get("configured")
        else '<span class="chip chip--gold">토큰 미설정 (현재 .zip/수동 모드 즉시 사용 가능)</span>'
    )

    token_admin_form = ""
    if user.role == Role.SUPER_ADMIN:
        token_admin_form = (
            '<details class="tech-details">'
            "<summary>최고관리자: Read-Only Notion Integration 토큰 로컬 등록/해제</summary>"
            '<p class="slide-lead">토큰은 Git에 절대 포함되지 않는 로컬 보안 설정 폴더(<code>data/config/</code>)에만 저장됩니다. 비우고 저장하면 해제됩니다.</p>'
            '<form method="post" action="/collector/token" class="stack" data-ime-safe="true">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            '<div class="field"><label for="nt-token">Notion Internal Integration Token (Read Content)</label>'
            '<input id="nt-token" name="notion_token" type="password" placeholder="ntn_... 또는 비워서 해제" autocomplete="off"></div>'
            '<div class="row"><button type="submit" class="btn btn--gold">토큰 안전 저장</button></div>'
            "</form></details>"
        )

    user_conns = user_notion_connections or []
    user_conn_opts = "".join(
        f'<option value="{_esc(c["id"])}">'
        f'{_esc(c["connection_label"])} → {_esc(c.get("dept_name") or c["dept_code"] or "부서미지정")}'
        f' ({_esc((c.get("root_resource_label") or c.get("root_resource_id") or "")[:20])})</option>'
        for c in user_conns
    )
    personal_conn_block = (
        '<form method="post" action="/collector/notion-api-sync" class="stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<div class="field"><label for="api-user-conn">내 개인 Notion 연동 선택 (개인 토큰 + 전용 루트)</label>'
        '<select id="api-user-conn" name="connection_id">' + user_conn_opts + "</select></div>"
        '<div class="row">'
        '<button type="submit" class="btn btn--primary">내 연동으로 Notion 수집 실행</button>'
        '<a class="btn" href="/account">개인 연동 추가·관리 →</a>'
        "</div></form>"
        if user_conn_opts
        else (
            '<div class="notice-banner">'
            '<div>아직 내 계정에 등록된 개인 Notion API 연동이 없습니다.</div>'
            '<a class="btn btn--gold" href="/account">+ 내 계정에서 Notion 연동 등록 →</a>'
            "</div>"
        )
    )

    api_sync_card = ""
    if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER):
        api_sync_card = (
            '<article class="card stack">'
            '<div class="feature-card__top">'
            '<h3 class="card__title">2. 공식 Read-Only Notion API 수집</h3>'
            f"{tok_badge}"
            "</div>"
            f"{personal_conn_block}"
            '<details class="tech-details">'
            "<summary>또는 전사 공용 토큰으로 부서 전용 루트 수집 실행</summary>"
            '<p class="slide-lead">부서별로 지정된 전용 Notion 루트 페이지·DB 하위만 읽기 전용(<code>api.notion.com/v1</code>)으로 순회하며, 타 부서에 이미 등록된 문서는 자동 건너뜁니다.</p>'
            '<form method="post" action="/collector/notion-api-sync" class="stack" data-ime-safe="true">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            '<div class="form-grid">'
            '<div class="field"><label for="api-dept">대상 부서 (전용 루트 매핑됨)</label>'
            '<select id="api-dept" name="dept_code">' + (api_dept_options or '<option value="">연결된 루트 없음</option>') + '</select></div>'
            '<div class="field"><label for="api-max">1회 최대 수집 페이지</label>'
            '<input id="api-max" name="max_pages" type="number" min="1" max="100" value="30"></div>'
            "</div>"
            '<div class="row"><button type="submit" class="btn btn--gold">선택 부서 공용 API 수집 실행</button></div>'
            "</form>"
            f"{token_admin_form}"
            "</details>"
            "</article>"
        )
    else:
        api_sync_card = (
            '<article class="card stack">'
            '<h3 class="card__title">2. 내 개인 Notion API 수집</h3>'
            f"{personal_conn_block}"
            "</article>"
        )

    dept_manage_section = ""
    if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER):
        dept_manage_section = (
            '<details class="card stack no-print">'
            '<summary class="card__title">+ 새 부서 추가 또는 전용 Notion 루트 페이지 연결 (1루트 1부서 강제)</summary>'
            '<p class="slide-lead">동일한 Notion 페이지 ID를 두 개 부서에 중복 지정하면 서버가 저장을 차단해 부서 간 중복 수집을 원천 방지합니다.</p>'
            '<form method="post" action="/collector/departments" class="stack" data-ime-safe="true">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            '<div class="form-grid">'
            '<div class="field"><label for="d-code">부서 코드 (영문/숫자/_/-)</label>'
            '<input id="d-code" name="dept_code" type="text" required placeholder="예: japan_global"></div>'
            '<div class="field"><label for="d-name">부서명</label>'
            '<input id="d-name" name="dept_name" type="text" required placeholder="예: 일본 글로벌 사업팀"></div>'
            '<div class="field"><label for="d-domain">도메인</label>'
            '<select id="d-domain" name="domain">'
            '<option value="ops">ops (전사 운영)</option>'
            '<option value="mso">mso (전략·경영)</option>'
            '<option value="dental">dental (진료·지점)</option>'
            '<option value="ir">ir (글로벌 IR)</option>'
            '<option value="confidential">confidential (재무·인사 대외비)</option>'
            "</select></div>"
            '<div class="field"><label for="d-sens">기본 보안 등급</label>'
            '<select id="d-sens" name="default_sensitivity">'
            '<option value="L3_INTERNAL">사내 공유 (L3)</option>'
            '<option value="L2_ENTITY_RESTRICTED">지점·경영 전용 (L2)</option>'
            '<option value="L1_CONFIDENTIAL">대외비 재인증 (L1)</option>'
            "</select></div>"
            '<div class="field"><label for="d-ent">법인/지점 코드 (선택)</label>'
            '<input id="d-ent" name="default_entity_id" type="text" placeholder="예: KR_TU_GANGNAM"></div>'
            '<div class="field"><label for="d-root">전용 Notion 루트 URL 또는 ID (선택)</label>'
            '<input id="d-root" name="notion_root_id" type="text" placeholder="https://www.notion.so/... 또는 32자리 ID"></div>'
            "</div>"
            '<div class="form-grid">'
            '<div class="field"><label for="d-rlabel">루트 별칭</label>'
            '<input id="d-rlabel" name="notion_root_label" type="text" placeholder="예: 도쿄·오사카 상담회 허브"></div>'
            '<div class="field"><label for="d-kw">추가 제외 키워드 (쉼표 구분)</label>'
            '<input id="d-kw" name="exclude_keywords" type="text" placeholder="예: 비밀메모, 급여표"></div>'
            "</div>"
            '<div class="row"><button type="submit" class="btn btn--primary">부서 및 전용 루트 저장</button></div>'
            "</form></details>"
        )

    active_run_box = ""
    if active_run is not None:
        outcome_items = "".join(
            "<tr>"
            f"<td>{_esc(o.get('title', '-'))}</td>"
            f"<td>{_outcome_chip(str(o.get('outcome', '')))}</td>"
            f"<td>{_esc(o.get('owner_dept_name') or o.get('reason') or '-')}</td>"
            f"<td>{('<a class=\"btn\" href=\"/archive/' + _esc(o['archive_item_id']) + '\">열람</a>') if o.get('archive_item_id') else '-'}</td>"
            "</tr>"
            for o in (active_run.get("outcomes") or [])[:40]
        )
        active_run_box = (
            '<section class="card stack">'
            f'<h3 class="card__title">방금 실행된 수집 리포트 · {_esc(active_run["dept_name"])} ({_esc(active_run["id"])})</h3>'
            '<div class="row">'
            f'<span class="chip chip--ok">신규 {active_run["inserted_count"]}건</span>'
            f'<span class="chip chip--gold">갱신 {active_run["updated_count"]}건</span>'
            f'<span class="chip">타부서 중복차단 {active_run["skipped_cross_dept"]}건</span>'
            f'<span class="chip">본문중복 차단 {active_run["skipped_duplicate_content"]}건</span>'
            f'<span class="chip">변경없음 {active_run["skipped_unchanged"]}건</span>'
            f'<span class="chip chip--danger">보안제외 {active_run["skipped_security"]}건</span>'
            "</div>"
            '<div class="table-wrap"><table class="ir-table"><thead><tr>'
            "<th>문서 제목</th><th>처리 결과</th><th>소유 부서 / 사유</th><th>바로가기</th>"
            f"</tr></thead><tbody>{outcome_items}</tbody></table></div>"
            "</section>"
        )

    run_rows = "".join(
        "<tr>"
        f"<td><strong>{_esc(r.get('dept_name') or r['dept_code'])}</strong></td>"
        f"<td><span class=\"chip\">{_esc(r['source_mode'])}</span></td>"
        f"<td>{_esc(r['actor_user_id'])}</td>"
        f"<td>신규 {r['inserted_count']} · 갱신 {r['updated_count']}</td>"
        f"<td>차단 {r['skipped_cross_dept'] + r['skipped_duplicate_content']} · 유지 {r['skipped_unchanged']} · 보안제외 {r['skipped_security']}</td>"
        f"<td>{_esc(str(r['created_at'])[:19])}</td>"
        f'<td><a class="btn" href="/collector?run={_esc(r["id"])}">상세</a></td>'
        "</tr>"
        for r in runs
    ) or '<tr><td colspan="7">아직 수집 실행 이력이 없습니다. 위에서 .zip 파일 또는 페이지 1건을 먼저 수집해 보세요.</td></tr>'

    reg_rows = "".join(
        "<tr>"
        f"<td><span class=\"chip chip--gold\">{_esc(item.get('dept_name') or item['owner_dept_code'])}</span></td>"
        f"<td><a class=\"archive-title-link\" href=\"/archive/{_esc(item['archive_item_id'])}\">{_esc(item['title'])}</a></td>"
        f"<td><code>{_esc(str(item['external_id'])[:14])}</code></td>"
        f"<td>{_esc(_sens_label(item.get('default_sensitivity')))}</td>"
        f"<td>{_esc(str(item['last_collected_at'])[:19])}</td>"
        "</tr>"
        for item in registry_items
    ) or '<tr><td colspan="5">수집 원장에 등록된 문서가 아직 없습니다.</td></tr>'

    dept_filter_links = '<a class="btn' + (" btn--gold" if not filter_dept else " btn--quiet") + '"' + (' aria-current="page"' if not filter_dept else "") + ' href="/collector">전체 부서</a>' + "".join(
        f'<a class="btn{" btn--gold" if filter_dept == d["dept_code"] else " btn--quiet"}"' + (' aria-current="page"' if filter_dept == d["dept_code"] else "") + f' href="/collector?dept={_esc(d["dept_code"])}">{_esc(d["dept_name"])}</a>'
        for d in departments[:6]
    )

    tg_bot_st = telegram_bot_status or {"configured": False, "source": "none", "masked": ""}
    tg_chats = telegram_chats or []
    tg_user_conns = user_telegram_connections or []
    tg_bot_badge = (
        f'<span class="chip chip--ok">전사 봇 토큰 연결됨 ({_esc(tg_bot_st["source"])}: {_esc(tg_bot_st["masked"])})</span>'
        if tg_bot_st.get("configured")
        else '<span class="chip chip--gold">전사 봇 토큰 미설정 (개인 연동·JSON 업로드 즉시 가능)</span>'
    )

    tg_admin_token_form = ""
    if user.role == Role.SUPER_ADMIN:
        tg_admin_token_form = (
            '<details class="tech-details">'
            "<summary>최고관리자: 전사 Telegram Bot API 토큰 등록 / 해제 (@BotFather)</summary>"
            '<p class="slide-lead">토큰은 gitignore되는 로컬 보안 폴더(<code>data/config/telegram_bot.json</code>)에만 보관됩니다. 비우고 저장하면 해제됩니다.</p>'
            '<form method="post" action="/collector/telegram/bot-token" class="stack" data-ime-safe="true">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            '<div class="field"><label for="tg-bot-tok">Telegram Bot Token (@BotFather 발급)</label>'
            '<input id="tg-bot-tok" name="bot_token" type="password" placeholder="123456789:AA... 또는 비워서 해제" autocomplete="off"></div>'
            '<div class="row"><button type="submit" class="btn btn--gold">Telegram Bot 토큰 저장</button></div>'
            "</form></details>"
        )

    tg_conn_opts = "".join(
        f'<option value="{_esc(c["id"])}">'
        f'{_esc(c["connection_label"])} → {_esc(c.get("dept_name") or c.get("dept_code") or "부서미지정")}</option>'
        for c in tg_user_conns
    )
    tg_sync_source_field = ""
    if tg_conn_opts:
        base_opt = (
            '<option value="">전사 공용 Telegram Bot 사용</option>'
            if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER)
            else ""
        )
        tg_sync_source_field = (
            '<div class="field"><label for="tg-sync-conn">사용할 봇 연결</label>'
            '<select id="tg-sync-conn" name="connection_id">'
            + base_opt
            + tg_conn_opts
            + "</select></div>"
        )

    tg_default_dept_field = ""
    if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER):
        tg_default_dept_field = (
            '<div class="field"><label for="tg-def-dept">미매핑 신규 채팅방 자동 연결 부서 (선택)</label>'
            '<select id="tg-def-dept" name="default_dept_code">'
            '<option value="">자동 연결 안 함 (감지 후 아래 표에서 직접 지정)</option>'
            + dept_options_html
            + "</select></div>"
        )

    tg_sync_possible = bool(tg_conn_opts) or (
        user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER)
    )
    tg_live_sync_form = (
        '<form method="post" action="/collector/telegram/sync" class="stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        f"{tg_sync_source_field}"
        f"{tg_default_dept_field}"
        '<div class="row">'
        '<button type="submit" class="btn btn--gold">지금 텔레그램 동기화 실행</button>'
        '<a class="btn" href="/account">개인 텔레그램 봇 등록 →</a>'
        "</div></form>"
        if tg_sync_possible
        else (
            '<div class="notice-banner">'
            '<div>개인 텔레그램 Bot 연동을 먼저 등록하거나, 아래 오른쪽에서 내보내기(.json/.zip)를 올려주세요.</div>'
            '<a class="btn btn--gold" href="/account">+ 내 계정에서 Telegram 봇 등록 →</a>'
            "</div>"
        )
    )

    def _tg_dept_select(cur_code: str) -> str:
        opts = "".join(
            '<option value="'
            + _esc(d["dept_code"])
            + '"'
            + (" selected" if d["dept_code"] == cur_code else "")
            + ">"
            + _esc(d["dept_name"])
            + "</option>"
            for d in collectable_departments
        )
        return '<select name="dept_code" aria-label="매핑 부서 선택">' + opts + "</select>"

    can_bind_tg = user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE, Role.HQ_MANAGER) and bool(collectable_departments)
    tg_chat_rows_list: list[str] = []
    for ch in tg_chats:
        ch_dept = str(ch.get("dept_code") or "")
        dept_badge = (
            f'<span class="chip chip--ok">{_esc(ch.get("dept_name") or ch_dept)}</span>'
            if ch_dept
            else '<span class="chip chip--gold">부서 미지정</span>'
        )
        pseudo_checked = " checked" if int(ch.get("pseudonymize_speakers") or 0) == 1 else ""
        if can_bind_tg:
            bind_cell = (
                '<form method="post" action="/collector/telegram/bind" class="row" data-ime-safe="true">'
                f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
                f'<input type="hidden" name="chat_key" value="{_esc(ch["chat_key"])}">'
                + _tg_dept_select(ch_dept)
                + f'<label class="row"><input type="checkbox" name="pseudonymize_speakers" value="1"{pseudo_checked}> 화자 가명화</label>'
                + '<button type="submit" class="btn btn--gold">부서 매핑·반영</button>'
                + "</form>"
            )
        else:
            bind_cell = '<span class="chip">관리자·본부장 매핑 권한 필요</span>'
        tg_chat_rows_list.append(
            "<tr>"
            f"<td><strong>{_esc(ch['chat_title'])}</strong><br><code>{_esc(ch['chat_key'])}</code></td>"
            f"<td><span class=\"chip\">{_esc(ch['chat_type'])}</span></td>"
            f"<td><strong>{int(ch.get('message_count') or 0):,}건</strong><br>{_esc(str(ch.get('last_message_at') or '-')[:19])}</td>"
            f"<td>{dept_badge}</td>"
            f"<td>{bind_cell}</td>"
            "</tr>"
        )
    tg_chat_rows = "".join(tg_chat_rows_list) or (
        '<tr><td colspan="5">아직 감지된 텔레그램 채팅방이 없습니다. 봇을 팀채팅방에 초대한 뒤 위 동기화 버튼을 눌러 주세요.</td></tr>'
    )

    telegram_collector_section = (
        '<section class="card stack">'
        '<div class="slide-header">'
        '<div>'
        '<div class="eyebrow">OFFICIAL TELEGRAM BOT API &amp; DESKTOP EXPORT · ZERO-DUPLICATE TEAM CHAT</div>'
        '<h2 class="card__title">텔레그램 팀채팅 · 단톡방 공식 수집기 (Bot API + 과거 대화 백필)</h2>'
        '<p class="slide-lead">BotFather 공식 봇(<code>api.telegram.org</code>)으로 팀채팅방·토픽 대화를 날짜별 마크다운으로 중복 없이 수집하고, Telegram Desktop 내보내기(<code>result.json</code>/<code>.zip</code>)로 과거 이력까지 동일 ID로 합칩니다.</p>'
        "</div>"
        f"{tg_bot_badge}"
        "</div>"
        '<details class="tech-details">'
        "<summary>3단계 팀채팅 연결 가이드 (@BotFather → Privacy Disable → 방 초대)</summary>"
        '<p class="slide-lead">1) 텔레그램 <strong>@BotFather</strong>에서 <code>/newbot</code> 실행 후 <code>/setprivacy</code> → <strong>Disable</strong> 설정(단체방 전체 대화 수신 허용).<br>'
        '2) 팀채팅방(일반 그룹·슈퍼그룹·토픽 방)에 봇을 멤버로 초대하고 토큰을 등록한 뒤 <strong>지금 텔레그램 동기화 실행</strong>을 누르세요.<br>'
        '3) 봇 초대 이전 과거 대화는 Telegram Desktop 채팅방 우측 상단 <code>⋮ → 대화 내보내기(JSON)</code> 파일(<code>result.json</code> 또는 <code>.zip</code>)을 오른쪽 카드에서 올리면 <code>message_id</code> 기준으로 중복 없이 병합됩니다.</p>'
        "</details>"
        '<div class="grid-2">'
        '<article class="card stack">'
        '<h3 class="card__title">1. 실시간 Bot API 팀채팅 동기화</h3>'
        f"{tg_live_sync_form}"
        f"{tg_admin_token_form}"
        "</article>"
        '<article class="card stack">'
        '<h3 class="card__title">2. 과거 대화 백필 (Desktop JSON / ZIP 업로드)</h3>'
        '<form method="post" action="/collector/telegram/upload-export" enctype="multipart/form-data" class="stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<div class="field"><label for="tg-exp-dept">소속 수집 부서</label>'
        '<select id="tg-exp-dept" name="dept_code">' + dept_options_html + "</select></div>"
        '<div class="field"><label for="tg-exp-file">Telegram Export 파일 (<code>result.json</code> 또는 <code>.zip</code>, 최대 25MB)</label>'
        '<input id="tg-exp-file" name="telegram_export" type="file" accept=".json,.zip" required></div>'
        '<label class="row"><input type="checkbox" name="pseudonymize_speakers" value="1"> 화자 이름까지 <code>pt_xxxx</code>로 가명화 (기본: 팀원 이름 유지 · PHI만 자동 마스킹)</label>'
        '<div class="row"><button type="submit" class="btn btn--gold">텔레그램 내보내기 중복검사 수집</button></div>'
        "</form>"
        "</article>"
        "</div>"
        '<div class="stack">'
        '<h3 class="card__title">감지된 텔레그램 팀채팅방 · 부서 매핑 원장 (1 채팅방 = 1 전담 부서)</h3>'
        '<div class="table-wrap"><table class="ir-table"><thead><tr>'
        "<th>채팅방 / Chat Key</th><th>유형</th><th>메시지 · 최근 시각</th><th>매핑 부서</th><th>부서 지정 및 아카이빙 반영</th>"
        f"</tr></thead><tbody>{tg_chat_rows}</tbody></table></div>"
        "</div>"
        "</section>"
    )

    body = (
        '<div class="stack">'
        '<section class="slide-frame stack">'
        '<div class="slide-accent-bar"></div>'
        '<div class="slide-header">'
        '<div>'
        '<div class="eyebrow">DEPARTMENT-SCOPED ZERO-DUPLICATE COLLECTOR · BRONZE TO VAULT</div>'
        '<h1 class="slide-title">부서별 중복 방지 Notion 웹 수집기</h1>'
        '<p class="slide-lead">각 부서가 자신의 Notion 내보내기(.zip/.md/.csv)나 전용 페이지 트리를 직접 수집하면, 전역 원장(Canonical ID + 본문 해시)으로 타 부서 중복·개인정보(PHI)·계정/비밀번호 문서를 자동 차단합니다.</p>'
        "</div>"
        '<span class="slide-badge">전역 중복 0% 보장</span>'
        "</div>"
        '<div class="grid-4">'
        f'<div class="kpi-tile"><div class="kpi-tile__label">운영 부서</div><div class="kpi-tile__value">{int(stats["department_count"]):,}개</div><div class="kpi-tile__sub">1 Notion 루트 = 1 전담 부서</div></div>'
        f'<div class="kpi-tile"><div class="kpi-tile__label">고유 아카이빙 문서</div><div class="kpi-tile__value">{int(stats["unique_doc_count"]):,}건</div><div class="kpi-tile__sub">개인정보 PHI 100% 마스킹</div></div>'
        f'<div class="kpi-tile"><div class="kpi-tile__label">누적 중복 차단</div><div class="kpi-tile__value">{int(stats["dedup_blocked_count"]):,}건</div><div class="kpi-tile__sub">타부서·본문동일·미변경 스킵</div></div>'
        f'<div class="kpi-tile"><div class="kpi-tile__label">보안 키워드 제외</div><div class="kpi-tile__value">{int(stats["security_excluded_count"]):,}건</div><div class="kpi-tile__sub">계정·비밀번호 자동 격리</div></div>'
        "</div>"
        "</section>"
        f"{active_run_box}"
        '<section class="grid-2">'
        '<article class="card stack">'
        '<h3 class="card__title">1. 부서별 Notion 내보내기(.zip / .md / .csv) 직접 업로드</h3>'
        '<p class="slide-lead">Notion 페이지 우측 상단 <strong>⋯ → 내보내기 → Markdown &amp; CSV (하위 페이지 포함)</strong>로 받은 <code>.zip</code>을 부서 선택 후 바로 올리세요. 32자리 ID를 자동 추출해 타 부서와 중복되는 페이지는 건너뜁니다.</p>'
        '<form method="post" action="/collector/upload-zip" enctype="multipart/form-data" class="stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<div class="field"><label for="up-dept">소속 수집 부서</label>'
        '<select id="up-dept" name="dept_code">' + dept_options_html + "</select></div>"
        '<div class="field"><label for="up-zip">Notion Export 파일 (.zip / .md / .txt / .csv, 최대 25MB)</label>'
        '<input id="up-zip" name="archive_file" type="file" accept=".zip,.md,.markdown,.txt,.csv" required></div>'
        '<div class="row"><button type="submit" class="btn btn--primary">부서 지정 중복검사 수집 실행</button></div>'
        "</form>"
        "</article>"
        f"{api_sync_card}"
        "</section>"
        f"{telegram_collector_section}"
        '<details class="card stack no-print">'
        '<summary class="card__title">+ 단일 Notion 페이지 URL·본문 즉시 수집 (빠른 테스트 &amp; 수동 등록)</summary>'
        '<form method="post" action="/collector/manual" class="stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<div class="form-grid">'
        '<div class="field"><label for="man-dept">소속 수집 부서</label>'
        '<select id="man-dept" name="dept_code">' + dept_options_html + "</select></div>"
        '<div class="field"><label for="man-title">문서 제목</label>'
        '<input id="man-title" name="title" type="text" required placeholder="예: 전략기획본부 — 제로네이트 PL 사업 구조"></div>'
        '<div class="field"><label for="man-url">Notion 페이지 URL 또는 32자리 ID (중복 판별 키)</label>'
        '<input id="man-url" name="notion_url" type="text" placeholder="https://www.notion.so/... (선택)"></div>'
        "</div>"
        '<div class="field"><label for="man-body">페이지 본문</label>'
        '<textarea id="man-body" name="body" rows="4" required placeholder="수집할 Notion 본문을 붙여넣으세요. 전화번호/이메일 등 개인정보는 저장 전 자동 마스킹됩니다."></textarea></div>'
        '<div class="row"><button type="submit" class="btn btn--gold">중복 검사 후 부서 원장에 수집</button></div>'
        "</form></details>"
        f"{dept_manage_section}"
        '<section class="card stack">'
        '<h3 class="card__title">부서별 전용 Notion 루트 매핑 &amp; 보유 현황</h3>'
        '<div class="table-wrap"><table class="ir-table"><thead><tr>'
        "<th>부서 / 코드</th><th>보안 등급</th><th>법인 범위</th><th>전용 Notion 루트</th><th>고유 문서</th><th>최근 수집</th><th>자료실</th>"
        f"</tr></thead><tbody>{dept_rows}</tbody></table></div>"
        "</section>"
        '<section class="card stack">'
        '<h3 class="card__title">최근 수집 실행 리포트</h3>'
        '<div class="table-wrap"><table class="ir-table"><thead><tr>'
        "<th>부서</th><th>방식</th><th>실행자</th><th>적재 결과</th><th>중복/보안 차단 내역</th><th>실행 시각</th><th>리포트</th>"
        f"</tr></thead><tbody>{run_rows}</tbody></table></div>"
        "</section>"
        '<section class="card stack">'
        '<div class="slide-header">'
        '<h3 class="card__title">부서별 고유 수집 원장 (Canonical Registry)</h3>'
        f'<div class="row">{dept_filter_links}</div>'
        "</div>"
        '<div class="table-wrap"><table class="ir-table"><thead><tr>'
        "<th>소유 부서</th><th>문서 제목</th><th>고유 ID</th><th>보안 등급</th><th>최근 수집 시각</th>"
        f"</tr></thead><tbody>{reg_rows}</tbody></table></div>"
        "</section>"
        "</div>"
    )
    return render_shell(
        title="부서별 자료 수집기",
        active_path="/collector",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
        banner_message=banner_message,
        banner_kind=banner_kind,
    )


def _render_settings_sidebar(
    *,
    user: UserPrincipal,
    display_name: str,
    dept_label: str,
    active_section: str,
    connected_service_count: int = 0,
    user_count: int | None = None,
    use_tabs: bool = False,
) -> str:
    """Render shared Notion/Linear-style left settings sidebar for /account and /users."""
    is_internal = user.role not in (Role.INVESTOR, Role.EXTERNAL_PARTNER)
    initials = (_esc(display_name.strip()[:2]) or _esc(user.user_id[:2])).upper()

    def _nav_btn(tab_id: str, label: str, href: str, badge_txt: str = "") -> str:
        is_active = active_section == tab_id
        badge_html = f'<span class="chip">{_esc(badge_txt)}</span>' if badge_txt else ""
        if use_tabs:
            sel = "true" if is_active else "false"
            return (
                f'<button type="button" class="settings-nav-item" data-tab-target="{_esc(tab_id)}" aria-selected="{sel}">'
                f'<span>{_esc(label)}</span>{badge_html}</button>'
            )
        cur = ' aria-current="page"' if is_active else ""
        return (
            f'<a class="settings-nav-item" href="{_esc(href)}"{cur}>'
            f'<span>{_esc(label)}</span>{badge_html}</a>'
        )

    personal_items = ""
    if is_internal:
        personal_items += _nav_btn("hub", "연결된 앱 · 수집", "/account?tab=hub", f"{connected_service_count}개" if connected_service_count else "")
    personal_items += _nav_btn("profile", "프로필 · 소속 부서", "/account?tab=profile")
    personal_items += _nav_btn("security", "비밀번호 · 2차 보안", "/account?tab=security")

    admin_items = ""
    if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE):
        u_cur = ' aria-current="page"' if active_section == "users" else ""
        u_badge = f'<span class="chip">{user_count}명</span>' if user_count is not None else ""
        admin_items += (
            f'<a class="settings-nav-item" href="/users"{u_cur}>'
            f"<span>팀 멤버 · 연동 현황</span>{u_badge}</a>"
        )
    if is_internal:
        admin_items += '<a class="settings-nav-item" href="/collector"><span>부서별 웹 수집기</span><span>→</span></a>'

    workspace_group = (
        '<div class="settings-nav-group">'
        '<div class="settings-nav-heading">워크스페이스</div>'
        f"{admin_items}"
        "</div>"
        if admin_items
        else ""
    )

    return (
        '<aside class="settings-sidebar">'
        '<div class="settings-profile">'
        f'<span class="settings-avatar">{initials}</span>'
        '<div>'
        f'<div class="card__title">{_esc(display_name)}</div>'
        f'<div class="dir-table-meta">{_esc(user.user_id)} · {_esc(dept_label)} · {_esc(user.role.value)}</div>'
        "</div>"
        "</div>"
        '<div class="settings-nav-group">'
        '<div class="settings-nav-heading">내 설정</div>'
        f"{personal_items}"
        "</div>"
        f"{workspace_group}"
        "</aside>"
    )


def render_account_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    profile: dict[str, Any],
    departments: list[dict[str, Any]],
    connections: list[dict[str, Any]],
    oauth_app_status: dict[str, Any] | None = None,
    totp_setup: dict[str, str] | None = None,
    active_tab: str = "hub",
    banner_message: str | None = None,
    banner_kind: str = "ok",
) -> str:
    """Render Concept A (Notion/Linear minimal workspace settings + right slide-over drawers)."""
    is_internal = user.role not in (Role.INVESTOR, Role.EXTERNAL_PARTNER)
    cur_dept = str(profile.get("dept_code") or "")
    cur_dept_name = next((d["dept_name"] for d in departments if d["dept_code"] == cur_dept), "")
    dept_display = cur_dept_name or cur_dept or "부서 미지정"

    resolved_tab = active_tab if active_tab in ("hub", "profile", "security") else "hub"
    if not is_internal and resolved_tab == "hub":
        resolved_tab = "profile"

    dept_opts = '<option value="">미지정</option>' + "".join(
        f'<option value="{_esc(d["dept_code"])}"{" selected" if d["dept_code"] == cur_dept else ""}>'
        f'{_esc(d["dept_name"])} ({_esc(_sens_label(d["default_sensitivity"]))})</option>'
        for d in departments
    )

    provider_specs: tuple[tuple[str, str, str, str], ...] = (
        ("notion", "N", "Notion", "문서·DB 트리 자동 수집 (OAuth / API 토큰)"),
        ("telegram", "TG", "텔레그램 팀채팅", "공식 Bot API 실시간 수집 · 대화 타임라인"),
        ("figma", "FG", "Figma", "디자인 시안·KPI 스펙 변경 감지"),
        ("daou", "DO", "다우오피스", "결재·공지·업무메일 아카이빙"),
        ("jandi", "JD", "잔디 (JANDI)", "토픽별 웹훅 연동 및 보안 상한"),
        ("kakao", "KK", "카카오톡 채널", "비즈채널 1:1 OTP 조회 연동"),
    )

    conns_by_provider: dict[str, list[dict[str, Any]]] = {p[0]: [] for p in provider_specs}
    for conn_item in connections:
        pk = str(conn_item.get("provider") or "").lower()
        if pk in conns_by_provider:
            conns_by_provider[pk].append(conn_item)

    connected_service_count = sum(1 for lst in conns_by_provider.values() if lst)
    settings_rows_html: list[str] = []
    manage_drawers_html: list[str] = []
    wizard_modal_html = ""
    oauth_admin_details = ""

    if is_internal:
        conn_dept_opts = "".join(
            f'<option value="{_esc(d["dept_code"])}"{" selected" if d["dept_code"] == cur_dept else ""}>'
            f'{_esc(d["dept_name"])} [{_esc(_sens_label(d["default_sensitivity"]))}]</option>'
            for d in departments
        )
        oa_st = oauth_app_status or {
            "configured": False,
            "client_id": "",
            "redirect_uri": "http://localhost:8787/account/oauth/notion/callback",
            "masked_secret": "",
        }
        oa_configured = bool(oa_st.get("configured"))

        for prov_key, monogram, label, desc in provider_specs:
            p_conns = conns_by_provider.get(prov_key, [])
            is_connected = len(p_conns) > 0

            if is_connected:
                latest = p_conns[0]
                hint_txt = latest.get("account_hint") or latest.get("connection_label") or ""
                dept_txt = latest.get("dept_name") or latest.get("dept_code") or "부서 미지정"
                sync_txt = str(latest.get("last_synced_at") or latest.get("last_tested_at") or "연결됨")[:16]
                subline = f"{_esc(hint_txt)} → {_esc(dept_txt)} · {_esc(sync_txt)}"
                status_html = f'<span class="status-dot--on">● 연결됨{f" ({len(p_conns)}건)" if len(p_conns) > 1 else ""}</span>'
                icon_cls = "svc-icon"
                row_card_cls = "settings-row"

                if prov_key in ("notion", "telegram"):
                    quick_btn = (
                        f'<form method="post" action="/account/connections/{_esc(latest["id"])}/collect">'
                        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
                        '<button type="submit" class="btn btn--primary">수집 실행</button></form>'
                    )
                else:
                    quick_btn = (
                        f'<form method="post" action="/account/connections/{_esc(latest["id"])}/test">'
                        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
                        '<button type="submit" class="btn">테스트</button></form>'
                    )
                right_actions = (
                    f"{quick_btn}"
                    f'<button type="button" class="btn" data-dialog-open="manage-drawer-{_esc(prov_key)}">설정</button>'
                )

                conn_items_html: list[str] = []
                for c in p_conns:
                    masked_tok = (c.get("config") or {}).get("masked_secret") or "토큰 미입력"
                    c_time = str(c.get("last_synced_at") or c.get("last_tested_at") or "-")[:19]
                    err_html = (
                        f'<div class="dir-table-meta"><span class="chip chip--danger">{_esc(str(c["last_error"])[:60])}</span></div>'
                        if c.get("last_error")
                        else ""
                    )
                    conn_items_html.append(
                        '<div class="drawer-conn-item">'
                        '<div class="slide-header">'
                        '<div>'
                        f'<strong>{_esc(c["connection_label"])}</strong>'
                        f'<div class="dir-table-meta">{_esc(c.get("account_hint") or "계정 메모 없음")} · {_esc(c.get("dept_name") or c.get("dept_code") or "-")}</div>'
                        "</div>"
                        f'<span class="chip">{_esc(masked_tok)}</span>'
                        "</div>"
                        f'<div class="dir-table-meta">최근 확인·수집: {_esc(c_time)}</div>'
                        f"{err_html}"
                        '<div class="row">'
                        f'<form method="post" action="/account/connections/{_esc(c["id"])}/test">'
                        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
                        '<button type="submit" class="btn">연결 테스트</button></form>'
                        f'<form method="post" action="/account/connections/{_esc(c["id"])}/collect">'
                        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
                        '<button type="submit" class="btn btn--primary">지금 수집</button></form>'
                        f'<form method="post" action="/account/connections/{_esc(c["id"])}/delete">'
                        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
                        '<button type="submit" class="btn">삭제</button></form>'
                        "</div></div>"
                    )

                manage_drawers_html.append(
                    f'<dialog class="moa-drawer" id="manage-drawer-{_esc(prov_key)}" aria-labelledby="md-{_esc(prov_key)}-title">'
                    '<div class="stack">'
                    '<div class="wiz-head">'
                    '<div>'
                    '<div class="eyebrow">CONNECTION SETTINGS</div>'
                    f'<h2 id="md-{_esc(prov_key)}-title" class="card__title">{_esc(label)} 연결 설정 ({len(p_conns)}건)</h2>'
                    "</div>"
                    '<button type="button" class="btn" data-dialog-close="true">닫기</button>'
                    "</div>"
                    '<p class="slide-lead">보관된 토큰은 gitignore된 로컬 보안 경로에만 격리 저장됩니다.</p>'
                    f"{''.join(conn_items_html)}"
                    '<div class="row">'
                    f'<button type="button" class="btn btn--gold" data-wizard-open="true" data-wizard-provider="{_esc(prov_key)}">+ {_esc(label)} 추가 연결</button>'
                    "</div></div></dialog>"
                )
            else:
                subline = _esc(desc)
                status_html = '<span class="status-dot--off">미연동</span>'
                icon_cls = "svc-icon"
                row_card_cls = "settings-row"
                right_actions = (
                    f'<button type="button" class="btn btn--quiet" data-wizard-open="true" data-wizard-provider="{_esc(prov_key)}">연결하기 →</button>'
                )

            badge_cls = "svc-card--connected" if is_connected else ""
            settings_rows_html.append(
                f'<div class="{row_card_cls} {badge_cls}">'
                '<div class="settings-row__left">'
                f'<span class="{icon_cls}">{_esc(monogram)}</span>'
                '<div class="settings-row__meta">'
                '<div class="settings-row__title">'
                f'<span>{_esc(label)}</span>'
                f"{status_html}"
                "</div>"
                f'<div class="dir-table-meta">{subline}</div>'
                "</div></div>"
                f'<div class="settings-row__right">{right_actions}</div>'
                "</div>"
            )

        if user.role == Role.SUPER_ADMIN:
            open_attr = "" if oa_configured else " open"
            oa_badge = (
                f'<span class="chip chip--ok">준비됨 ({_esc(str(oa_st.get("client_id", ""))[:12])}...)</span>'
                if oa_configured
                else '<span class="chip chip--gold">OAuth 앱 미등록</span>'
            )
            oauth_admin_details = (
                f'<details class="tech-details"{open_attr}>'
                f"<summary>최고관리자: Notion OAuth 앱(Client ID · Secret) 설정 {oa_badge}</summary>"
                '<p class="slide-lead">Notion 개발자 연결 화면의 <strong>클라이언트 ID</strong>와 <strong>클라이언트 시크릿</strong>을 저장하면 전 직원이 원클릭 OAuth를 사용할 수 있습니다.</p>'
                '<form method="post" action="/account/oauth/notion/app" class="stack" data-ime-safe="true">'
                f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
                '<div class="form-grid">'
                '<div class="field"><label for="oa-cid">클라이언트 ID (Client ID)</label>'
                f'<input id="oa-cid" name="client_id" type="text" required value="{_esc(oa_st.get("client_id") or "")}" placeholder="예: 438d872b-..."></div>'
                '<div class="field"><label for="oa-csec">클라이언트 시크릿 (Client Secret)</label>'
                f'<input id="oa-csec" name="client_secret" type="password" required placeholder="{_esc(oa_st.get("masked_secret") or "secret_...")}" autocomplete="off"></div>'
                '<div class="field"><label for="oa-redir">리디렉션 URI</label>'
                f'<input id="oa-redir" name="redirect_uri" type="url" required value="{_esc(oa_st.get("redirect_uri") or "http://localhost:8787/account/oauth/notion/callback")}"></div>'
                "</div>"
                '<div class="row"><button type="submit" class="btn btn--gold">OAuth 앱 설정 저장</button></div>'
                "</form></details>"
            )

        notion_oauth_btn = (
            '<button type="button" class="wiz-method-btn" data-wiz-method="oauth">'
            '<span class="svc-icon">OA</span>'
            '<div class="wiz-provider-btn__text">'
            '<strong>Notion 계정 원클릭 연결 (추천)</strong>'
            '<span class="wiz-provider-btn__sub">브라우저 로그인만으로 권한 페이지 즉시 연결</span>'
            "</div></button>"
            if oa_configured
            else (
                '<button type="button" class="wiz-method-btn" disabled>'
                '<span class="svc-icon">OA</span>'
                '<div class="wiz-provider-btn__text">'
                '<strong>Notion OAuth (관리자 앱 등록 필요)</strong>'
                '<span class="wiz-provider-btn__sub">하단 관리자 설정 저장 후 활성화</span>'
                "</div></button>"
            )
        )

        notion_oauth_form = (
            '<form method="post" action="/account/oauth/notion/start" class="stack" data-ime-safe="true" data-wiz-form="notion-oauth" hidden>'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            '<h3 class="card__title">3단계. Notion OAuth 원클릭 연결</h3>'
            '<div class="field"><label for="oas-label">연동 별칭</label>'
            '<input id="oas-label" name="connection_label" type="text" required placeholder="예: 전략기획실_티유게더 OAuth"></div>'
            '<div class="field"><label for="oas-dept">수집 적재 부서</label>'
            '<select id="oas-dept" name="dept_code">' + conn_dept_opts + "</select></div>"
            '<details class="tech-details">'
            "<summary>선택 옵션 (특정 루트 페이지 ID · 1회 최대 페이지 수)</summary>"
            '<div class="stack">'
            '<div class="field"><label for="oas-root">특정 루트 페이지 ID/URL (비우면 승인 페이지 전체)</label>'
            '<input id="oas-root" name="root_resource_id" type="text" placeholder="선택 입력"></div>'
            '<div class="field"><label for="oas-max">1회 최대 페이지</label>'
            '<input id="oas-max" name="max_pages" type="number" min="1" max="100" value="30"></div>'
            "</div></details>"
            '<div class="row">'
            '<button type="button" class="btn" data-wiz-go="2">← 이전</button>'
            '<button type="submit" class="btn btn--primary">Notion 계정으로 원클릭 연결 →</button>'
            "</div></form>"
            if oa_configured
            else ""
        )

        wizard_provider_btns = "".join(
            f'<button type="button" class="wiz-provider-btn" data-wiz-select-provider="{_esc(pk)}">'
            f'<span class="svc-icon">{_esc(mono)}</span>'
            f'<div class="wiz-provider-btn__text"><strong>{_esc(lbl)}</strong>'
            f'<span class="wiz-provider-btn__sub">{_esc(dsc)}</span></div>'
            "</button>"
            for pk, mono, lbl, dsc in provider_specs
        )

        wizard_prov_select_opts = (
            '<option value="notion">Notion (Read-Only API)</option>'
            '<option value="telegram">텔레그램 팀채팅 Bot (공식 Bot API)</option>'
            '<option value="figma">Figma</option>'
            '<option value="daou">다우오피스</option>'
            '<option value="jandi">잔디 (JANDI)</option>'
            '<option value="kakao">카카오톡 채널</option>'
        )

        wizard_modal_html = (
            '<dialog class="moa-drawer" id="connect-wizard-dialog" aria-labelledby="wiz-title">'
            '<div class="stack">'
            '<div class="wiz-head">'
            '<div>'
            '<div class="eyebrow">STEP-BY-STEP CONNECTOR</div>'
            '<h2 id="wiz-title" class="card__title">새 서비스 단계별 연결</h2>'
            "</div>"
            '<button type="button" class="btn" data-dialog-close="true">닫기</button>'
            "</div>"
            '<div class="wiz-steps">'
            '<div class="wiz-step" data-step="1" data-state="active">1. 서비스</div>'
            '<div class="wiz-step" data-step="2" data-state="pending">2. 준비</div>'
            '<div class="wiz-step" data-step="3" data-state="pending">3. 입력</div>'
            "</div>"
            '<div class="stack" data-wiz-panel="1">'
            '<p class="slide-lead">연결할 서비스를 선택하면 준비 가이드를 순서대로 안내합니다.</p>'
            f'<div class="stack">{wizard_provider_btns}</div>'
            "</div>"
            '<div class="stack" data-wiz-panel="2" hidden>'
            '<div class="stack" data-wiz-guide="notion">'
            '<h3 class="card__title">Notion 연결 방식 선택</h3>'
            '<p class="slide-lead">워크스페이스 소유자 권한 없이 OAuth로 바로 연결하거나 개인 토큰을 입력하세요.</p>'
            '<div class="stack">'
            f"{notion_oauth_btn}"
            '<button type="button" class="wiz-method-btn" data-wiz-method="token">'
            '<span class="svc-icon">TK</span>'
            '<div class="wiz-provider-btn__text">'
            '<strong>개인 API 토큰 직접 입력</strong>'
            '<span class="wiz-provider-btn__sub">ntn_... 내부 통합 토큰이 있을 때 사용</span>'
            "</div></button>"
            "</div>"
            '<div class="row"><button type="button" class="btn" data-wiz-go="1">← 서비스 다시 선택</button></div>'
            "</div>"
            '<div class="stack" data-wiz-guide="telegram" hidden>'
            '<div class="wiz-guide-box">'
            '<h3 class="card__title">텔레그램 팀채팅 연결 3단계</h3>'
            '<ol class="wiz-guide-list">'
            '<li>텔레그램 <strong>@BotFather</strong>에서 <code>/newbot</code>으로 봇을 만들고 토큰을 복사합니다.</li>'
            '<li><code>/setprivacy</code> → <strong>Disable</strong>로 바꿔 단체방 대화 읽기를 허용합니다.</li>'
            '<li>수집할 팀채팅방·토픽에 봇을 초대한 뒤 다음 단계에 토큰을 입력하세요.</li>'
            "</ol></div>"
            '<div class="row">'
            '<button type="button" class="btn" data-wiz-go="1">← 이전</button>'
            '<button type="button" class="btn btn--primary" data-wiz-go="3">다음: Bot 토큰 입력 →</button>'
            "</div></div>"
            '<div class="stack" data-wiz-guide="figma" hidden>'
            '<div class="wiz-guide-box">'
            '<h3 class="card__title">Figma 연동 준비</h3>'
            '<ol class="wiz-guide-list">'
            '<li>Figma 계정 설정 → <strong>Personal access tokens</strong>에서 읽기 전용 토큰을 발급받습니다.</li>'
            '<li>연동할 파일 키(선택)와 적재 부서를 다음 단계에서 지정합니다.</li>'
            "</ol></div>"
            '<div class="row">'
            '<button type="button" class="btn" data-wiz-go="1">← 이전</button>'
            '<button type="button" class="btn btn--primary" data-wiz-go="3">다음: 정보 입력 →</button>'
            "</div></div>"
            '<div class="stack" data-wiz-guide="daou" hidden>'
            '<div class="wiz-guide-box">'
            '<h3 class="card__title">다우오피스 연동 준비</h3>'
            '<ol class="wiz-guide-list">'
            '<li>다우오피스 연동 토큰을 준비한 뒤 다음 단계에서 부서와 함께 입력하세요.</li>'
            "</ol></div>"
            '<div class="row">'
            '<button type="button" class="btn" data-wiz-go="1">← 이전</button>'
            '<button type="button" class="btn btn--primary" data-wiz-go="3">다음: 정보 입력 →</button>'
            "</div></div>"
            '<div class="stack" data-wiz-guide="jandi" hidden>'
            '<div class="wiz-guide-box">'
            '<h3 class="card__title">잔디 (JANDI) 연동 준비</h3>'
            '<ol class="wiz-guide-list">'
            '<li>잔디 커넥트 Webhook 토큰과 대상 토픽 ID를 준비하세요.</li>'
            "</ol></div>"
            '<div class="row">'
            '<button type="button" class="btn" data-wiz-go="1">← 이전</button>'
            '<button type="button" class="btn btn--primary" data-wiz-go="3">다음: 정보 입력 →</button>'
            "</div></div>"
            '<div class="stack" data-wiz-guide="kakao" hidden>'
            '<div class="wiz-guide-box">'
            '<h3 class="card__title">카카오톡 채널(1:1 조회) 연동 준비</h3>'
            '<ol class="wiz-guide-list">'
            '<li>카카오 비즈니스 채널 스킬 키를 입력하면 1:1 OTP 검색·요약이 연결됩니다.</li>'
            '<li>팀채팅방 실시간 아카이빙은 <strong>텔레그램 팀채팅</strong> 연결을 권장합니다.</li>'
            "</ol></div>"
            '<div class="row">'
            '<button type="button" class="btn" data-wiz-go="1">← 이전</button>'
            '<button type="button" class="btn btn--primary" data-wiz-go="3">다음: 정보 입력 →</button>'
            "</div></div>"
            "</div>"
            '<div class="stack" data-wiz-panel="3" hidden>'
            f"{notion_oauth_form}"
            '<form method="post" action="/account/connections" class="stack" data-ime-safe="true" data-wiz-form="token">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            '<h3 id="wiz-step3-title" class="card__title">3단계. 연결 정보 입력</h3>'
            '<div class="field"><label for="uc-prov">연동 서비스</label>'
            '<select id="uc-prov" name="provider">' + wizard_prov_select_opts + "</select></div>"
            '<div class="field"><label for="uc-label">연동 이름 (별칭)</label>'
            '<input id="uc-label" name="connection_label" type="text" required placeholder="예: 이창권 — 전략기획 Notion"></div>'
            '<div class="field"><label for="uc-dept">수집 적재 부서</label>'
            '<select id="uc-dept" name="dept_code">' + conn_dept_opts + "</select></div>"
            '<div class="field"><label id="uc-secret-label" for="uc-secret">개인 API 토큰 / Bot Token (내 저장소에만 격리 보관)</label>'
            '<input id="uc-secret" name="secret_value" type="password" placeholder="토큰 입력" autocomplete="off"></div>'
            '<details class="tech-details">'
            "<summary>선택 옵션 (루트 ID / Chat ID · 계정 메모 · 최대 건수)</summary>"
            '<div class="stack">'
            '<div class="field"><label id="uc-root-label" for="uc-root">수집 시작 Notion 페이지·DB URL/ID (또는 텔레그램 Chat ID)</label>'
            '<input id="uc-root" name="root_resource_id" type="text" placeholder="선택 입력"></div>'
            '<div class="field"><label for="uc-rlabel">루트 · 채팅방 설명</label>'
            '<input id="uc-rlabel" name="root_resource_label" type="text" placeholder="예: 전략기획본부 루트 또는 팀채팅방"></div>'
            '<div class="field"><label for="uc-hint">연결 계정 / 이메일 메모</label>'
            '<input id="uc-hint" name="account_hint" type="text" placeholder="예: pkdkak@tugether.ai"></div>'
            '<div class="field" data-wiz-max-wrap="true"><label for="uc-max">1회 최대 페이지</label>'
            '<input id="uc-max" name="max_pages" type="number" min="1" max="100" value="30"></div>'
            "</div></details>"
            '<div class="row">'
            '<button type="button" class="btn" data-wiz-go="2">← 이전</button>'
            '<button type="submit" class="btn btn--primary">연동 저장하기</button>'
            "</div></form>"
            "</div>"
            "</div></dialog>"
        )

    totp_box = ""
    if totp_setup is not None:
        totp_box = (
            '<div class="notice-banner">'
            f"<div><strong>TOTP 2차 인증 시크릿 발급 완료</strong> — 인증앱에 등록하세요:<br>"
            f"Secret: <code>{_esc(totp_setup['secret_b32'])}</code><br>"
            f"URI: <code>{_esc(totp_setup['otpauth_uri'])}</code></div>"
            "</div>"
        )

    sidebar_html = _render_settings_sidebar(
        user=user,
        display_name=display_name,
        dept_label=dept_display,
        active_section=resolved_tab,
        connected_service_count=connected_service_count,
        use_tabs=True,
    )

    hub_hidden = "" if resolved_tab == "hub" else " hidden"
    prof_hidden = "" if resolved_tab == "profile" else " hidden"
    sec_hidden = "" if resolved_tab == "security" else " hidden"

    hub_panel_html = (
        f'<div class="stack" data-tab-panel="hub"{hub_hidden}>'
        '<div class="settings-main__head">'
        '<div>'
        '<h1 class="settings-main__title">연결된 앱</h1>'
        '<p class="slide-lead">각 서비스는 1번만 연결하면 우측 슬라이드 패널에서 바로 수집·설정할 수 있습니다.</p>'
        "</div>"
        '<div class="row">'
        f'<span class="chip chip--ok">{connected_service_count} / {len(provider_specs)}개 연결됨</span>'
        '<button type="button" class="btn btn--primary" data-wizard-open="true">+ 새 연동</button>'
        "</div></div>"
        f'<div class="settings-list">{"".join(settings_rows_html)}</div>'
        f"{oauth_admin_details}"
        "</div>"
        if is_internal
        else ""
    )

    profile_panel_html = (
        f'<div class="stack" data-tab-panel="profile"{prof_hidden}>'
        '<div class="settings-main__head">'
        '<div>'
        '<h1 class="settings-main__title">프로필 · 소속 부서</h1>'
        '<p class="slide-lead">사내 표시 이름, 직책, 기본 수집 적재 부서를 설정합니다.</p>'
        "</div></div>"
        '<form method="post" action="/account/profile" class="stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<div class="form-grid">'
        '<div class="field"><label for="pf-name">표시 이름</label>'
        f'<input id="pf-name" name="display_name" type="text" required value="{_esc(profile.get("display_name") or "")}"></div>'
        '<div class="field"><label for="pf-job">직책 / 팀</label>'
        f'<input id="pf-job" name="job_title" type="text" value="{_esc(profile.get("job_title") or "")}" placeholder="예: 전략기획팀 팀장"></div>'
        '<div class="field"><label for="pf-email">업무 이메일</label>'
        f'<input id="pf-email" name="email" type="email" value="{_esc(profile.get("email") or "")}" placeholder="name@tugether.ai"></div>'
        '<div class="field"><label for="pf-dept">주 소속 부서</label>'
        '<select id="pf-dept" name="dept_code">' + dept_opts + "</select></div>"
        "</div>"
        '<div class="row"><button type="submit" class="btn btn--primary">프로필 저장</button></div>'
        "</form></div>"
    )

    security_panel_html = (
        f'<div class="stack" data-tab-panel="security"{sec_hidden}>'
        '<div class="settings-main__head">'
        '<div>'
        '<h1 class="settings-main__title">비밀번호 · 2차 보안</h1>'
        '<p class="slide-lead">계정 비밀번호 변경 및 Google Authenticator 등 2차 인증(TOTP)을 관리합니다.</p>'
        "</div></div>"
        '<div class="grid-2">'
        '<article class="card stack">'
        '<h3 class="card__title">비밀번호 변경</h3>'
        '<form method="post" action="/account/password" class="stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<div class="field"><label for="pw-cur">현재 비밀번호</label>'
        '<input id="pw-cur" name="current_password" type="password" required autocomplete="current-password"></div>'
        '<div class="field"><label for="pw-new">새 비밀번호 (8자 이상)</label>'
        '<input id="pw-new" name="new_password" type="password" required minlength="8" autocomplete="new-password"></div>'
        '<div class="field"><label for="pw-cfm">새 비밀번호 확인</label>'
        '<input id="pw-cfm" name="confirm_password" type="password" required minlength="8" autocomplete="new-password"></div>'
        '<div class="row">'
        '<button type="submit" class="btn btn--gold">비밀번호 변경</button>'
        '<button type="button" class="btn" data-toggle-pw="pw-cur,pw-new,pw-cfm">비밀번호 보기</button>'
        "</div></form></article>"
        '<article class="card stack">'
        '<h3 class="card__title">TOTP 2차 인증</h3>'
        f'<p class="slide-lead">현재 상태: <strong>{"활성화됨" if profile.get("totp_enabled") else "미등록"}</strong></p>'
        f"{totp_box}"
        '<form method="post" action="/account/totp" class="stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<button type="submit" class="btn">TOTP 시크릿 발급 / 재발급</button>'
        "</form></article>"
        "</div></div>"
    )

    body = (
        '<div class="stack">'
        '<section class="settings-shell">'
        f"{sidebar_html}"
        '<div class="settings-main">'
        f"{hub_panel_html}"
        f"{profile_panel_html}"
        f"{security_panel_html}"
        "</div>"
        "</section>"
        f"{wizard_modal_html}"
        f"{''.join(manage_drawers_html)}"
        "</div>"
    )
    return render_shell(
        title="내 계정·연동",
        active_path="/account",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
        banner_message=banner_message,
        banner_kind=banner_kind,
    )


def render_users_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    users_list: list[dict[str, Any]],
    departments: list[dict[str, Any]],
    invites: list[dict[str, Any]],
    issued_invite: dict[str, Any] | None = None,
    issued_temp_pw: dict[str, str] | None = None,
    banner_message: str | None = None,
    banner_kind: str = "ok",
) -> str:
    """Render Concept A (Notion/Linear minimal member list + right slide-over management drawers)."""
    role_choices: list[tuple[str, str]] = [
        (Role.STAFF.value, "Staff (실무 담당자)"),
        (Role.HQ_MANAGER.value, "HqManager (본부/팀장)"),
        (Role.CLINIC_LEAD.value, "ClinicLead (지점 원장)"),
        (Role.EXECUTIVE.value, "Executive (경영진)"),
        (Role.INVESTOR.value, "Investor (투자자 — IR만)"),
        (Role.EXTERNAL_PARTNER.value, "ExternalPartner (외부 파트너)"),
    ]
    if user.role == Role.SUPER_ADMIN:
        role_choices.append((Role.SUPER_ADMIN.value, "SuperAdmin (시스템 최고관리자)"))

    def _role_options(selected_role: str) -> str:
        return "".join(
            f'<option value="{_esc(val)}"{" selected" if val == selected_role else ""}>{_esc(label)}</option>'
            for val, label in role_choices
        )

    dept_name_map = {d["dept_code"]: d["dept_name"] for d in departments}

    def _dept_options(selected_dept: str) -> str:
        return '<option value="">미지정</option>' + "".join(
            f'<option value="{_esc(d["dept_code"])}"{" selected" if d["dept_code"] == selected_dept else ""}>{_esc(d["dept_name"])}</option>'
            for d in departments
        )

    prov_names: dict[str, str] = {
        "notion": "Notion",
        "telegram": "Telegram",
        "figma": "Figma",
        "daou": "다우오피스",
        "jandi": "잔디",
        "kakao": "카카오",
    }

    active_count = sum(1 for u in users_list if u["is_active"])
    connected_user_count = sum(1 for u in users_list if int(u.get("connection_count") or 0) > 0)
    conn_total = sum(int(u.get("connection_count") or 0) for u in users_list)

    user_rows_html: list[str] = []
    user_dialogs_html: list[str] = []

    for u in users_list:
        uid = str(u["user_id"])
        dlg_id = f"user-edit-dialog-{uid}"
        u_dept = str(u.get("dept_code") or "")
        u_dept_label = dept_name_map.get(u_dept, u_dept or "부서 미지정")
        provs = list(u.get("connected_providers") or [])
        c_cnt = int(u.get("connection_count") or 0)

        if provs:
            prov_pills = "".join(
                f'<span class="svc-pill svc-pill--on">{_esc(prov_names.get(p, p.upper()))} 연동</span>'
                for p in provs
            ) + f' <span class="dir-table-meta">총 {c_cnt}건</span>'
        else:
            prov_pills = '<span class="svc-pill">미연동</span>'

        warn_badge = ""
        if u.get("locked_until"):
            warn_badge = '<span class="chip chip--danger">잠금됨</span>'
        elif not u["is_active"]:
            warn_badge = '<span class="chip chip--danger">비활성</span>'
        elif u.get("must_change_password"):
            warn_badge = '<span class="chip chip--gold">비번 대기</span>'

        needs_attention = "1" if (u.get("locked_until") or u.get("must_change_password") or not u["is_active"]) else "0"
        search_hay = " ".join(
            [
                uid,
                str(u["display_name"]),
                str(u.get("job_title") or ""),
                str(u.get("email") or ""),
                u_dept_label,
                str(u["role"]),
                " ".join(prov_names.get(p, p) for p in provs),
            ]
        )
        initials = (_esc(str(u["display_name"]).strip()[:1]) or _esc(uid[:1])).upper()

        user_rows_html.append(
            f'<div class="settings-row" data-user-row="true" data-search="{_esc(search_hay)}" data-conn-count="{c_cnt}" data-attention="{needs_attention}">'
            '<div class="settings-row__left">'
            f'<span class="settings-avatar">{initials}</span>'
            '<div class="settings-row__meta">'
            '<div class="settings-row__title">'
            f'<span>{_esc(u["display_name"])}</span>'
            f'<code>({_esc(uid)})</code>'
            f'<span class="chip">{_esc(u["role"])}</span>'
            f"{warn_badge}"
            "</div>"
            f'<div class="dir-table-meta">{_esc(u_dept_label)} · {_esc(u.get("email") or "이메일 미등록")} · 최근 {_esc(str(u.get("last_login_at") or "-")[:16])}</div>'
            "</div></div>"
            '<div class="settings-row__right">'
            f"{prov_pills}"
            f'<button type="button" class="btn btn--gold" data-dialog-open="{_esc(dlg_id)}">관리 ›</button>'
            "</div></div>"
        )

        ents_str = ",".join(u.get("allowed_entities") or [])
        doms_str = ",".join(u.get("allowed_domains") or [])
        active_sel = (
            '<option value="1" selected>활성 (로그인 허용)</option><option value="0">비활성 (접근 중지)</option>'
            if u["is_active"]
            else '<option value="1">활성 (로그인 허용)</option><option value="0" selected>비활성 (접근 중지)</option>'
        )

        user_dialogs_html.append(
            f'<dialog class="moa-drawer" id="{_esc(dlg_id)}" aria-labelledby="{_esc(dlg_id)}-title">'
            '<div class="stack">'
            '<div class="wiz-head">'
            '<div>'
            '<div class="eyebrow">MEMBER SETTINGS</div>'
            f'<h2 id="{_esc(dlg_id)}-title" class="card__title">{_esc(u["display_name"])} ({_esc(uid)})</h2>'
            "</div>"
            '<button type="button" class="btn" data-dialog-close="true">닫기</button>'
            "</div>"
            f'<div class="row">{prov_pills}</div>'
            f'<form method="post" action="/users/{_esc(uid)}/update" class="stack" data-ime-safe="true">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            '<div class="form-grid">'
            f'<div class="field"><label for="{_esc(dlg_id)}-name">표시 이름</label><input id="{_esc(dlg_id)}-name" name="display_name" type="text" required value="{_esc(u["display_name"])}"></div>'
            f'<div class="field"><label for="{_esc(dlg_id)}-job">직책</label><input id="{_esc(dlg_id)}-job" name="job_title" type="text" value="{_esc(u.get("job_title") or "")}"></div>'
            f'<div class="field"><label for="{_esc(dlg_id)}-email">이메일</label><input id="{_esc(dlg_id)}-email" name="email" type="email" value="{_esc(u.get("email") or "")}"></div>'
            f'<div class="field"><label for="{_esc(dlg_id)}-dept">소속 부서</label><select id="{_esc(dlg_id)}-dept" name="dept_code">' + _dept_options(u_dept) + "</select></div>"
            f'<div class="field"><label for="{_esc(dlg_id)}-role">권한 (Role)</label><select id="{_esc(dlg_id)}-role" name="role">' + _role_options(str(u["role"])) + "</select></div>"
            f'<div class="field"><label for="{_esc(dlg_id)}-active">계정 상태</label><select id="{_esc(dlg_id)}-active" name="is_active">' + active_sel + "</select></div>"
            "</div>"
            '<details class="tech-details">'
            "<summary>접근 법인 · 도메인 세부 범위</summary>"
            '<div class="form-grid">'
            f'<div class="field"><label for="{_esc(dlg_id)}-ents">법인 범위 (전체=*)</label><input id="{_esc(dlg_id)}-ents" name="allowed_entities" type="text" value="{_esc(ents_str)}"></div>'
            f'<div class="field"><label for="{_esc(dlg_id)}-doms">도메인 범위</label><input id="{_esc(dlg_id)}-doms" name="allowed_domains" type="text" value="{_esc(doms_str)}"></div>'
            "</div></details>"
            '<div class="row"><button type="submit" class="btn btn--primary">계정 정보·부서·권한 저장</button></div>'
            "</form>"
            '<div class="drawer-conn-item">'
            '<h3 class="card__title">비밀번호 초기화 / 잠금 해제</h3>'
            f'<form method="post" action="/users/{_esc(uid)}/reset-password" class="stack" data-ime-safe="true">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            f'<div class="field"><label for="{_esc(dlg_id)}-newpw">직접 지정할 비밀번호 (비우면 잠금해제만 실행)</label>'
            f'<input id="{_esc(dlg_id)}-newpw" name="new_password" type="password" minlength="8" placeholder="8자 이상 입력 또는 아래 무작위 초기화"></div>'
            f'<label class="row" for="{_esc(dlg_id)}-mustpw"><input id="{_esc(dlg_id)}-mustpw" type="checkbox" name="must_change_password" value="1" checked> 다음 로그인 시 새 비밀번호 변경 강제</label>'
            '<div class="row">'
            '<button type="submit" class="btn btn--gold">지정 비번 / 잠금 해제</button>'
            '<button type="submit" name="mode" value="random_temp" class="btn btn--primary" formnovalidate>무작위 임시 비번 초기화</button>'
            "</div></form></div>"
            "</div></dialog>"
        )

    create_user_dialog = (
        '<dialog class="moa-drawer" id="create-user-dialog" aria-labelledby="cu-dlg-title">'
        '<div class="stack">'
        '<div class="wiz-head">'
        '<div>'
        '<div class="eyebrow">PROVISION NEW MEMBER</div>'
        '<h2 id="cu-dlg-title" class="card__title">새 팀 멤버 추가</h2>'
        "</div>"
        '<button type="button" class="btn" data-dialog-close="true">닫기</button>'
        "</div>"
        '<form method="post" action="/users/create" class="stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<div class="form-grid">'
        '<div class="field"><label for="nu-uid">사용자 ID (영문/숫자/._-)</label>'
        '<input id="nu-uid" name="user_id" type="text" required placeholder="예: lee_strategy"></div>'
        '<div class="field"><label for="nu-name">이름 (표시명)</label>'
        '<input id="nu-name" name="display_name" type="text" required placeholder="예: 이창권"></div>'
        '<div class="field"><label for="nu-job">직책</label>'
        '<input id="nu-job" name="job_title" type="text" placeholder="예: 전략기획팀"></div>'
        '<div class="field"><label for="nu-email">이메일</label>'
        '<input id="nu-email" name="email" type="email" placeholder="name@tugether.ai"></div>'
        '<div class="field"><label for="nu-dept">소속 부서</label><select id="nu-dept" name="dept_code">' + _dept_options("") + "</select></div>"
        '<div class="field"><label for="nu-role">권한 (Role)</label><select id="nu-role" name="role">' + _role_options(Role.HQ_MANAGER.value) + "</select></div>"
        "</div>"
        '<div class="field"><label for="nu-pw">초기 비밀번호 (8자 이상)</label>'
        '<input id="nu-pw" name="password" type="password" required minlength="8" autocomplete="new-password"></div>'
        '<details class="tech-details">'
        "<summary>법인 · 도메인 세부 범위 (기본 전사 허용)</summary>"
        '<div class="form-grid">'
        '<div class="field"><label for="nu-ents">법인 범위</label><input id="nu-ents" name="allowed_entities" type="text" value="*"></div>'
        '<div class="field"><label for="nu-doms">도메인 범위</label><input id="nu-doms" name="allowed_domains" type="text" value="ops,mso,dental"></div>'
        "</div></details>"
        '<label class="row"><input type="checkbox" name="must_change_password" value="1" checked> 최초 로그인 시 새 비밀번호 변경 강제</label>'
        '<label class="row"><input type="checkbox" name="auto_dept_folder" value="1" checked> 소속 부서 공용 자료함 폴더 자동 생성 및 연결</label>'
        '<div class="row"><button type="submit" class="btn btn--primary">계정 생성</button></div>'
        "</form></div></dialog>"
    )

    invite_banner = ""
    if issued_invite is not None:
        invite_banner = (
            '<div class="notice-banner">'
            f'<div><strong>1회용 초대 토큰 발급 완료</strong>: <code id="issued-invite-tok">{_esc(issued_invite["invite_token"])}</code> '
            f'(역할: {_esc(issued_invite["role"])}, 만료: {_esc(str(issued_invite["expires_at"])[:19])}) '
            '— 전달받은 직원이 <code>/invite</code>에서 직접 아이디/비밀번호를 설정할 수 있습니다.</div>'
            '<button type="button" class="btn btn--gold" data-copy-target="issued-invite-tok">복사</button>'
            "</div>"
        )

    invite_rows = "".join(
        "<tr>"
        f"<td><code>{_esc(i['token_prefix'])}...</code></td>"
        f"<td>{_esc(i['role'])}</td>"
        f"<td>{int(i['used_count'])} / {int(i['max_uses'])}</td>"
        f"<td>{_esc(i['created_by'])}</td>"
        f"<td>{_esc(str(i['expires_at'])[:19])}</td>"
        "</tr>"
        for i in invites
    ) or '<tr><td colspan="5">발급된 초대 토큰 이력이 없습니다.</td></tr>'

    invite_open_btn = ""
    invite_dialog = ""
    if user.role == Role.SUPER_ADMIN:
        invite_open_btn = '<button type="button" class="btn" data-dialog-open="invite-user-dialog">초대 토큰</button>'
        invite_dialog = (
            '<dialog class="moa-drawer" id="invite-user-dialog" aria-labelledby="iv-dlg-title">'
            '<div class="stack">'
            '<div class="wiz-head">'
            '<div>'
            '<div class="eyebrow">INVITE TOKEN GENERATOR</div>'
            f'<h2 id="iv-dlg-title" class="card__title">1회용 초대 토큰 발급 <span class="chip {"chip--ok" if reauth_fresh else "chip--gold"}">{"재인증됨" if reauth_fresh else "대외비 재인증 필요"}</span></h2>'
            "</div>"
            '<button type="button" class="btn" data-dialog-close="true">닫기</button>'
            "</div>"
            '<form method="post" action="/users/invite" class="stack" data-ime-safe="true">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            '<div class="field"><label for="iv-role">부여할 권한</label><select id="iv-role" name="role">' + _role_options(Role.STAFF.value) + "</select></div>"
            '<div class="field"><label for="iv-ents">법인 범위</label><input id="iv-ents" name="allowed_entities" type="text" value="KR_TU_GANGNAM"></div>'
            '<div class="field"><label for="iv-doms">도메인 범위</label><input id="iv-doms" name="allowed_domains" type="text" value="dental,ops"></div>'
            '<div class="field"><label for="iv-max">최대 사용 횟수</label><input id="iv-max" name="max_uses" type="number" min="1" max="20" value="1"></div>'
            '<div class="row"><button type="submit" class="btn btn--gold">초대 토큰 발급</button></div>'
            "</form>"
            '<div class="table-wrap"><table class="ir-table"><thead><tr><th>토큰</th><th>역할</th><th>사용</th><th>발급자</th><th>만료</th></tr></thead>'
            f"<tbody>{invite_rows}</tbody></table></div>"
            "</div></dialog>"
        )

    temp_pw_banner = ""
    if issued_temp_pw is not None:
        temp_pw_banner = (
            '<div class="notice-banner">'
            f'<div><strong>임시 비밀번호 발급 완료 ({_esc(issued_temp_pw["user_id"])})</strong>: '
            f'<code id="issued-temp-pw">{_esc(issued_temp_pw["temp_password"])}</code> '
            '— 이 화면을 벗어나면 다시 볼 수 없습니다.</div>'
            '<button type="button" class="btn btn--gold" data-copy-target="issued-temp-pw">복사</button>'
            "</div>"
        )

    cur_actor_rec = next((x for x in users_list if x["user_id"] == user.user_id), None)
    cur_actor_dept = dept_name_map.get(str(cur_actor_rec.get("dept_code") or ""), "관리자") if cur_actor_rec else "관리자"
    sidebar_html = _render_settings_sidebar(
        user=user,
        display_name=display_name,
        dept_label=cur_actor_dept,
        active_section="users",
        connected_service_count=int(cur_actor_rec.get("connection_count") or 0) if cur_actor_rec else 0,
        user_count=len(users_list),
        use_tabs=False,
    )

    body = (
        '<div class="stack">'
        f"{temp_pw_banner}"
        f"{invite_banner}"
        '<section class="settings-shell">'
        f"{sidebar_html}"
        '<div class="settings-main">'
        '<div class="settings-main__head">'
        '<div>'
        '<h1 class="settings-main__title">팀 멤버 · 개인 연동 현황</h1>'
        '<p class="slide-lead">직원을 클릭해 우측 패널에서 부서·권한을 수정하고 임시 비밀번호를 발급하세요.</p>'
        '<div class="row">'
        f'<span class="chip">전체 {len(users_list)}명</span>'
        f'<span class="chip chip--ok">활성 {active_count}명</span>'
        f'<span class="chip chip--gold">연동 완료 {connected_user_count}명 · 총 {conn_total}건</span>'
        "</div>"
        "</div>"
        '<div class="row no-print">'
        '<button type="button" class="btn btn--primary" data-dialog-open="create-user-dialog">+ 새 멤버 추가</button>'
        f"{invite_open_btn}"
        "</div></div>"
        '<div class="toolbar no-print">'
        '<input class="ctl" type="search" data-user-search="true" placeholder="이름 · 아이디 · 이메일 · 부서 · 서비스 검색">'
        '<button type="button" class="btn tab-btn" data-user-filter="all" aria-pressed="true">전체</button>'
        '<button type="button" class="btn tab-btn" data-user-filter="connected" aria-pressed="false">연동됨</button>'
        '<button type="button" class="btn tab-btn" data-user-filter="unconnected" aria-pressed="false">미연동</button>'
        '<button type="button" class="btn tab-btn" data-user-filter="attention" aria-pressed="false">잠금·대기</button>'
        f'<span class="chip" data-user-count="true">표시 중 {len(users_list)}명 / 전체 {len(users_list)}명</span>'
        "</div>"
        f'<div class="settings-list">{"".join(user_rows_html)}</div>'
        "</div></section>"
        f"{create_user_dialog}"
        f"{invite_dialog}"
        f"{''.join(user_dialogs_html)}"
        "</div>"
    )
    return render_shell(
        title="사용자 관리",
        active_path="/users",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
        banner_message=banner_message,
        banner_kind=banner_kind,
    )


def render_force_password_change_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    error_message: str | None = None,
) -> str:
    """Render mandatory first-login password change gate before accessing workspaces."""
    body = (
        '<section class="card slide-frame auth-card stack">'
        '<div class="slide-accent-bar"></div>'
        '<div class="eyebrow">FIRST-LOGIN SECURITY POLICY · PASSWORD ROTATION</div>'
        '<h1 class="slide-title">최초 로그인 비밀번호 변경</h1>'
        f'<p class="slide-lead">계정 <strong>{_esc(display_name)} (<code>{_esc(user.user_id)}</code> · {_esc(user.role.value)})</strong>으로 처음 로그인하셨습니다. 이제부터 사용하실 새 비밀번호(8자 이상, 기존 비밀번호와 다른 값)를 바로 설정해 주세요.</p>'
        '<form method="post" action="/account/change-password" class="stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<div class="field"><label for="fc-new">새 비밀번호 (8자 이상)</label>'
        '<input id="fc-new" name="new_password" type="password" required minlength="8" autocomplete="new-password" placeholder="새로 사용하실 비밀번호 입력"></div>'
        '<div class="field"><label for="fc-cfm">새 비밀번호 확인</label>'
        '<input id="fc-cfm" name="confirm_password" type="password" required minlength="8" autocomplete="new-password" placeholder="한 번 더 동일하게 입력"></div>'
        '<div class="row">'
        '<button type="submit" class="btn btn--primary">새 비밀번호 저장 후 시작하기</button>'
        '<button type="button" class="btn" data-toggle-pw="fc-new,fc-cfm">비밀번호 보기</button>'
        "</div>"
        "</form>"
        "</section>"
    )
    return render_shell(
        title="최초 비밀번호 변경",
        active_path="/account/change-password",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=False,
        body_html=body,
        banner_message=error_message,
        banner_kind="danger" if error_message else "ok",
    )


def render_notion_oauth_launch_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    auth_url: str,
    connection_label: str,
    dept_name: str,
) -> str:
    """Same-origin CSP-compliant handoff page to launch Notion OAuth authorization."""
    body = (
        '<section class="card slide-frame auth-card stack">'
        '<div class="slide-accent-bar"></div>'
        '<div class="eyebrow">NOTION OAUTH 2.0 HANDOFF · CSP SAFE</div>'
        '<h1 class="slide-title">Notion 권한 승인 창으로 이동 중...</h1>'
        f'<p class="slide-lead">연동명 <strong>{_esc(connection_label)}</strong> · 수집 부서 <strong>{_esc(dept_name)}</strong> 연결을 위해 Notion 공식 로그인/페이지 승인 화면으로 이동합니다.</p>'
        '<div class="row">'
        f'<a id="oauth-launch-link" class="btn btn--primary" href="{_esc(auth_url)}" data-auto-redirect="true">Notion 권한 승인 창 열기 →</a>'
        '<a class="btn" href="/account">취소하고 돌아가기</a>'
        "</div>"
        '<p class="slide-lead">자동으로 이동하지 않으면 위 주황색 버튼을 직접 클릭해 주세요.</p>'
        "</section>"
    )
    return render_shell(
        title="Notion OAuth 연결 이동",
        active_path="/account",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
    )


def render_error_page(
    *,
    status_code: int,
    message: str,
    user: UserPrincipal | None = None,
    display_name: str = "",
    csrf_token: str = "",
    reauth_fresh: bool = False,
) -> str:
    """Render access denial or clean client error page without leaking internals."""
    body = (
        '<section class="slide-frame stack">'
        '<div class="slide-accent-bar"></div>'
        f'<div class="eyebrow">HTTP {int(status_code)}</div>'
        '<h1 class="slide-title">요청을 처리할 수 없습니다</h1>'
        f'<p class="slide-lead">{_esc(message)}</p>'
        '<div class="row"><a class="btn btn--primary" href="/">홈으로 이동</a></div>'
        "</section>"
    )
    return render_shell(
        title=f"오류 {status_code}",
        active_path="/error",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
    )
