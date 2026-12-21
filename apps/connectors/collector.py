"""Department-scoped zero-duplicate web collector for Notion exports, API trees, and manual imports."""

from __future__ import annotations

import hashlib
import io
import json
import re
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from apps.archive.scanner import ingest_raw_file
from apps.connectors.base import get_cursor, save_cursor
from apps.core.authz import Role, Sensitivity, UserPrincipal
from apps.core.paths import AppPaths, nfc_name
from apps.db.store import DatabaseStore, utc_iso

_DEPT_CODE_RE = re.compile(r"^[a-z0-9_-]{2,32}$")
_HEX32_RE = re.compile(r"([0-9a-fA-F]{32})")
_UUID_DASHED_RE = re.compile(r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})")
_EXPORT_SUFFIX_RE = re.compile(r"^(?P<title>.+?)[\s_]+(?P<hexid>[0-9a-fA-F]{32})$")

DEFAULT_SECURITY_KEYWORDS: tuple[str, ...] = (
    "계정",
    "비밀번호",
    "패스워드",
    "password",
    "passwd",
    "secret",
    "api_key",
    "api key",
    "access_token",
    "private_key",
    "credential",
)

_SKIP_BINARY_EXTS: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".bmp",
        ".ico",
        ".svg",
        ".pdf",
        ".mp4",
        ".mov",
        ".mp3",
        ".wav",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".exe",
        ".dll",
        ".bin",
    }
)

_SUPPORTED_TEXT_EXTS: frozenset[str] = frozenset({".md", ".markdown", ".txt", ".csv"})

DEFAULT_DEPARTMENTS: tuple[dict[str, Any], ...] = (
    {
        "dept_code": "common_hq",
        "dept_name": "전사 공통 (TU게더 허브)",
        "domain": "ops",
        "default_entity_id": None,
        "default_sensitivity": Sensitivity.L3_INTERNAL.value,
        "notion_root_id": "1b57d303520580d69adbf557fcceae51",
        "notion_root_label": "TU게더 허브",
        "exclude_keywords": ["TU 계정"],
    },
    {
        "dept_code": "strategy",
        "dept_name": "전략기획본부",
        "domain": "mso",
        "default_entity_id": None,
        "default_sensitivity": Sensitivity.L3_INTERNAL.value,
        "notion_root_id": "1987d3035205806d9d8dde2a3fb73473",
        "notion_root_label": "전략기획본부",
        "exclude_keywords": ["TU 계정"],
    },
    {
        "dept_code": "brand_mkt",
        "dept_name": "브랜드마케팅본부",
        "domain": "ops",
        "default_entity_id": None,
        "default_sensitivity": Sensitivity.L3_INTERNAL.value,
        "notion_root_id": "1b57d30352058100b795f26aac053b0b",
        "notion_root_label": "브랜드마케팅본부",
        "exclude_keywords": [],
    },
    {
        "dept_code": "visual_brand",
        "dept_name": "비주얼&브랜딩실",
        "domain": "ops",
        "default_entity_id": None,
        "default_sensitivity": Sensitivity.L3_INTERNAL.value,
        "notion_root_id": "1b57d303520581fea6ebdab61bbf86fe",
        "notion_root_label": "비주얼&브랜딩실",
        "exclude_keywords": [],
    },
    {
        "dept_code": "data_team",
        "dept_name": "데이터팀",
        "domain": "mso",
        "default_entity_id": None,
        "default_sensitivity": Sensitivity.L3_INTERNAL.value,
        "notion_root_id": "28e7d303520580ea9b42f375a4d1ae41",
        "notion_root_label": "데이터팀",
        "exclude_keywords": [],
    },
    {
        "dept_code": "ops_support",
        "dept_name": "운영지원실",
        "domain": "ops",
        "default_entity_id": None,
        "default_sensitivity": Sensitivity.L3_INTERNAL.value,
        "notion_root_id": "2067d303520580a0a512d9e48694df66",
        "notion_root_label": "운영지원실",
        "exclude_keywords": [],
    },
    {
        "dept_code": "finance",
        "dept_name": "재무본부",
        "domain": "confidential",
        "default_entity_id": None,
        "default_sensitivity": Sensitivity.L1_CONFIDENTIAL.value,
        "notion_root_id": None,
        "notion_root_label": "재무본부 (L1 대외비)",
        "exclude_keywords": [],
    },
    {
        "dept_code": "hr",
        "dept_name": "인사팀",
        "domain": "confidential",
        "default_entity_id": None,
        "default_sensitivity": Sensitivity.L1_CONFIDENTIAL.value,
        "notion_root_id": None,
        "notion_root_label": "인사팀 (L1 대외비)",
        "exclude_keywords": [],
    },
    {
        "dept_code": "clinical_gangnam",
        "dept_name": "임상·진료 (강남점)",
        "domain": "dental",
        "default_entity_id": "KR_TU_GANGNAM",
        "default_sensitivity": Sensitivity.L2_ENTITY_RESTRICTED.value,
        "notion_root_id": None,
        "notion_root_label": "강남점 진료·상담",
        "exclude_keywords": [],
    },
)


def normalize_notion_id(raw: str | None) -> str | None:
    """Extract canonical 32-char lowercase hex Notion ID from URLs, UUIDs, or filename suffixes."""
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    dashed = _UUID_DASHED_RE.search(text)
    if dashed:
        return dashed.group(1).replace("-", "").lower()
    hex_matches = _HEX32_RE.findall(text)
    if hex_matches:
        return hex_matches[-1].lower()
    return None


def format_notion_uuid(hex32: str) -> str:
    """Format a 32-char hex string into hyphenated UUIDv4 shape for Notion API requests."""
    clean = normalize_notion_id(hex32)
    if not clean or len(clean) != 32:
        raise ValueError(f"invalid_notion_id:{hex32}")
    return f"{clean[:8]}-{clean[8:12]}-{clean[12:16]}-{clean[16:20]}-{clean[20:]}"


def strip_notion_export_suffix(filename: str) -> tuple[str, str | None]:
    """Strip Notion's trailing 32-hex ID from exported filenames and NFC-normalize Korean text."""
    stem = nfc_name(Path(nfc_name(filename)).stem).strip()
    m = _EXPORT_SUFFIX_RE.match(stem)
    if m:
        clean_title = m.group("title").strip(" _-") or stem
        return clean_title, m.group("hexid").lower()
    return stem or "제목 없음", None


def compute_content_sha256(title: str, body: str) -> str:
    """Normalize NFC text, newlines, and whitespace for stable content duplicate detection."""
    norm_title = re.sub(r"\s+", " ", nfc_name(title)).strip()
    norm_body = re.sub(r"[ \t]+", " ", nfc_name(body).replace("\r\n", "\n").replace("\r", "\n"))
    norm_body = re.sub(r"\n{3,}", "\n\n", norm_body).strip()
    canonical = f"{norm_title}\n---\n{norm_body}"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def is_security_excluded(title: str, extra_keywords: list[str] | None = None) -> str | None:
    """Return matched exclusion keyword if title appears to store passwords/credentials."""
    haystack = nfc_name(title).lower()
    combined = list(DEFAULT_SECURITY_KEYWORDS)
    if extra_keywords:
        combined.extend(str(k).strip() for k in extra_keywords if str(k).strip())
    for kw in combined:
        low_kw = nfc_name(kw).lower()
        if low_kw and low_kw in haystack:
            return kw
    return None


def _decode_text_bytes(raw_bytes: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp949"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _validate_zip_member_path(member_name: str) -> PurePosixPath:
    if not member_name or "\x00" in member_name:
        raise ValueError("invalid_zip_member_empty")
    norm = nfc_name(member_name).replace("\\", "/")
    if norm.startswith("/") or (len(norm) >= 2 and norm[1] == ":"):
        raise ValueError(f"zip_slip_blocked:{member_name}")
    posix = PurePosixPath(norm)
    for part in posix.parts:
        if part == ".." or ":" in part:
            raise ValueError(f"zip_slip_blocked:{member_name}")
    return posix


def _extract_from_zip_bytes(
    raw_bytes: bytes,
    *,
    max_files: int,
    max_uncompressed_bytes: int,
    depth: int = 0,
    totals: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    counts = totals if totals is not None else {"files": 0, "bytes": 0}
    docs: list[dict[str, Any]] = []
    with zipfile.ZipFile(io.BytesIO(raw_bytes), mode="r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                raise ValueError("zip_symlink_blocked")
            posix = _validate_zip_member_path(info.filename)
            if "__MACOSX" in posix.parts:
                continue
            if posix.name.lower() == "vbaproject.bin" or posix.suffix.lower() in (".xlsm", ".docm", ".pptm"):
                raise ValueError("zip_macro_payload_blocked")
            counts["files"] += 1
            if counts["files"] > max_files:
                raise ValueError(f"zip_too_many_files:>{max_files}")
            remaining = max_uncompressed_bytes - counts["bytes"]
            if remaining <= 0 or info.file_size > remaining:
                raise ValueError(f"zip_size_limit_exceeded:>{max_uncompressed_bytes}")

            chunks: list[bytes] = []
            read_size = 0
            with zf.open(info, mode="r") as member_fh:
                while True:
                    chunk = member_fh.read(min(65536, remaining - read_size + 1))
                    if not chunk:
                        break
                    read_size += len(chunk)
                    if read_size > remaining:
                        raise ValueError(f"zip_size_limit_exceeded:>{max_uncompressed_bytes}")
                    chunks.append(chunk)
            member_bytes = b"".join(chunks)
            counts["bytes"] += read_size

            ext = posix.suffix.lower()
            if ext == ".zip" and depth == 0:
                docs.extend(
                    _extract_from_zip_bytes(
                        member_bytes,
                        max_files=max_files,
                        max_uncompressed_bytes=max_uncompressed_bytes,
                        depth=1,
                        totals=counts,
                    )
                )
                continue
            if ext in _SKIP_BINARY_EXTS or ext not in _SUPPORTED_TEXT_EXTS:
                continue

            clean_title, ext_id = strip_notion_export_suffix(posix.name)
            body_text = _decode_text_bytes(member_bytes).strip()
            if not body_text:
                continue
            docs.append(
                {
                    "external_id": ext_id,
                    "source_type": "notion",
                    "title": clean_title,
                    "body": body_text,
                    "edited_at": None,
                    "url": None,
                    "relative_path": posix.as_posix(),
                }
            )
    return docs


def extract_documents_from_upload(
    filename: str,
    raw_bytes: bytes,
    *,
    max_files: int = 500,
    max_uncompressed_bytes: int = 50 * 1024 * 1024,
) -> list[dict[str, Any]]:
    """Parse uploaded Notion .zip (incl. nested export zip) or single .md/.txt/.csv file."""
    norm_name = nfc_name(Path(nfc_name(filename)).name)
    ext = Path(norm_name).suffix.lower()
    if ext == ".zip":
        return _extract_from_zip_bytes(
            raw_bytes,
            max_files=max_files,
            max_uncompressed_bytes=max_uncompressed_bytes,
        )
    if ext not in _SUPPORTED_TEXT_EXTS:
        raise ValueError(f"unsupported_upload_extension:{ext or 'none'}")
    clean_title, ext_id = strip_notion_export_suffix(norm_name)
    text = _decode_text_bytes(raw_bytes).strip()
    if not text:
        return []
    return [
        {
            "external_id": ext_id,
            "source_type": "notion",
            "title": clean_title,
            "body": text,
            "edited_at": None,
            "url": None,
            "relative_path": norm_name,
        }
    ]


def ensure_default_departments(store: DatabaseStore) -> None:
    """Idempotently seed default TU Dental / TUgether organization departments."""
    now_iso = utc_iso()
    sql = (
        "INSERT OR IGNORE INTO collector_departments ("
        "dept_code, dept_name, domain, default_entity_id, default_sensitivity, "
        "notion_root_id, notion_root_label, exclude_keywords_json, last_collected_at, updated_at"
        ") VALUES ("
        ":dept_code, :dept_name, :domain, :default_entity_id, :default_sensitivity, "
        ":notion_root_id, :notion_root_label, :exclude_keywords_json, NULL, :updated_at"
        ")"
    )
    with store.connection() as conn:
        for dept in DEFAULT_DEPARTMENTS:
            conn.execute(
                sql,
                {
                    "dept_code": dept["dept_code"],
                    "dept_name": dept["dept_name"],
                    "domain": dept["domain"],
                    "default_entity_id": dept["default_entity_id"],
                    "default_sensitivity": dept["default_sensitivity"],
                    "notion_root_id": dept["notion_root_id"],
                    "notion_root_label": dept["notion_root_label"],
                    "exclude_keywords_json": json.dumps(dept["exclude_keywords"], ensure_ascii=False),
                    "updated_at": now_iso,
                },
            )


def _row_to_dept(row: Any) -> dict[str, Any]:
    d = dict(row)
    try:
        d["exclude_keywords"] = json.loads(d.pop("exclude_keywords_json", "[]") or "[]")
    except json.JSONDecodeError:
        d["exclude_keywords"] = []
    return d


def list_departments(store: DatabaseStore) -> list[dict[str, Any]]:
    """Return registered departments with active deduplicated document counts."""
    ensure_default_departments(store)
    sql = (
        "SELECT d.dept_code, d.dept_name, d.domain, d.default_entity_id, d.default_sensitivity, "
        "d.notion_root_id, d.notion_root_label, d.exclude_keywords_json, d.last_collected_at, d.updated_at, "
        "COUNT(r.canonical_key) AS doc_count "
        "FROM collector_departments d "
        "LEFT JOIN collector_registry r ON r.owner_dept_code = d.dept_code AND r.status = 'active' "
        "GROUP BY d.dept_code "
        "ORDER BY d.dept_code ASC"
    )
    with store.connection() as conn:
        rows = conn.execute(sql).fetchall()
    return [_row_to_dept(r) for r in rows]


def get_department(store: DatabaseStore, dept_code: str) -> dict[str, Any] | None:
    """Fetch a single department configuration by code."""
    ensure_default_departments(store)
    sql = (
        "SELECT dept_code, dept_name, domain, default_entity_id, default_sensitivity, "
        "notion_root_id, notion_root_label, exclude_keywords_json, last_collected_at, updated_at "
        "FROM collector_departments WHERE dept_code = :code LIMIT 1"
    )
    with store.connection() as conn:
        row = conn.execute(sql, {"code": dept_code.strip().lower()}).fetchone()
    return _row_to_dept(row) if row is not None else None


def upsert_department(
    store: DatabaseStore,
    *,
    dept_code: str,
    dept_name: str,
    domain: str,
    default_entity_id: str | None,
    default_sensitivity: str,
    notion_root_id: str | None,
    notion_root_label: str = "",
    exclude_keywords: list[str] | None = None,
    actor_user_id: str = "system",
) -> dict[str, Any]:
    """Create or update a department with an exclusive Notion root page/DB mapping."""
    ensure_default_departments(store)
    clean_code = dept_code.strip().lower()
    if not _DEPT_CODE_RE.match(clean_code):
        raise ValueError("invalid_dept_code")
    clean_name = nfc_name(dept_name).strip()
    if not clean_name:
        raise ValueError("empty_dept_name")
    sens = Sensitivity(str(default_sensitivity))
    if sens == Sensitivity.L0_BRONZE_PHI:
        raise ValueError("deny:collector_cannot_assign_l0_phi")

    norm_root = normalize_notion_id(notion_root_id) if (notion_root_id and notion_root_id.strip()) else None
    clean_entity = nfc_name(default_entity_id).strip() if (default_entity_id and default_entity_id.strip()) else None
    clean_domain = domain.strip().lower() or "ops"
    kw_list = [nfc_name(k).strip() for k in (exclude_keywords or []) if str(k).strip()]

    check_root_sql = (
        "SELECT dept_code, dept_name FROM collector_departments "
        "WHERE notion_root_id = :root_id AND dept_code <> :dept_code LIMIT 1"
    )
    upsert_sql = (
        "INSERT INTO collector_departments ("
        "dept_code, dept_name, domain, default_entity_id, default_sensitivity, "
        "notion_root_id, notion_root_label, exclude_keywords_json, last_collected_at, updated_at"
        ") VALUES ("
        ":dept_code, :dept_name, :domain, :default_entity_id, :default_sensitivity, "
        ":notion_root_id, :notion_root_label, :exclude_keywords_json, NULL, :updated_at"
        ") ON CONFLICT(dept_code) DO UPDATE SET "
        "dept_name = excluded.dept_name, "
        "domain = excluded.domain, "
        "default_entity_id = excluded.default_entity_id, "
        "default_sensitivity = excluded.default_sensitivity, "
        "notion_root_id = excluded.notion_root_id, "
        "notion_root_label = excluded.notion_root_label, "
        "exclude_keywords_json = excluded.exclude_keywords_json, "
        "updated_at = excluded.updated_at"
    )
    now_iso = utc_iso()
    with store.connection() as conn:
        if norm_root:
            conflict = conn.execute(
                check_root_sql,
                {"root_id": norm_root, "dept_code": clean_code},
            ).fetchone()
            if conflict is not None:
                raise ValueError(f"notion_root_already_owned:{conflict['dept_code']}:{conflict['dept_name']}")
        conn.execute(
            upsert_sql,
            {
                "dept_code": clean_code,
                "dept_name": clean_name,
                "domain": clean_domain,
                "default_entity_id": clean_entity,
                "default_sensitivity": sens.value,
                "notion_root_id": norm_root,
                "notion_root_label": nfc_name(notion_root_label).strip() or clean_name,
                "exclude_keywords_json": json.dumps(kw_list, ensure_ascii=False),
                "updated_at": now_iso,
            },
        )

    store.log_audit(
        actor_user_id,
        "collector_dept_upsert",
        "collector_department",
        clean_code,
        "allow:dept_updated",
        {"notion_root_id": norm_root, "sensitivity": sens.value},
    )
    return get_department(store, clean_code) or {}


def collect_documents_for_department(
    store: DatabaseStore,
    paths: AppPaths,
    *,
    dept_code: str,
    source_mode: str,
    actor_user_id: str,
    documents: list[dict[str, Any]],
    salt: bytes,
) -> dict[str, Any]:
    """Ingest documents into one department while blocking cross-dept, hash, and security duplicates."""
    dept = get_department(store, dept_code)
    if dept is None:
        raise ValueError(f"unknown_department:{dept_code}")

    sens = Sensitivity(str(dept["default_sensitivity"]))
    if sens == Sensitivity.L0_BRONZE_PHI:
        raise ValueError("deny:collector_cannot_ingest_l0_phi")

    extra_kw = list(dept.get("exclude_keywords") or [])
    dept_names = {d["dept_code"]: d["dept_name"] for d in list_departments(store)}

    sel_canonical_sql = (
        "SELECT canonical_key, owner_dept_code, archive_item_id, content_sha256, title "
        "FROM collector_registry WHERE canonical_key = :ckey LIMIT 1"
    )
    sel_hash_sql = (
        "SELECT canonical_key, owner_dept_code, archive_item_id, title "
        "FROM collector_registry WHERE content_sha256 = :csha LIMIT 1"
    )
    ins_reg_sql = (
        "INSERT INTO collector_registry ("
        "canonical_key, source_type, external_id, owner_dept_code, archive_item_id, "
        "content_sha256, source_edited_at, title, status, first_collected_at, last_collected_at"
        ") VALUES ("
        ":ckey, :src, :ext_id, :dept, :item_id, :csha, :edited, :title, 'active', :now_iso, :now_iso"
        ")"
    )
    upd_reg_sql = (
        "UPDATE collector_registry SET "
        "content_sha256 = :csha, source_edited_at = :edited, title = :title, last_collected_at = :now_iso "
        "WHERE canonical_key = :ckey"
    )
    touch_dept_sql = "UPDATE collector_departments SET last_collected_at = :now_iso WHERE dept_code = :dept"
    ins_run_sql = (
        "INSERT INTO collector_runs ("
        "id, dept_code, source_mode, actor_user_id, total_seen, inserted_count, updated_count, "
        "skipped_unchanged, skipped_cross_dept, skipped_duplicate_content, skipped_security, detail_json, created_at"
        ") VALUES ("
        ":id, :dept, :mode, :actor, :total, :inserted, :updated, "
        ":unchanged, :cross_dept, :dup_content, :security, :detail_json, :created_at"
        ")"
    )

    stats = {
        "total_seen": 0,
        "inserted_count": 0,
        "updated_count": 0,
        "skipped_unchanged": 0,
        "skipped_cross_dept": 0,
        "skipped_duplicate_content": 0,
        "skipped_security": 0,
    }
    outcomes: list[dict[str, Any]] = []
    now_iso = utc_iso()

    for doc in documents:
        stats["total_seen"] += 1
        src = str(doc.get("source_type") or "notion").strip().lower() or "notion"
        raw_title = nfc_name(str(doc.get("title") or "").strip())
        raw_body = nfc_name(str(doc.get("body") or "").strip())
        if not raw_title and not raw_body:
            continue
        if not raw_title:
            raw_title = raw_body.splitlines()[0][:60] or "제목 없음"

        sec_hit = is_security_excluded(raw_title, extra_keywords=extra_kw)
        if sec_hit:
            stats["skipped_security"] += 1
            outcomes.append({"title": raw_title, "outcome": "skipped_security", "reason": sec_hit})
            continue

        ext_id_norm = normalize_notion_id(doc.get("external_id") or doc.get("url"))
        raw_ext = ext_id_norm or str(doc.get("external_id") or "").strip()
        content_sha = compute_content_sha256(raw_title, raw_body)
        canonical_key = f"{src}:{raw_ext}" if raw_ext else f"{src}:hash:{content_sha[:32]}"

        with store.connection() as conn:
            existing_key = conn.execute(sel_canonical_sql, {"ckey": canonical_key}).fetchone()
            existing_hash = None if existing_key is not None else conn.execute(sel_hash_sql, {"csha": content_sha}).fetchone()

        if existing_key is not None:
            owner_code = str(existing_key["owner_dept_code"])
            owner_name = dept_names.get(owner_code, owner_code)
            existing_item_id = str(existing_key["archive_item_id"])
            if owner_code != dept["dept_code"]:
                stats["skipped_cross_dept"] += 1
                outcomes.append(
                    {
                        "title": raw_title,
                        "outcome": "skipped_cross_dept",
                        "owner_dept_code": owner_code,
                        "owner_dept_name": owner_name,
                        "archive_item_id": existing_item_id,
                    }
                )
                continue

            if str(existing_key["content_sha256"]) == content_sha:
                stats["skipped_unchanged"] += 1
                outcomes.append(
                    {
                        "title": raw_title,
                        "outcome": "skipped_unchanged",
                        "archive_item_id": existing_item_id,
                    }
                )
                continue

            # Same department + changed content: update existing archive item in place
            item_id = existing_item_id
            is_update = True
        elif existing_hash is not None:
            owner_code = str(existing_hash["owner_dept_code"])
            owner_name = dept_names.get(owner_code, owner_code)
            stats["skipped_duplicate_content"] += 1
            outcomes.append(
                {
                    "title": raw_title,
                    "outcome": "skipped_duplicate_content",
                    "owner_dept_code": owner_code,
                    "owner_dept_name": owner_name,
                    "archive_item_id": str(existing_hash["archive_item_id"]),
                }
            )
            continue
        else:
            if src == "notion" and raw_ext:
                id_suffix = raw_ext[:24]
            elif raw_ext:
                id_suffix = hashlib.sha256(canonical_key.encode("utf-8")).hexdigest()[:20]
            else:
                id_suffix = f"{dept['dept_code']}_{content_sha[:16]}"
            item_id = f"{src}_{id_suffix}"
            is_update = False

        header_lines = [
            f"[소속 부서: {dept['dept_name']} ({dept['dept_code']})]",
            f"[수집 방식: {source_mode}]",
        ]
        if doc.get("url"):
            header_lines.append(f"[원본 위치: {str(doc['url']).strip()}]")
        if raw_ext:
            header_lines.append(f"[원본 ID: {raw_ext}]")
        full_md = f"# {raw_title}\n\n" + "\n".join(header_lines) + f"\n\n{raw_body}\n"

        ingest_raw_file(
            store,
            paths,
            item_id=item_id,
            source_type=src,
            domain=str(dept["domain"]),
            entity_id=dept["default_entity_id"],
            sensitivity=sens,
            title=raw_title[:140],
            filename=f"{item_id}.md",
            raw_bytes=full_md.encode("utf-8"),
            salt=salt,
        )

        with store.connection() as conn:
            if is_update:
                conn.execute(
                    upd_reg_sql,
                    {
                        "csha": content_sha,
                        "edited": doc.get("edited_at"),
                        "title": raw_title[:140],
                        "now_iso": now_iso,
                        "ckey": canonical_key,
                    },
                )
                stats["updated_count"] += 1
                outcomes.append({"title": raw_title, "outcome": "updated", "archive_item_id": item_id})
            else:
                conn.execute(
                    ins_reg_sql,
                    {
                        "ckey": canonical_key,
                        "src": src,
                        "ext_id": raw_ext or content_sha[:24],
                        "dept": dept["dept_code"],
                        "item_id": item_id,
                        "csha": content_sha,
                        "edited": doc.get("edited_at"),
                        "title": raw_title[:140],
                        "now_iso": now_iso,
                    },
                )
                stats["inserted_count"] += 1
                outcomes.append({"title": raw_title, "outcome": "inserted", "archive_item_id": item_id})

    run_id = f"run_{uuid.uuid4().hex[:12]}"
    with store.connection() as conn:
        conn.execute(touch_dept_sql, {"now_iso": now_iso, "dept": dept["dept_code"]})
        conn.execute(
            ins_run_sql,
            {
                "id": run_id,
                "dept": dept["dept_code"],
                "mode": source_mode,
                "actor": actor_user_id,
                "total": stats["total_seen"],
                "inserted": stats["inserted_count"],
                "updated": stats["updated_count"],
                "unchanged": stats["skipped_unchanged"],
                "cross_dept": stats["skipped_cross_dept"],
                "dup_content": stats["skipped_duplicate_content"],
                "security": stats["skipped_security"],
                "detail_json": json.dumps(outcomes[:100], ensure_ascii=False),
                "created_at": now_iso,
            },
        )

    save_cursor(
        store,
        f"collector:{dept['dept_code']}",
        cursor_value=now_iso,
        items_synced=stats["inserted_count"] + stats["updated_count"],
        status="ok",
    )
    store.log_audit(
        actor_user_id,
        "collector_run",
        "collector_department",
        dept["dept_code"],
        "allow:collected",
        {"run_id": run_id, "source_mode": source_mode, **stats},
    )
    return {
        "run_id": run_id,
        "dept_code": dept["dept_code"],
        "dept_name": dept["dept_name"],
        "source_mode": source_mode,
        "created_at": now_iso,
        **stats,
        "outcomes": outcomes,
    }


def list_collector_runs(store: DatabaseStore, limit: int = 15) -> list[dict[str, Any]]:
    """List recent collection runs joined with department names."""
    ensure_default_departments(store)
    sql = (
        "SELECT r.id, r.dept_code, d.dept_name, r.source_mode, r.actor_user_id, r.total_seen, "
        "r.inserted_count, r.updated_count, r.skipped_unchanged, r.skipped_cross_dept, "
        "r.skipped_duplicate_content, r.skipped_security, r.detail_json, r.created_at "
        "FROM collector_runs r "
        "LEFT JOIN collector_departments d ON d.dept_code = r.dept_code "
        "ORDER BY r.created_at DESC, r.id DESC LIMIT :limit"
    )
    with store.connection() as conn:
        rows = conn.execute(sql, {"limit": max(1, min(int(limit), 50))}).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        try:
            item["outcomes"] = json.loads(item.pop("detail_json", "[]") or "[]")
        except json.JSONDecodeError:
            item["outcomes"] = []
        out.append(item)
    return out


def get_collector_run(store: DatabaseStore, run_id: str) -> dict[str, Any] | None:
    """Fetch a single collector run summary by ID."""
    sql = (
        "SELECT r.id, r.dept_code, d.dept_name, r.source_mode, r.actor_user_id, r.total_seen, "
        "r.inserted_count, r.updated_count, r.skipped_unchanged, r.skipped_cross_dept, "
        "r.skipped_duplicate_content, r.skipped_security, r.detail_json, r.created_at "
        "FROM collector_runs r "
        "LEFT JOIN collector_departments d ON d.dept_code = r.dept_code "
        "WHERE r.id = :run_id LIMIT 1"
    )
    with store.connection() as conn:
        row = conn.execute(sql, {"run_id": run_id.strip()}).fetchone()
    if row is None:
        return None
    item = dict(row)
    try:
        item["outcomes"] = json.loads(item.pop("detail_json", "[]") or "[]")
    except json.JSONDecodeError:
        item["outcomes"] = []
    return item


def list_registry_items(
    store: DatabaseStore,
    *,
    dept_code: str | None = None,
    limit: int = 40,
) -> list[dict[str, Any]]:
    """List deduplicated documents recorded in collector_registry."""
    ensure_default_departments(store)
    params: dict[str, Any] = {"limit": max(1, min(int(limit), 100))}
    where_clause = "WHERE r.status = 'active'"
    if dept_code and dept_code.strip():
        where_clause += " AND r.owner_dept_code = :dept_code"
        params["dept_code"] = dept_code.strip().lower()

    sql = "".join(
        [
            "SELECT r.canonical_key, r.source_type, r.external_id, r.owner_dept_code, ",
            "d.dept_name, d.default_sensitivity, r.archive_item_id, r.content_sha256, ",
            "r.title, r.first_collected_at, r.last_collected_at ",
            "FROM collector_registry r ",
            "LEFT JOIN collector_departments d ON d.dept_code = r.owner_dept_code ",
            where_clause,
            " ORDER BY r.last_collected_at DESC, r.canonical_key ASC LIMIT :limit",
        ]
    )
    with store.connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def get_collector_stats(store: DatabaseStore) -> dict[str, int]:
    """Return aggregate collector telemetry counts."""
    ensure_default_departments(store)
    dept_sql = "SELECT COUNT(*) AS cnt FROM collector_departments"
    reg_sql = "SELECT COUNT(*) AS cnt FROM collector_registry WHERE status = 'active'"
    runs_sql = (
        "SELECT "
        "COALESCE(SUM(skipped_unchanged + skipped_cross_dept + skipped_duplicate_content), 0) AS dedup_total, "
        "COALESCE(SUM(skipped_security), 0) AS security_total "
        "FROM collector_runs"
    )
    with store.connection() as conn:
        dept_cnt = int(conn.execute(dept_sql).fetchone()["cnt"])
        reg_cnt = int(conn.execute(reg_sql).fetchone()["cnt"])
        run_row = conn.execute(runs_sql).fetchone()
    return {
        "department_count": dept_cnt,
        "unique_doc_count": reg_cnt,
        "dedup_blocked_count": int(run_row["dedup_total"]),
        "security_excluded_count": int(run_row["security_total"]),
    }


_INBOX_DROP_EXTS: frozenset[str] = frozenset(
    {".xlsx", ".xlsm", ".csv", ".tsv", ".md", ".markdown", ".txt", ".docx", ".pptx", ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif"}
)


def get_incremental_sync_status(store: DatabaseStore, paths: AppPaths) -> dict[str, Any]:
    """Return latest global incremental sync cursor and pending local inbox_drop file count."""
    inbox_dir = paths.data_root / "inbox_drop"
    inbox_files = 0
    if inbox_dir.is_dir():
        for p in inbox_dir.rglob("*"):
            if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in _INBOX_DROP_EXTS:
                inbox_files += 1
    with store.connection() as conn:
        row = conn.execute(
            "SELECT cursor_value, items_synced, status, updated_at FROM connector_cursors WHERE connector_name = 'incremental_sync:global' LIMIT 1"
        ).fetchone()
    return {
        "last_synced_at": str(row["cursor_value"]) if row else "",
        "items_synced": int(row["items_synced"]) if row else 0,
        "status": str(row["status"]) if row else "never",
        "inbox_dir": str(inbox_dir),
        "inbox_file_count": inbox_files,
    }


def run_incremental_sync_cycle(
    store: DatabaseStore,
    paths: AppPaths,
    *,
    actor_user_id: str,
    phi_salt: bytes,
    notion_transport: Any = None,
    telegram_transport: Any = None,
) -> dict[str, Any]:
    """Run one incremental sync cycle across local inbox_drop and configured Notion/Telegram connectors."""
    from apps.connectors.notion import (
        fetch_notion_accessible_pages_live,
        fetch_notion_tree_live,
        load_notion_token,
    )
    from apps.connectors.telegram import load_telegram_bot_token, sync_telegram_updates
    from apps.connectors.user_connections import (
        list_user_connections,
        load_connection_secret,
        mark_connection_synced,
    )
    from apps.market.drive_vault import create_drive_folder, get_archive_node, ingest_drive_file

    ensure_default_departments(store)
    actor = store.get_user_principal(actor_user_id)
    if actor is None:
        actor = UserPrincipal(
            user_id=actor_user_id or "ceo",
            role=Role.SUPER_ADMIN,
            allowed_entities=frozenset({"*"}),
            allowed_domains=frozenset({"*"}),
            is_active=True,
        )

    inbox_dir = paths.data_root / "inbox_drop"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    inbox_ingested = 0
    inbox_skipped = 0
    errors: list[str] = []

    candidate_files = sorted(
        p for p in inbox_dir.rglob("*")
        if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in _INBOX_DROP_EXTS
    )
    if candidate_files:
        if get_archive_node(store, "fld_auto_inbox", include_content=False) is None:
            create_drive_folder(
                store,
                actor,
                name="[자동수집] 인박스 자료함",
                summary="로컬 inbox_drop 폴더에서 SHA-256 중복 검사 후 자동 아카이빙된 자료",
                visibility="internal",
                explicit_id="fld_auto_inbox",
            )
        for fp in candidate_files:
            rel_posix = fp.relative_to(inbox_dir).as_posix()
            cursor_key = f"inbox_file:{rel_posix}"
            raw_bytes = fp.read_bytes()
            sha = hashlib.sha256(raw_bytes).hexdigest()
            prev_sha = get_cursor(store, cursor_key)
            if prev_sha == sha:
                inbox_skipped += 1
                continue
            try:
                ingest_drive_file(
                    store,
                    paths,
                    actor,
                    filename=fp.name,
                    raw_bytes=raw_bytes,
                    parent_id="fld_auto_inbox",
                    visibility="internal",
                    summary_override=f"자동수집 인박스 ({rel_posix})",
                )
                save_cursor(store, cursor_key, cursor_value=sha, items_synced=1, status="ok")
                inbox_ingested += 1
            except Exception as exc:
                errors.append(f"inbox:{rel_posix}:{exc}")

    notion_synced = 0
    tg_synced = 0
    shared_notion_tok = load_notion_token(paths)
    if shared_notion_tok:
        for dept in list_departments(store):
            root_id = str(dept.get("notion_root_id") or "").strip()
            if not root_id:
                continue
            try:
                docs = fetch_notion_tree_live(root_id, token=shared_notion_tok, max_pages=30, transport=notion_transport)
                res = collect_documents_for_department(
                    store,
                    paths,
                    dept_code=str(dept["dept_code"]),
                    source_mode="notion_auto_sync",
                    actor_user_id=actor.user_id,
                    documents=docs,
                    salt=phi_salt,
                )
                notion_synced += int(res["inserted_count"]) + int(res["updated_count"])
            except Exception as exc:
                errors.append(f"notion_dept:{dept['dept_code']}:{exc}")

    for u_row in store.list_users():
        uid = str(u_row["user_id"])
        for conn in list_user_connections(store, uid):
            prov = str(conn.get("provider") or "")
            cid = str(conn.get("id") or "")
            d_code = str(conn.get("dept_code") or "").strip().lower()
            tok = load_connection_secret(paths, uid, cid)
            if not tok or not d_code:
                continue
            if prov == "notion":
                try:
                    rid = str(conn.get("root_resource_id") or "").strip()
                    docs = (
                        fetch_notion_tree_live(rid, token=tok, max_pages=30, transport=notion_transport)
                        if rid
                        else fetch_notion_accessible_pages_live(token=tok, max_pages=30, transport=notion_transport)
                    )
                    res = collect_documents_for_department(
                        store,
                        paths,
                        dept_code=d_code,
                        source_mode=f"auto_conn:{cid}",
                        actor_user_id=uid,
                        documents=docs,
                        salt=phi_salt,
                    )
                    notion_synced += int(res["inserted_count"]) + int(res["updated_count"])
                    mark_connection_synced(store, uid, cid, ok=True)
                except Exception as exc:
                    mark_connection_synced(store, uid, cid, ok=False, error=str(exc))
                    errors.append(f"user_notion:{uid}:{exc}")
            elif prov == "telegram":
                try:
                    flt = str(conn.get("root_resource_id") or "").strip() or None
                    tg_res = sync_telegram_updates(
                        store,
                        paths,
                        bot_token=tok,
                        actor_user_id=uid,
                        salt=phi_salt,
                        filter_chat_key=flt,
                        cursor_name=f"telegram_conn_{cid}",
                        default_dept_code=d_code,
                        auto_bind_dept=True,
                        transport=telegram_transport,
                    )
                    tg_synced += int(tg_res.get("messages_saved") or 0)
                    mark_connection_synced(store, uid, cid, ok=True)
                except Exception as exc:
                    mark_connection_synced(store, uid, cid, ok=False, error=str(exc))
                    errors.append(f"user_tg:{uid}:{exc}")

    shared_tg_tok = load_telegram_bot_token(paths)
    if shared_tg_tok:
        try:
            tg_res = sync_telegram_updates(
                store,
                paths,
                bot_token=shared_tg_tok,
                actor_user_id=actor.user_id,
                salt=phi_salt,
                cursor_name="telegram_bot",
                transport=telegram_transport,
            )
            tg_synced += int(tg_res.get("messages_saved") or 0)
        except Exception as exc:
            errors.append(f"telegram_shared:{exc}")

    total_synced = inbox_ingested + notion_synced + tg_synced
    now_iso = utc_iso()
    status_code = "ok" if not errors else "partial"
    save_cursor(store, "incremental_sync:global", cursor_value=now_iso, items_synced=total_synced, status=status_code)
    summary = {
        "inbox_ingested": inbox_ingested,
        "inbox_skipped": inbox_skipped,
        "notion_synced": notion_synced,
        "telegram_synced": tg_synced,
        "total_synced": total_synced,
        "error_count": len(errors),
        "last_synced_at": now_iso,
    }
    store.log_audit(actor.user_id, "incremental_sync_cycle", "connector", "global", f"allow:{status_code}", summary)
    return summary
