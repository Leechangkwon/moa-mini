"""Gate 02: Static OWASP ASVS L2 / Security Lint + Constitution & Matrix Verification."""

from __future__ import annotations

import csv
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

_PY_FORBIDDEN: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("shell_true", re.compile(r"shell\s*=\s*True")),
    ("os_system", re.compile(r"\bos\.system\s*\(")),
    ("py_eval", re.compile(r"(?<!\.)\beval\s*\(")),
    ("py_exec", re.compile(r"(?<!\.)\bexec\s*\(")),
    ("fstring_sql", re.compile(r"""f['"][^'"]*\b(SELECT|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)\b""", re.IGNORECASE)),
    ("auto_redirect", re.compile(r"allow_redirects\s*=\s*True|follow_redirects\s*=\s*True")),
    ("raw_html_sink", re.compile(r"innerHTML|outerHTML|document\.write\s*\(")),
    ("legacy_v3_color", re.compile(r"#(?:0e292c|b88e43|fcfbf8)\b", re.IGNORECASE)),
)

_JS_FORBIDDEN: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("dom_xss_sink", re.compile(r"innerHTML|outerHTML|document\.write\s*\(")),
    ("js_eval", re.compile(r"\beval\s*\(")),
    ("inline_style_dom", re.compile(r"\.style\.")),
)


def run_gate(root: Path) -> dict[str, Any]:
    errors: list[str] = []

    # 1. Scan apps/ Python files
    apps_dir = root / "apps"
    py_scanned = 0
    if apps_dir.exists():
        for py_path in sorted(apps_dir.rglob("*.py")):
            if "__pycache__" in py_path.parts:
                continue
            py_scanned += 1
            text = py_path.read_text(encoding="utf-8")
            for lineno, line in enumerate(text.splitlines(), start=1):
                for rule_name, pattern in _PY_FORBIDDEN:
                    # Only skip exact regex-pattern definitions inside static sanitizer constants
                    if rule_name == "raw_html_sink" and py_path.name == "eval_gate.py" and ("_UNSAFE_HTML_RE" in line or "innerHTML|outerHTML" in line):
                        continue
                    if pattern.search(line):
                        errors.append(f"{rule_name}:{py_path.relative_to(root)}:{lineno}")

    # 2. Scan web/ JS files
    web_dir = root / "web"
    js_scanned = 0
    if web_dir.exists():
        for js_path in sorted(web_dir.rglob("*.js")):
            if "vendor" in js_path.parts:
                continue
            js_scanned += 1
            text = js_path.read_text(encoding="utf-8")
            for lineno, line in enumerate(text.splitlines(), start=1):
                for rule_name, pattern in _JS_FORBIDDEN:
                    if pattern.search(line):
                        errors.append(f"{rule_name}:{js_path.relative_to(root)}:{lineno}")

    # 3. Constitution line cap (<= 80 lines)
    constitution_path = root / "harness" / "constitution.md"
    if not constitution_path.exists():
        errors.append("missing_constitution")
    else:
        lines = constitution_path.read_text(encoding="utf-8").splitlines()
        if len(lines) > 80:
            errors.append(f"constitution_too_long:{len(lines)}>80")

    # 4. Guidance matrix row count (>= 30 rules)
    matrix_path = root / "harness" / "guidance-matrix.csv"
    matrix_rows = 0
    if not matrix_path.exists():
        errors.append("missing_guidance_matrix")
    else:
        with matrix_path.open("r", encoding="utf-8", newline="") as fh:
            reader = list(csv.DictReader(fh))
            matrix_rows = len(reader)
        if matrix_rows < 30:
            errors.append(f"guidance_matrix_too_small:{matrix_rows}<30")

    # 5. Forbid committed .env file
    if (root / ".env").exists():
        errors.append("secret_file_present:.env")

    optional_notes: list[str] = []
    bandit_exe = shutil.which("bandit")
    if band_cfg := (root / "pyproject.toml"):
        pass
    if bandit_exe and apps_dir.exists():
        bandit_cmd = [bandit_exe, "-r", str(apps_dir), "-q"]
        if band_cfg.is_file():
            bandit_cmd.extend(["-c", str(band_cfg)])
        proc = subprocess.run(
            bandit_cmd,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            errors.append(f"bandit_failed:{proc.stdout.strip()}")
        else:
            optional_notes.append("bandit:passed")
    else:
        optional_notes.append("optional_tool_skipped:bandit")

    return {
        "gate": "02_security_asvs",
        "passed": len(errors) == 0,
        "py_scanned": py_scanned,
        "js_scanned": js_scanned,
        "guidance_rows": matrix_rows,
        "notes": optional_notes,
        "errors": errors,
    }


if __name__ == "__main__":
    import json
    import sys

    res = run_gate(Path(__file__).resolve().parents[2])
    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res["passed"] else 1)
