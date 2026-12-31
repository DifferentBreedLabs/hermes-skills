#!/usr/bin/env python3
"""seal_bundle.py — deterministic, strictly binary bundle sealing.

Runs preflight_hygiene.py internally first and refuses to seal if any
pre-flight check fails. Sealing is strictly binary: there is no
partial-blocked option; a bundle is sealed if and only if every pre-flight
check exits with zero. Refuses to overwrite an existing manifest. Writes
LC_ALL=C-sorted `<sha256>  <relpath>` lines, self-verifies, and prints the
64-char SHA-256 of the manifest itself plus N/N OK.

Exit codes: 0 sealed and verified | 1 pre-flight failed, manifest exists, or
boundary violation | 2 invalid CLI args.

Invoke: PYTHONDONTWRITEBYTECODE=1 python3 -B seal_bundle.py
        --bundle-root <path> --allowed-write-root <path>
        [--manifest-name SHA256SUMS]
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import subprocess
import sys

SKILL = "bundle-seal-preflight"
STAGE = "seal"
HERE = os.path.dirname(os.path.abspath(__file__))
PREFLIGHT = os.path.join(HERE, "preflight_hygiene.py")
DENYLIST = os.path.join(HERE, "..", "references", "denylist.json")
SUBPROCESS_TIMEOUT_S = 120


class RuleSetError(Exception):
    """The denylist is missing, unreadable, or malformed: sealing fails closed."""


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
    """Same matching as preflight_hygiene.denylist_matches, plus resolved paths."""
    cands: set[str] = set()
    for path in paths:
        norm = os.path.normpath(path)
        cands |= {path, norm, os.path.basename(norm), "./" + norm}
    for pat in patterns:
        for cand in cands:
            if fnmatch.fnmatch(cand, pat) or fnmatch.fnmatch(cand, pat.rstrip("/")):
                return pat
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bundle-root", required=True)
    ap.add_argument("--allowed-write-root", required=True)
    ap.add_argument("--manifest-name", default="SHA256SUMS")
    args = ap.parse_args(argv)

    root = os.path.realpath(args.bundle_root)
    allowed = os.path.realpath(args.allowed_write_root)
    if not os.path.isdir(root) or not os.path.isdir(allowed):
        sys.stderr.write("bundle-root or allowed-write-root missing\n")
        return 2
    if root != allowed and not root.startswith(allowed + os.sep):
        sys.stderr.write("bundle-root outside allowed-write-root\n")
        print(json.dumps({"skill": SKILL, "stage": STAGE, "status": "error",
                          "error": "boundary violation", "exit_code": 1}, sort_keys=True))
        return 1

    manifest_path = os.path.join(root, args.manifest_name)
    try:
        deny_patterns = load_deny_patterns(DENYLIST)
    except RuleSetError as exc:
        print(json.dumps({"skill": SKILL, "stage": STAGE, "status": "error",
                          "error": f"rule set unavailable, refusing to continue: {exc}",
                          "exit_code": 2}, sort_keys=True))
        return 2
    if denylist_matches([args.manifest_name, manifest_path, os.path.realpath(manifest_path)], deny_patterns):
        print(json.dumps({"skill": SKILL, "stage": STAGE, "status": "error",
                          "error": "--manifest-name is denylisted; refusing to write it",
                          "exit_code": 1}, sort_keys=True))
        return 1
    if os.path.exists(manifest_path):
        print(json.dumps({"skill": SKILL, "stage": STAGE, "status": "error",
                          "error": "manifest already exists; use a new versioned folder",
                          "exit_code": 1}, sort_keys=True))
        return 1

    try:
        proc = subprocess.run([sys.executable, "-B", PREFLIGHT, "--bundle-root", root],
                              capture_output=True, text=True, check=False, timeout=SUBPROCESS_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        print(json.dumps({"skill": SKILL, "stage": STAGE, "status": "error",
                          "error": f"pre-flight timed out after {SUBPROCESS_TIMEOUT_S} seconds; nothing sealed",
                          "exit_code": 1}, sort_keys=True))
        return 1
    if proc.returncode != 0:
        print(json.dumps({"skill": SKILL, "stage": STAGE, "status": "error",
                          "error": "pre-flight failed; sealing is strictly binary",
                          "preflight_exit": proc.returncode, "exit_code": 1}, sort_keys=True))
        return 1

    lines = []
    for dirpath, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root)
            if rel == args.manifest_name:
                continue
            import hashlib
            h = hashlib.sha256()
            with open(full, "rb") as fh:
                for block in iter(lambda: fh.read(1 << 20), b""):
                    h.update(block)
            lines.append(f"{h.hexdigest()}  {rel}")
    lines.sort(key=lambda ln: ln.split("  ", 1)[1].encode("utf-8", "surrogateescape"))
    text = "\n".join(lines) + "\n"
    with open(manifest_path, "x", encoding="utf-8") as fh:
        fh.write(text)

    ok = 0
    for ln in lines:
        sha, _, rel = ln.partition("  ")
        import hashlib
        h = hashlib.sha256()
        with open(os.path.join(root, rel), "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
        if h.hexdigest() == sha:
            ok += 1
    sums_sha = __import__("hashlib").sha256(text.encode("utf-8")).hexdigest()
    verified = ok == len(lines)
    print(json.dumps({"skill": SKILL, "stage": STAGE, "status": "sealed" if verified else "fail",
                      "manifest": manifest_path, "sums_sha256": sums_sha,
                      "summary": f"{ok}/{len(lines)} OK", "exit_code": 0 if verified else 1},
                     sort_keys=True))
    return 0 if verified else 1


if __name__ == "__main__":
    sys.exit(main())