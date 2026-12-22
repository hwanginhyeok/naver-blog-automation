# ruff: noqa: BLE001, S110, S112
from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .browser import SELECTORS, is_loopback_endpoint, navigate
from .config import Config
from .gate import post_digest
from .models import Approval, PublishRecord, utc_now_iso
from .state import LockBusy, RunLock, State

ZERO_WIDTH = ("\u200b", "\u200c", "\u200d", "\ufeff")
QUOTATION_STYLES = ("line", "corner")
QUOTATION_OPTION_VALUES = {"line": "quotation_line", "corner": "quotation_corner"}
IMAGE_READY_TIMEOUT_MS = 15000
IMAGE_INSERT_TIMEOUT_MS = 5000
FILE_CHOOSER_TIMEOUT_MS = 5000
DEFAULT_TABLE_SIZE = 3
RESTORE_MARKERS = ("작성 중인 글", "이어서 작성")
EDITOR_READY_SELECTORS = (".se-documentTitle", ".se-title-text")
SUPPORTED_BLOCKS = ("text", "heading", "quotation", "image", "table", "divider")
EMOJI_RE = re.compile(
    "^(?:[\U0001f000-\U0001faff]|[\u2600-\u27bf]|[\u2b00-\u2bff])"
    "(?:\ufe0f|\u200d(?:[\U0001f000-\U0001faff]|[\u2600-\u27bf])|\U0001f3fb-\U0001f3ff)*"
)


class PublishError(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}:{detail}" if detail else reason)


def _refuse_prior_publish(state: Any, post: dict) -> None:
    attempts = state.publish_attempts(str(post.get("post_id", "")))
    for attempt in attempts:
        if attempt.get("status") == "published":
            raise PublishError("already_published", str(attempt.get("attempt_id", "")))
    blocking = [
        attempt for attempt in attempts if attempt.get("status") in ("unknown", "started")
    ]
    if blocking:
        latest = max(
            blocking,
            key=lambda attempt: (
                str(attempt.get("started_at", "")),
                str(attempt.get("attempt_id", "")),
            ),
        )
        reason = (
            "publish_outcome_unknown"
            if latest.get("status") == "unknown"
            else "publish_in_progress"
        )
        raise PublishError(reason, str(latest.get("attempt_id", "")))


@dataclass(frozen=True)
class PublishTarget:
    blog_id: str
    cdp_endpoint: str

    def __post_init__(self) -> None:
        if not str(self.blog_id or "").strip():
            raise PublishError("blog_id_required")
        if not is_loopback_endpoint(str(self.cdp_endpoint or "")):
            raise PublishError("cdp_endpoint_not_loopback", str(self.cdp_endpoint))


def normalize_text(text: Any) -> str:
    value = str(text or "")
    for char in ZERO_WIDTH:
        value = value.replace(char, "")
    value = value.replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")
    return " ".join(value.split())


def normalize_tag(tag: Any) -> str:
    value = normalize_text(tag)
    return value.removeprefix("#")


def validate_post_for_publish(post: dict) -> None:
    if not isinstance(post, dict):
        raise PublishError("invalid_post:not_object")
    if not isinstance(post.get("title"), str):
        raise PublishError("invalid_post:title")
    tags = post.get("tags", [])
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        raise PublishError("invalid_post:tags")
    visibility = post.get("visibility", "private")
    if visibility not in ("private", "public"):
        raise PublishError("invalid_post:visibility")
    blocks = post.get("blocks")
    if not isinstance(blocks, list):
        raise PublishError("invalid_block:blocks_not_list")
    for block in blocks:
        if not isinstance(block, dict):
            raise PublishError("invalid_block:not_object")
        btype = block.get("type")
        if btype not in SUPPORTED_BLOCKS:
            raise PublishError(f"unsupported_block:{btype}")
        if btype == "text":
            if not isinstance(block.get("text"), str):
                raise PublishError("invalid_block:text_fields")
        elif btype == "heading":
            if not isinstance(block.get("text"), str):
                raise PublishError("invalid_block:heading_fields")
            level = block.get("level", 2)
            if level not in (None, 2):
                raise PublishError("unsupported_heading_level", str(level))
        elif btype == "quotation":
            if not isinstance(block.get("text"), str):
                raise PublishError("invalid_block:quotation_fields")
            style = block.get("style", "line")
            if style not in QUOTATION_STYLES:
                raise PublishError("unsupported_quotation_style", str(style))
            if "source" in block and not isinstance(block.get("source"), str):
                raise PublishError("invalid_block:quotation_fields")
        elif btype == "image":
            if not isinstance(block.get("path"), str) or not block["path"]:
                raise PublishError("invalid_block:image_fields")
            for optional in ("alt", "caption"):
                if optional in block and not isinstance(block.get(optional), str):
                    raise PublishError("invalid_block:image_fields")
        elif btype == "table":
            rows = block.get("rows")
            if not isinstance(rows, list) or not rows or not all(isinstance(r, list) for r in rows):
                raise PublishError("table_rows_invalid")
            if any(not isinstance(cell, str) for row in rows for cell in row):
                raise PublishError("table_cell_not_string")
            widths = {len(row) for row in rows}
            if len(widths) != 1:
                raise PublishError("table_rows_ragged")
            columns = widths.pop()
            if columns == 0 or columns > 5:
                raise PublishError("table_too_many_columns", str(columns))


def _collapse_text_runs(sequence: list[str]) -> list[str]:
    # Real SmartEditor keeps consecutive text paragraphs in one se-text component.
    collapsed: list[str] = []
    for item in sequence:
        if item == "text" and collapsed and collapsed[-1] == "text":
            continue
        collapsed.append(item)
    return collapsed


def expected_readback(post: dict) -> dict:
    blocks = post.get("blocks", []) if isinstance(post, dict) else []
    sequence: list[str] = []
    paragraphs: list[str] = []
    headings: list[str] = []
    images: list[str] = []
    image_captions: list[str] = []
    quotations: list[dict] = []
    tables: list[list[list[str]]] = []
    for block in blocks if isinstance(blocks, list) else []:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype in SUPPORTED_BLOCKS:
            sequence.append(btype)
        if btype == "text":
            paragraphs.append(normalize_text(block.get("text", "")))
        elif btype == "heading":
            headings.append(normalize_text(block.get("text", "")))
        elif btype == "quotation":
            quotations.append(
                {
                    "style": block.get("style", "line"),
                    "text": normalize_text(block.get("text", "")),
                    "source": normalize_text(block.get("source", "")),
                }
            )
        elif btype == "image":
            images.append(Path(str(block.get("path", ""))).name)
            image_captions.append(normalize_text(block.get("caption", "")))
        elif btype == "table":
            rows = block.get("rows", [])
            tables.append(
                [
                    [normalize_text(cell) for cell in row]
                    for row in rows
                    if isinstance(row, list)
                ]
            )
    return {
        "title": normalize_text(post.get("title", "")),
        "sequence": _collapse_text_runs(sequence),
        "paragraphs": paragraphs,
        "headings": headings,
        "images": images,
        "image_captions": image_captions,
        "quotations": quotations,
        "tables": tables,
        "tags": [normalize_tag(tag) for tag in post.get("tags", [])],
        "visibility": post.get("visibility", "private"),
        "category": normalize_text(post.get("category", "")),
    }


def compare_readback(
    expected: dict, observed: dict, *, include_layer: bool = True
) -> list[str]:
    problems: list[str] = []

    def field(data: Any, key: str, default: Any) -> Any:
        return data.get(key, default) if isinstance(data, dict) else default

    if normalize_text(field(expected, "title", "")) != normalize_text(
        field(observed, "title", "")
    ):
        problems.append("title_mismatch")

    exp_sequence = _collapse_text_runs(
        [str(item) for item in field(expected, "sequence", [])]
    )
    obs_sequence = _collapse_text_runs(
        [str(item) for item in field(observed, "sequence", [])]
    )
    if exp_sequence != obs_sequence:
        problems.append(
            "sequence_mismatch:"
            f"expected={','.join(exp_sequence)},observed={','.join(obs_sequence)}"
        )

    exp_paragraphs = [normalize_text(item) for item in field(expected, "paragraphs", [])]
    obs_paragraphs = [normalize_text(item) for item in field(observed, "paragraphs", [])]
    if len(exp_paragraphs) != len(obs_paragraphs):
        problems.append(
            f"paragraph_count_mismatch:expected={len(exp_paragraphs)},observed={len(obs_paragraphs)}"
        )
    for index, (exp, obs) in enumerate(zip(exp_paragraphs, obs_paragraphs)):
        if exp != obs:
            problems.append(f"paragraph_text_mismatch:{index}")

    exp_headings = [normalize_text(item) for item in field(expected, "headings", [])]
    obs_headings = [normalize_text(item) for item in field(observed, "headings", [])]
    if len(exp_headings) != len(obs_headings):
        problems.append(
            f"heading_count_mismatch:expected={len(exp_headings)},observed={len(obs_headings)}"
        )
    for index, (exp, obs) in enumerate(zip(exp_headings, obs_headings)):
        if exp != obs:
            problems.append(f"heading_text_mismatch:{index}")

    exp_images = [normalize_text(item) for item in field(expected, "images", [])]
    obs_images = [normalize_text(item) for item in field(observed, "images", [])]
    if len(exp_images) != len(obs_images):
        problems.append(
            f"image_count_mismatch:expected={len(exp_images)},observed={len(obs_images)}"
        )
    for index, (exp, obs) in enumerate(zip(exp_images, obs_images)):
        if exp != obs:
            problems.append(f"image_order_mismatch:{index}")

    obs_has_captions = isinstance(observed, dict) and "image_captions" in observed
    exp_raw = field(expected, "image_captions", [])
    obs_raw = field(observed, "image_captions", [])
    exp_captions = [
        normalize_text(item) for item in (exp_raw if isinstance(exp_raw, list) else [])
    ]
    obs_captions = [
        normalize_text(item) for item in (obs_raw if isinstance(obs_raw, list) else [])
    ]
    # A dict from before captions existed has no key. That matches only when
    # every expected caption is empty; a real caption still has to be checked.
    if obs_has_captions or any(exp_captions):
        if not obs_has_captions:
            problems.append(
                "image_caption_count_mismatch:"
                f"expected={len(exp_captions)},observed=0"
            )
            for index, caption in enumerate(exp_captions):
                if caption:
                    problems.append(f"image_caption_missing:{index}")
        else:
            if len(exp_captions) != len(obs_captions):
                problems.append(
                    "image_caption_count_mismatch:"
                    f"expected={len(exp_captions)},observed={len(obs_captions)}"
                )
            for index, (exp, obs) in enumerate(zip(exp_captions, obs_captions)):
                if exp != obs:
                    problems.append(f"image_caption_mismatch:{index}")

    exp_quotes = field(expected, "quotations", [])
    obs_quotes = field(observed, "quotations", [])
    if len(exp_quotes) != len(obs_quotes):
        problems.append(
            f"quotation_count_mismatch:expected={len(exp_quotes)},observed={len(obs_quotes)}"
        )
    for index, (exp, obs) in enumerate(zip(exp_quotes, obs_quotes)):
        exp = exp if isinstance(exp, dict) else {}
        obs = obs if isinstance(obs, dict) else {}
        if normalize_text(exp.get("text", "")) != normalize_text(obs.get("text", "")):
            problems.append(f"quotation_text_mismatch:{index}")
        if normalize_text(exp.get("source", "")) != normalize_text(obs.get("source", "")):
            problems.append(f"quotation_source_mismatch:{index}")
        if str(exp.get("style", "line")) != str(obs.get("style", "line")):
            problems.append(f"quotation_style_mismatch:{index}")

    exp_tables = field(expected, "tables", [])
    obs_tables = field(observed, "tables", [])
    if len(exp_tables) != len(obs_tables):
        problems.append(
            f"table_count_mismatch:expected={len(exp_tables)},observed={len(obs_tables)}"
        )
    for index, (exp, obs) in enumerate(zip(exp_tables, obs_tables)):
        exp_rows = [[normalize_text(cell) for cell in row] for row in exp]
        obs_rows = [[normalize_text(cell) for cell in row] for row in obs]
        if exp_rows != obs_rows:
            problems.append(f"table_cells_mismatch:{index}")

    if not include_layer:
        return problems
    exp_tags = [normalize_tag(tag) for tag in field(expected, "tags", [])]
    obs_tags = [normalize_tag(tag) for tag in field(observed, "tags", [])]
    if exp_tags != obs_tags:
        problems.append("tags_mismatch")
    if str(field(expected, "visibility", "private")) != str(
        field(observed, "visibility", "")
    ):
        problems.append("visibility_mismatch")
    if normalize_text(field(expected, "category", "")) != normalize_text(
        field(observed, "category", "")
    ):
        problems.append("category_mismatch")
    return problems


CONTENT_READBACK_FIELDS = (
    "title",
    "sequence",
    "paragraphs",
    "headings",
    "images",
    "image_captions",
    "quotations",
    "tables",
)


def content_readback(data: dict) -> dict:
    if not isinstance(data, dict):
        data = {}
    return {
        key: data.get(key, "" if key == "title" else [])
        for key in CONTENT_READBACK_FIELDS
    }


# target / login guards


def _blog_ids_from_url(url: str) -> set[str]:
    found: set[str] = set()
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return found
    host = (parts.hostname or "").lower()
    if host.endswith(".blog.me"):
        label = host[: -len(".blog.me")]
        if label:
            found.add(label)
    query = parse_qs(parts.query)
    for key in ("blogId", "blog_id", "blogid"):
        for value in query.get(key, []):
            if value:
                found.add(value)
    path = parts.path or ""
    if host.endswith("blog.naver.com"):
        segments = [segment for segment in path.split("/") if segment]
        if segments and not segments[0].lower().endswith(".naver"):
            found.add(segments[0])
        for segment in segments:
            if segment.lower() in ("postwrite", "postlist.naver", "postview.naver"):
                continue
            if not segment.lower().endswith(".naver"):
                candidate = segment.split("?")[0]
                if candidate and not candidate.lower().startswith("post"):
                    found.add(candidate)
    return found


def _blog_ids_from_dom(page: Any) -> set[str]:
    found: set[str] = set()
    try:
        identity = page.locator(SELECTORS["blog_identity"])
        if identity.count() > 0:
            value = identity.first.get_attribute("data-blog-id")
            if value:
                found.add(value.strip())
        meta = page.locator('meta[name="blogId"], meta[name="blog-id"]')
        if meta.count() > 0:
            value = meta.first.get_attribute("content")
            if value:
                found.add(value.strip())
    except Exception:
        pass
    return found


def assert_target(page: Any, target: PublishTarget) -> None:
    if not str(target.blog_id or "").strip():
        raise PublishError("blog_id_required")
    candidates = set()
    try:
        candidates |= _blog_ids_from_url(page.url)
    except Exception:
        pass
    candidates |= _blog_ids_from_dom(page)
    if target.blog_id not in candidates:
        observed = ",".join(sorted(candidates)) or "none"
        raise PublishError(
            "naver_target_mismatch", f"expected={target.blog_id},observed={observed}"
        )


def login_state(page: Any) -> str:
    url = ""
    try:
        url = str(page.url or "")
    except Exception:
        url = ""
    lowered = url.lower()
    if "nid.naver.com" in lowered or "passport.naver.com" in lowered:
        return "needs_login"
    if re.search(r"(^|[/?&=])login([/?#&=]|$)", lowered):
        return "needs_login"
    try:
        if _visible_first(page, SELECTORS["login_form"]) is not None:
            return "needs_login"
    except Exception:
        pass
    return "logged_in"


# editor composition


def _is_visible_locator(node: Any) -> bool:
    try:
        return bool(node.is_visible())
    except Exception:
        return False


def _visible_first(page: Any, selector: str):
    locator = page.locator(selector)
    for index in range(locator.count()):
        candidate = locator.nth(index)
        if _is_visible_locator(candidate):
            return candidate
    return None


def _wait_visible(
    page: Any, selector: str, *, timeout_ms: int = 1000, poll_ms: int = 50
) -> bool:
    waited = 0
    while True:
        if _visible_first(page, selector) is not None:
            return True
        if waited >= timeout_ms:
            return False
        page.wait_for_timeout(poll_ms)
        waited += poll_ms


def _dismiss_overlays(page: Any) -> None:
    try:
        locator = page.locator(SELECTORS["panel_close"])
        for index in range(locator.count()):
            try:
                if locator.nth(index).is_visible():
                    locator.nth(index).click(timeout=1000)
            except Exception:
                continue
    except Exception:
        pass


def _restore_prompt_visible(page: Any) -> Any:
    try:
        locator = page.locator(SELECTORS["restore_popup"])
        for index in range(locator.count()):
            node = locator.nth(index)
            if not _is_visible_locator(node):
                continue
            try:
                text = node.inner_text()
            except Exception:
                text = node.text_content() or ""
            if any(marker in text for marker in RESTORE_MARKERS):
                return node
    except Exception:
        pass
    return None


def _assert_no_restore_prompt(page: Any) -> None:
    if _restore_prompt_visible(page) is not None:
        raise PublishError("restore_prompt_present")


def _cancel_restore_prompt(page: Any, popup: Any, *, timeout_ms: int = 2000) -> None:
    button = None
    try:
        candidates = popup.locator(SELECTORS["restore_cancel_button"])
        for index in range(candidates.count()):
            node = candidates.nth(index)
            if _is_visible_locator(node):
                button = node
                break
    except Exception:
        button = None
    if button is None:
        try:
            buttons = popup.locator("button")
            for index in range(buttons.count()):
                node = buttons.nth(index)
                if not _is_visible_locator(node):
                    continue
                try:
                    text = normalize_text(node.inner_text())
                except Exception:
                    text = normalize_text(node.text_content() or "")
                if text == "취소":
                    button = node
                    break
        except Exception:
            button = None
    if button is None:
        raise PublishError("restore_cancel_missing", SELECTORS["restore_popup"])
    try:
        button.click(timeout=1000)
    except Exception as exc:
        raise PublishError(
            "restore_cancel_failed", f"{type(exc).__name__}:{exc}"
        ) from exc
    waited = 0
    while _restore_prompt_visible(page) is not None:
        if waited >= timeout_ms:
            raise PublishError("restore_cancel_failed", "popup_still_visible")
        page.wait_for_timeout(50)
        waited += 50


def _editor_title_visible(page: Any) -> bool:
    for selector in EDITOR_READY_SELECTORS:
        if _visible_first(page, selector) is not None:
            return True
    return False


def wait_for_editor_ready(
    page: Any,
    *,
    timeout_ms: int = 20000,
    allow_restore_cancel: bool = False,
    poll_ms: int = 50,
    settle_ms: int = 800,
) -> None:
    deadline = time.monotonic() + timeout_ms / 1000.0
    title_since: float | None = None
    while True:
        popup = _restore_prompt_visible(page)
        if popup is not None:
            if not allow_restore_cancel:
                raise PublishError("restore_prompt_present")
            _cancel_restore_prompt(page, popup)
            title_since = None
            continue
        if _editor_title_visible(page):
            now = time.monotonic()
            if title_since is None:
                title_since = now
            elif (now - title_since) * 1000.0 >= settle_ms:
                return
        else:
            title_since = None
        if time.monotonic() >= deadline:
            raise PublishError(
                "editor_not_ready",
                f"selector={EDITOR_READY_SELECTORS[0]},timeout_ms={timeout_ms}",
            )
        page.wait_for_timeout(poll_ms)


def _split_leading_emoji(text: str) -> tuple[str, str]:
    match = EMOJI_RE.match(text)
    if not match:
        return "", text
    return match.group(0), text[match.end() :]


def _type_text(page: Any, text: str, delay_ms: int) -> None:
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    for line_index, line in enumerate(lines):
        if line:
            emoji, rest = _split_leading_emoji(line)
            if emoji:
                page.keyboard.insert_text(emoji)
                page.wait_for_timeout(delay_ms)
                if rest:
                    page.keyboard.insert_text(rest)
                    page.wait_for_timeout(delay_ms)
            else:
                page.keyboard.insert_text(line)
                page.wait_for_timeout(delay_ms)
        if line_index < len(lines) - 1:
            page.keyboard.press("Shift+Enter")
            page.wait_for_timeout(min(delay_ms, 100))


def _finish_block(page: Any, delay_ms: int) -> None:
    page.keyboard.press("End")
    page.wait_for_timeout(delay_ms)
    page.keyboard.press("Enter")
    page.wait_for_timeout(min(delay_ms, 100))


def _refocus_body_paragraph(page: Any) -> None:
    paragraphs = page.locator(SELECTORS["body_paragraph"])
    if paragraphs.count() > 0:
        paragraphs.last.click()
        return
    area = page.locator(SELECTORS["body_root"])
    if area.count() > 0:
        area.first.click()


def _click_canvas_bottom(page: Any, delay_ms: int) -> None:
    button = _require_control(page, SELECTORS["canvas_bottom_button"])
    button.first.click()
    page.wait_for_timeout(min(delay_ms, 100))


# Keep a JS backslash-n escape. A real newline here is a SyntaxError, and the
# old inner_text fallback then kept the .se-placeholder hint.
_PLACEHOLDER_TEXT_JS = (
    "el => {"
    " const clone = el.cloneNode(true);"
    f" clone.querySelectorAll({json.dumps(SELECTORS['placeholder'])})"
    ".forEach(node => node.remove());"
    " clone.querySelectorAll('br').forEach(br => br.replaceWith('\\n'));"
    " return clone.textContent || '';"
    "}"
)
_VOID_TAGS = frozenset({"br", "img", "hr", "wbr", "area", "col"})


class _PlaceholderHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0
        self._stack: list[bool] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        name = tag.lower()
        classes = " ".join(value or "" for key, value in attrs if key == "class").split()
        if name == "br" and self._skip_depth == 0:
            self.parts.append("\n")
        if name in _VOID_TAGS:
            return
        skipping = self._skip_depth > 0 or "se-placeholder" in classes
        self._stack.append(skipping)
        if skipping:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in _VOID_TAGS or not self._stack:
            return
        if self._stack.pop() and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self.parts.append(data)


def _strip_placeholder_html(html: str) -> str:
    parser = _PlaceholderHTMLParser()
    parser.feed(html)
    parser.close()
    return "".join(parser.parts)


def _text_without_placeholder(node: Any) -> str:
    try:
        raw = node.evaluate(_PLACEHOLDER_TEXT_JS)
    except Exception:
        raw = _strip_placeholder_html(node.inner_html())
    return normalize_text(raw)


def _is_checked(node: Any) -> bool:
    try:
        return bool(node.is_checked())
    except Exception:
        return False


def _title_text(page: Any) -> str:
    loc = page.locator(SELECTORS["title_text"])
    if loc.count() == 0:
        return ""
    return _text_without_placeholder(loc.first)


def _verify_title_text(page: Any, expected: str, delay_ms: int) -> None:
    expected_norm = normalize_text(expected)
    timeout = max(1000, delay_ms * 4)
    waited = 0
    while True:
        observed = _title_text(page)
        if observed == expected_norm:
            return
        if waited >= timeout:
            raise PublishError(
                "editor_title_mismatch",
                f"expected={expected_norm},observed={observed}",
            )
        page.wait_for_timeout(50)
        waited += 50


def _existing_chips(page: Any) -> int:
    return page.locator(SELECTORS["tag_chip"]).count()


def _tag_input_value(page: Any) -> str:
    loc = page.locator(SELECTORS["tag_input"])
    if loc.count() == 0:
        return ""
    try:
        return str(loc.first.input_value() or "")
    except Exception:
        return ""


def _read_tags(page: Any) -> list[str]:
    return [
        normalize_tag(text)
        for text in _texts(page, SELECTORS["tag_chip"])
        if normalize_tag(text)
    ]


def _clear_tags(page: Any, delay_ms: int) -> None:
    tag_input = page.locator(SELECTORS["tag_input"])
    if tag_input.count() == 0:
        raise PublishError("editor_control_missing", SELECTORS["tag_input"])
    tag_input.first.click()
    page.wait_for_timeout(min(delay_ms, 50))
    for _ in range(100):
        if _existing_chips(page) == 0 and not _tag_input_value(page):
            break
        page.keyboard.press("Backspace")
        page.wait_for_timeout(min(delay_ms, 50))
    chips = _existing_chips(page)
    value = _tag_input_value(page)
    if chips > 0 or value:
        raise PublishError("tags_not_cleared", f"chips={chips},input={value}")


def _fill_tags(page: Any, tags: list[str], delay_ms: int) -> None:
    _clear_tags(page, delay_ms)
    for tag in tags:
        value = normalize_tag(tag)
        if not value:
            continue
        tag_input = page.locator(SELECTORS["tag_input"])
        tag_input.first.click()
        before = _existing_chips(page)
        page.keyboard.insert_text(value)
        page.wait_for_timeout(min(delay_ms, 100))
        page.keyboard.press("Enter")
        accepted = False
        waited = 0
        while waited < 2000:
            if _existing_chips(page) > before or _tag_input_value(page) == "":
                accepted = True
                break
            page.wait_for_timeout(50)
            waited += 50
        if not accepted:
            raise PublishError("tag_not_added", value)
    expected = [normalize_tag(tag) for tag in tags if normalize_tag(tag)]
    observed = _read_tags(page)
    if observed != expected and (observed or not expected):
        # Empty observed for non-empty expected can mean the chip selector is
        # unavailable; input clearing already confirmed each tag was accepted.
        raise PublishError(
            "tags_mismatch",
            f"expected={','.join(expected)},observed={','.join(observed)}",
        )


def _select_visibility(page: Any, visibility: str, delay_ms: int) -> None:
    if visibility == "private":
        label_selector = SELECTORS["visibility_private_label"]
        radio_selector = SELECTORS["visibility_private"]
    elif visibility == "public":
        label_selector = SELECTORS["visibility_public_label"]
        radio_selector = SELECTORS["visibility_public"]
    else:
        raise PublishError("invalid_post:visibility", str(visibility))
    radio = page.locator(radio_selector)
    if radio.count() == 0:
        raise PublishError("editor_control_missing", radio_selector)
    label = _visible_first(page, label_selector)
    if label is None:
        raise PublishError("editor_control_missing", label_selector)
    label.click()
    waited = 0
    timeout = max(500, delay_ms * 2)
    while not _is_checked(radio.first):
        if waited >= timeout:
            raise PublishError("visibility_not_selected", radio_selector)
        page.wait_for_timeout(50)
        waited += 50


def _select_current_time(page: Any, delay_ms: int) -> None:
    radio = page.locator(SELECTORS["publish_time_now"])
    if radio.count() == 0:
        return
    if _is_checked(radio.first):
        return
    label = _visible_first(page, SELECTORS["publish_time_now_label"])
    if label is not None:
        label.click()
    else:
        radio.first.click()
    waited = 0
    timeout = max(500, delay_ms * 2)
    while not _is_checked(radio.first):
        if waited >= timeout:
            raise PublishError("publish_time_not_selected", SELECTORS["publish_time_now"])
        page.wait_for_timeout(50)
        waited += 50


def _select_category(page: Any, category: str, delay_ms: int) -> None:
    if not category:
        return
    button_locator = page.locator(SELECTORS["category_button"])
    if button_locator.count() == 0:
        raise PublishError("editor_control_missing", SELECTORS["category_button"])
    button = _visible_first(page, SELECTORS["category_button"]) or button_locator.first
    button.click()
    option_selector = SELECTORS["category_option"].format(category=category)
    option = _visible_first(page, option_selector)
    waited = 0
    timeout = max(500, delay_ms * 2)
    while option is None and waited < timeout:
        page.wait_for_timeout(50)
        waited += 50
        option = _visible_first(page, option_selector)
    if option is None:
        raise PublishError("category_not_found", category)
    option.click()
    page.wait_for_timeout(min(delay_ms, 100))


def _open_publish_layer(page: Any, delay_ms: int) -> None:
    button_locator = page.locator(SELECTORS["publish_open"])
    if button_locator.count() == 0:
        raise PublishError("editor_control_missing", SELECTORS["publish_open"])
    button = _visible_first(page, SELECTORS["publish_open"]) or button_locator.first
    button.click()
    timeout = max(500, min(delay_ms * 4, 3000))
    if not _wait_visible(page, SELECTORS["publish_layer_probe"], timeout_ms=timeout):
        raise PublishError("publish_layer_not_open", SELECTORS["publish_layer_probe"])


def _confirm_publish_popup(page: Any, delay_ms: int) -> bool:
    timeout = max(50, min(delay_ms, 300))
    waited = 0
    while True:
        try:
            popup = page.locator(SELECTORS["publish_confirm"])
            for index in range(popup.count()):
                node = popup.nth(index)
                if not _is_visible_locator(node):
                    continue
                try:
                    text = node.inner_text()
                except Exception:
                    text = node.text_content() or ""
                if any(marker in text for marker in RESTORE_MARKERS):
                    continue
                button = _visible_first(page, SELECTORS["publish_confirm_button"])
                if button is not None:
                    button.click()
                    page.wait_for_timeout(min(delay_ms, 50))
                    return True
        except Exception:
            pass
        if waited >= timeout:
            return False
        page.wait_for_timeout(50)
        waited += 50


def _require_control(page: Any, selector: str):
    locator = page.locator(selector)
    if locator.count() == 0:
        raise PublishError("editor_control_missing", selector)
    return locator


def _click_menu_option(page: Any, opener_key: str, option_selector: str, delay_ms: int) -> None:
    opener = SELECTORS[opener_key]
    _require_control(page, opener).first.click()
    timeout = max(1000, min(delay_ms * 4, 3000))
    if not _wait_visible(page, option_selector, timeout_ms=timeout):
        raise PublishError("editor_control_missing", option_selector)
    page.locator(option_selector).first.click()
    page.wait_for_timeout(min(delay_ms, 100))


def _choose_text_format(page: Any, value: str, delay_ms: int) -> None:
    option = SELECTORS["text_format_option"].format(value=value)
    _click_menu_option(page, "toolbar_text_format", option, delay_ms)


def _compose_heading(page: Any, block: dict, delay_ms: int, *, is_last: bool) -> None:
    _refocus_body_paragraph(page)
    page.wait_for_timeout(min(delay_ms, 100))
    _choose_text_format(page, "sectionTitle", delay_ms)
    section = page.locator(SELECTORS["section_title"])
    if section.count() == 0:
        raise PublishError("editor_control_missing", SELECTORS["section_title"])
    section.last.click()
    _type_text(page, block["text"], delay_ms)
    if is_last:
        return
    # Enter after a heading opens a normal text paragraph. The editor clears
    # the format itself. Choosing "text" converts this heading back to se-text.
    _finish_block(page, delay_ms)


def _compose_quotation(page: Any, block: dict, delay_ms: int, *, is_last: bool) -> None:
    style = block.get("style", "line")
    option_value = QUOTATION_OPTION_VALUES[style]
    option = SELECTORS["quotation_option"].format(value=option_value)
    _click_menu_option(page, "toolbar_quotation", option, delay_ms)
    quote_text = page.locator(SELECTORS["quotation_text"])
    if quote_text.count() == 0:
        raise PublishError("editor_control_missing", SELECTORS["quotation_text"])
    quote_text.last.click()
    _type_text(page, block["text"], delay_ms)
    source = block.get("source", "")
    if source:
        source_loc = page.locator(SELECTORS["quotation_source"])
        if source_loc.count() == 0:
            raise PublishError("editor_control_missing", SELECTORS["quotation_source"])
        source_loc.last.click()
        _type_text(page, str(source), delay_ms)
    if not is_last:
        # Enter stays inside the quotation. The bottom button appends the next text.
        _click_canvas_bottom(page, delay_ms)


def _resolve_image_path(block: dict) -> Path:
    image_path = Path(str(block["path"]))
    if not image_path.is_absolute() and not image_path.exists():
        candidate = Path.cwd() / image_path
        if candidate.exists():
            image_path = candidate
    if not image_path.is_file():
        raise PublishError("image_file_missing", str(block["path"]))
    return image_path


def _image_src(module: Any) -> str:
    img = module.locator(SELECTORS["image_resource"])
    if img.count() == 0:
        img = module.locator("img")
    if img.count() == 0:
        return ""
    return str(img.first.get_attribute("src") or "")


def _wait_until(page: Any, predicate, timeout_ms: int, poll_ms: int = 50) -> bool:
    waited = 0
    while True:
        if predicate():
            return True
        if waited >= timeout_ms:
            return False
        page.wait_for_timeout(poll_ms)
        waited += poll_ms


def _compose_image(page: Any, block: dict, delay_ms: int) -> None:
    image_path = _resolve_image_path(block)
    button = _require_control(page, SELECTORS["toolbar_image"])
    before = page.locator(SELECTORS["image_module"]).count()
    try:
        with page.expect_file_chooser(timeout=FILE_CHOOSER_TIMEOUT_MS) as chooser_info:
            button.first.click()
        chooser_info.value.set_files(str(image_path.resolve()))
    except PublishError:
        raise
    except Exception as exc:
        raise PublishError("image_chooser_missing", f"{type(exc).__name__}:{exc}") from exc
    inserted = _wait_until(
        page,
        lambda: page.locator(SELECTORS["image_module"]).count() > before,
        IMAGE_INSERT_TIMEOUT_MS,
    )
    if not inserted:
        raise PublishError("image_not_inserted", str(image_path))
    module = page.locator(SELECTORS["image_module"]).nth(before)

    def _remote() -> bool:
        src = _image_src(module)
        return src.startswith(("http://", "https://"))

    if not _wait_until(page, _remote, IMAGE_READY_TIMEOUT_MS):
        src = _image_src(module)
        raise PublishError("image_not_ready", src[:120])
    caption = str(block.get("caption") or "").strip()
    if caption:
        # The caption paragraph has no height until the image is selected.
        image = module.locator("img.se-image-resource, img")
        if image.count() == 0:
            raise PublishError("editor_control_missing", SELECTORS["image_resource"])
        image.first.click()
        page.wait_for_timeout(min(delay_ms, 100))
        caption_loc = module.locator(SELECTORS["image_caption"])
        if caption_loc.count() == 0:
            raise PublishError("editor_control_missing", SELECTORS["image_caption"])
        caption_loc.first.click()
        _type_text(page, caption, delay_ms)
    # The editor already opened a focused empty se-text after the image.
    _refocus_body_paragraph(page)


def _last_table(page: Any):
    tables = page.locator(SELECTORS["table_module"])
    if tables.count() == 0:
        raise PublishError("editor_control_missing", SELECTORS["table_module"])
    return tables.last


def _table_shape(table: Any) -> tuple[int, int]:
    rows = table.locator(SELECTORS["table_row"])
    row_count = rows.count()
    if row_count == 0:
        return 0, 0
    return row_count, rows.first.locator(SELECTORS["table_cell"]).count()


def _js_click(locator: Any, page: Any, delay_ms: int) -> None:
    # .se-cell-size-button covers these controls and swallows pointer clicks.
    locator.evaluate("element => element.click()")
    page.wait_for_timeout(min(delay_ms, 100))


def _delete_table_axis(page: Any, table: Any, axis: str, delay_ms: int) -> None:
    key = "table_row_select" if axis == "row" else "table_column_select"
    selector = SELECTORS[key]
    buttons = table.locator(selector)
    if buttons.count() == 0:
        raise PublishError("editor_control_missing", selector)
    _js_click(buttons.last, page, delay_ms)
    # One Delete on the selected extra row/column. Backspace is not used:
    # a second Delete on an empty selection removes the whole table.
    page.keyboard.press("Delete")
    page.wait_for_timeout(min(delay_ms, 100))


def _add_table_axis(page: Any, table: Any, axis: str, delay_ms: int) -> None:
    key = "table_row_add" if axis == "row" else "table_column_add"
    selector = SELECTORS[key]
    buttons = table.locator(selector)
    if buttons.count() == 0:
        raise PublishError("editor_control_missing", selector)
    _js_click(buttons.last, page, delay_ms)


def _resize_table(page: Any, rows: int, cols: int, delay_ms: int):
    limit = abs(rows - DEFAULT_TABLE_SIZE) + abs(cols - DEFAULT_TABLE_SIZE) + 2
    steps = 0
    while steps < limit:
        table = _last_table(page)
        got_rows, got_cols = _table_shape(table)
        if (got_rows, got_cols) == (rows, cols):
            return table
        before = (got_rows, got_cols)
        if got_rows > rows:
            _delete_table_axis(page, table, "row", delay_ms)
        elif got_cols > cols:
            _delete_table_axis(page, table, "col", delay_ms)
        elif got_rows < rows:
            _add_table_axis(page, table, "row", delay_ms)
        elif got_cols < cols:
            _add_table_axis(page, table, "col", delay_ms)
        else:
            break
        steps += 1
        table = _last_table(page)
        if _table_shape(table) == before:
            break
    table = _last_table(page)
    got_rows, got_cols = _table_shape(table)
    raise PublishError(
        "table_resize_failed",
        f"expected={rows}x{cols},observed={got_rows}x{got_cols}",
    )


def _compose_table(page: Any, block: dict, delay_ms: int, *, is_last: bool) -> None:
    rows = block["rows"]
    row_count = len(rows)
    col_count = len(rows[0])
    _require_control(page, SELECTORS["toolbar_table"]).first.click()
    page.wait_for_timeout(min(delay_ms, 100))
    table = _resize_table(page, row_count, col_count, delay_ms)
    expected_cells = row_count * col_count
    cell_index = 0
    for row in rows:
        for cell in row:
            cells = table.locator(SELECTORS["table_cell"])
            if cells.count() < expected_cells:
                raise PublishError(
                    "table_cell_count_mismatch",
                    f"expected={expected_cells},observed={cells.count()}",
                )
            cells.nth(cell_index).click()
            page.keyboard.insert_text(str(cell))
            page.wait_for_timeout(delay_ms)
            cell_index += 1
    if not is_last:
        # Insert leaves no trailing paragraph. The bottom button appends one.
        _click_canvas_bottom(page, delay_ms)


def _compose_divider(page: Any, delay_ms: int) -> None:
    _require_control(page, SELECTORS["toolbar_divider"]).first.click()
    page.wait_for_timeout(min(delay_ms, 100))
    if page.locator(SELECTORS["divider_module"]).count() == 0:
        raise PublishError("editor_control_missing", SELECTORS["divider_module"])
    # The editor already opened a focused empty se-text after the divider.
    _refocus_body_paragraph(page)


def compose_in_editor(page: Any, post: dict, *, delay_ms: int = 500) -> None:
    validate_post_for_publish(post)
    _assert_no_restore_prompt(page)
    _dismiss_overlays(page)

    title_click = page.locator(SELECTORS["title_click"])
    if title_click.count() == 0:
        raise PublishError("editor_control_missing", SELECTORS["title_click"])
    title_click.first.click()
    page.wait_for_timeout(min(delay_ms, 100))
    title_text = str(post.get("title", "")).replace("\n", " ")
    if title_text:
        page.keyboard.type(title_text)
        page.wait_for_timeout(delay_ms)
    _verify_title_text(page, title_text, delay_ms)

    blocks = post.get("blocks", [])
    if blocks:
        _refocus_body_paragraph(page)
        page.wait_for_timeout(min(delay_ms, 100))
    for index, block in enumerate(blocks):
        btype = block["type"]
        is_last = index == len(blocks) - 1
        if btype == "text":
            _refocus_body_paragraph(page)
            page.wait_for_timeout(min(delay_ms, 100))
            _type_text(page, block["text"], delay_ms)
            if not is_last:
                _finish_block(page, delay_ms)
        elif btype == "heading":
            _compose_heading(page, block, delay_ms, is_last=is_last)
        elif btype == "quotation":
            _compose_quotation(page, block, delay_ms, is_last=is_last)
        elif btype == "image":
            _compose_image(page, block, delay_ms)
        elif btype == "table":
            _compose_table(page, block, delay_ms, is_last=is_last)
        elif btype == "divider":
            _compose_divider(page, delay_ms)


def _texts(page: Any, selector: str) -> list[str]:
    locator = page.locator(selector)
    values: list[str] = []
    for index in range(locator.count()):
        try:
            raw = locator.nth(index).inner_text()
        except Exception:
            raw = locator.nth(index).text_content() or ""
        values.append(raw)
    return values


def _editor_sequence(page: Any) -> list[str]:
    sequence: list[str] = []
    locator = page.locator(SELECTORS["sequence_module"])
    for index in range(locator.count()):
        module = locator.nth(index)
        classes = set(str(module.get_attribute("class") or "").split())
        if "se-documentTitle" in classes:
            continue
        btype = ""
        if "se-text" in classes:
            btype = "text"
        elif "se-sectionTitle" in classes:
            btype = "heading"
        elif "se-quotation" in classes:
            btype = "quotation"
        elif "se-image" in classes:
            btype = "image"
        elif "se-table" in classes:
            btype = "table"
        elif "se-horizontalLine" in classes:
            btype = "divider"
        if not btype:
            continue
        if btype in ("text", "heading") and not _text_without_placeholder(module):
            continue
        sequence.append(btype)
    return sequence


def _quotation_style(module: Any) -> str:
    classes = set(str(module.get_attribute("class") or "").split())
    if "se-l-quotation_corner" in classes:
        return "corner"
    if "se-l-quotation_line" in classes:
        return "line"
    return module.get_attribute("data-style") or "line"


def editor_readback(page: Any) -> dict:
    title = ""
    title_loc = page.locator(SELECTORS["title_text"])
    if title_loc.count() > 0:
        title = _text_without_placeholder(title_loc.first)

    paragraphs: list[str] = []
    body_loc = page.locator(SELECTORS["body_paragraph"])
    for index in range(body_loc.count()):
        text = _text_without_placeholder(body_loc.nth(index))
        if text:
            paragraphs.append(text)

    headings: list[str] = []
    heading_loc = page.locator(SELECTORS["section_title"])
    if heading_loc.count() > 0:
        for index in range(heading_loc.count()):
            text = _text_without_placeholder(heading_loc.nth(index))
            if text:
                headings.append(text)
    else:
        module_loc = page.locator(SELECTORS["section_title_module"])
        for index in range(module_loc.count()):
            text = _text_without_placeholder(module_loc.nth(index))
            if text:
                headings.append(text)

    images: list[str] = []
    image_captions: list[str] = []
    image_locator = page.locator(SELECTORS["image_module"])
    for index in range(image_locator.count()):
        module = image_locator.nth(index)
        source = _image_src(module)
        if source.startswith("data:"):
            source = ""
        if not source:
            source = module.get_attribute("data-source") or ""
        if not source or source.startswith("data:"):
            continue
        images.append(Path(urlsplit(source).path or source).name)
        caption_loc = module.locator(SELECTORS["image_caption"])
        caption = (
            _text_without_placeholder(caption_loc.first) if caption_loc.count() > 0 else ""
        )
        image_captions.append(caption)

    quotations: list[dict] = []
    quote_locator = page.locator(SELECTORS["quotation_module"])
    for index in range(quote_locator.count()):
        module = quote_locator.nth(index)
        style = _quotation_style(module)
        text_loc = module.locator(SELECTORS["quotation_text"])
        text = _text_without_placeholder(text_loc.first) if text_loc.count() > 0 else ""
        source_loc = module.locator(SELECTORS["quotation_source"])
        source = _text_without_placeholder(source_loc.first) if source_loc.count() > 0 else ""
        quotations.append({"style": style, "text": text, "source": source})

    tables: list[list[list[str]]] = []
    table_locator = page.locator(SELECTORS["table_module"])
    for index in range(table_locator.count()):
        module = table_locator.nth(index)
        rows: list[list[str]] = []
        row_loc = module.locator(SELECTORS["table_row"])
        for row_index in range(row_loc.count()):
            cell_loc = row_loc.nth(row_index).locator(SELECTORS["table_cell"])
            rows.append(
                [
                    _text_without_placeholder(cell_loc.nth(cell_index))
                    for cell_index in range(cell_loc.count())
                ]
            )
        tables.append(rows)

    tags: list[str] = []
    try:
        if _visible_first(page, SELECTORS["publish_layer_probe"]) is not None:
            tags = _read_tags(page)
    except Exception:
        tags = []

    visibility = ""
    for value, selector_key in (
        ("private", "visibility_private"),
        ("public", "visibility_public"),
    ):
        vis_loc = page.locator(SELECTORS[selector_key])
        if vis_loc.count() > 0 and _is_checked(vis_loc.first):
            visibility = value
            break

    category = ""
    cat_loc = page.locator(SELECTORS["category_button"])
    if cat_loc.count() > 0:
        try:
            category = normalize_text(cat_loc.first.get_attribute("data-category") or "")
        except Exception:
            category = ""

    return {
        "title": title,
        "sequence": _editor_sequence(page),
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


def _close_page_quietly(page: Any) -> None:
    try:
        if not page.is_closed():
            page.close()
    except Exception:
        pass


def _write_receipt(
    receipt_dir: Path,
    post_id: str,
    prefix: str,
    payload: dict,
    screenshot_bytes: bytes | None,
) -> tuple[Path, Path | None]:
    receipt_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime()) + f"-{time.time_ns() % 1000000:06d}Z"
    json_path = receipt_dir / f"{stamp}-{prefix}.json"
    json_path.write_text(
        __import__("json").dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    png_path = None
    if screenshot_bytes:
        png_path = receipt_dir / f"{stamp}-{prefix}.png"
        png_path.write_bytes(screenshot_bytes)
    return json_path, png_path


def rehearse(
    page: Any,
    post: dict,
    *,
    delay_ms: int = 500,
    receipt_dir: Path | str | None = None,
) -> dict:
    validate_post_for_publish(post)
    compose_in_editor(page, post, delay_ms=delay_ms)
    observed = editor_readback(page)
    mismatches = compare_readback(
        content_readback(expected_readback(post)),
        content_readback(observed),
        include_layer=False,
    )
    png_bytes: bytes | None = None
    try:
        png_bytes = page.screenshot(full_page=True)
    except Exception:
        png_bytes = None
    post_id = str(post.get("post_id", "post"))
    payload = {
        "kind": "rehearse",
        "post_id": post_id,
        "checked_at": utc_now_iso(),
        "status": "ok" if not mismatches else "mismatch",
        "mismatches": mismatches,
        "expected": expected_readback(post),
        "observed": observed,
        "saved": False,
        "published": False,
    }
    result: dict[str, Any] = {
        "post_id": post_id,
        "ok": not mismatches,
        "status": "ok" if not mismatches else "mismatch",
        "readback": observed,
        "mismatches": mismatches,
        "saved": False,
        "published": False,
        "receipt_json": None,
        "receipt_png": None,
        "receipt": payload,
        "screenshot_png": png_bytes,
    }
    if receipt_dir is not None:
        json_path, png_path = _write_receipt(
            Path(receipt_dir), post_id, "rehearse", payload, png_bytes
        )
        result["receipt_json"] = str(json_path)
        result["receipt_png"] = str(png_path) if png_path else None
    _close_page_quietly(page)
    if mismatches:
        raise PublishError("editor_readback_mismatch", ";".join(mismatches))
    return result


def _require_approval(post: dict, approval: Approval) -> None:
    if approval is None:
        raise PublishError("not_approved")
    if getattr(approval, "post_id", "") not in ("", post.get("post_id")):
        raise PublishError("approval_post_mismatch")
    if getattr(approval, "status", "") != "approved":
        raise PublishError("not_approved")
    if getattr(approval, "digest", "") != post_digest(post):
        raise PublishError("digest_mismatch")


PUBLISHED_URL_PATH_RE = re.compile(r"/[^/?#]+/\d+(?:[/?#]|$)")


def _is_published_url(current: str) -> bool:
    if not current or "postwrite" in current.lower():
        return False
    return (
        "PostView" in current
        or "logNo=" in current
        or bool(PUBLISHED_URL_PATH_RE.search(current))
    )


def _wait_for_published_url(
    page: Any, *, timeout_ms: int = 5000, poll_ms: int = 50
) -> str:
    deadline = time.monotonic() + timeout_ms / 1000.0
    while True:
        error_loc = page.locator(SELECTORS["publish_error"])
        if error_loc.count() > 0:
            try:
                if error_loc.first.is_visible():
                    raise PublishError(
                        "publish_result_error",
                        error_loc.first.get_attribute("data-publish-error") or "publish_failed",
                    )
            except PublishError:
                raise
            except Exception:
                pass
        url_loc = page.locator(SELECTORS["published_url"])
        if url_loc.count() > 0:
            value = (
                url_loc.first.get_attribute("data-published-url")
                or url_loc.first.get_attribute("href")
                or ""
            )
            if not value:
                try:
                    value = url_loc.first.inner_text().strip()
                except Exception:
                    value = ""
            if value:
                return value
        try:
            current = str(page.url or "")
        except Exception:
            current = ""
        if _is_published_url(current):
            return current
        if time.monotonic() >= deadline:
            raise PublishError("publish_result_timeout", str(timeout_ms))
        page.wait_for_timeout(poll_ms)


def publish(
    page: Any,
    post: dict,
    approval: Approval,
    *,
    delay_ms: int = 500,
    state: Any = None,
    publish_timeout_ms: int = 5000,
) -> PublishRecord:
    _require_approval(post, approval)
    validate_post_for_publish(post)
    digest = post_digest(post)
    post_id = str(post.get("post_id", ""))
    visibility = post.get("visibility", "private") or "private"
    if visibility not in ("private", "public"):
        raise PublishError("invalid_post:visibility", str(visibility))
    attempt_id = f"att-{uuid.uuid4().hex[:12]}"
    started_at = utc_now_iso()
    if state is not None:
        _refuse_prior_publish(state, post)
        state.create_publish_attempt(
            attempt_id, post_id, digest, visibility, "started", started_at
        )
    clicked = False
    try:
        if login_state(page) != "logged_in":
            raise PublishError("naver_login_required")
        compose_in_editor(page, post, delay_ms=delay_ms)
        observed = editor_readback(page)
        mismatches = compare_readback(
            content_readback(expected_readback(post)),
        content_readback(observed),
        include_layer=False,
        )
        if mismatches:
            _close_page_quietly(page)
            raise PublishError("editor_readback_mismatch", ";".join(mismatches))
        _open_publish_layer(page, delay_ms)
        _fill_tags(page, list(post.get("tags", [])), delay_ms)
        _select_visibility(page, visibility, delay_ms)
        _select_current_time(page, delay_ms)
        _select_category(page, str(post.get("category", "") or ""), delay_ms)
        button = page.locator(SELECTORS["publish_commit"])
        if button.count() == 0:
            raise PublishError("editor_control_missing", SELECTORS["publish_commit"])
        clicked = True
        button.first.click()
        _confirm_publish_popup(page, delay_ms)
        target_url = _wait_for_published_url(page, timeout_ms=publish_timeout_ms)
        finished_at = utc_now_iso()
        if state is not None:
            state.finish_publish_attempt(
                attempt_id, "published", target_url=target_url, finished_at=finished_at
            )
        return PublishRecord(
            attempt_id=attempt_id,
            post_id=post_id,
            digest=digest,
            visibility=visibility,
            status="published",
            target_url=target_url,
            started_at=started_at,
            finished_at=finished_at,
        )
    except Exception as exc:
        if isinstance(exc, PublishError):
            error = f"{exc.reason}:{exc.detail}" if exc.detail else exc.reason
        else:
            error = f"{type(exc).__name__}:{exc}"
        finished_at = utc_now_iso()
        if clicked:
            if state is not None:
                state.finish_publish_attempt(
                    attempt_id, "unknown", error=error, finished_at=finished_at
                )
            return PublishRecord(
                attempt_id=attempt_id,
                post_id=post_id,
                digest=digest,
                visibility=visibility,
                status="unknown",
                error=error,
                started_at=started_at,
                finished_at=finished_at,
            )
        if state is not None:
            state.finish_publish_attempt(
                attempt_id, "failed", error=error, finished_at=finished_at
            )
        raise


def blog_home_url(blog_id: str) -> str:
    return f"https://blog.naver.com/{blog_id}"


def editor_url(blog_id: str) -> str:
    return f"https://blog.naver.com/{blog_id}/postwrite"


def run_publish(
    cfg: Config,
    post: dict,
    approval: Approval,
    *,
    mode: str = "publish",
    delay_ms: int = 500,
    allow_restore_cancel: bool = False,
) -> PublishRecord:
    if mode not in ("publish", "rehearse"):
        raise PublishError("invalid_mode", mode)
    validate_post_for_publish(post)
    if mode == "publish":
        _require_approval(post, approval)
    try:
        with RunLock(cfg.home / "publish.lock"):
            return _run_publish_locked(
                cfg,
                post,
                approval,
                mode=mode,
                delay_ms=delay_ms,
                allow_restore_cancel=allow_restore_cancel,
            )
    except LockBusy as exc:
        raise PublishError("publish_lock_busy") from exc


def _run_publish_locked(
    cfg: Config,
    post: dict,
    approval: Approval,
    *,
    mode: str,
    delay_ms: int,
    allow_restore_cancel: bool = False,
) -> PublishRecord:
    if mode == "publish":
        with State(cfg.state_path) as state:
            _refuse_prior_publish(state, post)
    target = PublishTarget(blog_id=cfg.blog_id, cdp_endpoint=cfg.cdp_endpoint)
    from . import browser as browser_mod

    work = browser_mod.attach(target.cdp_endpoint)
    try:
        page = work.page
        navigate(page, blog_home_url(target.blog_id))
        assert_target(page, target)
        if login_state(page) != "logged_in":
            raise PublishError("naver_login_required")
        navigate(page, editor_url(target.blog_id))
        if login_state(page) != "logged_in":
            raise PublishError("naver_login_required")
        wait_for_editor_ready(page, allow_restore_cancel=allow_restore_cancel)
        if mode == "rehearse":
            post_id = str(post.get("post_id", "post"))
            receipt_dir = cfg.receipts_dir / post_id
            result = rehearse(page, post, delay_ms=delay_ms, receipt_dir=receipt_dir)
            return PublishRecord(
                attempt_id=f"rehearse-{post_id}",
                post_id=post_id,
                digest=post_digest(post),
                visibility=post.get("visibility", "private") or "private",
                status="rehearsed" if result.get("ok") else "rehearse_mismatch",
                target_url=result.get("receipt_json"),
                started_at=utc_now_iso(),
                finished_at=utc_now_iso(),
            )
        with State(cfg.state_path, runs_dir=cfg.runs_dir) as state:
            return publish(
                page,
                post,
                approval,
                delay_ms=delay_ms,
                state=state,
                publish_timeout_ms=15000,
            )
    finally:
        work.close()
