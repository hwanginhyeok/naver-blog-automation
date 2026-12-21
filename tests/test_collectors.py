from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from conftest import FIXTURES

from naver_blog_automation.collectors import (
    SourceError,
    canonical_url,
    collect,
    fetch_source,
    is_official,
    load_sources,
)
from naver_blog_automation.models import Source
from naver_blog_automation.state import State


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_load_sources_from_yaml(tmp_path):
    path = tmp_path / "sources.yaml"
    path.write_text(
        "sources:\n"
        "  - id: s1\n"
        "    type: rss\n"
        "    url: https://example.go.kr/rss.xml\n"
        "    weight: 1.5\n"
        "  - id: s2\n"
        "    type: html\n"
        "    url: https://example.com/news\n"
        "    item_selector: 'a'\n",
        encoding="utf-8",
    )
    sources = load_sources(path)
    assert [s.id for s in sources] == ["s1", "s2"]
    assert sources[0].weight == 1.5
    assert sources[1].item_selector == "a"


def test_load_sources_errors(tmp_path):
    with pytest.raises(SourceError):
        load_sources(tmp_path / "missing.yaml")
    dup = tmp_path / "dup.yaml"
    dup.write_text(
        "sources:\n"
        "  - {id: a, url: 'https://example.com'}\n"
        "  - {id: a, url: 'https://example.com/2'}\n",
        encoding="utf-8",
    )
    with pytest.raises(SourceError):
        load_sources(dup)
    bad = tmp_path / "bad.yaml"
    bad.write_text("sources: not-a-list\n", encoding="utf-8")
    with pytest.raises(SourceError):
        load_sources(bad)


def test_canonical_url_normalizes():
    assert (
        canonical_url("https://WWW.Example.com:443/News/1/?utm_source=x&b=2&a=1#frag")
        == "https://example.com/News/1?a=1&b=2"
    )
    assert canonical_url("http://example.com:80/") == "http://example.com"
    assert canonical_url("https://example.com/a//b/") == "https://example.com/a/b"
    assert canonical_url("https://example.com/path?fbclid=1&x=2") == "https://example.com/path?x=2"
    assert canonical_url("https://example.com") == "https://example.com"


def test_is_official_allowlist():
    suffixes = [".go.kr", ".korea.kr"]
    hosts = ["korea.kr"]
    assert is_official("https://example.go.kr/news", suffixes, hosts)
    assert is_official("https://sub.example.korea.kr/a", suffixes, hosts)
    assert is_official("https://korea.kr/a", suffixes, hosts)
    assert not is_official("https://evilgo.kr/a", suffixes, hosts)
    assert not is_official("https://example.com/a", suffixes, hosts)
    assert not is_official("ftp://example.go.kr/a", suffixes, hosts)
    assert not is_official("not a url", suffixes, hosts)


def test_fetch_rss_fixture_filters_since_and_cleans_summary():
    feed_bytes = (FIXTURES / "feed.xml").read_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://example.go.kr/rss.xml"
        return httpx.Response(200, content=feed_bytes)

    source = Source(id="official", type="rss", url="https://example.go.kr/rss.xml", weight=1.2)
    since = datetime(2025, 1, 1, tzinfo=UTC)
    with _client(handler) as client:
        items = fetch_source(source, since=since, client=client)
    assert len(items) == 2
    first = items[0]
    assert first.title == "새 정책 안내"
    assert first.summary == "요약 내용"
    assert first.source_id == "official"
    assert first.published_at is not None
    assert first.published_at.startswith("2026-01-05T00:00:00")
    assert first.url == "https://example.go.kr/news/1?utm_source=rss"


def test_fetch_html_fixture_selector_and_relative_urls():
    page = (FIXTURES / "page.html").read_text(encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=page)

    source = Source(
        id="press",
        type="html",
        url="https://example.com/news",
        item_selector="article h2 a",
    )
    with _client(handler) as client:
        items = fetch_source(source, since=None, client=client)
    assert [item.url for item in items] == [
        "https://example.com/news/3?utm_source=web",
        "https://other.example/path/4/?utm_medium=page",
    ]
    assert items[0].title == "세 번째 소식"
    assert items[0].published_at is None


def test_collect_dedupes_canonical_and_is_idempotent(tmp_path):
    feed_bytes = (FIXTURES / "feed.xml").read_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=feed_bytes)

    source = Source(id="official", type="rss", url="https://example.go.kr/rss.xml")
    with State(tmp_path / "state.db") as state, _client(handler) as client:
        dry = collect(
            [source], state=state, since=None, client=client, dry_run=True
        )
        assert dry.fetched == 3
        assert len(dry.new_items) == 2
        assert state.count("items") == 0

        first = collect([source], state=state, since=None, client=client)
        assert len(first.new_items) == 2
        assert first.new_items[0].canonical_url == "https://example.go.kr/news/1"
        assert len(first.new_items[0].item_id) == 16
        assert {item.canonical_url for item in first.new_items} == {
            "https://example.go.kr/news/1",
            "https://example.go.kr/news/2",
        }
        assert state.count("items") == 2

        second = collect([source], state=state, since=None, client=client)
        assert second.new_items == []
        assert second.fetched == 3
        assert state.count("items") == 2


def test_collect_records_per_source_errors(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "bad.example":
            raise httpx.ConnectError("boom", request=request)
        return httpx.Response(200, content=(FIXTURES / "feed.xml").read_bytes())

    sources = [
        Source(id="bad", type="rss", url="https://bad.example/feed.xml"),
        Source(id="good", type="rss", url="https://example.go.kr/rss.xml"),
    ]
    with State(tmp_path / "state.db") as state, _client(handler) as client:
        result = collect(sources, state=state, since=None, client=client)
    assert len(result.errors) == 1
    assert result.errors[0].startswith("bad:")
    assert len(result.new_items) == 2


def test_example_files_use_generic_demo_values():
    # guard against accidental private paths or real blog ids in example files
    repo_root = Path(__file__).resolve().parents[1]
    for relative in ("config/example.yaml", "config/sources.example.yaml", ".env.example"):
        text = (repo_root / relative).read_text(encoding="utf-8")
        assert str(Path.home()) not in text
        assert "your-naver-blog-id" in text or "example." in text
