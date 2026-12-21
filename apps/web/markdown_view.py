"""Zero-XSS, strict-CSP Notion-flavored Markdown renderer for MOA-Mini Archive Vault."""

from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

_META_DEPT_RE = re.compile(r"^\[소속 부서:\s*(.+?)\]\s*$")
_META_MODE_RE = re.compile(r"^\[수집 방식:\s*(.+?)\]\s*$")
_META_URL_RE = re.compile(r"^\[원본 위치:\s*(https?://\S+?)\]\s*$")
_META_ID_RE = re.compile(r"^\[원본 ID:\s*(.+?)\]\s*$")

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_HR_RE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
_TODO_RE = re.compile(r"^(\s*)[-*]\s+\[([ xX])\]\s+(.*)$")
_UL_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_OL_RE = re.compile(r"^(\s*)\d+\.\s+(.*)$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$")

_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_MD_LINK_RE = re.compile(r"\[([^\[\]]+)\]\(((?:https?://)[^\s\)]+)\)")
_BAD_MD_LINK_RE = re.compile(r"\[([^\[\]]+)\]\(([^)\s]+)\)")
_BARE_URL_RE = re.compile(r"(?<![\"'>(])(https?://[^\s<>\)\]]+)")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_STRIKE_RE = re.compile(r"~~(.+?)~~")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*\n]+?)\*(?!\*)")

_NOTION_CITATION_RE = re.compile(r"\s*\[\^https?://[^\]]+\]")
_NOTION_DATE_TAG_RE = re.compile(r'<date\s+start="([^"]+)"[^>]*/?>', re.IGNORECASE)
_NOTION_FILE_TAG_RE = re.compile(r'<(file|image)\s+source="([^"]+)"[^>]*/?>', re.IGNORECASE)
_NOTION_PAGE_TAG_RE = re.compile(r'<(?:page|mention)\s+url="([^"]+)"[^>]*>(.*?)</(?:page|mention)>', re.IGNORECASE | re.DOTALL)
_NOTION_SELF_MENTION_RE = re.compile(r'<(?:page|mention|link-preview)\s+url="([^"]+)"\s*/>', re.IGNORECASE)
_NOTION_DB_TAG_RE = re.compile(r'<database\s+url="([^"]+)"[^>]*>(.*?)</database>', re.IGNORECASE | re.DOTALL)
_NOTION_HTML_TABLE_RE = re.compile(r"<table>(.*?)</table>", re.IGNORECASE | re.DOTALL)
_NOTION_CALLOUT_RE = re.compile(r"<callout\b[^>]*>(.*?)</callout>", re.IGNORECASE | re.DOTALL)
_NOTION_TOGGLE_RE = re.compile(r"<toggle(?:\s+[^>]*)?>(.*?)</toggle>", re.IGNORECASE | re.DOTALL)


def _decode_notion_attachment_name(src_url: str, kind: str) -> str:
    try:
        parsed = urlparse(src_url)
        qs = parse_qs(parsed.query)
        if qs.get("name"):
            return unquote(qs["name"][0])
    except Exception:
        pass
    return "첨부 이미지" if kind.lower() == "image" else "첨부 파일"


def _convert_html_table(match: re.Match[str]) -> str:
    inner = match.group(1)
    tr_matches = re.findall(r"<tr\b[^>]*>(.*?)</tr>", inner, flags=re.IGNORECASE | re.DOTALL)
    if not tr_matches:
        return ""
    rows: list[list[str]] = []
    for tr in tr_matches:
        cells = re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", tr, flags=re.IGNORECASE | re.DOTALL)
        cleaned_cells: list[str] = []
        for cell in cells:
            c = re.sub(r"<b>(.*?)</b>", r"**\1**", cell, flags=re.IGNORECASE | re.DOTALL)
            c = re.sub(r"</?(?:span|p|div)\b[^>]*>", " ", c, flags=re.IGNORECASE)
            c = re.sub(r"<br\s*/?>", " / ", c, flags=re.IGNORECASE)
            c = re.sub(r"\s+", " ", c).strip().replace("|", "·")
            cleaned_cells.append(c)
        if cleaned_cells:
            rows.append(cleaned_cells)
    if not rows:
        return ""
    col_cnt = max(len(r) for r in rows)
    hdr = rows[0] + [""] * (col_cnt - len(rows[0]))
    out = [
        "| " + " | ".join(hdr) + " |",
        "| " + " | ".join("---" for _ in range(col_cnt)) + " |",
    ]
    for r in rows[1:]:
        padded = r + [""] * (col_cnt - len(r))
        out.append("| " + " | ".join(padded) + " |")
    return "\n\n" + "\n".join(out) + "\n\n"


def normalize_notion_markdown(raw_text: str) -> str:
    """Convert Notion XML/HTML block wrappers into clean readable MOA Markdown while preserving XSS safety."""
    text = raw_text.replace("\r\n", "\n").replace("\r", "\n")

    # Strip Notion AI transcript footnote noise & omitted transcript placeholders
    text = _NOTION_CITATION_RE.sub("", text)
    text = re.sub(
        r"<meeting-notes-section-transcript>.*?</meeting-notes-section-transcript>",
        "",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    text = re.sub(
        r"</?(?:meeting-notes(?:-section-summary|-section-notes)?|columns|column|content)\b[^>]*>",
        "\n",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<unknown\b[^>]*/?>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<file\s*/>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<p\s*/>", "\n", text, flags=re.IGNORECASE)

    # Dates, file/image blocks, page/database links
    text = _NOTION_DATE_TAG_RE.sub(r"\1", text)

    def _file_repl(m: re.Match[str]) -> str:
        kind = m.group(1).lower()
        fname = _decode_notion_attachment_name(m.group(2), kind)
        if fname == "tu-welcome.html":
            return ""
        prefix = "이미지" if kind == "image" else "첨부파일"
        return f"`[{prefix}: {fname}]`"

    text = _NOTION_FILE_TAG_RE.sub(_file_repl, text)

    def _page_repl(m: re.Match[str]) -> str:
        url = m.group(1).strip()
        label = re.sub(r"\s+", " ", m.group(2)).strip() or "연결된 노션 페이지"
        if label in ("TU 계정",) or "비밀번호" in label:
            return ""
        return f"[{label}]({url})"

    text = _NOTION_PAGE_TAG_RE.sub(_page_repl, text)
    text = _NOTION_SELF_MENTION_RE.sub(r"[연결된 노션 문서](\1)", text)

    def _db_repl(m: re.Match[str]) -> str:
        url = m.group(1).strip()
        label = re.sub(r"\s+", " ", m.group(2)).strip() or "연결된 노션 데이터베이스"
        return f"\n> **연결 데이터베이스**: [{label}]({url})\n"

    text = _NOTION_DB_TAG_RE.sub(_db_repl, text)

    # HTML tables from Notion
    text = _NOTION_HTML_TABLE_RE.sub(_convert_html_table, text)

    # Inline formatting tags emitted by Notion (never touch <script> or <img ...>)
    text = re.sub(r"<b>(.*?)</b>", r"**\1**", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"</?span\b[^>]*>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<h2>\s*(.*?)\s*</h2>", r"\n## \1\n", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<h3>\s*(.*?)\s*</h3>", r"\n### \1\n", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<p>\s*(.*?)\s*</p>", r"\n\1\n", text, flags=re.IGNORECASE | re.DOTALL)

    # HTML ordered / unordered lists from Notion
    def _ol_repl(m: re.Match[str]) -> str:
        items = re.findall(r"<li\b[^>]*>(.*?)</li>", m.group(1), flags=re.IGNORECASE | re.DOTALL)
        out_lines = []
        for idx, it in enumerate(items, start=1):
            clean_it = re.sub(r"\s+", " ", it).strip()
            if clean_it:
                out_lines.append(f"{idx}. {clean_it}")
        return "\n" + "\n".join(out_lines) + "\n"

    def _ul_repl(m: re.Match[str]) -> str:
        items = re.findall(r"<li\b[^>]*>(.*?)</li>", m.group(1), flags=re.IGNORECASE | re.DOTALL)
        out_lines = []
        for it in items:
            clean_it = re.sub(r"\s+", " ", it).strip()
            if clean_it:
                out_lines.append(f"- {clean_it}")
        return "\n" + "\n".join(out_lines) + "\n"

    text = re.sub(r"<ol\b[^>]*>(.*?)</ol>", _ol_repl, text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<ul\b[^>]*>(.*?)</ul>", _ul_repl, text, flags=re.IGNORECASE | re.DOTALL)

    # Notion <toggle> and <callout> blocks (apply inner callouts first, then toggles, then outer callouts)
    def _callout_repl(m: re.Match[str]) -> str:
        raw_lines = [ln.strip() for ln in m.group(1).strip().splitlines() if ln.strip()]
        if not raw_lines:
            return ""
        first = raw_lines[0]
        rest = raw_lines[1:]
        if first.strip("* ").startswith("회의록 원칙"):
            indented = "\n".join(f"  {ln}" for ln in rest)
            return f"\n[토글] 회의록 작성 원칙 (기본 접힘)\n{indented}\n"
        indented = "\n".join(f"  {ln}" for ln in rest)
        return f"\n[콜아웃] {first}\n{indented}\n" if indented else f"\n[콜아웃] {first}\n"

    def _toggle_repl(m: re.Match[str]) -> str:
        raw_lines = [ln.strip() for ln in m.group(1).strip().splitlines() if ln.strip()]
        if not raw_lines:
            return ""
        first = raw_lines[0]
        indented = "\n".join(f"  {ln}" for ln in raw_lines[1:])
        return f"\n[토글] {first}\n{indented}\n" if indented else f"\n[토글] {first}\n"

    text = _NOTION_CALLOUT_RE.sub(_callout_repl, text)
    text = _NOTION_TOGGLE_RE.sub(_toggle_repl, text)
    text = _NOTION_CALLOUT_RE.sub(_callout_repl, text)

    # Unescape Notion Markdown backslash escapes (\[, \], \_, \|, \~)
    text = (
        text.replace("\\[", "[")
        .replace("\\]", "]")
        .replace("\\_", "_")
        .replace("\\|", "|")
        .replace("\\~", "~")
    )

    # Drop empty placeholder agenda section if meeting summary already exists
    if "## Action Items" in text or "## Summary" in text:
        text = re.sub(r"##\s*회의 아젠다\s*\n+-\s*작성중\s*", "", text)

    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text


def extract_doc_metadata(body_clean: str, title: str = "") -> tuple[dict[str, str], str]:
    """Extract leading collector metadata lines and drop redundant top H1 matching document title."""
    lines = body_clean.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    idx = 0
    while idx < len(lines) and not lines[idx].strip():
        idx += 1

    norm_title = re.sub(r"\s+", " ", title).strip()
    if idx < len(lines):
        m_h1 = re.match(r"^#\s+(.+?)\s*$", lines[idx])
        if m_h1 and (not norm_title or re.sub(r"\s+", " ", m_h1.group(1)).strip() == norm_title):
            idx += 1

    meta: dict[str, str] = {}
    while idx < len(lines):
        cur = lines[idx].strip()
        if not cur:
            idx += 1
            continue
        m_dept = _META_DEPT_RE.match(cur)
        if m_dept:
            meta["dept"] = m_dept.group(1)
            idx += 1
            continue
        m_mode = _META_MODE_RE.match(cur)
        if m_mode:
            meta["source_mode"] = m_mode.group(1)
            idx += 1
            continue
        m_url = _META_URL_RE.match(cur)
        if m_url:
            meta["source_url"] = m_url.group(1)
            idx += 1
            continue
        m_id = _META_ID_RE.match(cur)
        if m_id:
            meta["external_id"] = m_id.group(1)
            idx += 1
            continue
        break

    cleaned_body = normalize_notion_markdown("\n".join(lines[idx:]).lstrip("\n"))
    return meta, cleaned_body


def plain_markdown_excerpt(body_clean: str, max_len: int = 180) -> str:
    """Produce a clean single-line plain excerpt without collector brackets or Markdown syntax."""
    _, stripped = extract_doc_metadata(body_clean)
    cleaned_lines: list[str] = []
    for raw_line in stripped.splitlines():
        s = raw_line.strip()
        if not s or _HR_RE.match(s) or _TABLE_SEP_RE.match(s) or s.startswith("```"):
            continue
        if s.startswith("[토글] 회의록 작성 원칙") or s == "회의록 원칙":
            continue
        s = re.sub(r"^#{1,6}\s+", "", s)
        s = re.sub(r"^>\s?", "", s)
        s = re.sub(r"^[-*+]\s+\[[ xX]\]\s*", "", s)
        s = re.sub(r"^(?:[-*+]|\d+\.)\s+", "", s)
        s = s.replace("[콜아웃]", "").replace("[토글]", "").strip()
        s = _MD_LINK_RE.sub(r"\1", s)
        s = re.sub(r"`([^`]+)`", r"\1", s)
        s = s.replace("**", "").replace("~~", "")
        if "|" in s:
            s = " · ".join(part.strip() for part in s.strip("|").split("|") if part.strip())
        if s:
            cleaned_lines.append(s)
    joined = re.sub(r"\s+", " ", " ".join(cleaned_lines)).strip()
    return joined[:max_len]


def _render_inline(raw_text: str) -> str:
    """Escape HTML first, then render safe inline Markdown spans (XSS-proof, zero style=)."""
    tokens: list[str] = []

    def _stash(fragment_html: str) -> str:
        tok = f"\x00INL{len(tokens)}\x00"
        tokens.append(fragment_html)
        return tok

    def _code_sub(m: re.Match[str]) -> str:
        return _stash(f'<code class="md-inline-code">{html.escape(m.group(1), quote=True)}</code>')

    def _link_sub(m: re.Match[str]) -> str:
        label = html.escape(m.group(1), quote=True)
        href = html.escape(m.group(2), quote=True)
        return _stash(
            f'<a class="md-link" href="{href}" target="_blank" rel="noopener noreferrer">{label} ↗</a>'
        )

    def _bad_link_sub(m: re.Match[str]) -> str:
        return html.escape(m.group(1), quote=True)

    work = _INLINE_CODE_RE.sub(_code_sub, raw_text)
    work = _MD_LINK_RE.sub(_link_sub, work)
    work = _BAD_MD_LINK_RE.sub(_bad_link_sub, work)

    escaped = html.escape(work, quote=True)

    def _bare_sub(m: re.Match[str]) -> str:
        raw_url = m.group(1)
        clean_url = raw_url.rstrip(".,;:!?")
        trail = raw_url[len(clean_url) :]
        return _stash(
            f'<a class="md-link" href="{clean_url}" target="_blank" rel="noopener noreferrer">{clean_url} ↗</a>'
        ) + trail

    escaped = _BARE_URL_RE.sub(_bare_sub, escaped)
    escaped = _BOLD_RE.sub(r"<strong>\1</strong>", escaped)
    escaped = _STRIKE_RE.sub(r"<del>\1</del>", escaped)
    escaped = _ITALIC_RE.sub(r"<em>\1</em>", escaped)
    escaped = escaped.replace(
        "[REDACTED_PHI]",
        '<span class="chip chip--danger">[REDACTED_PHI]</span>',
    )

    for idx, frag in enumerate(tokens):
        escaped = escaped.replace(f"\x00INL{idx}\x00", frag)
    return escaped


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _collect_indented_children(lines: list[str], start_idx: int) -> tuple[list[str], int]:
    children: list[str] = []
    i = start_idx
    while i < len(lines):
        raw = lines[i]
        if not raw.strip():
            if (i + 1) < len(lines) and (lines[i + 1].startswith("  ") or lines[i + 1].startswith("\t")):
                children.append("")
                i += 1
                continue
            break
        if raw.startswith("  ") or raw.startswith("\t"):
            dedented = raw[2:] if raw.startswith("  ") else raw[1:]
            children.append(dedented)
            i += 1
            continue
        break
    return children, i


def _is_block_boundary(lines: list[str], idx: int) -> bool:
    s = lines[idx].strip()
    if not s:
        return True
    if s.startswith("```") or s.startswith(">") or _HR_RE.match(s) or _HEADING_RE.match(s):
        return True
    if s.startswith("[콜아웃] ") or s == "[콜아웃]" or s.startswith("[토글] ") or s == "[토글]":
        return True
    if _TODO_RE.match(lines[idx]) or _UL_RE.match(lines[idx]) or _OL_RE.match(lines[idx]):
        return True
    if "|" in s and (idx + 1) < len(lines) and _TABLE_SEP_RE.match(lines[idx + 1]):
        return True
    return False


_STANDALONE_SECTION_LABELS: frozenset[str] = frozenset(
    {
        "목적",
        "배경",
        "전제",
        "체크리스트",
        "결론",
        "결정사항",
        "결정 사항",
        "액션 아이템",
        "참고자료",
        "참고 사항",
        "진행 현황",
        "주요 내용",
        "요약",
    }
)


def render_markdown_to_safe_html(md_text: str) -> dict[str, Any]:
    """Convert Notion-flavored Markdown into strict-CSP safe HTML + Table of Contents + reading stats."""
    normalized = normalize_notion_markdown(md_text)
    raw_lines = normalized.splitlines()
    todo_done = 0
    todo_total = 0
    for ln in raw_lines:
        m_td = _TODO_RE.match(ln)
        if m_td:
            todo_total += 1
            if m_td.group(2).lower() == "x":
                todo_done += 1

    char_cnt = len(re.sub(r"\s+", "", normalized))
    reading_min = max(1, round(char_cnt / 500))

    toc: list[dict[str, Any]] = []
    html_text = _render_blocks(raw_lines, toc=toc)
    return {
        "html": html_text,
        "toc": toc,
        "todo_done": todo_done,
        "todo_total": todo_total,
        "reading_minutes": reading_min,
    }


def _render_blocks(lines: list[str], *, toc: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        raw = lines[i]
        stripped = raw.strip()

        if not stripped:
            i += 1
            continue

        # 1. Fenced Code Block
        if stripped.startswith("```"):
            lang = html.escape(stripped[3:].strip()[:24], quote=True)
            i += 1
            code_lines: list[str] = []
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            if i < n and lines[i].strip().startswith("```"):
                i += 1
            lang_badge = f'<div class="md-code-lang">{lang}</div>' if lang else ""
            code_escaped = html.escape("\n".join(code_lines), quote=False)
            parts.append(
                f'<div class="md-code-block">{lang_badge}<pre class="md-code"><code>{code_escaped}</code></pre></div>'
            )
            continue

        # 2. Horizontal Rule
        if _HR_RE.match(stripped):
            parts.append('<hr class="md-hr">')
            i += 1
            continue

        # 3. Headings (plus standalone Notion section labels like '목적', '체크리스트')
        m_head = _HEADING_RE.match(stripped)
        if m_head:
            level = len(m_head.group(1))
            text = m_head.group(2).strip()
            sec_id = f"sec-{len(toc) + 1}"
            toc.append({"id": sec_id, "level": level, "text": text})
            parts.append(f'<h{level} id="{sec_id}" class="md-h{level}">{_render_inline(text)}</h{level}>')
            i += 1
            continue

        if stripped in _STANDALONE_SECTION_LABELS and ((i + 1) >= n or not lines[i + 1].strip()):
            sec_id = f"sec-{len(toc) + 1}"
            toc.append({"id": sec_id, "level": 3, "text": stripped})
            parts.append(f'<h3 id="{sec_id}" class="md-h3">{_render_inline(stripped)}</h3>')
            i += 1
            continue

        # 4. GFM Table
        if "|" in stripped and (i + 1) < n and _TABLE_SEP_RE.match(lines[i + 1]):
            hdr_cells = _split_table_row(lines[i])
            i += 2
            body_rows: list[list[str]] = []
            while i < n and lines[i].strip() and "|" in lines[i]:
                body_rows.append(_split_table_row(lines[i]))
                i += 1
            ths = "".join(f"<th>{_render_inline(c)}</th>" for c in hdr_cells)
            trs: list[str] = []
            col_cnt = len(hdr_cells)
            for row in body_rows:
                padded = row + [""] * max(0, col_cnt - len(row))
                tds = "".join(f"<td>{_render_inline(c)}</td>" for c in padded[:col_cnt])
                trs.append(f"<tr>{tds}</tr>")
            parts.append(
                '<div class="md-table-wrap"><table class="ir-table md-table">'
                f"<thead><tr>{ths}</tr></thead>"
                f'<tbody>{"".join(trs)}</tbody>'
                "</table></div>"
            )
            continue

        # 5. Notion Callout ([콜아웃] ...)
        if stripped.startswith("[콜아웃] ") or stripped == "[콜아웃]":
            title_txt = stripped[len("[콜아웃]") :].strip()
            children, next_i = _collect_indented_children(lines, i + 1)
            i = next_i
            inner = f"<p>{_render_inline(title_txt)}</p>" if title_txt else ""
            if children:
                inner += _render_blocks(children, toc=toc)
            parts.append(f'<aside class="md-callout">{inner}</aside>')
            continue

        # 6. Notion Toggle ([토글] ...)
        if stripped.startswith("[토글] ") or stripped == "[토글]":
            summary_txt = stripped[len("[토글]") :].strip() or "상세 펼치기"
            children, next_i = _collect_indented_children(lines, i + 1)
            i = next_i
            inner = _render_blocks(children, toc=toc) if children else "<p>(하위 블록 없음)</p>"
            parts.append(
                '<details class="md-toggle">'
                f"<summary>{_render_inline(summary_txt)}</summary>"
                f'<div class="md-toggle__body">{inner}</div>'
                "</details>"
            )
            continue

        # 7. Blockquote (> ...) & GitHub Alert Callout (> [!NOTE])
        if stripped.startswith(">"):
            q_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q_lines.append(re.sub(r"^>\s?", "", lines[i].strip()))
                i += 1
            if q_lines and re.match(r"^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*", q_lines[0], re.IGNORECASE):
                q_lines[0] = re.sub(r"^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*", "", q_lines[0], flags=re.IGNORECASE)
                inner = _render_blocks(q_lines, toc=toc)
                parts.append(f'<aside class="md-callout">{inner}</aside>')
            else:
                inner = "<br>".join(_render_inline(line) for line in q_lines if line)
                parts.append(f'<blockquote class="md-quote">{inner}</blockquote>')
            continue

        # 8. Checklist (- [x] / - [ ]) — merges items separated by single blank lines
        if _TODO_RE.match(raw):
            todo_items: list[str] = []
            while i < n:
                if not lines[i].strip() and (i + 1) < n and _TODO_RE.match(lines[i + 1]):
                    i += 1
                    continue
                m_td = _TODO_RE.match(lines[i])
                if not m_td:
                    break
                done = m_td.group(2).lower() == "x"
                cls = "md-todo md-todo--done" if done else "md-todo md-todo--open"
                mark = "☑" if done else "☐"
                children, next_i = _collect_indented_children(lines, i + 1)
                child_html = f'<div class="md-nested">{_render_blocks(children, toc=toc)}</div>' if children else ""
                todo_items.append(
                    f'<li class="{cls}"><span class="md-todo__box" aria-hidden="true">{mark}</span>'
                    f'<span>{_render_inline(m_td.group(3))}{child_html}</span></li>'
                )
                i = next_i
            parts.append(f'<ul class="md-checklist">{"".join(todo_items)}</ul>')
            continue

        # 9. Bulleted List (- / *) — merges items separated by single blank lines
        if _UL_RE.match(raw):
            ul_items: list[str] = []
            while i < n:
                if not lines[i].strip() and (i + 1) < n and _UL_RE.match(lines[i + 1]) and not _TODO_RE.match(lines[i + 1]):
                    i += 1
                    continue
                m_ul = _UL_RE.match(lines[i])
                if not m_ul or _TODO_RE.match(lines[i]):
                    break
                children, next_i = _collect_indented_children(lines, i + 1)
                child_html = _render_blocks(children, toc=toc) if children else ""
                ul_items.append(f"<li>{_render_inline(m_ul.group(2))}{child_html}</li>")
                i = next_i
            parts.append(f'<ul class="md-list">{"".join(ul_items)}</ul>')
            continue

        # 10. Numbered List (1. )
        if _OL_RE.match(raw):
            ol_items: list[str] = []
            while i < n:
                if not lines[i].strip() and (i + 1) < n and _OL_RE.match(lines[i + 1]):
                    i += 1
                    continue
                m_ol = _OL_RE.match(lines[i])
                if not m_ol:
                    break
                children, next_i = _collect_indented_children(lines, i + 1)
                child_html = _render_blocks(children, toc=toc) if children else ""
                ol_items.append(f"<li>{_render_inline(m_ol.group(2))}{child_html}</li>")
                i = next_i
            parts.append(f'<ol class="md-list">{"".join(ol_items)}</ol>')
            continue

        # 11. Paragraph
        p_lines: list[str] = [stripped]
        i += 1
        while i < n and not _is_block_boundary(lines, i):
            p_lines.append(lines[i].strip())
            i += 1
        parts.append("<p>" + "<br>".join(_render_inline(x) for x in p_lines) + "</p>")

    return "".join(parts)
