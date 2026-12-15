#!/usr/bin/env python3
# Vendored release toolkit; change the toolkit source, then render again.
# ruff: noqa
# mypy: ignore-errors
# pylint: skip-file
# fmt: off
"""Fail a repository-owned file that reads the release base directly.

A single-source tree keeps the authored number in one file and placeholders in
every declared input, so `version_plan.read_base_version` and
`version_plan.check_base_versions` only answer for a repository that does *not*
declare `version_state`. Both sit underneath the vendored engine this toolkit
renders, which already chooses between the authored file and the legacy reader.

A repository-owned script or workflow that calls them re-implements that choice,
and it always re-implements it wrong for a single-source tree. Six consumers
shipped exactly that defect on 2026-12-15, each one a green pull request whose
default branch went red when the release ran.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

MARKER = "# Vendored release toolkit;"
CALL = re.compile(r"\b(?:read_base_version|check_base_versions)\s*\(")
SCANNED = {".py", ".sh", ".yml", ".yaml"}
SKIPPED = {".git", ".venv", ".venv-ci", "node_modules", "dist", "release-dist", "target"}


def vendored(path: Path) -> bool:
    """Return whether this file is rendered by the toolkit rather than owned here."""
    try:
        head = path.read_text(encoding="utf-8", errors="replace").splitlines()[:3]
    except OSError:
        return False
    return any(line.startswith(MARKER) for line in head)


def state_aware(path: Path) -> bool:
    """Return whether this file already consults the single-source state."""
    return "version_state" in path.read_text(encoding="utf-8", errors="replace")


def findings(root: Path) -> list[dict[str, object]]:
    """Return every repository-owned read of the release base."""
    found = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix not in SCANNED:
            continue
        if any(part in SKIPPED for part in path.parts):
            continue
        relative = path.relative_to(root)
        if vendored(path) or state_aware(path):
            continue
        for number, line in enumerate(
            path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1
        ):
            if CALL.search(line):
                found.append({"path": relative.as_posix(), "line": number, "text": line.strip()})
    return found


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", default=".", type=Path)
    options = parser.parse_args(argv)
    root = options.root.resolve(strict=True)
    problems = findings(root)
    if not problems:
        print("Base reads go through the vendored engine in every repository-owned file.")
        return 0
    print(
        "Read the base through version_state.base_version instead: a single-source "
        "tree carries placeholders, which the legacy reader cannot parse.",
        file=sys.stderr,
    )
    for problem in problems:
        print(f"{problem['path']}:{problem['line']}: {problem['text']}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
