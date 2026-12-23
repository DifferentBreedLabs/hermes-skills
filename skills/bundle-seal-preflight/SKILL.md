---
name: bundle-seal-preflight
description: Run static, secret, and hygiene checks and seal bundles.
version: 0.1.0
author: "Different Breed Labs"
license: Apache-2.0
platforms: [linux]
metadata:
  hermes:
    category: software-development
    tags: [sealing, sha256, static-analysis, secrets, hygiene, preflight]
    related_skills: [change-gate-five-part-report]
---

# Bundle Seal Preflight Skill

Runs read-only Python syntax, hygiene, build-artifact, archive-safety,
secret, credential-file, and forbidden-channel pre-flight checks over a deliverable
directory, then seals it with a deterministic LC_ALL=C-sorted SHA256SUMS
manifest and immediate self-verification. Sealing is strictly binary: a
bundle is sealed if and only if every pre-flight check exits with zero; there
is no partial-blocked option. Secret scanning uses the bundled rule set in
`references/` rather than a second diverging regex list.

## When to Use

- Before sealing any deliverable directory or tarball.
- Before writing SHA256SUMS.
- As the mandatory pre-delivery gate called by the change-gate skill.

### When NOT to Use

- To fix defects; it reports them so they are fixed cleanly inside the
  allowed write root.
- To seal a folder whose pre-flight failed; partial runs are never sealed.
- To upload or push; local sealing only.

## Read-Only Default

preflight_hygiene.py never modifies, deletes, or cleans files. It never
prints a matched secret value and never opens `--check-secret-mode` files
for reading (stat only, strict 0600). seal_bundle.py writes only the manifest
inside the bundle root after verifying realpath containment inside
`--allowed-write-root`.

## Prerequisites

- Python 3.14 standard library only.
- Optional `ruff` and `bash`: when absent, those checks are reported
  UNCHECKED, never auto-installed.
- The bundled secret-scan rule set (denylist and rules files) is read from
  this skill's own `references/` folder.

## How to Run

```
PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 python3 -B "${HERMES_SKILL_DIR}/scripts/preflight_hygiene.py" --bundle-root <path> [--extra-file <path>]... [--check-secret-mode <path>]... [--check-tarball <path>] [--rules-dir <dir>] [--json-out <path>]
PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 python3 -B "${HERMES_SKILL_DIR}/scripts/seal_bundle.py" --bundle-root <path> --allowed-write-root <path> [--manifest-name SHA256SUMS]
```

## Quick Reference

- Checks: AST_PARSE, RUFF, BASH_SYNTAX, NO_PYCACHE, NO_ELF_BINARIES,
  NO_PREBUILT_REUSE, NO_EMPTY_SCRATCH, TREE_SAFETY, SECRET_SCAN,
  FORBIDDEN_CHANNEL_SCAN, SECRET_MODE_0600, TARBALL_SAFETY.
- preflight exit 0 all PASS or explicitly UNCHECKED; 1 one or more FAIL;
  2 invalid CLI args.
- seal exit 0 sealed and verified; 1 pre-flight failed, manifest exists, or
  boundary violation; 2 invalid CLI args.
- Forbidden-channel patterns are stored in bracket-dot form so this universal
  skill emits no literal endpoint for either forbidden chat channel.

## Procedure

1. Run preflight_hygiene.py; fix any FAIL inside the allowed write root.
2. Run seal_bundle.py with the same bundle root and allowed write root.
3. Record the printed 64-char SHA-256 of SHA256SUMS in the handoff report.

## Pitfalls

- Never overwrite an already-sealed directory; revisions go into a new
  versioned folder.
- A bundle with any __pycache__, .pyc, ELF binary, empty scratch dir, symlink
  escape, secret hit, or forbidden-channel hit is never sealed.
- Zero network installs: a missing linter stays UNCHECKED.

## Verification

- Fixtures with broken syntax, pycache, ELF binary, prebuilt-reuse pattern,
  fake secret plus forbidden-channel strings, 0644 key file, empty _tmp dir,
  and symlinked tar member each exit 1 with the right check named.
- Sealing refuses out-of-bounds roots and re-sealing; a secret hit blocks
  sealing even when everything else passes.