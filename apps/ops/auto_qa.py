"""Unified Automated QA Runner: Harness 6 Gates + Pytest/Playwright E2E + Live DB & 488-Workbook Formula Audit."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess  # nosec B404
import sys
from pathlib import Path
from typing import Any

from apps.core.paths import AppPaths
from apps.db.store import DatabaseStore, utc_iso

_FN_NAME_RE = re.compile(r"([A-Za-z_][A-Za-z0-9._]*)\s*\(")


def audit_database_integrity(store: DatabaseStore) -> dict[str, Any]:
    """Run SQLite PRAGMA integrity_check and SHA-256 audit chain verification (read-only)."""
    with store.connection() as conn:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        integrity_result = str(row[0]) if row else "unknown"
    chain_result = store.verify_audit_chain()
    passed = integrity_result.lower() == "ok" and bool(chain_result["valid"])
    return {
        "passed": passed,
        "integrity_check": integrity_result,
        "audit_chain_valid": bool(chain_result["valid"]),
        "audit_count": int(chain_result["count"]),
    }


def audit_vault_workbooks_formulas(store: DatabaseStore, formula_js_path: Path) -> dict[str, Any]:
    """Evaluate every non-trashed workbook through excel_formula.js without mutating DB or leaking cell values."""
    mod_url = formula_js_path.resolve().as_uri()
    node_script = (
        f"import * as fx from {json.dumps(mod_url)};\n"
        "import * as readline from 'node:readline';\n"
        "const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });\n"
        "const errCounts = {};\n"
        "const unknownFns = {};\n"
        "const fnRe = /([A-Za-z_][A-Za-z0-9._]*)\\s*\\(/g;\n"
        "let workbooks = 0, sheetsTotal = 0, formulasTotal = 0, jsExceptions = 0;\n"
        "for await (const line of rl) {\n"
        "  if (!line.trim()) continue;\n"
        "  workbooks += 1;\n"
        "  try {\n"
        "    const obj = JSON.parse(line);\n"
        "    const sheets = Array.isArray(obj.sheets) ? obj.sheets : [];\n"
        "    sheetsTotal += sheets.length;\n"
        "    for (const sh of sheets) {\n"
        "      if (sh && sh.formulas) formulasTotal += Object.keys(sh.formulas).length;\n"
        "    }\n"
        "    fx.recalculateWorkbook(sheets);\n"
        "    for (const sh of sheets) {\n"
        "      if (!sh || !sh.formulas || !Array.isArray(sh.rows)) continue;\n"
        "      for (const [ckey, fExpr] of Object.entries(sh.formulas)) {\n"
        "        const parts = ckey.split(',');\n"
        "        const rr = Number(parts[0]);\n"
        "        const cc = Number(parts[1]);\n"
        "        const val = sh.rows[rr] && sh.rows[rr][cc] !== undefined ? String(sh.rows[rr][cc]) : '';\n"
        "        if (val.startsWith('#')) {\n"
        "          errCounts[val] = (errCounts[val] || 0) + 1;\n"
        "          if (val === '#NAME?') {\n"
        "            let m;\n"
        "            fnRe.lastIndex = 0;\n"
        "            while ((m = fnRe.exec(String(fExpr))) !== null) {\n"
        "              const up = fx.normalizeFunctionName(m[1]);\n"
        "              if (!fx.EXCEL_FUNCTION_CATALOG.some((c) => c.name === up)) {\n"
        "                unknownFns[up] = (unknownFns[up] || 0) + 1;\n"
        "              }\n"
        "            }\n"
        "          }\n"
        "        }\n"
        "      }\n"
        "    }\n"
        "  } catch {\n"
        "    jsExceptions += 1;\n"
        "  }\n"
        "}\n"
        "const topUnknown = Object.entries(unknownFns).sort((a,b) => b[1] - a[1]).slice(0, 30);\n"
        "console.log(JSON.stringify({\n"
        "  passed: jsExceptions === 0,\n"
        "  workbooks_scanned: workbooks,\n"
        "  sheets_scanned: sheetsTotal,\n"
        "  formulas_total: formulasTotal,\n"
        "  js_exceptions: jsExceptions,\n"
        "  error_counts: errCounts,\n"
        "  unknown_functions: Object.fromEntries(topUnknown),\n"
        "}));\n"
    )

    node_bin = shutil.which("node") or "node"
    proc = subprocess.Popen(  # nosec B603  # noqa: S603
        [node_bin, "--input-type=module", "-e", node_script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    assert_pipe = proc.stdin
    if assert_pipe is None:
        raise RuntimeError("node_stdin_unavailable")

    with store.connection() as conn:
        cur = conn.execute(
            "SELECT content_json FROM archive_nodes "
            "WHERE node_kind = 'workbook' AND is_trashed = 0 AND content_json IS NOT NULL"
        )
        for row in cur:
            raw_json = str(row["content_json"] or "").strip()
            if raw_json:
                assert_pipe.write(raw_json.replace("\n", " ") + "\n")
    assert_pipe.close()
    stdout_txt, stderr_txt = proc.communicate(timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(f"node_audit_failed:{stderr_txt.strip()[:240]}")
    return json.loads(stdout_txt)


def install_git_pre_commit_hook(repo_root: Path) -> Path:
    """Install .git/hooks/pre-commit running all 6 MOA-Mini harness gates before every commit."""
    hooks_dir = repo_root / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / "pre-commit"
    hook_body = (
        "#!/bin/sh\n"
        "set -e\n"
        "python harness/runner.py\n"
    )
    hook_path.write_text(hook_body, encoding="utf-8", newline="\n")
    try:
        os.chmod(hook_path, 0o700)
    except OSError:
        pass
    return hook_path


def _run_stage_cmd(cmd: list[str], cwd: Path) -> dict[str, Any]:
    proc = subprocess.run(  # nosec B603  # noqa: S603
        cmd,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
    tail = "\n".join(lines[-8:])
    return {
        "passed": proc.returncode == 0,
        "exit_code": proc.returncode,
        "summary": tail,
    }


def run_auto_qa(*, repo_root: Path, paths: AppPaths, mode: str = "full") -> dict[str, Any]:
    """Execute automated QA stages and persist an aggregate report JSON."""
    stages: dict[str, Any] = {}
    if mode in ("full", "quick"):
        stages["harness"] = _run_stage_cmd([sys.executable, "harness/runner.py"], repo_root)
    if mode == "full":
        stages["pytest"] = _run_stage_cmd([sys.executable, "-m", "pytest", "tests", "-q"], repo_root)

    db_path = paths.storage_dir / "moa_mini.db"
    if db_path.exists():
        store = DatabaseStore(db_path)
        store.init_schema()
        stages["db_integrity"] = audit_database_integrity(store)
        if mode in ("full", "vault-only"):
            stages["vault_formulas"] = audit_vault_workbooks_formulas(
                store,
                repo_root / "web" / "assets" / "excel_formula.js",
            )
    else:
        stages["db_integrity"] = {"passed": True, "skipped": "no_live_db"}

    overall = all(bool(st.get("passed")) for st in stages.values())
    report = {
        "generated_at": utc_iso(),
        "mode": mode,
        "passed": overall,
        "stages": stages,
    }
    paths.backups_dir.mkdir(parents=True, exist_ok=True)
    report_path = paths.backups_dir / "auto-qa-report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MOA-Mini Unified Automated QA Runner")
    grp = parser.add_mutually_exclusive_group()
    grp.add_argument("--full", action="store_true", help="Run harness + pytest/Playwright + DB + 488-workbook audit")
    grp.add_argument("--quick", action="store_true", help="Run harness + DB integrity check")
    grp.add_argument("--vault-only", action="store_true", help="Run DB integrity + live workbook formula corpus audit")
    grp.add_argument("--install-git-hook", action="store_true", help="Install .git/hooks/pre-commit harness gate")
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parents[2]
    if args.install_git_hook:
        hp = install_git_pre_commit_hook(repo_root)
        print(json.dumps({"installed": str(hp)}, ensure_ascii=False, indent=2))
        return 0

    mode = "vault-only" if args.vault_only else ("quick" if args.quick else "full")
    paths = AppPaths.from_env(os.environ)
    report = run_auto_qa(repo_root=repo_root, paths=paths, mode=mode)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
