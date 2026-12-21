"""Sprint 8 Official Telegram Team/Group Chat Connector (Bot API + Desktop Export Backfill) tests."""

from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path
from urllib.parse import urlencode

import pytest
from apps.archive.search import get_archive_item, search_archive
from apps.connectors.base import validate_official_url
from apps.connectors.collector import get_collector_stats
from apps.connectors.telegram import (
    bind_telegram_chat_department,
    extract_telegram_export_upload,
    get_telegram_bot_status,
    import_telegram_export_for_department,
    list_telegram_chats,
    load_telegram_bot_token,
    save_telegram_bot_token,
    sync_telegram_updates,
)
from apps.connectors.telegram import test_telegram_bot_live as verify_telegram_bot_live
from apps.core.paths import AppPaths
from apps.core.phi_gate import scan_text_for_phi
from apps.db.seed import DEFAULT_DEMO_PASSWORD, DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
from apps.web.server import MoaWebApp

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONTRACTS_DIR = PROJECT_ROOT / "contracts"
WEB_DIR = PROJECT_ROOT / "web"

SAMPLE_TG_TOKEN = "999999999:AAFakeTelegramBotTokenForLocalTestOnly"


def _setup_workspace(tmp_path: Path, *, telegram_transport=None) -> tuple[DatabaseStore, AppPaths, MoaWebApp]:
    paths = AppPaths.from_env({"MOA_DATA_ROOT": str(tmp_path / "moa_data")})
    store = DatabaseStore(paths.storage_dir / "moa_mini.db")
    seed_demo_workspace(store, paths, CONTRACTS_DIR, phi_salt=DEFAULT_DEMO_SALT)
    app = MoaWebApp(
        store=store,
        paths=paths,
        contracts_dir=CONTRACTS_DIR,
        web_dir=WEB_DIR,
        telegram_transport=telegram_transport,
    )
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
    boundary = "----MoaMiniTelegramBoundary7f8a9b"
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


def test_telegram_host_boundary_token_scrub_and_get_me(tmp_path: Path) -> None:
    assert validate_official_url("https://api.telegram.org/bot123/getMe").startswith("https://api.telegram.org/")
    with pytest.raises(ValueError, match="unofficial_connector_host"):
        validate_official_url("https://unofficial-tg-proxy.example/bot123/getUpdates")

    paths = AppPaths.from_env({"MOA_DATA_ROOT": str(tmp_path / "moa_data")})
    save_telegram_bot_token(paths, SAMPLE_TG_TOKEN)
    assert load_telegram_bot_token(paths) == SAMPLE_TG_TOKEN
    status = get_telegram_bot_status(paths)
    assert status["configured"] is True
    assert status["source"] == "local_config"
    assert SAMPLE_TG_TOKEN not in status["masked"]

    def fake_ok_transport(method: str, url: str, headers: dict, payload: dict | None) -> dict:
        assert method == "POST"
        assert url.endswith("/getMe")
        return {
            "ok": True,
            "result": {
                "id": 999999999,
                "is_bot": True,
                "first_name": "TU Strategy Archive Bot",
                "username": "tu_archive_bot",
                "can_read_all_group_messages": True,
            },
        }

    info = verify_telegram_bot_live(SAMPLE_TG_TOKEN, transport=fake_ok_transport)
    assert info["ok"] is True
    assert info["username"] == "tu_archive_bot"
    assert info["can_read_all_group_messages"] is True

    def fake_err_transport(method: str, url: str, headers: dict, payload: dict | None) -> dict:
        raise RuntimeError(f"http_401 for {url} token={SAMPLE_TG_TOKEN}")

    with pytest.raises(RuntimeError) as exc_info:
        verify_telegram_bot_live(SAMPLE_TG_TOKEN, transport=fake_err_transport)
    assert SAMPLE_TG_TOKEN not in str(exc_info.value)
    assert "[REDACTED_TOKEN]" in str(exc_info.value)

    save_telegram_bot_token(paths, "")
    assert get_telegram_bot_status(paths)["configured"] is False


def test_telegram_sync_dedup_topics_phi_scrub_and_pseudonymize(tmp_path: Path) -> None:
    store, paths, _ = _setup_workspace(tmp_path)
    save_telegram_bot_token(paths, SAMPLE_TG_TOKEN)

    batch_1 = [
        {
            "update_id": 1001,
            "my_chat_member": {
                "chat": {"id": -1001987654321, "title": "TU 전략기획 본부방", "type": "supergroup"},
                "new_chat_member": {"status": "member"},
            },
        },
        {
            "update_id": 1002,
            "message": {
                "message_id": 10,
                "date": 1797390000,  # 2026-12-16 14:40 KST
                "chat": {"id": -1001987654321, "title": "TU 전략기획 본부방", "type": "supergroup", "is_forum": True},
                "message_thread_id": 77,
                "from": {"id": 501, "first_name": "이창권", "username": "pkdkak"},
                "text": "제로네이트 IR Q1 일정 확정 진행합니다. 참고: https://tudentalclinic.com/ko",
                "reply_to_message": {
                    "message_id": 1,
                    "forum_topic_created": {"name": "IR실사"},
                },
            },
        },
        {
            "update_id": 1003,
            "message": {
                "message_id": 11,
                "date": 1797390600,
                "chat": {"id": -1001987654321, "title": "TU 전략기획 본부방", "type": "supergroup", "is_forum": True},
                "message_thread_id": 77,
                "from": {"id": 502, "first_name": "김전략"},
                "text": "환자 연락처 010-5555-7777 은 마스킹되어야 하고\n비밀번호 secret_pw_999 라인은 자동 가림",
            },
        },
    ]
    batch_2 = [
        # Duplicate message_id=10 + new message_id=12 on the exact same date & topic
        batch_1[1],
        {
            "update_id": 1004,
            "message": {
                "message_id": 12,
                "date": 1797391200,
                "chat": {"id": -1001987654321, "title": "TU 전략기획 본부방", "type": "supergroup", "is_forum": True},
                "message_thread_id": 77,
                "from": {"id": 503, "first_name": "박재무"},
                "text": "자료 공유 승인 완료.",
            },
        },
    ]
    call_log: list[int | None] = []

    def fake_transport(method: str, url: str, headers: dict, payload: dict | None) -> dict:
        if url.endswith("/getUpdates"):
            off = (payload or {}).get("offset")
            call_log.append(off)
            if off is None:
                return {"ok": True, "result": batch_1}
            if off == 1004:
                return {"ok": True, "result": batch_2[1:]}
            return {"ok": True, "result": []}
        raise AssertionError(f"unexpected url: {url}")

    # First sync discovers chats without auto-binding
    res1 = sync_telegram_updates(
        store,
        paths,
        token=SAMPLE_TG_TOKEN,
        actor_user_id="admin",
        salt=DEFAULT_DEMO_SALT,
        auto_bind_dept=False,
        transport=fake_transport,
    )
    assert res1["chats_discovered"] == 2  # root -1001987654321 + topic -1001987654321:77
    assert res1["messages_saved"] == 2
    assert res1["runs"] == []  # unbound yet
    assert "-1001987654321:77" in res1["unbound_chats"]

    # Bind topic to strategy and flush existing messages
    bind_telegram_chat_department(
        store,
        chat_key="-1001987654321:77",
        dept_code="strategy",
        actor_user_id="admin",
        pseudonymize_speakers=False,
    )
    from apps.connectors.telegram import flush_telegram_chat_to_archive

    flush_run = flush_telegram_chat_to_archive(
        store,
        paths,
        chat_key="-1001987654321:77",
        actor_user_id="admin",
        salt=DEFAULT_DEMO_SALT,
    )
    assert flush_run is not None
    assert flush_run["inserted_count"] == 1

    # Second sync fetches update 1004 -> updates existing daily doc in place (no duplicate items)
    res2 = sync_telegram_updates(
        store,
        paths,
        token=SAMPLE_TG_TOKEN,
        actor_user_id="admin",
        salt=DEFAULT_DEMO_SALT,
        auto_bind_dept=False,
        transport=fake_transport,
    )
    assert res2["runs"] and res2["runs"][0]["updated_count"] == 1
    assert res2["runs"][0]["inserted_count"] == 0

    ceo = store.get_user_principal("ceo")
    assert ceo is not None
    tg_docs = search_archive(store, ceo, "", source_type="telegram", dept_code="strategy")
    assert len(tg_docs) == 1
    item_id = tg_docs[0]["id"]
    item_rec = get_archive_item(store, ceo, item_id)
    assert item_rec is not None
    silver_text = item_rec["body_clean"]
    assert "010-5555-7777" not in silver_text
    assert "secret_pw_999" not in silver_text
    assert "[REDACTED_PHI]" in silver_text
    assert "[보안 정책상 계정/비밀번호 포함 라인 자동 가림]" in silver_text
    assert "https://tudentalclinic.com/ko" in silver_text
    assert "이창권 (@pkdkak)" in silver_text
    assert "박재무" in silver_text
    assert not scan_text_for_phi(silver_text)

    # Toggle speaker pseudonymization and re-flush -> speakers masked to pt_...
    bind_telegram_chat_department(
        store,
        chat_key="-1001987654321:77",
        dept_code="strategy",
        actor_user_id="admin",
        pseudonymize_speakers=True,
    )
    flush2 = flush_telegram_chat_to_archive(
        store,
        paths,
        chat_key="-1001987654321:77",
        actor_user_id="admin",
        salt=DEFAULT_DEMO_SALT,
    )
    assert flush2 is not None and flush2["updated_count"] == 1
    tg_docs_after = search_archive(store, ceo, "", source_type="telegram", dept_code="strategy")
    assert len(tg_docs_after) == 1 and tg_docs_after[0]["id"] == item_id
    item_after = get_archive_item(store, ceo, item_id)
    assert item_after is not None
    silver_pseudo = item_after["body_clean"]
    assert "이창권" not in silver_pseudo
    assert "pt_" in silver_pseudo


def test_telegram_desktop_export_zip_backfill_and_cross_dept_block(tmp_path: Path) -> None:
    store, paths, _ = _setup_workspace(tmp_path)

    desktop_json = {
        "name": "브랜드마케팅 팀방",
        "type": "private_supergroup",
        "id": 2233445566,
        "messages": [
            {
                "id": 501,
                "type": "message",
                "date_unixtime": "1797390000",
                "from": "홍길동",
                "text": [
                    "티유치과 12월 캠페인 진행 ",
                    {"type": "bold", "text": "확정"},
                    " 공지 ",
                    {"type": "link", "text": "https://tudentalclinic.com/ko"},
                ],
            },
            {
                "id": 502,
                "type": "service",
                "date_unixtime": "1797390005",
                "text": "pinned message",
            },
        ],
    }

    parsed = extract_telegram_export_upload("result.json", json.dumps(desktop_json).encode("utf-8"))
    assert len(parsed) == 1
    assert parsed[0]["chat_key"] == "-1002233445566"  # Normalized to Bot API supergroup format

    # Package as .zip export and import into brand_mkt
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("ChatExport_brand/result.json", json.dumps(desktop_json, ensure_ascii=False))
    exp_res = import_telegram_export_for_department(
        store,
        paths,
        filename="ChatExport_brand.zip",
        raw_bytes=zbuf.getvalue(),
        dept_code="brand_mkt",
        actor_user_id="hq_ops",
        salt=DEFAULT_DEMO_SALT,
    )
    assert exp_res["chats_imported"] == 1
    assert exp_res["messages_saved"] == 1
    assert exp_res["runs"][0]["inserted_count"] == 1

    # Cross-department import of the exact same room into strategy must be blocked
    with pytest.raises(ValueError, match="cross_dept_telegram_chat:-1002233445566:brand_mkt"):
        import_telegram_export_for_department(
            store,
            paths,
            filename="result.json",
            raw_bytes=json.dumps(desktop_json).encode("utf-8"),
            dept_code="strategy",
            actor_user_id="admin",
            salt=DEFAULT_DEMO_SALT,
        )

    # Live Bot API message with same supergroup ID merges cleanly without touching brand_mkt ownership
    def fake_tg(method: str, url: str, headers: dict, payload: dict | None) -> dict:
        return {
            "ok": True,
            "result": [
                {
                    "update_id": 2001,
                    "message": {
                        "message_id": 503,
                        "date": 1797393600,
                        "chat": {"id": -1002233445566, "title": "브랜드마케팅 팀방", "type": "supergroup"},
                        "from": {"id": 601, "first_name": "김마케터"},
                        "text": "시안 최종 승인 완료.",
                        "reply_to_message": {"message_id": 501},
                    },
                }
            ],
        }

    sync_res = sync_telegram_updates(
        store,
        paths,
        token=SAMPLE_TG_TOKEN,
        actor_user_id="hq_ops",
        salt=DEFAULT_DEMO_SALT,
        transport=fake_tg,
    )
    assert sync_res["runs"][0]["dept_code"] == "brand_mkt"
    assert sync_res["runs"][0]["updated_count"] == 1
    chats = list_telegram_chats(store)
    target = [c for c in chats if c["chat_key"] == "-1002233445566"][0]
    assert target["message_count"] == 2


def test_http_telegram_collector_account_flow_and_rbac(tmp_path: Path) -> None:
    def fake_transport(method: str, url: str, headers: dict, payload: dict | None) -> dict:
        if url.endswith("/getMe"):
            return {
                "ok": True,
                "result": {
                    "id": 777111,
                    "is_bot": True,
                    "first_name": "MOA Team Bot",
                    "username": "moa_team_bot",
                    "can_read_all_group_messages": True,
                },
            }
        if url.endswith("/getUpdates"):
            return {
                "ok": True,
                "result": [
                    {
                        "update_id": 3001,
                        "message": {
                            "message_id": 101,
                            "date": 1797390000,
                            "chat": {"id": -1003344556677, "title": "강남점 운영 단톡방", "type": "supergroup"},
                            "from": {"id": 801, "first_name": "이팀장"},
                            "text": "5월 상담 프로토콜 합의 완료.",
                        },
                    }
                ],
            }
        raise AssertionError(f"unexpected url: {url}")

    store, _, app = _setup_workspace(tmp_path, telegram_transport=fake_transport)

    # Investor denied
    inv_hdr = {"Cookie": f"moa_session={_login_app(app, 'investor_vc')}"}
    assert app.handle_request("GET", "/collector", headers=inv_hdr).status == 403

    adm_hdr = {"Cookie": f"moa_session={_login_app(app, 'admin')}"}

    # 1. Create personal telegram connection on /account, test & collect
    acc_html = app.handle_request("GET", "/account", headers=adm_hdr).body.decode("utf-8")
    assert 'value="telegram"' in acc_html
    acc_csrf = _extract_csrf(acc_html)
    r_conn = app.handle_request(
        "POST",
        "/account/connections",
        headers=adm_hdr,
        body=urlencode(
            {
                "csrf_token": acc_csrf,
                "provider": "telegram",
                "connection_label": "강남점 단톡방 봇",
                "dept_code": "clinical_gangnam",
                "account_hint": "@moa_team_bot",
                "root_resource_id": "-1003344556677",
                "secret_value": SAMPLE_TG_TOKEN,
            }
        ).encode("utf-8"),
    )
    assert r_conn.status == 303

    acc2_html = app.handle_request("GET", "/account", headers=adm_hdr).body.decode("utf-8")
    m_cid = re.search(r"/account/connections/(uconn_[a-z0-9]+)/test", acc2_html)
    assert m_cid is not None
    conn_id = m_cid.group(1)

    r_test = app.handle_request(
        "POST",
        f"/account/connections/{conn_id}/test",
        headers=adm_hdr,
        body=urlencode({"csrf_token": _extract_csrf(acc2_html)}).encode("utf-8"),
    )
    assert r_test.status == 303
    acc3_html = app.handle_request("GET", "/account", headers=adm_hdr).body.decode("utf-8")
    assert "@moa_team_bot" in acc3_html

    r_collect = app.handle_request(
        "POST",
        f"/account/connections/{conn_id}/collect",
        headers=adm_hdr,
        body=urlencode({"csrf_token": _extract_csrf(acc3_html)}).encode("utf-8"),
    )
    assert r_collect.status == 303
    assert "/collector?run=" in r_collect.headers["Location"]

    # 2. Investor denied workspace telegram endpoints too
    inv_sync = app.handle_request(
        "POST",
        "/collector/telegram/sync",
        headers=inv_hdr,
        body=urlencode({"csrf_token": _extract_csrf(app.handle_request("GET", "/ir", headers=inv_hdr).body.decode("utf-8"))}).encode("utf-8"),
    )
    assert inv_sync.status == 403

    # 3. Verify /collector renders telegram chats table & /archive?source=telegram + detail Markdown viewer work
    col_html = app.handle_request("GET", "/collector", headers=adm_hdr).body.decode("utf-8")
    assert "강남점 운영 단톡방" in col_html
    assert "-1003344556677" in col_html
    assert 'style="' not in col_html.lower()

    # Upload JSON backfill for another dept via HTTP multipart
    col_csrf = _extract_csrf(col_html)
    r_tok = app.handle_request(
        "POST",
        "/collector/telegram/bot-token",
        headers=adm_hdr,
        body=urlencode({"csrf_token": col_csrf, "bot_token": SAMPLE_TG_TOKEN}).encode("utf-8"),
    )
    assert r_tok.status == 303
    assert get_collector_stats(store)["unique_doc_count"] >= 1

    json_payload = json.dumps(
        {
            "name": "데이터팀 주간 회의방",
            "type": "private_supergroup",
            "id": 99887766,
            "messages": [
                {
                    "id": 1,
                    "type": "message",
                    "date_unixtime": "1797390000",
                    "from": "데이터리드",
                    "text": "KPI 스냅샷 자동화 진행 완료.",
                }
            ],
        },
        ensure_ascii=False,
    ).encode("utf-8")
    ctype, mbody = _build_multipart(
        {"csrf_token": col_csrf, "dept_code": "data_team"},
        {"telegram_export": ("result.json", json_payload)},
    )
    r_up = app.handle_request(
        "POST",
        "/collector/telegram/upload-export",
        headers={**adm_hdr, "Content-Type": ctype},
        body=mbody,
    )
    assert r_up.status == 303
    assert "/collector?run=" in r_up.headers["Location"]

    arch_resp = app.handle_request("GET", "/archive?source=telegram", headers=adm_hdr)
    assert arch_resp.status == 200
    arch_html = arch_resp.body.decode("utf-8")
    assert "강남점 운영 단톡방" in arch_html
    assert "데이터팀 주간 회의방" in arch_html

    m_item = re.search(r'/archive/(telegram_[a-f0-9]+)"', arch_html)
    assert m_item is not None
    detail_resp = app.handle_request("GET", f"/archive/{m_item.group(1)}", headers=adm_hdr)
    assert detail_resp.status == 200
    detail_html = detail_resp.body.decode("utf-8")
    assert "md-prose" in detail_html
    assert "대화 타임라인" in detail_html
    assert 'style="' not in detail_html.lower()
