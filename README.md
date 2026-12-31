# Different Breed Labs — Hermes Skills

Seven universal, offline, standard-library-only [Hermes Agent](https://github.com/NousResearch/hermes-agent) skills from [Different Breed Labs](https://differentbreedlabs.com).

Every skill is read-only by default, writes only brand-new output files (it never overwrites an existing file), prints machine-readable JSON receipts, and uses documented exit codes. The scripts use the Python standard library only and run on Linux.

## Install with Hermes Agent

Add this repository as a custom skill tap, then search and install:

```bash
hermes skills tap add DifferentBreedLabs/hermes-skills
hermes skills search seal
hermes skills install DifferentBreedLabs/hermes-skills/skills/data-checksum-seal
```

The full identifier is `DifferentBreedLabs/hermes-skills/skills/<skill-name>`. You can also install any single skill directly, without adding the tap:

```bash
hermes skills install DifferentBreedLabs/hermes-skills/skills/<skill-name>
```

Replace `<skill-name>` with one of the directory names in the table below, for example `journal-append-only`.

## Install with skills.sh

```bash
npx skills add DifferentBreedLabs/hermes-skills
```

To install one skill only:

```bash
npx skills add DifferentBreedLabs/hermes-skills --skill data-checksum-seal
```

## Skills

| Skill | Path | Category | Description | License |
| --- | --- | --- | --- | --- |
| data-checksum-seal | `skills/data-checksum-seal/` | data-analysis | Seal folders with SHA-256 sums and verify copies. | Apache-2.0 |
| data-stream-inspect | `skills/data-stream-inspect/` | data-analysis | Inspect JSONL, CSV, TSV, and Parquet files read-only. | Apache-2.0 |
| journal-append-only | `skills/journal-append-only/` | data-analysis | Append dated journal entries without rewriting prior text. | Apache-2.0 |
| log-anomaly-triage | `skills/log-anomaly-triage/` | data-analysis | Triage structured logs and run anomalies in Eastern Time. | Apache-2.0 |
| stats-and-static-charts | `skills/stats-and-static-charts/` | data-analysis | Summarize saved tables and draw reproducible static charts. | Apache-2.0 |
| bundle-seal-preflight | `skills/bundle-seal-preflight/` | software-development | Run static, secret, and hygiene checks and seal bundles. | Apache-2.0 |
| change-gate-five-part-report | `skills/change-gate-five-part-report/` | process | Enforce change-gate, workspace bounds, and 5-part reports. | Apache-2.0 |

## Layout

Each skill lives in its own directory directly under `skills/`, with a `SKILL.md` and a `scripts/` folder. Skills that refuse secret or credential files carry their own denylist in `references/`, so every skill directory is self-contained when it is installed on its own.

- `journal-append-only` bundles the secret scanner it runs on each new entry (`scripts/preflight_scan.py`) and that scanner's rule files.
- `bundle-seal-preflight` bundles the rule files its secret scan reads.
- `change-gate-five-part-report` bundles its own `references/denylist.json`, identical to the denylist in the other skills, and calls the `bundle-seal-preflight` pre-flight script. Install both skills side by side, or pass `--preflight-script <path>`. If the pre-flight script is not found, the gate fails with `preflight:script-missing`.

## Requirements

- Linux.
- Python 3 (the scripts use only the Python standard library; Parquet inspection in `data-stream-inspect` additionally needs `pyarrow` and reports a missing dependency cleanly when it is absent).
- `journal-append-only` also uses GNU `cp -n`, `cmp -n`, and `stat`.

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE).

More from Different Breed Labs: https://differentbreedlabs.com
