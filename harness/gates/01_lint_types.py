"""Gate 01: Python AST syntax check, JS syntax check, optional Ruff check."""

from __future__ import annotations

import ast
import shutil
import subprocess
from pathlib import Path
from typing import Any


def run_gate(root: Path) -> dict[str, Any]:
    errors: list[str] = []
    py_files = sorted(
        p for p in root.rglob("*.py")
        if ".venv" not in p.parts and "__pycache__" not in p.parts
    )
    for py_path in py_files:
        try:
            ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        except SyntaxError as exc:
            errors.append(f"py_syntax:{py_path.relative_to(root)}:{exc.lineno}:{exc.msg}")

    js_files = sorted(
        p for p in list((root / "web").rglob("*.js")) + list((root / "harness").rglob("*.mjs"))
        if "vendor" not in p.parts
    )
    node_exe = shutil.which("node")
    if node_exe is None and js_files:
        errors.append("missing_required_tool:node")
    else:
        for js_path in js_files:
            proc = subprocess.run(
                [node_exe, "--check", str(js_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                errors.append(f"js_syntax:{js_path.relative_to(root)}:{proc.stderr.strip()}")

    optional_notes: list[str] = []
    ruff_exe = shutil.which("ruff")
    if ruff_exe:
        proc = subprocess.run(
            [ruff_exe, "check", str(root / "apps"), str(root / "harness"), str(root / "tests")],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            errors.append(f"ruff_failed:{proc.stdout.strip()}")
        else:
            optional_notes.append("ruff:passed")
    else:
        optional_notes.append("optional_tool_skipped:ruff")

    return {
        "gate": "01_lint_types",
        "passed": len(errors) == 0,
        "checked_py": len(py_files),
        "checked_js": len(js_files),
        "notes": optional_notes,
        "errors": errors,
    }


if __name__ == "__main__":
    import json
    import sys

    res = run_gate(Path(__file__).resolve().parents[2])
    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res["passed"] else 1)
