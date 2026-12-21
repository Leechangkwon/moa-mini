"""Real headless browser E2E tests via Playwright (Chrome/Edge/Chromium): Login, Market, Excel =su+Tab+Drag+FILTER+fx+Ctrl+S & 0px Zero-CLS."""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from urllib.parse import urlencode

import pytest
from apps.core.paths import AppPaths
from apps.db.seed import DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
from apps.web.server import MoaWebApp, _ExclusiveHTTPServer, _make_handler
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS_DIR = ROOT / "contracts"
WEB_DIR = ROOT / "web"


def _launch_browser(pw):
    for kwargs in (
        {"channel": "chrome", "headless": True},
        {"channel": "msedge", "headless": True},
        {"headless": True},
    ):
        try:
            return pw.chromium.launch(**kwargs)
        except Exception:
            continue
    pytest.skip("No Chromium/Chrome/Edge binary available for Playwright E2E")


@contextmanager
def _live_server(tmp_path: Path) -> Iterator[tuple[str, DatabaseStore, MoaWebApp]]:
    paths = AppPaths.from_env({"MOA_DATA_ROOT": str(tmp_path / "data")})
    store = DatabaseStore(paths.storage_dir / "moa_mini.db")
    seed_demo_workspace(store, paths, CONTRACTS_DIR, phi_salt=DEFAULT_DEMO_SALT)
    app = MoaWebApp(
        store=store,
        paths=paths,
        contracts_dir=CONTRACTS_DIR,
        web_dir=WEB_DIR,
        phi_salt=DEFAULT_DEMO_SALT,
        jandi_webhook_token="jandi-secret-test",
        kakao_webhook_token="kakao-secret-test",
    )
    srv = _ExclusiveHTTPServer(("127.0.0.1", 0), _make_handler(app))
    port = int(srv.server_address[1])
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{port}", store, app
    finally:
        srv.shutdown()
        srv.server_close()


def _attach_error_listeners(page) -> tuple[list[str], list[str]]:
    page_errors: list[str] = []
    console_errors: list[str] = []
    page.on("pageerror", lambda err: page_errors.append(str(err)))
    page.on(
        "console",
        lambda msg: console_errors.append(msg.text)
        if msg.type == "error" and "Content Security Policy" in msg.text
        else None,
    )
    return page_errors, console_errors


def _login_as_ceo(page, base_url: str) -> None:
    page.goto(f"{base_url}/login", wait_until="domcontentloaded")
    page.fill("#login-uid", "ceo")
    page.fill("#login-pw", "MoaMiniDemo!2026")
    page.click("button.auth-submit-btn")
    page.wait_for_url("**/market**")


def _create_sample_workbook(store: DatabaseStore, app: MoaWebApp) -> str:
    ok, _, toks = store.authenticate_user("ceo", "MoaMiniDemo!2026")
    assert ok and toks is not None
    sess = store.get_session(toks["session_token"])
    assert sess is not None
    hdr = {"Cookie": f"moa_session={toks['session_token']}", "Content-Type": "application/x-www-form-urlencoded"}
    csrf = str(sess["csrf_token"])

    cr = app.handle_request(
        "POST",
        "/market/drive/create",
        headers=hdr,
        body=urlencode({"csrf_token": csrf, "kind": "workbook", "name": "E2E_자동화_테스트"}).encode("utf-8"),
    )
    assert cr.status == 303
    nid = cr.headers["Location"].split("/market/drive/")[1].split("?")[0]

    rows = [
        ["병원", "상태", "매출", "", "필터결과", "", "", ""],
        ["리팅", "완료", "300", "", "", "", "", ""],
        ["플란", "진행", "150", "", "", "", "", ""],
        ["다이트", "완료", "250", "", "", "", "", ""],
        ["모모", "완료", "100", "", "", "", "", ""],
        ["합계", "", "", "", "", "", "", ""],
        ["", "", "", "", "", "", "", ""],
        ["", "", "", "", "", "", "", ""],
    ]
    sv = app.handle_request(
        "POST",
        f"/market/drive/{nid}/save",
        headers=hdr,
        body=urlencode(
            {"csrf_token": csrf, "content_json": json.dumps({"sheets": [{"name": "Sheet1", "rows": rows}]}, ensure_ascii=False)}
        ).encode("utf-8"),
    )
    assert sv.status == 303
    return nid


def test_e2e_browser_login_market_filter_and_reports_refresh(tmp_path: Path) -> None:
    with _live_server(tmp_path) as (base_url, _store, _app), sync_playwright() as pw:
        browser = _launch_browser(pw)
        try:
            ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            page = ctx.new_page()
            page_errors, console_errors = _attach_error_listeners(page)

            _login_as_ceo(page, base_url)
            assert "/market" in page.url

            # Toggle advanced filter & execute keyword search
            adv_btn = page.locator('[data-action="toggle-adv-filter"]')
            adv_btn.click()
            assert page.locator('[data-adv-filter-panel="true"]').is_visible()
            page.fill("#mk-q", "수납")
            assert page.locator('[data-market-visible-count="true"]').inner_text().isdigit()

            # Navigate via profile menu -> /ir -> /reports -> Refresh
            page.click("summary.nav-profile-trigger")
            page.click('.nav-popover-panel a[href="/ir"]')
            page.wait_for_url("**/ir**")
            page.click('a[href="/reports"]')
            page.wait_for_url("**/reports**")
            page.click('button:has-text("실시간 마켓 원장으로 보고서 최신화")')
            page.wait_for_url("**/reports?refreshed=1**")
            assert page.locator(".alert--ok").is_visible()
            assert page.locator("svg").count() >= 1

            assert page_errors == []
            assert console_errors == []
        finally:
            browser.close()


def test_e2e_browser_excel_autocomplete_tab_mouse_drag_and_dynamic_filter_spill(tmp_path: Path) -> None:
    with _live_server(tmp_path) as (base_url, store, app), sync_playwright() as pw:
        nid = _create_sample_workbook(store, app)
        browser = _launch_browser(pw)
        try:
            ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            page = ctx.new_page()
            page_errors, console_errors = _attach_error_listeners(page)

            _login_as_ceo(page, base_url)
            page.goto(f"{base_url}/market/drive/{nid}", wait_until="domcontentloaded")
            page.wait_for_selector('[data-wb-grid-host="true"] table.wb-table td.wb-cell')

            # 1. Click C6 twice (select -> inline edit), type =su -> Intellisense -> Tab -> drag C2:C5 -> Enter -> 800
            c6 = page.locator('td.wb-cell[data-r="5"][data-c="2"]')
            c6.dblclick()
            inp = page.locator("input.wb-cell-input")
            inp.wait_for(state="visible")
            inp.fill("=su")
            pop = page.locator(".wb-cell-fn-pop")
            pop.wait_for(state="visible")
            assert "SUM(" in pop.locator('.wb-fn-item[aria-selected="true"]').inner_text()

            inp.press("Tab")
            assert inp.input_value() == "=SUM("
            assert pop.locator(".wb-fn-calltip .wb-fn-arg--active").is_visible()

            c2_box = page.locator('td.wb-cell[data-r="1"][data-c="2"]').bounding_box()
            c5_box = page.locator('td.wb-cell[data-r="4"][data-c="2"]').bounding_box()
            assert c2_box and c5_box
            page.mouse.move(c2_box["x"] + c2_box["width"] / 2, c2_box["y"] + c2_box["height"] / 2)
            page.mouse.down()
            page.mouse.move(c5_box["x"] + c5_box["width"] / 2, c5_box["y"] + c5_box["height"] / 2, steps=6)
            page.mouse.up()

            assert "=SUM(C2:C5" in inp.input_value()
            inp.press("Enter")
            assert page.locator('td.wb-cell[data-r="5"][data-c="2"]').inner_text().strip() == "800"

            # 2. Type =fil -> Tab -> =FILTER(A2:C5, (B2:B5="완료")*(C2:C5>=200), "없음") -> verify 2x3 spill
            e2 = page.locator('td.wb-cell[data-r="1"][data-c="4"]')
            e2.dblclick()
            inp = page.locator("input.wb-cell-input")
            inp.wait_for(state="visible")
            inp.fill("=fil")
            pop.wait_for(state="visible")
            inp.press("Tab")
            assert inp.input_value() == "=FILTER("
            inp.fill('=FILTER(A2:C5, (B2:B5="완료")*(C2:C5>=200), "없음")')
            inp.press("Enter")

            assert page.locator('td.wb-cell[data-r="1"][data-c="4"]').inner_text().strip() == "리팅"
            assert page.locator('td.wb-cell[data-r="1"][data-c="6"]').inner_text().strip() == "300"
            assert page.locator('td.wb-cell[data-r="2"][data-c="4"]').inner_text().strip() == "다이트"
            assert page.locator('td.wb-cell[data-r="2"][data-c="6"]').inner_text().strip() == "250"
            assert "wb-cell--spill-anchor" in (page.locator('td.wb-cell[data-r="1"][data-c="4"]').get_attribute("class") or "")
            assert "wb-cell--spilled" in (page.locator('td.wb-cell[data-r="2"][data-c="6"]').get_attribute("class") or "")

            # 3. fx Helper Dialog search & Ctrl+S async save
            page.click('[data-wb-action="open-fx-helper"]')
            fx_dlg = page.locator('dialog[data-wb-fx-dialog="true"]')
            fx_dlg.wait_for(state="visible")
            page.fill('[data-wb-fx-search="true"]', "IRR")
            assert "IRR(" in page.locator('[data-wb-fx-list="true"]').inner_text()
            fx_dlg.locator('[data-dialog-close="true"]').click()

            page.keyboard.press("Control+s")
            page.wait_for_function(
                "() => (document.querySelector('[data-wb-dirty-badge=\"true\"]')?.textContent || '').includes('저장됨 v')"
            )

            assert page_errors == []
            assert console_errors == []
        finally:
            browser.close()


def test_e2e_browser_zero_cls_layout_lock_and_mobile_touch_bars(tmp_path: Path) -> None:
    with _live_server(tmp_path) as (base_url, store, app), sync_playwright() as pw:
        nid = _create_sample_workbook(store, app)
        browser = _launch_browser(pw)
        try:
            ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            page = ctx.new_page()
            page_errors, console_errors = _attach_error_listeners(page)

            _login_as_ceo(page, base_url)
            page.goto(f"{base_url}/market/drive/{nid}", wait_until="domcontentloaded")
            page.wait_for_selector('[data-wb-grid-host="true"] table.wb-table td.wb-cell')

            cmd_strip = page.locator(".wb-command-strip")
            bot_bar = page.locator(".wb-bottom-bar")
            base_cmd = cmd_strip.bounding_box()
            base_bot = bot_bar.bounding_box()
            assert base_cmd and base_bot

            # Action 1: Multi-cell drag selection A1:C4
            a1 = page.locator('td.wb-cell[data-r="0"][data-c="0"]').bounding_box()
            c4 = page.locator('td.wb-cell[data-r="3"][data-c="2"]').bounding_box()
            assert a1 and c4
            page.mouse.move(a1["x"] + a1["width"] / 2, a1["y"] + a1["height"] / 2)
            page.mouse.down()
            page.mouse.move(c4["x"] + c4["width"] / 2, c4["y"] + c4["height"] / 2, steps=5)
            page.mouse.up()

            # Action 2: Open inline =su autocomplete popup
            page.locator('td.wb-cell[data-r="5"][data-c="2"]').dblclick()
            page.locator("input.wb-cell-input").fill("=su")
            page.locator(".wb-cell-fn-pop").wait_for(state="visible")
            page.locator("input.wb-cell-input").press("Escape")
            page.locator("input.wb-cell-input").press("Escape")

            # Action 3: Open Ctrl+F find bar
            page.keyboard.press("Control+f")
            page.locator('[data-wb-find-bar="true"]').wait_for(state="visible")

            after_cmd = cmd_strip.bounding_box()
            after_bot = bot_bar.bounding_box()
            assert after_cmd and after_bot
            assert abs(after_cmd["y"] - base_cmd["y"]) <= 0.5
            assert abs(after_cmd["height"] - base_cmd["height"]) <= 0.5
            assert abs(after_bot["y"] - base_bot["y"]) <= 0.5
            assert abs(after_bot["height"] - base_bot["height"]) <= 0.5

            # Mobile viewport check (390x844)
            page.set_viewport_size({"width": 390, "height": 844})
            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector(".wb-bottom-bar")
            mob_bot = bot_bar.bounding_box()
            assert mob_bot and mob_bot["height"] >= 42

            assert page_errors == []
            assert console_errors == []
        finally:
            browser.close()


def test_e2e_browser_mobile_pdf_reader_head_and_clickable_smart_title(tmp_path: Path) -> None:
    from urllib.request import Request, urlopen

    from apps.market.drive_vault import create_drive_folder, ingest_drive_file
    from tests.test_sprint17_smart_data_engine import _make_sample_pdf_bytes

    with _live_server(tmp_path) as (base_url, store, _app), sync_playwright() as pw:
        ceo = store.get_user_principal("ceo")
        assert ceo is not None
        fld = create_drive_folder(store, ceo, name="970 재무실", visibility="internal")
        raw_pdf = _make_sample_pdf_bytes("WeberLabs FY2025 Audit Report Summary")
        pdf_node = ingest_drive_file(
            store,
            _app.paths,
            ceo,
            filename="[연결]위버랩스_FY2025감사보고서.pdf",
            raw_bytes=raw_pdf,
            parent_id=str(fld["id"]),
            visibility="internal",
        )
        pdf_id = str(pdf_node["id"])

        browser = _launch_browser(pw)
        try:
            ctx = browser.new_context(viewport={"width": 390, "height": 844})
            page = ctx.new_page()
            page_errors, console_errors = _attach_error_listeners(page)

            _login_as_ceo(page, base_url)
            mkt_nav_box = page.locator("header.moa-nav").bounding_box()
            assert mkt_nav_box and mkt_nav_box["height"] <= 105

            cookies_list = ctx.cookies()
            sess_cookie = "; ".join(f"{c['name']}={c['value']}" for c in cookies_list)
            head_req = Request(
                f"{base_url}/market/drive/{pdf_id}/raw",
                method="HEAD",
                headers={"Cookie": sess_cookie},
            )
            with urlopen(head_req, timeout=5) as head_resp:
                assert head_resp.status == 200
                assert head_resp.headers.get("Accept-Ranges") == "bytes"

            # Smart Assistant "보고서" query renders clickable title link on mobile
            page.click('[data-action="open-smart-assistant"]')
            drawer = page.locator("#smart-assistant-drawer")
            drawer.wait_for(state="visible")
            page.fill("#smart-q-input", "보고서")
            page.click('[data-smart-submit="true"]')
            title_link = page.locator("#smart-assistant-drawer a.dir-title-link", has_text="위버랩스_FY2025감사보고서").first
            title_link.wait_for(state="visible")
            title_link.click()

            # Mobile viewport automatically shows in-app text reader panel with searchable page cards
            reader_panel = page.locator('[data-pdf-panel="reader"]')
            reader_panel.wait_for(state="visible")
            slim_nav_box = page.locator("header.moa-nav").bounding_box()
            topbar_box = page.locator(".wb-app-topbar").bounding_box()
            first_card_box = page.locator('[data-pdf-page-card="1"]').bounding_box()
            assert slim_nav_box and slim_nav_box["height"] <= 56
            assert topbar_box and topbar_box["height"] <= 56
            assert first_card_box and first_card_box["y"] <= 235

            page.click("summary.nav-profile-trigger")
            reauth_item = page.locator('.nav-profile-menu [data-dialog-open="reauth-dialog"]')
            reauth_item.wait_for(state="visible")
            page.click("summary.nav-profile-trigger")

            assert page.locator("[data-pdf-page-card]").count() >= 1
            page.fill('[data-pdf-search="true"]', "WeberLabs")
            assert "일치" in (page.locator('[data-pdf-match-badge="true"]').text_content() or "")

            assert page_errors == []
            assert console_errors == []
        finally:
            browser.close()
