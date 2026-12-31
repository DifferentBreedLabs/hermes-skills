#!/usr/bin/env python3
"""describe_table.py — descriptive statistics from a saved table only.

Reads a saved typed table (CSV or JSONL) and its metadata sidecar; computes
descriptive statistics overall and per stratum; records dropped-row counts
and reasons. Observed and derived values are kept in separate blocks.

Percentile method: linear interpolation (inclusive), recorded in metadata.
Binary outcomes: k/N, proportion, Wilson 95% CI; Clopper-Pearson when N < 40.
LOW_N warning when N < 10; asymptotic p-values suppressed when N < 5.

Exit codes: 0 completed | 1 internal | 2 usage/missing sidecar | 3 metadata
or schema check failure | 4 no-clobber | 6 refused.

Invoke: PYTHONDONTWRITEBYTECODE=1 python3 -B describe_table.py --table <path>
        --meta <path.meta.json> [--value <col>]... [--binary <col>]...
        [--stratum <col>]... [--na <token>]... [--out-dir <dir>]
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C

SKILL = "stats-and-static-charts"
STAGE = "describe"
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
SCRIPT_PATH = os.path.abspath(__file__)


def percentile(sorted_vals: list[float], p: float) -> float:
    """Linear interpolation (inclusive) percentile."""
    if not sorted_vals:
        return float("nan")
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    k = (n - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


def _betacf(a: float, b: float, x: float) -> float:
    maxit, eps, fpmin = 200, 3e-16, 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, maxit + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        de = d * c
        h *= de
        if abs(de - 1.0) < eps:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    lbeta = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
    front = math.exp(lbeta + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - math.exp(lbeta + b * math.log1p(-x) + a * math.log(x)) * _betacf(b, a, 1.0 - x) / b


def clopper_pearson(k: int, n: int, conf: float = 0.95) -> tuple[float, float]:
    alpha = 1.0 - conf
    lo = 0.0 if k == 0 else betainc(k, n - k + 1, alpha / 2.0)
    hi = 1.0 if k == n else betainc(n - k, k + 1, 1.0 - alpha / 2.0)
    return lo, hi


def wilson(k: int, n: int, conf: float = 0.95) -> tuple[float, float]:
    if n == 0:
        return float("nan"), float("nan")
    z = 1.959963985 if conf == 0.95 else 1.644853627
    ph = k / n
    denom = 1.0 + z * z / n
    center = (ph + z * z / (2 * n)) / denom
    half = z * math.sqrt(ph * (1 - ph) / n + z * z / (4 * n * n)) / denom
    return center - half, center + half


def describe(values: list[float]) -> dict:
    sv = sorted(values)
    n = len(sv)
    mean = statistics.fmean(sv)
    sd = statistics.stdev(sv) if n > 1 else 0.0
    return {
        "N": n, "min": sv[0], "p10": percentile(sv, 10), "p25": percentile(sv, 25),
        "median": percentile(sv, 50), "p75": percentile(sv, 75),
        "iqr": percentile(sv, 75) - percentile(sv, 25), "p90": percentile(sv, 90),
        "p95": percentile(sv, 95), "max": sv[-1], "mean": mean, "sd": sd,
    }


def load_table(path: str, na_tokens: set[str]):
    if path.endswith(".jsonl"):
        rows = [json.loads(ln) for ln in open(path, "rb").read().decode("utf-8").splitlines() if ln.strip()]
        cols = sorted({k for r in rows for k in r})
        return rows, cols
    with open(path, "r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        rows = [dict(r) for r in reader]
        return rows, list(reader.fieldnames or [])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--table", required=True)
    ap.add_argument("--meta", required=True)
    ap.add_argument("--value", action="append", default=[])
    ap.add_argument("--binary", action="append", default=[])
    ap.add_argument("--stratum", action="append", default=[])
    ap.add_argument("--na", action="append", default=None)
    ap.add_argument("--out-dir", default=None)
    args = ap.parse_args(argv)

    try:
        deny_patterns = C.load_denylist(DENYLIST)
    except C.DenylistError as exc:
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error",
                                   error=f"denylist unavailable, refusing to continue: {exc.message}",
                                   exit_code=2))
        return 2
    if C.denylist_matches(args.table, deny_patterns) or not os.path.isfile(args.table):
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error="table refused", exit_code=6))
        return 6
    if cli_path_denylisted(args.meta, deny_patterns):
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error="--meta file is denylisted", exit_code=6))
        return 6
    if not os.path.isfile(args.meta):
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error="metadata sidecar missing", exit_code=2))
        return 2

    try:
        meta = json.loads(open(args.meta, "rb").read().decode("utf-8"))
    except (OSError, ValueError) as exc:
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error",
                                   error=f"unreadable metadata sidecar: {exc.__class__.__name__}", exit_code=2))
        return 2
    table_sha = C.sha256_file(args.table)
    if meta.get("source_sha256") != table_sha:
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error",
                                   error="source_sha256 mismatch", exit_code=3))
        return 3
    rows, cols = load_table(args.table, set(args.na or ["", "NULL"]))
    if meta.get("row_count") is not None and meta["row_count"] != len(rows):
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error",
                                   error="row_count mismatch", exit_code=3))
        return 3

    na_tokens = set(args.na or ["", "NULL"])
    observed: dict = {"rows": len(rows), "columns": cols}
    derived: dict = {"percentile_method": "linear interpolation (inclusive)"}
    low_n: list[str] = []
    dropped = {"non_numeric": 0, "void_excluded": 0, "missing": 0}

    for col in args.value:
        vals, strata = [], {}
        for r in rows:
            raw = r.get(col)
            if raw in na_tokens or raw is None:
                dropped["missing"] += 1
                continue
            if str(raw).strip().upper() == "VOID":
                dropped["void_excluded"] += 1
                continue
            try:
                v = float(raw)
            except (TypeError, ValueError):
                dropped["non_numeric"] += 1
                continue
            vals.append(v)
            st = r.get(args.stratum[0]) if args.stratum else None
            strata.setdefault(st, []).append(v)
        if len(vals) < 10:
            low_n.append(f"LOW_N {col}: N={len(vals)} (<10); raw values reported")
        derived[col] = describe(vals)
        if len(vals) < 5:
            derived[col]["asymptotic_p_suppressed"] = True
        if args.stratum:
            derived[col + "_by_stratum"] = {str(st): describe(v) for st, v in sorted(strata.items(), key=lambda kv: str(kv[0]))}

    for col in args.binary:
        k = n = 0
        for r in rows:
            raw = str(r.get(col, "")).strip().lower()
            if raw in ("1", "true", "pass", "ok"):
                k += 1
                n += 1
            elif raw in ("0", "false", "fail", "void"):
                n += 1
        if n < 10:
            low_n.append(f"LOW_N {col}: N={n} (<10); raw k/N reported")
        ci = clopper_pearson(k, n) if n < 40 else wilson(k, n)
        derived[col] = {"k_over_n": f"{k}/{n}", "proportion": (k / n) if n else None,
                        "ci95": list(ci), "ci_method": "clopper-pearson" if n < 40 else "wilson"}

    receipt = C.make_receipt(SKILL, STAGE, observed=observed, derived=derived,
                             metadata={"source_sha256": table_sha,
                                       "seed": None, "resamples": None,
                                       "dropped": dropped, "LOW_N": low_n},
                             exit_code=0, status="completed")
    C.emit_json(receipt)
    if args.out_dir:
        if os.path.exists(args.out_dir) and not os.path.isdir(args.out_dir):
            sys.stderr.write(f"usage error: --out-dir is not a directory: {args.out_dir}\n")
            return 2
        os.makedirs(args.out_dir, exist_ok=True)
        base = os.path.splitext(os.path.basename(args.table))[0]
        C.write_new_text(os.path.join(args.out_dir, f"{base}.stats.json"),
                         json.dumps(receipt, sort_keys=True, indent=2, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except C.NoClobberError as exc:
        sys.stderr.write(f"no-clobber refusal: {exc.message}\n")
        sys.exit(C.NoClobberError.exit_code)