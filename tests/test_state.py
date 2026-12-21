from __future__ import annotations

import json

import pytest

from naver_blog_automation.models import Approval, Item
from naver_blog_automation.state import LockBusy, RunLock, State


def _item(**overrides) -> Item:
    data = {
        "item_id": "0123456789abcdef",
        "source_id": "s1",
        "url": "https://example.go.kr/news/1",
        "canonical_url": "https://example.go.kr/news/1",
        "title": "제목",
        "summary": "요약",
        "published_at": "2026-01-05T00:00:00+00:00",
        "fetched_at": "2026-01-05T00:00:01+00:00",
        "content_hash": "hash",
    }
    data.update(overrides)
    return Item(**data)


def test_migration_creates_schema_and_is_idempotent(tmp_path):
    path = tmp_path / "state.db"
    with State(path) as state:
        tables = {
            row["name"]
            for row in state.query("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert {
            "items",
            "topics",
            "drafts",
            "verifications",
            "compose_plans",
            "approvals",
            "publish_attempts",
            "outcomes",
            "runs",
        } <= tables
        assert state.query("PRAGMA user_version")[0]["user_version"] == 2
        state.migrate()
        state.migrate()
    with State(path) as reopened:
        assert reopened.count("items") == 0


V2_TABLES = {
    "settings",
    "personas",
    "comments",
    "comment_replies",
    "comment_attempts",
    "exposure_checks",
    "growth_metrics",
    "growth_snapshots",
    "engagement_candidates",
    "engagement_actions",
}


def test_fresh_db_is_schema_v2_with_all_tables(tmp_path):
    with State(tmp_path / "state.db") as state:
        tables = {
            row["name"]
            for row in state.query("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert V2_TABLES <= tables
        assert state.query("PRAGMA user_version")[0]["user_version"] == 2


def test_migrate_v1_db_keeps_data_and_adds_v2_tables(tmp_path):
    import sqlite3

    from naver_blog_automation.state import MIGRATION_1

    path = tmp_path / "v1.db"
    conn = sqlite3.connect(str(path))
    for statement in MIGRATION_1:
        conn.execute(statement)
    conn.execute(
        "INSERT INTO items (item_id, source_id, url, canonical_url, title, summary, "
        "published_at, fetched_at, content_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("i1", "s1", "https://example.go.kr/a", "https://example.go.kr/a", "기존 기사",
         "", None, "t0", "h1"),
    )
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()
    with State(path) as state:
        assert state.query("PRAGMA user_version")[0]["user_version"] == 2
        assert state.get_item("i1").title == "기존 기사"
        tables = {
            row["name"]
            for row in state.query("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert V2_TABLES <= tables
        state.set_setting("active_persona", "demo")
        assert state.get_setting("active_persona") == "demo"


def test_insert_item_idempotent(tmp_path):
    with State(tmp_path / "state.db") as state:
        assert state.insert_item(_item()) is True
        assert state.insert_item(_item(item_id="ffffffffffffffff")) is False
        assert state.count("items") == 1
        assert state.has_canonical_url("https://example.go.kr/news/1") is True
        assert state.has_canonical_url("https://example.go.kr/news/2") is False
        assert state.get_item("0123456789abcdef").title == "제목"
        assert [item.item_id for item in state.items()] == ["0123456789abcdef"]


def test_transaction_rolls_back(tmp_path):
    with State(tmp_path / "state.db") as state:
        with pytest.raises(RuntimeError), state.transaction():
            state.save_approval("p1", "digest", "approved", "")
            raise RuntimeError("boom")
        assert state.get_approval("p1") is None
        with state.transaction():
            state.save_approval("p1", "digest", "approved", "")
        saved = state.get_approval("p1")
        assert isinstance(saved, Approval)
        assert saved.post_id == "p1"
        assert saved.digest == "digest"
        assert saved.status == "approved"
        assert saved.decided_at


def test_draft_and_verification_methods(tmp_path):
    with State(tmp_path / "state.db") as state:
        state.save_draft("p1", "t1", "d1", "제목", "/tmp/p1.json")
        state.set_draft_status("p1", "approved")
        assert state.get_draft("p1")["status"] == "approved"
        assert [d["post_id"] for d in state.list_drafts("approved")] == ["p1"]
        assert state.list_drafts("held") == []
        state.save_verification("p1", False, ["reason-a"])
        verification = state.get_verification("p1")
        assert verification["passed"] is False
        assert verification["reasons"] == ["reason-a"]
        state.save_verification("p1", True, [])
        assert state.get_verification("p1")["passed"] is True
        assert state.get_verification("missing") is None
        state.save_compose_plan("p1", "d1", "/tmp/plan.json")
        assert state.get_compose_plan("p1")["digest"] == "d1"
        state.save_compose_plan("p1", "d2", "/tmp/plan2.json")
        assert state.get_compose_plan("p1")["digest"] == "d2"


def test_publish_attempts_and_outcomes(tmp_path):
    with State(tmp_path / "state.db") as state:
        state.create_publish_attempt("att1", "p1", "d1", "private")
        attempt = state.get_publish_attempt("att1")
        assert attempt["status"] == "started"
        assert attempt["finished_at"] is None
        state.finish_publish_attempt("att1", "failed", error="boom")
        attempt = state.get_publish_attempt("att1")
        assert attempt["status"] == "failed"
        assert attempt["error"] == "boom"
        assert attempt["finished_at"] is not None
        state.create_publish_attempt(
            "att2", "p1", "d1", "private", started_at="2999-01-01T00:00:00+00:00"
        )
        assert state.latest_publish_attempt("p1")["attempt_id"] == "att2"
        assert state.latest_publish_attempt("missing") is None
        state.save_outcome("p1", "att1", "verified", {"title": "ok"}, "/tmp/receipt.json")
        outcome = state.get_outcome("p1")
        assert outcome["status"] == "verified"
        assert outcome["observed"] == {"title": "ok"}
        assert outcome["receipt_path"] == "/tmp/receipt.json"


def test_record_run_writes_db_and_jsonl(tmp_path):
    runs_dir = tmp_path / "runs"
    with State(tmp_path / "state.db", runs_dir=runs_dir) as state:
        first = state.record_run("collect", "t0", "t1", "ok", {"n": 2})
        second = state.record_run("rank", "t2", "t3", "ok", {"n": 3})
        assert first != second
        assert state.count("runs") == 2
        lines = (runs_dir / "runs.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2
        record = json.loads(lines[0])
        assert record["run_id"] == first
        assert record["stage"] == "collect"
        assert record["info"] == {"n": 2}
        assert state.query("SELECT * FROM runs ORDER BY stage")[1]["info_json"]


def test_run_lock_blocks_second_instance(tmp_path):
    lock_path = tmp_path / "run.lock"
    with RunLock(lock_path), pytest.raises(LockBusy), RunLock(lock_path):
        pass
    with RunLock(lock_path):
        pass
