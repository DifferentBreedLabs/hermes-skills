#!/usr/bin/env python3
"""compare_groups.py — compare group A with group B on saved tables.

Paired by item or prompt identifier when possible (median paired delta,
paired bootstrap 95% CI, Wilcoxon signed-rank for continuous outcomes or
McNemar for binary), otherwise unpaired (Mann-Whitney U, Cliff's delta,
bootstrap CI). Fixed integer seed and resample count B >= 2000 are mandatory
for bootstrap and recorded in output metadata.

Exit codes: 0 completed | 1 internal | 2 usage/missing seed/B<2000 |
3 metadata or schema failure | 4 no-clobber | 6 refused.

Invoke: PYTHONDONTWRITEBYTECODE=1 python3 -B compare_groups.py --table <path>
        --meta <path.meta.json> --group-column <name> --group-a <value>
        --group-b <value> --value <col> [--pair-id <col>] [--binary]
        --seed <int> [--resamples <int>] [--stratum <col>]... [--out-dir <dir>]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C
from describe_table import load_table

SKILL = "stats-and-static-charts"
STAGE = "compare"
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


def normal_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def wilcoxon_signed_rank(deltas: list[float]) -> float:
    """Two-sided p via normal approximation with tie correction."""
    nz = [d for d in deltas if d != 0]
    n = len(nz)
    if n == 0:
        return 1.0
    ranked = sorted(range(n), key=lambda i: abs(nz[i]))
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and abs(nz[ranked[j + 1]]) == abs(nz[ranked[i]]):
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[ranked[k]] = avg
        i = j + 1
    w_plus = sum(r for r, d in zip(ranks, nz) if d > 0)
    mu = n * (n + 1) / 4.0
    sigma = math.sqrt(n * (n + 1) * (2 * n + 1) / 24.0)
    if sigma == 0:
        return 1.0
    z = (w_plus - mu) / sigma
    return 2.0 * (1.0 - normal_cdf(abs(z)))


def mann_whitney(a: list[float], b: list[float]) -> tuple[float, float]:
    """Returns (U, two-sided p normal approximation)."""
    na, nb = len(a), len(b)
    if na == 0 or nb == 0:
        return 0.0, 1.0
    allv = sorted([(v, 0) for v in a] + [(v, 1) for v in b])
    ranks = {}
    i = 0
    while i < len(allv):
        j = i
        while j + 1 < len(allv) and allv[j + 1][0] == allv[i][0]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[k] = avg
        i = j + 1
    ra = sum(ranks[i] for i in range(len(allv)) if allv[i][1] == 0)
    u = ra - na * (na + 1) / 2.0
    mu = na * nb / 2.0
    sigma = math.sqrt(na * nb * (na + nb + 1) / 12.0)
    p = 1.0 if sigma == 0 else 2.0 * (1.0 - normal_cdf(abs(u - mu) / sigma))
    return u, p


def cliffs_delta(a: list[float], b: list[float]) -> float:
    gt = lt = 0
    for x in a:
        for y in b:
            if x > y:
                gt += 1
            elif x < y:
                lt += 1
    return (gt - lt) / (len(a) * len(b))


def bootstrap_ci(deltas: list[float], seed: int, resamples: int) -> tuple[float, float]:
    rng = random.Random(seed)
    n = len(deltas)
    means = []
    for _ in range(resamples):
        means.append(statistics.fmean([deltas[rng.randrange(n)] for _ in range(n)]))
    means.sort()
    lo = means[int(0.025 * resamples)]
    hi = means[min(resamples - 1, int(0.975 * resamples))]
    return lo, hi


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--table", required=True)
    ap.add_argument("--meta", required=True)
    ap.add_argument("--group-column", required=True)
    ap.add_argument("--group-a", required=True)
    ap.add_argument("--group-b", required=True)
    ap.add_argument("--value", required=True)
    ap.add_argument("--pair-id", default=None)
    ap.add_argument("--binary", action="store_true")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--resamples", type=int, default=10000)
    ap.add_argument("--stratum", action="append", default=[])
    ap.add_argument("--out-dir", default=None)
    args = ap.parse_args(argv)

    if args.seed is None:
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error="--seed required for bootstrap", exit_code=2))
        return 2
    if args.resamples < 2000:
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error="resamples B must be >= 2000", exit_code=2))
        return 2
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
    if meta.get("source_sha256") != C.sha256_file(args.table):
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error="source_sha256 mismatch", exit_code=3))
        return 3

    rows, _ = load_table(args.table, {"", "NULL"})
    ga = [r for r in rows if str(r.get(args.group_column)) == args.group_a]
    gb = [r for r in rows if str(r.get(args.group_column)) == args.group_b]

    def num(r):
        try:
            return float(r[args.value])
        except (KeyError, TypeError, ValueError):
            return None

    paired = bool(args.pair_id)
    result: dict = {"paired": paired, "n_a": len(ga), "n_b": len(gb)}
    if paired:
        ia = {r[args.pair_id]: r for r in ga}
        ib = {r[args.pair_id]: r for r in gb}
        common = sorted(set(ia) & set(ib))
        deltas = []
        for pid in common:
            va, vb = num(ia[pid]), num(ib[pid])
            if va is None or vb is None:
                continue
            deltas.append(vb - va)
        result["n_paired"] = len(deltas)
        result["median_paired_delta"] = statistics.median(deltas) if deltas else None
        result["bootstrap_ci95"] = list(bootstrap_ci(deltas, args.seed, args.resamples)) if deltas else None
        if args.binary:
            b01 = sum(1 for d in deltas if d > 0)
            b10 = sum(1 for d in deltas if d < 0)
            chi = (abs(b01 - b10) - 1) ** 2 / (b01 + b10) if (b01 + b10) else 0.0
            result["mcnemar"] = {"b01": b01, "b10": b10, "chi2_continuity": chi}
        else:
            result["wilcoxon_signed_rank_p"] = wilcoxon_signed_rank(deltas)
    else:
        va = [v for v in map(num, ga) if v is not None]
        vb = [v for v in map(num, gb) if v is not None]
        u, p = mann_whitney(va, vb)
        result["mann_whitney_U"] = u
        result["mann_whitney_p"] = p
        result["cliffs_delta"] = cliffs_delta(va, vb)
        pooled = va + vb
        result["bootstrap_ci95_mean_diff"] = None
        if va and vb:
            rng = random.Random(args.seed)
            diffs = []
            for _ in range(args.resamples):
                sa = [va[rng.randrange(len(va))] for _ in va]
                sb = [vb[rng.randrange(len(vb))] for _ in vb]
                diffs.append(statistics.fmean(sb) - statistics.fmean(sa))
            diffs.sort()
            result["bootstrap_ci95_mean_diff"] = [diffs[int(0.025 * args.resamples)],
                                                  diffs[min(args.resamples - 1, int(0.975 * args.resamples))]]

    receipt = C.make_receipt(SKILL, STAGE, result=result,
                             metadata={"seed": args.seed, "resamples": args.resamples,
                                       "source_sha256": meta.get("source_sha256")},
                             exit_code=0, status="completed")
    C.emit_json(receipt)
    if args.out_dir:
        if os.path.exists(args.out_dir) and not os.path.isdir(args.out_dir):
            sys.stderr.write(f"usage error: --out-dir is not a directory: {args.out_dir}\n")
            return 2
        os.makedirs(args.out_dir, exist_ok=True)
        base = os.path.splitext(os.path.basename(args.table))[0]
        C.write_new_text(os.path.join(args.out_dir, f"{base}.compare.json"),
                         json.dumps(receipt, sort_keys=True, indent=2, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except C.NoClobberError as exc:
        sys.stderr.write(f"no-clobber refusal: {exc.message}\n")
        sys.exit(C.NoClobberError.exit_code)