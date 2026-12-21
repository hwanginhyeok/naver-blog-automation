#!/usr/bin/env python3
"""Check block-id parity between docs/system-block-diagram.html and package modules."""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DIAGRAM = REPO_ROOT / "docs" / "system-block-diagram.html"
PACKAGE_DIR = REPO_ROOT / "src" / "naver_blog_automation"
EXPECTED_BLOCKS = 14
SUPPORT_MODULES = {"__init__", "__main__", "config", "models", "llm", "browser"}


def diagram_block_ids(diagram: Path = DIAGRAM) -> list[str]:
    text = diagram.read_text(encoding="utf-8")
    return re.findall(r'data-block="([^"]+)"', text)


def check(diagram: Path = DIAGRAM, package_dir: Path = PACKAGE_DIR) -> list[str]:
    errors: list[str] = []
    if not diagram.exists():
        return [f"missing diagram: {diagram}"]
    if not package_dir.is_dir():
        return [f"missing package dir: {package_dir}"]
    ids = diagram_block_ids(diagram)
    duplicates = sorted({block_id for block_id in ids if ids.count(block_id) > 1})
    if duplicates:
        errors.append(f"duplicate data-block ids: {duplicates}")
    unique = sorted(set(ids))
    if len(unique) != EXPECTED_BLOCKS:
        errors.append(f"expected {EXPECTED_BLOCKS} blocks, found {len(unique)}: {unique}")
    module_files = {path.stem for path in package_dir.glob("*.py")}
    for block_id in unique:
        if block_id not in module_files:
            errors.append(f"block id without module file: {block_id}.py")
    known = set(unique) | SUPPORT_MODULES
    for module in sorted(module_files - known):
        errors.append(f"module file without block id (or support allowlist): {module}.py")
    return errors


def main() -> int:
    errors = check()
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"ok: {EXPECTED_BLOCKS} blocks match modules in {PACKAGE_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
