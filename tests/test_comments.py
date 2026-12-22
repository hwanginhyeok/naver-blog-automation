from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest
from conftest import fake_chat_response

import naver_blog_automation.comments as comments_mod
from naver_blog_automation.cli import main
from naver_blog_automation.comments import (
    CommentError,
    approve_reply,
    check_comment_caps,
    classify_comment,
    comment_reply_digest,
    draft_replies,
    draft_reply,
    import_comments,
    is_polite_korean,
    post_reply,
    queue_reply,
    reject_reply,
    require_approved_reply,
    run_comment_post,
)
from naver_blog_automation.config import load_config
from naver_blog_automation.persona import extract_persona, strip_markup
from naver_blog_automation.state import RunLock, State

KST = ZoneInfo("Asia/Seoul")


def _comment(**overrides) -> dict:
    data = {
        "comment_id": "c-1",
        "post_url": "https://blog.naver.com/demo-blog/100",
        "author": "독자A",
        "text": "질문입니다. 어떻게 하나요?",
    }
    data.update(overrides)
    return data


def _sequence_transport(responses: list[str]) -> tuple[httpx.MockTransport, dict]:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        index = min(calls["n"], len(responses) - 1)
        calls["n"] += 1
        return fake_chat_response(responses[index])

    return httpx.MockTransport(handler), calls


def _draft_and_approval(
    text: str = "감사합니다. 도움이 되었어요.",
    reply_id: str = "rep-1",
    comment_id: str = "c-1",
    post_url: str = "https://blog.naver.com/demo-blog/100",
):
    digest = comment_reply_digest(comment_id, post_url, text)
    draft = {
        "reply_id": reply_id,
        "comment_id": comment_id,
        "post_url": post_url,
        "text": text,
        "digest": digest,
        "status": "approved",
    }
    approval = {"reply_id": reply_id, "digest": digest, "status": "approved"}
    return draft, approval


class _EmptyLocator:
    def count(self):
        return 0


class _LoginPage:
    def __init__(self, url: str = "https://nid.naver.com/login"):
        self.url = url

    def locator(self, selector):
        return _EmptyLocator()

    def wait_for_timeout(self, ms):
        pass

    def is_closed(self):
        return False


def test_classify_comment_categories():
    assert classify_comment("어떻게 신청하나요?") == "question"
    assert classify_comment("이거 가능한가요") == "question"
    assert classify_comment("정말 좋은 정보 감사합니다!") == "praise"
    assert classify_comment("무료 상담 https://spam.example.com") == "spam"
    assert classify_comment("010-1234-5678 로 연락 주세요") == "spam"
    assert classify_comment("광고 문의 합니다") == "spam"
    assert classify_comment("오늘 다녀왔습니다.") == "other"
    assert classify_comment("") == "other"


def test_polite_korean_validator():
    assert is_polite_korean("좋은 정보 감사합니다.") is True
    assert is_polite_korean("정말 좋아요") is True
    assert is_polite_korean("확인해 보세요!") is True
    assert is_polite_korean("감사합니다😊") is True
    assert is_polite_korean("정말 좋아") is False
    assert is_polite_korean("이 정책은 중요하다.") is False
    assert is_polite_korean("") is False


def test_strip_markup_shared_helper():
    assert strip_markup("**굵게** <i>기울임</i> `코드`") == "굵게 기울임 코드"
    assert strip_markup("[H2] 제목 [unknown_03]") == "제목"
    assert strip_markup("- 하나\n- 둘") == "하나 둘"


def test_import_comments_dedupe_spam_and_self_author(cfg_factory):
    cfg = cfg_factory(blog_id="demo-blog")
    with State(tmp_path_state(cfg)) as state:
        items = [
            _comment(comment_id="c-1"),
            _comment(comment_id="c-1"),
            _comment(comment_id="c-2", text="좋은 글 감사합니다!"),
            _comment(comment_id="c-3", text="무료 상담 https://spam.example.com"),
            _comment(comment_id="c-4", author="demo-blog", text="제 글 답글입니다."),
        ]
        result = import_comments(state, items, cfg=cfg)
        assert result["imported"] == 2
        assert result["duplicates"] == 1
        assert sorted(result["skipped"]) == ["c-3", "c-4"]
        assert state.get_comment("c-3")["status"] == "skipped"
        assert state.get_comment("c-3")["topic_class"] == "spam"
        assert state.get_comment("c-1")["topic_class"] == "question"
        assert state.get_comment("c-2")["topic_class"] == "praise"
        again = import_comments(state, [_comment(comment_id="c-1")], cfg=cfg)
        assert again == {"imported": 0, "duplicates": 1, "skipped": []}
        with pytest.raises(CommentError) as exc:
            import_comments(state, [{"comment_id": "x", "post_url": "u"}])
        assert exc.value.reason == "invalid_comment_item"


def tmp_path_state(cfg):
    return cfg.home / "state.db"


def test_draft_reply_good_with_mock_transport(cfg_factory, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    cfg = cfg_factory()
    transport, calls = _sequence_transport(["좋은 정보 감사합니다."])
    text = draft_reply(
        _comment(), "예시 게시글", cfg=cfg, transport=transport
    )
    assert text == "좋은 정보 감사합니다."
    assert calls["n"] == 1


def test_draft_reply_polite_retry_then_success(cfg_factory, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    cfg = cfg_factory()
    transport, calls = _sequence_transport(["정말 좋아", "좋은 정보 감사합니다."])
    text = draft_reply(_comment(), "예시", cfg=cfg, transport=transport)
    assert text == "좋은 정보 감사합니다."
    assert calls["n"] == 2


def test_draft_reply_persistent_banmal_raises(cfg_factory, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    cfg = cfg_factory()
    transport, calls = _sequence_transport(["정말 좋아"])
    with pytest.raises(CommentError) as exc:
        draft_reply(_comment(), "예시", cfg=cfg, transport=transport)
    assert exc.value.reason == "comment_polite_guard"
    assert calls["n"] == 4


def test_draft_reply_link_identity_and_empty_rejected(cfg_factory, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    cfg = cfg_factory()
    transport, _ = _sequence_transport(["여기를 보세요 https://example.com 입니다"])
    with pytest.raises(CommentError) as exc:
        draft_reply(_comment(), "예시", cfg=cfg, transport=transport)
    assert exc.value.reason == "comment_link_forbidden"

    persona = extract_persona([], name="guard", identity_terms=["secret-blog"])
    transport, _ = _sequence_transport(["secret-blog에서 왔어요."])
    with pytest.raises(CommentError) as exc:
        draft_reply(_comment(), "예시", persona=persona, cfg=cfg, transport=transport)
    assert exc.value.reason == "persona_identity_leak"

    transport, _ = _sequence_transport(["**__ `` "])
    with pytest.raises(CommentError) as exc:
        draft_reply(_comment(), "예시", cfg=cfg, transport=transport)
    assert exc.value.reason == "comment_empty"


def test_draft_reply_strips_markup_and_trims_length(cfg_factory):
    cfg = cfg_factory(comments={"require_polite": False, "max_length": 220})
    text = draft_reply(
        _comment(),
        "예시",
        cfg=cfg,
        llm=lambda messages: "**감사합니다!** <b>좋아요</b>\n- 하나\n- 둘",
    )
    assert text == "감사합니다! 좋아요 하나 둘"
    assert "**" not in text and "<b>" not in text and "- " not in text

    cfg_short = cfg_factory(comments={"require_polite": False, "max_length": 12})
    long_text = draft_reply(
        _comment(),
        "예시",
        cfg=cfg_short,
        llm=lambda messages: "정말 감사합니다 오늘도 좋은 하루 보내세요",
    )
    assert 0 < len(long_text) <= 12


def test_draft_reply_callable_llm_allowed_polite(cfg_factory):
    cfg = cfg_factory()
    text = draft_reply(_comment(), "예시", cfg=cfg, llm=lambda messages: "감사합니다.")
    assert text == "감사합니다."


def test_draft_replies_backlog_cap_and_queue(cfg_factory):
    cfg = cfg_factory(
        comments={"max_pending": 1, "require_polite": True, "max_length": 220}
    )
    with State(tmp_path_state(cfg)) as state:
        import_comments(
            state,
            [_comment(comment_id="c-1"), _comment(comment_id="c-2", text="좋아요 감사합니다!")],
            cfg=cfg,
        )
        results = draft_replies(state, cfg, ids=["c-1"], llm=lambda m: "감사합니다.")
        assert len(results) == 1
        assert results[0]["status"] == "pending"
        assert state.get_comment("c-1")["status"] == "drafted"
        assert len(state.list_comment_replies(status="pending")) == 1

        with pytest.raises(CommentError) as exc:
            draft_replies(state, cfg, ids=["c-2"], llm=lambda m: "감사합니다.")
        assert exc.value.reason == "comment_backlog_cap_reached"
        assert state.get_comment("c-2")["status"] == "new"

        with pytest.raises(CommentError) as exc:
            draft_replies(state, cfg, ids=None, llm=lambda m: "감사합니다.", dry_run=True)
        assert exc.value.reason == "comment_backlog_cap_reached"


def test_draft_replies_dry_run_does_not_write(cfg_factory):
    cfg = cfg_factory(comments={"max_pending": 5, "max_length": 220})
    with State(tmp_path_state(cfg)) as state:
        import_comments(state, [_comment(comment_id="c-1")], cfg=cfg)
        dry = draft_replies(
            state, cfg, ids=["c-1"], llm=lambda m: "감사합니다.", dry_run=True
        )
        assert len(dry) == 1
        assert dry[0]["status"] == "dry_run"
        assert dry[0]["text"] == "감사합니다."
        assert state.count("comment_replies") == 0
        assert state.get_comment("c-1")["status"] == "new"


def test_digest_approval_reject_and_require(cfg_factory):
    cfg = cfg_factory()
    with State(tmp_path_state(cfg)) as state:
        import_comments(state, [_comment()], cfg=cfg)
        with pytest.raises(CommentError) as exc:
            queue_reply(state, "missing", "감사합니다.")
        assert exc.value.reason == "comment_not_found"
        reply = queue_reply(state, "c-1", "감사합니다.")
        assert reply["status"] == "pending"
        assert reply["digest"] == comment_reply_digest(
            "c-1", "https://blog.naver.com/demo-blog/100", "감사합니다."
        )
        with pytest.raises(CommentError) as exc:
            approve_reply(state, reply["reply_id"], "wrong")
        assert exc.value.reason == "digest_mismatch"
        with pytest.raises(CommentError) as exc:
            require_approved_reply(state, reply["reply_id"])
        assert exc.value.reason == "not_approved"
        approved = approve_reply(state, reply["reply_id"], reply["digest"])
        assert approved["status"] == "approved"
        assert approved["decided_at"]
        assert require_approved_reply(state, reply["reply_id"])["digest"] == reply["digest"]
        rejected = reject_reply(state, reply["reply_id"], "not needed")
        assert rejected["status"] == "rejected"
        assert rejected["note"] == "not needed"
        with pytest.raises(CommentError) as exc:
            reject_reply(state, "missing", "x")
        assert exc.value.reason == "reply_not_found"


def _add_attempt(state: State, attempt_id: str, reply_id: str, status: str, stamp: str) -> None:
    state.create_comment_attempt(attempt_id, reply_id, "digest", started_at=stamp)
    state.finish_comment_attempt(
        attempt_id,
        status,
        finished_at=stamp if status in ("posted", "unknown") else None,
    )


def test_check_comment_caps_daily_kst_and_interval(cfg_factory):
    cfg = cfg_factory(
        comments={"max_per_day": 2, "min_interval_seconds": 0, "max_pending": 50}
    )
    with State(cfg.home / "daily.db") as state:
        _add_attempt(state, "a1", "r1", "posted", "2026-01-04T15:10:00+00:00")
        _add_attempt(state, "a2", "r2", "posted", "2026-01-04T14:50:00+00:00")
        now = datetime(2026, 1, 5, 0, 30, tzinfo=KST)
        check_comment_caps(state, cfg, now=now)
        _add_attempt(state, "a3", "r3", "posted", "2026-01-04T15:20:00+00:00")
        with pytest.raises(CommentError) as exc:
            check_comment_caps(state, cfg, now=now)
        assert exc.value.reason == "comment_daily_cap_reached"

    cfg_interval = cfg_factory(
        comments={"max_per_day": 10, "min_interval_seconds": 300, "max_pending": 50}
    )
    with State(cfg.home / "interval.db") as state:
        _add_attempt(state, "a1", "r1", "posted", "2026-01-05T01:00:00+09:00")
        with pytest.raises(CommentError) as exc:
            check_comment_caps(
                state, cfg_interval, now=datetime(2026, 1, 5, 1, 2, tzinfo=KST)
            )
        assert exc.value.reason == "comment_interval_not_elapsed"
        check_comment_caps(
            state, cfg_interval, now=datetime(2026, 1, 5, 1, 6, tzinfo=KST)
        )


def test_unknown_attempts_count_toward_caps_and_interval(cfg_factory):
    cfg = cfg_factory(
        comments={"max_per_day": 2, "min_interval_seconds": 0, "max_pending": 50}
    )
    with State(cfg.home / "unknown-daily.db") as state:
        _add_attempt(state, "a1", "r1", "posted", "2026-01-04T15:10:00+00:00")
        _add_attempt(state, "a2", "r2", "unknown", "2026-01-04T15:20:00+00:00")
        with pytest.raises(CommentError) as exc:
            check_comment_caps(state, cfg, now=datetime(2026, 1, 5, 0, 30, tzinfo=KST))
        assert exc.value.reason == "comment_daily_cap_reached"

    cfg_interval = cfg_factory(
        comments={"max_per_day": 10, "min_interval_seconds": 300, "max_pending": 50}
    )
    with State(cfg.home / "unknown-interval.db") as state:
        state.create_comment_attempt(
            "a1",
            "r1",
            "digest",
            status="unknown",
            started_at="2026-01-05T01:00:00+09:00",
        )
        with pytest.raises(CommentError) as exc:
            check_comment_caps(
                state, cfg_interval, now=datetime(2026, 1, 5, 1, 2, tzinfo=KST)
            )
        assert exc.value.reason == "comment_interval_not_elapsed"


def test_check_comment_caps_pending_backlog(cfg_factory):
    cfg = cfg_factory(
        comments={"max_per_day": 10, "min_interval_seconds": 0, "max_pending": 1}
    )
    with State(tmp_path_state(cfg)) as state:
        import_comments(state, [_comment()], cfg=cfg)
        queue_reply(state, "c-1", "감사합니다.")
        with pytest.raises(CommentError) as exc:
            check_comment_caps(state, cfg, now=datetime(2030, 1, 1, tzinfo=KST))
        assert exc.value.reason == "comment_backlog_cap_reached"


def test_once_only_attempt_guards_and_failed_retry(cfg_factory):
    cfg = cfg_factory(comments={"max_per_day": 10, "min_interval_seconds": 0})
    with State(tmp_path_state(cfg)) as state:
        page = _LoginPage()

        draft, approval = _draft_and_approval(comment_id="c-posted")
        state.create_comment_attempt(
            "a1",
            "rep-1",
            draft["digest"],
            post_url=draft["post_url"],
            comment_id=draft["comment_id"],
        )
        state.finish_comment_attempt("a1", "posted", target_url=draft["post_url"])
        with pytest.raises(CommentError) as exc:
            post_reply(page, draft, approval, cfg, state)
        assert exc.value.reason == "comment_already_posted"

        draft2, approval2 = _draft_and_approval(
            reply_id="rep-2", comment_id="c-unknown"
        )
        state.create_comment_attempt(
            "a2",
            "rep-2",
            draft2["digest"],
            post_url=draft2["post_url"],
            comment_id=draft2["comment_id"],
        )
        state.finish_comment_attempt("a2", "unknown", error="boom")
        with pytest.raises(CommentError) as exc:
            post_reply(page, draft2, approval2, cfg, state)
        assert exc.value.reason == "comment_outcome_unknown"

        draft3, approval3 = _draft_and_approval(
            reply_id="rep-3", comment_id="c-started"
        )
        state.create_comment_attempt(
            "a3",
            "rep-3",
            draft3["digest"],
            post_url=draft3["post_url"],
            comment_id=draft3["comment_id"],
        )
        with pytest.raises(CommentError) as exc:
            post_reply(page, draft3, approval3, cfg, state)
        assert exc.value.reason == "comment_in_progress"

        draft4, approval4 = _draft_and_approval(
            reply_id="rep-4", comment_id="c-failed"
        )
        state.create_comment_attempt(
            "a4",
            "rep-4",
            draft4["digest"],
            post_url=draft4["post_url"],
            comment_id=draft4["comment_id"],
        )
        state.finish_comment_attempt("a4", "failed", error="pre-click failure")
        with pytest.raises(CommentError) as exc:
            post_reply(page, draft4, approval4, cfg, state)
        assert exc.value.reason == "naver_login_required"
        attempts = state.comment_attempts("rep-4")
        assert len(attempts) == 2
        assert attempts[-1]["status"] == "failed"


def test_blocking_guard_is_per_target_comment_and_redraft_cannot_bypass(cfg_factory):
    cfg = cfg_factory(comments={"max_per_day": 10, "min_interval_seconds": 0})
    with State(tmp_path_state(cfg)) as state:
        import_comments(
            state,
            [
                _comment(comment_id="c-x"),
                _comment(comment_id="c-y", text="좋은 글 감사합니다!"),
            ],
            cfg=cfg,
        )
        post_url = "https://blog.naver.com/demo-blog/100"
        state.create_comment_attempt(
            "a-x",
            "rep-old",
            "digest-old",
            post_url=post_url,
            comment_id="c-x",
            started_at="2026-01-05T00:00:00+00:00",
        )
        state.finish_comment_attempt("a-x", "unknown", error="boom")

        new_draft, new_approval = _draft_and_approval(
            text="다른 답글입니다.", reply_id="rep-new", comment_id="c-x"
        )
        with pytest.raises(CommentError) as exc:
            queue_reply(state, "c-x", "다른 답글입니다.", post_url=post_url)
        assert exc.value.reason == "comment_outcome_unknown"
        with pytest.raises(CommentError) as exc:
            draft_replies(
                state, cfg, ids=["c-x"], llm=lambda messages: "감사합니다."
            )
        assert exc.value.reason == "comment_outcome_unknown"
        with pytest.raises(CommentError) as exc:
            post_reply(_LoginPage(), new_draft, new_approval, cfg, state)
        assert exc.value.reason == "comment_outcome_unknown"

        other_draft, other_approval = _draft_and_approval(
            reply_id="rep-y", comment_id="c-y"
        )
        with pytest.raises(CommentError) as exc:
            post_reply(_LoginPage(), other_draft, other_approval, cfg, state)
        assert exc.value.reason == "naver_login_required"

        posted_draft, _posted_approval = _draft_and_approval(
            text="성공 답글입니다.",
            reply_id="rep-posted",
            comment_id="c-y",
            post_url="https://blog.naver.com/demo-blog/101",
        )
        state.create_comment_attempt(
            "a-y",
            "rep-posted",
            posted_draft["digest"],
            post_url=posted_draft["post_url"],
            comment_id="c-y",
        )
        state.finish_comment_attempt("a-y", "posted")
        revised_draft, revised_approval = _draft_and_approval(
            text="수정 답글입니다.",
            reply_id="rep-y-revised",
            comment_id="c-y",
            post_url="https://blog.naver.com/demo-blog/101",
        )
        with pytest.raises(CommentError) as exc:
            post_reply(_LoginPage(), revised_draft, revised_approval, cfg, state)
        assert exc.value.reason == "comment_already_posted"


def test_composite_comment_identity_and_no_cross_post_join_leakage(cfg_factory):
    cfg = cfg_factory()
    url_a = "https://blog.naver.com/demo-blog/100"
    url_b = "https://blog.naver.com/demo-blog/200"
    with State(tmp_path_state(cfg)) as state:
        result = import_comments(
            state,
            [
                _comment(
                    comment_id="c-1",
                    post_url=url_a,
                    text="첫 글 질문입니다. 어떻게 하나요?",
                ),
                _comment(
                    comment_id="c-1",
                    post_url=url_b,
                    text="둘째 글 질문입니다. 어떻게 하나요?",
                ),
            ],
            cfg=cfg,
        )
        assert result["imported"] == 2
        assert result["duplicates"] == 0
        assert state.count("comments") == 2
        assert state.get_comment("c-1", url_a)["text"].startswith("첫 글")
        assert state.get_comment("c-1", url_b)["text"].startswith("둘째 글")

        state.set_comment_status("c-1", "drafted", url_a)
        assert state.get_comment("c-1", url_a)["status"] == "drafted"
        assert state.get_comment("c-1", url_b)["status"] == "new"

        reply_a = queue_reply(state, "c-1", "첫 답글입니다.", post_url=url_a)
        reply_b = queue_reply(state, "c-1", "둘째 답글입니다.", post_url=url_b)
        assert reply_a["reply_id"] != reply_b["reply_id"]
        assert reply_a["digest"] != reply_b["digest"]
        assert reply_a["post_url"] == url_a
        assert reply_b["post_url"] == url_b

        detail_a = state.get_comment_reply_detail(reply_a["reply_id"])
        detail_b = state.get_comment_reply_detail(reply_b["reply_id"])
        assert detail_a["post_url"] == url_a
        assert detail_a["comment_text"].startswith("첫 글")
        assert detail_b["post_url"] == url_b
        assert detail_b["comment_text"].startswith("둘째 글")

        approved_a = approve_reply(state, reply_a["reply_id"], reply_a["digest"])
        approved_b = approve_reply(state, reply_b["reply_id"], reply_b["digest"])
        assert approved_a["post_url"] == url_a
        assert approved_b["post_url"] == url_b
        assert approved_a["digest"] == comment_reply_digest(
            "c-1", url_a, "첫 답글입니다."
        )
        assert approved_b["digest"] == comment_reply_digest(
            "c-1", url_b, "둘째 답글입니다."
        )


def test_post_reply_requires_approved_digest(cfg_factory):
    cfg = cfg_factory()
    with State(tmp_path_state(cfg)) as state:
        draft, approval = _draft_and_approval()
        page = _LoginPage()
        with pytest.raises(CommentError) as exc:
            post_reply(page, draft, None, cfg, state)
        assert exc.value.reason == "not_approved"
        with pytest.raises(CommentError) as exc:
            post_reply(page, draft, {**approval, "digest": "bad"}, cfg, state)
        assert exc.value.reason == "digest_mismatch"
        with pytest.raises(CommentError) as exc:
            post_reply(page, draft, {**approval, "status": "pending"}, cfg, state)
        assert exc.value.reason == "not_approved"


def test_run_comment_post_lock_busy_no_browser(cfg_factory, monkeypatch):
    cfg = cfg_factory(comments={"max_per_day": 10, "min_interval_seconds": 0})
    with State(tmp_path_state(cfg)) as state:
        draft, approval = _draft_and_approval()

        def fail_attach(endpoint):
            raise AssertionError("browser must not be attached when lock is busy")

        monkeypatch.setattr("naver_blog_automation.browser.attach", fail_attach)
        with RunLock(cfg.home / "comments.lock"), pytest.raises(CommentError) as exc:
            run_comment_post(cfg, state, draft, approval, mode="post")
        assert exc.value.reason == "comment_lock_busy"


def test_comments_cli_smoke(temp_home, capsys):
    assert main(["init"]) == 0
    capsys.readouterr()
    comments_file = temp_home / "comments.json"
    comments_file.write_text(
        json.dumps(
            [
                _comment(comment_id="c-1"),
                _comment(comment_id="c-2", text="좋은 정보 감사합니다!"),
                _comment(comment_id="c-3", text="무료 상담 https://spam.example.com"),
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert main(["comments", "import", str(comments_file)]) == 0
    out = capsys.readouterr().out
    assert "imported=2" in out
    assert "skipped=1" in out
    assert main(["comments", "list"]) == 0
    assert "c-1" in capsys.readouterr().out
    assert main(["comments", "list", "--status", "skipped"]) == 0
    assert "c-3" in capsys.readouterr().out
    assert main(["comments", "draft", "--all", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would draft comment=c-1" in out
    assert "would draft comment=c-2" in out
    assert "c-3" not in out

    assert main(["comments", "collect", "--post-url", "https://blog.naver.com/demo-blog/100",
                 "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "dry-run" in out
    assert "no browser opened" in out

    cfg = load_config()
    with State(cfg.state_path) as state:
        reply = queue_reply(state, "c-1", "감사합니다. 좋은 정보였어요.")
    reply_id = reply["reply_id"]
    digest = reply["digest"]

    assert main(["comments", "show", reply_id]) == 0
    assert "감사합니다." in capsys.readouterr().out
    assert main(["comments", "approve", reply_id, "--digest", "wrong"]) == 1
    assert "digest_mismatch" in capsys.readouterr().err
    assert main(["comments", "post", reply_id, "--dry-run"]) == 1
    assert "not_approved" in capsys.readouterr().err
    assert main(["comments", "approve", reply_id, "--digest", digest]) == 0
    assert "approved" in capsys.readouterr().out
    assert main(["comments", "post", reply_id, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "dry-run" in out
    assert "no changes made" in out
    assert main(["comments", "verify", reply_id]) == 1
    assert "no_comment_attempt" in capsys.readouterr().err
    assert main(["comments", "stats"]) == 0
    out = capsys.readouterr().out
    assert "comments: 3" in out
    assert "replies: 1" in out
    assert main(["comments", "reject", reply_id, "--note", "skip"]) == 0
    assert "rejected" in capsys.readouterr().out


class _AttrNode:
    def __init__(self, attrs: dict):
        self.attrs = attrs

    def get_attribute(self, name):
        return self.attrs.get(name)


class _CountLocator:
    def __init__(self, count: int):
        self._count = count

    def count(self):
        return self._count


class _Frame:
    def __init__(self, url: str, probe: int = 0):
        self.url = url
        self.probe = probe

    def locator(self, selector):
        return _CountLocator(self.probe)


class _ScopePage:
    def __init__(self, url: str, frames: list):
        self.url = url
        self.frames = frames
        self.waits = 0

    def locator(self, selector):
        return _CountLocator(0)

    def wait_for_timeout(self, ms):
        self.waits += 1


class _OpenNode:
    def __init__(self, scope, kind: str, *, text: str = "", opens: bool = True):
        self.scope = scope
        self.kind = kind
        self.text = text
        self.opens = opens

    def click(self, timeout=None):
        if self.scope.fail_click:
            raise RuntimeError("offscreen")
        self._mark()

    def evaluate(self, script):
        self._mark()

    def _mark(self):
        if self.kind == "open":
            self.scope.clicked_labels.append(self.text)
        self.scope.clicks += 1
        if self.opens:
            self.scope.opened = True

    def is_visible(self):
        if self.kind == "open":
            return True
        return bool(self.scope.opened)

    def inner_text(self):
        return self.text

    def text_content(self):
        return self.text


class _OpenLocator:
    def __init__(self, scope, kind: str):
        self.scope = scope
        self.kind = kind

    def count(self):
        opened = self.scope.opened
        if self.kind == "open":
            return 0 if self.scope.no_opener else len(self.scope.buttons)
        if self.kind == "item":
            if self.scope.surface == "wrap":
                return 0
            return 1 if opened else 0
        if self.kind == "wrap":
            return 1 if opened else 0
        if self.kind == "container":
            if self.scope.hidden_container or opened:
                return 1
            return 0
        if self.kind == "main":
            return 1 if opened and self.scope.surface == "wrap" else 0
        return 0

    def nth(self, index: int):
        if self.kind == "open":
            button = self.scope.buttons[index]
            return _OpenNode(
                self.scope,
                "open",
                text=button["text"],
                opens=bool(button.get("opens", True)),
            )
        return _OpenNode(self.scope, self.kind)

    @property
    def first(self):
        return self.nth(0)


class _OpenScope:
    def __init__(
        self,
        *,
        fail_click: bool = False,
        opened: bool = False,
        no_opener: bool = False,
        buttons: list | None = None,
        hidden_container: bool = False,
        surface: str = "items",
    ):
        self.fail_click = fail_click
        self.opened = opened
        self.no_opener = no_opener
        self.buttons = buttons if buttons is not None else [{"text": "댓글", "opens": True}]
        self.hidden_container = hidden_container
        self.surface = surface
        self.clicks = 0
        self.waits = 0
        self.clicked_labels: list[str] = []

    def locator(self, selector):
        if "btn_comment" in selector:
            return _OpenLocator(self, "open")
        if "write_wrap" in selector:
            return _OpenLocator(self, "wrap")
        if "u_cbox_comment" in selector:
            return _OpenLocator(self, "item")
        if "naverComment" in selector:
            return _OpenLocator(self, "container")
        if "__write_textarea" in selector:
            return _OpenLocator(self, "main")
        return _OpenLocator(self, "other")

    def wait_for_timeout(self, ms):
        self.waits += 1


class _OverlayField:
    def __init__(self):
        self.pointer_clicks = 0
        self.fills = 0
        self.focuses = 0
        self.evals: list[str] = []

    def click(self, timeout=None):
        self.pointer_clicks += 1
        raise RuntimeError("guide overlay")

    def fill(self, value):
        self.fills += 1
        raise RuntimeError("guide overlay")

    def focus(self, timeout=None):
        self.focuses += 1

    def evaluate(self, script):
        self.evals.append(script)


class _TypePage:
    def __init__(self):
        self.keyboard = self
        self.texts: list[str] = []

    def insert_text(self, text):
        self.texts.append(text)

    def wait_for_timeout(self, ms):
        return None


def test_comment_id_from_class_then_data_info():
    from_class = _AttrNode({"class": "u_cbox_comment __comment_100"})
    assert comments_mod._comment_id_from_node(from_class) == "100"
    from_info = _AttrNode({"class": "u_cbox_comment", "data-info": "commentNo:'42'"})
    assert comments_mod._comment_id_from_node(from_info) == "42"
    longer = _AttrNode({"class": "u_cbox_comment __comment_1001"})
    assert comments_mod._comment_id_from_node(longer) == "1001"
    both = _AttrNode(
        {"class": "", "data-info": "parentCommentNo:'100',commentNo:'9001'"}
    )
    assert comments_mod._comment_id_from_node(both) == "9001"
    assert comments_mod._parent_comment_id(both, "9001") == "100"


def test_post_scope_uses_nested_postview_frame():
    frame = _Frame(
        "https://blog.naver.com/PostView.naver?blogId=your-naver-blog-id&logNo=1"
    )
    page = _ScopePage("https://blog.naver.com/your-naver-blog-id/1", [frame])
    assert comments_mod._post_scope(page) is frame
    assert page.waits == 0


def test_post_scope_matches_frame_by_cbox_probe():
    frame = _Frame("https://example.com/frame", probe=1)
    page = _ScopePage("https://blog.naver.com/your-naver-blog-id/1", [frame])
    assert comments_mod._post_scope(page) is frame


def test_post_scope_plain_page_skips_wait():
    page = _ScopePage("file:///mock_comment.html", [])
    assert comments_mod._post_scope(page) is page
    assert page.waits == 0


def test_post_scope_shell_falls_back_when_no_postview_frame(monkeypatch):
    monkeypatch.setattr(comments_mod, "_SCOPE_WAIT_MS", 0)
    page = _ScopePage(
        "https://blog.naver.com/your-naver-blog-id/1",
        [_Frame("https://example.com/ad")],
    )
    assert comments_mod._post_scope(page) is page


def test_open_comments_hidden_then_visible_once():
    scope = _OpenScope()
    comments_mod._open_comments(scope)
    assert scope.opened is True
    assert scope.clicks == 1
    comments_mod._open_comments(scope)
    assert scope.clicks == 1


def test_open_comments_already_visible_does_not_click():
    scope = _OpenScope(opened=True)
    comments_mod._open_comments(scope)
    assert scope.clicks == 0


def test_open_comments_js_click_when_offscreen():
    scope = _OpenScope(fail_click=True)
    comments_mod._open_comments(scope)
    assert scope.opened is True
    assert scope.clicks == 1
    assert scope.clicked_labels == ["댓글"]


def test_open_comments_prefers_write_label_on_empty_post():
    scope = _OpenScope(
        surface="wrap",
        buttons=[
            {"text": "첫 댓글을 남겨보세요", "opens": False},
            {"text": "댓글 쓰기", "opens": True},
        ],
    )
    comments_mod._open_comments(scope)
    assert scope.opened is True
    assert scope.clicked_labels == ["댓글 쓰기"]


def test_open_comments_falls_back_when_preferred_button_stays_closed(monkeypatch):
    monkeypatch.setattr(comments_mod, "_OPEN_ATTEMPT_MS", 0)
    scope = _OpenScope(
        surface="wrap",
        buttons=[
            {"text": "댓글 쓰기", "opens": False},
            {"text": "댓글", "opens": True},
        ],
    )
    comments_mod._open_comments(scope)
    assert scope.clicked_labels == ["댓글 쓰기", "댓글"]
    assert scope.opened is True


def test_open_comments_hidden_container_still_clicks():
    scope = _OpenScope(hidden_container=True)
    comments_mod._open_comments(scope)
    assert scope.clicks == 1
    assert scope.opened is True


def test_open_comments_visible_write_wrap_does_not_click():
    scope = _OpenScope(opened=True, surface="wrap")
    comments_mod._open_comments(scope)
    assert scope.clicks == 0


def test_type_into_focuses_and_never_pointer_clicks():
    page = _TypePage()
    field = _OverlayField()
    comments_mod._type_into(page, field, "감사합니다.", delay_ms=0)
    assert field.focuses == 2
    assert field.pointer_clicks == 0
    assert field.fills == 0
    assert page.texts == ["감사합니다."]
    assert any("textContent" in script for script in field.evals)


def test_focus_field_uses_js_when_locator_focus_fails():
    field = _OverlayField()

    def broken(timeout=None):
        raise RuntimeError("overlay")

    field.focus = broken
    comments_mod._focus_field(field)
    assert field.pointer_clicks == 0
    assert field.evals == ["el => el.focus()"]


def test_element_click_is_one_js_click():
    node = _OverlayField()
    comments_mod._element_click(node)
    assert node.pointer_clicks == 0
    assert node.fills == 0
    assert node.evals == ["e=>e.click()"]


class _TextNode:
    def __init__(self, text: str):
        self._text = text

    def inner_text(self):
        return self._text


class _OneLocator:
    def __init__(self, node):
        self._node = node

    def count(self):
        return 0 if self._node is None else 1

    @property
    def first(self):
        return self._node


class _CommentNode:
    def __init__(self, attrs: dict, *, author: str, text: str, ancestor: str = ""):
        self.attrs = attrs
        self.author = author
        self.text = text
        self.ancestor = ancestor

    def get_attribute(self, name):
        return self.attrs.get(name)

    def evaluate(self, script):
        return self.ancestor

    def locator(self, selector):
        if "u_cbox_comment_box" in selector:
            return _OneLocator(self)
        if "u_cbox_contents" in selector:
            return _OneLocator(_TextNode(self.text))
        if "u_cbox_name" in selector:
            return _OneLocator(_TextNode(self.author))
        return _OneLocator(None)


class _NodeList:
    def __init__(self, nodes):
        self.nodes = nodes

    def count(self):
        return len(self.nodes)

    def nth(self, index):
        return self.nodes[index]


class _EntryPage:
    def __init__(self, nodes):
        self.nodes = nodes
        self.waits = 0

    def locator(self, selector):
        if "u_cbox_comment" in selector and "comment_box" not in selector:
            return _NodeList(self.nodes)
        return _NodeList([])

    def wait_for_timeout(self, ms):
        self.waits += 1


def _reply_node(info: str, *, ancestor: str = "", comment_id: str = "9001", text: str = "감사합니다."):
    return _CommentNode(
        {"class": f"u_cbox_comment __comment_{comment_id}", "data-info": info},
        author="나",
        text=text,
        ancestor=ancestor,
    )


def _parent_draft(comment_id: str = "100", text: str = "감사합니다.") -> dict:
    return {
        "reply_id": "rep-parent",
        "comment_id": comment_id,
        "post_url": "https://blog.naver.com/your-naver-blog-id/1",
        "text": text,
        "digest": "x",
        "status": "approved",
    }


def test_page_comments_reads_parent_metadata_then_ancestor():
    meta = _reply_node("commentNo:'9001',parentCommentNo:'100'")
    entries = comments_mod._page_comments(_EntryPage([meta]))
    assert entries[0]["comment_id"] == "9001"
    assert entries[0]["reply_to_comment_id"] == "100"

    nested = _reply_node(
        "commentNo:'150'",
        comment_id="150",
        text="이미 달린 답글입니다.",
        ancestor="u_cbox_comment __comment_100\ncommentNo:'100'",
    )
    entries = comments_mod._page_comments(_EntryPage([nested]))
    assert entries[0]["reply_to_comment_id"] == "100"

    same = _reply_node(
        "commentNo:'9001',parentCommentNo:'9001'",
        ancestor="u_cbox_comment __comment_100\ncommentNo:'100'",
    )
    entries = comments_mod._page_comments(_EntryPage([same]))
    assert entries[0]["reply_to_comment_id"] == "100"

    top = _reply_node("commentNo:'101'", comment_id="101", text="좋은 정보 감사합니다!")
    entries = comments_mod._page_comments(_EntryPage([top]))
    assert entries[0]["reply_to_comment_id"] == ""


def test_wait_for_posted_comment_requires_parent():
    page = _EntryPage([_reply_node("commentNo:'9001',parentCommentNo:'100'")])
    found = comments_mod._wait_for_posted_comment(
        page, "감사합니다.", set(), reply_to="100", timeout_ms=0
    )
    assert found == "9001"
    assert page.waits == 0

    nested = _EntryPage(
        [
            _reply_node(
                "commentNo:'9001'",
                ancestor="u_cbox_comment __comment_100\ncommentNo:'100'",
            )
        ]
    )
    found = comments_mod._wait_for_posted_comment(
        nested, "감사합니다.", set(), reply_to="100", timeout_ms=0
    )
    assert found == "9001"


def test_wait_for_posted_comment_rejects_wrong_or_missing_parent():
    wrong = _EntryPage([_reply_node("commentNo:'9001',parentCommentNo:'101'")])
    with pytest.raises(CommentError) as exc:
        comments_mod._wait_for_posted_comment(
            wrong, "감사합니다.", set(), reply_to="100", timeout_ms=0
        )
    assert exc.value.reason == "comment_post_mismatch"
    assert "reply_target_mismatch" in exc.value.detail
    assert "observed='101'" in exc.value.detail
    assert wrong.waits == 0

    missing = _EntryPage([_reply_node("commentNo:'9001'")])
    with pytest.raises(CommentError) as exc:
        comments_mod._wait_for_posted_comment(
            missing, "감사합니다.", set(), reply_to="100", timeout_ms=0
        )
    assert exc.value.reason == "comment_post_mismatch"
    assert "observed=''" in exc.value.detail

    untouched = _EntryPage(
        [
            _reply_node("commentNo:'101'", comment_id="101", text="감사합니다."),
            _reply_node("commentNo:'9001',parentCommentNo:'101'"),
        ]
    )
    with pytest.raises(CommentError) as exc:
        comments_mod._wait_for_posted_comment(
            untouched, "감사합니다.", {"101"}, reply_to="100", timeout_ms=0
        )
    assert "reply_target_mismatch" in exc.value.detail
    assert exc.value.detail != "existing_only"


def test_wait_for_posted_comment_without_target_accepts_new_text():
    page = _EntryPage([_reply_node("commentNo:'9001'")])
    found = comments_mod._wait_for_posted_comment(
        page, "감사합니다.", set(), reply_to=None, timeout_ms=0
    )
    assert found == "9001"


def test_verify_reply_checks_parent(monkeypatch, tmp_path):
    def entries(parent: str):
        return [
            {
                "comment_id": "9001",
                "text": "감사합니다.",
                "normalized_text": "감사합니다.",
                "author": "나",
                "reply_to_comment_id": parent,
            }
        ]

    monkeypatch.setattr(comments_mod, "_page_comments", lambda driver: entries("100"))
    ok = comments_mod.verify_reply(
        object(),
        "https://blog.naver.com/your-naver-blog-id/1",
        _parent_draft(),
        posted_comment_id="9001",
        receipts_dir=tmp_path / "ok",
    )
    assert ok.status == "verified"

    monkeypatch.setattr(comments_mod, "_page_comments", lambda driver: entries("101"))
    wrong = comments_mod.verify_reply(
        object(),
        "https://blog.naver.com/your-naver-blog-id/1",
        _parent_draft(),
        posted_comment_id="9001",
        receipts_dir=tmp_path / "wrong",
    )
    assert wrong.status == "mismatch"
    assert any("observed='101'" in item for item in wrong.observed["mismatches"])

    monkeypatch.setattr(comments_mod, "_page_comments", lambda driver: entries(""))
    missing = comments_mod.verify_reply(
        object(),
        "https://blog.naver.com/your-naver-blog-id/1",
        _parent_draft(),
        posted_comment_id="9001",
        receipts_dir=tmp_path / "missing",
    )
    assert missing.status == "mismatch"
    assert any("observed=''" in item for item in missing.observed["mismatches"])


class _SubmitButton:
    def count(self):
        return 1

    def evaluate(self, script):
        return None

    @property
    def first(self):
        return self


class _SubmitWrap:
    def locator(self, selector):
        return _SubmitButton()


def test_parent_mismatch_after_submit_stays_unknown(cfg_factory, tmp_path, monkeypatch):
    text = "감사합니다."
    comment_id = "100"
    post_url = "https://blog.naver.com/your-naver-blog-id/1"
    digest = comment_reply_digest(comment_id, post_url, text)
    draft = {
        "reply_id": "rep-parent-unknown",
        "comment_id": comment_id,
        "post_url": post_url,
        "text": text,
        "digest": digest,
        "status": "approved",
    }
    approval = {"reply_id": draft["reply_id"], "digest": digest, "status": "approved"}
    calls = {"n": 0}

    def comments(page):
        calls["n"] += 1
        if calls["n"] == 1:
            return []
        return [
            {
                "comment_id": "9001",
                "text": text,
                "normalized_text": text,
                "author": "나",
                "reply_to_comment_id": "101",
            }
        ]

    monkeypatch.setattr(comments_mod, "login_state", lambda page: "logged_in")
    monkeypatch.setattr(comments_mod, "select_reply_target", lambda page, cid: None)
    monkeypatch.setattr(comments_mod, "compose_reply", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        comments_mod,
        "comment_readback",
        lambda page: {
            "box_text": text,
            "reply_to_comment_id": comment_id,
            "posted_texts": [],
        },
    )
    monkeypatch.setattr(comments_mod, "_page_comments", comments)
    monkeypatch.setattr(comments_mod, "_reply_wrap", lambda scope, cid: _SubmitWrap())
    cfg = cfg_factory()
    page = _EntryPage([])
    with State(tmp_path / "state.db") as state:
        record = comments_mod.post_reply(
            page, draft, approval, cfg, state, delay_ms=0, submit_timeout_ms=0
        )
        assert record["status"] == "unknown"
        assert record["posted_comment_id"] is None
        assert "comment_post_mismatch" in record["error"]
        assert "observed='101'" in record["error"]
        attempt = state.latest_comment_attempt(draft["reply_id"])
        assert attempt["status"] == "unknown"
        with pytest.raises(CommentError) as exc:
            comments_mod.post_reply(
                page, draft, approval, cfg, state, delay_ms=0, submit_timeout_ms=0
            )
    assert exc.value.reason == "comment_outcome_unknown"


class _BindPage:
    def __init__(self):
        self.waits: list[int] = []

    def wait_for_timeout(self, ms):
        self.waits.append(ms)


class _ReplyButton:
    def __init__(self, state: dict):
        self.state = state

    def click(self, timeout=None):
        self.state["clicks"] += 1

    def evaluate(self, script):
        raise AssertionError(script)


class _ReplyLocator:
    def __init__(self, state: dict, *, count: int = 1):
        self.state = state
        self._count = count

    def count(self):
        return self._count

    @property
    def first(self):
        return _ReplyButton(self.state)


class _ReplyRoot:
    def __init__(self, state: dict, *, count: int = 1):
        self.state = state
        self._count = count

    def locator(self, selector):
        assert "u_cbox_btn_reply" in selector
        return _ReplyLocator(self.state, count=self._count)


def _bind_state(monkeypatch, *, bound_after: int | None):
    monkeypatch.setattr(comments_mod, "_BIND_WAIT_MS", 0)
    monkeypatch.setattr(comments_mod, "_BIND_RETRY_PAUSE_MS", 0)
    monkeypatch.setattr(comments_mod, "_open_comments", lambda scope: None)
    state = {"clicks": 0, "finds": 0}

    def find(scope, cid):
        state["finds"] += 1
        assert cid == "100"
        return object()

    monkeypatch.setattr(comments_mod, "_find_comment_item", find)
    monkeypatch.setattr(comments_mod, "_own_box", lambda node: _ReplyRoot(state))

    def target(scope):
        if bound_after is not None and state["clicks"] >= bound_after:
            return "100"
        return ""

    monkeypatch.setattr(comments_mod, "_reply_target_on_scope", target)
    return state


def test_select_reply_target_binds_on_second_click(monkeypatch):
    state = _bind_state(monkeypatch, bound_after=2)
    page = _BindPage()
    comments_mod.select_reply_target(page, "100")
    assert state["clicks"] == 2
    assert state["finds"] == 2
    assert page.waits == [0]


def test_select_reply_target_refuses_when_still_unbound(monkeypatch):
    state = _bind_state(monkeypatch, bound_after=None)
    page = _BindPage()
    with pytest.raises(CommentError) as exc:
        comments_mod.select_reply_target(page, "100")
    assert exc.value.reason == "comment_target_not_found"
    assert exc.value.detail == "100:bind_failed:"
    assert state["clicks"] == 2
    assert state["finds"] == 2
    assert page.waits == [0]


def test_select_reply_target_skips_click_when_already_bound(monkeypatch):
    state = _bind_state(monkeypatch, bound_after=0)
    page = _BindPage()
    comments_mod.select_reply_target(page, "100")
    assert state["clicks"] == 0
    assert state["finds"] == 0
    assert page.waits == []
