#!/usr/bin/env python3
"""triage_logs.py — structured log triage in Eastern Time with redaction.

Streams log files, parses timestamps and severity per line (jsonl, plain, or
auto), normalizes timestamps to America/New_York, groups errors and warnings
by normalized signature, and reports hard invariants and operational signals.
All thresholds come from a JSON threshold file or documented defaults; the
universal skill holds zero private or host-specific constants.

Exit codes: 0 clean | 1 internal | 2 usage or invalid threshold file |
3 hard invariant found | 4 no-clobber | 6 refused input | 7 operational
warnings only.

Invoke: PYTHONDONTWRITEBYTECODE=1 python3 -B triage_logs.py <log-file>...
        [--log-format auto|jsonl|plain] [--assume-tz <IANA zone>]
        [--thresholds <file.json>] [--component-field <name>]
        [--run-id-field <name>] [--samples 1..3] [--out-dir <dir>]
        [--receipt-dir <dir>]
"""

from __future__ import annotations

import argparse
import hashlib
import datetime as dt
import json
import os
import re
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C

SKILL = "log-anomaly-triage"
STAGE = "triage"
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

DEFAULT_THRESHOLDS = {
    "schema_version": "1",
    "stall_gap_seconds": 600,
    "latency_p95_baseline_multiple": 2.0,
    "latency_cap_fraction": 0.8,
    "failure_rate_warn": 0.05,
    "consecutive_failures_warn": 2,
    "retry_storm_count": 5,
}
ALLOWED_THRESHOLD_KEYS = set(DEFAULT_THRESHOLDS) | {"workflow"}

TS_ISO = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?")
SEV_RE = re.compile(r"\b(ERROR|WARN|WARNING|CRIT|FATAL|INFO|DEBUG)\b", re.I)
HARD_MARKERS = ("VOID", "PROFILE_AUDIT_FAILED", "EXIT_WITHOUT_DONE")
SIG_TS = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?")
SIG_CLOCK = re.compile(r"\b\d{2}:\d{2}:\d{2}\b")
SIG_HEX = re.compile(r"\b[0-9a-fA-F]{8,}\b")
SIG_UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
SIG_PATH = re.compile(r"(?:/[\w.-]+){2,}")
SIG_NUM = re.compile(r"\b\d+(?:\.\d+)?\b")


def normalize_signature(msg: str) -> str:
    msg = SIG_TS.sub("<TS>", msg)
    msg = SIG_CLOCK.sub("<TS>", msg)
    msg = SIG_UUID.sub("<UUID>", msg)
    msg = SIG_HEX.sub("<HEX>", msg)
    msg = SIG_PATH.sub("<PATH>", msg)
    msg = SIG_NUM.sub("<NUM>", msg)
    return msg


def parse_ts(raw: str, assume_tz: str | None):
    """Return (et_iso, note) or (None, TS_INVALID)."""
    try:
        d = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None, "TS_INVALID"
    et, note = C.to_et(d, assume_tz)
    return et, note


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("logs", nargs="+")
    ap.add_argument("--log-format", choices=["auto", "jsonl", "plain"], default="auto")
    ap.add_argument("--assume-tz", default=None)
    ap.add_argument("--thresholds", default=None)
    ap.add_argument("--component-field", default=None)
    ap.add_argument("--run-id-field", default=None)
    ap.add_argument("--samples", type=int, default=1)
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--receipt-dir", default=None)
    args = ap.parse_args(argv)

    if args.assume_tz:
        try:
            ZoneInfo(args.assume_tz)
        except Exception:
            C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error="invalid --assume-tz zone", exit_code=2))
            return 2

    try:
        deny_patterns = C.load_denylist(DENYLIST)
    except C.DenylistError as exc:
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error",
                                   error=f"denylist unavailable, refusing to continue: {exc.message}",
                                   exit_code=2))
        return 2
    if args.thresholds and cli_path_denylisted(args.thresholds, deny_patterns):
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error",
                                   error="--thresholds file is denylisted", exit_code=6))
        return 6

    thresholds = dict(DEFAULT_THRESHOLDS)
    threshold_source = "default"
    threshold_sha = None
    if args.thresholds:
        try:
            doc = json.loads(open(args.thresholds, "rb").read().decode("utf-8"))
        except (OSError, ValueError):
            C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error="invalid threshold file", exit_code=2))
            return 2
        unknown = set(doc) - ALLOWED_THRESHOLD_KEYS
        if unknown:
            C.emit_json(C.make_receipt(SKILL, STAGE, status="error",
                                       error=f"unknown threshold keys: {sorted(unknown)}", exit_code=2))
            return 2
        thresholds.update(doc)
        threshold_source = "file"
        threshold_sha = C.sha256_file(args.thresholds)

    groups: dict[tuple, dict] = {}
    hard: dict[str, dict] = {}
    signals: dict[str, dict] = {}
    ts_stats = {"converted": 0, "TS_AMBIGUOUS": 0, "TS_INVALID": 0}
    redactions_total = 0
    low_n_warnings: list[str] = []
    inputs = []
    last_ts_by_file: dict[str, dt.datetime] = {}
    retries = 0
    run_ids_seen: dict = {}

    def add_hard(rule_id, loc):
        h = hard.setdefault(rule_id, {"rule_id": rule_id, "count": 0, "locations": []})
        h["count"] += 1
        if len(h["locations"]) < 20:
            h["locations"].append(loc)

    def add_signal(rule_id, loc, threshold=None, raw=None):
        s = signals.setdefault(rule_id, {"rule_id": rule_id, "count": 0, "threshold": threshold,
                                         "low_n": False, "raw_k_over_n": raw})
        s["count"] += 1

    for path in args.logs:
        if C.denylist_matches(path, deny_patterns) or not os.path.isfile(path):
            C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error=f"refused: {path}", exit_code=6))
            return 6
        raw_bytes = open(path, "rb").read()
        inputs.append({"path": path, "sha256": C.sha256_bytes(raw_bytes),
                       "bytes": len(raw_bytes), "lines": raw_bytes.count(b"\n")})
        fmt = args.log_format
        if fmt == "auto":
            fmt = "jsonl" if raw_bytes.lstrip().startswith(b"{") else "plain"
        text = raw_bytes.decode("utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), start=1):
            loc = f"{path}:{lineno}"
            sev = None
            msg = line
            ts_raw = None
            if fmt == "jsonl":
                try:
                    obj = json.loads(line)
                    sev = str(obj.get("level") or obj.get("severity") or "")
                    msg = str(obj.get("message") or obj.get("msg") or line)
                    ts_raw = obj.get("timestamp") or obj.get("time")
                except ValueError:
                    add_hard("MALFORMED_JSON", loc)
            if ts_raw is None:
                m = TS_ISO.search(line)
                ts_raw = m.group(0) if m else None
            if sev is None:
                m = SEV_RE.search(line)
                sev = m.group(1).upper() if m else "INFO"
            sev = sev.upper()

            if ts_raw:
                et, note = parse_ts(str(ts_raw), args.assume_tz)
                if note == "TS_INVALID":
                    ts_stats["TS_INVALID"] += 1
                else:
                    ts_stats["converted"] += 1
                    if note == "TS_AMBIGUOUS":
                        ts_stats["TS_AMBIGUOUS"] += 1
                    try:
                        t = dt.datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
                        if t.tzinfo is None and args.assume_tz:
                            t = t.replace(tzinfo=ZoneInfo(args.assume_tz))
                        if t.tzinfo is None:
                            t = t.replace(tzinfo=dt.timezone.utc)
                        prev = last_ts_by_file.get(path)
                        if prev and (t - prev).total_seconds() > thresholds["stall_gap_seconds"]:
                            add_signal("STALL_GAP", loc, thresholds["stall_gap_seconds"])
                        last_ts_by_file[path] = t
                    except ValueError:
                        pass

            if "exit_code" in line or "exit code" in line:
                m = re.search(r"exit[_ ]code[\"']?\s*[:=]\s*(\d+)", line, re.I)
                if m and m.group(1) != "0":
                    add_hard("NONZERO_EXIT", loc)
            for marker in HARD_MARKERS:
                if marker in line:
                    add_hard(marker, loc)
            if re.search(r"\bretry\b", line, re.I):
                retries += 1
            if retries >= thresholds["retry_storm_count"]:
                add_signal("RETRY_STORM", loc, thresholds["retry_storm_count"])
                retries = 0

            if args.run_id_field and fmt == "jsonl":
                try:
                    rid = json.loads(line).get(args.run_id_field)
                    if rid is not None:
                        run_ids_seen[rid] = run_ids_seen.get(rid, 0) + 1
                except ValueError:
                    pass

            if sev in ("ERROR", "CRIT", "FATAL", "WARN", "WARNING"):
                sig, _ = C.redact_text(normalize_signature(msg))
                key = (sig, sev)
                g = groups.setdefault(key, {
                    # Never echo message text: the group signature is reported as its SHA-256 and length.
                    "signature_sha256": hashlib.sha256(sig.encode("utf-8")).hexdigest(),
                    "signature_chars": len(sig), "severity": sev, "component": None, "run_id": None,
                    "count": 0, "unique_affected": 0, "first_seen_et": None, "last_seen_et": None,
                    "first_seen_raw": ts_raw, "last_seen_raw": ts_raw, "samples": []})
                g["count"] += 1
                if ts_raw:
                    et, _ = parse_ts(str(ts_raw), args.assume_tz)
                    if g["first_seen_et"] is None:
                        g["first_seen_et"] = et
                    g["last_seen_et"] = et
                if len(g["samples"]) < max(1, min(3, args.samples)):
                    red, n = C.redact_text(line)
                    redactions_total += n
                    # Never echo log text: describe the sample by location, length, and hash only.
                    g["samples"].append({"location": loc, "chars": len(red),
                                         "redacted_sha256": hashlib.sha256(red.encode("utf-8")).hexdigest()})
                if args.component_field and fmt == "jsonl":
                    try:
                        g["component"] = json.loads(line).get(args.component_field)
                    except ValueError:
                        pass

    for rid, n in run_ids_seen.items():
        if n > 1:
            add_hard("DUPLICATE_RUN_ID", f"{rid} x{n}")

    hard_invariants = sorted(hard.values(), key=lambda h: h["rule_id"])
    operational = sorted(signals.values(), key=lambda s: s["rule_id"])
    n_runs = max(1, len(run_ids_seen))
    if len(run_ids_seen) < 10:
        low_n_warnings.append(f"LOW_N: only {len(run_ids_seen)} run identifiers seen (<10); raw k/N reported")

    exit_code = 0
    if hard_invariants:
        exit_code = 3
    elif operational:
        exit_code = 7

    report = C.make_receipt(
        SKILL, STAGE,
        inputs=inputs,
        thresholds={"source": threshold_source, "file_sha256": threshold_sha, "values": thresholds},
        hard_invariants=hard_invariants,
        operational_signals=operational,
        groups=[groups[k] for k in sorted(groups, key=lambda k: (k[1], k[0]))],
        timestamps=ts_stats,
        redactions_total=redactions_total,
        low_n_warnings=low_n_warnings,
        exit_code=exit_code,
        status="clean" if exit_code == 0 else ("invariant" if exit_code == 3 else "warning"))
    C.emit_json(report)

    if args.out_dir:
        stamp = C.now_utc().strftime("%Y%m%dT%H%M%SZ")
        if os.path.exists(args.out_dir) and not os.path.isdir(args.out_dir):
            sys.stderr.write(f"usage error: --out-dir is not a directory: {args.out_dir}\n")
            return 2
        os.makedirs(args.out_dir, exist_ok=True)
        C.write_new_text(os.path.join(args.out_dir, f"triage_{stamp}.json"),
                         json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False) + "\n")
    if args.receipt_dir:
        stamp = C.now_utc().strftime("%Y%m%dT%H%M%SZ")
        if os.path.exists(args.receipt_dir) and not os.path.isdir(args.receipt_dir):
            sys.stderr.write(f"usage error: --receipt-dir is not a directory: {args.receipt_dir}\n")
            return 2
        os.makedirs(args.receipt_dir, exist_ok=True)
        C.write_new_text(os.path.join(args.receipt_dir, f"{SKILL}_{stamp}_triage.receipt.json"),
                         json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False) + "\n")
    return exit_code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except C.NoClobberError as exc:
        sys.stderr.write(f"no-clobber refusal: {exc.message}\n")
        sys.exit(C.NoClobberError.exit_code)