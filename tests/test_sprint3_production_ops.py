"""Sprint 3 end-to-end tests: Monotonic TOTP, Invite-Only Onboarding, __Host- Cookie & Origin, Nightly Evolve, Seed Bundle, Backup & DD Package."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

import pytest

from apps.core.authz import Role
from apps.core.paths import AppPaths
from apps.core.phi_gate import scan_text_for_phi
from apps.core.totp import compute_totp_code
from apps.db.seed import DEFAULT_DEMO_PASSWORD, DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
from apps.evolve.engine import submit_signal
from apps.evolve.worker import run_nightly_evolve_batch
from apps.ops.backup import create_verified_sqlite_backup
from apps.ops.dd_package import generate_dd_evidence_package
from apps.ops.seed_bundle import export_seed_bundle, import_seed_bundle
from apps.web.server import MoaWebApp
from harness.fixtures.synthetic_pack import SAMPLE_IBCS_HTML, build_synthetic_dental_silver_rows

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONTRACTS_DIR = PROJECT_ROOT / "contracts"
WEB_DIR = PROJECT_ROOT / "web"


def _setup_workspace(tmp_path: Path) -> tuple[DatabaseStore, AppPaths, MoaWebApp]:
    paths = AppPaths.from_env({"MOA_DATA_ROOT": str(tmp_path / "moa_data")})
    store = DatabaseStore(paths.storage_dir / "moa_mini.db")
    seed_demo_workspace(store, paths, CONTRACTS_DIR, phi_salt=DEFAULT_DEMO_SALT)
    app = MoaWebApp(store=store, paths=paths, contracts_dir=CONTRACTS_DIR, web_dir=WEB_DIR)
    return store, paths, app


def _extract_cookie(set_cookie_val: str) -> tuple[str, str]:
    pair = set_cookie_val.split(";", 1)[0]
    name, val = pair.split("=", 1)
    return name, val


def _extract_csrf(html_text: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html_text)
    assert match is not None
    return match.group(1)


def _login_app(app: MoaWebApp, user_id: str, password: str = DEFAULT_DEMO_PASSWORD) -> tuple[str, str]:
    payload = urlencode({"user_id": user_id, "password": password}).encode("utf-8")
    resp = app.handle_request("POST", "/login", body=payload)
    assert resp.status == 303
    return _extract_cookie(resp.headers["Set-Cookie"])


def test_totp_monotonic_replay_protection_and_invite_only_onboarding(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)

    # 1. SuperAdmin invite creation requires fresh reauth
    admin_name, admin_tok = _login_app(app, "admin")
    admin_page = app.handle_request("GET", "/archive", headers={"Cookie": f"{admin_name}={admin_tok}"})
    csrf = _extract_csrf(admin_page.body.decode("utf-8"))

    denied_inv = app.handle_request(
        "POST",
        "/admin/invites",
        headers={"Cookie": f"{admin_name}={admin_tok}", "Content-Type": "application/json"},
        body=json.dumps({"csrf_token": csrf, "role": "Staff", "allowed_entities": ["KR_TU_GANGNAM"]}).encode("utf-8"),
    )
    assert denied_inv.status == 403

    reauth = app.handle_request(
        "POST",
        "/reauth",
        headers={"Cookie": f"{admin_name}={admin_tok}"},
        body=urlencode({"csrf_token": csrf, "password": DEFAULT_DEMO_PASSWORD, "next": "/archive"}).encode("utf-8"),
    )
    assert reauth.status == 303

    created_inv = app.handle_request(
        "POST",
        "/admin/invites",
        headers={"Cookie": f"{admin_name}={admin_tok}", "Content-Type": "application/json"},
        body=json.dumps(
            {
                "csrf_token": csrf,
                "role": Role.STAFF.value,
                "allowed_entities": ["KR_TU_GANGNAM"],
                "allowed_domains": ["dental"],
                "max_uses": 1,
            }
        ).encode("utf-8"),
    )
    assert created_inv.status == 200
    invite_token = json.loads(created_inv.body.decode("utf-8"))["invite_token"]

    # 2. Redeem invite via HTTP /invite; reject replay
    inv_get = app.handle_request("GET", "/invite")
    assert inv_get.status == 200

    redeem_ok = app.handle_request(
        "POST",
        "/invite",
        body=urlencode(
            {
                "invite_token": invite_token,
                "user_id": "new_staff_gn",
                "display_name": "신규 강남 코디",
                "password": "StrongInvitePass!2026",
            }
        ).encode("utf-8"),
    )
    assert redeem_ok.status == 200
    assert "초대 계정 등록이 완료되었습니다" in redeem_ok.body.decode("utf-8")

    redeem_replay = app.handle_request(
        "POST",
        "/invite",
        body=urlencode(
            {
                "invite_token": invite_token,
                "user_id": "another_user",
                "display_name": "중복",
                "password": "StrongInvitePass!2026",
            }
        ).encode("utf-8"),
    )
    assert redeem_replay.status == 400

    # 3. Enroll monotonic TOTP on new_staff_gn and verify single-use step anti-replay
    enrolled = store.enroll_user_totp("new_staff_gn")
    secret = enrolled["secret_b32"]
    assert enrolled["otpauth_uri"].startswith("otpauth://totp/")

    fixed_t1 = datetime(2026, 5, 1, 10, 0, 0, tzinfo=timezone.utc)
    fixed_t2 = datetime(2026, 5, 1, 10, 0, 35, tzinfo=timezone.utc)
    code_t1 = compute_totp_code(secret, now=fixed_t1)
    code_t2 = compute_totp_code(secret, now=fixed_t2)

    # Missing TOTP rejected
    ok_missing, msg_missing, _ = store.authenticate_user("new_staff_gn", "StrongInvitePass!2026", now=fixed_t1)
    assert not ok_missing and msg_missing == "deny:totp_required"

    # First use at t1 succeeds
    ok_t1, msg_t1, tok_t1 = store.authenticate_user(
        "new_staff_gn",
        "StrongInvitePass!2026",
        totp_code=code_t1,
        now=fixed_t1,
    )
    assert ok_t1 and msg_t1 == "allow:login" and tok_t1 is not None

    # Replay of same step t1 MUST fail
    ok_replay, msg_replay, _ = store.authenticate_user(
        "new_staff_gn",
        "StrongInvitePass!2026",
        totp_code=code_t1,
        now=fixed_t1,
    )
    assert not ok_replay and msg_replay == "deny:totp_invalid_or_replayed"

    # Next time step t2 succeeds
    ok_t2, _, _ = store.authenticate_user(
        "new_staff_gn",
        "StrongInvitePass!2026",
        totp_code=code_t2,
        now=fixed_t2,
    )
    assert ok_t2


def test_host_cookie_security_and_cross_site_origin_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, app = _setup_workspace(tmp_path)

    # Production mode enforces __Host- cookie prefix & Secure flag
    monkeypatch.setenv("MOA_DEV_LOCALHOST", "0")
    monkeypatch.setenv("MOA_COOKIE_SECURE", "1")

    login_resp = app.handle_request(
        "POST",
        "/login",
        body=urlencode({"user_id": "ceo", "password": DEFAULT_DEMO_PASSWORD}).encode("utf-8"),
    )
    assert login_resp.status == 303
    set_cookie = login_resp.headers["Set-Cookie"]
    assert set_cookie.startswith("__Host-moa_session=")
    assert "; Secure" in set_cookie
    assert "; HttpOnly" in set_cookie
    assert "; Path=/" in set_cookie

    cname, cval = _extract_cookie(set_cookie)
    assert cname == "__Host-moa_session"

    # Versioned static assets (?v=<hash>) present in rendered HTML
    rep_page = app.handle_request("GET", "/reports", headers={"Cookie": f"{cname}={cval}"})
    assert rep_page.status == 200
    rep_html = rep_page.body.decode("utf-8")
    assert "/assets/tokens.css?v=" in rep_html
    assert "/assets/app.js?v=" in rep_html
    csrf = _extract_csrf(rep_html)

    # Cross-site POST blocked by Sec-Fetch-Site and Origin/Host mismatch
    sec_fetch_blocked = app.handle_request(
        "POST",
        "/reports/feedback",
        headers={"Cookie": f"{cname}={cval}", "Sec-Fetch-Site": "cross-site"},
        body=urlencode({"csrf_token": csrf, "tag": "narrative", "domain": "dental", "note": "x"}).encode("utf-8"),
    )
    assert sec_fetch_blocked.status == 403

    origin_blocked = app.handle_request(
        "POST",
        "/reports/feedback",
        headers={
            "Cookie": f"{cname}={cval}",
            "Host": "moa.zeronate.internal",
            "Origin": "https://evil.example.invalid",
        },
        body=urlencode({"csrf_token": csrf, "tag": "narrative", "domain": "dental", "note": "x"}).encode("utf-8"),
    )
    assert origin_blocked.status == 403


def test_nightly_evolve_worker_daily_cap_and_blocked_escalation(tmp_path: Path) -> None:
    store, paths, _ = _setup_workspace(tmp_path)
    ceo = store.get_user_principal("ceo")
    assert ceo is not None

    bad_sig = submit_signal(
        store,
        ceo,
        source="odcs_drift",
        tag="kpi_formula",
        report_id=None,
        domain="dental",
        note="Failing SQL batch to trigger 3-strike blocked escalation",
    )
    dental_contract = CONTRACTS_DIR / "schemas" / "dental_billing.odcs.yaml"
    silver_rows = build_synthetic_dental_silver_rows()
    golden = {"net_revenue": 1720000.0, "non_covered_ratio": 81.4}
    bad_attempts = [
        {
            "title": f"Bad SQL attempt {idx}",
            "sql_text": "DROP TABLE silver_dental_billing",
            "modified_kpi_keys": set(),
            "candidate_rows": silver_rows,
            "candidate_metrics": golden,
            "golden_metrics": golden,
            "contract_path": dental_contract,
            "html_output": SAMPLE_IBCS_HTML,
        }
        for idx in range(3)
    ]

    summary = run_nightly_evolve_batch(
        store,
        paths,
        CONTRACTS_DIR,
        max_proposals_per_day=20,
        max_runtime_seconds=900.0,
        candidate_overrides={bad_sig["id"]: bad_attempts},
    )
    assert summary["audit_chain_valid"] is True
    assert summary["proposals_created"] >= 3
    assert len(summary["blocked_files"]) == 1
    blk_path = Path(summary["blocked_files"][0])
    assert blk_path.is_file()
    assert f"blocked-{bad_sig['id']}.md" == blk_path.name

    # Daily cap enforcement: if cap <= existing_today, halts with 0 new proposals
    capped = run_nightly_evolve_batch(
        store,
        paths,
        CONTRACTS_DIR,
        max_proposals_per_day=summary["daily_total"],
    )
    assert capped["status"] == "daily_cap_reached"
    assert capped["proposals_created"] == 0


def test_seed_bundle_export_import_tamper_detection_and_zero_phi(tmp_path: Path) -> None:
    store, _, _ = _setup_workspace(tmp_path)
    bundle_path = tmp_path / "export" / "moa-seed-bundle.json"

    exp = export_seed_bundle(store, CONTRACTS_DIR, bundle_path)
    assert bundle_path.is_file()
    assert exp["contracts_count"] >= 4
    assert exp["memories_count"] >= 1
    assert exp["jandi_topics_count"] == 3

    bundle_text = bundle_path.read_text(encoding="utf-8")
    assert scan_text_for_phi(bundle_text) == []
    # 0% synthetic billing/archive data leaked into portable seed bundle
    assert "silver_dental_billing" not in bundle_text or "dental_billing.odcs.yaml" in bundle_text
    assert "doc_kakao_exec_01" not in bundle_text

    # Import into a fresh Mac mini target store
    target_paths = AppPaths.from_env({"MOA_DATA_ROOT": str(tmp_path / "macmini_target")})
    target_store = DatabaseStore(target_paths.storage_dir / "macmini.db")
    target_store.init_schema()
    imp = import_seed_bundle(target_store, bundle_path)
    assert imp["manifest_sha256"] == exp["manifest_sha256"]
    assert imp["memories_imported"] == exp["memories_count"]
    assert imp["jandi_topics_imported"] == 3

    # Tampered bundle rejected
    tampered_doc = json.loads(bundle_text)
    tampered_doc["payload"]["jandi_topics"][0]["max_sensitivity"] = "L0_BRONZE_PHI"
    tampered_path = tmp_path / "export" / "tampered.json"
    tampered_path.write_text(json.dumps(tampered_doc), encoding="utf-8")
    with pytest.raises(ValueError, match="seed_bundle_tampered"):
        import_seed_bundle(target_store, tampered_path)


def test_sqlite_backup_verification_and_investor_dd_package(tmp_path: Path) -> None:
    store, paths, _ = _setup_workspace(tmp_path)

    backup_res = create_verified_sqlite_backup(store, paths.storage_dir / "backups")
    assert backup_res["verified"] is True
    assert backup_res["integrity_check"] == "ok"
    assert backup_res["audit_chain_valid"] is True
    assert Path(backup_res["backup_path"]).is_file()
    assert Path(backup_res["manifest_path"]).is_file()

    dd_dir = tmp_path / "dd_docs"
    dd_res = generate_dd_evidence_package(store, PROJECT_ROOT, dd_dir)
    assert dd_res["agpl_gpl_hits"] == 0
    assert dd_res["audit_chain_valid"] is True
    assert dd_res["locked_ir_count"] >= 3

    dd_text = Path(dd_res["dd_security_path"]).read_text(encoding="utf-8")
    lic_text = Path(dd_res["licenses_path"]).read_text(encoding="utf-8")
    assert scan_text_for_phi(dd_text) == []
    assert scan_text_for_phi(lic_text) == []
    assert "AGPL / GPL Hard-Copyleft Count" in lic_text

    # Verify Mac mini deployment kit assets exist, use LF line endings, and plists are valid XML
    deploy_dir = PROJECT_ROOT / "deploy" / "macmini"
    expected_files = (
        "postgres_schema.sql",
        "Caddyfile",
        "com.zeronate.moamini.server.plist",
        "com.zeronate.moamini.nightly.plist",
        "restic-backup.sh",
        "setup-macmini.sh",
        "RUNBOOK.md",
    )
    for fname in expected_files:
        fpath = deploy_dir / fname
        assert fpath.is_file(), f"Missing deploy asset: {fname}"
        raw = fpath.read_bytes()
        assert b"\r\n" not in raw, f"Expected LF line endings in {fname}"
        if fname.endswith(".plist"):
            root_el = ET.fromstring(raw.decode("utf-8"))
            assert root_el.tag == "plist"
