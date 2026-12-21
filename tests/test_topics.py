from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

from naver_blog_automation.models import Item, Source, Topic
from naver_blog_automation.state import State
from naver_blog_automation.topics import (
    ScoredTopic,
    is_draft_day,
    load_coverage,
    pick_eligible,
    score_item,
)


def _item(**overrides) -> Item:
    data = {
        "item_id": "0123456789abcdef",
        "source_id": "s1",
        "url": "https://example.go.kr/news/1?utm_source=x",
        "canonical_url": "https://example.go.kr/news/1",
        "title": "새 정책 안내",
        "summary": "정책 요약",
        "published_at": datetime.now(UTC).isoformat(),
        "fetched_at": datetime.now(UTC).isoformat(),
        "content_hash": "hash",
    }
    data.update(overrides)
    return Item(**data)


def _source(**overrides) -> Source:
    data = {"id": "s1", "type": "rss", "url": "https://example.go.kr/rss.xml"}
    data.update(overrides)
    return Source(**data)


def test_score_item_official_fresh_and_deterministic(cfg_factory):
    cfg = cfg_factory()
    scored = score_item(_item(), _source(), cfg)
    assert scored.topic_class == "official"
    assert scored.score == 40
    assert "relevance:10" in scored.reasons
    assert "recency:<=1d=20" in scored.reasons
    assert "source_weight:10" in scored.reasons
    assert "topic_class:official" in scored.reasons
    assert "item_id:0123456789abcdef" in scored.reasons
    assert "url:https://example.go.kr/news/1" in scored.reasons
    assert len(scored.topic_id) == 16
    assert scored == score_item(_item(), _source(), cfg)


def test_score_item_keywords_and_source_weight(cfg_factory):
    cfg = cfg_factory(keywords=["정책", "안내", "없는말"])
    scored = score_item(_item(), _source(weight=1.5), cfg)
    assert scored.score == (10 + 5 * 2) + 20 + 15
    assert "keyword:정책" in scored.reasons
    assert "keyword:안내" in scored.reasons
    assert not any(reason == "keyword:없는말" for reason in scored.reasons)


def test_score_item_recency_buckets(cfg_factory):
    cfg = cfg_factory()
    now = datetime.now(UTC)
    three_days = (now - timedelta(days=2)).isoformat()
    old = (now - timedelta(days=30)).isoformat()
    assert "recency:<=3d=15" in score_item(_item(published_at=three_days), _source(), cfg).reasons
    assert "recency:>14d=0" in score_item(_item(published_at=old), _source(), cfg).reasons
    assert score_item(_item(published_at=old), _source(), cfg).score == 20
    assert (
        "recency:unknown=5"
        in score_item(_item(published_at=None), _source(), cfg).reasons
    )
    assert "recency:unknown=5" in score_item(_item(published_at="bogus"), _source(), cfg).reasons


def test_score_item_off_audience_and_press(cfg_factory):
    cfg = cfg_factory()
    scored = score_item(_item(title="연예 뉴스 속보"), _source(), cfg)
    assert scored.topic_class == "off_audience"
    assert scored.score == 0
    assert scored.reasons[0] == "off_audience:연예"

    press = score_item(
        _item(url="https://example.com/news/9", canonical_url="https://example.com/news/9"),
        _source(),
        cfg,
    )
    assert press.topic_class == "press"


def test_pick_eligible_filters_and_orders(cfg_factory):
    cfg = cfg_factory(min_score=30)
    low = ScoredTopic("low", "low", 20, "press", ["url:https://example.com/low"])
    off = ScoredTopic("off", "off", 90, "off_audience", ["url:https://example.com/off"])
    top = ScoredTopic(
        "top", "top", 50, "official", ["item_id:i1", "url:https://example.go.kr/top"]
    )
    second = ScoredTopic(
        "second", "second", 40, "press", ["item_id:i2", "url:https://example.com/second"]
    )
    third = ScoredTopic("third", "third", 35, "press", ["url:https://example.com/third"])

    picked = pick_eligible([low, off, second, top, third], set(), set(), cfg)
    assert picked is not None and picked.topic_id == "top"
    assert pick_eligible([low, off, second, top, third], {"top", "i1"}, set(), cfg).topic_id == "second"
    assert (
        pick_eligible(
            [low, off, second, top, third],
            set(),
            {"https://example.com/second"},
            cfg,
        ).topic_id
        == "top"
    )
    assert pick_eligible([low, off], set(), set(), cfg) is None
    assert pick_eligible([], set(), set(), cfg) is None


def test_is_draft_day():
    cfg_weekdays = type("Cfg", (), {"draft_weekdays": [0, 2, 4]})()
    assert is_draft_day(date(2026, 1, 5), cfg_weekdays) is True  # Monday
    assert is_draft_day(date(2026, 1, 6), cfg_weekdays) is False  # Tuesday
    assert is_draft_day(date(2026, 1, 7), cfg_weekdays) is True  # Wednesday
    assert is_draft_day(date(2026, 1, 9), cfg_weekdays) is True  # Friday


def test_load_coverage_from_state_and_draft_file(tmp_path):
    state_path = tmp_path / "state.db"
    draft_path = tmp_path / "draft.json"
    draft_path.write_text(
        json.dumps(
            {"sources": [{"title": "t", "url": "https://example.go.kr/news/1?utm_source=x"}]}
        ),
        encoding="utf-8",
    )
    with State(state_path) as state:
        state.save_draft("p1", "topic-1", "digest", "title", draft_path)
        covered_ids, covered_urls = load_coverage(state)
    assert covered_ids == {"topic-1"}
    assert covered_urls == {"https://example.go.kr/news/1"}


def test_upsert_topic_keeps_status_and_created_at(tmp_path):
    with State(tmp_path / "state.db") as state:
        topic = Topic(
            topic_id="t1",
            item_id="i1",
            day="2026-01-05",
            title="제목",
            score=40,
            topic_class="official",
            reasons=["relevance:10"],
        )
        state.upsert_topic(topic)
        state.set_topic_status("t1", "drafted")
        created = state.get_topic("t1").created_at
        state.upsert_topic(
            Topic(
                topic_id="t1",
                item_id="i1",
                day="2026-01-07",
                title="제목2",
                score=55,
                topic_class="press",
                reasons=["relevance:15"],
            )
        )
        updated = state.get_topic("t1")
        assert updated.day == "2026-01-07"
        assert updated.score == 55
        assert updated.status == "drafted"
        assert updated.created_at == created
        assert updated.reasons == ["relevance:15"]
        assert [t.topic_id for t in state.topics(day="2026-01-07")] == ["t1"]
        assert state.topics(day="2026-01-05") == []
