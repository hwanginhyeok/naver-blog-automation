from __future__ import annotations

import pytest

from naver_blog_automation.compose import (
    ComposeError,
    build_compose_plan,
    compose,
    preview_html,
)
from naver_blog_automation.gate import post_digest


def test_compose_plan_ops(make_post):
    plan = compose(make_post())
    assert plan == [
        {"op": "text", "text": "첫 번째 문단입니다."},
        {"op": "heading", "text": "소제목", "level": 2},
        {"op": "quotation", "style": "line", "text": "인용 문장", "source": "출처 기관"},
        {"op": "image", "path": "runs/demo/media/cover.png", "alt": "표지", "caption": "설명"},
        {"op": "table", "rows": [["항목", "값"], ["a", "1"]]},
        {"op": "divider"},
    ]


def test_compose_named_refusals(make_post):
    with pytest.raises(ComposeError) as exc:
        compose(make_post(blocks=[{"type": "link_card", "url": "https://example.go.kr/x"}]))
    assert exc.value.reason == "unsupported_block:link_card"

    with pytest.raises(ComposeError) as exc:
        compose(make_post(blocks=[{"type": "table", "rows": [["1", "2", "3", "4", "5", "6"]]}]))
    assert exc.value.reason == "invalid_block:table_columns"

    with pytest.raises(ComposeError) as exc:
        compose(make_post(blocks=[{"type": "table", "rows": [["a", "b"], ["1"]]}]))
    assert exc.value.reason == "invalid_block:table_ragged"

    with pytest.raises(ComposeError) as exc:
        compose(make_post(blocks=[{"type": "text", "text": "a\nb"}]))
    assert exc.value.reason == "invalid_block:text_newline"

    mixed = [
        {"type": "heading", "text": "a", "level": 2},
        {"type": "heading", "text": "b", "level": 3},
    ]
    with pytest.raises(ComposeError) as exc:
        compose(make_post(blocks=mixed))
    assert exc.value.reason == "invalid_block:heading_level"

    with pytest.raises(ComposeError) as exc:
        compose(make_post(blocks=[{"type": "widget"}]))
    assert exc.value.reason == "unsupported_block:widget"

    with pytest.raises(ComposeError) as exc:
        compose({"blocks": "not-a-list"})
    assert exc.value.reason == "invalid_block:blocks_not_list"


def test_preview_html_renders_and_escapes(make_post):
    post = make_post(
        title="<script>alert(1)</script> 안내",
        blocks=[
            {"type": "text", "text": "본문 <b>텍스트</b>"},
            {"type": "heading", "text": "소제목"},
            {"type": "quotation", "style": "line", "text": "인용", "source": "출처"},
            {"type": "table", "rows": [["항목", "값"], ["a", "1"]]},
            {"type": "divider"},
        ],
    )
    html = preview_html(post)
    assert "<!doctype html>" in html.lower()
    assert "&lt;script&gt;alert(1)&lt;/script&gt; 안내" in html
    assert "<script>alert(1)</script>" not in html
    assert "본문 &lt;b&gt;텍스트&lt;/b&gt;" in html
    assert "소제목" in html
    assert "인용" in html
    assert "<td>항목</td>" in html
    assert post_digest(post) in html


def test_preview_html_refuses_link_card(make_post):
    with pytest.raises(ComposeError) as exc:
        preview_html(make_post(blocks=[{"type": "link_card", "url": "https://example.go.kr/x"}]))
    assert exc.value.reason == "unsupported_block:link_card"


def test_build_compose_plan(make_post):
    post = make_post()
    plan = build_compose_plan(post, preview_path="runs/x/preview.html")
    assert plan.post_id == post["post_id"]
    assert plan.digest == post_digest(post)
    assert plan.blocks == compose(post)
    assert plan.preview_path == "runs/x/preview.html"
    assert build_compose_plan(post).preview_path is None
