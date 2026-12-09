#!/usr/bin/env python3
"""Scan the worktree for private-key, seed, and token patterns.

Prints path:line and the pattern name only. Does not print the match.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

SKIP_DIRS = {".git", "__pycache__", ".scan-checkpoint.json"}
PEM = "-----BEGIN " + "PRIVATE KEY-----"
RSA_PEM = "-----BEGIN " + "RSA PRIVATE KEY-----"
OPENSSH = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
PATTERNS = (
    ("pem-private-key", re.compile(re.escape(PEM))),
    ("rsa-private-key", re.compile(re.escape(RSA_PEM))),
    ("openssh-private-key", re.compile(re.escape(OPENSSH))),
    ("github-token", re.compile(r"ghp_[A-Za-z0-9]{36}")),
    ("github-oauth", re.compile(r"gho_[A-Za-z0-9]{36}")),
    ("github-pat", re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    ("aws-access-key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("slack-token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("openai-style-key", re.compile(r"sk-[A-Za-z0-9]{20,}")),
    ("seed-phrase-label", re.compile(r"(?i)(seed phrase|mnemonic)\s*[:=]\s*\S+")),
    ("private-key-assign", re.compile(r"(?i)private[_-]?key\s*[:=]\s*['\"]?(0x)?[0-9a-fA-F]{64}")),
)


def scan_text(path, text):
    findings = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for name, pattern in PATTERNS:
            if pattern.search(line):
                findings.append(f"{path}:{lineno}: matched {name}")
    return findings


def scan_tree(root):
    root = Path(root)
    findings = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.suffix == ".tmp" or path.name.startswith("."):
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if b"\0" in data or len(data) > 2_000_000:
            continue
        findings.extend(scan_text(path, data.decode("utf-8", errors="replace")))
    return findings


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    root = Path(argv[0]) if argv else Path(__file__).resolve().parents[1]
    findings = scan_tree(root)
    if findings:
        print("\n".join(findings))
        return 1
    print(f"secret scan clean: {root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
