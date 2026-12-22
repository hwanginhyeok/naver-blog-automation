# ruff: noqa: BLE001, S110, S112
from __future__ import annotations

import copy
import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from urllib.parse import quote as url_quote

from bs4 import BeautifulSoup

from .config import Config, default_home
from .models import Outcome, PublishAttempt, utc_now_iso
from .publish import compare_readback, expected_readback, normalize_tag, normalize_text


class OutcomeError(Exception):
    pass


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _image_id(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("data-source") or value.get("src") or value.get("name") or ""
    text = str(value or "")
    if not text:
        return ""
    parsed = urlsplit(text)
    name = Path(parsed.path).name if parsed.path else text
    return normalize_text(name or text)


def _normalize_observed(raw: dict, *, default_visibility: str = "") -> dict:
    data = raw if isinstance(raw, dict) else {}
    quotations = []
    for quote in data.get("quotations", []) or []:
        if not isinstance(quote, dict):
            continue
        quotations.append(
            {
                "style": str(quote.get("style", "line") or "line"),
                "text": normalize_text(quote.get("text", "")),
                "source": normalize_text(quote.get("source", "")),
            }
        )
    tables = []
    for table in data.get("tables", []) or []:
        if not isinstance(table, list):
            continue
        tables.append(
            [
                [normalize_text(cell) for cell in row]
                for row in table
                if isinstance(row, list)
            ]
        )
    raw_images = data.get("images", []) or []
    images: list[str] = []
    captions: list[str] = []
    has_captions = "image_captions" in data
    raw_captions = data.get("image_captions") if has_captions else None
    if not isinstance(raw_captions, list):
        raw_captions = []
    for index, item in enumerate(raw_images):
        identifier = _image_id(item)
        if not identifier:
            continue
        images.append(identifier)
        if has_captions:
            text = raw_captions[index] if index < len(raw_captions) else ""
            captions.append(normalize_text(text))
    observed = {
        "title": normalize_text(data.get("title", "")),
        "sequence": [str(item) for item in (data.get("sequence", []) or []) if str(item)],
        "paragraphs": [
            normalize_text(item)
            for item in (data.get("paragraphs", []) or [])
            if normalize_text(item)
        ],
        "headings": [
            normalize_text(item)
            for item in (data.get("headings", []) or [])
            if normalize_text(item)
        ],
        "images": images,
        "quotations": quotations,
        "tables": tables,
        "tags": [
            normalize_tag(item)
            for item in (data.get("tags", []) or [])
            if normalize_tag(item)
        ],
        "visibility": str(data.get("visibility") or default_visibility or ""),
        "category": normalize_text(data.get("category", "")),
    }
    if has_captions:
        observed["image_captions"] = captions
    return observed


COMPONENT_SEQUENCE_KINDS = {
    "se-text": "text",
    "se-sectionTitle": "heading",
    "se-quotation": "quotation",
    "se-image": "image",
    "se-table": "table",
    "se-horizontalLine": "divider",
}

CONTENT_FRAME_CLASSES = ("se-main-container", "se-title-text")
CONTENT_FRAME_TIMEOUT_MS = 12000
# Outer PostView tag anchors can render just after the content frame.
_OUTER_TAG_ATTEMPTS = 8
_OUTER_TAG_POLL_MS = 250


def _clean_text(node: Any) -> str:
    if node is None:
        return ""
    try:
        clone = copy.copy(node)
    except Exception:
        return normalize_text(node.get_text(" ", strip=True))
    for placeholder in clone.select(".se-placeholder"):
        placeholder.decompose()
    return normalize_text(clone.get_text(" ", strip=True))


def _html_sequence(root: Any) -> list[str]:
    components = root.select(".se-component")
    sequence: list[str] = []
    if components:
        for node in components:
            classes = set(node.get("class") or [])
            btype = ""
            for class_name, mapped in COMPONENT_SEQUENCE_KINDS.items():
                if class_name in classes:
                    btype = mapped
                    break
            if not btype:
                continue
            if btype in ("text", "heading") and not _clean_text(node):
                continue
            sequence.append(btype)
        return sequence
    for node in root.find_all(True):
        name = (node.name or "").lower()
        if name == "h1":
            continue
        if name in ("h2", "h3"):
            if normalize_text(node.get_text(" ", strip=True)):
                sequence.append("heading")
        elif name == "p":
            if node.find_parent(["blockquote", "table"]):
                continue
            if normalize_text(node.get_text(" ", strip=True)):
                sequence.append("text")
        elif name == "blockquote":
            sequence.append("quotation")
        elif name == "img":
            sequence.append("image")
        elif name == "table":
            sequence.append("table")
        elif name == "hr":
            sequence.append("divider")
    return sequence


def _is_hidden_node(node: Any) -> bool:
    current = node
    for _ in range(64):
        if current is None or not hasattr(current, "get"):
            break
        if getattr(current, "name", None) in (None, "[document]"):
            break
        try:
            if current.has_attr("hidden"):
                return True
        except Exception:
            pass
        if str(current.get("aria-hidden", "")).lower() == "true":
            return True
        style = str(current.get("style", "")).lower().replace(" ", "")
        if "display:none" in style or "visibility:hidden" in style:
            return True
        current = getattr(current, "parent", None)
    return False


def _private_marker_visible(soup: Any) -> bool:
    for node in soup.find_all(True):
        if node.name in ("script", "style", "head", "title", "meta", "html", "body"):
            continue
        classes = node.get("class") or []
        if isinstance(classes, str):
            classes = classes.split()
        if "se-main-container" in classes:
            continue
        if node.find_parent(class_="se-main-container") is not None:
            continue
        if node.find(True) is not None:
            continue
        text = normalize_text(node.get_text(" ", strip=True))
        if text != "비공개":
            continue
        if _is_hidden_node(node):
            continue
        return True
    return False


# Real PostView tag anchors sit outside .se-main-container, so scan the whole document.
_TAG_SELECTOR = (
    ".post_tag a, a[rel=tag], a[rel='tag'], [data-tag], .se-tag, "
    "a.itemTagfont, a[href*='PostListByTagName']"
)


def _extract_tags(soup: Any) -> list[str]:
    tags: list[str] = []
    seen: set[str] = set()
    for node in soup.select(_TAG_SELECTOR):
        if node.has_attr("data-tag"):
            raw = str(node.get("data-tag") or "")
        else:
            raw = node.get_text(" ", strip=True)
        raw = str(raw).lstrip().removeprefix("#")
        value = normalize_tag(raw)
        if value and value not in seen:
            seen.add(value)
            tags.append(value)
    return tags


_IMAGE_CAPTION_SELECTOR = ".se-module-text.se-caption, .se-image-caption"


def _caption_for_image(node: Any) -> str:
    module = node.find_parent(class_="se-image") if hasattr(node, "find_parent") else None
    if module is None:
        return ""
    caption = module.select_one(_IMAGE_CAPTION_SELECTOR)
    return _clean_text(caption) if caption is not None else ""


def parse_post_html(html: str, *, default_visibility: str = "") -> dict:
    soup = BeautifulSoup(html or "", "html.parser")
    root = (
        soup.select_one(".se-main-container")
        or soup.select_one("article")
        or soup.select_one("main")
        or soup.body
        or soup
    )
    components = root.select(".se-component")

    title = ""
    for selector in ("[data-post-title]", ".se-title-text", "h1"):
        node = root.select_one(selector)
        if node is not None:
            if node.has_attr("data-post-title") and node.get("data-post-title"):
                title = str(node.get("data-post-title"))
            else:
                title = node.get_text(" ", strip=True)
            if title:
                break
    if not title:
        meta = soup.select_one('meta[property="og:title"]')
        if meta is not None and meta.get("content"):
            title = str(meta.get("content"))
    if not title:
        node = soup.find("title")
        if node is not None:
            title = node.get_text(" ", strip=True)
    if not title:
        node = root.select_one("h2, h3")
        if node is not None:
            title = node.get_text(" ", strip=True)

    paragraphs: list[str] = []
    paragraph_nodes = root.select(".se-component.se-text .se-text-paragraph:not(.se-placeholder)")
    if paragraph_nodes:
        paragraphs = [
            text
            for text in (_clean_text(node) for node in paragraph_nodes)
            if text
        ]
    elif not components:
        for node in root.find_all("p"):
            if node.find_parent(["blockquote", "table"]):
                continue
            text = normalize_text(node.get_text(" ", strip=True))
            if text:
                paragraphs.append(text)

    headings: list[str] = []
    heading_components = root.select(".se-component.se-sectionTitle")
    if heading_components:
        for module in heading_components:
            text = _clean_text(module)
            if text:
                headings.append(text)
    else:
        headings = [
            normalize_text(node.get_text(" ", strip=True))
            for node in root.select("h2, h3")
            if normalize_text(node.get_text(" ", strip=True))
        ]

    images: list[str] = []
    image_captions: list[str] = []
    image_nodes = root.select(".se-component.se-image img")
    if not image_nodes and not components:
        image_nodes = root.select("img")
    for node in image_nodes:
        source = (
            node.get("data-source")
            or node.get("data-lazy-src")
            or node.get("data-src")
            or node.get("src")
            or ""
        )
        if str(source).startswith("data:"):
            continue
        identifier = _image_id(source)
        if identifier:
            images.append(identifier)
            image_captions.append(_caption_for_image(node))

    quotations: list[dict] = []
    quote_nodes = root.select(".se-component.se-quotation")
    if not quote_nodes and not components:
        quote_nodes = root.select("blockquote")
    for node in quote_nodes:
        style = node.get("data-style") or ""
        if not style:
            classes = " ".join(node.get("class", []) or [])
            style = "corner" if "corner" in classes else "line"
        source = ""
        source_node = node.select_one(
            ".se-module-text.se-cite, .se-quotation-source, cite, [data-source]"
        )
        if source_node is not None:
            if source_node.has_attr("value") and source_node.get("value"):
                source = str(source_node.get("value"))
            elif source_node.has_attr("data-source") and source_node.get("data-source"):
                source = str(source_node.get("data-source"))
            else:
                source = _clean_text(source_node)
        for extra in node.select(".se-module-text.se-cite, .se-quotation-source, cite"):
            extra.extract()
        text_node = node.select_one(
            ".se-module-text.se-quote .se-text-paragraph, .se-quotation-text, .se-text-paragraph"
        )
        text = _clean_text(text_node) if text_node is not None else _clean_text(node)
        quotations.append(
            {
                "style": style,
                "text": text,
                "source": normalize_text(source),
            }
        )

    tables: list[list[list[str]]] = []
    table_nodes = root.select(".se-component.se-table table")
    if not table_nodes and not components:
        table_nodes = root.select("table")
    for node in table_nodes:
        rows = []
        for tr in node.select("tr"):
            cells = tr.find_all(["td", "th"])
            if cells:
                rows.append([normalize_text(cell.get_text(" ", strip=True)) for cell in cells])
        if rows:
            tables.append(rows)

    tags = _extract_tags(soup)

    visibility = ""
    meta = soup.select_one('meta[name="visibility"]')
    if meta is not None and meta.get("content"):
        visibility = str(meta.get("content"))
    if not visibility:
        for candidate in (root, soup.body):
            if candidate is not None and candidate.has_attr("data-visibility"):
                visibility = str(candidate.get("data-visibility"))
                break
    if not visibility and _private_marker_visible(soup):
        visibility = "private"
    if not visibility:
        visibility = default_visibility

    category = ""
    category_node = None
    if hasattr(root, "has_attr") and root.has_attr("data-category"):
        category_node = root
    elif hasattr(root, "select_one"):
        category_node = root.select_one("[data-category]")
    if category_node is not None and category_node.get("data-category"):
        category = str(category_node.get("data-category"))

    return {
        "title": normalize_text(title),
        "sequence": _html_sequence(root),
        "paragraphs": paragraphs,
        "headings": headings,
        "images": images,
        "image_captions": image_captions,
        "quotations": quotations,
        "tables": tables,
        "tags": tags,
        "visibility": visibility,
        "category": category,
    }


def _parse_fetch_result(result: Any) -> str:
    if isinstance(result, str):
        return result
    if isinstance(result, bytes):
        return result.decode("utf-8", errors="replace")
    if hasattr(result, "text"):
        try:
            return str(result.text)
        except Exception:
            pass
    if hasattr(result, "content"):
        return bytes(result.content).decode("utf-8", errors="replace")
    return str(result)


def _fetch_one(client: Any, url: str) -> tuple[str | None, str | None]:
    try:
        if callable(client) and not hasattr(client, "get"):
            response = client(url)
        else:
            try:
                response = client.get(url, follow_redirects=True, timeout=20.0)
            except TypeError:
                response = client.get(url)
        status = getattr(response, "status_code", 200)
        if status is not None and int(status) >= 400:
            return None, f"http_status_{status}"
        return _parse_fetch_result(response), None
    except Exception as exc:
        return None, f"{type(exc).__name__}:{exc}"


def _mobile_post_url(url: str) -> str | None:
    identity = _post_identity(url)
    if not identity:
        return None
    blog_id, log_no = identity
    blog_id = blog_id.strip()
    log_no = log_no.strip()
    if not blog_id or not log_no:
        return None
    return f"https://m.blog.naver.com/{url_quote(blog_id, safe='')}/{url_quote(log_no, safe='')}"


def _html_has_post_content(html: str) -> bool:
    if not html:
        return False
    return any(_html_has_class(html, name) for name in CONTENT_FRAME_CLASSES)


def _fetch_public_pages(url: str, http: Any) -> tuple[list[str], str | None]:
    client = http
    owned_client = False
    try:
        if client is None:
            import httpx

            client = httpx.Client(timeout=20.0, follow_redirects=True)
            owned_client = True
        pages: list[str] = []
        first_html, first_error = _fetch_one(client, url)
        if first_html is not None:
            pages.append(first_html)
            if _html_has_post_content(first_html):
                return pages, None
        mobile_url = _mobile_post_url(url)
        if not mobile_url or mobile_url == str(url).strip():
            if pages:
                return pages, None
            return [], first_error
        mobile_html, mobile_error = _fetch_one(client, mobile_url)
        if mobile_html is not None:
            pages.append(mobile_html)
            return pages, None
        if pages:
            return [], mobile_error or first_error or "fetch_failed"
        return [], first_error or mobile_error or "fetch_failed"
    finally:
        if owned_client and client is not None:
            try:
                client.close()
            except Exception:
                pass


def _fetch_public(url: str, http: Any) -> tuple[str | None, str | None]:
    pages, error = _fetch_public_pages(url, http)
    if not pages:
        return None, error
    return pages[-1], None


def _frame_content(frame: Any) -> str:
    try:
        return str(frame.content() or "")
    except Exception:
        return ""


def _html_has_class(html: str, class_name: str) -> bool:
    return bool(re.search(r'class\s*=\s*["\'][^"\']*' + re.escape(class_name), html))


def _find_content_frame(
    page: Any, *, timeout_ms: int = CONTENT_FRAME_TIMEOUT_MS, poll_ms: int = 100
) -> tuple[Any, str]:
    deadline = time.monotonic() + timeout_ms / 1000.0
    waited = 0
    while True:
        frames = list(getattr(page, "frames", []) or [])
        fallback: tuple[Any, str] | None = None
        for frame in frames:
            html = _frame_content(frame)
            if not html:
                continue
            if _html_has_class(html, CONTENT_FRAME_CLASSES[0]):
                return frame, html
            if fallback is None and _html_has_class(html, CONTENT_FRAME_CLASSES[1]):
                fallback = (frame, html)
        if fallback is not None:
            return fallback
        sleeper = getattr(page, "wait_for_timeout", None)
        if not callable(sleeper):
            return None, ""
        if time.monotonic() >= deadline or waited >= timeout_ms:
            return None, ""
        try:
            sleeper(poll_ms)
        except Exception:
            time.sleep(poll_ms / 1000.0)
        waited += poll_ms


def _post_identity(url: str) -> tuple[str, str] | None:
    parts = urlsplit(str(url).strip())
    query = {key.lower(): values for key, values in parse_qs(parts.query).items() if values}
    log_no = ""
    for key in ("logno", "log_no"):
        if query.get(key):
            log_no = query[key][0]
            break
    blog_id = ""
    for key in ("blogid", "blog_id"):
        if query.get(key):
            blog_id = query[key][0]
            break
    segments = [segment for segment in parts.path.split("/") if segment]
    if not log_no and segments and segments[-1].isdigit():
        log_no = segments[-1]
    if not blog_id and segments and segments[-1].isdigit() and len(segments) >= 2:
        blog_id = segments[-2]
    if not log_no:
        return None
    return blog_id.strip(), log_no.strip()


def _merge_page_tags(pages: list[str], raw: dict) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    last_index = len(pages) - 1
    for index, page_html in enumerate(pages):
        if index == last_index:
            page_tags = list(raw.get("tags") or [])
        else:
            page_tags = _extract_tags(BeautifulSoup(page_html or "", "html.parser"))
        for tag in page_tags:
            value = normalize_tag(tag)
            if value and value not in seen:
                seen.add(value)
                merged.append(value)
    return merged


def _already_open(target: Any, url: str) -> bool:
    current = getattr(target, "url", None)
    if not isinstance(current, str) or not current or not url:
        return False
    if current.split("#", 1)[0].rstrip("/") == str(url).split("#", 1)[0].rstrip("/"):
        return True
    left = _post_identity(current)
    right = _post_identity(url)
    return bool(left and right and left == right)


def _outer_page_tags(target: Any, frame_html: str) -> list[str]:
    outer_html = target.content() or ""
    if not outer_html or outer_html == frame_html:
        return []
    return list(parse_post_html(outer_html).get("tags") or [])


def _poll_outer_tags(target: Any, frame_html: str) -> list[str]:
    sleeper = getattr(target, "wait_for_timeout", None)
    attempts = _OUTER_TAG_ATTEMPTS if callable(sleeper) else 1
    tags: list[str] = []
    for index in range(attempts):
        tags = _outer_page_tags(target, frame_html)
        if tags or index + 1 == attempts or not callable(sleeper):
            return tags
        try:
            sleeper(_OUTER_TAG_POLL_MS)
        except Exception:
            return tags
    return tags


def wait_for_post_content_frame(
    page: Any, *, timeout_ms: int = CONTENT_FRAME_TIMEOUT_MS
) -> Any:
    if not hasattr(page, "frames"):
        return None
    frame, _html = _find_content_frame(page, timeout_ms=timeout_ms)
    return frame


def _read_via_driver(driver: Any, url: str | None, *, default_visibility: str = "") -> dict:
    if driver is None:
        raise OutcomeError("no_session")
    if isinstance(driver, dict):
        data = driver.get("observed") if "observed" in driver else driver
        return data if isinstance(data, dict) else {}
    target = driver
    if not (hasattr(target, "goto") and hasattr(target, "content")):
        page = getattr(driver, "page", None)
        if page is not None and hasattr(page, "goto") and hasattr(page, "content"):
            target = page
    if hasattr(target, "goto") and hasattr(target, "content"):
        # A second goto restarts the page and the outer-tag race.
        if url and not _already_open(target, url):
            target.goto(url, wait_until="domcontentloaded")
        html = ""
        if hasattr(target, "frames"):
            _frame, html = _find_content_frame(target)
        if html:
            observed = parse_post_html(html, default_visibility=default_visibility)
            if not observed.get("tags"):
                outer_tags = _poll_outer_tags(target, html)
                if outer_tags:
                    observed["tags"] = outer_tags
            return observed
        return parse_post_html(target.content(), default_visibility=default_visibility)
    for name in ("read", "read_post", "observe", "fetch", "readback"):
        method = getattr(driver, name, None)
        if callable(method):
            result = method(url)
            if isinstance(result, dict):
                return result
            if isinstance(result, str):
                return parse_post_html(result, default_visibility=default_visibility)
            if hasattr(result, "text"):
                return parse_post_html(
                    _parse_fetch_result(result), default_visibility=default_visibility
                )
    if callable(driver) and not hasattr(driver, "goto"):
        result = driver(url)
        if isinstance(result, dict):
            return result
        return parse_post_html(_parse_fetch_result(result), default_visibility=default_visibility)
    raise OutcomeError("driver_read_not_supported")


def _take_screenshot(driver: Any, png_path: Path) -> bool:
    if driver is None:
        return False
    png_path.parent.mkdir(parents=True, exist_ok=True)
    candidates = []
    method = getattr(driver, "screenshot", None)
    if callable(method):
        candidates.append(method)
    page = getattr(driver, "page", None)
    if page is not None and callable(getattr(page, "screenshot", None)):
        candidates.append(page.screenshot)
    save = getattr(driver, "save_screenshot", None)
    if callable(save):
        candidates.append(save)
    for candidate in candidates:
        try:
            candidate(path=str(png_path))
        except TypeError:
            try:
                candidate(str(png_path))
            except Exception:
                continue
        except Exception:
            continue
        try:
            if png_path.is_file() and png_path.stat().st_size > 0:
                return True
        except OSError:
            pass
    return False


def _write_outcome_receipt(
    receipt_dir: Path,
    post_id: str,
    payload: dict,
    driver: Any,
) -> tuple[Path, Path | None]:
    receipt_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime()) + f"-{time.time_ns() % 1000000:06d}Z"
    json_path = receipt_dir / f"{stamp}.json"
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    png_path = receipt_dir / f"{stamp}.png"
    png_saved = _take_screenshot(driver, png_path)
    return json_path, png_path if png_saved else None


def verify_outcome(
    post: dict,
    attempt: PublishAttempt,
    *,
    driver=None,
    http=None,
    receipts_dir: Path | str | None = None,
) -> Outcome:
    post_id = str(post.get("post_id") or _get(attempt, "post_id", "") or "")
    attempt_id = str(_get(attempt, "attempt_id", "") or "")
    checked_at = utc_now_iso()
    visibility = post.get("visibility", "private") or "private"
    expected = expected_readback(post)
    target_url = _get(attempt, "target_url", None)

    if receipts_dir is None:
        receipt_dir = default_home() / "receipts" / post_id
    else:
        receipt_dir = Path(receipts_dir)

    observed: dict | None = None
    unverified_reason = ""
    if visibility == "public":
        if not target_url:
            unverified_reason = "no_target_url"
        else:
            pages, error = _fetch_public_pages(str(target_url), http)
            if not pages:
                reason = error or "fetch_failed"
                if reason.startswith("http_status_"):
                    observed = _normalize_observed({}, default_visibility="public")
                    observed["mismatches"] = [f"fetch_failed:{reason}"]
                    status = "mismatch"
                else:
                    unverified_reason = reason
            else:
                raw = parse_post_html(pages[-1], default_visibility="public")
                raw["tags"] = _merge_page_tags(pages, raw)
                observed = _normalize_observed(raw, default_visibility="public")
                mismatches = compare_readback(expected, observed)
                observed["mismatches"] = mismatches
                status = "verified" if not mismatches else "mismatch"
    else:
        if driver is None:
            unverified_reason = "no_session"
        else:
            if not target_url:
                unverified_reason = "no_target_url"
            else:
                try:
                    raw = _read_via_driver(driver, str(target_url), default_visibility="")
                except Exception as exc:
                    unverified_reason = f"driver_unavailable:{type(exc).__name__}:{exc}"
                else:
                    observed = _normalize_observed(raw, default_visibility="")
                    mismatches = compare_readback(expected, observed)
                    observed["mismatches"] = mismatches
                    status = "verified" if not mismatches else "mismatch"

    if observed is None:
        return Outcome(
            post_id=post_id,
            attempt_id=attempt_id,
            status="unverified",
            observed={"reason": unverified_reason or "unverified"},
            receipt_path=None,
            checked_at=checked_at,
        )

    observed["url"] = target_url
    payload = {
        "kind": "outcome",
        "post_id": post_id,
        "attempt_id": attempt_id,
        "checked_at": checked_at,
        "status": status,
        "visibility": visibility,
        "url": target_url,
        "mismatches": observed.get("mismatches", []),
        "expected": expected,
        "observed": observed,
    }
    json_path, png_path = _write_outcome_receipt(receipt_dir, post_id, payload, driver)
    if png_path is not None:
        observed["screenshot_path"] = str(png_path)
    return Outcome(
        post_id=post_id,
        attempt_id=attempt_id,
        status=status,
        observed=observed,
        receipt_path=str(json_path),
        checked_at=checked_at,
    )


def verify_post(
    cfg: Config,
    post: dict,
    attempt: PublishAttempt,
    *,
    driver=None,
    http=None,
) -> Outcome:
    post_id = str(post.get("post_id") or _get(attempt, "post_id", "") or "")
    receipt_dir = cfg.receipts_dir / post_id
    visibility = post.get("visibility", "private") or "private"
    if visibility == "public" or driver is not None:
        return verify_outcome(
            post, attempt, driver=driver, http=http, receipts_dir=receipt_dir
        )
    from . import browser as browser_mod

    target_url = _get(attempt, "target_url", None)
    if not target_url:
        return verify_outcome(post, attempt, driver=None, http=http, receipts_dir=receipt_dir)
    work = None
    try:
        if not browser_mod.is_loopback_endpoint(cfg.cdp_endpoint):
            return verify_outcome(
                post, attempt, driver=None, http=http, receipts_dir=receipt_dir
            )
        work = browser_mod.attach(cfg.cdp_endpoint)
        page = work.page
        page.goto(str(target_url), wait_until="domcontentloaded")
        wait_for_post_content_frame(page)
        from .publish import login_state

        if login_state(page) != "logged_in":
            return verify_outcome(
                post, attempt, driver=None, http=http, receipts_dir=receipt_dir
            )
        return verify_outcome(
            post, attempt, driver=page, http=http, receipts_dir=receipt_dir
        )
    except Exception:
        return verify_outcome(
            post, attempt, driver=None, http=http, receipts_dir=receipt_dir
        )
    finally:
        if work is not None:
            work.close()
