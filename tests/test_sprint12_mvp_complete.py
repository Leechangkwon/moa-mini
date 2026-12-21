"""Sprint 12 TDD suite: MVP Phase 1 & 2 Gates (Focused Shell/Nav, 5-Tier Buttons, Vault Lifecycle, Multi-Upload, Trash, PDF/Image Viewer)."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

from apps.core.paths import AppPaths
from apps.db.seed import DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
from apps.web.server import MoaWebApp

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


def _auth(store: DatabaseStore, uid: str, pw: str = "MoaMiniDemo!2026") -> tuple[dict[str, str], str]:
    ok, code, toks = store.authenticate_user(uid, pw)
    assert ok and toks is not None, f"login failed: {uid}: {code}"
    sess = store.get_session(toks["session_token"])
    assert sess is not None
    return {"Cookie": f"moa_session={toks['session_token']}"}, str(sess["csrf_token"])


def _form_post(app: MoaWebApp, path: str, headers: dict[str, str], fields: dict[str, str]):
    hdrs = {**headers, "Content-Type": "application/x-www-form-urlencoded"}
    return app.handle_request("POST", path, headers=hdrs, body=urlencode(fields).encode("utf-8"))


def _multipart_multi_body(
    fields: dict[str, str],
    files: list[tuple[str, str, bytes, str]],
) -> tuple[str, bytes]:
    boundary = "----MoaSprint12Boundary998877"
    parts: list[bytes] = []
    for k, v in fields.items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8")
        )
    for field_name, filename, content, mime_type in files:
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
                f"Content-Type: {mime_type}\r\n\r\n"
            ).encode("utf-8")
            + content
            + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return f"multipart/form-data; boundary={boundary}", b"".join(parts)


def test_mvp_g1_g2_focused_nav_market_landing_and_profile_popover(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)

    # Login page matches TU Light / MARTH Dark theme tokens without forcing MARTH logo in light mode
    login_page = app.handle_request("GET", "/login")
    assert login_page.status == 200
    login_html = login_page.body.decode("utf-8")
    assert "auth-unified-card__badge" in login_html
    assert "brand-logo-tu" in login_html
    tokens_css = (WEB_DIR / "assets" / "tokens.css").read_text(encoding="utf-8")
    assert ".auth-unified-card__brand .brand-logo-tu {\n  display: none;" not in tokens_css

    # Login redirects internal users straight to /market
    login_resp = app.handle_request(
        "POST",
        "/login",
        body=urlencode({"user_id": "ceo", "password": "MoaMiniDemo!2026"}).encode("utf-8"),
    )
    assert login_resp.status == 303
    assert login_resp.headers["Location"] == "/market"

    ceo_hdr, _ = _auth(store, "ceo")
    root_resp = app.handle_request("GET", "/", headers=ceo_hdr)
    assert root_resp.status == 302
    assert root_resp.headers["Location"] == "/market"

    mkt_resp = app.handle_request("GET", "/market", headers=ceo_hdr)
    assert mkt_resp.status == 200
    html_txt = mkt_resp.body.decode("utf-8")
    assert "fab-messenger" not in html_txt
    assert "빠른 피드백 · 질문" not in html_txt
    assert 'href="/reports"' not in html_txt
    assert "nav-profile-menu" in html_txt
    assert 'data-action="toggle-theme"' in html_txt
    assert 'data-action="toggle-contrast"' in html_txt
    assert 'href="/account"' in html_txt
    assert 'href="/users"' in html_txt


def test_mvp_g4_create_multiupload_rename_move_trash_restore_purge(tmp_path: Path) -> None:
    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, ceo_csrf = _auth(store, "ceo")
    gn_hdr, _ = _auth(store, "gangnam_lead")

    # 1. Create folder A and folder B
    f_a = _form_post(app, "/market/drive/folder", ceo_hdr, {"csrf_token": ceo_csrf, "name": "100 기획실", "visibility": "restricted"})
    assert f_a.status == 303
    fid_a = parse_qs(urlparse(f_a.headers["Location"]).query)["folder"][0]

    f_b = _form_post(app, "/market/drive/folder", ceo_hdr, {"csrf_token": ceo_csrf, "name": "200 아카이브", "visibility": "restricted"})
    assert f_b.status == 303
    fid_b = parse_qs(urlparse(f_b.headers["Location"]).query)["folder"][0]

    # Subfolder inside A -> verify cyclic move of A into sub-A is blocked (400)
    f_sub = _form_post(
        app,
        "/market/drive/folder",
        ceo_hdr,
        {"csrf_token": ceo_csrf, "parent_id": fid_a, "name": "110 하위", "visibility": "restricted"},
    )
    assert f_sub.status == 303
    fid_sub = parse_qs(urlparse(f_sub.headers["Location"]).query)["folder"][0]

    cyc = _form_post(
        app,
        "/market/drive/bulk",
        ceo_hdr,
        {"csrf_token": ceo_csrf, "action": "move", "node_ids": fid_a, "target_parent_id": fid_sub},
    )
    assert cyc.status == 400

    # 2. + 새로 만들기: blank workbook, document, presentation
    for kind, marker in (("workbook", "data-wb-editor=\"true\""), ("document", "data-tab-target=\"doc-edit\""), ("presentation", "data-ppt-editor=\"true\"")):
        cr = _form_post(app, "/market/drive/create", ceo_hdr, {"csrf_token": ceo_csrf, "parent_id": fid_a, "kind": kind})
        assert cr.status == 303
        nid = urlparse(cr.headers["Location"]).path.rsplit("/", 1)[-1]
        ed = app.handle_request("GET", f"/market/drive/{nid}", headers=ceo_hdr)
        assert ed.status == 200
        assert marker in ed.body.decode("utf-8")

    # 3. Multi-file upload (.pdf, .png, .hwp binary) in a single POST
    sample_pdf = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n2 0 obj\n<< /Type /Pages /Count 1 >>\nendobj\n%%EOF\n"
    sample_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    sample_hwp = b"HWP binary sample bytes 2026"
    ctype, body = _multipart_multi_body(
        {"csrf_token": ceo_csrf, "parent_id": fid_a},
        [
            ("drive_file", "IR_요약보고서.pdf", sample_pdf, "application/pdf"),
            ("drive_file", "조직도_초안.png", sample_png, "image/png"),
            ("drive_file", "공문_원본.hwp", sample_hwp, "application/octet-stream"),
        ],
    )
    up = app.handle_request("POST", "/market/drive/upload", headers={**ceo_hdr, "Content-Type": ctype}, body=body)
    assert up.status == 303
    assert "uploaded_count=3" in up.headers["Location"]

    # Find PDF node id from folder A listing
    list_a = app.handle_request("GET", f"/market/drive?folder={fid_a}", headers=ceo_hdr)
    assert list_a.status == 200
    list_a_html = list_a.body.decode("utf-8")
    assert "IR_요약보고서.pdf" in list_a_html
    assert "조직도_초안.png" in list_a_html
    assert "공문_원본.hwp" in list_a_html

    with store.connection() as conn:
        pdf_row = conn.execute("SELECT id FROM archive_nodes WHERE name = 'IR_요약보고서.pdf'").fetchone()
        assert pdf_row is not None
        pdf_id = str(pdf_row["id"])

    # 4. In-app PDF viewer + /raw inline streaming with SAMEORIGIN + ACL block
    pdf_view = app.handle_request("GET", f"/market/drive/{pdf_id}", headers=ceo_hdr)
    assert pdf_view.status == 200
    assert 'class="pdf-viewer-frame"' in pdf_view.body.decode("utf-8")

    pdf_raw = app.handle_request("GET", f"/market/drive/{pdf_id}/raw", headers=ceo_hdr)
    assert pdf_raw.status == 200
    assert pdf_raw.content_type == "application/pdf"
    assert pdf_raw.body == sample_pdf
    assert pdf_raw.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in pdf_raw.headers["Content-Security-Policy"]
    assert pdf_raw.headers["Content-Disposition"].startswith("inline;")

    # Unshared user is blocked from /raw (403)
    assert app.handle_request("GET", f"/market/drive/{pdf_id}/raw", headers=gn_hdr).status == 403

    # 5. Rename preserves extension (.pdf)
    ren = _form_post(
        app,
        f"/market/drive/{pdf_id}/rename",
        ceo_hdr,
        {"csrf_token": ceo_csrf, "name": "IR_최종본_v2", "summary": "개정판", "next": f"/market/drive?folder={fid_a}"},
    )
    assert ren.status == 303
    assert "IR_최종본_v2.pdf" in app.handle_request("GET", f"/market/drive?folder={fid_a}", headers=ceo_hdr).body.decode("utf-8")

    # 6. Move to folder B
    mv = _form_post(
        app,
        "/market/drive/bulk",
        ceo_hdr,
        {"csrf_token": ceo_csrf, "action": "move", "node_ids": pdf_id, "target_parent_id": fid_b},
    )
    assert mv.status == 303
    assert "IR_최종본_v2.pdf" in app.handle_request("GET", f"/market/drive?folder={fid_b}", headers=ceo_hdr).body.decode("utf-8")

    # 7. Trash -> disappears from folder B, appears in trash -> restore -> trash -> permanent purge
    tr = _form_post(
        app,
        "/market/drive/bulk",
        ceo_hdr,
        {"csrf_token": ceo_csrf, "action": "trash", "node_ids": pdf_id},
    )
    assert tr.status == 303
    assert "IR_최종본_v2.pdf" not in app.handle_request("GET", f"/market/drive?folder={fid_b}", headers=ceo_hdr).body.decode("utf-8")
    assert "IR_최종본_v2.pdf" in app.handle_request("GET", "/market/drive?trash=1", headers=ceo_hdr).body.decode("utf-8")

    rst = _form_post(
        app,
        "/market/drive/bulk",
        ceo_hdr,
        {"csrf_token": ceo_csrf, "action": "restore", "node_ids": pdf_id},
    )
    assert rst.status == 303
    assert "IR_최종본_v2.pdf" in app.handle_request("GET", f"/market/drive?folder={fid_b}", headers=ceo_hdr).body.decode("utf-8")

    _form_post(app, "/market/drive/bulk", ceo_hdr, {"csrf_token": ceo_csrf, "action": "trash", "node_ids": pdf_id})
    prg = _form_post(app, "/market/drive/bulk", ceo_hdr, {"csrf_token": ceo_csrf, "action": "purge", "node_ids": pdf_id})
    assert prg.status == 303
    assert app.handle_request("GET", f"/market/drive/{pdf_id}", headers=ceo_hdr).status == 404


def test_mvp_g5_full_spreadsheet_features_roundtrip_and_version_conflict(tmp_path: Path) -> None:
    import io

    import openpyxl  # type: ignore

    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, ceo_csrf = _auth(store, "ceo")

    cr = _form_post(app, "/market/drive/create", ceo_hdr, {"csrf_token": ceo_csrf, "kind": "workbook", "name": "G5_풀편집검증"})
    assert cr.status == 303
    fid = urlparse(cr.headers["Location"]).path.rsplit("/", 1)[-1]

    ed = app.handle_request("GET", f"/market/drive/{fid}", headers=ceo_hdr)
    assert ed.status == 200
    html_txt = ed.body.decode("utf-8")
    for marker in (
        'data-wb-action="undo"',
        'data-wb-action="redo"',
        'data-wb-action="toggle-find"',
        'data-wb-action="toggle-merge"',
        'data-wb-action="freeze-r1"',
        'data-wb-action="toggle-filter-row"',
        'data-wb-fn-suggest="true"',
        'class="wb-bottom-bar',
    ):
        assert marker in html_txt

    payload = {
        "sheets": [
            {
                "name": "요약",
                "rows": [
                    ["항목", "금액", "비고"],
                    ["매출", "1,000", "정상"],
                    ["합계", "1,000", "=SUM(B2:B2)"],
                ],
                "formulas": {"2,1": "=SUM(B2:B2)"},
                "raw_nums": {"1,1": 1000, "2,1": 1000},
                "styles": {"0,0": "b bg-gold fg-accent", "2,1": "b bd-double"},
                "num_fmts": {"1,1": "int", "2,1": "int"},
                "merges": [[0, 1, 1, 2]],
                "col_widths": {"0": 180, "1": 140},
                "row_heights": {"0": 44},
                "freeze_rows": 1,
                "freeze_cols": 1,
            }
        ]
    }
    sv = _form_post(
        app,
        f"/market/drive/{fid}/save",
        ceo_hdr,
        {
            "csrf_token": ceo_csrf,
            "base_version": "1",
            "name": "G5_풀편집검증.xlsx",
            "content_json": json.dumps(payload, ensure_ascii=False),
        },
    )
    assert sv.status == 303

    # Stale base_version=1 must fail with 409 version conflict
    stale = _form_post(
        app,
        f"/market/drive/{fid}/save",
        ceo_hdr,
        {
            "csrf_token": ceo_csrf,
            "base_version": "1",
            "name": "G5_풀편집검증.xlsx",
            "content_json": json.dumps(payload, ensure_ascii=False),
        },
    )
    assert stale.status == 409

    # Export .xlsx and verify freeze_panes, column width, row height, merges, and formulas
    exp = app.handle_request("GET", f"/market/drive/{fid}/export?format=xlsx", headers=ceo_hdr)
    assert exp.status == 200
    wb = openpyxl.load_workbook(io.BytesIO(exp.body), data_only=False)
    ws = wb["요약"]
    assert ws.freeze_panes == "B2"
    assert ws.column_dimensions["A"].width >= 20
    assert ws.row_dimensions[1].height >= 30
    assert ws["B3"].value == "=SUM(B2:B2)"
    assert any(str(rng) == "B1:C1" for rng in ws.merged_cells.ranges)


def test_mvp_g6_realtime_websocket_collab_presence_cursors_and_acl(tmp_path: Path) -> None:
    import base64
    import os
    import socket
    import struct
    import threading

    from apps.web.collab_ws import read_ws_frame
    from apps.web.server import _ExclusiveHTTPServer, _make_handler

    store, _, app = _setup_workspace(tmp_path)
    ceo_hdr, ceo_csrf = _auth(store, "ceo")
    gn_hdr, _ = _auth(store, "gangnam_lead")

    cr = _form_post(app, "/market/drive/create", ceo_hdr, {"csrf_token": ceo_csrf, "kind": "workbook", "name": "G6_동시편집"})
    assert cr.status == 303
    fid = urlparse(cr.headers["Location"]).path.rsplit("/", 1)[-1]

    srv = _ExclusiveHTTPServer(("127.0.0.1", 0), _make_handler(app))
    port = int(srv.server_address[1])
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    def _ws_connect(cookie_hdr: str) -> tuple[socket.socket, int, str]:
        s = socket.create_connection(("127.0.0.1", port), timeout=4.0)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET /ws/drive/{fid} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            f"Cookie: {cookie_hdr}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        s.sendall(req)
        buf = bytearray()
        while not buf.endswith(b"\r\n\r\n"):
            chunk = s.recv(1)
            if not chunk:
                break
            buf.extend(chunk)
        status_line = bytes(buf).split(b"\r\n", 1)[0].decode("ascii", errors="replace")
        code = int(status_line.split()[1])
        return s, code, bytes(buf).decode("utf-8", errors="replace")

    def _ws_send_json(s: socket.socket, obj: dict) -> None:
        payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        mask = os.urandom(4)
        hdr = bytearray([0x81])
        ln = len(payload)
        if ln < 126:
            hdr.append(0x80 | ln)
        elif ln <= 0xFFFF:
            hdr.append(0x80 | 126)
            hdr.extend(struct.pack("!H", ln))
        else:
            hdr.append(0x80 | 127)
            hdr.extend(struct.pack("!Q", ln))
        hdr.extend(mask)
        masked = bytes(payload[i] ^ mask[i % 4] for i in range(ln))
        s.sendall(bytes(hdr) + masked)

    def _ws_recv_until(s: socket.socket, target_type: str) -> dict:
        for _ in range(10):
            fr = read_ws_frame(s)
            assert fr is not None, f"WebSocket closed before receiving {target_type}"
            _, raw = fr
            msg = json.loads(raw.decode("utf-8"))
            if msg.get("type") == target_type:
                return msg
        raise AssertionError(f"Did not receive {target_type}")

    try:
        # 1. Unshared gangnam_lead WebSocket upgrade must be rejected (403)
        s_deny, code_deny, _ = _ws_connect(gn_hdr["Cookie"])
        s_deny.close()
        assert code_deny == 403

        # 2. Share as viewer -> both ceo & gangnam_lead connect, cursor sync works, viewer edit blocked
        _form_post(
            app,
            f"/market/drive/{fid}/share",
            ceo_hdr,
            {
                "csrf_token": ceo_csrf,
                "visibility": "restricted",
                "subject_type": "user",
                "subject_id": "gangnam_lead",
                "access_level": "viewer",
            },
        )
        s_ceo, code_ceo, _ = _ws_connect(ceo_hdr["Cookie"])
        assert code_ceo == 101
        w_ceo = _ws_recv_until(s_ceo, "welcome")
        assert w_ceo["access_level"] == "owner"

        s_gn, code_gn, _ = _ws_connect(gn_hdr["Cookie"])
        assert code_gn == 101
        w_gn = _ws_recv_until(s_gn, "welcome")
        assert w_gn["access_level"] == "viewer"
        assert len(w_gn["peers"]) == 2

        pres = app.handle_request("GET", f"/api/drive/{fid}/presence", headers=ceo_hdr)
        assert pres.status == 200
        assert len(json.loads(pres.body.decode("utf-8"))["peers"]) == 2

        _ws_send_json(s_gn, {"type": "cursor_move", "sheet_idx": 0, "sel_r": 3, "sel_c": 2})
        cur_msg = _ws_recv_until(s_ceo, "cursor_move")
        assert cur_msg["user_id"] == "gangnam_lead"
        assert cur_msg["sel_r"] == 3 and cur_msg["sel_c"] == 2

        _ws_send_json(s_gn, {"type": "cell_patch", "sheet_idx": 0, "r": 1, "c": 1, "raw_input": "999"})
        err_msg = _ws_recv_until(s_gn, "error")
        assert err_msg["code"] == "deny:viewer_readonly"
        s_gn.close()

        # 3. Upgrade to editor -> live cell_patch broadcasts to ceo
        _form_post(
            app,
            f"/market/drive/{fid}/share",
            ceo_hdr,
            {
                "csrf_token": ceo_csrf,
                "visibility": "restricted",
                "subject_type": "user",
                "subject_id": "gangnam_lead",
                "access_level": "editor",
            },
        )
        s_gn2, code_gn2, _ = _ws_connect(gn_hdr["Cookie"])
        assert code_gn2 == 101
        _ws_recv_until(s_gn2, "welcome")
        _ws_send_json(s_gn2, {"type": "cell_patch", "sheet_idx": 0, "r": 2, "c": 1, "raw_input": "12345"})
        patch_msg = _ws_recv_until(s_ceo, "cell_patch")
        assert patch_msg["user_id"] == "gangnam_lead"
        assert patch_msg["raw_input"] == "12345"

        s_gn2.close()
        s_ceo.close()
    finally:
        srv.shutdown()
        srv.server_close()
