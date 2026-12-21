from __future__ import annotations

import pytest

from naver_blog_automation.gate import (
    DigestMismatch,
    NotApproved,
    approve,
    hold,
    post_digest,
    record_verification,
    reject,
    require_approved,
)
from naver_blog_automation.state import State
from naver_blog_automation.verify import CheckResult


@pytest.fixture
def state(tmp_path):
    with State(tmp_path / "state.db") as opened:
        yield opened


def _draft(state: State, post_id: str, digest: str = "digest-1", **kwargs) -> None:
    state.save_draft(post_id, "topic-1", digest, "제목", kwargs.get("path", "/tmp/none.json"))


def test_post_digest_stability_and_sensitivity(tmp_path, make_post):
    post = make_post()
    base = post_digest(post)
    reordered = {key: post[key] for key in reversed(list(post))}
    assert post_digest(reordered) == base
    assert post_digest(make_post(post_id="another-id")) == base
    assert post_digest(make_post(sources=[{"title": "x", "url": "https://example.go.kr/2"}])) == base
    assert post_digest(make_post(title="다른 제목")) != base
    changed_blocks = list(post["blocks"])
    changed_blocks[0] = {"type": "text", "text": "바뀐 문단"}
    assert post_digest(make_post(blocks=changed_blocks)) != base

    media_file = tmp_path / "cover.bin"
    media_file.write_bytes(b"one")
    with_media = make_post(media={"cover": str(media_file)})
    media_digest = post_digest(with_media)
    media_file.write_bytes(b"two")
    assert post_digest(with_media) != media_digest
    missing = make_post(media={"cover": str(tmp_path / "missing.bin")})
    assert post_digest(missing) == post_digest(make_post(media={"cover": "elsewhere.bin"}))


def test_approval_requires_verification_and_binds_digest(state):
    _draft(state, "p1", "digest-1")
    with pytest.raises(NotApproved):
        approve(state, "p1", "digest-1")  # no verification yet

    record_verification(state, "p1", CheckResult(True, []))
    assert state.get_draft("p1")["status"] == "needs_review"

    with pytest.raises(DigestMismatch):
        approve(state, "p1", "wrong-digest")

    approval = approve(state, "p1", "digest-1", note="ok")
    assert approval.status == "approved"
    assert approval.digest == "digest-1"
    assert state.get_draft("p1")["status"] == "approved"
    assert require_approved(state, "p1").digest == "digest-1"


def test_failed_verification_holds_and_invalidates_approval(state):
    _draft(state, "p2", "digest-2")
    record_verification(state, "p2", CheckResult(False, ["bad"]))
    assert state.get_draft("p2")["status"] == "held"
    with pytest.raises(NotApproved):
        approve(state, "p2", "digest-2")

    record_verification(state, "p2", CheckResult(True, []))
    assert state.get_draft("p2")["status"] == "needs_review"
    approve(state, "p2", "digest-2")
    record_verification(state, "p2", CheckResult(False, ["late"]))
    assert state.get_draft("p2")["status"] == "held"
    assert state.get_approval("p2").status == "held"
    with pytest.raises(NotApproved):
        require_approved(state, "p2")


def test_reject_and_hold_state_machine(state):
    _draft(state, "p3", "digest-3")
    record_verification(state, "p3", CheckResult(True, []))
    rejected = reject(state, "p3", note="no")
    assert rejected.status == "rejected"
    assert state.get_draft("p3")["status"] == "rejected"
    with pytest.raises(NotApproved):
        require_approved(state, "p3")

    _draft(state, "p4", "digest-4")
    held = hold(state, "p4", note="wait")
    assert held.status == "held"
    assert state.get_draft("p4")["status"] == "held"
    with pytest.raises(NotApproved):
        require_approved(state, "p4")
    with pytest.raises(NotApproved):
        approve(state, "p5", "whatever")  # missing draft
    with pytest.raises(NotApproved):
        reject(state, "missing")
    with pytest.raises(NotApproved):
        require_approved(state, "missing")


def test_changed_draft_invalidates_approval_and_verification(state):
    _draft(state, "p6", "digest-old")
    record_verification(state, "p6", CheckResult(True, []))
    approve(state, "p6", "digest-old")
    state.save_draft("p6", "topic-1", "digest-new", "새 제목", "/tmp/new.json")
    assert state.get_draft("p6")["status"] == "needs_review"
    assert state.get_approval("p6").status == "invalidated"
    assert state.get_verification("p6") is None
    with pytest.raises(NotApproved):
        approve(state, "p6", "digest-new")
    with pytest.raises(DigestMismatch):
        require_approved(state, "p6")


def test_same_digest_save_keeps_status(state):
    _draft(state, "p7", "digest-7")
    record_verification(state, "p7", CheckResult(True, []))
    approve(state, "p7", "digest-7")
    state.save_draft("p7", "topic-1", "digest-7", "제목 수정", "/tmp/other.json")
    assert state.get_draft("p7")["status"] == "approved"
    assert state.get_draft("p7")["title"] == "제목 수정"
    assert require_approved(state, "p7").digest == "digest-7"
