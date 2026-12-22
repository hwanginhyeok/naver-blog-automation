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
    # SmartEditor ONE (Dec 2026) editor anchors; single source of truth.
    "title_click": ".se-documentTitle .se-title-text",
    "title_text": ".se-documentTitle .se-text-paragraph",
    "body_root": ".se-content",
    "body_paragraph": ".se-content .se-component.se-text .se-text-paragraph",
    "paragraph": ".se-text-paragraph",
    "placeholder": ".se-placeholder",
    "hint": ".se-placeholder",
    "section_title": ".se-component.se-sectionTitle .se-text-paragraph",
    "section_title_module": ".se-component.se-sectionTitle",
    "sequence_module": ".se-content .se-component",
    "quotation_module": ".se-component.se-quotation",
    "quotation_text": ".se-module-text.se-quote .se-text-paragraph",
    "quotation_source": ".se-module-text.se-cite .se-text-paragraph",
    "image_module": ".se-component.se-image",
    "image_resource": "img.se-image-resource",
    "image_caption": ".se-module-text.se-caption .se-text-paragraph",
    "table_module": ".se-component.se-table",
    "table_row": "tr.se-tr",
    "table_cell": "td.se-cell",
    "table_column_select": ".se-cell-controlbar-column .se-cell-select-button",
    "table_row_select": ".se-cell-controlbar-row .se-cell-select-button",
    "table_column_add": ".se-cell-controlbar-column .se-cell-add-button",
    "table_row_add": ".se-cell-controlbar-row .se-cell-add-button",
    "divider_module": ".se-component.se-horizontalLine",
    # SmartEditor ONE toolbar (Oracle A1 Chrome 156, 2026-12-22).
    "toolbar_text_format": (
        'button[data-group="propertyToolbar"][data-name="text-format"]:not([data-role="option"])'
    ),
    "text_format_option": (
        'button[data-group="propertyToolbar"][data-name="text-format"]'
        '[data-role="option"][data-value="{value}"]'
    ),
    "toolbar_quotation": 'div[data-name="insert-quotation"] button[aria-haspopup="true"]',
    "quotation_option": 'button[data-name="quotation"][data-role="option"][data-value="{value}"]',
    "toolbar_image": 'button[data-group="documentToolbar"][data-name="image"]',
    "toolbar_table": 'button[data-group="documentToolbar"][data-name="table"]',
    "toolbar_divider": (
        'div[data-name="insert-horizontal-line"] '
        "button.se-insert-horizontal-line-default-toolbar-button"
    ),
    "canvas_bottom_button": ".se-canvas-bottom-button",
    # Top bar and publish layer anchors.
    "publish_open": '[data-click-area="tpb.publish"]',
    "publish_commit": '[data-click-area="tpb*i.publish"]',
    "publish_layer_probe": "#tag-input",
    "tag_input": "#tag-input",
    "tag_chip": 'span[id^="tag-item-"]',
    "publish_time_now": "#radio_time1",
    "publish_time_now_label": 'label[for="radio_time1"]',
    "visibility_private": "#open_private",
    "visibility_public": "#open_public",
    "visibility_private_radio": "#open_private",
    "visibility_public_radio": "#open_public",
    "visibility_private_label": 'label[for="open_private"]',
    "visibility_public_label": 'label[for="open_public"]',
    "category_button": '[data-click-area="tpb*i.category"]',
    "category_option": '[data-category="{category}"]',
    "restore_popup": ".se-popup-alert-confirm",
    "restore_cancel_button": ".se-popup-button-cancel",
    "publish_confirm": ".se-popup-alert-confirm",
    "publish_confirm_button": ".se-popup-button-confirm",
    "published_url": "[data-published-url]",
    "publish_error": "[data-publish-error]",
    "save_button": '[data-click-area="tpb.save"]',
    "login_form": "input[type='password'], form[action*='login']",
    "blog_identity": "[data-blog-id]",
    "panel_close": ".se-help-panel .se-close, .se-side-panel .se-close",
    # PostView comment CBOX (Oracle A1 Chrome 156, 2026-12-22).
    # Ids are digits. {comment_id} is substituted by the comments block.
    "comment_frame_probe": ".se-main-container, .u_cbox, [class*='u_cbox']",
    "comment_open": "a.btn_comment",
    "comment_container": "div[id^='naverComment_']",
    "comment_item": "li.u_cbox_comment",
    "comment_list": "li.u_cbox_comment",
    "comment_own_box": "> .u_cbox_comment_box",
    "comment_target": "li.u_cbox_comment[class*='__comment_{comment_id}']",
    "comment_author": "a.u_cbox_name",
    "comment_text": "span.u_cbox_contents",
    "comment_reply_button": "a.u_cbox_btn_reply",
    "comment_reply_wrap": ".u_cbox_write_wrap",
    "comment_reply_input": "div.u_cbox_text[id*='__reply_textarea_{comment_id}']",
    "comment_input": "div.u_cbox_text[id*='__reply_textarea_']",
    "comment_main_input": "div.u_cbox_text[id*='__write_textarea']",
    "comment_guide": ".u_cbox_guide",
    "comment_submit": "button.u_cbox_btn_upload",
    # Generic fallbacks. Live CBOX has no stable error node in the survey.
    "comment_error": "[data-comment-error]",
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
