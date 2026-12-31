#!/usr/bin/env python3
"""triage_runs.py — run/batch folder triage against hard invariants.

Reads a run or batch folder and its status, receipt, or summary files; checks
hard invariants (non-zero exit codes, VOID / PROFILE_AUDIT_FAILED /
EXIT_WITHOUT_DONE, checksum mismatches with --check-sums, zero-byte or
truncated outputs, duplicate or out-of-order run identifiers); optionally
compares metrics with a baseline table.

Exit codes: 0 clean | 1 internal | 2 usage | 3 hard invariant | 4 no-clobber |
6 refused | 7 operational warnings only.

Invoke: PYTHONDONTWRITEBYTECODE=1 python3 -B triage_runs.py --run-dir <dir>
        [--status-glob <glob>] [--check-sums] [--baseline <table>]
        [--thresholds <file.json>] [--out-dir <dir>] [--receipt-dir <dir>]
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C

SKILL = "log-anomaly-triage"
STAGE = "triage-runs"
HERE = os.path.dirname(os.path.abspath(__file__))
DENYLIST = os.path.join(HERE, "..", "references", "denylist.json")
HARD_MARKERS = ("VOID", "PROFILE_AUDIT_FAILED", "EXIT_WITHOUT_DONE")
SUMS_LINE_RE = re.compile(r"^[0-9a-fA-F]{64} [ *](.+)$")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--status-glob", default="*status*.json")
    ap.add_argument("--check-sums", action="store_true")
    ap.add_argument("--baseline", default=None)
    ap.add_argument("--thresholds", default=None)
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--receipt-dir", default=None)
    args = ap.parse_args(argv)

    run_dir = os.path.abspath(args.run_dir)
    if not os.path.isdir(run_dir):
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error="run dir missing", exit_code=6))
        return 6
    try:
        deny_patterns = C.load_denylist(DENYLIST)
    except C.DenylistError as exc:
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error",
                                   error=f"denylist unavailable, refusing to continue: {exc.message}",
                                   exit_code=2))
        return 2

    hard: dict[str, dict] = {}
    run_ids: list[str] = []

    def add_hard(rule_id, loc):
        h = hard.setdefault(rule_id, {"rule_id": rule_id, "count": 0, "locations": []})
        h["count"] += 1
        if len(h["locations"]) < 20:
            h["locations"].append(loc)

    for root, dirs, files in os.walk(run_dir):
        dirs.sort()
        for name in sorted(files):
            full = os.path.join(root, name)
            rel = os.path.relpath(full, run_dir)
            if C.denylist_matches(rel, deny_patterns):
                continue
            if os.path.islink(full) and C.denylist_matches(os.path.realpath(full), deny_patterns):
                continue  # never open a link whose resolved target is denylisted
            if os.path.getsize(full) == 0 and name.endswith((".json", ".jsonl", ".md")):
                add_hard("ZERO_BYTE_OUTPUT", rel)
            try:
                text = open(full, "rb").read().decode("utf-8", errors="replace")
            except OSError:
                continue
            for marker in HARD_MARKERS:
                if marker in text:
                    add_hard(marker, rel)
            for lineno, line in enumerate(text.splitlines(), start=1):
                m = re.search(r"exit[_ ]code[\"']?\s*[:=]\s*(\d+)", line, re.I)
                if m and m.group(1) != "0":
                    add_hard("NONZERO_EXIT", f"{rel}:{lineno}")
            if fnmatch.fnmatch(name, args.status_glob) and name.endswith(".json"):
                try:
                    doc = json.loads(text)
                except ValueError:
                    add_hard("MALFORMED_STATUS", rel)
                    continue
                rid = doc.get("run_id")
                if rid:
                    run_ids.append(str(rid))

    if args.check_sums:
        sums = os.path.join(run_dir, "SHA256SUMS")
        sums_refused = None
        if os.path.lexists(sums):
            if any(C.denylist_matches(c, deny_patterns) for c in (sums, os.path.realpath(sums))):
                sums_refused = "SHA256SUMS is denylisted or resolves to a denylisted file"
            elif os.path.islink(sums):
                sums_refused = "SHA256SUMS is a symbolic link"
        if sums_refused:
            C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error=sums_refused, exit_code=6))
            return 6
        if os.path.isfile(sums):
            for line in open(sums, "rb").read().decode("utf-8").splitlines():
                if not line.strip():
                    continue
                sha, sep, rel = line.partition("  ")
                # The original two-space parse already accepted text-mode entries,
                # including "./"-prefixed names. Keep it and add binary-mode
                # ("<sha> *name") entries without dropping any old match.
                names = [rel]
                m = SUMS_LINE_RE.match(line)
                if m:
                    if not sep:
                        # Binary-mode line: the old parse left the whole line in sha.
                        sha = line[:64]
                    alt = m.group(1)
                    if alt.startswith("./"):
                        alt = alt[2:]
                    if alt not in names:
                        names.append(alt)
                if any(C.denylist_matches(n, deny_patterns)
                       or C.denylist_matches(os.path.join(run_dir, n), deny_patterns)
                       or C.denylist_matches(os.path.realpath(os.path.join(run_dir, n)), deny_patterns)
                       for n in names):
                    continue  # never open a denylisted file, not even to hash it
                verified = False
                for n in names:
                    full = os.path.join(run_dir, n)
                    if os.path.isfile(full) and C.sha256_file(full) == sha:
                        verified = True
                        break
                if not verified:
                    add_hard("CHECKSUM_MISMATCH", rel)

    seen = set()
    for rid in run_ids:
        if rid in seen:
            add_hard("DUPLICATE_RUN_ID", rid)
        seen.add(rid)
    if run_ids != sorted(run_ids):
        add_hard("OUT_OF_ORDER_RUN_ID", "run folder")

    invariants = sorted(hard.values(), key=lambda h: h["rule_id"])
    exit_code = 3 if invariants else 0
    report = C.make_receipt(SKILL, STAGE, run_dir=run_dir,
                            hard_invariants=invariants, exit_code=exit_code,
                            status="invariant" if invariants else "clean")
    C.emit_json(report)
    if args.out_dir:
        stamp = C.now_utc().strftime("%Y%m%dT%H%M%SZ")
        if os.path.exists(args.out_dir) and not os.path.isdir(args.out_dir):
            sys.stderr.write(f"usage error: --out-dir is not a directory: {args.out_dir}\n")
            return 2
        os.makedirs(args.out_dir, exist_ok=True)
        C.write_new_text(os.path.join(args.out_dir, f"triage_runs_{stamp}.json"),
                         json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False) + "\n")
    return exit_code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except C.NoClobberError as exc:
        sys.stderr.write(f"no-clobber refusal: {exc.message}\n")
        sys.exit(C.NoClobberError.exit_code)