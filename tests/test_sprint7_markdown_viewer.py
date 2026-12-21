"""Sprint 7 Notion-Flavored Markdown viewer & recursive Notion block extractor tests."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlencode

from apps.connectors.collector import collect_documents_for_department
from apps.connectors.notion import fetch_notion_tree_live
from apps.core.paths import AppPaths
from apps.core.phi_gate import scan_text_for_phi
from apps.db.seed import DEFAULT_DEMO_PASSWORD, DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
from apps.web.markdown_view import (
    extract_doc_metadata,
    normalize_notion_markdown,
    plain_markdown_excerpt,
    render_markdown_to_safe_html,
)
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


def _login_app(app: MoaWebApp, user_id: str, password: str = DEFAULT_DEMO_PASSWORD) -> str:
    resp = app.handle_request(
        "POST",
        "/login",
        body=urlencode({"user_id": user_id, "password": password}).encode("utf-8"),
    )
    assert resp.status == 303
    return resp.headers["Set-Cookie"].split(";", 1)[0].split("=", 1)[1]


def test_markdown_renderer_features_and_xss_neutralization() -> None:
    raw_doc = (
        "# 제로네이트 사업 구조\n\n"
        "[소속 부서: 전략기획본부 (strategy)]\n"
        "[수집 방식: user_conn:notion]\n"
        "[원본 위치: https://app.notion.com/p/4317d303520580d09386de57005e408d]\n"
        "[원본 ID: 4317d303520580d09386de57005e408d]\n\n"
        "## 1. 핵심 원칙\n\n"
        "[콜아웃] **중요**: 모든 `PHI`는 [REDACTED_PHI] 처리됩니다.\n"
        "  - 하위 항목 1\n\n"
        "## 2. 일정 및 표\n\n"
        "| 구분 | 목표 | 상태 |\n"
        "| --- | --- | --- |\n"
        "| 국내 | 강남 확장 | 완료 |\n"
        "| 해외 | [덴트링크](https://example.invalid/dentlink) | 진행중 |\n\n"
        "- [x] 상표권 검토 완료\n"
        "- [ ] 일본 상담회 확정\n\n"
        "[토글] 상세 API 안내\n"
        "  ```sql\n"
        "  SELECT 1;\n"
        "  ```\n\n"
        "<script>alert(1)</script> <img src=x onerror=alert(2)> [악성링크](javascript:alert(3))\n"
    )
    meta, body = extract_doc_metadata(raw_doc, title="제로네이트 사업 구조")
    assert meta["dept"] == "전략기획본부 (strategy)"
    assert meta["source_mode"] == "user_conn:notion"
    assert meta["source_url"].startswith("https://app.notion.com/p/")

    rendered = render_markdown_to_safe_html(body)
    html_out = rendered["html"]
    assert len(rendered["toc"]) == 2
    assert '<h2 id="sec-1" class="md-h2">' in html_out
    assert '<aside class="md-callout">' in html_out
    assert "<strong>중요</strong>" in html_out
    assert '<code class="md-inline-code">PHI</code>' in html_out
    assert '<span class="chip chip--danger">[REDACTED_PHI]</span>' in html_out
    assert '<table class="ir-table md-table">' in html_out
    assert '<li class="md-todo md-todo--done">' in html_out
    assert '<li class="md-todo md-todo--open">' in html_out
    assert '<details class="md-toggle">' in html_out
    assert '<pre class="md-code"><code>' in html_out
    assert 'href="https://example.invalid/dentlink"' in html_out

    # Strict XSS & zero-inline-style assertions
    assert "<script>" not in html_out.lower()
    assert "<img " not in html_out.lower()
    assert "javascript:" not in html_out.lower()
    assert 'style="' not in html_out.lower()
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_out

    excerpt = plain_markdown_excerpt(raw_doc, max_len=140)
    assert "[소속 부서" not in excerpt
    assert "핵심 원칙" in excerpt


def test_notion_recursive_columns_tables_toggles_and_archive_detail_route(tmp_path: Path) -> None:
    page_uuid = "4317d303-5205-80d0-9386-de57005e408d"
    col_list_uuid = "11111111-1111-1111-1111-111111111111"
    col_uuid = "22222222-2222-2222-2222-222222222222"
    table_uuid = "33333333-3333-3333-3333-333333333333"
    toggle_uuid = "44444444-4444-4444-4444-444444444444"

    def mock_transport(method: str, url: str, headers: dict[str, str], payload: dict | None) -> dict:
        if url.endswith(f"/pages/{page_uuid}"):
            return {
                "id": page_uuid,
                "url": f"https://app.notion.com/p/{page_uuid.replace('-', '')}",
                "last_edited_time": "2026-12-16T15:00:00Z",
                "properties": {
                    "title": {"type": "title", "title": [{"plain_text": "제로네이트 협업 정리"}]},
                    "진행상태": {"type": "status", "status": {"name": "진행중"}},
                },
            }
        if f"/blocks/{page_uuid}/children" in url:
            return {
                "has_more": False,
                "results": [
                    {
                        "id": "h1",
                        "type": "heading_2",
                        "heading_2": {"rich_text": [{"plain_text": "주요 안건", "annotations": {"bold": True}}]},
                    },
                    {"id": col_list_uuid, "type": "column_list", "has_children": True, "column_list": {}},
                    {"id": table_uuid, "type": "table", "has_children": True, "table": {}},
                    {
                        "id": toggle_uuid,
                        "type": "toggle",
                        "has_children": True,
                        "toggle": {"rich_text": [{"plain_text": "상세 체크리스트"}]},
                    },
                ],
            }
        if f"/blocks/{col_list_uuid}/children" in url:
            return {"has_more": False, "results": [{"id": col_uuid, "type": "column", "has_children": True, "column": {}}]}
        if f"/blocks/{col_uuid}/children" in url:
            return {
                "has_more": False,
                "results": [
                    {
                        "id": "call1",
                        "type": "callout",
                        "has_children": False,
                        "callout": {
                            "rich_text": [
                                {"plain_text": "담당자 연락처 ", "annotations": {}},
                                {"plain_text": "중요", "annotations": {"bold": True}},
                                {"plain_text": ": 010-1234-5678", "annotations": {}},
                            ]
                        },
                    }
                ],
            }
        if f"/blocks/{table_uuid}/children" in url:
            return {
                "has_more": False,
                "results": [
                    {
                        "id": "tr1",
                        "type": "table_row",
                        "table_row": {"cells": [[{"plain_text": "파트너"}], [{"plain_text": "상태"}]]},
                    },
                    {
                        "id": "tr2",
                        "type": "table_row",
                        "table_row": {"cells": [[{"plain_text": "덴트링크"}], [{"plain_text": "협의완료"}]]},
                    },
                ],
            }
        if f"/blocks/{toggle_uuid}/children" in url:
            return {
                "has_more": False,
                "results": [
                    {"id": "td1", "type": "to_do", "to_do": {"checked": True, "rich_text": [{"plain_text": "상표권 출원"}]}}
                ],
            }
        raise AssertionError(f"Unexpected call: {method} {url}")

    docs = fetch_notion_tree_live(page_uuid, token="ntn_test", transport=mock_transport)
    assert len(docs) == 1
    body_md = docs[0]["body"]
    assert "**진행상태**: 진행중" in body_md
    assert "## **주요 안건**" in body_md
    assert "[콜아웃] 담당자 연락처 **중요**: 010-1234-5678" in body_md
    assert "| 파트너 | 상태 |" in body_md
    assert "| --- | --- |" in body_md
    assert "[토글] 상세 체크리스트" in body_md
    assert "- [x] 상표권 출원" in body_md

    store, paths, app = _setup_workspace(tmp_path)
    run_res = collect_documents_for_department(
        store,
        paths,
        dept_code="strategy",
        source_mode="user_conn:notion",
        actor_user_id="ceo",
        documents=docs,
        salt=DEFAULT_DEMO_SALT,
    )
    item_id = run_res["outcomes"][0]["archive_item_id"]

    ceo_tok = _login_app(app, "ceo")
    resp = app.handle_request("GET", f"/archive/{item_id}", headers={"Cookie": f"moa_session={ceo_tok}"})
    assert resp.status == 200
    assert resp.headers["Content-Security-Policy"] == STRICT_CSP
    html = resp.body.decode("utf-8")
    assert 'style="' not in html.lower()
    assert "<script>" not in html.lower()
    assert 'id="archive-doc-rendered" class="md-prose"' in html
    assert '<table class="ir-table md-table">' in html
    assert '<aside class="md-callout">' in html
    assert '<details class="md-toggle">' in html
    assert '<li class="md-todo md-todo--done">' in html
    assert "Notion 원본 열기 ↗" in html
    assert '<nav class="md-toc' in html
    assert "[REDACTED_PHI]" in html
    assert scan_text_for_phi(html) == []


def test_notion_mcp_xml_html_table_citation_and_callout_normalization() -> None:
    raw_notion_mcp = (
        '<callout icon="📌">**회의록 원칙**\n'
        "- 어조·용어 통일\n"
        "- 핵심 의사결정 위주 기록</callout>\n"
        "## 1. IR 자료 진행 현황\n"
        "- 매출 데이터 검증 완료 [^https://app.notion.com/p/4377d303520580c1adcddf34e3bee4b9?t=12]\n\n"
        '- [x] \\[ZERONATE\\] 원가 구조 검토 (<date start="2026-12-15"/>)\n\n'
        "- [ ] 기공료\\_정산 반영\n"
        "<table><tr><td><b>구분</b></td><td><b>상태</b></td></tr>"
        "<tr><td>시리즈A IR</td><td>진행 중<br/>검토</td></tr></table>\n"
        '<toggle>참고 산식\n\t공헌이익 = 매출 - 직접원가</toggle>\n'
        "<script>alert(9)</script>"
    )
    norm = normalize_notion_markdown(raw_notion_mcp)
    assert "[^https://" not in norm
    assert "[토글] 회의록 작성 원칙 (기본 접힘)" in norm

    rendered = render_markdown_to_safe_html(norm)
    html_out = rendered["html"]
    assert rendered["todo_total"] == 2
    assert rendered["todo_done"] == 1
    assert rendered["reading_minutes"] >= 1
    assert '<table class="ir-table md-table">' in html_out
    assert "시리즈A IR" in html_out
    assert "[ZERONATE] 원가 구조 검토 (2026-12-15)" in html_out
    assert "기공료_정산 반영" in html_out
    assert '<details class="md-toggle">' in html_out
    assert "<script>" not in html_out.lower()
    assert "&lt;script&gt;alert(9)&lt;/script&gt;" in html_out

