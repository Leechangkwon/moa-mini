"""Google Drive-style Folder Vault Explorer, Permission Share Modal, and In-App Excel/Doc/Slide Editor Views."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from apps.core.authz import Role, UserPrincipal
from apps.web.markdown_view import render_markdown_to_safe_html
from apps.web.views import _esc, render_shell

_NODE_BADGES: dict[str, tuple[str, str, str]] = {
    "folder": ("FLD", "폴더", "ds-kind-badge--wiki"),
    "workbook": ("XLS", "엑셀 시트", "ds-kind-badge--table"),
    "document": ("DOC", "문서", "ds-kind-badge--wiki"),
    "presentation": ("PPT", "슬라이드", "ds-kind-badge--chat"),
    "pdf": ("PDF", "PDF 문서", "ds-kind-badge--table"),
    "image": ("IMG", "이미지", "ds-kind-badge--chat"),
    "binary": ("FILE", "원본 파일", "ds-kind-badge--wiki"),
}

_VISIBILITY_LABELS: dict[str, str] = {
    "restricted": "권한 지정 (비공개·공유대상만)",
    "department": "부서 공유",
    "internal": "사내 전체 열람",
}

_ACCESS_LABELS: dict[str, str] = {
    "owner": "소유자 (열람·편집·권한관리)",
    "editor": "편집자 (열람·직접수정)",
    "viewer": "열람자 (읽기·다운로드 전용)",
}


def _qs(params: dict[str, Any]) -> str:
    clean = {k: str(v) for k, v in params.items() if v is not None and str(v) != "" and str(v) != "all"}
    return ("?" + urlencode(clean)) if clean else ""


def _col_letter(col_idx: int) -> str:
    out = ""
    n = col_idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def _node_badge_html(kind: str, *, short: bool = False) -> str:
    mono, lbl, cls = _NODE_BADGES.get(kind, ("FIL", kind, "ds-kind-badge--wiki"))
    if short:
        return (
            f'<span class="ds-kind-badge {_esc(cls)}" title="{_esc(lbl)}">'
            f'<span class="ds-kind-mono">{_esc(mono)}</span>'
            "</span>"
        )
    return (
        f'<span class="ds-kind-badge {_esc(cls)}">'
        f'<span class="ds-kind-mono">{_esc(mono)}</span>'
        f"<span>{_esc(lbl)}</span>"
        "</span>"
    )


def render_workbook_editor_component(
    *,
    workbook_obj: dict[str, Any],
    can_edit: bool,
    save_action_url: str,
    csrf_token: str,
    file_title: str,
    allow_rename_file: bool = True,
    allow_multi_sheet: bool = True,
    node_id: str = "",
    base_version: int = 1,
    compact_app_bar: bool = False,
) -> str:
    """Render pure-DOM Strict-CSP Excel-like Multi-Sheet Grid Viewer & Editor."""
    sheets = workbook_obj.get("sheets") or [{"name": "Sheet1", "rows": [["" for _ in range(5)]]}]
    first_sheet = sheets[0]
    first_rows = first_sheet.get("rows") or [[""]]
    first_merges = first_sheet.get("merges") if isinstance(first_sheet.get("merges"), list) else []
    first_styles = first_sheet.get("styles") if isinstance(first_sheet.get("styles"), dict) else {}
    first_formulas = first_sheet.get("formulas") if isinstance(first_sheet.get("formulas"), dict) else {}
    col_count = max((len(r) for r in first_rows), default=4)

    total_formulas = sum(
        len(sh.get("formulas")) for sh in sheets if isinstance(sh, dict) and isinstance(sh.get("formulas"), dict)
    )
    total_merges = sum(
        len(sh.get("merges")) for sh in sheets if isinstance(sh, dict) and isinstance(sh.get("merges"), list)
    )

    merge_anchor_map: dict[tuple[int, int], tuple[int, int]] = {}
    covered_cells: set[tuple[int, int]] = set()
    for m in first_merges:
        if isinstance(m, list) and len(m) == 4:
            mr, mc, mrs, mcs = int(m[0]), int(m[1]), int(m[2]), int(m[3])
            if mrs > 1 or mcs > 1:
                merge_anchor_map[(mr, mc)] = (mrs, mcs)
                for dr in range(mrs):
                    for dc in range(mcs):
                        if dr == 0 and dc == 0:
                            continue
                        covered_cells.add((mr + dr, mc + dc))

    has_rich_styles = bool(first_styles)
    th_letters = '<th class="wb-corner">#</th>' + "".join(
        f'<th class="wb-col-hdr">{_esc(_col_letter(c_i))}</th>' for c_i in range(col_count)
    )
    ssr_trs: list[str] = []
    for r_i, row in enumerate(first_rows[:220]):
        tds = [f'<th class="wb-row-hdr">{r_i + 1}</th>']
        for c_i in range(col_count):
            if (r_i, c_i) in covered_cells:
                continue
            ckey = f"{r_i},{c_i}"
            val = str(row[c_i] if c_i < len(row) and row[c_i] is not None else "")
            cls_parts = ["wb-cell"]
            if r_i == 0 and not has_rich_styles:
                cls_parts.append("wb-cell--head")
            st_str = str(first_styles.get(ckey) or "")
            if st_str:
                for tok in st_str.split():
                    cls_parts.append(f"wb-st-{tok}")
            if ckey in first_formulas:
                cls_parts.append("wb-cell--formula")
            span_attrs = ""
            if (r_i, c_i) in merge_anchor_map:
                rs, cs = merge_anchor_map[(r_i, c_i)]
                if rs > 1:
                    span_attrs += f' rowspan="{rs}"'
                if cs > 1:
                    span_attrs += f' colspan="{cs}"'
            tds.append(
                f'<td class="{" ".join(cls_parts)}" data-r="{r_i}" data-c="{c_i}"{span_attrs}>{_esc(val)}</td>'
            )
        ssr_trs.append("<tr>" + "".join(tds) + "</tr>")

    sheet_tabs_html = "".join(
        f'<button type="button" class="btn tab-btn wb-sheet-tab" role="tab" '
        f'data-wb-sheet-idx="{idx}" aria-selected="{"true" if idx == 0 else "false"}" '
        f'title="{_esc(sh.get("name") or f"Sheet{idx + 1}")}">'
        f'{_esc(sh.get("name") or f"Sheet{idx + 1}")}</button>'
        for idx, sh in enumerate(sheets)
    )

    payload_json = json.dumps(workbook_obj, ensure_ascii=False)

    edit_controls_html = ""
    save_form_html = ""
    presence_html = (
        '<div class="wb-collab-presence no-print" data-wb-collab-presence="true" aria-live="polite"></div>'
        if node_id
        else ""
    )
    if can_edit:
        edit_controls_html = (
            '<div class="wb-ribbon no-print" role="toolbar" aria-label="스프레드시트 서식 및 편집 도구">'
            '<div class="wb-tool-group">'
            '<button type="button" class="wb-tool-btn" data-wb-action="undo" title="실행 취소 (Ctrl+Z)">↶</button>'
            '<button type="button" class="wb-tool-btn" data-wb-action="redo" title="다시 실행 (Ctrl+Y)">↷</button>'
            '<button type="button" class="wb-tool-btn" data-wb-action="toggle-find" aria-pressed="false" title="찾기 및 바꾸기 (Ctrl+F)">🔍 찾기</button>'
            '</div>'
            '<div class="wb-tool-group">'
            '<button type="button" class="wb-tool-btn" data-wb-action="toggle-bold" title="굵게"><strong>B</strong></button>'
            '<button type="button" class="wb-tool-btn" data-wb-action="toggle-italic" title="기울임"><em>I</em></button>'
            '<button type="button" class="wb-tool-btn" data-wb-action="align-left" title="왼쪽 정렬">좌</button>'
            '<button type="button" class="wb-tool-btn" data-wb-action="align-center" title="가운데 정렬">중</button>'
            '<button type="button" class="wb-tool-btn" data-wb-action="align-right" title="오른쪽 정렬">우</button>'
            '</div>'
            '<div class="wb-tool-group">'
            '<details class="action-menu" data-popover-menu="true">'
            '<summary class="wb-tool-btn" title="글자색">글자색 ▾</summary>'
            '<div class="action-menu__panel"><div class="wb-swatch-grid">'
            '<button type="button" class="wb-swatch-btn" data-wb-action="fg-default">기본</button>'
            '<button type="button" class="wb-swatch-btn wb-st-fg-accent" data-wb-action="fg-accent">강조</button>'
            '<button type="button" class="wb-swatch-btn wb-st-fg-green" data-wb-action="fg-green">녹색</button>'
            '<button type="button" class="wb-swatch-btn wb-st-fg-danger" data-wb-action="fg-danger">적색</button>'
            '<button type="button" class="wb-swatch-btn wb-st-fg-muted" data-wb-action="fg-muted">흐림</button>'
            '<button type="button" class="wb-swatch-btn wb-st-bg-dark wb-st-fg-white" data-wb-action="fg-white">흰색</button>'
            '</div></div></details>'
            '<details class="action-menu" data-popover-menu="true">'
            '<summary class="wb-tool-btn" title="채우기 색상">배경색 ▾</summary>'
            '<div class="action-menu__panel"><div class="wb-swatch-grid">'
            '<button type="button" class="wb-swatch-btn" data-wb-action="fill-none">없음</button>'
            '<button type="button" class="wb-swatch-btn wb-st-bg-subtle" data-wb-action="fill-subtle">연회색</button>'
            '<button type="button" class="wb-swatch-btn wb-st-bg-yellow" data-wb-action="fill-yellow">노랑</button>'
            '<button type="button" class="wb-swatch-btn wb-st-bg-blue" data-wb-action="fill-blue">파랑</button>'
            '<button type="button" class="wb-swatch-btn wb-st-bg-green" data-wb-action="fill-green">초록</button>'
            '<button type="button" class="wb-swatch-btn wb-st-bg-accent" data-wb-action="fill-accent">주황</button>'
            '<button type="button" class="wb-swatch-btn wb-st-bg-gold" data-wb-action="fill-gold">골드</button>'
            '<button type="button" class="wb-swatch-btn wb-st-bg-dark" data-wb-action="fill-dark">진남색</button>'
            '</div></div></details>'
            '<details class="action-menu" data-popover-menu="true">'
            '<summary class="wb-tool-btn" title="셀 테두리">테두리 ▾</summary>'
            '<div class="action-menu__panel">'
            '<button type="button" class="nav-popover-item" data-wb-action="bd-box">모든 테두리</button>'
            '<button type="button" class="nav-popover-item" data-wb-action="bd-outer">굵은 외곽선</button>'
            '<button type="button" class="nav-popover-item" data-wb-action="bd-double">합계 이중 하단선</button>'
            '<button type="button" class="nav-popover-item" data-wb-action="bd-bottom">하단선</button>'
            '<button type="button" class="nav-popover-item" data-wb-action="bd-clear">테두리 지우기</button>'
            '</div></details>'
            '</div>'
            '<div class="wb-tool-group">'
            '<button type="button" class="wb-tool-btn" data-wb-action="toggle-merge" aria-pressed="false" title="선택 범위 셀 병합 또는 분할">병합</button>'
            '<button type="button" class="wb-tool-btn" data-wb-action="fmt-comma" title="천단위 콤마">1,000</button>'
            '<button type="button" class="wb-tool-btn" data-wb-action="fmt-percent" title="백분율">%</button>'
            '<button type="button" class="wb-tool-btn" data-wb-action="fmt-krw" title="원화 (₩)">₩</button>'
            '<button type="button" class="wb-tool-btn" data-wb-action="fmt-dec2" title="소수 둘째자리">.00</button>'
            '<button type="button" class="wb-tool-btn" data-wb-action="fill-clear" title="서식 초기화">서식해제</button>'
            '</div>'
            '<div class="wb-tool-group">'
            '<details class="action-menu" data-popover-menu="true">'
            '<summary class="wb-tool-btn" title="행과 열 추가·삽입·삭제">행·열 ▾</summary>'
            '<div class="action-menu__panel">'
            '<button type="button" class="nav-popover-item" data-wb-action="add-row">맨 아래 행 추가</button>'
            '<button type="button" class="nav-popover-item" data-wb-action="insert-row-above">현재 위치 위에 행 삽입</button>'
            '<button type="button" class="nav-popover-item nav-popover-item--danger" data-wb-action="delete-row">선택 행 삭제</button>'
            '<hr class="nav-popover-sep">'
            '<button type="button" class="nav-popover-item" data-wb-action="add-col">맨 오른쪽 열 추가</button>'
            '<button type="button" class="nav-popover-item" data-wb-action="insert-col-left">현재 위치 왼쪽에 열 삽입</button>'
            '<button type="button" class="nav-popover-item nav-popover-item--danger" data-wb-action="delete-col">선택 열 삭제</button>'
            '</div></details>'
            '<details class="action-menu" data-popover-menu="true">'
            '<summary class="wb-tool-btn" title="행·열 틀 고정">틀고정 ▾</summary>'
            '<div class="action-menu__panel">'
            '<button type="button" class="nav-popover-item" data-wb-action="freeze-none">틀 고정 해제</button>'
            '<button type="button" class="nav-popover-item" data-wb-action="freeze-r1">첫 행(1행) 고정</button>'
            '<button type="button" class="nav-popover-item" data-wb-action="freeze-rcur">현재 선택 행까지 고정</button>'
            '<button type="button" class="nav-popover-item" data-wb-action="freeze-c1">첫 열(A열) 고정</button>'
            '<button type="button" class="nav-popover-item" data-wb-action="freeze-r1c1">1행 + A열 동시 고정</button>'
            '</div></details>'
            '<button type="button" class="wb-tool-btn" data-wb-action="toggle-filter-row" aria-pressed="false" title="열 정렬 및 값 필터 토글">필터·정렬</button>'
            '<button type="button" class="wb-tool-btn" data-wb-action="autofit-cols" title="내용 길이에 맞춰 열 너비 자동 맞춤">↔ 열맞춤</button>'
            '</div>'
            "</div>"
        )
        rename_input_html = (
            '<div class="field wb-title-field">'
            '<label for="wb-file-name" class="sr-only">파일 이름</label>'
            f'<input id="wb-file-name" name="name" type="text" value="{_esc(file_title)}" aria-label="파일 이름">'
            "</div>"
            if allow_rename_file
            else ""
        )
        fx_chip_txt = (
            f"병합 {total_merges} · 수식 {total_formulas:,}"
            if (total_formulas > 0 or total_merges > 0)
            else "실시간 수식 지원"
        )
        save_form_html = (
            ""
            if compact_app_bar
            else (
                f'<form method="post" action="{_esc(save_action_url)}" class="wb-save-bar no-print" '
                'data-wb-save-form="true" data-ime-safe="true">'
                f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
                f'<input type="hidden" name="base_version" value="{int(base_version)}" data-wb-base-version-input="true">'
                '<textarea name="content_json" data-wb-hidden-json="true" hidden></textarea>'
                f"{rename_input_html}"
                '<div class="field wb-note-field">'
                '<label for="wb-change-note" class="sr-only">변경 메모</label>'
                '<input id="wb-change-note" name="change_note" type="text" placeholder="수정 메모 (선택)">'
                "</div>"
                f'<span class="status-meta">{_esc(fx_chip_txt)}</span>'
                '<span class="status-meta" data-wb-dirty-badge="true"><span class="status-dot status-dot--ok"></span>변경 없음</span>'
                f"{presence_html}"
                '<button type="submit" class="btn btn--primary btn--compact">변경사항 저장</button>'
                "</form>"
            )
        )
    elif not compact_app_bar:
        save_form_html = (
            '<div class="wb-save-bar no-print">'
            '<span class="status-meta">열람 전용 권한 (직접 편집은 소유자에게 편집자 권한을 요청하세요)</span>'
            f"{presence_html}"
            "</div>"
        )

    add_sheet_btn = (
        '<button type="button" class="wb-tool-btn wb-tool-btn--icon" data-wb-action="add-sheet" '
        'title="새 시트 추가" aria-label="새 시트 추가">+</button>'
        if (can_edit and allow_multi_sheet)
        else ""
    )
    sheet_mut_items = (
        '<hr class="nav-popover-sep">'
        '<button type="button" class="nav-popover-item" data-wb-action="rename-sheet">시트 이름 변경</button>'
        '<button type="button" class="nav-popover-item" data-wb-action="duplicate-sheet">현재 시트 복제</button>'
        '<button type="button" class="nav-popover-item" data-wb-action="move-sheet-left">왼쪽으로 이동</button>'
        '<button type="button" class="nav-popover-item" data-wb-action="move-sheet-right">오른쪽으로 이동</button>'
        '<hr class="nav-popover-sep">'
        '<button type="button" class="nav-popover-item nav-popover-item--danger" data-wb-action="delete-sheet">현재 시트 삭제</button>'
        if (can_edit and allow_multi_sheet)
        else ""
    )
    initial_jump_btns = "".join(
        f'<button type="button" class="nav-popover-item" data-wb-jump-sheet="{idx}" '
        f'aria-pressed="{"true" if idx == 0 else "false"}">{_esc(sh.get("name") or f"Sheet{idx + 1}")}</button>'
        for idx, sh in enumerate(sheets)
    )
    sheet_menu_html = (
        f"{add_sheet_btn}"
        '<details class="action-menu action-menu--up" data-popover-menu="true" data-wb-sheet-menu="true">'
        f'<summary class="wb-tool-btn" title="전체 시트 바로가기 및 관리">☰ <span data-wb-sheet-count="true">{len(sheets)}</span>개 ▴</summary>'
        '<div class="action-menu__panel">'
        f'<div class="wb-sheet-jump-list" data-wb-sheet-jump-list="true">{initial_jump_btns}</div>'
        f"{sheet_mut_items}"
        "</div></details>"
        '<button type="button" class="wb-tool-btn wb-tool-btn--icon" data-wb-tab-scroll="prev" title="시트 탭 왼쪽으로 스크롤" aria-label="시트 탭 왼쪽으로 스크롤">◀</button>'
        '<button type="button" class="wb-tool-btn wb-tool-btn--icon" data-wb-tab-scroll="next" title="시트 탭 오른쪽으로 스크롤" aria-label="시트 탭 오른쪽으로 스크롤">▶</button>'
    )
    init_fx_cnt = len(first_formulas)
    init_status_txt = f"셀 A1 · 시트 1/{len(sheets)}" + (f" · 수식 {init_fx_cnt:,}개" if init_fx_cnt > 0 else "")

    find_bar_html = (
        '<div class="wb-find-bar no-print" data-wb-find-bar="true" hidden>'
        '<label for="wb-find-q" class="sr-only">찾을 내용</label>'
        '<input id="wb-find-q" type="text" placeholder="찾을 내용 (Ctrl+F)" data-wb-find-input="true">'
        '<label for="wb-replace-q" class="sr-only">바꿀 내용</label>'
        '<input id="wb-replace-q" type="text" placeholder="바꿀 내용" data-wb-replace-input="true">'
        '<label class="status-meta"><input type="checkbox" data-wb-find-all-sheets="true"> 전체 시트</label>'
        '<span class="status-meta" data-wb-find-count="true">0 / 0</span>'
        '<button type="button" class="btn btn--quiet btn--compact" data-wb-find-act="prev">이전</button>'
        '<button type="button" class="btn btn--quiet btn--compact" data-wb-find-act="next">다음</button>'
        + (
            '<button type="button" class="btn btn--compact" data-wb-find-act="replace">바꾸기</button>'
            '<button type="button" class="btn btn--compact" data-wb-find-act="replace-all">모두 바꾸기</button>'
            if can_edit
            else ""
        )
        + '<button type="button" class="btn btn--quiet btn--compact" data-wb-find-act="close">닫기</button>'
        "</div>"
    )

    formula_readonly = "" if can_edit else " readonly"
    fx_badge_html = (
        '<button type="button" class="wb-fx-badge" data-wb-action="open-fx-helper" '
        'title="엑셀 함수 검색 및 삽입 (FILTER · XLOOKUP · SUMIFS 등 115+ 함수)" aria-label="엑셀 함수 도우미 열기">fx</button>'
        if can_edit
        else '<span class="wb-fx-badge" aria-hidden="true">fx</span>'
    )
    command_strip_html = (
        '<div class="wb-command-strip no-print">'
        f"{edit_controls_html}"
        '<div class="wb-formula-bar">'
        '<span class="wb-cell-coord" data-wb-coord="true">A1</span>'
        f"{fx_badge_html}"
        '<div class="wb-formula-wrap">'
        '<label for="wb-formula-input" class="sr-only">선택 셀 값 또는 엑셀 수식 편집</label>'
        f'<input id="wb-formula-input" class="wb-formula-input" type="text" data-wb-formula="true"{formula_readonly} '
        'placeholder="셀 값 또는 수식 입력 (예: =su 입력 후 Tab 자동완성, =FILTER(A2:D20, C2:C20=&quot;완료&quot;))">'
        '<div class="wb-fn-suggest" data-wb-fn-suggest="true" hidden></div>'
        "</div>"
        "</div>"
        "</div>"
    )
    sheet_dialog_html = (
        '<dialog class="moa-dialog no-print" data-wb-sheet-dialog="true" aria-labelledby="wb-sheet-dlg-title">'
        '<form method="dialog" class="stack" data-wb-sheet-dlg-form="true">'
        '<div class="eyebrow">WORKSHEET MANAGER</div>'
        '<h3 id="wb-sheet-dlg-title" class="card__title" data-wb-sheet-dlg-title="true">시트 이름 지정</h3>'
        '<div class="field"><label for="wb-sheet-dlg-name">시트 이름 (최대 31자)</label>'
        '<input id="wb-sheet-dlg-name" type="text" maxlength="31" required data-wb-sheet-dlg-input="true"></div>'
        '<div class="row">'
        '<button type="submit" class="btn btn--primary" data-wb-sheet-dlg-submit="true">확인</button>'
        '<button type="button" class="btn" data-dialog-close="true">취소</button>'
        "</div></form></dialog>"
        if (can_edit and allow_multi_sheet)
        else ""
    )
    fx_dialog_html = (
        '<dialog class="moa-dialog wb-fx-dialog no-print" data-wb-fx-dialog="true" aria-labelledby="wb-fx-dlg-title">'
        '<div class="stack">'
        '<div class="row">'
        '<div><div class="eyebrow">EXCEL FORMULA INTELLISENSE · 115+ FUNCTIONS</div>'
        '<h3 id="wb-fx-dlg-title" class="card__title">엑셀 함수 검색 · 삽입 도우미</h3></div>'
        '<button type="button" class="btn btn--quiet" data-dialog-close="true">닫기</button>'
        "</div>"
        '<div class="field"><label for="wb-fx-search" class="sr-only">함수 검색</label>'
        '<input id="wb-fx-search" type="search" data-wb-fx-search="true" '
        'placeholder="함수명 또는 기능 검색 (예: FILTER, 조건 합계, 중복 제거, IRR, XLOOKUP...)"></div>'
        '<div class="wb-fx-cats" data-wb-fx-cats="true" role="tablist" aria-label="함수 분류"></div>'
        '<div class="wb-fx-list" data-wb-fx-list="true"></div>'
        "</div></dialog>"
        if can_edit
        else ""
    )
    return (
        '<div class="wb-editor-root stack-tight" '
        f'data-wb-editor="true" data-wb-editable="{"true" if can_edit else "false"}" '
        f'data-wb-multisheet="{"true" if allow_multi_sheet else "false"}" '
        f'data-wb-node-id="{_esc(node_id)}" data-wb-base-version="{int(base_version)}">'
        f'<textarea id="moa-wb-initial-json" hidden readonly>{_esc(payload_json)}</textarea>'
        f"{save_form_html}"
        f"{command_strip_html}"
        f"{find_bar_html}"
        '<div class="wb-grid-viewport" data-wb-grid-host="true">'
        '<table class="wb-table">'
        f"<thead><tr>{th_letters}</tr></thead>"
        f"<tbody>{''.join(ssr_trs)}</tbody>"
        "</table>"
        "</div>"
        '<div class="wb-bottom-bar no-print">'
        f'<div class="wb-bottom-left">{sheet_menu_html}</div>'
        '<div class="wb-sheet-bar" role="tablist" aria-label="엑셀 시트 탭 목록" data-wb-sheet-tabs="true">'
        f"{sheet_tabs_html}"
        "</div>"
        f'<button type="button" class="wb-fx-result wb-status-dock" data-wb-fx-status="true" title="클릭하여 범위·집계 요약 복사">{_esc(init_status_txt)}</button>'
        "</div>"
        f"{sheet_dialog_html}"
        f"{fx_dialog_html}"
        "</div>"
    )


def _render_share_dialog(
    *,
    node: dict[str, Any],
    permissions: list[dict[str, Any]],
    candidate_users: list[dict[str, Any]],
    departments: list[dict[str, Any]],
    csrf_token: str,
    next_url: str,
) -> str:
    nid = str(node["id"])
    cur_vis = str(node.get("visibility") or "restricted")
    cur_dept = str(node.get("dept_code") or "")

    vis_opts = "".join(
        f'<option value="{_esc(v_code)}"'
        + (" selected" if cur_vis == v_code else "")
        + f">{_esc(v_lbl)}</option>"
        for v_code, v_lbl in (
            ("restricted", "비공개 · 권한 지정 열람 (소유자 및 아래 공유 대상만 접근)"),
            ("department", "특정 부서 구성원 열람 허용"),
            ("internal", "사내 전체 구성원 열람 허용"),
        )
    )
    dept_opts = '<option value="">부서 선택 안 함</option>' + "".join(
        f'<option value="{_esc(d["dept_code"])}"'
        + (" selected" if cur_dept == str(d["dept_code"]) else "")
        + f'>{_esc(d["dept_name"])} ({_esc(d["dept_code"])})</option>'
        for d in departments
    )
    user_hints = "".join(
        f'<option value="{_esc(u["user_id"])}">{_esc(u["display_name"])} ({_esc(u["role"])})</option>'
        for u in candidate_users
    )

    perm_rows: list[str] = []
    for p in permissions:
        st = str(p["subject_type"])
        sid = str(p["subject_id"])
        lvl = str(p["access_level"])
        lvl_lbl = "편집자" if lvl == "editor" else "열람자"
        exp_txt = str(p.get("expires_at") or "")[:10] or "기한 제한 없음"
        perm_rows.append(
            '<div class="share-perm-row">'
            "<div>"
            f'<span class="badge">{_esc(st)}</span> <strong>{_esc(sid)}</strong> · '
            f'<span class="chip {"chip--gold" if lvl == "editor" else ""}">{_esc(lvl_lbl)}</span> '
            f'<span class="dir-sub-meta">({_esc(exp_txt)})</span>'
            "</div>"
            f'<form method="post" action="/market/drive/{_esc(nid)}/share" class="inline-form">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            f'<input type="hidden" name="next" value="{_esc(next_url)}">'
            f'<input type="hidden" name="revoke_subject_type" value="{_esc(st)}">'
            f'<input type="hidden" name="revoke_subject_id" value="{_esc(sid)}">'
            '<button type="submit" class="btn btn--quiet">회수</button>'
            "</form>"
            "</div>"
        )
    perm_list_html = (
        '<div class="stack-tight">' + "".join(perm_rows) + "</div>"
        if perm_rows
        else '<div class="dir-sub-meta">현재 개별 공유된 사용자·부서가 없습니다 (소유자 전용).</div>'
    )

    return (
        '<dialog class="moa-drawer" id="drive-share-drawer" aria-labelledby="drive-share-title">'
        '<div class="stack">'
        '<div class="eyebrow">GOOGLE DRIVE-STYLE ACCESS CONTROL</div>'
        f'<h3 id="drive-share-title" class="card__title">공유 · 열람/편집 권한 설정</h3>'
        f'<p class="slide-lead"><strong>{_esc(node["name"])}</strong>에 대한 기본 공개 범위와 사용자·부서별 열람자/편집자 권한을 설정합니다. 폴더에 부여한 권한은 하위 파일에 자동 상속됩니다.</p>'
        f'<form method="post" action="/market/drive/{_esc(nid)}/share" class="card stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        f'<input type="hidden" name="next" value="{_esc(next_url)}">'
        '<div class="field"><label for="sh-vis">기본 접근 정책</label>'
        "<select "
        'id="sh-vis" name="visibility">'
        f"{vis_opts}"
        "</select></div>"
        '<div class="field"><label for="sh-dept">부서 공유 시 대상 부서</label>'
        "<select "
        'id="sh-dept" name="dept_code">'
        f"{dept_opts}"
        "</select></div>"
        '<hr class="md-hr">'
        '<div class="kpi-tile__label">+ 개별 사용자 · 부서 · 역할 권한 추가</div>'
        '<div class="form-grid">'
        '<div class="field"><label for="sh-stype">대상 구분</label>'
        "<select "
        'id="sh-stype" name="subject_type">'
        '<option value="user">개별 사용자 ID</option>'
        '<option value="dept">부서 코드 (예: strategy)</option>'
        '<option value="role">역할 (예: Executive)</option>'
        "</select></div>"
        '<div class="field"><label for="sh-sid">대상 ID / 코드</label>'
        '<input id="sh-sid" name="subject_id" type="text" list="sh-user-datalist" placeholder="예: ceo, gangnam_lead, strategy">'
        f'<datalist id="sh-user-datalist">{user_hints}</datalist>'
        "</div>"
        "</div>"
        '<div class="form-grid">'
        '<div class="field"><label for="sh-lvl">부여 권한</label>'
        "<select "
        'id="sh-lvl" name="access_level">'
        '<option value="viewer">열람자 (조회 · 다운로드만 가능)</option>'
        '<option value="editor">편집자 (직접 셀/문서 수정 · 저장 가능)</option>'
        "</select></div>"
        '<div class="field"><label for="sh-days">유효 기한</label>'
        "<select "
        'id="sh-days" name="days">'
        '<option value="0">기한 제한 없음 (수동 회수 시까지)</option>'
        '<option value="7">7일 한시 공유</option>'
        '<option value="30">30일 한시 공유</option>'
        '<option value="90">90일 한시 공유</option>'
        "</select></div>"
        "</div>"
        '<div class="field"><label for="sh-note">공유 메모 (감사 로그 기록)</label>'
        '<input id="sh-note" name="note" type="text" placeholder="예: IR 양식 참조용 열람 권한 부여"></div>'
        '<div class="row">'
        '<button type="submit" class="btn btn--primary">권한 설정 저장</button>'
        '<button type="button" class="btn" data-dialog-close="true">닫기</button>'
        "</div>"
        "</form>"
        '<div class="stack-tight">'
        '<div class="kpi-tile__label">현재 개별 공유 대상</div>'
        f"{perm_list_html}"
        "</div>"
        "</div></dialog>"
    )


def _render_new_folder_and_upload_dialogs(
    *,
    active_folder: dict[str, Any] | None,
    folder_tree: list[dict[str, Any]],
    csrf_token: str,
    next_url: str,
) -> str:
    parent_id = str(active_folder["id"]) if active_folder else ""
    parent_lbl = str(active_folder["name"]) if active_folder else "최상위 루트 자료함"
    move_opts = ['<option value="">최상위 루트 자료함</option>']
    for f in folder_tree:
        if f.get("access_level") in ("owner", "editor"):
            indent = "· " * min(int(f.get("depth") or 0), 5)
            move_opts.append(f'<option value="{_esc(f["id"])}">{_esc(indent + str(f["name"]))}</option>')
    move_opts_html = "".join(move_opts)
    return (
        '<dialog class="moa-dialog" id="drive-new-folder-dialog" aria-labelledby="new-fld-title">'
        '<div class="eyebrow">NEW ARCHIVE FOLDER</div>'
        '<h3 id="new-fld-title" class="card__title">+ 새 폴더 만들기</h3>'
        f'<p class="slide-lead">현재 위치(<strong>{_esc(parent_lbl)}</strong>) 아래에 폴더를 생성합니다.</p>'
        '<form method="post" action="/market/drive/folder" class="stack" data-ime-safe="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        f'<input type="hidden" name="parent_id" value="{_esc(parent_id)}">'
        '<div class="field"><label for="nf-name">폴더 이름 (원본 넘버링 규칙 사용 가능)</label>'
        '<input id="nf-name" name="name" type="text" required placeholder="예: 100 Maestro_KPI, 716 신규과제"></div>'
        '<div class="field"><label for="nf-sum">폴더 설명 (선택)</label>'
        '<input id="nf-sum" name="summary" type="text" placeholder="예: 월간 실적 보고 및 지표정의서 보관"></div>'
        '<div class="field"><label for="nf-vis">기본 열람 범위</label>'
        "<select "
        'id="nf-vis" name="visibility">'
        '<option value="restricted">비공개 · 권한 지정 열람 (소유자 및 공유 대상만)</option>'
        '<option value="internal">사내 전체 구성원 열람 허용</option>'
        "</select></div>"
        '<div class="row">'
        '<button type="submit" class="btn btn--primary">폴더 생성하기</button>'
        '<button type="button" class="btn" data-dialog-close="true">닫기</button>'
        "</div></form></dialog>"
        '<dialog class="moa-dialog" id="drive-upload-dialog" aria-labelledby="up-fil-title">'
        '<div class="eyebrow">MULTI-FILE ARCHIVE UPLOAD</div>'
        '<h3 id="up-fil-title" class="card__title">+ 파일 다중 업로드 · 아카이빙</h3>'
        f'<p class="slide-lead">현재 폴더(<strong>{_esc(parent_lbl)}</strong>)에 엑셀·워드·PPTX·PDF·이미지·기타 원본 파일 여러 개를 한 번에 올릴 수 있습니다(화면 위 드래그 앤 드롭 지원).</p>'
        '<form method="post" action="/market/drive/upload" enctype="multipart/form-data" class="stack" data-ime-safe="true" data-drive-upload-form="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        f'<input type="hidden" name="parent_id" value="{_esc(parent_id)}">'
        '<div class="field"><label for="df-file">파일 선택 (다중 선택 가능 · 최대 100MB)</label>'
        '<input id="df-file" name="drive_file" type="file" multiple required></div>'
        '<div class="field"><label for="df-sum">한 줄 메모 · 요약 (단일 업로드 시 적용)</label>'
        '<input id="df-sum" name="summary" type="text" placeholder="예: 이전 직장 IR 마스터 양식 참조본"></div>'
        '<div class="row">'
        '<button type="submit" class="btn btn--primary">업로드 시작</button>'
        '<button type="button" class="btn" data-dialog-close="true">닫기</button>'
        "</div></form></dialog>"
        '<dialog class="moa-dialog" id="drive-rename-dialog" aria-labelledby="ren-node-title">'
        '<div class="eyebrow">RENAME ARCHIVE ITEM</div>'
        '<h3 id="ren-node-title" class="card__title">이름 및 설명 변경</h3>'
        '<form method="post" action="/market/drive/node/rename" class="stack" data-ime-safe="true" data-drive-rename-form="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        f'<input type="hidden" name="next" value="{_esc(next_url)}">'
        '<div class="field"><label for="ren-name">새 이름 (확장자 자동 보존)</label>'
        '<input id="ren-name" name="name" type="text" required data-rename-input="name"></div>'
        '<div class="field"><label for="ren-sum">한 줄 설명</label>'
        '<input id="ren-sum" name="summary" type="text" data-rename-input="summary"></div>'
        '<div class="row">'
        '<button type="submit" class="btn btn--primary">변경 저장</button>'
        '<button type="button" class="btn" data-dialog-close="true">취소</button>'
        "</div></form></dialog>"
        '<dialog class="moa-dialog" id="drive-move-dialog" aria-labelledby="mv-node-title">'
        '<div class="eyebrow">MOVE TO FOLDER</div>'
        '<h3 id="mv-node-title" class="card__title">다른 폴더로 이동</h3>'
        '<form method="post" action="/market/drive/bulk" class="stack" data-ime-safe="true" data-drive-move-form="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<input type="hidden" name="action" value="move">'
        f'<input type="hidden" name="next" value="{_esc(next_url)}">'
        '<input type="hidden" name="node_ids" value="" data-move-input="node_ids">'
        '<div class="field"><label for="mv-target">이동할 대상 폴더 선택</label>'
        "<select "
        'id="mv-target" name="target_parent_id">'
        f"{move_opts_html}"
        "</select></div>"
        '<div class="row">'
        '<button type="submit" class="btn btn--primary">여기로 이동</button>'
        '<button type="button" class="btn" data-dialog-close="true">취소</button>'
        "</div></form></dialog>"
        '<dialog class="moa-dialog" id="drive-purge-dialog" aria-labelledby="prg-node-title">'
        '<div class="eyebrow">PERMANENT DELETE</div>'
        '<h3 id="prg-node-title" class="card__title">휴지통 항목 영구 삭제</h3>'
        '<p class="slide-lead"><strong data-purge-label="true">선택한 항목</strong>을(를) 영구 삭제하면 버전 이력과 원본 파일을 복구할 수 없습니다.</p>'
        '<form method="post" action="/market/drive/bulk" class="stack" data-ime-safe="true" data-drive-purge-form="true">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<input type="hidden" name="action" value="purge">'
        '<input type="hidden" name="next" value="/market/drive?trash=1">'
        '<input type="hidden" name="node_ids" value="" data-purge-input="node_ids">'
        '<div class="row">'
        '<button type="submit" class="btn btn--danger-solid">영구 삭제</button>'
        '<button type="button" class="btn" data-dialog-close="true">취소</button>'
        "</div></form></dialog>"
    )


def render_drive_browser_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    browser_ctx: dict[str, Any],
    active_folder_permissions: list[dict[str, Any]],
    candidate_users: list[dict[str, Any]],
    departments: list[dict[str, Any]],
    banner_message: str | None = None,
    banner_kind: str = "ok",
) -> str:
    """Render Google Drive-style Hierarchical Folder Tree & File List (/market/drive)."""
    active_folder = browser_ctx["active_folder"]
    breadcrumbs = browser_ctx["breadcrumbs"]
    folder_tree = browser_ctx["folder_tree"]
    children_by_parent = browser_ctx.get("children_by_parent") or {}
    open_ancestors = browser_ctx.get("open_ancestor_ids") or set()
    trash_mode = bool(browser_ctx.get("trash_mode"))
    trashed_count = int(browser_ctx.get("trashed_count") or 0)
    items = browser_ctx["items"]
    fl = browser_ctx["filters"]

    cur_fid = str(active_folder["id"]) if active_folder else ""
    cur_list_url = "/market/drive?trash=1" if trash_mode else f"/market/drive{_qs({'folder': cur_fid})}"
    can_create_here = (not trash_mode) and user.role not in (Role.INVESTOR, Role.EXTERNAL_PARTNER) and (
        active_folder is None or active_folder.get("access_level") in ("owner", "editor")
    )
    can_share_folder = (not trash_mode) and active_folder is not None and (
        active_folder.get("access_level") == "owner" or user.role == Role.SUPER_ADMIN
    )

    adv_count = sum(
        1
        for val, default in (
            (fl["kind"], "all"),
            (fl["visibility"], "all"),
            (fl["sort_by"], "name"),
            (fl["sort_dir"], "asc"),
        )
        if val != default
    )
    total_filters = adv_count + (1 if fl["q"] else 0)
    filter_box_cls = "rail-section filter-box filter-box--active" if total_filters > 0 else "rail-section filter-box"
    status_badge = (
        f'<span class="filter-active-badge" role="status">● 필터 적용중 ({total_filters})</span>'
        if total_filters > 0
        else '<span class="filter-idle-badge">전체 조회</span>'
    )
    reset_btn = (
        f'<a class="btn btn--reset-active" href="/market/drive{_esc(_qs({"folder": cur_fid}))}">✕ 초기화</a>'
        if total_filters > 0
        else ""
    )

    kind_opts = "".join(
        f'<option value="{_esc(k)}"' + (" selected" if fl["kind"] == k else "") + f">{_esc(lbl)}</option>"
        for k, lbl in (
            ("all", "전체 유형"),
            ("folder", "폴더"),
            ("workbook", "엑셀 · 시트 (.xlsx/.csv)"),
            ("document", "문서 (.docx/.md)"),
            ("presentation", "발표자료 (.pptx)"),
            ("pdf", "PDF 문서 (.pdf)"),
            ("image", "이미지 (.png/.jpg)"),
            ("binary", "기타 원본 파일"),
        )
    )
    vis_opts = "".join(
        f'<option value="{_esc(k)}"' + (" selected" if fl["visibility"] == k else "") + f">{_esc(lbl)}</option>"
        for k, lbl in (
            ("all", "전체 공유 상태"),
            ("restricted", "권한 지정 (내 참조·공유)"),
            ("department", "부서 공유"),
            ("internal", "사내 전체"),
        )
    )
    sort_opts = "".join(
        f'<option value="{_esc(k)}"' + (" selected" if fl["sort_by"] == k else "") + f">{_esc(lbl)}</option>"
        for k, lbl in (("name", "이름/번호순 (000~900)"), ("updated_at", "최근 수정순"), ("size", "파일 크기순"))
    )

    def _render_tree_branch(parent_key: str, depth: int) -> str:
        if depth > 14:
            return ""
        children = sorted(children_by_parent.get(parent_key, []), key=lambda x: str(x["name"]).lower())
        parts: list[str] = []
        for f_node in children:
            fid = str(f_node["id"])
            is_cur = (not trash_mode) and fid == cur_fid
            sub_cnt = len(children_by_parent.get(fid, []))
            rec_cnt = int(f_node.get("recursive_file_count") or 0)
            badge_cnt = rec_cnt if rec_cnt > 0 else sub_cnt
            link_html = (
                f'<a class="tax-nav-link" href="/market/drive{_esc(_qs({"folder": fid}))}" '
                f'aria-current="{"true" if is_cur else "false"}">'
                f'<span class="tree-folder-label">📁 {_esc(f_node["name"])}</span>'
                f'<span class="tax-count">{badge_cnt}</span>'
                "</a>"
            )
            if sub_cnt > 0:
                is_open = " open" if (fid in open_ancestors or is_cur) else ""
                sub_html = _render_tree_branch(fid, depth + 1)
                parts.append(
                    f'<details class="tree-details"{is_open}>'
                    f'<summary class="tree-summary-row"><span class="tree-caret" aria-hidden="true">▸</span>{link_html}</summary>'
                    f'<div class="tree-children">{sub_html}</div>'
                    "</details>"
                )
            else:
                parts.append(link_html)
        return "".join(parts)

    root_tree_link = (
        f'<a class="tax-nav-link" href="/market/drive" aria-current="{"true" if (not cur_fid and not trash_mode) else "false"}">'
        '<span>📁 전체 폴더 자료함 (루트)</span>'
        f'<span class="tax-count">{int(browser_ctx.get("total_visible_files") or browser_ctx["total_visible_nodes"])}</span>'
        "</a>"
    )
    used_b = int(browser_ctx.get("vault_used_bytes") or 0)
    free_b = int(browser_ctx.get("disk_free_bytes") or 0)
    used_lbl = f"{used_b / (1024 ** 3):.2f} GB" if used_b >= 1024 ** 3 else f"{used_b / (1024 ** 2):.1f} MB"
    free_lbl = f"{free_b / (1024 ** 3):.1f} GB" if free_b > 0 else "-"
    storage_meta_html = f'<div class="status-meta">보관함 사용량 {_esc(used_lbl)} · 디스크 여유 {_esc(free_lbl)}</div>'

    tree_accordion_html = f'<div class="tree-accordion">{root_tree_link}{_render_tree_branch("", 0)}</div>{storage_meta_html}'

    new_create_menu_html = ""
    if can_create_here:
        new_create_menu_html = (
            '<div class="rail-section">'
            '<details class="action-menu action-menu--block" data-popover-menu="true">'
            '<summary class="btn btn--primary btn--block"><span>+ 새로 만들기</span><span aria-hidden="true">▾</span></summary>'
            '<div class="action-menu__panel" role="menu">'
            '<form method="post" action="/market/drive/create">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            f'<input type="hidden" name="parent_id" value="{_esc(cur_fid)}">'
            '<input type="hidden" name="kind" value="workbook">'
            '<button type="submit" class="nav-popover-item" role="menuitem">새 엑셀 시트 (.xlsx)</button>'
            "</form>"
            '<form method="post" action="/market/drive/create">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            f'<input type="hidden" name="parent_id" value="{_esc(cur_fid)}">'
            '<input type="hidden" name="kind" value="document">'
            '<button type="submit" class="nav-popover-item" role="menuitem">새 업무 문서 (.md)</button>'
            "</form>"
            '<form method="post" action="/market/drive/create">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            f'<input type="hidden" name="parent_id" value="{_esc(cur_fid)}">'
            '<input type="hidden" name="kind" value="presentation">'
            '<button type="submit" class="nav-popover-item" role="menuitem">새 슬라이드 (.pptx)</button>'
            "</form>"
            '<hr class="nav-popover-sep">'
            '<button type="button" class="nav-popover-item" data-dialog-open="drive-new-folder-dialog" role="menuitem">새 폴더 만들기</button>'
            '<button type="button" class="nav-popover-item" data-dialog-open="drive-upload-dialog" role="menuitem">파일 다중 업로드</button>'
            "</div></details>"
            "</div>"
        )

    sidebar_html = (
        '<aside class="market-workspace-rail no-print" aria-label="폴더 트리 및 검색 사이드바">'
        f"{new_create_menu_html}"
        f'<form method="get" action="/market/drive" class="{filter_box_cls}" data-ime-safe="true">'
        + (f'<input type="hidden" name="folder" value="{_esc(cur_fid)}">' if cur_fid else "")
        + '<div class="filter-box__head">'
        '<span class="kpi-tile__label">자료 검색 · 필터</span>'
        f"{status_badge}"
        "</div>"
        '<div class="field">'
        '<label for="drv-q" class="sr-only">파일 또는 폴더명 검색</label>'
        f'<input id="drv-q" name="q" type="search" data-market-quick-filter="true" '
        f'class="{"is-filtered-ctl" if fl["q"] else ""}" '
        f'value="{_esc(fl["q"])}" placeholder="파일명, 폴더번호(100~900), 시트명...">'
        "</div>"
        '<div class="rail-btn-row">'
        '<button type="submit" class="btn btn--compact">검색</button>'
        f'<button type="button" class="btn btn--compact" data-action="open-smart-from-search" data-source-input="drv-q" data-folder-id="{_esc(cur_fid)}">✦ 표로 추출</button>'
        f'<button type="button" class="btn btn--compact{" btn--filter-on" if adv_count > 0 else ""}" '
        'data-action="toggle-adv-filter" aria-expanded="false">'
        f'상세 필터{f" ({adv_count})" if adv_count > 0 else ""}</button>'
        f"{reset_btn}"
        "</div>"
        '<div class="adv-filter-panel stack-tight" data-adv-filter-panel="true" hidden>'
        '<div class="field"><label for="drv-kind">파일 유형</label>'
        "<select "
        f'id="drv-kind" name="kind" class="{"is-filtered-ctl" if fl["kind"] != "all" else ""}">'
        f"{kind_opts}"
        "</select></div>"
        '<div class="field"><label for="drv-vis">공유 범위</label>'
        "<select "
        f'id="drv-vis" name="visibility" class="{"is-filtered-ctl" if fl["visibility"] != "all" else ""}">'
        f"{vis_opts}"
        "</select></div>"
        '<div class="rail-two-col">'
        '<div class="field"><label for="drv-sort">정렬</label>'
        "<select "
        f'id="drv-sort" name="sort_by" class="{"is-filtered-ctl" if fl["sort_by"] != "name" else ""}">'
        f"{sort_opts}"
        "</select></div>"
        '<div class="field"><label for="drv-dir">순서</label>'
        "<select "
        f'id="drv-dir" name="sort_dir" class="{"is-filtered-ctl" if fl["sort_dir"] != "asc" else ""}">'
        f'<option value="asc"{" selected" if fl["sort_dir"] == "asc" else ""}>오름차순</option>'
        f'<option value="desc"{" selected" if fl["sort_dir"] == "desc" else ""}>내림차순</option>'
        "</select></div>"
        "</div>"
        '<button type="submit" class="btn btn--compact rail-full-btn">상세 조건 적용</button>'
        "</div>"
        "</form>"
        '<div class="rail-section">'
        '<div class="kpi-tile__label">원본 폴더 계층 트리</div>'
        f'<nav class="tax-nav-list drive-tree-scroll" aria-label="폴더 계층">{tree_accordion_html}</nav>'
        "</div>"
        '<div class="rail-section">'
        f'<a class="tax-nav-link" href="/market/drive?trash=1" aria-current="{"true" if trash_mode else "false"}">'
        '<span>🗑️ 휴지통</span>'
        f'<span class="tax-count">{trashed_count}</span>'
        "</a>"
        "</div>"
        "</aside>"
    )

    bc_parts = ['<a class="bc-link" href="/market/drive">폴더 자료함</a>']
    if trash_mode:
        bc_parts.append('<span aria-hidden="true">/</span><span>휴지통</span>')
    else:
        for bc in breadcrumbs:
            bc_parts.append('<span aria-hidden="true">/</span>')
            bc_parts.append(
                f'<a class="bc-link" href="/market/drive{_esc(_qs({"folder": bc["id"]}))}">{_esc(bc["name"])}</a>'
            )
    breadcrumb_html = '<nav class="drive-breadcrumbs" aria-label="현재 폴더 경로">' + " ".join(bc_parts) + "</nav>"

    action_btns: list[str] = []
    if can_share_folder:
        action_btns.append(
            '<button type="button" class="btn btn--compact" data-dialog-open="drive-share-drawer">공유 · 권한 설정</button>'
        )
    if can_create_here:
        action_btns.append(
            '<button type="button" class="btn btn--compact" data-dialog-open="drive-upload-dialog">파일 업로드</button>'
        )

    folder_meta_chip = ""
    if active_folder is not None and not trash_mode:
        vis_lbl = _VISIBILITY_LABELS.get(str(active_folder.get("visibility")), "권한 지정")
        acc_lbl = _ACCESS_LABELS.get(str(active_folder.get("access_level")), "열람")
        folder_meta_chip = (
            f'<span class="status-meta">{_esc(vis_lbl)} · {_esc(acc_lbl)}</span>'
        )

    if trash_mode:
        if not items:
            main_table_html = (
                '<div class="notice-banner" role="status">'
                "<div>휴지통이 비어 있습니다. 삭제한 파일이나 폴더는 이곳에 보관되며 언제든 원래 위치로 복원할 수 있습니다.</div>"
                "</div>"
            )
        else:
            tr_rows: list[str] = []
            for it in items:
                nid = str(it["id"])
                nkind = str(it["node_kind"])
                acc_code = str(it.get("access_level") or "viewer")
                can_ed = acc_code in ("owner", "editor")
                can_purge = acc_code == "owner" or user.role == Role.SUPER_ADMIN
                restore_btn = (
                    '<form method="post" action="/market/drive/bulk" class="inline-form">'
                    f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
                    '<input type="hidden" name="action" value="restore">'
                    '<input type="hidden" name="next" value="/market/drive?trash=1">'
                    f'<input type="hidden" name="node_ids" value="{_esc(nid)}">'
                    '<button type="submit" class="btn btn--compact">원래 위치로 복원</button>'
                    "</form>"
                    if can_ed
                    else ""
                )
                purge_btn = (
                    f'<button type="button" class="btn btn--compact btn--danger" data-purge-node="{_esc(nid)}" '
                    f'data-purge-name="{_esc(it["name"])}">영구 삭제</button>'
                    if can_purge
                    else ""
                )
                tr_rows.append(
                    '<tr class="market-dir-row">'
                    f'<td class="col-source">{_node_badge_html(nkind, short=True)} <strong>{_esc("폴더" if nkind == "folder" else Path_ext_label(str(it["name"]), nkind))}</strong></td>'
                    f'<td class="col-title"><strong>{_esc(it["name"])}</strong><div class="dir-sub-meta">소유: {_esc(it["owner_user_id"])}</div></td>'
                    f'<td class="col-summary"><div class="dir-summary-line">{_esc(it.get("summary") or "-")}</div></td>'
                    f'<td class="col-scale"><span class="status-meta">{_esc(str(it.get("trashed_at") or "")[:16].replace("T", " "))}</span></td>'
                    f'<td class="col-actions no-print"><div class="dir-action-row">{restore_btn}{purge_btn}</div></td>'
                    "</tr>"
                )
            main_table_html = (
                '<div class="table-wrap market-dir-wrap">'
                '<table class="ir-table">'
                "<thead><tr>"
                "<th>유형</th><th>이름</th><th>설명</th><th>삭제 일시</th><th class=\"no-print\">복원 · 영구삭제</th>"
                "</tr></thead>"
                f"<tbody>{''.join(tr_rows)}</tbody>"
                "</table></div>"
            )
    elif not items:
        main_table_html = (
            '<div class="notice-banner" role="status">'
            "<div>이 폴더에 표시할 하위 자료가 없습니다. 좌측 <strong>+ 새로 만들기</strong>로 새 엑셀/문서를 만들거나 파일을 끌어다 놓아 바로 아카이빙하세요.</div>"
            "</div>"
        )
    else:
        def _build_row_actions_html(row_obj: dict[str, Any], is_fld: bool, href: str) -> str:
            rnid = str(row_obj["id"])
            rkind = str(row_obj["node_kind"])
            racc = str(row_obj.get("access_level") or "viewer")
            can_ed = racc in ("owner", "editor")
            if rkind == "workbook":
                dl_url = f"/market/drive/{_esc(rnid)}/export?format=xlsx"
            elif rkind in ("document", "presentation"):
                dl_url = f"/market/drive/{_esc(rnid)}/export?format=md"
            else:
                dl_url = f"/market/drive/{_esc(rnid)}/raw?download=1"

            menu_items: list[str] = [
                f'<a class="nav-popover-item" href="{_esc(href)}" role="menuitem">{"폴더 열기" if is_fld else "인앱 뷰어로 열기"}</a>'
            ]
            if not is_fld:
                menu_items.append(f'<a class="nav-popover-item" href="{dl_url}" role="menuitem">원본 다운로드</a>')
                if user.role not in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
                    menu_items.append(
                        f'<form method="post" action="/market/drive/{_esc(rnid)}/clone">'
                        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
                        '<button type="submit" class="nav-popover-item" role="menuitem">사본으로 복제</button>'
                        "</form>"
                    )
            if can_ed:
                menu_items.append(
                    f'<button type="button" class="nav-popover-item" data-rename-node="{_esc(rnid)}" '
                    f'data-rename-name="{_esc(row_obj["name"])}" data-rename-summary="{_esc(row_obj.get("summary") or "")}" role="menuitem">이름 및 설명 변경</button>'
                )
                menu_items.append(
                    f'<button type="button" class="nav-popover-item" data-move-node="{_esc(rnid)}" role="menuitem">다른 폴더로 이동</button>'
                )
                menu_items.append('<hr class="nav-popover-sep">')
                menu_items.append(
                    '<form method="post" action="/market/drive/bulk">'
                    f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
                    '<input type="hidden" name="action" value="trash">'
                    f'<input type="hidden" name="next" value="{_esc(cur_list_url)}">'
                    f'<input type="hidden" name="node_ids" value="{_esc(rnid)}">'
                    '<button type="submit" class="nav-popover-item nav-popover-item--danger" role="menuitem">휴지통으로 이동</button>'
                    "</form>"
                )
            peek_btn = (
                f'<button type="button" class="btn btn--quiet btn--compact" data-peek-node="{_esc(rnid)}">미리보기</button>'
                if not is_fld
                else ""
            )
            return (
                '<div class="dir-action-row">'
                f"{peek_btn}"
                f'<a class="btn btn--quiet btn--compact" href="{_esc(href)}">열기</a>'
                '<details class="action-menu" data-popover-menu="true">'
                '<summary class="btn btn--quiet btn--compact" aria-label="항목 작업 더보기">⋯</summary>'
                f'<div class="action-menu__panel" role="menu">{"".join(menu_items)}</div>'
                "</details>"
                "</div>"
            )

        t_rows: list[str] = []
        for it in items[:250]:
            nid = str(it["id"])
            nkind = str(it["node_kind"])
            is_fld = nkind == "folder"
            href = f"/market/drive{_qs({'folder': nid})}" if is_fld else f"/market/drive/{nid}"
            vis_lbl = _VISIBILITY_LABELS.get(str(it.get("visibility")), "권한 지정")
            sh_cnt = int(it.get("share_count") or 0)
            share_sub = f" · 공유 {sh_cnt}" if sh_cnt > 0 else ""
            acc_code = str(it.get("access_level") or "viewer")
            acc_short = "소유자" if acc_code == "owner" else ("편집자" if acc_code == "editor" else "열람자")
            rec_fcnt = int(it.get("recursive_file_count") or 0)
            sub_fcnt = int(it.get("direct_subfolder_count") or 0)
            ver_txt = f"파일 {rec_fcnt}개" if is_fld else f"v{int(it.get('current_version') or 1)}"
            date_or_sub = f"하위 {sub_fcnt}폴더" if is_fld else str(it.get("updated_at") or "")[:10]
            fpath_hint = (
                f'<div class="dir-sub-meta">경로: {_esc(it.get("folder_path") or "")}</div>'
                if (not is_fld and it.get("folder_path"))
                else ""
            )
            search_blob = f"{it['name']} {it.get('summary', '')} {it.get('folder_path', '')} {it['owner_user_id']} {nkind}".lower()
            matched_chips = "".join(
                f'<span class="chip chip--gold">{_esc(ms)}</span>'
                for ms in (it.get("matched_sheets") or [])[:2]
            )
            t_rows.append(
                f'<tr class="market-dir-row" data-row-href="{_esc(href)}" data-market-search="{_esc(search_blob)}">'
                '<td class="drive-check-cell no-print">'
                f'<input type="checkbox" class="drive-file-check" data-drive-check="{_esc(nid)}" aria-label="{_esc(it["name"])} 선택">'
                "</td>"
                '<td class="col-source">'
                '<div class="dir-source-top">'
                f"{_node_badge_html(nkind, short=True)}"
                f"<strong>{_esc('폴더' if is_fld else Path_ext_label(str(it['name']), nkind))}</strong>"
                "</div>"
                f'<div class="dir-sub-meta">{_esc(it["owner_user_id"])}</div>'
                "</td>"
                '<td class="col-title">'
                f'<a class="dir-title-link" href="{_esc(href)}">{_esc(it["name"])}</a>'
                f"{matched_chips}"
                f"{fpath_hint}"
                "</td>"
                '<td class="col-summary">'
                f'<div class="dir-summary-line">{_esc(it.get("summary") or ("하위 폴더 탐색" if is_fld else "인앱 직접 열람·편집"))}</div>'
                "</td>"
                '<td class="col-scale">'
                f'<div><span class="badge">{_esc(acc_short)}</span></div>'
                f'<div class="dir-sub-meta">{_esc(vis_lbl + share_sub)}</div>'
                "</td>"
                '<td class="col-scale">'
                f'<span class="status-meta"><strong>{_esc(ver_txt)}</strong> · {_esc(date_or_sub)}</span>'
                "</td>"
                '<td class="col-actions no-print">'
                f"{_build_row_actions_html(it, is_fld, href)}"
                "</td>"
                "</tr>"
            )

        desc_files = browser_ctx.get("descendant_files") or []
        desc_rows_html = ""
        if desc_files:
            shown_desc = desc_files[:80]
            desc_hdr = (
                f"<strong>하위 폴더 수록 파일 미리보기 (상위 {len(shown_desc)} / 전체 {len(desc_files)}개 파일)</strong> "
                if len(desc_files) > 80
                else f"<strong>하위 폴더 수록 파일 바로 열기 ({len(desc_files)}개 파일)</strong> "
            )
            d_trs: list[str] = [
                '<tr class="market-group-tr" data-market-group-header="true">'
                '<td colspan="7">'
                f"{desc_hdr}"
                '<span class="dir-sub-meta">· 좌측 폴더 트리에서 세부 폴더를 선택하거나 검색하면 전체를 탐색할 수 있습니다.</span>'
                "</td></tr>"
            ]
            for df in shown_desc:
                dnid = str(df["id"])
                dkind = str(df["node_kind"])
                dhref = f"/market/drive/{dnid}"
                d_fld_id = str(df.get("parent_id") or "")
                d_fld_href = f"/market/drive{_qs({'folder': d_fld_id})}" if d_fld_id else "/market/drive"
                d_acc = str(df.get("access_level") or "viewer")
                d_acc_short = "소유자" if d_acc == "owner" else ("편집자" if d_acc == "editor" else "열람자")
                d_search = f"{df['name']} {df.get('summary', '')} {df.get('folder_path', '')} {df['owner_user_id']} {dkind}".lower()
                d_trs.append(
                    f'<tr class="market-dir-row" data-row-href="{_esc(dhref)}" data-market-search="{_esc(d_search)}">'
                    '<td class="drive-check-cell no-print">'
                    f'<input type="checkbox" class="drive-file-check" data-drive-check="{_esc(dnid)}" aria-label="{_esc(df["name"])} 선택">'
                    "</td>"
                    '<td class="col-source">'
                    '<div class="dir-source-top">'
                    f"{_node_badge_html(dkind, short=True)}"
                    f"<strong>{_esc(Path_ext_label(str(df['name']), dkind))}</strong>"
                    "</div>"
                    f'<div class="dir-sub-meta">{_esc(df["owner_user_id"])}</div>'
                    "</td>"
                    '<td class="col-title">'
                    f'<a class="dir-title-link" href="{_esc(dhref)}">{_esc(df["name"])}</a>'
                    f'<div class="dir-sub-meta">폴더: <a href="{_esc(d_fld_href)}">{_esc(df.get("folder_path") or "")}</a></div>'
                    "</td>"
                    '<td class="col-summary">'
                    f'<div class="dir-summary-line">{_esc(df.get("summary") or "인앱 직접 열람·편집")}</div>'
                    "</td>"
                    '<td class="col-scale">'
                    f'<div><span class="badge">{_esc(d_acc_short)}</span></div>'
                    f'<div class="dir-sub-meta">{_esc(_VISIBILITY_LABELS.get(str(df.get("visibility")), "권한 지정"))}</div>'
                    "</td>"
                    '<td class="col-scale">'
                    f'<span class="status-meta"><strong>v{int(df.get("current_version") or 1)}</strong> · {_esc(str(df.get("updated_at") or "")[:10])}</span>'
                    "</td>"
                    '<td class="col-actions no-print">'
                    f"{_build_row_actions_html(df, False, dhref)}"
                    "</td>"
                    "</tr>"
                )
            desc_rows_html = "".join(d_trs)

        bulk_bar_html = (
            '<div class="bulk-action-bar no-print" data-drive-bulk-bar="true" hidden>'
            '<div><strong data-drive-bulk-count="true">0개 항목 선택됨</strong></div>'
            '<div class="row">'
            '<button type="button" class="btn btn--compact" data-drive-bulk-move="true">폴더 이동</button>'
            '<form method="post" action="/market/drive/bulk" class="inline-form" data-drive-bulk-trash-form="true">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            '<input type="hidden" name="action" value="trash">'
            f'<input type="hidden" name="next" value="{_esc(cur_list_url)}">'
            '<input type="hidden" name="node_ids" value="" data-bulk-input="trash_ids">'
            '<button type="submit" class="btn btn--compact btn--danger">휴지통 이동</button>'
            "</form>"
            '<button type="button" class="btn btn--quiet btn--compact" data-drive-bulk-clear="true">선택 해제</button>'
            "</div></div>"
        )

        main_table_html = (
            f"{bulk_bar_html}"
            '<div class="table-wrap market-dir-wrap" data-market-dir-root="true">'
            '<table class="ir-table">'
            "<thead><tr>"
            '<th class="drive-check-cell no-print"><input type="checkbox" class="drive-file-check" data-drive-check-all="true" aria-label="전체 선택"></th>'
            "<th>유형 · 소유</th>"
            "<th>폴더 · 파일명 (원본 경로)</th>"
            "<th>핵심 구성 요약</th>"
            "<th>권한 · 공유 범위</th>"
            "<th>버전 · 수정일</th>"
            '<th class="no-print">작업</th>'
            "</tr></thead>"
            f"<tbody>{''.join(t_rows)}{desc_rows_html}</tbody>"
            "</table></div>"
        )

    dialogs_html = _render_new_folder_and_upload_dialogs(
        active_folder=active_folder,
        folder_tree=folder_tree,
        csrf_token=csrf_token,
        next_url=cur_list_url,
    )
    if can_share_folder and active_folder is not None:
        dialogs_html += _render_share_dialog(
            node=active_folder,
            permissions=active_folder_permissions,
            candidate_users=candidate_users,
            departments=departments,
            csrf_token=csrf_token,
            next_url=f"/market/drive{_qs({'folder': cur_fid})}",
        )
    dialogs_html += (
        '<dialog class="moa-drawer" id="drive-peek-drawer" aria-labelledby="drive-peek-title">'
        '<div class="stack">'
        '<div class="feature-card__top">'
        '<div><div class="eyebrow">QUICK PEEK PREVIEW</div>'
        '<h3 id="drive-peek-title" class="card__title" data-peek-title="true">빠른 미리보기</h3></div>'
        '<button type="button" class="btn btn--quiet btn--compact" data-dialog-close="true">닫기</button>'
        "</div>"
        '<div class="stack" data-peek-body="true"></div>'
        "</div></dialog>"
    )

    drop_overlay_html = (
        '<div class="drive-drop-overlay no-print" data-drive-drop-overlay="true" hidden>'
        "여기에 파일을 놓아 현재 폴더에 바로 아카이빙 (다중 파일 지원)"
        "</div>"
        if can_create_here
        else ""
    )

    heading_txt = "휴지통 (삭제된 자료)" if trash_mode else (str(active_folder["name"]) if active_folder else "폴더 자료함 (참조 · 원본 아카이브)")
    body = (
        '<div class="market-workspace" data-market-workspace="true">'
        f"{sidebar_html}"
        '<section class="market-workspace-main" aria-label="폴더 자료함 목록">'
        '<div class="market-canvas-header">'
        '<div class="stack-tight">'
        '<div class="row">'
        '<button type="button" class="btn btn--quiet btn--compact no-print" data-action="toggle-market-sidebar" aria-pressed="false">◀ 폴더트리 접기</button>'
        f"{breadcrumb_html}"
        "</div>"
        '<div class="row">'
        f'<h1 class="market-canvas-title">{_esc(heading_txt)}</h1>'
        f'<span class="status-meta"><span data-market-visible-count="true">{len(items)}</span>개 항목</span>'
        f"{folder_meta_chip}"
        "</div>"
        "</div>"
        f'<div class="row no-print">{"".join(action_btns)}</div>'
        "</div>"
        f"{main_table_html}"
        "</section>"
        f"{dialogs_html}"
        f"{drop_overlay_html}"
        "</div>"
    )
    return render_shell(
        title=heading_txt,
        active_path="/market/drive",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
        banner_message=banner_message,
        banner_kind=banner_kind,
        fluid=True,
    )


def Path_ext_label(filename: str, kind: str) -> str:
    low = filename.lower()
    if low.endswith(".xlsx"):
        return "Excel (.xlsx)"
    if low.endswith(".csv"):
        return "CSV 시트"
    if low.endswith(".docx"):
        return "Word (.docx)"
    if low.endswith(".pptx"):
        return "PPTX 슬라이드"
    if low.endswith(".md"):
        return "Markdown"
    if low.endswith(".pdf") or kind == "pdf":
        return "PDF 문서"
    if kind == "image" or low.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
        return "이미지"
    if kind == "binary":
        return "원본 파일"
    return "엑셀 시트" if kind == "workbook" else ("슬라이드" if kind == "presentation" else "문서")


def render_drive_file_editor_page(
    *,
    user: UserPrincipal,
    display_name: str,
    csrf_token: str,
    reauth_fresh: bool,
    node: dict[str, Any],
    access_level: str,
    ancestors: list[dict[str, Any]],
    revisions: list[dict[str, Any]],
    permissions: list[dict[str, Any]],
    candidate_users: list[dict[str, Any]],
    departments: list[dict[str, Any]],
    sibling_nodes: list[dict[str, Any]] | None = None,
    is_pinned: bool = False,
    pdf_pages: list[dict[str, Any]] | None = None,
    initial_pdf_page: int = 1,
    banner_message: str | None = None,
    banner_kind: str = "ok",
) -> str:
    """Render 100dvh In-App Multi-Sheet Excel, Document, PPTX, PDF, Image Viewer & Editor (/market/drive/{node_id})."""
    nid = str(node["id"])
    kind = str(node["node_kind"])
    content = node.get("content") or {}
    can_edit = access_level in ("owner", "editor") and not int(node.get("is_locked") or 0)
    can_share = access_level == "owner" or user.role == Role.SUPER_ADMIN
    parent_id = str(node.get("parent_id") or "")
    back_href = f"/market/drive{_qs({'folder': parent_id})}"

    bc_parts = ['<a class="bc-link" href="/market/drive">폴더 자료함</a>']
    for anc in ancestors[:-1]:
        bc_parts.append('<span aria-hidden="true">/</span>')
        bc_parts.append(
            f'<a class="bc-link" href="/market/drive{_esc(_qs({"folder": anc["id"]}))}">{_esc(anc["name"])}</a>'
        )
    breadcrumb_html = '<nav class="drive-breadcrumbs" aria-label="상위 폴더 경로">' + " ".join(bc_parts) + "</nav>"

    # Export menu items
    export_items: list[str] = []
    if kind == "workbook":
        export_items.append(f'<a class="nav-popover-item" href="/market/drive/{_esc(nid)}/export?format=xlsx" role="menuitem">Excel 통합문서 (.xlsx)</a>')
        export_items.append(f'<a class="nav-popover-item" href="/market/drive/{_esc(nid)}/export?format=csv" role="menuitem">현재 시트 (.csv)</a>')
        export_items.append(f'<a class="nav-popover-item" href="/market/drive/{_esc(nid)}/export?format=md" role="menuitem">마크다운 표 (.md)</a>')
    elif kind in ("document", "presentation"):
        export_items.append(f'<a class="nav-popover-item" href="/market/drive/{_esc(nid)}/export?format=md" role="menuitem">Markdown (.md) 다운로드</a>')
    export_items.append(f'<a class="nav-popover-item" href="/market/drive/{_esc(nid)}/raw?download=1" role="menuitem">원본 파일 다운로드</a>')

    rev_items: list[str] = []
    for rv in revisions[:15]:
        vno = int(rv["version_no"])
        is_orig = bool(int(rv.get("is_original") or 0))
        is_cur = vno == int(node.get("current_version") or 1)
        orig_chip = ' <span class="chip chip--gold">최초 원본</span>' if is_orig else ""
        cur_chip = ' <span class="chip chip--ok">현재</span>' if is_cur else ""
        restore_btn = (
            f'<form method="post" action="/market/drive/{_esc(nid)}/restore" class="inline-form">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            f'<input type="hidden" name="revision_id" value="{_esc(rv["id"])}">'
            f'<button type="submit" class="btn btn--quiet btn--compact">{"원본 복원" if is_orig else f"v{vno} 복원"}</button>'
            "</form>"
            if (can_edit and not is_cur)
            else ""
        )
        rev_items.append(
            '<div class="rev-history-item">'
            '<div class="feature-card__top">'
            f'<span><strong>v{vno}</strong>{orig_chip}{cur_chip}</span>'
            f"{restore_btn}"
            "</div>"
            f'<div class="dir-sub-meta">{_esc(rv.get("change_note") or "")}</div>'
            f'<div class="dir-sub-meta">{_esc(rv["edited_by"])} · {_esc(str(rv["created_at"])[:16].replace("T", " "))}</div>'
            "</div>"
        )

    history_drawer_html = (
        '<dialog class="moa-drawer" id="drive-history-drawer" aria-labelledby="drive-hist-title">'
        '<div class="stack">'
        '<div class="eyebrow">VERSION HISTORY · ORIGINAL SNAPSHOT</div>'
        '<h3 id="drive-hist-title" class="card__title">버전 이력 · 원본 복원</h3>'
        f'<p class="slide-lead"><strong>{_esc(node["name"])}</strong>의 수정 이력입니다. 최초 원본(v1) 또는 이전 버전으로 언제든 복원할 수 있습니다.</p>'
        f'<div class="stack-tight">{"".join(rev_items)}</div>'
        '<div class="row"><button type="button" class="btn" data-dialog-close="true">닫기</button></div>'
        "</div></dialog>"
    )

    if kind == "workbook":
        editor_main_html = render_workbook_editor_component(
            workbook_obj=content,
            can_edit=can_edit,
            save_action_url=f"/market/drive/{nid}/save",
            csrf_token=csrf_token,
            file_title=str(node["name"]),
            allow_rename_file=True,
            allow_multi_sheet=True,
            node_id=nid,
            base_version=int(node.get("current_version") or 1),
            compact_app_bar=True,
        )
    elif kind == "document":
        doc_body = str(content.get("body") or "")
        rendered = render_markdown_to_safe_html(doc_body)
        toc_items = rendered.get("toc") or []
        toc_html = (
            '<nav class="md-toc no-print" aria-label="문서 목차">'
            '<div class="kpi-tile__label">목차 바로가기</div>'
            '<div class="ds-tag-row">'
            + "".join(f'<a class="ds-tag" href="#{_esc(t["id"])}">{_esc(t["text"])}</a>' for t in toc_items[:14])
            + "</div></nav>"
            if len(toc_items) >= 2
            else ""
        )
        edit_tab_btn = (
            '<button type="button" class="btn tab-btn" role="tab" data-tab-target="doc-edit" aria-selected="false">문서 직접 편집</button>'
            if can_edit
            else ""
        )
        edit_panel_html = (
            '<section class="stack" data-tab-panel="doc-edit" hidden>'
            f'<form method="post" action="/market/drive/{_esc(nid)}/save" class="wiki-reader-surface stack" data-ime-safe="true">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            '<input type="hidden" name="editor_mode" value="document">'
            '<div class="form-grid">'
            '<div class="field"><label for="doc-ed-name">문서 제목</label>'
            f'<input id="doc-ed-name" name="name" type="text" required value="{_esc(node["name"])}"></div>'
            '<div class="field"><label for="doc-ed-note">수정 메모 (버전 이력 기록)</label>'
            '<input id="doc-ed-note" name="change_note" type="text" placeholder="예: 현 직장 기준 용어 수정"></div>'
            "</div>"
            '<div class="row no-print">'
            '<button type="button" class="btn btn--quiet" data-doc-insert="## 소제목\n">H2 제목</button>'
            '<button type="button" class="btn btn--quiet" data-doc-insert="### 세부항목\n">H3 항목</button>'
            '<button type="button" class="btn btn--quiet" data-doc-insert="- [ ] 체크항목\n">체크리스트</button>'
            '<button type="button" class="btn btn--quiet" data-doc-insert="[콜아웃] 핵심 요약 내용\n">콜아웃</button>'
            '<button type="button" class="btn btn--quiet" data-doc-insert="| 항목 | 내용 | 비고 |\n| --- | --- | --- |\n| 예시 | 값 | 메모 |\n">표 삽입</button>'
            "</div>"
            '<div class="field"><label for="doc-ed-body">문서 본문 (마크다운 · 표 · 체크리스트)</label>'
            f'<textarea id="doc-ed-body" name="doc_body" class="doc-editor-textarea" rows="24">{_esc(doc_body)}</textarea></div>'
            '<div class="row">'
            '<button type="submit" class="btn btn--primary">문서 변경사항 저장</button>'
            "</div></form></section>"
            if can_edit
            else ""
        )
        editor_main_html = (
            '<div class="tab-bar no-print" role="tablist" aria-label="문서 열람 및 편집 전환">'
            '<button type="button" class="btn tab-btn" role="tab" data-tab-target="doc-read" aria-selected="true">서식 열람 뷰</button>'
            f"{edit_tab_btn}"
            + (
                '<button type="button" class="btn tab-btn" data-action="toggle-doc-split" aria-pressed="false">좌우 분할 편집</button>'
                if can_edit
                else ""
            )
            + '<button type="button" class="btn tab-btn" data-action="toggle-wiki-large" aria-pressed="false">글자 크게</button>'
            + "</div>"
            + '<div class="doc-split-host" data-doc-split-host="true">'
            + '<section class="wiki-reader-surface stack" data-tab-panel="doc-read">'
            + f"{toc_html}"
            + f'<div class="md-prose" data-wiki-prose="true">{rendered["html"]}</div>'
            + "</section>"
            + f"{edit_panel_html}"
            + "</div>"
        )
    elif kind == "pdf":
        pages_list = pdf_pages or []
        page_total = len(pages_list) or int(content.get("pages") or 1)
        init_p = max(1, min(int(initial_pdf_page or 1), max(1, page_total)))
        page_hash = f"#page={init_p}" if init_p > 1 else ""
        page_opts = ['<option value="all">전체 (' + str(len(pages_list)) + "쪽)</option>"]
        page_cards: list[str] = []
        for p in pages_list:
            p_no = int(p.get("page_no") or 1)
            sel_attr = " selected" if (init_p > 1 and p_no == init_p) else ""
            page_opts.append(f'<option value="{p_no}"{sel_attr}>{p_no} / {len(pages_list)}쪽</option>')
            page_cards.append(
                f'<article class="pdf-page-card" data-pdf-page-card="{p_no}" id="pdf-page-{p_no}">'
                '<header class="pdf-page-card__head">'
                f'<span class="badge">Page {p_no} / {len(pages_list)}</span>'
                f'<span class="dir-sub-meta">{_esc(node["name"])}</span>'
                "</header>"
                f'<pre class="pdf-page-card__body">{_esc(p.get("text") or "")}</pre>'
                "</article>"
            )
        if page_cards:
            reader_stage_html = "".join(page_cards)
        else:
            reader_stage_html = (
                '<div class="card stack-tight">'
                '<div class="eyebrow">SCANNED OR IMAGE-ONLY PDF</div>'
                '<p class="slide-lead">이 PDF는 스캔 이미지 기반이거나 추출 가능한 텍스트 레이어가 없습니다. 아래 버튼으로 원본 PDF를 새 탭에서 열거나 다운로드해 주세요.</p>'
                '<div class="row">'
                f'<a class="btn btn--primary" href="/market/drive/{_esc(nid)}/raw" target="_blank" rel="noopener">원본 PDF 새 탭에서 열기 ↗</a>'
                f'<a class="btn" href="/market/drive/{_esc(nid)}/raw?download=1">원본 PDF 다운로드</a>'
                "</div></div>"
            )
        page_stepper_html = (
            '<div class="pdf-page-stepper" data-pdf-page-nav="true" hidden>'
            '<button type="button" class="btn btn--quiet btn--compact pdf-step-btn" data-pdf-nav="prev" aria-label="이전 쪽">◀</button>'
            '<select class="pdf-page-select" data-pdf-page-select="true" aria-label="쪽 이동">'
            + "".join(page_opts)
            + "</select>"
            '<button type="button" class="btn btn--quiet btn--compact pdf-step-btn" data-pdf-nav="next" aria-label="다음 쪽">▶</button>'
            "</div>"
            if page_cards
            else ""
        )
        reader_controls_html = (
            '<div class="pdf-reader-controls" data-pdf-reader-controls="true" hidden>'
            '<input type="search" class="pdf-search-input" data-pdf-search="true" placeholder="본문 내 단어·계정과목 찾기..." aria-label="PDF 본문 검색">'
            f'<span class="chip pdf-match-chip" data-pdf-match-badge="true">{len(pages_list)}쪽</span>'
            "</div>"
            if page_cards
            else ""
        )
        editor_main_html = (
            f'<div class="pdf-viewer-workspace stack-tight" data-pdf-viewer-root="true" data-pdf-initial-page="{init_p}">'
            '<div class="pdf-reader-toolbar no-print">'
            '<div class="pdf-toolbar-top">'
            '<div class="pdf-mode-switch" role="tablist" aria-label="PDF 열람 방식 전환">'
            f'<button type="button" class="btn btn--compact tab-btn pdf-mode-tab" role="tab" data-pdf-mode-btn="reader" aria-selected="false" aria-pressed="false">텍스트 ({len(pages_list)}쪽)</button>'
            '<button type="button" class="btn btn--compact tab-btn pdf-mode-tab" role="tab" data-pdf-mode-btn="frame" aria-selected="true" aria-pressed="true">PDF 뷰어</button>'
            "</div>"
            f"{page_stepper_html}"
            "</div>"
            f"{reader_controls_html}"
            "</div>"
            f'<section class="pdf-reader-stage stack-tight" data-pdf-panel="reader" hidden>{reader_stage_html}</section>'
            '<section class="stack-tight" data-pdf-panel="frame">'
            f'<iframe class="pdf-viewer-frame" data-pdf-iframe="true" src="/market/drive/{_esc(nid)}/raw{page_hash}" title="{_esc(node["name"])} PDF 인앱 뷰어"></iframe>'
            "</section>"
            "</div>"
        )
    elif kind == "image":
        editor_main_html = (
            '<div class="card img-viewer-stage">'
            f'<img class="img-viewer-preview" src="/market/drive/{_esc(nid)}/raw" alt="{_esc(node["name"])}">'
            "</div>"
        )
    elif kind == "binary":
        preview_txt = str(content.get("preview_text") or "").strip()
        guide_txt = str(
            content.get("conversion_guide")
            or node.get("summary")
            or "레거시/전용 바이너리 원본 파일이 무손실 보관되어 있습니다."
        )
        preview_box = (
            f'<div class="stack-tight"><div class="kpi-tile__label">추출된 텍스트 · 메타데이터 미리보기</div>'
            f'<pre class="peek-pre">{_esc(preview_txt)}</pre></div>'
            if preview_txt
            else ""
        )
        convert_form = (
            f'<form method="post" action="/market/drive/{_esc(nid)}/convert-md" class="inline-form">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            '<button type="submit" class="btn">인앱 편집 문서(.md) 사본으로 변환</button>'
            "</form>"
            if (can_edit and preview_txt)
            else ""
        )
        editor_main_html = (
            '<div class="card stack">'
            '<div class="eyebrow">ARCHIVED ORIGINAL FILE</div>'
            f'<h2 class="card__title">{_esc(node["name"])}</h2>'
            f'<p class="slide-lead">{_esc(guide_txt)}</p>'
            f'<div class="status-meta">SHA-256: <code>{_esc(str(node.get("lineage_sha256") or "")[:16])}</code> · 용량: {int(node.get("size_bytes") or 0):,} bytes</div>'
            f"{preview_box}"
            f'<div class="row"><a class="btn btn--primary" href="/market/drive/{_esc(nid)}/raw?download=1">원본 파일 다운로드</a>{convert_form}</div>'
            "</div>"
        )
    else:
        # Presentation (.pptx) Slide-by-Slide Viewer & Editor
        slides_json = json.dumps(content, ensure_ascii=False)
        slides = content.get("slides") or [{"slide_no": 1, "title": "Slide 1", "body": "", "notes": ""}]
        slide_nav_btns = "".join(
            f'<button type="button" class="market-doc-item" data-ppt-slide-idx="{idx}" '
            f'aria-current="{"true" if idx == 0 else "false"}">'
            f'<div class="dir-sub-meta">Slide {idx + 1}</div>'
            f'<div><strong>{_esc(sl.get("title") or f"Slide {idx + 1}")}</strong></div>'
            "</button>"
            for idx, sl in enumerate(slides)
        )
        first_sl = slides[0]
        first_rendered = render_markdown_to_safe_html(str(first_sl.get("body") or ""))["html"]
        ppt_save_bar = (
            f'<form method="post" action="/market/drive/{_esc(nid)}/save" class="wb-save-bar no-print" '
            'data-ppt-save-form="true" data-ime-safe="true">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            '<textarea name="content_json" data-ppt-hidden-json="true" hidden></textarea>'
            '<div class="field wb-title-field"><label for="ppt-name" class="sr-only">발표자료 이름</label>'
            f'<input id="ppt-name" name="name" type="text" value="{_esc(node["name"])}"></div>'
            '<div class="field wb-note-field"><label for="ppt-note" class="sr-only">수정 메모</label>'
            '<input id="ppt-note" name="change_note" type="text" placeholder="슬라이드 수정 메모"></div>'
            '<button type="button" class="btn btn--quiet" data-ppt-action="add-slide">+ 슬라이드 추가</button>'
            '<button type="button" class="btn btn--quiet" data-ppt-action="delete-slide">슬라이드 삭제</button>'
            '<span class="chip" data-ppt-dirty="true">변경 없음</span>'
            '<button type="submit" class="btn btn--primary">슬라이드 저장</button>'
            "</form>"
            if can_edit
            else ""
        )
        ppt_edit_fields = (
            '<div class="stack-tight no-print" data-ppt-edit-box="true">'
            '<div class="field"><label for="ppt-sl-title">슬라이드 제목 편집</label>'
            f'<input id="ppt-sl-title" type="text" data-ppt-field="title" value="{_esc(first_sl.get("title") or "")}"></div>'
            '<div class="field"><label for="ppt-sl-body">슬라이드 본문 · 표 편집</label>'
            f'<textarea id="ppt-sl-body" rows="10" class="doc-editor-textarea" data-ppt-field="body">{_esc(first_sl.get("body") or "")}</textarea></div>'
            '<div class="field"><label for="ppt-sl-notes">발표자 노트 편집</label>'
            f'<textarea id="ppt-sl-notes" rows="3" data-ppt-field="notes">{_esc(first_sl.get("notes") or "")}</textarea></div>'
            "</div>"
            if can_edit
            else ""
        )
        editor_main_html = (
            '<div class="stack-tight" data-ppt-editor="true" '
            f'data-ppt-editable="{"true" if can_edit else "false"}">'
            f'<textarea id="moa-ppt-initial-json" hidden readonly>{_esc(slides_json)}</textarea>'
            f"{ppt_save_bar}"
            '<div class="market-split-view">'
            '<aside class="wiki-list-pane stack-tight no-print" aria-label="슬라이드 목차">'
            f'<div class="kpi-tile__label">슬라이드 목록 (<span data-ppt-count="true">{len(slides)}</span>장)</div>'
            f'<div class="market-doc-list" data-ppt-list="true">{slide_nav_btns}</div>'
            "</aside>"
            '<article class="wiki-reader-surface stack">'
            f'<h2 class="slide-title" data-ppt-view-title="true">{_esc(first_sl.get("title") or "Slide 1")}</h2>'
            f'<div class="md-prose" data-ppt-view-body="true">{first_rendered}</div>'
            f"{ppt_edit_fields}"
            "</article>"
            "</div>"
            "</div>"
        )

    share_dlg = (
        _render_share_dialog(
            node=node,
            permissions=permissions,
            candidate_users=candidate_users,
            departments=departments,
            csrf_token=csrf_token,
            next_url=f"/market/drive/{nid}",
        )
        if can_share
        else ""
    )

    ver_no = int(node.get("current_version") or 1)
    sibs = sibling_nodes or []
    sib_links = "".join(
        f'<a class="tax-nav-link" href="/market/drive{_esc(_qs({"folder": sn["id"]})) if sn["node_kind"] == "folder" else f"/market/drive/{_esc(sn["id"])}"}" '
        f'aria-current="{"true" if str(sn["id"]) == nid else "false"}">'
        f'<span class="tree-folder-label">{"📁 " if sn["node_kind"] == "folder" else ""}{_esc(sn["name"])}</span>'
        "</a>"
        for sn in sibs
    )
    sibling_rail_html = (
        '<aside class="wb-sibling-rail no-print" data-editor-files-rail="true" hidden aria-label="같은 폴더 내 파일 전환">'
        '<div class="wb-rail-head">'
        '<strong>같은 폴더 자료</strong>'
        f'<a class="btn btn--quiet btn--compact" href="{_esc(back_href)}">상위 폴더</a>'
        "</div>"
        f'<nav class="tax-nav-list wb-sibling-list">{sib_links}</nav>'
        "</aside>"
    )

    util_rail_html = ""
    if kind == "workbook":
        promote_form = (
            f'<form method="post" action="/market/drive/{_esc(nid)}/promote-sheet" class="stack-tight" data-util-promote-form="true">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            '<input type="hidden" name="sheet_idx" value="0" data-util-promote-sheet-idx="true">'
            '<div class="field"><label for="util-promote-title">데이터 마켓 테이블명</label>'
            f'<input id="util-promote-title" name="custom_title" type="text" value="{_esc(Path(str(node["name"])).stem)}" required></div>'
            '<div class="field"><label for="util-promote-hdr">헤더 행 번호 (0=자동감지)</label>'
            '<input id="util-promote-hdr" name="header_row" type="number" min="0" max="50" value="0"></div>'
            '<button type="submit" class="btn btn--primary btn--compact">★ 현재 시트를 데이터 마켓 테이블로 발행</button>'
            '<div class="status-meta" data-util-promote-status="true">현재 시트를 정형 데이터 마켓 테이블로 발행합니다.</div>'
            "</form>"
            if user.role not in (Role.INVESTOR, Role.EXTERNAL_PARTNER)
            else ""
        )
        util_rail_html = (
            '<aside class="wb-util-rail no-print" data-data-util-rail="true" hidden aria-label="선택 데이터 즉시 활용">'
            '<div class="wb-rail-head">'
            '<strong>📊 데이터 즉시 활용</strong>'
            '<button type="button" class="btn btn--quiet btn--compact" data-action="toggle-data-util">닫기</button>'
            "</div>"
            '<div class="status-meta" data-util-range="true">셀 또는 범위를 드래그해 선택하세요.</div>'
            '<div class="wb-util-section">'
            '<div class="kpi-tile__label">선택 범위 1클릭 복사</div>'
            '<div class="wb-util-btn-row">'
            '<button type="button" class="btn btn--compact" data-util-copy="tsv">Excel/TSV</button>'
            '<button type="button" class="btn btn--compact" data-util-copy="md">Markdown 표</button>'
            '<button type="button" class="btn btn--compact" data-util-copy="json">JSON</button>'
            "</div>"
            '<div class="status-meta" data-util-copy-status="true">형식을 누르면 선택 범위가 클립보드에 복사됩니다.</div>'
            "</div>"
            '<div class="wb-util-section">'
            '<div class="kpi-tile__label">숫자 데이터 빠른 집계 · 미니 차트</div>'
            '<div class="wb-util-stats" data-util-stats="true">숫자 셀을 선택하면 합계·평균·중앙값·막대 차트가 표시됩니다.</div>'
            '<div class="wb-util-bars" data-util-bars="true"><div class="wb-util-empty">숫자 범위를 드래그하면 행별 막대 비교가 표시됩니다.</div></div>'
            "</div>"
            f'<div class="wb-util-section">{promote_form}</div>'
            "</aside>"
        )

    compact_save_form = ""
    if kind == "workbook" and can_edit:
        compact_save_form = (
            f'<form id="drive-primary-save-form" method="post" action="/market/drive/{_esc(nid)}/save" '
            'class="wb-topbar-form" data-wb-save-form="true" data-ime-safe="true">'
            f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
            f'<input type="hidden" name="base_version" value="{ver_no}" data-wb-base-version-input="true">'
            '<textarea name="content_json" data-wb-hidden-json="true" hidden></textarea>'
            "</form>"
        )

    title_control_html = (
        f'<input id="wb-file-name" class="wb-inline-title-input" name="name" form="drive-primary-save-form" '
        f'type="text" value="{_esc(node["name"])}" aria-label="파일 이름">'
        if (kind == "workbook" and can_edit)
        else f'<h1 class="wb-topbar-title" title="{_esc(node["name"])}">{_esc(node["name"])}</h1>'
    )
    save_controls_html = (
        '<label class="status-meta wb-autosave-label wb-desktop-only" title="수정 후 3초 뒤 자동 저장">'
        '<input type="checkbox" data-wb-autosave="true"> 자동저장</label>'
        '<button type="submit" form="drive-primary-save-form" class="btn btn--primary btn--compact" data-wb-save-btn="true">저장<span class="wb-desktop-only"> (Ctrl+S)</span></button>'
        if (kind == "workbook" and can_edit)
        else ""
    )
    util_toggle_btn = (
        '<button type="button" class="btn btn--compact wb-desktop-only" data-action="toggle-data-util" aria-pressed="false">📊 데이터 활용</button>'
        f'<button type="button" class="btn btn--compact wb-desktop-only" data-action="open-smart-workbook" '
        f'data-node-id="{_esc(nid)}" data-parent-id="{_esc(str(node.get("parent_id") or ""))}" '
        f'data-can-edit="{"1" if (can_edit and not int(node.get("is_locked") or 0)) else "0"}">✦ 표 정제·병합</button>'
        if kind == "workbook"
        else (
            f'<a class="btn btn--primary btn--compact" href="/market/drive/{_esc(nid)}/raw" target="_blank" rel="noopener">원본<span class="wb-desktop-only"> PDF</span> ↗</a>'
            if kind == "pdf"
            else ""
        )
    )
    presence_topbar_html = (
        '<div class="wb-collab-presence wb-desktop-only" data-wb-collab-presence="true" aria-live="polite"></div>'
        if kind == "workbook"
        else ""
    )
    wb_menu_util_items = (
        '<button type="button" class="nav-popover-item" data-action="toggle-data-util" aria-pressed="false" role="menuitem">📊 데이터 활용 패널</button>'
        f'<button type="button" class="nav-popover-item" data-action="open-smart-workbook" '
        f'data-node-id="{_esc(nid)}" data-parent-id="{_esc(str(node.get("parent_id") or ""))}" '
        f'data-can-edit="{"1" if (can_edit and not int(node.get("is_locked") or 0)) else "0"}" role="menuitem">✦ 스마트 표 정제 · 병합</button>'
        if kind == "workbook"
        else ""
    )
    note_menu_input = (
        '<div class="wb-menu-note-box">'
        '<label for="wb-change-note" class="dir-sub-meta">이번 저장 메모 (선택)</label>'
        '<input id="wb-change-note" name="change_note" form="drive-primary-save-form" type="text" placeholder="예: 26년 전망치 보정">'
        "</div>"
        '<hr class="nav-popover-sep">'
        if (kind == "workbook" and can_edit)
        else ""
    )
    share_menu_btn = (
        '<button type="button" class="nav-popover-item" data-dialog-open="drive-share-drawer" role="menuitem">공유 · 권한 관리</button>'
        if can_share
        else ""
    )
    clone_menu_item = (
        f'<form method="post" action="/market/drive/{_esc(nid)}/clone">'
        f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
        '<button type="submit" class="nav-popover-item" role="menuitem">사본으로 복제</button>'
        "</form>"
        if user.role not in (Role.INVESTOR, Role.EXTERNAL_PARTNER)
        else ""
    )

    body = (
        '<div class="wb-app-frame">'
        f"{compact_save_form}"
        '<div class="wb-app-topbar no-print">'
        '<div class="wb-app-topbar__left">'
        f'<a class="btn btn--quiet btn--compact wb-icon-btn" href="{_esc(back_href)}" title="상위 폴더로 이동" aria-label="상위 폴더로 이동">←<span class="wb-desktop-only"> 폴더</span></a>'
        '<button type="button" class="btn btn--quiet btn--compact wb-icon-btn" data-action="toggle-editor-files" aria-pressed="false" title="같은 폴더 파일 목록" aria-label="같은 폴더 파일 목록">☰<span class="wb-desktop-only"> 목록</span></button>'
        f'<span class="wb-desktop-only">{_node_badge_html(kind, short=True)}</span>'
        f"{title_control_html}"
        f'<button type="button" class="btn btn--quiet btn--compact wb-desktop-only" data-drive-pin="{_esc(nid)}" '
        f'data-csrf="{_esc(csrf_token)}" data-preserve-label="true" aria-pressed="{"true" if is_pinned else "false"}">'
        f'{"★ 고정됨" if is_pinned else "☆ 고정"}</button>'
        '<details class="action-menu wb-desktop-only" data-popover-menu="true">'
        '<summary class="btn btn--quiet btn--compact">경로 ▾</summary>'
        f'<div class="action-menu__panel"><div class="wb-menu-note-box">{breadcrumb_html}<div class="dir-sub-meta">소유자: {_esc(node["owner_user_id"])} · {_esc(_ACCESS_LABELS.get(access_level, "열람"))}</div></div></div>'
        "</details>"
        "</div>"
        '<div class="wb-app-topbar__right">'
        f'<span class="status-meta wb-desktop-only" data-wb-dirty-badge="true"><span class="status-dot status-dot--ok"></span>저장됨 v{ver_no}</span>'
        f"{presence_topbar_html}"
        f"{save_controls_html}"
        f"{util_toggle_btn}"
        '<details class="action-menu" data-popover-menu="true">'
        '<summary class="btn btn--compact wb-menu-trigger" aria-label="파일 메뉴 및 버전">⋯<span class="wb-desktop-only"> 메뉴</span></summary>'
        '<div class="action-menu__panel" role="menu">'
        f'<div class="wb-menu-note-box">{breadcrumb_html}<div class="dir-sub-meta">소유자: {_esc(node["owner_user_id"])} · {_esc(_ACCESS_LABELS.get(access_level, "열람"))} · v{ver_no}</div></div>'
        '<hr class="nav-popover-sep">'
        f"{note_menu_input}"
        f'<button type="button" class="nav-popover-item" data-drive-pin="{_esc(nid)}" '
        f'data-csrf="{_esc(csrf_token)}" aria-pressed="{"true" if is_pinned else "false"}" role="menuitem">'
        f'{"★ 고정됨" if is_pinned else "☆ 고정"}</button>'
        f"{wb_menu_util_items}"
        f'<button type="button" class="nav-popover-item" data-dialog-open="drive-history-drawer" role="menuitem">버전 이력 · 복원 (v{ver_no})</button>'
        f"{share_menu_btn}"
        f"{clone_menu_item}"
        '<hr class="nav-popover-sep">'
        f'{"".join(export_items)}'
        "</div>"
        "</details>"
        "</div>"
        "</div>"
        '<div class="wb-app-shell" data-editor-shell="true">'
        f"{sibling_rail_html}"
        f'<div class="wb-app-center">{editor_main_html}</div>'
        f"{util_rail_html}"
        "</div>"
        f"{history_drawer_html}"
        f"{share_dlg}"
        "</div>"
    )
    return render_shell(
        title=str(node["name"]),
        active_path="/market/drive",
        user=user,
        display_name=display_name,
        csrf_token=csrf_token,
        reauth_fresh=reauth_fresh,
        body_html=body,
        banner_message=banner_message,
        banner_kind=banner_kind,
        fluid=True,
        app_shell=(kind == "workbook"),
        slim_nav=True,
    )
