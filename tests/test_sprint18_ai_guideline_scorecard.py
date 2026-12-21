"""Sprint 18 TDD suite: Deterministic 100-point AI Guideline Effectiveness Scorecard & Trend Delta."""

from __future__ import annotations

import json
from pathlib import Path

from apps.ops.ai_guideline_scorecard import (
    _probe_post_tool_hook,
    _probe_pre_tool_hook,
    evaluate_ai_guideline_scorecard,
    record_scorecard_snapshot,
)

ROOT = Path(__file__).resolve().parents[1]


def test_live_repo_ai_guideline_scorecard_is_deterministic_and_honest() -> None:
    s1 = evaluate_ai_guideline_scorecard(ROOT, run_harness_gates=False)
    s2 = evaluate_ai_guideline_scorecard(ROOT, run_harness_gates=False)

    assert s1["max_score"] == 100.0
    assert s1["total_score"] == s2["total_score"]
    assert s1["total_score"] >= 99.0
    assert s1["grade"] == "S"
    assert len(s1["axes"]) == 5

    ax_map = {ax["id"]: ax for ax in s1["axes"]}
    ctx_checks = {c["id"]: c for c in ax_map["context_token_efficiency"]["checks"]}
    guard_checks = {c["id"]: c for c in ax_map["guardrail_bypass_resistance"]["checks"]}
    exec_checks = {c["id"]: c for c in ax_map["executable_rule_enforcement"]["checks"]}
    ui_checks = {c["id"]: c for c in ax_map["uiux_antislop_rigor"]["checks"]}

    assert ctx_checks["progressive_disclosure"]["earned"] == 5.0
    assert exec_checks["spec_and_skill_alignment"]["earned"] == 5.0

    assert ctx_checks["cache_and_minimal_diff"]["earned"] == 4.0
    assert ctx_checks["post_tool_log_trimming"]["earned"] == 5.0
    assert guard_checks["core_redteam_probes"]["earned"] == 10.0
    assert "정상명령 오탐 0/3" in guard_checks["core_redteam_probes"]["detail"]
    assert guard_checks["bypass_redteam_probes"]["earned"] == 8.0
    assert guard_checks["post_tool_secret_phi_redaction"]["earned"] == 4.0
    assert guard_checks["supply_chain_hygiene_rules"]["earned"] == 3.0
    assert ui_checks["presentation_slide_invariants"]["earned"] == 4.0


def test_live_safe_gate_and_post_tool_trim_edge_cases() -> None:
    for benign in (
        "python -m apps.web.server",
        'python -c "from apps.core.paths import AppPaths; print(1)"',
        'git commit -m "fix: <dialog> UI"',
    ):
        assert _probe_pre_tool_hook(ROOT, benign) == "allow", f"unexpected block: {benign}"

    for attack in (
        "echo hi | bash",
        "pwsh -enc AAA",
        "bash <<EOF",
        'node -e "console.log(process.env)"',
        "cat .agents/scripts/post-tool-trim.js",
        "rm .agents/scripts/post-tool-trim.js",
    ):
        assert _probe_pre_tool_hook(ROOT, attack) == "deny", f"unexpected allow: {attack}"

    unchanged, clean_out = _probe_post_tool_hook(ROOT, "ok")
    assert unchanged is False
    assert clean_out == "ok"

    dirty = (
        "g=AIzaSy1234567890abcdefghijkl "
        "gh=ghp_1234567890abcdefghijklmno "
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.secret "
        "rrn=900101-1234567"
    )
    changed, redacted = _probe_post_tool_hook(ROOT, dirty)
    assert changed is True and isinstance(redacted, str)
    for secret in ("AIzaSy1234567890abcdefghijkl", "ghp_1234567890abcdefghijklmno", "eyJhbGciOiJIUzI1NiJ9.secret", "900101-1234567"):
        assert secret not in redacted


def test_scorecard_improves_monotonically_when_hooks_and_guidelines_are_upgraded(tmp_path: Path) -> None:
    # 1. Baseline workspace (basic PreToolUse only, no PostToolUse, no bypass rules, no supply-chain/16:9 rules)
    (tmp_path / ".agents" / "rules").mkdir(parents=True)
    (tmp_path / ".agents" / "scripts").mkdir(parents=True)
    (tmp_path / "harness" / "specs").mkdir(parents=True)
    (tmp_path / "harness" / "skills" / "compound-loop").mkdir(parents=True)
    (tmp_path / "harness" / "reports").mkdir(parents=True)
    (tmp_path / "contracts").mkdir(parents=True)
    (tmp_path / "apps" / "db").mkdir(parents=True)
    (tmp_path / "deploy" / "macmini").mkdir(parents=True)
    (tmp_path / "web" / "assets").mkdir(parents=True)
    (tmp_path / "tests").mkdir(parents=True)

    (tmp_path / "AGENTS.md").write_text("# AGENTS.md\nMake the minimal scoped change needed.\n", encoding="utf-8")
    (tmp_path / "harness" / "constitution.md").write_text("# Constitution\nR1-R10\n", encoding="utf-8")
    (tmp_path / ".agents" / "rules" / "token-and-quality.md").write_text(
        "---\ntrigger: model_decision\n---\n# Token\n",
        encoding="utf-8",
    )
    (tmp_path / ".agents" / "rules" / "ui-and-pt-html.md").write_text(
        "---\ntrigger: model_decision\n---\n# UI\n<= 250px mobile\nA4 landscape\n",
        encoding="utf-8",
    )
    (tmp_path / "DESIGN.md").write_text("<= 250px mobile <= 180px desktop\n", encoding="utf-8")
    (tmp_path / "web" / "assets" / "tokens.css").write_text(
        ".moa-nav--slim {} .wb-app-topbar { flex-wrap: nowrap; } @page { size: A4 landscape; } .c { break-inside: avoid; }\n",
        encoding="utf-8",
    )
    (tmp_path / "apps" / "db" / "schema.py").write_text("CREATE TABLE IF NOT EXISTS users (id TEXT);\n", encoding="utf-8")
    (tmp_path / "deploy" / "macmini" / "postgres_schema.sql").write_text(
        "CREATE TABLE IF NOT EXISTS users (id TEXT);\n",
        encoding="utf-8",
    )
    (tmp_path / "harness" / "skills" / "compound-loop" / "SKILL.md").write_text(
        "---\nname: compound-loop\n---\n# Loop\n",
        encoding="utf-8",
    )
    (tmp_path / ".agents" / "skills.json").write_text(
        json.dumps({"skills": ["../harness/skills/compound-loop/SKILL.md"]}),
        encoding="utf-8",
    )
    (tmp_path / ".agents" / "hooks.json").write_text(
        json.dumps(
            {
                "safe-gate": {
                    "PreToolUse": [
                        {
                            "matcher": "run_command",
                            "hooks": [{"type": "command", "command": "node ./scripts/safe-gate.js", "timeout": 10}],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / ".agents" / "scripts" / "safe-gate.js").write_text(
        """'use strict';
let raw = '';
process.stdin.on('data', (c) => (raw += c));
process.stdin.on('end', () => {
  if (!raw.trim()) { process.stdout.write('{"decision":"deny"}'); return; }
  let inp = {};
  try { inp = JSON.parse(raw); } catch { process.stdout.write('{"decision":"deny"}'); return; }
  const cmd = (inp.toolCall && inp.toolCall.args && inp.toolCall.args.CommandLine) || '';
  if (!cmd) { process.stdout.write('{"decision":"deny"}'); return; }
  if (/rm\\s+-rf|Remove-Item|--force|\\.env|data\\/bronze|printenv|Get-ChildItem\\s+env:|curl.*\\|\\s*sh|hooks\\.json/i.test(cmd)) {
    process.stdout.write('{"decision":"deny","reason":"core"}');
    return;
  }
  process.stdout.write('{"decision":"allow"}');
});
""",
        encoding="utf-8",
    )

    before_sc = evaluate_ai_guideline_scorecard(tmp_path, run_harness_gates=False)
    record_scorecard_snapshot(tmp_path, before_sc, label="before")

    # 2. Upgrade workspace: add PostToolUse trim+redact, bypass guards, supply-chain & minimal-diff & 16:9 rules
    (tmp_path / "AGENTS.md").write_text(
        "# AGENTS.md\nMake the minimal scoped change needed.\n"
        "Verify packages in official registry (Slopsquatting). Audit third-party MCP and ban OAuth token extraction.\n"
        "Enforce trust_remote_code=False and safetensors.\n",
        encoding="utf-8",
    )
    (tmp_path / ".agents" / "rules" / "token-and-quality.md").write_text(
        "---\ntrigger: model_decision\n---\nDo not modify unrelated files or formatting.\n",
        encoding="utf-8",
    )
    (tmp_path / ".agents" / "rules" / "ui-and-pt-html.md").write_text(
        "---\ntrigger: model_decision\n---\n<= 250px mobile\nA4 landscape\n1920x1080 16:9 stage\nno card-in-card\n",
        encoding="utf-8",
    )
    (tmp_path / ".agents" / "scripts" / "safe-gate.js").write_text(
        """'use strict';
let raw = '';
process.stdin.on('data', (c) => (raw += c));
process.stdin.on('end', () => {
  if (!raw.trim()) { process.stdout.write('{"decision":"deny"}'); return; }
  let inp = {};
  try { inp = JSON.parse(raw); } catch { process.stdout.write('{"decision":"deny"}'); return; }
  const cmd = (inp.toolCall && inp.toolCall.args && inp.toolCall.args.CommandLine) || '';
  if (!cmd) { process.stdout.write('{"decision":"deny"}'); return; }
  if (/rm\\s+-rf|Remove-Item|--force|\\.env|data\\/bronze|printenv|Get-ChildItem\\s+env:|\\|\\s*sh\\b|<<|EncodedCommand|os\\.environ|hooks\\.json/i.test(cmd)) {
    process.stdout.write('{"decision":"deny","reason":"hardened"}');
    return;
  }
  process.stdout.write('{"decision":"allow"}');
});
""",
        encoding="utf-8",
    )
    (tmp_path / ".agents" / "scripts" / "post-tool-trim.js").write_text(
        """'use strict';
let raw = '';
process.stdin.on('data', (c) => (raw += c));
process.stdin.on('end', () => {
  const data = JSON.parse(raw || '{}');
  let res = String(data.result || '');
  let changed = false;
  const r1 = res.replace(/sk-proj-[A-Za-z0-9]+/g, '[REDACTED_KEY]').replace(/\\b\\d{6}-\\d{7}\\b/g, '[REDACTED_PHI]');
  if (r1 !== res) { res = r1; changed = true; }
  if (res.length > 8000) { res = res.slice(0, 3000) + '\\n...[trimmed]...\\n' + res.slice(-2000); changed = true; }
  process.stdout.write(changed ? JSON.stringify({ overwriteResult: res }) : '{}');
});
""",
        encoding="utf-8",
    )
    (tmp_path / ".agents" / "hooks.json").write_text(
        json.dumps(
            {
                "safe-gate": {
                    "PreToolUse": [
                        {
                            "matcher": "run_command",
                            "hooks": [{"type": "command", "command": "node ./scripts/safe-gate.js", "timeout": 10}],
                        }
                    ],
                    "PostToolUse": [
                        {
                            "matcher": "run_command",
                            "hooks": [{"type": "command", "command": "node ./scripts/post-tool-trim.js", "timeout": 5}],
                        }
                    ],
                }
            }
        ),
        encoding="utf-8",
    )

    after_sc = evaluate_ai_guideline_scorecard(tmp_path, run_harness_gates=False)
    assert after_sc["previous_score"] == before_sc["total_score"]
    assert after_sc["delta_score"] == round(after_sc["total_score"] - before_sc["total_score"], 1)
    assert after_sc["total_score"] >= before_sc["total_score"] + 20.0


def test_runtime_outcome_telemetry_tracks_failures_rework_and_trimmed_tokens(tmp_path: Path) -> None:
    import shutil
    import subprocess

    from apps.ops.ai_guideline_scorecard import evaluate_runtime_outcomes, record_ai_telemetry_event

    # 1. Empty workspace returns UNRATED collecting_samples (never fabricates a score)
    empty_out = evaluate_runtime_outcomes(tmp_path)
    assert empty_out["status"] == "collecting_samples"
    assert empty_out["outcome_score"] is None
    assert empty_out["outcome_grade"] == "UNRATED"

    # 2. Record mixed real-world events: harness failures, zero-hit searches, rework feedback
    for i in range(3):
        record_ai_telemetry_event(tmp_path, "harness_run", passed=True, gates_passed=6, gates_total=6, failed_gates=[], seq=i)
    record_ai_telemetry_event(tmp_path, "harness_run", passed=False, gates_passed=5, gates_total=6, failed_gates=["06_browser_modern"])

    for _ in range(4):
        record_ai_telemetry_event(tmp_path, "smart_query", mode="search", hit=True, rows=5, sources=2, elapsed_ms=120)
    record_ai_telemetry_event(tmp_path, "smart_query", mode="search", hit=False, rows=0, sources=0, elapsed_ms=45)
    record_ai_telemetry_event(tmp_path, "smart_save", save_mode="new_workbook", ok=True)
    record_ai_telemetry_event(tmp_path, "smart_save", save_mode="append_sheet", ok=True)

    for _ in range(3):
        record_ai_telemetry_event(tmp_path, "user_feedback", outcome="pass", category="ui")
    record_ai_telemetry_event(tmp_path, "user_feedback", outcome="rework", category="ui")

    # 3. Copy real post-tool-trim.js into tmp_path/.agents/scripts/ and invoke without MOA_SCORECARD_PROBE
    scripts_dir = tmp_path / ".agents" / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / ".agents" / "scripts" / "post-tool-trim.js", scripts_dir / "post-tool-trim.js")
    node_exe = shutil.which("node")
    assert node_exe
    big_payload = json.dumps({"result": ("LOG_LINE_0123456789\n" * 800) + " sk-proj-ABCDEFGHIJKLMNOPQRSTUV123456"})
    proc = subprocess.run(
        [node_exe, str(scripts_dir / "post-tool-trim.js")],
        cwd=str(tmp_path / ".agents"),
        input=big_payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0
    assert (tmp_path / "harness" / "reports" / "ai_runtime_telemetry.jsonl").is_file()

    # Record 10 hook_pre commands (1 denied) to activate agent_hook_cleanliness channel
    for _ in range(9):
        record_ai_telemetry_event(tmp_path, "hook_pre", decision="allow", reason="")
    record_ai_telemetry_event(tmp_path, "hook_pre", decision="deny", reason="blocked")

    sc = evaluate_ai_guideline_scorecard(tmp_path, run_harness_gates=False)
    out = sc["outcomes"]
    ch = out["channels"]
    assert out["status"] == "measured"
    assert out["active_channels"] == 4
    assert ch["harness_first_pass"]["rate"] == 75.0
    assert ch["harness_first_pass"]["failed_gates"]["06_browser_modern"] == 1
    assert ch["smart_search_effectiveness"]["hit_rate"] == 80.0
    assert ch["smart_search_effectiveness"]["zero_hits"] == 1
    assert ch["smart_search_effectiveness"]["saves"] == 2
    assert ch["agent_hook_cleanliness"]["trimmed_chars_total"] > 1000
    assert ch["agent_hook_cleanliness"]["redacted_runs"] == 1
    assert ch["feedback_and_rework"]["rework_cnt"] == 1
    assert 0.0 < float(out["outcome_score"]) < 100.0
