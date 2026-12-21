from __future__ import annotations

from typing import Any


def parse_search_results(html: str) -> list[dict]:
    raise NotImplementedError("exposure.parse_search_results")


def find_rank(results: list[dict], target_url: str) -> int | None:
    raise NotImplementedError("exposure.find_rank")


def check_query(
    state: Any,
    query: str,
    target_url: str,
    top_n: int,
    http: Any = None,
) -> int | None:
    raise NotImplementedError("exposure.check_query")


def run_checks(state: Any, queries: list[str], target_url: str, cfg: Any, http: Any = None) -> dict:
    raise NotImplementedError("exposure.run_checks")
