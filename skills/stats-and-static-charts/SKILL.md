---
name: stats-and-static-charts
description: Summarize saved tables and draw reproducible static charts.
version: 0.1.0
author: "Different Breed Labs"
license: Apache-2.0
platforms: [linux]
metadata:
  hermes:
    category: data-analysis
    tags: [statistics, charts, svg, png, reproducibility, saved-tables]
    related_skills: [data-stream-inspect, data-checksum-seal]
---

# Stats And Static Charts Skill

Computes descriptive and comparative statistics from saved tables only and
draws reproducible zero-dependency SVG static charts with mandatory labels
and footer. Never averages away intentional selection pressure: per-stratum
tables come before any aggregate. Observed and derived values are kept in
separate blocks; every formula and the script path are recorded.

## When to Use

- To compute descriptive statistics for a saved table.
- To compare two groups or two runs on saved tables.
- To draw a static chart from a saved table.
- To produce a statistics report with provenance labels and a seed record.

### When NOT to Use

- To type data by hand or paste inline data arrays.
- To draw charts from live or unsaved data.
- To smooth, interpolate, or fill gaps unless explicitly requested as a
  labeled secondary overlay.
- To make causal claims or deliver charts externally without sign-off.

## Read-Only Default

Input tables are opened read-only; outputs go only to `--out-dir`, which must
be outside any sealed input folder. Bar charts always start at zero. Missing
timestamps show gaps rather than connecting across them unless the overlay
flag is given.

## Prerequisites

- Tier 0: Python 3.14 standard library only, including the minimal SVG writer
  `_svg_tier0.py`. Wilcoxon, McNemar, Mann-Whitney, Wilson, and
  Clopper-Pearson are implemented with `math` and `statistics`.
- Tier 1 (optional): `matplotlib` for PNG. Absent Tier 1 with `--engine auto`
  falls back to Tier 0 SVG and records the fallback; `--engine tier1` with
  PNG requested exits 5 `MISSING_DEPENDENCY`.

## How to Run

```
PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 python3 -B "${HERMES_SKILL_DIR}/scripts/describe_table.py" --table <path> --meta <path.meta.json> [--value <col>]... [--binary <col>]... [--stratum <col>]... [--na <token>]... [--out-dir <dir>]
PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 python3 -B "${HERMES_SKILL_DIR}/scripts/compare_groups.py" --table <path> --meta <path.meta.json> --group-column <name> --group-a <value> --group-b <value> --value <col> [--pair-id <col>] [--binary] --seed <int> [--resamples <int>] [--stratum <col>]... [--out-dir <dir>]
PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 python3 -B "${HERMES_SKILL_DIR}/scripts/static_chart.py" --table <path> --meta <path.meta.json> --type line|step|bar-grouped|bar-stacked|dot-whisker|box|strip|ecdf|facets --x <col> --y <col> [--series <col>] [--facet <col>] [--cap-line <value>:<label>]... --title <text> --out-dir <dir> --name <basename> [--formats svg,png] [--dpi 150|200] [--engine auto|tier0|tier1] --generated-at "<YYYY-MM-DD HH:MM ET>" [--overlay rolling-average:<window>] [--seed <int>]
```

## Quick Reference

- Exit 0 completed; 1 internal; 2 usage, missing sidecar, unreadable or
  malformed sidecar, missing `--seed`, or B < 2000; 3 metadata or schema
  failure; 4 no-clobber; 5 missing Tier 1; 6 refused input, including a
  `--meta` file that is denylisted or is a symbolic link to a denylisted file
  (checked before the file is opened).
- Descriptives: N_total, N_valid, N_missing, N_void_excluded, min, p10, p25,
  median, p75, IQR, p90, p95, max, mean, SD. Percentile method: linear
  interpolation (inclusive), recorded.
- Binary: k/N, proportion, Wilson 95% CI; Clopper-Pearson when N < 40.
- LOW_N warning when N < 10 with raw k/N; asymptotic p suppressed when N < 5.
- Chart footer: `source: <path> (sha256:<first12>) | script: <name> |
  generated: <time>`; coordinates rounded to 3 decimals for determinism.

- Fail closed: if `references/denylist.json` is missing, unreadable, not valid
  JSON, has no `patterns` key, or `patterns` is not a list of non-empty
  strings, every script of this skill prints a JSON error receipt with
  exit_code 2 and exits 2 before opening any input; it never falls back to
  an empty denylist.

## Procedure

1. Write the table and its metadata sidecar (source_sha256, row_count, units).
2. Run `describe_table.py` per stratum first, then aggregate.
3. Run `compare_groups.py` with a fixed seed and B >= 2000.
4. Render charts with `static_chart.py`, then seal the output folder with
   `data-checksum-seal`.

- `static_chart.py --type step` draws a post-step chart: each value is held
  horizontally until the next x position and then changes vertically.
- `static_chart.py --type facets` requires `--facet <col>` and draws one
  small-multiples panel per distinct facet value (first-appearance order,
  shared y scale, shared x positions). `--type facets` without `--facet`, or
  `--facet` with any other type, is a usage error (exit 2); an unknown facet
  column exits 3.

## Pitfalls

- Non-numeric strings are counted and reported, never coerced; VOID rows are
  excluded only with a recorded count and reason.
- A metadata sidecar whose source_sha256 does not match gives exit 3.
- Rendering twice with the same `--generated-at` must give byte-identical SVG.

## Verification

- Known-value tables reproduce reference p25, median, p75, and IQR.
- k=7 of N=18 reproduces reference Wilson interval values.
- N=6 raises LOW_N and prints raw values; N=4 suppresses asymptotic p.
- Same seed and resamples give identical bootstrap results across reruns.