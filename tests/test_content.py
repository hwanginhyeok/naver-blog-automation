from __future__ import annotations

import json

import httpx
import pytest
from conftest import fake_chat_response, valid_post_json

from naver_blog_automation.content import (
    ContentError,
    build_prompt,
    generate_post,
    load_knowledge,
    parse_llm_json,
)
from naver_blog_automation.llm import LLMError
from naver_blog_automation.models import Topic


def _topic(**overrides) -> Topic:
    data = {
        "topic_id": "topic-1",
        "item_id": "item-1",
        "day": "2026-01-05",
        "title": "새 정책 안내",
        "score": 40,
        "topic_class": "official",
        "reasons": ["relevance:10", "url:https://example.go.kr/news/1"],
        "url": "https://example.go.kr/news/1",
        "summary": "정책 요약입니다.",
    }
    data.update(overrides)
    return Topic(**data)


def test_build_prompt_contains_topic_knowledge_and_rules(cfg_factory):
    cfg = cfg_factory()
    messages = build_prompt(_topic(), cfg, ["참고 지식 본문"])
    assert [m["role"] for m in messages] == ["system", "user"]
    assert "JSON" in messages[0]["content"]
    user = messages[1]["content"]
    assert "새 정책 안내" in user
    assert "참고 지식 본문" in user
    assert "private" in user
    assert "link_card" in user
    assert ".go.kr" in user
    assert "https://example.go.kr/news/1" in user


def test_load_knowledge_reads_markdown_files(cfg_factory, tmp_path):
    knowledge_dir = tmp_path / "knowledge"
    knowledge_dir.mkdir()
    (knowledge_dir / "b.md").write_text("second", encoding="utf-8")
    (knowledge_dir / "a.md").write_text("first", encoding="utf-8")
    (knowledge_dir / "ignore.txt").write_text("nope", encoding="utf-8")
    cfg = cfg_factory(knowledge_dir=str(knowledge_dir))
    assert load_knowledge(cfg) == ["first", "second"]
    cfg_missing = cfg_factory(knowledge_dir=str(tmp_path / "missing"))
    assert load_knowledge(cfg_missing) == []


def test_parse_llm_json_handles_fences_and_errors():
    assert parse_llm_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_llm_json('prefix {"a": {"b": 2}} suffix') == {"a": {"b": 2}}
    with pytest.raises(ContentError) as exc:
        parse_llm_json("not json at all")
    assert exc.value.reason == "invalid_json"
    with pytest.raises(ContentError):
        parse_llm_json("[1, 2]")
    with pytest.raises(ContentError):
        parse_llm_json("")


def test_generate_post_valid_response(cfg_factory, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    cfg = cfg_factory(model="example/model")
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append({"url": str(request.url), "body": json.loads(request.content)})
        return fake_chat_response(valid_post_json())

    transport = httpx.MockTransport(handler)
    post = generate_post(_topic(), cfg, ["지식"], transport=transport)
    assert len(calls) == 1
    assert calls[0]["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert calls[0]["body"]["model"] == "example/model"
    assert post["post_id"] == "2026-01-05-example-topic-1a2b"
    assert post["title"] == "예시 정책 안내"
    assert post["blocks"][0] == {"type": "text", "text": "첫 번째 문단입니다."}
    assert "calc_refs" not in post
    assert "media" not in post


def test_generate_post_retries_once_then_succeeds(cfg_factory, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    cfg = cfg_factory()
    responses = [fake_chat_response("not json"), fake_chat_response(valid_post_json())]
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        response = responses[calls["n"]]
        calls["n"] += 1
        return response

    post = generate_post(_topic(), cfg, [], transport=httpx.MockTransport(handler))
    assert calls["n"] == 2
    assert post["title"] == "예시 정책 안내"


def test_generate_post_invalid_json_twice_fails(cfg_factory, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    cfg = cfg_factory()
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return fake_chat_response("still not json")

    with pytest.raises(ContentError) as exc:
        generate_post(_topic(), cfg, [], transport=httpx.MockTransport(handler))
    assert exc.value.reason == "invalid_json"
    assert calls["n"] == 2


def test_generate_post_invalid_schema_twice_fails(cfg_factory, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    cfg = cfg_factory()
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return fake_chat_response('{"post_id": "x"}')

    with pytest.raises(ContentError) as exc:
        generate_post(_topic(), cfg, [], transport=httpx.MockTransport(handler))
    assert exc.value.reason == "invalid_schema"
    assert calls["n"] == 2


def test_generate_post_rejects_invalid_block_shape(cfg_factory, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    cfg = cfg_factory()
    bad = valid_post_json(blocks=[{"type": "text", "text": "line1\nline2"}])

    def handler(request: httpx.Request) -> httpx.Response:
        return fake_chat_response(bad)

    with pytest.raises(ContentError) as exc:
        generate_post(_topic(), cfg, [], transport=httpx.MockTransport(handler))
    assert exc.value.reason == "invalid_schema"
    assert "text_newline" in exc.value.detail


def test_generate_post_missing_api_key_fails_closed(cfg_factory):
    cfg = cfg_factory()

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("network must not be called without a key")

    with pytest.raises(LLMError) as exc:
        generate_post(_topic(), cfg, [], transport=httpx.MockTransport(handler))
    assert exc.value.reason == "missing_api_key"


def test_generate_post_http_error_raises_llm_error(cfg_factory, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    cfg = cfg_factory()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="server error")

    with pytest.raises(LLMError) as exc:
        generate_post(_topic(), cfg, [], transport=httpx.MockTransport(handler))
    assert exc.value.reason == "http_error:500"
