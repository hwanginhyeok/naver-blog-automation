from __future__ import annotations

import httpx
import pytest

from naver_blog_automation import exposure as exposure_mod
from naver_blog_automation.cli import main
from naver_blog_automation.config import Config
from naver_blog_automation.exposure import (
    ExposureCheck,
    ExposureError,
    SearchResult,
    check_query,
    fetch_search_html,
    find_rank,
    parse_search_results,
    run_checks,
)
from naver_blog_automation.state import State

SEARCH_HTML = """
<html><body>
<div class="api_subject_bx">
  <a href="https://blog.naver.com/demo-blog/100?Redirect=View">
    첫 글 &amp; <b>제목</b>
  </a>
  <a href="https://blog.naver.com/demo-blog/100">중복 글</a>
  <a href="https://m.blog.naver.com/demo-blog/101"><span>모바일</span> 글</a>
  <a href="https://blog.naver.com/PostView.naver?blogId=demo-blog&amp;logNo=102&#38;redirect=View">
    검색 결과 글
  </a>
  <a href="https://search.naver.com/search.naver?query=demo">다른 호스트</a>
  <a href="https://example.com/demo-blog/999">외부 링크</a>
</div>
</body></html>
"""


def _transport(html: str = SEARCH_HTML):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=html)

    return httpx.MockTransport(handler)


def _client(html: str = SEARCH_HTML) -> httpx.Client:
    return httpx.Client(transport=_transport(html))


def test_parse_search_results_desktop_mobile_query_and_duplicates():
    results = parse_search_results(SEARCH_HTML)
    assert [result.rank for result in results] == [1, 2, 3]
    assert [result.url for result in results] == [
        "https://blog.naver.com/demo-blog/100",
        "https://blog.naver.com/demo-blog/101",
        "https://blog.naver.com/demo-blog/102",
    ]
    assert [result.blog_id for result in results] == ["demo-blog"] * 3
    assert [result.log_no for result in results] == ["100", "101", "102"]
    assert results[0].title == "첫 글 & 제목"
    assert results[1].title == "모바일 글"
    assert results[2].title == "검색 결과 글"
    assert all(isinstance(result, SearchResult) for result in results)


def test_parse_search_results_ignores_other_hosts():
    html = '<a href="https://search.naver.com/x">x</a><a href="https://naver.com/a/1">y</a>'
    assert parse_search_results(html) == []


def test_find_rank_matches_forms_and_ignores_blog_id_mismatch():
    results = parse_search_results(SEARCH_HTML)
    assert find_rank(results, "https://blog.naver.com/demo-blog/100") == 1
    assert find_rank(results, "https://m.blog.naver.com/demo-blog/101") == 2
    assert (
        find_rank(results, "https://blog.naver.com/PostView.naver?blogId=demo-blog&logNo=102")
        == 3
    )
    assert find_rank(results, "https://BLOG.naver.com/demo-blog/100/") == 1
    assert find_rank(results, "https://blog.naver.com/other-blog/102") is None
    assert find_rank(results, "https://blog.naver.com/demo-blog/999") is None


def test_check_query_writes_row_with_mock_transport(tmp_path):
    state = State(tmp_path / "state.db")
    seen_urls = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(200, text=SEARCH_HTML)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        check = check_query(
            state,
            "검색어",
            "https://blog.naver.com/demo-blog/101",
            top_n=30,
            http=client,
        )
    assert isinstance(check, ExposureCheck)
    assert check.rank == 2
    assert check.query == "검색어"
    assert check.checked_at
    assert seen_urls and "query=%EA%B2%80%EC%83%89%EC%96%B4" in seen_urls[0]
    rows = state.list_exposure_checks()
    assert len(rows) == 1
    assert rows[0]["query"] == "검색어"
    assert rows[0]["found_rank"] == 2
    assert rows[0]["top_n"] == 30

    with _client() as client:
        outside = check_query(
            state,
            "검색어",
            "https://blog.naver.com/demo-blog/102",
            top_n=2,
            http=client,
        )
    assert outside.rank is None
    rows = state.list_exposure_checks()
    assert len(rows) == 2
    assert rows[1]["found_rank"] is None


def test_fetch_search_html_without_client_uses_httpx(monkeypatch):
    captured = {}

    def fake_client(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs

        class FakeResponse:
            text = "<html></html>"

            def raise_for_status(self):
                return None

        class FakeClient:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return None

            def get(self, url):
                captured["url"] = url
                return FakeResponse()

        return FakeClient()

    monkeypatch.setattr(exposure_mod.httpx, "Client", fake_client)
    html = fetch_search_html("a b", None, timeout=5.0)
    assert html == "<html></html>"
    assert "query=a+b" in captured["url"]
    assert captured["kwargs"]["timeout"] == 5.0


def test_run_checks_paces_queries_and_writes_rows(tmp_path, monkeypatch):
    cfg = Config(home=tmp_path, blog_id="demo-blog")
    state = State(tmp_path / "state.db")
    slept = []
    monkeypatch.setattr(exposure_mod.time, "sleep", slept.append)
    with _client() as client:
        checks = run_checks(
            cfg,
            state,
            ["첫 검색", "둘째 검색"],
            target_url="https://blog.naver.com/demo-blog/101",
            top_n=5,
            delay_seconds=3.0,
            http=client,
        )
    assert [check.rank for check in checks] == [2, 2]
    assert slept == [3.0]
    assert len(state.list_exposure_checks()) == 2


def test_run_checks_resolves_post_target_and_default_query(tmp_path):
    cfg = Config(home=tmp_path, blog_id="demo-blog")
    state = State(tmp_path / "state.db")
    state.save_draft("post-1", "topic-1", "digest", "초안 제목", tmp_path / "draft.json")
    state.create_publish_attempt("att-1", "post-1", "digest", "private")
    state.finish_publish_attempt(
        "att-1", "published", target_url="https://blog.naver.com/demo-blog/102"
    )
    with _client() as client:
        checks = run_checks(
            cfg,
            state,
            [],
            post_id="post-1",
            delay_seconds=0,
            http=client,
        )
    assert len(checks) == 1
    assert checks[0].query == "초안 제목"
    assert checks[0].target_url == "https://blog.naver.com/demo-blog/102"
    assert checks[0].rank == 3


def test_run_checks_refuses_missing_target_url(tmp_path):
    cfg = Config(home=tmp_path, blog_id="demo-blog")
    state = State(tmp_path / "state.db")
    with pytest.raises(ExposureError) as excinfo:
        run_checks(cfg, state, ["q"], post_id="missing")
    assert excinfo.value.reason == "no_target_url"
    state.create_publish_attempt("att-1", "post-1", "digest", "private")
    with pytest.raises(ExposureError) as excinfo:
        run_checks(cfg, state, ["q"], post_id="post-1")
    assert excinfo.value.reason == "no_target_url"
    with pytest.raises(ExposureError) as excinfo:
        run_checks(cfg, state, ["q"], target_url=None)
    assert excinfo.value.reason == "no_target_url"


def test_run_checks_missing_sends_notify(tmp_path, monkeypatch):
    cfg = Config(home=tmp_path, blog_id="demo-blog")
    state = State(tmp_path / "state.db")
    calls = []
    monkeypatch.setattr(
        exposure_mod,
        "notify",
        lambda cfg, event, title, text, **kwargs: calls.append(
            (cfg, event, title, text, kwargs)
        ),
    )
    missing_html = '<a href="https://blog.naver.com/other/1">다른 글</a>'
    with _client(missing_html) as client:
        checks = run_checks(
            cfg,
            state,
            ["없는 검색어"],
            target_url="https://blog.naver.com/demo-blog/777",
            top_n=20,
            delay_seconds=0,
            http=client,
        )
    assert checks[0].rank is None
    assert len(calls) == 1
    _cfg, event, _title, text, kwargs = calls[0]
    assert event == "exposure_missing"
    assert "없는 검색어" in text
    assert "20" in text
    assert kwargs.get("level") == "warning"


def test_run_checks_dry_run_no_http_no_writes(tmp_path, capsys):
    cfg = Config(home=tmp_path, blog_id="demo-blog")
    state = State(tmp_path / "state.db")

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("dry-run must not call HTTP")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        checks = run_checks(
            cfg,
            state,
            ["하나", "둘"],
            target_url="https://blog.naver.com/demo-blog/100",
            delay_seconds=0,
            dry_run=True,
            http=client,
        )
    assert [check.query for check in checks] == ["하나", "둘"]
    assert all(check.rank is None for check in checks)
    assert state.list_exposure_checks() == []
    out = capsys.readouterr().out
    assert "dry-run" in out
    assert "하나" in out and "둘" in out


def test_cli_exposure_check_smoke(temp_home, monkeypatch, capsys):
    assert main(["init"]) == 0
    capsys.readouterr()
    assert (
        main(
            [
                "exposure",
                "check",
                "--query",
                "검색",
                "--url",
                "https://blog.naver.com/demo-blog/101",
                "--dry-run",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "dry-run" in out
    assert not (temp_home / "state.db").exists()

    monkeypatch.setattr(
        exposure_mod,
        "fetch_search_html",
        lambda query, http=None, timeout=25.0: SEARCH_HTML,
    )
    assert (
        main(
            [
                "exposure",
                "check",
                "--query",
                "검색",
                "--url",
                "https://blog.naver.com/demo-blog/101",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "rank=2" in out
    assert (temp_home / "state.db").exists()

    assert main(["exposure", "check", "--query", "검색"]) == 1
    err = capsys.readouterr().err
    assert "no_target_url" in err
