from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from .collectors import canonical_url, is_official
from .config import Config
from .models import Item, Source
from .state import State


@dataclass(frozen=True)
class ScoredTopic:
    topic_id: str
    title: str
    score: int
    topic_class: str
    reasons: list[str]


def _ref(key: str, value: str) -> str:
    return f"{key}:{value}"


def _reason_value(reasons: Sequence[str], prefix: str) -> str:
    for reason in reasons:
        if reason.startswith(prefix):
            return reason[len(prefix) :]
    return ""


def _parse_published(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _recency_points(published_at: str | None, now: datetime) -> tuple[int, str]:
    dt = _parse_published(published_at)
    if dt is None:
        return 5, _ref("recency", "unknown=5")
    age_days = max(0.0, (now - dt).total_seconds() / 86400.0)
    if age_days <= 1:
        return 20, _ref("recency", "<=1d=20")
    if age_days <= 3:
        return 15, _ref("recency", "<=3d=15")
    if age_days <= 7:
        return 10, _ref("recency", "<=7d=10")
    if age_days <= 14:
        return 5, _ref("recency", "<=14d=5")
    return 0, _ref("recency", ">14d=0")


def score_item(item: Item, source: Source, cfg: Config) -> ScoredTopic:
    topic_id = hashlib.sha256((item.item_id + "\n" + item.title).encode("utf-8")).hexdigest()[:16]
    reasons: list[str] = [
        _ref("item_id", item.item_id),
        _ref("url", item.canonical_url),
    ]
    lowered_title = item.title.lower()
    for keyword in cfg.off_audience_keywords:
        keyword_clean = keyword.strip()
        if keyword_clean and keyword_clean.lower() in lowered_title:
            return ScoredTopic(
                topic_id=topic_id,
                title=item.title,
                score=0,
                topic_class="off_audience",
                reasons=[_ref("off_audience", keyword_clean)] + reasons,
            )

    official = is_official(item.canonical_url, cfg.official_suffixes, cfg.official_hosts)
    topic_class = "official" if official else "press"

    haystack = f"{item.title} {item.summary}".lower()
    matches = [kw.strip() for kw in cfg.keywords if kw.strip() and kw.strip().lower() in haystack]
    relevance = 10 + min(20, 5 * len(matches))
    recency, recency_reason = _recency_points(item.published_at, datetime.now(UTC))
    weight_points = round(max(0.0, source.weight) * 10)
    score = relevance + recency + weight_points

    reasons.extend(
        [
            _ref("topic_class", topic_class),
            _ref("relevance", str(relevance)),
            *[_ref("keyword", match) for match in matches],
            recency_reason,
            _ref("source_weight", str(weight_points)),
        ]
    )
    return ScoredTopic(
        topic_id=topic_id,
        title=item.title,
        score=score,
        topic_class=topic_class,
        reasons=reasons,
    )


def pick_eligible(
    topics: Sequence[ScoredTopic],
    covered_ids: set[str],
    covered_urls: set[str],
    cfg: Config,
) -> ScoredTopic | None:
    eligible: list[ScoredTopic] = []
    for topic in topics:
        if topic.topic_class == "off_audience":
            continue
        if topic.score < cfg.min_score:
            continue
        item_id = _reason_value(topic.reasons, "item_id:")
        url = _reason_value(topic.reasons, "url:")
        if topic.topic_id in covered_ids or (item_id and item_id in covered_ids):
            continue
        if url and url in covered_urls:
            continue
        eligible.append(topic)
    if not eligible:
        return None
    eligible.sort(key=lambda topic: (-topic.score, topic.topic_id))
    return eligible[0]


def is_draft_day(day: date, cfg: Config) -> bool:
    return day.weekday() in cfg.draft_weekdays


def load_coverage(state: State) -> tuple[set[str], set[str]]:
    covered_ids: set[str] = set()
    covered_urls: set[str] = set()
    for draft in state.list_drafts():
        topic_id = draft.get("topic_id")
        if topic_id:
            covered_ids.add(topic_id)
        path = Path(draft.get("path") or "")
        if not path.is_file():
            continue
        try:
            post = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for source in post.get("sources") or []:
            if isinstance(source, dict) and source.get("url"):
                covered_urls.add(canonical_url(str(source["url"])))
    return covered_ids, covered_urls
