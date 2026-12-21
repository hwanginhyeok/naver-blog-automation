from __future__ import annotations

import os

import pytest
from PIL import Image

from naver_blog_automation.media import render_cover, render_preview

pytestmark = pytest.mark.browser


@pytest.fixture(autouse=True)
def _require_browser():
    if os.environ.get("NAVER_BLOG_BROWSER_TESTS") != "1":
        pytest.skip("browser tests disabled; set NAVER_BLOG_BROWSER_TESTS=1")


def test_render_cover_png(tmp_path, cfg_factory, make_post):
    cfg = cfg_factory()
    png = render_cover(make_post(), tmp_path / "media", cfg)
    assert png.name == "cover.png"
    assert png.is_file() and png.stat().st_size > 0
    assert (png.parent / "cover.html").is_file()
    with Image.open(png) as image:
        assert image.format == "PNG"
        assert image.size == (1200, 630)


def test_render_preview_png(tmp_path, cfg_factory, make_post):
    cfg = cfg_factory()
    png = render_preview(make_post(), tmp_path / "preview", cfg)
    assert png.is_file() and png.stat().st_size > 0
    assert (png.parent / "preview.html").is_file()
    with Image.open(png) as image:
        assert image.format == "PNG"
        assert image.size[0] == 1200
        assert image.size[1] >= 630
