# ruff: noqa: BLE001, S110
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .browser import SELECTORS, navigate
from .config import TEMPLATES_DIR, CommentsConfig, Config, default_home
from .llm import chat_completion
from .models import utc_now_iso
from .persona import (
    PersonaProfile,
    get_active_persona,
    identity_leaks,
    persona_prompt,
    strip_markup,
)
from .publish import login_state, normalize_text
from .state import LockBusy, RunLock, State

KST = ZoneInfo("Asia/Seoul")
EMOJI_RE = re.compile(
    "^(?:[\U0001f000-\U0001faff]|[\u2600-\u27bf]|[\u2b00-\u2bff])"
    "(?:\ufe0f|\u200d(?:[\U0001f000-\U0001faff]|[\u2600-\u27bf])|\U0001f3fb-\U0001f3ff)*"
)
URL_RE = re.compile(
    r"(?:https?://\S+|www\.\S+|\b[a-z0-9-]+\.(?:com|net|org|kr|co|io|me|ly|gl|be)\b)",
    re.IGNORECASE,
)
PHONE_RE = re.compile(r"(?:\+?82[-.\s]?)?0\d{1,2}[-.\s]\d{3,4}[-.\s]\d{4}")
SPAM_WORDS = (
    "광고",
    "홍보",
    "무료",
    "최저가",
    "대출",
    "카지노",
    "토토",
    "가입",
    "상담",
    "판매",
    "구입",
    "클릭",
    "링크",
    "디엠",
    "텔레그램",
    "오픈채팅",
    "부업",
    "알바",
    "수익",
)
PRAISE_WORDS = (
    "감사",
    "고맙",
    "좋아요",
    "좋은",
    "멋져",
    "멋집",
    "유익",
    "도움",
    "잘 봤",
    "최고",
    "훌륭",
    "대단",
    "정리",
    "깔끔",
    "공감",
    "유용",
    "알찬",
    "사랑",
    "짱",
)
QUESTION_RE = re.compile(
    r"(?:\?|어떻게|무엇|뭐가|뭔가|왜|언제|어디|누구|얼마|"
    r"있나요|되나요|인가요|할까요|일까요|건가요|을까요|를까요|한가요|가요|나요|까요)"
)


class CommentError(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


@dataclass(frozen=True)
class CommentOutcome:
    reply_id: str
    status: str
    observed: dict
    receipt_path: str | None = None
    checked_at: str = ""


def _comments_cfg(cfg: Any) -> CommentsConfig:
    if cfg is None:
        return CommentsConfig()
    if isinstance(cfg, CommentsConfig):
        return cfg
    if hasattr(cfg, "comments"):
        return cfg.comments
    return CommentsConfig()


def _field(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _prompt_environment() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=False,
        undefined=StrictUndefined,
        keep_trailing_newline=True,
    )


# triage


def classify_comment(text: Any) -> str:
    value = str(text or "").strip()
    if not value:
        return "other"
    if URL_RE.search(value) or PHONE_RE.search(value):
        return "spam"
    if any(word in value for word in SPAM_WORDS):
        return "spam"
    if QUESTION_RE.search(value):
        return "question"
    if any(word in value for word in PRAISE_WORDS):
        return "praise"
    return "other"


def is_polite_korean(text: Any) -> bool:
    value = re.sub(r"[^\w]+$", "", str(text or "").strip())
    if not value:
        return False
    return value.endswith(("니다", "요", "죠", "니까", "십시오"))


def comment_reply_digest(comment_id: str, post_url: str, text: str) -> str:
    payload = f"{comment_id}\n{post_url}\n{text}".encode()
    return hashlib.sha256(payload).hexdigest()


def import_comments(
    state: State,
    items: Sequence[dict],
    *,
    cfg: Config | None = None,
    self_authors: Iterable[str] = (),
) -> dict:
    if not isinstance(items, (list, tuple)):
        raise CommentError("invalid_comment_items", "expected a list")
    self_set = {str(author).strip().lower() for author in self_authors if str(author).strip()}
    if cfg is not None and str(cfg.blog_id or "").strip():
        self_set.add(str(cfg.blog_id).strip().lower())
    imported = 0
    duplicates = 0
    skipped: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            raise CommentError("invalid_comment_item", "not_object")
        comment_id = str(item.get("comment_id") or "").strip()
        post_url = str(item.get("post_url") or "").strip()
        text = item.get("text")
        if not comment_id:
            raise CommentError("invalid_comment_item", "comment_id")
        if not post_url:
            raise CommentError("invalid_comment_item", "post_url")
        if not isinstance(text, str) or not text.strip():
            raise CommentError("invalid_comment_item", "text")
        author_raw = item.get("author")
        author = str(author_raw).strip() if author_raw is not None else ""
        post_id_raw = item.get("post_id")
        post_id = str(post_id_raw).strip() if post_id_raw is not None else None
        if state.get_comment(comment_id, post_url) is not None:
            duplicates += 1
            continue
        topic_class = classify_comment(text)
        status = "new"
        skip = False
        if topic_class == "spam":
            status = "skipped"
            skip = True
        if author and author.lower() in self_set:
            status = "skipped"
            skip = True
        inserted = state.insert_comment(
            comment_id,
            post_url,
            text.strip(),
            topic_class,
            status,
            post_id=post_id or None,
            author=author or None,
        )
        if not inserted:
            duplicates += 1
            continue
        if skip:
            skipped.append(comment_id)
        else:
            imported += 1
    return {"imported": imported, "duplicates": duplicates, "skipped": skipped}


def collect_comments(page: Any, post_url: str) -> list[dict]:
    results: list[dict] = []
    try:
        locator = page.locator(SELECTORS["comment_item"])
        count = locator.count()
    except Exception:
        return results
    for index in range(count):
        node = locator.nth(index)
        try:
            comment_id = str(node.get_attribute("data-comment-id") or "").strip()
        except Exception:
            comment_id = ""
        if not comment_id:
            continue
        author = ""
        try:
            author_loc = node.locator(SELECTORS["comment_author"])
            if author_loc.count() > 0:
                author = author_loc.first.inner_text().strip()
            if not author:
                author = str(node.get_attribute("data-author") or "").strip()
        except Exception:
            author = ""
        text = ""
        try:
            text_loc = node.locator(SELECTORS["comment_text"])
            if text_loc.count() > 0:
                text = text_loc.first.inner_text().strip()
            if not text:
                text = str(node.get_attribute("data-text") or "").strip()
            if not text:
                text = node.inner_text().strip()
        except Exception:
            text = ""
        if not text:
            continue
        results.append(
            {
                "comment_id": comment_id,
                "post_url": post_url,
                "author": author,
                "text": text,
            }
        )
    return results


# drafting


def _call_llm(messages: list[dict], cfg: Any, llm: Any, transport: Any) -> str:
    if callable(llm):
        return str(llm(messages))
    if cfg is None or not hasattr(cfg, "model"):
        raise CommentError("llm_config_missing")
    return chat_completion(messages, cfg, transport=transport)


def _trim_length(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    space = cut.rfind(" ")
    if space >= max(1, int(limit * 0.5)):
        cut = cut[:space]
    return cut.rstrip()


def _has_link(text: str) -> str:
    match = URL_RE.search(text)
    return match.group(0) if match else ""


def draft_reply(
    comment: dict | str,
    post_title: str = "",
    *,
    persona: PersonaProfile | dict | None = None,
    cfg: Any = None,
    llm: Any = None,
    transport: Any = None,
) -> str:
    comment_text = str(comment.get("text", "")) if isinstance(comment, dict) else str(comment)
    cc = _comments_cfg(cfg)
    template = _prompt_environment().get_template("prompts/comment.md")
    rendered = template.render(
        comment_text=comment_text,
        post_title=post_title or "",
        comment_author=str(comment.get("author", "")) if isinstance(comment, dict) else "",
        persona_prompt=persona_prompt(persona, "comment"),
        max_length=cc.max_length,
    )
    messages: list[dict] = [
        {
            "role": "system",
            "content": (
                "You write short Korean blog comment replies. Output only the reply text, "
                "no markdown, no HTML, no links."
            ),
        },
        {"role": "user", "content": rendered},
    ]
    last_reason = "comment_polite_guard"
    for attempt in range(4):
        raw = _call_llm(messages, cfg, llm, transport)
        cleaned = strip_markup(raw)
        if not cleaned:
            raise CommentError("comment_empty")
        link = _has_link(cleaned)
        if link:
            raise CommentError("comment_link_forbidden", link)
        leaks = identity_leaks(cleaned, persona)
        if leaks:
            raise CommentError("persona_identity_leak", ",".join(leaks))
        cleaned = _trim_length(cleaned, cc.max_length)
        if not cleaned:
            raise CommentError("comment_empty")
        if cc.require_polite and not is_polite_korean(cleaned):
            last_reason = "comment_polite_guard"
            if attempt < 3:
                messages = messages + [
                    {"role": "assistant", "content": str(raw)[:1000]},
                    {
                        "role": "user",
                        "content": (
                            "이전 답글은 존댓말로 끝나지 않았습니다. "
                            "해요체나 존댓말(합니다체)로 1~2문장만 다시 작성하세요. "
                            "설명이나 마크다운 없이 답글 본문만 출력하세요."
                        ),
                    },
                ]
                continue
            raise CommentError(last_reason)
        return cleaned
    raise CommentError(last_reason)


def _post_title_for(state: State, comment: dict) -> str:
    post_id = comment.get("post_id")
    if not post_id:
        return ""
    draft = state.get_draft(str(post_id))
    return str(draft["title"]) if draft else ""


def queue_reply(state: State, comment_id: str, text: str, *, post_url: str | None = None) -> dict:
    comment = state.get_comment(comment_id, post_url)
    if comment is None:
        raise CommentError("comment_not_found", comment_id)
    url = str(comment["post_url"])
    _refuse_prior_attempts(state, url, comment_id)
    digest = comment_reply_digest(comment_id, url, text)
    reply_id = f"rep-{digest[:12]}"
    existing = state.get_comment_reply(reply_id)
    if existing is not None:
        return existing
    state.create_comment_reply(reply_id, comment_id, digest, text, "pending", post_url=url)
    row = state.get_comment_reply(reply_id)
    assert row is not None
    return row


def draft_replies(
    state: State,
    cfg: Config,
    ids: Sequence[str] | None = None,
    *,
    llm: Any = None,
    transport: Any = None,
    dry_run: bool = False,
    persona: PersonaProfile | dict | None = None,
) -> list[dict]:
    cc = _comments_cfg(cfg)
    selected: list[dict] = []
    if ids:
        all_comments = state.list_comments()
        for comment_id in ids:
            matches = [item for item in all_comments if item["comment_id"] == comment_id]
            if not matches:
                raise CommentError("comment_not_found", comment_id)
            for comment in matches:
                if comment.get("topic_class") == "spam" or comment.get("status") == "skipped":
                    continue
                selected.append(comment)
    else:
        selected = [
            comment
            for comment in state.list_comments()
            if comment.get("status") == "new"
            and comment.get("topic_class") != "spam"
            and _blocking_attempt(
                state, str(comment["post_url"]), str(comment["comment_id"])
            )
            is None
        ]
    active = persona if persona is not None else get_active_persona(state, cfg)
    pending = len(state.list_comment_replies(status="pending"))
    results: list[dict] = []
    for comment in selected:
        comment_id = str(comment["comment_id"])
        post_url = str(comment["post_url"])
        if _blocking_attempt(state, post_url, comment_id) is not None:
            if ids:
                _refuse_prior_attempts(state, post_url, comment_id)
            continue
        if pending >= cc.max_pending:
            raise CommentError("comment_backlog_cap_reached", f"{pending}/{cc.max_pending}")
        text = draft_reply(
            comment,
            _post_title_for(state, comment),
            persona=active,
            cfg=cfg,
            llm=llm,
            transport=transport,
        )
        digest = comment_reply_digest(comment_id, post_url, text)
        reply_id = f"rep-{digest[:12]}"
        if dry_run:
            results.append(
                {
                    "comment_id": comment_id,
                    "post_url": post_url,
                    "reply_id": reply_id,
                    "digest": digest,
                    "text": text,
                    "status": "dry_run",
                }
            )
            pending += 1
            continue
        row = queue_reply(state, comment_id, text, post_url=post_url)
        state.set_comment_status(comment_id, "drafted", post_url)
        pending += 1
        results.append(
            {
                "comment_id": comment_id,
                "post_url": post_url,
                "reply_id": row["reply_id"],
                "digest": row["digest"],
                "text": row["text"],
                "status": row["status"],
            }
        )
    return results


# approval


def approve_reply(state: State, reply_id: str, digest: str) -> dict:
    detail = state.get_comment_reply_detail(reply_id)
    if detail is None:
        raise CommentError("reply_not_found", reply_id)
    if detail["digest"] != digest:
        raise CommentError("digest_mismatch", reply_id)
    post_url = detail.get("post_url")
    if post_url:
        expected = comment_reply_digest(detail["comment_id"], str(post_url), detail["text"])
        if expected != digest:
            raise CommentError("digest_mismatch", reply_id)
    state.set_comment_reply_status(reply_id, "approved", detail.get("note") or "")
    updated = state.get_comment_reply_detail(reply_id)
    assert updated is not None
    return updated


def reject_reply(state: State, reply_id: str, note: str = "") -> dict:
    detail = state.get_comment_reply_detail(reply_id)
    if detail is None:
        raise CommentError("reply_not_found", reply_id)
    state.set_comment_reply_status(reply_id, "rejected", note)
    updated = state.get_comment_reply_detail(reply_id)
    assert updated is not None
    return updated


def require_approved_reply(state: State, reply_id: str) -> dict:
    detail = state.get_comment_reply_detail(reply_id)
    if detail is None:
        raise CommentError("reply_not_found", reply_id)
    if detail.get("status") != "approved":
        raise CommentError("not_approved", reply_id)
    post_url = detail.get("post_url")
    if post_url:
        expected = comment_reply_digest(detail["comment_id"], str(post_url), detail["text"])
        if expected != detail["digest"]:
            raise CommentError("digest_mismatch", reply_id)
    return detail


# caps and attempt guards


def _parse_dt(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def check_comment_caps(
    state: State,
    cfg: Any,
    *,
    now: datetime | str | None = None,
    post_id: str | None = None,
) -> None:
    _ = post_id
    cc = _comments_cfg(cfg)
    if isinstance(now, str):
        now_dt = _parse_dt(now) or datetime.now(UTC)
    elif isinstance(now, datetime):
        now_dt = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
    else:
        now_dt = datetime.now(UTC)
    today_kst = now_dt.astimezone(KST).date()
    posted = state.query(
        "SELECT * FROM comment_attempts WHERE status IN ('posted', 'unknown')"
    )
    daily = 0
    latest: datetime | None = None
    for attempt in posted:
        stamp = _parse_dt(attempt.get("finished_at") or attempt.get("started_at"))
        if stamp is None:
            continue
        if stamp.astimezone(KST).date() == today_kst:
            daily += 1
        if latest is None or stamp > latest:
            latest = stamp
    if daily >= cc.max_per_day:
        raise CommentError("comment_daily_cap_reached", f"{daily}/{cc.max_per_day}")
    if latest is not None:
        elapsed = (now_dt - latest).total_seconds()
        if elapsed < cc.min_interval_seconds:
            raise CommentError(
                "comment_interval_not_elapsed",
                f"{int(elapsed)}<{cc.min_interval_seconds}",
            )
    pending = len(state.list_comment_replies(status="pending"))
    if pending >= cc.max_pending:
        raise CommentError("comment_backlog_cap_reached", f"{pending}/{cc.max_pending}")


def _blocking_attempt(
    state: State, post_url: str, comment_id: str
) -> tuple[str, dict] | None:
    attempts = state.comment_attempts_for_comment(post_url, comment_id)
    for attempt in attempts:
        if attempt.get("status") == "posted":
            return "comment_already_posted", attempt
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
            "comment_outcome_unknown"
            if latest.get("status") == "unknown"
            else "comment_in_progress"
        )
        return reason, latest
    return None


def blocking_comment_reason(state: State, post_url: str, comment_id: str) -> str | None:
    found = _blocking_attempt(state, post_url, comment_id)
    return found[0] if found else None


def _refuse_prior_attempts(state: State, post_url: str, comment_id: str) -> None:
    found = _blocking_attempt(state, post_url, comment_id)
    if found is not None:
        reason, attempt = found
        raise CommentError(reason, str(attempt.get("attempt_id", "")))


def _require_reply_approval(draft: dict, approval: Any) -> None:
    if approval is None:
        raise CommentError("not_approved")
    if str(_field(approval, "status", "") or "") != "approved":
        raise CommentError("not_approved")
    approval_digest = str(_field(approval, "digest", "") or "")
    if approval_digest != str(draft.get("digest", "")):
        raise CommentError("digest_mismatch")
    approval_reply = str(_field(approval, "reply_id", "") or "")
    if approval_reply and approval_reply != str(draft.get("reply_id", "")):
        raise CommentError("approval_reply_mismatch")
    expected = comment_reply_digest(
        str(draft.get("comment_id", "")),
        str(draft.get("post_url", "")),
        str(draft.get("text", "")),
    )
    if expected != str(draft.get("digest", "")):
        raise CommentError("digest_mismatch")


# browser composition


def _split_leading_emoji(text: str) -> tuple[str, str]:
    match = EMOJI_RE.match(text)
    if not match:
        return "", text
    return match.group(0), text[match.end() :]


def _clear_field(page: Any, target: Any) -> None:
    try:
        target.fill("")
    except Exception:
        try:
            target.evaluate(
                """(el) => {
                    if ('value' in el && typeof el.value === 'string') { el.value = ''; }
                    else { el.textContent = ''; }
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                }"""
            )
        except Exception:
            pass
    try:
        page.wait_for_timeout(20)
    except Exception:
        pass


def _reply_target_on_page(page: Any) -> str:
    try:
        form = page.locator(SELECTORS["comment_reply_form"])
        if form.count() > 0:
            return str(form.first.get_attribute("data-reply-to") or "").strip()
    except Exception:
        pass
    try:
        bound = page.locator("[data-reply-to]")
        if bound.count() > 0:
            return str(bound.first.get_attribute("data-reply-to") or "").strip()
    except Exception:
        pass
    return ""


def select_reply_target(page: Any, comment_id: str) -> None:
    cid = str(comment_id or "").strip()
    if not cid:
        raise CommentError("comment_target_not_found", "empty")
    try:
        target = page.locator(SELECTORS["comment_target"].format(comment_id=cid))
        count = target.count()
    except Exception:
        count = 0
    if count == 0:
        raise CommentError("comment_target_not_found", cid)
    if _reply_target_on_page(page) == cid:
        return
    node = target.first
    reply_button = node.locator(SELECTORS["comment_reply_button"])
    try:
        button_count = reply_button.count()
    except Exception:
        button_count = 0
    if button_count == 0:
        raise CommentError("comment_target_not_found", f"{cid}:reply_control_missing")
    reply_button.first.click()
    try:
        page.wait_for_timeout(20)
    except Exception:
        pass
    observed = _reply_target_on_page(page)
    if observed != cid:
        raise CommentError("comment_target_not_found", f"{cid}:bind_failed:{observed}")


def compose_reply(
    page: Any, text: str, *, comment_id: str | None = None, delay_ms: int = 500
) -> None:
    if comment_id:
        select_reply_target(page, comment_id)
    field = page.locator(SELECTORS["comment_input"])
    if field.count() == 0:
        raise CommentError("comment_control_missing", SELECTORS["comment_input"])
    target = field.first
    target.click()
    _clear_field(page, target)
    try:
        target.click()
    except Exception:
        pass
    value = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    value = " ".join(part.strip() for part in value.splitlines() if part.strip())
    if not value:
        return
    emoji, rest = _split_leading_emoji(value)
    if emoji:
        page.keyboard.insert_text(emoji)
        page.wait_for_timeout(delay_ms)
        if rest:
            page.keyboard.insert_text(rest)
            page.wait_for_timeout(delay_ms)
    else:
        page.keyboard.insert_text(value)
        page.wait_for_timeout(delay_ms)


def comment_readback(page: Any) -> dict:
    box_text = ""
    field = page.locator(SELECTORS["comment_input"])
    if field.count() > 0:
        target = field.first
        tag = ""
        try:
            tag = str(target.evaluate("el => (el.tagName || '').toLowerCase()"))
        except Exception:
            tag = ""
        if tag in ("textarea", "input"):
            try:
                box_text = target.input_value()
            except Exception:
                box_text = ""
        else:
            try:
                box_text = target.inner_text()
            except Exception:
                try:
                    box_text = target.text_content() or ""
                except Exception:
                    box_text = ""
        normalized_box = normalize_text(box_text)
        hint_loc = page.locator(SELECTORS["comment_hint"])
        if hint_loc.count() > 0:
            try:
                hint_text = normalize_text(hint_loc.first.inner_text())
                visible = bool(hint_loc.first.is_visible())
                if visible and hint_text and normalized_box == hint_text:
                    normalized_box = ""
            except Exception:
                pass
        box_text = normalized_box
    else:
        box_text = ""
    posted: list[str] = []
    locator = page.locator(SELECTORS["comment_posted_text"])
    try:
        count = locator.count()
    except Exception:
        count = 0
    for index in range(count):
        try:
            raw = locator.nth(index).inner_text()
        except Exception:
            try:
                raw = locator.nth(index).text_content() or ""
            except Exception:
                raw = ""
        value = normalize_text(raw)
        if value:
            posted.append(value)
    return {
        "box_text": normalize_text(box_text),
        "posted_texts": posted,
        "reply_to_comment_id": _reply_target_on_page(page),
    }


def compare_comment_readback(expected: Any, observed: Any) -> list[str]:
    problems: list[str] = []
    if isinstance(expected, dict):
        exp = normalize_text(expected.get("text", ""))
        exp_target: str | None = str(expected.get("comment_id", "") or "")
    else:
        exp = normalize_text(expected)
        exp_target = None
    obs = ""
    if isinstance(observed, dict):
        obs = normalize_text(observed.get("box_text", ""))
    elif observed is not None:
        obs = normalize_text(observed)
    if exp != obs:
        problems.append(f"box_text_mismatch:expected={exp!r},observed={obs!r}")
    if exp_target is not None:
        obs_target = ""
        if isinstance(observed, dict):
            obs_target = str(observed.get("reply_to_comment_id", "") or "").strip()
        if exp_target != obs_target:
            problems.append(
                f"reply_target_mismatch:expected={exp_target!r},observed={obs_target!r}"
            )
    return problems


def _write_receipt(
    receipt_dir: Path,
    prefix: str,
    payload: dict,
    screenshot_bytes: bytes | None,
) -> tuple[Path, Path | None]:
    receipt_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime()) + f"-{time.time_ns() % 1000000:06d}Z"
    json_path = receipt_dir / f"{stamp}-{prefix}.json"
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    png_path = None
    if screenshot_bytes:
        png_path = receipt_dir / f"{stamp}-{prefix}.png"
        png_path.write_bytes(screenshot_bytes)
    return json_path, png_path


def _close_page_quietly(page: Any) -> None:
    try:
        if not page.is_closed():
            page.close()
    except Exception:
        pass


def rehearse_reply(
    page: Any,
    draft: dict | str,
    *,
    delay_ms: int = 500,
    receipt_dir: Path | str | None = None,
) -> dict:
    if isinstance(draft, dict):
        text = str(draft.get("text", ""))
        comment_id = str(draft.get("comment_id", "") or "")
        expected: Any = draft
    else:
        text = str(draft)
        comment_id = ""
        expected = text
    if comment_id:
        select_reply_target(page, comment_id)
    compose_reply(page, text, delay_ms=delay_ms)
    observed = comment_readback(page)
    mismatches = compare_comment_readback(expected, observed)
    png_bytes: bytes | None = None
    try:
        png_bytes = page.screenshot(full_page=True)
    except Exception:
        png_bytes = None
    payload = {
        "kind": "comment_rehearse",
        "text": normalize_text(text),
        "checked_at": utc_now_iso(),
        "status": "ok" if not mismatches else "mismatch",
        "mismatches": mismatches,
        "observed": observed,
        "submitted": False,
    }
    result: dict[str, Any] = {
        "ok": not mismatches,
        "status": "ok" if not mismatches else "mismatch",
        "readback": observed,
        "mismatches": mismatches,
        "submitted": False,
        "receipt_json": None,
        "receipt_png": None,
        "receipt": payload,
    }
    if receipt_dir is not None:
        json_path, png_path = _write_receipt(Path(receipt_dir), "comment-rehearse", payload, png_bytes)
        result["receipt_json"] = str(json_path)
        result["receipt_png"] = str(png_path) if png_path else None
    try:
        field = page.locator(SELECTORS["comment_input"])
        if field.count() > 0:
            _clear_field(page, field.first)
    except Exception:
        pass
    _close_page_quietly(page)
    if mismatches:
        raise CommentError("comment_readback_mismatch", ";".join(mismatches))
    return result


def _page_comments(page: Any) -> list[dict]:
    results: list[dict] = []
    try:
        locator = page.locator(SELECTORS["comment_item"])
        count = locator.count()
    except Exception:
        return results
    for index in range(count):
        node = locator.nth(index)
        try:
            comment_id = str(node.get_attribute("data-comment-id") or "").strip()
        except Exception:
            comment_id = ""
        if not comment_id:
            continue
        text = ""
        for key in ("comment_posted_text", "comment_text"):
            try:
                loc = node.locator(SELECTORS[key])
                if loc.count() > 0:
                    text = loc.first.inner_text().strip()
                    if text:
                        break
            except Exception:
                pass
        if not text:
            try:
                text = node.inner_text().strip()
            except Exception:
                text = ""
        author = ""
        try:
            author_loc = node.locator(SELECTORS["comment_author"])
            if author_loc.count() > 0:
                author = author_loc.first.inner_text().strip()
        except Exception:
            author = ""
        try:
            reply_to = str(node.get_attribute("data-reply-to") or "").strip()
        except Exception:
            reply_to = ""
        results.append(
            {
                "comment_id": comment_id,
                "text": text,
                "normalized_text": normalize_text(text),
                "author": author,
                "reply_to_comment_id": reply_to,
            }
        )
    return results


def _wait_for_posted_comment(
    page: Any,
    expected: str,
    previous_ids: set[str],
    *,
    reply_to: str | None = None,
    timeout_ms: int = 5000,
    poll_ms: int = 50,
) -> str:
    expected_norm = normalize_text(expected)
    deadline = time.monotonic() + timeout_ms / 1000.0
    while True:
        err_loc = page.locator(SELECTORS["comment_error"])
        if err_loc.count() > 0:
            try:
                if err_loc.first.is_visible():
                    detail = (
                        err_loc.first.get_attribute("data-comment-error")
                        or err_loc.first.inner_text()
                        or "comment_failed"
                    )
                    raise CommentError("comment_post_failed", str(detail))
            except CommentError:
                raise
            except Exception:
                pass
        entries = _page_comments(page)
        new_entries = [entry for entry in entries if entry["comment_id"] not in previous_ids]
        for entry in new_entries:
            if not expected_norm or entry["normalized_text"] != expected_norm:
                continue
            entry_target = entry.get("reply_to_comment_id") or ""
            if reply_to and entry_target and entry_target != reply_to:
                continue
            return str(entry["comment_id"])
        if time.monotonic() >= deadline:
            existing_match = any(
                entry["normalized_text"] == expected_norm for entry in entries
            )
            if existing_match:
                raise CommentError("comment_post_mismatch", "existing_only")
            raise CommentError("comment_post_timeout", str(timeout_ms))
        page.wait_for_timeout(poll_ms)


def post_reply(
    page: Any,
    draft: dict,
    approval: Any,
    cfg: Any,
    state: State | None = None,
    *,
    delay_ms: int | None = None,
    submit_timeout_ms: int = 5000,
) -> dict:
    cc = _comments_cfg(cfg)
    delay = cc.delay_ms if delay_ms is None else delay_ms
    _require_reply_approval(draft, approval)
    reply_id = str(draft.get("reply_id", ""))
    digest = str(draft.get("digest", ""))
    post_url = str(draft.get("post_url", ""))
    comment_id = str(draft.get("comment_id", ""))
    if state is not None:
        _refuse_prior_attempts(state, post_url, comment_id)
        check_comment_caps(state, cfg)
    attempt_id = f"catt-{uuid.uuid4().hex[:12]}"
    started_at = utc_now_iso()
    if state is not None:
        state.create_comment_attempt(
            attempt_id,
            reply_id,
            digest,
            status="started",
            post_url=post_url or None,
            comment_id=comment_id or None,
            target_url=post_url or None,
            started_at=started_at,
        )
    clicked = False
    try:
        if login_state(page) != "logged_in":
            raise CommentError("naver_login_required")
        select_reply_target(page, comment_id)
        compose_reply(page, str(draft.get("text", "")), delay_ms=delay)
        observed = comment_readback(page)
        mismatches = compare_comment_readback(draft, observed)
        if mismatches:
            _close_page_quietly(page)
            raise CommentError("comment_readback_mismatch", ";".join(mismatches))
        previous_ids = {entry["comment_id"] for entry in _page_comments(page)}
        button = page.locator(SELECTORS["comment_submit"])
        if button.count() == 0:
            raise CommentError("comment_control_missing", SELECTORS["comment_submit"])
        clicked = True
        button.first.click()
        posted_comment_id = _wait_for_posted_comment(
            page,
            str(draft.get("text", "")),
            previous_ids,
            reply_to=comment_id or None,
            timeout_ms=submit_timeout_ms,
        )
        finished_at = utc_now_iso()
        if state is not None:
            state.finish_comment_attempt(
                attempt_id,
                "posted",
                target_url=post_url or None,
                finished_at=finished_at,
                posted_comment_id=posted_comment_id,
            )
        return {
            "attempt_id": attempt_id,
            "reply_id": reply_id,
            "digest": digest,
            "status": "posted",
            "posted_comment_id": posted_comment_id,
            "target_url": post_url or None,
            "error": None,
            "started_at": started_at,
            "finished_at": finished_at,
        }
    except Exception as exc:
        if isinstance(exc, CommentError):
            error = f"{exc.reason}:{exc.detail}" if exc.detail else exc.reason
        else:
            error = f"{type(exc).__name__}:{exc}"
        finished_at = utc_now_iso()
        if clicked:
            if state is not None:
                state.finish_comment_attempt(
                    attempt_id, "unknown", error=error, finished_at=finished_at
                )
            return {
                "attempt_id": attempt_id,
                "reply_id": reply_id,
                "digest": digest,
                "status": "unknown",
                "posted_comment_id": None,
                "target_url": post_url or None,
                "error": error,
                "started_at": started_at,
                "finished_at": finished_at,
            }
        if state is not None:
            state.finish_comment_attempt(
                attempt_id, "failed", error=error, finished_at=finished_at
            )
        if isinstance(exc, CommentError):
            raise
        raise CommentError("comment_post_failed", error) from exc


def run_comment_post(
    cfg: Config,
    state: State,
    reply: dict,
    approval: Any,
    mode: str = "post",
    delay_ms: int | None = None,
) -> dict:
    if mode not in ("post", "rehearse"):
        raise CommentError("invalid_mode", mode)
    draft = dict(reply)
    reply_id = str(draft.get("reply_id", ""))
    if not reply_id:
        digest = str(draft.get("digest", ""))
        reply_id = f"rep-{digest[:12]}"
        draft["reply_id"] = reply_id
    detail = state.get_comment_reply_detail(reply_id) if state is not None else None
    if detail is not None:
        for key in (
            "post_url",
            "post_id",
            "comment_id",
            "comment_text",
            "comment_author",
            "topic_class",
        ):
            if not draft.get(key):
                draft[key] = detail.get(key)
    expected = comment_reply_digest(
        str(draft.get("comment_id", "")),
        str(draft.get("post_url", "") or ""),
        str(draft.get("text", "")),
    )
    if draft.get("digest") and str(draft["digest"]) != expected:
        raise CommentError("digest_mismatch", reply_id)
    draft["digest"] = draft.get("digest") or expected
    cc = _comments_cfg(cfg)
    delay = cc.delay_ms if delay_ms is None else delay_ms
    if mode == "post":
        _require_reply_approval(draft, approval)
    try:
        with RunLock(cfg.home / "comments.lock"):
            post_url = str(draft.get("post_url", "") or "")
            comment_id = str(draft.get("comment_id", "") or "")
            _refuse_prior_attempts(state, post_url, comment_id)
            if mode == "post":
                check_comment_caps(state, cfg)
            from . import browser as browser_mod

            work = browser_mod.attach(cfg.cdp_endpoint)
            try:
                page = work.page
                if not post_url:
                    raise CommentError("comment_post_url_missing", reply_id)
                navigate(page, post_url)
                if login_state(page) != "logged_in":
                    raise CommentError("naver_login_required")
                select_reply_target(page, comment_id)
                if mode == "rehearse":
                    receipt_dir = cfg.receipts_dir / "comments" / reply_id
                    result = rehearse_reply(
                        page, draft, delay_ms=delay, receipt_dir=receipt_dir
                    )
                    return {
                        "attempt_id": f"rehearse-{reply_id}",
                        "reply_id": reply_id,
                        "digest": draft["digest"],
                        "status": "rehearsed" if result.get("ok") else "rehearse_mismatch",
                        "target_url": result.get("receipt_json"),
                        "error": None,
                        "started_at": utc_now_iso(),
                        "finished_at": utc_now_iso(),
                        "receipt_json": result.get("receipt_json"),
                        "receipt_png": result.get("receipt_png"),
                    }
                return post_reply(page, draft, approval, cfg, state, delay_ms=delay)
            finally:
                work.close()
    except LockBusy as exc:
        raise CommentError("comment_lock_busy") from exc


# verification


def verify_reply(
    driver: Any,
    post_url: str,
    draft: dict,
    *,
    posted_comment_id: str | None = None,
    receipts_dir: Path | str | None = None,
) -> CommentOutcome:
    reply_id = str(draft.get("reply_id", "") or f"rep-{str(draft.get('digest', ''))[:12]}")
    expected = normalize_text(draft.get("text", ""))
    expected_target = str(draft.get("comment_id", "") or "")
    target_id = str(posted_comment_id or "").strip()
    checked_at = utc_now_iso()
    if receipts_dir is None:
        receipt_dir = default_home() / "receipts" / "comments" / reply_id
    else:
        receipt_dir = Path(receipts_dir)
    if driver is None:
        return CommentOutcome(
            reply_id=reply_id,
            status="unverified",
            observed={"reason": "no_session", "expected_text": expected},
            receipt_path=None,
            checked_at=checked_at,
        )
    try:
        if hasattr(driver, "goto") and post_url:
            try:
                current = str(getattr(driver, "url", "") or "")
            except Exception:
                current = ""
            if current != post_url:
                driver.goto(post_url, wait_until="domcontentloaded")
        if hasattr(driver, "url") and login_state(driver) != "logged_in":
            return CommentOutcome(
                reply_id=reply_id,
                status="unverified",
                observed={"reason": "naver_login_required", "expected_text": expected},
                receipt_path=None,
                checked_at=checked_at,
            )
        entries = _page_comments(driver)
    except Exception as exc:
        return CommentOutcome(
            reply_id=reply_id,
            status="unverified",
            observed={
                "reason": f"driver_error:{type(exc).__name__}:{exc}",
                "expected_text": expected,
            },
            receipt_path=None,
            checked_at=checked_at,
        )
    mismatches: list[str] = []
    entry: dict | None = None
    if not target_id:
        status = "unverified"
        observed: dict[str, Any] = {
            "reason": "missing_posted_comment_id",
            "expected_text": expected,
            "posted_comment_id": None,
            "found": False,
        }
    else:
        entry = next(
            (item for item in entries if item["comment_id"] == target_id), None
        )
        if entry is None:
            mismatches.append("posted_comment_id_not_found")
        else:
            if entry["normalized_text"] != expected:
                mismatches.append(
                    f"reply_text_mismatch:expected={expected!r},"
                    f"observed={entry['normalized_text']!r}"
                )
            entry_target = entry.get("reply_to_comment_id") or ""
            if entry_target and expected_target and entry_target != expected_target:
                mismatches.append(
                    f"reply_target_mismatch:expected={expected_target!r},"
                    f"observed={entry_target!r}"
                )
        status = "verified" if not mismatches else "mismatch"
        observed = {
            "expected_text": expected,
            "posted_comment_id": target_id,
            "found": entry is not None,
            "entry": entry,
            "listed_comment_ids": [item["comment_id"] for item in entries],
            "mismatches": mismatches,
        }
    png_bytes: bytes | None = None
    try:
        png_bytes = driver.screenshot(full_page=True)
    except Exception:
        png_bytes = None
    payload = {
        "kind": "comment_verify",
        "reply_id": reply_id,
        "post_url": post_url,
        "checked_at": checked_at,
        "status": status,
        "expected": expected,
        "expected_comment_id": expected_target,
        "posted_comment_id": target_id or None,
        "observed": observed,
        "mismatches": mismatches,
    }
    json_path, _png_path = _write_receipt(receipt_dir, "comment-verify", payload, png_bytes)
    return CommentOutcome(
        reply_id=reply_id,
        status=status,
        observed=observed,
        receipt_path=str(json_path),
        checked_at=checked_at,
    )


def comment_stats(state: State) -> dict:
    def grouped(sql: str) -> dict:
        return {row["status"]: row["n"] for row in state.query(sql)}

    return {
        "comments": state.count("comments"),
        "comments_by_status": grouped(
            "SELECT status, COUNT(*) AS n FROM comments GROUP BY status ORDER BY status"
        ),
        "replies": state.count("comment_replies"),
        "replies_by_status": grouped(
            "SELECT status, COUNT(*) AS n FROM comment_replies GROUP BY status ORDER BY status"
        ),
        "comment_attempts": state.count("comment_attempts"),
        "attempts_by_status": grouped(
            "SELECT status, COUNT(*) AS n FROM comment_attempts GROUP BY status ORDER BY status"
        ),
    }
