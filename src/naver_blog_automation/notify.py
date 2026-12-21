from __future__ import annotations

import os
import sys

import httpx

from .config import Config


def notify(
    cfg: Config,
    event: str,
    title: str,
    text: str,
    *,
    level: str = "info",
    transport: httpx.BaseTransport | None = None,
) -> None:
    print(f"[{level}] {event}: {title} - {text}")
    url = os.environ.get("NOTIFY_WEBHOOK_URL", "").strip()
    if not url:
        return
    payload = {"event": event, "title": title, "text": text, "level": level}
    try:
        with httpx.Client(timeout=10.0, transport=transport) as client:
            response = client.post(url, json=payload)
        if response.status_code >= 400:
            print(f"notify: webhook returned {response.status_code}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001
        print(f"notify: webhook failed: {type(exc).__name__}", file=sys.stderr)
