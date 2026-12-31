#!/usr/bin/env python3
"""schema_validate.py — validate a data file against a JSON schema file.

Reports each violation with record/line number, column, rule, and expected
versus observed type. Observed values are not printed when --no-values is set.
With --baseline, reports schema drift (added, removed, retyped columns).

Exit codes: 0 valid | 1 internal | 2 usage/unreadable schema | 3 invalid or
drift | 4 no-clobber | 5 MISSING_DEPENDENCY | 6 refused.

Invoke: PYTHONDONTWRITEBYTECODE=1 python3 -B schema_validate.py <file>
        --schema <schema.json> [--format ...] [--baseline <other>]
        [--max-violations <n>] [--no-values] [--receipt-dir <dir>]
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C
from stream_inspect import EXT_FORMAT, infer_type

SKILL = "data-stream-inspect"
STAGE = "schema-validate"
HERE = os.path.dirname(os.path.abspath(__file__))
DENYLIST = os.path.join(HERE, "..", "references", "denylist.json")


def cli_path_denylisted(path: str, patterns: list[str]) -> str | None:
    """Return the denylist pattern matching a CLI-supplied path, or None.

    Keeps every match of denylist_matches on the path as given and on its
    absolute path, and adds the fully resolved path, so a symbolic link whose
    target is denylisted is refused too. Checked before any bytes are read.
    """
    candidates = [path, os.path.abspath(path), os.path.realpath(path)]
    for cand in candidates:
        pat = C.denylist_matches(cand, patterns)
        if pat:
            return pat
    return None

TYPE_MAP = {"string": str, "integer": int, "number": (int, float), "boolean": bool,
            "object": dict, "array": list, "null": type(None)}


def check_value(rule: dict, value, line: int, col: str, violations: list) -> None:
    t = rule.get("type")
    if value is None or value in ("", "NULL"):
        if not rule.get("nullable", True):
            violations.append({"line": line, "column": col, "rule": "nullable",
                               "expected": t, "observed_type": "null"})
        return
    if t:
        py = TYPE_MAP.get(t)
        if py and not isinstance(value, py):
            violations.append({"line": line, "column": col, "rule": "type",
                               "expected": t, "observed_type": infer_type(value)})
            return
    if "enum" in rule and value not in rule["enum"]:
        violations.append({"line": line, "column": col, "rule": "enum",
                           "expected": rule["enum"], "observed_type": infer_type(value)})
    if "min" in rule and isinstance(value, (int, float)) and value < rule["min"]:
        violations.append({"line": line, "column": col, "rule": "min",
                           "expected": rule["min"], "observed_type": infer_type(value)})
    if "max" in rule and isinstance(value, (int, float)) and value > rule["max"]:
        violations.append({"line": line, "column": col, "rule": "max",
                           "expected": rule["max"], "observed_type": infer_type(value)})
    if "pattern" in rule and isinstance(value, str) and not re.search(rule["pattern"], value):
        violations.append({"line": line, "column": col, "rule": "pattern",
                           "expected": rule["pattern"], "observed_type": "string"})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("file")
    ap.add_argument("--schema", required=True)
    ap.add_argument("--format", choices=list(EXT_FORMAT.values()), default=None)
    ap.add_argument("--baseline", default=None)
    ap.add_argument("--max-violations", type=int, default=100)
    ap.add_argument("--no-values", action="store_true")
    ap.add_argument("--receipt-dir", default=None)
    args = ap.parse_args(argv)

    try:
        deny_patterns = C.load_denylist(DENYLIST)
    except C.DenylistError as exc:
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error",
                                   error=f"denylist unavailable, refusing to continue: {exc.message}",
                                   exit_code=2))
        return 2
    for label, cli_path in (("--schema", args.schema), ("--baseline", args.baseline)):
        if cli_path and cli_path_denylisted(cli_path, deny_patterns):
            C.emit_json(C.make_receipt(SKILL, STAGE, status="error",
                                       error=f"{label} file is denylisted", exit_code=6))
            return 6
    try:
        schema = json.loads(open(args.schema, "rb").read().decode("utf-8"))
    except (OSError, ValueError) as exc:
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error=str(exc), exit_code=2))
        return 2

    if C.denylist_matches(args.file, deny_patterns) or not os.path.isfile(args.file):
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error="input refused", exit_code=6))
        return 6

    fmt = args.format or schema.get("format") or EXT_FORMAT.get(os.path.splitext(args.file)[1].lower())
    text = open(args.file, "rb").read().decode("utf-8", errors="replace")
    violations: list[dict] = []
    seen_unique: dict = {}
    rows = []
    if fmt == "jsonl":
        for lineno, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                rows.append((lineno, json.loads(line)))
            except ValueError:
                violations.append({"line": lineno, "column": None, "rule": "parse",
                                   "expected": "json object", "observed_type": "malformed"})
    else:
        delim = "," if fmt == "csv" else "\t"
        reader = csv.reader(io.StringIO(text), delimiter=delim)
        header = next(reader, None)
        if header is None:
            header = []
        for lineno, row in enumerate(reader, start=2):
            rows.append((lineno, dict(zip(header, row))))

    schema_cols = schema.get("columns", {})
    present_cols = set()
    for lineno, obj in rows:
        if not isinstance(obj, dict):
            continue
        present_cols.update(obj.keys())
        for col, rule in schema_cols.items():
            if col not in obj:
                if rule.get("required"):
                    violations.append({"line": lineno, "column": col, "rule": "required",
                                       "expected": "present", "observed_type": "absent"})
                continue
            check_value(rule, obj[col], lineno, col, violations)
            if rule.get("unique"):
                v = obj[col]
                if v in seen_unique:
                    violations.append({"line": lineno, "column": col, "rule": "unique",
                                       "expected": "unique", "observed_type": infer_type(v)})
                seen_unique[v] = lineno

    missing_required = [c for c, r in schema_cols.items() if r.get("required") and c not in present_cols]
    extra_columns = sorted(present_cols - set(schema_cols)) if not schema.get("allow_extra_columns", False) else []

    drift = None
    if args.baseline:
        try:
            base_schema = json.loads(open(args.baseline, "rb").read().decode("utf-8"))
        except (OSError, ValueError) as exc:
            C.emit_json(C.make_receipt(SKILL, STAGE, status="error",
                                       error=f"unreadable baseline: {exc.__class__.__name__}", exit_code=2))
            return 2
        base_cols = base_schema.get("columns", {})
        drift = {
            "added": sorted(set(schema_cols) - set(base_cols)),
            "removed": sorted(set(base_cols) - set(schema_cols)),
            "retyped": sorted(c for c in set(schema_cols) & set(base_cols)
                              if schema_cols[c].get("type") != base_cols[c].get("type")),
        }

    violations = violations[: args.max_violations]
    valid = not violations and not missing_required and not extra_columns and not (
        drift and (drift["added"] or drift["removed"] or drift["retyped"]))
    exit_code = 0 if valid else 3
    C.emit_json(C.make_receipt(
        SKILL, STAGE, valid=valid, violations_total=len(violations), violations=violations,
        missing_required_columns=missing_required, extra_columns=extra_columns,
        type_mismatches=[v for v in violations if v["rule"] == "type"],
        drift=drift, exit_code=exit_code,
        status="valid" if valid else "invalid"))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())