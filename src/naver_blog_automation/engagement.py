from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .config import ConfigError, EngagementConfig, load_config
from .models import utc_now_iso

KST = ZoneInfo("Asia/Seoul")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ACTION_STATUSES = ("done", "skipped")


class EngagementError(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


def _engagement_cfg(cfg: Any) -> EngagementConfig:
    if cfg is None:
        try:
            cfg = load_config()
        except ConfigError:
            return EngagementConfig()
    if isinstance(cfg, EngagementConfig):
        return cfg
    if hasattr(cfg, "engagement"):
        return cfg.engagement
    return EngagementConfig()


def _parse_date_value(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if DATE_RE.fullmatch(text):
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        return None


def _coerce_today(today: Any) -> date:
    if today is None:
        return datetime.now(KST).date()
    parsed = _parse_date_value(today)
    if parsed is None:
        raise EngagementError("invalid_today", str(today))
    return parsed


def _normalize_day(day: Any) -> str:
    if isinstance(day, datetime):
        return day.date().isoformat()
    if isinstance(day, date):
        return day.isoformat()
    parsed = _parse_date_value(day)
    if parsed is None or not isinstance(day, str) or not DATE_RE.fullmatch(day.strip()):
        raise EngagementError("invalid_day", str(day))
    return parsed.isoformat()


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "y", "on")
    return bool(value)


def _coerce_bool(value: Any, field: str, index: int) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ("1", "true", "yes", "y", "on"):
            return True
        if normalized in ("0", "false", "no", "n", "off", ""):
            return False
    raise EngagementError(
        "invalid_candidate_row", f"row[{index}].{field} must be a boolean"
    )


def _opt_str(row: dict, field: str, index: int, *, date_field: bool = False) -> str | None:
    value = row.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise EngagementError("invalid_candidate_row", f"row[{index}].{field} must be a string")
    text = value.strip()
    if not text:
        return None
    if date_field and _parse_date_value(text) is None:
        raise EngagementError(
            "invalid_candidate_row", f"row[{index}].{field} must be a date"
        )
    return text


def _opt_nonneg_int(row: dict, field: str, index: int) -> int | None:
    value = row.get(field)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise EngagementError(
            "invalid_candidate_row", f"row[{index}].{field} must be a non-negative int"
        )
    return value


def _opt_nonneg_number(row: dict, field: str, index: int) -> float | None:
    value = row.get(field)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise EngagementError(
            "invalid_candidate_row", f"row[{index}].{field} must be a non-negative number"
        )
    return float(value)


def _normalize_candidate_row(row: Any, index: int) -> dict:
    if not isinstance(row, dict):
        raise EngagementError("invalid_candidate_row", f"row[{index}] must be an object")
    blog_id = row.get("blog_id")
    url = row.get("url")
    if not isinstance(blog_id, str) or not isinstance(url, str):
        raise EngagementError(
            "invalid_candidate_row",
            f"row[{index}].blog_id and row[{index}].url must be strings",
        )
    tags = row.get("tags")
    if tags is None:
        tags = []
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        raise EngagementError(
            "invalid_candidate_row", f"row[{index}].tags must be a list of strings"
        )
    commented_on_us = _opt_nonneg_int(row, "commented_on_us", index)
    return {
        "blog_id": blog_id.strip(),
        "url": url.strip(),
        "name": _opt_str(row, "name", index),
        "tags": [tag.strip() for tag in tags if tag.strip()],
        "last_post_at": _opt_str(row, "last_post_at", index, date_field=True),
        "latest_post_url": _opt_str(row, "latest_post_url", index),
        "latest_post_title": _opt_str(row, "latest_post_title", index),
        "commented_on_us": 0 if commented_on_us is None else commented_on_us,
        "posts_last_30d": _opt_nonneg_int(row, "posts_last_30d", index),
        "posts_per_day_max": _opt_nonneg_number(row, "posts_per_day_max", index),
        "neighbor_count": _opt_nonneg_int(row, "neighbor_count", index),
        "business": _coerce_bool(row.get("business"), "business", index),
        "ads": _coerce_bool(row.get("ads"), "ads", index),
    }


def vet_candidate(
    candidate: dict,
    *,
    own_blog_id: str = "",
    today: Any = None,
) -> tuple[str, str]:
    if not isinstance(candidate, dict):
        return "dropped", "blank"
    blog_id = str(candidate.get("blog_id") or "").strip()
    url = str(candidate.get("url") or "").strip()
    if not blog_id or not url:
        return "dropped", "blank"
    if own_blog_id and blog_id.casefold() == str(own_blog_id).strip().casefold():
        return "dropped", "self_blog"
    today_date = _coerce_today(today)
    last_post = _parse_date_value(candidate.get("last_post_at"))
    if last_post is not None and (today_date - last_post).days > 14:
        return "dropped", "inactive"
    posts_last_30d = candidate.get("posts_last_30d")
    if (
        isinstance(posts_last_30d, (int, float))
        and not isinstance(posts_last_30d, bool)
        and posts_last_30d < 4
    ):
        return "dropped", "low_activity"
    posts_per_day_max = candidate.get("posts_per_day_max")
    if (
        isinstance(posts_per_day_max, (int, float))
        and not isinstance(posts_per_day_max, bool)
        and posts_per_day_max >= 5
    ):
        return "dropped", "burst"
    neighbor_count = candidate.get("neighbor_count")
    if (
        isinstance(neighbor_count, (int, float))
        and not isinstance(neighbor_count, bool)
        and neighbor_count >= 5000
    ):
        return "dropped", "farm"
    if _truthy(candidate.get("business")):
        return "dropped", "business"
    if _truthy(candidate.get("ads")):
        return "dropped", "ad"
    return "pool", ""


def import_candidates(
    state: Any,
    rows: list[dict],
    *,
    own_blog_id: str = "",
    today: Any = None,
    force: bool = False,
) -> int:
    if not isinstance(rows, list):
        raise EngagementError("invalid_candidates", "rows must be a list")
    normalized = [_normalize_candidate_row(row, index) for index, row in enumerate(rows)]
    today_date = _coerce_today(today)
    for candidate in normalized:
        status, reason = vet_candidate(candidate, own_blog_id=own_blog_id, today=today_date)
        existing = state.get_engagement_candidate(candidate["blog_id"])
        if existing is not None and existing["status"] == "dropped" and not force:
            status, reason = "dropped", existing.get("reason") or ""
        candidate["status"] = status
        candidate["reason"] = reason
        state.upsert_engagement_candidate(candidate)
    return len(normalized)


def list_candidates(state: Any, status: str | None = None) -> list[dict]:
    return state.list_engagement_candidates(status)


def _action_id(day: str, blog_id: str) -> str:
    digest = hashlib.sha256(f"{day}\n{blog_id}".encode()).hexdigest()[:16]
    return f"ea-{digest}"


def _action_kind(candidate: dict) -> str:
    url = str(candidate.get("latest_post_url") or "").strip()
    title = str(candidate.get("latest_post_title") or "").strip()
    return "comment" if url and title else "visit"


def _action_reason(candidate: dict, focus_tags: list[str]) -> str:
    if int(candidate.get("commented_on_us") or 0) > 0:
        return "inbound_commenter"
    candidate_tags = {str(tag).casefold() for tag in (candidate.get("tags") or [])}
    for tag in focus_tags:
        if str(tag).casefold() in candidate_tags:
            return f"tag:{tag}"
    if _action_kind(candidate) == "comment":
        return "recent_post"
    return "visit_only"


def _rank_key(candidate: dict, focus_folded: set[str]) -> tuple:
    tags = {str(tag).casefold() for tag in (candidate.get("tags") or [])}
    overlap = len(tags & focus_folded)
    last_post = _parse_date_value(candidate.get("last_post_at")) or date.min
    return (
        -int(candidate.get("commented_on_us") or 0),
        -overlap,
        -last_post.toordinal(),
        str(candidate.get("blog_id") or ""),
    )


def _action_view(action: dict, candidate: dict | None) -> dict:
    candidate = candidate or {}
    return {
        "action_id": action["action_id"],
        "blog_id": action["blog_id"],
        "day": action["day"],
        "kind": action["kind"],
        "reason": action.get("reason") or "",
        "status": action["status"],
        "created_at": action.get("created_at") or "",
        "url": candidate.get("url") or "",
        "name": candidate.get("name"),
        "tags": list(candidate.get("tags") or []),
        "latest_post_url": candidate.get("latest_post_url"),
        "latest_post_title": candidate.get("latest_post_title"),
        "commented_on_us": int(candidate.get("commented_on_us") or 0),
    }


def make_plan(
    state: Any,
    day: Any,
    *,
    limit: int | None = None,
    focus_tags: list[str] | None = None,
    cooldown_days: int | None = None,
    own_blog_id: str = "",
    force: bool = False,
    cfg: Any = None,
) -> dict:
    day_str = _normalize_day(day)
    day_date = date.fromisoformat(day_str)
    eng = _engagement_cfg(cfg)
    max_actions = int(eng.max_actions_per_day)
    if limit is None:
        effective_limit = max_actions
    else:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise EngagementError("invalid_limit", str(limit))
        effective_limit = min(limit, max_actions)
    if focus_tags is None:
        focus_tags = list(eng.focus_tags)
    if not isinstance(focus_tags, list) or any(not isinstance(tag, str) for tag in focus_tags):
        raise EngagementError("invalid_focus_tags", "focus_tags must be a list of strings")
    if cooldown_days is None:
        cooldown_days = int(eng.cooldown_days)
    if isinstance(cooldown_days, bool) or not isinstance(cooldown_days, int) or cooldown_days < 0:
        raise EngagementError("invalid_cooldown_days", str(cooldown_days))

    candidates = state.list_engagement_candidates()
    by_id: dict[str, dict] = {}
    for candidate in candidates:
        if candidate["status"] == "pool":
            new_status, new_reason = vet_candidate(
                candidate, own_blog_id=own_blog_id, today=day_date
            )
            if new_status != candidate["status"] or new_reason != (candidate.get("reason") or ""):
                state.set_engagement_candidate_status(
                    candidate["blog_id"], new_status, new_reason
                )
                candidate = {**candidate, "status": new_status, "reason": new_reason}
        by_id[candidate["blog_id"]] = candidate
    skipped_dropped = sum(1 for item in by_id.values() if item["status"] == "dropped")
    focus_folded = {tag.casefold() for tag in focus_tags if tag.strip()}

    all_actions = state.list_engagement_actions()
    day_actions = [action for action in all_actions if action["day"] == day_str]
    existing_planned = [action for action in day_actions if action["status"] == "planned"]
    spent = sum(1 for action in day_actions if action["status"] in ACTION_STATUSES)
    cooldown_start = (day_date - timedelta(days=cooldown_days)).isoformat()
    excluded_blogs = {
        action["blog_id"]
        for action in all_actions
        if (
            action["status"] in ACTION_STATUSES
            and action["day"] == day_str
            or action["day"] < day_str
            and action["day"] >= cooldown_start
        )
    }
    base_pool = [
        candidate
        for candidate in by_id.values()
        if candidate["status"] == "pool" and candidate["blog_id"] not in excluded_blogs
    ]

    if existing_planned and not force:
        planned_ids = {action["blog_id"] for action in existing_planned}
        actions = [
            _action_view(action, by_id.get(action["blog_id"]))
            for action in existing_planned
        ]
        actions.sort(
            key=lambda item: _rank_key(
                by_id.get(item["blog_id"], {"blog_id": item["blog_id"]}), focus_folded
            )
        )
        remaining = len(
            [candidate for candidate in base_pool if candidate["blog_id"] not in planned_ids]
        )
        return {
            "day": day_str,
            "actions": actions,
            "skipped_dropped": skipped_dropped,
            "remaining_pool": remaining,
        }

    if existing_planned and force:
        state.delete_engagement_actions(day_str, "planned")

    slots = max(0, effective_limit - spent)
    ranked = sorted(base_pool, key=lambda candidate: _rank_key(candidate, focus_folded))
    actions = []
    for candidate in ranked[:slots]:
        kind = _action_kind(candidate)
        reason = _action_reason(candidate, focus_tags)
        action_id = _action_id(day_str, candidate["blog_id"])
        created_at = utc_now_iso()
        state.add_engagement_action(
            action_id,
            candidate["blog_id"],
            day_str,
            kind,
            reason,
            status="planned",
            created_at=created_at,
        )
        row = {
            "action_id": action_id,
            "blog_id": candidate["blog_id"],
            "day": day_str,
            "kind": kind,
            "reason": reason,
            "status": "planned",
            "created_at": created_at,
        }
        actions.append(_action_view(row, candidate))
    return {
        "day": day_str,
        "actions": actions,
        "skipped_dropped": skipped_dropped,
        "remaining_pool": len(base_pool) - len(actions),
    }


def record_action(
    state: Any,
    blog_id: str,
    day: Any,
    status: str,
    note: str = "",
) -> dict:
    if status not in ACTION_STATUSES:
        raise EngagementError("invalid_action_status", str(status))
    day_str = _normalize_day(day)
    if not isinstance(note, str):
        raise EngagementError("invalid_note", "note must be a string")
    candidate = state.get_engagement_candidate(blog_id)
    if candidate is None:
        raise EngagementError("unknown_blog", str(blog_id))
    existing = state.get_engagement_action_for_day(blog_id, day_str)
    if existing is not None:
        state.update_engagement_action(
            existing["action_id"], status, note if note != "" else None
        )
        return state.get_engagement_action(existing["action_id"]) or existing
    action_id = _action_id(day_str, blog_id)
    state.add_engagement_action(
        action_id,
        blog_id,
        day_str,
        _action_kind(candidate),
        note if note != "" else "manual",
        status=status,
    )
    return state.get_engagement_action(action_id) or {}
