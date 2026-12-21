"""Single deterministic harness entrypoint (`just harness` / `python harness/runner.py`)."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_py_gate(path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load gate module: {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_node_gate(path: Path) -> dict[str, Any]:
    node_exe = shutil.which("node")
    if node_exe is None:
        return {"gate": path.stem, "passed": False, "errors": ["missing_required_tool:node"]}
    proc = subprocess.run([node_exe, str(path)], capture_output=True, text=True, check=False)
    try:
        data = json.loads(proc.stdout.strip())
    except json.JSONDecodeError:
        data = {
            "gate": path.stem,
            "passed": proc.returncode == 0,
            "errors": [proc.stderr.strip() or proc.stdout.strip() or "invalid_node_gate_output"],
        }
    return data


def main() -> int:
    gates_dir = ROOT / "harness" / "gates"
    py_gate_files = sorted(gates_dir.glob("[0-9][0-9]_*.py"))
    mjs_gate_files = sorted(gates_dir.glob("[0-9][0-9]_*.mjs"))

    results: list[dict[str, Any]] = []
    for gate_path in py_gate_files:
        mod = _load_py_gate(gate_path)
        results.append(mod.run_gate(ROOT))
    for mjs_path in mjs_gate_files:
        results.append(_run_node_gate(mjs_path))

    results.sort(key=lambda r: str(r.get("gate", "")))
    all_passed = all(bool(r.get("passed")) for r in results)

    scorecard = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "overall_passed": all_passed,
        "gates_passed": sum(1 for r in results if r.get("passed")),
        "gates_total": len(results),
        "results": results,
    }

    reports_dir = ROOT / "harness" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    scorecard_path = reports_dir / "scorecard.json"
    scorecard_path.write_text(
        json.dumps(scorecard, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    try:
        from apps.ops.ai_guideline_scorecard import record_ai_telemetry_event

        record_ai_telemetry_event(
            ROOT,
            "harness_run",
            passed=all_passed,
            gates_passed=scorecard["gates_passed"],
            gates_total=scorecard["gates_total"],
            failed_gates=[str(r["gate"]) for r in results if not r.get("passed")],
        )
    except Exception:
        pass

    print(f"== MOA-Mini Harness ({scorecard['gates_passed']}/{scorecard['gates_total']} PASS) ==")
    for r in results:
        mark = "PASS" if r.get("passed") else "FAIL"
        notes = r.get("notes") or []
        note_str = f" [{', '.join(notes)}]" if notes else ""
        print(f"  [{mark}] {r['gate']}{note_str}")

    if not all_passed:
        compact_failures = [
            {"gate": r["gate"], "errors": r.get("errors", [])[:5]}
            for r in results
            if not r.get("passed")
        ]
        print(json.dumps({"failed_gates": compact_failures}, ensure_ascii=False, indent=2))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
