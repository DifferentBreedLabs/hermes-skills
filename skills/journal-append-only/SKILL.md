---
name: journal-append-only
description: Append dated journal entries without rewriting prior text.
version: 0.1.0
author: "Different Breed Labs"
license: Apache-2.0
platforms: [linux]
metadata:
  hermes:
    category: data-analysis
    tags: [journal, append-only, provenance, backup, markdown]
    related_skills: [data-checksum-seal]
---

# Journal Append Only Skill

Adds a new dated entry to a canonical Markdown journal by backing it up with
`cp -n`, appending strictly at the end, and proving prefix preservation with
`cmp -n`. The only change ever made to the log is adding bytes at its end.
Corrections are new dated entries that point to the original line or section;
prior text is never rewritten.

## When to Use

- To add a new dated entry to a canonical journal.
- To record a receipt from another skill in a journal.
- To add a correction as a new dated entry.
- To check that a journal still begins with the bytes of an earlier backup.

### When NOT to Use

- To edit, rewrite, reorder, or delete earlier entries.
- To fix a typo in place.
- To append to a sealed file; a revision belongs in a new file.
- To write to a journal not designated append-only.

## Read-Only Default

Backups and forensic copies are created only with `cp -n` and are never
overwritten or deleted by the skill. The entry is scanned for secrets with
the shared scanner rule set before it is written. A log listed in a
`SHA256SUMS` in its folder is refused with exit 6.

## Prerequisites

- Python 3.11 or newer standard library plus GNU `cp -n`, `cmp -n`, and `stat`.
- The bundled secret-scan rule set in `references/` and the bundled scanner
  `scripts/preflight_scan.py` for the entry scan.

## How to Run

```
PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 python3 -B "${HERMES_SKILL_DIR}/scripts/journal_append.py" --log <path> --entry-file <path> [--backup-dir <dir>] [--profile internal-backup|public-publish] [--receipt-dir <dir>] [--dry-run]
PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 python3 -B "${HERMES_SKILL_DIR}/scripts/journal_check.py" --log <path> --backup <path> [--receipt-dir <dir>]
```

## Quick Reference

- Exit 0 appended and prefix check passed; 1 internal; 2 usage, undated entry,
  or unusable denylist; 3 prefix mismatch (forensic copy created, backups
  preserved, escalation required); 4 backup or receipt exists (checked before
  mutation); 5 log did not grow; 6 refused (missing/denylisted log, denylisted
  entry, or sealed log). Scanner exit codes 2/3 pass through with
  `stage: "append"` and `stage_note: "entry_scan"` so the caller can tell them apart.
- Entry first line must carry a dated ET header such as
  `2026-12-22 11:20 AM ET (UTC-5)`.
- Receipt carries backup path, backup_n, orig_bytes, new_bytes, new_lines,
  new_sha256, entry_sha256, prefix_check, and forensic_copy.

- Fail closed: if `references/denylist.json` is missing, unreadable, not valid
  JSON, has no `patterns` key, or `patterns` is not a list of non-empty
  strings, every script of this skill prints a JSON error receipt with
  exit_code 2 and exits 2 before opening any input; it never falls back to
  an empty denylist.

## Procedure

1. Prepare the entry file with a dated ET first line.
2. Run `journal_append.py`; it scans, backs up, appends, and checks.
3. On exit 3, stop; keep backups and the forensic copy; escalate.

## Pitfalls

- `cp -n` exits 0 even when it declines; the script also checks the backup
  exists and is byte-identical before appending.
- A log without a trailing newline receives one newline before the entry;
  this only adds bytes.
- Never retry blindly after a prefix mismatch.

## Verification

- First append creates `.pre-append1` and exits 0; second creates
  `.pre-append2`, proving monotonic numbering.
- An existing next-numbered backup gives exit 4.
- An undated entry is refused with exit 2; a fake `hf_` token in the entry is
  refused by the scan and the log is unchanged.
- `--dry-run` leaves the folder listing unchanged.