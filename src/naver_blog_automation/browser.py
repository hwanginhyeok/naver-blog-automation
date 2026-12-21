# ruff: noqa: BLE001, S110
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self
from urllib.parse import urlsplit

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

# Best-effort SmartEditor ONE anchors. Update these strings when Naver changes
# its markup; no publishing logic should depend on a selector outside this map.
SELECTORS = {
    "editor_area": ".se-wysiwyg-area",
    "title": ".se-documentTitle .se-text-paragraph",
    "body_paragraph": ".se-wysiwyg-area .se-component.se-text .se-text-paragraph",
    "paragraph": ".se-text-paragraph",
    "placeholder": ".se-placeholder",
    "hint": ".se-placeholder",
    "section_title": ".se-sectionTitle",
    "toolbar_heading": '[data-toolbar="heading"]',
    "toolbar_quotation": '[data-toolbar="quotation"]',
    "quotation_toggle": '[data-toolbar="quotation"]',
    "quotation_style_list": ".se-quotation-style-list",
    "quotation_style_item": '.se-quotation-style-list [data-style="{style}"]',
    "quotation_style_line": '.se-quotation-style-list [data-style="line"]',
    "quotation_style_corner": '.se-quotation-style-list [data-style="corner"]',
    "toolbar_image": '[data-toolbar="image"]',
    "image_input": 'input[data-role="image-upload"]',
    "image_module": ".se-component.se-image",
    "toolbar_table": '[data-toolbar="table"]',
    "table_size_item": '.se-table-size-list [data-rows="{rows}"][data-cols="{cols}"]',
    "table_module": ".se-component.se-table",
    "table_cell": "td.se-table-cell",
    "toolbar_divider": '[data-toolbar="divider"]',
    "divider_module": ".se-component.se-divider",
    "sequence_module": (
        ".se-wysiwyg-area .se-component.se-text, "
        ".se-wysiwyg-area .se-component.se-heading, "
        ".se-wysiwyg-area .se-component.se-quotation, "
        ".se-wysiwyg-area .se-component.se-image, "
        ".se-wysiwyg-area .se-component.se-table, "
        ".se-wysiwyg-area .se-component.se-divider"
    ),
    "quotation_module": ".se-component.se-quotation",
    "quotation_text": ".se-quotation-text",
    "quotation_source": ".se-quotation-source",
    "tag_chip": 'span[id^="tag-item-"]',
    "tag_input": 'input[data-role="tag-input"], .se-tag-input',
    "category": 'select[data-role="category"]',
    "visibility": 'select[data-role="visibility"]',
    "publish_button": '[data-click-area="tpb*i.publish"]',
    "publish_confirm": ".se-popup-alert-confirm",
    "publish_confirm_popup": ".se-popup-alert-confirm",
    "publish_confirm_button": ".se-popup-button-confirm",
    "published_url": "[data-published-url]",
    "publish_error": "[data-publish-error]",
    "save_button": '[data-role="save-draft"]',
    "restore_popup": ".se-popup-restore",
    "restore_cancel": ".se-popup-restore .se-popup-button-cancel",
    "login_form": "input[type='password'], form[action*='login']",
    "blog_identity": "[data-blog-id]",
    "panel_close": ".se-help-panel .se-close, .se-side-panel .se-close",
    # v0.2 comment list / reply form (generic mock-aligned anchors; live Naver unverified)
    "comment_item": "[data-comment-id]",
    "comment_list": "[data-comment-id]",
    "comment_target": '[data-comment-id="{comment_id}"]',
    "comment_reply_button": "[data-role='comment-reply']",
    "comment_reply_form": "[data-role='comment-form']",
    "comment_author": "[data-role='comment-author']",
    "comment_text": "[data-role='comment-text']",
    "comment_input": "[data-role='comment-input']",
    "comment_input_paragraph": "[data-role='comment-input'] .se-text-paragraph",
    "comment_hint": "[data-role='comment-hint']",
    "comment_submit": "[data-role='comment-submit']",
    "comment_posted_item": "[data-role='comment-posted']",
    "comment_posted_text": "[data-role='comment-posted-text']",
    "comment_error": "[data-role='comment-error']",
    "comment_login_feedback": "[data-role='comment-login-required']",
}


class BrowserError(Exception):
    pass


def is_loopback_endpoint(endpoint: str) -> bool:
    try:
        parts = urlsplit(str(endpoint or ""))
    except ValueError:
        return False
    return (
        parts.scheme in ("http", "https")
        and (parts.hostname or "") in LOOPBACK_HOSTS
        and bool(parts.port)
    )


def _require_loopback(endpoint: str) -> None:
    if not is_loopback_endpoint(endpoint):
        raise BrowserError(f"cdp_endpoint_not_loopback:{endpoint}")


@dataclass
class WorkTab:
    """One tab opened by this tool; close() never closes tabs the user had open."""

    page: Any
    owned: bool = True
    browser: Any = None
    playwright: Any = None
    _closed: bool = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.owned and self.page is not None:
            try:
                if not self.page.is_closed():
                    self.page.close()
            except Exception:
                pass
        if self.browser is not None:
            try:
                self.browser.close()
            except Exception:
                pass
        if self.playwright is not None:
            try:
                self.playwright.stop()
            except Exception:
                pass

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def attach(cdp_endpoint: str) -> WorkTab:
    """Connect over CDP to a dedicated Chrome profile and open one work tab."""
    _require_loopback(cdp_endpoint)
    from playwright.sync_api import sync_playwright

    playwright = sync_playwright().start()
    browser = None
    try:
        browser = playwright.chromium.connect_over_cdp(cdp_endpoint)
        contexts = list(getattr(browser, "contexts", []) or [])
        context = contexts[0] if contexts else browser.new_context()
        page = context.new_page()
    except Exception:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        try:
            playwright.stop()
        except Exception:
            pass
        raise
    return WorkTab(page=page, owned=True, browser=browser, playwright=playwright)


def navigate(page: Any, url: str, *, wait_until: str = "domcontentloaded", timeout: int = 30000):
    return page.goto(url, wait_until=wait_until, timeout=timeout)


def screenshot(page: Any, path: str | Path, *, full_page: bool = True) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(target), full_page=full_page)
    return target


def read_dom_text(page: Any, selector: str) -> str:
    locator = page.locator(selector)
    if locator.count() == 0:
        return ""
    return locator.first.inner_text()


def wait_for_count(
    page: Any,
    selector: str,
    at_least: int,
    *,
    timeout_ms: int = 5000,
    poll_ms: int = 50,
) -> int:
    waited = 0
    while True:
        count = page.locator(selector).count()
        if count >= at_least:
            return count
        if waited >= timeout_ms:
            return count
        page.wait_for_timeout(poll_ms)
        waited += poll_ms
