from __future__ import annotations

import fcntl
import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Self

from .models import Approval, Item, Topic, utc_now_iso

SCHEMA_VERSION = 2

MIGRATION_1 = [
    """CREATE TABLE IF NOT EXISTS items (
        item_id TEXT PRIMARY KEY,
        source_id TEXT NOT NULL,
        url TEXT NOT NULL,
        canonical_url TEXT NOT NULL,
        title TEXT NOT NULL,
        summary TEXT NOT NULL DEFAULT '',
        published_at TEXT,
        fetched_at TEXT NOT NULL,
        content_hash TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS topics (
        topic_id TEXT PRIMARY KEY,
        item_id TEXT NOT NULL,
        day TEXT NOT NULL,
        title TEXT NOT NULL,
        score INTEGER NOT NULL,
        topic_class TEXT NOT NULL,
        reasons_json TEXT NOT NULL,
        status TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS drafts (
        post_id TEXT PRIMARY KEY,
        topic_id TEXT NOT NULL,
        digest TEXT NOT NULL,
        title TEXT NOT NULL,
        status TEXT NOT NULL,
        path TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS verifications (
        post_id TEXT PRIMARY KEY,
        passed INTEGER NOT NULL,
        reasons_json TEXT NOT NULL,
        checked_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS compose_plans (
        post_id TEXT PRIMARY KEY,
        digest TEXT NOT NULL,
        path TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS approvals (
        post_id TEXT PRIMARY KEY,
        digest TEXT NOT NULL,
        status TEXT NOT NULL,
        note TEXT NOT NULL,
        decided_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS publish_attempts (
        attempt_id TEXT PRIMARY KEY,
        post_id TEXT NOT NULL,
        digest TEXT NOT NULL,
        visibility TEXT NOT NULL,
        status TEXT NOT NULL,
        target_url TEXT,
        error TEXT,
        started_at TEXT NOT NULL,
        finished_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS outcomes (
        post_id TEXT PRIMARY KEY,
        attempt_id TEXT NOT NULL,
        status TEXT NOT NULL,
        observed_json TEXT NOT NULL,
        receipt_path TEXT,
        checked_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS runs (
        run_id TEXT PRIMARY KEY,
        stage TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        status TEXT NOT NULL,
        info_json TEXT NOT NULL
    )""",
]

MIGRATION_2 = [
    """CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS personas (
        name TEXT PRIMARY KEY,
        profile_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS comments (
        comment_id TEXT NOT NULL,
        post_url TEXT NOT NULL,
        post_id TEXT,
        author TEXT,
        text TEXT NOT NULL,
        topic_class TEXT NOT NULL,
        status TEXT NOT NULL,
        discovered_at TEXT NOT NULL,
        PRIMARY KEY (post_url, comment_id)
    )""",
    """CREATE TABLE IF NOT EXISTS comment_replies (
        reply_id TEXT PRIMARY KEY,
        post_url TEXT NOT NULL,
        comment_id TEXT NOT NULL,
        digest TEXT NOT NULL,
        text TEXT NOT NULL,
        status TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        decided_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS comment_attempts (
        attempt_id TEXT PRIMARY KEY,
        reply_id TEXT NOT NULL,
        post_url TEXT NOT NULL,
        comment_id TEXT NOT NULL,
        digest TEXT NOT NULL,
        status TEXT NOT NULL,
        posted_comment_id TEXT,
        target_url TEXT,
        error TEXT,
        started_at TEXT NOT NULL,
        finished_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS exposure_checks (
        check_id TEXT PRIMARY KEY,
        query TEXT NOT NULL,
        target_url TEXT NOT NULL,
        top_n INTEGER NOT NULL,
        found_rank INTEGER,
        checked_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS growth_metrics (
        metric_id TEXT PRIMARY KEY,
        date TEXT NOT NULL,
        post_id TEXT,
        url TEXT NOT NULL,
        title TEXT,
        views INTEGER DEFAULT 0,
        likes INTEGER DEFAULT 0,
        comments INTEGER DEFAULT 0,
        imported_at TEXT NOT NULL,
        UNIQUE (date, url)
    )""",
    """CREATE TABLE IF NOT EXISTS growth_snapshots (
        snapshot_date TEXT PRIMARY KEY,
        data_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS engagement_candidates (
        blog_id TEXT PRIMARY KEY,
        url TEXT NOT NULL,
        name TEXT,
        tags_json TEXT NOT NULL DEFAULT '[]',
        last_post_at TEXT,
        latest_post_url TEXT,
        latest_post_title TEXT,
        commented_on_us INTEGER DEFAULT 0,
        posts_last_30d INTEGER,
        posts_per_day_max REAL,
        neighbor_count INTEGER,
        business INTEGER DEFAULT 0,
        ads INTEGER DEFAULT 0,
        status TEXT NOT NULL,
        reason TEXT,
        imported_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS engagement_actions (
        action_id TEXT PRIMARY KEY,
        blog_id TEXT NOT NULL,
        day TEXT NOT NULL,
        kind TEXT NOT NULL,
        reason TEXT,
        status TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
]

TABLES = (
    "items",
    "topics",
    "drafts",
    "verifications",
    "compose_plans",
    "approvals",
    "publish_attempts",
    "outcomes",
    "runs",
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
)


class StateError(Exception):
    pass


class LockBusy(StateError):
    pass


class State:
    def __init__(self, path: Path, *, runs_dir: Path | None = None) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.runs_dir = Path(runs_dir) if runs_dir is not None else None
        self._conn = sqlite3.connect(str(self.path), timeout=30.0, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self.migrate()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[State]:
        if self._conn.in_transaction:
            yield self
            return
        self._conn.execute("BEGIN")
        try:
            yield self
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        else:
            self._conn.execute("COMMIT")

    def migrate(self) -> None:
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise StateError(f"state_schema_too_new:{version}>{SCHEMA_VERSION}")
        if version < 1:
            with self.transaction():
                for statement in MIGRATION_1:
                    self._conn.execute(statement)
                self._conn.execute("PRAGMA user_version = 1")
            version = 1
        if version < 2:
            with self.transaction():
                for statement in MIGRATION_2:
                    self._conn.execute(statement)
                self._conn.execute("PRAGMA user_version = 2")

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        return [dict(row) for row in self._conn.execute(sql, params).fetchall()]

    def count(self, table: str) -> int:
        if table not in TABLES:
            raise ValueError(f"unknown_table:{table}")
        return int(self._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])

    # items

    def has_canonical_url(self, canonical_url: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM items WHERE canonical_url = ?", (canonical_url,)
        ).fetchone()
        return row is not None

    def insert_item(self, item: Item) -> bool:
        if self.has_canonical_url(item.canonical_url):
            return False
        with self.transaction():
            cursor = self._conn.execute(
                """INSERT OR IGNORE INTO items
                   (item_id, source_id, url, canonical_url, title, summary, published_at,
                    fetched_at, content_hash)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    item.item_id,
                    item.source_id,
                    item.url,
                    item.canonical_url,
                    item.title,
                    item.summary,
                    item.published_at,
                    item.fetched_at,
                    item.content_hash,
                ),
            )
        return cursor.rowcount > 0

    def get_item(self, item_id: str) -> Item | None:
        row = self._conn.execute("SELECT * FROM items WHERE item_id = ?", (item_id,)).fetchone()
        return Item(**dict(row)) if row else None

    def items(self) -> list[Item]:
        rows = self.query("SELECT * FROM items ORDER BY fetched_at, item_id")
        return [Item(**row) for row in rows]

    # topics

    def upsert_topic(self, topic: Topic) -> None:
        existing = self._conn.execute(
            "SELECT created_at FROM topics WHERE topic_id = ?", (topic.topic_id,)
        ).fetchone()
        created_at = topic.created_at or (existing["created_at"] if existing else utc_now_iso())
        with self.transaction():
            self._conn.execute(
                """INSERT INTO topics
                   (topic_id, item_id, day, title, score, topic_class, reasons_json, status,
                    created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(topic_id) DO UPDATE SET
                     day = excluded.day,
                     title = excluded.title,
                     score = excluded.score,
                     topic_class = excluded.topic_class,
                     reasons_json = excluded.reasons_json""",
                (
                    topic.topic_id,
                    topic.item_id,
                    topic.day,
                    topic.title,
                    topic.score,
                    topic.topic_class,
                    json.dumps(topic.reasons, ensure_ascii=False),
                    topic.status,
                    created_at,
                ),
            )

    @staticmethod
    def _topic_from_row(row: dict) -> Topic:
        return Topic(
            topic_id=row["topic_id"],
            item_id=row["item_id"],
            day=row["day"],
            title=row["title"],
            score=row["score"],
            topic_class=row["topic_class"],
            reasons=json.loads(row["reasons_json"]),
            status=row["status"],
            created_at=row["created_at"],
        )

    def get_topic(self, topic_id: str) -> Topic | None:
        row = self._conn.execute("SELECT * FROM topics WHERE topic_id = ?", (topic_id,)).fetchone()
        return self._topic_from_row(dict(row)) if row else None

    def topics(self, day: str | None = None) -> list[Topic]:
        if day is None:
            rows = self.query("SELECT * FROM topics ORDER BY score DESC, topic_id")
        else:
            rows = self.query(
                "SELECT * FROM topics WHERE day = ? ORDER BY score DESC, topic_id", (day,)
            )
        return [self._topic_from_row(row) for row in rows]

    def set_topic_status(self, topic_id: str, status: str) -> None:
        with self.transaction():
            self._conn.execute("UPDATE topics SET status = ? WHERE topic_id = ?", (status, topic_id))

    # drafts

    def save_draft(
        self,
        post_id: str,
        topic_id: str,
        digest: str,
        title: str,
        path: Path | str,
        status: str = "needs_review",
    ) -> None:
        now = utc_now_iso()
        with self.transaction():
            row = self._conn.execute(
                "SELECT digest FROM drafts WHERE post_id = ?", (post_id,)
            ).fetchone()
            if row is None:
                self._conn.execute(
                    """INSERT INTO drafts
                       (post_id, topic_id, digest, title, status, path, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (post_id, topic_id, digest, title, status, str(path), now, now),
                )
            elif row["digest"] != digest:
                # A changed draft invalidates approvals and any previous verification.
                self._conn.execute(
                    """UPDATE drafts SET topic_id = ?, digest = ?, title = ?, status = ?,
                       path = ?, updated_at = ? WHERE post_id = ?""",
                    (topic_id, digest, title, status, str(path), now, post_id),
                )
                self._conn.execute(
                    "UPDATE approvals SET status = 'invalidated' WHERE post_id = ? "
                    "AND status = 'approved'",
                    (post_id,),
                )
                self._conn.execute("DELETE FROM verifications WHERE post_id = ?", (post_id,))
            else:
                self._conn.execute(
                    "UPDATE drafts SET topic_id = ?, title = ?, path = ?, updated_at = ? "
                    "WHERE post_id = ?",
                    (topic_id, title, str(path), now, post_id),
                )

    def get_draft(self, post_id: str) -> dict | None:
        row = self._conn.execute("SELECT * FROM drafts WHERE post_id = ?", (post_id,)).fetchone()
        return dict(row) if row else None

    def list_drafts(self, status: str | None = None) -> list[dict]:
        if status is None:
            return self.query("SELECT * FROM drafts ORDER BY created_at, post_id")
        return self.query(
            "SELECT * FROM drafts WHERE status = ? ORDER BY created_at, post_id", (status,)
        )

    def set_draft_status(self, post_id: str, status: str) -> None:
        with self.transaction():
            self._conn.execute(
                "UPDATE drafts SET status = ?, updated_at = ? WHERE post_id = ?",
                (status, utc_now_iso(), post_id),
            )

    # verifications

    def save_verification(
        self, post_id: str, passed: bool, reasons: list[str], checked_at: str | None = None
    ) -> None:
        with self.transaction():
            self._conn.execute(
                """INSERT INTO verifications (post_id, passed, reasons_json, checked_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(post_id) DO UPDATE SET
                     passed = excluded.passed,
                     reasons_json = excluded.reasons_json,
                     checked_at = excluded.checked_at""",
                (
                    post_id,
                    1 if passed else 0,
                    json.dumps(reasons, ensure_ascii=False),
                    checked_at or utc_now_iso(),
                ),
            )

    def get_verification(self, post_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM verifications WHERE post_id = ?", (post_id,)
        ).fetchone()
        if not row:
            return None
        data = dict(row)
        data["passed"] = bool(data["passed"])
        data["reasons"] = json.loads(data["reasons_json"])
        return data

    # compose plans

    def save_compose_plan(self, post_id: str, digest: str, path: Path | str) -> None:
        with self.transaction():
            self._conn.execute(
                """INSERT INTO compose_plans (post_id, digest, path, created_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(post_id) DO UPDATE SET
                     digest = excluded.digest,
                     path = excluded.path,
                     created_at = excluded.created_at""",
                (post_id, digest, str(path), utc_now_iso()),
            )

    def get_compose_plan(self, post_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM compose_plans WHERE post_id = ?", (post_id,)
        ).fetchone()
        return dict(row) if row else None

    # approvals

    def save_approval(
        self,
        post_id: str,
        digest: str,
        status: str,
        note: str = "",
        decided_at: str | None = None,
    ) -> None:
        with self.transaction():
            self._conn.execute(
                """INSERT INTO approvals (post_id, digest, status, note, decided_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(post_id) DO UPDATE SET
                     digest = excluded.digest,
                     status = excluded.status,
                     note = excluded.note,
                     decided_at = excluded.decided_at""",
                (post_id, digest, status, note, decided_at or utc_now_iso()),
            )

    def get_approval(self, post_id: str) -> Approval | None:
        row = self._conn.execute(
            "SELECT * FROM approvals WHERE post_id = ?", (post_id,)
        ).fetchone()
        if not row:
            return None
        return Approval(
            post_id=row["post_id"],
            digest=row["digest"],
            status=row["status"],
            note=row["note"],
            decided_at=row["decided_at"],
        )

    # publish attempts

    def create_publish_attempt(
        self,
        attempt_id: str,
        post_id: str,
        digest: str,
        visibility: str,
        status: str = "started",
        started_at: str | None = None,
    ) -> None:
        with self.transaction():
            self._conn.execute(
                """INSERT INTO publish_attempts
                   (attempt_id, post_id, digest, visibility, status, target_url, error,
                    started_at, finished_at)
                   VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, NULL)""",
                (
                    attempt_id,
                    post_id,
                    digest,
                    visibility,
                    status,
                    started_at or utc_now_iso(),
                ),
            )

    def finish_publish_attempt(
        self,
        attempt_id: str,
        status: str,
        target_url: str | None = None,
        error: str | None = None,
        finished_at: str | None = None,
    ) -> None:
        with self.transaction():
            self._conn.execute(
                """UPDATE publish_attempts
                   SET status = ?, target_url = COALESCE(?, target_url),
                       error = COALESCE(?, error), finished_at = ?
                   WHERE attempt_id = ?""",
                (status, target_url, error, finished_at or utc_now_iso(), attempt_id),
            )

    def get_publish_attempt(self, attempt_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM publish_attempts WHERE attempt_id = ?", (attempt_id,)
        ).fetchone()
        return dict(row) if row else None

    def latest_publish_attempt(self, post_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM publish_attempts WHERE post_id = ? "
            "ORDER BY started_at DESC, attempt_id DESC LIMIT 1",
            (post_id,),
        ).fetchone()
        return dict(row) if row else None

    def publish_attempts(self, post_id: str) -> list[dict]:
        return self.query(
            "SELECT * FROM publish_attempts WHERE post_id = ? ORDER BY started_at, attempt_id",
            (post_id,),
        )

    # outcomes

    def save_outcome(
        self,
        post_id: str,
        attempt_id: str,
        status: str,
        observed: dict,
        receipt_path: str | None = None,
        checked_at: str | None = None,
    ) -> None:
        with self.transaction():
            self._conn.execute(
                """INSERT INTO outcomes
                   (post_id, attempt_id, status, observed_json, receipt_path, checked_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(post_id) DO UPDATE SET
                     attempt_id = excluded.attempt_id,
                     status = excluded.status,
                     observed_json = excluded.observed_json,
                     receipt_path = excluded.receipt_path,
                     checked_at = excluded.checked_at""",
                (
                    post_id,
                    attempt_id,
                    status,
                    json.dumps(observed, ensure_ascii=False),
                    receipt_path,
                    checked_at or utc_now_iso(),
                ),
            )

    def get_outcome(self, post_id: str) -> dict | None:
        row = self._conn.execute("SELECT * FROM outcomes WHERE post_id = ?", (post_id,)).fetchone()
        if not row:
            return None
        data = dict(row)
        data["observed"] = json.loads(data["observed_json"])
        return data

    # runs

    def record_run(
        self,
        stage: str,
        started_at: str,
        finished_at: str | None,
        status: str,
        info: dict[str, Any] | None = None,
        run_id: str | None = None,
    ) -> str:
        rid = run_id or f"{stage}-{utc_now_iso()}"
        info = info or {}
        if run_id is None:
            # ensure uniqueness without extra dependencies
            suffix = 1
            while self._conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (rid,)).fetchone():
                suffix += 1
                rid = f"{stage}-{utc_now_iso()}-{suffix}"
        with self.transaction():
            self._conn.execute(
                """INSERT OR REPLACE INTO runs
                   (run_id, stage, started_at, finished_at, status, info_json)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    rid,
                    stage,
                    started_at,
                    finished_at,
                    status,
                    json.dumps(info, ensure_ascii=False, sort_keys=True),
                ),
            )
        if self.runs_dir is not None:
            self.runs_dir.mkdir(parents=True, exist_ok=True)
            record = {
                "run_id": rid,
                "stage": stage,
                "started_at": started_at,
                "finished_at": finished_at,
                "status": status,
                "info": info,
            }
            with (self.runs_dir / "runs.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        return rid

    # settings

    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        if row is None:
            return default
        raw = row["value"]
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return raw

    def set_setting(self, key: str, value: Any) -> None:
        encoded = json.dumps(value, ensure_ascii=False)
        with self.transaction():
            self._conn.execute(
                """INSERT INTO settings (key, value) VALUES (?, ?)
                   ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
                (key, encoded),
            )

    def delete_setting(self, key: str) -> None:
        with self.transaction():
            self._conn.execute("DELETE FROM settings WHERE key = ?", (key,))

    # personas

    def save_persona(self, name: str, profile: dict, created_at: str) -> None:
        with self.transaction():
            self._conn.execute(
                """INSERT INTO personas (name, profile_json, created_at) VALUES (?, ?, ?)
                   ON CONFLICT(name) DO UPDATE SET
                     profile_json = excluded.profile_json,
                     created_at = excluded.created_at""",
                (name, json.dumps(profile, ensure_ascii=False, sort_keys=True), created_at),
            )

    @staticmethod
    def _persona_from_row(row: dict) -> dict:
        return {
            "name": row["name"],
            "profile": json.loads(row["profile_json"]),
            "created_at": row["created_at"],
        }

    def get_persona(self, name: str) -> dict | None:
        row = self._conn.execute("SELECT * FROM personas WHERE name = ?", (name,)).fetchone()
        return self._persona_from_row(dict(row)) if row else None

    def list_personas(self) -> list[dict]:
        rows = self.query("SELECT * FROM personas ORDER BY name")
        return [self._persona_from_row(row) for row in rows]

    # comments

    def get_comment(self, comment_id: str, post_url: str | None = None) -> dict | None:
        if post_url is None:
            row = self._conn.execute(
                "SELECT * FROM comments WHERE comment_id = ? ORDER BY post_url LIMIT 1",
                (comment_id,),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT * FROM comments WHERE comment_id = ? AND post_url = ?",
                (comment_id, post_url),
            ).fetchone()
        return dict(row) if row else None

    def insert_comment(
        self,
        comment_id: str,
        post_url: str,
        text: str,
        topic_class: str,
        status: str = "new",
        *,
        post_id: str | None = None,
        author: str | None = None,
        discovered_at: str | None = None,
    ) -> bool:
        with self.transaction():
            cursor = self._conn.execute(
                """INSERT INTO comments
                   (comment_id, post_url, post_id, author, text, topic_class, status,
                    discovered_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(post_url, comment_id) DO NOTHING""",
                (
                    comment_id,
                    post_url,
                    post_id,
                    author,
                    text,
                    topic_class,
                    status,
                    discovered_at or utc_now_iso(),
                ),
            )
        return cursor.rowcount > 0

    def list_comments(self, status: str | None = None) -> list[dict]:
        if status is None:
            return self.query(
                "SELECT * FROM comments ORDER BY discovered_at, post_url, comment_id"
            )
        return self.query(
            "SELECT * FROM comments WHERE status = ? "
            "ORDER BY discovered_at, post_url, comment_id",
            (status,),
        )

    def set_comment_status(self, comment_id: str, status: str, post_url: str) -> None:
        with self.transaction():
            self._conn.execute(
                "UPDATE comments SET status = ? WHERE comment_id = ? AND post_url = ?",
                (status, comment_id, post_url),
            )

    # comment replies

    def create_comment_reply(
        self,
        reply_id: str,
        comment_id: str,
        digest: str,
        text: str,
        status: str = "pending",
        created_at: str | None = None,
        *,
        post_url: str = "",
    ) -> None:
        with self.transaction():
            self._conn.execute(
                """INSERT INTO comment_replies
                   (reply_id, post_url, comment_id, digest, text, status, note, created_at,
                    decided_at)
                   VALUES (?, ?, ?, ?, ?, ?, '', ?, NULL)
                   ON CONFLICT(reply_id) DO UPDATE SET
                     post_url = excluded.post_url,
                     comment_id = excluded.comment_id,
                     digest = excluded.digest,
                     text = excluded.text,
                     status = excluded.status""",
                (
                    reply_id,
                    post_url,
                    comment_id,
                    digest,
                    text,
                    status,
                    created_at or utc_now_iso(),
                ),
            )

    def get_comment_reply(self, reply_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM comment_replies WHERE reply_id = ?", (reply_id,)
        ).fetchone()
        return dict(row) if row else None

    def get_comment_reply_detail(self, reply_id: str) -> dict | None:
        row = self._conn.execute(
            """SELECT r.*, c.post_id AS post_id,
                      c.author AS comment_author, c.text AS comment_text,
                      c.topic_class AS topic_class
               FROM comment_replies r
               LEFT JOIN comments c
                 ON c.comment_id = r.comment_id AND c.post_url = r.post_url
               WHERE r.reply_id = ?""",
            (reply_id,),
        ).fetchone()
        return dict(row) if row else None

    def list_comment_replies(self, status: str | None = None) -> list[dict]:
        if status is None:
            return self.query("SELECT * FROM comment_replies ORDER BY created_at, reply_id")
        return self.query(
            "SELECT * FROM comment_replies WHERE status = ? ORDER BY created_at, reply_id",
            (status,),
        )

    def set_comment_reply_status(
        self,
        reply_id: str,
        status: str,
        note: str = "",
        decided_at: str | None = None,
    ) -> None:
        with self.transaction():
            self._conn.execute(
                """UPDATE comment_replies
                   SET status = ?, note = ?, decided_at = ?
                   WHERE reply_id = ?""",
                (status, note, decided_at or utc_now_iso(), reply_id),
            )

    # comment attempts

    def create_comment_attempt(
        self,
        attempt_id: str,
        reply_id: str,
        digest: str,
        *,
        status: str = "started",
        post_url: str | None = None,
        comment_id: str | None = None,
        target_url: str | None = None,
        started_at: str | None = None,
    ) -> None:
        with self.transaction():
            self._conn.execute(
                """INSERT INTO comment_attempts
                   (attempt_id, reply_id, post_url, comment_id, digest, status,
                    posted_comment_id, target_url, error, started_at, finished_at)
                   VALUES (?, ?, ?, ?, ?, ?, NULL, ?, NULL, ?, NULL)""",
                (
                    attempt_id,
                    reply_id,
                    post_url or "",
                    comment_id or "",
                    digest,
                    status,
                    target_url,
                    started_at or utc_now_iso(),
                ),
            )

    def finish_comment_attempt(
        self,
        attempt_id: str,
        status: str,
        target_url: str | None = None,
        error: str | None = None,
        finished_at: str | None = None,
        posted_comment_id: str | None = None,
    ) -> None:
        with self.transaction():
            self._conn.execute(
                """UPDATE comment_attempts
                   SET status = ?, target_url = COALESCE(?, target_url),
                       error = COALESCE(?, error), finished_at = ?,
                       posted_comment_id = COALESCE(?, posted_comment_id)
                   WHERE attempt_id = ?""",
                (
                    status,
                    target_url,
                    error,
                    finished_at or utc_now_iso(),
                    posted_comment_id,
                    attempt_id,
                ),
            )

    def get_comment_attempt(self, attempt_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM comment_attempts WHERE attempt_id = ?", (attempt_id,)
        ).fetchone()
        return dict(row) if row else None

    def comment_attempts(self, reply_id: str) -> list[dict]:
        return self.query(
            "SELECT * FROM comment_attempts WHERE reply_id = ? "
            "ORDER BY started_at, attempt_id",
            (reply_id,),
        )

    def comment_attempts_for_comment(self, post_url: str, comment_id: str) -> list[dict]:
        return self.query(
            "SELECT * FROM comment_attempts WHERE post_url = ? AND comment_id = ? "
            "ORDER BY started_at, attempt_id",
            (post_url, comment_id),
        )

    def latest_comment_attempt(self, reply_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM comment_attempts WHERE reply_id = ? "
            "ORDER BY started_at DESC, attempt_id DESC LIMIT 1",
            (reply_id,),
        ).fetchone()
        return dict(row) if row else None


    # exposure checks

    def insert_exposure_check(
        self,
        check_id: str,
        query: str,
        target_url: str,
        top_n: int,
        found_rank: int | None,
        checked_at: str,
    ) -> None:
        with self.transaction():
            self._conn.execute(
                """INSERT INTO exposure_checks
                   (check_id, query, target_url, top_n, found_rank, checked_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (check_id, query, target_url, top_n, found_rank, checked_at),
            )

    def list_exposure_checks(self) -> list[dict]:
        return self.query("SELECT * FROM exposure_checks ORDER BY checked_at, rowid")

    # growth metrics and snapshots

    def upsert_growth_metrics(self, rows: list[dict]) -> int:
        now = utc_now_iso()
        with self.transaction():
            for row in rows:
                metric_id = "gm-" + hashlib.sha256(
                    (row["date"] + "\n" + row["url"]).encode("utf-8")
                ).hexdigest()[:16]
                self._conn.execute(
                    """INSERT INTO growth_metrics
                       (metric_id, date, post_id, url, title, views, likes, comments,
                        imported_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(date, url) DO UPDATE SET
                         post_id = excluded.post_id,
                         title = excluded.title,
                         views = excluded.views,
                         likes = excluded.likes,
                         comments = excluded.comments,
                         imported_at = excluded.imported_at""",
                    (
                        metric_id,
                        row["date"],
                        row.get("post_id"),
                        row["url"],
                        row.get("title"),
                        row.get("views"),
                        row.get("likes"),
                        row.get("comments"),
                        now,
                    ),
                )
        return len(rows)

    def list_growth_metrics(self) -> list[dict]:
        return self.query("SELECT * FROM growth_metrics ORDER BY date, url")

    def save_growth_snapshot(self, day: str, snapshot: dict) -> None:
        with self.transaction():
            self._conn.execute(
                """INSERT INTO growth_snapshots (snapshot_date, data_json, created_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(snapshot_date) DO UPDATE SET
                     data_json = excluded.data_json,
                     created_at = excluded.created_at""",
                (day, json.dumps(snapshot, ensure_ascii=False, sort_keys=True), utc_now_iso()),
            )

    def get_growth_snapshot(self, day: str) -> dict | None:
        row = self._conn.execute(
            "SELECT data_json FROM growth_snapshots WHERE snapshot_date = ?", (day,)
        ).fetchone()
        return json.loads(row["data_json"]) if row else None

    # engagement candidates and actions

    @staticmethod
    def _engagement_candidate_from_row(row: dict) -> dict:
        data = dict(row)
        data["tags"] = json.loads(data.pop("tags_json") or "[]")
        data["business"] = bool(data["business"])
        data["ads"] = bool(data["ads"])
        data["commented_on_us"] = int(data.get("commented_on_us") or 0)
        return data

    def upsert_engagement_candidate(self, candidate: dict) -> None:
        imported_at = candidate.get("imported_at") or utc_now_iso()
        with self.transaction():
            self._conn.execute(
                """INSERT INTO engagement_candidates
                   (blog_id, url, name, tags_json, last_post_at, latest_post_url,
                    latest_post_title, commented_on_us, posts_last_30d, posts_per_day_max,
                    neighbor_count, business, ads, status, reason, imported_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(blog_id) DO UPDATE SET
                     url = excluded.url,
                     name = excluded.name,
                     tags_json = excluded.tags_json,
                     last_post_at = excluded.last_post_at,
                     latest_post_url = excluded.latest_post_url,
                     latest_post_title = excluded.latest_post_title,
                     commented_on_us = excluded.commented_on_us,
                     posts_last_30d = excluded.posts_last_30d,
                     posts_per_day_max = excluded.posts_per_day_max,
                     neighbor_count = excluded.neighbor_count,
                     business = excluded.business,
                     ads = excluded.ads,
                     status = excluded.status,
                     reason = excluded.reason,
                     imported_at = excluded.imported_at""",
                (
                    candidate["blog_id"],
                    candidate["url"],
                    candidate.get("name"),
                    json.dumps(candidate.get("tags") or [], ensure_ascii=False),
                    candidate.get("last_post_at"),
                    candidate.get("latest_post_url"),
                    candidate.get("latest_post_title"),
                    int(candidate.get("commented_on_us") or 0),
                    candidate.get("posts_last_30d"),
                    candidate.get("posts_per_day_max"),
                    candidate.get("neighbor_count"),
                    1 if candidate.get("business") else 0,
                    1 if candidate.get("ads") else 0,
                    candidate.get("status", "pool"),
                    candidate.get("reason") or "",
                    imported_at,
                ),
            )

    def get_engagement_candidate(self, blog_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM engagement_candidates WHERE blog_id = ?", (blog_id,)
        ).fetchone()
        return self._engagement_candidate_from_row(dict(row)) if row else None

    def list_engagement_candidates(self, status: str | None = None) -> list[dict]:
        if status is None:
            rows = self.query("SELECT * FROM engagement_candidates ORDER BY blog_id")
        else:
            rows = self.query(
                "SELECT * FROM engagement_candidates WHERE status = ? ORDER BY blog_id",
                (status,),
            )
        return [self._engagement_candidate_from_row(row) for row in rows]

    def set_engagement_candidate_status(self, blog_id: str, status: str, reason: str) -> None:
        with self.transaction():
            self._conn.execute(
                "UPDATE engagement_candidates SET status = ?, reason = ? WHERE blog_id = ?",
                (status, reason, blog_id),
            )

    def add_engagement_action(
        self,
        action_id: str,
        blog_id: str,
        day: str,
        kind: str,
        reason: str,
        status: str = "planned",
        created_at: str | None = None,
    ) -> None:
        with self.transaction():
            self._conn.execute(
                """INSERT INTO engagement_actions
                   (action_id, blog_id, day, kind, reason, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (action_id, blog_id, day, kind, reason, status, created_at or utc_now_iso()),
            )

    def get_engagement_action(self, action_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM engagement_actions WHERE action_id = ?", (action_id,)
        ).fetchone()
        return dict(row) if row else None

    def get_engagement_action_for_day(self, blog_id: str, day: str) -> dict | None:
        row = self._conn.execute(
            """SELECT * FROM engagement_actions WHERE blog_id = ? AND day = ?
               ORDER BY CASE status WHEN 'planned' THEN 0 ELSE 1 END, created_at
               LIMIT 1""",
            (blog_id, day),
        ).fetchone()
        return dict(row) if row else None

    def list_engagement_actions(self, day: str | None = None) -> list[dict]:
        if day is None:
            return self.query("SELECT * FROM engagement_actions ORDER BY day, blog_id, action_id")
        return self.query(
            "SELECT * FROM engagement_actions WHERE day = ? ORDER BY blog_id, action_id",
            (day,),
        )

    def update_engagement_action(
        self, action_id: str, status: str, reason: str | None = None
    ) -> None:
        with self.transaction():
            if reason is None:
                self._conn.execute(
                    "UPDATE engagement_actions SET status = ? WHERE action_id = ?",
                    (status, action_id),
                )
            else:
                self._conn.execute(
                    "UPDATE engagement_actions SET status = ?, reason = ? WHERE action_id = ?",
                    (status, reason, action_id),
                )

    def delete_engagement_actions(self, day: str, status: str = "planned") -> None:
        with self.transaction():
            self._conn.execute(
                "DELETE FROM engagement_actions WHERE day = ? AND status = ?", (day, status)
            )


class RunLock:
    """Single-instance lock backed by an advisory lock on run.lock."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._handle = None

    def __enter__(self) -> Self:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            handle.close()
            raise LockBusy(f"run_lock_busy:{self.path}") from exc
        self._handle = handle
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._handle is not None:
            try:
                fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
            finally:
                self._handle.close()
                self._handle = None
