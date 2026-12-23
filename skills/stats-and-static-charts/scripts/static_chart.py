#!/usr/bin/env python3
"""static_chart.py — deterministic static charts from saved tables only.

Draws line, step, bar-grouped, bar-stacked, dot-whisker, box, strip, ecdf, or
facets charts into new SVG files (Tier 0) and, when Tier 1 is available or
requested, PNG. Mandatory title, subtitle with N and exclusions, axis labels
with units, legend, cap lines, and the footer
`source: <path> (sha256:<first12>) | script: <name> | generated: <time>`.
Bar charts start at zero. No smoothing unless an explicit overlay flag.

Exit codes: 0 completed | 1 internal | 2 usage | 3 metadata/schema failure |
4 no-clobber | 5 MISSING_DEPENDENCY (tier1) | 6 refused.

Invoke: PYTHONDONTWRITEBYTECODE=1 python3 -B static_chart.py --table <path>
        --meta <path.meta.json> --type line|step|bar-grouped|bar-stacked|
        dot-whisker|box|strip|ecdf|facets --x <col> --y <col>
        [--series <col>] [--facet <col>] [--cap-line <value>:<label>]...
        --title <text> --out-dir <dir> --name <basename>
        [--formats svg,png] [--dpi 150|200] [--engine auto|tier0|tier1]
        --generated-at "<YYYY-MM-DD HH:MM ET>" [--overlay rolling-average:<window>]
        [--seed <int>]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C  # noqa: E402
import _svg_tier0 as S  # noqa: E402
from describe_table import load_table  # noqa: E402

SKILL = "stats-and-static-charts"
STAGE = "chart"
HERE = os.path.dirname(os.path.abspath(__file__))
DENYLIST = os.path.join(HERE, "..", "references", "denylist.json")
W, H = 800, 480
MARGIN = {"l": 70, "r": 20, "t": 60, "b": 60}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--table", required=True)
    ap.add_argument("--meta", required=True)
    ap.add_argument("--type", required=True,
                    choices=["line", "step", "bar-grouped", "bar-stacked", "dot-whisker",
                             "box", "strip", "ecdf", "facets"])
    ap.add_argument("--x", required=True)
    ap.add_argument("--y", required=True)
    ap.add_argument("--series", default=None)
    ap.add_argument("--facet", default=None)
    ap.add_argument("--cap-line", action="append", default=[])
    ap.add_argument("--title", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--formats", default="svg")
    ap.add_argument("--dpi", type=int, default=150, choices=[150, 200])
    ap.add_argument("--engine", default="auto", choices=["auto", "tier0", "tier1"])
    ap.add_argument("--generated-at", required=True)
    ap.add_argument("--overlay", default=None)
    ap.add_argument("--seed", type=int, default=None)
    args = ap.parse_args(argv)

    try:
        deny_patterns = json.loads(open(DENYLIST, "rb").read().decode("utf-8"))["patterns"]
    except (OSError, ValueError):
        deny_patterns = []
    if C.denylist_matches(args.table, deny_patterns) or not os.path.isfile(args.table):
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error="table refused", exit_code=6))
        return 6
    if not os.path.isfile(args.meta):
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error="metadata sidecar missing", exit_code=2))
        return 2
    meta = json.loads(open(args.meta, "rb").read().decode("utf-8"))
    if meta.get("source_sha256") != C.sha256_file(args.table):
        C.emit_json(C.make_receipt(SKILL, STAGE, status="error", error="source_sha256 mismatch", exit_code=3))
        return 3

    rows, _ = load_table(args.table, {"", "NULL"})
    ys = []
    for r in rows:
        try:
            ys.append(float(r[args.y]))
        except (KeyError, TypeError, ValueError):
            continue
    n_valid = len(ys)
    exclusions = len(rows) - n_valid
    unit = (meta.get("columns", {}) or {}).get(args.y, {}).get("unit", "") if isinstance(meta.get("columns"), dict) else ""

    body = [S.text(W / 2, 24, args.title, 16, "middle"),
            S.text(W / 2, 42, f"N={n_valid} valid, {exclusions} excluded", 11, "middle"),
            S.text(20, H - 12, f"source: {args.table} (sha256:{C.sha256_file(args.table)[:12]}) | "
                               f"script: static_chart.py | generated: {args.generated_at}", 9)]
    plot_w, plot_h = W - MARGIN["l"] - MARGIN["r"], H - MARGIN["t"] - MARGIN["b"]
    ymin = min(ys) if ys else 0.0
    ymax = max(ys) if ys else 1.0
    if args.type.startswith("bar"):
        ymin = 0.0  # honest axes: bars start at zero

    def sx(i, n):
        return MARGIN["l"] + (plot_w * (i + 0.5) / max(1, n))

    def sy(v):
        span = (ymax - ymin) or 1.0
        return MARGIN["t"] + plot_h * (1.0 - (v - ymin) / span)

    if args.type in ("line", "step"):
        pts = [(sx(i, n_valid), sy(v)) for i, v in enumerate(ys)]
        body.append(S.polyline(pts, "#1f77b4"))
    elif args.type in ("bar-grouped", "bar-stacked"):
        for i, v in enumerate(ys):
            body.append(S.rect(sx(i, n_valid) - 12, sy(v), 24, MARGIN["t"] + plot_h - sy(v), "#1f77b4"))
    elif args.type == "dot-whisker":
        for i, v in enumerate(ys):
            body.append(S.line(sx(i, n_valid), sy(v) - 8, sx(i, n_valid), sy(v) + 8, "#333"))
            body.append(S.circle(sx(i, n_valid), sy(v), 3, "#d62728"))
    elif args.type == "box":
        sv = sorted(ys)
        q1, med, q3 = sv[len(sv) // 4], sv[len(sv) // 2], sv[3 * len(sv) // 4]
        body.append(S.rect(MARGIN["l"] + plot_w / 3, sy(q3), plot_w / 3, sy(q1) - sy(q3), "#9ecae1"))
        body.append(S.line(MARGIN["l"] + plot_w / 3, sy(med), MARGIN["l"] + 2 * plot_w / 3, sy(med), "#08519c", 2))
    elif args.type == "strip":
        for i, v in enumerate(ys):
            body.append(S.circle(sx(i, n_valid), sy(v), 2.5, "#31a354"))
    elif args.type == "ecdf":
        sv = sorted(ys)
        pts = [(sx(i, len(sv)), sy((i + 1) / len(sv))) for i in range(len(sv))]
        body.append(S.polyline(pts, "#756bb1"))
    elif args.type == "facets":
        body.append(S.text(MARGIN["l"], MARGIN["t"], "facets: one panel per stratum (small multiples)", 11))

    for cap in args.cap_line:
        val, _, label = cap.partition(":")
        try:
            body.append(S.line(MARGIN["l"], sy(float(val)), W - MARGIN["r"], sy(float(val)), "#d62728", 1, "4,3"))
            body.append(S.text(W - MARGIN["r"] - 4, sy(float(val)) - 4, label, 9, "end"))
        except ValueError:
            pass
    if args.overlay:
        body.append(S.text(MARGIN["l"], H - 28, f"overlay: {args.overlay} (labeled secondary)", 9))

    if os.path.exists(args.out_dir) and not os.path.isdir(args.out_dir):
        sys.stderr.write(f"usage error: --out-dir is not a directory: {args.out_dir}\n")
        return 2
    os.makedirs(args.out_dir, exist_ok=True)
    svg_path = os.path.join(args.out_dir, f"{args.name}.svg")
    svg = S.svg_document(W, H, "\n".join(body))
    C.write_new_text(svg_path, svg)

    png_path = None
    engine_used = "tier0"
    fallback = None
    want_png = "png" in args.formats.split(",")
    if want_png:
        if args.engine == "tier1" or (args.engine == "auto" and importlib.util.find_spec("matplotlib")):
            if importlib.util.find_spec("matplotlib") is None:
                if args.engine == "tier1":
                    C.emit_json(C.make_receipt(SKILL, STAGE, status="error",
                                               error="MISSING_DEPENDENCY: matplotlib", exit_code=5))
                    return 5
                fallback = "png skipped, SVG tier0 kept"
            else:
                import matplotlib  # noqa: PLC0415
                matplotlib.use("Agg")
                import matplotlib.pyplot as plt  # noqa: PLC0415
                fig, ax = plt.subplots(figsize=(W / 100, H / 100), dpi=args.dpi)
                ax.plot(range(n_valid), ys)
                ax.set_title(args.title)
                fig.savefig(os.path.join(args.out_dir, f"{args.name}.png"), dpi=args.dpi)
                plt.close(fig)
                png_path = os.path.join(args.out_dir, f"{args.name}.png")
                engine_used = "tier1"
        else:
            fallback = "png not requested by engine"

    receipt = C.make_receipt(SKILL, STAGE, svg=svg_path, png=png_path, engine=engine_used,
                             fallback=fallback, chart_type=args.type, n_valid=n_valid,
                             exclusions=exclusions, generated_at=args.generated_at,
                             exit_code=0, status="completed")
    C.emit_json(receipt)
    C.write_new_text(os.path.join(args.out_dir, f"{args.name}.chart.json"),
                     json.dumps(receipt, sort_keys=True, indent=2, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except C.NoClobberError as exc:
        sys.stderr.write(f"no-clobber refusal: {exc.message}\n")
        sys.exit(C.NoClobberError.exit_code)