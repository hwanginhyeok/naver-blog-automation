from __future__ import annotations

import json
from pathlib import Path

from naver_blog_automation.models import PublishAttempt
from naver_blog_automation.outcome import parse_post_html, verify_outcome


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
<h1>제목</h1>
<p>문단 하나</p>
<h2>소제목</h2>
<blockquote data-style="line">인용<cite>출처</cite></blockquote>
<img src="https://cdn.example/cover.png">
<table><tr><td>a</td><td>1</td></tr></table>
<a rel="tag">#태그1</a><a rel="tag">#태그2</a>
<span data-category="정책"></span>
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
    assert parsed["tables"] == [[["a", "1"]]]
    assert parsed["tags"] == ["태그"]
    assert parsed["visibility"] == "public"
    assert parsed["sequence"] == ["text", "quotation", "image", "table"]
