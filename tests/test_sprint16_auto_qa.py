"""Sprint 16 TDD suite: Unified Auto-QA runner (DB integrity, workbook formula corpus audit, pre-commit hook)."""

from __future__ import annotations

import json
from pathlib import Path

from apps.core.paths import AppPaths
from apps.db.seed import DEFAULT_DEMO_SALT, seed_demo_workspace
from apps.db.store import DatabaseStore
from apps.market.drive_vault import create_blank_drive_file, save_drive_node_content
from apps.ops.auto_qa import (
    audit_database_integrity,
    audit_vault_workbooks_formulas,
    install_git_pre_commit_hook,
)

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS_DIR = ROOT / "contracts"
FORMULA_JS = ROOT / "web" / "assets" / "excel_formula.js"


def test_auto_qa_db_integrity_and_workbook_corpus_audit(tmp_path: Path) -> None:
    paths = AppPaths.from_env({"MOA_DATA_ROOT": str(tmp_path / "data")})
    store = DatabaseStore(paths.storage_dir / "moa_mini.db")
    seed_demo_workspace(store, paths, CONTRACTS_DIR, phi_salt=DEFAULT_DEMO_SALT)

    ceo = store.get_user_principal("ceo")
    assert ceo is not None

    wb = create_blank_drive_file(store, paths, ceo, kind="workbook", name="QA_감사_시트")
    save_drive_node_content(
        store,
        ceo,
        node_id=str(wb["id"]),
        new_content={
            "sheets": [
                {
                    "name": "Sheet1",
                    "rows": [["구분", "값", "필터"], ["A", "10", ""], ["B", "20", ""]],
                    "formulas": {
                        "0,2": '=FILTER(A2:B3, B2:B3>=20, "없음")',
                        "2,0": "=MYSTERYFUNC(1, 2)",
                    },
                }
            ]
        },
    )

    db_res = audit_database_integrity(store)
    assert db_res["passed"] is True
    assert db_res["integrity_check"] == "ok"
    assert db_res["audit_chain_valid"] is True

    wb_res = audit_vault_workbooks_formulas(store, FORMULA_JS)
    assert wb_res["passed"] is True
    assert wb_res["workbooks_scanned"] >= 1
    assert wb_res["formulas_total"] >= 2
    assert wb_res["js_exceptions"] == 0
    assert wb_res["error_counts"].get("#NAME?", 0) == 1
    assert wb_res["unknown_functions"].get("MYSTERYFUNC") == 1


def test_install_git_pre_commit_hook(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir(parents=True, exist_ok=True)
    hook_path = install_git_pre_commit_hook(tmp_path)
    assert hook_path.is_file()
    txt = hook_path.read_text(encoding="utf-8")
    assert "python harness/runner.py" in txt
    assert json.dumps("harness")
