# ruff: noqa: BLE001, S110
from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import pytest

import naver_blog_automation.publish as publish_mod
from naver_blog_automation.gate import post_digest
from naver_blog_automation.models import Approval, PublishAttempt
from naver_blog_automation.outcome import verify_post
from naver_blog_automation.publish import (
    PublishError,
    PublishTarget,
    assert_target,
    compare_readback,
    compose_in_editor,
    content_readback,
    editor_readback,
    expected_readback,
    login_state,
    publish,
    rehearse,
    wait_for_editor_ready,
)
from naver_blog_automation.state import State

pytestmark = pytest.mark.browser

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
MOCK_EDITOR = Path(__file__).parent / "fixtures" / "mock_editor.html"
MOCK_POST = Path(__file__).parent / "fixtures" / "mock_post.html"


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
    assert observed["image_captions"] == [""]
    assert observed["quotations"] == [
        {"style": "line", "text": "인용 문장", "source": "출처 기관"}
    ]
    assert observed["tables"] == [[["항목", "값"], ["a", "1"]]]
    assert (
        compare_readback(
            content_readback(expected_readback(post)),
            content_readback(observed),
            include_layer=False,
        )
        == []
    )
    mock = page.evaluate("window.__mock")
    assert mock["saveClicks"] == 0
    assert mock["publishClicks"] == 0
    assert mock["layerOpens"] == 0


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
    assert mock["submitClicks"] == 1
    assert mock["layerOpens"] == 1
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


def test_heading_between_texts_readback(page):
    post = _post(
        blocks=[
            {"type": "text", "text": "앞 문단"},
            {"type": "heading", "text": "소제목"},
            {"type": "text", "text": "뒤 문단"},
        ]
    )
    _goto(page)
    compose_in_editor(page, post, delay_ms=10)
    observed = editor_readback(page)
    assert (
        compare_readback(
            content_readback(expected_readback(post)),
            content_readback(observed),
            include_layer=False,
        )
        == []
    )
    assert observed["sequence"] == ["text", "heading", "text"]
    assert observed["paragraphs"] == ["앞 문단", "뒤 문단"]
    assert observed["headings"] == ["소제목"]
    assert page.locator(".se-component.se-sectionTitle").count() == 1


def test_mixed_post_keeps_block_order(page, tmp_path):
    image = tmp_path / "cover.png"
    image.write_bytes(PNG_1X1)
    post = _post(
        blocks=[
            {"type": "text", "text": "첫 문단"},
            {"type": "heading", "text": "소제목"},
            {"type": "text", "text": "둘째 문단"},
            {
                "type": "quotation",
                "style": "line",
                "text": "줄 인용",
                "source": "출처 기관",
            },
            {"type": "divider"},
            {"type": "table", "rows": [["가", "나"], ["다", "라"], ["마", "바"]]},
            {"type": "text", "text": "표 다음"},
            {"type": "image", "path": str(image), "caption": "표지 캡션"},
            {"type": "quotation", "style": "corner", "text": "코너 인용"},
            {"type": "text", "text": "마지막 문단"},
        ]
    )
    _goto(page)
    compose_in_editor(page, post, delay_ms=10)
    observed = editor_readback(page)
    assert (
        compare_readback(
            content_readback(expected_readback(post)),
            content_readback(observed),
            include_layer=False,
        )
        == []
    )
    assert observed["sequence"] == [
        "text",
        "heading",
        "text",
        "quotation",
        "divider",
        "table",
        "text",
        "image",
        "quotation",
        "text",
    ]
    assert observed["paragraphs"] == ["첫 문단", "둘째 문단", "표 다음", "마지막 문단"]
    assert observed["headings"] == ["소제목"]
    assert observed["quotations"] == [
        {"style": "line", "text": "줄 인용", "source": "출처 기관"},
        {"style": "corner", "text": "코너 인용", "source": ""},
    ]
    assert observed["tables"] == [[["가", "나"], ["다", "라"], ["마", "바"]]]
    assert observed["images"] == ["cover.png"]
    assert observed["image_captions"] == ["표지 캡션"]


def test_compose_all_block_kinds_readback(page, tmp_path):
    image = tmp_path / "cover.png"
    image.write_bytes(PNG_1X1)
    post = _post(
        blocks=[
            {"type": "text", "text": "첫 문단"},
            {"type": "text", "text": "둘째 문단"},
            {"type": "heading", "text": "소제목"},
            {"type": "quotation", "style": "line", "text": "줄 인용", "source": "출처 기관"},
            {"type": "quotation", "style": "corner", "text": "코너 인용"},
            {"type": "divider"},
            {"type": "table", "rows": [["가", "나", "다"], ["1", "2", "3"]]},
            {"type": "image", "path": str(image), "caption": "표지 캡션"},
        ]
    )
    _goto(page)
    compose_in_editor(page, post, delay_ms=10)
    observed = editor_readback(page)
    assert (
        compare_readback(
            content_readback(expected_readback(post)),
            content_readback(observed),
            include_layer=False,
        )
        == []
    )
    assert observed["sequence"] == [
        "text",
        "heading",
        "quotation",
        "quotation",
        "divider",
        "table",
        "image",
    ]
    assert observed["paragraphs"] == ["첫 문단", "둘째 문단"]
    assert (
        page.locator(".se-component.se-text").first.locator(".se-text-paragraph").count()
        == 2
    )
    assert observed["quotations"][1]["source"] == ""
    assert observed["tables"] == [[["가", "나", "다"], ["1", "2", "3"]]]
    caption = page.locator(".se-module-text.se-caption .se-text-paragraph").inner_text()
    assert caption.strip() == "표지 캡션"
    assert observed["image_captions"] == ["표지 캡션"]
    src = page.locator("img.se-image-resource").get_attribute("src") or ""
    assert src.startswith("https://")
    assert src.split("?", 1)[0].endswith("/cover.png")


def test_table_resize_adds_column_and_drops_rows(page):
    post = _post(
        blocks=[{"type": "table", "rows": [["a", "b", "c", "d"]]}],
    )
    _goto(page)
    compose_in_editor(page, post, delay_ms=10)
    observed = editor_readback(page)
    # Column and row bars each have a size button over the select/add controls.
    assert page.locator(".se-cell-size-controlbar-height .se-cell-size-button").count() >= 2
    assert observed["tables"] == [[["a", "b", "c", "d"]]]
    assert (
        compare_readback(
            content_readback(expected_readback(post)),
            content_readback(observed),
            include_layer=False,
        )
        == []
    )


def test_quotation_style_and_source_readback(page):
    post = _post(
        tmp_path=None,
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
    assert observed["quotations"] == [
        {"style": "corner", "text": "코너 인용", "source": "공식 자료"}
    ]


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


def test_restore_prompt_refuses_without_clicking_cancel(page, tmp_path):
    post = _post()
    _goto(page, restore="1")
    state_path = tmp_path / "state.db"
    with State(state_path) as state:
        with pytest.raises(PublishError) as exc:
            publish(page, post, _approval(post), delay_ms=10, state=state)
        attempt = state.latest_publish_attempt(post["post_id"])
    assert exc.value.reason == "restore_prompt_present"
    assert attempt["status"] == "failed"
    mock = page.evaluate("window.__mock")
    assert mock["restoreCancelClicks"] == 0
    assert mock["restoreConfirmClicks"] == 0
    assert mock["publishClicks"] == 0
    assert mock["submitClicks"] == 0
    assert mock["layerOpens"] == 0
    assert mock["insertTextCalls"] == 0


def test_publish_layer_must_open_before_commit(page, tmp_path):
    post = _post()
    _goto(page, no_publish_layer="1")
    with State(tmp_path / "state.db") as state:
        with pytest.raises(PublishError) as exc:
            publish(page, post, _approval(post), delay_ms=10, state=state)
        attempt = state.latest_publish_attempt(post["post_id"])
    assert exc.value.reason == "publish_layer_not_open"
    assert attempt["status"] == "failed"
    mock = page.evaluate("window.__mock")
    assert mock["layerOpens"] == 1
    assert mock["publishClicks"] == 0
    assert mock["submitClicks"] == 0
    assert mock["saveClicks"] == 0


def test_publish_visibility_private_checked(page, tmp_path):
    post = _post(visibility="private")
    _goto(page)
    with State(tmp_path / "state.db") as state:
        record = publish(page, post, _approval(post), delay_ms=10, state=state)
    assert record.status == "published"
    assert page.locator("#open_private").is_checked()
    assert not page.locator("#open_public").is_checked()
    mock = page.evaluate("window.__mock")
    assert mock["layerOpens"] == 1
    assert mock["publishClicks"] == 1
    assert mock["saveClicks"] == 0


def test_publish_clears_prefilled_tags_and_enters_approved(page, tmp_path):
    post = _post(tags=["새태그1", "새태그2"])
    _goto(page)
    with State(tmp_path / "state.db") as state:
        record = publish(page, post, _approval(post), delay_ms=10, state=state)
    assert record.status == "published"
    chips = [
        text.strip().lstrip("#")
        for text in page.locator('span[id^="tag-item-"]').all_inner_texts()
    ]
    assert chips == ["새태그1", "새태그2"]
    assert "첫글" not in chips


def test_publish_empty_tags_clears_prefilled(page, tmp_path):
    post = _post(tags=[])
    _goto(page)
    with State(tmp_path / "state.db") as state:
        record = publish(page, post, _approval(post), delay_ms=10, state=state)
    assert record.status == "published"
    assert page.locator('span[id^="tag-item-"]').count() == 0


def test_publish_empty_category_allowed(page, tmp_path):
    post = _post(category="")
    _goto(page)
    with State(tmp_path / "state.db") as state:
        record = publish(page, post, _approval(post), delay_ms=10, state=state)
    assert record.status == "published"
    category = page.locator('[data-click-area="tpb*i.category"]')
    assert category.get_attribute("data-category") == "일반"
    assert page.evaluate("window.__mock")["categorySelects"] == 0


def test_rehearse_never_opens_layer_or_saves(page, monkeypatch):
    monkeypatch.setattr(publish_mod, "_close_page_quietly", lambda tab: None)
    post = _post()
    _goto(page)
    result = rehearse(page, post, delay_ms=10)
    assert result["ok"] is True
    assert result["saved"] is False
    assert result["published"] is False
    mock = page.evaluate("window.__mock")
    assert mock["layerOpens"] == 0
    assert mock["saveClicks"] == 0
    assert mock["publishClicks"] == 0
    assert mock["submitClicks"] == 0


def test_publish_success_url_waits_for_delayed_marker(page, tmp_path):
    post = _post()
    _goto(page, publish_delay_ms="120")
    with State(tmp_path / "state.db") as state:
        record = publish(
            page,
            post,
            _approval(post),
            delay_ms=10,
            state=state,
            publish_timeout_ms=1000,
        )
    assert record.status == "published"
    assert record.target_url == "https://blog.naver.com/demo-blog/100000000001"
    assert page.evaluate("window.__mock")["publishClicks"] == 1


def test_publish_detects_redirect_url(page, tmp_path):
    post = _post()
    page.route(
        "https://blog.naver.com/**",
        lambda route: route.fulfill(status=200, body="<html><body>ok</body></html>"),
    )
    _goto(page, redirect_after_publish="1")
    with State(tmp_path / "state.db") as state:
        record = publish(
            page,
            post,
            _approval(post),
            delay_ms=10,
            state=state,
            publish_timeout_ms=2000,
        )
    assert record.status == "published"
    assert record.target_url == "https://blog.naver.com/demo-blog/100000000001"


def test_timeout_after_commit_marks_unknown_without_retry(page, tmp_path):
    post = _post()
    _goto(page, stall_after_publish="1")
    with State(tmp_path / "state.db") as state:
        record = publish(
            page,
            post,
            _approval(post),
            delay_ms=10,
            state=state,
            publish_timeout_ms=150,
        )
        attempt = state.latest_publish_attempt(post["post_id"])
    assert record.status == "unknown"
    assert record.error and "publish_result_timeout" in record.error
    assert attempt["status"] == "unknown"
    mock = page.evaluate("window.__mock")
    assert mock["publishClicks"] == 1
    assert mock["submitClicks"] == 1
    assert mock["layerOpens"] == 1
    assert mock["saveClicks"] == 0


class _FakeWork:
    def __init__(self, tab):
        self.page = tab

    def close(self):
        return None


def _patch_run_publish(monkeypatch, page, **params):
    monkeypatch.setattr(publish_mod, "navigate", lambda tab, url, **kw: tab.goto(_url(**params)))
    from naver_blog_automation import browser as browser_mod

    monkeypatch.setattr(browser_mod, "attach", lambda endpoint: _FakeWork(page))


def test_wait_for_editor_ready_waits_for_delayed_title(page):
    _goto(page, ready_delay_ms="250")
    wait_for_editor_ready(page, timeout_ms=3000, poll_ms=25, settle_ms=50)
    assert page.locator(".se-documentTitle").is_visible()


def test_wait_for_editor_ready_default_refuses_restore_without_click(page):
    _goto(page, restore="1")
    with pytest.raises(PublishError) as exc:
        wait_for_editor_ready(page, timeout_ms=3000, poll_ms=25, settle_ms=50)
    assert exc.value.reason == "restore_prompt_present"
    mock = page.evaluate("window.__mock")
    assert mock["restoreCancelClicks"] == 0
    assert mock["restoreConfirmClicks"] == 0


def test_wait_for_editor_ready_allow_restore_cancel_clicks_cancel(page):
    _goto(page, restore="1")
    wait_for_editor_ready(
        page, timeout_ms=3000, allow_restore_cancel=True, poll_ms=25, settle_ms=50
    )
    mock = page.evaluate("window.__mock")
    assert mock["restoreCancelClicks"] == 1
    assert mock["restoreConfirmClicks"] == 0
    assert page.locator("#restore-popup").is_hidden()


def test_wait_for_editor_ready_catches_restore_popup_after_title(page):
    _goto(page, restore="1", restore_delay_ms="200")
    with pytest.raises(PublishError) as exc:
        wait_for_editor_ready(page, timeout_ms=3000, poll_ms=25, settle_ms=800)
    assert exc.value.reason == "restore_prompt_present"
    assert page.evaluate("window.__mock")["restoreCancelClicks"] == 0


def test_wait_for_editor_ready_cancels_delayed_restore_when_allowed(page):
    _goto(page, restore="1", restore_delay_ms="200")
    wait_for_editor_ready(
        page, timeout_ms=4000, allow_restore_cancel=True, poll_ms=25, settle_ms=400
    )
    mock = page.evaluate("window.__mock")
    assert mock["restoreCancelClicks"] == 1
    assert mock["restoreConfirmClicks"] == 0
    assert page.locator("#restore-popup").is_hidden()


def test_wait_for_editor_ready_timeout_raises_named_error(page):
    _goto(page, ready_delay_ms="5000")
    with pytest.raises(PublishError) as exc:
        wait_for_editor_ready(page, timeout_ms=200, poll_ms=25, settle_ms=100)
    assert exc.value.reason == "editor_not_ready"
    assert "timeout_ms=200" in exc.value.detail


def test_run_publish_rehearse_waits_for_delayed_editor(page, cfg_factory, monkeypatch):
    monkeypatch.setattr(publish_mod, "_close_page_quietly", lambda tab: None)
    _patch_run_publish(monkeypatch, page, ready_delay_ms="250")
    cfg = cfg_factory(blog_id="demo-blog")
    post = _post(blocks=[{"type": "text", "text": "첫 번째 문단입니다."}])
    record = publish_mod.run_publish(cfg, post, _approval(post), mode="rehearse", delay_ms=10)
    assert record.status == "rehearsed"
    assert record.target_url and Path(record.target_url).is_file()


def test_run_publish_rehearse_default_refuses_restore(page, cfg_factory, monkeypatch):
    _patch_run_publish(monkeypatch, page, restore="1")
    cfg = cfg_factory(blog_id="demo-blog")
    post = _post(blocks=[{"type": "text", "text": "첫 번째 문단입니다."}])
    with pytest.raises(PublishError) as exc:
        publish_mod.run_publish(cfg, post, _approval(post), mode="rehearse", delay_ms=10)
    assert exc.value.reason == "restore_prompt_present"
    mock = page.evaluate("window.__mock")
    assert mock["restoreCancelClicks"] == 0
    assert mock["restoreConfirmClicks"] == 0


def test_run_publish_rehearse_allow_restore_cancel_proceeds(page, cfg_factory, monkeypatch):
    monkeypatch.setattr(publish_mod, "_close_page_quietly", lambda tab: None)
    _patch_run_publish(monkeypatch, page, restore="1")
    cfg = cfg_factory(blog_id="demo-blog")
    post = _post(blocks=[{"type": "text", "text": "첫 번째 문단입니다."}])
    record = publish_mod.run_publish(
        cfg, post, _approval(post), mode="rehearse", delay_ms=10, allow_restore_cancel=True
    )
    assert record.status == "rehearsed"
    mock = page.evaluate("window.__mock")
    assert mock["restoreCancelClicks"] == 1
    assert mock["restoreConfirmClicks"] == 0


def test_verify_post_reads_postview_iframe_frame_and_private_marker(
    page, cfg_factory, monkeypatch
):
    from naver_blog_automation import browser as browser_mod

    monkeypatch.setattr(browser_mod, "attach", lambda endpoint: _FakeWork(page))
    cfg = cfg_factory(blog_id="demo-blog")
    post = {
        "post_id": "2026-01-05-postview-1a2b",
        "title": "제목",
        "category": "",
        "tags": [],
        "visibility": "private",
        "blocks": [
            {"type": "text", "text": "문단 하나"},
            {"type": "image", "path": "cover.png", "caption": "사진 설명"},
        ],
    }
    attempt = PublishAttempt(
        attempt_id="att1",
        post_id=post["post_id"],
        digest="digest",
        visibility="private",
        status="published",
        target_url=MOCK_POST.resolve().as_uri(),
    )
    outcome = verify_post(cfg, post, attempt)
    assert outcome.status == "verified"
    assert outcome.observed["visibility"] == "private"
    assert outcome.observed["images"] == ["cover.png"]
    assert outcome.observed["image_captions"] == ["사진 설명"]
    assert outcome.observed["mismatches"] == []
    assert outcome.receipt_path
    assert Path(outcome.receipt_path).parent == cfg.receipts_dir / post["post_id"]
