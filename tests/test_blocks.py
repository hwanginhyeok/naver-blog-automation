from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_BLOCKS = {
    "cli",
    "collectors",
    "topics",
    "content",
    "verify",
    "media",
    "compose",
    "gate",
    "publish",
    "outcome",
    "state",
    "schedule",
    "notify",
    "ops",
    "persona",
    "comments",
    "exposure",
    "growth",
    "engagement",
}


def _load_check_blocks():
    spec = importlib.util.spec_from_file_location(
        "check_blocks", ROOT / "scripts" / "check_blocks.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_diagram_block_ids_match_modules():
    module = _load_check_blocks()
    ids = module.diagram_block_ids()
    assert len(ids) == 19
    assert len(set(ids)) == 19
    assert set(ids) == EXPECTED_BLOCKS
    for block_id in ids:
        assert (ROOT / "src" / "naver_blog_automation" / f"{block_id}.py").is_file()
    assert module.check() == []


def test_check_blocks_detects_missing_modules(tmp_path):
    module = _load_check_blocks()
    errors = module.check(package_dir=tmp_path)
    assert errors
    assert any("block id without module file" in error for error in errors)
