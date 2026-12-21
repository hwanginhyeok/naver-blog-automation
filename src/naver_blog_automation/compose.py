from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .config import TEMPLATES_DIR
from .models import block_shape_errors


class ComposeError(Exception):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class ComposePlan:
    post_id: str
    digest: str
    blocks: list[dict]
    preview_path: str | None = None


def compose(post: dict) -> list[dict]:
    blocks = post.get("blocks")
    if not isinstance(blocks, list):
        raise ComposeError("invalid_block:blocks_not_list")
    for block in blocks:
        if isinstance(block, dict) and block.get("type") == "link_card":
            raise ComposeError("unsupported_block:link_card")
    errors = block_shape_errors(blocks)
    if errors:
        raise ComposeError(errors[0])

    ops: list[dict] = []
    for block in blocks:
        btype = block["type"]
        if btype == "text":
            ops.append({"op": "text", "text": block["text"]})
        elif btype == "heading":
            ops.append({"op": "heading", "text": block["text"], "level": 2})
        elif btype == "quotation":
            ops.append(
                {
                    "op": "quotation",
                    "style": block.get("style", "line"),
                    "text": block["text"],
                    "source": block.get("source", ""),
                }
            )
        elif btype == "image":
            ops.append(
                {
                    "op": "image",
                    "path": block["path"],
                    "alt": block.get("alt", ""),
                    "caption": block.get("caption", ""),
                }
            )
        elif btype == "table":
            ops.append({"op": "table", "rows": [list(row) for row in block["rows"]]})
        elif btype == "divider":
            ops.append({"op": "divider"})
    return ops


def preview_html(post: dict) -> str:
    from .gate import post_digest

    compose(post)
    environment = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=True,
        undefined=StrictUndefined,
    )
    template = environment.get_template("preview.html")
    rendered_blocks: list[dict] = []
    for block in post.get("blocks", []):
        item = dict(block)
        if block.get("type") == "image":
            candidate = Path(str(block.get("path", "")))
            item["src"] = candidate.resolve().as_uri() if candidate.exists() else str(block.get("path", ""))
        rendered_blocks.append(item)
    return template.render(
        post={**post, "tags": post.get("tags", [])},
        blocks=rendered_blocks,
        digest=post_digest(post),
    )


def build_compose_plan(post: dict, preview_path: str | None = None) -> ComposePlan:
    from .gate import post_digest

    return ComposePlan(
        post_id=str(post.get("post_id", "")),
        digest=post_digest(post),
        blocks=compose(post),
        preview_path=str(preview_path) if preview_path is not None else None,
    )
