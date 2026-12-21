from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from naver_blog_automation.cli import main
from naver_blog_automation.config import load_config
from naver_blog_automation.growth import (
    GrowthError,
    build_snapshot,
    import_metrics,
    render_report,
    save_snapshot,
)
from naver_blog_automation.state import State

KST = ZoneInfo("Asia/Seoul")


def _metric(**overrides) -> dict:
    row = {
        "date": "2026-01-10",
        "url": "https://blog.example/demo-1",
        "post_id": "post-1",
        "title": "첫 글",
        "views": 10,
        "likes": 2,
        "comments": 1,
    }
    row.update(overrides)
    return row


def test_import_metrics_upsert_and_null_values(tmp_path):
    with State(tmp_path / "state.db") as state:
        assert import_metrics(state, [_metric(), _metric(date="2026-01-11", views=None)]) == 2
        rows = state.list_growth_metrics()
        assert len(rows) == 2
        assert rows[1]["views"] is None
        assert import_metrics(state, [_metric(views=99, title="수정 글")]) == 1
        rows = state.list_growth_metrics()
        assert len(rows) == 2
        first = next(row for row in rows if row["date"] == "2026-01-10")
        assert first["views"] == 99
        assert first["title"] == "수정 글"


@pytest.mark.parametrize(
    "bad",
    [
        _metric(date="2026-13-01"),
        _metric(date="not-a-date"),
        _metric(url="  "),
        _metric(views=-1),
        _metric(likes=True),
        _metric(comments="3"),
        _metric(title=123),
    ],
)
def test_import_metrics_rejects_malformed_rows(tmp_path, bad):
    with State(tmp_path / "state.db") as state:
        with pytest.raises(GrowthError) as excinfo:
            import_metrics(state, [bad])
        assert excinfo.value.reason == "invalid_metric_row"
        assert state.count("growth_metrics") == 0


def test_import_metrics_is_atomic_on_validation_error(tmp_path):
    with State(tmp_path / "state.db") as state:
        with pytest.raises(GrowthError):
            import_metrics(state, [_metric(), _metric(views=-5)])
        assert state.count("growth_metrics") == 0
        with pytest.raises(GrowthError):
            import_metrics(state, ["not-a-dict"])
        assert state.count("growth_metrics") == 0


def test_build_snapshot_counts_and_window(tmp_path):
    day = "2026-01-15"
    in_window = "2026-01-10T03:00:00+00:00"
    other_window = "2026-01-01T03:00:00+00:00"
    with State(tmp_path / "state.db") as state:
        state.save_draft("p1", "t1", "d1", "초안1", tmp_path / "p1.json")
        state.save_draft("p2", "t2", "d2", "초안2", tmp_path / "p2.json")
        state.set_draft_status("p2", "approved")

        state.create_publish_attempt(
            "a1", "p1", "d1", "private", status="published", started_at=in_window
        )
        state.create_publish_attempt(
            "a2", "p1", "d1", "private", status="unknown", started_at=in_window
        )
        state.create_publish_attempt(
            "a3", "p1", "d1", "private", status="started", started_at=in_window
        )
        state.create_publish_attempt(
            "a4", "p1", "d1", "private", status="failed", started_at=other_window
        )

        state.save_outcome("p1", "a1", "verified", {"ok": True}, checked_at=in_window)
        state.save_outcome("p2", "a2", "mismatch", {"ok": False}, checked_at=in_window)
        state.save_outcome("p3", "a3", "unverified", {}, checked_at=other_window)

        state.create_comment_reply("r1", "c1", "rd1", "답글1", status="pending")
        state.create_comment_reply("r2", "c2", "rd2", "답글2", status="approved")
        state.create_comment_reply("r3", "c3", "rd3", "답글3", status="rejected")

        state.create_comment_attempt(
            "ca1", "r1", "rd1", status="posted", started_at=in_window
        )
        state.create_comment_attempt(
            "ca2", "r1", "rd1", status="unknown", started_at=in_window
        )
        state.create_comment_attempt(
            "ca3", "r1", "rd1", status="failed", started_at=other_window
        )

        target = "https://blog.naver.com/demo/1"
        state.insert_exposure_check("e1", "q", target, 30, 3, in_window)
        state.insert_exposure_check("e2", "q", target, 30, None, in_window)
        state.insert_exposure_check("e3", "q", target, 30, 1, in_window)
        state.insert_exposure_check("e4", "q", target, 30, None, in_window)
        state.insert_exposure_check("e5", "q", target, 30, 2, other_window)

        import_metrics(
            state,
            [
                {
                    "date": "2026-01-10",
                    "url": "https://blog.example/1",
                    "post_id": "p1",
                    "title": "첫 글",
                    "views": 10,
                    "likes": None,
                    "comments": 1,
                },
                {
                    "date": "2026-01-11",
                    "url": "https://blog.example/1",
                    "post_id": "p1",
                    "title": "첫 글",
                    "views": None,
                    "likes": 2,
                    "comments": None,
                },
                {
                    "date": "2026-01-12",
                    "url": "https://blog.example/2",
                    "post_id": "p2",
                    "title": "둘째 글",
                    "views": 5,
                    "likes": 0,
                    "comments": 3,
                },
                {
                    "date": "2025-12-20",
                    "url": "https://blog.example/3",
                    "views": 100,
                },
            ],
        )

        snapshot = build_snapshot(state, day=day, days=7)

    assert snapshot["day"] == day
    assert snapshot["window_days"] == 7
    assert snapshot["generated_at"].endswith("+00:00")
    assert snapshot["drafts"] == {
        "total": 2,
        "by_status": {"approved": 1, "needs_review": 1},
    }
    assert snapshot["publish_attempts"] == {
        "failed": 0,
        "published": 1,
        "started": 1,
        "unknown": 1,
    }
    assert snapshot["outcomes"] == {"mismatch": 1, "unverified": 0, "verified": 1}
    assert snapshot["comment_replies"] == {"approved": 1, "pending": 1, "rejected": 1}
    assert snapshot["comment_attempts"] == {"failed": 0, "posted": 1, "unknown": 1}
    assert snapshot["exposure_checks"] == {
        "count": 4,
        "hits": 2,
        "best_rank": 1,
        "hit_rate": 0.5,
    }
    assert snapshot["growth_metrics"] == {"views": 15, "likes": 2, "comments": 4}
    assert [post["url"] for post in snapshot["top_posts"]] == [
        "https://blog.example/1",
        "https://blog.example/2",
    ]
    first = snapshot["top_posts"][0]
    assert first["views"] == 10
    assert first["likes"] == 2
    assert first["comments"] == 1
    assert first["title"] == "첫 글"
    second = snapshot["top_posts"][1]
    assert second["views"] == 5
    assert second["comments"] == 3


def test_build_snapshot_default_day_and_validation(tmp_path):
    with State(tmp_path / "state.db") as state:
        snapshot = build_snapshot(state)
        assert snapshot["day"] == datetime.now(KST).date().isoformat()
        assert snapshot["window_days"] == 30
        assert snapshot["exposure_checks"]["hit_rate"] == 0.0
        assert snapshot["exposure_checks"]["best_rank"] is None
        assert snapshot["top_posts"] == []
        with pytest.raises(GrowthError) as excinfo:
            build_snapshot(state, day="bad")
        assert excinfo.value.reason == "invalid_day"
        with pytest.raises(GrowthError) as excinfo:
            build_snapshot(state, days=0)
        assert excinfo.value.reason == "invalid_days"


def test_save_snapshot_upserts_by_day(tmp_path):
    with State(tmp_path / "state.db") as state:
        first = build_snapshot(state, day="2026-01-15", days=7)
        save_snapshot(state, first)
        assert state.get_growth_snapshot("2026-01-15") == first
        second = {**first, "window_days": 14}
        save_snapshot(state, second)
        assert state.count("growth_snapshots") == 1
        assert state.get_growth_snapshot("2026-01-15")["window_days"] == 14
        with pytest.raises(GrowthError) as excinfo:
            save_snapshot(state, {"day": "bad"})
        assert excinfo.value.reason == "invalid_snapshot"


def _sample_snapshot() -> dict:
    return {
        "day": "2020-02-02",
        "window_days": 7,
        "generated_at": "2020-02-02T03:04:05+00:00",
        "drafts": {"total": 1, "by_status": {"needs_review": 1}},
        "publish_attempts": {"failed": 0, "published": 1, "started": 0, "unknown": 0},
        "outcomes": {"mismatch": 0, "unverified": 0, "verified": 1},
        "comment_replies": {"approved": 0, "pending": 1, "rejected": 0},
        "comment_attempts": {"failed": 0, "posted": 0, "unknown": 0},
        "exposure_checks": {"count": 2, "hits": 1, "best_rank": 4, "hit_rate": 0.5},
        "growth_metrics": {"views": 12, "likes": 3, "comments": 1},
        "top_posts": [
            {
                "url": "https://blog.example/1?a=1&b=2",
                "post_id": "p1",
                "title": '<script>alert("x")</script> & "제목"',
                "views": 12,
                "likes": 3,
                "comments": 1,
            }
        ],
    }


def test_render_report_json_markdown_html_deterministic_and_escaped():
    snapshot = _sample_snapshot()
    json_text = render_report(snapshot, "json")
    assert json.loads(json_text) == snapshot
    assert '"제목"' in json_text or "제목" in json_text
    assert "\\uc81c" not in json_text
    assert render_report(snapshot, "json") == json_text

    markdown = render_report(snapshot, "markdown")
    assert markdown == render_report(snapshot, "md")
    assert "# 네이버 블로그 성장 리포트 (2020-02-02)" in markdown
    assert "- 생성 시각(UTC): 2020-02-02T03:04:05+00:00" in markdown
    assert "| 조회수 | 12 |" in markdown
    assert "조회수 상위 글" in markdown
    assert "2020-02-02" in markdown
    assert datetime.now(KST).date().isoformat() not in markdown

    html_text = render_report(snapshot, "html")
    assert html_text == render_report(snapshot, "html")
    assert html_text.startswith("<!doctype html>")
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in html_text
    assert "<script" not in html_text
    assert "<link" not in html_text
    assert "src=" not in html_text
    assert "href=" not in html_text
    assert "background:#fff" in html_text
    assert "2020-02-02T03:04:05+00:00" in html_text

    with pytest.raises(GrowthError) as excinfo:
        render_report(snapshot, "pdf")
    assert excinfo.value.reason == "unsupported_format"


def test_cli_growth_smoke(temp_home, tmp_path, capsys):
    assert main(["init"]) == 0
    capsys.readouterr()
    metrics_file = tmp_path / "metrics.json"
    metrics_file.write_text(
        json.dumps(
            [
                _metric(date="2026-01-10", views=10),
                _metric(date="2026-01-11", views=None, likes=1),
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert main(["growth", "import", str(metrics_file)]) == 0
    assert "count=2" in capsys.readouterr().out

    assert main(["growth", "snapshot", "--day", "2026-01-15", "--days", "7"]) == 0
    out = capsys.readouterr().out
    assert "day=2026-01-15" in out
    cfg = load_config()
    with State(cfg.state_path) as state:
        snapshot = state.get_growth_snapshot("2026-01-15")
    assert snapshot is not None
    assert snapshot["growth_metrics"]["views"] == 10
    assert snapshot["growth_metrics"]["likes"] == 3

    assert main(["growth", "report", "--days", "7"]) == 0
    out = capsys.readouterr().out
    assert "# 네이버 블로그 성장 리포트" in out

    out_file = tmp_path / "reports" / "growth.json"
    assert main(["growth", "report", "--format", "json", "--out", str(out_file)]) == 0
    printed = capsys.readouterr().out.strip()
    assert printed == str(out_file)
    assert json.loads(out_file.read_text(encoding="utf-8"))["day"]

    assert main(["growth", "report", "--format", "html"]) == 0
    assert "<!doctype html>" in capsys.readouterr().out

    assert main(["growth", "report", "--days", "0"]) == 1
    assert "invalid_days" in capsys.readouterr().err

    assert main(["growth", "import", str(tmp_path / "missing.json")]) == 1
    assert "growth_file_invalid" in capsys.readouterr().err

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    assert main(["growth", "import", str(bad_json)]) == 1
    assert "growth_file_invalid" in capsys.readouterr().err

    bad_rows = tmp_path / "bad-rows.json"
    bad_rows.write_text(json.dumps([_metric(views=-1)]), encoding="utf-8")
    assert main(["growth", "import", str(bad_rows)]) == 1
    assert "invalid_metric_row" in capsys.readouterr().err
