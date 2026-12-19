"""Sprint 2 end-to-end tests: Hash-chained audit, Connectors, JANDI Topic Ceiling, Kakao Biz/Export, OAuth PKCE, 6-tool MCP."""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urlencode

import pytest

from apps.archive.search import search_archive
from apps.connectors.base import validate_official_url
from apps.connectors.daou import (
    build_synthetic_daou_messages,
    format_daou_smtp_notice,
    sync_daou_messages,
)
from apps.connectors.figma import build_synthetic_figma_files, sync_figma_designs
from apps.connectors.kakao import parse_kakao_txt_export
from apps.connectors.notion import build_synthetic_notion_pages, sync_notion_pages
from apps.connectors.otp import issue_messenger_otp
from apps.core.authz import Sensitivity
from apps.core.paths import AppPaths
from apps.core.phi_gate import scan_text_for_phi
from apps.db.seed import DEFAULT_DEMO_PASSWORD, DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
from apps.evolve.engine import list_signals
from apps.mcp.oauth import compute_pkce_s256
from apps.web.server import MoaWebApp
from harness.fixtures.synthetic_pack import _make_valid_rrn

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONTRACTS_DIR = PROJECT_ROOT / "contracts"
WEB_DIR = PROJECT_ROOT / "web"


def _setup_workspace(
    tmp_path: Path,
    *,
    jandi_token: str | None = "jandi-secret-token",
    kakao_token: str | None = "kakao-secret-token",
) -> tuple[DatabaseStore, AppPaths, MoaWebApp]:
    paths = AppPaths.from_env({"MOA_DATA_ROOT": str(tmp_path / "moa_data")})
    store = DatabaseStore(paths.storage_dir / "moa_mini.db")
    seed_demo_workspace(store, paths, CONTRACTS_DIR, phi_salt=DEFAULT_DEMO_SALT)
    app = MoaWebApp(
        store=store,
        paths=paths,
        contracts_dir=CONTRACTS_DIR,
        web_dir=WEB_DIR,
        phi_salt=DEFAULT_DEMO_SALT,
        jandi_webhook_token=jandi_token,
        kakao_webhook_token=kakao_token,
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


def _issue_pkce_token(
    app: MoaWebApp,
    user_id: str,
    scopes: list[str],
    *,
    client_id: str = "antigravity-mcp",
) -> str:
    cookie = _login_app(app, user_id)
    page = app.handle_request("GET", "/archive", headers={"Cookie": f"moa_session={cookie}"})
    csrf = _extract_csrf(page.body.decode("utf-8"))

    verifier = f"verifier-{user_id}-moa-mini-pkce-s256-test-0123456789abcdef"
    challenge = compute_pkce_s256(verifier)

    auth_resp = app.handle_request(
        "POST",
        "/api/oauth/authorize",
        headers={"Cookie": f"moa_session={cookie}", "Content-Type": "application/json"},
        body=json.dumps(
            {
                "csrf_token": csrf,
                "client_id": client_id,
                "scope": " ".join(scopes),
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        ).encode("utf-8"),
    )
    assert auth_resp.status == 200
    code = json.loads(auth_resp.body.decode("utf-8"))["code"]

    tok_resp = app.handle_request(
        "POST",
        "/api/oauth/token",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {
                "client_id": client_id,
                "code": code,
                "code_verifier": verifier,
            }
        ).encode("utf-8"),
    )
    assert tok_resp.status == 200
    return str(json.loads(tok_resp.body.decode("utf-8"))["access_token"])


def test_hash_chained_audit_log_and_tamper_detection(tmp_path: Path) -> None:
    store, _, _ = _setup_workspace(tmp_path)
    initial = store.verify_audit_chain()
    assert initial["valid"] is True
    assert initial["count"] > 0

    store.log_audit("ceo", "test_action", "report", "rep-1", "allow:ok", {"k": 1})
    after = store.verify_audit_chain()
    assert after["valid"] is True
    assert after["count"] == initial["count"] + 1

    # Tamper a historical audit row and verify chain detects exact broken_id
    with store.connection() as conn:
        first_id = int(conn.execute("SELECT MIN(id) AS min_id FROM audit_logs").fetchone()["min_id"])
        conn.execute("UPDATE audit_logs SET decision_code = 'tampered:evil' WHERE id = :id", {"id": first_id})

    tampered = store.verify_audit_chain()
    assert tampered["valid"] is False
    assert tampered["broken_id"] == first_id


def test_notion_figma_daou_connectors_phi_redaction_and_loop_d(tmp_path: Path) -> None:
    store, paths, _ = _setup_workspace(tmp_path)

    # Official URL allowlist checks (R5)
    assert validate_official_url("https://api.notion.com/v1/pages").startswith("https://")
    assert validate_official_url("https://api.figma.com/v1/files/abc").startswith("https://")
    with pytest.raises(ValueError, match="unofficial_or_insecure_scheme"):
        validate_official_url("http://127.0.0.1:8080/hook")
    with pytest.raises(ValueError, match="unofficial_connector_host"):
        validate_official_url("https://evil.example.invalid/exfiltrate")

    # Notion incremental sync + PHI stripping
    n1 = sync_notion_pages(store, paths, build_synthetic_notion_pages(), salt=DEFAULT_DEMO_SALT)
    assert n1["items_synced"] == 2
    n2 = sync_notion_pages(store, paths, build_synthetic_notion_pages(), salt=DEFAULT_DEMO_SALT)
    assert n2["items_synced"] == 0

    ceo = store.get_user_principal("ceo")
    assert ceo is not None
    notion_hits = search_archive(store, ceo, "제로네이트 상담 스크립트", source_type="notion")
    assert len(notion_hits) >= 1
    assert scan_text_for_phi(notion_hits[0]["summary"]) == []
    assert "[REDACTED_PHI]" in notion_hits[0]["summary"]

    # Figma sync + Loop D mismatch auto-signal
    before_sigs = len(list_signals(store))
    f1 = sync_figma_designs(store, paths, build_synthetic_figma_files(), salt=DEFAULT_DEMO_SALT)
    assert f1["items_synced"] == 2
    assert len(f1["mismatches"]) == 1
    assert f1["mismatches"][0]["metric"] == "mso_revenue_krw"
    assert sync_figma_designs(store, paths, build_synthetic_figma_files(), salt=DEFAULT_DEMO_SALT)["items_synced"] == 0

    sigs = list_signals(store)
    assert len(sigs) == before_sigs + 1
    assert sigs[0]["source"] == "figma_mismatch"

    # Daou IMAP incremental sync (including raw RFC822 .eml) + SMTP notice boundaries
    daou_msgs = build_synthetic_daou_messages()
    raw_eml = (
        b"Subject: =?utf-8?b?64uk7JqwIOyImOyaqSDrtoTsnqXsmqkg7YWM7Iqk7Yq4?=\r\n"
        b"From: approver@example.invalid\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        b"Gangnam approval line test 010-0000-8888.\r\n"
    )
    daou_msgs.append(
        {
            "uid": 1003,
            "raw_eml": raw_eml,
            "domain": "dental",
            "entity_id": "KR_TU_GANGNAM",
            "sensitivity": Sensitivity.L2_ENTITY_RESTRICTED.value,
        }
    )
    d1 = sync_daou_messages(store, paths, daou_msgs, salt=DEFAULT_DEMO_SALT)
    assert d1["items_synced"] == 3
    assert sync_daou_messages(store, paths, daou_msgs, salt=DEFAULT_DEMO_SALT)["items_synced"] == 0

    with pytest.raises(ValueError, match="deny:smtp_l0_phi_blocked"):
        format_daou_smtp_notice(
            recipient_email="ceo@example.invalid",
            subject="L0 blocked",
            summary_lines=["x"],
            report_link="/reports",
            sensitivity=Sensitivity.L0_BRONZE_PHI,
        )

    l1_notice = format_daou_smtp_notice(
        recipient_email="ceo@example.invalid",
        subject="L1 M&A Draft Updated",
        summary_lines=["Secret salary 999,999,999"],
        report_link="/archive",
        sensitivity=Sensitivity.L1_CONFIDENTIAL,
    )
    assert l1_notice["link_only"] is True
    assert "999,999,999" not in l1_notice["body"]

    with pytest.raises(ValueError, match="phi_leak_blocked_outbound"):
        format_daou_smtp_notice(
            recipient_email="lead@example.invalid",
            subject="Daily Flash",
            summary_lines=[f"Patient RRN {_make_valid_rrn(4)}"],
            report_link="/reports",
            sensitivity=Sensitivity.L2_ENTITY_RESTRICTED,
        )


def test_jandi_otp_binding_slash_commands_and_topic_ceiling(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)

    # Wrong webhook token rejected
    bad_tok = app.handle_request(
        "POST",
        "/api/webhooks/jandi",
        headers={"Content-Type": "application/json"},
        body=json.dumps({"token": "wrong", "topicId": "topic_all_hands", "writerEmail": "x@y", "text": "/요약"}).encode("utf-8"),
    )
    assert bad_tok.status == 401

    # Unbound JANDI user rejected cleanly
    unbound = app.handle_request(
        "POST",
        "/api/webhooks/jandi",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {"token": "jandi-secret-token", "topicId": "topic_all_hands", "writerEmail": "ceo@jandi.test", "text": "/찾기 기공료"}
        ).encode("utf-8"),
    )
    assert unbound.status == 401

    # Bind CEO & Gangnam Lead with single-use 6-digit OTPs
    ceo = store.get_user_principal("ceo")
    gn_lead = store.get_user_principal("gangnam_lead")
    assert ceo is not None and gn_lead is not None

    ceo_otp = issue_messenger_otp(store, ceo, "jandi")["otp_code"]
    gn_otp = issue_messenger_otp(store, gn_lead, "jandi")["otp_code"]

    bind_ceo = app.handle_request(
        "POST",
        "/api/webhooks/jandi",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {"token": "jandi-secret-token", "topicId": "topic_all_hands", "writerEmail": "ceo@jandi.test", "text": f"/인증 {ceo_otp}"}
        ).encode("utf-8"),
    )
    assert bind_ceo.status == 200

    # OTP replay rejected
    replay_ceo = app.handle_request(
        "POST",
        "/api/webhooks/jandi",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {"token": "jandi-secret-token", "topicId": "topic_all_hands", "writerEmail": "ceo@jandi.test", "text": f"/인증 {ceo_otp}"}
        ).encode("utf-8"),
    )
    assert replay_ceo.status == 401

    bind_gn = app.handle_request(
        "POST",
        "/api/webhooks/jandi",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {"token": "jandi-secret-token", "topicId": "topic_gangnam_ops", "writerEmail": "gn@jandi.test", "text": f"/인증 {gn_otp}"}
        ).encode("utf-8"),
    )
    assert bind_gn.status == 200

    # Topic Ceiling: CEO in L3 topic_all_hands gets link-only for L2 /찾기 and /요약 (NO financial numbers)
    ceil_search = app.handle_request(
        "POST",
        "/api/webhooks/jandi",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {"token": "jandi-secret-token", "topicId": "topic_all_hands", "writerEmail": "ceo@jandi.test", "text": "/찾기 기공료"}
        ).encode("utf-8"),
    )
    ceil_search_json = json.loads(ceil_search.body.decode("utf-8"))
    assert ceil_search_json["decision_code"] == "topic_ceiling_exceeded_link_only"
    assert "토픽 권한 상한 초과" in ceil_search_json["body"]

    ceil_summary = app.handle_request(
        "POST",
        "/api/webhooks/jandi",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {"token": "jandi-secret-token", "topicId": "topic_all_hands", "writerEmail": "ceo@jandi.test", "text": "/요약"}
        ).encode("utf-8"),
    )
    ceil_sum_json = json.loads(ceil_summary.body.decode("utf-8"))
    assert ceil_sum_json["decision_code"] == "topic_ceiling_exceeded_link_only"
    assert "₩" not in ceil_sum_json["body"]

    # Gangnam Lead in topic_gangnam_ops (L2 KR_TU_GANGNAM) gets /요약, /기록 (PHI stripped), /피드백; denied /승인목록
    gn_summary = app.handle_request(
        "POST",
        "/api/webhooks/jandi",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {"token": "jandi-secret-token", "topicId": "topic_gangnam_ops", "writerEmail": "gn@jandi.test", "text": "/요약"}
        ).encode("utf-8"),
    )
    gn_sum_json = json.loads(gn_summary.body.decode("utf-8"))
    assert gn_sum_json["decision_code"] == "allow:jandi_summary_dental"
    assert "KR_TU_GANGNAM" in gn_sum_json["body"]
    assert "₩" in gn_sum_json["body"]

    gn_record = app.handle_request(
        "POST",
        "/api/webhooks/jandi",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {
                "token": "jandi-secret-token",
                "topicId": "topic_gangnam_ops",
                "writerEmail": "gn@jandi.test",
                "text": "/기록 강남점 상담실 연락 010-0000-7878 및 수납 안내 점검 완료",
            }
        ).encode("utf-8"),
    )
    assert json.loads(gn_record.body.decode("utf-8"))["decision_code"] == "allow:jandi_recorded"

    gn_feedback = app.handle_request(
        "POST",
        "/api/webhooks/jandi",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {
                "token": "jandi-secret-token",
                "topicId": "topic_gangnam_ops",
                "writerEmail": "gn@jandi.test",
                "text": "/피드백 item_add 재방문율 추이 그래프 추가 요청",
            }
        ).encode("utf-8"),
    )
    assert json.loads(gn_feedback.body.decode("utf-8"))["decision_code"] == "allow:jandi_feedback"

    gn_approve = app.handle_request(
        "POST",
        "/api/webhooks/jandi",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {"token": "jandi-secret-token", "topicId": "topic_gangnam_ops", "writerEmail": "gn@jandi.test", "text": "/승인목록"}
        ).encode("utf-8"),
    )
    assert gn_approve.status == 403

    # CEO in L2 topic_exec_board sees /승인목록
    ceo_approve = app.handle_request(
        "POST",
        "/api/webhooks/jandi",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {"token": "jandi-secret-token", "topicId": "topic_exec_board", "writerEmail": "ceo@jandi.test", "text": "/승인목록"}
        ).encode("utf-8"),
    )
    ceo_app_json = json.loads(ceo_approve.body.decode("utf-8"))
    assert ceo_app_json["decision_code"] == "allow:jandi_approval_list"
    assert "ASP USD" in ceo_app_json["body"]


def test_kakao_txt_export_and_biz_channel_otp_skill(tmp_path: Path) -> None:
    store, paths, app = _setup_workspace(tmp_path)

    rrn = _make_valid_rrn(9)
    raw_txt = (
        f"[김원장] [오전 9:10] 강남점 5월 제로네이트 패키지 확정 진행합니다. 문의 010-0000-9999\n"
        f"2026. 4. 21. 오후 2:15, 이팀장 : 환자 참고번호 {rrn} 삭제 후 보고서 반영 합의\n"
    )
    exp = parse_kakao_txt_export(
        store,
        paths,
        filename="gangnam_chat_export.txt",
        raw_text=raw_txt,
        domain="dental",
        entity_id="KR_TU_GANGNAM",
        sensitivity=Sensitivity.L2_ENTITY_RESTRICTED,
        salt=DEFAULT_DEMO_SALT,
    )
    assert exp["messages_parsed"] == 2
    assert exp["speakers_pseudonymized"] == 2
    assert exp["decisions_found"] == 2

    gn_lead = store.get_user_principal("gangnam_lead")
    investor = store.get_user_principal("investor_vc")
    assert gn_lead is not None and investor is not None
    hits = search_archive(store, gn_lead, "제로네이트 패키지", source_type="kakao")
    assert len(hits) == 1
    assert scan_text_for_phi(hits[0]["summary"]) == []
    assert rrn not in hits[0]["summary"]

    # Official Kakao Biz Channel 1:1 OTP skill
    inv_otp = issue_messenger_otp(store, investor, "kakao")["otp_code"]
    gn_otp = issue_messenger_otp(store, gn_lead, "kakao")["otp_code"]

    inv_bind = app.handle_request(
        "POST",
        "/api/webhooks/kakao",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {"token": "kakao-secret-token", "userRequest": {"user": {"id": "kk_inv_1"}, "utterance": f"인증 {inv_otp}"}}
        ).encode("utf-8"),
    )
    assert inv_bind.status == 200

    inv_sum = app.handle_request(
        "POST",
        "/api/webhooks/kakao",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {"token": "kakao-secret-token", "userRequest": {"user": {"id": "kk_inv_1"}, "utterance": "요약"}}
        ).encode("utf-8"),
    )
    inv_json = json.loads(inv_sum.body.decode("utf-8"))
    assert inv_json["meta"]["decision_code"] == "allow:kakao_ir_summary"
    assert "공개 IR 요약" in inv_json["template"]["outputs"][0]["simpleText"]["text"]

    inv_fb = app.handle_request(
        "POST",
        "/api/webhooks/kakao",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {"token": "kakao-secret-token", "userRequest": {"user": {"id": "kk_inv_1"}, "utterance": "피드백 투자자메모"}}
        ).encode("utf-8"),
    )
    assert inv_fb.status == 403

    app.handle_request(
        "POST",
        "/api/webhooks/kakao",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {"token": "kakao-secret-token", "userRequest": {"user": {"id": "kk_gn_1"}, "utterance": f"인증 {gn_otp}"}}
        ).encode("utf-8"),
    )
    gn_sum = app.handle_request(
        "POST",
        "/api/webhooks/kakao",
        headers={"Content-Type": "application/json"},
        body=json.dumps(
            {"token": "kakao-secret-token", "userRequest": {"user": {"id": "kk_gn_1"}, "utterance": "요약"}}
        ).encode("utf-8"),
    )
    gn_json = json.loads(gn_sum.body.decode("utf-8"))
    assert gn_json["meta"]["decision_code"] == "allow:kakao_clinic_summary"
    assert "KR_TU_GANGNAM" in gn_json["template"]["outputs"][0]["simpleText"]["text"]


def test_oauth_pkce_and_scoped_6_mcp_tools(tmp_path: Path) -> None:
    _, _, app = _setup_workspace(tmp_path)

    # 1. Reject plain PKCE method & wrong verifier & replay
    ceo_cookie = _login_app(app, "ceo")
    csrf = _extract_csrf(
        app.handle_request("GET", "/archive", headers={"Cookie": f"moa_session={ceo_cookie}"}).body.decode("utf-8")
    )
    plain_resp = app.handle_request(
        "POST",
        "/api/oauth/authorize",
        headers={"Cookie": f"moa_session={ceo_cookie}", "Content-Type": "application/json"},
        body=json.dumps(
            {
                "csrf_token": csrf,
                "client_id": "mcp-cli",
                "scope": "archive.read",
                "code_challenge": "plain-challenge-0123456789abcdefghijklmnopqrstuvwxyz",
                "code_challenge_method": "plain",
            }
        ).encode("utf-8"),
    )
    assert plain_resp.status == 400

    verifier = "pkce-verifier-secret-0123456789abcdefghijklmnopqrstuvwxyz"
    good_auth = app.handle_request(
        "POST",
        "/api/oauth/authorize",
        headers={"Cookie": f"moa_session={ceo_cookie}", "Content-Type": "application/json"},
        body=json.dumps(
            {
                "csrf_token": csrf,
                "client_id": "mcp-cli",
                "scope": "archive.read",
                "code_challenge": compute_pkce_s256(verifier),
                "code_challenge_method": "S256",
            }
        ).encode("utf-8"),
    )
    code = json.loads(good_auth.body.decode("utf-8"))["code"]

    bad_ver = app.handle_request(
        "POST",
        "/api/oauth/token",
        headers={"Content-Type": "application/json"},
        body=json.dumps({"client_id": "mcp-cli", "code": code, "code_verifier": "wrong-" + verifier}).encode("utf-8"),
    )
    assert bad_ver.status == 400

    ok_tok = app.handle_request(
        "POST",
        "/api/oauth/token",
        headers={"Content-Type": "application/json"},
        body=json.dumps({"client_id": "mcp-cli", "code": code, "code_verifier": verifier}).encode("utf-8"),
    )
    assert ok_tok.status == 200
    narrow_token = json.loads(ok_tok.body.decode("utf-8"))["access_token"]

    # Replay code must fail
    replay_tok = app.handle_request(
        "POST",
        "/api/oauth/token",
        headers={"Content-Type": "application/json"},
        body=json.dumps({"client_id": "mcp-cli", "code": code, "code_verifier": verifier}).encode("utf-8"),
    )
    assert replay_tok.status == 400

    # Narrow-scoped token only lists archive_search and fails kpi_query
    list_narrow = app.handle_request(
        "POST",
        "/api/mcp/rpc",
        headers={"Authorization": f"Bearer {narrow_token}", "Content-Type": "application/json"},
        body=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode("utf-8"),
    )
    assert [t["name"] for t in json.loads(list_narrow.body.decode("utf-8"))["result"]["tools"]] == ["archive_search"]

    denied_kpi = app.handle_request(
        "POST",
        "/api/mcp/rpc",
        headers={"Authorization": f"Bearer {narrow_token}", "Content-Type": "application/json"},
        body=json.dumps(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "kpi_query", "arguments": {"kind": "mso"}}}
        ).encode("utf-8"),
    )
    assert denied_kpi.status == 403

    # 2. Full-scoped CEO token executes initialize + all 6 tools
    ceo_token = _issue_pkce_token(
        app,
        "ceo",
        ["archive.read", "reports.read", "evolve.read", "evolve.write", "ir.read"],
    )
    ceo_hdrs = {"Authorization": f"Bearer {ceo_token}", "Content-Type": "application/json"}

    init_resp = app.handle_request(
        "POST",
        "/api/mcp/rpc",
        headers=ceo_hdrs,
        body=json.dumps({"jsonrpc": "2.0", "id": 10, "method": "initialize"}).encode("utf-8"),
    )
    assert init_resp.status == 200

    list_all = app.handle_request(
        "POST",
        "/api/mcp/rpc",
        headers=ceo_hdrs,
        body=json.dumps({"jsonrpc": "2.0", "id": 11, "method": "tools/list"}).encode("utf-8"),
    )
    assert len(json.loads(list_all.body.decode("utf-8"))["result"]["tools"]) == 6

    for idx, (tname, targs) in enumerate(
        [
            ("archive_search", {"query": "제로네이트"}),
            ("kpi_query", {"kind": "mso"}),
            ("report_snapshot_get", {"report_type": "daily_flash"}),
            ("feedback_submit", {"tag": "narrative", "domain": "mso", "note": "MCP feedback signal test"}),
            ("evolve_status_list", {}),
            ("ir_lineage_verify", {}),
        ],
        start=20,
    ):
        resp = app.handle_request(
            "POST",
            "/api/mcp/rpc",
            headers=ceo_hdrs,
            body=json.dumps(
                {"jsonrpc": "2.0", "id": idx, "method": "tools/call", "params": {"name": tname, "arguments": targs}}
            ).encode("utf-8"),
        )
        assert resp.status == 200
        payload = json.loads(resp.body.decode("utf-8"))["result"]["structuredContent"]
        assert scan_text_for_phi(json.dumps(payload, ensure_ascii=False)) == []
        if tname == "ir_lineage_verify":
            assert payload["verified"] is True
            assert payload["audit_chain_valid"] is True

    # 3. ClinicLead token cannot access JP_TOKYO_01 or IR lineage
    gn_token = _issue_pkce_token(app, "gangnam_lead", ["archive.read", "reports.read", "ir.read"])
    gn_hdrs = {"Authorization": f"Bearer {gn_token}", "Content-Type": "application/json"}
    cross_entity = app.handle_request(
        "POST",
        "/api/mcp/rpc",
        headers=gn_hdrs,
        body=json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 30,
                "method": "tools/call",
                "params": {"name": "kpi_query", "arguments": {"kind": "dental", "entity_id": "JP_TOKYO_01"}},
            }
        ).encode("utf-8"),
    )
    assert cross_entity.status == 403

    # 4. Investor token can run ir_lineage_verify & archive_search (L4 locked only), denied kpi_query & feedback_submit
    inv_token = _issue_pkce_token(app, "investor_vc", ["archive.read", "reports.read", "evolve.write", "ir.read"])
    inv_hdrs = {"Authorization": f"Bearer {inv_token}", "Content-Type": "application/json"}
    inv_ir = app.handle_request(
        "POST",
        "/api/mcp/rpc",
        headers=inv_hdrs,
        body=json.dumps(
            {"jsonrpc": "2.0", "id": 40, "method": "tools/call", "params": {"name": "ir_lineage_verify", "arguments": {}}}
        ).encode("utf-8"),
    )
    assert inv_ir.status == 200
    assert json.loads(inv_ir.body.decode("utf-8"))["result"]["structuredContent"]["verified"] is True

    inv_kpi = app.handle_request(
        "POST",
        "/api/mcp/rpc",
        headers=inv_hdrs,
        body=json.dumps(
            {"jsonrpc": "2.0", "id": 41, "method": "tools/call", "params": {"name": "kpi_query", "arguments": {"kind": "mso"}}}
        ).encode("utf-8"),
    )
    assert inv_kpi.status == 403

    inv_fb = app.handle_request(
        "POST",
        "/api/mcp/rpc",
        headers=inv_hdrs,
        body=json.dumps(
            {"jsonrpc": "2.0", "id": 42, "method": "tools/call", "params": {"name": "feedback_submit", "arguments": {"note": "x"}}}
        ).encode("utf-8"),
    )
    assert inv_fb.status == 403


def test_messenger_web_ui_rbac_and_strict_csp(tmp_path: Path) -> None:
    _, _, app = _setup_workspace(tmp_path)

    ceo_tok = _login_app(app, "ceo")
    ceo_cookie = {"Cookie": f"moa_session={ceo_tok}"}
    page = app.handle_request("GET", "/messenger", headers=ceo_cookie)
    assert page.status == 200
    assert "default-src 'self'" in page.headers["Content-Security-Policy"]
    html_text = page.body.decode("utf-8")
    assert "SHA-256 감사 체인 무결성: 정상" in html_text
    csrf = _extract_csrf(html_text)

    # Sync connectors via UI form
    sync_resp = app.handle_request(
        "POST",
        "/messenger/sync",
        headers=ceo_cookie,
        body=urlencode({"csrf_token": csrf}).encode("utf-8"),
    )
    assert sync_resp.status == 303

    # Issue OTP via UI form
    otp_resp = app.handle_request(
        "POST",
        "/messenger/otp",
        headers=ceo_cookie,
        body=urlencode({"csrf_token": csrf, "channel": "jandi"}).encode("utf-8"),
    )
    assert otp_resp.status == 200
    assert "1회용 메신저 OTP 발급 완료" in otp_resp.body.decode("utf-8")

    # Kakao .txt import via UI form
    kk_resp = app.handle_request(
        "POST",
        "/messenger/kakao-import",
        headers=ceo_cookie,
        body=urlencode(
            {
                "csrf_token": csrf,
                "filename": "ui_kakao.txt",
                "raw_text": "[원장] [오전 10:00] 보철 안내 확정 진행합니다.",
            }
        ).encode("utf-8"),
    )
    assert kk_resp.status == 303

    # Investor and ExternalPartner denied on /messenger
    inv_tok = _login_app(app, "investor_vc")
    assert app.handle_request("GET", "/messenger", headers={"Cookie": f"moa_session={inv_tok}"}).status == 403

    partner_tok = _login_app(app, "partner_design")
    assert app.handle_request("GET", "/messenger", headers={"Cookie": f"moa_session={partner_tok}"}).status == 403
