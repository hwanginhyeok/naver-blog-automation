from __future__ import annotations

from types import SimpleNamespace

from naver_blog_automation.ops import Check, _check_cdp, doctor, login_check, selfcheck
from naver_blog_automation.publish import editor_url
from naver_blog_automation.state import State


class _Response:
    status_code = 200

    def json(self):
        return {"Browser": "Chrome/120"}


class _Http:
    def __init__(self, response=None, error=None):
        self.response = response or _Response()
        self.error = error
        self.urls = []

    def get(self, url, *args, **kwargs):
        self.urls.append(url)
        if self.error:
            raise self.error
        return self.response


class _Locator:
    def count(self):
        return 0


class _Page:
    def __init__(self, url="https://blog.naver.com/demo-blog"):
        self.url = url

    def locator(self, selector):
        return _Locator()

    def goto(self, *_args, **_kwargs):
        raise AssertionError("injected page was navigated")


def test_cdp_check_uses_json_version_and_never_raises():
    http = _Http()
    check = _check_cdp("http://127.0.0.1:9222", http=http)
    assert check.ok is True
    assert http.urls == ["http://127.0.0.1:9222/json/version"]
    assert "Chrome/120" in check.detail

    refused = _check_cdp("http://127.0.0.1:9222", http=_Http(error=OSError("refused")))
    assert refused.ok is False
    assert "unreachable" in refused.detail

    bad_status = _check_cdp(
        "http://127.0.0.1:9222", http=_Http(response=SimpleNamespace(status_code=500, json=dict))
    )
    assert bad_status.ok is False

    non_loop = _check_cdp("http://192.168.1.2:9222", http=_Http())
    assert non_loop.ok is False


def test_doctor_checks_target_and_login_with_injected_driver(cfg_factory, tmp_path):
    cfg = cfg_factory(blog_id="demo-blog", cdp_endpoint="http://127.0.0.1:9222")
    with State(tmp_path / "state.db") as state:
        checks = doctor(
            cfg,
            state,
            driver=SimpleNamespace(page=_Page()),
            http=_Http(),
        )
        by_name = {check.name: check for check in checks}
        assert by_name["cdp_endpoint"].ok is True
        assert by_name["blog_id"].ok is True
        assert by_name["target_blog"].ok is True
        assert by_name["login"].ok is True

        mismatch = doctor(
            cfg,
            state,
            driver=SimpleNamespace(page=_Page("https://blog.naver.com/other-blog")),
            http=_Http(),
        )
        by_name = {check.name: check for check in mismatch}
        assert by_name["target_blog"].ok is False


def test_doctor_without_driver_does_not_connect_and_marks_skipped(cfg_factory, tmp_path):
    cfg = cfg_factory(blog_id="demo-blog", cdp_endpoint="http://127.0.0.1:9222")
    with State(tmp_path / "state.db") as state:
        checks = doctor(cfg, state, http=_Http(error=OSError("no cdp")))
    by_name = {check.name: check for check in checks}
    assert by_name["cdp_endpoint"].ok is False
    assert by_name["target_blog"].skipped is True
    assert by_name["login"].skipped is True
    assert isinstance(by_name["login"], Check)


def test_login_check_with_fake_driver(cfg_factory):
    cfg = cfg_factory(blog_id="demo-blog", cdp_endpoint="http://127.0.0.1:9222")
    logged_in = login_check(cfg, driver=SimpleNamespace(page=_Page()))
    assert logged_in == {
        "ok": True,
        "state": "logged_in",
        "blog_id": "demo-blog",
        "detail": "matched demo-blog",
    }

    needs_login = login_check(
        cfg,
        driver=SimpleNamespace(page=_Page("https://nid.naver.com/nidlogin.login")),
    )
    assert needs_login["ok"] is False
    assert needs_login["state"] == "needs_login"
    assert needs_login["blog_id"] == "demo-blog"

    mismatch = login_check(
        cfg,
        driver=SimpleNamespace(page=_Page("https://blog.naver.com/other-blog")),
    )
    assert mismatch["ok"] is False
    assert mismatch["state"] == "error"
    assert "other-blog" in mismatch["detail"]

    http = _Http()
    refused = login_check(
        cfg_factory(blog_id="demo-blog", cdp_endpoint="http://192.168.1.2:9222"),
        driver=SimpleNamespace(page=_Page()),
        http=http,
    )
    assert refused["ok"] is False
    assert refused["state"] == "error"
    assert refused["detail"] == "cdp_endpoint_not_loopback"
    assert http.urls == []


def test_login_check_unreachable_does_not_raise(cfg_factory, monkeypatch):
    def blocked(*_args, **_kwargs):
        raise AssertionError("attach or navigate called")

    monkeypatch.setattr("naver_blog_automation.browser.attach", blocked)
    monkeypatch.setattr("naver_blog_automation.browser.navigate", blocked)
    http = _Http(error=OSError("refused"))
    cfg = cfg_factory(blog_id="demo-blog", cdp_endpoint="http://127.0.0.1:9222")
    result = login_check(cfg, http=http)
    assert result["ok"] is False
    assert result["state"] == "error"
    assert "unreachable" in result["detail"]
    assert http.urls == ["http://127.0.0.1:9222/json/version"]


class _EditorLocator:
    def __init__(self, visible: bool = False) -> None:
        self.visible = visible

    def count(self) -> int:
        return 1 if self.visible else 0

    def nth(self, _index: int) -> _EditorLocator:
        return self

    def is_visible(self) -> bool:
        return self.visible


class _OwnedPage:
    def __init__(
        self,
        url: str = "about:blank",
        *,
        editor_ready: bool = False,
        editor_after: int | None = None,
    ) -> None:
        self.url = url
        self.editor_ready = editor_ready
        self.editor_after = editor_after
        self.polls = 0

    def locator(self, selector: str) -> _EditorLocator:
        if selector == ".se-content":
            if self.editor_after is not None and self.polls >= self.editor_after:
                return _EditorLocator(True)
            return _EditorLocator(self.editor_ready)
        return _EditorLocator(False)

    def wait_for_timeout(self, _timeout_ms: int = 0) -> None:
        self.polls += 1

    def goto(self, url: str, **_kwargs: object) -> None:
        self.url = url


def test_login_check_owned_requires_editor_ready(cfg_factory, monkeypatch):
    cfg = cfg_factory(blog_id="demo-blog", cdp_endpoint="http://127.0.0.1:9222")
    monkeypatch.setattr(
        "naver_blog_automation.ops._check_cdp",
        lambda *_args, **_kwargs: Check("cdp_endpoint", True, "reachable 127.0.0.1:9222"),
    )
    pages: dict[str, _OwnedPage] = {}

    class _Tab:
        def __init__(self, page: _OwnedPage) -> None:
            self.page = page
            self.closed = False

        def close(self) -> None:
            self.closed = True

    tabs: list[_Tab] = []

    def attach(_endpoint: str) -> _Tab:
        tab = _Tab(pages["page"])
        tabs.append(tab)
        return tab

    monkeypatch.setattr("naver_blog_automation.browser.attach", attach)

    never = _OwnedPage(editor_ready=False)
    pages["page"] = never
    timeout = login_check(cfg)
    assert timeout["ok"] is False
    assert timeout["state"] == "error"
    assert timeout["detail"] == "editor_ready_timeout"
    assert 0 < never.polls <= 50
    assert never.url == editor_url("demo-blog")
    assert tabs[-1].closed is True

    delayed = _OwnedPage(editor_after=1)
    pages["page"] = delayed
    ok = login_check(cfg)
    assert ok == {
        "ok": True,
        "state": "logged_in",
        "blog_id": "demo-blog",
        "detail": "matched demo-blog",
    }
    assert delayed.polls == 1
    assert delayed.url == editor_url("demo-blog")
    assert tabs[-1].closed is True


def test_selfcheck_offline_leaves_caller_state_unchanged(cfg_factory, tmp_path):
    cfg = cfg_factory(blog_id="demo-blog", cdp_endpoint="http://127.0.0.1:9222")
    home_before = sorted(path.name for path in cfg.home.iterdir())
    db_dir = tmp_path / "caller-state"
    db_dir.mkdir()
    with State(db_dir / "state.db") as state:
        before = (db_dir / "state.db").read_bytes()
        report = selfcheck(cfg, state)
        assert report["ok"] is True
        assert report["live"] is False
        assert report["version"]
        assert (db_dir / "state.db").read_bytes() == before
    assert sorted(path.name for path in cfg.home.iterdir()) == home_before
