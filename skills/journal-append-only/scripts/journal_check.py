#!/usr/bin/env python3
"""journal_check.py — read-only prefix-preservation check for a journal.

Checks that a journal begins with the exact bytes of a named backup (cmp -n)
and reports the byte size, line count, and SHA-256 of both files.

Exit codes: 0 prefix preserved | 1 internal | 2 usage | 3 mismatch |
6 refused.

Invoke: PYTHONDONTWRITEBYTECODE=1 python3 -B journal_check.py --log <path>
        --backup <path> [--receipt-dir <dir>]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C  # noqa: E402

SKILL = "journal-append-only"
STAGE = "check"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--log", required=True)
    ap.add_argument("--backup", required=True)
    ap.add_argument("--receipt-dir", default=None)
    args = ap.parse_args(argv)

    log, backup = os.path.abspath(args.log), os.path.abspath(args.backup)
    if not os.path.isfile(log) or not os.path.isfile(backup):
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error="log or backup missing", exit_code=6))
        return 6

    orig_bytes = os.path.getsize(backup)
    prefix_ok = subprocess.run(["cmp", "-n", str(orig_bytes), backup, log],
                               capture_output=True).returncode == 0

    def line_count(p):
        with open(p, "rb") as fh:
            return sum(1 for _ in fh)

    receipt = C.make_receipt(
        SKILL, STAGE, log=log, backup=backup,
        log_bytes=os.path.getsize(log), backup_bytes=orig_bytes,
        log_lines=line_count(log), backup_lines=line_count(backup),
        log_sha256=C.sha256_file(log), backup_sha256=C.sha256_file(backup),
        prefix_check="OK" if prefix_ok else "MISMATCH",
        exit_code=0 if prefix_ok else 3,
        status="preserved" if prefix_ok else "mismatch")
    C.emit_json(receipt)
    if args.receipt_dir:
        stamp = C.now_utc().strftime("%Y%m%dT%H%M%SZ")
        if os.path.exists(args.receipt_dir) and not os.path.isdir(args.receipt_dir):
            sys.stderr.write(f"usage error: --receipt-dir is not a directory: {args.receipt_dir}\n")
            return 2
        os.makedirs(args.receipt_dir, exist_ok=True)
        C.write_new_text(os.path.join(args.receipt_dir, f"{SKILL}_{stamp}_check.receipt.json"),
                         json.dumps(receipt, sort_keys=True, indent=2, ensure_ascii=False) + "\n")
    return receipt["exit_code"]


if __name__ == "__main__":
    try:
        sys.exit(main())
    except C.NoClobberError as exc:
        sys.stderr.write(f"no-clobber refusal: {exc.message}\n")
        sys.exit(C.NoClobberError.exit_code)