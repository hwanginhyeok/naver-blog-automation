# ruff: noqa: BLE001, S110
from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import pytest

import naver_blog_automation.publish as publish_mod
from naver_blog_automation.gate import post_digest
from naver_blog_automation.models import Approval
from naver_blog_automation.publish import (
    PublishError,
    PublishTarget,
    assert_target,
    compare_readback,
    compose_in_editor,
    editor_readback,
    expected_readback,
    login_state,
    publish,
    rehearse,
)
from naver_blog_automation.state import State

pytestmark = pytest.mark.browser

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
MOCK_EDITOR = Path(__file__).parent / "fixtures" / "mock_editor.html"


@pytest.fixture(autouse=True)
def _require_browser():
    if os.environ.get("NAVER_BLOG_BROWSER_TESTS") != "1":
        pytest.skip("browser tests disabled; set NAVER_BLOG_BROWSER_TESTS=1")


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        launched = playwright.chromium.launch(headless=True)
        try:
            yield launched
        finally:
            launched.close()


@pytest.fixture
def page(browser):
    tab = browser.new_page()
    try:
        yield tab
    finally:
        try:
            if not tab.is_closed():
                tab.close()
        except Exception:
            pass


def _url(**params: str) -> str:
    params.setdefault("blog_id", "demo-blog")
    query = "&".join(f"{key}={value}" for key, value in params.items())
    return f"{MOCK_EDITOR.resolve().as_uri()}?{query}"


def _goto(page, **params: str):
    page.goto(_url(**params))
    return page


def _post(tmp_path: Path | None = None, **overrides) -> dict:
    blocks = [
        {"type": "text", "text": "첫 번째 문단입니다."},
        {"type": "text", "text": "😀 이모지로 시작하는 문단"},
        {"type": "heading", "text": "소제목"},
        {"type": "quotation", "style": "line", "text": "인용 문장", "source": "출처 기관"},
        {"type": "table", "rows": [["항목", "값"], ["a", "1"]]},
        {"type": "divider"},
    ]
    if tmp_path is not None:
        image = tmp_path / "cover.png"
        image.write_bytes(PNG_1X1)
        blocks.insert(4, {"type": "image", "path": str(image)})
    post = {
        "post_id": "2026-01-05-browser-test-1a2b",
        "title": "예시 정책 안내",
        "category": "정책",
        "tags": ["정책", "안내"],
        "visibility": "private",
        "blocks": blocks,
    }
    post.update(overrides)
    return post


def _approval(post: dict) -> Approval:
    return Approval(post_id=post["post_id"], digest=post_digest(post), status="approved")


def test_compose_and_readback_success(page, tmp_path):
    post = _post(tmp_path)
    _goto(page)
    compose_in_editor(page, post, delay_ms=10)
    observed = editor_readback(page)
    assert observed["title"] == post["title"]
    assert observed["sequence"] == [
        "text",
        "text",
        "heading",
        "quotation",
        "image",
        "table",
        "divider",
    ]
    assert expected_readback(post)["sequence"] == observed["sequence"]
    assert observed["paragraphs"] == [
        "첫 번째 문단입니다.",
        "😀 이모지로 시작하는 문단",
    ]
    assert observed["headings"] == ["소제목"]
    assert observed["images"] == ["cover.png"]
    assert observed["quotations"] == [
        {"style": "line", "text": "인용 문장", "source": "출처 기관"}
    ]
    assert observed["tables"] == [[["항목", "값"], ["a", "1"]]]
    assert observed["tags"] == ["정책", "안내"]
    assert observed["visibility"] == "private"
    assert observed["category"] == "정책"
    assert compare_readback(expected_readback(post), observed) == []
    mock = page.evaluate("window.__mock")
    assert mock["saveClicks"] == 0
    assert mock["publishClicks"] == 0


def test_readback_mismatch_refuses_and_closes_without_save(page, tmp_path, monkeypatch):
    post = _post()
    _goto(page)
    original = publish_mod.editor_readback
    monkeypatch.setattr(
        publish_mod,
        "editor_readback",
        lambda tab: {**original(tab), "title": "바뀐 제목"},
    )
    with pytest.raises(PublishError) as exc:
        publish(page, post, _approval(post), delay_ms=10)
    assert exc.value.reason == "editor_readback_mismatch"
    assert page.is_closed()


def test_readback_sequence_change_refuses_with_sequence_mismatch(page, tmp_path, monkeypatch):
    post = _post(tmp_path)
    _goto(page)
    original = publish_mod.editor_readback

    def altered(tab):
        data = original(tab)
        data["sequence"] = [item for item in data["sequence"] if item != "divider"]
        return data

    monkeypatch.setattr(publish_mod, "editor_readback", altered)
    with pytest.raises(PublishError) as exc:
        publish(page, post, _approval(post), delay_ms=10)
    assert exc.value.reason == "editor_readback_mismatch"
    assert "sequence_mismatch:" in exc.value.detail
    assert page.is_closed()


def test_second_publish_after_published_refuses_already_published(page, tmp_path):
    post = _post()
    _goto(page)
    with State(tmp_path / "state.db") as state:
        first = publish(page, post, _approval(post), delay_ms=10, state=state)
        assert first.status == "published"
        with pytest.raises(PublishError) as exc:
            publish(page, post, _approval(post), delay_ms=10, state=state)
        attempts = state.publish_attempts(post["post_id"])
    assert exc.value.reason == "already_published"
    assert exc.value.detail == first.attempt_id
    assert len(attempts) == 1
    assert page.evaluate("window.__mock")["publishClicks"] == 1


def test_rehearse_never_saves_and_discards_tab(page, tmp_path):
    post = _post(tmp_path)
    _goto(page)
    receipts = tmp_path / "receipts" / post["post_id"]
    result = rehearse(page, post, delay_ms=10, receipt_dir=receipts)
    assert result["ok"] is True
    assert result["saved"] is False
    assert result["published"] is False
    assert page.is_closed()
    files = sorted(receipts.iterdir())
    assert any(path.suffix == ".json" for path in files)
    assert any(path.suffix == ".png" for path in files)
    payload = json.loads(next(path for path in files if path.suffix == ".json").read_text())
    assert payload["saved"] is False
    assert payload["published"] is False


def test_failure_after_publish_click_marks_unknown_and_does_not_retry(page, tmp_path):
    post = _post()
    _goto(page, fail_after_publish="1")
    state_path = tmp_path / "state.db"
    with State(state_path) as state:
        record = publish(page, post, _approval(post), delay_ms=10, state=state)
        attempt = state.latest_publish_attempt(post["post_id"])
    assert record.status == "unknown"
    assert record.error and "publish_result_error" in record.error
    assert attempt["status"] == "unknown"
    mock = page.evaluate("window.__mock")
    assert mock["publishClicks"] == 1
    assert mock["saveClicks"] == 0


def test_target_guard_mismatch_refusal(page):
    _goto(page, blog_id="other-blog")
    with pytest.raises(PublishError) as exc:
        assert_target(page, PublishTarget("demo-blog", "http://127.0.0.1:9222"))
    assert exc.value.reason == "naver_target_mismatch"
    assert_target(page, PublishTarget("other-blog", "http://127.0.0.1:9222"))


def test_needs_login(page):
    _goto(page, login_required="1")
    assert login_state(page) == "needs_login"


def test_unsupported_block_refused_before_typing(page):
    post = _post(blocks=[{"type": "link_card", "url": "https://example.go.kr/news/1"}])
    _goto(page)
    with pytest.raises(PublishError) as exc:
        compose_in_editor(page, post, delay_ms=10)
    assert exc.value.reason == "unsupported_block:link_card"
    mock = page.evaluate("window.__mock")
    assert mock["insertTextCalls"] == 0
    assert page.locator('span[id^="tag-item-"]').count() == 1


def test_tag_clearing_and_quotation_style(page):
    post = _post(
        tmp_path=None,
        tags=["새태그1", "새태그2"],
        blocks=[
            {
                "type": "quotation",
                "style": "corner",
                "text": "코너 인용",
                "source": "공식 자료",
            }
        ],
    )
    _goto(page)
    compose_in_editor(page, post, delay_ms=10)
    observed = editor_readback(page)
    assert observed["tags"] == ["새태그1", "새태그2"]
    assert "#첫글" not in observed["tags"]
    assert observed["quotations"][0]["style"] == "corner"
    assert observed["quotations"][0]["source"] == "공식 자료"


def test_private_to_public_confirm_is_handled(page, tmp_path):
    post = _post(visibility="public")
    _goto(page)
    state_path = tmp_path / "state.db"
    with State(state_path) as state:
        record = publish(page, post, _approval(post), delay_ms=10, state=state)
        attempt = state.latest_publish_attempt(post["post_id"])
    assert record.status == "published"
    assert record.target_url == "https://blog.naver.com/demo-blog/100000000001"
    assert attempt["status"] == "published"
    mock = page.evaluate("window.__mock")
    assert mock["publishClicks"] == 1
    assert mock["confirmClicks"] == 1
    assert mock["saveClicks"] == 0


def test_restore_prompt_cancelled(page):
    post = _post()
    _goto(page, restore="1")
    compose_in_editor(page, post, delay_ms=10)
    mock = page.evaluate("window.__mock")
    assert mock["restoreCancelClicks"] == 1
    assert editor_readback(page)["title"] == post["title"]
