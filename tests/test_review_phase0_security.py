"""Phase 0 regression tests covering critical security, authz, immutability, hook, and CLI fixes."""

from __future__ import annotations

import hashlib
import json
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from apps.archive.scanner import ingest_raw_file
from apps.connectors.base import record_messenger_event
from apps.connectors.collector import ensure_default_departments
from apps.connectors.jandi import handle_jandi_webhook
from apps.connectors.kakao import handle_kakao_biz_webhook
from apps.connectors.otp import consume_messenger_otp, issue_messenger_otp
from apps.core.authz import Role, Sensitivity, UserPrincipal, build_visible_where_clause
from apps.core.paths import AppPaths
from apps.db.seed import DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
from apps.reports.builder import build_ir_pack_snapshot, lock_ir_snapshot
from apps.web.server import MoaWebApp, run_server

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS_DIR = ROOT / "contracts"
WEB_DIR = ROOT / "web"


def _setup_workspace(tmp_path: Path) -> tuple[DatabaseStore, AppPaths, MoaWebApp]:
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
    return store, paths, app


def _login_headers(store: DatabaseStore, user_id: str, password: str = "MoaMiniDemo!2026", reauth: bool = False) -> dict[str, str]:
    ok, code, toks = store.authenticate_user(user_id, password)
    assert ok and toks is not None, f"login failed for {user_id}: {code}"
    if reauth:
        store.mark_reauth(toks["session_token"], password)
    return {"Cookie": f"moa_session={toks['session_token']}"}


def test_jandi_and_kakao_webhooks_fail_closed_without_token(tmp_path: Path) -> None:
    store, paths, _ = _setup_workspace(tmp_path)
    jandi_resp = handle_jandi_webhook(
        store,
        paths,
        {"topicId": "topic_all_hands", "writerEmail": "ceo@zeronate.local", "text": "/요약"},
        salt=DEFAULT_DEMO_SALT,
        expected_token=None,
    )
    assert jandi_resp["status"] == 401
    assert jandi_resp["decision_code"] == "deny:webhook_token_unconfigured"

    kakao_resp = handle_kakao_biz_webhook(
        store,
        {"userRequest": {"user": {"id": "k1"}, "utterance": "요약"}},
        expected_token=None,
    )
    assert kakao_resp["status"] == 401
    assert kakao_resp["meta"]["decision_code"] == "deny:webhook_token_unconfigured"


def test_jandi_record_never_downgrades_l1_to_l3(tmp_path: Path) -> None:
    store, paths, _ = _setup_workspace(tmp_path)
    with store.connection() as conn:
        conn.execute(
            "INSERT INTO jandi_topics (topic_id, topic_name, max_sensitivity, allowed_entity_id, updated_at) "
            "VALUES ('topic_exec_l1', '임원 대외비', :sens, NULL, '2026-12-19T00:00:00+00:00')",
            {"sens": Sensitivity.L1_CONFIDENTIAL.value},
        )
    admin = store.get_user_principal("admin")
    assert admin is not None
    otp = issue_messenger_otp(store, admin, "jandi")
    ok, _, _ = consume_messenger_otp(
        store, channel="jandi", external_user_id="admin@zeronate.local", otp_code=otp["otp_code"]
    )
    assert ok is True

    res = handle_jandi_webhook(
        store,
        paths,
        {
            "topicId": "topic_exec_l1",
            "writerEmail": "admin@zeronate.local",
            "text": "/기록 이사회 극비 메모 테스트",
            "token": "jandi-secret-test",
        },
        salt=DEFAULT_DEMO_SALT,
        expected_token="jandi-secret-test",
    )
    assert res["decision_code"] == "allow:jandi_recorded"
    with store.connection() as conn:
        row = conn.execute(
            "SELECT sensitivity FROM archive_items WHERE source_type = 'jandi' ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    assert row is not None
    assert row["sensitivity"] == Sensitivity.L1_CONFIDENTIAL.value


def test_collector_filters_runs_and_blocks_idor(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ensure_default_departments(store)
    with store.connection() as conn:
        conn.execute(
            "INSERT INTO collector_runs "
            "(id, dept_code, source_mode, actor_user_id, total_seen, inserted_count, updated_count, "
            "skipped_unchanged, skipped_cross_dept, skipped_duplicate_content, skipped_security, detail_json, created_at) "
            "VALUES ('run_fin_secret', 'finance', 'api', 'ceo', 1, 1, 0, 0, 0, 0, 0, "
            "'[{\"title\":\"SECRET_MNA_DECK\"}]', '2026-12-19T00:00:00+00:00')"
        )
    # Create a Staff user scoped to dental/gangnam
    admin = store.get_user_principal("admin", reauth_fresh=True)
    assert admin is not None
    ok, _ = store.admin_create_user(
        admin,
        user_id="staff_gn_test",
        display_name="강남 스태프",
        role=Role.STAFF,
        password="TestPassword!123",
        allowed_entities=("KR_TU_GANGNAM",),
        allowed_domains=("dental",),
    )
    assert ok is True
    staff_hdr = _login_headers(store, "staff_gn_test", password="TestPassword!123")
    resp = app.handle_request("GET", "/collector?run=run_fin_secret", headers=staff_hdr)
    assert resp.status == 403 or "SECRET_MNA_DECK" not in resp.body.decode("utf-8")


def test_authz_sql_excludes_expired_and_domain_mismatch() -> None:
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    expired_exec = UserPrincipal(
        "u_exp", Role.EXECUTIVE, expires_at=now - timedelta(minutes=5), reauth_fresh=True
    )
    sql_exp, _ = build_visible_where_clause(expired_exec, now=now)
    assert sql_exp == "1 = 0"

    hq_mkt = UserPrincipal(
        "u_mkt",
        Role.HQ_MANAGER,
        allowed_entities=frozenset({"*"}),
        allowed_domains=frozenset({"marketing"}),
    )
    sql_hq, params_hq = build_visible_where_clause(hq_mkt, now=now)
    assert "domain" in sql_hq
    assert "marketing" in params_hq.values()


def test_locked_snapshot_and_archive_immutable(tmp_path: Path) -> None:
    store, paths, _ = _setup_workspace(tmp_path)
    ceo_fresh = store.get_user_principal("ceo", reauth_fresh=True)
    assert ceo_fresh is not None
    draft = build_ir_pack_snapshot(store, period="2026-05", lang="ko", currency="KRW")
    ok, _ = lock_ir_snapshot(store, ceo_fresh, draft["id"])
    assert ok is True

    # Re-building same ID must not overwrite or unlock
    rebuilt = build_ir_pack_snapshot(store, period="2026-05", lang="ko", currency="KRW")
    with store.connection() as conn:
        row = conn.execute(
            "SELECT is_locked, locked_at FROM report_snapshots WHERE id = :id",
            {"id": draft["id"]},
        ).fetchone()
    assert row is not None and row["is_locked"] == 1 and row["locked_at"] is not None
    assert rebuilt["id"] == draft["id"]

    # Re-locking an already locked snapshot fails
    ok2, code2 = lock_ir_snapshot(store, ceo_fresh, draft["id"])
    assert ok2 is False and code2 == "deny:already_locked"

    # Direct SQLite tampering on locked snapshot blocked by trigger
    with pytest.raises(Exception):
        with store.connection() as conn:
            conn.execute(
                "UPDATE report_snapshots SET title = 'tampered' WHERE id = :id",
                {"id": draft["id"]},
            )

    # Locked archive item cannot be overwritten via ingest_raw_file
    ingest_raw_file(
        store,
        paths,
        item_id="locked_doc_01",
        source_type="manual",
        domain="ops",
        entity_id=None,
        sensitivity=Sensitivity.L3_INTERNAL,
        title="원본 제목",
        filename="orig.md",
        raw_bytes="원본 본문".encode("utf-8"),
        salt=DEFAULT_DEMO_SALT,
        is_locked=True,
    )
    with pytest.raises(ValueError, match="locked"):
        ingest_raw_file(
            store,
            paths,
            item_id="locked_doc_01",
            source_type="manual",
            domain="ops",
            entity_id=None,
            sensitivity=Sensitivity.L3_INTERNAL,
            title="덮어쓰기 제목",
            filename="new.md",
            raw_bytes="덮어쓰기 본문".encode("utf-8"),
            salt=DEFAULT_DEMO_SALT,
            is_locked=False,
        )


def test_record_messenger_event_redacts_inbound_phi(tmp_path: Path) -> None:
    store, _, _ = _setup_workspace(tmp_path)
    evt = record_messenger_event(
        store,
        channel="jandi",
        direction="inbound",
        topic_id="topic_all_hands",
        external_user_id="ceo@zeronate.local",
        user_id="ceo",
        command="/찾기",
        request_text="/찾기 010-1234-5678 연락처",
        response_text="검색 완료",
        decision_code="allow:ok",
    )
    assert "010-1234-5678" not in evt["request_text"]
    with store.connection() as conn:
        row = conn.execute("SELECT request_text FROM messenger_events WHERE id = :id", {"id": evt["id"]}).fetchone()
    assert row is not None and "010-1234-5678" not in row["request_text"]


def test_otp_hmac_attempt_cap_and_single_use(tmp_path: Path) -> None:
    store, _, _ = _setup_workspace(tmp_path)
    ceo = store.get_user_principal("ceo")
    assert ceo is not None
    issued = issue_messenger_otp(store, ceo, "jandi")
    raw_unsalted = hashlib.sha256(issued["otp_code"].encode("utf-8")).hexdigest()
    with store.connection() as conn:
        row = conn.execute("SELECT code_hash FROM messenger_otp_challenges").fetchone()
    assert row is not None and row["code_hash"] != raw_unsalted

    for _ in range(5):
        ok, code, _ = consume_messenger_otp(
            store, channel="jandi", external_user_id="ceo@zeronate.local", otp_code="000000" if issued["otp_code"] != "000000" else "999999"
        )
        assert ok is False

    # Even the real OTP is now invalidated after 5 failed attempts
    ok_after, code_after, _ = consume_messenger_otp(
        store, channel="jandi", external_user_id="ceo@zeronate.local", otp_code=issued["otp_code"]
    )
    assert ok_after is False
    assert "invalid" in code_after or "locked" in code_after or "used" in code_after


def test_open_redirect_backslash_blocked(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr = _login_headers(store, "ceo")
    csrf = store.get_session(ceo_hdr["Cookie"].split("=", 1)[1])["csrf_token"]  # type: ignore[index]
    resp = app.handle_request(
        "POST",
        "/reauth",
        headers={**ceo_hdr, "Content-Type": "application/x-www-form-urlencoded"},
        body=f"csrf_token={csrf}&password=MoaMiniDemo%212026&next=%2F%5Cevil.com".encode("utf-8"),
    )
    assert resp.status == 303
    assert resp.headers["Location"] == "/archive"


def test_run_server_prod_fails_closed_without_phi_salt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MOA_DATA_ROOT", str(tmp_path / "prod_data"))
    monkeypatch.setenv("MOA_DEV_LOCALHOST", "0")
    monkeypatch.delenv("PHI_SALT_HEX", raising=False)
    monkeypatch.delenv("MOA_PHI_SALT", raising=False)
    with pytest.raises(RuntimeError, match="PHI_SALT_HEX"):
        run_server(host="127.0.0.1", port=0)


def test_safe_gate_blocks_actual_bronze_and_aliases() -> None:
    gate_js = ROOT / ".agents" / "scripts" / "safe-gate.js"
    blocked_cmds = [
        "Get-Content data/archive/bronze/secret.txt",
        "cat data/archive/phi-vault/master.key",
        "rm -r -f /",
        "ri -Recurse C:\\",
        "git push origin +main",
        "python -c \"open('.env').read()\"",
    ]
    for cmd in blocked_cmds:
        payload = json.dumps({"toolCall": {"args": {"CommandLine": cmd}}})
        proc = subprocess.run(["node", str(gate_js)], input=payload, text=True, capture_output=True, check=False)
        out = json.loads(proc.stdout.strip())
        assert out["decision"] == "deny", f"expected deny for: {cmd}, got: {out}"

    allow_payload = json.dumps({"toolCall": {"args": {"CommandLine": "python harness/runner.py"}}})
    allow_proc = subprocess.run(["node", str(gate_js)], input=allow_payload, text=True, capture_output=True, check=False)
    assert json.loads(allow_proc.stdout.strip())["decision"] == "allow"


def test_justfile_has_no_python_c_shell() -> None:
    just_text = (ROOT / "justfile").read_text(encoding="utf-8")
    assert 'set shell := ["python", "-c"]' not in just_text


def test_admin_user_escalation_blocked_and_sessions_revoked(tmp_path: Path) -> None:
    store, _, _ = _setup_workspace(tmp_path)
    exec_limited = UserPrincipal(
        "exec_limited",
        Role.EXECUTIVE,
        allowed_entities=frozenset({"KR_TU_GANGNAM"}),
        allowed_domains=frozenset({"dental"}),
    )
    ok_esc, code_esc = store.admin_create_user(
        exec_limited,
        user_id="esc_user_01",
        display_name="상승 테스트",
        role=Role.HQ_MANAGER,
        password="TestPassword!123",
        allowed_entities=("*",),
        allowed_domains=("confidential",),
    )
    assert ok_esc is False and code_esc == "deny:privilege_escalation"

    admin = store.get_user_principal("admin", reauth_fresh=True)
    assert admin is not None
    ok_create, _ = store.admin_create_user(
        admin,
        user_id="victim_01",
        display_name="대상",
        role=Role.STAFF,
        password="TestPassword!123",
        allowed_entities=("KR_TU_GANGNAM",),
        allowed_domains=("dental",),
    )
    assert ok_create is True
    ok_login, _, sess = store.authenticate_user("victim_01", "TestPassword!123")
    assert ok_login and sess is not None
    assert store.get_session(sess["session_token"]) is not None
    ok_upd, _ = store.admin_update_user(
        admin,
        target_user_id="victim_01",
        display_name="대상",
        role=Role.STAFF,
        allowed_entities=("KR_TU_GANGNAM",),
        allowed_domains=("dental",),
        is_active=True,
        reset_password="NewPassword!456",
    )
    assert ok_upd is True
    assert store.get_session(sess["session_token"]) is None


def test_audit_chain_concurrent_writes_stay_valid(tmp_path: Path) -> None:
    store, _, _ = _setup_workspace(tmp_path)
    errors: list[Exception] = []

    def writer(tid: int) -> None:
        try:
            for i in range(10):
                store.log_audit(f"u_{tid}", "concurrent_test", "obj", f"{tid}_{i}", "allow:ok", {"i": i})
        except Exception as exc:  # pragma: no cover - captured for assertion
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(t,)) for t in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert store.verify_audit_chain()["valid"] is True
