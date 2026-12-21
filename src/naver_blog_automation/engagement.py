from __future__ import annotations

from typing import Any


def import_candidates(state: Any, rows: list[dict]) -> dict:
    raise NotImplementedError("engagement.import_candidates")


def vet_candidate(candidate: dict) -> list[str]:
    raise NotImplementedError("engagement.vet_candidate")


def make_plan(
    state: Any,
    day: str,
    limit: int,
    focus_tags: list[str],
    cooldown_days: int,
) -> list[dict]:
    raise NotImplementedError("engagement.make_plan")
