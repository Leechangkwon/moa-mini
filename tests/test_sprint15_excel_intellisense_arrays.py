"""Sprint 15 TDD suite: Excel Intellisense (=su Tab autocomplete, calltip, fx helper) & Dynamic Array Spill Engine (FILTER/UNIQUE/SORT/SEQUENCE/A2#/#SPILL!/_xlfn)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from urllib.parse import urlencode

from apps.core.paths import AppPaths
from apps.db.seed import DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
from apps.market.drive_vault import get_archive_node
from apps.web.server import MoaWebApp

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS_DIR = ROOT / "contracts"
WEB_DIR = ROOT / "web"
FORMULA_JS = WEB_DIR / "assets" / "excel_formula.js"


def _run_formula_node(js_body: str) -> dict:
    mod_url = FORMULA_JS.resolve().as_uri()
    script = (
        f"import * as fx from {json.dumps(mod_url)};\n"
        f"{js_body}\n"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(proc.stdout)


def test_excel_intellisense_prefix_calltip_and_cellref_guard() -> None:
    res = _run_formula_node(
        """
        const su = fx.inspectFormulaIntellisense("=su", 3);
        const fil = fx.inspectFormulaIntellisense("=fil", 4);
        const ref = fx.inspectFormulaIntellisense("=A1+B25", 7);
        const calltip = fx.inspectFormulaIntellisense('=FILTER(A2:D10, C2:C10="완료", ', 29);
        const nested = fx.inspectFormulaIntellisense('=SUM(FILTER(A2:A5, B2:B5="Y"), ', 30);
        console.log(JSON.stringify({
          suNames: su.suggestions.map(s => s.name),
          filFirst: fil.suggestions[0]?.name || "",
          refCount: ref.suggestions.length,
          ctName: calltip.enclosingCall?.name || "",
          ctArg: calltip.enclosingCall?.argIndex,
          nestedName: nested.enclosingCall?.name || "",
          nestedArg: nested.enclosingCall?.argIndex,
          catCount: fx.EXCEL_FUNCTION_CATALOG.length,
        }));
        """
    )
    assert res["suNames"][0] == "SUM"
    assert {"SUM", "SUMIFS", "SUMIF", "SUMPRODUCT"}.issubset(set(res["suNames"]))
    assert res["filFirst"] == "FILTER"
    assert res["refCount"] == 0
    assert res["ctName"] == "FILTER"
    assert res["ctArg"] == 2
    assert res["nestedName"] == "SUM"
    assert res["nestedArg"] == 1
    assert res["catCount"] >= 90


def test_dynamic_array_spilling_broadcasting_spill_ref_and_collision() -> None:
    res = _run_formula_node(
        """
        const sheets = [{
          name: "Data",
          rows: [
            ["병원", "상태", "매출", "", "필터결과", "", "", "정렬", "", "", "고유", "연번"],
            ["리팅", "완료", "300", "", "", "", "", "", "", "", "", ""],
            ["플란", "진행", "150", "", "", "", "", "", "", "", "", ""],
            ["다이트", "완료", "250", "", "", "", "", "", "", "", "", ""],
            ["리팅", "완료", "100", "", "", "", "", "", "", "", "", ""],
            ["모모", "대기", "400", "", "", "", "", "", "", "", "", ""],
            ["", "", "", "", "", "", "", "", "", "", "", ""],
            ["합계", "", "", "", "", "", "", "", "", "", "", ""],
          ],
          formulas: {
            "1,4": '=FILTER(A2:C6, (B2:B6="완료")*(C2:C6>=200), "없음")',
            "1,7": '=SORT(A2:C6, 3, -1)',
            "1,10": '=UNIQUE(A2:A6)',
            "1,11": '=SEQUENCE(3, 1, 10, 5)',
            "7,1": '=SUM(L2#)',
            "7,2": '=SUM(G2:G6)',
          },
          raw_nums: {},
          num_fmts: {},
        }];
        fx.recalculateWorkbook(sheets);
        const s0 = sheets[0];
        const snap1 = {
          filterAnchor: s0.rows[1][4],
          filterRow1: [s0.rows[1][4], s0.rows[1][5], s0.rows[1][6]],
          filterRow2: [s0.rows[2][4], s0.rows[2][5], s0.rows[2][6]],
          filterSpillRange: s0.spill_ranges["1,4"],
          sortTop: [s0.rows[1][7], s0.rows[1][9]],
          uniqueVals: [s0.rows[1][10], s0.rows[2][10], s0.rows[3][10], s0.rows[4][10]],
          seqSum: s0.rows[7][1],
          filterColSum: s0.rows[7][2],
        };

        // Block spill target cell (2,4) and verify #SPILL!, then clear and verify recovery
        delete s0.spill_cells["2,4"];
        s0.rows[2][4] = "방해값";
        fx.recalculateWorkbook(sheets);
        const blockedVal = s0.rows[1][4];

        s0.rows[2][4] = "";
        fx.recalculateWorkbook(sheets);
        const recoveredRow2 = [s0.rows[2][4], s0.rows[2][5], s0.rows[2][6]];

        console.log(JSON.stringify({ snap1, blockedVal, recoveredRow2 }));
        """
    )
    s1 = res["snap1"]
    assert s1["filterRow1"] == ["리팅", "완료", "300"]
    assert s1["filterRow2"] == ["다이트", "완료", "250"]
    assert s1["filterSpillRange"] == [2, 3]
    assert s1["sortTop"] == ["모모", "400"]
    assert s1["uniqueVals"] == ["리팅", "플란", "다이트", "모모"]
    assert s1["seqSum"] == "45"
    assert s1["filterColSum"] == "550"
    assert res["blockedVal"] == "#SPILL!"
    assert res["recoveredRow2"] == ["다이트", "완료", "250"]


def test_xlfn_compatibility_and_advanced_business_functions() -> None:
    res = _run_formula_node(
        """
        const sheets = [{
          name: "Sheet1",
          rows: [
            ["지점", "Q1", "Q2", "결과1", "결과2"],
            ["서울", "100", "200", "", ""],
            ["부산", "150", "250", "", ""],
            ["강남", "300", "400", "", ""],
            ["", "", "", "", ""],
          ],
          formulas: {
            "1,3": '=_xlfn.XLOOKUP("부산", A2:A4, B2:C4, "-")',
            "2,3": '=_xlfn.LET(tot, SUM(B2:B4), tot * 2)',
            "3,3": '=_xlfn.MINIFS(B2:B4, C2:C4, ">=250")',
            "4,0": '=AVERAGEIF(C2:C4, ">=250", B2:B4)',
            "4,1": '=SUBTOTAL(9, B2:B4)',
            "4,2": '=TEXTJOIN(",", TRUE, A2:A4)',
            "4,3": '=ROUND(RRI(2, 100, 144), 2)',
            "4,4": '=SUBSTITUTE("A-B-C", "-", "/")',
          },
          raw_nums: {},
          num_fmts: {},
        }];
        fx.recalculateWorkbook(sheets);
        const r = sheets[0].rows;
        console.log(JSON.stringify({
          xlookupRow: [r[1][3], r[1][4]],
          letVal: r[2][3],
          minifsVal: r[3][3],
          avgifVal: r[4][0],
          subVal: r[4][1],
          tjoinVal: r[4][2],
          rriVal: r[4][3],
          substVal: r[4][4],
        }));
        """
    )
    assert res["xlookupRow"] == ["150", "250"]
    assert res["letVal"] == "1,100"
    assert res["minifsVal"] == "150"
    assert res["avgifVal"] == "225"
    assert res["subVal"] == "550"
    assert res["tjoinVal"] == "서울,부산,강남"
    assert res["rriVal"] == "0.2"
    assert res["substVal"] == "A/B/C"


def test_server_preserves_spill_metadata_and_renders_fx_helper(tmp_path: Path) -> None:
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
        body=urlencode({"csrf_token": csrf, "kind": "workbook", "name": "동적배열_테스트"}).encode("utf-8"),
    )
    assert cr.status == 303
    nid = cr.headers["Location"].split("/market/drive/")[1].split("?")[0]

    payload = {
        "sheets": [
            {
                "name": "Sheet1",
                "rows": [["구분", "결과"], ["A", "10"], ["B", "20"]],
                "formulas": {"0,1": "=UNIQUE(A2:A3)"},
                "spill_cells": {"1,1": "0,1", "2,1": "0,1"},
                "spill_ranges": {"0,1": [2, 1]},
            }
        ]
    }
    sv = app.handle_request(
        "POST",
        f"/market/drive/{nid}/save",
        headers=hdr,
        body=urlencode({"csrf_token": csrf, "content_json": json.dumps(payload, ensure_ascii=False)}).encode("utf-8"),
    )
    assert sv.status == 303

    saved = get_archive_node(store, nid, include_content=True)
    assert saved is not None
    sh0 = saved["content"]["sheets"][0]
    assert sh0["spill_cells"] == {"1,1": "0,1", "2,1": "0,1"}
    assert sh0["spill_ranges"] == {"0,1": [2, 1]}

    ed = app.handle_request("GET", f"/market/drive/{nid}", headers={"Cookie": hdr["Cookie"]})
    assert ed.status == 200
    ed_html = ed.body.decode("utf-8")
    assert 'data-wb-action="open-fx-helper"' in ed_html
    assert 'data-wb-fx-dialog="true"' in ed_html
