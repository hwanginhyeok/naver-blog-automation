from __future__ import annotations

import html as html_lib
import re
import time
import uuid
from typing import Any
from urllib.parse import parse_qs, quote_plus, unquote, urlsplit

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel, ConfigDict

from .config import ExposureConfig
from .models import utc_now_iso
from .notify import notify

SEARCH_URL = "https://search.naver.com/search.naver?ssc=tab.blog.all&query={query}"
BLOG_HOSTS = {"blog.naver.com", "m.blog.naver.com"}
BLOG_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
NON_BLOG_PATH_PREFIXES = ("postview", "postredirect", "postlist", "redirect")
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
    )
}


class ExposureError(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


class SearchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rank: int
    url: str
    blog_id: str
    log_no: str
    title: str = ""


class ExposureCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str
    target_url: str
    top_n: int
    rank: int | None = None
    checked_at: str = ""


def _exposure_cfg(cfg: Any) -> ExposureConfig:
    if cfg is None:
        return ExposureConfig()
    if isinstance(cfg, ExposureConfig):
        return cfg
    if hasattr(cfg, "exposure"):
        return cfg.exposure
    return ExposureConfig()


def _parse_blog_url(url: Any) -> tuple[str, str] | None:
    if not isinstance(url, str) or not url.strip():
        return None
    raw = url.strip()
    if raw.startswith("//"):
        raw = "https:" + raw
    parts = urlsplit(raw)
    host = parts.netloc.lower().split("@")[-1].split(":")[0]
    if host not in BLOG_HOSTS:
        return None
    path_parts = [unquote(part) for part in parts.path.split("/") if part]
    blog_id = ""
    log_no = ""
    if len(path_parts) >= 2 and path_parts[1].isdigit():
        blog_id, log_no = path_parts[0], path_parts[1]
    else:
        query = {key.lower(): values[-1] for key, values in parse_qs(parts.query).items() if values}
        log_no = query.get("logno") or query.get("log_no") or ""
        blog_id = query.get("blogid") or query.get("blog_id") or ""
        if not blog_id and path_parts:
            first = path_parts[0]
            if not first.lower().startswith(NON_BLOG_PATH_PREFIXES):
                blog_id = first
    if not blog_id or not log_no or not log_no.isdigit() or not BLOG_ID_RE.fullmatch(blog_id):
        return None
    return blog_id, log_no


def _canonical_url(blog_id: str, log_no: str) -> str:
    return f"https://blog.naver.com/{blog_id}/{log_no}"


def _normalize_url(url: Any) -> str:
    parsed = _parse_blog_url(url)
    if parsed:
        return _canonical_url(*parsed)
    return str(url or "").strip().rstrip("/")


def _clean_title(text: str) -> str:
    stripped = re.sub(r"<[^>]+>", "", text or "")
    return " ".join(html_lib.unescape(stripped).split())


def parse_search_results(html: str) -> list[SearchResult]:
    soup = BeautifulSoup(html or "", "html.parser")
    results: list[SearchResult] = []
    seen: dict[tuple[str, str], SearchResult] = {}
    for anchor in soup.find_all("a", href=True):
        parsed = _parse_blog_url(str(anchor.get("href") or ""))
        if parsed is None:
            continue
        blog_id, log_no = parsed
        key = (blog_id, log_no)
        title = _clean_title(anchor.get_text(" ", strip=True))
        if not title:
            title = _clean_title(str(anchor.get("title") or ""))
        if key in seen:
            if title and not seen[key].title:
                seen[key].title = title
            continue
        result = SearchResult(
            rank=len(results) + 1,
            url=_canonical_url(blog_id, log_no),
            blog_id=blog_id,
            log_no=log_no,
            title=title,
        )
        seen[key] = result
        results.append(result)
    return results


def _result_field(result: Any, name: str) -> Any:
    if isinstance(result, dict):
        return result.get(name)
    return getattr(result, name, None)


def find_rank(results: list[Any], target_url: str) -> int | None:
    parsed = _parse_blog_url(target_url)
    if parsed is not None:
        target_id, target_log = parsed
        for index, result in enumerate(results, start=1):
            log_no = str(_result_field(result, "log_no") or "")
            blog_id = str(_result_field(result, "blog_id") or "")
            if log_no == target_log and (not blog_id or not target_id or blog_id == target_id):
                return index
    normalized = _normalize_url(target_url)
    if normalized:
        for index, result in enumerate(results, start=1):
            if _normalize_url(_result_field(result, "url")) == normalized:
                return index
    return None


def fetch_search_html(query: str, http: Any = None, timeout: float = 25.0) -> str:
    url = SEARCH_URL.format(query=quote_plus(query))
    if http is not None:
        response = http.get(url, timeout=timeout)
        response.raise_for_status()
        return response.text
    with httpx.Client(timeout=timeout, follow_redirects=True, headers=HEADERS) as client:
        response = client.get(url)
        response.raise_for_status()
        return response.text


def check_query(
    state: Any,
    query: str,
    target_url: str,
    *,
    top_n: int = 30,
    http: Any = None,
) -> ExposureCheck:
    if not isinstance(top_n, int) or isinstance(top_n, bool) or top_n <= 0:
        raise ExposureError("invalid_top_n", str(top_n))
    results = parse_search_results(fetch_search_html(query, http))
    rank = find_rank(results[:top_n], target_url)
    check = ExposureCheck(
        query=query,
        target_url=target_url,
        top_n=top_n,
        rank=rank,
        checked_at=utc_now_iso(),
    )
    state.insert_exposure_check(
        uuid.uuid4().hex,
        check.query,
        check.target_url,
        check.top_n,
        check.rank,
        check.checked_at,
    )
    return check


def run_checks(
    cfg: Any,
    state: Any,
    queries: list[str],
    *,
    target_url: str | None = None,
    post_id: str | None = None,
    top_n: int | None = None,
    delay_seconds: float | None = None,
    dry_run: bool = False,
    http: Any = None,
) -> list[ExposureCheck]:
    if post_id is not None:
        attempt = state.latest_publish_attempt(post_id)
        if not attempt or not attempt.get("target_url"):
            raise ExposureError("no_target_url", str(post_id))
        target_url = attempt["target_url"]
    if not target_url:
        raise ExposureError("no_target_url")

    query_list = list(queries or [])
    if not query_list:
        draft = state.get_draft(post_id) if post_id is not None else None
        if draft is None and post_id is None:
            drafts = state.list_drafts()
            draft = drafts[-1] if drafts else None
        if draft is None or not draft.get("title"):
            raise ExposureError("no_query")
        query_list = [str(draft["title"])]

    exposure_cfg = _exposure_cfg(cfg)
    effective_top_n = exposure_cfg.top_n if top_n is None else top_n
    if not isinstance(effective_top_n, int) or isinstance(effective_top_n, bool) or effective_top_n <= 0:
        raise ExposureError("invalid_top_n", str(effective_top_n))
    delay = exposure_cfg.delay_seconds if delay_seconds is None else delay_seconds
    delay = max(0.0, float(delay))

    if dry_run:
        planned: list[ExposureCheck] = []
        for query in query_list:
            print(f"exposure dry-run: query={query!r} target_url={target_url} top_n={effective_top_n}")
            planned.append(
                ExposureCheck(
                    query=query,
                    target_url=target_url,
                    top_n=effective_top_n,
                    rank=None,
                    checked_at="",
                )
            )
        return planned

    checks: list[ExposureCheck] = []
    for index, query in enumerate(query_list):
        if index > 0 and delay > 0:
            time.sleep(delay)
        checks.append(
            check_query(state, query, target_url, top_n=effective_top_n, http=http)
        )
    missing = [check for check in checks if check.rank is None]
    if missing:
        detail = ", ".join(f"{check.query} (top_n={check.top_n})" for check in missing)
        notify(
            cfg,
            "exposure_missing",
            f"exposure missing for {len(missing)}/{len(checks)} queries",
            f"target={target_url}; missing: {detail}",
            level="warning",
        )
    return checks
