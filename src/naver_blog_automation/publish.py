# ruff: noqa: BLE001, S110, S112
from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass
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


def expected_readback(post: dict) -> dict:
    blocks = post.get("blocks", []) if isinstance(post, dict) else []
    sequence: list[str] = []
    paragraphs: list[str] = []
    headings: list[str] = []
    images: list[str] = []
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
        "sequence": sequence,
        "paragraphs": paragraphs,
        "headings": headings,
        "images": images,
        "quotations": quotations,
        "tables": tables,
        "tags": [normalize_tag(tag) for tag in post.get("tags", [])],
        "visibility": post.get("visibility", "private"),
        "category": normalize_text(post.get("category", "")),
    }


def compare_readback(expected: dict, observed: dict) -> list[str]:
    problems: list[str] = []

    def field(data: Any, key: str, default: Any) -> Any:
        return data.get(key, default) if isinstance(data, dict) else default

    if normalize_text(field(expected, "title", "")) != normalize_text(
        field(observed, "title", "")
    ):
        problems.append("title_mismatch")

    exp_sequence = [str(item) for item in field(expected, "sequence", [])]
    obs_sequence = [str(item) for item in field(observed, "sequence", [])]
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
        if page.locator(SELECTORS["login_form"]).count() > 0:
            return "needs_login"
    except Exception:
        pass
    return "logged_in"


# editor composition


def _locator(page: Any, selector: str):
    return page.locator(selector)


def _first_visible(page: Any, selector: str):
    locator = page.locator(selector)
    for index in range(locator.count()):
        candidate = locator.nth(index)
        try:
            if candidate.is_visible():
                return candidate
        except Exception:
            continue
    return None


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


def _dismiss_restore_prompt(page: Any) -> bool:
    try:
        popup = page.locator(SELECTORS["restore_popup"])
        if popup.count() == 0:
            return False
        cancel = _first_visible(page, SELECTORS["restore_cancel"])
        if cancel is not None:
            cancel.click()
            page.wait_for_timeout(20)
            return True
        if popup.first.is_visible():
            page.keyboard.press("Escape")
            return True
    except Exception:
        pass
    return False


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
    area = page.locator(SELECTORS["editor_area"])
    if area.count() > 0:
        area.first.click()


def _fill_field(page: Any, locator: Any, value: str) -> None:
    try:
        locator.click()
        locator.fill(value)
    except Exception:
        try:
            locator.click()
            page.keyboard.press("Control+A")
            page.keyboard.insert_text(value)
        except Exception as exc:
            raise PublishError("editor_field_failed", f"{type(exc).__name__}:{exc}") from exc


def _confirm_private_to_public(page: Any) -> bool:
    try:
        popup = page.locator(SELECTORS["publish_confirm"])
        if popup.count() == 0:
            return False
        if not popup.first.is_visible():
            return False
        button = _first_visible(page, SELECTORS["publish_confirm_button"])
        if button is None:
            return False
        button.click()
        page.wait_for_timeout(20)
        return True
    except Exception:
        return False


def _set_select(page: Any, selector: str, value: str) -> None:
    locator = page.locator(selector)
    if locator.count() == 0:
        raise PublishError("editor_control_missing", selector)
    target = locator.first
    try:
        target.select_option(value)
    except Exception:
        try:
            target.evaluate(
                """(el, val) => {
                    if (!Array.from(el.options).some(o => o.value === val)) {
                        const opt = document.createElement('option');
                        opt.value = val;
                        opt.textContent = val;
                        el.appendChild(opt);
                    }
                    el.value = val;
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                }""",
                value,
            )
        except Exception as exc:
            raise PublishError("editor_control_failed", f"{selector}:{exc}") from exc


def _existing_chips(page: Any) -> int:
    return page.locator(SELECTORS["tag_chip"]).count()


def _fill_tags(page: Any, tags: list[str], delay_ms: int) -> None:
    tag_input = page.locator(SELECTORS["tag_input"])
    if tags and tag_input.count() == 0:
        raise PublishError("editor_control_missing", SELECTORS["tag_input"])
    if tag_input.count() > 0:
        tag_input.first.click()
    cleared = 0
    while _existing_chips(page) > 0 and cleared < 50:
        page.keyboard.press("Backspace")
        page.wait_for_timeout(min(delay_ms, 50))
        cleared += 1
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
        waited = 0
        while _existing_chips(page) <= before and waited < 2000:
            page.wait_for_timeout(50)
            waited += 50
        if _existing_chips(page) <= before:
            raise PublishError("tag_not_added", value)


def compose_in_editor(page: Any, post: dict, *, delay_ms: int = 500) -> None:
    validate_post_for_publish(post)
    _dismiss_overlays(page)
    _dismiss_restore_prompt(page)

    title_selector = SELECTORS["title"]
    title = page.locator(title_selector)
    if title.count() == 0:
        raise PublishError("editor_control_missing", title_selector)
    title.first.click()
    title_text = str(post.get("title", "")).replace("\n", " ")
    if title_text:
        emoji, rest = _split_leading_emoji(title_text)
        if emoji:
            page.keyboard.insert_text(emoji)
            page.wait_for_timeout(delay_ms)
            if rest:
                page.keyboard.insert_text(rest)
                page.wait_for_timeout(delay_ms)
        else:
            page.keyboard.insert_text(title_text)
            page.wait_for_timeout(delay_ms)

    _refocus_body_paragraph(page)

    for block in post.get("blocks", []):
        btype = block["type"]
        if btype == "text":
            _refocus_body_paragraph(page)
            _type_text(page, block["text"], delay_ms)
            _finish_block(page, delay_ms)
        elif btype == "heading":
            heading_button = page.locator(SELECTORS["toolbar_heading"])
            if heading_button.count() == 0:
                raise PublishError("editor_control_missing", SELECTORS["toolbar_heading"])
            heading_button.first.click()
            page.wait_for_timeout(min(delay_ms, 100))
            section = page.locator(SELECTORS["section_title"])
            if section.count() == 0:
                raise PublishError("editor_control_missing", SELECTORS["section_title"])
            section.last.click()
            _type_text(page, block["text"], delay_ms)
            _finish_block(page, delay_ms)
        elif btype == "quotation":
            toggle = page.locator(SELECTORS["toolbar_quotation"])
            if toggle.count() == 0:
                raise PublishError("editor_control_missing", SELECTORS["toolbar_quotation"])
            toggle.first.click()
            page.wait_for_timeout(min(delay_ms, 100))
            style = block.get("style", "line")
            style_selector = SELECTORS["quotation_style_item"].format(style=style)
            style_item = page.locator(style_selector)
            if style_item.count() == 0:
                raise PublishError("editor_control_missing", style_selector)
            style_item.first.click()
            page.wait_for_timeout(min(delay_ms, 100))
            quote_text = page.locator(SELECTORS["quotation_text"])
            if quote_text.count() == 0:
                raise PublishError("editor_control_missing", SELECTORS["quotation_text"])
            quote_text.last.click()
            _type_text(page, block["text"], delay_ms)
            _finish_block(page, delay_ms)
            source = block.get("source", "")
            if source:
                source_loc = page.locator(SELECTORS["quotation_source"])
                if source_loc.count() == 0:
                    raise PublishError("editor_control_missing", SELECTORS["quotation_source"])
                _fill_field(page, source_loc.last, str(source))
        elif btype == "image":
            image_path = Path(str(block["path"]))
            if not image_path.is_absolute() and not image_path.exists():
                candidate = Path.cwd() / image_path
                if candidate.exists():
                    image_path = candidate
            if not image_path.is_file():
                raise PublishError("image_file_missing", str(block["path"]))
            image_input = page.locator(SELECTORS["image_input"])
            if image_input.count() == 0:
                raise PublishError("editor_control_missing", SELECTORS["image_input"])
            before = page.locator(SELECTORS["image_module"]).count()
            image_input.first.set_input_files(str(image_path.resolve()))
            waited = 0
            while page.locator(SELECTORS["image_module"]).count() <= before and waited < 5000:
                page.wait_for_timeout(50)
                waited += 50
            if page.locator(SELECTORS["image_module"]).count() <= before:
                raise PublishError("image_not_inserted", str(image_path))
        elif btype == "table":
            rows = block["rows"]
            row_count = len(rows)
            col_count = len(rows[0])
            table_button = page.locator(SELECTORS["toolbar_table"])
            if table_button.count() == 0:
                raise PublishError("editor_control_missing", SELECTORS["toolbar_table"])
            table_button.first.click()
            page.wait_for_timeout(min(delay_ms, 100))
            size_selector = SELECTORS["table_size_item"].format(rows=row_count, cols=col_count)
            size_item = page.locator(size_selector)
            if size_item.count() == 0:
                raise PublishError("editor_control_missing", size_selector)
            size_item.first.click()
            page.wait_for_timeout(min(delay_ms, 100))
            tables = page.locator(SELECTORS["table_module"])
            if tables.count() == 0:
                raise PublishError("editor_control_missing", SELECTORS["table_module"])
            cells = tables.last.locator(SELECTORS["table_cell"])
            expected_cells = row_count * col_count
            if cells.count() < expected_cells:
                raise PublishError(
                    "table_cell_count_mismatch",
                    f"expected={expected_cells},observed={cells.count()}",
                )
            index = 0
            for row in rows:
                for cell in row:
                    target = cells.nth(index)
                    target.click()
                    page.keyboard.insert_text(str(cell))
                    page.wait_for_timeout(min(delay_ms, 100))
                    index += 1
            _refocus_body_paragraph(page)
        elif btype == "divider":
            divider_button = page.locator(SELECTORS["toolbar_divider"])
            if divider_button.count() == 0:
                raise PublishError("editor_control_missing", SELECTORS["toolbar_divider"])
            divider_button.first.click()
            page.wait_for_timeout(min(delay_ms, 100))
            _refocus_body_paragraph(page)

    _fill_tags(page, list(post.get("tags", [])), delay_ms)

    category = post.get("category", "")
    if category:
        _set_select(page, SELECTORS["category"], str(category))
    else:
        if page.locator(SELECTORS["category"]).count() > 0:
            page.locator(SELECTORS["category"]).first.select_option(index=0)
    visibility = post.get("visibility", "private") or "private"
    _set_select(page, SELECTORS["visibility"], visibility)
    if visibility == "public":
        _confirm_private_to_public(page)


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
        btype = ""
        for candidate in SUPPORTED_BLOCKS:
            if f"se-{candidate}" in classes:
                btype = candidate
                break
        if not btype:
            continue
        if btype == "text":
            if not normalize_text(module.inner_text()):
                continue
        elif btype == "heading":
            title_loc = module.locator(SELECTORS["section_title"])
            heading_text = (
                normalize_text(title_loc.first.inner_text())
                if title_loc.count() > 0
                else normalize_text(module.inner_text())
            )
            if not heading_text:
                continue
        sequence.append(btype)
    return sequence


def editor_readback(page: Any) -> dict:
    title = ""
    title_loc = page.locator(SELECTORS["title"])
    if title_loc.count() > 0:
        title = normalize_text(title_loc.first.inner_text())

    paragraphs = [
        normalize_text(text)
        for text in _texts(page, SELECTORS["body_paragraph"])
        if normalize_text(text)
    ]
    headings = [
        normalize_text(text)
        for text in _texts(page, SELECTORS["section_title"])
        if normalize_text(text)
    ]

    images: list[str] = []
    image_locator = page.locator(SELECTORS["image_module"])
    for index in range(image_locator.count()):
        module = image_locator.nth(index)
        source = module.get_attribute("data-source") or ""
        if not source:
            img = module.locator("img")
            if img.count() > 0:
                source = (
                    img.first.get_attribute("data-source")
                    or img.first.get_attribute("src")
                    or ""
                )
        if source:
            images.append(Path(urlsplit(source).path or source).name)

    quotations: list[dict] = []
    quote_locator = page.locator(SELECTORS["quotation_module"])
    for index in range(quote_locator.count()):
        module = quote_locator.nth(index)
        style = module.get_attribute("data-style") or "line"
        text_loc = module.locator(SELECTORS["quotation_text"])
        text = normalize_text(text_loc.first.inner_text()) if text_loc.count() > 0 else ""
        source_loc = module.locator(SELECTORS["quotation_source"])
        source = ""
        if source_loc.count() > 0:
            try:
                source = normalize_text(source_loc.first.input_value())
            except Exception:
                source = normalize_text(source_loc.first.inner_text())
        quotations.append({"style": style, "text": text, "source": source})

    tables: list[list[list[str]]] = []
    table_locator = page.locator(SELECTORS["table_module"])
    for index in range(table_locator.count()):
        module = table_locator.nth(index)
        rows: list[list[str]] = []
        row_loc = module.locator("tr")
        for row_index in range(row_loc.count()):
            cell_loc = row_loc.nth(row_index).locator("td, th")
            rows.append(
                [normalize_text(cell_loc.nth(c).inner_text()) for c in range(cell_loc.count())]
            )
        tables.append(rows)

    tags = [
        normalize_tag(text)
        for text in _texts(page, SELECTORS["tag_chip"])
        if normalize_tag(text)
    ]

    visibility = "private"
    vis_loc = page.locator(SELECTORS["visibility"])
    if vis_loc.count() > 0:
        try:
            visibility = vis_loc.first.input_value()
        except Exception:
            visibility = vis_loc.first.get_attribute("data-value") or "private"
    category = ""
    cat_loc = page.locator(SELECTORS["category"])
    if cat_loc.count() > 0:
        try:
            category = cat_loc.first.input_value()
        except Exception:
            category = ""

    return {
        "title": title,
        "sequence": _editor_sequence(page),
        "paragraphs": paragraphs,
        "headings": headings,
        "images": images,
        "quotations": quotations,
        "tables": tables,
        "tags": tags,
        "visibility": visibility,
        "category": normalize_text(category),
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
    mismatches = compare_readback(expected_readback(post), observed)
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
    _dismiss_restore_prompt(page)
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
        if "PostView" in current or "logNo=" in current:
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
        mismatches = compare_readback(expected_readback(post), observed)
        if mismatches:
            _close_page_quietly(page)
            raise PublishError("editor_readback_mismatch", ";".join(mismatches))
        if visibility == "public":
            _confirm_private_to_public(page)
        button = page.locator(SELECTORS["publish_button"])
        if button.count() == 0:
            raise PublishError("editor_control_missing", SELECTORS["publish_button"])
        clicked = True
        button.first.click()
        if visibility == "public":
            _confirm_private_to_public(page)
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
) -> PublishRecord:
    if mode not in ("publish", "rehearse"):
        raise PublishError("invalid_mode", mode)
    validate_post_for_publish(post)
    if mode == "publish":
        _require_approval(post, approval)
    try:
        with RunLock(cfg.home / "publish.lock"):
            return _run_publish_locked(
                cfg, post, approval, mode=mode, delay_ms=delay_ms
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
        _dismiss_restore_prompt(page)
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
                publish_timeout_ms=5000,
            )
    finally:
        work.close()
