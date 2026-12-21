"""Google Drive-style Hierarchical Folder Vault, Inherited ACLs, Multi-Sheet Workbook/Doc/PPTX Parsers & Revision Engine."""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import math
import re
import shutil
import uuid
import zipfile
from pathlib import Path
from typing import Any

import defusedxml.ElementTree as ET

from apps.core.authz import Role, Sensitivity, UserPrincipal
from apps.core.paths import AppPaths, nfc_name, safe_join
from apps.core.phi_gate import _redact_inline_phi, scan_text_for_phi
from apps.db.store import DatabaseStore, utc_iso, utc_now

VALID_NODE_KINDS = frozenset({"folder", "workbook", "document", "presentation", "pdf", "image", "binary"})
VALID_VISIBILITIES = frozenset({"restricted", "department", "internal"})
VALID_ACCESS_LEVELS = frozenset({"viewer", "editor"})
VALID_SUBJECT_TYPES = frozenset({"user", "dept", "role"})

_IMAGE_MIMES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

_INTERNAL_ROLES = frozenset(
    {
        Role.SUPER_ADMIN,
        Role.EXECUTIVE,
        Role.HQ_MANAGER,
        Role.CLINIC_LEAD,
        Role.STAFF,
    }
)
_ACCESS_RANK = {"": 0, "viewer": 1, "editor": 2, "owner": 3}

MAX_SHEET_ROWS = 5000
MAX_SHEET_COLS = 130
MAX_ZIP_ENTRIES = 6000
MAX_UNCOMPRESSED_BYTES = 450 * 1024 * 1024

_ALLOWED_STYLE_TOKENS = frozenset(
    {
        "b",
        "i",
        "al",
        "ac",
        "ar",
        "bg-dark",
        "bg-blue",
        "bg-green",
        "bg-yellow",
        "bg-accent",
        "bg-subtle",
        "bg-gold",
        "fg-accent",
        "fg-blue",
        "fg-green",
        "fg-danger",
        "fg-muted",
        "fg-white",
        "bt",
        "bb",
        "box",
        "bd-outer",
        "bd-double",
    }
)
_ALLOWED_NUM_FMTS = frozenset({"int", "dec1", "dec2", "pct", "pct1", "krw"})
_OFFICE_THEME_BASE_RGB: dict[int, tuple[int, int, int]] = {
    0: (255, 255, 255),
    1: (0, 0, 0),
    2: (231, 230, 230),
    3: (68, 84, 106),
    4: (68, 114, 196),
    5: (237, 125, 49),
    6: (165, 165, 165),
    7: (255, 192, 0),
    8: (91, 155, 213),
    9: (112, 173, 71),
}
_UNSAFE_FORMULA_RE = re.compile(
    r"(?:^\s*=\s*[A-Za-z0-9_.]+\s*\||!\s*['\"]?[A-Za-z0-9_]+\|\s*|\b(?:WEBSERVICE|FILTERXML|CALL|REGISTER\.ID|EXEC|SYSTEM|RTD)\s*\()",
    re.IGNORECASE,
)


def _is_safe_excel_formula(expr: str) -> bool:
    s = (expr or "").strip()
    if not s.startswith("=") or len(s) > 2000:
        return False
    if _UNSAFE_FORMULA_RE.search(s):
        return False
    return True


def _apply_tint(rgb: tuple[int, int, int], tint: float) -> tuple[int, int, int]:
    if abs(tint) < 1e-4:
        return rgb
    out: list[int] = []
    for ch in rgb:
        if tint < 0:
            v = ch * (1.0 + tint)
        else:
            v = ch * (1.0 - tint) + 255.0 * tint
        out.append(max(0, min(255, int(round(v)))))
    return (out[0], out[1], out[2])


def _resolve_openpyxl_fill_rgb(fill: Any) -> tuple[int, int, int] | None:
    if fill is None or getattr(fill, "fill_type", None) != "solid":
        return None
    sc = getattr(fill, "start_color", None) or getattr(fill, "fgColor", None)
    if sc is None:
        return None
    ctype = getattr(sc, "type", "")
    tint = float(getattr(sc, "tint", 0.0) or 0.0)
    if ctype == "rgb":
        raw_hex = str(getattr(sc, "rgb", "") or "").strip()
        if len(raw_hex) == 8:
            alpha = raw_hex[:2].upper()
            if alpha == "00" and raw_hex.upper() == "00000000":
                return None
            raw_hex = raw_hex[2:]
        if len(raw_hex) == 6 and re.fullmatch(r"[0-9A-Fa-f]{6}", raw_hex):
            base = (int(raw_hex[0:2], 16), int(raw_hex[2:4], 16), int(raw_hex[4:6], 16))
            return _apply_tint(base, tint)
    elif ctype == "theme":
        t_idx = getattr(sc, "theme", None)
        if isinstance(t_idx, int) and t_idx in _OFFICE_THEME_BASE_RGB:
            return _apply_tint(_OFFICE_THEME_BASE_RGB[t_idx], tint)
    return None


def _classify_fill_token(rgb: tuple[int, int, int] | None) -> str:
    if rgb is None:
        return ""
    r, g, b = rgb
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    if luma > 246:
        return ""
    if luma < 132:
        return "bg-dark"
    if r > 205 and g > 175 and b < 150:
        return "bg-yellow"
    if g > r + 10 and g >= b + 8:
        return "bg-green"
    if b > r + 12 and b >= g:
        return "bg-blue"
    if r > b + 24 and r > g + 14:
        return "bg-accent"
    return "bg-subtle"


def _classify_num_fmt(fmt_str: str) -> str:
    f = (fmt_str or "").strip()
    if not f or f.lower() == "general" or "@" in f:
        return ""
    main_sec = f.split(";")[0]
    if "%" in main_sec:
        return "pct1" if ("0.0" in main_sec or "0.#" in main_sec) else "pct"
    if "₩" in main_sec or "[$₩" in main_sec:
        return "krw"
    if ".00" in main_sec:
        return "dec2"
    if ".0" in main_sec:
        return "dec1"
    if "#,##0" in main_sec or "#,###" in main_sec or "0_)" in main_sec:
        return "int"
    return ""


def _format_excel_number(num: float, fmt_token: str) -> str:
    if not math.isfinite(num):
        return ""
    if fmt_token == "pct":
        return f"{num * 100.0:,.0f}%"
    if fmt_token == "pct1":
        return f"{num * 100.0:,.1f}%"
    if fmt_token == "krw":
        return f"₩{num:,.0f}"
    if fmt_token == "dec2":
        return f"{num:,.2f}"
    if fmt_token == "dec1":
        return f"{num:,.1f}"
    if abs(num - round(num)) < 1e-6:
        return f"{int(round(num)):,}" if fmt_token == "int" or abs(num) >= 1000 else str(int(round(num)))
    formatted = f"{num:,.2f}" if (fmt_token == "int" or abs(num) >= 1000) else f"{num:.2f}"
    return formatted.rstrip("0").rstrip(".")


def _validate_office_zip(raw_bytes: bytes, *, allow_vba_ignore: bool = False) -> None:
    """Reject zip-bombs, symlinks, and VBA macro payloads in .xlsx/.docx/.pptx containers."""
    with zipfile.ZipFile(io.BytesIO(raw_bytes), mode="r") as zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise ValueError("office_zip_too_many_entries")
        total = 0
        for info in infos:
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError("office_zip_symlink_blocked")
            low_name = info.filename.lower()
            if ".." in Path(info.filename).parts:
                raise ValueError("office_zip_unsafe_entry_blocked")
            if low_name.endswith("vbaproject.bin") and not allow_vba_ignore:
                raise ValueError("office_zip_unsafe_entry_blocked")
            total += info.file_size
            if total > MAX_UNCOMPRESSED_BYTES:
                raise ValueError("office_zip_uncompressed_limit_exceeded")


def _clean_cell_value(val: Any) -> tuple[str, int]:
    """Format an Excel/CSV cell cleanly and redact inline PHI strings."""
    if val is None:
        return ("", 0)
    if isinstance(val, dt.datetime):
        return (val.strftime("%Y-%m-%d %H:%M") if (val.hour or val.minute) else val.strftime("%Y-%m-%d"), 0)
    if isinstance(val, dt.date):
        return (val.isoformat(), 0)
    if isinstance(val, bool):
        return ("TRUE" if val else "FALSE", 0)
    if isinstance(val, int):
        num_txt = str(val)
        if len(num_txt) >= 9:
            redacted, hits = _redact_inline_phi(num_txt)
            return (redacted, len(hits))
        return (num_txt, 0)
    if isinstance(val, float):
        if not math.isfinite(val):
            return ("", 0)
        if abs(val - round(val)) < 1e-6:
            num_txt = str(int(round(val)))
        else:
            num_txt = f"{val:.2f}".rstrip("0").rstrip(".")
        if len(num_txt) >= 9:
            redacted, hits = _redact_inline_phi(num_txt)
            return (redacted, len(hits))
        return (num_txt, 0)
    txt = nfc_name(str(val)).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not txt:
        return ("", 0)
    redacted, hits = _redact_inline_phi(txt)
    return (redacted, len(hits))


def _sanitize_text_block(raw_text: str) -> tuple[str, int]:
    norm = nfc_name(raw_text or "").replace("\r\n", "\n").replace("\r", "\n")
    # Also mask explicit inline password assignments
    norm = re.sub(r"(비밀번호\s*[:：]\s*)\S+", r"\1[보안 항목 가림]", norm)
    norm = re.sub(r"(패스워드\s*[:：]\s*)\S+", r"\1[보안 항목 가림]", norm, flags=re.IGNORECASE)
    redacted, hits = _redact_inline_phi(norm)
    return (redacted, len(hits))


def parse_xlsx_bytes_to_workbook(raw_bytes: bytes, *, allow_vba_ignore: bool = False) -> tuple[dict[str, Any], int]:
    """Extract all worksheets, exact coordinates, merged cells, visual styles, number formats, and live formulas."""
    _validate_office_zip(raw_bytes, allow_vba_ignore=allow_vba_ignore)
    import openpyxl  # type: ignore

    wb_f = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=False, data_only=False, keep_vba=False)
    wb_v = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=False, data_only=True, keep_vba=False)
    sheets_out: list[dict[str, Any]] = []
    redaction_count = 0
    strong_borders = {"medium", "thick", "double"}

    for ws_f, ws_v in zip(wb_f.worksheets, wb_v.worksheets, strict=False):
        cells_f: dict[tuple[int, int], Any] = getattr(ws_f, "_cells", {})
        cells_v: dict[tuple[int, int], Any] = getattr(ws_v, "_cells", {})

        max_r = 1
        max_c = 1
        for (r1, c1), cell_obj in cells_f.items():
            if r1 > MAX_SHEET_ROWS or c1 > MAX_SHEET_COLS:
                continue
            has_val = cell_obj.value is not None and str(cell_obj.value).strip() != ""
            has_fill = _classify_fill_token(_resolve_openpyxl_fill_rgb(getattr(cell_obj, "fill", None))) != ""
            if has_val or has_fill:
                if r1 > max_r:
                    max_r = r1
                if c1 > max_c:
                    max_c = c1

        merges_out: list[list[int]] = []
        for rng in ws_f.merged_cells.ranges:
            if rng.min_row > MAX_SHEET_ROWS or rng.min_col > MAX_SHEET_COLS:
                continue
            mr_end = min(int(rng.max_row), MAX_SHEET_ROWS)
            mc_end = min(int(rng.max_col), MAX_SHEET_COLS)
            rs = mr_end - int(rng.min_row) + 1
            cs = mc_end - int(rng.min_col) + 1
            if rs > 1 or cs > 1:
                merges_out.append([int(rng.min_row) - 1, int(rng.min_col) - 1, rs, cs])
                if mr_end > max_r:
                    max_r = mr_end
                if mc_end > max_c:
                    max_c = mc_end

        max_c = min(max(max_c, 4), MAX_SHEET_COLS)
        max_r = min(max(max_r, 4), MAX_SHEET_ROWS)

        norm_rows: list[list[str]] = [["" for _ in range(max_c)] for _ in range(max_r)]
        formulas_map: dict[str, str] = {}
        raw_nums_map: dict[str, float] = {}
        styles_map: dict[str, str] = {}
        num_fmts_map: dict[str, str] = {}

        for (r1, c1), cf in cells_f.items():
            if r1 < 1 or r1 > max_r or c1 < 1 or c1 > max_c:
                continue
            r0 = r1 - 1
            c0 = c1 - 1
            coord_key = f"{r0},{c0}"

            cv = cells_v.get((r1, c1))
            raw_f = cf.value
            raw_v = cv.value if cv is not None else None

            fmt_tok = _classify_num_fmt(str(getattr(cf, "number_format", "") or ""))
            if fmt_tok:
                num_fmts_map[coord_key] = fmt_tok

            is_formula = isinstance(raw_f, str) and raw_f.strip().startswith("=")
            effective_val = raw_v if is_formula else raw_f

            if is_formula:
                f_expr = nfc_name(raw_f.strip())
                if _is_safe_excel_formula(f_expr):
                    f_clean, f_hits = _redact_inline_phi(f_expr)
                    redaction_count += len(f_hits)
                    formulas_map[coord_key] = f_clean

            is_num_cell = False
            if isinstance(effective_val, (int, float)) and not isinstance(effective_val, bool):
                fnum = float(effective_val)
                if math.isfinite(fnum):
                    is_num_cell = True
                    if abs(fnum) < 1e12:
                        raw_nums_map[coord_key] = round(fnum, 8)
                    norm_rows[r0][c0] = _format_excel_number(fnum, fmt_tok)
            elif effective_val is not None:
                c_str, r_hits = _clean_cell_value(effective_val)
                redaction_count += r_hits
                norm_rows[r0][c0] = c_str

            # Collect visual styling tokens (pure CSS class mapping — zero inline style)
            st_tokens: list[str] = []
            font_obj = getattr(cf, "font", None)
            if font_obj is not None:
                if getattr(font_obj, "bold", False):
                    st_tokens.append("b")
                if getattr(font_obj, "italic", False):
                    st_tokens.append("i")

            align_obj = getattr(cf, "alignment", None)
            h_align = str(getattr(align_obj, "horizontal", "") or "").lower() if align_obj is not None else ""
            if h_align == "center":
                st_tokens.append("ac")
            elif h_align == "right" or (not h_align and is_num_cell):
                st_tokens.append("ar")
            elif h_align == "left":
                st_tokens.append("al")

            fill_tok = _classify_fill_token(_resolve_openpyxl_fill_rgb(getattr(cf, "fill", None)))
            if fill_tok:
                st_tokens.append(fill_tok)

            bdr = getattr(cf, "border", None)
            if bdr is not None:
                top_s = getattr(getattr(bdr, "top", None), "style", None)
                bot_s = getattr(getattr(bdr, "bottom", None), "style", None)
                left_s = getattr(getattr(bdr, "left", None), "style", None)
                right_s = getattr(getattr(bdr, "right", None), "style", None)
                if top_s in strong_borders:
                    st_tokens.append("bt")
                if bot_s in strong_borders:
                    st_tokens.append("bb")
                if top_s and bot_s and left_s and right_s:
                    st_tokens.append("box")

            if st_tokens:
                styles_map[coord_key] = " ".join(st_tokens)

        sheet_payload: dict[str, Any] = {
            "name": nfc_name(str(ws_f.title or f"Sheet{len(sheets_out) + 1}"))[:31],
            "rows": norm_rows,
        }
        if merges_out:
            sheet_payload["merges"] = merges_out
        if formulas_map:
            sheet_payload["formulas"] = formulas_map
        if raw_nums_map:
            sheet_payload["raw_nums"] = raw_nums_map
        if styles_map:
            sheet_payload["styles"] = styles_map
        if num_fmts_map:
            sheet_payload["num_fmts"] = num_fmts_map
        sheets_out.append(sheet_payload)

    if not sheets_out:
        sheets_out.append({"name": "Sheet1", "rows": [["" for _ in range(5)] for _ in range(8)]})

    return ({"sheets": sheets_out}, redaction_count)


def parse_csv_bytes_to_workbook(filename: str, raw_bytes: bytes) -> tuple[dict[str, Any], int]:
    """Parse UTF-8/CP949 CSV or TSV bytes into a single-sheet editable workbook object."""
    decoded = ""
    for enc in ("utf-8-sig", "utf-8", "cp949"):
        try:
            decoded = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not decoded:
        decoded = raw_bytes.decode("utf-8", errors="replace")

    delim = "\t" if Path(filename).suffix.lower() == ".tsv" else ","
    reader = csv.reader(io.StringIO(decoded), delimiter=delim)
    rows: list[list[str]] = []
    max_cols = 0
    redactions = 0
    for idx, r in enumerate(reader):
        if idx >= MAX_SHEET_ROWS:
            break
        cleaned: list[str] = []
        for c in r[:MAX_SHEET_COLS]:
            s, hits = _clean_cell_value(c)
            redactions += hits
            cleaned.append(s)
        if any(cleaned):
            max_cols = max(max_cols, len(cleaned))
            rows.append(cleaned)

    col_n = max(max_cols, 4)
    padded = [r + [""] * (col_n - len(r)) for r in rows] if rows else [["" for _ in range(col_n)] for _ in range(5)]
    sheet_name = nfc_name(Path(filename).stem)[:31] or "Sheet1"
    return ({"sheets": [{"name": sheet_name, "rows": padded}]}, redactions)


def parse_docx_bytes_to_document(raw_bytes: bytes) -> tuple[dict[str, Any], int]:
    """Convert Word .docx paragraphs, headings, and embedded tables into clean editable Markdown."""
    _validate_office_zip(raw_bytes)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    body_el = root.find("w:body", ns)
    blocks: list[str] = []
    if body_el is not None:
        for idx, child in enumerate(list(body_el)):
            tag = child.tag.split("}")[-1]
            if tag == "p":
                txt = "".join(t.text or "" for t in child.findall(".//w:t", ns)).strip()
                if not txt:
                    continue
                pstyle_el = child.find("./w:pPr/w:pStyle", ns)
                pstyle = (pstyle_el.attrib.get(f"{{{ns['w']}}}val", "") if pstyle_el is not None else "").lower()
                has_num = child.find("./w:pPr/w:numPr", ns) is not None
                if "heading1" in pstyle or (idx == 0 and len(txt) < 48):
                    blocks.append(f"## {txt}")
                elif "heading2" in pstyle or re.match(r"^\d+\.\s+\S", txt):
                    blocks.append(f"## {txt}")
                elif "heading3" in pstyle:
                    blocks.append(f"### {txt}")
                elif has_num:
                    blocks.append(f"- {txt}")
                else:
                    blocks.append(txt)
            elif tag == "tbl":
                t_rows: list[list[str]] = []
                for tr in child.findall("./w:tr", ns):
                    cells: list[str] = []
                    for tc in tr.findall("./w:tc", ns):
                        p_txts = [
                            "".join(t.text or "" for t in p.findall(".//w:t", ns)).strip()
                            for p in tc.findall(".//w:p", ns)
                        ]
                        cells.append(" / ".join(x for x in p_txts if x).replace("|", "·"))
                    if any(cells):
                        t_rows.append(cells)
                if t_rows:
                    col_n = max(len(r) for r in t_rows)
                    hdr = t_rows[0] + [""] * (col_n - len(t_rows[0]))
                    md_tbl = [
                        "| " + " | ".join(hdr) + " |",
                        "| " + " | ".join("---" for _ in range(col_n)) + " |",
                    ]
                    for r in t_rows[1:]:
                        padded = r + [""] * (col_n - len(r))
                        md_tbl.append("| " + " | ".join(padded) + " |")
                    blocks.append("\n".join(md_tbl))

    clean_md, redactions = _sanitize_text_block("\n\n".join(blocks))
    return ({"body": clean_md}, redactions)


def parse_pptx_bytes_to_presentation(raw_bytes: bytes) -> tuple[dict[str, Any], int]:
    """Extract slide titles, text blocks, tables, and speaker notes from a .pptx deck using stdlib XML."""
    _validate_office_zip(raw_bytes)
    ns = {
        "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
        "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    }
    slides_out: list[dict[str, Any]] = []
    redactions = 0

    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        names = set(zf.namelist())
        slide_files = sorted(
            (n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
            key=lambda s: int(re.search(r"(\d+)\.xml$", s).group(1)),  # type: ignore[union-attr]
        )
        for s_idx, s_path in enumerate(slide_files, start=1):
            s_num = int(re.search(r"(\d+)\.xml$", s_path).group(1))  # type: ignore[union-attr]
            s_root = ET.fromstring(zf.read(s_path))
            title_txt = ""
            lines: list[str] = []

            for sp in s_root.findall(".//p:sp", ns):
                ph = sp.find("./p:nvSpPr/p:nvPr/p:ph", ns)
                ph_type = ph.attrib.get("type", "") if ph is not None else ""
                paras: list[str] = []
                for p_el in sp.findall(".//a:p", ns):
                    pt = "".join(t.text or "" for t in p_el.findall(".//a:t", ns)).strip()
                    if pt:
                        paras.append(pt)
                if not paras:
                    continue
                if ph_type in ("title", "ctrTitle") and not title_txt:
                    title_txt = " ".join(paras)
                else:
                    for p_line in paras:
                        lines.append(f"- {p_line}" if not p_line.startswith(("-", "•")) else p_line)

            for tbl in s_root.findall(".//a:tbl", ns):
                t_rows: list[list[str]] = []
                for tr in tbl.findall("./a:tr", ns):
                    c_list: list[str] = []
                    for tc in tr.findall("./a:tc", ns):
                        ct = " ".join(
                            "".join(t.text or "" for t in p_el.findall(".//a:t", ns)).strip()
                            for p_el in tc.findall(".//a:p", ns)
                        ).strip()
                        c_list.append(ct.replace("|", "·"))
                    if any(c_list):
                        t_rows.append(c_list)
                if t_rows:
                    col_n = max(len(r) for r in t_rows)
                    hdr = t_rows[0] + [""] * (col_n - len(t_rows[0]))
                    lines.append("")
                    lines.append("| " + " | ".join(hdr) + " |")
                    lines.append("| " + " | ".join("---" for _ in range(col_n)) + " |")
                    for r in t_rows[1:]:
                        padded = r + [""] * (col_n - len(r))
                        lines.append("| " + " | ".join(padded) + " |")

            note_path = f"ppt/notesSlides/notesSlide{s_num}.xml"
            note_txt = ""
            if note_path in names:
                n_root = ET.fromstring(zf.read(note_path))
                n_paras = [
                    "".join(t.text or "" for t in p_el.findall(".//a:t", ns)).strip()
                    for p_el in n_root.findall(".//a:p", ns)
                ]
                note_txt = "\n".join(x for x in n_paras if x and not x.isdigit())

            if not title_txt and lines:
                first_clean = lines[0].lstrip("-• ").strip()
                if len(first_clean) <= 60:
                    title_txt = first_clean
            clean_title, h1 = _sanitize_text_block(title_txt or f"Slide {s_idx}")
            clean_body, h2 = _sanitize_text_block("\n".join(lines))
            clean_notes, h3 = _sanitize_text_block(note_txt)
            redactions += h1 + h2 + h3
            slides_out.append(
                {
                    "slide_no": s_idx,
                    "title": clean_title.strip(),
                    "body": clean_body.strip(),
                    "notes": clean_notes.strip(),
                }
            )

    if not slides_out:
        slides_out.append({"slide_no": 1, "title": "Slide 1", "body": "", "notes": ""})
    return ({"slides": slides_out}, redactions)


_OLE_NOISE_TOKENS = frozenset(
    {
        "root entry",
        "worddocument",
        "summaryinformation",
        "documentsummaryinformation",
        "compobj",
        "microsoft word",
        "msworddoc",
        "1table",
        "0table",
        "normal.dotm",
        "normal.dot",
    }
)


def extract_legacy_binary_preview(ext: str, raw_bytes: bytes) -> tuple[dict[str, Any], int]:
    """Safely extract readable text/metadata previews from .vsdx, .doc, and .svg without executing macros or scripts."""
    clean_ext = ext.lower().strip()
    preview_txt = ""
    guide = ""
    redactions = 0

    if clean_ext == ".vsdx":
        guide = "Visio(.vsdx) 다이어그램 도형 텍스트 추출본입니다. 인앱 편집이 필요하면 .md 사본으로 변환하세요."
        try:
            _validate_office_zip(raw_bytes, allow_vba_ignore=True)
            pages_out: list[str] = []
            with zipfile.ZipFile(io.BytesIO(raw_bytes), mode="r") as zf:
                page_names = sorted(
                    nm for nm in zf.namelist()
                    if re.match(r"^visio/pages/page\d+\.xml$", nm, re.IGNORECASE)
                )
                for p_idx, p_name in enumerate(page_names[:20], start=1):
                    root = ET.fromstring(zf.read(p_name))
                    seen_lbls: list[str] = []
                    seen_set: set[str] = set()
                    for elem in root.iter():
                        if elem.tag.rsplit("}", 1)[-1] == "Text":
                            txt = " ".join("".join(elem.itertext()).split()).strip()
                            if txt and txt not in seen_set:
                                seen_set.add(txt)
                                seen_lbls.append(txt)
                    if seen_lbls:
                        pages_out.append(f"[Page {p_idx}]\n" + "\n".join(f"- {lbl}" for lbl in seen_lbls[:80]))
            raw_preview = "\n\n".join(pages_out)
            preview_txt, redactions = _sanitize_text_block(raw_preview[:6000])
        except (zipfile.BadZipFile, ValueError, KeyError, ET.ParseError, OSError):
            preview_txt = ""
    elif clean_ext == ".doc":
        guide = "구형 Word(.doc) 바이너리에서 본문 텍스트를 추출했습니다. 인앱 편집이 필요하면 .md 사본으로 변환하세요."
        runs: list[str] = []
        seen_runs: set[str] = set()
        for offset in (0, 1):
            decoded_u16 = raw_bytes[offset:].decode("utf-16-le", errors="ignore")
            for m in re.finditer(r"[가-힣ㄱ-ㅎㅏ-ㅣA-Za-z0-9 .,()/_:;%~+\-\[\]\t\r\n]{6,}", decoded_u16):
                seg = " ".join(m.group(0).split()).strip()
                low_seg = seg.lower()
                if len(seg) < 6 or any(ns in low_seg for ns in _OLE_NOISE_TOKENS):
                    continue
                if re.search(r"[가-힣A-Za-z0-9]{2,}", seg) and seg not in seen_runs:
                    seen_runs.add(seg)
                    runs.append(seg)
        if not runs:
            decoded_cp = raw_bytes.decode("cp949", errors="ignore")
            for m in re.finditer(r"[가-힣A-Za-z0-9 .,()/_:;%~+\-]{8,}", decoded_cp):
                seg = " ".join(m.group(0).split()).strip()
                low_seg = seg.lower()
                if any(ns in low_seg for ns in _OLE_NOISE_TOKENS):
                    continue
                if seg not in seen_runs:
                    seen_runs.add(seg)
                    runs.append(seg)
        preview_txt, redactions = _sanitize_text_block("\n".join(runs)[:6000])
    elif clean_ext == ".svg":
        guide = "SVG 벡터 그래픽 메타데이터·라벨 추출본입니다 (보안 정책상 인라인 스크립트 실행 차단)."
        try:
            head_txt = raw_bytes[:1048576].decode("utf-8", errors="replace")
            if "<!entity" not in head_txt.lower():
                root = ET.fromstring(head_txt)
                meta_parts: list[str] = []
                vb = root.attrib.get("viewBox") or ""
                w_attr = root.attrib.get("width") or ""
                h_attr = root.attrib.get("height") or ""
                if vb or w_attr or h_attr:
                    meta_parts.append(f"규격: width={w_attr or '-'}, height={h_attr or '-'}, viewBox={vb or '-'}")
                labels: list[str] = []
                seen_s: set[str] = set()
                for elem in root.iter():
                    tag_local = elem.tag.rsplit("}", 1)[-1].lower()
                    if tag_local in ("title", "desc", "text", "tspan"):
                        t = " ".join("".join(elem.itertext()).split()).strip()
                        if t and t not in seen_s:
                            seen_s.add(t)
                            labels.append(t)
                if labels:
                    meta_parts.append("텍스트 라벨:\n" + "\n".join(f"- {x}" for x in labels[:60]))
                preview_txt, redactions = _sanitize_text_block("\n\n".join(meta_parts)[:6000])
        except (ET.ParseError, ValueError):
            preview_txt = ""

    return (
        {
            "ext": clean_ext,
            "pages": 0,
            "size_bytes": len(raw_bytes),
            "preview_text": preview_txt.strip(),
            "conversion_guide": guide,
        },
        redactions,
    )


def sanitize_and_validate_node_content(node_kind: str, raw_content: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Normalize, redact inline PHI, and run fail-closed PHI verification on workbook/document/presentation JSON."""
    redactions = 0
    if node_kind == "workbook":
        raw_sheets = raw_content.get("sheets")
        if not isinstance(raw_sheets, list) or not raw_sheets:
            raise ValueError("invalid_workbook_sheets")
        clean_sheets: list[dict[str, Any]] = []
        for idx, sh in enumerate(raw_sheets[:40]):
            if not isinstance(sh, dict):
                continue
            s_name_raw = re.sub(r"[\[\]:*?/\\]", "_", nfc_name(str(sh.get("name") or f"Sheet{idx + 1}")).strip())[:31] or f"Sheet{idx + 1}"
            s_name, s_hits = _redact_inline_phi(s_name_raw)
            redactions += len(s_hits)
            raw_rows = sh.get("rows") if isinstance(sh.get("rows"), list) else []
            max_c = 1
            cleaned_rows: list[list[str]] = []
            for r in raw_rows[:MAX_SHEET_ROWS]:
                if not isinstance(r, list):
                    continue
                cr: list[str] = []
                for c in r[:MAX_SHEET_COLS]:
                    s_val, hits = _clean_cell_value(c)
                    redactions += hits
                    cr.append(s_val)
                if len(cr) > max_c:
                    max_c = len(cr)
                cleaned_rows.append(cr)
            if not cleaned_rows:
                cleaned_rows = [["" for _ in range(4)]]
                max_c = 4
            padded_rows = [r + [""] * (max_c - len(r)) for r in cleaned_rows]
            max_r = len(padded_rows)

            sh_out: dict[str, Any] = {"name": s_name, "rows": padded_rows}

            # Preserve validated merged cell ranges
            if isinstance(sh.get("merges"), list):
                clean_merges: list[list[int]] = []
                for m in sh["merges"][:1500]:
                    if isinstance(m, list) and len(m) == 4:
                        try:
                            mr, mc, mrs, mcs = int(m[0]), int(m[1]), int(m[2]), int(m[3])
                        except (TypeError, ValueError):
                            continue
                        if 0 <= mr < max_r and 0 <= mc < max_c and mrs >= 1 and mcs >= 1 and (mrs > 1 or mcs > 1):
                            clean_merges.append([mr, mc, min(mrs, max_r - mr), min(mcs, max_c - mc)])
                if clean_merges:
                    sh_out["merges"] = clean_merges

            # Preserve validated formulas
            if isinstance(sh.get("formulas"), dict):
                clean_formulas: dict[str, str] = {}
                for k, fv in sh["formulas"].items():
                    if not isinstance(k, str) or not re.fullmatch(r"\d+,\d+", k):
                        continue
                    f_txt = nfc_name(str(fv or "").strip())
                    if _is_safe_excel_formula(f_txt):
                        f_red, f_hits = _redact_inline_phi(f_txt)
                        redactions += len(f_hits)
                        clean_formulas[k] = f_red
                if clean_formulas:
                    sh_out["formulas"] = clean_formulas

            # Preserve validated raw numbers
            if isinstance(sh.get("raw_nums"), dict):
                clean_nums: dict[str, float] = {}
                for k, nv in sh["raw_nums"].items():
                    if not isinstance(k, str) or not re.fullmatch(r"\d+,\d+", k):
                        continue
                    r_idx_str, c_idx_str = k.split(",")
                    r_idx_i, c_idx_i = int(r_idx_str), int(c_idx_str)
                    if 0 <= r_idx_i < max_r and 0 <= c_idx_i < max_c and "[REDACTED_PHI]" in padded_rows[r_idx_i][c_idx_i]:
                        continue
                    try:
                        fn = float(nv)
                    except (TypeError, ValueError):
                        continue
                    if math.isfinite(fn) and abs(fn) < 1e12:
                        clean_nums[k] = round(fn, 8)
                if clean_nums:
                    sh_out["raw_nums"] = clean_nums

            # Preserve allowlisted visual style tokens
            if isinstance(sh.get("styles"), dict):
                clean_styles: dict[str, str] = {}
                for k, sv in sh["styles"].items():
                    if not isinstance(k, str) or not re.fullmatch(r"\d+,\d+", k):
                        continue
                    toks = [t for t in str(sv or "").split() if t in _ALLOWED_STYLE_TOKENS]
                    if toks:
                        clean_styles[k] = " ".join(toks)
                if clean_styles:
                    sh_out["styles"] = clean_styles

            # Preserve allowlisted number formats
            if isinstance(sh.get("num_fmts"), dict):
                clean_fmts: dict[str, str] = {}
                for k, fmt_v in sh["num_fmts"].items():
                    if isinstance(k, str) and re.fullmatch(r"\d+,\d+", k) and str(fmt_v) in _ALLOWED_NUM_FMTS:
                        clean_fmts[k] = str(fmt_v)
                if clean_fmts:
                    sh_out["num_fmts"] = clean_fmts

            # Preserve stepped column widths, row heights, and freeze panes
            if isinstance(sh.get("col_widths"), dict):
                clean_cw: dict[str, int] = {}
                for k, wv in sh["col_widths"].items():
                    if re.fullmatch(r"\d+", str(k)) and 0 <= int(k) < max_c:
                        try:
                            px = max(50, min(560, int(round(float(wv) / 10.0) * 10)))
                            clean_cw[str(int(k))] = px
                        except (TypeError, ValueError):
                            continue
                if clean_cw:
                    sh_out["col_widths"] = clean_cw

            if isinstance(sh.get("row_heights"), dict):
                clean_rh: dict[str, int] = {}
                for k, hv in sh["row_heights"].items():
                    if re.fullmatch(r"\d+", str(k)) and 0 <= int(k) < max_r:
                        try:
                            px = max(28, min(180, int(round(float(hv) / 4.0) * 4)))
                            clean_rh[str(int(k))] = px
                        except (TypeError, ValueError):
                            continue
                if clean_rh:
                    sh_out["row_heights"] = clean_rh

            try:
                fr = max(0, min(int(sh.get("freeze_rows") or 0), 10))
            except (TypeError, ValueError):
                fr = 0
            if fr > 0:
                sh_out["freeze_rows"] = fr

            try:
                fc = max(0, min(int(sh.get("freeze_cols") or 0), 5))
            except (TypeError, ValueError):
                fc = 0
            if fc > 0:
                sh_out["freeze_cols"] = fc

            if isinstance(sh.get("spill_cells"), dict):
                clean_sc: dict[str, str] = {}
                for k, v in list(sh["spill_cells"].items())[:10000]:
                    if isinstance(k, str) and isinstance(v, str) and re.fullmatch(r"\d+,\d+", k) and re.fullmatch(r"\d+,\d+", v):
                        kr, kc = map(int, k.split(","))
                        vr, vc = map(int, v.split(","))
                        if 0 <= kr < max_r and 0 <= kc < max_c and 0 <= vr < max_r and 0 <= vc < max_c:
                            clean_sc[k] = v
                if clean_sc:
                    sh_out["spill_cells"] = clean_sc

            if isinstance(sh.get("spill_ranges"), dict):
                clean_sr: dict[str, list[int]] = {}
                for k, dim in list(sh["spill_ranges"].items())[:2000]:
                    if isinstance(k, str) and re.fullmatch(r"\d+,\d+", k) and isinstance(dim, list) and len(dim) == 2:
                        try:
                            sh_h = max(1, min(int(dim[0]), 2000))
                            sh_w = max(1, min(int(dim[1]), 100))
                        except (TypeError, ValueError):
                            continue
                        clean_sr[k] = [sh_h, sh_w]
                if clean_sr:
                    sh_out["spill_ranges"] = clean_sr

            clean_sheets.append(sh_out)
        if not clean_sheets:
            raise ValueError("empty_workbook_sheets")
        normalized: dict[str, Any] = {"sheets": clean_sheets}
    elif node_kind == "document":
        body_clean, hits = _sanitize_text_block(str(raw_content.get("body") or ""))
        redactions += hits
        normalized = {"body": body_clean}
    elif node_kind == "presentation":
        raw_slides = raw_content.get("slides")
        if not isinstance(raw_slides, list) or not raw_slides:
            raise ValueError("invalid_presentation_slides")
        clean_slides: list[dict[str, Any]] = []
        for idx, sl in enumerate(raw_slides[:200], start=1):
            if not isinstance(sl, dict):
                continue
            t_clean, h1 = _sanitize_text_block(str(sl.get("title") or f"Slide {idx}"))
            b_clean, h2 = _sanitize_text_block(str(sl.get("body") or ""))
            n_clean, h3 = _sanitize_text_block(str(sl.get("notes") or ""))
            redactions += h1 + h2 + h3
            clean_slides.append(
                {
                    "slide_no": idx,
                    "title": t_clean.strip() or f"Slide {idx}",
                    "body": b_clean.strip(),
                    "notes": n_clean.strip(),
                }
            )
        normalized = {"slides": clean_slides}
    elif node_kind in ("pdf", "image", "binary"):
        normalized = {
            "ext": str(raw_content.get("ext") or ""),
            "pages": int(raw_content.get("pages") or 0),
            "size_bytes": int(raw_content.get("size_bytes") or 0),
        }
        if node_kind == "binary":
            p_clean, p_hits = _sanitize_text_block(str(raw_content.get("preview_text") or ""))
            g_clean, g_hits = _sanitize_text_block(str(raw_content.get("conversion_guide") or ""))
            redactions += p_hits + g_hits
            if p_clean.strip():
                normalized["preview_text"] = p_clean.strip()[:6000]
            if g_clean.strip():
                normalized["conversion_guide"] = g_clean.strip()[:260]
    else:
        normalized = {}

    serialized = json.dumps(normalized, ensure_ascii=False)
    phi_hits = scan_text_for_phi(serialized)
    if phi_hits:
        raise ValueError(f"phi_leak_blocked:{phi_hits[0]['kind']}")
    return (normalized, redactions)


def summarize_node_content(node_kind: str, content_obj: dict[str, Any], fallback_summary: str = "") -> str:
    """Produce a scannable content summary showing sheets, dimensions, or headings inside an archived file."""
    if node_kind == "workbook":
        sheets = content_obj.get("sheets") or []
        names = [str(s.get("name") or "") for s in sheets if isinstance(s, dict)]
        total_rows = sum(len(s.get("rows") or []) for s in sheets if isinstance(s, dict))
        shown = " · ".join(names[:4])
        extra = f" 외 {len(names) - 4}개" if len(names) > 4 else ""
        return f"시트 {len(names)}개 ({shown}{extra}) · 총 {total_rows:,}행"
    if node_kind == "presentation":
        slides = content_obj.get("slides") or []
        titles = [str(s.get("title") or "")[:24] for s in slides[:3] if isinstance(s, dict) and s.get("title")]
        preview = " · ".join(titles)
        return f"슬라이드 {len(slides)}장" + (f" ({preview})" if preview else "")
    if node_kind == "document":
        body = str(content_obj.get("body") or "").strip()
        headings = [
            ln.lstrip("# ").strip()[:28]
            for ln in body.splitlines()
            if ln.strip().startswith("#") and ln.lstrip("# ").strip()
        ]
        if headings:
            return "섹션: " + " · ".join(headings[:3])
        first_line = next((ln.strip() for ln in body.splitlines() if ln.strip() and not ln.strip().startswith("[")), "")
        return first_line[:90] or fallback_summary or "편집 가능한 마크다운 문서"
    if node_kind == "pdf":
        pages = int(content_obj.get("pages") or 0)
        sz = int(content_obj.get("size_bytes") or 0)
        kb = max(1, sz // 1024) if sz else 0
        return f"PDF 문서 · {pages}쪽 ({kb:,} KB)" if pages else f"PDF 문서 ({kb:,} KB)"
    if node_kind == "image":
        ext_lbl = str(content_obj.get("ext") or "").lstrip(".").upper() or "IMG"
        sz = int(content_obj.get("size_bytes") or 0)
        kb = max(1, sz // 1024) if sz else 0
        return f"{ext_lbl} 이미지 · {kb:,} KB"
    if node_kind == "binary":
        ext_lbl = str(content_obj.get("ext") or "").lstrip(".").upper() or "FILE"
        sz = int(content_obj.get("size_bytes") or 0)
        kb = max(1, sz // 1024) if sz else 0
        if str(content_obj.get("preview_text") or "").strip():
            return f"원본 파일 ({ext_lbl} · {kb:,} KB · 텍스트 미리보기 추출)"
        return f"원본 파일 ({ext_lbl} · {kb:,} KB)"
    return fallback_summary


def export_workbook_to_xlsx_bytes(content_obj: dict[str, Any]) -> bytes:
    """Generate a real multi-sheet .xlsx binary preserving formulas, merged cells, number formats, and visual styles."""
    serialized = json.dumps(content_obj, ensure_ascii=False)
    phi_hits = scan_text_for_phi(serialized)
    if phi_hits:
        raise ValueError(f"phi_leak_blocked_export:{phi_hits[0]['kind']}")

    import openpyxl  # type: ignore
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side  # type: ignore
    from openpyxl.utils import get_column_letter  # type: ignore

    fill_map = {
        "bg-dark": PatternFill("solid", fgColor="1F3864"),
        "bg-blue": PatternFill("solid", fgColor="D9E2F3"),
        "bg-green": PatternFill("solid", fgColor="E2EFDA"),
        "bg-yellow": PatternFill("solid", fgColor="FFF2CC"),
        "bg-accent": PatternFill("solid", fgColor="FCE4D6"),
        "bg-subtle": PatternFill("solid", fgColor="F2F2F2"),
        "bg-gold": PatternFill("solid", fgColor="FCE9D8"),
    }
    fg_color_map = {
        "fg-accent": "C23A00",
        "fg-blue": "1D4ED8",
        "fg-green": "17694A",
        "fg-danger": "B42318",
        "fg-muted": "666666",
        "fg-white": "FFFFFF",
    }
    num_fmt_excel = {
        "int": "#,##0",
        "dec1": "#,##0.0",
        "dec2": "#,##0.00",
        "pct": "0%",
        "pct1": "0.0%",
        "krw": "₩#,##0",
    }
    thin_side = Side(style="thin", color="D2D2D2")
    med_side = Side(style="medium", color="4F4F4F")
    dbl_side = Side(style="double", color="1A1612")

    wb = openpyxl.Workbook()
    default_ws = wb.active
    sheets = content_obj.get("sheets") or [{"name": "Sheet1", "rows": [[""]]}]
    used_titles: set[str] = set()

    for idx, sh in enumerate(sheets):
        ws = default_ws if idx == 0 else wb.create_sheet()
        base_title = re.sub(r"[\[\]:*?/\\]", "_", str(sh.get("name") or f"Sheet{idx + 1}")).strip()[:28] or f"Sheet{idx + 1}"
        title = base_title
        suffix = 2
        while title.lower() in used_titles:
            title = f"{base_title[:25]}_{suffix}"
            suffix += 1
        used_titles.add(title.lower())
        ws.title = title

        rows = sh.get("rows") or []
        formulas = sh.get("formulas") if isinstance(sh.get("formulas"), dict) else {}
        raw_nums = sh.get("raw_nums") if isinstance(sh.get("raw_nums"), dict) else {}
        styles = sh.get("styles") if isinstance(sh.get("styles"), dict) else {}
        num_fmts = sh.get("num_fmts") if isinstance(sh.get("num_fmts"), dict) else {}
        merges = sh.get("merges") if isinstance(sh.get("merges"), list) else []

        col_widths: dict[int, int] = {}
        for r_i, row in enumerate(rows, start=1):
            r0 = r_i - 1
            for c_i, cell_str in enumerate(row, start=1):
                c0 = c_i - 1
                ckey = f"{r0},{c0}"
                txt = str(cell_str if cell_str is not None else "")
                f_expr = str(formulas.get(ckey) or "").strip()

                val_to_write: Any = txt
                if f_expr and _is_safe_excel_formula(f_expr):
                    val_to_write = f_expr
                elif ckey in raw_nums and isinstance(raw_nums[ckey], (int, float)) and math.isfinite(float(raw_nums[ckey])):
                    fn = float(raw_nums[ckey])
                    val_to_write = int(round(fn)) if abs(fn - round(fn)) < 1e-6 else fn
                elif txt and not (len(txt) > 1 and txt.startswith("0") and not txt.startswith("0.")):
                    clean_num_txt = txt.replace(",", "")
                    if re.fullmatch(r"-?\d+", clean_num_txt):
                        try:
                            val_to_write = int(clean_num_txt)
                        except ValueError:
                            val_to_write = txt
                    elif re.fullmatch(r"-?\d+\.\d+", clean_num_txt):
                        try:
                            val_to_write = float(clean_num_txt)
                        except ValueError:
                            val_to_write = txt
                    elif isinstance(val_to_write, str) and val_to_write.startswith(("=", "+", "@")):
                        val_to_write = "'" + val_to_write

                cell = ws.cell(row=r_i, column=c_i, value=val_to_write)
                st_set = set(str(styles.get(ckey) or "").split())
                is_dark = "bg-dark" in st_set
                fg_hex = "FFFFFF" if is_dark else "1A1612"
                for fg_tok, hex_val in fg_color_map.items():
                    if fg_tok in st_set:
                        fg_hex = hex_val
                        break
                if "b" in st_set or "i" in st_set or is_dark or fg_hex != "1A1612" or (r_i == 1 and not styles):
                    cell.font = Font(
                        bold=("b" in st_set or is_dark or (r_i == 1 and not styles)),
                        italic=("i" in st_set),
                        color=fg_hex,
                    )
                for f_tok, p_fill in fill_map.items():
                    if f_tok in st_set:
                        cell.fill = p_fill
                        break
                if "ac" in st_set:
                    cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=("\n" in txt))
                elif "ar" in st_set:
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                elif "\n" in txt:
                    cell.alignment = Alignment(vertical="center", wrap_text=True)

                if "bd-double" in st_set:
                    cell.border = Border(top=thin_side, bottom=dbl_side)
                elif "bd-outer" in st_set:
                    cell.border = Border(top=med_side, bottom=med_side, left=med_side, right=med_side)
                elif "box" in st_set or "bt" in st_set or "bb" in st_set:
                    cell.border = Border(
                        top=med_side if "bt" in st_set else (thin_side if "box" in st_set else None),
                        bottom=med_side if "bb" in st_set else (thin_side if "box" in st_set else None),
                        left=thin_side if "box" in st_set else None,
                        right=thin_side if "box" in st_set else None,
                    )

                fmt_code = num_fmt_excel.get(str(num_fmts.get(ckey) or ""))
                if fmt_code:
                    cell.number_format = fmt_code

                disp_len = min(max(len(txt.splitlines()[0]) if txt else 4, 8), 46)
                if disp_len > col_widths.get(c_i, 0):
                    col_widths[c_i] = disp_len

        for m in merges:
            if isinstance(m, list) and len(m) == 4:
                mr, mc, mrs, mcs = int(m[0]), int(m[1]), int(m[2]), int(m[3])
                try:
                    ws.merge_cells(start_row=mr + 1, start_column=mc + 1, end_row=mr + mrs, end_column=mc + mcs)
                except Exception:
                    pass

        saved_cw = sh.get("col_widths") if isinstance(sh.get("col_widths"), dict) else {}
        for c_i, w in col_widths.items():
            ws.column_dimensions[get_column_letter(c_i)].width = w + 4
        for c_str, px_val in saved_cw.items():
            try:
                c_idx1 = int(c_str) + 1
                ws.column_dimensions[get_column_letter(c_idx1)].width = max(8, int(px_val) // 7)
            except (TypeError, ValueError):
                continue

        saved_rh = sh.get("row_heights") if isinstance(sh.get("row_heights"), dict) else {}
        for r_str, px_val in saved_rh.items():
            try:
                r_idx1 = int(r_str) + 1
                ws.row_dimensions[r_idx1].height = max(18, int(int(px_val) * 0.75))
            except (TypeError, ValueError):
                continue

        fr_n = int(sh.get("freeze_rows") or 0)
        fc_n = int(sh.get("freeze_cols") or 0)
        if fr_n > 0 or fc_n > 0:
            ws.freeze_panes = f"{get_column_letter(fc_n + 1)}{fr_n + 1}"

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def export_workbook_sheet_to_csv_bytes(content_obj: dict[str, Any], sheet_index: int = 0) -> bytes:
    """Export one sheet of a workbook as UTF-8 BOM CSV bytes."""
    sheets = content_obj.get("sheets") or []
    if not sheets:
        return b"\xef\xbb\xbf"
    safe_idx = max(0, min(int(sheet_index), len(sheets) - 1))
    rows = sheets[safe_idx].get("rows") or []
    buf = io.StringIO()
    writer = csv.writer(buf)
    for r in rows:
        safe_r = [
            ("'" + str(c)) if str(c or "").startswith(("=", "+", "@")) else str(c or "")
            for c in r
        ]
        writer.writerow(safe_r)
    csv_txt = buf.getvalue()
    phi_hits = scan_text_for_phi(csv_txt)
    if phi_hits:
        raise ValueError(f"phi_leak_blocked_export:{phi_hits[0]['kind']}")
    return b"\xef\xbb\xbf" + csv_txt.encode("utf-8")


def export_node_to_markdown_bytes(node: dict[str, Any], content_obj: dict[str, Any]) -> bytes:
    """Export workbook, document, or presentation node to clean Markdown bytes."""
    kind = str(node["node_kind"])
    title = str(node["name"])
    parts = [f"# {title}", ""]
    if kind == "document":
        parts.append(str(content_obj.get("body") or ""))
    elif kind == "presentation":
        for sl in content_obj.get("slides") or []:
            parts.append(f"## Slide {sl.get('slide_no')}: {sl.get('title')}")
            if sl.get("body"):
                parts.append(str(sl["body"]))
            if sl.get("notes"):
                parts.append(f"\n> 발표자 노트: {sl['notes']}")
            parts.append("")
    elif kind == "workbook":
        for sh in content_obj.get("sheets") or []:
            parts.append(f"## 시트: {sh.get('name')}")
            rows = [r for r in (sh.get("rows") or []) if any(str(c).strip() for c in r)]
            if rows:
                col_n = max(len(r) for r in rows)
                hdr = [str(c).replace("\n", " ").replace("|", "·") for c in (rows[0] + [""] * (col_n - len(rows[0])))]
                parts.append("| " + " | ".join(hdr) + " |")
                parts.append("| " + " | ".join("---" for _ in range(col_n)) + " |")
                for r in rows[1:]:
                    padded = [str(c).replace("\n", " ").replace("|", "·") for c in (r + [""] * (col_n - len(r)))]
                    parts.append("| " + " | ".join(padded) + " |")
            parts.append("")
    md_out = "\n".join(parts).strip() + "\n"
    phi_hits = scan_text_for_phi(md_out)
    if phi_hits:
        raise ValueError(f"phi_leak_blocked_export:{phi_hits[0]['kind']}")
    return md_out.encode("utf-8")


def _get_user_dept_code(store: DatabaseStore, user_id: str) -> str:
    with store.connection() as conn:
        row = conn.execute("SELECT dept_code FROM users WHERE user_id = :u", {"u": user_id}).fetchone()
    return str(row["dept_code"] or "").strip() if row is not None else ""


def get_archive_node(store: DatabaseStore, node_id: str, *, include_content: bool = True) -> dict[str, Any] | None:
    cols = (
        "id, parent_id, node_kind, name, summary, owner_user_id, visibility, dept_code, "
        "sensitivity, mime_type, content_json, size_bytes, current_version, is_locked, "
        "lineage_sha256, file_ext, bronze_rel_path, is_trashed, trashed_at, created_at, updated_at"
        if include_content
        else "id, parent_id, node_kind, name, summary, owner_user_id, visibility, dept_code, "
        "sensitivity, mime_type, size_bytes, current_version, is_locked, lineage_sha256, "
        "file_ext, bronze_rel_path, is_trashed, trashed_at, created_at, updated_at"
    )
    sql = "".join(["SELECT ", cols, " FROM archive_nodes WHERE id = :id"])
    with store.connection() as conn:
        row = conn.execute(sql, {"id": node_id.strip()}).fetchone()
    if row is None:
        return None
    out = dict(row)
    if include_content:
        try:
            out["content"] = json.loads(str(out.get("content_json") or "{}"))
        except Exception:
            out["content"] = {}
    return out


def get_node_ancestors(store: DatabaseStore, node_id: str) -> list[dict[str, Any]]:
    """Return root-to-node ancestor chain `[root, ..., node]` (cycle-safe up to 16 levels)."""
    chain: list[dict[str, Any]] = []
    visited: set[str] = set()
    cur_id: str | None = node_id.strip()
    while cur_id and cur_id not in visited and len(chain) < 16:
        visited.add(cur_id)
        node = get_archive_node(store, cur_id, include_content=False)
        if node is None:
            break
        chain.append(node)
        parent = node.get("parent_id")
        cur_id = str(parent) if parent else None
    chain.reverse()
    return chain


def resolve_node_access(
    store: DatabaseStore,
    user: UserPrincipal,
    node_id: str,
    *,
    now_iso: str | None = None,
) -> str:
    """Return effective Google Drive-style access level: `'owner'`, `'editor'`, `'viewer'`, or `''` (denied)."""
    if not user.is_active:
        return ""
    chain = get_node_ancestors(store, node_id)
    if not chain:
        return ""
    target = chain[-1]
    sens = str(target.get("sensitivity") or "L3_INTERNAL")
    if sens == Sensitivity.L0_BRONZE_PHI.value:
        return ""
    if sens == Sensitivity.L1_CONFIDENTIAL.value:
        if user.role not in (Role.SUPER_ADMIN, Role.EXECUTIVE) or not user.reauth_fresh:
            return ""

    # Owner check across node or any enclosing folder
    for anc in chain:
        if str(anc.get("owner_user_id")) == user.user_id:
            return "owner"

    ts = now_iso or utc_iso(utc_now())
    user_dept = _get_user_dept_code(store, user.user_id)
    node_ids = [str(n["id"]) for n in chain]
    params: dict[str, Any] = {"now_iso": ts, "uid": user.user_id, "urole": user.role.value, "udept": user_dept}
    ph: list[str] = []
    for idx, nid in enumerate(node_ids):
        k = f"nid_{idx}"
        params[k] = nid
        ph.append(f":{k}")

    best = ""
    with store.connection() as conn:
        perm_sql = "".join(
            [
                "SELECT access_level FROM archive_node_permissions WHERE node_id IN (",
                ", ".join(ph),
                ") AND (expires_at IS NULL OR expires_at = '' OR expires_at > :now_iso) AND (",
                "(subject_type = 'user' AND subject_id = :uid) OR ",
                "(subject_type = 'role' AND subject_id = :urole) OR ",
                "(subject_type = 'dept' AND :udept <> '' AND subject_id = :udept)",
                ")",
            ]
        )
        for prow in conn.execute(perm_sql, params).fetchall():
            lvl = str(prow["access_level"] or "")
            if _ACCESS_RANK.get(lvl, 0) > _ACCESS_RANK.get(best, 0):
                best = lvl

    # Visibility policy on the target node (or nearest non-restricted folder if internal/department)
    vis = str(target.get("visibility") or "restricted")
    if vis == "internal" and user.role in _INTERNAL_ROLES:
        if user.role == Role.SUPER_ADMIN:
            return "owner"
        if _ACCESS_RANK.get("viewer", 0) > _ACCESS_RANK.get(best, 0):
            best = "viewer"
    elif vis == "department" and user.role in _INTERNAL_ROLES:
        target_dept = str(target.get("dept_code") or "")
        if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE) or (target_dept and target_dept == user_dept):
            if _ACCESS_RANK.get("viewer", 0) > _ACCESS_RANK.get(best, 0):
                best = "viewer"

    return best


def resolve_bulk_node_access(
    store: DatabaseStore,
    user: UserPrincipal,
    nodes_by_id: dict[str, dict[str, Any]],
    *,
    now_iso: str | None = None,
) -> dict[str, str]:
    """Resolve effective Google Drive access levels for all loaded nodes in a single DB query."""
    if not user.is_active or not nodes_by_id:
        return {}

    ts = now_iso or utc_iso(utc_now())
    direct_grants: dict[str, str] = {}
    with store.connection() as conn:
        dept_row = conn.execute("SELECT dept_code FROM users WHERE user_id = :u", {"u": user.user_id}).fetchone()
        user_dept = str(dept_row["dept_code"] or "").strip() if dept_row is not None else ""
        perm_sql = (
            "SELECT node_id, access_level FROM archive_node_permissions "
            "WHERE (expires_at IS NULL OR expires_at = '' OR expires_at > :now_iso) AND ("
            "(subject_type = 'user' AND subject_id = :uid) OR "
            "(subject_type = 'role' AND subject_id = :urole) OR "
            "(subject_type = 'dept' AND :udept <> '' AND subject_id = :udept)"
            ")"
        )
        for prow in conn.execute(
            perm_sql,
            {"now_iso": ts, "uid": user.user_id, "urole": user.role.value, "udept": user_dept},
        ).fetchall():
            pnid = str(prow["node_id"])
            lvl = str(prow["access_level"] or "")
            if _ACCESS_RANK.get(lvl, 0) > _ACCESS_RANK.get(direct_grants.get(pnid, ""), 0):
                direct_grants[pnid] = lvl

    out: dict[str, str] = {}
    for nid, target in nodes_by_id.items():
        sens = str(target.get("sensitivity") or "L3_INTERNAL")
        if sens == Sensitivity.L0_BRONZE_PHI.value:
            continue
        if sens == Sensitivity.L1_CONFIDENTIAL.value:
            if user.role not in (Role.SUPER_ADMIN, Role.EXECUTIVE) or not user.reauth_fresh:
                continue

        chain: list[dict[str, Any]] = []
        visited: set[str] = set()
        cur_id: str | None = nid
        while cur_id and cur_id not in visited and len(chain) < 16:
            visited.add(cur_id)
            node = nodes_by_id.get(cur_id)
            if node is None:
                break
            chain.append(node)
            parent = node.get("parent_id")
            cur_id = str(parent) if parent else None
        if not chain:
            continue

        if any(str(anc.get("owner_user_id")) == user.user_id for anc in chain):
            out[nid] = "owner"
            continue

        best = ""
        for anc in chain:
            lvl = direct_grants.get(str(anc["id"]), "")
            if _ACCESS_RANK.get(lvl, 0) > _ACCESS_RANK.get(best, 0):
                best = lvl

        vis = str(target.get("visibility") or "restricted")
        if vis == "internal" and user.role in _INTERNAL_ROLES:
            if user.role == Role.SUPER_ADMIN:
                out[nid] = "owner"
                continue
            if _ACCESS_RANK.get("viewer", 0) > _ACCESS_RANK.get(best, 0):
                best = "viewer"
        elif vis == "department" and user.role in _INTERNAL_ROLES:
            target_dept = str(target.get("dept_code") or "")
            if user.role in (Role.SUPER_ADMIN, Role.EXECUTIVE) or (target_dept and target_dept == user_dept):
                if _ACCESS_RANK.get("viewer", 0) > _ACCESS_RANK.get(best, 0):
                    best = "viewer"

        if best:
            out[nid] = best
    return out


def build_node_search_metadata(
    node_kind: str,
    name: str,
    summary: str,
    content_obj: dict[str, Any],
) -> tuple[str, list[str]]:
    """Build lightweight searchable text (sheet names, top headers, doc excerpt) without scanning full payloads at read time."""
    tokens: list[str] = [nfc_name(name or ""), nfc_name(summary or "")]
    sheet_names: list[str] = []
    if node_kind == "workbook":
        sheets = content_obj.get("sheets") or []
        for sh in sheets[:35]:
            if not isinstance(sh, dict):
                continue
            s_name = nfc_name(str(sh.get("name") or "")).strip()
            if s_name:
                sheet_names.append(s_name)
                tokens.append(s_name)
            rows = sh.get("rows") or []
            picked_rows = 0
            for r in rows[:20]:
                if not isinstance(r, list):
                    continue
                vals = [nfc_name(str(c)).strip()[:60] for c in r[:25] if c is not None and str(c).strip()]
                if vals:
                    tokens.extend(vals)
                    picked_rows += 1
                    if picked_rows >= 6:
                        break
    elif node_kind == "document":
        tokens.append(nfc_name(str(content_obj.get("body") or ""))[:2800])
    elif node_kind == "presentation":
        for sl in (content_obj.get("slides") or [])[:40]:
            if not isinstance(sl, dict):
                continue
            tokens.append(nfc_name(str(sl.get("title") or "")))
            tokens.append(nfc_name(str(sl.get("body") or ""))[:140])
    else:
        ext_txt = str(content_obj.get("ext") or "")
        if ext_txt:
            tokens.append(ext_txt)
        p_txt = nfc_name(str(content_obj.get("preview_text") or "")).strip()
        if p_txt:
            tokens.append(p_txt[:1500])
    joined = re.sub(r"\s+", " ", " ".join(t for t in tokens if t)).strip().lower()
    return joined[:3500], sheet_names


def upsert_node_search_index(
    store: DatabaseStore,
    node_id: str,
    node_kind: str,
    name: str,
    summary: str,
    content_obj: dict[str, Any],
) -> None:
    if node_kind == "folder":
        return
    search_txt, sheet_names = build_node_search_metadata(node_kind, name, summary, content_obj)
    now_str = utc_iso()
    with store.write_connection() as conn:
        conn.execute(
            "INSERT INTO archive_node_search_index (node_id, search_text, sheet_names_json, updated_at) "
            "VALUES (:nid, :stxt, :sjson, :ts) "
            "ON CONFLICT(node_id) DO UPDATE SET "
            "search_text = excluded.search_text, "
            "sheet_names_json = excluded.sheet_names_json, "
            "updated_at = excluded.updated_at",
            {
                "nid": node_id,
                "stxt": search_txt,
                "sjson": json.dumps(sheet_names, ensure_ascii=False),
                "ts": now_str,
            },
        )


def ensure_vault_search_index_backfilled(store: DatabaseStore) -> int:
    """Idempotently populate archive_node_search_index for existing vault files (< 1ms when already indexed)."""
    with store.connection() as conn:
        missing_cnt = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM archive_nodes n "
                "LEFT JOIN archive_node_search_index s ON s.node_id = n.id "
                "WHERE n.node_kind <> 'folder' AND s.node_id IS NULL"
            ).fetchone()["c"]
        )
        if missing_cnt == 0:
            return 0
        missing_rows = conn.execute(
            "SELECT n.id, n.node_kind, n.name, n.summary, n.content_json "
            "FROM archive_nodes n LEFT JOIN archive_node_search_index s ON s.node_id = n.id "
            "WHERE n.node_kind <> 'folder' AND s.node_id IS NULL"
        ).fetchall()

    now_str = utc_iso()
    batch: list[dict[str, Any]] = []
    for r in missing_rows:
        try:
            cobj = json.loads(str(r["content_json"] or "{}"))
        except Exception:
            cobj = {}
        if not isinstance(cobj, dict):
            cobj = {}
        stxt, snames = build_node_search_metadata(str(r["node_kind"]), str(r["name"]), str(r["summary"] or ""), cobj)
        batch.append(
            {
                "nid": str(r["id"]),
                "stxt": stxt,
                "sjson": json.dumps(snames, ensure_ascii=False),
                "ts": now_str,
            }
        )
    if batch:
        with store.write_connection() as conn:
            conn.executemany(
                "INSERT INTO archive_node_search_index (node_id, search_text, sheet_names_json, updated_at) "
                "VALUES (:nid, :stxt, :sjson, :ts) "
                "ON CONFLICT(node_id) DO UPDATE SET "
                "search_text = excluded.search_text, "
                "sheet_names_json = excluded.sheet_names_json, "
                "updated_at = excluded.updated_at",
                batch,
            )
    return len(batch)


def list_accessible_drive_browser(
    store: DatabaseStore,
    user: UserPrincipal,
    *,
    folder_id: str = "",
    query: str = "",
    kind_filter: str = "all",
    visibility_filter: str = "all",
    sort_by: str = "name",
    sort_dir: str = "asc",
    trash_mode: bool = False,
) -> dict[str, Any]:
    """Build full Drive folder tree, active folder breadcrumbs, trash list, and permission-filtered children list."""
    ensure_vault_search_index_backfilled(store)
    sql = (
        "SELECT id, parent_id, node_kind, name, summary, owner_user_id, visibility, dept_code, "
        "sensitivity, mime_type, size_bytes, current_version, is_locked, lineage_sha256, "
        "file_ext, bronze_rel_path, is_trashed, trashed_at, created_at, updated_at "
        "FROM archive_nodes ORDER BY CASE node_kind WHEN 'folder' THEN 0 ELSE 1 END, name ASC"
    )
    with store.connection() as conn:
        all_rows = [dict(r) for r in conn.execute(sql).fetchall()]
        perm_counts = {
            str(r["node_id"]): int(r["cnt"])
            for r in conn.execute(
                "SELECT node_id, COUNT(*) AS cnt FROM archive_node_permissions GROUP BY node_id"
            ).fetchall()
        }
        search_map: dict[str, tuple[str, list[str]]] = {}
        for sr in conn.execute("SELECT node_id, search_text, sheet_names_json FROM archive_node_search_index").fetchall():
            try:
                snames = json.loads(str(sr["sheet_names_json"] or "[]"))
                if not isinstance(snames, list):
                    snames = []
            except Exception:
                snames = []
            search_map[str(sr["node_id"])] = (str(sr["search_text"] or ""), [str(x) for x in snames])
        pinned_set = {
            str(pr["node_id"])
            for pr in conn.execute("SELECT node_id FROM archive_node_pins WHERE user_id = :u", {"u": user.user_id}).fetchall()
        }

    # Pre-check access across all nodes cleanly in a single bulk pass
    now_str = utc_iso(utc_now())
    all_by_id = {str(raw["id"]): raw for raw in all_rows}
    access_map = resolve_bulk_node_access(store, user, all_by_id, now_iso=now_str)
    visible_nodes: dict[str, dict[str, Any]] = {}
    trashed_nodes: dict[str, dict[str, Any]] = {}
    for raw in all_rows:
        nid = str(raw["id"])
        acc = access_map.get(nid, "")
        if not acc:
            continue
        item = dict(raw)
        item["access_level"] = acc
        item["share_count"] = perm_counts.get(nid, 0)
        item["is_pinned"] = nid in pinned_set
        stxt, snames = search_map.get(nid, ("", []))
        item["search_text"] = stxt
        item["sheet_names"] = snames
        if int(item.get("is_trashed") or 0) == 1:
            trashed_nodes[nid] = item
        else:
            visible_nodes[nid] = item

    trashed_items: list[dict[str, Any]] = []
    for tn in trashed_nodes.values():
        t_pid = str(tn.get("parent_id") or "")
        if not t_pid or t_pid not in trashed_nodes:
            trashed_items.append(tn)
    trashed_items.sort(key=lambda x: str(x.get("trashed_at") or x.get("updated_at") or ""), reverse=True)

    # Folder tree structure for the left sidebar
    folders = [n for n in visible_nodes.values() if str(n["node_kind"]) == "folder"]
    children_by_parent: dict[str, list[dict[str, Any]]] = {}
    for f in folders:
        pid = str(f.get("parent_id") or "")
        if pid and pid not in visible_nodes:
            pid = ""
        children_by_parent.setdefault(pid, []).append(f)

    active_folder: dict[str, Any] | None = None
    clean_fid = folder_id.strip()
    if clean_fid:
        if clean_fid not in visible_nodes:
            raise PermissionError("deny:folder_access_denied")
        cand = visible_nodes[clean_fid]
        if str(cand["node_kind"]) == "folder":
            active_folder = cand

    breadcrumbs: list[dict[str, Any]] = []
    if active_folder is not None:
        cur_bc_id: str | None = str(active_folder["id"])
        seen_bc: set[str] = set()
        while cur_bc_id and cur_bc_id in visible_nodes and cur_bc_id not in seen_bc and len(breadcrumbs) < 16:
            seen_bc.add(cur_bc_id)
            bc_node = visible_nodes[cur_bc_id]
            breadcrumbs.append(bc_node)
            p_bc = bc_node.get("parent_id")
            cur_bc_id = str(p_bc) if p_bc else None
        breadcrumbs.reverse()

    q_low = query.strip().lower()
    clean_kind = kind_filter.strip() or "all"
    clean_vis = visibility_filter.strip() or "all"
    has_search_or_filter = bool(q_low) or clean_kind != "all" or clean_vis != "all"

    # Determine subtree IDs if searching inside an active folder
    allowed_subtree: set[str] | None = None
    if active_folder is not None and has_search_or_filter:
        allowed_subtree = {str(active_folder["id"])}
        changed = True
        while changed:
            changed = False
            for n in visible_nodes.values():
                pid = str(n.get("parent_id") or "")
                nid = str(n["id"])
                if pid in allowed_subtree and nid not in allowed_subtree:
                    allowed_subtree.add(nid)
                    changed = True

    items: list[dict[str, Any]] = []
    for n in visible_nodes.values():
        nid = str(n["id"])
        pid = str(n.get("parent_id") or "")
        if pid and pid not in visible_nodes:
            pid = ""

        if has_search_or_filter:
            if allowed_subtree is not None:
                if nid == str(active_folder["id"]) or nid not in allowed_subtree:  # type: ignore[index]
                    continue
            if clean_kind != "all" and str(n["node_kind"]) != clean_kind:
                continue
            if clean_vis != "all" and str(n.get("visibility")) != clean_vis:
                continue
            if q_low:
                hay = f"{n['name']} {n.get('summary', '')} {n['owner_user_id']} {n['node_kind']} {n.get('search_text', '')}".lower()
                if q_low not in hay:
                    continue
                matched_sh = [sn for sn in (n.get("sheet_names") or []) if q_low in sn.lower()][:3]
                if not matched_sh and q_low not in str(n["name"]).lower() and q_low in str(n.get("search_text") or ""):
                    matched_sh = ["시트·본문 일치"]
                n["matched_sheets"] = matched_sh
        else:
            target_pid = str(active_folder["id"]) if active_folder is not None else ""
            if pid != target_pid:
                continue
        items.append(n)

    # Compute recursive file & subfolder counts and folder paths across visible nodes
    direct_files_by_parent: dict[str, list[dict[str, Any]]] = {}
    for v in visible_nodes.values():
        if str(v["node_kind"]) != "folder":
            v_pid = str(v.get("parent_id") or "")
            if v_pid and v_pid not in visible_nodes:
                v_pid = ""
            direct_files_by_parent.setdefault(v_pid, []).append(v)

    rec_file_memo: dict[str, int] = {}

    def _count_rec_files(fid: str, seen: set[str]) -> int:
        if fid in rec_file_memo:
            return rec_file_memo[fid]
        if fid in seen:
            return 0
        next_seen = seen | {fid}
        total = len(direct_files_by_parent.get(fid, []))
        for child_f in children_by_parent.get(fid, []):
            total += _count_rec_files(str(child_f["id"]), next_seen)
        rec_file_memo[fid] = total
        return total

    def _folder_path_str(parent_fid: str) -> str:
        parts: list[str] = []
        cur = parent_fid
        seen_p: set[str] = set()
        while cur and cur in visible_nodes and cur not in seen_p and len(parts) < 12:
            seen_p.add(cur)
            f_obj = visible_nodes[cur]
            parts.append(str(f_obj["name"]))
            cur = str(f_obj.get("parent_id") or "")
        parts.reverse()
        return " / ".join(parts) if parts else "루트 자료함"

    for v in visible_nodes.values():
        vid = str(v["id"])
        if str(v["node_kind"]) == "folder":
            v["recursive_file_count"] = _count_rec_files(vid, set())
            v["direct_subfolder_count"] = len(children_by_parent.get(vid, []))
        else:
            v["folder_path"] = _folder_path_str(str(v.get("parent_id") or ""))

    rev = sort_dir.strip().lower() == "desc"
    if sort_by == "updated_at":
        items.sort(key=lambda x: (0 if x["node_kind"] == "folder" else 1, str(x.get("updated_at") or "")), reverse=rev)
    elif sort_by == "size":
        items.sort(key=lambda x: (0 if x["node_kind"] == "folder" else 1, int(x.get("size_bytes") or 0)), reverse=rev)
    else:
        items.sort(key=lambda x: (0 if x["node_kind"] == "folder" else 1, str(x.get("name") or "").lower()), reverse=rev)

    # Collect nested descendant files when browsing a folder (or root) without search filters
    descendant_files: list[dict[str, Any]] = []
    if not has_search_or_filter:
        direct_item_ids = {str(it["id"]) for it in items}
        if active_folder is None:
            cand_files = [v for v in visible_nodes.values() if str(v["node_kind"]) != "folder" and str(v["id"]) not in direct_item_ids]
        else:
            sub_fids = {str(active_folder["id"])}
            added = True
            while added:
                added = False
                for f in folders:
                    f_pid = str(f.get("parent_id") or "")
                    f_id = str(f["id"])
                    if f_pid in sub_fids and f_id not in sub_fids:
                        sub_fids.add(f_id)
                        added = True
            cand_files = [
                v
                for v in visible_nodes.values()
                if str(v["node_kind"]) != "folder"
                and str(v.get("parent_id") or "") in sub_fids
                and str(v["id"]) not in direct_item_ids
            ]
        cand_files.sort(key=lambda x: (str(x.get("folder_path") or "").lower(), str(x.get("name") or "").lower()))
        descendant_files = cand_files

    flat_tree: list[dict[str, Any]] = []

    def _walk_tree(parent_key: str, depth: int) -> None:
        if depth > 14:
            return
        for f in sorted(children_by_parent.get(parent_key, []), key=lambda x: str(x["name"]).lower()):
            fid = str(f["id"])
            rec_files = int(f.get("recursive_file_count") or 0)
            sub_cnt = len(children_by_parent.get(fid, []))
            badge_cnt = rec_files if rec_files > 0 else sub_cnt
            flat_tree.append(
                {
                    **f,
                    "depth": depth,
                    "child_count": badge_cnt,
                    "recursive_file_count": rec_files,
                    "direct_subfolder_count": sub_cnt,
                }
            )
            _walk_tree(fid, depth + 1)

    _walk_tree("", 0)
    total_visible_files = sum(1 for v in visible_nodes.values() if str(v["node_kind"]) != "folder")
    vault_used_bytes = sum(int(v.get("size_bytes") or 0) for v in visible_nodes.values() if str(v["node_kind"]) != "folder")
    try:
        disk_free_bytes = int(shutil.disk_usage(store.db_path.parent).free)
    except OSError:
        disk_free_bytes = 0
    open_ancestor_ids = {str(a["id"]) for a in breadcrumbs}
    if active_folder is not None:
        open_ancestor_ids.add(str(active_folder["id"]))

    return {
        "active_folder": active_folder,
        "breadcrumbs": breadcrumbs,
        "open_ancestor_ids": open_ancestor_ids,
        "folder_tree": flat_tree,
        "children_by_parent": children_by_parent,
        "items": trashed_items if trash_mode else items,
        "descendant_files": [] if trash_mode else descendant_files,
        "trashed_items": trashed_items,
        "trashed_count": len(trashed_items),
        "trash_mode": trash_mode,
        "total_visible_nodes": len(visible_nodes),
        "total_visible_files": total_visible_files,
        "vault_used_bytes": vault_used_bytes,
        "disk_free_bytes": disk_free_bytes,
        "filters": {
            "folder": clean_fid,
            "q": query.strip(),
            "kind": clean_kind,
            "visibility": clean_vis,
            "sort_by": sort_by if sort_by in ("name", "updated_at", "size") else "name",
            "sort_dir": "desc" if rev else "asc",
        },
    }


def create_drive_folder(
    store: DatabaseStore,
    user: UserPrincipal,
    *,
    name: str,
    parent_id: str = "",
    summary: str = "",
    visibility: str = "restricted",
    dept_code: str = "",
    explicit_id: str = "",
) -> dict[str, Any]:
    """Create a folder inside the hierarchical vault, inheriting parent visibility/access checks."""
    if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
        raise PermissionError("deny:external_role_cannot_create_folder")
    clean_name = nfc_name(name).strip()[:120]
    if not clean_name:
        raise ValueError("missing_folder_name")

    clean_parent = parent_id.strip() or None
    owner_uid = user.user_id
    vis_clean = visibility if visibility in VALID_VISIBILITIES else "restricted"
    dept_clean = dept_code.strip()

    if clean_parent:
        parent_node = get_archive_node(store, clean_parent, include_content=False)
        if parent_node is None or str(parent_node["node_kind"]) != "folder":
            raise KeyError("parent_folder_not_found")
        p_acc = resolve_node_access(store, user, clean_parent)
        if p_acc not in ("owner", "editor"):
            raise PermissionError("deny:parent_editor_required")
        owner_uid = str(parent_node["owner_user_id"])
        if not visibility:
            vis_clean = str(parent_node.get("visibility") or "restricted")
        if not dept_clean:
            dept_clean = str(parent_node.get("dept_code") or "")

    node_id = (
        explicit_id.strip()
        if explicit_id.strip() and re.fullmatch(r"[a-zA-Z0-9_-]{4,64}", explicit_id.strip())
        else f"fld_{uuid.uuid4().hex[:12]}"
    )
    now_str = utc_iso()
    sha = hashlib.sha256(f"{node_id}:{clean_name}".encode("utf-8")).hexdigest()

    with store.write_connection() as conn:
        conn.execute(
            "INSERT INTO archive_nodes ("
            "id, parent_id, node_kind, name, summary, owner_user_id, visibility, dept_code, "
            "sensitivity, mime_type, content_json, size_bytes, current_version, is_locked, "
            "lineage_sha256, created_at, updated_at"
            ") VALUES ("
            ":id, :pid, 'folder', :name, :sum, :owner, :vis, :dept, "
            "'L3_INTERNAL', 'application/vnd.moa.folder', '{}', 0, 1, 0, :sha, :ts, :ts"
            ") ON CONFLICT(id) DO UPDATE SET "
            "parent_id = excluded.parent_id, name = excluded.name, summary = excluded.summary, "
            "visibility = excluded.visibility, dept_code = excluded.dept_code, updated_at = excluded.updated_at",
            {
                "id": node_id,
                "pid": clean_parent,
                "name": clean_name,
                "sum": nfc_name(summary).strip()[:220],
                "owner": owner_uid,
                "vis": vis_clean,
                "dept": dept_clean,
                "sha": sha,
                "ts": now_str,
            },
        )
    store.log_audit(
        user.user_id,
        "drive_folder_create",
        "archive_node",
        node_id,
        "allow:folder_created",
        {"name": clean_name, "parent_id": clean_parent, "visibility": vis_clean},
    )
    created = get_archive_node(store, node_id, include_content=False)
    if created is None:
        raise RuntimeError(f"failed_to_load_created_folder:{node_id}")
    return created


def ingest_drive_file(
    store: DatabaseStore,
    paths: AppPaths,
    user: UserPrincipal,
    *,
    filename: str,
    raw_bytes: bytes,
    parent_id: str = "",
    visibility: str = "",
    dept_code: str = "",
    summary_override: str = "",
    explicit_id: str = "",
    modified_iso: str = "",
) -> dict[str, Any]:
    """Parse an uploaded .xlsx/.csv/.docx/.pptx/.md/.txt file into an editable vault node with v1 original snapshot."""
    if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
        raise PermissionError("deny:external_role_cannot_upload")
    norm_fname = nfc_name(Path(nfc_name(filename)).name).strip() or "untitled.md"
    ext = Path(norm_fname).suffix.lower()

    clean_parent = parent_id.strip() or None
    owner_uid = user.user_id
    vis_clean = visibility if visibility in VALID_VISIBILITIES else "restricted"
    dept_clean = dept_code.strip()

    if clean_parent:
        parent_node = get_archive_node(store, clean_parent, include_content=False)
        if parent_node is None or str(parent_node["node_kind"]) != "folder":
            raise KeyError("parent_folder_not_found")
        p_acc = resolve_node_access(store, user, clean_parent)
        if p_acc not in ("owner", "editor"):
            raise PermissionError("deny:parent_editor_required")
        owner_uid = str(parent_node["owner_user_id"])
        if visibility not in VALID_VISIBILITIES:
            vis_clean = str(parent_node.get("visibility") or "restricted")
        if not dept_clean:
            dept_clean = str(parent_node.get("dept_code") or "")

    if ext in (".xlsx", ".xlsm"):
        try:
            node_kind = "workbook"
            mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            parsed_obj, _ = parse_xlsx_bytes_to_workbook(raw_bytes, allow_vba_ignore=(ext == ".xlsm"))
        except (zipfile.BadZipFile, ValueError, KeyError, ET.ParseError, OSError):
            node_kind = "binary"
            mime = "application/octet-stream"
            parsed_obj, _ = extract_legacy_binary_preview(ext, raw_bytes)
    elif ext in (".csv", ".tsv"):
        node_kind = "workbook"
        mime = "text/csv"
        parsed_obj, _ = parse_csv_bytes_to_workbook(norm_fname, raw_bytes)
    elif ext == ".docx":
        try:
            node_kind = "document"
            mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            parsed_obj, _ = parse_docx_bytes_to_document(raw_bytes)
        except (zipfile.BadZipFile, ValueError, KeyError, ET.ParseError, OSError):
            node_kind = "binary"
            mime = "application/octet-stream"
            parsed_obj = {"ext": ext or "", "pages": 0, "size_bytes": len(raw_bytes)}
    elif ext == ".pptx":
        try:
            node_kind = "presentation"
            mime = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
            parsed_obj, _ = parse_pptx_bytes_to_presentation(raw_bytes)
        except (zipfile.BadZipFile, ValueError, KeyError, ET.ParseError, OSError):
            node_kind = "binary"
            mime = "application/octet-stream"
            parsed_obj = {"ext": ext or "", "pages": 0, "size_bytes": len(raw_bytes)}
    elif ext in (".md", ".markdown", ".txt"):
        node_kind = "document"
        mime = "text/markdown"
        decoded = ""
        for enc in ("utf-8-sig", "utf-8", "cp949"):
            try:
                decoded = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if not decoded:
            decoded = raw_bytes.decode("utf-8", errors="replace")
        parsed_obj = {"body": decoded}
    elif ext == ".pdf":
        node_kind = "pdf"
        mime = "application/pdf"
        page_hits = len(re.findall(rb"/Type\s*/Page\b", raw_bytes))
        parsed_obj = {"ext": ext, "pages": max(1, page_hits), "size_bytes": len(raw_bytes)}
    elif ext in _IMAGE_MIMES:
        node_kind = "image"
        mime = _IMAGE_MIMES[ext]
        parsed_obj = {"ext": ext, "pages": 1, "size_bytes": len(raw_bytes)}
    else:
        node_kind = "binary"
        mime = "application/octet-stream"
        parsed_obj, _ = extract_legacy_binary_preview(ext or "", raw_bytes)

    clean_content, phi_redactions = sanitize_and_validate_node_content(node_kind, parsed_obj)
    content_str = json.dumps(clean_content, ensure_ascii=False)
    file_sha = hashlib.sha256(raw_bytes).hexdigest()

    # Store raw artifact safely inside isolated Bronze vault (with disk free-space guard)
    usage_target = paths.bronze_dir if paths.bronze_dir.exists() else paths.root_dir
    if shutil.disk_usage(usage_target).free < max(256 * 1024 * 1024, len(raw_bytes) * 2):
        raise ValueError("insufficient_disk_space")
    ym = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m")
    safe_base = re.sub(r"[^a-zA-Z0-9._가-힣-]", "_", norm_fname)[:80]
    bronze_rel = f"drive_vault/{ym}/{file_sha[:12]}_{safe_base}"
    b_path = safe_join(paths.bronze_dir, bronze_rel)
    b_path.parent.mkdir(parents=True, exist_ok=True)
    b_path.write_bytes(raw_bytes)

    node_id = (
        explicit_id.strip()
        if explicit_id.strip() and re.fullmatch(r"[a-zA-Z0-9_-]{4,64}", explicit_id.strip())
        else f"fil_{uuid.uuid4().hex[:12]}"
    )
    summary_txt = nfc_name(summary_override).strip()[:220] or summarize_node_content(node_kind, clean_content)
    ts = modified_iso.strip() or utc_iso()
    now_str = utc_iso()
    rev_id = f"rev_{node_id}_v1"

    with store.write_connection() as conn:
        conn.execute(
            "INSERT INTO archive_nodes ("
            "id, parent_id, node_kind, name, summary, owner_user_id, visibility, dept_code, "
            "sensitivity, mime_type, content_json, size_bytes, current_version, is_locked, "
            "lineage_sha256, file_ext, bronze_rel_path, is_trashed, trashed_at, created_at, updated_at"
            ") VALUES ("
            ":id, :pid, :kind, :name, :sum, :owner, :vis, :dept, "
            "'L3_INTERNAL', :mime, :cjson, :sz, 1, 0, :sha, :fext, :brel, 0, NULL, :cts, :uts"
            ") ON CONFLICT(id) DO UPDATE SET "
            "parent_id = excluded.parent_id, name = excluded.name, summary = excluded.summary, "
            "content_json = excluded.content_json, size_bytes = excluded.size_bytes, "
            "lineage_sha256 = excluded.lineage_sha256, file_ext = excluded.file_ext, "
            "bronze_rel_path = excluded.bronze_rel_path, is_trashed = 0, trashed_at = NULL, "
            "updated_at = excluded.updated_at",
            {
                "id": node_id,
                "pid": clean_parent,
                "kind": node_kind,
                "name": norm_fname[:140],
                "sum": summary_txt,
                "owner": owner_uid,
                "vis": vis_clean,
                "dept": dept_clean,
                "mime": mime,
                "cjson": content_str,
                "sz": len(raw_bytes),
                "sha": file_sha,
                "fext": ext,
                "brel": bronze_rel,
                "cts": now_str,
                "uts": ts,
            },
        )
        conn.execute(
            "INSERT OR IGNORE INTO archive_node_revisions ("
            "id, node_id, version_no, is_original, snapshot_json, edited_by, change_note, lineage_sha256, created_at"
            ") VALUES (:rid, :nid, 1, 1, :snap, :actor, '최초 원본 아카이빙 스냅샷 (v1)', :sha, :cts)",
            {
                "rid": rev_id,
                "nid": node_id,
                "snap": content_str,
                "actor": user.user_id,
                "sha": file_sha,
                "cts": now_str,
            },
        )

    store.log_audit(
        user.user_id,
        "drive_file_ingest",
        "archive_node",
        node_id,
        "allow:file_ingested",
        {"name": norm_fname, "node_kind": node_kind, "phi_redactions": phi_redactions},
    )
    upsert_node_search_index(store, node_id, node_kind, norm_fname[:140], summary_txt, clean_content)
    try:
        from apps.market.smart_engine import index_single_node

        index_single_node(store, paths, node_id)
    except Exception:
        pass
    saved = get_archive_node(store, node_id)
    if saved is None:
        raise RuntimeError(f"failed_to_load_saved_node:{node_id}")
    return saved


def save_drive_node_content(
    store: DatabaseStore,
    user: UserPrincipal,
    *,
    node_id: str,
    new_name: str = "",
    new_content: dict[str, Any],
    change_note: str = "",
    base_version: int | None = None,
) -> dict[str, Any]:
    """Save in-app edits to a workbook/document/presentation with automatic revision snapshot and PHI gate."""
    node = get_archive_node(store, node_id, include_content=False)
    if node is None:
        raise KeyError("node_not_found")
    if int(node.get("is_locked") or 0):
        raise PermissionError("deny:node_locked_immutable")
    cur_ver = int(node.get("current_version") or 1)
    if base_version is not None and base_version > 0 and base_version != cur_ver:
        raise ValueError(f"version_conflict:base_{base_version}_current_{cur_ver}")

    acc = resolve_node_access(store, user, node_id)
    if acc not in ("owner", "editor"):
        store.log_audit(user.user_id, "drive_node_save", "archive_node", node_id, "deny:editor_required", {})
        raise PermissionError("deny:editor_required")

    kind = str(node["node_kind"])
    if kind == "folder":
        raise ValueError("cannot_edit_folder_body")

    clean_content, phi_redactions = sanitize_and_validate_node_content(kind, new_content)
    content_str = json.dumps(clean_content, ensure_ascii=False)
    sha = hashlib.sha256(content_str.encode("utf-8")).hexdigest()
    clean_title = nfc_name(new_name).strip()[:140] if new_name.strip() else str(node["name"])
    new_summary = summarize_node_content(kind, clean_content, str(node.get("summary") or ""))
    next_ver = int(node.get("current_version") or 1) + 1
    now_str = utc_iso()
    note_clean = nfc_name(change_note).strip()[:140] or f"인앱 편집 저장 (v{next_ver})"
    rev_id = f"rev_{uuid.uuid4().hex[:12]}"

    with store.write_connection() as conn:
        conn.execute(
            "UPDATE archive_nodes SET "
            "name = :nm, summary = :sum, content_json = :cjson, size_bytes = :sz, "
            "current_version = :ver, lineage_sha256 = :sha, updated_at = :ts "
            "WHERE id = :id",
            {
                "nm": clean_title,
                "sum": new_summary,
                "cjson": content_str,
                "sz": len(content_str.encode("utf-8")),
                "ver": next_ver,
                "sha": sha,
                "ts": now_str,
                "id": node_id,
            },
        )
        conn.execute(
            "INSERT INTO archive_node_revisions ("
            "id, node_id, version_no, is_original, snapshot_json, edited_by, change_note, lineage_sha256, created_at"
            ") VALUES (:rid, :nid, :ver, 0, :snap, :actor, :note, :sha, :ts)",
            {
                "rid": rev_id,
                "nid": node_id,
                "ver": next_ver,
                "snap": content_str,
                "actor": user.user_id,
                "note": note_clean,
                "sha": sha,
                "ts": now_str,
            },
        )

    store.log_audit(
        user.user_id,
        "drive_node_save",
        "archive_node",
        node_id,
        "allow:content_saved",
        {"version_no": next_ver, "phi_redactions": phi_redactions},
    )
    upsert_node_search_index(store, node_id, kind, clean_title, new_summary, clean_content)
    try:
        from apps.core.paths import AppPaths
        from apps.market.smart_engine import index_single_node

        index_single_node(store, AppPaths.from_env(), node_id)
    except Exception:
        pass
    updated = get_archive_node(store, node_id)
    if updated is None:
        raise RuntimeError(f"failed_to_load_updated_node:{node_id}")
    return updated


def list_node_revisions(store: DatabaseStore, node_id: str) -> list[dict[str, Any]]:
    sql = (
        "SELECT id, node_id, version_no, is_original, edited_by, change_note, lineage_sha256, created_at "
        "FROM archive_node_revisions WHERE node_id = :nid ORDER BY version_no DESC"
    )
    with store.connection() as conn:
        rows = conn.execute(sql, {"nid": node_id}).fetchall()
    return [dict(r) for r in rows]


def restore_drive_node_revision(
    store: DatabaseStore,
    user: UserPrincipal,
    *,
    node_id: str,
    revision_id: str,
) -> dict[str, Any]:
    """Restore an archived file to a prior snapshot (including v1 original) while preserving full history."""
    acc = resolve_node_access(store, user, node_id)
    if acc not in ("owner", "editor"):
        raise PermissionError("deny:editor_required")

    with store.connection() as conn:
        rev_row = conn.execute(
            "SELECT id, version_no, is_original, snapshot_json FROM archive_node_revisions "
            "WHERE id = :rid AND node_id = :nid",
            {"rid": revision_id.strip(), "nid": node_id.strip()},
        ).fetchone()
    if rev_row is None:
        raise KeyError("revision_not_found")

    snap_obj = json.loads(str(rev_row["snapshot_json"]))
    lbl = "최초 원본(v1)" if int(rev_row["is_original"] or 0) else f"v{int(rev_row['version_no'])}"
    return save_drive_node_content(
        store,
        user,
        node_id=node_id,
        new_content=snap_obj,
        change_note=f"{lbl} 스냅샷으로 복원",
    )


def clone_drive_node(
    store: DatabaseStore,
    user: UserPrincipal,
    *,
    node_id: str,
    target_parent_id: str = "",
    new_name: str = "",
) -> dict[str, Any]:
    """Create an editable copy of a workbook/document/presentation for safe template adaptation."""
    if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
        raise PermissionError("deny:external_role_cannot_clone")
    src = get_archive_node(store, node_id, include_content=True)
    if src is None or str(src["node_kind"]) == "folder":
        raise KeyError("source_file_not_found")
    acc = resolve_node_access(store, user, node_id)
    if not acc:
        raise PermissionError("deny:read_access_required")

    dest_parent = target_parent_id.strip() if target_parent_id.strip() else str(src.get("parent_id") or "")
    vis = "restricted"
    dept = ""
    owner_uid = user.user_id
    if dest_parent:
        p_acc = resolve_node_access(store, user, dest_parent)
        if p_acc not in ("owner", "editor"):
            dest_parent = ""
        else:
            p_node = get_archive_node(store, dest_parent, include_content=False)
            if p_node:
                vis = str(p_node.get("visibility") or "restricted")
                dept = str(p_node.get("dept_code") or "")
                owner_uid = str(p_node["owner_user_id"])

    src_name = str(src["name"])
    ext = Path(src_name).suffix
    stem = Path(src_name).stem
    clone_title = nfc_name(new_name).strip()[:140] if new_name.strip() else f"{stem} (사본){ext}"
    clone_id = f"fil_{uuid.uuid4().hex[:12]}"
    content_str = str(src["content_json"])
    sha = hashlib.sha256(content_str.encode("utf-8")).hexdigest()
    now_str = utc_iso()

    with store.write_connection() as conn:
        conn.execute(
            "INSERT INTO archive_nodes ("
            "id, parent_id, node_kind, name, summary, owner_user_id, visibility, dept_code, "
            "sensitivity, mime_type, content_json, size_bytes, current_version, is_locked, "
            "lineage_sha256, created_at, updated_at"
            ") VALUES ("
            ":id, :pid, :kind, :name, :sum, :owner, :vis, :dept, "
            ":sens, :mime, :cjson, :sz, 1, 0, :sha, :ts, :ts)",
            {
                "id": clone_id,
                "pid": dest_parent or None,
                "kind": src["node_kind"],
                "name": clone_title,
                "sum": src["summary"],
                "owner": owner_uid,
                "vis": vis,
                "dept": dept,
                "sens": src["sensitivity"],
                "mime": src["mime_type"],
                "cjson": content_str,
                "sz": int(src.get("size_bytes") or 0),
                "sha": sha,
                "ts": now_str,
            },
        )
        conn.execute(
            "INSERT INTO archive_node_revisions ("
            "id, node_id, version_no, is_original, snapshot_json, edited_by, change_note, lineage_sha256, created_at"
            ") VALUES (:rid, :nid, 1, 1, :snap, :actor, :note, :sha, :ts)",
            {
                "rid": f"rev_{clone_id}_v1",
                "nid": clone_id,
                "snap": content_str,
                "actor": user.user_id,
                "note": f"'{src_name}'에서 사본 복제 생성 (v1)",
                "sha": sha,
                "ts": now_str,
            },
        )

    store.log_audit(
        user.user_id,
        "drive_node_clone",
        "archive_node",
        clone_id,
        "allow:cloned",
        {"source_node_id": node_id, "name": clone_title},
    )
    cloned = get_archive_node(store, clone_id)
    if cloned is None:
        raise RuntimeError(f"failed_to_load_cloned_node:{clone_id}")
    return cloned


def list_node_permissions(store: DatabaseStore, node_id: str) -> list[dict[str, Any]]:
    sql = (
        "SELECT node_id, subject_type, subject_id, access_level, granted_by, expires_at, note, created_at "
        "FROM archive_node_permissions WHERE node_id = :nid ORDER BY created_at DESC"
    )
    with store.connection() as conn:
        rows = conn.execute(sql, {"nid": node_id}).fetchall()
    return [dict(r) for r in rows]


def update_node_sharing(
    store: DatabaseStore,
    actor: UserPrincipal,
    *,
    node_id: str,
    visibility: str = "",
    dept_code: str = "",
    subject_type: str = "",
    subject_id: str = "",
    access_level: str = "",
    days: int = 0,
    note: str = "",
    revoke_subject_type: str = "",
    revoke_subject_id: str = "",
) -> None:
    """Manage Google Drive-style visibility and user/dept/role viewer/editor permissions on a folder or file."""
    node = get_archive_node(store, node_id, include_content=False)
    if node is None:
        raise KeyError("node_not_found")
    acc = resolve_node_access(store, actor, node_id)
    if acc != "owner" and actor.role != Role.SUPER_ADMIN:
        store.log_audit(actor.user_id, "drive_share", "archive_node", node_id, "deny:owner_required", {})
        raise PermissionError("deny:owner_required")

    now_dt = utc_now()
    now_str = utc_iso(now_dt)

    with store.write_connection() as conn:
        if visibility in VALID_VISIBILITIES:
            conn.execute(
                "UPDATE archive_nodes SET visibility = :v, dept_code = :d, updated_at = :ts WHERE id = :id",
                {
                    "v": visibility,
                    "d": dept_code.strip() if dept_code.strip() else str(node.get("dept_code") or ""),
                    "ts": now_str,
                    "id": node_id,
                },
            )
        if revoke_subject_type in VALID_SUBJECT_TYPES and revoke_subject_id.strip():
            conn.execute(
                "DELETE FROM archive_node_permissions WHERE node_id = :nid AND subject_type = :st AND subject_id = :sid",
                {"nid": node_id, "st": revoke_subject_type, "sid": revoke_subject_id.strip()},
            )
        if subject_type in VALID_SUBJECT_TYPES and subject_id.strip() and access_level in VALID_ACCESS_LEVELS:
            exp_iso = (
                utc_iso(now_dt + dt.timedelta(days=max(1, min(int(days), 365))))
                if int(days or 0) > 0
                else None
            )
            conn.execute(
                "INSERT INTO archive_node_permissions ("
                "node_id, subject_type, subject_id, access_level, granted_by, expires_at, note, created_at"
                ") VALUES (:nid, :st, :sid, :lvl, :by, :exp, :note, :ts) "
                "ON CONFLICT(node_id, subject_type, subject_id) DO UPDATE SET "
                "access_level = excluded.access_level, granted_by = excluded.granted_by, "
                "expires_at = excluded.expires_at, note = excluded.note, created_at = excluded.created_at",
                {
                    "nid": node_id,
                    "st": subject_type,
                    "sid": subject_id.strip(),
                    "lvl": access_level,
                    "by": actor.user_id,
                    "exp": exp_iso,
                    "note": nfc_name(note).strip()[:140],
                    "ts": now_str,
                },
            )

    store.log_audit(
        actor.user_id,
        "drive_share",
        "archive_node",
        node_id,
        "allow:sharing_updated",
        {
            "visibility": visibility,
            "grant": f"{subject_type}:{subject_id}:{access_level}" if subject_id else "",
            "revoke": f"{revoke_subject_type}:{revoke_subject_id}" if revoke_subject_id else "",
        },
    )


def load_drive_node_raw_bytes(
    store: DatabaseStore,
    paths: AppPaths,
    node_id: str,
) -> tuple[dict[str, Any], bytes]:
    """Load raw archived bytes for PDF/image/binary viewing or original file download."""
    node = get_archive_node(store, node_id, include_content=True)
    if node is None or str(node["node_kind"]) == "folder":
        raise KeyError("node_not_found")
    rel = str(node.get("bronze_rel_path") or "").strip()
    if rel:
        b_path = safe_join(paths.bronze_dir, rel)
        if b_path.is_file():
            return node, b_path.read_bytes()
    sha12 = str(node.get("lineage_sha256") or "")[:12]
    vault_sub = paths.bronze_dir / "drive_vault"
    if sha12 and vault_sub.is_dir():
        for cand in vault_sub.rglob(f"{sha12}_*"):
            if cand.is_file():
                return node, cand.read_bytes()
    kind = str(node["node_kind"])
    content_obj = node.get("content") or {}
    if kind == "workbook":
        return node, export_workbook_to_xlsx_bytes(content_obj)
    return node, export_node_to_markdown_bytes(node, content_obj)


def load_pdf_reader_pages(
    store: DatabaseStore,
    paths: AppPaths,
    node_id: str,
) -> list[dict[str, Any]]:
    """Return PHI-sanitized page texts for in-app PDF reading (mobile & desktop)."""
    with store.connection() as conn:
        rows = conn.execute(
            "SELECT sheet_idx, location_label, excerpt_text FROM archive_smart_blocks "
            "WHERE node_id = ? AND format_kind = 'pdf_page' ORDER BY sheet_idx ASC, block_id ASC",
            (node_id,),
        ).fetchall()
    pages: list[dict[str, Any]] = []
    for r in rows:
        lbl = str(r["location_label"] or "")
        txt = str(r["excerpt_text"] or "").strip()
        if not txt or lbl.startswith("Page 1~"):
            continue
        p_no = int(r["sheet_idx"] or 0) + 1
        pages.append(
            {
                "page_no": p_no,
                "label": lbl or f"Page {p_no}",
                "text": txt,
            }
        )
    if pages:
        return pages

    try:
        node, raw_bytes = load_drive_node_raw_bytes(store, paths, node_id)
        if str(node.get("node_kind") or "") != "pdf" or not raw_bytes:
            return []
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(io.BytesIO(raw_bytes))
        for idx, page in enumerate(reader.pages[:60], start=1):
            raw_txt = page.extract_text() or ""
            clean_txt, _ = _redact_inline_phi(raw_txt)
            clean_txt = re.sub(r"[ \t]+", " ", clean_txt).strip()
            if not clean_txt or scan_text_for_phi(clean_txt):
                continue
            pages.append(
                {
                    "page_no": idx,
                    "label": f"Page {idx}",
                    "text": clean_txt[:2600],
                }
            )
    except Exception:
        return []
    return pages


def create_blank_drive_file(
    store: DatabaseStore,
    paths: AppPaths,
    user: UserPrincipal,
    *,
    kind: str,
    name: str = "",
    parent_id: str = "",
) -> dict[str, Any]:
    """Create a new editable blank workbook (.xlsx), document (.md), or presentation (.pptx) directly in the vault."""
    if user.role in (Role.INVESTOR, Role.EXTERNAL_PARTNER):
        raise PermissionError("deny:external_role_cannot_create")
    clean_kind = kind.strip().lower()
    if clean_kind not in ("workbook", "document", "presentation"):
        raise ValueError(f"invalid_blank_kind:{clean_kind}")

    clean_parent = parent_id.strip() or None
    owner_uid = user.user_id
    vis_clean = "restricted"
    dept_clean = ""
    if clean_parent:
        p_node = get_archive_node(store, clean_parent, include_content=False)
        if p_node is None or str(p_node["node_kind"]) != "folder":
            raise KeyError("parent_folder_not_found")
        if resolve_node_access(store, user, clean_parent) not in ("owner", "editor"):
            raise PermissionError("deny:parent_editor_required")
        owner_uid = str(p_node["owner_user_id"])
        vis_clean = str(p_node.get("visibility") or "restricted")
        dept_clean = str(p_node.get("dept_code") or "")

    raw_name = nfc_name(name).strip()[:140]
    if clean_kind == "workbook":
        fname = raw_name or "새 스프레드시트.xlsx"
        if not fname.lower().endswith(".xlsx"):
            fname += ".xlsx"
        ext = ".xlsx"
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        content_obj: dict[str, Any] = {
            "sheets": [
                {
                    "name": "Sheet1",
                    "rows": [["" for _ in range(8)] for _ in range(20)],
                    "formulas": {},
                    "raw_nums": {},
                    "styles": {},
                    "num_fmts": {},
                    "merges": [],
                }
            ]
        }
    elif clean_kind == "document":
        fname = raw_name or "새 업무 문서.md"
        if not fname.lower().endswith((".md", ".txt")):
            fname += ".md"
        ext = Path(fname).suffix.lower() or ".md"
        mime = "text/markdown"
        content_obj = {"body": "# 새 업무 문서\n\n핵심 내용을 입력하세요.\n"}
    else:
        fname = raw_name or "새 발표자료.pptx"
        if not fname.lower().endswith(".pptx"):
            fname += ".pptx"
        ext = ".pptx"
        mime = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        content_obj = {
            "slides": [
                {
                    "slide_no": 1,
                    "title": "제목을 입력하세요",
                    "body": "- 핵심 내용을 입력하세요",
                    "notes": "",
                }
            ]
        }

    content_str = json.dumps(content_obj, ensure_ascii=False)
    sha = hashlib.sha256(content_str.encode("utf-8")).hexdigest()
    summary_txt = summarize_node_content(clean_kind, content_obj)
    node_id = f"fil_{uuid.uuid4().hex[:12]}"
    now_str = utc_iso()
    rev_id = f"rev_{node_id}_v1"

    with store.write_connection() as conn:
        conn.execute(
            "INSERT INTO archive_nodes ("
            "id, parent_id, node_kind, name, summary, owner_user_id, visibility, dept_code, "
            "sensitivity, mime_type, content_json, size_bytes, current_version, is_locked, "
            "lineage_sha256, file_ext, bronze_rel_path, is_trashed, trashed_at, created_at, updated_at"
            ") VALUES ("
            ":id, :pid, :kind, :name, :sum, :owner, :vis, :dept, "
            "'L3_INTERNAL', :mime, :cjson, :sz, 1, 0, :sha, :fext, '', 0, NULL, :ts, :ts)",
            {
                "id": node_id,
                "pid": clean_parent,
                "kind": clean_kind,
                "name": fname,
                "sum": summary_txt,
                "owner": owner_uid,
                "vis": vis_clean,
                "dept": dept_clean,
                "mime": mime,
                "cjson": content_str,
                "sz": len(content_str.encode("utf-8")),
                "sha": sha,
                "fext": ext,
                "ts": now_str,
            },
        )
        conn.execute(
            "INSERT INTO archive_node_revisions ("
            "id, node_id, version_no, is_original, snapshot_json, edited_by, change_note, lineage_sha256, created_at"
            ") VALUES (:rid, :nid, 1, 1, :snap, :actor, '새 문서 최초 생성 (v1)', :sha, :ts)",
            {
                "rid": rev_id,
                "nid": node_id,
                "snap": content_str,
                "actor": user.user_id,
                "sha": sha,
                "ts": now_str,
            },
        )
    store.log_audit(user.user_id, "drive_file_create", "archive_node", node_id, "allow:created", {"kind": clean_kind, "name": fname})
    upsert_node_search_index(store, node_id, clean_kind, fname, summary_txt, content_obj)
    created = get_archive_node(store, node_id)
    if created is None:
        raise RuntimeError(f"failed_to_load_created_node:{node_id}")
    return created


def rename_drive_node(
    store: DatabaseStore,
    user: UserPrincipal,
    *,
    node_id: str,
    new_name: str,
    new_summary: str | None = None,
) -> dict[str, Any]:
    """Rename a folder or file (preserving original extension when omitted) with editor/owner permission check."""
    node = get_archive_node(store, node_id, include_content=False)
    if node is None:
        raise KeyError("node_not_found")
    if int(node.get("is_locked") or 0):
        raise PermissionError("deny:node_locked_immutable")
    if resolve_node_access(store, user, node_id) not in ("owner", "editor"):
        raise PermissionError("deny:editor_required")

    clean_name = nfc_name(new_name).strip()[:140]
    if not clean_name:
        raise ValueError("missing_name")
    if str(node["node_kind"]) != "folder":
        orig_ext = str(node.get("file_ext") or Path(str(node["name"])).suffix)
        if orig_ext and not clean_name.lower().endswith(orig_ext.lower()):
            clean_name = f"{clean_name}{orig_ext}"[:140]
    clean_sum = nfc_name(new_summary).strip()[:220] if new_summary is not None else str(node.get("summary") or "")
    now_str = utc_iso()

    with store.write_connection() as conn:
        conn.execute(
            "UPDATE archive_nodes SET name = :nm, summary = :sum, updated_at = :ts WHERE id = :id",
            {"nm": clean_name, "sum": clean_sum, "ts": now_str, "id": node_id},
        )
    store.log_audit(user.user_id, "drive_rename", "archive_node", node_id, "allow:renamed", {"name": clean_name})
    if str(node["node_kind"]) != "folder":
        full_n = get_archive_node(store, node_id, include_content=True)
        if full_n is not None:
            upsert_node_search_index(
                store,
                node_id,
                str(full_n["node_kind"]),
                clean_name,
                clean_sum,
                full_n.get("content") or {},
            )
    updated = get_archive_node(store, node_id, include_content=False)
    if updated is None:
        raise RuntimeError(f"failed_to_load_renamed_node:{node_id}")
    return updated


def is_drive_node_pinned(store: DatabaseStore, user_id: str, node_id: str) -> bool:
    with store.connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM archive_node_pins WHERE user_id = :u AND node_id = :n LIMIT 1",
            {"u": user_id, "n": node_id},
        ).fetchone()
    return row is not None


def toggle_drive_node_pin(store: DatabaseStore, user: UserPrincipal, node_id: str, sheet_idx: int = 0) -> bool:
    """Pin or unpin a drive file/folder for the current user after 3D access verification."""
    node = get_archive_node(store, node_id, include_content=False)
    if node is None or int(node.get("is_trashed") or 0) == 1:
        raise KeyError("node_not_found")
    if not resolve_node_access(store, user, node_id):
        raise PermissionError("deny:access_denied")
    with store.write_connection() as conn:
        existing = conn.execute(
            "SELECT 1 FROM archive_node_pins WHERE user_id = :u AND node_id = :n",
            {"u": user.user_id, "n": node_id},
        ).fetchone()
        if existing is not None:
            conn.execute(
                "DELETE FROM archive_node_pins WHERE user_id = :u AND node_id = :n",
                {"u": user.user_id, "n": node_id},
            )
            return False
        conn.execute(
            "INSERT INTO archive_node_pins (user_id, node_id, sheet_idx, created_at) VALUES (:u, :n, :s, :ts)",
            {"u": user.user_id, "n": node_id, "s": max(0, int(sheet_idx)), "ts": utc_iso()},
        )
        return True


def record_drive_node_recent(store: DatabaseStore, user: UserPrincipal, node_id: str, sheet_idx: int = 0) -> None:
    """Record user's recent access on a Drive file for quick resume on Workbench Home."""
    with store.write_connection() as conn:
        conn.execute(
            "INSERT INTO archive_node_recents (user_id, node_id, last_sheet_idx, viewed_at) "
            "VALUES (:u, :n, :s, :ts) "
            "ON CONFLICT(user_id, node_id) DO UPDATE SET "
            "last_sheet_idx = excluded.last_sheet_idx, viewed_at = excluded.viewed_at",
            {"u": user.user_id, "n": node_id, "s": max(0, int(sheet_idx)), "ts": utc_iso()},
        )


def list_pinned_and_recent_drive_nodes(
    store: DatabaseStore,
    user: UserPrincipal,
    *,
    limit: int = 6,
) -> dict[str, list[dict[str, Any]]]:
    """Return user's pinned and recently accessed Drive items filtered by live permissions."""
    with store.connection() as conn:
        pin_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT n.id, n.parent_id, n.node_kind, n.name, n.summary, n.owner_user_id, "
                "n.visibility, n.dept_code, n.sensitivity, n.current_version, n.updated_at, p.created_at AS sort_ts "
                "FROM archive_node_pins p JOIN archive_nodes n ON n.id = p.node_id "
                "WHERE p.user_id = :u AND n.is_trashed = 0 ORDER BY p.created_at DESC LIMIT :lim",
                {"u": user.user_id, "lim": limit * 2},
            ).fetchall()
        ]
        rec_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT n.id, n.parent_id, n.node_kind, n.name, n.summary, n.owner_user_id, "
                "n.visibility, n.dept_code, n.sensitivity, n.current_version, n.updated_at, r.viewed_at AS sort_ts "
                "FROM archive_node_recents r JOIN archive_nodes n ON n.id = r.node_id "
                "WHERE r.user_id = :u AND n.is_trashed = 0 AND n.node_kind <> 'folder' "
                "ORDER BY r.viewed_at DESC LIMIT :lim",
                {"u": user.user_id, "lim": limit * 2},
            ).fetchall()
        ]
        all_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT id, parent_id, node_kind, name, owner_user_id, visibility, dept_code, sensitivity, is_trashed "
                "FROM archive_nodes"
            ).fetchall()
        ]
    nodes_by_id = {str(r["id"]): r for r in all_rows}
    acc_map = resolve_bulk_node_access(store, user, nodes_by_id)
    pinned = [r for r in pin_rows if acc_map.get(str(r["id"]))][:limit]
    recent = [r for r in rec_rows if acc_map.get(str(r["id"]))][:limit]
    return {"pinned": pinned, "recent": recent}


def list_sibling_drive_nodes(
    store: DatabaseStore,
    user: UserPrincipal,
    node: dict[str, Any],
    *,
    limit: int = 80,
) -> list[dict[str, Any]]:
    """List accessible sibling folders and files in the same parent folder for 1-click switching inside the editor."""
    pid = str(node.get("parent_id") or "").strip()
    with store.connection() as conn:
        all_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT id, parent_id, node_kind, name, owner_user_id, visibility, dept_code, sensitivity, is_trashed, current_version "
                "FROM archive_nodes WHERE is_trashed = 0 ORDER BY CASE node_kind WHEN 'folder' THEN 0 ELSE 1 END, name ASC"
            ).fetchall()
        ]
    nodes_by_id = {str(r["id"]): r for r in all_rows}
    acc_map = resolve_bulk_node_access(store, user, nodes_by_id)
    siblings: list[dict[str, Any]] = []
    for r in all_rows:
        if str(r.get("parent_id") or "").strip() != pid:
            continue
        if not acc_map.get(str(r["id"])):
            continue
        siblings.append(r)
        if len(siblings) >= limit:
            break
    return siblings


def build_drive_node_quick_peek(
    store: DatabaseStore,
    user: UserPrincipal,
    node_id: str,
) -> dict[str, Any]:
    """Return lightweight sheet/header/text preview for Quick Peek drawer without opening full editor."""
    node = get_archive_node(store, node_id, include_content=True)
    if node is None or int(node.get("is_trashed") or 0) == 1:
        raise KeyError("node_not_found")
    acc = resolve_node_access(store, user, node_id)
    if not acc:
        raise PermissionError("deny:access_denied")

    kind = str(node["node_kind"])
    content = node.get("content") or {}
    sheet_names: list[str] = []
    preview_rows: list[list[str]] = []
    preview_text = ""

    if kind == "workbook":
        sheets = content.get("sheets") or []
        sheet_names = [str(s.get("name") or f"Sheet{i + 1}") for i, s in enumerate(sheets) if isinstance(s, dict)]
        if sheets and isinstance(sheets[0], dict):
            raw_rows = sheets[0].get("rows") or []
            for r in raw_rows[:18]:
                if isinstance(r, list) and any(str(c).strip() for c in r[:10]):
                    preview_rows.append([str(c or "")[:60] for c in r[:8]])
                    if len(preview_rows) >= 12:
                        break
    elif kind == "document":
        preview_text = str(content.get("body") or "")[:900]
    elif kind == "presentation":
        lines: list[str] = []
        for sl in (content.get("slides") or [])[:6]:
            if isinstance(sl, dict):
                lines.append(f"[Slide {sl.get('slide_no')}] {sl.get('title') or ''}")
                if sl.get("body"):
                    lines.append(str(sl["body"])[:180])
        preview_text = "\n".join(lines)[:900]
    elif kind == "binary":
        preview_text = str(content.get("preview_text") or "")[:900]
    elif kind == "pdf":
        with store.connection() as conn:
            pdf_rows = conn.execute(
                "SELECT location_label, excerpt_text FROM archive_smart_blocks "
                "WHERE node_id = ? AND format_kind = 'pdf_page' ORDER BY sheet_idx ASC, block_id ASC LIMIT 2",
                (node_id,),
            ).fetchall()
        pdf_lines = [
            f"[{r['location_label']}]\n{str(r['excerpt_text'])[:420]}"
            for r in pdf_rows
            if str(r["excerpt_text"] or "").strip() and not str(r["location_label"] or "").startswith("Page 1~")
        ]
        preview_text = "\n\n".join(pdf_lines)[:900]

    return {
        "id": str(node["id"]),
        "name": str(node["name"]),
        "node_kind": kind,
        "summary": str(node.get("summary") or ""),
        "access_level": acc,
        "current_version": int(node.get("current_version") or 1),
        "size_bytes": int(node.get("size_bytes") or 0),
        "updated_at": str(node.get("updated_at") or ""),
        "owner_user_id": str(node.get("owner_user_id") or ""),
        "open_href": f"/market/drive/{node['id']}",
        "raw_href": f"/market/drive/{node['id']}/raw?download=1",
        "sheet_names": sheet_names,
        "preview_rows": preview_rows,
        "preview_text": preview_text,
    }


def _collect_descendant_ids(conn: Any, root_ids: list[str]) -> list[str]:
    found = list(dict.fromkeys(r.strip() for r in root_ids if r.strip()))
    seen = set(found)
    frontier = list(found)
    while frontier:
        ph = ", ".join(f":p{i}" for i in range(len(frontier)))
        params = {f"p{i}": fid for i, fid in enumerate(frontier)}
        sql_desc = "".join(["SELECT id FROM archive_nodes WHERE parent_id IN (", ph, ")"])
        rows = conn.execute(sql_desc, params).fetchall()
        next_batch: list[str] = []
        for r in rows:
            cid = str(r["id"])
            if cid not in seen:
                seen.add(cid)
                found.append(cid)
                next_batch.append(cid)
        frontier = next_batch
    return found


def move_drive_nodes(
    store: DatabaseStore,
    user: UserPrincipal,
    *,
    node_ids: list[str],
    target_parent_id: str,
) -> int:
    """Move files or folders into target_parent_id (or root when empty), blocking cyclic moves into self/descendants."""
    clean_ids = [nid.strip() for nid in node_ids if nid.strip()]
    if not clean_ids:
        raise ValueError("missing_node_ids")
    dest_pid = target_parent_id.strip() or None
    if dest_pid:
        dest_node = get_archive_node(store, dest_pid, include_content=False)
        if dest_node is None or str(dest_node["node_kind"]) != "folder" or int(dest_node.get("is_trashed") or 0) == 1:
            raise KeyError("target_folder_not_found")
        if resolve_node_access(store, user, dest_pid) not in ("owner", "editor"):
            raise PermissionError("deny:target_editor_required")

    for nid in clean_ids:
        node = get_archive_node(store, nid, include_content=False)
        if node is None:
            raise KeyError("node_not_found")
        if resolve_node_access(store, user, nid) not in ("owner", "editor"):
            raise PermissionError("deny:editor_required")
        if dest_pid:
            if dest_pid == nid:
                raise ValueError("cannot_move_into_descendant")
            for anc in get_node_ancestors(store, dest_pid):
                if str(anc["id"]) == nid:
                    raise ValueError("cannot_move_into_descendant")

    now_str = utc_iso()
    with store.write_connection() as conn:
        for nid in clean_ids:
            conn.execute(
                "UPDATE archive_nodes SET parent_id = :pid, updated_at = :ts WHERE id = :id",
                {"pid": dest_pid, "ts": now_str, "id": nid},
            )
    store.log_audit(user.user_id, "drive_move", "archive_node", ",".join(clean_ids[:5]), "allow:moved", {"target_parent_id": dest_pid or "root", "count": len(clean_ids)})
    return len(clean_ids)


def trash_drive_nodes(store: DatabaseStore, user: UserPrincipal, *, node_ids: list[str]) -> int:
    """Soft-delete nodes (and their descendants) into Trash."""
    clean_ids = [nid.strip() for nid in node_ids if nid.strip()]
    if not clean_ids:
        raise ValueError("missing_node_ids")
    for nid in clean_ids:
        node = get_archive_node(store, nid, include_content=False)
        if node is None:
            raise KeyError("node_not_found")
        if int(node.get("is_locked") or 0):
            raise PermissionError("deny:node_locked_immutable")
        if resolve_node_access(store, user, nid) not in ("owner", "editor"):
            raise PermissionError("deny:editor_required")

    now_str = utc_iso()
    with store.write_connection() as conn:
        all_ids = _collect_descendant_ids(conn, clean_ids)
        for tid in all_ids:
            conn.execute(
                "UPDATE archive_nodes SET is_trashed = 1, trashed_at = :ts, updated_at = :ts WHERE id = :id",
                {"ts": now_str, "id": tid},
            )
    store.log_audit(user.user_id, "drive_trash", "archive_node", ",".join(clean_ids[:5]), "allow:trashed", {"count": len(all_ids)})
    return len(all_ids)


def restore_trashed_nodes(store: DatabaseStore, user: UserPrincipal, *, node_ids: list[str]) -> int:
    """Restore soft-deleted nodes (and descendants) from Trash."""
    clean_ids = [nid.strip() for nid in node_ids if nid.strip()]
    if not clean_ids:
        raise ValueError("missing_node_ids")
    roots: list[dict[str, Any]] = []
    for nid in clean_ids:
        node = get_archive_node(store, nid, include_content=False)
        if node is None:
            raise KeyError("node_not_found")
        if resolve_node_access(store, user, nid) not in ("owner", "editor"):
            raise PermissionError("deny:editor_required")
        roots.append(node)

    now_str = utc_iso()
    with store.write_connection() as conn:
        for node in roots:
            pid = str(node.get("parent_id") or "").strip()
            if pid:
                prow = conn.execute("SELECT is_trashed FROM archive_nodes WHERE id = :p", {"p": pid}).fetchone()
                if prow is None or int(prow["is_trashed"] or 0) == 1:
                    conn.execute("UPDATE archive_nodes SET parent_id = NULL WHERE id = :id", {"id": node["id"]})
        all_ids = _collect_descendant_ids(conn, clean_ids)
        for tid in all_ids:
            conn.execute(
                "UPDATE archive_nodes SET is_trashed = 0, trashed_at = NULL, updated_at = :ts WHERE id = :id",
                {"ts": now_str, "id": tid},
            )
    store.log_audit(user.user_id, "drive_restore_trash", "archive_node", ",".join(clean_ids[:5]), "allow:restored", {"count": len(all_ids)})
    return len(all_ids)


def purge_trashed_nodes(
    store: DatabaseStore,
    paths: AppPaths,
    user: UserPrincipal,
    *,
    node_ids: list[str],
) -> int:
    """Permanently delete trashed nodes (owner or SUPER_ADMIN only) and unreferenced Bronze files."""
    clean_ids = [nid.strip() for nid in node_ids if nid.strip()]
    if not clean_ids:
        raise ValueError("missing_node_ids")
    for nid in clean_ids:
        node = get_archive_node(store, nid, include_content=False)
        if node is None:
            raise KeyError("node_not_found")
        if int(node.get("is_locked") or 0):
            raise PermissionError("deny:node_locked_immutable")
        acc = resolve_node_access(store, user, nid)
        if acc != "owner" and user.role != Role.SUPER_ADMIN:
            raise PermissionError("deny:owner_required")

    bronze_rels: list[str] = []
    with store.write_connection() as conn:
        all_ids = _collect_descendant_ids(conn, clean_ids)
        for tid in all_ids:
            row = conn.execute("SELECT bronze_rel_path FROM archive_nodes WHERE id = :id", {"id": tid}).fetchone()
            if row and row["bronze_rel_path"]:
                bronze_rels.append(str(row["bronze_rel_path"]))
        for tid in reversed(all_ids):
            conn.execute("DELETE FROM archive_nodes WHERE id = :id", {"id": tid})
        for rel in set(bronze_rels):
            still_used = conn.execute(
                "SELECT 1 FROM archive_nodes WHERE bronze_rel_path = :r LIMIT 1",
                {"r": rel},
            ).fetchone()
            if still_used is None:
                try:
                    fp = safe_join(paths.bronze_dir, rel)
                    if fp.is_file():
                        fp.unlink()
                except Exception:
                    pass
    store.log_audit(user.user_id, "drive_purge", "archive_node", ",".join(clean_ids[:5]), "allow:purged", {"count": len(all_ids)})
    return len(all_ids)


def convert_binary_node_to_document(
    store: DatabaseStore,
    paths: AppPaths,
    user: UserPrincipal,
    *,
    node_id: str,
) -> dict[str, Any]:
    """Create an editable Markdown document copy from extracted legacy binary preview text."""
    node = get_archive_node(store, node_id, include_content=True)
    if node is None or int(node.get("is_trashed") or 0) == 1:
        raise KeyError("node_not_found")
    if resolve_node_access(store, user, node_id) not in ("owner", "editor"):
        raise PermissionError("deny:editor_required")
    content = node.get("content") or {}
    preview_txt = str(content.get("preview_text") or "").strip()
    if not preview_txt:
        raise ValueError("no_extractable_preview_text")

    stem = Path(str(node["name"])).stem
    md_body = f"# {node['name']} (텍스트 추출 사본)\n\n{preview_txt}\n"
    created = ingest_drive_file(
        store,
        paths,
        user,
        filename=f"{stem}_변환본.md",
        raw_bytes=md_body.encode("utf-8"),
        parent_id=str(node.get("parent_id") or ""),
        visibility=str(node.get("visibility") or "restricted"),
        dept_code=str(node.get("dept_code") or ""),
        summary_override=f"{node['name']}에서 추출한 인앱 편집 사본",
    )
    store.log_audit(user.user_id, "drive_convert_md", "archive_node", node_id, "allow:converted", {"new_id": created["id"]})
    return created


def upgrade_legacy_binary_nodes(store: DatabaseStore, paths: AppPaths) -> dict[str, int]:
    """Upgrade existing .xlsm binary nodes to workbook and enrich .vsdx/.doc/.svg nodes with extracted previews."""
    with store.connection() as conn:
        rows = conn.execute(
            "SELECT id, name, file_ext, bronze_rel_path, summary FROM archive_nodes "
            "WHERE node_kind = 'binary' AND is_trashed = 0"
        ).fetchall()

    upgraded_xlsm = 0
    enriched_previews = 0
    for r in rows:
        nid = str(r["id"])
        name = str(r["name"])
        ext = str(r["file_ext"] or Path(name).suffix).lower()
        rel = str(r["bronze_rel_path"] or "")
        if not rel:
            continue
        try:
            raw_bytes = safe_join(paths.bronze_dir, rel).read_bytes()
        except (OSError, ValueError):
            continue

        now_str = utc_iso()
        if ext == ".xlsm":
            try:
                parsed_obj, _ = parse_xlsx_bytes_to_workbook(raw_bytes, allow_vba_ignore=True)
                clean_obj, _ = sanitize_and_validate_node_content("workbook", parsed_obj)
                new_sum = summarize_node_content("workbook", clean_obj)
                c_json = json.dumps(clean_obj, ensure_ascii=False)
                with store.write_connection() as conn:
                    conn.execute(
                        "UPDATE archive_nodes SET node_kind = 'workbook', "
                        "mime_type = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', "
                        "summary = :sum, content_json = :cj, updated_at = :ts WHERE id = :id",
                        {"sum": new_sum, "cj": c_json, "ts": now_str, "id": nid},
                    )
                    conn.execute(
                        "UPDATE archive_node_revisions SET snapshot_json = :cj WHERE node_id = :id AND version_no = 1",
                        {"cj": c_json, "id": nid},
                    )
                upsert_node_search_index(store, nid, "workbook", name, new_sum, clean_obj)
                upgraded_xlsm += 1
            except Exception:
                pass
        elif ext in (".vsdx", ".doc", ".svg"):
            parsed_obj, _ = extract_legacy_binary_preview(ext, raw_bytes)
            clean_obj, _ = sanitize_and_validate_node_content("binary", parsed_obj)
            if str(clean_obj.get("preview_text") or "").strip():
                new_sum = summarize_node_content("binary", clean_obj)
                c_json = json.dumps(clean_obj, ensure_ascii=False)
                with store.write_connection() as conn:
                    conn.execute(
                        "UPDATE archive_nodes SET summary = :sum, content_json = :cj, updated_at = :ts WHERE id = :id",
                        {"sum": new_sum, "cj": c_json, "ts": now_str, "id": nid},
                    )
                    conn.execute(
                        "UPDATE archive_node_revisions SET snapshot_json = :cj WHERE node_id = :id AND version_no = 1",
                        {"cj": c_json, "id": nid},
                    )
                upsert_node_search_index(store, nid, "binary", name, new_sum, clean_obj)
                enriched_previews += 1

    return {"checked": len(rows), "upgraded_xlsm": upgraded_xlsm, "enriched_previews": enriched_previews}


def ensure_department_shared_folder(
    store: DatabaseStore,
    *,
    dept_code: str,
    dept_name: str,
    owner_user_id: str = "ceo",
) -> dict[str, Any]:
    """Ensure a department-scoped shared folder exists in /market/drive for seamless team onboarding."""
    clean_code = re.sub(r"[^a-z0-9_-]", "", dept_code.strip().lower())
    if not clean_code:
        raise ValueError("invalid_dept_code")
    fld_id = f"fld_dept_{clean_code}"
    fld_name = f"[{dept_name.strip() or clean_code}] 부서 공용 자료함"
    existing = get_archive_node(store, fld_id, include_content=False)
    now_str = utc_iso()
    if existing is not None:
        if int(existing.get("is_trashed") or 0) == 1:
            with store.write_connection() as conn:
                conn.execute(
                    "UPDATE archive_nodes SET is_trashed = 0, trashed_at = NULL, updated_at = :ts WHERE id = :id",
                    {"ts": now_str, "id": fld_id},
                )
        return get_archive_node(store, fld_id, include_content=False) or existing

    sha = hashlib.sha256(f"{fld_id}:{fld_name}".encode("utf-8")).hexdigest()
    with store.write_connection() as conn:
        conn.execute(
            "INSERT INTO archive_nodes ("
            "id, parent_id, node_kind, name, summary, owner_user_id, visibility, dept_code, "
            "sensitivity, mime_type, content_json, size_bytes, current_version, is_locked, "
            "lineage_sha256, created_at, updated_at"
            ") VALUES ("
            ":id, NULL, 'folder', :name, :sum, :owner, 'department', :dept, "
            "'L3_INTERNAL', 'application/vnd.moa.folder', '{}', 0, 1, 0, :sha, :ts, :ts"
            ")",
            {
                "id": fld_id,
                "name": fld_name,
                "sum": f"{dept_name} 구성원 공용 열람·편집 자료함",
                "owner": owner_user_id,
                "dept": clean_code,
                "sha": sha,
                "ts": now_str,
            },
        )
    created = get_archive_node(store, fld_id, include_content=False)
    if created is None:
        raise RuntimeError(f"failed_to_load_dept_folder:{fld_id}")
    return created
