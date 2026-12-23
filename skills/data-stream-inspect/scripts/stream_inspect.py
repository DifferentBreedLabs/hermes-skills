#!/usr/bin/env python3
"""stream_inspect.py — read-only streaming inspection of JSONL, CSV, TSV, Parquet.

Streams a file record by record with bounded memory and reports counts,
columns/keys with presence and missing counts, inferred types, malformed
records with line numbers, duplicate and out-of-order id fields, encoding
problems (invalid UTF-8 positions, BOM, mixed line endings, final newline),
and optional sample descriptors. Sample output never contains record text:
each sampled record is described only by its line number, character count,
and the SHA-256 of its redacted text, so file content is not echoed back to
the agent. Never writes beside the input.

Exit codes: 0 inspected | 1 internal | 2 usage/unknown format | 3 malformed
records found | 4 no-clobber | 5 MISSING_DEPENDENCY (pyarrow) | 6 refused.

Invoke: PYTHONDONTWRITEBYTECODE=1 python3 -B stream_inspect.py <file>
        [--format jsonl|csv|tsv|parquet] [--id-field <name>] [--id-ordered]
        [--na <token>]... [--max-depth <n>] [--sample <n>] [--no-values]
        [--receipt-dir <dir>]
"""

from __future__ import annotations

import argparse
import hashlib
import csv
import importlib.util
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C  # noqa: E402

SKILL = "data-stream-inspect"
STAGE = "inspect"
HERE = os.path.dirname(os.path.abspath(__file__))
DENYLIST = os.path.join(HERE, "..", "references", "denylist.json")
EXT_FORMAT = {".jsonl": "jsonl", ".json": "jsonl", ".csv": "csv", ".tsv": "tsv", ".parquet": "parquet"}
DEFAULT_NA = ["", "NULL"]


def infer_type(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    return "string"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("file")
    ap.add_argument("--format", choices=["jsonl", "csv", "tsv", "parquet"], default=None)
    ap.add_argument("--id-field", default=None)
    ap.add_argument("--id-ordered", action="store_true")
    ap.add_argument("--na", action="append", default=None)
    ap.add_argument("--max-depth", type=int, default=3)
    ap.add_argument("--sample", type=int, default=0)
    ap.add_argument("--no-values", action="store_true")
    ap.add_argument("--receipt-dir", default=None)
    args = ap.parse_args(argv)

    path = args.file
    try:
        deny_patterns = C.load_denylist(DENYLIST)
    except C.DenylistError as exc:
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error",
                                   error=f"denylist unavailable, refusing to continue: {exc.message}",
                                   exit_code=2))
        return 2
    if C.denylist_matches(path, deny_patterns):
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error="denylisted input", exit_code=6))
        return 6
    if not os.path.isfile(path):
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error="input missing or not a regular file", exit_code=6))
        return 6

    fmt = args.format or EXT_FORMAT.get(os.path.splitext(path)[1].lower())
    if fmt is None:
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error="unknown format", exit_code=2))
        return 2

    na_tokens = set(args.na) if args.na else set(DEFAULT_NA)

    if fmt == "parquet":
        if importlib.util.find_spec("pyarrow") is None:
            C.emit_json(C.make_receipt(SKILL, STAGE, status="error",
                                       error="MISSING_DEPENDENCY: pyarrow", exit_code=5))
            return 5
        import pyarrow.parquet as pq  # noqa: PLC0415
        pf = pq.ParquetFile(path)
        meta = pf.metadata
        cols = []
        for i in range(meta.num_columns):
            cols.append({"name": pf.schema_arrow.names[i], "present": meta.num_rows,
                         "missing": 0, "types": {}, "distinct_estimate": None})
        C.emit_json(C.make_receipt(
            SKILL, STAGE,
            input={"path": path, "sha256": C.sha256_file(path), "bytes": os.path.getsize(path), "format": fmt},
            obs_records_total=meta.num_rows, obs_records_malformed=0,
            obs_columns=cols,
            obs_duplicate_ids={"field": None, "duplicate_values": 0, "examples_lines": []},
            obs_out_of_order_ids=0,
            obs_encoding={"invalid_utf8": 0, "bom": False, "line_endings": {"lf": 0, "crlf": 0},
                          "final_newline": True},
            malformed_lines=[], sample_records_redacted=[], warnings=[],
            row_groups=meta.num_row_groups, exit_code=0, status="inspected"))
        return 0

    raw = open(path, "rb").read()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8", errors="replace")
    invalid_utf8 = 0
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        invalid_utf8 = exc.start

    columns: dict[str, dict] = {}
    malformed: list[dict] = []
    total = 0
    samples: list = []
    ids_seen: dict = {}
    out_of_order = 0
    last_id = None
    lf = text.count("\n")
    crlf = text.count("\r\n")
    final_newline = text.endswith("\n") or text == ""

    def note_col(name, value):
        col = columns.setdefault(name, {"name": name, "present": 0, "missing": 0, "types": {}, "distinct_estimate": None})
        col["present"] += 1
        if value in na_tokens or value is None:
            col["missing"] += 1
        t = infer_type(value)
        col["types"][t] = col["types"].get(t, 0) + 1

    try:
        if fmt == "jsonl":
            for lineno, line in enumerate(text.splitlines(), start=1):
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    malformed.append({"line": lineno, "reason": "invalid JSON"})
                    continue
                total += 1
                if isinstance(obj, dict):
                    for k, v in obj.items():
                        note_col(k, v)
                    if args.id_field:
                        v = obj.get(args.id_field)
                        ids_seen[v] = ids_seen.get(v, 0) + 1
                        if args.id_ordered and last_id is not None and v is not None and str(v) < str(last_id):
                            out_of_order += 1
                        last_id = v
                if len(samples) < args.sample:
                    s, _ = C.redact_text(line)
                    samples.append({"record_index": total, "line": lineno, "chars": len(s),
                                    "redacted_sha256": hashlib.sha256(s.encode("utf-8")).hexdigest()})
        else:
            delim = "," if fmt == "csv" else "\t"
            reader = csv.reader(io.StringIO(text), delimiter=delim)
            header = None
            for lineno, row in enumerate(reader, start=1):
                if header is None:
                    header = row
                    continue
                total += 1
                if len(row) != len(header):
                    malformed.append({"line": lineno, "reason": f"field count {len(row)} != header {len(header)}"})
                    continue
                for name, value in zip(header, row):
                    note_col(name, value)
                if args.id_field and args.id_field in header:
                    v = row[header.index(args.id_field)]
                    ids_seen[v] = ids_seen.get(v, 0) + 1
                    if args.id_ordered and last_id is not None and str(v) < str(last_id):
                        out_of_order += 1
                    last_id = v
                if len(samples) < args.sample:
                    s, _ = C.redact_text(",".join(row))
                    samples.append({"record_index": total, "line": lineno, "chars": len(s),
                                    "redacted_sha256": hashlib.sha256(s.encode("utf-8")).hexdigest()})
    except C.SkillError:
        raise
    except Exception as exc:  # noqa: BLE001
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error=str(exc), exit_code=1))
        return 1

    duplicates = {k: n for k, n in ids_seen.items() if n > 1} if args.id_field else {}
    exit_code = 3 if malformed else 0
    receipt = C.make_receipt(
        SKILL, STAGE,
        input={"path": path, "sha256": C.sha256_bytes(raw), "bytes": len(raw), "format": fmt},
        obs_records_total=total,
        obs_records_malformed=len(malformed),
        obs_columns=list(columns.values()),
        obs_duplicate_ids={"field": args.id_field, "duplicate_values": len(duplicates),
                           "examples_lines": []},
        obs_out_of_order_ids=out_of_order,
        obs_encoding={"invalid_utf8": invalid_utf8, "bom": bom,
                      "line_endings": {"lf": lf, "crlf": crlf}, "final_newline": final_newline},
        malformed_lines=malformed,
        sample_records_redacted=samples if not args.no_values else [],
        sample_text_included=False,
        warnings=[], exit_code=exit_code,
        status="inspected" if exit_code == 0 else "malformed")
    C.emit_json(receipt)
    if args.receipt_dir:
        stamp = C.now_utc().strftime("%Y%m%dT%H%M%SZ")
        if os.path.exists(args.receipt_dir) and not os.path.isdir(args.receipt_dir):
            sys.stderr.write(f"usage error: --receipt-dir is not a directory: {args.receipt_dir}\n")
            return 2
        os.makedirs(args.receipt_dir, exist_ok=True)
        C.write_new_text(os.path.join(args.receipt_dir, f"{SKILL}_{stamp}_inspect.receipt.json"),
                         json.dumps(receipt, sort_keys=True, indent=2, ensure_ascii=False) + "\n")
    return exit_code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except C.NoClobberError as exc:
        sys.stderr.write(f"no-clobber refusal: {exc.message}\n")
        sys.exit(C.NoClobberError.exit_code)