from __future__ import annotations

import json

import httpx

from naver_blog_automation.notify import notify


def test_notify_prints_to_stdout_without_webhook(capsys, temp_home, cfg_factory):
    notify(cfg_factory(), "post_needs_review", "제목", "내용")
    captured = capsys.readouterr()
    assert "[info] post_needs_review: 제목 - 내용" in captured.out
    assert captured.err == ""


def test_notify_webhook_payload_has_no_body_or_secrets(
    capsys, temp_home, cfg_factory, monkeypatch
):
    monkeypatch.setenv("NOTIFY_WEBHOOK_URL", "https://hooks.example.test/notify")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-api-key-value")
    cfg = cfg_factory(blog_id="demo-blog-id")
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, json={"ok": True})

    notify(
        cfg,
        "post_needs_review",
        "제목",
        "초안 준비 완료",
        level="warning",
        transport=httpx.MockTransport(handler),
    )
    assert captured["method"] == "POST"
    assert captured["url"] == "https://hooks.example.test/notify"
    assert captured["headers"]["content-type"] == "application/json"
    payload = captured["payload"]
    assert payload == {
        "event": "post_needs_review",
        "title": "제목",
        "text": "초안 준비 완료",
        "level": "warning",
    }
    blob = json.dumps(payload, ensure_ascii=False)
    assert "test-api-key-value" not in blob
    assert "demo-blog-id" not in blob
    assert "blocks" not in payload


def test_notify_webhook_failure_is_fail_soft(capsys, temp_home, cfg_factory, monkeypatch):
    monkeypatch.setenv("NOTIFY_WEBHOOK_URL", "https://hooks.example.test/notify")

    def failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    notify(
        cfg_factory(),
        "event",
        "title",
        "text",
        transport=httpx.MockTransport(failing_handler),
    )
    assert "webhook failed" in capsys.readouterr().err

    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="oops")

    notify(
        cfg_factory(),
        "event",
        "title",
        "text",
        transport=httpx.MockTransport(error_handler),
    )
    assert "webhook returned 500" in capsys.readouterr().err
