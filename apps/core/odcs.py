"""ODCS Data Contract Loader, Schema Validator, and Safe Arithmetic DQ Runner."""

from __future__ import annotations

import ast
import math
import re
from pathlib import Path
from typing import Any

REQUIRED_GLOBAL_COLUMNS: tuple[str, ...] = (
    "entity_id",
    "country_code",
    "currency_code",
    "fx_rate_date",
    "amount_local",
    "amount_reporting_usd",
    "_lineage_sha256",
)


def _parse_scalar(raw: str) -> Any:
    val = raw.strip()
    if val in ("true", "True"):
        return True
    if val in ("false", "False"):
        return False
    if val in ("null", "None", "~"):
        return None
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1]
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    if re.fullmatch(r"-?\d+\.\d+", val):
        return float(val)
    return val


def _parse_yaml_subset(text: str) -> dict[str, Any]:
    """Minimal indentation-based YAML subset parser for ODCS contracts (stdlib-only fallback)."""
    lines: list[tuple[int, str]] = []
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        lines.append((indent, stripped))

    def parse_block(idx: int, min_indent: int) -> tuple[Any, int]:
        if idx >= len(lines):
            return {}, idx
        if lines[idx][1].startswith("- "):
            return parse_list(idx, lines[idx][0])
        return parse_dict(idx, lines[idx][0])

    def parse_dict(idx: int, base_indent: int) -> tuple[dict[str, Any], int]:
        obj: dict[str, Any] = {}
        while idx < len(lines):
            indent, content = lines[idx]
            if indent < base_indent or content.startswith("- "):
                break
            if indent > base_indent:
                break
            key, sep, rest = content.partition(":")
            if not sep:
                raise ValueError(f"Invalid YAML line: {content}")
            key = key.strip()
            rest = rest.strip()
            if rest:
                obj[key] = _parse_scalar(rest)
                idx += 1
            else:
                idx += 1
                if idx < len(lines) and lines[idx][0] > indent:
                    val, idx = parse_block(idx, lines[idx][0])
                    obj[key] = val
                else:
                    obj[key] = {}
        return obj, idx

    def parse_list(idx: int, base_indent: int) -> tuple[list[Any], int]:
        items: list[Any] = []
        while idx < len(lines):
            indent, content = lines[idx]
            if indent < base_indent or not content.startswith("- "):
                break
            if indent > base_indent:
                break
            after_dash = content[2:].strip()
            if ":" in after_dash and not (after_dash.startswith('"') or after_dash.startswith("'")):
                k, _, v = after_dash.partition(":")
                item: dict[str, Any] = {k.strip(): _parse_scalar(v) if v.strip() else {}}
                idx += 1
                if idx < len(lines) and lines[idx][0] > indent:
                    extra, idx = parse_dict(idx, lines[idx][0])
                    item.update(extra)
                items.append(item)
            else:
                items.append(_parse_scalar(after_dash))
                idx += 1
        return items, idx

    parsed, _ = parse_block(0, 0)
    if not isinstance(parsed, dict):
        raise ValueError("ODCS contract root must be a mapping")
    return parsed


def load_odcs_contract(path: Path) -> dict[str, Any]:
    """Load an ODCS YAML contract using PyYAML if available, else stdlib fallback."""
    raw = path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore

        loaded = yaml.safe_load(raw)
        if not isinstance(loaded, dict):
            raise ValueError("Contract root must be a mapping")
        return loaded
    except ImportError:
        return _parse_yaml_subset(raw)


def validate_odcs_contract(contract: dict[str, Any]) -> list[str]:
    """Verify ODCS metadata, global 7 columns, PHI policy, and DQ sections."""
    errors: list[str] = []
    for key in ("apiVersion", "kind", "id", "version"):
        if not contract.get(key):
            errors.append(f"missing_metadata:{key}")

    schema = contract.get("schema")
    if not isinstance(schema, dict) or not isinstance(schema.get("columns"), list):
        errors.append("missing_schema_columns")
        return errors

    col_names = {
        str(col.get("name"))
        for col in schema["columns"]
        if isinstance(col, dict) and col.get("name")
    }
    for req_col in REQUIRED_GLOBAL_COLUMNS:
        if req_col not in col_names:
            errors.append(f"missing_global_column:{req_col}")

    if not isinstance(contract.get("phi_policy"), dict):
        errors.append("missing_phi_policy")
    if not isinstance(contract.get("dq_rules"), dict):
        errors.append("missing_dq_rules")
    return errors


def _eval_ast_node(node: ast.AST, row: dict[str, Any]) -> float:
    if isinstance(node, ast.Expression):
        return _eval_ast_node(node.body, row)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        val = float(node.value)
        if not math.isfinite(val):
            raise ValueError("Non-finite constant in formula")
        return val
    if isinstance(node, ast.Name):
        if node.id not in row:
            raise KeyError(f"Missing column in formula: {node.id}")
        val = float(row[node.id])
        if not math.isfinite(val):
            raise ValueError(f"Non-finite column value: {node.id}")
        return val
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        operand = _eval_ast_node(node.operand, row)
        return operand if isinstance(node.op, ast.UAdd) else -operand
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
        left = _eval_ast_node(node.left, row)
        right = _eval_ast_node(node.right, row)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if abs(right) < 1e-12:
            raise ValueError("Division by zero in formula")
        return left / right
    raise ValueError(f"Disallowed expression node: {type(node).__name__}")


def _eval_linear_expr(expr: str, row: dict[str, Any]) -> float:
    """Safely evaluate arithmetic formulas using a strict ast.parse whitelist."""
    cleaned = expr.strip()
    if not cleaned:
        raise ValueError(f"Empty expression: {expr}")
    try:
        tree = ast.parse(cleaned, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Invalid formula syntax: {expr}") from exc
    return _eval_ast_node(tree, row)


def _check_formula_identity(expr: str, row: dict[str, Any], tolerance: float) -> bool:
    if "==" not in expr:
        raise ValueError(f"Formula must contain '==': {expr}")
    lhs_str, rhs_str = expr.split("==", 1)
    lhs = _eval_linear_expr(lhs_str, row)
    rhs = _eval_linear_expr(rhs_str, row)
    return abs(lhs - rhs) <= tolerance


def run_dq_checks(rows: list[dict[str, Any]], contract: dict[str, Any]) -> dict[str, Any]:
    """Run deterministic DQ checks (required fields, PK uniqueness, non-negative, formulas)."""
    failures: list[str] = []
    passed = 0

    schema_cols = contract.get("schema", {}).get("columns", [])
    required_cols = [c["name"] for c in schema_cols if isinstance(c, dict) and c.get("required")]
    pk_cols = [str(k) for k in contract.get("primary_key", [])]
    dq_rules = contract.get("dq_rules", {})
    non_neg_cols = [str(c) for c in dq_rules.get("non_negative_columns", [])]
    formulas = dq_rules.get("formulas", [])

    if not rows:
        return {"passed": 0, "failed": 1, "failures": ["empty_dataset"]}

    seen_pks: set[tuple[Any, ...]] = set()
    for idx, row in enumerate(rows):
        for col in required_cols:
            val = row.get(col)
            if val is None or (isinstance(val, str) and val.strip() == ""):
                failures.append(f"row_{idx}:null_required:{col}")
            else:
                passed += 1

        if dq_rules.get("unique_key") and pk_cols:
            pk_tuple = tuple(row.get(k) for k in pk_cols)
            if pk_tuple in seen_pks:
                failures.append(f"row_{idx}:duplicate_pk:{pk_tuple}")
            else:
                seen_pks.add(pk_tuple)
                passed += 1

        for col in non_neg_cols:
            if col in row and row[col] is not None:
                try:
                    num = float(row[col])
                except (TypeError, ValueError):
                    failures.append(f"row_{idx}:non_numeric:{col}")
                    continue
                if not math.isfinite(num):
                    failures.append(f"row_{idx}:non_finite:{col}={num}")
                elif num < 0:
                    failures.append(f"row_{idx}:negative_value:{col}={num}")
                else:
                    passed += 1

        for formula in formulas:
            if not isinstance(formula, dict):
                continue
            fname = str(formula.get("name", "formula"))
            expr = str(formula.get("expr", ""))
            tol = float(formula.get("tolerance", 0.01))
            try:
                ok = _check_formula_identity(expr, row, tol)
                if ok:
                    passed += 1
                else:
                    failures.append(f"row_{idx}:formula_mismatch:{fname}")
            except (KeyError, ValueError, TypeError) as exc:
                failures.append(f"row_{idx}:formula_error:{fname}:{exc}")

    return {"passed": passed, "failed": len(failures), "failures": failures}
