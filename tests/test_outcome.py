from __future__ import annotations

import json
from pathlib import Path

from naver_blog_automation.models import PublishAttempt
from naver_blog_automation.outcome import _normalize_observed, parse_post_html, verify_outcome
from naver_blog_automation.publish import compare_readback, expected_readback


def _post(visibility="public"):
    return {
        "post_id": "p1",
        "title": "제목",
        "category": "정책",
        "tags": ["태그1", "태그2"],
        "visibility": visibility,
        "blocks": [
            {"type": "text", "text": "문단 하나"},
            {"type": "heading", "text": "소제목"},
            {"type": "quotation", "style": "line", "text": "인용", "source": "출처"},
            {"type": "image", "path": "runs/x/cover.png"},
            {"type": "table", "rows": [["a", "1"]]},
        ],
    }


def _attempt(visibility="public"):
    return PublishAttempt(
        attempt_id="att1",
        post_id="p1",
        digest="digest",
        visibility=visibility,
        status="published",
        target_url="https://blog.naver.com/demo-blog/1",
    )


HTML = """<!doctype html><html><head><title>ignored</title></head>
<body data-visibility="public">
<div class="se-main-container">
<h1>제목</h1>
<p>문단 하나</p>
<h2>소제목</h2>
<blockquote data-style="line">인용<cite>출처</cite></blockquote>
<img src="https://cdn.example/cover.png">
<table><tr><td>a</td><td>1</td></tr></table>
<a rel="tag">#태그1</a><a rel="tag">#태그2</a>
<span data-category="정책"></span>
</div>
</body></html>"""


class _Response:
    def __init__(self, text=HTML, status_code=200):
        self.text = text
        self.status_code = status_code


class _Http:
    def __init__(self, response=None):
        self.response = response or _Response()
        self.calls = []

    def get(self, url, *args, **kwargs):
        self.calls.append(url)
        return self.response


class _Driver:
    def __init__(self, observed, screenshot_bytes=b"PNGDATA"):
        self.observed = observed
        self.screenshot_bytes = screenshot_bytes
        self.calls = []

    def read(self, url):
        self.calls.append(url)
        return self.observed

    def screenshot(self, path=None):
        if path is not None:
            from pathlib import Path

            Path(path).write_bytes(self.screenshot_bytes)


def test_public_outcome_verified_writes_receipt_and_screenshot(tmp_path):
    driver = _Driver({}, screenshot_bytes=b"PNG")
    driver.read = lambda url: None  # not used for public fetch
    http = _Http()
    outcome = verify_outcome(
        _post(), _attempt(), driver=driver, http=http, receipts_dir=tmp_path / "receipts" / "p1"
    )
    assert outcome.status == "verified"
    assert outcome.observed["mismatches"] == []
    assert http.calls == ["https://blog.naver.com/demo-blog/1"]
    assert outcome.receipt_path is not None
    receipt = json.loads(Path(outcome.receipt_path).read_text(encoding="utf-8"))
    assert receipt["status"] == "verified"
    assert receipt["expected"]["title"] == "제목"
    assert receipt["observed"]["title"] == "제목"
    assert receipt["observed"]["image_captions"] == [""]
    assert any((tmp_path / "receipts" / "p1").glob("*.png"))


def test_public_outcome_mismatch(tmp_path):
    html = HTML.replace("문단 하나", "다른 문단")
    outcome = verify_outcome(
        _post(),
        _attempt(),
        http=_Http(_Response(html)),
        receipts_dir=tmp_path / "r",
    )
    assert outcome.status == "mismatch"
    assert any("paragraph_text_mismatch:0" in item for item in outcome.observed["mismatches"])


def test_private_outcome_without_session_is_unverified_not_failed(tmp_path):
    outcome = verify_outcome(
        _post("private"), _attempt("private"), driver=None, receipts_dir=tmp_path / "r"
    )
    assert outcome.status == "unverified"
    assert outcome.observed["reason"] == "no_session"
    assert not (tmp_path / "r").exists()


def _valid_private_observed() -> dict:
    return {
        "title": "제목",
        "sequence": ["text", "heading", "quotation", "image", "table"],
        "paragraphs": ["문단 하나"],
        "headings": ["소제목"],
        "images": ["cover.png"],
        "quotations": [{"style": "line", "text": "인용", "source": "출처"}],
        "tables": [[["a", "1"]]],
        "tags": ["태그1", "태그2"],
        "visibility": "private",
        "category": "정책",
    }


def test_private_outcome_uses_logged_in_driver(tmp_path):
    observed = _valid_private_observed()
    driver = _Driver(observed)
    outcome = verify_outcome(
        _post("private"),
        _attempt("private"),
        driver=driver,
        receipts_dir=tmp_path / "receipts" / "p1",
    )
    assert outcome.status == "verified"
    assert driver.calls == ["https://blog.naver.com/demo-blog/1"]
    assert outcome.receipt_path and (tmp_path / "receipts" / "p1").glob("*.json")


def test_private_outcome_missing_visibility_is_mismatch(tmp_path):
    observed = _valid_private_observed()
    del observed["visibility"]
    outcome = verify_outcome(
        _post("private"),
        _attempt("private"),
        driver=_Driver(observed),
        receipts_dir=tmp_path / "receipts" / "p1",
    )
    assert outcome.status == "mismatch"
    assert "visibility_mismatch" in outcome.observed["mismatches"]
    assert outcome.observed["visibility"] == ""
    assert outcome.receipt_path and Path(outcome.receipt_path).is_file()
    assert any((tmp_path / "receipts" / "p1").glob("*.png"))


def test_private_outcome_public_observed_is_mismatch(tmp_path):
    observed = _valid_private_observed()
    observed["visibility"] = "public"
    outcome = verify_outcome(
        _post("private"),
        _attempt("private"),
        driver=_Driver(observed),
        receipts_dir=tmp_path / "receipts" / "p1",
    )
    assert outcome.status == "mismatch"
    assert "visibility_mismatch" in outcome.observed["mismatches"]
    assert outcome.receipt_path and Path(outcome.receipt_path).is_file()


def test_private_outcome_missing_category_is_mismatch(tmp_path):
    observed = _valid_private_observed()
    del observed["category"]
    outcome = verify_outcome(
        _post("private"),
        _attempt("private"),
        driver=_Driver(observed),
        receipts_dir=tmp_path / "receipts" / "p1",
    )
    assert outcome.status == "mismatch"
    assert "category_mismatch" in outcome.observed["mismatches"]
    assert outcome.observed["category"] == ""
    assert outcome.receipt_path and Path(outcome.receipt_path).is_file()


def test_public_outcome_missing_category_is_mismatch_without_backfill(tmp_path):
    html = HTML.replace('<span data-category="정책"></span>', "")
    outcome = verify_outcome(
        _post(),
        _attempt(),
        http=_Http(_Response(html)),
        receipts_dir=tmp_path / "receipts" / "p1",
    )
    assert outcome.status == "mismatch"
    assert "category_mismatch" in outcome.observed["mismatches"]
    assert outcome.observed["category"] == ""
    assert outcome.receipt_path and Path(outcome.receipt_path).is_file()


def test_public_fetch_infers_public_visibility_when_absent(tmp_path):
    html = HTML.replace(' data-visibility="public"', "")
    outcome = verify_outcome(
        _post(),
        _attempt(),
        http=_Http(_Response(html)),
        receipts_dir=tmp_path / "receipts" / "p1",
    )
    assert outcome.status == "verified"
    assert outcome.observed["visibility"] == "public"


def test_parse_post_html_accepts_editor_like_markup():
    html = (
        '<div class="se-main-container"><div class="se-title-text">제목</div>'
        '<div class="se-component se-text"><div class="se-text-paragraph">문단</div></div>'
        '<div class="se-component se-quotation" data-style="corner">'
        '<div class="se-quotation-text">인용</div>'
        '<div class="se-quotation-source">출처</div></div>'
        '<div class="se-component se-image"><img data-source="cover.png"></div>'
        '<div class="se-component se-table"><table><tr><td>a</td><td>1</td></tr></table></div>'
        '<span class="se-tag">#태그</span></div>'
    )
    parsed = parse_post_html(html, default_visibility="public")
    assert parsed["title"] == "제목"
    assert parsed["paragraphs"] == ["문단"]
    assert parsed["quotations"][0]["style"] == "corner"
    assert parsed["images"] == ["cover.png"]
    assert parsed["image_captions"] == [""]
    assert parsed["tables"] == [[["a", "1"]]]
    assert parsed["tags"] == ["태그"]
    assert parsed["visibility"] == "public"
    assert parsed["sequence"] == ["text", "quotation", "image", "table"]


POSTVIEW_FRAME_HTML = """<!doctype html><html><body>
<div class="post-meta">Demo ・ 방금 전 ・ <span class="badge">비공개</span></div>
<div class="se-main-container">
  <div class="se-component se-documentTitle">
    <div class="se-title-text">실제 제목</div>
  </div>
  <div class="se-component se-text">
    <p class="se-text-paragraph">첫 문단</p>
    <p class="se-text-paragraph se-placeholder">내용을 입력하세요</p>
  </div>
  <div class="se-component se-sectionTitle">
    <p class="se-text-paragraph">소제목</p>
  </div>
  <div class="se-component se-quotation">
    <p class="se-text-paragraph">인용 문장</p>
    <div class="se-quotation-source">출처 기관</div>
  </div>
  <div class="se-component se-image">
    <img data-lazy-src="https://cdn.example/posts/cover.png">
  </div>
  <div class="se-component se-table">
    <table><tr><td>항목</td><td>값</td></tr></table>
  </div>
  <div class="se-component se-horizontalLine"><hr></div>
  <div class="se-component se-sticker">sticker</div>
  <div class="se-component se-oglink">link</div>
  <a rel="tag" href="#">#태그</a>
</div>
</body></html>"""

PRIVATE_FRAME_HTML = """<!doctype html><html><body>
<div class="post-meta"><span>비공개</span></div>
<div class="se-main-container">
  <div class="se-component se-documentTitle"><div class="se-title-text">제목</div></div>
  <div class="se-component se-text"><p class="se-text-paragraph">문단 하나</p></div>
</div>
</body></html>"""

PUBLIC_FRAME_HTML = PRIVATE_FRAME_HTML.replace(
    '<div class="post-meta"><span>비공개</span></div>', ""
)


def test_parse_post_html_reads_smarteditor_quote_cite_table_and_image():
    html = """
    <div class="se-main-container">
      <div class="se-title-text">제목</div>
      <div class="se-component se-quotation se-l-quotation_line">
        <div class="se-module-text se-quote">
          <p class="se-text-paragraph">줄 인용</p>
        </div>
        <div class="se-module-text se-cite se-is-on">
          <p class="se-text-paragraph"><span class="se-placeholder">출처 입력</span>공식 자료</p>
        </div>
      </div>
      <div class="se-component se-quotation se-l-quotation_corner">
        <div class="se-module-text se-quote">
          <p class="se-text-paragraph">코너 인용</p>
        </div>
        <div class="se-module-text se-cite">
          <p class="se-text-paragraph"><span class="se-placeholder">출처 입력</span></p>
        </div>
      </div>
      <div class="se-component se-image">
        <img class="se-image-resource" alt="cover.png"
             src="data:image/svg+xml,placeholder">
        <img class="se-image-resource" alt="cover.png"
             src="https://blogfiles.pstatic.net/abc/cover.png?type=w1">
      </div>
      <div class="se-component se-table">
        <table class="se-table-content">
          <tr class="se-tr">
            <td class="se-cell">a</td><td class="se-cell">b</td><th>c</th>
          </tr>
        </table>
      </div>
    </div>
    """
    parsed = parse_post_html(html)
    assert parsed["quotations"] == [
        {"style": "line", "text": "줄 인용", "source": "공식 자료"},
        {"style": "corner", "text": "코너 인용", "source": ""},
    ]
    assert parsed["images"] == ["cover.png"]
    assert parsed["image_captions"] == [""]
    assert parsed["tables"] == [[["a", "b", "c"]]]


def test_parse_post_html_image_captions_align_and_skip_placeholder():
    html = """
    <div class="se-main-container">
      <div class="se-component se-image">
        <img src="https://cdn.example/a.png">
        <div class="se-module-text se-caption">
          <p class="se-text-paragraph"><span class="se-placeholder">사진 설명을 입력하세요</span>첫째  캡션</p>
        </div>
      </div>
      <div class="se-component se-image">
        <img src="https://cdn.example/b.png">
        <div class="se-module-text se-caption">
          <p class="se-text-paragraph"><span class="se-placeholder">사진 설명을 입력하세요</span></p>
        </div>
      </div>
      <div class="se-component se-image">
        <img src="https://cdn.example/c.png">
      </div>
      <div class="se-component se-image">
        <img src="https://cdn.example/d.png">
        <div class="se-image-caption">넷째 캡션</div>
      </div>
    </div>
    """
    parsed = parse_post_html(html)
    assert parsed["images"] == ["a.png", "b.png", "c.png", "d.png"]
    assert parsed["image_captions"] == ["첫째 캡션", "", "", "넷째 캡션"]
    normalized = _normalize_observed(parsed)
    assert normalized["image_captions"] == parsed["image_captions"]
    assert "image_captions" not in _normalize_observed({"images": ["a.png"], "title": "제목"})
    skipped = parse_post_html(
        '<div class="se-component se-image"><img src="data:image/png;base64,aaaa">'
        '<div class="se-image-caption">버려질 캡션</div></div>'
    )
    assert skipped["images"] == []
    assert skipped["image_captions"] == []
    expected = expected_readback(
        {
            "title": "",
            "visibility": "",
            "blocks": [
                {"type": "image", "path": "a.png", "caption": "첫째 캡션"},
                {"type": "image", "path": "b.png"},
                {"type": "image", "path": "c.png"},
                {"type": "image", "path": "d.png", "caption": "넷째 캡션"},
            ],
        }
    )
    assert compare_readback(expected, parsed) == []


def test_verify_outcome_requires_matching_image_caption(tmp_path):
    post = {
        "post_id": "p1",
        "title": "제목",
        "category": "",
        "tags": [],
        "visibility": "public",
        "blocks": [{"type": "image", "path": "runs/x/cover.png", "caption": "사진 설명"}],
    }
    html = """
    <div class="se-main-container" data-visibility="public">
      <div class="se-title-text">제목</div>
      <div class="se-component se-image">
        <img class="se-image-resource" src="https://blogfiles.pstatic.net/abc/cover.png?type=w1">
        <div class="se-module-text se-caption">
          <p class="se-text-paragraph"><span class="se-placeholder">사진 설명을 입력하세요</span>사진 설명</p>
        </div>
      </div>
    </div>
    """
    outcome = verify_outcome(
        post,
        _attempt(),
        http=_Http(_Response(html)),
        receipts_dir=tmp_path / "ok",
    )
    assert outcome.status == "verified"
    assert outcome.observed["images"] == ["cover.png"]
    assert outcome.observed["image_captions"] == ["사진 설명"]

    bad = html.replace("사진 설명</p>", "다른 설명</p>")
    outcome = verify_outcome(
        post,
        _attempt(),
        http=_Http(_Response(bad)),
        receipts_dir=tmp_path / "bad",
    )
    assert outcome.status == "mismatch"
    assert "image_caption_mismatch:0" in outcome.observed["mismatches"]


def test_parse_postview_content_frame_html_fields_and_sequence():
    parsed = parse_post_html(POSTVIEW_FRAME_HTML)
    assert parsed["title"] == "실제 제목"
    assert parsed["sequence"] == ["text", "heading", "quotation", "image", "table", "divider"]
    assert parsed["paragraphs"] == ["첫 문단"]
    assert parsed["headings"] == ["소제목"]
    assert parsed["quotations"] == [
        {"style": "line", "text": "인용 문장", "source": "출처 기관"}
    ]
    assert parsed["images"] == ["cover.png"]
    assert parsed["image_captions"] == [""]
    assert parsed["tables"] == [[["항목", "값"]]]
    assert parsed["tags"] == ["태그"]
    assert parsed["visibility"] == "private"
    assert parsed["category"] == ""


def test_one_text_component_with_two_paragraphs_compares_clean():
    html = """<!doctype html><html><body>
<div class="se-main-container">
  <div class="se-component se-documentTitle">
    <div class="se-title-text">제목</div>
  </div>
  <div class="se-component se-text">
    <p class="se-text-paragraph">첫째 문단</p>
    <p class="se-text-paragraph">둘째 문단</p>
  </div>
</div>
</body></html>"""
    parsed = parse_post_html(html)
    assert parsed["sequence"] == ["text"]
    assert parsed["paragraphs"] == ["첫째 문단", "둘째 문단"]
    expected = expected_readback(
        {
            "title": "제목",
            "visibility": "",
            "blocks": [
                {"type": "text", "text": "첫째 문단"},
                {"type": "text", "text": "둘째 문단"},
            ],
        }
    )
    assert compare_readback(expected, parsed) == []


def test_parse_postview_frame_without_private_marker_keeps_visibility_empty():
    assert parse_post_html(PUBLIC_FRAME_HTML)["visibility"] == ""
    assert (
        parse_post_html(PUBLIC_FRAME_HTML, default_visibility="public")["visibility"]
        == "public"
    )


def test_parse_postview_hidden_private_marker_is_ignored():
    hidden = PRIVATE_FRAME_HTML.replace("<span>비공개</span>", "<span hidden>비공개</span>")
    assert parse_post_html(hidden)["visibility"] == ""
    styled = PRIVATE_FRAME_HTML.replace(
        "<span>비공개</span>", '<span style="display: none">비공개</span>'
    )
    assert parse_post_html(styled)["visibility"] == ""
    inside = PRIVATE_FRAME_HTML.replace(
        '<div class="se-main-container">',
        '<div class="se-main-container"><span>비공개</span>',
    ).replace('<div class="post-meta"><span>비공개</span></div>', "")
    assert parse_post_html(inside)["visibility"] == ""


class _FakeFrame:
    def __init__(self, html):
        self.html = html

    def content(self):
        return self.html


class _FakePage:
    def __init__(self, htmls, screenshot_bytes=b"PNG"):
        self.frames = [_FakeFrame(html) for html in htmls]
        self.screenshot_bytes = screenshot_bytes
        self.calls = []

    def goto(self, url, **kwargs):
        self.calls.append((url, kwargs))

    def content(self):
        return self.frames[0].html

    def wait_for_timeout(self, ms):
        return None

    def screenshot(self, path=None):
        if path is not None:
            Path(path).write_bytes(self.screenshot_bytes)


def _private_canonical_post():
    return {
        "post_id": "p1",
        "title": "제목",
        "category": "",
        "tags": [],
        "visibility": "private",
        "blocks": [{"type": "text", "text": "문단 하나"}],
    }


def test_private_outcome_reads_content_frame_and_private_marker(tmp_path):
    page = _FakePage(
        [
            "<html><body>top page shell</body></html>",
            '<html><body><div class="se-title-text">제목</div></body></html>',
            PRIVATE_FRAME_HTML,
        ]
    )
    outcome = verify_outcome(
        _private_canonical_post(),
        _attempt("private"),
        driver=page,
        receipts_dir=tmp_path / "receipts" / "p1",
    )
    assert outcome.status == "verified"
    assert outcome.observed["visibility"] == "private"
    assert page.calls == [("https://blog.naver.com/demo-blog/1", {"wait_until": "domcontentloaded"})]
    assert Path(outcome.receipt_path).parent == tmp_path / "receipts" / "p1"


def test_private_outcome_without_marker_is_mismatch_not_verified(tmp_path):
    page = _FakePage(
        [
            "<html><body>top page shell</body></html>",
            PUBLIC_FRAME_HTML,
        ]
    )
    outcome = verify_outcome(
        _private_canonical_post(),
        _attempt("private"),
        driver=page,
        receipts_dir=tmp_path / "receipts" / "p1",
    )
    assert outcome.status == "mismatch"
    assert "visibility_mismatch" in outcome.observed["mismatches"]
    assert outcome.observed["visibility"] == ""


def test_read_via_driver_selects_frame_with_content_container():
    from naver_blog_automation.outcome import _read_via_driver

    page = _FakePage(
        [
            "<html><body>top page shell</body></html>",
            '<html><body><div class="se-title-text">다른 제목</div></body></html>',
            PRIVATE_FRAME_HTML,
        ]
    )
    parsed = _read_via_driver(page, None)
    assert parsed["title"] == "제목"
    assert parsed["paragraphs"] == ["문단 하나"]
    assert parsed["tags"] == []


POSTVIEW_OUTER_TAG_HTML = """<!doctype html><html><body>
<a class="item pcol2 itemTagfont _setTop" href="/PostListByTagName.naver?blogId=example&amp;logType=mylog&amp;tagName=%EC%98%88%EC%8B%9C%ED%83%9C%EA%B7%B8">#예시태그</a>
<a class="itemTagfont" href="/PostListByTagName.naver?blogId=example&amp;tagName=dup">#예시태그</a>
<div class="se-main-container">
  <div class="se-component se-documentTitle">
    <div class="se-title-text">제목</div>
  </div>
  <div class="se-component se-text">
    <p class="se-text-paragraph">문단</p>
  </div>
</div>
</body></html>"""


def test_parse_postview_tag_outside_container_compares_clean():
    parsed = parse_post_html(POSTVIEW_OUTER_TAG_HTML)
    assert parsed["tags"] == ["예시태그"]
    assert parse_post_html('<a class="itemTagfont" href="/blog">#예시태그</a>')["tags"] == [
        "예시태그"
    ]
    assert parse_post_html(
        '<a href="/PostListByTagName.naver?blogId=example&tagName=x">#예시태그</a>'
    )["tags"] == ["예시태그"]
    assert parse_post_html('<div class="se-main-container"><p>문단</p></div>')["tags"] == []
    expected = expected_readback(
        {
            "title": "제목",
            "visibility": "",
            "category": "",
            "tags": ["예시태그"],
            "blocks": [{"type": "text", "text": "문단"}],
        }
    )
    assert compare_readback(expected, parsed) == []


def test_read_via_driver_falls_back_to_outer_page_tags():
    from naver_blog_automation.outcome import _read_via_driver

    outer = (
        "<html><body>"
        '<a class="item pcol2 itemTagfont _setTop" '
        'href="/PostListByTagName.naver?blogId=example&tagName=x">#예시태그</a>'
        "<div>shell</div></body></html>"
    )
    frame = (
        "<html><body><div class=\"se-main-container\">"
        '<div class="se-title-text">제목</div>'
        '<p class="se-text-paragraph">문단</p>'
        "</div></body></html>"
    )
    parsed = _read_via_driver(_FakePage([outer, frame]), None)
    assert parsed["title"] == "제목"
    assert parsed["paragraphs"] == ["문단"]
    assert parsed["tags"] == ["예시태그"]
    empty = _read_via_driver(
        _FakePage(["<html><body>top page shell</body></html>", PRIVATE_FRAME_HTML]),
        None,
    )
    assert empty["tags"] == []


class _LateOuterTagPage(_FakePage):
    def __init__(self, early_html, late_html, frame_html, appear_on_call):
        super().__init__([early_html, frame_html])
        self.early_html = early_html
        self.late_html = late_html
        self.appear_on_call = appear_on_call
        self.content_calls = 0
        self.waits = []

    def content(self):
        self.content_calls += 1
        if self.content_calls >= self.appear_on_call:
            return self.late_html
        return self.early_html

    def wait_for_timeout(self, ms):
        self.waits.append(ms)


def test_read_via_driver_polls_outer_tags_until_they_appear():
    from naver_blog_automation.outcome import _OUTER_TAG_ATTEMPTS, _read_via_driver

    early = "<html><body><div>shell</div></body></html>"
    late = (
        "<html><body>"
        '<a class="itemTagfont" href="/PostListByTagName.naver?blogId=example&tagName=x">'
        "#예시태그</a></body></html>"
    )
    frame = (
        '<html><body><div class="se-main-container">'
        '<div class="se-title-text">제목</div>'
        '<p class="se-text-paragraph">문단</p></div></body></html>'
    )
    page = _LateOuterTagPage(early, late, frame, appear_on_call=3)
    parsed = _read_via_driver(page, None)
    assert parsed["tags"] == ["예시태그"]
    assert parsed["title"] == "제목"
    assert page.content_calls == 3
    assert page.waits == [250, 250]

    tagless = _LateOuterTagPage(early, early, frame, appear_on_call=10_000)
    assert _read_via_driver(tagless, None)["tags"] == []
    assert tagless.content_calls == _OUTER_TAG_ATTEMPTS

    once = _LateOuterTagPage(early, late, frame, appear_on_call=2)
    once.wait_for_timeout = None
    assert _read_via_driver(once, None)["tags"] == []
    assert once.content_calls == 1


def test_read_via_driver_skips_goto_when_same_post_is_open():
    from naver_blog_automation.outcome import _read_via_driver

    page = _FakePage(["<html><body>shell</body></html>", PRIVATE_FRAME_HTML])
    page.url = "https://blog.naver.com/demo-blog/1"
    _read_via_driver(page, "https://blog.naver.com/demo-blog/1#top")
    assert page.calls == []

    page.calls.clear()
    page.url = "https://blog.naver.com/PostView.naver?blogId=demo-blog&logNo=1"
    _read_via_driver(page, "https://blog.naver.com/demo-blog/1")
    assert page.calls == []

    page.calls.clear()
    page.url = "https://blog.naver.com/demo-blog/2"
    _read_via_driver(page, "https://blog.naver.com/demo-blog/1")
    assert page.calls == [
        ("https://blog.naver.com/demo-blog/1", {"wait_until": "domcontentloaded"})
    ]


DESKTOP_SHELL = (
    '<!doctype html><html><head><meta charset="utf-8"></head>'
    '<frameset rows="100%"><frame src="about:blank"></frameset></html>'
)


def _fixture_text(name):
    return (Path(__file__).parent / "fixtures" / name).read_text(encoding="utf-8")


def _mobile_post():
    post = _post()
    post["blocks"] = post["blocks"] + [{"type": "divider"}]
    return post


class _RoutedHttp:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, url, *args, **kwargs):
        self.calls.append(url)
        result = self.routes[url]
        if isinstance(result, Exception):
            raise result
        return result


def test_public_outcome_falls_back_to_mobile_when_desktop_is_shell(tmp_path):
    fixture = _fixture_text("postview_mobile.html")
    http = _RoutedHttp(
        {
            "https://blog.naver.com/demo-blog/1": _Response(DESKTOP_SHELL),
            "https://m.blog.naver.com/demo-blog/1": _Response(fixture),
        }
    )
    outcome = verify_outcome(
        _mobile_post(), _attempt(), http=http, receipts_dir=tmp_path / "receipts" / "p1"
    )
    assert outcome.status == "verified"
    assert outcome.observed["mismatches"] == []
    assert http.calls == [
        "https://blog.naver.com/demo-blog/1",
        "https://m.blog.naver.com/demo-blog/1",
    ]
    assert outcome.observed["visibility"] == "public"
    assert outcome.observed["tags"] == ["태그1", "태그2"]


def test_mobile_post_url_handles_naver_post_forms():
    from naver_blog_automation.outcome import _mobile_post_url

    expected = "https://m.blog.naver.com/demo-blog/123"
    urls = [
        "https://blog.naver.com/demo-blog/123",
        "https://blog.naver.com/demo-blog/123/",
        "https://m.blog.naver.com/demo-blog/123",
        "https://blog.naver.com/PostView.naver?blogId=demo-blog&logNo=123",
        "https://blog.naver.com/PostView.naver?blogId=demo-blog&logNo=123&Redirect=View",
        "https://blog.naver.com/PostView.naver?Redirect=View&categoryNo=5&logNo=123&blogId=demo-blog",
        "https://blog.naver.com/demo-blog/123?Redirect=View&foo=bar",
        "https://m.blog.naver.com/PostView.naver?blogId=demo-blog&logNo=123&Redirect=View",
    ]
    for url in urls:
        assert _mobile_post_url(url) == expected
    assert _mobile_post_url("https://blog.naver.com/demo-blog") is None
    assert _mobile_post_url("https://blog.naver.com/not-a-post") is None


def test_parse_mobile_postview_fixture_all_blocks():
    parsed = parse_post_html(_fixture_text("postview_mobile.html"), default_visibility="public")
    assert parsed["title"] == "제목"
    assert parsed["sequence"] == [
        "text",
        "heading",
        "quotation",
        "image",
        "table",
        "divider",
    ]
    assert parsed["paragraphs"] == ["문단 하나"]
    assert parsed["headings"] == ["소제목"]
    assert parsed["quotations"] == [{"style": "line", "text": "인용", "source": "출처"}]
    assert parsed["images"] == ["cover.png"]
    assert parsed["tables"] == [[["a", "1"]]]
    assert parsed["tags"] == ["태그1", "태그2"]
    assert parsed["visibility"] == "public"
    assert parsed["category"] == "정책"


def test_public_outcome_mobile_private_marker_is_mismatch(tmp_path):
    marked = _fixture_text("postview_mobile.html").replace(
        "<body>",
        '<body><div class="post-meta"><span class="badge">비공개</span></div>',
    )
    http = _RoutedHttp(
        {
            "https://blog.naver.com/demo-blog/1": _Response(DESKTOP_SHELL),
            "https://m.blog.naver.com/demo-blog/1": _Response(marked),
        }
    )
    outcome = verify_outcome(
        _mobile_post(), _attempt(), http=http, receipts_dir=tmp_path / "receipts" / "p1"
    )
    assert outcome.status == "mismatch"
    assert "visibility_mismatch" in outcome.observed["mismatches"]
    assert outcome.observed["visibility"] == "private"


def test_public_outcome_both_fetches_fail_reports_named_error(tmp_path):
    http = _RoutedHttp(
        {
            "https://blog.naver.com/demo-blog/1": _Response(DESKTOP_SHELL),
            "https://m.blog.naver.com/demo-blog/1": _Response("missing", 404),
        }
    )
    outcome = verify_outcome(
        _mobile_post(), _attempt(), http=http, receipts_dir=tmp_path / "receipts" / "p1"
    )
    assert outcome.status == "mismatch"
    assert outcome.observed["mismatches"] == ["fetch_failed:http_status_404"]
    assert http.calls == [
        "https://blog.naver.com/demo-blog/1",
        "https://m.blog.naver.com/demo-blog/1",
    ]


def test_public_outcome_both_fetches_raise_is_unverified(tmp_path):
    http = _RoutedHttp(
        {
            "https://blog.naver.com/demo-blog/1": RuntimeError("network down"),
            "https://m.blog.naver.com/demo-blog/1": RuntimeError("still down"),
        }
    )
    outcome = verify_outcome(
        _mobile_post(), _attempt(), http=http, receipts_dir=tmp_path / "receipts" / "p1"
    )
    assert outcome.status == "unverified"
    assert outcome.observed["reason"].startswith("RuntimeError:network down")
    assert not (tmp_path / "receipts" / "p1").exists()


def test_public_outcome_desktop_http_error_and_mobile_error_is_mismatch(tmp_path):
    http = _RoutedHttp(
        {
            "https://blog.naver.com/demo-blog/1": _Response("error", 500),
            "https://m.blog.naver.com/demo-blog/1": _Response("error", 500),
        }
    )
    outcome = verify_outcome(
        _mobile_post(), _attempt(), http=http, receipts_dir=tmp_path / "receipts" / "p1"
    )
    assert outcome.status == "mismatch"
    assert outcome.observed["mismatches"] == ["fetch_failed:http_status_500"]


def test_public_outcome_merges_tags_from_desktop_and_mobile(tmp_path):
    fixture = _fixture_text("postview_mobile.html")
    tag_block = """    <div class="post_tag">
      <a class="itemTagfont"
         href="/PostListByTagName.naver?blogId=demo-blog&amp;tagName=x">#태그1</a>
      <a class="itemTagfont"
         href="/PostListByTagName.naver?blogId=demo-blog&amp;tagName=y">#태그2</a>
    </div>
"""
    assert tag_block in fixture
    tagless_mobile = fixture.replace(tag_block, "")
    desktop_with_tags = (
        '<!doctype html><html><body><a rel="tag">#태그1</a><a rel="tag">#태그2</a></body></html>'
    )
    http = _RoutedHttp(
        {
            "https://blog.naver.com/demo-blog/1": _Response(desktop_with_tags),
            "https://m.blog.naver.com/demo-blog/1": _Response(tagless_mobile),
        }
    )
    outcome = verify_outcome(
        _mobile_post(), _attempt(), http=http, receipts_dir=tmp_path / "receipts" / "p1"
    )
    assert outcome.status == "verified"
    assert outcome.observed["tags"] == ["태그1", "태그2"]

    missing_http = _RoutedHttp(
        {
            "https://blog.naver.com/demo-blog/1": _Response(DESKTOP_SHELL),
            "https://m.blog.naver.com/demo-blog/1": _Response(tagless_mobile),
        }
    )
    missing = verify_outcome(
        _mobile_post(),
        _attempt(),
        http=missing_http,
        receipts_dir=tmp_path / "receipts" / "p1-missing",
    )
    assert missing.status == "mismatch"
    assert "tags_mismatch" in missing.observed["mismatches"]
