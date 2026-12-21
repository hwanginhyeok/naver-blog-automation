from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str = ""
    type: Literal["rss", "atom", "html"] = "rss"
    url: str
    item_selector: str | None = None
    weight: float = 1.0
    official: bool = False


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str
    source_id: str
    url: str
    canonical_url: str
    title: str
    summary: str = ""
    published_at: str | None = None
    fetched_at: str = ""
    content_hash: str = ""


class Topic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic_id: str
    item_id: str = ""
    day: str = ""
    title: str
    score: int = 0
    topic_class: str = "press"
    reasons: list[str] = Field(default_factory=list)
    status: str = "new"
    created_at: str = ""
    url: str = ""
    summary: str = ""


class TextBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["text"] = "text"
    text: str


class HeadingBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["heading"] = "heading"
    text: str
    level: int | None = None


class QuotationBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["quotation"] = "quotation"
    text: str
    style: str = "line"
    source: str = ""


class ImageBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["image"] = "image"
    path: str
    alt: str = ""
    caption: str = ""


class TableBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["table"] = "table"
    rows: list[list[str]]


class DividerBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["divider"] = "divider"


class LinkCardBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["link_card"] = "link_card"
    url: str


Block = Annotated[
    TextBlock | HeadingBlock | QuotationBlock | ImageBlock | TableBlock | DividerBlock | LinkCardBlock,
    Field(discriminator="type"),
]


class SourceRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = ""
    url: str


class Post(BaseModel):
    model_config = ConfigDict(extra="forbid")

    post_id: str
    title: str
    category: str
    tags: list[str] = Field(default_factory=list)
    visibility: Literal["private", "public"] = "private"
    blocks: list[Block]
    sources: list[SourceRef] = Field(default_factory=list)
    calc_refs: dict[str, float] = Field(default_factory=dict)
    media: dict[str, str] = Field(default_factory=dict)


KNOWN_BLOCKS = ("text", "heading", "quotation", "image", "table", "divider", "link_card")


def block_shape_errors(blocks: Any) -> list[str]:
    """Return named structural errors for canonical blocks, in order without duplicates."""
    errors: list[str] = []

    def add(reason: str) -> None:
        if reason not in errors:
            errors.append(reason)

    if not isinstance(blocks, list):
        return ["invalid_block:blocks_not_list"]

    heading_levels: list[int] = []
    for block in blocks:
        if not isinstance(block, dict):
            add("invalid_block:not_object")
            continue
        btype = block.get("type")
        if not isinstance(btype, str) or btype not in KNOWN_BLOCKS:
            add(f"unsupported_block:{btype}")
            continue
        if btype == "text":
            text = block.get("text")
            if not isinstance(text, str):
                add("invalid_block:text_fields")
            elif "\n" in text or "\r" in text:
                add("invalid_block:text_newline")
        elif btype == "heading":
            if not isinstance(block.get("text"), str):
                add("invalid_block:heading_fields")
            level = block.get("level", 2)
            if level is None:
                level = 2
            if not isinstance(level, int) or isinstance(level, bool):
                add("invalid_block:heading_level")
            else:
                heading_levels.append(level)
        elif btype == "quotation":
            if not isinstance(block.get("text"), str):
                add("invalid_block:quotation_fields")
            if "style" in block and not isinstance(block["style"], str):
                add("invalid_block:quotation_fields")
            if "source" in block and not isinstance(block["source"], str):
                add("invalid_block:quotation_fields")
        elif btype == "image":
            if not isinstance(block.get("path"), str) or not block["path"]:
                add("invalid_block:image_fields")
            for optional in ("alt", "caption"):
                if optional in block and not isinstance(block[optional], str):
                    add("invalid_block:image_fields")
        elif btype == "table":
            rows = block.get("rows")
            if not isinstance(rows, list) or not rows or not all(isinstance(r, list) for r in rows):
                add("invalid_block:table_fields")
            else:
                widths = {len(row) for row in rows}
                if len(widths) != 1:
                    add("invalid_block:table_ragged")
                else:
                    columns = widths.pop()
                    if columns == 0 or columns > 5:
                        add("invalid_block:table_columns")
                if any(not isinstance(cell, str) for row in rows for cell in row):
                    add("invalid_block:table_fields")
        elif btype == "link_card" and (
            not isinstance(block.get("url"), str) or not block["url"]
        ):
            add("invalid_block:link_card_fields")

    if any(level != 2 for level in heading_levels) or len(set(heading_levels)) > 1:
        add("invalid_block:heading_level")
    return errors


def _block_to_dict(block: BaseModel) -> dict:
    data = block.model_dump(exclude_none=True)
    if (
        data.get("type") in ("text", "heading", "divider")
        and "level" in data
        and data["level"] == 2
    ):
        data.pop("level", None)
    return data


def canonical_post(post: Post) -> dict:
    data: dict[str, Any] = {
        "post_id": post.post_id,
        "title": post.title,
        "category": post.category,
        "tags": list(post.tags),
        "visibility": post.visibility,
        "blocks": [_block_to_dict(block) for block in post.blocks],
        "sources": [source.model_dump() for source in post.sources],
    }
    if post.calc_refs:
        data["calc_refs"] = dict(post.calc_refs)
    if post.media:
        data["media"] = dict(post.media)
    return data


@dataclass(frozen=True)
class Approval:
    post_id: str
    digest: str
    status: str
    note: str = ""
    decided_at: str = ""


@dataclass(frozen=True)
class PublishAttempt:
    attempt_id: str
    post_id: str
    digest: str
    visibility: str
    status: str
    target_url: str | None = None
    error: str | None = None
    started_at: str = ""
    finished_at: str | None = None


@dataclass(frozen=True)
class Outcome:
    post_id: str
    attempt_id: str
    status: str
    observed: dict
    receipt_path: str | None = None
    checked_at: str = ""


@dataclass(frozen=True)
class PublishRecord:
    attempt_id: str
    post_id: str
    digest: str
    visibility: str
    status: str
    target_url: str | None = None
    error: str | None = None
    started_at: str = ""
    finished_at: str | None = None
