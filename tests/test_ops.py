from __future__ import annotations

from types import SimpleNamespace

from naver_blog_automation.ops import Check, _check_cdp, doctor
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
