#!/usr/bin/env python3
"""Fail if the working tree contains credentials or unmasked personal identifiers.

Runs in CI (``make check-secrets``) and as a unit test. It is a guard rail, not a replacement for
GitHub secret scanning: it looks for the leak types this project is most likely to produce
(API keys pasted into config, private keys, full CPF numbers copied from a real portal).

A line can opt out with the marker ``secret-scan: allow`` plus a reason, e.g. a test fixture.
"""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

ALLOW_MARKER = "secret-scan: allow"
SKIP_DIRS = {".git", ".venv", "node_modules", ".mypy_cache", ".ruff_cache", ".pytest_cache", "__pycache__"}
SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".zip", ".gz", ".parquet", ".lock"}

PATTERNS: dict[str, re.Pattern[str]] = {
    "private-key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    "aws-access-key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "github-token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    "openai-key": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}\b"),
    "anthropic-key": re.compile(r"\bsk-ant-[A-Za-z0-9_-]{32,}\b"),
    "slack-token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"),
    "credential-url": re.compile(r"\b[a-z][a-z0-9+.-]*://[^/\s:@]+:([^@\s/]{6,})@"),
    "assigned-secret": re.compile(
        r"""(?i)\b(?:password|passwd|secret|api[_-]?key|token)\b\s*[:=]\s*["']([^"'\s]{12,})["']"""
    ),
}
# Values that look like assignments but are obviously placeholders.
PLACEHOLDER_HINTS = ("dev-only", "change-me", "example", "placeholder", "test-only", "${", "<", "xxx")
FORMATTED_CPF = re.compile(r"(?<![\d.])(\d{3})\.(\d{3})\.(\d{3})-(\d{2})(?![\d])")


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    kind: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.kind}"


def cpf_is_valid(digits: str) -> bool:
    if len(digits) != 11 or not digits.isdigit() or digits == digits[0] * 11:
        return False
    for size in (9, 10):
        total = sum(int(d) * w for d, w in zip(digits[:size], range(size + 1, 1, -1), strict=True))
        check = (total * 10) % 11 % 10
        if check != int(digits[size]):
            return False
    return True


def scan_text(path: str, text: str) -> Iterator[Finding]:
    for number, line in enumerate(text.splitlines(), start=1):
        if ALLOW_MARKER in line:
            continue
        for kind, pattern in PATTERNS.items():
            match = pattern.search(line)
            if not match:
                continue
            value = match.group(match.lastindex or 0)
            is_placeholder = any(hint in value.lower() for hint in PLACEHOLDER_HINTS)
            if kind in {"assigned-secret", "credential-url"} and is_placeholder:
                continue
            yield Finding(path, number, kind)
        for match in FORMATTED_CPF.finditer(line):
            if cpf_is_valid("".join(match.groups())):
                yield Finding(path, number, "unmasked-cpf")


def candidate_files(root: Path) -> Iterable[Path]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],  # noqa: S607
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        return [root / p for p in out.splitlines()]
    except (OSError, subprocess.CalledProcessError):
        return [p for p in root.rglob("*") if p.is_file() and not SKIP_DIRS.intersection(p.parts)]


def scan_tree(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for path in candidate_files(root):
        if path.suffix.lower() in SKIP_SUFFIXES or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        findings.extend(scan_text(str(path.relative_to(root)), text))
    return findings


def main() -> int:
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
    findings = scan_tree(root)
    for finding in findings:
        print(finding, file=sys.stderr)
    if findings:
        print(f"{len(findings)} potential secret/PII leak(s) found", file=sys.stderr)
        return 1
    print("no secrets or unmasked CPFs found")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
