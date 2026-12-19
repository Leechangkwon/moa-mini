"""Gate 03: Synthetic 500-record PHI Isolation & Zero-Leak Verification."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apps.core.phi_gate import pseudonymize_id, sanitize_record_for_silver, scan_text_for_phi
from harness.fixtures.synthetic_pack import build_synthetic_phi_records


def run_gate(root: Path) -> dict[str, Any]:
    errors: list[str] = []
    salt = b"synthetic-test-salt-32-bytes-000"
    records = build_synthetic_phi_records(500)

    leaked_substrings = 0
    scanner_hits = 0

    for idx, raw in enumerate(records):
        clean, _events = sanitize_record_for_silver(raw, salt)
        serialized = json.dumps(clean, ensure_ascii=False)

        for secret_key in ("patient_name", "rrn", "phone", "email", "patient_id"):
            raw_val = str(raw[secret_key])
            if raw_val in serialized:
                leaked_substrings += 1
                if len(errors) < 5:
                    errors.append(f"raw_leak:row_{idx}:{secret_key}")

        if scan_text_for_phi(serialized):
            scanner_hits += 1
            if len(errors) < 5:
                errors.append(f"scanner_hit:row_{idx}")

    # Determinism check for cohort joins
    tok_a = pseudonymize_id("CHT-10001", salt)
    tok_b = pseudonymize_id("CHT-10001", salt)
    tok_c = pseudonymize_id("CHT-10002", salt)
    if tok_a != tok_b or tok_a == tok_c or not tok_a.startswith("pt_"):
        errors.append("pseudonymization_determinism_failed")

    return {
        "gate": "03_phi_leak_gate",
        "passed": len(errors) == 0,
        "records_tested": len(records),
        "leaked_substrings": leaked_substrings,
        "scanner_hits": scanner_hits,
        "errors": errors,
    }


if __name__ == "__main__":
    res = run_gate(ROOT)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res["passed"] else 1)
