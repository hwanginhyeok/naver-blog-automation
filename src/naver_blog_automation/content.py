from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from pydantic import ValidationError

from .config import TEMPLATES_DIR, Config, resolve_knowledge_dir
from .llm import chat_completion
from .models import Post, Topic, block_shape_errors, canonical_post
from .persona import PersonaProfile, identity_leaks, persona_prompt

SYSTEM_PROMPT = (
    "You are a Korean blog editor. Respond with exactly one Canonical Post JSON object "
    "and nothing else: no markdown fences, no commentary."
)


class ContentError(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


def load_knowledge(cfg: Config) -> list[str]:
    directory = resolve_knowledge_dir(cfg)
    if not directory.is_dir():
        return []
    entries: list[str] = []
    for path in sorted(directory.glob("*.md")):
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if text:
            entries.append(text)
    return entries


def _prompt_environment() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=False,
        undefined=StrictUndefined,
        keep_trailing_newline=True,
    )


def build_prompt(
    topic: Topic,
    cfg: Config,
    knowledge: Sequence[str],
    persona: PersonaProfile | dict | None = None,
) -> list[dict]:
    template = _prompt_environment().get_template("prompts/post.md")
    rendered = template.render(
        topic=topic.model_dump(),
        knowledge=list(knowledge),
        visibility=cfg.visibility,
        official_suffixes=list(cfg.official_suffixes),
        official_hosts=list(cfg.official_hosts),
        persona_prompt=persona_prompt(persona, "blog"),
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": rendered},
    ]


def _strip_fence(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines:
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        stripped = "\n".join(lines).strip()
    return stripped


def parse_llm_json(text: str) -> dict:
    if not isinstance(text, str) or not text.strip():
        raise ContentError("invalid_json", "empty response")
    candidate = _strip_fence(text)
    try:
        data = json.loads(candidate)
    except ValueError:
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise ContentError("invalid_json", "no JSON object found") from None
        try:
            data = json.loads(candidate[start : end + 1])
        except ValueError as exc:
            raise ContentError("invalid_json", str(exc)) from exc
    if not isinstance(data, dict):
        raise ContentError("invalid_json", "top-level value is not an object")
    return data


def validate_post_data(data: dict) -> dict:
    try:
        model = Post.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        location = ".".join(str(part) for part in first.get("loc", ()))
        raise ContentError("invalid_schema", f"{location}:{first.get('type')}") from exc
    shape_errors = block_shape_errors(data.get("blocks"))
    if shape_errors:
        raise ContentError("invalid_schema", shape_errors[0])
    return canonical_post(model)


def _post_texts(post: dict) -> list[str]:
    texts: list[str] = []
    for key in ("title", "category"):
        if isinstance(post.get(key), str):
            texts.append(post[key])
    tags = post.get("tags")
    if isinstance(tags, list):
        texts.extend(str(tag) for tag in tags if tag is not None)
    blocks = post.get("blocks")
    for block in blocks if isinstance(blocks, list) else []:
        if not isinstance(block, dict):
            continue
        for key in ("text", "source", "alt", "caption", "url"):
            if isinstance(block.get(key), str):
                texts.append(block[key])
        rows = block.get("rows")
        for row in rows if isinstance(rows, list) else []:
            for cell in row if isinstance(row, list) else []:
                if cell is not None:
                    texts.append(str(cell))
    sources = post.get("sources")
    for source in sources if isinstance(sources, list) else []:
        if isinstance(source, dict):
            for key in ("title", "url"):
                if isinstance(source.get(key), str):
                    texts.append(source[key])
    return texts


def _persona_leak_error(post: dict, persona: PersonaProfile | dict | None) -> ContentError | None:
    if persona is None:
        return None
    leaks: list[str] = []
    for text in _post_texts(post):
        for leak in identity_leaks(text, persona):
            if leak not in leaks:
                leaks.append(leak)
    if leaks:
        return ContentError("persona_identity_leak", ",".join(leaks))
    return None


def generate_post(
    topic: Topic,
    cfg: Config,
    knowledge: Sequence[str],
    *,
    persona: PersonaProfile | dict | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict:
    messages: list[dict[str, Any]] = list(build_prompt(topic, cfg, knowledge, persona))
    last_error: ContentError | None = None
    for attempt in range(2):
        content = chat_completion(messages, cfg, transport=transport)
        try:
            data = parse_llm_json(content)
            post = validate_post_data(data)
        except ContentError as exc:
            last_error = exc
            if attempt == 0:
                excerpt = content[:2000]
                messages = messages + [
                    {"role": "assistant", "content": excerpt},
                    {
                        "role": "user",
                        "content": (
                            f"Previous response was invalid ({exc.reason}). "
                            "Return only one valid Canonical Post JSON object."
                        ),
                    },
                ]
            continue
        leak = _persona_leak_error(post, persona)
        if leak is not None:
            raise leak
        return post
    assert last_error is not None
    raise last_error


def read_post_file(path: Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ContentError("invalid_post_file", "top-level value is not an object")
    return data
