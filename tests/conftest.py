from __future__ import annotations

import json
from pathlib import Path

import pytest

from naver_blog_automation.config import Config

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def temp_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NAVER_BLOG_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    for name in (
        "OPENROUTER_API_KEY",
        "OPENROUTER_BASE_URL",
        "NAVER_BLOG_ID",
        "NAVER_CDP_ENDPOINT",
        "NAVER_BLOG_MODEL",
        "NOTIFY_WEBHOOK_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    return home


@pytest.fixture
def cfg_factory(tmp_path):
    home = tmp_path / "cfg-home"
    home.mkdir()

    def _make(**overrides) -> Config:
        overrides.setdefault("home", home)
        return Config(**overrides)

    return _make


@pytest.fixture
def make_post():
    def _make(**overrides) -> dict:
        post = {
            "post_id": "2026-01-05-example-topic-1a2b",
            "title": "예시 정책 안내",
            "category": "정책",
            "tags": ["정책", "안내"],
            "visibility": "private",
            "blocks": [
                {"type": "text", "text": "첫 번째 문단입니다."},
                {"type": "heading", "text": "소제목"},
                {
                    "type": "quotation",
                    "style": "line",
                    "text": "인용 문장",
                    "source": "출처 기관",
                },
                {
                    "type": "image",
                    "path": "runs/demo/media/cover.png",
                    "alt": "표지",
                    "caption": "설명",
                },
                {"type": "table", "rows": [["항목", "값"], ["a", "1"]]},
                {"type": "divider"},
            ],
            "sources": [{"title": "공식 자료", "url": "https://example.go.kr/news/1"}],
        }
        post.update(overrides)
        return post

    return _make


def fake_chat_response(content: str, status_code: int = 200):
    import httpx

    return httpx.Response(
        status_code,
        json={
            "choices": [
                {"message": {"role": "assistant", "content": content}},
            ]
        },
    )


def valid_post_json(**overrides) -> str:
    post = {
        "post_id": "2026-01-05-example-topic-1a2b",
        "title": "예시 정책 안내",
        "category": "정책",
        "tags": ["정책", "안내"],
        "visibility": "private",
        "blocks": [
            {"type": "text", "text": "첫 번째 문단입니다."},
            {"type": "heading", "text": "소제목"},
        ],
        "sources": [{"title": "공식 자료", "url": "https://example.go.kr/news/1"}],
    }
    post.update(overrides)
    return json.dumps(post, ensure_ascii=False)
