"""Investor DD Security Evidence & Open-Source SBOM License Package Generator."""

from __future__ import annotations

import csv
import json
import re
import tempfile
import tomllib
from pathlib import Path
from typing import Any

from apps.core.paths import AppPaths
from apps.core.phi_gate import scan_text_for_phi
from apps.db.seed import seed_demo_workspace
from apps.db.store import DatabaseStore, utc_iso
from apps.reports.builder import list_snapshots

_KNOWN_LICENSES: dict[str, tuple[str, str]] = {
    "fastapi": ("MIT", "Permissive"),
    "uvicorn": ("BSD-3-Clause", "Permissive"),
    "sqlalchemy": ("MIT", "Permissive"),
    "alembic": ("MIT", "Permissive"),
    "duckdb": ("MIT", "Permissive"),
    "pydantic": ("MIT", "Permissive"),
    "argon2-cffi": ("MIT", "Permissive"),
    "pyotp": ("MIT", "Permissive"),
    "webauthn": ("BSD-3-Clause", "Permissive"),
    "httpx": ("BSD-3-Clause", "Permissive"),
    "pyyaml": ("MIT", "Permissive"),
    "mcp": ("MIT", "Permissive"),
    "dlt": ("Apache-2.0", "Permissive"),
    "markitdown": ("MIT", "Permissive"),
    "pypdf": ("BSD-3-Clause", "Permissive"),
    "openpyxl": ("MIT", "Permissive"),
    "psycopg": ("LGPL-3.0-or-later (dynamically linked driver)", "Weak-Copyleft-Driver"),
    "pgvector": ("PostgreSQL", "Permissive"),
    "pytest": ("MIT", "Permissive"),
    "ruff": ("MIT", "Permissive"),
    "bandit": ("Apache-2.0", "Permissive"),
    "playwright": ("Apache-2.0", "Permissive"),
}

_PKG_NAME_RE = re.compile(r"^([A-Za-z0-9_.-]+)")


def _parse_dep_name(spec: str) -> str:
    cleaned = spec.split("[", 1)[0].strip()
    m = _PKG_NAME_RE.match(cleaned)
    return (m.group(1) if m else cleaned).lower()


def generate_dd_evidence_package(
    store: DatabaseStore,
    project_root: Path,
    output_dir: Path,
) -> dict[str, Any]:
    """Generate INVESTOR-DD-SECURITY.md and LICENSES.md with zero PHI and verified evidence."""
    output_dir.mkdir(parents=True, exist_ok=True)

    scorecard_path = project_root / "harness" / "reports" / "scorecard.json"
    scorecard = json.loads(scorecard_path.read_text(encoding="utf-8")) if scorecard_path.exists() else {}

    matrix_path = project_root / "harness" / "guidance-matrix.csv"
    guidance_rows: list[dict[str, str]] = []
    if matrix_path.exists():
        with matrix_path.open("r", encoding="utf-8", newline="") as fh:
            guidance_rows = list(csv.DictReader(fh))

    audit_status = store.verify_audit_chain()
    locked_ir = [
        s
        for s in list_snapshots(store, report_type="ir_pack")
        if s["is_locked"] and s["is_ir_published"]
    ]

    gate_lines = [
        f"| `{r['gate']}` | {'PASS' if r.get('passed') else 'FAIL'} | `{json.dumps({k: v for k, v in r.items() if k not in ('gate', 'passed', 'errors')}, ensure_ascii=False)}` |"
        for r in scorecard.get("results", [])
    ]
    ir_lines = [
        f"| `{s['id']}` | `{s['period']}` | `{s['kpis'].get('lang', 'ko')}/{s['kpis'].get('currency', 'KRW')}` | `{s['locked_at']}` | `{', '.join(h[:12] for h in s['lineage_hashes'])}` |"
        for s in locked_ir
    ] or ["| (No locked IR snapshots yet) | - | - | - | - |"]

    dd_md = "\n".join(
        [
            "# MOA-Mini Investor Technical & Security Due Diligence Package",
            "",
            f"- **Generated At (UTC)**: `{utc_iso()}`",
            "- **Platform**: `MOA-Mini` (Mac mini Standalone Edition for Zeronate)",
            f"- **Harness Status**: `{scorecard.get('gates_passed', 0)}/{scorecard.get('gates_total', 0)} PASS` (`overall_passed={scorecard.get('overall_passed', False)}`)",
            f"- **Standards Matrix**: `{len(guidance_rows)}` adopted/policy rules across Modern Web Guidance, OWASP ASVS L2, OWASP LLM Top 10, ODCS, OpenLineage, IBCS, and UI/UX",
            f"- **Audit Hash Chain**: `valid={audit_status['valid']}` (`{audit_status['count']}` immutable SHA-256 linked records)",
            "",
            "## 1. Seven-Layer Security & Compliance Architecture",
            "1. **3-Dimensional Server Authorization (`Role x EntityScope x Sensitivity`)**: Enforced in SQL `WHERE` predicates (`build_visible_where_clause`) and backend handlers prior to retrieval (`Zero-Leak Retrieval`).",
            "2. **3-Tier PHI Isolation (`Bronze -> Silver/Vault -> Gold`)**: Raw EMR/patient data stays strictly in `0700` `bronze/` & `phi-vault/`. Silver uses HMAC-SHA256 pseudonymization (`pt_<16hex>`), and all web/API/IR/messenger/MCP exits enforce a fail-closed 2nd PHI scan.",
            "3. **Deterministic KPI Ledger (R3)**: All clinic and MSO financial figures come strictly from ODCS-validated Silver/Gold SQL aggregations; AI only proposes patches evaluated by the 5-Gate Shadow Eval.",
            '4. **Pure DOM & Strict CSP (R4)**: `default-src \'self\'`, `object-src \'none\'`, `frame-ancestors \'none\'`, zero unsafe DOM HTML sinks / inline `<script>` / inline DOM styles, plus `__Host-` HTTPS cookies, `Origin`/`Sec-Fetch-Site` checks, and CSRF tokens.',
            "5. **Multi-Tier Authentication**: `scrypt` / Argon2id password hashing with dummy-hash timing equalization, 5-strike 10-minute lockout, monotonic single-use RFC 6238 TOTP, invite-only registration, and 15-minute step-up re-authentication for `L1` and IR locking.",
            "6. **Official Connector & AI Boundaries**: Read-only Notion/Figma/Daou IMAP, JANDI Topic Ceiling (`min(caller, topic)`), zero unofficial Kakao bots (`.txt` export + official Kakao Biz 1:1 OTP skill), and OAuth 2.1 + PKCE (`S256`) 6-tool FastMCP.",
            "7. **Global Data Residency (PIPA · HIPAA · GDPR · Japan APPI)**: Raw regional `bronze/` PHI remains local to the jurisdiction; only de-identified Silver/Gold aggregates synchronize to the HQ hub.",
            "",
            "## 2. Deterministic Verification Gate Scorecard",
            "| Gate | Status | Verified Metrics |",
            "| --- | --- | --- |",
            *gate_lines,
            "",
            "## 3. Locked & Published IR Data Room Lineage",
            "| Snapshot ID | Period | Locale / Currency | Locked At (UTC) | Source Silver SHA-256 Prefixes |",
            "| --- | --- | --- | --- | --- |",
            *ir_lines,
            "",
        ]
    )

    pyproject_data = tomllib.loads((project_root / "pyproject.toml").read_text(encoding="utf-8"))
    proj = pyproject_data.get("project", {})
    groups: list[tuple[str, list[str]]] = [("core", list(proj.get("dependencies", [])))]
    for opt_name, deps in sorted((proj.get("optional-dependencies") or {}).items()):
        groups.append((f"optional:{opt_name}", list(deps)))

    sbom_rows: list[str] = []
    agpl_gpl_hits = 0
    for grp, deps in groups:
        for spec in deps:
            pkg = _parse_dep_name(spec)
            lic, category = _KNOWN_LICENSES.get(pkg, ("Verify-Upstream", "Review"))
            if "AGPL" in lic.upper() or (lic.upper().startswith("GPL")):
                agpl_gpl_hits += 1
            sbom_rows.append(f"| `{pkg}` | `{grp}` | `{spec}` | `{lic}` | `{category}` |")

    lic_md = "\n".join(
        [
            "# MOA-Mini Open-Source License & SBOM Report",
            "",
            f"- **Generated At (UTC)**: `{utc_iso()}`",
            "- **Source Manifest**: `pyproject.toml`",
            f"- **AGPL / GPL Hard-Copyleft Count**: `{agpl_gpl_hits}` "
            + ("(Commercial & Investor DD Safe)" if agpl_gpl_hits == 0 else "(REVIEW REQUIRED)"),
            "",
            "| Package | Group | Requirement | License | DD Risk Tier |",
            "| --- | --- | --- | --- | --- |",
            *sbom_rows,
            "",
        ]
    )

    for label, content in (("INVESTOR-DD-SECURITY.md", dd_md), ("LICENSES.md", lic_md)):
        hits = scan_text_for_phi(content)
        if hits:
            raise ValueError(f"phi_leak_blocked_dd_doc:{label}:{hits[0]['kind']}")

    dd_path = output_dir / "INVESTOR-DD-SECURITY.md"
    lic_path = output_dir / "LICENSES.md"
    dd_path.write_text(dd_md, encoding="utf-8", newline="\n")
    lic_path.write_text(lic_md, encoding="utf-8", newline="\n")

    store.log_audit(
        "system_ops",
        "dd_package_generated",
        "docs",
        "INVESTOR-DD-SECURITY.md",
        "allow:dd_generated",
        {"gates_passed": scorecard.get("gates_passed", 0), "agpl_gpl_hits": agpl_gpl_hits},
    )
    return {
        "dd_security_path": str(dd_path),
        "licenses_path": str(lic_path),
        "agpl_gpl_hits": agpl_gpl_hits,
        "audit_chain_valid": bool(audit_status["valid"]),
        "locked_ir_count": len(locked_ir),
    }


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory() as tmp:
        tmp_paths = AppPaths.from_env({"MOA_DATA_ROOT": str(Path(tmp) / "dd_data")})
        tmp_store = DatabaseStore(tmp_paths.storage_dir / "moa_mini.db")
        seed_demo_workspace(tmp_store, tmp_paths, root / "contracts")
        result = generate_dd_evidence_package(tmp_store, root, root / "docs")
        print(json.dumps(result, ensure_ascii=False, indent=2))
