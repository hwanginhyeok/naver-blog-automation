# ruff: noqa: BLE001, S110
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from .browser import is_loopback_endpoint
from .collectors import SourceError, load_sources
from .config import DEFAULT_BLOG_ID, DEFAULT_MODEL, Config
from .state import State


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
