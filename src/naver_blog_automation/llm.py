from __future__ import annotations

import os
from typing import Any

import httpx

from .config import Config

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


class LLMError(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


def chat_completion(
    messages: list[dict[str, str]],
    cfg: Config,
    *,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 60.0,
) -> str:
    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        raise LLMError("missing_api_key", "OPENROUTER_API_KEY is not set")
    base_url = (os.environ.get("OPENROUTER_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    payload: dict[str, Any] = {
        "model": cfg.model,
        "messages": messages,
        "temperature": 0.3,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "X-Title": "naver-blog-automation",
    }
    try:
        with httpx.Client(timeout=timeout, transport=transport) as client:
            response = client.post(f"{base_url}/chat/completions", json=payload, headers=headers)
    except httpx.HTTPError as exc:
        raise LLMError("network_error", type(exc).__name__) from exc
    if response.status_code >= 400:
        raise LLMError(f"http_error:{response.status_code}", response.text[:300])
    try:
        data = response.json()
        content = data["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise LLMError("invalid_response", type(exc).__name__) from exc
    if not isinstance(content, str):
        raise LLMError("invalid_response", "content_not_string")
    return content
