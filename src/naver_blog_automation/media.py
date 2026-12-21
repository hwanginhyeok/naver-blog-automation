from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .config import TEMPLATES_DIR, Config


class MediaError(Exception):
    pass


def _html_environment() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=True,
        undefined=StrictUndefined,
    )


def render_cover_html(post: dict, cfg: Config | None = None) -> str:
    width = cfg.media.width if cfg is not None else 1200
    height = cfg.media.height if cfg is not None else 630
    template = _html_environment().get_template("media/cover.html")
    return template.render(
        post=post,
        title=post.get("title", ""),
        category=post.get("category", ""),
        tags=post.get("tags", []),
        width=width,
        height=height,
    )


def _screenshot(
    html_path: Path,
    png_path: Path,
    *,
    width: int,
    height: int,
    full_page: bool = False,
) -> None:
    # lazy import: the CLI and unit tests must work without Chromium installed
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": width, "height": height})
            page.goto(Path(html_path).resolve().as_uri(), wait_until="load")
            page.screenshot(path=str(png_path), full_page=full_page)
        finally:
            browser.close()


def render_cover(post: dict, out_dir: Path, cfg: Config) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path = out_dir / "cover.html"
    html_path.write_text(render_cover_html(post, cfg), encoding="utf-8")
    png_path = out_dir / "cover.png"
    _screenshot(
        html_path,
        png_path,
        width=cfg.media.width,
        height=cfg.media.height,
        full_page=False,
    )
    return png_path


def render_preview(post: dict, out_dir: Path, cfg: Config) -> Path:
    from .compose import preview_html

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path = out_dir / "preview.html"
    html_path.write_text(preview_html(post), encoding="utf-8")
    png_path = out_dir / "preview.png"
    _screenshot(
        html_path,
        png_path,
        width=cfg.media.width,
        height=cfg.media.height,
        full_page=True,
    )
    return png_path


def generate_image(prompt: str, out_dir: Path, cfg: Config) -> Path:
    raise NotImplementedError("ai_image_backend_not_implemented_in_v0.1")
