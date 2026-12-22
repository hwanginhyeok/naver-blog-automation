# ruff: noqa: BLE001, S110
from __future__ import annotations

import io
import json
import os
import sqlite3
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from . import __version__
from .browser import SELECTORS, is_loopback_endpoint
from .collectors import SourceError, fetch_source, load_sources
from .comments import (
    CommentError,
    approve_reply,
    check_comment_caps,
    classify_comment,
    comment_reply_digest,
    import_comments,
    is_polite_korean,
    queue_reply,
)
from .compose import ComposeError, compose, preview_html
from .config import DEFAULT_BLOG_ID, DEFAULT_MODEL, CommentsConfig, Config
from .content import build_prompt, parse_llm_json, validate_post_data
from .engagement import import_candidates, make_plan, vet_candidate
from .exposure import find_rank, parse_search_results
from .gate import approve, post_digest, record_verification, require_approved
from .growth import build_snapshot, import_metrics, render_report
from .media import render_cover_html
from .models import Item, Source, Topic
from .notify import notify
from .persona import extract_persona, identity_leaks, slice_for
from .publish import PublishError, PublishTarget, assert_target, editor_url, login_state
from .schedule import render_schedule
from .state import State
from .topics import pick_eligible, score_item
from .verify import CheckResult, check_post


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str = ""
    skipped: bool = False


def _check_cdp(endpoint: str, *, http: Any = None) -> Check:
    if not is_loopback_endpoint(endpoint):
        return Check(
            "cdp_endpoint",
            False,
            f"must be loopback http://127.0.0.1:<port>, got {endpoint!r}",
        )
    parts = urlsplit(endpoint)
    host = parts.hostname or ""
    port = parts.port
    url = f"{endpoint.rstrip('/')}/json/version"
    try:
        if http is None:
            import httpx

            response = httpx.get(url, timeout=0.5)
        elif callable(http) and not hasattr(http, "get"):
            response = http(url)
        else:
            try:
                response = http.get(url, timeout=0.5)
            except TypeError:
                response = http.get(url)
        status = getattr(response, "status_code", 200)
        if status is not None and int(status) >= 400:
            return Check("cdp_endpoint", False, f"unreachable {host}:{port} (status {status})")
        detail = f"reachable {host}:{port}"
        try:
            payload = response.json()
            if isinstance(payload, dict) and payload.get("Browser"):
                detail = f"reachable {host}:{port} ({payload['Browser']})"
        except Exception:
            pass
        return Check("cdp_endpoint", True, detail)
    except Exception:
        return Check("cdp_endpoint", False, f"unreachable {host}:{port}")


def _page_from_driver(driver: Any) -> Any:
    if driver is None:
        return None
    page = getattr(driver, "page", None)
    return page if page is not None else driver


def doctor(
    cfg: Config,
    state: State,
    *,
    driver: Any = None,
    http: Any = None,
) -> list[Check]:
    checks: list[Check] = []
    checks.append(
        Check(
            "config_file",
            cfg.config_path.exists(),
            str(cfg.config_path) if cfg.config_path.exists() else f"missing {cfg.config_path}",
        )
    )
    try:
        sources = load_sources(cfg.sources_path)
        checks.append(
            Check(
                "sources",
                bool(sources),
                f"{len(sources)} source(s)" if sources else "no sources in registry",
            )
        )
    except SourceError as exc:
        checks.append(Check("sources", False, str(exc)))

    checks.append(
        Check(
            "openrouter_api_key",
            bool(os.environ.get("OPENROUTER_API_KEY", "").strip()),
            "set" if os.environ.get("OPENROUTER_API_KEY", "").strip() else "missing",
        )
    )
    checks.append(
        Check(
            "model",
            bool(cfg.model) and cfg.model != DEFAULT_MODEL,
            cfg.model if cfg.model and cfg.model != DEFAULT_MODEL else "placeholder model id",
        )
    )
    state_dir = state.path.parent
    checks.append(
        Check(
            "state_dir",
            state_dir.is_dir() and os.access(state_dir, os.W_OK),
            f"writable {state_dir}"
            if state_dir.is_dir() and os.access(state_dir, os.W_OK)
            else f"not writable {state_dir}",
        )
    )
    checks.append(_check_cdp(cfg.cdp_endpoint, http=http))
    blog_configured = bool(cfg.blog_id) and cfg.blog_id != DEFAULT_BLOG_ID
    checks.append(
        Check(
            "blog_id",
            blog_configured,
            cfg.blog_id if blog_configured else "placeholder blog id",
        )
    )

    page = _page_from_driver(driver)
    if driver is not None and page is not None:
        from .publish import PublishError, PublishTarget, assert_target, login_state

        try:
            target = PublishTarget(blog_id=cfg.blog_id, cdp_endpoint=cfg.cdp_endpoint)
        except PublishError as exc:
            checks.append(Check("target_blog", False, exc.reason))
        else:
            try:
                assert_target(page, target)
            except PublishError as exc:
                checks.append(
                    Check("target_blog", False, exc.detail or exc.reason)
                )
            else:
                checks.append(Check("target_blog", True, f"matched {cfg.blog_id}"))
        login = login_state(page)
        checks.append(
            Check("login", login == "logged_in", login if login == "logged_in" else "needs_login")
        )
    else:
        if not blog_configured:
            checks.append(
                Check(
                    "target_blog",
                    False,
                    "not checked: blog id not configured",
                    skipped=True,
                )
            )
        else:
            checks.append(
                Check(
                    "target_blog",
                    False,
                    "not checked: no browser driver",
                    skipped=True,
                )
            )
        checks.append(
            Check(
                "login",
                False,
                "not checked: no browser driver",
                skipped=True,
            )
        )
    return checks


def stats(state: State) -> dict:
    drafts_by_status = {
        row["status"]: row["n"]
        for row in state.query(
            "SELECT status, COUNT(*) AS n FROM drafts GROUP BY status ORDER BY status"
        )
    }
    attempts_by_status = {
        row["status"]: row["n"]
        for row in state.query(
            "SELECT status, COUNT(*) AS n FROM publish_attempts GROUP BY status ORDER BY status"
        )
    }
    return {
        "items": state.count("items"),
        "topics": state.count("topics"),
        "drafts": state.count("drafts"),
        "drafts_by_status": drafts_by_status,
        "verifications": state.count("verifications"),
        "compose_plans": state.count("compose_plans"),
        "approvals": state.count("approvals"),
        "publish_attempts": state.count("publish_attempts"),
        "attempts_by_status": attempts_by_status,
        "outcomes": state.count("outcomes"),
        "runs": state.count("runs"),
    }


_STATUS = ("ok", "fail", "skip", "info")
_SYMBOLS = {"ok": "✓ ok", "fail": "✗ fail", "skip": "△ skip", "info": "· info"}
_PUBLISH_SELECTOR_KEYS = (
    "title_click",
    "title_text",
    "body_root",
    "body_paragraph",
    "publish_open",
    "publish_commit",
    "tag_input",
    "publish_time_now",
    "visibility_private",
    "visibility_public",
    "category_button",
    "restore_popup",
    "publish_confirm_button",
    "login_form",
    "blog_identity",
)
_FEED = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    "<rss version=\"2.0\"><channel><item>"
    "<title>예시 안내</title>"
    "<link>https://example.go.kr/news/1</link>"
    "<description>요약</description>"
    "</item></channel></rss>"
)
_PAGE_HTML = (
    "<html><body><article><a href=\"/news/2\">둘째 소식</a></article></body></html>"
)
_SEARCH_HTML = (
    "<html><body>"
    "<a href=\"https://blog.naver.com/demo-blog/123\">첫 글</a>"
    "<a href=\"https://blog.naver.com/other-blog/456\">둘째 글</a>"
    "</body></html>"
)
_POST_HTML = (
    "<div class=\"se-main-container\">"
    "<h1 class=\"se-title-text\">예시 제목</h1>"
    "<div class=\"se-component se-text\">"
    "<p class=\"se-text-paragraph\">본문 한 줄입니다.</p>"
    "</div></div>"
)


def _result(block: str, name: str, status: str, detail: str) -> dict:
    return {"block": block, "name": name, "status": status, "detail": detail}


def _ok(block: str, name: str, detail: str) -> dict:
    return _result(block, name, "ok", detail)


def _fail(block: str, name: str, detail: str) -> dict:
    return _result(block, name, "fail", detail)


def _skip(block: str, name: str, detail: str) -> dict:
    return _result(block, name, "skip", detail)


def _info(block: str, name: str, detail: str) -> dict:
    return _result(block, name, "info", detail)


def _sample_post() -> dict:
    return {
        "post_id": "selfcheck-post",
        "title": "예시 정책 안내",
        "category": "정책",
        "tags": ["정책", "안내"],
        "visibility": "private",
        "blocks": [
            {"type": "text", "text": "첫 번째 문단입니다."},
            {"type": "heading", "text": "소제목"},
            {"type": "quotation", "style": "line", "text": "인용 문장", "source": "출처 기관"},
            {"type": "image", "path": "cover.png", "alt": "표지", "caption": "설명"},
            {"type": "table", "rows": [["항목", "값"], ["a", "1"]]},
            {"type": "divider"},
        ],
        "sources": [{"title": "공식 자료", "url": "https://example.go.kr/news/1"}],
    }


class _Body:
    def __init__(self, payload: bytes) -> None:
        self.content = payload
        self.text = payload.decode("utf-8")
        self.status_code = 200

    def raise_for_status(self) -> None:
        return None


class _InlineClient:
    """Hermetic stand-in for httpx. No socket is opened."""

    def get(self, url: str) -> _Body:
        if str(url).endswith(".html"):
            return _Body(_PAGE_HTML.encode("utf-8"))
        return _Body(_FEED.encode("utf-8"))


class _ProbeLocator:
    def __init__(self, visible: bool = False) -> None:
        self._visible = visible

    def count(self) -> int:
        return 1 if self._visible else 0

    def nth(self, _index: int) -> _ProbeLocator:
        return self

    def is_visible(self) -> bool:
        return self._visible


class _ProbePage:
    def __init__(self, url: str, *, login_form: bool = False) -> None:
        self.url = url
        self._login_form = login_form

    def locator(self, selector: str) -> _ProbeLocator:
        return _ProbeLocator(selector == SELECTORS["login_form"] and self._login_form)


class _RaisingHttp:
    def get(self, url: str, *args: Any, **kwargs: Any) -> None:
        raise OSError(f"injected transport error for {url}")


@dataclass
class _Ctx:
    cfg: Config
    home: Path
    temp_cfg: Config
    state: State
    live: bool
    driver: Any
    http: Any
    caller_state: Any


def _normalize_check(item: Any, fallback: str) -> dict:
    if not isinstance(item, dict):
        return _fail(fallback, "check", "check did not return an object")
    status = item.get("status")
    block = str(item.get("block") or fallback)
    name = str(item.get("name") or "check")
    if status not in _STATUS:
        return _fail(block, name, f"bad status {status!r}")
    return _result(block, name, status, str(item.get("detail") or ""))


def _invoke(fn: Any, ctx: _Ctx) -> list[dict]:
    fallback = fn.__name__.removeprefix("_check_") or "check"
    try:
        result = fn(ctx)
    except Exception as exc:
        return [_fail(fallback, "check", f"{type(exc).__name__}: {exc}")]
    if result is None:
        return []
    items = [result] if isinstance(result, dict) else list(result)
    return [_normalize_check(item, fallback) for item in items]


def _check_collectors(_ctx: _Ctx) -> dict:
    client = _InlineClient()
    feed = fetch_source(
        Source(id="example-feed", type="rss", url="https://example.go.kr/feed.xml", official=True),
        since=None,
        client=client,  # type: ignore[arg-type]
    )
    page = fetch_source(
        Source(
            id="example-page",
            type="html",
            url="https://example.go.kr/page.html",
            item_selector="article",
            official=True,
        ),
        since=None,
        client=client,  # type: ignore[arg-type]
    )
    if not feed or not page:
        raise RuntimeError(f"parsed feed={len(feed)} html={len(page)}")
    return _ok("collectors", "parse", f"feed={len(feed)} html={len(page)}")


def _check_topics(ctx: _Ctx) -> dict:
    now = datetime.now(UTC).replace(microsecond=0).isoformat()
    item = Item(
        item_id="selfcheckitem0001",
        source_id="example-feed",
        url="https://example.go.kr/news/1",
        canonical_url="https://example.go.kr/news/1",
        title="예시 정책 안내",
        summary="공식 자료 요약",
        published_at=now,
        fetched_at=now,
        content_hash="selfcheck",
    )
    source = Source(
        id="example-feed",
        type="rss",
        url="https://example.go.kr/feed.xml",
        official=True,
        weight=1.2,
    )
    scored = score_item(item, source, ctx.temp_cfg)
    picked = pick_eligible([scored], set(), set(), ctx.temp_cfg)
    if picked is None or picked.topic_id != scored.topic_id:
        raise RuntimeError(f"not eligible score={scored.score}")
    return _ok("topics", "score", f"score={scored.score} class={scored.topic_class}")


def _check_content(ctx: _Ctx) -> list[dict]:
    topic = Topic(
        topic_id="selfcheck-topic",
        item_id="selfcheckitem0001",
        title="예시 정책 안내",
        url="https://example.go.kr/news/1",
        summary="공식 자료 요약",
    )
    messages = build_prompt(topic, ctx.temp_cfg, ["예시 지식"])
    if len(messages) < 2 or not messages[0].get("content") or not messages[1].get("content"):
        raise RuntimeError("prompt was empty")
    post = validate_post_data(parse_llm_json(json.dumps(_sample_post(), ensure_ascii=False)))
    if post.get("title") != "예시 정책 안내":
        raise RuntimeError("validated title mismatch")
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    key_check = (
        _ok("content", "llm_key", "present; not called")
        if key
        else _skip("content", "llm_key", "OPENROUTER_API_KEY unset")
    )
    return [_ok("content", "prompt", "prompt built and sample validated"), key_check]


def _check_verify(ctx: _Ctx) -> dict:
    result = check_post(_sample_post(), ctx.temp_cfg)
    if not result.passed:
        raise RuntimeError(",".join(result.reasons))
    return _ok("verify", "check_post", "sample passed")


def _check_media(ctx: _Ctx) -> dict:
    post = _sample_post()
    cover = render_cover_html(post, ctx.temp_cfg)
    preview = preview_html(post)
    out = ctx.home / "media"
    out.mkdir(parents=True, exist_ok=True)
    (out / "cover.html").write_text(cover, encoding="utf-8")
    (out / "preview.html").write_text(preview, encoding="utf-8")
    if "<html" not in cover.lower() or "<" not in preview:
        raise RuntimeError("empty media html")
    return _ok("media", "render", "cover.html and preview.html")


def _check_gate(ctx: _Ctx) -> dict:
    post = _sample_post()
    digest = post_digest(post)
    if digest != post_digest(dict(post)):
        raise RuntimeError("digest unstable")
    post_id = "selfcheck-post"
    ctx.state.save_draft(post_id, "selfcheck-topic", digest, post["title"], ctx.home / "draft.json")
    record_verification(ctx.state, post_id, CheckResult(passed=True, reasons=[]))
    approve(ctx.state, post_id, digest)
    require_approved(ctx.state, post_id)
    return _ok("gate", "approve", "digest stable and approval required")


def _check_compose(_ctx: _Ctx) -> dict:
    post = _sample_post()
    ops = compose(post)
    kinds = [item["op"] for item in ops]
    missing = [kind for kind in ("text", "heading", "quotation", "image", "table", "divider") if kind not in kinds]
    if missing:
        raise RuntimeError(f"missing ops: {','.join(missing)}")
    rejected = {
        **post,
        "blocks": [*post["blocks"], {"type": "link_card", "url": "https://example.go.kr/card"}],
    }
    try:
        compose(rejected)
    except ComposeError as exc:
        if "link_card" not in str(exc):
            raise
    else:
        raise RuntimeError("link_card was accepted")
    return _ok("compose", "blocks", f"{len(ops)} ops; link_card rejected")


def _check_publish(_ctx: _Ctx) -> dict:
    missing = [key for key in _PUBLISH_SELECTOR_KEYS if not SELECTORS.get(key)]
    if missing:
        raise RuntimeError(f"missing selectors: {','.join(missing)}")
    target = PublishTarget(blog_id="demo-blog", cdp_endpoint="http://127.0.0.1:9222")
    assert_target(_ProbePage("https://blog.naver.com/demo-blog"), target)
    if login_state(_ProbePage("https://blog.naver.com/demo-blog")) != "logged_in":
        raise RuntimeError("expected logged_in")
    if login_state(_ProbePage("https://blog.naver.com/demo-blog", login_form=True)) != "needs_login":
        raise RuntimeError("expected needs_login")
    try:
        assert_target(_ProbePage("https://blog.naver.com/other-blog"), target)
    except PublishError as exc:
        if exc.reason != "naver_target_mismatch":
            raise
    else:
        raise RuntimeError("mismatch was accepted")
    return _ok("publish", "selectors", "selector table and pure target/login guards")


def _blog_configured(cfg: Config) -> bool:
    return bool(cfg.blog_id) and cfg.blog_id != DEFAULT_BLOG_ID


def _close_quietly(driver: Any) -> None:
    close = getattr(driver, "close", None)
    if not callable(close):
        return
    try:
        close()
    except Exception:
        pass


_EDITOR_READY_SELECTORS = ("body_root", "title_click")
_EDITOR_READY_TIMEOUT_MS = 10_000
_EDITOR_READY_POLL_MS = 200


def _load_owned_editor(page: Any, blog_id: str) -> None:
    """Read-only page load of the target blog editor. No clicks and no typing."""
    from .browser import navigate

    navigate(page, editor_url(blog_id))


def _locator_is_visible(node: Any) -> bool:
    is_visible = getattr(node, "is_visible", None)
    if not callable(is_visible):
        return True
    try:
        return bool(is_visible())
    except Exception:
        return False


def _editor_anchor_visible(page: Any) -> bool:
    for key in _EDITOR_READY_SELECTORS:
        selector = SELECTORS.get(key)
        if not selector:
            continue
        try:
            locator = page.locator(selector)
            count = int(locator.count())
        except Exception:
            count = 0
        if count <= 0:
            continue
        nth = getattr(locator, "nth", None)
        for index in range(count):
            try:
                node = nth(index) if callable(nth) else locator
            except Exception:
                node = locator
            if _locator_is_visible(node):
                return True
    return False


def _wait_editor_ready(
    page: Any,
    *,
    timeout_ms: int = _EDITOR_READY_TIMEOUT_MS,
    poll_ms: int = _EDITOR_READY_POLL_MS,
) -> bool:
    if _editor_anchor_visible(page):
        return True
    wait = getattr(page, "wait_for_timeout", None)
    if not callable(wait):
        return False
    waited = 0
    attempts = 0
    max_attempts = max(1, timeout_ms // poll_ms) if poll_ms > 0 else 1
    while waited < timeout_ms and attempts < max_attempts:
        attempts += 1
        try:
            wait(poll_ms)
        except Exception:
            break
        waited += poll_ms
        if _editor_anchor_visible(page):
            return True
    return False


def _live_target(cfg: Config, page: Any) -> dict:
    if not _blog_configured(cfg):
        return _skip("publish", "target_blog", "blog id not configured")
    try:
        target = PublishTarget(blog_id=cfg.blog_id, cdp_endpoint=cfg.cdp_endpoint)
    except PublishError as exc:
        return _fail("publish", "target_blog", exc.detail or exc.reason)
    try:
        assert_target(page, target)
    except PublishError as exc:
        return _fail("publish", "target_blog", exc.detail or exc.reason)
    return _ok("publish", "target_blog", f"matched {cfg.blog_id}")


def _live_login(page: Any) -> dict:
    login = login_state(page)
    if login == "logged_in":
        return _ok("publish", "login", "logged_in")
    return _fail("publish", "login", "needs_login")


def _check_live_browser(ctx: _Ctx) -> list[dict]:
    if not ctx.live:
        return [
            _skip("publish", "cdp", "offline"),
            _skip("publish", "target_blog", "offline"),
            _skip("publish", "login", "offline"),
        ]
    cdp = _check_cdp(ctx.cfg.cdp_endpoint, http=ctx.http)
    checks = [_result("publish", "cdp", "ok" if cdp.ok else "fail", cdp.detail)]
    driver = ctx.driver
    owned = None
    if driver is None and cdp.ok:
        try:
            from .browser import attach

            owned = attach(ctx.cfg.cdp_endpoint)
            driver = owned
        except Exception as exc:
            checks.append(_fail("publish", "cdp_attach", f"{type(exc).__name__}: {exc}"))
            checks.append(_skip("publish", "target_blog", "driver not attached"))
            checks.append(_skip("publish", "login", "driver not attached"))
            return checks
    if driver is None:
        checks.append(_skip("publish", "target_blog", cdp.detail or "no driver"))
        checks.append(_skip("publish", "login", cdp.detail or "no driver"))
        return checks
    try:
        page = _page_from_driver(driver)
        if page is None:
            checks.append(_fail("publish", "target_blog", "no page"))
            checks.append(_fail("publish", "login", "no page"))
            return checks
        if owned is not None:
            try:
                _load_owned_editor(page, ctx.cfg.blog_id)
            except Exception as exc:
                checks.append(_fail("publish", "editor", f"{type(exc).__name__}: {exc}"))
                checks.append(_skip("publish", "target_blog", "editor page not loaded"))
                checks.append(_skip("publish", "login", "editor page not loaded"))
                return checks
            if not _wait_editor_ready(page):
                checks.append(_fail("publish", "editor_ready", "editor_not_ready"))
                checks.append(_skip("publish", "target_blog", "editor not ready"))
                checks.append(_skip("publish", "login", "editor not ready"))
                return checks
            checks.append(_ok("publish", "editor_ready", "editor anchor visible"))
        checks.append(_live_target(ctx.cfg, page))
        checks.append(_live_login(page))
        return checks
    finally:
        if owned is not None:
            _close_quietly(owned)


def _configured_state_file(cfg: Config, state: Any) -> Path | None:
    configured = Path(cfg.state_path)
    try:
        configured_resolved = configured.resolve()
    except OSError:
        configured_resolved = configured
    candidates = [configured]
    candidate = getattr(state, "path", None)
    if candidate:
        candidates.append(Path(candidate))
    seen: set[Path] = set()
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if resolved == configured_resolved and path.is_file():
            return path
    return None


def _read_user_version(path: Path) -> int:
    uri = "file:" + quote(path.resolve().as_posix(), safe="/:") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        row = conn.execute("PRAGMA user_version").fetchone()
    finally:
        conn.close()
    return int(row[0]) if row else 0


def _check_live_config(ctx: _Ctx) -> list[dict]:
    if not ctx.live:
        return []
    checks: list[dict] = []
    config_path = ctx.cfg.config_path
    if config_path.is_file():
        checks.append(_ok("ops", "config_file", str(config_path)))
    else:
        checks.append(_skip("ops", "config_file", f"absent {config_path}"))
    try:
        sources = load_sources(ctx.cfg.sources_path)
    except SourceError as exc:
        checks.append(_skip("ops", "sources", str(exc)))
    else:
        if sources:
            checks.append(_ok("ops", "sources", f"{len(sources)} source(s)"))
        else:
            checks.append(_skip("ops", "sources", "no sources"))
    state_file = _configured_state_file(ctx.cfg, ctx.caller_state)
    if state_file is None:
        checks.append(_skip("state", "live_file", "no state file"))
    else:
        try:
            version = _read_user_version(state_file)
        except Exception as exc:
            checks.append(_fail("state", "live_file", f"{type(exc).__name__}: {exc}"))
        else:
            checks.append(_ok("state", "live_file", f"readable schema={version}"))
    return checks


def _check_outcome(_ctx: _Ctx) -> dict:
    from .outcome import parse_post_html

    parsed = parse_post_html(_POST_HTML)
    if parsed.get("title") != "예시 제목" or "본문 한 줄입니다." not in parsed.get("paragraphs", []):
        raise RuntimeError(f"unexpected parse: {parsed.get('title')!r}")
    return _ok("outcome", "parse_html", "title and paragraph")


def _check_persona(_ctx: _Ctx) -> dict:
    samples = (
        "오늘은 신청 절차를 정리해 봤어요. 필요한 서류만 적었어요.",
        "다음 단계는 접수 후에 확인하면 됩니다. 결과도 안내할게요.",
    )
    profile = extract_persona(samples, name="selfcheck", identity_terms=["demo-handle"])
    if profile.sample_count != 2:
        raise RuntimeError(f"sample_count={profile.sample_count}")
    if not identity_leaks("이 글은 demo-handle 입니다.", profile):
        raise RuntimeError("identity leak was not detected")
    if identity_leaks("이 글은 안내입니다.", profile):
        raise RuntimeError("clean text was flagged")
    comment_slice = slice_for(profile, "comment")
    blog_slice = slice_for(profile, "blog")
    if "structure_habits" in comment_slice or "structure_habits" not in blog_slice:
        raise RuntimeError("persona slice mismatch")
    return _ok("persona", "extract", "deterministic extract, leak guard, slice")


def _check_comments(ctx: _Ctx) -> dict:
    if classify_comment("이 절차는 어떻게 신청하나요?") != "question":
        raise RuntimeError("classify failed")
    if classify_comment("홍보 https://spam.example/a") != "spam":
        raise RuntimeError("spam classify failed")
    if not is_polite_korean("안내해 드릴게요."):
        raise RuntimeError("polite check failed")
    tight = ctx.temp_cfg.model_copy(update={"comments": CommentsConfig(max_pending=0)})
    try:
        check_comment_caps(ctx.state, tight)
    except CommentError as exc:
        if exc.reason != "comment_backlog_cap_reached":
            raise
    else:
        raise RuntimeError("cap did not trip")
    post_url = "https://example.go.kr/posts/1"
    text = "확인해 드릴게요."
    imported = import_comments(
        ctx.state,
        [
            {
                "comment_id": "c-selfcheck",
                "post_url": post_url,
                "author": "reader",
                "text": "이 절차는 어떻게 신청하나요?",
            }
        ],
    )
    if imported["imported"] != 1:
        raise RuntimeError(f"import={imported}")
    row = queue_reply(ctx.state, "c-selfcheck", text, post_url=post_url)
    expected = comment_reply_digest("c-selfcheck", post_url, text)
    if row["digest"] != expected:
        raise RuntimeError("reply digest mismatch")
    approved = approve_reply(ctx.state, row["reply_id"], row["digest"])
    if approved["status"] != "approved":
        raise RuntimeError(approved["status"])
    check_comment_caps(ctx.state, ctx.temp_cfg)
    return _ok("comments", "queue", "classify, queue, approve, caps")


def _check_exposure(_ctx: _Ctx) -> dict:
    results = parse_search_results(_SEARCH_HTML)
    rank = find_rank(results, "https://m.blog.naver.com/demo-blog/123")
    if rank != 1:
        raise RuntimeError(f"rank={rank}")
    return _ok("exposure", "rank", "demo-blog/123 rank=1")


def _check_growth(ctx: _Ctx) -> dict:
    imported = import_metrics(
        ctx.state,
        [
            {
                "date": "2026-01-05",
                "url": "https://example.go.kr/news/1",
                "title": "예시",
                "views": 3,
                "likes": 1,
                "comments": 0,
            }
        ],
    )
    if imported != 1:
        raise RuntimeError(f"imported={imported}")
    snapshot = build_snapshot(ctx.state, day="2026-01-05", days=30)
    rendered = {
        fmt: render_report(snapshot, fmt) for fmt in ("markdown", "html", "json")
    }
    empty = [fmt for fmt, text in rendered.items() if not str(text).strip()]
    if empty:
        raise RuntimeError(f"empty report: {','.join(empty)}")
    return _ok("growth", "report", "metrics, snapshot, markdown/html/json")


def _check_engagement(ctx: _Ctx) -> dict:
    today = date.today().isoformat()
    status, reason = vet_candidate({"blog_id": "", "url": ""})
    if status != "dropped" or reason != "blank":
        raise RuntimeError(f"vet blank -> {status}:{reason}")
    row = {
        "blog_id": "demo-neighbor",
        "url": "https://blog.naver.com/demo-neighbor",
        "last_post_at": today,
        "latest_post_url": "https://blog.naver.com/demo-neighbor/1",
        "latest_post_title": "예시 글",
        "posts_last_30d": 6,
        "posts_per_day_max": 1,
        "neighbor_count": 10,
        "tags": ["정책"],
    }
    kept, kept_reason = vet_candidate(row, today=today)
    if kept != "pool":
        raise RuntimeError(f"vet pool -> {kept}:{kept_reason}")
    count = import_candidates(ctx.state, [row], today=today)
    if count != 1:
        raise RuntimeError(f"imported={count}")
    plan = make_plan(ctx.state, today, cfg=ctx.temp_cfg)
    if not plan.get("actions"):
        raise RuntimeError("plan was empty")
    return _ok("engagement", "plan", f"actions={len(plan['actions'])}")


def _check_state(ctx: _Ctx) -> dict:
    version = int(ctx.state.query("PRAGMA user_version")[0]["user_version"])
    if version < 2:
        raise RuntimeError(f"schema={version}")
    now = datetime.now(UTC).replace(microsecond=0).isoformat()
    item = Item(
        item_id="selfcheckstate0001",
        source_id="example-feed",
        url="https://example.go.kr/selfcheck/item",
        canonical_url="https://example.go.kr/selfcheck/item",
        title="상태 확인",
        summary="",
        published_at=now,
        fetched_at=now,
        content_hash="state",
    )
    if not ctx.state.insert_item(item):
        raise RuntimeError("insert failed")
    loaded = ctx.state.get_item(item.item_id)
    if loaded is None or loaded.canonical_url != item.canonical_url:
        raise RuntimeError("query failed")
    return _ok("state", "migrate", f"schema={version} insert/query")


def _check_schedule(ctx: _Ctx) -> dict:
    launchd = render_schedule(ctx.temp_cfg, "launchd")
    cron = render_schedule(ctx.temp_cfg, "cron")
    if not launchd.strip() or not cron.strip():
        raise RuntimeError("empty schedule")
    return _ok("schedule", "template", "launchd and cron")


def _check_notify(ctx: _Ctx) -> dict:
    saved = os.environ.pop("NOTIFY_WEBHOOK_URL", None)
    try:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            notify(ctx.temp_cfg, "selfcheck", "noop", "disabled")
    finally:
        if saved is not None:
            os.environ["NOTIFY_WEBHOOK_URL"] = saved
    return _ok("notify", "disabled", "no-op path returned")


def _check_ops(ctx: _Ctx) -> dict:
    checks = doctor(ctx.temp_cfg, ctx.state, http=_RaisingHttp())
    if not isinstance(checks, list) or not checks:
        raise RuntimeError("doctor returned nothing")
    return _ok("ops", "doctor", "injected HTTP error did not raise")


def _check_cli(_ctx: _Ctx) -> dict:
    from .cli import build_parser

    parser = build_parser()
    version_text = ""
    for action in parser._actions:
        if "--version" in getattr(action, "option_strings", ()):
            version_text = str(getattr(action, "version", "") or "")
            break
    if __version__ not in version_text:
        raise RuntimeError(f"version missing from {version_text!r}")
    selfcheck_args = parser.parse_args(["selfcheck", "--json"])
    login_args = parser.parse_args(["login-check", "--json"])
    if selfcheck_args.command != "selfcheck" or not selfcheck_args.json:
        raise RuntimeError("selfcheck parser")
    if login_args.command != "login-check" or not login_args.json:
        raise RuntimeError("login-check parser")
    return _ok("cli", "parser", f"version {__version__}")


def _check_review_place(_ctx: _Ctx) -> dict:
    return _info(
        "review_place",
        "scope",
        "not included in public automation",
    )


def _capability_checks() -> tuple[Any, ...]:
    return (
        _check_collectors,
        _check_topics,
        _check_content,
        _check_verify,
        _check_media,
        _check_gate,
        _check_compose,
        _check_publish,
        _check_outcome,
        _check_persona,
        _check_comments,
        _check_exposure,
        _check_growth,
        _check_engagement,
        _check_state,
        _check_schedule,
        _check_notify,
        _check_ops,
        _check_cli,
        _check_review_place,
        _check_live_browser,
        _check_live_config,
    )


def selfcheck(
    cfg: Config,
    state: Any,
    *,
    live: bool = False,
    driver: Any = None,
    http: Any = None,
) -> dict:
    """Hermetic capability report. Functional checks use a private temp home.

    The passed state and cfg.home are not written. Live mode adds read-only
    config/state/CDP diagnostics. An owned attach loads the blog editor URL
    and waits for a visible editor anchor (`publish.editor_ready`) before
    target and login, and skips those checks when the editor is not ready; an
    injected driver is not navigated and keeps the current checks.
    """
    with tempfile.TemporaryDirectory(prefix="nba-selfcheck-") as tmp:
        home = Path(tmp)
        temp_cfg = Config(home=home, keywords=["예시"])
        with State(home / "state.db") as temp_state:
            ctx = _Ctx(
                cfg=cfg,
                home=home,
                temp_cfg=temp_cfg,
                state=temp_state,
                live=bool(live),
                driver=driver,
                http=http,
                caller_state=state,
            )
            checks: list[dict] = []
            for fn in _capability_checks():
                checks.extend(_invoke(fn, ctx))
    ok = not any(item["status"] == "fail" for item in checks)
    return {"version": __version__, "live": bool(live), "ok": ok, "checks": checks}


def format_selfcheck(report: dict) -> str:
    counts = {status: 0 for status in _STATUS}
    lines: list[str] = []
    for check in report.get("checks", []):
        status = str(check.get("status") or "")
        counts[status] = counts.get(status, 0) + 1
        symbol = _SYMBOLS.get(status, status)
        lines.append(f"{symbol}  {check.get('block')}.{check.get('name')}  {check.get('detail')}")
    lines.append(
        "summary: "
        f"ok={counts.get('ok', 0)} fail={counts.get('fail', 0)} "
        f"skip={counts.get('skip', 0)} info={counts.get('info', 0)}"
    )
    return "\n".join(lines)


def _login_error(blog_id: str, detail: str) -> dict:
    return {"ok": False, "state": "error", "blog_id": blog_id, "detail": detail}


def _login_check_impl(cfg: Config, *, driver: Any = None, http: Any = None) -> dict:
    blog_id = str(getattr(cfg, "blog_id", "") or "")
    endpoint = str(getattr(cfg, "cdp_endpoint", "") or "")
    if not is_loopback_endpoint(endpoint):
        return _login_error(blog_id, "cdp_endpoint_not_loopback")
    owned = None
    if driver is None:
        cdp = _check_cdp(endpoint, http=http)
        if not cdp.ok:
            return _login_error(blog_id, cdp.detail or "cdp unreachable")
        from .browser import attach

        owned = attach(endpoint)
        driver = owned
    try:
        page = _page_from_driver(driver)
        if page is None:
            return _login_error(blog_id, "no page")
        if owned is not None:
            _load_owned_editor(page, blog_id)
        login = login_state(page)
        if login != "logged_in":
            return {
                "ok": False,
                "state": "needs_login",
                "blog_id": blog_id,
                "detail": "needs_login",
            }
        try:
            target = PublishTarget(blog_id=blog_id, cdp_endpoint=endpoint)
            assert_target(page, target)
        except PublishError as exc:
            return _login_error(blog_id, exc.detail or exc.reason)
        if owned is not None and not _wait_editor_ready(page):
            return _login_error(blog_id, "editor_ready_timeout")
        return {"ok": True, "state": "logged_in", "blog_id": blog_id, "detail": f"matched {blog_id}"}
    finally:
        if owned is not None:
            _close_quietly(owned)


def login_check(cfg: Config, *, driver: Any = None, http: Any = None) -> dict:
    """Read-only login and target check.

    An owned attach loads editor_url(blog_id), reads the session and target,
    then requires a visible editor anchor within the bounded wait before
    reporting logged_in. An injected driver is not navigated. Never opens a
    login form, types, clicks, publishes, or writes state (the editor URL load
    is a normal GET; the live page may keep its own autosave state).
    """
    blog_id = str(getattr(cfg, "blog_id", "") or "")
    try:
        return _login_check_impl(cfg, driver=driver, http=http)
    except Exception as exc:
        return _login_error(blog_id, f"{type(exc).__name__}: {exc}")
