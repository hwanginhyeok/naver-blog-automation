from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import feedparser
import httpx
import yaml
from bs4 import BeautifulSoup

from .models import Item, Source, utc_now_iso
from .state import State

TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "igshid",
    "mc_cid",
    "mc_eid",
    "ref",
    "ref_src",
    "spm",
}


class SourceError(Exception):
    pass


@dataclass(frozen=True)
class RawItem:
    url: str
    title: str
    summary: str
    published_at: str | None
    source_id: str


@dataclass
class CollectResult:
    fetched: int
    new_items: list[Item]
    errors: list[str]


def load_sources(path: Path) -> list[Source]:
    source_path = Path(path)
    try:
        raw_data = yaml.safe_load(source_path.read_text(encoding="utf-8")) or {}
    except OSError as exc:
        raise SourceError(f"sources_unreadable:{source_path}") from exc
    except yaml.YAMLError as exc:
        raise SourceError(f"sources_invalid_yaml:{exc}") from exc
    if not isinstance(raw_data, dict):
        raise SourceError("sources_not_mapping")
    entries = raw_data.get("sources")
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        raise SourceError("sources_not_list")
    sources: list[Source] = []
    seen: set[str] = set()
    for entry in entries:
        try:
            source = Source.model_validate(entry)
        except Exception as exc:
            raise SourceError(f"source_invalid:{exc}") from exc
        if source.id in seen:
            raise SourceError(f"duplicate_source_id:{source.id}")
        seen.add(source.id)
        sources.append(source)
    return sources


def canonical_url(url: str) -> str:
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    host = host.removeprefix("www.")
    port = parts.port
    netloc = host
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{host}:{port}"
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    path = "" if path == "/" else path.rstrip("/")
    query_pairs = parse_qsl(parts.query, keep_blank_values=True)
    kept = [
        (key, value)
        for key, value in query_pairs
        if not key.lower().startswith("utm_") and key.lower() not in TRACKING_PARAMS
    ]
    kept.sort()
    query = urlencode(kept)
    return urlunsplit((scheme, netloc, path, query, ""))


def is_official(url: str, suffixes: Sequence[str], hosts: Sequence[str]) -> bool:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return False
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return False
    for raw_host in hosts:
        host_rule = str(raw_host).lower().strip(".")
        if host_rule and (host == host_rule or host.endswith("." + host_rule)):
            return True
    for raw_suffix in suffixes:
        suffix = str(raw_suffix).lower()
        if suffix and not suffix.startswith("."):
            suffix = "." + suffix
        if suffix and host.endswith(suffix):
            return True
    return False


def _clean_text(value: str) -> str:
    if not value:
        return ""
    text = BeautifulSoup(value, "html.parser").get_text(" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def _normalize_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _entry_published(entry: dict) -> str | None:
    for key in ("published_parsed", "updated_parsed"):
        struct = entry.get(key)
        if struct:
            try:
                dt = datetime(*struct[:6], tzinfo=UTC)
                return dt.isoformat()
            except (TypeError, ValueError):
                pass
    raw = entry.get("published") or entry.get("updated")
    if raw:
        try:
            dt = _normalize_datetime(parsedate_to_datetime(raw))
            return dt.isoformat()
        except (TypeError, ValueError):
            pass
    return None


def _fetch_feed(source: Source, response: httpx.Response, since: datetime | None) -> list[RawItem]:
    parsed = feedparser.parse(response.content)
    since_utc = _normalize_datetime(since) if since is not None else None
    items: list[RawItem] = []
    for entry in parsed.entries:
        link = str(entry.get("link") or "").strip()
        if not link:
            continue
        title = _clean_text(str(entry.get("title") or ""))
        summary = _clean_text(str(entry.get("summary") or entry.get("description") or ""))
        published_at = _entry_published(entry)
        if since_utc is not None and published_at is not None:
            try:
                published_dt = _normalize_datetime(datetime.fromisoformat(published_at))
            except ValueError:
                published_dt = None
            if published_dt is not None and published_dt < since_utc:
                continue
        items.append(
            RawItem(
                url=urljoin(source.url, link),
                title=title,
                summary=summary,
                published_at=published_at,
                source_id=source.id,
            )
        )
    return items


def _fetch_html(source: Source, response: httpx.Response, since: datetime | None) -> list[RawItem]:
    soup = BeautifulSoup(response.text, "html.parser")
    selector = source.item_selector or "a"
    nodes = soup.select(selector)
    seen: set[str] = set()
    items: list[RawItem] = []
    for node in nodes:
        anchor = node if node.name == "a" else node.find("a", href=True)
        if anchor is None:
            continue
        href = anchor.get("href")
        if not href:
            continue
        url = urljoin(source.url, str(href).strip())
        if urlsplit(url).scheme not in ("http", "https"):
            continue
        title = re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()
        if not title:
            title = re.sub(r"\s+", " ", anchor.get_text(" ", strip=True)).strip()
        canonical = canonical_url(url)
        if canonical in seen:
            continue
        seen.add(canonical)
        items.append(
            RawItem(
                url=url,
                title=title,
                summary="",
                published_at=None,
                source_id=source.id,
            )
        )
    return items


def fetch_source(
    source: Source,
    *,
    since: datetime | None,
    client: httpx.Client,
) -> list[RawItem]:
    response = client.get(source.url)
    response.raise_for_status()
    if source.type == "html":
        return _fetch_html(source, response, since)
    return _fetch_feed(source, response, since)


def collect(
    sources: Sequence[Source],
    *,
    state: State,
    since: datetime | None,
    client: httpx.Client,
    dry_run: bool = False,
) -> CollectResult:
    now = utc_now_iso()
    raw_items: list[RawItem] = []
    errors: list[str] = []
    for source in sources:
        try:
            raw_items.extend(fetch_source(source, since=since, client=client))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{source.id}:{type(exc).__name__}:{exc}")
    new_items: list[Item] = []
    seen_canonical: set[str] = set()
    for raw in raw_items:
        canonical = canonical_url(raw.url)
        if canonical in seen_canonical:
            continue
        seen_canonical.add(canonical)
        item_id = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
        content_hash = hashlib.sha256(
            (raw.title + "\n" + raw.summary).encode("utf-8")
        ).hexdigest()
        item = Item(
            item_id=item_id,
            source_id=raw.source_id,
            url=raw.url,
            canonical_url=canonical,
            title=raw.title,
            summary=raw.summary,
            published_at=raw.published_at,
            fetched_at=now,
            content_hash=content_hash,
        )
        if dry_run:
            if state.has_canonical_url(canonical):
                continue
            new_items.append(item)
        elif state.insert_item(item):
            new_items.append(item)
    return CollectResult(fetched=len(raw_items), new_items=new_items, errors=errors)
