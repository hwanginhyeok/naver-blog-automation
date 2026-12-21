from __future__ import annotations

import pytest

from naver_blog_automation.config import TEMPLATES_DIR
from naver_blog_automation.media import generate_image, render_cover_html


def test_template_files_exist():
    for relative in (
        "media/cover.html",
        "preview.html",
        "prompts/post.md",
    ):
        assert (TEMPLATES_DIR / relative).is_file(), relative


def test_render_cover_html_uses_dimensions_and_escapes(cfg_factory, make_post):
    cfg = cfg_factory(media={"width": 1000, "height": 500})
    post = make_post(title="<script>alert(1)</script> 표지", category="정책", tags=["태그"])
    html = render_cover_html(post, cfg)
    assert "width: 1000px" in html
    assert "height: 500px" in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt; 표지" in html
    assert "<script>alert(1)</script>" not in html
    assert "정책" in html
    assert "#태그" in html
    default_html = render_cover_html(post)
    assert "width: 1200px" in default_html
    assert "height: 630px" in default_html


def test_generate_image_is_not_implemented(cfg_factory, make_post, tmp_path):
    with pytest.raises(NotImplementedError):
        generate_image("a cat", tmp_path, cfg_factory())
