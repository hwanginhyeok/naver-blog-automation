from __future__ import annotations

from typing import Any


def import_metrics(state: Any, rows: list[dict]) -> dict:
    raise NotImplementedError("growth.import_metrics")


def build_snapshot(state: Any, day: str, days: int) -> dict:
    raise NotImplementedError("growth.build_snapshot")


def save_snapshot(state: Any, snapshot: dict) -> None:
    raise NotImplementedError("growth.save_snapshot")


def render_report(snapshot: dict, format: str = "json") -> str:
    raise NotImplementedError("growth.render_report")
