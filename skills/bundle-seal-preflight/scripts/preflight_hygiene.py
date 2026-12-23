#!/usr/bin/env python3
"""preflight_hygiene.py — read-only hygiene, static, secret, and channel pre-flight.

Checks: AST_PARSE (ast.parse, never py_compile), RUFF (UNCHECKED when the
optional linter is absent), BASH_SYNTAX, NO_PYCACHE, NO_ELF_BINARIES,
NO_PREBUILT_REUSE, NO_EMPTY_SCRATCH, TREE_SAFETY, SECRET_SCAN (reusing
the bundled secret-scan rule set in references/, not a second
regex list),
FORBIDDEN_CHANNEL_SCAN, SECRET_MODE_0600, TARBALL_SAFETY.

Never prints a matched secret value; reports only file path, line, rule name.
Never modifies, deletes, or cleans files.

Exit codes: 0 all PASS or explicitly UNCHECKED | 1 one or more FAIL | 2 usage.

Invoke: PYTHONDONTWRITEBYTECODE=1 python3 -B preflight_hygiene.py
        --bundle-root <path> [--extra-file <path>]...
        [--check-secret-mode <path>]... [--check-tarball <path>]
        [--rules-dir <dir>] [--json-out <path>]
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile

SKILL = "bundle-seal-preflight"
STAGE = "preflight"
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_RULES_DIR = os.path.normpath(os.path.join(HERE, "..", "references"))

# Forbidden-channel endpoint patterns in bracket-dot form so this universal
# skill emits no literal endpoint for either forbidden chat channel.
FORBIDDEN_CHANNEL_PATTERNS = [
    re.compile(r"api[.]telegram[.]org"),
    re.compile(r"t[.]me/[A-Za-z0-9_]+"),
    re.compile(r"discord(app)?[.]com"),
    re.compile(r"discord[.]gg"),
    re.compile(r"\b[0-9]{8,10}:[A-Za-z0-9_-]{30,}\b"),  # bot-token shape
]
FORBIDDEN_IMPORT = re.compile(r"^\s*(?:import|from)\s+(?:telegram|discord)\b", re.M)

ELF_MAGIC = b"\x7fELF"
BINARY_EXT = {".pyc", ".pyo", ".so", ".o", ".a", ".dll", ".dylib"}
SCRATCH_PAT = re.compile(r"(?:^|/)(?:_tmp\d*|\.pytest_cache|\.mypy_cache)$")
PREBUILT_REUSE = re.compile(r"if not os\.path\.exists\(exe\)")


def load_rules(rules_dir: str):
    deny = json.loads(open(os.path.join(rules_dir, "denylist.json"), "rb").read().decode("utf-8"))["patterns"]
    rules = json.loads(open(os.path.join(rules_dir, "rules_internal_backup.json"), "rb").read().decode("utf-8"))["rules"]
    return deny, rules


def scan_text(text: str, rules) -> list[dict]:
    hits = []
    for rule in rules:
        if rule["type"] == "regex" and re.search(rule["pattern"], text, re.M):
            hits.append({"rule_name": rule["id"]})
    return hits


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bundle-root", required=True)
    ap.add_argument("--extra-file", action="append", default=[])
    ap.add_argument("--check-secret-mode", action="append", default=[])
    ap.add_argument("--check-tarball", default=None)
    ap.add_argument("--rules-dir", default=None)
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args(argv)

    root = os.path.abspath(args.bundle_root)
    if not os.path.isdir(root):
        sys.stderr.write("bundle-root missing\n")
        return 2
    rules_dir = args.rules_dir or DEFAULT_RULES_DIR
    try:
        deny_patterns, rules = load_rules(rules_dir)
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"rule set unreadable: {exc}\n")
        return 2

    checks: dict[str, dict] = {}

    def record(name, status, count=0, details=None):
        checks[name] = {"status": status, "count": count, "details": details or []}

    py_files, sh_files, text_files = [], [], []
    pycache, pyc, elf, empty_scratch, tree_unsafe, prebuilt = [], [], [], [], [], []
    secret_hits, channel_hits = [], []

    for dirpath, dirs, files in os.walk(root):
        dirs.sort()
        for dname in dirs:
            if SCRATCH_PAT.search(os.path.relpath(os.path.join(dirpath, dname), root)) \
                    and not os.listdir(os.path.join(dirpath, dname)):
                empty_scratch.append(os.path.relpath(os.path.join(dirpath, dname), root))
        for name in sorted(files):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root)
            if name == "__pycache__" or dirpath.endswith("__pycache__"):
                pycache.append(rel)
            if name.endswith((".pyc", ".pyo")):
                pyc.append(rel)
            if SCRATCH_PAT.search(rel) and os.path.getsize(full) == 0:
                empty_scratch.append(rel)
            if os.path.islink(full):
                real = os.path.realpath(full)
                if not (real == root or real.startswith(root + os.sep)):
                    tree_unsafe.append(rel)
            try:
                with open(full, "rb") as fh:
                    head = fh.read(4)
                if head == ELF_MAGIC:
                    elf.append(rel)
            except OSError:
                pass
            if name.endswith(".py"):
                py_files.append(full)
            elif name.endswith((".sh", ".bash")):
                sh_files.append(full)
            if name.endswith((".py", ".md", ".json", ".txt", ".sh", ".bash", ".yml", ".yaml", ".toml")):
                text_files.append(full)

    for full in py_files:
        try:
            ast.parse(open(full, "rb").read().decode("utf-8", errors="replace"))
        except SyntaxError as exc:
            secret_hits.append({"rule_name": "AST_PARSE", "path": os.path.relpath(full, root), "line": exc.lineno})
    record("AST_PARSE", "FAIL" if any(h["rule_name"] == "AST_PARSE" for h in secret_hits) else "PASS",
           sum(1 for h in secret_hits if h["rule_name"] == "AST_PARSE"))

    if shutil.which("ruff"):
        proc = subprocess.run(["ruff", "check", root], capture_output=True, text=True)
        record("RUFF", "PASS" if proc.returncode == 0 else "FAIL", proc.returncode)
    else:
        record("RUFF", "UNCHECKED", 0, ["ruff not installed; not auto-installed"])

    if shutil.which("bash"):
        bad = []
        for full in sh_files:
            proc = subprocess.run(["bash", "-n", full], capture_output=True, text=True)
            if proc.returncode != 0:
                bad.append(os.path.relpath(full, root))
        record("BASH_SYNTAX", "FAIL" if bad else "PASS", len(bad), bad)
    else:
        record("BASH_SYNTAX", "UNCHECKED", 0, ["bash not installed"])

    record("NO_PYCACHE", "FAIL" if pycache else "PASS", len(pycache), pycache)
    record("NO_ELF_BINARIES", "FAIL" if (elf or pyc) else "PASS", len(elf) + len(pyc), elf + pyc)
    for full in text_files:
        try:
            text = open(full, "rb").read().decode("utf-8", errors="replace")
        except OSError:
            continue
        for m in PREBUILT_REUSE.finditer(text):
            prebuilt.append(os.path.relpath(full, root))
    record("NO_PREBUILT_REUSE", "FAIL" if prebuilt else "PASS", len(prebuilt), prebuilt)
    record("NO_EMPTY_SCRATCH", "FAIL" if empty_scratch else "PASS", len(empty_scratch), empty_scratch)
    record("TREE_SAFETY", "FAIL" if tree_unsafe else "PASS", len(tree_unsafe), tree_unsafe)

    scan_targets = text_files + [os.path.abspath(f) for f in args.extra_file if os.path.isfile(f)]
    for full in scan_targets:
        try:
            text = open(full, "rb").read().decode("utf-8", errors="replace")
        except OSError:
            continue
        rel = os.path.relpath(full, root) if full.startswith(root) else full
        for lineno, line in enumerate(text.splitlines(), start=1):
            for hit in scan_text(line, rules):
                secret_hits.append({"rule_name": hit["rule_name"], "path": rel, "line": lineno})
            for pat in FORBIDDEN_CHANNEL_PATTERNS:
                if pat.search(line):
                    channel_hits.append({"rule_name": "FORBIDDEN_CHANNEL", "path": rel, "line": lineno})
            if FORBIDDEN_IMPORT.search(line):
                channel_hits.append({"rule_name": "FORBIDDEN_IMPORT", "path": rel, "line": lineno})
    record("SECRET_SCAN", "FAIL" if secret_hits else "PASS", len(secret_hits), secret_hits)
    record("FORBIDDEN_CHANNEL_SCAN", "FAIL" if channel_hits else "PASS", len(channel_hits), channel_hits)

    mode_bad = []
    for full in args.check_secret_mode:
        try:
            mode = stat.S_IMODE(os.stat(full).st_mode)
        except OSError:
            mode_bad.append({"path": full, "reason": "unreadable stat"})
            continue
        if mode != 0o600:
            mode_bad.append({"path": full, "reason": f"mode {mode:o} != 0600"})
    record("SECRET_MODE_0600", "FAIL" if mode_bad else "PASS", len(mode_bad), mode_bad)

    tar_bad = []
    if args.check_tarball:
        with tarfile.open(args.check_tarball) as tf:
            for member in tf.getmembers():
                if member.issym() or member.islnk():
                    tar_bad.append({"name": member.name, "reason": "symlink/hardlink"})
                if member.isdev():
                    tar_bad.append({"name": member.name, "reason": "device node"})
                if member.mode & (stat.S_ISUID | stat.S_ISGID):
                    tar_bad.append({"name": member.name, "reason": "setuid/setgid"})
                if member.name.startswith("/") or ".." in member.name.split("/"):
                    tar_bad.append({"name": member.name, "reason": "escaping path"})
    record("TARBALL_SAFETY", "FAIL" if tar_bad else ("PASS" if args.check_tarball else "UNCHECKED"),
           len(tar_bad), tar_bad)

    passed = all(c["status"] != "FAIL" for c in checks.values())
    report = {"skill": SKILL, "stage": STAGE, "bundle_root": root,
              "passed": passed, "checks": checks, "exit_code": 0 if passed else 1}
    sys.stdout.write(json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False) + "\n")
    if args.json_out:
        try:
            parent = os.path.dirname(os.path.abspath(args.json_out))
            if os.path.exists(parent) and not os.path.isdir(parent):
                sys.stderr.write(f"usage error: parent of --json-out is not a directory: {parent}\n")
                return 2
            os.makedirs(parent, exist_ok=True)
            with open(args.json_out, "x", encoding="utf-8") as fh:
                fh.write(json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False) + "\n")
        except FileExistsError:
            sys.stderr.write(f"no-clobber refusal: refusing to overwrite existing file: {args.json_out}\n")
            return 4
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())