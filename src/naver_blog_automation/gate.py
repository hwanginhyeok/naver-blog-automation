from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .models import Approval
from .state import State
from .verify import CheckResult


class GateError(Exception):
    pass


class NotApproved(GateError):
    pass


class DigestMismatch(GateError):
    pass


def _media_fingerprint(media: object) -> dict[str, str]:
    if not media:
        return {}
    if isinstance(media, dict):
        entries = sorted((str(key), value) for key, value in media.items())
    elif isinstance(media, list):
        entries = [(str(index), value) for index, value in enumerate(media)]
    elif isinstance(media, str):
        entries = [("0", media)]
    else:
        return {}
    out: dict[str, str] = {}
    for key, value in entries:
        path = Path(str(value))
        try:
            fingerprint = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            fingerprint = "missing"
        out[key] = fingerprint
    return out


def post_digest(post: dict) -> str:
    payload = {
        "title": post.get("title"),
        "category": post.get("category"),
        "tags": post.get("tags", []),
        "visibility": post.get("visibility"),
        "blocks": post.get("blocks", []),
        "media": _media_fingerprint(post.get("media")),
    }
    canonical = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def record_verification(state: State, post_id: str, result: CheckResult) -> None:
    draft = state.get_draft(post_id)
    with state.transaction():
        state.save_verification(post_id, result.passed, result.reasons)
        if draft is None:
            return
        if not result.passed:
            state.set_draft_status(post_id, "held")
            approval = state.get_approval(post_id)
            if approval is not None and approval.status == "approved":
                state.save_approval(
                    post_id,
                    draft["digest"],
                    "held",
                    "verification_failed",
                )
        elif draft["status"] == "held":
            state.set_draft_status(post_id, "needs_review")


def approve(state: State, post_id: str, digest: str, note: str = "") -> Approval:
    draft = state.get_draft(post_id)
    if draft is None:
        raise NotApproved(f"draft_not_found:{post_id}")
    if draft["digest"] != digest:
        raise DigestMismatch(f"digest_mismatch:{post_id}")
    verification = state.get_verification(post_id)
    if verification is None or not verification["passed"]:
        raise NotApproved(f"verification_not_passed:{post_id}")
    with state.transaction():
        state.save_approval(post_id, digest, "approved", note)
        state.set_draft_status(post_id, "approved")
    approval = state.get_approval(post_id)
    assert approval is not None
    return approval


def reject(state: State, post_id: str, note: str = "") -> Approval:
    draft = state.get_draft(post_id)
    if draft is None:
        raise NotApproved(f"draft_not_found:{post_id}")
    with state.transaction():
        state.save_approval(post_id, draft["digest"], "rejected", note)
        state.set_draft_status(post_id, "rejected")
    approval = state.get_approval(post_id)
    assert approval is not None
    return approval


def hold(state: State, post_id: str, note: str = "") -> Approval:
    draft = state.get_draft(post_id)
    if draft is None:
        raise NotApproved(f"draft_not_found:{post_id}")
    with state.transaction():
        state.save_approval(post_id, draft["digest"], "held", note)
        state.set_draft_status(post_id, "held")
    approval = state.get_approval(post_id)
    assert approval is not None
    return approval


def require_approved(state: State, post_id: str) -> Approval:
    draft = state.get_draft(post_id)
    if draft is None:
        raise NotApproved(f"draft_not_found:{post_id}")
    approval = state.get_approval(post_id)
    if approval is None:
        raise NotApproved(f"not_approved:{post_id}")
    if approval.digest != draft["digest"]:
        raise DigestMismatch(f"digest_mismatch:{post_id}")
    if approval.status != "approved" or draft["status"] != "approved":
        raise NotApproved(f"not_approved:{post_id}")
    verification = state.get_verification(post_id)
    if verification is None or not verification["passed"]:
        raise NotApproved(f"verification_not_passed:{post_id}")
    return approval
