"""Self-Service Data Market HTML5 views: Wide Docked Filter Sidebar + Dense Multi-Column Row Workspace."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlencode

from apps.core.authz import Role, UserPrincipal
from apps.market.hub import DOC_SUBKIND_LABELS, VALID_REFRESH_CYCLES
from apps.web.drive_views import render_workbook_editor_component
from apps.web.views import _esc, _fmt_krw, _sens_label, render_shell

_KIND_META: dict[str, tuple[str, str, str]] = {
    "structured_table": ("TBL", "정형 테이블", "ds-kind-badge--table"),
    "wiki_collection": ("DOC", "문서 위키", "ds-kind-badge--wiki"),
    "chat_collection": ("MSG", "대화·결정", "ds-kind-badge--chat"),
}


def _kind_badge_html(kind: str, *, short: bool = False) -> str:
    mono, label, cls = _KIND_META.get(kind, ("DAT", kind, "ds-kind-badge--table"))
    if short:
        return (
            f'<span class="ds-kind-badge {_esc(cls)}" title="{_esc(label)}">'
            f'<span class="ds-kind-mono">{_esc(mono)}</span>'
            "</span>"
        )
    return (
        f'<span class="ds-kind-badge {_esc(cls)}">'
        f'<span class="ds-kind-mono">{_esc(mono)}</span>'
        f"<span>{_esc(label)}</span>"
        "</span>"
    )


def _qs(params: dict[str, Any]) -> str:
    clean = {k: str(v) for k, v in params.items() if v is not None and str(v) != "" and str(v) != "all"}
    return ("?" + urlencode(clean)) if clean else ""


_STATUS_ACTIVE_VALUES = frozenset(
    {"진행 중", "진행중", "대표님 컨펌 대기", "팀 컨펌 대기", "작성중", "검토 중", "검토중", "높음", "긴급"}
)
_STATUS_DONE_VALUES = frozenset({"완료", "수주 성공", "승인", "확정", "제출 완료"})
_STATUS_BADGE_COLS = frozenset(
    {"진행_상태", "진행 상태", "상태", "지원_단계", "유형", "우선순위", "담당_주체"}
)


def _format_custom_cell_html(
    col_name: str,
    raw_val: Any,
    *,
    is_primary_col: bool = False,
    in_drawer: bool = False,
) -> str:
    txt = str("" if raw_val is None else raw_val).strip()
    if not txt:
        return '<span class="kpi-tile__sub">-</span>'
    if txt.startswith(("https://", "http://")) and " " not in txt:
        if "notion.so" in txt:
            lbl = "원본 노션 열기 ↗"
        elif "drive.google.com" in txt:
            lbl = "원본 Drive 열기 ↗"
        else:
            lbl = "원본 링크 열기 ↗"
        return (
            f'<a class="btn btn--quiet" href="{_esc(txt)}" '
            f'target="_blank" rel="noopener noreferrer">{_esc(lbl)}</a>'
        )
    if in_drawer:
        if col_name.startswith("_") or col_name.endswith("_id"):
            return f"<code>{_esc(txt)}</code>"
        return f'<div class="drawer-val-box">{_esc(txt)}</div>'

    if col_name in _STATUS_BADGE_COLS:
        if txt in _STATUS_ACTIVE_VALUES:
            return f'<span class="chip chip--gold">{_esc(txt)}</span>'
        if txt in _STATUS_DONE_VALUES:
            return f'<span class="chip chip--ok">{_esc(txt)}</span>'
        if len(txt) <= 22:
            return f'<span class="badge">{_esc(txt)}</span>'

    if is_primary_col:
        short = f"{txt[:58]}…" if len(txt) > 60 else txt
        return f'<strong title="{_esc(txt)}">{_esc(short)}</strong>'

    if len(txt) > 74:
        return f'<span title="{_esc(txt)}">{_esc(txt[:72])}…</span>'
    return _esc(txt)


def _render_pin_form(ds_id: str, is_pinned: bool, csrf_token: str, next_url: str, *, compact: bool = False) -> str:
    if compact:
        lbl = "★" if is_pinned else "☆"
        cls = "btn btn--pin btn--pin-icon"
    else:
        lbl = "★ 고정됨" if is_pinned else "☆ 고정"
        cls = "btn btn--pin"
    pressed = "true" if is_pinned else "false"
    return (
        f'<form method="post" action="/market/{_esc(ds_id)}/pin" class="inline-form no-print">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        f'<input type="hidden" name="next" value="{_esc(next_url)}">'
        f'<button type="submit" class="{cls}" aria-pressed="{pressed}" aria-label="내 즐겨찾기 상단 고정" title="내 즐겨찾기 상단 고정">{lbl}</button>'
        "</form>"
    )


def _render_classify_drawer(
    *,
    dataset: dict[str, Any],
    csrf_token: str,
    categories: list[dict[str, Any]],
    departments: list[dict[str, Any]],
    next_url: str,
    dialog_id: str,
) -> str:
    ds_id = str(dataset["id"])
    cur_cat = str(dataset.get("category_code") or "clinical_billing")
    cur_dept = str(dataset.get("owner_dept_code") or "ops_support")
    cur_cycle = str(dataset.get("refresh_cycle") or "수시")
    cur_status = str(dataset.get("lifecycle_status") or "active")
    cur_tags = ", ".join(dataset.get("tags") or [])

    cat_opts = "".join(
        f'<option value="{_esc(c["category_code"])}"{" selected" if str(c["category_code"]) == cur_cat else ""}>{_esc(c["name"])}</option>'
        for c in categories
        if not int(c.get("is_archived") or 0) or str(c["category_code"]) == cur_cat
    )
    dept_opts = "".join(
        f'<option value="{_esc(d["dept_code"])}"{" selected" if str(d["dept_code"]) == cur_dept else ""}>{_esc(d["dept_name"])}</option>'
        for d in departments
    )
    cycle_opts = "".join(
        f'<option value="{_esc(cy)}"{" selected" if cy == cur_cycle else ""}>{_esc(cy)}</option>'
        for cy in VALID_REFRESH_CYCLES
    )
    status_opts = (
        f'<option value="active"{" selected" if cur_status != "archived" else ""}>운영중 (기본 카탈로그 노출)</option>'
        f'<option value="archived"{" selected" if cur_status == "archived" else ""}>보관함 이동 (일상 목록에서 숨김)</option>'
    )

    return (
        f'<dialog class="moa-drawer" id="{_esc(dialog_id)}" aria-labelledby="{_esc(dialog_id)}-title">'
        '<div class="stack">'
        '<div class="eyebrow">DATASET TAXONOMY &amp; LIFECYCLE</div>'
        f'<h3 id="{_esc(dialog_id)}-title" class="card__title">분류 · 담당 부서 · 태그 편집</h3>'
        f'<p class="slide-lead"><code>{_esc(ds_id)}</code> 데이터셋의 업무 폴더, 담당 조직, 원본 표기, 갱신 주기 및 보관 상태를 정리합니다.</p>'
        f'<form method="post" action="/market/{_esc(ds_id)}/classify" class="stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        f'<input type="hidden" name="next" value="{_esc(next_url)}">'
        f'<div class="field"><label for="{_esc(dialog_id)}-nm">데이터셋 이름</label>'
        f'<input id="{_esc(dialog_id)}-nm" name="title" type="text" required value="{_esc(dataset["title"])}"></div>'
        f'<div class="field"><label for="{_esc(dialog_id)}-sum">한 줄 설명</label>'
        f'<input id="{_esc(dialog_id)}-sum" name="summary" type="text" required value="{_esc(dataset["summary"])}"></div>'
        '<div class="form-grid">'
        f'<div class="field"><label for="{_esc(dialog_id)}-cat">업무 분류 폴더</label>'
        "<select "
        f'id="{_esc(dialog_id)}-cat" name="category_code">'
        f"{cat_opts}"
        "</select></div>"
        f'<div class="field"><label for="{_esc(dialog_id)}-dept">담당 부서</label>'
        "<select "
        f'id="{_esc(dialog_id)}-dept" name="owner_dept_code">'
        f"{dept_opts}"
        "</select></div>"
        f'<div class="field"><label for="{_esc(dialog_id)}-src">원본 수집 채널</label>'
        f'<input id="{_esc(dialog_id)}-src" name="source_channel" type="text" value="{_esc(dataset.get("source_channel", ""))}" placeholder="예: EMR · CSV/XLSX"></div>'
        f'<div class="field"><label for="{_esc(dialog_id)}-cyc">갱신 주기</label>'
        "<select "
        f'id="{_esc(dialog_id)}-cyc" name="refresh_cycle">'
        f"{cycle_opts}"
        "</select></div>"
        "</div>"
        f'<div class="field"><label for="{_esc(dialog_id)}-tags">#태그 (쉼표로 구분, 최대 10개)</label>'
        f'<input id="{_esc(dialog_id)}-tags" name="tags" type="text" value="{_esc(cur_tags)}" placeholder="예: 수납원장, 비급여, 강남점"></div>'
        f'<div class="field"><label for="{_esc(dialog_id)}-st">운영 상태</label>'
        "<select "
        f'id="{_esc(dialog_id)}-st" name="lifecycle_status">'
        f"{status_opts}"
        "</select></div>"
        '<div class="row">'
        '<button type="submit" class="btn btn--primary">분류 · 메타 저장하기</button>'
        '<button type="button" class="btn" data-dialog-close="true">닫기</button>'
        "</div></form></div></dialog>"
    )


def _render_category_manage_drawer(
    *,
    categories: list[dict[str, Any]],
    csrf_token: str,
    next_url: str,
) -> str:
    existing_rows = "".join(
        '<form method="post" action="/market/categories" class="drawer-conn-item" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        f'<input type="hidden" name="next" value="{_esc(next_url)}">'
        f'<input type="hidden" name="category_code" value="{_esc(c["category_code"])}">'
        '<div class="form-grid">'
        f'<div class="field"><label for="cat-nm-{_esc(c["category_code"])}">폴더명 (<code>{_esc(c["category_code"])}</code>)</label>'
        f'<input id="cat-nm-{_esc(c["category_code"])}" name="name" type="text" required value="{_esc(c["name"])}"></div>'
        f'<div class="field"><label for="cat-ord-{_esc(c["category_code"])}">정렬 순서</label>'
        f'<input id="cat-ord-{_esc(c["category_code"])}" name="sort_order" type="number" min="1" max="999" value="{int(c["sort_order"])}"></div>'
        "</div>"
        f'<div class="field"><label for="cat-ds-{_esc(c["category_code"])}">폴더 설명</label>'
        f'<input id="cat-ds-{_esc(c["category_code"])}" name="description" type="text" value="{_esc(c["description"])}"></div>'
        '<div class="row">'
        f'<label for="cat-ar-{_esc(c["category_code"])}">'
        f'<input id="cat-ar-{_esc(c["category_code"])}" type="checkbox" name="is_archived" value="1"{" checked" if int(c.get("is_archived") or 0) else ""}> 폴더 숨김(보관)'
        "</label>"
        '<button type="submit" class="btn">폴더 수정 저장</button>'
        "</div></form>"
        for c in categories
    )

    return (
        '<dialog class="moa-drawer" id="category-manage-drawer" aria-labelledby="cat-mgr-title">'
        '<div class="stack">'
        '<div class="eyebrow">CUSTOM FOLDER TAXONOMY</div>'
        '<h3 id="cat-mgr-title" class="card__title">업무 분류 폴더 추가 · 정리</h3>'
        '<p class="slide-lead">데이터가 늘어날 때 조직에 맞는 새 업무 폴더(예: 마케팅·CRM, 인사·교육, 기공·자재)를 추가하거나 순서를 조정할 수 있습니다.</p>'
        '<form method="post" action="/market/categories" class="card stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        f'<input type="hidden" name="next" value="{_esc(next_url)}">'
        '<h4 class="card__title">+ 새 업무 분류 폴더 만들기</h4>'
        '<div class="form-grid">'
        '<div class="field"><label for="new-cat-name">폴더 이름</label>'
        '<input id="new-cat-name" name="name" type="text" required placeholder="예: 마케팅 · 상담 퍼널"></div>'
        '<div class="field"><label for="new-cat-order">표시 순서 (숫자 작을수록 위)</label>'
        '<input id="new-cat-order" name="sort_order" type="number" min="1" max="999" value="60"></div>'
        "</div>"
        '<div class="field"><label for="new-cat-desc">폴더 설명</label>'
        '<input id="new-cat-desc" name="description" type="text" placeholder="예: 채널별 유입·초진 상담 동의율 및 CRM 데이터"></div>'
        '<div class="row">'
        '<button type="submit" class="btn btn--primary">새 분류 폴더 추가하기</button>'
        '<button type="button" class="btn" data-dialog-close="true">닫기</button>'
        "</div></form>"
        '<div class="stack">'
        '<div class="kpi-tile__label">등록된 업무 분류 폴더 목록</div>'
        f"{existing_rows}"
        "</div></div></dialog>"
    )


def _render_grant_dialog(
    *,
    dataset: dict[str, Any],
    csrf_token: str,
    candidate_users: list[dict[str, Any]],
) -> str:
    if not candidate_users:
        return ""
    ds_id = str(dataset["id"])
    user_opts = "".join(
        f'<option value="{_esc(u["user_id"])}">{_esc(u["display_name"])} ({_esc(u["user_id"])} · {_esc(u["role"])})</option>'
        for u in candidate_users
    )
    return (
        '<dialog class="moa-dialog" id="grant-access-dialog" aria-labelledby="grant-dlg-title">'
        '<div class="eyebrow">TIME-BOUNDED DATASET GRANT</div>'
        f'<h3 id="grant-dlg-title" class="card__title">{_esc(dataset["title"])} — 한시 열람 권한 부여</h3>'
        '<p class="slide-lead">타 부서 담당자나 외부 파트너에게 지정 일수(1~90일) 동안만 열람·추출 권한을 부여합니다. 만료 시 즉시 차단됩니다.</p>'
        f'<form method="post" action="/market/{_esc(ds_id)}/grant" class="stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<div class="form-grid">'
        '<div class="field"><label for="grant-target-uid">대상 사용자</label>'
        '<select id="grant-target-uid" name="target_user_id">'
        f"{user_opts}"
        "</select></div>"
        '<div class="field"><label for="grant-days">유효 기간 (일)</label>'
        '<select id="grant-days" name="days">'
        '<option value="7">7일 (단기 협업)</option>'
        '<option value="14">14일 (스프린트 리뷰)</option>'
        '<option value="30">30일 (월간 실사)</option>'
        '<option value="90">90일 (분기 프로젝트)</option>'
        "</select></div>"
        "</div>"
        '<div class="field"><label for="grant-note">부여 사유 (감사 로그 기록)</label>'
        '<input id="grant-note" name="note" type="text" required placeholder="예: 외부 디자인·데이터 리뷰용 한시 공유"></div>'
        '<div class="row">'
        '<button type="submit" class="btn btn--primary">열람 권한 부여하기</button>'
        '<button type="button" class="btn" data-dialog-close="true">닫기</button>'
        "</div></form></dialog>"
    )


def _render_dataset_directory_row(
    ds: dict[str, Any],
    *,
    csrf_token: str,
    current_market_url: str,
    can_manage_taxonomy: bool,
    drawer_prefix: str = "cls-dlg",
) -> str:
    """Render one scannable, dense multi-column row representing a dataset (Source | Title | Summary & Hint | Scale | Actions)."""
    ds_id = str(ds["id"])
    kind = str(ds["dataset_kind"])
    is_vault = bool(ds.get("is_drive_vault"))
    def_fmt = "md" if kind == "wiki_collection" else "csv"
    open_href = str(ds.get("open_href") or f"/market/{ds_id}")
    export_href = str(ds.get("export_href") or f"/market/{ds_id}/export?format={def_fmt}")
    export_lbl = str(ds.get("export_label") or def_fmt.upper())
    folder_href = str(ds.get("folder_href") or "/market/drive")
    src_channel = str(ds.get("source_channel") or "-")
    dept_name = str(ds.get("owner_dept_name") or "-")
    cat_name = str(ds.get("category_name") or "-")
    cycle = str(ds.get("refresh_cycle") or "수시")
    content_hint = str(ds.get("content_hint") or "")
    tags = list(ds.get("tags") or [])

    tags_html = "".join(
        f'<a class="ds-tag ds-tag--inline" href="/market{_esc(_qs({"tag": tg}))}">#{_esc(tg)}</a>'
        for tg in tags[:4]
    )
    if is_vault:
        pin_cell_html = f'<a class="btn btn--quiet btn--pin-icon" href="{_esc(folder_href)}" title="원본 폴더 트리에서 열기">📁</a>'
        edit_btn = f'<a class="btn btn--quiet" href="{_esc(folder_href)}">폴더</a>'
        open_btn_lbl = "열람 · 편집"
        v_nkind = str(ds.get("vault_node_kind") or "workbook")
        v_mono, v_lbl, v_cls = (
            ("XLS", "엑셀 시트", "ds-kind-badge--table")
            if v_nkind == "workbook"
            else (("PPT", "슬라이드", "ds-kind-badge--chat") if v_nkind == "presentation" else ("DOC", "문서", "ds-kind-badge--wiki"))
        )
        badge_html = (
            f'<span class="ds-kind-badge {_esc(v_cls)}" title="{_esc(v_lbl)}">'
            f'<span class="ds-kind-mono">{_esc(v_mono)}</span></span>'
        )
    else:
        pin_cell_html = _render_pin_form(ds_id, bool(ds.get("is_pinned")), csrf_token, current_market_url, compact=True)
        edit_btn = (
            f'<button type="button" class="btn btn--quiet" data-dialog-open="{_esc(drawer_prefix)}-{_esc(ds_id)}">편집</button>'
            if can_manage_taxonomy
            else ""
        )
        open_btn_lbl = "열기"
        badge_html = _kind_badge_html(kind, short=True)

    archived_badge = ' <span class="badge">보관됨</span>' if str(ds.get("lifecycle_status")) == "archived" else ""
    sens_txt = _sens_label(ds["sensitivity"])
    sens_badge = f' <span class="badge">{_esc(sens_txt)}</span>' if ds["sensitivity"] != "L3_INTERNAL" else ""

    search_blob = (
        f"{ds_id} {ds['title']} {ds['summary']} {src_channel} {dept_name} {cat_name} "
        f"{content_hint} {' '.join(tags)}"
    ).lower()

    return (
        f'<tr class="market-dir-row" data-row-href="{_esc(open_href)}" data-market-search="{_esc(search_blob)}">'
        f'<td class="col-pin">{pin_cell_html}</td>'
        '<td class="col-source">'
        '<div class="dir-source-top">'
        f"{badge_html}"
        f"<strong>{_esc(src_channel)}</strong>"
        "</div>"
        f'<div class="dir-sub-meta">{_esc(dept_name)} · {_esc(cycle)}</div>'
        "</td>"
        '<td class="col-title">'
        f'<a class="dir-title-link" href="{_esc(open_href)}">{_esc(ds["title"])}</a>'
        f"{archived_badge}{sens_badge}"
        f'<div class="dir-sub-meta">{_esc(cat_name)} · <code>{_esc(ds_id)}</code></div>'
        "</td>"
        '<td class="col-summary">'
        f'<div class="dir-summary-line">{_esc(ds["summary"])}</div>'
        '<div class="dir-hint-line">'
        + (f'<span class="dir-content-hint">{_esc(content_hint)}</span>' if content_hint else "")
        + tags_html
        + "</div>"
        "</td>"
        '<td class="col-scale">'
        f'<div><strong>{int(ds.get("scoped_count", 0)):,}{_esc(ds.get("unit_label", "건"))}</strong></div>'
        f'<div class="dir-sub-meta">{_esc(ds.get("period_range", "-"))}</div>'
        "</td>"
        '<td class="col-actions no-print">'
        '<div class="dir-action-row">'
        f'<a class="btn btn--gold" href="{_esc(open_href)}">{_esc(open_btn_lbl)}</a>'
        f'<a class="btn" href="{_esc(export_href)}">{_esc(export_lbl)}</a>'
        f"{edit_btn}"
        "</div>"
        "</td>"
        "</tr>"
    )


def render_market_catalog_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    catalog_ctx: dict[str, Any],
    banner_message: str | None = None,
    banner_kind: str = "ok",
) -> str:
    """Render Wide Docked Search/Filter Sidebar + Pure Row-Based Data Directory (/market)."""
    is_list = catalog_ctx["view_mode"] == "list"
    group_by = str(catalog_ctx["group_by"])
    nav_axis = str(catalog_ctx["nav_axis"])
    fl = catalog_ctx["filters"]
    sc = catalog_ctx["scope_counts"]
    facets = catalog_ctx["facets"]
    datasets = catalog_ctx["datasets"]
    grouped_sections = catalog_ctx["grouped_sections"]
    can_manage_tax = bool(catalog_ctx["can_manage_taxonomy"])
    can_manage_cat = bool(catalog_ctx["can_manage_categories"])

    base_state = {
        "view": "list" if is_list else "",
        "group_by": group_by if group_by != "category" else "",
        "scope": fl["scope"] if fl["scope"] != "all" else "",
        "category": fl["category"] if fl["category"] != "all" else "",
        "dept": fl["dept"] if fl["dept"] != "all" else "",
        "kind": fl["kind"] if fl["kind"] != "all" else "",
        "source": fl["source"] if fl["source"] != "all" else "",
        "entity_id": fl["entity_id"] if fl["entity_id"] != "all" else "",
        "tag": fl["tag"],
        "q": fl["q"],
    }
    current_market_url = "/market" + _qs(base_state)

    hidden_preserves = "".join(
        f'<input type="hidden" name="{_esc(k)}" value="{_esc(v)}">'
        for k, v in (
            ("view", base_state["view"]),
            ("group_by", base_state["group_by"]),
            ("scope", base_state["scope"]),
            ("category", base_state["category"]),
            ("dept", base_state["dept"]),
            ("kind", base_state["kind"]),
            ("source", base_state["source"]),
            ("tag", base_state["tag"]),
        )
        if v
    )

    ent_options = '<option value="all">전체 허용 거점</option>' + "".join(
        f'<option value="{_esc(ent)}"{" selected" if fl["entity_id"] == ent else ""}>{_esc(ent)}</option>'
        for ent in facets["entities"]
    )

    # 1. Left Docked Sidebar: Unified Search + Entity Filter + Scope + 3-Axis Taxonomy + Tags
    scope_items = [
        ("all", "전체 운영 데이터", sc["all"]),
        ("pinned", "★ 즐겨찾기 고정", sc["pinned"]),
        ("recent", "최근 열람 데이터", sc["recent"]),
        ("archived", "보관함 (Archived)", sc["archived"]),
    ]
    scope_nav_html = "".join(
        f'<a class="tax-nav-link" href="/market{_esc(_qs({"view": base_state["view"], "scope": code if code != "all" else ""}))}" '
        f'aria-current="{"true" if fl["scope"] == code and fl["category"] == "all" and fl["dept"] == "all" and fl["kind"] == "all" and fl["source"] == "all" else "false"}">'
        f"<span>{_esc(label)}</span>"
        f'<span class="tax-count">{int(cnt)}</span>'
        "</a>"
        for code, label, cnt in scope_items
    )

    cat_links = "".join(
        f'<a class="tax-nav-link" href="/market{_esc(_qs({"view": base_state["view"], "group_by": "category", "nav_axis": "category", "category": c["code"]}))}" '
        f'aria-current="{"true" if fl["category"] == c["code"] else "false"}">'
        f'<span>{_esc(c["name"])}</span>'
        f'<span class="tax-count">{int(c["count"])}</span>'
        "</a>"
        for c in facets["categories"]
    )
    cat_mgr_btn = (
        '<button type="button" class="btn btn--quiet rail-full-btn" data-dialog-open="category-manage-drawer">+ 업무 폴더 추가 · 정리</button>'
        if can_manage_cat
        else ""
    )

    dept_links = "".join(
        f'<a class="tax-nav-link" href="/market{_esc(_qs({"view": base_state["view"], "group_by": "dept", "nav_axis": "dept", "dept": d["code"]}))}" '
        f'aria-current="{"true" if fl["dept"] == d["code"] else "false"}">'
        f'<span>{_esc(d["name"])}</span>'
        f'<span class="tax-count">{int(d["count"])}</span>'
        "</a>"
        for d in facets["departments"]
    )

    kind_links = "".join(
        f'<a class="tax-nav-link" href="/market{_esc(_qs({"view": base_state["view"], "group_by": "kind", "nav_axis": "source", "kind": k["code"]}))}" '
        f'aria-current="{"true" if fl["kind"] == k["code"] else "false"}">'
        f'<span><code class="ds-mini-code">{_esc(k["badge"])}</code> {_esc(k["label"])}</span>'
        f'<span class="tax-count">{int(k["count"])}</span>'
        "</a>"
        for k in facets["kinds"]
    )
    src_links = "".join(
        f'<a class="tax-nav-link" href="/market{_esc(_qs({"view": base_state["view"], "group_by": "source", "nav_axis": "source", "source": s["name"]}))}" '
        f'aria-current="{"true" if fl["source"] == s["name"] else "false"}">'
        f'<span>{_esc(s["name"])}</span>'
        f'<span class="tax-count">{int(s["count"])}</span>'
        "</a>"
        for s in facets["sources"]
    )

    tag_cloud_html = "".join(
        f'<a class="ds-tag" href="/market{_esc(_qs({**base_state, "tag": "" if fl["tag"].lower() == t["tag"].lower() else t["tag"]}))}" '
        f'aria-current="{"true" if fl["tag"].lower() == t["tag"].lower() else "false"}">'
        f'#{_esc(t["tag"])} ({int(t["count"])})</a>'
        for t in facets["tags"]
    )

    collect_btn = (
        '<a class="btn btn--gold rail-full-btn" href="/market/collect">+ 새 데이터 수집 · 등록</a>'
        if user.role not in (Role.INVESTOR, Role.EXTERNAL_PARTNER)
        else ""
    )

    cat_adv_count = 1 if fl["entity_id"] != "all" else 0
    cat_total_filters = sum(
        1
        for active in (
            bool(fl["q"]),
            fl["entity_id"] != "all",
            fl["scope"] != "all",
            fl["category"] != "all",
            fl["dept"] != "all",
            fl["kind"] != "all",
            fl["source"] != "all",
            bool(fl["tag"]),
        )
        if active
    )
    cat_filter_cls = "rail-section filter-box filter-box--active" if cat_total_filters > 0 else "rail-section filter-box"
    cat_filter_badge = (
        f'<span class="filter-active-badge" role="status">● 필터 적용중 ({cat_total_filters})</span>'
        if cat_total_filters > 0
        else '<span class="filter-idle-badge">전체 조회</span>'
    )
    cat_reset_btn = (
        f'<a class="btn btn--reset-active" href="/market{_esc(_qs({"view": base_state["view"]}))}">✕ 초기화</a>'
        if cat_total_filters > 0
        else ""
    )

    sidebar_html = (
        '<aside class="market-workspace-rail no-print" aria-label="데이터 마켓 통합 검색 및 분류 사이드바">'
        f'<form method="get" action="/market" class="{cat_filter_cls}" data-ime-safe="true">'
        f"{hidden_preserves}"
        '<div class="filter-box__head">'
        '<span class="kpi-tile__label">통합 검색 · 필터</span>'
        f"{cat_filter_badge}"
        "</div>"
        '<div class="field">'
        '<label for="mk-q" class="sr-only">통합 검색어</label>'
        f'<input id="mk-q" name="q" type="search" data-market-quick-filter="true" '
        f'class="{"is-filtered-ctl" if fl["q"] else ""}" '
        f'value="{_esc(fl["q"])}" placeholder="제목, 컬럼명, 문서명, #태그...">'
        "</div>"
        '<div class="rail-btn-row">'
        '<button type="submit" class="btn btn--primary">검색</button>'
        '<button type="button" class="btn btn--compact" data-action="open-smart-from-search" data-source-input="mk-q">✦ 표로 추출</button>'
        f'<button type="button" class="btn{" btn--filter-on" if cat_adv_count > 0 else ""}" '
        'data-action="toggle-adv-filter" aria-expanded="false">'
        f'상세 필터{f" ({cat_adv_count})" if cat_adv_count > 0 else ""}</button>'
        f"{cat_reset_btn}"
        "</div>"
        '<div class="adv-filter-panel stack-tight" data-adv-filter-panel="true" hidden>'
        '<div class="field">'
        '<label for="mk-entity">허용 거점 필터</label>'
        "<select "
        f'id="mk-entity" name="entity_id" class="{"is-filtered-ctl" if fl["entity_id"] != "all" else ""}">'
        f"{ent_options}"
        "</select></div>"
        '<button type="submit" class="btn btn--primary rail-full-btn">상세 조건 적용</button>'
        "</div>"
        "</form>"
        '<div class="rail-section">'
        '<div class="kpi-tile__label">내 워크스페이스 · 자료함</div>'
        '<a class="btn btn--gold rail-full-btn" href="/market/drive">📁 폴더 자료함 (원본 엑셀·문서 편집)</a>'
        f'<nav class="tax-nav-list" aria-label="범위 필터">{scope_nav_html}</nav>'
        "</div>"
        '<div class="rail-section">'
        '<div class="kpi-tile__label">분류 탐색</div>'
        '<div class="tax-axis-tabs" role="tablist" aria-label="분류 관점 선택">'
        f'<button type="button" class="tax-axis-btn" role="tab" data-axis-tab="category" aria-selected="{"true" if nav_axis == "category" else "false"}">업무 폴더</button>'
        f'<button type="button" class="tax-axis-btn" role="tab" data-axis-tab="dept" aria-selected="{"true" if nav_axis == "dept" else "false"}">담당 부서</button>'
        f'<button type="button" class="tax-axis-btn" role="tab" data-axis-tab="source" aria-selected="{"true" if nav_axis == "source" else "false"}">소스·형태</button>'
        "</div>"
        f'<div class="stack-tight" data-axis-panel="category"{" hidden" if nav_axis != "category" else ""}>'
        f'<nav class="tax-nav-list" aria-label="업무 분류 폴더">{cat_links}</nav>'
        f"{cat_mgr_btn}"
        "</div>"
        f'<div class="stack-tight" data-axis-panel="dept"{" hidden" if nav_axis != "dept" else ""}>'
        f'<nav class="tax-nav-list" aria-label="담당 부서별 분류">{dept_links}</nav>'
        "</div>"
        f'<div class="stack-tight" data-axis-panel="source"{" hidden" if nav_axis != "source" else ""}>'
        '<div class="kpi-tile__sub">데이터 형태</div>'
        f'<nav class="tax-nav-list" aria-label="데이터 형태별 분류">{kind_links}</nav>'
        '<div class="kpi-tile__sub">원본 채널</div>'
        f'<nav class="tax-nav-list" aria-label="수집 원본별 분류">{src_links}</nav>'
        "</div>"
        "</div>"
        + (
            '<div class="rail-section">'
            '<div class="kpi-tile__label">#태그 빠른 필터</div>'
            f'<div class="ds-tag-row">{tag_cloud_html}</div>'
            "</div>"
            if tag_cloud_html
            else ""
        )
        + (f'<div class="rail-section">{collect_btn}</div>' if collect_btn else "")
        + "</aside>"
    )

    # 2. Slim Canvas Context Heading + Active Filter Chips
    context_title = "전체 데이터 마켓"
    active_chips: list[str] = []
    if fl["scope"] != "all":
        scope_lbl = dict((k, v) for k, v, _ in scope_items).get(fl["scope"], fl["scope"])
        context_title = scope_lbl
        active_chips.append(f'<a class="chip chip--gold" href="/market{_esc(_qs({**base_state, "scope": ""}))}">범위: {_esc(scope_lbl)} ✕</a>')
    if fl["category"] != "all":
        cat_lbl = next((c["name"] for c in facets["categories"] if c["code"] == fl["category"]), fl["category"])
        context_title = cat_lbl
        active_chips.append(f'<a class="chip chip--gold" href="/market{_esc(_qs({**base_state, "category": ""}))}">폴더: {_esc(cat_lbl)} ✕</a>')
    if fl["dept"] != "all":
        dept_lbl = next(
            (d["dept_name"] for d in facets["all_departments"] if d["dept_code"] == fl["dept"]),
            next((d["name"] for d in facets["departments"] if d["code"] == fl["dept"]), fl["dept"]),
        )
        if fl["category"] == "all":
            context_title = dept_lbl
        active_chips.append(f'<a class="chip chip--gold" href="/market{_esc(_qs({**base_state, "dept": ""}))}">부서: {_esc(dept_lbl)} ✕</a>')
    if fl["kind"] != "all":
        _, kind_lbl, _ = _KIND_META.get(fl["kind"], ("", fl["kind"], ""))
        active_chips.append(f'<a class="chip chip--gold" href="/market{_esc(_qs({**base_state, "kind": ""}))}">형태: {_esc(kind_lbl)} ✕</a>')
    if fl["source"] != "all":
        active_chips.append(f'<a class="chip chip--gold" href="/market{_esc(_qs({**base_state, "source": ""}))}">출처: {_esc(fl["source"])} ✕</a>')
    if fl["entity_id"] != "all":
        active_chips.append(f'<a class="chip chip--gold" href="/market{_esc(_qs({**base_state, "entity_id": ""}))}">거점: {_esc(fl["entity_id"])} ✕</a>')
    if fl["tag"]:
        active_chips.append(f'<a class="chip chip--gold" href="/market{_esc(_qs({**base_state, "tag": ""}))}">#{_esc(fl["tag"])} ✕</a>')
    if fl["q"]:
        active_chips.append(f'<a class="chip chip--gold" href="/market{_esc(_qs({**base_state, "q": ""}))}">검색: {_esc(fl["q"])} ✕</a>')

    reset_all_chip = (
        f'<a class="btn btn--quiet" href="/market{_esc(_qs({"view": base_state["view"]}))}">필터 해제</a>'
        if active_chips
        else ""
    )

    group_modes = (
        ("list", "단일 목록"),
        ("category", "폴더별 구분"),
        ("dept", "부서별 구분"),
        ("kind", "형태별 구분"),
        ("source", "출처별 구분"),
    )
    group_pills_html = "".join(
        (
            f'<a class="btn tab-btn" href="/market{_esc(_qs({**base_state, "view": "list", "group_by": ""}))}" '
            f'aria-pressed="{"true" if is_list else "false"}">{_esc(g_lbl)}</a>'
            if g_code == "list"
            else f'<a class="btn tab-btn" href="/market{_esc(_qs({**base_state, "view": "", "group_by": "" if g_code == "category" else g_code}))}" '
            f'aria-pressed="{"true" if (not is_list and group_by == g_code) else "false"}">{_esc(g_lbl)}</a>'
        )
        for g_code, g_lbl in group_modes
    )

    # 3. Taxonomy Drawers
    classify_drawers: list[str] = []
    if can_manage_tax:
        for ds in datasets:
            if ds.get("is_drive_vault"):
                continue
            classify_drawers.append(
                _render_classify_drawer(
                    dataset=ds,
                    csrf_token=csrf_token,
                    categories=facets["all_categories"],
                    departments=facets["all_departments"],
                    next_url=current_market_url,
                    dialog_id=f"cls-dlg-{ds['id']}",
                )
            )
    if can_manage_cat:
        classify_drawers.append(
            _render_category_manage_drawer(
                categories=facets["all_categories"],
                csrf_token=csrf_token,
                next_url=current_market_url,
            )
        )

    # 4. Main Data-Only Multi-Column Row Table (Zero Big Cards!)
    if not datasets:
        catalog_main_html = (
            '<div class="notice-banner" role="status">'
            "<div>선택한 분류·검색 조건에 해당하는 데이터셋이 없습니다. 좌측 필터를 조정하거나 새 데이터를 등록해 보세요.</div>"
            "</div>"
        )
    else:
        tbody_rows: list[str] = []
        show_group_dividers = (not is_list) and (len(grouped_sections) > 1)
        cap_vault_preview = (not fl["q"]) and (fl["category"] != "ref_drive_vault")
        if show_group_dividers:
            for sec in grouped_sections:
                sub_txt = f' · <span class="dir-sub-meta">{_esc(sec["subtitle"])}</span>' if sec.get("subtitle") else ""
                tbody_rows.append(
                    '<tr class="market-group-tr" data-market-group-header="true">'
                    '<td colspan="6">'
                    f'<strong>{_esc(sec["title"])}</strong> '
                    f'<span class="badge">{len(sec["items"])}종</span>'
                    f"{sub_txt}"
                    "</td></tr>"
                )
                sec_items = sec["items"]
                is_vault_sec = sec.get("key") == "ref_drive_vault" or (
                    bool(sec_items) and all(d.get("is_drive_vault") for d in sec_items)
                )
                shown_items = sec_items[:30] if (cap_vault_preview and is_vault_sec and len(sec_items) > 30) else sec_items
                for ds in shown_items:
                    tbody_rows.append(
                        _render_dataset_directory_row(
                            ds,
                            csrf_token=csrf_token,
                            current_market_url=current_market_url,
                            can_manage_taxonomy=can_manage_tax,
                        )
                    )
                if len(shown_items) < len(sec_items):
                    tbody_rows.append(
                        '<tr class="market-dir-row">'
                        f'<td colspan="6"><a class="btn btn--compact" href="/market/drive">📁 폴더 자료함에서 전체 {len(sec_items)}개 파일 · 폴더 계층 트리 모두 보기 →</a></td>'
                        "</tr>"
                    )
        else:
            shown_list = datasets[:150] if (cap_vault_preview and len(datasets) > 150) else datasets
            for ds in shown_list:
                tbody_rows.append(
                    _render_dataset_directory_row(
                        ds,
                        csrf_token=csrf_token,
                        current_market_url=current_market_url,
                        can_manage_taxonomy=can_manage_tax,
                    )
                )
            if len(shown_list) < len(datasets):
                tbody_rows.append(
                    '<tr class="market-dir-row">'
                    f'<td colspan="6"><a class="btn btn--compact" href="/market/drive">📁 폴더 자료함에서 전체 {len(datasets)}개 항목 · 폴더 계층 트리 모두 보기 →</a></td>'
                    "</tr>"
                )

        catalog_main_html = (
            '<div class="table-wrap market-dir-wrap" data-market-dir-root="true">'
            '<table class="ir-table">'
            "<thead><tr>"
            "<th>고정</th>"
            "<th>출처 · 담당</th>"
            "<th>데이터셋 제목</th>"
            "<th>핵심 요약 · 수록 항목 (컬럼 · 문서 미리보기)</th>"
            "<th>규모 · 기준일</th>"
            '<th class="no-print">열기 · 추출</th>'
            "</tr></thead>"
            f"<tbody>{''.join(tbody_rows)}</tbody>"
            "</table></div>"
        )

    drive_quick = catalog_ctx.get("drive_quick_access") or {"pinned": [], "recent": []}
    quick_pinned_links: list[str] = []
    for pd in (catalog_ctx.get("pinned_datasets") or [])[:4]:
        if pd.get("is_drive_vault"):
            quick_pinned_links.append(f'<a class="btn btn--compact" href="/market/drive/{_esc(pd["id"])}">★ {_esc(pd["title"])}</a>')
        else:
            quick_pinned_links.append(f'<a class="btn btn--compact" href="/market/{_esc(pd["id"])}">★ {_esc(pd["title"])}</a>')
    for dp in (drive_quick.get("pinned") or [])[:4]:
        href = f"/market/drive?folder={_esc(dp['id'])}" if dp.get("node_kind") == "folder" else f"/market/drive/{_esc(dp['id'])}"
        if not any(dp["id"] in lk for lk in quick_pinned_links):
            quick_pinned_links.append(f'<a class="btn btn--compact" href="{href}">★ {_esc(dp["name"])}</a>')

    quick_recent_links = [
        f'<a class="btn btn--quiet btn--compact" href="/market/drive/{_esc(dr["id"])}">{_esc(dr["name"])}</a>'
        for dr in (drive_quick.get("recent") or [])[:5]
    ]
    workbench_strip_html = ""
    if not fl["q"] and (quick_pinned_links or quick_recent_links):
        workbench_strip_html = (
            '<div class="workbench-strip no-print">'
            '<div class="workbench-strip__card">'
            '<div class="kpi-tile__label">★ 즐겨찾기 고정 자료 (바로 열기)</div>'
            f'<div class="workbench-strip__links">{"".join(quick_pinned_links) if quick_pinned_links else "<span class=status-meta>편집기 상단 ☆ 고정 버튼으로 자주 쓰는 자료를 추가하세요.</span>"}</div>'
            "</div>"
            '<div class="workbench-strip__card">'
            '<div class="kpi-tile__label">최근 작업 이어하기</div>'
            f'<div class="workbench-strip__links">{"".join(quick_recent_links) if quick_recent_links else "<span class=status-meta>최근 열람한 파일이 이곳에 표시됩니다.</span>"}</div>'
            "</div>"
            "</div>"
        )

    body = (
        '<div class="market-workspace" data-market-workspace="true">'
        f"{sidebar_html}"
        '<section class="market-workspace-main" aria-label="데이터 마켓 조회 목록">'
        '<div class="market-canvas-header">'
        '<div class="row">'
        '<button type="button" class="btn btn--quiet no-print" data-action="toggle-market-sidebar" aria-pressed="false">◀ 필터 접기</button>'
        f'<h1 class="market-canvas-title">{_esc(context_title)}</h1>'
        f'<span class="chip chip--gold">조회 <span data-market-visible-count="true">{len(datasets)}</span>종</span>'
        + "".join(active_chips)
        + reset_all_chip
        + "</div>"
        '<div class="row no-print">'
        f"{group_pills_html}"
        "</div>"
        "</div>"
        f"{workbench_strip_html}"
        f"{catalog_main_html}"
        "</section>"
        f"{''.join(classify_drawers)}"
        "</div>"
    )
    return render_shell(
        title="데이터 마켓",
        active_path="/market",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
        banner_message=banner_message,
        banner_kind=banner_kind,
        fluid=True,
    )


def _render_explorer_rail_identity(
    *,
    ds: dict[str, Any],
    is_pinned: bool,
    csrf_token: str,
    can_manage_taxonomy: bool,
    categories: list[dict[str, Any]],
    departments: list[dict[str, Any]],
) -> tuple[str, str]:
    ds_id = str(ds["id"])
    kind = str(ds["dataset_kind"])
    cat_map = {str(c["category_code"]): str(c["name"]) for c in categories}
    dept_map = {str(d["dept_code"]): str(d["dept_name"]) for d in departments}
    cat_code = str(ds.get("category_code") or "clinical_billing")
    dept_code = str(ds.get("owner_dept_code") or "ops_support")
    cat_name = cat_map.get(cat_code, cat_code)
    dept_name = dept_map.get(dept_code, dept_code)
    tags_html = "".join(
        f'<a class="ds-tag" href="/market{_esc(_qs({"tag": t}))}">#{_esc(t)}</a>'
        for t in (ds.get("tags") or [])
    )
    edit_btn = (
        '<button type="button" class="btn btn--quiet" data-dialog-open="explorer-classify-drawer">분류 편집</button>'
        if can_manage_taxonomy
        else ""
    )
    drawer_html = (
        _render_classify_drawer(
            dataset=ds,
            csrf_token=csrf_token,
            categories=categories,
            departments=departments,
            next_url=f"/market/{ds_id}",
            dialog_id="explorer-classify-drawer",
        )
        if can_manage_taxonomy
        else ""
    )
    head_html = (
        '<div class="rail-section">'
        '<div class="rail-btn-row">'
        '<a class="btn" href="/market">← 목록</a>'
        f'{_render_pin_form(ds_id, is_pinned, csrf_token, f"/market/{ds_id}")}'
        f"{edit_btn}"
        "</div>"
        '<div class="row">'
        f"{_kind_badge_html(kind)}"
        f'<span class="badge">{_esc(ds.get("refresh_cycle", "수시"))}</span>'
        f'<span class="chip">{_esc(_sens_label(ds["sensitivity"]))}</span>'
        "</div>"
        f'<h2 class="rail-ds-title">{_esc(ds["title"])}</h2>'
        f'<p class="dir-sub-meta">{_esc(ds["summary"])}</p>'
        '<div class="dir-sub-meta">'
        f'출처: <strong>{_esc(ds.get("source_channel", "-"))}</strong> · '
        f'<a href="/market{_esc(_qs({"dept": dept_code, "group_by": "dept"}))}">{_esc(dept_name)}</a> · '
        f'<a href="/market{_esc(_qs({"category": cat_code}))}">{_esc(cat_name)}</a>'
        "</div>"
        + (f'<div class="ds-tag-row">{tags_html}</div>' if tags_html else "")
        + "</div>"
    )
    return head_html, drawer_html


def render_structured_explorer_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    explorer: dict[str, Any],
    candidate_users: list[dict[str, Any]],
    categories: list[dict[str, Any]] | None = None,
    departments: list[dict[str, Any]] | None = None,
    is_pinned: bool = False,
    can_manage_taxonomy: bool = False,
    editable_workbook: dict[str, Any] | None = None,
    banner_message: str | None = None,
    banner_kind: str = "ok",
) -> str:
    """Render Wide Sidebar + Pure Data Grid Structured Explorer (Dental / MSO / Custom Table)."""
    ds = explorer["dataset"]
    ds_id = str(ds["id"])
    is_dental = bool(explorer["is_dental"])
    is_custom = bool(explorer.get("is_custom"))
    filters = explorer["filters"]
    facets = explorer["facets"]
    kpis = explorer["summary_kpis"]
    rows = explorer["rows"]
    pag = explorer["pagination"]
    pivots = explorer["pivots"]
    charts = explorer["charts_svg"]
    schema = explorer["schema_profile"]
    runs = explorer["ingest_runs"]
    grants = explorer["grants"]

    rail_identity_html, tax_drawer_html = _render_explorer_rail_identity(
        ds=ds,
        is_pinned=is_pinned,
        csrf_token=csrf_token,
        can_manage_taxonomy=can_manage_taxonomy,
        categories=categories or [],
        departments=departments or [],
    )

    export_base = {
        "entity_id": filters["entity_id"],
        "date_from": filters["date_from"],
        "date_to": filters["date_to"],
        "provider_code": filters["provider_code"],
        "q": filters["q"],
    }
    csv_href = f"/market/{ds_id}/export" + _qs({**export_base, "format": "csv"})
    json_href = f"/market/{ds_id}/export" + _qs({**export_base, "format": "json"})
    md_href = f"/market/{ds_id}/export" + _qs({**export_base, "format": "md"})

    mcp_payload = json.dumps(
        {
            "tool": "market_dataset_query",
            "arguments": {"dataset_id": ds_id, **{k: v for k, v in export_base.items() if v}},
        },
        ensure_ascii=False,
    )

    can_grant = user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE)
    grant_btn = (
        '<button type="button" class="btn" data-dialog-open="grant-access-dialog">권한 부여</button>'
        if can_grant
        else ""
    )
    grant_dlg = _render_grant_dialog(dataset=ds, csrf_token=csrf_token, candidate_users=candidate_users) if can_grant else ""

    # Compact inline KPI strip on the canvas bar (no giant 4-card block pushing data off screen)
    if is_dental:
        kpi_strip_html = (
            f'<span class="chip chip--gold">{int(kpis["total_rows"]):,}건</span>'
            f'<span class="chip">순수납 {_esc(_fmt_krw(float(kpis["primary_sum_local"])))}</span>'
            f'<span class="chip">USD ${float(kpis["primary_sum_usd"]):,.2f}</span>'
            f'<span class="chip">비급여 {float(kpis["non_covered_ratio_pct"]):.1f}%</span>'
        )
    elif is_custom:
        m_col = str(explorer.get("primary_metric_col") or "")
        st_col = str(explorer.get("status_col") or "")
        st_facets = explorer.get("status_facets") or []
        all_cnt = int(explorer.get("all_rows_count") or kpis["total_rows"])
        extra_chip = (
            f'<span class="chip">{_esc(m_col)} 합계 {float(kpis["primary_sum_local"]):,.0f}</span>'
            if m_col
            else (
                f'<span class="chip">{_esc(st_col or "구분")}: {_esc(st_facets[0]["value"])} {int(st_facets[0]["count"])}건</span>'
                if st_facets
                else ""
            )
        )
        kpi_strip_html = (
            f'<span class="chip chip--gold">표시 {int(kpis["total_rows"]):,} / {all_cnt:,}행</span>'
            f"{extra_chip}"
            f'<span class="chip">{len(explorer.get("custom_columns") or [])}컬럼 · PHI 0%</span>'
        )
    else:
        kpi_strip_html = (
            f'<span class="chip chip--gold">{int(kpis["total_rows"]):,}개월</span>'
            f'<span class="chip">매출 {_esc(_fmt_krw(float(kpis["primary_sum_local"])))}</span>'
            f'<span class="chip">EBITDA {_esc(_fmt_krw(float(kpis["ebitda_sum"])))} ({float(kpis["ebitda_margin_pct"]):.1f}%)</span>'
            f'<span class="chip">현금 {_esc(_fmt_krw(float(kpis["cash_balance"])))}</span>'
        )

    ent_opts = '<option value="all">전체 허용 거점</option>' + "".join(
        f'<option value="{_esc(e)}"{" selected" if filters["entity_id"] == e else ""}>{_esc(e)}</option>'
        for e in facets["entities"]
    )
    prov_field = ""
    status_quick_bar_html = ""
    if is_dental:
        prov_opts = '<option value="all">전체 의료진</option>' + "".join(
            f'<option value="{_esc(p)}"{" selected" if filters["provider_code"] == p else ""}>{_esc(p)}</option>'
            for p in facets["providers"]
        )
        prov_field = (
            '<div class="field"><label for="st-prov">담당 의료진</label>'
            '<select id="st-prov" name="provider_code">'
            f"{prov_opts}"
            "</select></div>"
        )
    elif is_custom and explorer.get("status_col"):
        st_col_name = str(explorer["status_col"])
        st_facets = explorer.get("status_facets") or []
        all_cnt = int(explorer.get("all_rows_count") or kpis["total_rows"])
        st_opts = '<option value="all">전체 구분</option>' + "".join(
            f'<option value="{_esc(sf["value"])}"'
            + (" selected" if filters["provider_code"] == sf["value"] else "")
            + f'>{_esc(sf["value"])} ({int(sf["count"])})</option>'
            for sf in st_facets
        )
        prov_field = (
            f'<div class="field"><label for="st-prov">{_esc(st_col_name)} 필터</label>'
            '<select id="st-prov" name="provider_code">'
            f"{st_opts}"
            "</select></div>"
        )
        if st_facets:
            pill_base = {
                "entity_id": filters["entity_id"],
                "date_from": filters["date_from"],
                "date_to": filters["date_to"],
                "q": filters["q"],
                "sort_by": filters["sort_by"],
                "sort_dir": filters["sort_dir"],
                "per_page": filters["per_page"],
                "metric": filters.get("metric", ""),
            }
            pills = [
                f'<a class="btn tab-btn" href="/market/{_esc(ds_id)}{_esc(_qs(pill_base))}" '
                f'aria-pressed="{"false" if filters["provider_code"] else "true"}">전체 ({all_cnt})</a>'
            ]
            for sf in st_facets[:8]:
                sv = str(sf["value"])
                scnt = int(sf["count"])
                is_act = filters["provider_code"] == sv
                pills.append(
                    f'<a class="btn tab-btn" href="/market/{_esc(ds_id)}{_esc(_qs({**pill_base, "provider_code": sv}))}" '
                    f'aria-pressed="{"true" if is_act else "false"}">{_esc(sv)} ({scnt})</a>'
                )
            status_quick_bar_html = (
                '<div class="status-pill-bar no-print" role="group" aria-label="상태별 빠른 필터">'
                f'<span class="kpi-tile__label">{_esc(st_col_name)} 빠른 보기:</span>'
                + "".join(pills)
                + "</div>"
            )

    sort_opts = "".join(
        f'<option value="{_esc(col)}"{" selected" if filters["sort_by"] == col else ""}>{_esc(col)}</option>'
        for col in facets["sort_columns"]
    )
    per_opts = "".join(
        f'<option value="{n}"{" selected" if int(filters["per_page"]) == n else ""}>{n}행씩 보기</option>'
        for n in (25, 50, 100)
    )

    default_sort_col = facets["sort_columns"][0] if facets["sort_columns"] else ""
    st_adv_count = sum(
        1
        for active in (
            bool(filters["provider_code"]) and filters["provider_code"] != "all",
            bool(filters["entity_id"]) and filters["entity_id"] != "all",
            bool(filters["date_from"]),
            bool(filters["date_to"]),
            bool(default_sort_col) and filters["sort_by"] != default_sort_col,
            filters["sort_dir"] != "desc",
            int(filters["per_page"]) != 25,
        )
        if active
    )
    st_total_filters = st_adv_count + (1 if filters["q"] else 0)
    st_filter_cls = "rail-section filter-box filter-box--active" if st_total_filters > 0 else "rail-section filter-box"
    st_filter_badge = (
        f'<span class="filter-active-badge" role="status">● 필터 적용중 ({st_total_filters})</span>'
        if st_total_filters > 0
        else '<span class="filter-idle-badge">전체 조회</span>'
    )
    st_reset_btn = (
        f'<a class="btn btn--reset-active" href="/market/{_esc(ds_id)}">✕ 초기화</a>'
        if st_total_filters > 0
        else ""
    )

    # Docked Left Filter & Export Sidebar (Compact Basic Search + Collapsible Advanced Filter)
    sidebar_html = (
        '<aside class="market-workspace-rail no-print" aria-label="테이블 검색 및 필터 사이드바">'
        f"{rail_identity_html}"
        f'<form method="get" action="/market/{_esc(ds_id)}" class="{st_filter_cls}" data-ime-safe="true">'
        '<div class="filter-box__head">'
        '<span class="kpi-tile__label">검색 · 필터</span>'
        f"{st_filter_badge}"
        "</div>"
        '<div class="field"><label for="st-q" class="sr-only">통합 키워드 검색</label>'
        f'<input id="st-q" name="q" type="search" class="{"is-filtered-ctl" if filters["q"] else ""}" '
        f'value="{_esc(filters["q"])}" placeholder="키워드, 번호, 가명토큰 검색..."></div>'
        '<div class="rail-btn-row">'
        '<button type="submit" class="btn btn--primary">검색</button>'
        f'<button type="button" class="btn{" btn--filter-on" if st_adv_count > 0 else ""}" '
        'data-action="toggle-adv-filter" aria-expanded="false">'
        f'상세 필터{f" ({st_adv_count})" if st_adv_count > 0 else ""}</button>'
        f"{st_reset_btn}"
        "</div>"
        '<div class="adv-filter-panel stack-tight" data-adv-filter-panel="true" hidden>'
        f"{prov_field}"
        '<div class="field"><label for="st-ent">거점 필터</label>'
        "<select "
        f'id="st-ent" name="entity_id" class="{"is-filtered-ctl" if filters["entity_id"] not in ("", "all") else ""}">'
        f"{ent_opts}"
        "</select></div>"
        '<div class="rail-two-col">'
        '<div class="field"><label for="st-from">시작일/월</label>'
        f'<input id="st-from" name="date_from" type="text" class="{"is-filtered-ctl" if filters["date_from"] else ""}" '
        f'value="{_esc(filters["date_from"])}" placeholder="YYYY-MM-DD"></div>'
        '<div class="field"><label for="st-to">종료일/월</label>'
        f'<input id="st-to" name="date_to" type="text" class="{"is-filtered-ctl" if filters["date_to"] else ""}" '
        f'value="{_esc(filters["date_to"])}" placeholder="YYYY-MM-DD"></div>'
        "</div>"
        '<div class="rail-two-col">'
        '<div class="field"><label for="st-sort">정렬 기준</label>'
        "<select "
        'id="st-sort" name="sort_by">'
        f"{sort_opts}"
        "</select></div>"
        '<div class="field"><label for="st-dir">순서</label>'
        "<select "
        'id="st-dir" name="sort_dir">'
        f'<option value="desc"{" selected" if filters["sort_dir"] == "desc" else ""}>내림차순</option>'
        f'<option value="asc"{" selected" if filters["sort_dir"] == "asc" else ""}>오름차순</option>'
        "</select></div>"
        "</div>"
        '<div class="field"><label for="st-per">표시 행 수</label>'
        "<select "
        'id="st-per" name="per_page">'
        f"{per_opts}"
        "</select></div>"
        '<button type="submit" class="btn btn--primary rail-full-btn">상세 조건 적용</button>'
        "</div>"
        "</form>"
        '<div class="rail-section">'
        '<div class="kpi-tile__label">추출 · 연동 · 관리</div>'
        '<div class="rail-btn-row">'
        f'<a class="btn btn--gold" href="{_esc(csv_href)}">CSV 추출</a>'
        f'<a class="btn" href="{_esc(json_href)}">JSON</a>'
        f'<a class="btn" href="{_esc(md_href)}">.md</a>'
        "</div>"
        '<div class="rail-btn-row">'
        '<button type="button" class="btn" data-copy-target="mcp-query-snippet">MCP 쿼리 복사</button>'
        f'<code id="mcp-query-snippet" hidden>{_esc(mcp_payload)}</code>'
        f"{grant_btn}"
        "</div>"
        '<a class="btn btn--quiet rail-full-btn" href="/market/collect">+ 추가 CSV/XLSX 업로드</a>'
        "</div>"
        "</aside>"
    )

    drawers_html: list[str] = []
    if not rows:
        grid_table_html = (
            '<div class="notice-banner" role="status">'
            "<div>현재 필터 조건에 일치하는 데이터 행이 없습니다. 좌측 사이드바에서 조건을 완화하거나 초기화를 눌러 주세요.</div>"
            "</div>"
        )
    elif is_dental:
        tr_list: list[str] = []
        for idx, r in enumerate(rows):
            dlg_id = f"row-drawer-{idx}"
            cur_sym = "¥" if str(r["currency_code"]) == "JPY" else "₩"
            tr_list.append(
                f'<tr class="market-row" data-row-dialog="{_esc(dlg_id)}">'
                f'<td>{_esc(r["paid_date"])}</td>'
                f'<td><code>{_esc(r["entity_id"])}</code></td>'
                f'<td><strong>{_esc(r["receipt_no"])}</strong></td>'
                f'<td><code>{_esc(r["patient_token"])}</code></td>'
                f'<td>{_esc(r["provider_code"])}</td>'
                f'<td>{_esc(cur_sym)}{float(r["covered_amount"]):,.0f}</td>'
                f'<td>{_esc(cur_sym)}{float(r["non_covered_amount"]):,.0f}</td>'
                f'<td><strong>{_esc(cur_sym)}{float(r["total_amount"]):,.0f}</strong></td>'
                f'<td>${float(r["amount_reporting_usd"]):,.2f}</td>'
                f'<td><button type="button" class="btn" data-dialog-open="{_esc(dlg_id)}">상세</button></td>'
                "</tr>"
            )
            kv_rows = "".join(
                f'<div class="drawer-kv-grid"><strong>{_esc(k)}</strong><code>{_esc(v)}</code></div>'
                for k, v in r.items()
            )
            drawers_html.append(
                f'<dialog class="moa-drawer" id="{_esc(dlg_id)}" aria-labelledby="{_esc(dlg_id)}-title">'
                '<div class="stack">'
                '<div class="eyebrow">SILVER LEDGER ROW INSPECTOR · ZERO-PHI</div>'
                f'<h3 id="{_esc(dlg_id)}-title" class="card__title">영수증 {_esc(r["receipt_no"])} 상세 레코드</h3>'
                '<p class="slide-lead">직접 개인식별정보(성명·연락처·주민번호)는 적재 단계에서 영구 파기되었으며 조인 가능한 가명 토큰(pt_)과 SHA-256 리니지만 보관됩니다.</p>'
                f"<div>{kv_rows}</div>"
                '<div class="row"><button type="button" class="btn" data-dialog-close="true">드로어 닫기</button></div>'
                "</div></dialog>"
            )
        grid_table_html = (
            '<div class="table-wrap"><table class="ir-table">'
            "<thead><tr>"
            "<th>수납일</th><th>거점</th><th>영수증번호</th><th>환자 가명토큰</th><th>의료진</th>"
            "<th>급여</th><th>비급여</th><th>총수납액</th><th>USD 환산</th><th>행 상세</th>"
            "</tr></thead>"
            f"<tbody>{''.join(tr_list)}</tbody></table></div>"
        )
    elif is_custom:
        disp_cols = (explorer.get("custom_columns") or [])[:9]
        th_cells = "".join(f"<th>{_esc(c.replace('_', ' '))}</th>" for c in disp_cols) + "<th>상세</th>"
        tr_list = []
        for idx, r in enumerate(rows):
            dlg_id = f"row-drawer-{idx}"
            primary_title = str(r.get(disp_cols[0]) or f"행 #{idx + 1}") if disp_cols else f"행 #{idx + 1}"
            td_cells = "".join(
                f"<td>{_format_custom_cell_html(c, r.get(c, ''), is_primary_col=(c_idx == 0))}</td>"
                for c_idx, c in enumerate(disp_cols)
            )
            tr_list.append(
                f'<tr class="market-row" data-row-dialog="{_esc(dlg_id)}">'
                f"{td_cells}"
                f'<td><button type="button" class="btn" data-dialog-open="{_esc(dlg_id)}">상세</button></td>'
                "</tr>"
            )
            kv_rows = "".join(
                f'<div class="drawer-kv-grid"><strong>{_esc(k.replace("_", " "))}</strong>'
                f"{_format_custom_cell_html(k, v, in_drawer=True)}</div>"
                for k, v in r.items()
            )
            drawers_html.append(
                f'<dialog class="moa-drawer" id="{_esc(dlg_id)}" aria-labelledby="{_esc(dlg_id)}-title">'
                '<div class="stack">'
                '<div class="eyebrow">CUSTOM DATASET ROW INSPECTOR · ZERO-PHI</div>'
                f'<h3 id="{_esc(dlg_id)}-title" class="card__title">{_esc(primary_title)}</h3>'
                f"<div>{kv_rows}</div>"
                '<div class="row"><button type="button" class="btn" data-dialog-close="true">드로어 닫기</button></div>'
                "</div></dialog>"
            )
        grid_table_html = (
            '<div class="table-wrap"><table class="ir-table">'
            f"<thead><tr>{th_cells}</tr></thead>"
            f"<tbody>{''.join(tr_list)}</tbody></table></div>"
        )
    else:
        tr_list = []
        for idx, r in enumerate(rows):
            dlg_id = f"row-drawer-{idx}"
            tr_list.append(
                f'<tr class="market-row" data-row-dialog="{_esc(dlg_id)}">'
                f'<td><strong>{_esc(r["report_month"])}</strong></td>'
                f'<td><code>{_esc(r["entity_id"])}</code></td>'
                f'<td>{_esc(_fmt_krw(float(r["revenue"])))}</td>'
                f'<td>{_esc(_fmt_krw(float(r["direct_cost"])))}</td>'
                f'<td>{_esc(_fmt_krw(float(r["opex"])))}</td>'
                f'<td><strong>{_esc(_fmt_krw(float(r["ebitda"])))}</strong></td>'
                f'<td>{_esc(_fmt_krw(float(r["cash_balance"])))}</td>'
                f'<td>{_esc(_fmt_krw(float(r["ar_overdue_30d"])))}</td>'
                f'<td><button type="button" class="btn" data-dialog-open="{_esc(dlg_id)}">상세</button></td>'
                "</tr>"
            )
            kv_rows = "".join(
                f'<div class="drawer-kv-grid"><strong>{_esc(k)}</strong><code>{_esc(v)}</code></div>'
                for k, v in r.items()
            )
            drawers_html.append(
                f'<dialog class="moa-drawer" id="{_esc(dlg_id)}" aria-labelledby="{_esc(dlg_id)}-title">'
                '<div class="stack">'
                '<div class="eyebrow">SILVER MSO ROW INSPECTOR</div>'
                f'<h3 id="{_esc(dlg_id)}-title" class="card__title">{_esc(r["entity_id"])} · {_esc(r["report_month"])} 정산 원장</h3>'
                f"<div>{kv_rows}</div>"
                '<div class="row"><button type="button" class="btn" data-dialog-close="true">드로어 닫기</button></div>'
                "</div></dialog>"
            )
        grid_table_html = (
            '<div class="table-wrap"><table class="ir-table">'
            "<thead><tr>"
            "<th>정산월</th><th>법인·거점</th><th>매출</th><th>직접원가</th><th>판관비</th>"
            "<th>EBITDA</th><th>보유 현금</th><th>30일 연체채권</th><th>행 상세</th>"
            "</tr></thead>"
            f"<tbody>{''.join(tr_list)}</tbody></table></div>"
        )

    cur_page = int(pag["page"])
    tot_pages = int(pag["total_pages"])
    page_base = {
        **export_base,
        "sort_by": filters["sort_by"],
        "sort_dir": filters["sort_dir"],
        "per_page": filters["per_page"],
        "metric": filters.get("metric", ""),
    }
    prev_btn = (
        f'<a class="btn" href="/market/{_esc(ds_id)}{_esc(_qs({**page_base, "page": cur_page - 1}))}">← 이전 페이지</a>'
        if cur_page > 1
        else ""
    )
    next_btn = (
        f'<a class="btn" href="/market/{_esc(ds_id)}{_esc(_qs({**page_base, "page": cur_page + 1}))}">다음 페이지 →</a>'
        if cur_page < tot_pages
        else ""
    )
    pagination_html = (
        '<div class="row no-print">'
        f"{prev_btn}"
        f'<span class="chip">페이지 {cur_page} / {tot_pages} (총 {int(pag["total_rows"]):,}행)</span>'
        f"{next_btn}"
        "</div>"
    )

    ent_pivot_rows = "".join(
        "<tr>"
        f'<td><code>{_esc(r["entity_id"])}</code></td>'
        f'<td>{_esc(r["currency_code"])}</td>'
        f'<td>{int(r["row_count"]):,}건</td>'
        f'<td>{float(r["primary_sum"]):,.0f}</td>'
        f'<td>${float(r["usd_sum"]):,.2f}</td>'
        "</tr>"
        for r in pivots["by_entity"]
    )
    period_pivot_rows = "".join(
        "<tr>"
        f'<td><strong>{_esc(r["period"])}</strong></td>'
        f'<td>{int(r["row_count"]):,}건</td>'
        f'<td>{float(r["primary_sum"]):,.0f}</td>'
        f'<td>${float(r["usd_sum"]):,.2f}</td>'
        "</tr>"
        for r in pivots["by_period"]
    )

    schema_rows = "".join(
        "<tr>"
        f'<td><code>{_esc(c["name"])}</code></td>'
        f'<td>{_esc(c["type"])}</td>'
        f'<td>{"필수" if c["required"] else "선택"}</td>'
        f'<td>{float(c["null_pct"]):.1f}%</td>'
        f'<td><code>{_esc(c["min_val"])}</code></td>'
        f'<td><code>{_esc(c["max_val"])}</code></td>'
        "</tr>"
        for c in schema["columns"]
    )
    run_rows = "".join(
        "<tr>"
        f'<td>{_esc(str(r["created_at"])[:19])}</td>'
        f'<td><strong>{_esc(r["filename"])}</strong></td>'
        f'<td><code>{_esc(r["actor_user_id"])}</code></td>'
        f'<td>{int(r["rows_accepted"]):,}행</td>'
        f'<td>{int(r["phi_redactions"]):,}건</td>'
        f'<td>{"통과" if int(r["dq_failed"]) == 0 else "실패"}</td>'
        f'<td><code>{_esc(str(r["lineage_sha256"])[:14])}</code></td>'
        "</tr>"
        for r in runs
    )
    formula_txt = ", ".join(f"{f.get('name')}: {f.get('expr')}" for f in schema["formulas"]) or "PHI 2중 스캔 및 스키마 프로파일 검증"

    grants_section = ""
    if can_grant and grants:
        g_rows = "".join(
            "<tr>"
            f'<td>{_esc(g["display_name"])} (<code>{_esc(g["user_id"])}</code>)</td>'
            f'<td>{_esc(g["user_role"])}</td>'
            f'<td>{_esc(str(g["expires_at"])[:19])}</td>'
            f'<td><span class="chip {"chip--ok" if g["is_active"] else ""}">{"유효" if g["is_active"] else "만료"}</span></td>'
            f'<td>{_esc(g["note"])}</td>'
            "</tr>"
            for g in grants
        )
        grants_section = (
            '<div class="stack-tight">'
            '<h3 class="card__title">한시 열람 권한(Grant) 발급 현황</h3>'
            '<div class="table-wrap"><table class="ir-table">'
            "<thead><tr><th>대상 사용자</th><th>역할</th><th>만료 시각(UTC)</th><th>상태</th><th>사유</th></tr></thead>"
            f"<tbody>{g_rows}</tbody></table></div></div>"
        )

    edit_grid_tab_btn = ""
    edit_grid_panel_html = ""
    if is_custom and can_manage_taxonomy:
        if editable_workbook is not None:
            edit_grid_tab_btn = (
                '<button type="button" class="btn tab-btn" role="tab" data-tab-target="edit-grid" aria-selected="false">'
                "엑셀형 직접 편집</button>"
            )
            edit_grid_panel_html = (
                '<section class="stack" data-tab-panel="edit-grid" hidden>'
                + render_workbook_editor_component(
                    workbook_obj=editable_workbook,
                    can_edit=True,
                    save_action_url=f"/market/{ds_id}/rows/save",
                    csrf_token=csrf_token,
                    file_title=str(ds["title"]),
                    allow_rename_file=False,
                    allow_multi_sheet=False,
                )
                + "</section>"
            )
        else:
            edit_grid_tab_btn = (
                f'<a class="btn tab-btn" href="/market/{_esc(ds_id)}">필터 해제 후 직접 편집</a>'
            )

    custom_metric_panel_html = ""
    if is_custom and explorer.get("metric_columns"):
        metric_cols = explorer.get("metric_columns") or []
        sel_metric = str(explorer.get("selected_metric") or explorer.get("primary_metric_col") or "")
        m_pills = "".join(
            f'<a class="btn tab-btn" href="/market/{_esc(ds_id)}{_esc(_qs({**page_base, "metric": m["name"]}))}" '
            f'aria-pressed="{"true" if m["name"] == sel_metric else "false"}">{_esc(m["name"])}</a>'
            for m in metric_cols
        )
        m_type_labels = {"currency": "통화/금액", "percent": "비율(%)", "number": "수치"}
        m_rows_html = "".join(
            "<tr>"
            f'<td><strong>{_esc(m["name"])}</strong>{" <span class=\"chip chip--gold\">선택됨</span>" if m["name"] == sel_metric else ""}</td>'
            f'<td>{_esc(m_type_labels.get(str(m["semantic_type"]), "수치"))}</td>'
            f'<td class="num">{int(m["count"]):,}건</td>'
            f'<td class="num">{float(m["sum"]):,.2f}</td>'
            f'<td class="num">{float(m["avg"]):,.2f}</td>'
            f'<td class="num">{float(m["min"]):,.2f}</td>'
            f'<td class="num">{float(m["max"]):,.2f}</td>'
            "</tr>"
            for m in metric_cols
        )
        custom_metric_panel_html = (
            '<div class="card stack-tight">'
            '<div class="status-pill-bar no-print" role="group" aria-label="분석 지표 컬럼 선택">'
            '<span class="kpi-tile__label">분석 지표 전환:</span>'
            f"{m_pills}"
            "</div>"
            '<h3 class="card__title">다중 수치 지표 자동 요약 (합계 · 평균 · 최소 · 최대)</h3>'
            '<div class="table-wrap"><table class="ir-table">'
            "<thead><tr><th>지표 컬럼</th><th>유형</th><th class=\"num\">유효 건수</th><th class=\"num\">합계</th><th class=\"num\">평균</th><th class=\"num\">최솟값</th><th class=\"num\">최댓값</th></tr></thead>"
            f"<tbody>{m_rows_html}</tbody></table></div>"
            "</div>"
        )

    custom_metric_panel_html = ""
    if is_custom and explorer.get("metric_columns"):
        metric_cols = explorer.get("metric_columns") or []
        sel_metric = str(explorer.get("selected_metric") or explorer.get("primary_metric_col") or "")
        m_pills = "".join(
            f'<a class="btn tab-btn" href="/market/{_esc(ds_id)}{_esc(_qs({**page_base, "metric": m["name"]}))}" '
            f'aria-pressed="{"true" if m["name"] == sel_metric else "false"}">{_esc(m["name"])}</a>'
            for m in metric_cols
        )
        m_type_labels = {"currency": "통화/금액", "percent": "비율(%)", "number": "수치"}
        m_rows_html = "".join(
            "<tr>"
            f'<td><strong>{_esc(m["name"])}</strong>{" <span class=\"chip chip--gold\">선택됨</span>" if m["name"] == sel_metric else ""}</td>'
            f'<td>{_esc(m_type_labels.get(str(m["semantic_type"]), "수치"))}</td>'
            f'<td class="num">{int(m["count"]):,}건</td>'
            f'<td class="num">{float(m["sum"]):,.2f}</td>'
            f'<td class="num">{float(m["avg"]):,.2f}</td>'
            f'<td class="num">{float(m["min"]):,.2f}</td>'
            f'<td class="num">{float(m["max"]):,.2f}</td>'
            "</tr>"
            for m in metric_cols
        )
        custom_metric_panel_html = (
            '<div class="card stack-tight">'
            '<div class="status-pill-bar no-print" role="group" aria-label="분석 지표 컬럼 선택">'
            '<span class="kpi-tile__label">분석 지표 전환:</span>'
            f"{m_pills}"
            "</div>"
            '<h3 class="card__title">다중 수치 지표 자동 요약 (합계 · 평균 · 최소 · 최대)</h3>'
            '<div class="table-wrap"><table class="ir-table">'
            "<thead><tr><th>지표 컬럼</th><th>유형</th><th class=\"num\">유효 건수</th><th class=\"num\">합계</th><th class=\"num\">평균</th><th class=\"num\">최솟값</th><th class=\"num\">최댓값</th></tr></thead>"
            f"<tbody>{m_rows_html}</tbody></table></div>"
            "</div>"
        )

    body = (
        '<div class="market-workspace" data-market-workspace="true">'
        f"{sidebar_html}"
        '<section class="market-workspace-main" aria-label="정형 데이터 조회 영역">'
        '<div class="market-canvas-header">'
        '<div class="row">'
        '<button type="button" class="btn btn--quiet no-print" data-action="toggle-market-sidebar" aria-pressed="false">◀ 필터 접기</button>'
        f'<h1 class="market-canvas-title">{_esc(ds["title"])}</h1>'
        f"{kpi_strip_html}"
        + (
            f'<span class="filter-active-badge" role="status">● 필터 적용중 ({st_total_filters})</span>'
            if st_total_filters > 0
            else ""
        )
        + "</div>"
        '<div class="tab-bar no-print" role="tablist" aria-label="정형 데이터셋 탐색 뷰 전환">'
        '<button type="button" class="btn tab-btn" role="tab" data-tab-target="grid" aria-selected="true">데이터 그리드</button>'
        f"{edit_grid_tab_btn}"
        '<button type="button" class="btn tab-btn" role="tab" data-tab-target="pivot" aria-selected="false">집계 · 차트</button>'
        '<button type="button" class="btn tab-btn" role="tab" data-tab-target="schema" aria-selected="false">스키마 · 이력</button>'
        "</div>"
        "</div>"
        '<section class="stack" data-tab-panel="grid">'
        f"{status_quick_bar_html}"
        f"{grid_table_html}"
        f"{pagination_html}"
        "</section>"
        f"{edit_grid_panel_html}"
        '<section class="stack" data-tab-panel="pivot" hidden>'
        f"{custom_metric_panel_html}"
        '<div class="grid-2">'
        f'<article class="card stack"><h3 class="card__title">{_esc(charts["primary_title"])}</h3>{charts["primary_svg"]}</article>'
        f'<article class="card stack"><h3 class="card__title">{_esc(charts["secondary_title"])}</h3>{charts["secondary_svg"]}</article>'
        "</div>"
        f'<article class="card stack"><h3 class="card__title">{_esc(charts["trend_title"])}</h3>{charts["trend_svg"]}</article>'
        '<div class="grid-2">'
        '<div class="stack-tight"><h3 class="card__title">구분·거점별 피벗 집계표</h3>'
        '<div class="table-wrap"><table class="ir-table">'
        "<thead><tr><th>구분·거점</th><th>통화</th><th>건수</th><th>합계</th><th>USD 환산</th></tr></thead>"
        f"<tbody>{ent_pivot_rows}</tbody></table></div></div>"
        '<div class="stack-tight"><h3 class="card__title">기간(월)별 피벗 집계표</h3>'
        '<div class="table-wrap"><table class="ir-table">'
        "<thead><tr><th>기간</th><th>건수</th><th>합계</th><th>USD 환산</th></tr></thead>"
        f"<tbody>{period_pivot_rows}</tbody></table></div></div>"
        "</div>"
        "</section>"
        '<section class="stack" data-tab-panel="schema" hidden>'
        '<div class="row">'
        f'<span class="chip">폐기(Drop) 컬럼: {_esc(", ".join(schema["drop_columns"]) or "없음")}</span>'
        f'<span class="chip">가명화(pt_) 컬럼: {_esc(", ".join(schema["pseudonymize_columns"]) or "없음")}</span>'
        f'<span class="chip chip--gold">검증 규칙: {_esc(formula_txt)}</span>'
        "</div>"
        '<div class="table-wrap"><table class="ir-table">'
        "<thead><tr><th>컬럼명</th><th>데이터 타입</th><th>필수</th><th>Null 비율</th><th>최솟값</th><th>최댓값</th></tr></thead>"
        f"<tbody>{schema_rows}</tbody></table></div>"
        '<div class="stack-tight">'
        '<h3 class="card__title">최근 업로드 · 적재 검증 이력</h3>'
        '<div class="table-wrap"><table class="ir-table">'
        "<thead><tr><th>시각(UTC)</th><th>원본 파일명</th><th>실행자</th><th>반영 행수</th><th>PHI 마스킹</th><th>검증 상태</th><th>리니지 해시</th></tr></thead>"
        f"<tbody>{run_rows}</tbody></table></div>"
        "</div>"
        f"{grants_section}"
        "</section>"
        "</section>"
        f"{''.join(drawers_html)}"
        f"{grant_dlg}"
        f"{tax_drawer_html}"
        "</div>"
    )
    return render_shell(
        title=str(ds["title"]),
        active_path="/market",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
        banner_message=banner_message,
        banner_kind=banner_kind,
        fluid=True,
    )


def render_wiki_explorer_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    explorer: dict[str, Any],
    departments: list[dict[str, Any]],
    candidate_users: list[dict[str, Any]],
    categories: list[dict[str, Any]] | None = None,
    is_pinned: bool = False,
    can_manage_taxonomy: bool = False,
    banner_message: str | None = None,
    banner_kind: str = "ok",
) -> str:
    """Render Wide Sidebar + Master-Detail Wiki Reader without nested outer card clutter."""
    ds = explorer["dataset"]
    ds_id = str(ds["id"])
    filters = explorer["filters"]
    items = explorer["items"]
    selected = explorer["selected_doc"]
    rendered = explorer["rendered_doc"]

    rail_identity_html, tax_drawer_html = _render_explorer_rail_identity(
        ds=ds,
        is_pinned=is_pinned,
        csrf_token=csrf_token,
        can_manage_taxonomy=can_manage_taxonomy,
        categories=categories or [],
        departments=departments,
    )

    exp_qs = {
        "q": filters["q"],
        "source_type": filters["source_type"] if filters["source_type"] != "all" else "",
        "dept_code": filters["dept_code"] if filters["dept_code"] != "all" else "",
    }
    md_href = f"/market/{ds_id}/export" + _qs({**exp_qs, "format": "md"})
    csv_href = f"/market/{ds_id}/export" + _qs({**exp_qs, "format": "csv"})
    json_href = f"/market/{ds_id}/export" + _qs({**exp_qs, "format": "json"})

    can_grant = user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE)
    grant_btn = (
        '<button type="button" class="btn" data-dialog-open="grant-access-dialog">권한 부여</button>'
        if can_grant
        else ""
    )
    grant_dlg = _render_grant_dialog(dataset=ds, csrf_token=csrf_token, candidate_users=candidate_users) if can_grant else ""

    src_opts = "".join(
        f'<option value="{_esc(k)}"{" selected" if filters["source_type"] == k else ""}>{_esc(lbl)}</option>'
        for k, lbl in (
            ("all", "전체 문서 소스"),
            ("notion", "Notion 위키"),
            ("gdrive", "Google Drive 문서"),
            ("figma", "Figma 디자인"),
            ("daou", "다우오피스 결재·문서"),
            ("jandi", "잔디 토픽 기록"),
            ("file", "직접 업로드 문서"),
        )
    )
    dept_opts = '<option value="all">전체 부서</option>' + "".join(
        f'<option value="{_esc(d["dept_code"])}"{" selected" if filters["dept_code"] == d["dept_code"] else ""}>{_esc(d["dept_name"])}</option>'
        for d in departments
    )

    wk_adv_count = sum(1 for v in (filters["source_type"], filters["dept_code"]) if v not in ("", "all"))
    wk_total_filters = wk_adv_count + (1 if filters["q"] else 0)
    wk_filter_cls = "rail-section filter-box filter-box--active" if wk_total_filters > 0 else "rail-section filter-box"
    wk_filter_badge = (
        f'<span class="filter-active-badge" role="status">● 필터 적용중 ({wk_total_filters})</span>'
        if wk_total_filters > 0
        else '<span class="filter-idle-badge">전체 조회</span>'
    )
    wk_reset_btn = (
        f'<a class="btn btn--reset-active" href="/market/{_esc(ds_id)}">✕ 초기화</a>'
        if wk_total_filters > 0
        else ""
    )

    sidebar_html = (
        '<aside class="market-workspace-rail no-print" aria-label="문서 검색 및 필터 사이드바">'
        f"{rail_identity_html}"
        f'<form method="get" action="/market/{_esc(ds_id)}" class="{wk_filter_cls}" data-ime-safe="true">'
        '<div class="filter-box__head">'
        '<span class="kpi-tile__label">본문 검색 · 필터</span>'
        f"{wk_filter_badge}"
        "</div>"
        '<div class="field"><label for="wk-q" class="sr-only">본문 · 제목 통합 검색</label>'
        f'<input id="wk-q" name="q" type="search" class="{"is-filtered-ctl" if filters["q"] else ""}" '
        f'value="{_esc(filters["q"])}" placeholder="본문·제목 키워드 검색..."></div>'
        '<div class="rail-btn-row">'
        '<button type="submit" class="btn btn--primary">검색</button>'
        f'<button type="button" class="btn{" btn--filter-on" if wk_adv_count > 0 else ""}" '
        'data-action="toggle-adv-filter" aria-expanded="false">'
        f'상세 필터{f" ({wk_adv_count})" if wk_adv_count > 0 else ""}</button>'
        f"{wk_reset_btn}"
        "</div>"
        '<div class="adv-filter-panel stack-tight" data-adv-filter-panel="true" hidden>'
        '<div class="field"><label for="wk-src">문서 소스</label>'
        "<select "
        f'id="wk-src" name="source_type" class="{"is-filtered-ctl" if filters["source_type"] not in ("", "all") else ""}">'
        f"{src_opts}"
        "</select></div>"
        '<div class="field"><label for="wk-dept">수집 부서</label>'
        "<select "
        f'id="wk-dept" name="dept_code" class="{"is-filtered-ctl" if filters["dept_code"] not in ("", "all") else ""}">'
        f"{dept_opts}"
        "</select></div>"
        '<button type="submit" class="btn btn--primary rail-full-btn">상세 조건 적용</button>'
        "</div>"
        "</form>"
        '<div class="rail-section">'
        '<div class="kpi-tile__label">추출 · 수집 · 권한</div>'
        '<div class="rail-btn-row">'
        f'<a class="btn btn--gold" href="{_esc(md_href)}">통합 .md</a>'
        f'<a class="btn" href="{_esc(csv_href)}">CSV</a>'
        f'<a class="btn" href="{_esc(json_href)}">JSON</a>'
        "</div>"
        + (f'<div class="rail-btn-row">{grant_btn}</div>' if grant_btn else "")
        + '<a class="btn btn--quiet rail-full-btn" href="/market/collect">+ 새 문서 · 노션 수집</a>'
        "</div>"
        "</aside>"
    )

    if not items:
        split_html = (
            '<div class="notice-banner" role="status">'
            "<div>조건에 일치하는 문서가 없습니다. 좌측 검색어를 지우거나 데이터 수집 화면에서 문서를 동기화해 보세요.</div>"
            "</div>"
        )
        dir_table_html = split_html
    else:
        subkind_counts = explorer.get("subkind_counts") or {}
        subfilter_btns = [
            f'<button type="button" class="btn tab-btn" data-wiki-subfilter="all" aria-pressed="true">전체 ({len(items)})</button>'
        ]
        for sk_code in ("project", "handover", "meeting", "daily"):
            sk_cnt = int(subkind_counts.get(sk_code, 0))
            if sk_cnt > 0:
                sk_lbl = DOC_SUBKIND_LABELS.get(sk_code, sk_code)
                subfilter_btns.append(
                    f'<button type="button" class="btn tab-btn" data-wiki-subfilter="{_esc(sk_code)}" '
                    f'aria-pressed="false">{_esc(sk_lbl)} ({sk_cnt})</button>'
                )
        subfilter_bar_html = (
            '<div class="quick-chip-row">' + "".join(subfilter_btns) + "</div>"
            if len(subfilter_btns) > 2
            else ""
        )

        sidebar_links: list[str] = []
        table_rows: list[str] = []
        for it in items:
            it_id = str(it["id"])
            is_cur = selected is not None and str(selected["id"]) == it_id
            doc_href = f"/market/{ds_id}" + _qs({**exp_qs, "doc": it_id})
            sk_code = str(it.get("doc_subkind") or "project")
            sk_lbl = str(it.get("doc_subkind_label") or DOC_SUBKIND_LABELS.get(sk_code, "문서"))
            excerpt = str(it.get("clean_excerpt") or "")
            search_blob = f"{it['title']} {excerpt} {sk_lbl}".lower()
            sidebar_links.append(
                f'<a class="market-doc-item" href="{_esc(doc_href)}" '
                f'data-doc-subkind="{_esc(sk_code)}" data-doc-search="{_esc(search_blob)}" '
                f'aria-current="{"true" if is_cur else "false"}">'
                '<div class="feature-card__top">'
                f'<span class="badge">{_esc(sk_lbl)}</span>'
                f'<span class="dir-sub-meta">{_esc(str(it.get("updated_at") or "")[:10])}</span>'
                "</div>"
                f'<div><strong>{_esc(it["title"])}</strong></div>'
                f'<div class="wiki-doc-excerpt">{_esc(excerpt)}</div>'
                "</a>"
            )
            table_rows.append(
                f'<tr class="market-dir-row" data-row-href="{_esc(doc_href)}">'
                f'<td><span class="badge">{_esc(it["source_type"])}</span> · <span class="badge">{_esc(sk_lbl)}</span></td>'
                f'<td><strong><a class="dir-title-link" href="{_esc(doc_href)}">{_esc(it["title"])}</a></strong></td>'
                f'<td><div class="dir-summary-line">{_esc(excerpt)}</div></td>'
                f'<td>{_esc(str(it.get("updated_at") or "")[:10])}</td>'
                "</tr>"
            )

        if selected is not None:
            toc_items = rendered.get("toc") or []
            toc_html = ""
            if len(toc_items) >= 2:
                toc_links = "".join(
                    f'<a class="ds-tag" href="#{_esc(t["id"])}">{_esc(t["text"])}</a>'
                    for t in toc_items[:14]
                )
                toc_html = (
                    '<nav class="md-toc no-print" aria-label="문서 목차 바로가기">'
                    '<div class="kpi-tile__label">목차 바로가기</div>'
                    f'<div class="ds-tag-row">{toc_links}</div>'
                    "</nav>"
                )

            prev_id = str(explorer.get("prev_doc_id") or "")
            next_id = str(explorer.get("next_doc_id") or "")
            sel_idx = int(explorer.get("selected_index") or 1)
            prev_ctrl = (
                f'<a class="btn" href="/market/{_esc(ds_id)}{_esc(_qs({**exp_qs, "doc": prev_id}))}">← 이전 문서</a>'
                if prev_id
                else '<span class="chip">첫 문서</span>'
            )
            next_ctrl = (
                f'<a class="btn" href="/market/{_esc(ds_id)}{_esc(_qs({**exp_qs, "doc": next_id}))}">다음 문서 →</a>'
                if next_id
                else '<span class="chip">마지막 문서</span>'
            )

            doc_meta = rendered.get("meta") or {}
            src_url = str(doc_meta.get("source_url") or "").strip()
            ext_lbl = (
                "원본 Drive ↗"
                if "drive.google.com" in src_url
                else ("원본 Notion ↗" if "notion" in src_url else "원본 열기 ↗")
            )
            ext_link_btn = (
                f'<a class="btn" href="{_esc(src_url)}" target="_blank" rel="noopener noreferrer">{_esc(ext_lbl)}</a>'
                if src_url.startswith(("https://", "http://")) and " " not in src_url
                else ""
            )
            classify_label = next(
                (str(it.get("doc_subkind_label") or "") for it in items if str(it["id"]) == str(selected["id"])),
                "문서",
            )
            dept_meta = str(doc_meta.get("dept") or "").strip()
            dept_chip = f'<span class="chip">부서: {_esc(dept_meta)}</span>' if dept_meta else ""
            todo_total = int(rendered.get("todo_total") or 0)
            todo_done = int(rendered.get("todo_done") or 0)
            todo_chip = (
                f'<span class="chip chip--gold">체크리스트 {todo_done}/{todo_total} 완료</span>'
                if todo_total > 0
                else ""
            )
            read_mins = int(rendered.get("reading_minutes") or 1)

            reader_pane = (
                '<article class="wiki-reader-surface stack market-wiki-reader">'
                '<div class="wiki-reader-toolbar no-print">'
                '<div class="row">'
                f"{prev_ctrl}"
                f'<span class="chip chip--gold">{sel_idx} / {len(items)}</span>'
                f"{next_ctrl}"
                "</div>"
                '<div class="row">'
                '<button type="button" class="btn tab-btn" data-action="toggle-wiki-focus" aria-pressed="false">넓게 읽기</button>'
                '<button type="button" class="btn tab-btn" data-action="toggle-wiki-large" aria-pressed="false">글자 크게</button>'
                f"{ext_link_btn}"
                f'<a class="btn btn--quiet" href="/archive/{_esc(selected["id"])}">단독 페이지</a>'
                "</div>"
                "</div>"
                '<div class="doc-props-bar">'
                f'<span class="chip chip--gold">{_esc(classify_label)}</span>'
                f"{dept_chip}"
                f'<span class="chip">읽기 약 {read_mins}분</span>'
                f"{todo_chip}"
                f'<span class="chip">{_esc(_sens_label(selected["sensitivity"]))}</span>'
                '<span class="chip chip--ok">PHI 0%</span>'
                f'<span class="chip">갱신 {_esc(str(selected.get("updated_at") or "")[:10])}</span>'
                "</div>"
                f'<h2 class="slide-title">{_esc(selected["title"])}</h2>'
                f"{toc_html}"
                f'<div class="md-prose" data-wiki-prose="true">{rendered["html"]}</div>'
                "</article>"
            )
        else:
            reader_pane = '<article class="wiki-reader-surface"><p>좌측 목록에서 열람할 문서를 선택해 주세요.</p></article>'

        split_html = (
            '<div class="market-split-view" data-wiki-split="true">'
            '<aside class="wiki-list-pane stack-tight market-wiki-sidebar no-print" aria-label="컬렉션 문서 목록">'
            '<div class="feature-card__top">'
            f'<div class="kpi-tile__label">문서 목록 (<span data-wiki-visible-count="true">{len(items)}</span>/{len(items)}건)</div>'
            "</div>"
            f"{subfilter_bar_html}"
            '<div class="field">'
            '<label for="wk-quick-filter">목록 내 즉시 필터</label>'
            '<input id="wk-quick-filter" type="search" data-wiki-quick-search="true" placeholder="제목·요약 즉시 필터링...">'
            "</div>"
            f'<div class="market-doc-list" data-wiki-doc-list="true">{"".join(sidebar_links)}</div>'
            "</aside>"
            f"{reader_pane}"
            "</div>"
        )
        dir_table_html = (
            '<div class="table-wrap"><table class="ir-table">'
            "<thead><tr><th>출처 · 분류</th><th>문서 제목</th><th>핵심 요약 미리보기</th><th>갱신일</th></tr></thead>"
            f"<tbody>{''.join(table_rows)}</tbody></table></div>"
        )

    body = (
        '<div class="market-workspace" data-market-workspace="true">'
        f"{sidebar_html}"
        '<section class="market-workspace-main" aria-label="문서 위키 조회 영역">'
        '<div class="market-canvas-header">'
        '<div class="row">'
        '<button type="button" class="btn btn--quiet no-print" data-action="toggle-market-sidebar" aria-pressed="false">◀ 필터 접기</button>'
        f'<h1 class="market-canvas-title">{_esc(ds["title"])}</h1>'
        f'<span class="chip chip--gold">총 {len(items)}문서</span>'
        "</div>"
        '<div class="tab-bar no-print" role="tablist" aria-label="문서 컬렉션 뷰 전환">'
        '<button type="button" class="btn tab-btn" role="tab" data-tab-target="wiki-split" aria-selected="true">2단 위키 리더</button>'
        '<button type="button" class="btn tab-btn" role="tab" data-tab-target="wiki-table" aria-selected="false">줄 단위 요약 일람표</button>'
        "</div>"
        "</div>"
        f'<section class="stack" data-tab-panel="wiki-split">{split_html}</section>'
        f'<section class="stack" data-tab-panel="wiki-table" hidden>{dir_table_html}</section>'
        "</section>"
        f"{grant_dlg}"
        f"{tax_drawer_html}"
        "</div>"
    )
    return render_shell(
        title=str(ds["title"]),
        active_path="/market",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
        banner_message=banner_message,
        banner_kind=banner_kind,
        fluid=True,
    )


def render_chat_explorer_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    explorer: dict[str, Any],
    candidate_users: list[dict[str, Any]],
    categories: list[dict[str, Any]] | None = None,
    departments: list[dict[str, Any]] | None = None,
    is_pinned: bool = False,
    can_manage_taxonomy: bool = False,
    banner_message: str | None = None,
    banner_kind: str = "ok",
) -> str:
    """Render Wide Sidebar + Chat Timeline / Row Table Explorer."""
    ds = explorer["dataset"]
    ds_id = str(ds["id"])
    filters = explorer["filters"]
    only_dec = bool(filters["only_decisions"])
    q_val = str(filters["q"])
    date_groups = explorer["date_groups"]
    messages = explorer["messages"]

    rail_identity_html, tax_drawer_html = _render_explorer_rail_identity(
        ds=ds,
        is_pinned=is_pinned,
        csrf_token=csrf_token,
        can_manage_taxonomy=can_manage_taxonomy,
        categories=categories or [],
        departments=departments or [],
    )

    exp_qs = {"q": q_val, "only_decisions": "1" if only_dec else ""}
    md_href = f"/market/{ds_id}/export" + _qs({**exp_qs, "format": "md"})
    csv_href = f"/market/{ds_id}/export" + _qs({**exp_qs, "format": "csv"})
    json_href = f"/market/{ds_id}/export" + _qs({**exp_qs, "format": "json"})

    all_toggle_href = f"/market/{ds_id}" + _qs({"q": q_val})
    dec_toggle_href = f"/market/{ds_id}" + _qs({"q": q_val, "only_decisions": "1"})

    can_grant = user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE)
    grant_btn = (
        '<button type="button" class="btn" data-dialog-open="grant-access-dialog">권한 부여</button>'
        if can_grant
        else ""
    )
    grant_dlg = _render_grant_dialog(dataset=ds, csrf_token=csrf_token, candidate_users=candidate_users) if can_grant else ""

    ch_adv_count = 1 if only_dec else 0
    ch_total_filters = ch_adv_count + (1 if q_val else 0)
    ch_filter_cls = "rail-section filter-box filter-box--active" if ch_total_filters > 0 else "rail-section filter-box"
    ch_filter_badge = (
        f'<span class="filter-active-badge" role="status">● 필터 적용중 ({ch_total_filters})</span>'
        if ch_total_filters > 0
        else '<span class="filter-idle-badge">전체 조회</span>'
    )
    ch_reset_btn = (
        f'<a class="btn btn--reset-active" href="/market/{_esc(ds_id)}">✕ 초기화</a>'
        if ch_total_filters > 0
        else ""
    )

    sidebar_html = (
        '<aside class="market-workspace-rail no-print" aria-label="대화 검색 및 필터 사이드바">'
        f"{rail_identity_html}"
        f'<form method="get" action="/market/{_esc(ds_id)}" class="{ch_filter_cls}" data-ime-safe="true">'
        + ('<input type="hidden" name="only_decisions" value="1">' if only_dec else "")
        + '<div class="filter-box__head">'
        '<span class="kpi-tile__label">대화 검색 · 필터</span>'
        f"{ch_filter_badge}"
        "</div>"
        '<div class="field"><label for="ch-q" class="sr-only">메시지 · 화자 · 채널 검색</label>'
        f'<input id="ch-q" name="q" type="search" class="{"is-filtered-ctl" if q_val else ""}" '
        f'value="{_esc(q_val)}" placeholder="확정, 단가, 예약, 승인..."></div>'
        '<div class="rail-btn-row">'
        '<button type="submit" class="btn btn--primary">검색</button>'
        f'<button type="button" class="btn{" btn--filter-on" if ch_adv_count > 0 else ""}" '
        'data-action="toggle-adv-filter" aria-expanded="false">'
        f'상세 필터{f" ({ch_adv_count})" if ch_adv_count > 0 else ""}</button>'
        f"{ch_reset_btn}"
        "</div>"
        '<div class="adv-filter-panel stack-tight" data-adv-filter-panel="true" hidden>'
        f'<a class="btn tab-btn" href="{_esc(all_toggle_href)}" aria-pressed="{"false" if only_dec else "true"}">전체 대화 보기</a>'
        f'<a class="btn tab-btn" href="{_esc(dec_toggle_href)}" aria-pressed="{"true" if only_dec else "false"}">주요 결정사항만 보기</a>'
        "</div>"
        "</form>"
        '<div class="rail-section">'
        '<div class="kpi-tile__label">추출 · 권한</div>'
        '<div class="rail-btn-row">'
        f'<a class="btn btn--gold" href="{_esc(md_href)}">대화록 .md</a>'
        f'<a class="btn" href="{_esc(csv_href)}">CSV</a>'
        f'<a class="btn" href="{_esc(json_href)}">JSON</a>'
        "</div>"
        + (f'<div class="rail-btn-row">{grant_btn}</div>' if grant_btn else "")
        + "</div>"
        "</aside>"
    )

    if not date_groups:
        timeline_html = (
            '<div class="notice-banner" role="status">'
            "<div>조건에 일치하는 대화 메시지가 없습니다. 좌측에서 전체 대화 보기로 전환하거나 대화를 수집해 보세요.</div>"
            "</div>"
        )
        table_html = timeline_html
    else:
        group_blocks: list[str] = []
        for grp in date_groups:
            bubbles: list[str] = []
            for m in grp["messages"]:
                dec_cls = " chat-bubble--decision" if m["is_decision"] else ""
                dec_chip = '<span class="chip chip--gold">주요 결정사항</span>' if m["is_decision"] else ""
                bubbles.append(
                    f'<div class="chat-bubble chat-bubble--bot{dec_cls}">'
                    '<div class="chat-meta">'
                    f'<strong>{_esc(m["speaker"])}</strong>'
                    f'<span>{_esc(m["msg_time"])}</span>'
                    f'<span class="badge">{_esc(m["channel"])}</span>'
                    f'<span>{_esc(m["channel_title"])}</span>'
                    f"{dec_chip}"
                    "</div>"
                    f'<div>{_esc(m["text"])}</div>'
                    "</div>"
                )
            group_blocks.append(
                '<div class="chat-feed">'
                f'<div class="chat-date-divider">{_esc(grp["msg_date"])} ({len(grp["messages"])}건)</div>'
                f"{''.join(bubbles)}"
                "</div>"
            )
        timeline_html = '<div class="stack">' + "".join(group_blocks) + "</div>"

        t_rows = "".join(
            "<tr>"
            f'<td>{_esc(m["msg_date"])} {_esc(m["msg_time"])}</td>'
            f'<td><span class="badge">{_esc(m["channel"])}</span> {_esc(m["channel_title"])}</td>'
            f'<td><strong>{_esc(m["speaker"])}</strong></td>'
            f'<td>{"결정사항" if m["is_decision"] else "일반 대화"}</td>'
            f'<td>{_esc(m["text"])}</td>'
            "</tr>"
            for m in messages
        )
        table_html = (
            '<div class="table-wrap"><table class="ir-table">'
            "<thead><tr><th>일시</th><th>출처 · 채널</th><th>화자</th><th>구분</th><th>핵심 메시지 내용</th></tr></thead>"
            f"<tbody>{t_rows}</tbody></table></div>"
        )

    body = (
        '<div class="market-workspace" data-market-workspace="true">'
        f"{sidebar_html}"
        '<section class="market-workspace-main" aria-label="대화 데이터 조회 영역">'
        '<div class="market-canvas-header">'
        '<div class="row">'
        '<button type="button" class="btn btn--quiet no-print" data-action="toggle-market-sidebar" aria-pressed="false">◀ 필터 접기</button>'
        f'<h1 class="market-canvas-title">{_esc(ds["title"])}</h1>'
        f'<span class="chip chip--gold">표시 {int(explorer["total_messages"])}건</span>'
        "</div>"
        '<div class="tab-bar no-print" role="tablist" aria-label="대화 컬렉션 뷰 전환">'
        '<button type="button" class="btn tab-btn" role="tab" data-tab-target="chat-thread" aria-selected="true">줄 단위 일람표</button>'
        '<button type="button" class="btn tab-btn" role="tab" data-tab-target="chat-timeline" aria-selected="false">날짜별 타임라인</button>'
        "</div>"
        "</div>"
        f'<section class="stack" data-tab-panel="chat-thread">{table_html}</section>'
        f'<section class="stack" data-tab-panel="chat-timeline" hidden>{timeline_html}</section>'
        "</section>"
        f"{grant_dlg}"
        f"{tax_drawer_html}"
        "</div>"
    )
    return render_shell(
        title=str(ds["title"]),
        active_path="/market",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
        banner_message=banner_message,
        banner_kind=banner_kind,
        fluid=True,
    )


def render_market_collect_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    recent_runs: list[dict[str, Any]],
    categories: list[dict[str, Any]] | None = None,
    departments: list[dict[str, Any]] | None = None,
    sync_status: dict[str, Any] | None = None,
    banner_message: str | None = None,
    banner_kind: str = "ok",
) -> str:
    """Render Unified Data Market Intake Hub (/market/collect) with Taxonomy & Custom Dataset Creation."""
    contract_opts = '<option value="dental_billing">기존 원장 반영 — 치과 거점별 수납 원장 (dental_billing)</option>'
    if user.role not in (Role.CLINIC_LEAD, Role.STAFF):
        contract_opts += '<option value="mso_monthly">기존 원장 반영 — 전사 MSO 월간 손익 원장 (mso_monthly)</option>'
    contract_opts += '<option value="custom_table">+ 새 커스텀 정형 데이터셋 등록 (자유 컬럼 CSV · XLSX)</option>'

    cat_opts = "".join(
        f'<option value="{_esc(c["category_code"])}">{_esc(c["name"])}</option>'
        for c in (categories or [])
        if not int(c.get("is_archived") or 0)
    )
    dept_opts = "".join(
        f'<option value="{_esc(d["dept_code"])}">{_esc(d["dept_name"])}</option>'
        for d in (departments or [])
    )
    cycle_opts = "".join(
        f'<option value="{_esc(cy)}"{" selected" if cy == "일별" else ""}>{_esc(cy)}</option>'
        for cy in VALID_REFRESH_CYCLES
    )

    run_rows = "".join(
        "<tr>"
        f'<td>{_esc(str(r["created_at"])[:19])}</td>'
        f'<td><a href="/market/{_esc(r["dataset_id"])}"><code>{_esc(r["dataset_id"])}</code></a></td>'
        f'<td><strong>{_esc(r["filename"])}</strong></td>'
        f'<td>{int(r["rows_accepted"]):,}행</td>'
        f'<td>{int(r["phi_redactions"]):,}건</td>'
        f'<td><span class="chip {"chip--ok" if int(r["dq_failed"]) == 0 else ""}">{"통과" if int(r["dq_failed"]) == 0 else "거부됨"}</span></td>'
        "</tr>"
        for r in recent_runs
    )
    history_html = (
        '<div class="table-wrap"><table class="ir-table">'
        "<thead><tr><th>시각(UTC)</th><th>대상 데이터셋</th><th>업로드 파일</th><th>반영 행수</th><th>PHI 가명화·제거</th><th>검증 상태</th></tr></thead>"
        f"<tbody>{run_rows}</tbody></table></div>"
        if recent_runs
        else '<div class="notice-banner"><div>아직 업로드 이력이 없습니다.</div></div>'
    )

    sync_info = sync_status or {}
    last_sync_txt = str(sync_info.get("last_synced_at") or "아직 실행 이력 없음")[:19].replace("T", " ")
    inbox_cnt = int(sync_info.get("inbox_file_count") or 0)
    sync_card_html = (
        '<div class="card stack">'
        '<div class="feature-card__top">'
        '<div><div class="eyebrow">PERIODIC INCREMENTAL SYNC · SHA-256 DEDUP</div>'
        '<h3 class="card__title">주기적 증분 동기화 &amp; 로컬 인박스(inbox_drop) 자동 수집</h3></div>'
        f'<span class="chip">최근 동기화: {_esc(last_sync_txt)} · 대기 파일 {inbox_cnt}건</span>'
        "</div>"
        f'<p class="feature-card__desc">연결된 Notion·텔레그램 커넥터와 로컬 인박스(<code>{_esc(sync_info.get("inbox_dir") or "inbox_drop")}</code>)의 신규·변경 파일만 SHA-256 비교로 중복 없이 자동 적재합니다.</p>'
        '<form method="post" action="/collector/sync-all" class="row">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<input type="hidden" name="next" value="/market/collect">'
        '<button type="submit" class="btn btn--gold">지금 전체 증분 동기화 실행</button>'
        "</form>"
        "</div>"
    )

    body = (
        '<div class="stack">'
        '<section class="slide-frame stack">'
        '<div class="slide-accent-bar"></div>'
        '<div class="slide-header">'
        "<div>"
        '<div class="eyebrow">UNIFIED DATA INTAKE · TAXONOMY &amp; ODCS GATE</div>'
        '<h1 class="slide-title">데이터 수집 · 분류 등록 — 원장 · 커스텀 표 · 노션 · 메신저</h1>'
        '<p class="slide-lead">수집 시점에 업무 폴더·담당 부서·갱신 주기·#태그를 함께 지정하면 데이터가 수백 개로 늘어나도 데이터 마켓에서 즉시 분류·탐색됩니다.</p>'
        "</div>"
        '<div class="row no-print">'
        '<a class="btn" href="/market">데이터 마켓 카탈로그 보기 →</a>'
        "</div>"
        "</div>"
        '<div class="tab-bar no-print" role="tablist" aria-label="데이터 수집 유형 전환">'
        '<button type="button" class="btn tab-btn" role="tab" data-tab-target="collect-struct" aria-selected="true">① 정형 테이블 · 커스텀 엑셀 등록 (CSV · XLSX)</button>'
        '<button type="button" class="btn tab-btn" role="tab" data-tab-target="collect-unstruct" aria-selected="false">② 노션 · 텔레그램 · 카톡 · 문서 수집</button>'
        "</div>"
        '<section class="stack" data-tab-panel="collect-struct">'
        '<div class="grid-2">'
        '<article class="card stack">'
        '<h3 class="card__title">표준 계약 원장 템플릿 내려받기</h3>'
        '<p class="feature-card__desc">치과 수납·MSO 손익 표준 양식입니다. 자유 컬럼 엑셀(마케팅 상담표, 기공 단가표, 재고표 등)은 아래에서 <strong>새 커스텀 정형 데이터셋 등록</strong>을 선택해 바로 올릴 수 있습니다.</p>'
        '<div class="row">'
        '<a class="btn" href="/market/templates/dental_billing.csv">치과 수납 원장 템플릿 (.csv)</a>'
        '<a class="btn" href="/market/templates/mso_monthly.csv">MSO 월간 손익 템플릿 (.csv)</a>'
        "</div>"
        "</article>"
        '<article class="card stack">'
        '<h3 class="card__title">자동 PHI 가명화 · 분류 태깅 안내</h3>'
        '<p class="feature-card__desc">환자명·주민번호·연락처는 자동 폐기되고 환자번호는 <code>pt_</code> 가명 토큰으로 변환됩니다. 등록 후에도 카탈로그에서 폴더·부서·#태그를 언제든 바꿀 수 있습니다.</p>'
        '<div class="row"><span class="chip chip--ok">UTF-8 / CP949 / .xlsx 자동 인식</span><span class="chip">자유 컬럼 커스텀 테이블 지원</span></div>'
        "</article>"
        "</div>"
        '<form method="post" action="/market/collect/structured" enctype="multipart/form-data" class="card stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<div class="form-grid">'
        '<div class="field"><label for="col-contract">적재 방식 · 대상 데이터셋</label>'
        '<select id="col-contract" name="contract_id" data-contract-selector="true">'
        f"{contract_opts}"
        "</select></div>"
        '<div class="field"><label for="col-file">CSV 또는 Excel(.xlsx) 파일 선택</label>'
        '<input id="col-file" name="data_file" type="file" accept=".csv,.xlsx" required></div>'
        "</div>"
        '<div class="card stack" data-custom-ds-fields="true" hidden>'
        '<div class="kpi-tile__label">새 커스텀 데이터셋 기본 정보</div>'
        '<div class="form-grid">'
        '<div class="field"><label for="col-title">새 데이터셋 이름</label>'
        '<input id="col-title" name="custom_title" type="text" placeholder="예: 강남점 5월 초진 상담·마케팅 유입표"></div>'
        '<div class="field"><label for="col-sens">열람 보안 등급</label>'
        '<select id="col-sens" name="sensitivity">'
        '<option value="L3_INTERNAL">사내 공유 (내부 구성원 열람)</option>'
        '<option value="L2_ENTITY_RESTRICTED">지점·경영 전용 (허용 거점만 열람)</option>'
        "</select></div>"
        "</div>"
        '<div class="field"><label for="col-sum">한 줄 설명</label>'
        '<input id="col-sum" name="custom_summary" type="text" placeholder="예: 채널별 상담 예약·동의 건수 및 예상 비급여 매출 집계"></div>'
        "</div>"
        '<div class="form-grid">'
        '<div class="field"><label for="col-cat">업무 분류 폴더</label>'
        '<select id="col-cat" name="category_code">'
        '<option value="">기본 폴더 유지 (또는 선택)</option>'
        f"{cat_opts}"
        "</select></div>"
        '<div class="field"><label for="col-dept">담당 부서</label>'
        '<select id="col-dept" name="owner_dept_code">'
        '<option value="">기본 담당 부서 유지 (또는 선택)</option>'
        f"{dept_opts}"
        "</select></div>"
        '<div class="field"><label for="col-src">원본 수집 채널 표기</label>'
        '<input id="col-src" name="source_channel" type="text" placeholder="예: 마케팅 CRM 엑셀, EMR 수납 CSV"></div>'
        '<div class="field"><label for="col-cyc">갱신 주기</label>'
        '<select id="col-cyc" name="refresh_cycle">'
        f"{cycle_opts}"
        "</select></div>"
        "</div>"
        '<div class="field"><label for="col-tags">#태그 지정 (쉼표로 구분 — 검색·분류 필터에 즉시 반영)</label>'
        '<input id="col-tags" name="tags" type="text" placeholder="예: 상담퍼널, 마케팅, 월간실적"></div>'
        '<div class="row">'
        '<button type="submit" class="btn btn--primary">검증 후 데이터 마켓에 적재하기</button>'
        "</div>"
        "</form>"
        '<div class="card stack">'
        '<h3 class="card__title">최근 정형 데이터 적재 로그</h3>'
        f"{history_html}"
        "</div>"
        "</section>"
        '<section class="stack" data-tab-panel="collect-unstruct" hidden>'
        f"{sync_card_html}"
        '<div class="grid-3">'
        '<a class="feature-card" href="/collector">'
        '<div class="feature-card__top"><h3 class="card__title">Notion · 부서 ZIP 수집기</h3><span class="badge">DOC 위키 연결</span></div>'
        '<p class="feature-card__desc">부서별 Notion 트리 API 동기화 또는 Markdown/HTML/CSV ZIP 내보내기를 중복 없이 수집해 부서·폴더별 문서 위키 컬렉션에 반영합니다.</p>'
        '<span class="chip">부서 수집기 열기 →</span>'
        "</a>"
        '<a class="feature-card" href="/messenger">'
        '<div class="feature-card__top"><h3 class="card__title">텔레그램 · 카톡 .txt 수집</h3><span class="badge">MSG 타임라인 연결</span></div>'
        '<p class="feature-card__desc">공식 텔레그램 봇 메시지나 카카오톡 대화 내보내기(.txt)를 수집해 회의·의사결정 채널 타임라인 뷰로 연결합니다.</p>'
        '<span class="chip">메신저 수집 열기 →</span>'
        "</a>"
        '<a class="feature-card" href="/account">'
        '<div class="feature-card__top"><h3 class="card__title">내 API 토큰 · OAuth 연결</h3><span class="badge">개인 연동</span></div>'
        '<p class="feature-card__desc">개인 Notion OAuth, 텔레그램 Bot, Figma, 다우오피스, 잔디 연동을 등록하고 원클릭 동기화를 관리합니다.</p>'
        '<span class="chip">내 연동 설정 →</span>'
        "</a>"
        "</div>"
        "</section>"
        "</section>"
        "</div>"
    )
    return render_shell(
        title="데이터 수집",
        active_path="/market/collect",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
        banner_message=banner_message,
        banner_kind=banner_kind,
    )
