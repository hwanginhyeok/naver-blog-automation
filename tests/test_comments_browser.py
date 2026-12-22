# ruff: noqa: BLE001, S110
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import naver_blog_automation.comments as comments_mod
from naver_blog_automation.comments import (
    CommentError,
    collect_comments,
    comment_readback,
    comment_reply_digest,
    compare_comment_readback,
    compose_reply,
    import_comments,
    post_reply,
    rehearse_reply,
    run_comment_post,
    select_reply_target,
    verify_reply,
)
from naver_blog_automation.state import State

pytestmark = pytest.mark.browser

MOCK_COMMENT = Path(__file__).parent / "fixtures" / "mock_comment.html"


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
    return f"{MOCK_COMMENT.resolve().as_uri()}?{query}"


def _cfg(cfg_factory, **comment_overrides):
    comments = {
        "max_per_day": 10,
        "min_interval_seconds": 0,
        "require_polite": True,
        "max_length": 220,
        "max_pending": 50,
        "delay_ms": 10,
    }
    comments.update(comment_overrides)
    return cfg_factory(comments=comments)


def _draft(
    post_url: str,
    text: str = "감사합니다. 좋은 정보였어요.",
    reply_id: str = "rep-1",
    comment_id: str = "100",
) -> dict:
    digest = comment_reply_digest(comment_id, post_url, text)
    return {
        "reply_id": reply_id,
        "comment_id": comment_id,
        "post_url": post_url,
        "text": text,
        "digest": digest,
        "status": "approved",
    }


def _approval(draft: dict) -> dict:
    return {"reply_id": draft["reply_id"], "digest": draft["digest"], "status": "approved"}


def _spy_close(monkeypatch, seen: dict):
    original = comments_mod._close_page_quietly

    def spy(tab):
        try:
            seen["mock"] = dict(tab.evaluate("window.__mock"))
        except Exception:
            pass
        original(tab)

    monkeypatch.setattr(comments_mod, "_close_page_quietly", spy)


def test_compose_and_readback_mock_quirks(page):
    page.goto(_url())
    select_reply_target(page, "100")
    assert comment_readback(page)["reply_to_comment_id"] == "100"
    compose_reply(page, "감사합니다. 좋은 정보였어요.", delay_ms=10)
    observed = comment_readback(page)
    assert observed["box_text"] == "감사합니다. 좋은 정보였어요."
    assert observed["reply_to_comment_id"] == "100"
    assert (
        compare_comment_readback(
            {"text": "감사합니다. 좋은 정보였어요.", "comment_id": "100"}, observed
        )
        == []
    )
    mock = page.evaluate("window.__mock")
    assert mock["insertTextCalls"] >= 1
    assert mock["submitClicks"] == 0
    assert mock["replyTarget"] == "100"

    compose_reply(page, "😀 감사합니다.", comment_id="101", delay_ms=10)
    observed = comment_readback(page)
    assert observed["box_text"] == "😀 감사합니다."
    assert observed["reply_to_comment_id"] == "101"
    assert (
        compare_comment_readback(
            {"text": "😀 감사합니다.", "comment_id": "101"}, observed
        )
        == []
    )


def test_readback_mismatch_refuses_nothing_submitted(page, tmp_path, monkeypatch, cfg_factory):
    page.goto(_url())
    post_url = page.url
    draft = _draft(post_url)
    cfg = _cfg(cfg_factory)
    seen: dict = {}
    _spy_close(monkeypatch, seen)
    monkeypatch.setattr(
        comments_mod,
        "comment_readback",
        lambda tab: {"box_text": "바뀐 텍스트", "posted_texts": []},
    )
    with State(tmp_path / "state.db") as state:
        with pytest.raises(CommentError) as exc:
            post_reply(page, draft, _approval(draft), cfg, state, delay_ms=10)
        attempts = state.comment_attempts("rep-1")
    assert exc.value.reason == "comment_readback_mismatch"
    assert page.is_closed()
    assert seen["mock"]["submitClicks"] == 0
    assert attempts and attempts[-1]["status"] == "failed"


def test_rehearse_never_submits(page, tmp_path, monkeypatch):
    page.goto(_url())
    post_url = page.url
    draft = _draft(post_url, reply_id="rep-rehearse")
    receipts = tmp_path / "receipts" / "comments" / "rep-rehearse"
    seen: dict = {}
    _spy_close(monkeypatch, seen)
    result = rehearse_reply(
        page,
        draft,
        delay_ms=10,
        receipt_dir=receipts,
    )
    assert result["ok"] is True
    assert result["submitted"] is False
    assert result["readback"]["reply_to_comment_id"] == "100"
    assert page.is_closed()
    assert seen["mock"]["submitClicks"] == 0
    files = sorted(receipts.iterdir())
    assert any(path.suffix == ".json" for path in files)
    assert any(path.suffix == ".png" for path in files)
    payload = json.loads(next(path for path in files if path.suffix == ".json").read_text())
    assert payload["submitted"] is False


def test_post_success_verify_receipt_and_second_post_refuses(page, tmp_path, cfg_factory):
    page.goto(_url())
    post_url = page.url
    draft = _draft(post_url, reply_id="rep-success")
    cfg = _cfg(cfg_factory)
    receipts = tmp_path / "receipts" / "comments" / "rep-success"
    with State(tmp_path / "state.db") as state:
        record = post_reply(
            page, draft, _approval(draft), cfg, state, delay_ms=10, submit_timeout_ms=1000
        )
        assert record["status"] == "posted"
        assert record["posted_comment_id"] == "9001"
        mock = page.evaluate("window.__mock")
        assert mock["submitClicks"] == 1
        assert mock["postedTargets"] == ["100"]
        attempt = state.latest_comment_attempt("rep-success")
        assert attempt["status"] == "posted"
        assert attempt["posted_comment_id"] == "9001"
        assert attempt["post_url"] == post_url
        assert attempt["comment_id"] == "100"
        observed = comment_readback(page)
        assert "감사합니다. 좋은 정보였어요." in observed["posted_texts"]

        outcome = verify_reply(
            page,
            post_url,
            draft,
            posted_comment_id=attempt["posted_comment_id"],
            receipts_dir=receipts,
        )
        assert outcome.status == "verified"
        assert outcome.observed["entry"]["reply_to_comment_id"] == "100"
        assert outcome.receipt_path and Path(outcome.receipt_path).is_file()
        assert any(path.suffix == ".png" for path in receipts.iterdir())

        with pytest.raises(CommentError) as exc:
            post_reply(page, draft, _approval(draft), cfg, state, delay_ms=10)
        assert exc.value.reason == "comment_already_posted"
        assert page.evaluate("window.__mock")["submitClicks"] == 1


def test_missing_reply_target_refuses_before_typing(page, tmp_path, cfg_factory):
    page.goto(_url())
    post_url = page.url
    draft = _draft(post_url, reply_id="rep-missing", comment_id="999")
    cfg = _cfg(cfg_factory)
    with State(tmp_path / "state.db") as state:
        with pytest.raises(CommentError) as exc:
            post_reply(page, draft, _approval(draft), cfg, state, delay_ms=10)
        attempts = state.comment_attempts("rep-missing")
    assert exc.value.reason == "comment_target_not_found"
    mock = page.evaluate("window.__mock")
    assert mock["submitClicks"] == 0
    assert mock["insertTextCalls"] == 0
    assert attempts and attempts[-1]["status"] == "failed"


def test_compose_for_wrong_target_caught_by_readback(
    page, tmp_path, monkeypatch, cfg_factory
):
    page.goto(_url())
    post_url = page.url
    draft = _draft(post_url, reply_id="rep-wrong-target")
    cfg = _cfg(cfg_factory)
    seen: dict = {}
    _spy_close(monkeypatch, seen)
    original = comments_mod.select_reply_target
    monkeypatch.setattr(
        comments_mod,
        "select_reply_target",
        lambda tab, comment_id: original(tab, "101"),
    )
    with State(tmp_path / "state.db") as state:
        with pytest.raises(CommentError) as exc:
            post_reply(page, draft, _approval(draft), cfg, state, delay_ms=10)
        attempts = state.comment_attempts("rep-wrong-target")
    assert exc.value.reason == "comment_readback_mismatch"
    assert "reply_target_mismatch" in exc.value.detail
    assert page.is_closed()
    assert seen["mock"]["submitClicks"] == 0
    assert attempts and attempts[-1]["status"] == "failed"


def test_existing_comment_match_is_not_treated_as_posted(
    page, tmp_path, cfg_factory
):
    page.goto(_url(no_post="1"))
    post_url = page.url
    draft = _draft(
        post_url,
        text="좋은 정보 감사합니다!",
        reply_id="rep-existing",
        comment_id="100",
    )
    cfg = _cfg(cfg_factory)
    with State(tmp_path / "state.db") as state:
        record = post_reply(
            page, draft, _approval(draft), cfg, state, delay_ms=10, submit_timeout_ms=200
        )
        attempt = state.latest_comment_attempt("rep-existing")
    assert record["status"] == "unknown"
    assert record["posted_comment_id"] is None
    assert "comment_post_mismatch" in record["error"]
    assert attempt["status"] == "unknown"
    assert attempt["posted_comment_id"] is None
    mock = page.evaluate("window.__mock")
    assert mock["submitClicks"] == 1
    assert mock["posted"] == []


def test_verify_with_missing_or_wrong_posted_id(page, tmp_path):
    page.goto(_url())
    post_url = page.url
    draft = _draft(post_url, reply_id="rep-verify")
    receipts = tmp_path / "receipts"
    missing = verify_reply(page, post_url, draft, posted_comment_id=None, receipts_dir=receipts)
    assert missing.status == "unverified"
    assert missing.receipt_path and Path(missing.receipt_path).is_file()
    wrong = verify_reply(
        page, post_url, draft, posted_comment_id="999999", receipts_dir=receipts
    )
    assert wrong.status == "mismatch"
    assert wrong.receipt_path and Path(wrong.receipt_path).is_file()


def test_failure_after_submit_marks_unknown_and_no_retry(page, tmp_path, cfg_factory):
    page.goto(_url(fail_after_submit="1"))
    post_url = page.url
    draft = _draft(post_url, reply_id="rep-fail")
    cfg = _cfg(cfg_factory)
    with State(tmp_path / "state.db") as state:
        record = post_reply(
            page, draft, _approval(draft), cfg, state, delay_ms=10, submit_timeout_ms=300
        )
        assert record["status"] == "unknown"
        assert record["error"] and "comment_post_failed" in record["error"]
        mock = page.evaluate("window.__mock")
        assert mock["submitClicks"] == 1
        attempt = state.latest_comment_attempt("rep-fail")
        assert attempt["status"] == "unknown"

        with pytest.raises(CommentError) as exc:
            post_reply(page, draft, _approval(draft), cfg, state, delay_ms=10)
        assert exc.value.reason == "comment_outcome_unknown"
        assert page.evaluate("window.__mock")["submitClicks"] == 1


def test_login_required_refuses_before_submit(page, tmp_path, cfg_factory):
    page.goto(_url(login_required="1"))
    post_url = page.url
    draft = _draft(post_url, reply_id="rep-login")
    cfg = _cfg(cfg_factory)
    with State(tmp_path / "state.db") as state:
        with pytest.raises(CommentError) as exc:
            post_reply(page, draft, _approval(draft), cfg, state, delay_ms=10)
        attempts = state.comment_attempts("rep-login")
    assert exc.value.reason == "naver_login_required"
    assert page.evaluate("window.__mock")["submitClicks"] == 0
    assert attempts and attempts[-1]["status"] == "failed"


def test_collect_from_mock_page_and_import(page, tmp_path, cfg_factory):
    page.goto(_url())
    assert page.locator("li.u_cbox_comment").count() == 0
    items = collect_comments(page, page.url)
    assert page.locator("li.u_cbox_comment").count() > 0
    assert [item["comment_id"] for item in items] == ["100", "150", "101", "102"]
    assert items[0]["author"] == "독자A"
    assert items[0]["text"] == "질문입니다. 어떻게 하나요?"
    assert "이미 달린" not in items[0]["text"]
    assert page.evaluate("window.__mock.openClicks") == 1
    collect_comments(page, page.url)
    assert page.evaluate("window.__mock.openClicks") == 1
    cfg = _cfg(cfg_factory)
    with State(tmp_path / "state.db") as state:
        result = import_comments(state, items, cfg=cfg)
        assert result["imported"] == 3
        assert result["skipped"] == ["102"]
        assert state.get_comment("101", page.url)["topic_class"] == "praise"


class _FakeWork:
    def __init__(self, tab):
        self.page = tab
        self.closed = False

    def close(self):
        self.closed = True


def test_run_comment_post_posts_via_attached_mock_page(page, tmp_path, monkeypatch, cfg_factory):
    page.goto(_url())
    post_url = page.url
    draft = _draft(post_url, reply_id="rep-run")
    cfg = _cfg(cfg_factory)
    work = _FakeWork(page)
    called = {"attach": 0}

    def fake_attach(endpoint):
        called["attach"] += 1
        return work

    monkeypatch.setattr("naver_blog_automation.browser.attach", fake_attach)
    with State(tmp_path / "state.db") as state:
        record = run_comment_post(
            cfg, state, draft, _approval(draft), mode="post", delay_ms=10
        )
        attempt = state.latest_comment_attempt("rep-run")
    assert called["attach"] == 1
    assert work.closed is True
    assert record["status"] == "posted"
    assert record["posted_comment_id"] == "9001"
    assert attempt["status"] == "posted"
    assert attempt["posted_comment_id"] == "9001"
    assert page.evaluate("window.__mock")["submitClicks"] == 1


def test_run_comment_post_rehearse(browser, tmp_path, monkeypatch, cfg_factory):
    tab = browser.new_page()
    try:
        tab.goto(_url())
        post_url = tab.url
        draft = _draft(post_url, reply_id="rep-run-rehearse")
        cfg = _cfg(cfg_factory)
        work = _FakeWork(tab)

        monkeypatch.setattr(
            "naver_blog_automation.browser.attach", lambda endpoint: work
        )
        with State(tmp_path / "state.db") as state:
            record = run_comment_post(cfg, state, draft, None, mode="rehearse", delay_ms=10)
            assert state.count("comment_attempts") == 0
        assert work.closed is True
        assert record["status"] == "rehearsed"
        assert record["receipt_json"] and Path(record["receipt_json"]).is_file()
        assert record["receipt_png"] and Path(record["receipt_png"]).is_file()
        assert tab.is_closed()
    finally:
        try:
            if not tab.is_closed():
                tab.close()
        except Exception:
            pass


def test_empty_post_opens_write_button_not_decoy(page):
    page.goto(_url(empty="1"))
    assert page.locator("li.u_cbox_comment").count() == 0
    items = collect_comments(page, page.url)
    assert items == []
    assert page.locator("li.u_cbox_comment").count() == 0
    assert page.locator(".u_cbox_write_wrap").first.is_visible()
    mock = page.evaluate("window.__mock")
    assert mock["writeClicks"] == 1
    assert mock["decoyClicks"] == 0
    collect_comments(page, page.url)
    assert page.evaluate("window.__mock.writeClicks") == 1
    assert page.evaluate("window.__mock.decoyClicks") == 0


def test_compose_ignores_guide_overlay(page):
    page.goto(_url())
    select_reply_target(page, "100")
    compose_reply(page, "감사합니다.", delay_ms=10)
    observed = comment_readback(page)
    assert observed["box_text"] == "감사합니다."
    assert observed["reply_to_comment_id"] == "100"
    mock = page.evaluate("window.__mock")
    assert mock["guideClicks"] == 0
    assert mock["fieldClicks"] == 0
    assert mock["submitClicks"] == 0


def test_verify_existing_parent_metadata(page, tmp_path):
    page.goto(_url())
    post_url = page.url
    nested = _draft(
        post_url,
        text="이미 달린 답글입니다.",
        reply_id="rep-nested",
        comment_id="100",
    )
    receipts = tmp_path / "receipts"
    matched = verify_reply(
        page, post_url, nested, posted_comment_id="150", receipts_dir=receipts
    )
    assert matched.status == "verified"
    assert matched.observed["entry"]["reply_to_comment_id"] == "100"

    top_level = _draft(
        post_url,
        text="좋은 정보 감사합니다!",
        reply_id="rep-top",
        comment_id="100",
    )
    missing_parent = verify_reply(
        page, post_url, top_level, posted_comment_id="101", receipts_dir=receipts / "top"
    )
    assert missing_parent.status == "mismatch"
    assert any(
        "reply_target_mismatch" in item and "observed=''" in item
        for item in missing_parent.observed["mismatches"]
    )


def test_wrong_parent_after_submit_is_unknown(page, tmp_path, cfg_factory):
    page.goto(_url(wrong_parent="101"))
    post_url = page.url
    draft = _draft(post_url, reply_id="rep-wrong-parent")
    cfg = _cfg(cfg_factory)
    with State(tmp_path / "state.db") as state:
        record = post_reply(
            page, draft, _approval(draft), cfg, state, delay_ms=10, submit_timeout_ms=400
        )
        assert record["status"] == "unknown"
        assert record["posted_comment_id"] is None
        assert "comment_post_mismatch" in record["error"]
        assert "reply_target_mismatch" in record["error"]
        assert "observed='101'" in record["error"]
        attempt = state.latest_comment_attempt("rep-wrong-parent")
        assert attempt["status"] == "unknown"
        assert attempt["posted_comment_id"] is None
        with pytest.raises(CommentError) as exc:
            post_reply(page, draft, _approval(draft), cfg, state, delay_ms=10)
        assert exc.value.reason == "comment_outcome_unknown"
    assert page.evaluate("window.__mock.submitClicks") == 1


def test_nested_reply_without_parent_metadata_still_posts(page, tmp_path, cfg_factory):
    page.goto(_url(omit_parent="1"))
    post_url = page.url
    draft = _draft(post_url, reply_id="rep-ancestor")
    cfg = _cfg(cfg_factory)
    with State(tmp_path / "state.db") as state:
        record = post_reply(
            page, draft, _approval(draft), cfg, state, delay_ms=10, submit_timeout_ms=1000
        )
        assert record["status"] == "posted"
        assert record["posted_comment_id"] == "9001"
        outcome = verify_reply(
            page,
            post_url,
            draft,
            posted_comment_id="9001",
            receipts_dir=tmp_path / "receipts",
        )
    assert outcome.status == "verified"
    assert outcome.observed["entry"]["reply_to_comment_id"] == "100"


def test_detached_reply_without_parent_is_unknown(page, tmp_path, cfg_factory):
    page.goto(_url(detach_parent="1"))
    post_url = page.url
    draft = _draft(post_url, reply_id="rep-detached")
    cfg = _cfg(cfg_factory)
    with State(tmp_path / "state.db") as state:
        record = post_reply(
            page, draft, _approval(draft), cfg, state, delay_ms=10, submit_timeout_ms=400
        )
    assert record["status"] == "unknown"
    assert record["posted_comment_id"] is None
    assert "reply_target_mismatch" in record["error"]
    assert "observed=''" in record["error"]


def _instant_bind(monkeypatch):
    monkeypatch.setattr(comments_mod, "_BIND_WAIT_MS", 0)
    monkeypatch.setattr(comments_mod, "_BIND_RETRY_PAUSE_MS", 0)


def test_late_bind_reply_textarea_appears_on_second_click(page, monkeypatch):
    _instant_bind(monkeypatch)
    page.goto(_url(late_bind="1"))
    select_reply_target(page, "100")
    assert comment_readback(page)["reply_to_comment_id"] == "100"
    mock = page.evaluate("window.__mock")
    assert mock["replyClicks"] == 2
    assert mock["submitClicks"] == 0


def test_never_bind_reply_refuses_after_second_click(page, monkeypatch):
    _instant_bind(monkeypatch)
    page.goto(_url(never_bind="1"))
    with pytest.raises(CommentError) as exc:
        select_reply_target(page, "100")
    assert exc.value.reason == "comment_target_not_found"
    assert exc.value.detail == "100:bind_failed:"
    mock = page.evaluate("window.__mock")
    assert mock["replyClicks"] == 2
    assert not mock["replyTarget"]
