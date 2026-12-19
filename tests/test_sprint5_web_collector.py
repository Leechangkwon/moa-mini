"""Sprint 5 Department-Scoped Zero-Duplicate Notion Web Collector tests."""

from __future__ import annotations

import io
import re
import unicodedata
import zipfile
from pathlib import Path
from urllib.parse import urlencode

import pytest

from apps.archive.search import search_archive
from apps.connectors.collector import (
    collect_documents_for_department,
    extract_documents_from_upload,
    get_collector_stats,
    list_departments,
    list_registry_items,
    normalize_notion_id,
    strip_notion_export_suffix,
    upsert_department,
)
from apps.connectors.notion import (
    fetch_notion_tree_live,
    get_notion_token_status,
    load_notion_token,
    save_notion_token,
)
from apps.core.authz import Sensitivity
from apps.core.paths import AppPaths
from apps.core.phi_gate import scan_text_for_phi
from apps.db.seed import DEFAULT_DEMO_PASSWORD, DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
from apps.web.server import STRICT_CSP, MoaWebApp

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONTRACTS_DIR = PROJECT_ROOT / "contracts"
WEB_DIR = PROJECT_ROOT / "web"


def _setup_workspace(tmp_path: Path) -> tuple[DatabaseStore, AppPaths, MoaWebApp]:
    paths = AppPaths.from_env({"MOA_DATA_ROOT": str(tmp_path / "moa_data")})
    store = DatabaseStore(paths.storage_dir / "moa_mini.db")
    seed_demo_workspace(store, paths, CONTRACTS_DIR, phi_salt=DEFAULT_DEMO_SALT)
    app = MoaWebApp(store=store, paths=paths, contracts_dir=CONTRACTS_DIR, web_dir=WEB_DIR)
    return store, paths, app


def _extract_cookie_token(set_cookie_val: str) -> str:
    return set_cookie_val.split(";", 1)[0].split("=", 1)[1]


def _extract_csrf(html_text: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html_text)
    assert match is not None
    return match.group(1)


def _login_app(app: MoaWebApp, user_id: str, password: str = DEFAULT_DEMO_PASSWORD) -> str:
    payload = urlencode({"user_id": user_id, "password": password}).encode("utf-8")
    resp = app.handle_request("POST", "/login", body=payload)
    assert resp.status == 303
    return _extract_cookie_token(resp.headers["Set-Cookie"])


def _build_multipart(fields: dict[str, str], files: dict[str, tuple[str, bytes]]) -> tuple[str, bytes]:
    boundary = "----MoaMiniTestBoundary7f8a9b"
    chunks: list[bytes] = []
    for k, v in fields.items():
        chunks.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
            f"{v}\r\n".encode("utf-8")
        )
    for k, (fname, data) in files.items():
        chunks.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{k}"; filename="{fname}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n".encode("utf-8")
            + data
            + b"\r\n"
        )
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return f"multipart/form-data; boundary={boundary}", b"".join(chunks)


def test_department_root_exclusivity_and_three_layer_dedup(tmp_path: Path) -> None:
    store, paths, _ = _setup_workspace(tmp_path)
    depts = list_departments(store)
    assert any(d["dept_code"] == "strategy" for d in depts)
    assert any(d["dept_code"] == "brand_mkt" for d in depts)

    # Binding same Notion root ID to another department must fail
    with pytest.raises(ValueError, match="notion_root_already_owned:strategy"):
        upsert_department(
            store,
            dept_code="brand_mkt",
            dept_name="브랜드마케팅본부",
            domain="ops",
            default_entity_id=None,
            default_sensitivity=Sensitivity.L3_INTERNAL.value,
            notion_root_id="https://www.notion.so/1987d3035205806d9d8dde2a3fb73473",
            actor_user_id="admin",
        )

    doc_v1 = {
        "external_id": "4317d303-5205-80d0-9386-de57005e408d",
        "source_type": "notion",
        "title": "제로네이트 사업 전체 구조",
        "body": "글로벌 MSO 성장 로드맵 및 국내외 원가 구조 정리. 문의 010-1234-5678 / test@example.invalid",
        "url": "https://app.notion.com/p/4317d303520580d09386de57005e408d",
    }

    # 1) First collection by strategy -> inserted & PHI masked
    r1 = collect_documents_for_department(
        store,
        paths,
        dept_code="strategy",
        source_mode="manual_batch",
        actor_user_id="ceo",
        documents=[doc_v1],
        salt=DEFAULT_DEMO_SALT,
    )
    assert r1["inserted_count"] == 1
    assert r1["skipped_cross_dept"] == 0

    # 2) Identical re-collection in strategy -> skipped_unchanged
    r2 = collect_documents_for_department(
        store,
        paths,
        dept_code="strategy",
        source_mode="manual_batch",
        actor_user_id="ceo",
        documents=[doc_v1],
        salt=DEFAULT_DEMO_SALT,
    )
    assert r2["inserted_count"] == 0
    assert r2["skipped_unchanged"] == 1

    # 3) Same Notion ID collected by brand_mkt -> blocked as skipped_cross_dept
    r3 = collect_documents_for_department(
        store,
        paths,
        dept_code="brand_mkt",
        source_mode="manual_batch",
        actor_user_id="hq_ops",
        documents=[doc_v1],
        salt=DEFAULT_DEMO_SALT,
    )
    assert r3["inserted_count"] == 0
    assert r3["skipped_cross_dept"] == 1

    # 4) Different Notion ID but identical normalized text collected by brand_mkt -> skipped_duplicate_content
    doc_clone = dict(doc_v1)
    doc_clone["external_id"] = "aaaa1111bbbb2222cccc3333dddd4444"
    doc_clone["url"] = None
    doc_clone["body"] = "  " + doc_v1["body"].replace(" ", "   ") + "\n\n"
    r4 = collect_documents_for_department(
        store,
        paths,
        dept_code="brand_mkt",
        source_mode="manual_batch",
        actor_user_id="hq_ops",
        documents=[doc_clone],
        salt=DEFAULT_DEMO_SALT,
    )
    assert r4["inserted_count"] == 0
    assert r4["skipped_duplicate_content"] == 1

    # 5) Edited body on original owner department -> updated in place (still 1 registry row)
    doc_v2 = dict(doc_v1)
    doc_v2["body"] = "2026 Q4 수정본: 제로네이트 기공 원가 절감 12% 달성."
    r5 = collect_documents_for_department(
        store,
        paths,
        dept_code="strategy",
        source_mode="manual_batch",
        actor_user_id="ceo",
        documents=[doc_v2],
        salt=DEFAULT_DEMO_SALT,
    )
    assert r5["updated_count"] == 1
    assert r5["inserted_count"] == 0

    reg_all = list_registry_items(store)
    assert len(reg_all) == 1
    assert reg_all[0]["owner_dept_code"] == "strategy"

    # Security keyword exclusion ("TU 계정")
    r_sec = collect_documents_for_department(
        store,
        paths,
        dept_code="strategy",
        source_mode="manual_batch",
        actor_user_id="ceo",
        documents=[{"title": "TU 계정 및 마스터 비밀번호 모음", "body": "admin / secret123"}],
        salt=DEFAULT_DEMO_SALT,
    )
    assert r_sec["inserted_count"] == 0
    assert r_sec["skipped_security"] == 1

    # Ensure zero PHI leaked in archive search
    ceo = store.get_user_principal("ceo")
    assert ceo is not None
    found = search_archive(store, ceo, "제로네이트")
    assert all(scan_text_for_phi(f"{it['title']} {it['summary']}") == [] for it in found)


def test_zip_export_parsing_korean_nfc_nested_and_zipslip_guard(tmp_path: Path) -> None:
    _, _, app = _setup_workspace(tmp_path)
    assert normalize_notion_id("https://app.notion.com/p/1987d3035205806d9d8dde2a3fb73473?pvs=204") == "1987d3035205806d9d8dde2a3fb73473"

    # NFD Korean filename from macOS Notion export should NFC-normalize + strip 32hex suffix
    nfd_name = unicodedata.normalize("NFD", "전략기획 회의록 abcdef1234567890abcdef1234567890.md")
    title, ext_id = strip_notion_export_suffix(nfd_name)
    assert title == unicodedata.normalize("NFC", "전략기획 회의록")
    assert ext_id == "abcdef1234567890abcdef1234567890"

    # Build nested Notion-style zip export
    inner_buf = io.BytesIO()
    with zipfile.ZipFile(inner_buf, "w") as izf:
        izf.writestr(nfd_name, "이번 주 제로네이트 국내외 공급망 KPI 확정.".encode("utf-8"))
        izf.writestr("TU 계정 관리 ff00112233445566778899aabbccddee.md", "id=root".encode("utf-8"))
        izf.writestr("media/banner.png", b"\x89PNG\r\n\x1a\n")

    outer_buf = io.BytesIO()
    with zipfile.ZipFile(outer_buf, "w") as ozf:
        ozf.writestr("Export-1.zip", inner_buf.getvalue())
        ozf.writestr(
            "일일 실적 요약 11223344556677889900aabbccddeeff.csv",
            "날짜,매출\n2026-12-16,450000000\n".encode("utf-8"),
        )

    docs = extract_documents_from_upload("notion_export.zip", outer_buf.getvalue())
    assert len(docs) == 3

    # ZIP-slip malicious archive must be rejected
    evil_buf = io.BytesIO()
    with zipfile.ZipFile(evil_buf, "w") as ezf:
        ezf.writestr("../../evil.md", b"pwned")
    with pytest.raises(ValueError, match="zip_slip_blocked"):
        extract_documents_from_upload("evil.zip", evil_buf.getvalue())

    # Test real HTTP multipart upload via MoaWebApp as CEO
    ceo_tok = _login_app(app, "ceo")
    get_resp = app.handle_request("GET", "/collector", headers={"Cookie": f"moa_session={ceo_tok}"})
    assert get_resp.status == 200
    assert get_resp.headers["Content-Security-Policy"] == STRICT_CSP
    html = get_resp.body.decode("utf-8")
    assert 'style="' not in html
    assert "부서별 중복 방지 Notion 웹 수집기" in html
    csrf = _extract_csrf(html)

    ctype, body = _build_multipart(
        {"csrf_token": csrf, "dept_code": "strategy"},
        {"archive_file": ("Export.zip", outer_buf.getvalue())},
    )
    up_resp = app.handle_request(
        "POST",
        "/collector/upload-zip",
        headers={"Cookie": f"moa_session={ceo_tok}", "Content-Type": ctype},
        body=body,
    )
    assert up_resp.status == 303
    loc = up_resp.headers["Location"]
    assert loc.startswith("/collector?run=")

    # Follow redirect and verify exact dedup + security telemetry
    run_resp = app.handle_request("GET", loc, headers={"Cookie": f"moa_session={ceo_tok}"})
    assert run_resp.status == 200
    run_html = run_resp.body.decode("utf-8")
    assert "신규 2건" in run_html
    assert "보안제외 1건" in run_html

    # Upload the exact same Export.zip into brand_mkt -> must be blocked 100% cross-dept
    ctype2, body2 = _build_multipart(
        {"csrf_token": csrf, "dept_code": "brand_mkt"},
        {"archive_file": ("Export.zip", outer_buf.getvalue())},
    )
    up_resp2 = app.handle_request(
        "POST",
        "/collector/upload-zip",
        headers={"Cookie": f"moa_session={ceo_tok}", "Content-Type": ctype2},
        body=body2,
    )
    assert up_resp2.status == 303
    run_resp2 = app.handle_request("GET", up_resp2.headers["Location"], headers={"Cookie": f"moa_session={ceo_tok}"})
    run_html2 = run_resp2.body.decode("utf-8")
    assert "타부서 중복차단 2건" in run_html2


def test_live_notion_api_tree_fetcher_and_token_storage(tmp_path: Path) -> None:
    store, paths, app = _setup_workspace(tmp_path)

    # Token storage lives inside gitignored paths.config_dir and never creates .env in repo root
    assert get_notion_token_status(paths)["configured"] is False
    save_notion_token(paths, "ntn_example_read_only_token_987654")
    st = get_notion_token_status(paths)
    assert st["configured"] is True
    assert st["source"] == "local_config"
    assert "987654" not in st["masked"] or st["masked"].startswith("ntn_****")
    assert load_notion_token(paths) == "ntn_example_read_only_token_987654"
    assert not (PROJECT_ROOT / ".env").exists()

    root_uuid = "1987d303-5205-806d-9d8d-de2a3fb73473"
    child_uuid = "3217d303-5205-80ec-92a2-e6841e0616d6"
    seen_urls: list[str] = []

    def mock_transport(method: str, url: str, headers: dict[str, str], payload: dict | None) -> dict:
        assert url.startswith("https://api.notion.com/v1/")
        assert headers["Authorization"].startswith("Bearer ntn_")
        seen_urls.append(url)
        if url.endswith(f"/pages/{root_uuid}"):
            return {
                "id": root_uuid,
                "url": f"https://www.notion.so/{root_uuid.replace('-', '')}",
                "last_edited_time": "2026-12-16T08:00:00Z",
                "properties": {"title": {"type": "title", "title": [{"plain_text": "전략기획본부"}]}},
            }
        if f"/blocks/{root_uuid}/children" in url:
            return {
                "has_more": False,
                "results": [
                    {"id": "b1", "type": "heading_2", "heading_2": {"rich_text": [{"plain_text": "핵심 과제"}]}},
                    {"id": "b2", "type": "bulleted_list_item", "bulleted_list_item": {"rich_text": [{"plain_text": "제로네이트 PL 확장"}]}},
                    {"id": child_uuid, "type": "child_page", "child_page": {"title": "벤처기업인증"}},
                ],
            }
        if url.endswith(f"/pages/{child_uuid}"):
            return {
                "id": child_uuid,
                "url": f"https://www.notion.so/{child_uuid.replace('-', '')}",
                "last_edited_time": "2026-12-16T09:00:00Z",
                "properties": {"title": {"type": "title", "title": [{"plain_text": "벤처기업인증"}]}},
            }
        if f"/blocks/{child_uuid}/children" in url:
            return {
                "has_more": False,
                "results": [
                    {"id": "b3", "type": "callout", "callout": {"rich_text": [{"plain_text": "2026년 12월 인증 서류 검토 완료"}]}},
                    # Back-link cycle back to root must not loop!
                    {"id": root_uuid, "type": "child_page", "child_page": {"title": "전략기획본부"}},
                ],
            }
        raise AssertionError(f"Unexpected URL: {method} {url}")

    tree_docs = fetch_notion_tree_live(root_uuid, token="ntn_test", transport=mock_transport)
    assert len(tree_docs) == 2
    assert tree_docs[0]["title"] == "전략기획본부"
    assert "## 핵심 과제" in tree_docs[0]["body"]
    assert tree_docs[1]["title"] == "벤처기업인증"
    assert "[콜아웃] 2026년 12월 인증 서류 검토 완료" in tree_docs[1]["body"]
    assert len(seen_urls) == 4

    res = collect_documents_for_department(
        store,
        paths,
        dept_code="strategy",
        source_mode="notion_api",
        actor_user_id="admin",
        documents=tree_docs,
        salt=DEFAULT_DEMO_SALT,
    )
    assert res["inserted_count"] == 2
    stats = get_collector_stats(store)
    assert stats["unique_doc_count"] == 2

    # Investor/Partner and missing CSRF must be denied cleanly
    inv_tok = _login_app(app, "investor_vc")
    inv_get = app.handle_request("GET", "/collector", headers={"Cookie": f"moa_session={inv_tok}"})
    assert inv_get.status == 403

    ceo_tok = _login_app(app, "ceo")
    # Non-SuperAdmin cannot overwrite global Notion API token
    ceo_page = app.handle_request("GET", "/collector", headers={"Cookie": f"moa_session={ceo_tok}"})
    ceo_csrf = _extract_csrf(ceo_page.body.decode("utf-8"))
    tok_attempt = app.handle_request(
        "POST",
        "/collector/token",
        headers={"Cookie": f"moa_session={ceo_tok}", "Content-Type": "application/x-www-form-urlencoded"},
        body=urlencode({"csrf_token": ceo_csrf, "notion_token": "ntn_evil"}).encode("utf-8"),
    )
    assert tok_attempt.status == 403

    # Missing CSRF on multipart upload -> 403
    bad_ctype, bad_body = _build_multipart({"dept_code": "strategy"}, {"archive_file": ("a.md", b"# Test")})
    bad_up = app.handle_request(
        "POST",
        "/collector/upload-zip",
        headers={"Cookie": f"moa_session={ceo_tok}", "Content-Type": bad_ctype},
        body=bad_body,
    )
    assert bad_up.status == 403
