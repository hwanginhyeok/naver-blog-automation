from __future__ import annotations

import json
from types import SimpleNamespace

from naver_blog_automation.cli import main
from naver_blog_automation.ops import Check, selfcheck
from naver_blog_automation.publish import editor_url


def _by_name(report: dict) -> dict[tuple[str, str], dict]:
    return {(item["block"], item["name"]): item for item in report["checks"]}


class _Locator:
    def __init__(self, visible: bool = False) -> None:
        self.visible = visible

    def count(self) -> int:
        return 1 if self.visible else 0

    def nth(self, _index: int) -> _Locator:
        return self

    def is_visible(self) -> bool:
        return self.visible


class _Page:
    def __init__(
        self,
        url: str,
        *,
        login_form: bool = False,
        land_on: str | None = None,
        editor_ready: bool = True,
        editor_after: int | None = None,
    ) -> None:
        self.url = url
        self.login_form = login_form
        self.land_on = land_on
        self.editor_ready = editor_ready
        self.editor_after = editor_after
        self.polls = 0
        self.gotos: list[str] = []

    def locator(self, selector: str) -> _Locator:
        if "password" in selector:
            return _Locator(self.login_form)
        if selector == ".se-content":
            if self.editor_after is not None and self.polls >= self.editor_after:
                return _Locator(True)
            return _Locator(self.editor_ready)
        return _Locator(False)

    def wait_for_timeout(self, _timeout_ms: int = 0) -> None:
        self.polls += 1

    def goto(self, url: str, **_kwargs: object) -> None:
        self.gotos.append(url)
        self.url = self.land_on if self.land_on is not None else url


def test_selfcheck_cli_json_and_human_are_hermetic(temp_home, capsys):
    assert main(["selfcheck", "--json"]) == 0
    raw = capsys.readouterr().out
    assert "summary:" not in raw
    report = json.loads(raw)
    assert report["ok"] is True
    assert report["live"] is False
    assert set(report) == {"version", "live", "ok", "checks"}
    blocks = {item["block"] for item in report["checks"]}
    assert {
        "collectors",
        "topics",
        "content",
        "verify",
        "media",
        "gate",
        "compose",
        "publish",
        "outcome",
        "persona",
        "comments",
        "exposure",
        "growth",
        "engagement",
        "state",
        "schedule",
        "notify",
        "ops",
        "cli",
        "review_place",
    } <= blocks
    for item in report["checks"]:
        assert set(item) == {"block", "name", "status", "detail"}
        assert item["status"] in {"ok", "fail", "skip", "info"}
    found = _by_name(report)
    assert found["content", "llm_key"]["status"] == "skip"
    assert found["publish", "cdp"]["status"] == "skip"
    assert found["publish", "target_blog"]["status"] == "skip"
    assert found["publish", "login"]["status"] == "skip"
    assert found["review_place", "scope"]["status"] == "info"
    assert list(temp_home.iterdir()) == []

    assert main(["selfcheck"]) == 0
    text = capsys.readouterr().out
    assert "✓ ok" in text
    assert "△ skip" in text
    assert "· info" in text
    assert "✗ fail" not in text
    assert "summary:" in text
    assert list(temp_home.iterdir()) == []


def test_selfcheck_failure_flips_ok_and_exit_code(temp_home, monkeypatch, capsys):
    def forced(_ctx):
        return {
            "block": "verify",
            "name": "check_post",
            "status": "fail",
            "detail": "forced",
        }

    monkeypatch.setattr("naver_blog_automation.ops._check_verify", forced)
    assert main(["selfcheck", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False
    assert _by_name(report)["verify", "check_post"]["detail"] == "forced"
    assert _by_name(report)["collectors", "parse"]["status"] == "ok"
    assert list(temp_home.iterdir()) == []


def test_selfcheck_live_driver_outcomes(cfg_factory, monkeypatch):
    cfg = cfg_factory(blog_id="demo-blog", cdp_endpoint="http://127.0.0.1:9222")
    monkeypatch.setattr(
        "naver_blog_automation.ops._check_cdp",
        lambda *_args, **_kwargs: Check("cdp_endpoint", True, "reachable 127.0.0.1:9222"),
    )

    def navigate(*_args, **_kwargs):
        raise AssertionError("injected driver was navigated")

    monkeypatch.setattr("naver_blog_automation.browser.navigate", navigate)

    def page(url: str, *, login_form: bool = False):
        return SimpleNamespace(page=_Page(url, login_form=login_form))

    logged_in = selfcheck(cfg, SimpleNamespace(path=cfg.state_path), live=True, driver=page("https://blog.naver.com/demo-blog"))
    assert logged_in["ok"] is True
    assert logged_in["live"] is True
    found = _by_name(logged_in)
    assert found["publish", "cdp"]["status"] == "ok"
    assert found["publish", "target_blog"]["status"] == "ok"
    assert found["publish", "login"]["status"] == "ok"

    needs_login = selfcheck(
        cfg,
        SimpleNamespace(path=cfg.state_path),
        live=True,
        driver=page("https://blog.naver.com/demo-blog", login_form=True),
    )
    assert needs_login["ok"] is False
    assert _by_name(needs_login)["publish", "login"]["status"] == "fail"
    assert _by_name(needs_login)["publish", "target_blog"]["status"] == "ok"

    mismatch = selfcheck(
        cfg,
        SimpleNamespace(path=cfg.state_path),
        live=True,
        driver=page("https://blog.naver.com/other-blog"),
    )
    assert mismatch["ok"] is False
    assert _by_name(mismatch)["publish", "target_blog"]["status"] == "fail"
    assert _by_name(mismatch)["publish", "login"]["status"] == "ok"


def test_selfcheck_owned_driver_loads_editor(cfg_factory, monkeypatch):
    cfg = cfg_factory(blog_id="demo-blog", cdp_endpoint="http://127.0.0.1:9222")
    loaded = editor_url("demo-blog")
    assert loaded == "https://blog.naver.com/demo-blog/postwrite"
    monkeypatch.setattr(
        "naver_blog_automation.ops._check_cdp",
        lambda *_args, **_kwargs: Check("cdp_endpoint", True, "reachable 127.0.0.1:9222"),
    )
    closed: list[bool] = []

    def run(page: _Page) -> dict:
        closed.clear()

        class _Tab:
            def __init__(self) -> None:
                self.page = page

            def close(self) -> None:
                closed.append(True)

        monkeypatch.setattr("naver_blog_automation.browser.attach", lambda _endpoint: _Tab())
        report = selfcheck(cfg, SimpleNamespace(path=cfg.state_path), live=True)
        assert closed == [True]
        assert page.gotos == [loaded]
        return report

    logged_in = run(_Page("about:blank"))
    assert logged_in["ok"] is True
    found = _by_name(logged_in)
    assert found["publish", "cdp"]["status"] == "ok"
    assert found["publish", "target_blog"]["status"] == "ok"
    assert found["publish", "login"]["status"] == "ok"

    needs_login = run(_Page("about:blank", login_form=True))
    assert needs_login["ok"] is False
    found = _by_name(needs_login)
    assert found["publish", "login"]["status"] == "fail"
    assert found["publish", "login"]["detail"] == "needs_login"
    assert found["publish", "target_blog"]["status"] == "ok"

    mismatch = run(_Page("about:blank", land_on="https://blog.naver.com/other-blog"))
    assert mismatch["ok"] is False
    found = _by_name(mismatch)
    assert found["publish", "target_blog"]["status"] == "fail"
    assert found["publish", "login"]["status"] == "ok"


def test_selfcheck_owned_driver_requires_editor_ready(cfg_factory, monkeypatch):
    cfg = cfg_factory(blog_id="demo-blog", cdp_endpoint="http://127.0.0.1:9222")
    monkeypatch.setattr(
        "naver_blog_automation.ops._check_cdp",
        lambda *_args, **_kwargs: Check("cdp_endpoint", True, "reachable 127.0.0.1:9222"),
    )

    def run(page: _Page) -> dict:
        class _Tab:
            def __init__(self) -> None:
                self.page = page

            def close(self) -> None:
                pass

        monkeypatch.setattr("naver_blog_automation.browser.attach", lambda _endpoint: _Tab())
        return selfcheck(cfg, SimpleNamespace(path=cfg.state_path), live=True)

    page = _Page("about:blank", editor_ready=False)
    report = run(page)
    assert report["ok"] is False
    found = _by_name(report)
    assert found["publish", "editor_ready"]["status"] == "fail"
    assert found["publish", "editor_ready"]["detail"] == "editor_not_ready"
    assert found["publish", "target_blog"]["status"] == "skip"
    assert found["publish", "login"]["status"] == "skip"
    assert 0 < page.polls <= 50

    ready = _Page("about:blank", editor_ready=False, editor_after=1)
    report = run(ready)
    assert report["ok"] is True
    found = _by_name(report)
    assert found["publish", "editor_ready"]["status"] == "ok"
    assert found["publish", "target_blog"]["status"] == "ok"
    assert found["publish", "login"]["status"] == "ok"
    assert ready.polls == 1


def test_selfcheck_live_unreachable_does_not_attach(cfg_factory, monkeypatch):
    cfg = cfg_factory(blog_id="demo-blog", cdp_endpoint="http://127.0.0.1:9222")
    monkeypatch.setattr(
        "naver_blog_automation.ops._check_cdp",
        lambda *_args, **_kwargs: Check("cdp_endpoint", False, "unreachable 127.0.0.1:9222"),
    )

    def attach(_endpoint):
        raise AssertionError("attach called")

    def navigate(*_args, **_kwargs):
        raise AssertionError("navigate called")

    monkeypatch.setattr("naver_blog_automation.browser.attach", attach)
    monkeypatch.setattr("naver_blog_automation.browser.navigate", navigate)
    report = selfcheck(cfg, SimpleNamespace(path=cfg.state_path), live=True)
    assert report["ok"] is False
    found = _by_name(report)
    assert found["publish", "cdp"]["status"] == "fail"
    assert found["publish", "target_blog"]["status"] == "skip"
    assert found["publish", "login"]["status"] == "skip"
    assert ("publish", "cdp_attach") not in found


def test_login_check_cli_json_and_human(temp_home, monkeypatch, capsys):
    monkeypatch.setenv("NAVER_BLOG_ID", "demo-blog")
    monkeypatch.setenv("NAVER_CDP_ENDPOINT", "http://127.0.0.1:9222")
    opened: list[object] = []

    class _Tab:
        def __init__(self, page: _Page) -> None:
            self.page = page
            self.closed = False

        def close(self) -> None:
            self.closed = True

    def install(page: _Page, *, reachable: bool = True) -> None:
        opened.clear()

        def attach(_endpoint: str) -> _Tab:
            tab = _Tab(page)
            opened.append(tab)
            return tab

        monkeypatch.setattr("naver_blog_automation.browser.attach", attach)
        monkeypatch.setattr(
            "naver_blog_automation.ops._check_cdp",
            lambda *_args, **_kwargs: Check(
                "cdp_endpoint",
                reachable,
                "reachable 127.0.0.1:9222" if reachable else "unreachable 127.0.0.1:9222",
            ),
        )

    install(_Page("about:blank"))
    assert main(["login-check", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["state"] == "logged_in"
    assert payload["blog_id"] == "demo-blog"
    assert opened[0].closed is True
    assert opened[0].page.gotos == [editor_url("demo-blog")]

    install(_Page("about:blank", login_form=True))
    assert main(["login-check"]) == 1
    assert capsys.readouterr().out.strip() == "needs_login demo-blog"
    assert opened[0].closed is True
    assert opened[0].page.gotos == [editor_url("demo-blog")]

    install(_Page("about:blank", land_on="https://blog.naver.com/other-blog"))
    assert main(["login-check"]) == 1
    assert capsys.readouterr().out.startswith("error:")
    assert opened[0].closed is True
    assert opened[0].page.gotos == [editor_url("demo-blog")]

    def attach(_endpoint: str) -> _Tab:
        raise AssertionError("attach called")

    monkeypatch.setattr("naver_blog_automation.browser.attach", attach)
    monkeypatch.setenv("NAVER_CDP_ENDPOINT", "http://192.168.1.2:9222")
    assert main(["login-check", "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["state"] == "error"
    assert payload["detail"] == "cdp_endpoint_not_loopback"
    assert list(temp_home.iterdir()) == []


def test_login_check_owned_requires_editor_ready(temp_home, monkeypatch, capsys):
    monkeypatch.setenv("NAVER_BLOG_ID", "demo-blog")
    monkeypatch.setenv("NAVER_CDP_ENDPOINT", "http://127.0.0.1:9222")
    monkeypatch.setattr(
        "naver_blog_automation.ops._check_cdp",
        lambda *_args, **_kwargs: Check("cdp_endpoint", True, "reachable 127.0.0.1:9222"),
    )
    pages: dict[str, _Page] = {}
    current: list[_Tab] = []

    class _Tab:
        def __init__(self, page: _Page) -> None:
            self.page = page
            self.closed = False

        def close(self) -> None:
            self.closed = True

    def attach(_endpoint: str) -> _Tab:
        tab = _Tab(pages["page"])
        current.clear()
        current.append(tab)
        return tab

    monkeypatch.setattr("naver_blog_automation.browser.attach", attach)

    never = _Page("about:blank", editor_ready=False)
    pages["page"] = never
    assert main(["login-check", "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["state"] == "error"
    assert payload["detail"] == "editor_ready_timeout"
    assert 0 < never.polls <= 50
    assert current[0].closed is True
    assert never.gotos == [editor_url("demo-blog")]

    delayed = _Page("about:blank", editor_ready=False, editor_after=1)
    pages["page"] = delayed
    assert main(["login-check", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["state"] == "logged_in"
    assert payload["blog_id"] == "demo-blog"
    assert delayed.polls == 1
    assert current[0].closed is True
    assert list(temp_home.iterdir()) == []
