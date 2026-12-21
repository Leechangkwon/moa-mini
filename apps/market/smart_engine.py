"""Zero-LLM Deterministic Smart Data Finder, Normalizer & Table Assembler Engine (POC)."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import threading
import time
from typing import Any

from apps.archive.search import search_archive
from apps.core.authz import ResourceContext, Role, Sensitivity, UserPrincipal, decide_access
from apps.core.paths import AppPaths, nfc_name, safe_join
from apps.core.phi_gate import scan_text_for_phi
from apps.db.store import DatabaseStore, utc_iso
from apps.market.drive_vault import (
    _sanitize_text_block,
    create_blank_drive_file,
    export_workbook_to_xlsx_bytes,
    get_archive_node,
    ingest_drive_file,
    resolve_bulk_node_access,
    resolve_node_access,
    save_drive_node_content,
)
from apps.market.hub import (
    list_accessible_datasets,
    query_collection_explorer,
    query_structured_explorer,
)
from apps.reports.builder import list_snapshots

_INDEX_BATCH_SIZE = 15
_MAX_BLOCKS_PER_SHEET = 8
_MAX_BLOCK_ROWS = 200
_MAX_BLOCK_COLS = 25
_MAX_CELL_LEN = 120
_MAX_PDF_PAGES = 60
_INDEX_LOCK = threading.Lock()
_BG_INDEX_THREAD: threading.Thread | None = None

_TOKEN_RE = re.compile(r"[0-9A-Za-z가-힣_]+")
_PERIOD_RE = re.compile(r"(?:FY\s*20\d{2}|FY\s*\d{2}|20\d{2}|'\d{2}년|\d{2}년)", re.IGNORECASE)
_YEAR_RANGE_RE = re.compile(r"(20\d{2}|\d{2})\s*[~\-–]\s*(20\d{2}|\d{2})\s*년?")
_TOTAL_ROW_RE = re.compile(r"^(?:합\s*계|총\s*계|소\s*계|total|sum|subtotal|grand\s*total)$", re.IGNORECASE)
_NUM_STR_RE = re.compile(r"^[+\-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?$")

_SYNONYM_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("매출", ("매출", "실적", "수납", "수입", "revenue", "kpi")),
    ("손익", ("손익", "영업이익", "ebitda", "이익", "정산", "비용")),
    ("목표", ("목표", "계획", "시나리오", "bp", "예산", "전망")),
    ("실사", ("실사", "ir", "dd", "rfi", "nda", "반출", "투자")),
    ("진행중", ("진행중", "진행 중", "검토중", "검토 중", "대기", "수취")),
    ("완료", ("완료", "확정", "승인", "체결", "제출")),
    ("병원", ("병원", "지점", "거점", "클리닉", "의원", "브랜드")),
)

_BRAND_ALIASES: tuple[tuple[str, ...], ...] = (
    ("플랜", "플란", "plan"),
    ("리팅", "liting", "lifting"),
    ("다이트", "daeat", "daite"),
    ("셀팅", "cellting"),
    ("모모", "momo"),
    ("딜로이트", "deloitte", "안진", "앵커"),
)

_DOCUMENT_GENRE_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("보고서", ("보고서", "보고", "보고용", "보고자료", "주간보고", "실적보고", "경영보고", "감사보고서", "미팅보고", "리포트", "report")),
    ("계획서", ("계획서", "사업계획", "계획", "기획서", "기획안", "중장기")),
    ("소개서", ("소개서", "회사소개", "소개", "제안서", "teaser", "티저")),
    ("매뉴얼", ("매뉴얼", "인수인계", "인계서", "인계", "절차서", "업무절차", "정의서", "가이드", "sop")),
    ("계약서", ("계약서", "계약", "협약서", "합의서", "약정서", "nda")),
    ("회의록", ("회의록", "회의", "미팅", "미팅보고", "주간보고", "일일업무")),
    ("정산서", ("정산서", "정산", "정산내역")),
)
_AUX_SHEET_RE = re.compile(r"^(?:ref\.?|참고|별첨|표지|cover|목차|index)$", re.IGNORECASE)
_SCRATCH_NAME_RE = re.compile(r"^(?:새\s*microsoft|새\s*텍스트|통합\s*문서|untitled)", re.IGNORECASE)
_DOC_SUFFIX_RE = re.compile(r"^([가-힣]{2,})(?:서|안|본|표|장)$")

_STATUS_FILTER_WORDS: tuple[str, ...] = ("진행중", "진행 중", "검토중", "검토 중", "완료", "확정", "승인")
_STATUS_HEADER_STOP_WORDS: frozenset[str] = frozenset(
    {"완료", "진행", "진행중", "진행 중", "검토중", "검토 중", "대기", "보류", "o", "x", "-", "y", "n"}
)
_DATE_CELL_RE = re.compile(r"^(?:20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}/\d{1,2})(?:\([^)]+\))?$")
_DEPRECATED_SHEET_RE = re.compile(r"^(?:\(\s*x\s*\)|\[\s*x\s*\]|x_|구[)_])|의\s*사본|백업|삭제|\bold\b|\btemp\b", re.IGNORECASE)
_SERIES_PREFIX_RE = re.compile(r"^\s*(?:★\s*)?(?:\([^)]*\)|\[[^\]]*\])\s*")
_SERIES_CODE_RE = re.compile(r"^\d{3}[_\-\s]+")
_SERIES_DATE_RE = re.compile(r"(?:20\d{6}|[2-3]\d{5})")
_SERIES_VER_RE = re.compile(r"(?:v(?:er)?\.?\s*(\d+)(?:\.(\d+))?|\bvf\b|\([a-z]{3}-\d{2}\)|최종본|최종|수정본|사본\s*\d*|\(\d+\))", re.IGNORECASE)
_DECISION_HINT_WORDS: tuple[str, ...] = ("결정", "확정", "합의", "승인", "체결", "조항", "조건")
_PIVOT_HINT_WORDS: tuple[str, ...] = ("합계", "요약", "피벗", "집계", "통계", "비중", "건수")
_COMPARE_HINT_WORDS: tuple[str, ...] = ("비교", "추이", "대비", "증감", "대조", "병합", "취합")
_EXCLUDE_TOTAL_HINTS: tuple[str, ...] = ("지점별", "병원별", "트랙별", "시나리오별", "부서별", "유형별")

_FORMAT_BADGE_MAP: dict[str, str] = {
    "workbook_table": "XLS 표",
    "ppt_table": "PPT 표",
    "ppt_slide": "PPT 쪽",
    "pdf_page": "PDF 쪽",
    "doc_table": "DOC 표",
    "doc_section": "DOC 섹션",
    "image_ref": "이미지",
    "binary_preview": "파일",
    "market_table": "마켓 TBL",
    "market_wiki": "마켓 DOC",
    "market_chat": "마켓 MSG",
    "archive_item": "아카이브",
}


def _col_letter(col_idx: int) -> str:
    out = ""
    n = col_idx + 1
    while n > 0:
        rem = (n - 1) % 26
        out = chr(65 + rem) + out
        n = (n - 1) // 26
    return out


def _coord_str(r0: int, c0: int) -> str:
    return f"{_col_letter(c0)}{r0 + 1}"


def _parse_numeric_value(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if val == val else None
    s = str(raw).strip()
    if not s or s in ("-", "—", "N/A", "nan", "NaN"):
        return None
    if s.startswith("="):
        return None
    clean = s.replace("₩", "").replace("$", "").replace(",", "").replace(" ", "")
    mult = 1.0
    if clean.endswith("%"):
        clean = clean[:-1]
    elif clean.endswith("억원"):
        clean = clean[:-2]
        mult = 100000000.0
    elif clean.endswith("억"):
        clean = clean[:-1]
        mult = 100000000.0
    elif clean.endswith("만원"):
        clean = clean[:-2]
        mult = 10000.0
    try:
        val = float(clean) * mult
    except ValueError:
        return None
    return val if val == val else None


def _format_num_display(val: float, *, is_pct: bool = False) -> str:
    if is_pct:
        sign = "+" if val > 0 else ""
        return f"{sign}{val:.1f}%"
    if abs(val - round(val)) < 1e-6:
        return f"{int(round(val)):,}"
    return f"{val:,.1f}"


def _expand_period_token(tok: str) -> list[str]:
    clean = tok.strip()
    out: list[str] = []
    if re.fullmatch(r"\d{2}", clean):
        yr = f"20{clean}"
        out.extend([yr, f"FY{yr}", f"FY{clean}"])
    elif re.fullmatch(r"20\d{2}", clean):
        short = clean[2:]
        out.extend([clean, f"FY{clean}", f"FY{short}"])
    return out


def parse_smart_intent(query: str) -> dict[str, Any]:
    """Deterministically decompose Korean/English query into 5 structured slots & expanded search tokens."""
    norm_q = nfc_name(query or "").strip()
    raw_tokens = _TOKEN_RE.findall(norm_q)

    periods: list[str] = []
    for m in _YEAR_RANGE_RE.finditer(norm_q):
        y1_raw, y2_raw = m.group(1), m.group(2)
        y1 = int(f"20{y1_raw}") if len(y1_raw) == 2 else int(y1_raw)
        y2 = int(f"20{y2_raw}") if len(y2_raw) == 2 else int(y2_raw)
        if y1 <= y2 and (y2 - y1) <= 10:
            for yr in range(y1, y2 + 1):
                for p in _expand_period_token(str(yr)):
                    if p not in periods:
                        periods.append(p)
    for m in _PERIOD_RE.finditer(norm_q):
        digits = re.search(r"(\d{2,4})", m.group(0))
        if digits:
            for p in _expand_period_token(digits.group(1)):
                if p not in periods:
                    periods.append(p)
    if "작년" in norm_q:
        for p in _expand_period_token("2025"):
            if p not in periods:
                periods.append(p)
    if "올해" in norm_q or "금년" in norm_q:
        for p in _expand_period_token("2026"):
            if p not in periods:
                periods.append(p)

    metrics: list[str] = []
    expanded_tokens: list[str] = []
    for tok in raw_tokens:
        t_low = tok.lower()
        if t_low not in expanded_tokens:
            expanded_tokens.append(t_low)
        for canonical, group in _SYNONYM_GROUPS:
            if t_low in group or any(g in t_low for g in group if len(g) >= 2):
                if canonical not in metrics:
                    metrics.append(canonical)
                for syn in group:
                    s_low = syn.lower()
                    if s_low not in expanded_tokens:
                        expanded_tokens.append(s_low)

    status_filters: list[str] = []
    for sw in _STATUS_FILTER_WORDS:
        if sw in norm_q and sw not in status_filters:
            status_filters.append(sw)

    exclude_totals = any(h in norm_q for h in _EXCLUDE_TOTAL_HINTS)
    only_decisions = any(h in norm_q for h in _DECISION_HINT_WORDS)
    if any(h in norm_q for h in _PIVOT_HINT_WORDS):
        operation = "pivot_summary"
    elif any(h in norm_q for h in _COMPARE_HINT_WORDS):
        operation = "compare"
    else:
        operation = "extract"

    stop_words = {
        "에서", "으로", "하고", "있는", "없는", "자료", "데이터", "찾아", "찾기", "정리",
        "비교", "합계", "요약", "추출", "취합", "한표로", "기준", "대한", "관련", "것만",
        "건만", "표로", "이력", "목록", "작년", "올해", "금년",
    }
    entities: list[str] = []
    entity_aliases: list[str] = []
    for tok in raw_tokens:
        t_low = tok.lower()
        if len(t_low) < 2:
            continue
        if t_low in stop_words or re.fullmatch(r"\d+(?:년|월|일)?", t_low):
            continue
        if any(t_low == p.lower() for p in periods):
            continue
        if any(t_low == s.lower() for s in status_filters):
            continue
        is_metric_syn = False
        for _canon, grp in _SYNONYM_GROUPS:
            if t_low in grp:
                is_metric_syn = True
                break
        if not is_metric_syn:
            if tok not in entities:
                entities.append(tok)
            for alias_grp in _BRAND_ALIASES:
                if t_low in alias_grp:
                    for al in alias_grp:
                        if al not in entity_aliases:
                            entity_aliases.append(al)
                        if al not in expanded_tokens:
                            expanded_tokens.append(al)

    doc_genres: list[str] = []
    stem_tokens: list[str] = []
    for tok in raw_tokens:
        t_low = tok.lower()
        for g_canon, g_words in _DOCUMENT_GENRE_GROUPS:
            if t_low in g_words or any(w in t_low for w in g_words if len(w) >= 2):
                if g_canon not in doc_genres:
                    doc_genres.append(g_canon)
                for gw in g_words:
                    if gw not in stem_tokens:
                        stem_tokens.append(gw)
                    if gw not in expanded_tokens:
                        expanded_tokens.append(gw)
        m_suf = _DOC_SUFFIX_RE.match(t_low)
        if m_suf:
            stem = m_suf.group(1)
            if len(stem) >= 2 and stem not in stem_tokens:
                stem_tokens.append(stem)
            if len(stem) >= 2 and stem not in expanded_tokens:
                expanded_tokens.append(stem)

    is_doc_catalog = bool(doc_genres) and not periods and not status_filters and len(entities) <= 2

    return {
        "raw_query": norm_q,
        "entities": entities[:8],
        "entity_aliases": entity_aliases[:16],
        "periods": periods[:16],
        "metrics": metrics[:6],
        "doc_genres": doc_genres[:4],
        "stem_tokens": stem_tokens[:20],
        "is_doc_catalog": is_doc_catalog,
        "filters": {
            "status": status_filters,
            "exclude_totals": exclude_totals,
            "only_decisions": only_decisions,
        },
        "operation": operation,
        "expanded_tokens": expanded_tokens[:36],
    }


def _unmerge_and_fill_rows(sheet: dict[str, Any]) -> list[list[str]]:
    """Produce a normalized copy of sheet rows with merged cells & leading blank category labels filled."""
    raw_rows = sheet.get("rows") or []
    if not isinstance(raw_rows, list) or not raw_rows:
        return []
    max_c = max((len(r) for r in raw_rows if isinstance(r, list)), default=0)
    if max_c <= 0:
        return []
    grid: list[list[str]] = []
    for r in raw_rows[:MAX_ROWS_CAP]:
        if not isinstance(r, list):
            grid.append([""] * max_c)
            continue
        padded = [nfc_name(str(c if c is not None else "")).strip()[:_MAX_CELL_LEN] for c in r[:_MAX_BLOCK_COLS]]
        while len(padded) < min(max_c, _MAX_BLOCK_COLS):
            padded.append("")
        grid.append(padded)

    col_cap = len(grid[0]) if grid else 0
    for m in sheet.get("merges") or []:
        if not isinstance(m, dict):
            continue
        r1 = int(m.get("r1", 0))
        c1 = int(m.get("c1", 0))
        r2 = int(m.get("r2", r1))
        c2 = int(m.get("c2", c1))
        if r1 < 0 or c1 < 0 or r1 >= len(grid) or c1 >= col_cap:
            continue
        anchor = grid[r1][c1]
        if not anchor:
            continue
        for rr in range(r1, min(r2 + 1, len(grid))):
            for cc in range(c1, min(c2 + 1, col_cap)):
                if not grid[rr][cc]:
                    grid[rr][cc] = anchor
    return grid


MAX_ROWS_CAP = 500


def _is_row_nonempty(row: list[str]) -> bool:
    return any(bool(c.strip()) for c in row)


def _row_nonempty_count(row: list[str]) -> int:
    return sum(1 for c in row if c.strip())


def _is_numeric_dominant(row: list[str]) -> bool:
    vals = [c.strip() for c in row if c.strip()]
    if not vals:
        return False
    num_cnt = sum(1 for v in vals if _parse_numeric_value(v) is not None)
    return num_cnt >= max(1, len(vals) // 2)


def _looks_like_sub_header_cell(cell: str) -> bool:
    s = cell.strip()
    if not s:
        return True
    if len(s) > 24 or "\n" in s or "[REDACTED_PHI]" in s:
        return False
    if s.lower() in _STATUS_HEADER_STOP_WORDS:
        return False
    if _DATE_CELL_RE.match(s):
        return False
    if _parse_numeric_value(s) is not None and not _PERIOD_RE.search(s):
        return False
    return True


def _flatten_table_headers(block_rows: list[list[str]], used_cols: list[int]) -> tuple[list[str], int]:
    """Flatten 1- or genuine 2-row hierarchical headers without absorbing data rows."""
    width = len(used_cols)
    if not block_rows or width <= 0:
        return [], 0

    r0 = [block_rows[0][c] if c < len(block_rows[0]) else "" for c in used_cols]
    data_offset = 1
    if len(block_rows) >= 3:
        r1 = [block_rows[1][c] if c < len(block_rows[1]) else "" for c in used_cols]
        r0_nonempty = [x.strip() for x in r0 if x.strip()]
        r0_has_group_dups = len(set(r0_nonempty)) < len(r0_nonempty)
        r0_sparse = len(r0_nonempty) <= max(1, width // 2)
        r0_already_distinct = (len(r0_nonempty) >= max(2, (width * 3 + 3) // 4)) and not r0_has_group_dups
        r0_has_num = any(_parse_numeric_value(x) is not None and not _PERIOD_RE.search(x) for x in r0_nonempty)
        r1_ok = _row_nonempty_count(r1) >= 2 and all(_looks_like_sub_header_cell(x) for x in r1)
        if not r0_has_num and (r0_has_group_dups or r0_sparse) and not r0_already_distinct and r1_ok:
            merged_hdrs: list[str] = []
            for idx in range(width):
                top = r0[idx].strip()
                sub = r1[idx].strip()
                if top and sub and top != sub and len(top) <= 18:
                    merged_hdrs.append(f"{top}_{sub}")
                else:
                    merged_hdrs.append(sub or top or f"열{idx + 1}")
            r0 = merged_hdrs
            data_offset = 2

    seen: dict[str, int] = {}
    clean_hdrs: list[str] = []
    for idx, h in enumerate(r0):
        base = h.strip() or f"열{idx + 1}"
        if base in seen:
            seen[base] += 1
            clean_hdrs.append(f"{base}_{seen[base]}")
        else:
            seen[base] = 1
            clean_hdrs.append(base)
    return clean_hdrs, data_offset


def normalize_sheet_to_blocks(
    sheet: dict[str, Any],
    *,
    sheet_idx: int = 0,
    max_blocks: int = _MAX_BLOCKS_PER_SHEET,
) -> list[dict[str, Any]]:
    """Detect contiguous table blocks inside a sheet, skip banner rows, unmerge Fill-down, and flatten headers."""
    s_name = nfc_name(str(sheet.get("name") or f"Sheet{sheet_idx + 1}")).strip()
    grid = _unmerge_and_fill_rows(sheet)
    if not grid:
        return []

    blocks: list[dict[str, Any]] = []
    r_idx = 0
    total_r = len(grid)
    pending_caption = ""
    while r_idx < total_r and len(blocks) < max_blocks:
        if not _is_row_nonempty(grid[r_idx]):
            r_idx += 1
            continue
        distinct_vals = {c.strip() for c in grid[r_idx] if c.strip()}
        if len(distinct_vals) == 1:
            sole = next(iter(distinct_vals))
            if r_idx + 1 < total_r and (not _is_row_nonempty(grid[r_idx + 1]) or len({c.strip() for c in grid[r_idx + 1] if c.strip()}) >= 2):
                pending_caption = sole[:60]
                r_idx += 1
                while r_idx < total_r and not _is_row_nonempty(grid[r_idx]):
                    r_idx += 1
                continue

        start_r = r_idx
        while r_idx < total_r and _is_row_nonempty(grid[r_idx]):
            r_idx += 1
        end_r = r_idx - 1
        seg = grid[start_r : end_r + 1]
        if len(seg) < 2:
            pending_caption = ""
            continue

        used_cols = [
            c_idx
            for c_idx in range(len(seg[0]))
            if any(c_idx < len(row) and row[c_idx].strip() for row in seg)
        ]
        if len(used_cols) < 2:
            pending_caption = ""
            continue
        headers, data_off = _flatten_table_headers(seg, used_cols)
        if not headers or data_off >= len(seg):
            pending_caption = ""
            continue

        # Prune empty/generic trailing sparse columns (< 10% populated)
        raw_data_seg = seg[data_off : data_off + _MAX_BLOCK_ROWS]
        keep_pos: list[int] = []
        for pos, hdr in enumerate(headers):
            col_c = used_cols[pos]
            non_empty_data = sum(1 for row in raw_data_seg if col_c < len(row) and row[col_c].strip())
            if re.fullmatch(r"열\d+", hdr) and non_empty_data < max(2, len(raw_data_seg) // 10):
                continue
            keep_pos.append(pos)
        if len(keep_pos) < 2:
            keep_pos = list(range(len(headers)))
        kept_cols = [used_cols[p] for p in keep_pos]
        headers = [headers[p] for p in keep_pos]

        data_rows: list[list[str]] = []
        last_lead = ""
        for raw_row in raw_data_seg:
            sliced = [raw_row[c] if c < len(raw_row) else "" for c in kept_cols]
            if not _is_row_nonempty(sliced):
                continue
            lead_val = sliced[0].strip()
            if lead_val:
                if _TOTAL_ROW_RE.match(lead_val):
                    last_lead = ""
                else:
                    last_lead = lead_val
            elif last_lead and len(sliced) >= 2 and any(x.strip() for x in sliced[1:]):
                second_val = sliced[1].strip()
                if second_val and not _TOTAL_ROW_RE.match(second_val):
                    sliced[0] = last_lead
            data_rows.append(sliced)

        if not data_rows:
            pending_caption = ""
            continue

        row_keys: list[str] = []
        seen_rk: set[str] = set()
        for row in data_rows:
            for cell in row[:2]:
                cv = cell.strip()
                if cv and len(cv) <= 50 and _parse_numeric_value(cv) is None and cv not in seen_rk:
                    seen_rk.add(cv)
                    row_keys.append(cv)
                    if len(row_keys) >= 60:
                        break
            if len(row_keys) >= 60:
                break

        period_tags: list[str] = []
        for txt in headers + row_keys[:20]:
            for pm in _PERIOD_RE.finditer(txt):
                digits = re.search(r"(\d{2,4})", pm.group(0))
                if digits:
                    for ep in _expand_period_token(digits.group(1)):
                        if ep not in period_tags:
                            period_tags.append(ep)

        cell_range = f"{_coord_str(start_r, kept_cols[0])}:{_coord_str(end_r, kept_cols[-1])}"
        loc_label = f"{s_name}!{cell_range}"
        blk_title = f"{s_name} · {pending_caption} ({cell_range})" if pending_caption else f"{s_name} ({cell_range})"
        excerpt_parts = ([pending_caption] if pending_caption else []) + [" | ".join(headers)]
        for dr in data_rows[:6]:
            excerpt_parts.append(" | ".join(x for x in dr[:8] if x))
        pending_caption = ""
        blocks.append(
            {
                "format_kind": "workbook_table",
                "block_title": blk_title[:180],
                "location_label": loc_label,
                "sheet_idx": sheet_idx,
                "cell_range": cell_range,
                "headers": headers,
                "row_keys": row_keys,
                "period_tags": period_tags,
                "table_rows": data_rows,
                "excerpt_text": "\n".join(excerpt_parts)[:2400],
            }
        )
    return blocks


def _extract_markdown_tables(md_text: str) -> list[tuple[list[str], list[list[str]]]]:
    """Parse pipe-delimited Markdown tables into (headers, rows)."""
    tables: list[tuple[list[str], list[list[str]]]] = []
    lines = (md_text or "").splitlines()
    idx = 0
    while idx < len(lines):
        ln = lines[idx].strip()
        if ln.startswith("|") and ln.endswith("|") and idx + 1 < len(lines):
            sep = lines[idx + 1].strip()
            if sep.startswith("|") and "---" in sep:
                headers = [c.strip() for c in ln.strip("|").split("|")]
                rows: list[list[str]] = []
                idx += 2
                while idx < len(lines):
                    rln = lines[idx].strip()
                    if not (rln.startswith("|") and rln.endswith("|")):
                        break
                    cells = [c.strip() for c in rln.strip("|").split("|")]
                    while len(cells) < len(headers):
                        cells.append("")
                    rows.append(cells[: len(headers)])
                    idx += 1
                if headers and rows:
                    tables.append((headers, rows[:_MAX_BLOCK_ROWS]))
                continue
        idx += 1
    return tables


def _extract_blocks_for_node(
    paths: AppPaths,
    node: dict[str, Any],
    folder_trail: str,
    sibling_names: list[str],
) -> list[dict[str, Any]]:
    """Extract searchable structured blocks from any MOA-Mini node kind."""
    kind = str(node.get("node_kind") or "")
    name = nfc_name(str(node.get("name") or ""))
    try:
        cobj = json.loads(str(node.get("content_json") or "{}"))
    except Exception:
        cobj = {}
    if not isinstance(cobj, dict):
        cobj = {}

    blocks: list[dict[str, Any]] = []

    if kind == "workbook":
        sheets = cobj.get("sheets") or []
        for s_idx, sh in enumerate(sheets):
            if not isinstance(sh, dict):
                continue
            blocks.extend(normalize_sheet_to_blocks(sh, sheet_idx=s_idx))

    elif kind == "presentation":
        slides = cobj.get("slides") or []
        for sl in slides[:80]:
            if not isinstance(sl, dict):
                continue
            s_no = int(sl.get("slide_no") or 1)
            s_title = nfc_name(str(sl.get("title") or f"Slide {s_no}")).strip()
            s_body = nfc_name(str(sl.get("body") or "")).strip()
            s_notes = nfc_name(str(sl.get("notes") or "")).strip()
            combined = "\n".join(x for x in (s_title, s_body, s_notes) if x)
            if combined:
                blocks.append(
                    {
                        "format_kind": "ppt_slide",
                        "block_title": s_title or f"Slide {s_no}",
                        "location_label": f"Slide {s_no}",
                        "sheet_idx": max(0, s_no - 1),
                        "cell_range": "",
                        "headers": [],
                        "row_keys": [],
                        "period_tags": [p for pm in _PERIOD_RE.finditer(combined) for p in _expand_period_token(re.search(r"(\d{2,4})", pm.group(0)).group(1))],  # type: ignore[union-attr]
                        "table_rows": [],
                        "excerpt_text": combined[:2400],
                    }
                )
            for t_idx, (hdrs, trows) in enumerate(_extract_markdown_tables(s_body), start=1):
                rkeys = [r[0] for r in trows[:40] if r and r[0]]
                blocks.append(
                    {
                        "format_kind": "ppt_table",
                        "block_title": f"{s_title} · 표 {t_idx}",
                        "location_label": f"Slide {s_no} (표 {t_idx})",
                        "sheet_idx": max(0, s_no - 1),
                        "cell_range": "",
                        "headers": hdrs,
                        "row_keys": rkeys,
                        "period_tags": [],
                        "table_rows": trows,
                        "excerpt_text": (" | ".join(hdrs) + "\n" + "\n".join(" | ".join(r) for r in trows[:5]))[:2000],
                    }
                )

    elif kind == "pdf":
        bronze_rel = str(node.get("bronze_rel_path") or "").strip()
        pdf_pages_indexed = 0
        if bronze_rel:
            try:
                pdf_path = safe_join(paths.bronze_dir, bronze_rel)
                if pdf_path.is_file():
                    from pypdf import PdfReader  # type: ignore

                    reader = PdfReader(str(pdf_path))
                    for p_idx, page in enumerate(reader.pages[:_MAX_PDF_PAGES], start=1):
                        raw_txt = page.extract_text() or ""
                        clean_txt, _ = _sanitize_text_block(raw_txt)
                        clean_txt = re.sub(r"[ \t]+", " ", clean_txt).strip()
                        if not clean_txt or scan_text_for_phi(clean_txt):
                            continue
                        pdf_pages_indexed += 1
                        blocks.append(
                            {
                                "format_kind": "pdf_page",
                                "block_title": f"{name} · Page {p_idx}",
                                "location_label": f"Page {p_idx}",
                                "sheet_idx": p_idx - 1,
                                "cell_range": "",
                                "headers": [],
                                "row_keys": [],
                                "period_tags": [p for pm in _PERIOD_RE.finditer(clean_txt) for p in _expand_period_token(re.search(r"(\d{2,4})", pm.group(0)).group(1))],  # type: ignore[union-attr]
                                "table_rows": [],
                                "excerpt_text": clean_txt[:2600],
                            }
                        )
            except Exception:
                pdf_pages_indexed = 0
        if pdf_pages_indexed == 0:
            pages = int(cobj.get("pages") or 1)
            blocks.append(
                {
                    "format_kind": "pdf_page",
                    "block_title": f"{name} (PDF {pages}쪽)",
                    "location_label": f"Page 1~{pages}",
                    "sheet_idx": 0,
                    "cell_range": "",
                    "headers": [],
                    "row_keys": [],
                    "period_tags": [],
                    "table_rows": [],
                    "excerpt_text": nfc_name(str(node.get("summary") or name)),
                }
            )

    elif kind == "document":
        body = nfc_name(str(cobj.get("body") or "")).strip()
        sections: list[tuple[str, list[str]]] = []
        cur_head = name
        cur_lines: list[str] = []
        for ln in body.splitlines():
            if ln.strip().startswith("#"):
                if cur_lines:
                    sections.append((cur_head, cur_lines))
                cur_head = ln.lstrip("# ").strip() or name
                cur_lines = []
            else:
                cur_lines.append(ln)
        if cur_lines or not sections:
            sections.append((cur_head, cur_lines))

        tbl_counter = 0
        for s_idx, (sec_title, sec_lines) in enumerate(sections[:40]):
            sec_txt = "\n".join(sec_lines).strip() or sec_title
            for hdrs, trows in _extract_markdown_tables(sec_txt):
                tbl_counter += 1
                rkeys = [r[0] for r in trows[:40] if r and r[0]]
                blocks.append(
                    {
                        "format_kind": "doc_table",
                        "block_title": f"{name} · {sec_title} · 표 {tbl_counter}",
                        "location_label": f"#{sec_title[:24]} · 표 {tbl_counter}",
                        "sheet_idx": s_idx,
                        "cell_range": "",
                        "headers": hdrs,
                        "row_keys": rkeys,
                        "period_tags": [],
                        "table_rows": trows,
                        "excerpt_text": (f"{sec_title}\n" + " | ".join(hdrs) + "\n" + "\n".join(" | ".join(r) for r in trows[:5]))[:2000],
                    }
                )
            blocks.append(
                {
                    "format_kind": "doc_section",
                    "block_title": sec_title[:80],
                    "location_label": f"#{sec_title[:36]}",
                    "sheet_idx": s_idx,
                    "cell_range": "",
                    "headers": [],
                    "row_keys": [],
                    "period_tags": [],
                    "table_rows": [],
                    "excerpt_text": sec_txt[:2400],
                }
            )

    elif kind == "image":
        ctx = " ".join(x for x in (name, folder_trail, " ".join(sibling_names[:10])) if x)
        blocks.append(
            {
                "format_kind": "image_ref",
                "block_title": name,
                "location_label": folder_trail or "폴더 이미지",
                "sheet_idx": 0,
                "cell_range": "",
                "headers": [],
                "row_keys": [],
                "period_tags": [],
                "table_rows": [],
                "excerpt_text": ctx[:1200],
            }
        )

    elif kind == "binary":
        prev = nfc_name(str(cobj.get("preview_text") or node.get("summary") or name)).strip()
        blocks.append(
            {
                "format_kind": "binary_preview",
                "block_title": name,
                "location_label": str(cobj.get("ext") or "FILE"),
                "sheet_idx": 0,
                "cell_range": "",
                "headers": [],
                "row_keys": [],
                "period_tags": [],
                "table_rows": [],
                "excerpt_text": prev[:2400],
            }
        )

    return blocks


def _save_blocks_for_node(
    conn: sqlite3.Connection,
    node: dict[str, Any],
    blocks: list[dict[str, Any]],
    now_str: str,
) -> None:
    nid = str(node["id"])
    doc_title = nfc_name(str(node.get("name") or "")).strip()
    old_ids = [
        str(r[0])
        for r in conn.execute(
            "SELECT block_id FROM archive_smart_blocks WHERE node_id = :nid",
            {"nid": nid},
        ).fetchall()
    ]
    if old_ids:
        for i in range(0, len(old_ids), 200):
            chunk = old_ids[i : i + 200]
            ph = ", ".join("?" for _ in chunk)
            conn.execute("".join(["DELETE FROM archive_smart_fts WHERE block_id IN (", ph, ")"]), chunk)
        conn.execute("DELETE FROM archive_smart_blocks WHERE node_id = :nid", {"nid": nid})

    block_rows: list[dict[str, Any]] = []
    fts_rows: list[dict[str, Any]] = []
    for idx, blk in enumerate(blocks):
        bid = f"{nid}__b{idx}"
        hdrs = blk.get("headers") or []
        rkeys = blk.get("row_keys") or []
        ptags = blk.get("period_tags") or []
        trows = blk.get("table_rows") or []
        excerpt = str(blk.get("excerpt_text") or "")
        block_rows.append(
            {
                "bid": bid,
                "nid": nid,
                "fk": str(blk.get("format_kind") or "doc_section"),
                "bt": str(blk.get("block_title") or doc_title)[:180],
                "ll": str(blk.get("location_label") or "")[:120],
                "si": int(blk.get("sheet_idx") or 0),
                "cr": str(blk.get("cell_range") or "")[:60],
                "hj": json.dumps(hdrs, ensure_ascii=False),
                "rkj": json.dumps(rkeys, ensure_ascii=False),
                "ptj": json.dumps(ptags, ensure_ascii=False),
                "trj": json.dumps(trows, ensure_ascii=False),
                "ex": excerpt,
                "ts": now_str,
            }
        )
        fts_rows.append(
            {
                "bid": bid,
                "dt": f"{doc_title} {blk.get('block_title', '')}".strip().lower(),
                "ht": " ".join(str(x) for x in hdrs).lower(),
                "rkt": " ".join(str(x) for x in rkeys).lower(),
                "bt": f"{' '.join(str(x) for x in ptags)} {excerpt}".strip().lower(),
            }
        )

    if block_rows:
        conn.executemany(
            "".join(
                [
                    "INSERT INTO archive_smart_blocks (",
                    "block_id, node_id, format_kind, block_title, location_label, sheet_idx, cell_range, ",
                    "headers_json, row_keys_json, period_tags_json, table_rows_json, excerpt_text, updated_at",
                    ") VALUES (",
                    ":bid, :nid, :fk, :bt, :ll, :si, :cr, :hj, :rkj, :ptj, :trj, :ex, :ts",
                    ")",
                ]
            ),
            block_rows,
        )
        conn.executemany(
            "".join(
                [
                    "INSERT INTO archive_smart_fts (block_id, doc_title, headers_text, row_keys_text, body_text) ",
                    "VALUES (:bid, :dt, :ht, :rkt, :bt)",
                ]
            ),
            fts_rows,
        )

    conn.execute(
        "".join(
            [
                "INSERT INTO archive_smart_index_state (node_id, indexed_updated_at, block_count) ",
                "VALUES (:nid, :uts, :cnt) ",
                "ON CONFLICT(node_id) DO UPDATE SET ",
                "indexed_updated_at = excluded.indexed_updated_at, ",
                "block_count = excluded.block_count",
            ]
        ),
        {"nid": nid, "uts": str(node.get("updated_at") or now_str), "cnt": len(block_rows)},
    )


def index_single_node(store: DatabaseStore, paths: AppPaths, node_id: str) -> int:
    """Incrementally index or refresh smart blocks for a single drive node."""
    with store.connection() as conn:
        row = conn.execute(
            "".join(
                [
                    "SELECT id, parent_id, node_kind, name, summary, bronze_rel_path, ",
                    "is_trashed, updated_at, content_json ",
                    "FROM archive_nodes WHERE id = :nid",
                ]
            ),
            {"nid": node_id},
        ).fetchone()
        if row is None:
            return 0
        node = dict(row)
        if str(node["node_kind"]) == "folder" or int(node.get("is_trashed") or 0):
            return 0
        pid = str(node.get("parent_id") or "")
        folder_trail = ""
        sibling_names: list[str] = []
        if pid:
            p_row = conn.execute("SELECT name FROM archive_nodes WHERE id = :pid", {"pid": pid}).fetchone()
            if p_row:
                folder_trail = str(p_row["name"] or "")
            sibling_names = [
                str(sr["name"])
                for sr in conn.execute(
                    "SELECT name FROM archive_nodes WHERE parent_id = :pid AND node_kind <> 'folder' AND is_trashed = 0 LIMIT 12",
                    {"pid": pid},
                ).fetchall()
            ]
    blocks = _extract_blocks_for_node(paths, node, folder_trail, sibling_names)
    now_str = utc_iso()
    with store.write_connection() as conn:
        _save_blocks_for_node(conn, node, blocks, now_str)
    return len(blocks)


def reindex_pending_nodes(
    store: DatabaseStore,
    paths: AppPaths,
    *,
    force: bool = False,
    limit_nodes: int | None = None,
) -> dict[str, Any]:
    """Chunked memory-safe indexing across archive_nodes in batches of 15 nodes."""
    if force:
        with store.write_connection() as conn:
            conn.execute("DELETE FROM archive_smart_fts")
            conn.execute("DELETE FROM archive_smart_blocks")
            conn.execute("DELETE FROM archive_smart_index_state")

    t0 = time.perf_counter()
    with store.connection() as conn:
        meta_rows = [
            dict(r)
            for r in conn.execute(
                "".join(
                    [
                        "SELECT n.id, n.parent_id, n.node_kind, n.name, n.updated_at, ",
                        "s.indexed_updated_at ",
                        "FROM archive_nodes n ",
                        "LEFT JOIN archive_smart_index_state s ON s.node_id = n.id ",
                        "WHERE n.node_kind <> 'folder' AND n.is_trashed = 0 ",
                        "ORDER BY n.updated_at DESC",
                    ]
                )
            ).fetchall()
        ]
        folder_names = {
            str(fr["id"]): str(fr["name"])
            for fr in conn.execute("SELECT id, name FROM archive_nodes WHERE node_kind = 'folder'").fetchall()
        }

    siblings_by_parent: dict[str, list[str]] = {}
    pending_ids: list[str] = []
    for mr in meta_rows:
        pid = str(mr.get("parent_id") or "")
        if pid:
            siblings_by_parent.setdefault(pid, []).append(str(mr["name"]))
        if force or str(mr.get("indexed_updated_at") or "") != str(mr["updated_at"]):
            pending_ids.append(str(mr["id"]))

    if limit_nodes is not None:
        pending_ids = pending_ids[:limit_nodes]

    nodes_indexed = 0
    blocks_created = 0
    for start in range(0, len(pending_ids), _INDEX_BATCH_SIZE):
        batch_ids = pending_ids[start : start + _INDEX_BATCH_SIZE]
        placeholders = ", ".join("?" for _ in batch_ids)
        sql = "".join(
            [
                "SELECT id, parent_id, node_kind, name, summary, bronze_rel_path, ",
                "updated_at, content_json ",
                "FROM archive_nodes WHERE id IN (",
                placeholders,
                ")",
            ]
        )
        with store.connection() as conn:
            batch_rows = [dict(r) for r in conn.execute(sql, batch_ids).fetchall()]

        now_str = utc_iso()
        extracted_batch: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
        for nd in batch_rows:
            pid = str(nd.get("parent_id") or "")
            trail = folder_names.get(pid, "")
            sibs = siblings_by_parent.get(pid, [])
            blks = _extract_blocks_for_node(paths, nd, trail, sibs)
            extracted_batch.append((nd, blks))

        with store.write_connection() as conn:
            for nd, blks in extracted_batch:
                _save_blocks_for_node(conn, nd, blks, now_str)
                nodes_indexed += 1
                blocks_created += len(blks)

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    with store.connection() as conn:
        total_blocks = int(conn.execute("SELECT COUNT(*) FROM archive_smart_blocks").fetchone()[0])
    return {
        "nodes_scanned": len(meta_rows),
        "nodes_indexed": nodes_indexed,
        "blocks_created": blocks_created,
        "total_blocks": total_blocks,
        "elapsed_ms": elapsed_ms,
    }


def ensure_smart_index_ready(store: DatabaseStore, paths: AppPaths, *, max_sync_nodes: int = 40) -> bool:
    """Index small deltas synchronously; spawn at most one background daemon thread for large backfills."""
    global _BG_INDEX_THREAD
    with store.connection() as conn:
        pending_cnt = int(
            conn.execute(
                "".join(
                    [
                        "SELECT COUNT(*) FROM archive_nodes n ",
                        "LEFT JOIN archive_smart_index_state s ON s.node_id = n.id ",
                        "WHERE n.node_kind <> 'folder' AND n.is_trashed = 0 ",
                        "AND (s.node_id IS NULL OR s.indexed_updated_at <> n.updated_at)",
                    ]
                )
            ).fetchone()[0]
        )
    if pending_cnt == 0:
        return True
    if pending_cnt <= max_sync_nodes:
        with _INDEX_LOCK:
            reindex_pending_nodes(store, paths, limit_nodes=max_sync_nodes)
        return True

    with _INDEX_LOCK:
        if _BG_INDEX_THREAD is None or not _BG_INDEX_THREAD.is_alive():
            def _bg_worker() -> None:
                reindex_pending_nodes(store, paths)

            _BG_INDEX_THREAD = threading.Thread(target=_bg_worker, daemon=True, name="moa-smart-indexer")
            _BG_INDEX_THREAD.start()
    return False


def _assemble_in_memory_sqlite(
    columns: list[str],
    rows: list[list[str]],
    *,
    exclude_totals: bool = False,
) -> dict[str, Any]:
    """Use read-only in-memory SQLite (:memory:) for deterministic aggregation & pivot summaries."""
    if not columns or not rows:
        return {
            "columns": columns,
            "rows": [],
            "numeric_col_indices": [],
            "sum_row": [],
            "pivot_columns": [],
            "pivot_rows": [],
        }

    clean_rows: list[list[str]] = []
    for r in rows[:250]:
        padded = [str(r[i] if i < len(r) else "").strip() for i in range(len(columns))]
        if exclude_totals and padded and _TOTAL_ROW_RE.match(padded[0]):
            continue
        clean_rows.append(padded)

    num_indices: list[int] = []
    for c_idx in range(len(columns)):
        if c_idx == 0:
            continue
        col_name = columns[c_idx].lower()
        if any(skip in col_name for skip in ("출처", "source", "일자", "date", "날짜", "비고")):
            continue
        vals = [_parse_numeric_value(r[c_idx]) for r in clean_rows]
        non_empty = sum(1 for r in clean_rows if r[c_idx].strip())
        num_cnt = sum(1 for v in vals if v is not None)
        if non_empty > 0 and num_cnt >= max(1, (non_empty + 1) // 2):
            num_indices.append(c_idx)

    # Load into :memory: SQLite with fixed column names c0, c1, ... (no dynamic f-string SQL)
    col_cap = min(len(columns), 12)
    mem = sqlite3.connect(":memory:")
    col_defs = ", ".join(f"c{i} TEXT" for i in range(col_cap))
    mem.execute("".join(["CREATE TABLE assembled_rows (", col_defs, ")"]))
    q_marks = ", ".join("?" for _ in range(col_cap))
    mem.executemany(
        "".join(["INSERT INTO assembled_rows VALUES (", q_marks, ")"]),
        [r[:col_cap] for r in clean_rows],
    )

    sum_row: list[str] = []
    if num_indices and len(clean_rows) >= 2:
        sum_row = [""] * len(columns)
        sum_row[0] = "합계 (=SUM)"
        for ni in num_indices:
            total_v = sum(_parse_numeric_value(r[ni]) or 0.0 for r in clean_rows if not _TOTAL_ROW_RE.match(r[0]))
            is_pct = "%" in columns[ni] or "률" in columns[ni]
            if not is_pct:
                sum_row[ni] = _format_num_display(total_v)

    pivot_cols: list[str] = []
    pivot_rows: list[list[str]] = []
    if clean_rows:
        group_col_label = columns[0]
        pivot_num_cols = [ni for ni in num_indices if ni < col_cap][:3]
        pivot_cols = [group_col_label, "건수"] + [f"{columns[ni]} 합계" for ni in pivot_num_cols]
        grouped_rows = mem.execute(
            "SELECT c0, COUNT(*) AS cnt FROM assembled_rows GROUP BY c0 ORDER BY cnt DESC, c0 ASC LIMIT 40"
        ).fetchall()
        for g_val, g_cnt in grouped_rows:
            if exclude_totals and _TOTAL_ROW_RE.match(str(g_val or "")):
                continue
            prow = [str(g_val or "-"), str(g_cnt)]
            for ni in pivot_num_cols:
                sub_total = sum(
                    (_parse_numeric_value(r[ni]) or 0.0)
                    for r in clean_rows
                    if r[0] == str(g_val or "") and not _TOTAL_ROW_RE.match(r[0])
                )
                prow.append(_format_num_display(sub_total))
            pivot_rows.append(prow)
    mem.close()

    return {
        "columns": columns,
        "rows": clean_rows,
        "numeric_col_indices": num_indices,
        "sum_row": sum_row,
        "pivot_columns": pivot_cols,
        "pivot_rows": pivot_rows,
    }


def _is_deprecated_sheet(sheet_name: str) -> bool:
    return bool(_DEPRECATED_SHEET_RE.search(nfc_name(sheet_name or "")))


def _canonical_series_info(file_name: str, updated_at: str = "") -> tuple[str, tuple[int, int, int, str]]:
    """Return (series_key, freshness_tuple) so date-stamped copies collapse to the newest version."""
    stem = nfc_name(file_name or "").strip()
    if "." in stem:
        stem = stem.rsplit(".", 1)[0]
    stem = _SERIES_PREFIX_RE.sub("", stem)
    stem = _SERIES_CODE_RE.sub("", stem)

    max_date = 0
    for dm in _SERIES_DATE_RE.finditer(stem):
        raw_d = dm.group(0)
        full_d = int(f"20{raw_d}") if len(raw_d) == 6 else int(raw_d)
        if 20150101 <= full_d <= 20351231 and full_d > max_date:
            max_date = full_d

    maj_v, min_v = 0, 0
    for vm in _SERIES_VER_RE.finditer(stem):
        if vm.group(1):
            mv = int(vm.group(1))
            nv = int(vm.group(2) or 0)
            if (mv, nv) > (maj_v, min_v):
                maj_v, min_v = mv, nv

    key = _SERIES_DATE_RE.sub("", stem)
    key = _SERIES_VER_RE.sub("", key)
    key = re.sub(r"[\s_\-()\[\].]+", "", key).lower()
    if not key:
        key = re.sub(r"[\s_\-.]+", "", stem).lower()
    return key, (max_date, maj_v, min_v, str(updated_at or ""))


def _compact_cell_text(val: Any) -> str:
    txt = re.sub(r"\s*\n+\s*", " · ", str(val if val is not None else "")).strip()
    return re.sub(r"\s{2,}", " ", txt)


def _compact_source_label(file_name: str, loc_label: str) -> str:
    fn = nfc_name(file_name or "").strip()
    if "." in fn:
        fn = fn.rsplit(".", 1)[0]
    if len(fn) > 22:
        fn = fn[:20] + "…"
    loc = nfc_name(loc_label or "").strip()
    if len(loc) > 20:
        loc = loc[:18] + "…"
    return f"{fn} > {loc}" if loc else fn


def _normalize_hdr_key(h: str) -> str:
    s = re.sub(r"\s+", " ", h.strip()).lower()
    for pfx in ("딜로이트 ", "tpg ", "메리츠 ", "김앤장 ", "stic ", "icg ", "비전 ", "그라니쿠스 ", "엑시스 "):
        if s.startswith(pfx):
            return s[len(pfx) :]
    return s


def _select_matching_columns_and_rows(
    headers: list[str],
    table_rows: list[list[str]],
    intent: dict[str, Any],
    source_label: str,
    *,
    strict_status: bool = False,
) -> tuple[list[str], list[list[str]]]:
    """Filter rows by entity/status slots and pick relevant period/key columns."""
    ent_pool = list(intent.get("entities") or []) + list(intent.get("entity_aliases") or [])
    entities_low = list(dict.fromkeys(e.lower() for e in ent_pool if e))
    periods_low = [p.lower() for p in intent.get("periods") or []]
    statuses_low = [s.lower() for s in (intent.get("filters") or {}).get("status") or []]
    exclude_totals = bool((intent.get("filters") or {}).get("exclude_totals"))

    matched_rows: list[list[str]] = []
    for r in table_rows:
        if exclude_totals and r and _TOTAL_ROW_RE.match(str(r[0]).strip()):
            continue
        row_joined = " ".join(str(x) for x in r).lower()
        ent_ok = not entities_low or any(e in row_joined for e in entities_low)
        stat_ok = not statuses_low or any(s in row_joined or s.replace(" ", "") in row_joined.replace(" ", "") for s in statuses_low)
        if ent_ok and stat_ok:
            matched_rows.append(r)

    if not matched_rows:
        if strict_status and statuses_low:
            return [], []
        matched_rows = [
            r for r in table_rows[:60]
            if not (exclude_totals and r and _TOTAL_ROW_RE.match(str(r[0]).strip()))
        ]

    keep_indices: list[int] = [0]
    if len(headers) > 1 and _parse_numeric_value(matched_rows[0][1] if matched_rows and len(matched_rows[0]) > 1 else "") is None:
        keep_indices.append(1)

    for idx, h in enumerate(headers):
        if idx in keep_indices:
            continue
        h_low = h.lower()
        if periods_low:
            if any(p in h_low for p in periods_low):
                keep_indices.append(idx)
        else:
            keep_indices.append(idx)

    if len(keep_indices) <= 2 and len(headers) > 2:
        keep_indices = list(range(min(len(headers), 8)))

    keep_indices = keep_indices[:7]
    out_cols = [headers[i] for i in keep_indices] + ["원본_출처"]
    out_rows: list[list[str]] = []
    for r in matched_rows[:80]:
        picked = [_compact_cell_text(r[i] if i < len(r) else "") for i in keep_indices]
        if len(keep_indices) >= 3 and sum(1 for c in picked if c) < 2:
            continue
        out_rows.append(picked + [source_label])
    return out_cols, out_rows


def normalize_workbook_sheet(
    store: DatabaseStore,
    user: UserPrincipal,
    *,
    node_id: str,
    sheet_idx: int = 0,
) -> dict[str, Any]:
    """Deterministically normalize a single accessible workbook sheet (unmerge Fill-down + 1-row header flatten)."""
    t0 = time.perf_counter()
    node = get_archive_node(store, node_id, include_content=True)
    if node is None:
        raise KeyError("node_not_found")
    acc = resolve_node_access(store, user, node_id)
    if not acc:
        raise PermissionError("deny:node_access_denied")
    if str(node["node_kind"]) != "workbook":
        raise ValueError("not_a_workbook")

    cobj = node.get("content") or {}
    sheets = cobj.get("sheets") or []
    if not sheets or sheet_idx < 0 or sheet_idx >= len(sheets):
        raise ValueError("sheet_not_found")

    sh = sheets[sheet_idx]
    s_name = nfc_name(str(sh.get("name") or f"Sheet{sheet_idx + 1}"))
    blocks = normalize_sheet_to_blocks(sh, sheet_idx=sheet_idx, max_blocks=1)
    if not blocks:
        grid = _unmerge_and_fill_rows(sh)
        if not grid:
            raise ValueError("empty_sheet")
        headers = [c or f"열{i + 1}" for i, c in enumerate(grid[0][:8])]
        rows = [r[: len(headers)] for r in grid[1:81]]
        loc_label = f"{s_name}!A1:{_coord_str(len(grid) - 1, len(headers) - 1)}"
    else:
        b = blocks[0]
        headers = list(b["headers"])[:10]
        rows = [r[: len(headers)] for r in b["table_rows"][:120]]
        loc_label = str(b["location_label"])

    src_lbl = f"{node['name']} > {loc_label}"
    cols_with_src = headers + ["원본_출처"]
    rows_with_src = [r + [src_lbl] for r in rows]
    assembled = _assemble_in_memory_sqlite(cols_with_src, rows_with_src, exclude_totals=True)
    elapsed_ms = max(1, int((time.perf_counter() - t0) * 1000))

    return {
        "query": f"{node['name']} > {s_name} 정제",
        "elapsed_ms": elapsed_ms,
        "intent": {
            "entities": [str(node["name"])],
            "periods": [],
            "metrics": ["병합 채움 · 1단 헤더 정제"],
            "filters": {"status": [], "exclude_totals": True, "only_decisions": False},
            "operation": "normalize_sheet",
        },
        "pipeline_steps": [
            {"step": "1. 권한 확인", "detail": f"{acc} 권한 통과"},
            {"step": "2. 병합 셀 채움", "detail": f"{len(sh.get('merges') or [])}개 병합 영역 Fill-down"},
            {"step": "3. 헤더 평탄화", "detail": f"표준 1단 컬럼 {len(headers)}개 정규화"},
            {"step": "4. SQLite 집계", "detail": f"{len(assembled['rows'])}행 정제 · 합계/피벗 준비"},
        ],
        "base_table": {
            "title": f"{s_name} 정제 표준 표",
            "columns": assembled["columns"],
            "rows": assembled["rows"],
            "numeric_col_indices": assembled["numeric_col_indices"],
            "sum_row": assembled["sum_row"],
            "row_count": len(assembled["rows"]),
        },
        "pivot_table": {
            "title": f"{s_name} 그룹별 요약 피벗",
            "columns": assembled["pivot_columns"],
            "rows": assembled["pivot_rows"],
            "row_count": len(assembled["pivot_rows"]),
        },
        "excerpts": [],
        "sources": [
            {
                "node_id": str(node["id"]),
                "file_name": str(node["name"]),
                "format_kind": "workbook_table",
                "format_badge": "XLS 표",
                "location_label": loc_label,
                "score": 100.0,
                "reasons": ["현재 열린 시트 직접 정규화"],
                "open_url": f"/market/drive/{node['id']}?sheet={sheet_idx}",
            }
        ],
        "companion_images": [],
        "briefing_markdown": f"# {node['name']} ({s_name}) 정제 요약\n\n- 정제 행 수: {len(assembled['rows'])}행\n- 원본 위치: {loc_label}\n",
        "index_ready": True,
    }


def run_smart_query(
    store: DatabaseStore,
    paths: AppPaths,
    user: UserPrincipal,
    query: str,
    *,
    limit: int = 12,
) -> dict[str, Any]:
    """Execute 5-step Zero-LLM deterministic search, ranking, normalization, and table assembly."""
    t0 = time.perf_counter()
    clean_q = nfc_name(query or "").strip()
    if not clean_q:
        raise ValueError("empty_smart_query")

    index_ready = ensure_smart_index_ready(store, paths)
    intent = parse_smart_intent(clean_q)
    exp_tokens = intent["expanded_tokens"]

    # Step 1: Resolve 3D RBAC bulk permissions first (fail-closed)
    with store.connection() as conn:
        all_nodes = {
            str(r["id"]): dict(r)
            for r in conn.execute(
                "".join(
                    [
                        "SELECT id, parent_id, node_kind, name, summary, owner_user_id, visibility, ",
                        "dept_code, sensitivity, is_trashed, current_version, updated_at ",
                        "FROM archive_nodes",
                    ]
                )
            ).fetchall()
        }
    access_map = resolve_bulk_node_access(store, user, all_nodes)
    allowed_ids = {
        nid
        for nid, acc in access_map.items()
        if acc and str(all_nodes[nid].get("node_kind")) != "folder" and not int(all_nodes[nid].get("is_trashed") or 0)
    }

    folder_trail_by_id: dict[str, str] = {}
    for nid in allowed_ids:
        parts: list[str] = []
        cur_pid = str(all_nodes[nid].get("parent_id") or "")
        seen_p: set[str] = set()
        while cur_pid and cur_pid not in seen_p and len(parts) < 5:
            seen_p.add(cur_pid)
            p_nd = all_nodes.get(cur_pid)
            if p_nd is None:
                break
            p_nm = str(p_nd.get("name") or "").strip()
            if p_nm and p_nm not in ("참조 자료함 (이전 직장)", "기획실 - 문서", "900 Storage"):
                parts.append(p_nm)
            cur_pid = str(p_nd.get("parent_id") or "")
        folder_trail_by_id[nid] = " / ".join(reversed(parts))

    # Step 2 & 3: In-memory filename/folder substring match + Two-pass BM25-ranked FTS5
    raw_q_tokens = [t.lower() for t in _TOKEN_RE.findall(clean_q) if len(t) >= 2]
    alias_tokens = [a.lower() for a in intent.get("entity_aliases") or [] if len(a) >= 2]
    stem_tokens = [s.lower() for s in intent.get("stem_tokens") or [] if len(s) >= 2]
    direct_tokens = list(
        dict.fromkeys(raw_q_tokens + alias_tokens + [p.lower() for p in intent["periods"] if len(p) >= 2])
    )
    direct_set = set(direct_tokens)
    stem_only_tokens = [s for s in stem_tokens if s not in direct_set]
    synonym_only_tokens = [t for t in exp_tokens if t not in direct_set and t not in set(stem_only_tokens) and len(t) >= 2]

    node_title_bonus: dict[str, float] = {}
    for nid in allowed_ids:
        nd = all_nodes[nid]
        fn_low = str(nd.get("name") or "").lower()
        ft_low = folder_trail_by_id.get(nid, "").lower()
        b_score = 0.0
        for dt in direct_tokens:
            if dt in fn_low:
                b_score += 18.0
            elif dt in ft_low:
                b_score += 8.0
        for st in stem_only_tokens:
            if st in fn_low:
                b_score += 12.0
            elif st in ft_low:
                b_score += 5.0
        if b_score > 0:
            if _SCRATCH_NAME_RE.search(fn_low):
                b_score *= 0.25
            node_title_bonus[nid] = b_score

    top_title_nids = [
        nid for nid, _sc in sorted(node_title_bonus.items(), key=lambda x: -x[1])[:70]
    ]

    candidate_ids: list[str] = []
    seen_cand: set[str] = set()
    direct_fts_terms = [t.replace('"', "") for t in (direct_tokens + stem_only_tokens)[:10] if len(t) >= 2]
    syn_fts_terms = [t.replace('"', "") for t in synonym_only_tokens[:8] if len(t) >= 2]

    with store.connection() as conn:
        if top_title_nids:
            ph_t = ", ".join("?" for _ in top_title_nids)
            t_sql = "".join(
                [
                    "SELECT block_id FROM archive_smart_blocks WHERE node_id IN (",
                    ph_t,
                    ") ORDER BY sheet_idx ASC LIMIT 160",
                ]
            )
            for r in conn.execute(t_sql, top_title_nids).fetchall():
                bid = str(r[0])
                if bid not in seen_cand:
                    seen_cand.add(bid)
                    candidate_ids.append(bid)

        if direct_fts_terms:
            fts_expr = " OR ".join(f'"{t}"' for t in direct_fts_terms)
            try:
                fts_rows = conn.execute(
                    "SELECT block_id FROM archive_smart_fts WHERE archive_smart_fts MATCH :mq ORDER BY bm25(archive_smart_fts, 3.0, 4.0, 3.0, 1.0) LIMIT 120",
                    {"mq": fts_expr},
                ).fetchall()
                for r in fts_rows:
                    bid = str(r[0])
                    if bid not in seen_cand:
                        seen_cand.add(bid)
                        candidate_ids.append(bid)
            except sqlite3.OperationalError:
                pass

        if len(candidate_ids) < 80 and syn_fts_terms:
            syn_expr = " OR ".join(f'"{t}"' for t in syn_fts_terms)
            try:
                syn_rows = conn.execute(
                    "SELECT block_id FROM archive_smart_fts WHERE archive_smart_fts MATCH :mq ORDER BY bm25(archive_smart_fts, 3.0, 4.0, 3.0, 1.0) LIMIT 80",
                    {"mq": syn_expr},
                ).fetchall()
                for r in syn_rows:
                    bid = str(r[0])
                    if bid not in seen_cand:
                        seen_cand.add(bid)
                        candidate_ids.append(bid)
            except sqlite3.OperationalError:
                pass

        if not candidate_ids and exp_tokens:
            pat = "%" + exp_tokens[0].replace("%", "").replace("_", "") + "%"
            sub_rows = conn.execute(
                "".join(
                    [
                        "SELECT b.block_id FROM archive_smart_blocks b ",
                        "JOIN archive_nodes n ON n.id = b.node_id ",
                        "WHERE n.name LIKE :pat OR b.headers_json LIKE :pat ",
                        "OR b.row_keys_json LIKE :pat OR b.excerpt_text LIKE :pat LIMIT 120",
                    ]
                ),
                {"pat": pat},
            ).fetchall()
            candidate_ids = [str(r[0]) for r in sub_rows]

        block_rows: list[dict[str, Any]] = []
        if candidate_ids:
            placeholders = ", ".join("?" for _ in candidate_ids)
            b_sql = "".join(
                [
                    "SELECT block_id, node_id, format_kind, block_title, location_label, sheet_idx, ",
                    "cell_range, headers_json, row_keys_json, period_tags_json, ",
                    "substr(excerpt_text, 1, 600) AS excerpt_text ",
                    "FROM archive_smart_blocks WHERE block_id IN (",
                    placeholders,
                    ")",
                ]
            )
            block_rows = [dict(r) for r in conn.execute(b_sql, candidate_ids).fetchall()]

    # Score blocks deterministically (direct query tokens weighted 3x over expanded synonyms)
    scored_blocks: list[dict[str, Any]] = []
    for br in block_rows:
        nid = str(br["node_id"])
        if nid not in allowed_ids:
            continue
        node_meta = all_nodes[nid]
        fname = str(node_meta["name"])
        hdrs = json.loads(str(br.get("headers_json") or "[]"))
        rkeys = json.loads(str(br.get("row_keys_json") or "[]"))
        ptags = json.loads(str(br.get("period_tags_json") or "[]"))
        excerpt = str(br.get("excerpt_text") or "")

        hdr_low = " ".join(str(x) for x in hdrs).lower()
        rk_low = " ".join(str(x) for x in rkeys).lower()
        title_low = f"{fname} {br['block_title']} {br['location_label']}".lower()
        ptag_low = " ".join(str(x) for x in ptags).lower()
        body_low = excerpt.lower()

        score = 0.0
        reasons: list[str] = []
        d_hdr = sum(1 for t in direct_tokens if t in hdr_low)
        d_rk = sum(1 for t in direct_tokens if t in rk_low)
        d_title = sum(1 for t in direct_tokens if t in title_low)
        d_body = sum(1 for t in direct_tokens if t in body_low)
        per_hits = sum(1 for p in intent["periods"] if p.lower() in ptag_low or p.lower() in hdr_low)

        s_hdr = sum(1 for t in synonym_only_tokens if t in hdr_low)
        s_rk = sum(1 for t in synonym_only_tokens if t in rk_low)
        s_body = sum(1 for t in synonym_only_tokens if t in body_low)

        if d_hdr or s_hdr:
            score += d_hdr * 6.0 + s_hdr * 1.5
            reasons.append(f"컬럼 헤더 {d_hdr + s_hdr}건 일치")
        if d_rk or s_rk:
            score += d_rk * 5.0 + s_rk * 1.2
            reasons.append(f"행 항목 {d_rk + s_rk}건 일치")
        if d_title:
            score += d_title * 5.0
            reasons.append(f"파일·시트명 {d_title}건 일치")
        if per_hits:
            score += per_hits * 3.0
            reasons.append("요청 기간 태그 일치")
        if d_body or s_body:
            score += min(d_body, 6) * 2.5 + min(s_body, 6) * 0.4
            if not reasons:
                reasons.append(f"본문 키워드 {d_body + s_body}건 일치")

        t_bonus = node_title_bonus.get(nid, 0.0)
        if t_bonus > 0:
            score += t_bonus
            reasons.insert(0, "파일·폴더명 핵심 일치")

        if score <= 0:
            continue

        fk = str(br["format_kind"])
        s_idx = int(br.get("sheet_idx") or 0)
        sheet_part = str(br["location_label"]).split("!", 1)[0]
        if _is_deprecated_sheet(sheet_part):
            score *= 0.35
            reasons.append("구·사본 시트 후순위")
        if _AUX_SHEET_RE.match(sheet_part.strip()):
            score *= 0.42
            reasons.append("참고 시트 후순위")
        if _SCRATCH_NAME_RE.search(fname):
            score *= 0.25
        if hdrs and any(_DATE_CELL_RE.match(str(h).strip()) or (_parse_numeric_value(h) is not None and not _PERIOD_RE.search(str(h))) for h in hdrs):
            score *= 0.45
        series_key, freshness = _canonical_series_info(fname, str(node_meta.get("updated_at") or ""))
        if fk == "workbook_table":
            open_url = f"/market/drive/{nid}?sheet={s_idx}"
        elif fk == "pdf_page":
            open_url = f"/market/drive/{nid}?page={s_idx + 1}"
        else:
            open_url = f"/market/drive/{nid}"
        scored_blocks.append(
            {
                "block_id": str(br["block_id"]),
                "node_id": nid,
                "parent_id": str(node_meta.get("parent_id") or ""),
                "file_name": fname,
                "series_key": series_key,
                "freshness": freshness,
                "format_kind": fk,
                "format_badge": _FORMAT_BADGE_MAP.get(fk, fk),
                "block_title": str(br["block_title"]),
                "location_label": str(br["location_label"]),
                "sheet_idx": s_idx,
                "score": round(score, 1),
                "reasons": reasons,
                "headers": hdrs,
                "table_rows": [],
                "excerpt_text": excerpt,
                "open_url": open_url,
            }
        )

    # Deduplicate older date/version file copies: keep only the freshest node per series_key
    series_best: dict[str, tuple[str, tuple[int, int, int, str], float, int]] = {}
    series_node_sets: dict[str, set[str]] = {}
    for sb in scored_blocks:
        sk = sb["series_key"]
        series_node_sets.setdefault(sk, set()).add(sb["node_id"])
        cur = series_best.get(sk)
        cand_key = (sb["freshness"], sb["score"])
        if cur is None or (cand_key[0], cand_key[1]) > (cur[1], cur[2]):
            series_best[sk] = (sb["node_id"], sb["freshness"], sb["score"], 1)

    deduped_blocks: list[dict[str, Any]] = []
    for sb in scored_blocks:
        sk = sb["series_key"]
        win_nid = series_best[sk][0]
        if sb["node_id"] != win_nid:
            continue
        if len(series_node_sets.get(sk, set())) > 1 and "최신 버전 선택" not in sb["reasons"]:
            sb["reasons"] = ["최신 버전 선택"] + sb["reasons"]
        deduped_blocks.append(sb)
    scored_blocks = deduped_blocks
    scored_blocks.sort(key=lambda x: (-x["score"], x["freshness"], x["file_name"]))

    # Also cross-query Data Market structured/wiki/chat datasets & Archive items under 3D RBAC
    market_datasets = list_accessible_datasets(store, user, query=clean_q)
    if not market_datasets:
        for tok in intent["entities"][:3] or exp_tokens[:2]:
            market_datasets.extend(list_accessible_datasets(store, user, query=tok))
    seen_ds: set[str] = set()
    market_table_hits: list[dict[str, Any]] = []
    excerpts: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []

    for ds in market_datasets:
        ds_id = str(ds["id"])
        if ds_id in seen_ds:
            continue
        seen_ds.add(ds_id)
        d_kind = str(ds["dataset_kind"])
        if d_kind == "structured_table":
            try:
                exp = query_structured_explorer(store, user, ds_id, query=clean_q, per_page=50)
                if not exp["rows"] and intent["entities"]:
                    exp = query_structured_explorer(store, user, ds_id, query=intent["entities"][0], per_page=50)
                if not exp["rows"]:
                    exp = query_structured_explorer(store, user, ds_id, per_page=30)
                if exp["columns"] and exp["rows"]:
                    tbl_rows = [[str(r.get(c, "")) for c in exp["columns"]] for r in exp["rows"]]
                    market_table_hits.append(
                        {
                            "title": str(ds["title"]),
                            "headers": list(exp["columns"]),
                            "rows": tbl_rows,
                            "source_label": f"마켓:{ds['title']}",
                        }
                    )
                    sources.append(
                        {
                            "node_id": ds_id,
                            "file_name": str(ds["title"]),
                            "format_kind": "market_table",
                            "format_badge": "마켓 TBL",
                            "location_label": f"{len(exp['rows'])}행",
                            "score": 85.0,
                            "reasons": ["데이터 마켓 정형 원장 일치"],
                            "open_url": f"/market/{ds_id}",
                        }
                    )
            except Exception:
                pass
        else:
            try:
                col = query_collection_explorer(store, user, ds_id, query=clean_q, only_decisions=intent["filters"]["only_decisions"])
                items = col.get("items") or col.get("messages") or []
                for it in items[:4]:
                    excerpts.append(
                        {
                            "format_badge": "마켓 DOC" if d_kind == "wiki_collection" else "마켓 MSG",
                            "title": str(it.get("title") or ds["title"]),
                            "location": str(it.get("created_at") or ds["title"])[:32],
                            "snippet": str(it.get("summary") or it.get("body_clean") or "")[:240],
                            "open_url": f"/market/{ds_id}",
                            "reasons": ["데이터 마켓 컬렉션 매칭"],
                        }
                    )
            except Exception:
                pass

    # Archive items fallback (Notion/Figma/Daou/Kakao/Jandi)
    arch_hits = search_archive(store, user, clean_q, limit=6)
    for arch in arch_hits[:4]:
        excerpts.append(
            {
                "format_badge": "아카이브",
                "title": str(arch["title"]),
                "location": str(arch["source_type"]).upper(),
                "snippet": str(arch["summary"])[:240],
                "open_url": f"/archive/{arch['id']}",
                "reasons": ["전사 아카이브 FTS5 매칭"],
            }
        )

    # Step 4 & 5: Assemble up to 4 distinct candidate tables (with same-workbook multi-sheet consolidation)
    statuses_low = [s.lower() for s in (intent.get("filters") or {}).get("status") or []]
    exclude_totals = bool((intent.get("filters") or {}).get("exclude_totals"))

    distinct_tab_reps: list[dict[str, Any]] = []
    seen_rep_series: set[str] = set()
    for sb in scored_blocks:
        if sb["format_kind"] in ("workbook_table", "ppt_table", "doc_table") and sb["headers"]:
            if sb["series_key"] not in seen_rep_series:
                seen_rep_series.add(sb["series_key"])
                distinct_tab_reps.append(sb)
                if len(distinct_tab_reps) >= 4:
                    break

    if distinct_tab_reps:
        rep_nids = list({b["node_id"] for b in distinct_tab_reps})
        ph = ", ".join("?" for _ in rep_nids)
        tr_sql = "".join(
            [
                "SELECT block_id, node_id, block_title, location_label, sheet_idx, headers_json, table_rows_json ",
                "FROM archive_smart_blocks WHERE node_id IN (",
                ph,
                ") AND format_kind IN ('workbook_table', 'ppt_table', 'doc_table') ORDER BY sheet_idx ASC, block_id ASC",
            ]
        )
        blocks_by_node: dict[str, list[dict[str, Any]]] = {}
        with store.connection() as conn:
            for r in conn.execute(tr_sql, rep_nids).fetchall():
                d_row = dict(r)
                d_row["headers"] = json.loads(str(d_row.get("headers_json") or "[]"))
                d_row["table_rows"] = json.loads(str(d_row.get("table_rows_json") or "[]"))
                blocks_by_node.setdefault(str(d_row["node_id"]), []).append(d_row)
    else:
        blocks_by_node = {}

    def _build_candidate_for_rep(rep: dict[str, Any]) -> dict[str, Any] | None:
        nid = rep["node_id"]
        sibs = blocks_by_node.get(nid, [])
        anchor = next((x for x in sibs if x["block_id"] == rep["block_id"]), None)
        if anchor is None or not anchor.get("table_rows"):
            return None
        a_hdrs: list[str] = anchor["headers"]
        a_norm_set = {_normalize_hdr_key(h) for h in a_hdrs if not re.fullmatch(r"열\d+", h)}

        compatible_sibs = [anchor]
        for sb in sibs:
            if sb["block_id"] == anchor["block_id"] or not sb.get("table_rows"):
                continue
            s_part = str(sb["location_label"]).split("!", 1)[0]
            if _is_deprecated_sheet(s_part):
                continue
            s_norm_set = {_normalize_hdr_key(h) for h in sb["headers"] if not re.fullmatch(r"열\d+", h)}
            if a_norm_set and s_norm_set:
                overlap = len(a_norm_set & s_norm_set) / max(1, len(a_norm_set))
                if overlap >= 0.55 and abs(len(sb["headers"]) - len(a_hdrs)) <= 2:
                    compatible_sibs.append(sb)
            if len(compatible_sibs) >= 12:
                break

        multi_sheet = len(compatible_sibs) > 1
        out_cols: list[str] = []
        out_rows: list[list[str]] = []
        seen_sigs: set[tuple[str, ...]] = set()
        for cs in compatible_sibs:
            c_hdrs = cs["headers"]
            if multi_sheet:
                c_hdrs = [_normalize_hdr_key(h) if _normalize_hdr_key(h) != h.lower() else h for h in c_hdrs]
                c_hdrs = [h.title() if h.isascii() and h.islower() else h for h in c_hdrs]
            src_lbl = _compact_source_label(rep["file_name"], str(cs["location_label"]))
            cols, rows = _select_matching_columns_and_rows(
                c_hdrs,
                cs["table_rows"],
                intent,
                src_lbl,
                strict_status=bool(statuses_low),
            )
            if not rows:
                continue
            if multi_sheet:
                s_tab = str(cs["location_label"]).split("!", 1)[0]
                if not out_cols:
                    out_cols = ["구분(시트)"] + cols
                for rr in rows:
                    if len(rr) + 1 != len(out_cols):
                        continue
                    sig = (s_tab,) + tuple(rr[:-1])
                    if sig not in seen_sigs:
                        seen_sigs.add(sig)
                        out_rows.append([s_tab] + rr)
            else:
                if not out_cols:
                    out_cols = cols
                for rr in rows:
                    sig = tuple(rr[:-1])
                    if sig not in seen_sigs:
                        seen_sigs.add(sig)
                        out_rows.append(rr)
            if len(out_rows) >= 90:
                break

        if not out_rows and statuses_low:
            return None
        if not out_rows:
            src_lbl = _compact_source_label(rep["file_name"], str(anchor["location_label"]))
            out_cols, out_rows = _select_matching_columns_and_rows(a_hdrs, anchor["table_rows"], intent, src_lbl)

        asm = _assemble_in_memory_sqlite(out_cols, out_rows, exclude_totals=exclude_totals)
        short_fn = nfc_name(rep["file_name"]).rsplit(".", 1)[0][:24]
        title = (
            f"{rep['file_name']} · {len(compatible_sibs)}개 시트 통합"
            if multi_sheet
            else f"{rep['file_name']} · {rep['location_label']}"
        )
        return {
            "label": f"{short_fn} ({len(asm['rows'])}행)",
            "status_matched": bool(statuses_low and out_rows),
            "base_table": {
                "title": title,
                "columns": asm["columns"],
                "rows": asm["rows"],
                "row_urls": [rep["open_url"]] * len(asm["rows"]),
                "numeric_col_indices": asm["numeric_col_indices"],
                "sum_row": asm["sum_row"],
                "row_count": len(asm["rows"]),
            },
            "pivot_table": {
                "title": f"{title} (요약 피벗)",
                "columns": asm["pivot_columns"],
                "rows": asm["pivot_rows"],
                "row_count": len(asm["pivot_rows"]),
            },
        }

    candidate_tables: list[dict[str, Any]] = []
    for rep in distinct_tab_reps:
        cand = _build_candidate_for_rep(rep)
        if cand and cand["base_table"]["row_count"] > 0:
            candidate_tables.append(cand)

    for mh in market_table_hits[:2]:
        m_cols, m_rows = _select_matching_columns_and_rows(
            mh["headers"],
            mh["rows"],
            intent,
            _compact_source_label(mh["title"], "마켓원장"),
            strict_status=bool(statuses_low),
        )
        if m_rows:
            m_asm = _assemble_in_memory_sqlite(m_cols, m_rows, exclude_totals=exclude_totals)
            candidate_tables.append(
                {
                    "label": f"마켓:{mh['title'][:18]} ({len(m_asm['rows'])}행)",
                    "status_matched": bool(statuses_low),
                    "base_table": {
                        "title": f"{mh['title']} 추출 결과",
                        "columns": m_asm["columns"],
                        "rows": m_asm["rows"],
                        "numeric_col_indices": m_asm["numeric_col_indices"],
                        "sum_row": m_asm["sum_row"],
                        "row_count": len(m_asm["rows"]),
                    },
                    "pivot_table": {
                        "title": f"{mh['title']} (요약 피벗)",
                        "columns": m_asm["pivot_columns"],
                        "rows": m_asm["pivot_rows"],
                        "row_count": len(m_asm["pivot_rows"]),
                    },
                }
            )

    if not candidate_tables and distinct_tab_reps:
        rep0 = distinct_tab_reps[0]
        sib0 = blocks_by_node.get(rep0["node_id"], [])
        anc0 = next((x for x in sib0 if x["block_id"] == rep0["block_id"]), None)
        if anc0 and anc0.get("table_rows"):
            fb_cols, fb_rows = _select_matching_columns_and_rows(
                anc0["headers"],
                anc0["table_rows"],
                {**intent, "filters": {**intent["filters"], "status": []}},
                _compact_source_label(rep0["file_name"], str(anc0["location_label"])),
            )
            fb_asm = _assemble_in_memory_sqlite(fb_cols, fb_rows, exclude_totals=exclude_totals)
            candidate_tables.append(
                {
                    "label": f"{nfc_name(rep0['file_name']).rsplit('.', 1)[0][:22]} ({len(fb_asm['rows'])}행)",
                    "status_matched": False,
                    "base_table": {
                        "title": f"{rep0['file_name']} · {rep0['location_label']}",
                        "columns": fb_asm["columns"],
                        "rows": fb_asm["rows"],
                        "numeric_col_indices": fb_asm["numeric_col_indices"],
                        "sum_row": fb_asm["sum_row"],
                        "row_count": len(fb_asm["rows"]),
                    },
                    "pivot_table": {
                        "title": f"{rep0['file_name']} (요약 피벗)",
                        "columns": fb_asm["pivot_columns"],
                        "rows": fb_asm["pivot_rows"],
                        "row_count": len(fb_asm["pivot_rows"]),
                    },
                }
            )

    # Build deduplicated multi-format Master Asset Catalog across Drive Vault + /reports + Archive
    catalog_rows: list[list[str]] = []
    catalog_urls: list[str] = []
    if intent.get("doc_genres") or node_title_bonus or arch_hits:
        # 1) System /ir and /reports snapshots (RBAC checked)
        if any(g in ("보고서", "계획서") for g in intent.get("doc_genres") or []) or any(t in clean_q.lower() for t in ("ir", "kpi", "보고", "리포트", "월간", "일간")):
            seen_snaps: set[tuple[str, str]] = set()
            for sn in list_snapshots(store):
                rtype = str(sn.get("report_type") or "")
                sens = Sensitivity.L4_IR_PUBLISHED if rtype == "ir_pack" else Sensitivity.L3_INTERNAL
                dec = decide_access(
                    user,
                    ResourceContext(
                        sens,
                        entity_id=sn.get("entity_id"),
                        domain="ir" if rtype == "ir_pack" else "mso",
                        is_locked=bool(sn.get("is_locked")),
                        is_ir_published=bool(sn.get("is_ir_published")),
                    ),
                )
                if not dec.allowed:
                    continue
                skey = (rtype, str(sn.get("period") or ""))
                if skey in seen_snaps:
                    continue
                seen_snaps.add(skey)
                s_url = "/ir" if rtype == "ir_pack" else "/reports"
                catalog_rows.append(
                    [
                        "경영 리포트",
                        "시스템 리포트",
                        str(sn.get("title") or rtype),
                        f"{rtype} · 확정 스냅샷",
                        str(sn.get("period") or ""),
                        "리포트 열기 →",
                    ]
                )
                catalog_urls.append(s_url)
                if len(seen_snaps) >= 3:
                    break

        # 2) Drive Vault files deduplicated by canonical series_key
        top_block_score_by_node: dict[str, float] = {}
        for sb in scored_blocks:
            nid = sb["node_id"]
            if sb["score"] > top_block_score_by_node.get(nid, 0.0):
                top_block_score_by_node[nid] = float(sb["score"])

        catalog_pool_nids = set(node_title_bonus.keys()) | set(top_block_score_by_node.keys())
        cat_series_best: dict[str, tuple[str, tuple[int, int, int, str], float]] = {}
        cat_series_cnt: dict[str, int] = {}
        for nid in catalog_pool_nids:
            nd = all_nodes.get(nid)
            if nd is None:
                continue
            fn = str(nd.get("name") or "")
            if _SCRATCH_NAME_RE.search(fn):
                continue
            sk, fresh = _canonical_series_info(fn, str(nd.get("updated_at") or ""))
            cat_series_cnt[sk] = cat_series_cnt.get(sk, 0) + 1
            comb = node_title_bonus.get(nid, 0.0) * 1.4 + top_block_score_by_node.get(nid, 0.0)
            cur = cat_series_best.get(sk)
            if cur is None or (comb, fresh) > (cur[2], cur[1]):
                cat_series_best[sk] = (nid, fresh, comb)

        kind_lbl_map = {
            "pdf": "PDF 문서",
            "workbook": "XLS 시트",
            "presentation": "PPT 발표",
            "document": "DOC 문서",
            "image": "이미지",
            "binary": "원본 파일",
        }
        sorted_cat = sorted(cat_series_best.items(), key=lambda kv: (-kv[1][2], kv[1][1]), reverse=False)
        for sk, (nid, fresh, _comb) in sorted_cat[:40]:
            nd = all_nodes[nid]
            nkind = str(nd.get("node_kind") or "document")
            if nkind == "image" and not any(t in clean_q.lower() for t in ("이미지", "사진", "캡쳐", "png", "jpg")):
                continue
            trail = folder_trail_by_id.get(nid, "")
            short_trail = " / ".join(trail.split(" / ")[-2:]) if trail else "기본 자료함"
            sum_txt = str(nd.get("summary") or "").strip() or kind_lbl_map.get(nkind, "파일")
            dup_cnt = cat_series_cnt.get(sk, 1)
            if dup_cnt > 1:
                sum_txt = f"{sum_txt} · 최신본(구버전 {dup_cnt - 1}건 제외)"
            d_int = fresh[0]
            date_lbl = f"{str(d_int)[:4]}-{str(d_int)[4:6]}-{str(d_int)[6:8]}" if d_int >= 20150101 else str(nd.get("updated_at") or "")[:10]
            ver_lbl = f"{date_lbl} (v{int(nd.get('current_version') or 1)})"
            catalog_rows.append(
                [
                    kind_lbl_map.get(nkind, "파일"),
                    short_trail,
                    str(nd.get("name") or ""),
                    _compact_cell_text(sum_txt),
                    ver_lbl,
                    "원본 열기 →",
                ]
            )
            catalog_urls.append(f"/market/drive/{nid}")

        # 3) Archive / Notion items
        for arch in arch_hits[:5]:
            catalog_rows.append(
                [
                    "노션·아카이브",
                    str(arch.get("source_type") or "").upper(),
                    str(arch.get("title") or ""),
                    _compact_cell_text(str(arch.get("summary") or "")[:90]),
                    str(arch.get("updated_at") or "")[:10],
                    "아카이브 열기 →",
                ]
            )
            catalog_urls.append(f"/archive/{arch['id']}")

    catalog_candidate: dict[str, Any] | None = None
    if catalog_rows:
        cat_cols = ["유형", "분류 · 폴더", "자료 · 보고서명", "핵심 구성 · 요약", "기준일 · 버전", "원본_출처"]
        cat_asm = _assemble_in_memory_sqlite(cat_cols, catalog_rows, exclude_totals=False)
        catalog_candidate = {
            "label": f"통합 자료 대장 ({len(cat_asm['rows'])}건)",
            "status_matched": False,
            "is_catalog": True,
            "base_table": {
                "title": f"'{clean_q}' 통합 자료 대장 (중복·구버전 자동 제외)",
                "columns": cat_asm["columns"],
                "rows": cat_asm["rows"],
                "row_urls": catalog_urls[: len(cat_asm["rows"])],
                "numeric_col_indices": cat_asm["numeric_col_indices"],
                "sum_row": cat_asm["sum_row"],
                "row_count": len(cat_asm["rows"]),
            },
            "pivot_table": {
                "title": f"'{clean_q}' 유형별 보유 현황 요약",
                "columns": cat_asm["pivot_columns"],
                "rows": cat_asm["pivot_rows"],
                "row_count": len(cat_asm["pivot_rows"]),
            },
        }

    if candidate_tables:
        if statuses_low:
            candidate_tables.sort(key=lambda c: 0 if c.get("status_matched") else 1)

    if catalog_candidate:
        if intent.get("is_doc_catalog"):
            candidate_tables = [catalog_candidate] + candidate_tables[:3]
        elif len(catalog_rows) >= 3:
            candidate_tables = candidate_tables[:3] + [catalog_candidate]

    if candidate_tables:
        primary_base = candidate_tables[0]["base_table"]
        primary_pivot = candidate_tables[0]["pivot_table"]
    else:
        primary_base = {
            "title": f"'{clean_q}' 통합 정리 표",
            "columns": [],
            "rows": [],
            "numeric_col_indices": [],
            "sum_row": [],
            "row_count": 0,
        }
        primary_pivot = {
            "title": f"'{clean_q}' (요약 피벗)",
            "columns": [],
            "rows": [],
            "row_count": 0,
        }

    companion_images: list[dict[str, str]] = []
    seen_nodes: set[str] = {s["node_id"] for s in sources}
    for sb in scored_blocks[: max(limit, 12)]:
        fk = sb["format_kind"]
        if fk == "image_ref":
            companion_images.append(
                {
                    "file_name": sb["file_name"],
                    "location": sb["location_label"],
                    "open_url": sb["open_url"],
                }
            )
        elif fk in ("pdf_page", "ppt_slide", "doc_section", "binary_preview") and len(excerpts) < 10:
            excerpts.append(
                {
                    "format_badge": sb["format_badge"],
                    "title": sb["file_name"],
                    "location": sb["location_label"],
                    "snippet": sb["excerpt_text"][:260],
                    "open_url": sb["open_url"],
                    "reasons": sb["reasons"],
                }
            )
        if sb["node_id"] not in seen_nodes and len(sources) < limit:
            seen_nodes.add(sb["node_id"])
            sources.append(
                {
                    "node_id": sb["node_id"],
                    "file_name": sb["file_name"],
                    "format_kind": fk,
                    "format_badge": sb["format_badge"],
                    "location_label": sb["location_label"],
                    "score": sb["score"],
                    "reasons": sb["reasons"],
                    "open_url": sb["open_url"],
                }
            )

    md_lines = [
        f"# {clean_q} — 스마트 데이터 정리 브리핑",
        "",
        f"- 식별 자료: {len(sources)}건 · 정제 표 행: {primary_base['row_count']}행",
        "",
    ]
    if primary_base["columns"] and primary_base["rows"]:
        md_lines.append("## 1. 정제 비교표")
        md_lines.append("| " + " | ".join(primary_base["columns"]) + " |")
        md_lines.append("| " + " | ".join("---" for _ in primary_base["columns"]) + " |")
        for r in primary_base["rows"][:40]:
            md_lines.append("| " + " | ".join(str(x).replace("|", "·") for x in r) + " |")
        if primary_base["sum_row"]:
            md_lines.append("| " + " | ".join(str(x) for x in primary_base["sum_row"]) + " |")
        md_lines.append("")
    if excerpts:
        md_lines.append("## 2. 문서 · PDF · PPT 핵심 발췌")
        for ex in excerpts[:8]:
            md_lines.append(f"- **[{ex['format_badge']}] {ex['title']} ({ex['location']})**: {ex['snippet']} ([원본 열기]({ex['open_url']}))")
        md_lines.append("")

    briefing_md = "\n".join(md_lines)
    elapsed_ms = max(1, int((time.perf_counter() - t0) * 1000))

    payload = {
        "query": clean_q,
        "elapsed_ms": elapsed_ms,
        "index_ready": index_ready,
        "intent": intent,
        "pipeline_steps": [
            {"step": "1. 3D 권한 잠금", "detail": f"접근 가능 자료 {len(allowed_ids)}건 선별"},
            {"step": "2. 슬롯 분해", "detail": f"토큰 {len(exp_tokens)}개 · 연산 {intent['operation']}"},
            {"step": "3. 블록 식별", "detail": f"상위 {len(sources)}개 블록 · {len(excerpts)}개 발췌"},
            {"step": "4. 표 정규화", "detail": f"{primary_base['row_count']}행 1단 표준 표 변환"},
            {"step": "5. SQLite 조립", "detail": f"집계·피벗 {primary_pivot['row_count']}그룹 완료"},
        ],
        "base_table": primary_base,
        "pivot_table": primary_pivot,
        "candidate_tables": candidate_tables,
        "excerpts": excerpts,
        "sources": sources,
        "companion_images": companion_images[:6],
        "briefing_markdown": briefing_md,
    }

    phi_hits = scan_text_for_phi(json.dumps(payload, ensure_ascii=False))
    if phi_hits:
        raise ValueError(f"phi_leak_blocked_smart:{phi_hits[0]['kind']}")
    return payload


def build_workbook_sheet_from_table(sheet_name: str, table_obj: dict[str, Any]) -> dict[str, Any]:
    """Convert an assembled table into an editable MOA-Mini sheet dict with live =SUM formulas."""
    columns = [str(c) for c in (table_obj.get("columns") or [])]
    data_rows = [[str(c) for c in r] for r in (table_obj.get("rows") or [])]
    if not columns:
        raise ValueError("empty_table_columns")

    styles: dict[str, str] = {}
    num_fmts: dict[str, str] = {}
    formulas: dict[str, str] = {}
    col_widths: dict[str, int] = {}

    matrix: list[list[str]] = [columns]
    for c_idx, col_lbl in enumerate(columns):
        styles[f"0,{c_idx}"] = "b bg-dark fg-white ac"
        col_widths[str(c_idx)] = max(96, min(280, len(col_lbl) * 14 + 36))

    num_indices: set[int] = set(int(i) for i in (table_obj.get("numeric_col_indices") or []))
    for r_off, row in enumerate(data_rows, start=1):
        out_row: list[str] = []
        for c_idx in range(len(columns)):
            raw_val = row[c_idx] if c_idx < len(row) else ""
            if c_idx in num_indices:
                num = _parse_numeric_value(raw_val)
                if num is not None:
                    is_pct = "%" in columns[c_idx] or "률" in columns[c_idx]
                    if is_pct:
                        out_row.append(str(round(num / 100.0, 4)))
                        num_fmts[f"{r_off},{c_idx}"] = "pct1"
                    else:
                        out_row.append(str(int(round(num)) if abs(num - round(num)) < 1e-6 else round(num, 2)))
                        num_fmts[f"{r_off},{c_idx}"] = "int"
                    styles[f"{r_off},{c_idx}"] = "ar"
                    continue
            out_row.append(raw_val)
            if len(raw_val) * 10 + 28 > col_widths.get(str(c_idx), 96):
                col_widths[str(c_idx)] = min(320, len(raw_val) * 10 + 28)
        matrix.append(out_row)

    if len(data_rows) >= 2 and num_indices:
        sum_r = len(matrix)
        sum_row = [""] * len(columns)
        sum_row[0] = "합계"
        styles[f"{sum_r},0"] = "b bt bb bg-subtle"
        for c_idx in range(1, len(columns)):
            styles[f"{sum_r},{c_idx}"] = "b bt bb bg-subtle ar" if c_idx in num_indices else "b bt bb bg-subtle"
            if c_idx in num_indices and "%" not in columns[c_idx] and "률" not in columns[c_idx]:
                col_ltr = _col_letter(c_idx)
                expr = f"=SUM({col_ltr}2:{col_ltr}{sum_r})"
                formulas[f"{sum_r},{c_idx}"] = expr
                num_fmts[f"{sum_r},{c_idx}"] = "int"
                col_total = sum((_parse_numeric_value(r[c_idx]) or 0.0) for r in data_rows)
                sum_row[c_idx] = str(int(round(col_total)) if abs(col_total - round(col_total)) < 1e-6 else round(col_total, 2))
        matrix.append(sum_row)

    clean_name = re.sub(r"[\\/?*\[\]:]", "_", nfc_name(sheet_name or "정제_결과")).strip()[:31] or "정제_결과"
    return {
        "name": clean_name,
        "rows": matrix,
        "formulas": formulas,
        "styles": styles,
        "num_fmts": num_fmts,
        "col_widths": col_widths,
        "freeze_rows": 1,
        "freeze_cols": 0,
        "merges": [],
    }


def _pick_editable_parent_folder(store: DatabaseStore, user: UserPrincipal, requested_parent_id: str) -> str:
    if requested_parent_id.strip():
        acc = resolve_node_access(store, user, requested_parent_id.strip())
        if acc in ("owner", "editor"):
            return requested_parent_id.strip()
    with store.connection() as conn:
        folders = [
            dict(r)
            for r in conn.execute(
                "SELECT id, parent_id, owner_user_id, visibility, dept_code, sensitivity FROM archive_nodes WHERE node_kind = 'folder' AND is_trashed = 0"
            ).fetchall()
        ]
    folder_map = {str(f["id"]): f for f in folders}
    acc_map = resolve_bulk_node_access(store, user, folder_map)
    for pref in ("fld_ref_root", "fld_ref_planning_docs"):
        if acc_map.get(pref) in ("owner", "editor"):
            return pref
    for fid, lvl in acc_map.items():
        if lvl in ("owner", "editor"):
            return fid
    return ""


def save_smart_deliverable(
    store: DatabaseStore,
    paths: AppPaths,
    user: UserPrincipal,
    *,
    save_mode: str,
    title: str,
    table_obj: dict[str, Any] | None = None,
    briefing_markdown: str = "",
    target_node_id: str = "",
    parent_id: str = "",
) -> dict[str, Any]:
    """Persist assembled Smart Data Engine results as a new workbook, appended sheet, or briefing .md."""
    if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
        raise PermissionError("deny:external_role_cannot_save")

    clean_title = nfc_name(title or "스마트_정리_결과").strip()[:90] or "스마트_정리_결과"
    mode = (save_mode or "").strip().lower()

    if mode == "new_workbook":
        if not table_obj:
            raise ValueError("missing_table_payload")
        sheet_obj = build_workbook_sheet_from_table("정제_결과", table_obj)
        xlsx_bytes = export_workbook_to_xlsx_bytes({"sheets": [sheet_obj]})
        dest_parent = _pick_editable_parent_folder(store, user, parent_id)
        fname = clean_title if clean_title.lower().endswith(".xlsx") else f"{clean_title}.xlsx"
        saved = ingest_drive_file(
            store,
            paths,
            user,
            filename=fname,
            raw_bytes=xlsx_bytes,
            parent_id=dest_parent,
            summary_override=f"스마트 데이터 엔진 정제 생성 ({len(sheet_obj['rows'])}행)",
        )
        index_single_node(store, paths, str(saved["id"]))
        return {
            "ok": True,
            "save_mode": mode,
            "node_id": str(saved["id"]),
            "name": str(saved["name"]),
            "open_url": f"/market/drive/{saved['id']}",
        }

    if mode == "append_sheet":
        if not target_node_id or not table_obj:
            raise ValueError("missing_target_or_table")
        node = get_archive_node(store, target_node_id, include_content=True)
        if node is None:
            raise KeyError("node_not_found")
        if str(node["node_kind"]) != "workbook":
            raise ValueError("target_not_workbook")
        cobj = dict(node.get("content") or {})
        sheets = list(cobj.get("sheets") or [])
        existing_names = {str(s.get("name") or "").lower() for s in sheets if isinstance(s, dict)}
        clean_sheet_src = re.sub(r"\.xlsx?\b", "", clean_title, flags=re.IGNORECASE)
        base_s = re.sub(r"[\\/?*\[\]:<>]+", "_", clean_sheet_src).strip(" _")[:26] or "정제_시트"
        cand_name = base_s
        n_idx = 2
        while cand_name.lower() in existing_names:
            cand_name = f"{base_s[:24]}_{n_idx}"
            n_idx += 1
        new_sheet = build_workbook_sheet_from_table(cand_name, table_obj)
        sheets.append(new_sheet)
        cobj["sheets"] = sheets
        saved = save_drive_node_content(
            store,
            user,
            node_id=target_node_id,
            new_content=cobj,
            change_note=f"스마트 정리 시트 추가 ({new_sheet['name']})",
            base_version=int(node.get("current_version") or 1),
        )
        index_single_node(store, paths, target_node_id)
        new_idx = len(sheets) - 1
        return {
            "ok": True,
            "save_mode": mode,
            "node_id": str(saved["id"]),
            "current_version": int(saved.get("current_version") or 1),
            "sheet_name": new_sheet["name"],
            "sheet_idx": new_idx,
            "sheet": new_sheet,
            "open_url": f"/market/drive/{saved['id']}?sheet={new_idx}",
        }

    if mode == "new_briefing_md":
        if not briefing_markdown.strip():
            raise ValueError("empty_briefing_markdown")
        dest_parent = _pick_editable_parent_folder(store, user, parent_id)
        fname = clean_title if clean_title.lower().endswith(".md") else f"{clean_title}.md"
        blank = create_blank_drive_file(store, paths, user, kind="document", name=fname, parent_id=dest_parent)
        saved = save_drive_node_content(
            store,
            user,
            node_id=str(blank["id"]),
            new_content={"body": briefing_markdown},
            change_note="스마트 데이터 브리핑 문서 생성",
            base_version=int(blank.get("current_version") or 1),
        )
        index_single_node(store, paths, str(saved["id"]))
        return {
            "ok": True,
            "save_mode": mode,
            "node_id": str(saved["id"]),
            "name": str(saved["name"]),
            "open_url": f"/market/drive/{saved['id']}",
        }

    raise ValueError(f"unsupported_save_mode:{mode}")


def main() -> None:
    parser = argparse.ArgumentParser(description="MOA-Mini Smart Block Indexer CLI")
    parser.add_argument("--reindex", action="store_true", help="Index all pending or updated drive nodes")
    parser.add_argument("--force", action="store_true", help="Force full reindex of all non-trashed nodes")
    args = parser.parse_args()

    paths = AppPaths.from_env()
    db_path = paths.storage_dir / "moa_mini.db"
    store = DatabaseStore(db_path)
    store.init_schema()
    if args.reindex or args.force:
        res = reindex_pending_nodes(store, paths, force=bool(args.force))
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        with store.connection() as conn:
            cnt = int(conn.execute("SELECT COUNT(*) FROM archive_smart_blocks").fetchone()[0])
        print(json.dumps({"total_blocks": cnt}, ensure_ascii=False))


if __name__ == "__main__":
    main()
