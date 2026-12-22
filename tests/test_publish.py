from __future__ import annotations

import pytest

from naver_blog_automation import publish as publish_mod
from naver_blog_automation.gate import post_digest
from naver_blog_automation.models import Approval
from naver_blog_automation.publish import (
    PublishError,
    PublishTarget,
    compare_readback,
    expected_readback,
    normalize_text,
    publish,
    validate_post_for_publish,
)
from naver_blog_automation.state import RunLock, State


def _post(**overrides):
    post = {
        "post_id": "p1",
        "title": "제목\u200b 입니다",
        "category": "정책",
        "tags": ["정책", "안내"],
        "visibility": "private",
        "blocks": [
            {"type": "text", "text": "첫째  문단"},
            {"type": "heading", "text": "소제목"},
            {"type": "quotation", "style": "line", "text": "인용", "source": "출처"},
            {"type": "image", "path": "runs/x/cover.png"},
            {"type": "table", "rows": [["항목", "값"], ["a", "1"]]},
            {"type": "divider"},
        ],
    }
    post.update(overrides)
    return post


def test_publish_target_validation():
    target = PublishTarget("demo-blog", "http://127.0.0.1:9222")
    assert target.blog_id == "demo-blog"
    with pytest.raises(PublishError) as exc:
        PublishTarget("", "http://127.0.0.1:9222")
    assert exc.value.reason == "blog_id_required"
    for endpoint in ("http://192.168.0.5:9222", "https://example.com:9222", "not-a-url"):
        with pytest.raises(PublishError) as exc:
            PublishTarget("demo-blog", endpoint)
        assert exc.value.reason == "cdp_endpoint_not_loopback"


def test_validate_post_refuses_named_invalid_shapes():
    with pytest.raises(PublishError) as exc:
        validate_post_for_publish(_post(blocks=[{"type": "link_card", "url": "https://example.go.kr"}]))
    assert exc.value.reason == "unsupported_block:link_card"

    with pytest.raises(PublishError) as exc:
        validate_post_for_publish(
            _post(blocks=[{"type": "table", "rows": [["a"], ["b", "c"]]}])
        )
    assert exc.value.reason == "table_rows_ragged"

    with pytest.raises(PublishError) as exc:
        validate_post_for_publish(
            _post(blocks=[{"type": "table", "rows": [["1", "2", "3", "4", "5", "6"]]}])
        )
    assert exc.value.reason == "table_too_many_columns"

    with pytest.raises(PublishError) as exc:
        validate_post_for_publish(_post(blocks=[{"type": "heading", "text": "h", "level": 3}]))
    assert exc.value.reason == "unsupported_heading_level"

    with pytest.raises(PublishError) as exc:
        validate_post_for_publish(
            _post(blocks=[{"type": "quotation", "text": "q", "style": "box"}])
        )
    assert exc.value.reason == "unsupported_quotation_style"

    validate_post_for_publish(_post())


def test_compare_readback_normalizes_and_reports_fields():
    post = _post()
    expected = expected_readback(post)
    assert expected["title"] == "제목 입니다"
    assert expected["paragraphs"] == ["첫째 문단"]
    assert expected["images"] == ["cover.png"]

    assert compare_readback(expected, expected) == []

    observed = dict(expected)
    observed["title"] = "다른 제목"
    observed["paragraphs"] = ["첫째 문단", "추가"]
    observed["images"] = []
    observed["quotations"] = [{"style": "corner", "text": "다른 인용", "source": ""}]
    observed["tables"] = [[["항목", "다른값"], ["a", "1"]]]
    observed["tags"] = ["정책"]
    observed["visibility"] = "public"
    problems = compare_readback(expected, observed)
    for reason in (
        "title_mismatch",
        "paragraph_count_mismatch:expected=1,observed=2",
        "image_count_mismatch:expected=1,observed=0",
        "quotation_text_mismatch:0",
        "quotation_source_mismatch:0",
        "quotation_style_mismatch:0",
        "table_cells_mismatch:0",
        "tags_mismatch",
        "visibility_mismatch",
    ):
        assert reason in problems

    same = expected_readback(post)
    same["title"] = " 제목\u200c\u200d  입니다 "
    assert normalize_text(same["title"]) == "제목 입니다"
    assert compare_readback(expected, same) == []


def test_compare_readback_image_captions_match_mismatch_and_legacy_absence():
    post = _post(
        blocks=[
            {"type": "image", "path": "runs/x/one.png", "caption": "첫째  캡션"},
            {"type": "image", "path": "two.png"},
        ]
    )
    expected = expected_readback(post)
    assert expected["images"] == ["one.png", "two.png"]
    assert expected["image_captions"] == ["첫째 캡션", ""]
    assert compare_readback(expected, expected) == []

    spaced = dict(expected)
    spaced["image_captions"] = ["첫째   캡션", ""]
    assert compare_readback(expected, spaced) == []

    changed = dict(expected)
    changed["image_captions"] = ["다른 캡션", ""]
    assert "image_caption_mismatch:0" in compare_readback(expected, changed)

    short = dict(expected)
    short["image_captions"] = ["첫째 캡션"]
    assert (
        "image_caption_count_mismatch:expected=2,observed=1"
        in compare_readback(expected, short)
    )

    missing = {key: value for key, value in expected.items() if key != "image_captions"}
    problems = compare_readback(expected, missing)
    assert "image_caption_missing:0" in problems
    assert "image_caption_count_mismatch:expected=2,observed=0" in problems

    empty = expected_readback(_post(blocks=[{"type": "image", "path": "runs/x/two.png"}]))
    legacy = {key: value for key, value in empty.items() if key != "image_captions"}
    assert compare_readback(empty, legacy) == []
    assert compare_readback(missing, dict(missing)) == []


def test_publish_requires_approval_for_exact_digest():
    post = _post()
    digest = post_digest(post)
    good = Approval(post_id="p1", digest=digest, status="approved")
    assert good.digest == digest

    with pytest.raises(PublishError) as exc:
        publish(None, post, Approval(post_id="p1", digest="bad", status="approved"))
    assert exc.value.reason == "digest_mismatch"

    with pytest.raises(PublishError) as exc:
        publish(None, post, Approval(post_id="p1", digest=digest, status="rejected"))
    assert exc.value.reason == "not_approved"

    with pytest.raises(PublishError) as exc:
        publish(None, post, Approval(post_id="other", digest=digest, status="approved"))
    assert exc.value.reason == "approval_post_mismatch"

    changed = _post(title="바뀐 제목")
    with pytest.raises(PublishError) as exc:
        publish(None, changed, good)
    assert exc.value.reason == "digest_mismatch"


def _approval_for(post: dict) -> Approval:
    return Approval(post_id=post["post_id"], digest=post_digest(post), status="approved")


class _LoginRequiredPage:
    url = "https://nid.naver.com/nidlogin.login"


def test_prior_attempt_states_block_publish_and_failed_allows_retry(tmp_path):
    post = _post()
    for status, reason in (
        ("published", "already_published"),
        ("unknown", "publish_outcome_unknown"),
        ("started", "publish_in_progress"),
    ):
        with State(tmp_path / f"{status}.db") as state:
            state.create_publish_attempt(
                "att1", post["post_id"], post_digest(post), "private"
            )
            state.finish_publish_attempt("att1", status, finished_at="2026-01-01T00:00:01")
            with pytest.raises(PublishError) as exc:
                publish(None, post, _approval_for(post), state=state, delay_ms=0)
            assert exc.value.reason == reason
            assert exc.value.detail == "att1"
            assert len(state.publish_attempts(post["post_id"])) == 1
    with State(tmp_path / "failed.db") as state:
        state.create_publish_attempt(
            "att1", post["post_id"], post_digest(post), "private"
        )
        state.finish_publish_attempt("att1", "failed", error="before click")
        with pytest.raises(PublishError) as exc:
            publish(
                _LoginRequiredPage(), post, _approval_for(post), state=state, delay_ms=0
            )
        assert exc.value.reason == "naver_login_required"
        attempts = state.publish_attempts(post["post_id"])
        assert len(attempts) == 2
        assert attempts[1]["status"] == "failed"


def test_run_publish_lock_busy_refuses_before_browser(cfg_factory):
    post = _post()
    cfg = cfg_factory()
    with RunLock(cfg.home / "publish.lock"), pytest.raises(PublishError) as exc:
        publish_mod.run_publish(cfg, post, _approval_for(post))
    assert exc.value.reason == "publish_lock_busy"


def test_compare_readback_sequence_visibility_and_category():
    post = _post()
    expected = expected_readback(post)
    assert expected["sequence"] == [
        "text",
        "heading",
        "quotation",
        "image",
        "table",
        "divider",
    ]

    reordered = expected_readback(
        _post(
            blocks=[
                {"type": "heading", "text": "소제목"},
                {"type": "text", "text": "첫째  문단"},
                {"type": "quotation", "style": "line", "text": "인용", "source": "출처"},
                {"type": "image", "path": "runs/x/cover.png"},
                {"type": "table", "rows": [["항목", "값"], ["a", "1"]]},
                {"type": "divider"},
            ]
        )
    )
    problems = compare_readback(expected, reordered)
    assert any(problem.startswith("sequence_mismatch:") for problem in problems)

    missing_divider = dict(expected)
    missing_divider["sequence"] = expected["sequence"][:-1]
    problems = compare_readback(expected, missing_divider)
    assert (
        "sequence_mismatch:expected=text,heading,quotation,image,table,divider,"
        "observed=text,heading,quotation,image,table" in problems
    )

    unobserved = dict(expected)
    unobserved["visibility"] = ""
    unobserved["category"] = ""
    problems = compare_readback(expected, unobserved)
    assert "visibility_mismatch" in problems
    assert "category_mismatch" in problems

    missing_visibility = dict(expected)
    del missing_visibility["visibility"]
    assert "visibility_mismatch" in compare_readback(expected, missing_visibility)


def test_consecutive_text_blocks_collapse_to_one_sequence_entry():
    post = _post(
        blocks=[
            {"type": "text", "text": "첫째  문단"},
            {"type": "text", "text": "둘째 문단"},
        ]
    )
    expected = expected_readback(post)
    assert expected["sequence"] == ["text"]
    assert expected["paragraphs"] == ["첫째 문단", "둘째 문단"]
    observed = dict(expected)
    observed["sequence"] = ["text"]
    assert compare_readback(expected, observed) == []
    component_observed = dict(expected)
    component_observed["sequence"] = ["text", "text"]
    assert compare_readback(expected, component_observed) == []

    mixed = expected_readback(
        _post(
            blocks=[
                {"type": "text", "text": "하나"},
                {"type": "text", "text": "둘"},
                {"type": "heading", "text": "소제목"},
                {"type": "text", "text": "셋"},
            ]
        )
    )
    assert mixed["sequence"] == ["text", "heading", "text"]
    assert mixed["paragraphs"] == ["하나", "둘", "셋"]


def test_selectors_use_real_editor_anchors_without_stale_ones():
    from naver_blog_automation.browser import SELECTORS

    assert SELECTORS["title_click"] == ".se-documentTitle .se-title-text"
    assert SELECTORS["title_text"] == ".se-documentTitle .se-text-paragraph"
    assert SELECTORS["body_root"] == ".se-content"
    assert (
        SELECTORS["body_paragraph"]
        == ".se-content .se-component.se-text .se-text-paragraph"
    )
    assert SELECTORS["publish_open"] == '[data-click-area="tpb.publish"]'
    assert SELECTORS["publish_commit"] == '[data-click-area="tpb*i.publish"]'
    assert SELECTORS["publish_layer_probe"] == "#tag-input"
    assert SELECTORS["tag_input"] == "#tag-input"
    assert SELECTORS["publish_time_now"] == "#radio_time1"
    assert SELECTORS["visibility_private_label"] == 'label[for="open_private"]'
    assert SELECTORS["visibility_public_label"] == 'label[for="open_public"]'
    assert SELECTORS["visibility_private"] == "#open_private"
    assert SELECTORS["visibility_public"] == "#open_public"
    assert SELECTORS["category_button"] == '[data-click-area="tpb*i.category"]'
    assert SELECTORS["restore_popup"] == ".se-popup-alert-confirm"
    assert SELECTORS["publish_confirm_button"] == ".se-popup-button-confirm"
    assert "publish_button" not in SELECTORS
    assert SELECTORS["toolbar_text_format"] == (
        'button[data-group="propertyToolbar"][data-name="text-format"]:not([data-role="option"])'
    )
    assert SELECTORS["text_format_option"] == (
        'button[data-group="propertyToolbar"][data-name="text-format"]'
        '[data-role="option"][data-value="{value}"]'
    )
    assert SELECTORS["toolbar_quotation"] == (
        'div[data-name="insert-quotation"] button[aria-haspopup="true"]'
    )
    assert SELECTORS["quotation_option"] == (
        'button[data-name="quotation"][data-role="option"][data-value="{value}"]'
    )
    assert SELECTORS["quotation_text"] == ".se-module-text.se-quote .se-text-paragraph"
    assert SELECTORS["quotation_source"] == ".se-module-text.se-cite .se-text-paragraph"
    assert SELECTORS["toolbar_image"] == 'button[data-group="documentToolbar"][data-name="image"]'
    assert SELECTORS["toolbar_table"] == 'button[data-group="documentToolbar"][data-name="table"]'
    assert SELECTORS["toolbar_divider"] == (
        'div[data-name="insert-horizontal-line"] '
        "button.se-insert-horizontal-line-default-toolbar-button"
    )
    assert SELECTORS["canvas_bottom_button"] == ".se-canvas-bottom-button"
    assert SELECTORS["table_cell"] == "td.se-cell"
    assert SELECTORS["table_column_select"].endswith(".se-cell-select-button")
    assert SELECTORS["table_column_add"].endswith(".se-cell-add-button")
    assert SELECTORS["image_resource"] == "img.se-image-resource"
    assert SELECTORS["image_caption"] == ".se-module-text.se-caption .se-text-paragraph"
    assert "toolbar_heading" not in SELECTORS
    assert "image_input" not in SELECTORS
    assert "table_size_item" not in SELECTORS
    joined = " ".join(SELECTORS.values())
    assert ".se-wysiwyg-area" not in joined
    assert "data-toolbar" not in joined
    assert "data-mock-control" not in joined
    assert "select[data-role" not in joined


def test_text_without_placeholder_strips_quote_cite_caption_and_cell():
    from naver_blog_automation.publish import (
        _PLACEHOLDER_TEXT_JS,
        _text_without_placeholder,
    )

    assert "querySelectorAll(placeholder)" not in _PLACEHOLDER_TEXT_JS
    assert ".se-placeholder" in _PLACEHOLDER_TEXT_JS
    # A real newline inside replaceWith("...") is the SyntaxError that skipped removal.
    assert "\n" not in _PLACEHOLDER_TEXT_JS
    assert "replaceWith('\\n')" in _PLACEHOLDER_TEXT_JS

    class Node:
        def __init__(self, html: str) -> None:
            self.html = html

        def evaluate(self, script: str, *args: object) -> str:
            assert script == _PLACEHOLDER_TEXT_JS
            assert args == ()
            raise RuntimeError("evaluate did not receive the placeholder selector")

        def inner_html(self) -> str:
            return self.html

    samples = {
        '<span class="se-placeholder">인용구를 입력하세요</span>코너 인용': "코너 인용",
        '<span class="se-ff-system se-placeholder">출처 입력</span>공식 자료': "공식 자료",
        '<span class="se-placeholder">출처 입력</span>': "",
        '<span class="se-placeholder">사진 설명을 입력하세요</span>표지 캡션': "표지 캡션",
        '<span class="se-placeholder">내용</span>가<br>나': "가 나",
    }
    for html, expected in samples.items():
        assert _text_without_placeholder(Node(html)) == expected


def test_compare_content_readback_ignores_layer_and_published_url_patterns():
    from naver_blog_automation.publish import _is_published_url

    post = _post()
    expected = expected_readback(post)
    observed = dict(expected)
    observed["tags"] = ["다른태그"]
    observed["visibility"] = "public"
    observed["category"] = "다른분류"
    assert compare_readback(expected, observed, include_layer=False) == []
    problems = compare_readback(expected, observed)
    assert "tags_mismatch" in problems
    assert "visibility_mismatch" in problems
    assert "category_mismatch" in problems

    assert _is_published_url("https://blog.naver.com/demo-blog/100000000001")
    assert _is_published_url("https://blog.naver.com/demo-blog/PostView.naver?logNo=1")
    assert _is_published_url("https://blog.naver.com/demo-blog/PostView.naver")
    assert not _is_published_url("https://blog.naver.com/demo-blog/postwrite")
    assert not _is_published_url("file:///tmp/mock_editor.html?blog_id=demo-blog")
