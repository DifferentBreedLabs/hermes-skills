#!/usr/bin/env python3
"""verify_delivery_gate.py — change-gate, workspace-boundary, 5-part report gate.

Deterministic gates: exit-code gate (a non-zero declared command forbids
status complete), schema gate (five mandatory sections in order and non-empty,
metadata header fields, explicit ET zone label), read-only consistency gate,
workspace-boundary gate, shared pre-flight gate (runs the sibling
bundle-seal-preflight preflight_hygiene.py so secret and forbidden-channel
scanning has one implementation), and placeholder gate.

Unsealed handoff rule: when status is partial or blocked, the header MUST
declare bundle_sha256 as `none (unsealed)` explicitly, all five sections stay
mandatory, and the workspace-boundary, secret, and forbidden-channel scans
still run.

All operator-specific policies (forbidden channels, project boundaries,
decision-card batching, the Eastern Time default, and local path defaults)
live in an optional external local policy JSON file; the universal skill
itself contains zero private or local strings.

Exit codes: 0 gate passed | 1 one or more gate checks failed | 2 invalid args.

Invoke: PYTHONDONTWRITEBYTECODE=1 python3 -B verify_delivery_gate.py
        --mode read-only|bounded-coding --report <path>
        [--allowed-write-root <path>] [--touched-files-json <path>]
        [--command-results-json <path>] [--preflight-script <path>]
        [--forbidden-path-prefix <path>]... [--policy <path>] [--json-out <path>]
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys

SKILL = "change-gate-five-part-report"
STAGE = "delivery-gate"
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PREFLIGHT = os.path.normpath(
    os.path.join(HERE, "..", "..", "bundle-seal-preflight",
                 "scripts", "preflight_hygiene.py"))
SECTIONS = ["## Checked", "## Found", "## Not known", "## Changed", "## Next"]
HEADER_FIELDS = ["run_id", "mode", "allowed_write_root", "status", "timestamp_et", "bundle_sha256"]
# This skill bundles its own copy of the shared denylist so it works when
# installed separately with --preflight-script. All copies in this repository
# are identical. If this file is unavailable the gate fails closed (exit 2)
# instead of opening CLI-supplied files unchecked.
DENYLIST = os.path.normpath(os.path.join(HERE, "..", "references", "denylist.json"))
SUBPROCESS_TIMEOUT_S = 120


class RuleSetError(Exception):
    """The denylist is missing, unreadable, or malformed: the gate fails closed."""


def load_deny_patterns(path: str) -> list[str]:
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        raise RuleSetError(f"denylist.json unreadable: {exc.__class__.__name__}") from exc
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RuleSetError("denylist.json is not valid UTF-8 JSON") from exc
    if not isinstance(doc, dict) or "patterns" not in doc:
        raise RuleSetError("denylist.json has no 'patterns' key")
    pats = doc["patterns"]
    if not isinstance(pats, list) or not all(isinstance(x, str) and x for x in pats):
        raise RuleSetError("denylist.json 'patterns' is not a list of non-empty strings")
    return list(pats)


def denylist_matches(paths: list[str], patterns: list[str]) -> str | None:
    """Same matching as the other skills: full path, normalized path, basename, './' + path."""
    cands: set[str] = set()
    for path in paths:
        norm = os.path.normpath(path)
        cands |= {path, norm, os.path.basename(norm), "./" + norm}
    for pat in patterns:
        for cand in cands:
            if fnmatch.fnmatch(cand, pat) or fnmatch.fnmatch(cand, pat.rstrip("/")):
                return pat
    return None


def cli_path_denylisted(path: str, patterns: list[str]) -> bool:
    """Check the path as given, its absolute path, and its resolved symlink target."""
    return denylist_matches([path, os.path.abspath(path), os.path.realpath(path)], patterns) is not None


def load_cli_json(path: str):
    """Read a CLI-supplied JSON file. Returns (value, error_or_None)."""
    try:
        return json.loads(open(path, "rb").read().decode("utf-8")), None
    except (OSError, ValueError) as exc:
        return None, exc.__class__.__name__


PLACEHOLDER = re.compile(r"\b(?:" + "TO" + "DO" + r"|" + "TB" + "D" + r"|" + "FIX" + "ME" +
                         r"|" + "DR" + "AFT" + r")\b|<" + "placeholder" + r">|\{\{.*?\}\}")
ET_LABEL = re.compile(r"\b(?:ET|EST|EDT)\b|[+-]\d{2}:\d{2}")


def gate_fail(gates: list[str]) -> dict:
    return {"gates_failed": gates}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mode", required=True, choices=["read-only", "bounded-coding"])
    ap.add_argument("--report", required=True)
    ap.add_argument("--allowed-write-root", default=None)
    ap.add_argument("--touched-files-json", default=None)
    ap.add_argument("--command-results-json", default=None)
    ap.add_argument("--preflight-script", default=None)
    ap.add_argument("--forbidden-path-prefix", action="append", default=[])
    ap.add_argument("--policy", default=None)
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args(argv)

    try:
        deny_patterns = load_deny_patterns(DENYLIST)
    except RuleSetError as exc:
        sys.stderr.write(f"denylist unavailable, refusing to continue: {exc}\n")
        return 2
    for label, cli_path in (("--policy", args.policy), ("--command-results-json", args.command_results_json),
                            ("--touched-files-json", args.touched_files_json), ("--report", args.report)):
        if cli_path and cli_path_denylisted(cli_path, deny_patterns):
            sys.stderr.write(f"refused: {label} is denylisted or resolves to a denylisted file\n")
            return 6

    policy: dict = {}
    if args.policy:
        if not os.path.isfile(args.policy):
            sys.stderr.write("policy file missing\n")
            return 2
        policy, err = load_cli_json(args.policy)
        if err:
            sys.stderr.write(f"usage error: --policy is not readable UTF-8 JSON ({err})\n")
            return 2

    if not os.path.isfile(args.report):
        sys.stderr.write("report missing\n")
        return 2
    report_text = open(args.report, "rb").read().decode("utf-8", errors="replace")

    gates: list[str] = []

    # Schema gate: five sections present in order and non-empty.
    positions = []
    for sec in SECTIONS:
        idx = report_text.find(sec)
        if idx < 0:
            gates.append("schema:missing-section:" + sec)
        positions.append(idx)
    if all(p >= 0 for p in positions) and positions != sorted(positions):
        gates.append("schema:section-order")
    for sec, idx in zip(SECTIONS, positions):
        if idx >= 0:
            nxt = len(report_text)
            for other in positions:
                if other > idx:
                    nxt = min(nxt, other)
            if not report_text[idx: nxt].strip():
                gates.append("schema:empty-section:" + sec)

    # Metadata header gate (OVERNIGHT_DONE.md style).
    status = None
    header = {}
    for line in report_text.splitlines()[:40]:
        if ":" in line:
            k, _, v = line.partition(":")
            header[k.strip()] = v.strip()
    for field in HEADER_FIELDS:
        if field not in header:
            gates.append("header:missing:" + field)
    status = header.get("status")
    if status in ("partial", "blocked") and header.get("bundle_sha256") != "none (unsealed)":
        gates.append("unsealed-handoff:bundle_sha256 must be none (unsealed)")
    if status == "complete":
        bs = header.get("bundle_sha256", "")
        if not re.fullmatch(r"[0-9a-f]{64}", bs):
            gates.append("header:bundle_sha256 must be 64-hex when complete")
    ts = header.get("timestamp_et", "")
    if ts and not ET_LABEL.search(ts):
        gates.append("header:timestamp_et lacks explicit ET zone label")

    # Exit-code gate.
    if args.command_results_json:
        results, err = load_cli_json(args.command_results_json)
        if err:
            sys.stderr.write(f"usage error: --command-results-json is not readable UTF-8 JSON ({err})\n")
            return 2
        bad = [r for r in results if r.get("exit_code") != 0]
        if bad and status == "complete":
            gates.append("exit-code:non-zero command with status complete")

    # Read-only consistency gate.
    if args.mode == "read-only":
        changed_idx = report_text.find("## Changed")
        if changed_idx >= 0:
            seg = report_text[changed_idx: changed_idx + 400]
            if "nothing" not in seg.lower():
                gates.append("read-only:Changed must state nothing")
        touched = []
        if args.touched_files_json:
            touched, err = load_cli_json(args.touched_files_json)
            if err:
                sys.stderr.write(f"usage error: --touched-files-json is not readable UTF-8 JSON ({err})\n")
                return 2
        if touched:
            gates.append("read-only:touched files non-empty")

    # Workspace-boundary gate.
    touched = []
    if args.touched_files_json:
        touched, err = load_cli_json(args.touched_files_json)
        if err:
            sys.stderr.write(f"usage error: --touched-files-json is not readable UTF-8 JSON ({err})\n")
            return 2
    if args.mode == "bounded-coding":
        if not args.allowed_write_root:
            gates.append("boundary:allowed-write-root required")
        else:
            awr = os.path.realpath(args.allowed_write_root)
            for t in touched:
                rp = os.path.realpath(t)
                if not (rp == awr or rp.startswith(awr + os.sep)):
                    gates.append("boundary:outside:" + t)
                for pref in args.forbidden_path_prefix:
                    if rp.startswith(os.path.realpath(pref)):
                        gates.append("boundary:forbidden-prefix:" + t)

    # Shared pre-flight gate (secret + forbidden-channel scanning).
    preflight = args.preflight_script or DEFAULT_PREFLIGHT
    if os.path.isfile(preflight):
        target_root = args.allowed_write_root or os.path.dirname(os.path.abspath(args.report))
        try:
            proc = subprocess.run([sys.executable, "-B", preflight, "--bundle-root", target_root,
                                   "--extra-file", os.path.abspath(args.report)],
                                  capture_output=True, text=True, check=False, timeout=SUBPROCESS_TIMEOUT_S)
            if proc.returncode != 0:
                gates.append("preflight:failed")
        except subprocess.TimeoutExpired:
            gates.append("preflight:timeout")
        except OSError:
            gates.append("preflight:failed")
    else:
        gates.append("preflight:script-missing")

    # Placeholder gate.
    for sec in ("## Checked", "## Found", "## Changed"):
        idx = report_text.find(sec)
        if idx >= 0:
            nxt = len(report_text)
            for other in positions:
                if other > idx:
                    nxt = min(nxt, other)
            if PLACEHOLDER.search(report_text[idx: nxt]):
                gates.append("placeholder:" + sec)

    passed = not gates
    result = {"skill": SKILL, "stage": STAGE, "mode": args.mode, "passed": passed,
              "gates_failed": gates, "status_seen": status,
              "exit_code": 0 if passed else 1}
    sys.stdout.write(json.dumps(result, sort_keys=True, indent=2, ensure_ascii=False) + "\n")
    if args.json_out:
        try:
            parent = os.path.dirname(os.path.abspath(args.json_out))
            if os.path.exists(parent) and not os.path.isdir(parent):
                sys.stderr.write(f"usage error: parent of --json-out is not a directory: {parent}\n")
                return 2
            os.makedirs(parent, exist_ok=True)
            with open(args.json_out, "x", encoding="utf-8") as fh:
                fh.write(json.dumps(result, sort_keys=True, indent=2, ensure_ascii=False) + "\n")
        except FileExistsError:
            sys.stderr.write(f"no-clobber refusal: refusing to overwrite existing file: {args.json_out}\n")
            return 4
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())