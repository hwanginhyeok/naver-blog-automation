from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from pydantic import ValidationError

from .collectors import is_official
from .config import Config
from .models import (
    HeadingBlock,
    ImageBlock,
    LinkCardBlock,
    Post,
    QuotationBlock,
    TableBlock,
    TextBlock,
    block_shape_errors,
)

FORBIDDEN_PHRASES: tuple[str, ...] = ("무조건", "최고의", "완벽", "100% 보장")


@dataclass(frozen=True)
class CheckResult:
    passed: bool
    reasons: list[str]


def _calc_example_sum() -> dict:
    return {"value": 3.0}


def _calc_example_percent() -> dict:
    return {"value": 20.0}


CALCULATORS: dict[str, Callable[[], dict]] = {
    "example_sum": _calc_example_sum,
    "example_percent": _calc_example_percent,
}


def _extract_number(result: object) -> float | None:
    if isinstance(result, bool):
        return None
    if isinstance(result, (int, float)):
        return float(result)
    if isinstance(result, dict):
        if "value" in result:
            value = result["value"]
            if not isinstance(value, bool) and isinstance(value, (int, float)):
                return float(value)
            return None
        if len(result) == 1:
            value = next(iter(result.values()))
            if not isinstance(value, bool) and isinstance(value, (int, float)):
                return float(value)
    return None


def check_post(
    post: dict,
    cfg: Config,
    calculators: Mapping[str, Callable[[], dict]] | None = None,
) -> CheckResult:
    reasons: list[str] = []
    if not isinstance(post, dict):
        return CheckResult(passed=False, reasons=["schema:not_object"])

    try:
        model = Post.model_validate(post)
    except ValidationError as exc:
        for error in exc.errors()[:5]:
            location = ".".join(str(part) for part in error.get("loc", ()))
            reasons.append(f"schema:{location}:{error.get('type')}")
    else:
        reasons.extend(block_shape_errors(post.get("blocks")))
        if not model.title.strip():
            reasons.append("empty_title")
        if not model.blocks:
            reasons.append("no_blocks")

        urls = [source.url for source in model.sources]
        for block in model.blocks:
            if isinstance(block, LinkCardBlock):
                urls.append(block.url)
        for url in urls:
            if not is_official(url, cfg.official_suffixes, cfg.official_hosts):
                reasons.append(f"non_official_url:{url}")

        texts: list[tuple[str, str]] = [
            ("title", model.title),
            ("category", model.category),
            *[("tag", tag) for tag in model.tags],
        ]
        for block in model.blocks:
            if isinstance(block, (TextBlock, HeadingBlock)):
                texts.append((block.type, block.text))
            elif isinstance(block, QuotationBlock):
                texts.append(("quotation", block.text))
                texts.append(("quotation_source", block.source))
            elif isinstance(block, ImageBlock):
                texts.append(("caption", block.caption))
                texts.append(("alt", block.alt))
            elif isinstance(block, TableBlock):
                for row in block.rows:
                    texts.extend(("table", cell) for cell in row)
        for scope, text in texts:
            for phrase in FORBIDDEN_PHRASES:
                if phrase in text:
                    reasons.append(f"forbidden_phrase:{phrase}:{scope}")

        refs = post.get("calc_refs") or {}
        if refs:
            table = CALCULATORS if calculators is None else calculators
            if not isinstance(refs, dict):
                reasons.append("calc_refs:not_object")
            else:
                for name, expected in sorted(refs.items()):
                    func = table.get(name)
                    if func is None:
                        reasons.append(f"calc_ref_unknown:{name}")
                        continue
                    try:
                        computed = func()
                    except Exception:  # noqa: BLE001
                        reasons.append(f"calc_error:{name}")
                        continue
                    value = _extract_number(computed)
                    if value is None:
                        reasons.append(f"calc_invalid_result:{name}")
                        continue
                    try:
                        expected_number = float(expected)
                    except (TypeError, ValueError):
                        reasons.append(f"calc_ref_invalid:{name}")
                        continue
                    if round(expected_number, 6) != round(value, 6):
                        reasons.append(f"calc_mismatch:{name}")

    unique_reasons = list(dict.fromkeys(reasons))
    return CheckResult(passed=not unique_reasons, reasons=unique_reasons)
