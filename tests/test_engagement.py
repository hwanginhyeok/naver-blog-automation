from __future__ import annotations

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from naver_blog_automation.cli import main
from naver_blog_automation.config import Config, EngagementConfig, load_config
from naver_blog_automation.engagement import (
    EngagementError,
    import_candidates,
    list_candidates,
    make_plan,
    record_action,
    vet_candidate,
)
from naver_blog_automation.state import State

KST = ZoneInfo("Asia/Seoul")
TODAY = datetime.now(KST).date()


def _day(offset: int) -> str:
    return (TODAY - timedelta(days=offset)).isoformat()


def _candidate(blog_id: str = "demo-a", **overrides) -> dict:
    data = {
        "blog_id": blog_id,
        "url": f"https://blog.naver.com/{blog_id}",
        "name": f"블로그 {blog_id}",
        "tags": [],
        "last_post_at": _day(1),
        "commented_on_us": 0,
        "posts_last_30d": 10,
        "posts_per_day_max": 2,
        "neighbor_count": 100,
        "business": False,
        "ads": False,
    }
    data.update(overrides)
    return data


def _eng_cfg(tmp_path, **overrides) -> Config:
    overrides.setdefault("max_actions_per_day", 10)
    overrides.setdefault("cooldown_days", 14)
    return Config(home=tmp_path, engagement=EngagementConfig(**overrides))


@pytest.mark.parametrize(
    ("overrides", "own_blog_id", "reason"),
    [
        ({"blog_id": "   "}, "", "blank"),
        ({"url": ""}, "", "blank"),
        ({"blog_id": "my-blog"}, "my-blog", "self_blog"),
        ({"blog_id": "MY-BLOG"}, "my-blog", "self_blog"),
        ({"last_post_at": (TODAY - timedelta(days=15)).isoformat()}, "", "inactive"),
        ({"posts_last_30d": 3}, "", "low_activity"),
        ({"posts_per_day_max": 5}, "", "burst"),
        ({"neighbor_count": 5000}, "", "farm"),
        ({"business": True}, "", "business"),
        ({"ads": True}, "", "ad"),
    ],
)
def test_vet_candidate_each_reason(overrides, own_blog_id, reason):
    candidate = _candidate(**overrides)
    assert vet_candidate(candidate, own_blog_id=own_blog_id, today=TODAY) == (
        "dropped",
        reason,
    )


def test_vet_candidate_boundaries_and_missing_fields_neutral():
    assert vet_candidate(
        {"blog_id": "demo-x", "url": "https://blog.naver.com/demo-x"}, today=TODAY
    ) == ("pool", "")
    boundary = _candidate(
        last_post_at=(TODAY - timedelta(days=14)).isoformat(),
        posts_last_30d=4,
        posts_per_day_max=4.9,
        neighbor_count=4999,
        business="false",
        ads="0",
    )
    assert vet_candidate(boundary, today=TODAY) == ("pool", "")
    assert vet_candidate(_candidate(business="true"), today=TODAY) == ("dropped", "business")
    assert vet_candidate(_candidate(ads=1), today=TODAY) == ("dropped", "ad")


def test_vet_candidate_check_order():
    assert vet_candidate(_candidate(blog_id=""), own_blog_id="", today=TODAY) == (
        "dropped",
        "blank",
    )
    assert vet_candidate(
        _candidate(
            blog_id="my-blog",
            last_post_at=(TODAY - timedelta(days=30)).isoformat(),
            ads=True,
        ),
        own_blog_id="my-blog",
        today=TODAY,
    ) == ("dropped", "self_blog")
    assert vet_candidate(
        _candidate(
            last_post_at=(TODAY - timedelta(days=30)).isoformat(),
            posts_last_30d=1,
            ads=True,
        ),
        today=TODAY,
    ) == ("dropped", "inactive")


def test_import_candidates_upsert_and_validation(tmp_path):
    with State(tmp_path / "state.db") as state:
        count = import_candidates(
            state,
            [
                _candidate("a", tags=["세금"], business=0, ads="false"),
                _candidate("b"),
            ],
        )
        assert count == 2
        stored = state.get_engagement_candidate("a")
        assert stored["tags"] == ["세금"]
        assert stored["business"] is False
        assert stored["ads"] is False
        assert stored["status"] == "pool"
        assert import_candidates(state, [_candidate("biz", business="true")]) == 1
        biz = state.get_engagement_candidate("biz")
        assert biz["business"] is True
        assert biz["status"] == "dropped"
        assert biz["reason"] == "business"
        assert state.count("engagement_candidates") == 3

        assert import_candidates(state, [_candidate("a", name="새 이름", tags=["절약"])]) == 1
        assert state.count("engagement_candidates") == 3
        updated = state.get_engagement_candidate("a")
        assert updated["name"] == "새 이름"
        assert updated["tags"] == ["절약"]
        assert state.count("engagement_candidates") == 3

        with pytest.raises(EngagementError) as excinfo:
            import_candidates(state, [{"url": "https://blog.naver.com/x"}])
        assert excinfo.value.reason == "invalid_candidate_row"
        with pytest.raises(EngagementError) as excinfo:
            import_candidates(state, [_candidate("c", tags=[1])])
        assert excinfo.value.reason == "invalid_candidate_row"
        with pytest.raises(EngagementError) as excinfo:
            import_candidates(state, [_candidate("c", posts_last_30d=-1)])
        assert excinfo.value.reason == "invalid_candidate_row"
        with pytest.raises(EngagementError) as excinfo:
            import_candidates(state, [_candidate("c", business="maybe")])
        assert excinfo.value.reason == "invalid_candidate_row"
        with pytest.raises(EngagementError) as excinfo:
            import_candidates(state, [_candidate("d"), {"blog_id": "e"}])
        assert excinfo.value.reason == "invalid_candidate_row"
        assert state.get_engagement_candidate("d") is None
        with pytest.raises(EngagementError) as excinfo:
            import_candidates(state, {"blog_id": "x"})
        assert excinfo.value.reason == "invalid_candidates"


def test_import_candidates_preserves_manual_dropped_unless_force(tmp_path):
    with State(tmp_path / "state.db") as state:
        import_candidates(state, [_candidate("d1", ads=True)])
        dropped = state.get_engagement_candidate("d1")
        assert dropped["status"] == "dropped"
        assert dropped["reason"] == "ad"
        import_candidates(state, [_candidate("d1", ads=False)])
        preserved = state.get_engagement_candidate("d1")
        assert preserved["status"] == "dropped"
        assert preserved["reason"] == "ad"
        import_candidates(state, [_candidate("d1", ads=False)], force=True)
        refreshed = state.get_engagement_candidate("d1")
        assert refreshed["status"] == "pool"
        assert refreshed["reason"] == ""
        import_candidates(state, [_candidate("d2")])
        import_candidates(state, [_candidate("d2", ads=True)])
        assert state.get_engagement_candidate("d2")["status"] == "dropped"


def test_make_plan_ranking_tags_and_recency(tmp_path):
    cfg = _eng_cfg(tmp_path, focus_tags=["세금", "절약"])
    with State(tmp_path / "state.db") as state:
        import_candidates(
            state,
            [
                _candidate("a-inbound", commented_on_us=3, last_post_at=_day(1)),
                _candidate("b-tag2", tags=["세금", "절약"], last_post_at=_day(2)),
                _candidate("c-tag1", tags=["세금"], last_post_at=_day(1)),
                _candidate(
                    "d-new",
                    last_post_at=_day(1),
                    latest_post_url="https://blog.naver.com/d-new/1",
                    latest_post_title="새 글",
                ),
                _candidate("e-visit", last_post_at=_day(1)),
                _candidate(
                    "f-old",
                    last_post_at=_day(3),
                    latest_post_url="https://blog.naver.com/f-old/1",
                    latest_post_title="오래된 글",
                ),
            ],
            today=TODAY,
        )
        result = make_plan(state, TODAY.isoformat(), cfg=cfg)
    actions = result["actions"]
    assert [action["blog_id"] for action in actions] == [
        "a-inbound",
        "b-tag2",
        "c-tag1",
        "d-new",
        "e-visit",
        "f-old",
    ]
    by_id = {action["blog_id"]: action for action in actions}
    assert by_id["a-inbound"]["reason"] == "inbound_commenter"
    assert by_id["a-inbound"]["kind"] == "visit"
    assert by_id["b-tag2"]["reason"] == "tag:세금"
    assert by_id["c-tag1"]["reason"] == "tag:세금"
    assert by_id["d-new"]["kind"] == "comment"
    assert by_id["d-new"]["reason"] == "recent_post"
    assert by_id["e-visit"]["kind"] == "visit"
    assert by_id["e-visit"]["reason"] == "visit_only"
    assert by_id["f-old"]["kind"] == "comment"
    assert result["skipped_dropped"] == 0
    assert result["remaining_pool"] == 0
    assert all(action["status"] == "planned" for action in actions)


def test_make_plan_tag_overlap_case_insensitive(tmp_path):
    cfg = _eng_cfg(tmp_path, focus_tags=["Tax"])
    with State(tmp_path / "state.db") as state:
        import_candidates(state, [_candidate("a", tags=["tAx"])], today=TODAY)
        result = make_plan(state, TODAY.isoformat(), cfg=cfg)
    assert result["actions"][0]["reason"] == "tag:Tax"


def test_make_plan_daily_cap_and_limit(tmp_path):
    cfg = _eng_cfg(tmp_path, max_actions_per_day=3)
    with State(tmp_path / "state.db") as state:
        import_candidates(
            state,
            [
                _candidate("a", commented_on_us=5),
                _candidate("b", commented_on_us=4),
                _candidate("c", commented_on_us=3),
                _candidate("d", commented_on_us=2),
                _candidate("e", commented_on_us=1),
            ],
            today=TODAY,
        )
        plan = make_plan(state, TODAY.isoformat(), limit=10, cfg=cfg)
        assert len(plan["actions"]) == 3
        assert len(state.list_engagement_actions(day=TODAY.isoformat())) == 3

        limited = make_plan(state, TODAY.isoformat(), limit=0, force=True, cfg=cfg)
        assert limited["actions"] == []
        assert state.list_engagement_actions(day=TODAY.isoformat()) == []

        done = record_action(state, plan["actions"][0]["blog_id"], TODAY.isoformat(), "done")
        assert done["status"] == "done"
        replanned = make_plan(state, TODAY.isoformat(), limit=10, force=True, cfg=cfg)
        assert len(replanned["actions"]) == 2
        action_blogs = [
            action["blog_id"]
            for action in state.list_engagement_actions(day=TODAY.isoformat())
        ]
        assert len(action_blogs) == 3
        assert plan["actions"][0]["blog_id"] not in [
            action["blog_id"] for action in replanned["actions"]
        ]
        for action in replanned["actions"]:
            record_action(state, action["blog_id"], TODAY.isoformat(), "skipped")
        capped = make_plan(state, TODAY.isoformat(), limit=10, force=True, cfg=cfg)
        assert capped["actions"] == []
        assert capped["remaining_pool"] == 2


def test_make_plan_cooldown_exclusion(tmp_path):
    cfg = _eng_cfg(tmp_path, cooldown_days=14)
    with State(tmp_path / "state.db") as state:
        import_candidates(
            state,
            [_candidate(blog_id) for blog_id in ("a", "b", "c", "d", "e")],
            today=TODAY,
        )
        record_action(state, "a", _day(5), "done")
        record_action(state, "b", _day(20), "done")
        record_action(state, "c", _day(14), "done")
        record_action(state, "e", TODAY.isoformat(), "done")
        result = make_plan(state, TODAY.isoformat(), cfg=cfg)
    assert [action["blog_id"] for action in result["actions"]] == ["b", "d"]
    assert result["remaining_pool"] == 0


def test_make_plan_idempotent_same_day_and_force(tmp_path):
    cfg = _eng_cfg(tmp_path, max_actions_per_day=5)
    with State(tmp_path / "state.db") as state:
        import_candidates(
            state,
            [
                _candidate("a", commented_on_us=3),
                _candidate("b", commented_on_us=2),
                _candidate("c", commented_on_us=1),
            ],
            today=TODAY,
        )
        first = make_plan(state, TODAY.isoformat(), limit=2, cfg=cfg)
        assert [action["blog_id"] for action in first["actions"]] == ["a", "b"]
        first_ids = [action["action_id"] for action in first["actions"]]
        again = make_plan(state, TODAY.isoformat(), limit=2, cfg=cfg)
        assert [action["blog_id"] for action in again["actions"]] == ["a", "b"]
        assert [action["action_id"] for action in again["actions"]] == first_ids
        assert len(state.list_engagement_actions(day=TODAY.isoformat())) == 2

        import_candidates(state, [_candidate("d", commented_on_us=99)], today=TODAY)
        still = make_plan(state, TODAY.isoformat(), limit=2, cfg=cfg)
        assert [action["blog_id"] for action in still["actions"]] == ["a", "b"]

        forced = make_plan(state, TODAY.isoformat(), limit=2, force=True, cfg=cfg)
        assert [action["blog_id"] for action in forced["actions"]] == ["d", "a"]
        rows = state.list_engagement_actions(day=TODAY.isoformat())
        assert len(rows) == 2
        assert {row["blog_id"] for row in rows} == {"d", "a"}
        assert all(row["status"] == "planned" for row in rows)


def test_make_plan_skipped_dropped_and_remaining_pool(tmp_path):
    cfg = _eng_cfg(tmp_path)
    with State(tmp_path / "state.db") as state:
        import_candidates(
            state,
            [
                _candidate("a", commented_on_us=3),
                _candidate("b", commented_on_us=2),
                _candidate("c", commented_on_us=1),
                _candidate("bad", ads=True),
            ],
            today=TODAY,
        )
        result = make_plan(state, TODAY.isoformat(), limit=1, cfg=cfg)
    assert [action["blog_id"] for action in result["actions"]] == ["a"]
    assert result["skipped_dropped"] == 1
    assert result["remaining_pool"] == 2


def test_make_plan_revets_pool_candidates(tmp_path):
    cfg = _eng_cfg(tmp_path)
    with State(tmp_path / "state.db") as state:
        import_candidates(
            state,
            [
                _candidate("old", last_post_at=(TODAY - timedelta(days=10)).isoformat()),
                _candidate("fresh", last_post_at=TODAY.isoformat()),
            ],
            today=TODAY,
        )
        plan_day = (TODAY + timedelta(days=10)).isoformat()
        result = make_plan(state, plan_day, cfg=cfg)
        assert [action["blog_id"] for action in result["actions"]] == ["fresh"]
        assert result["skipped_dropped"] == 1
        assert state.get_engagement_candidate("old")["status"] == "dropped"
        assert state.get_engagement_candidate("old")["reason"] == "inactive"


def test_record_action_updates_or_creates(tmp_path):
    cfg = _eng_cfg(tmp_path)
    with State(tmp_path / "state.db") as state:
        import_candidates(
            state,
            [
                _candidate(
                    "a",
                    latest_post_url="https://blog.naver.com/a/1",
                    latest_post_title="글",
                ),
                _candidate(
                    "b",
                    latest_post_url="https://blog.naver.com/b/1",
                    latest_post_title="글",
                ),
                _candidate("c"),
            ],
            today=TODAY,
        )
        plan = make_plan(state, TODAY.isoformat(), cfg=cfg)
        assert len(plan["actions"]) == 3
        done = record_action(state, "a", TODAY.isoformat(), "done", "댓글 남김")
        assert done["status"] == "done"
        assert done["reason"] == "댓글 남김"
        assert len(state.list_engagement_actions(day=TODAY.isoformat())) == 3
        skipped = record_action(state, "a", TODAY.isoformat(), "skipped")
        assert skipped["status"] == "skipped"
        assert skipped["reason"] == "댓글 남김"
        assert len(state.list_engagement_actions(day=TODAY.isoformat())) == 3

        created = record_action(state, "b", TODAY.isoformat(), "done", "직접 기록")
        assert created["kind"] == "comment"
        assert created["reason"] == "직접 기록"
        assert created["status"] == "done"

        created_visit = record_action(state, "c", _day(1), "skipped")
        assert created_visit["kind"] == "visit"
        assert created_visit["reason"] == "manual"

        with pytest.raises(EngagementError) as excinfo:
            record_action(state, "missing", TODAY.isoformat(), "done")
        assert excinfo.value.reason == "unknown_blog"
        with pytest.raises(EngagementError) as excinfo:
            record_action(state, "a", TODAY.isoformat(), "planned")
        assert excinfo.value.reason == "invalid_action_status"
        with pytest.raises(EngagementError) as excinfo:
            record_action(state, "a", "bad-day", "done")
        assert excinfo.value.reason == "invalid_day"


def test_list_candidates_filters_status(tmp_path):
    with State(tmp_path / "state.db") as state:
        import_candidates(
            state,
            [_candidate("a"), _candidate("bad", ads=True)],
            today=TODAY,
        )
        pool = list_candidates(state, "pool")
        dropped = list_candidates(state, "dropped")
    assert [candidate["blog_id"] for candidate in pool] == ["a"]
    assert [candidate["blog_id"] for candidate in dropped] == ["bad"]


def test_cli_engagement_smoke(temp_home, tmp_path, capsys):
    assert main(["init"]) == 0
    capsys.readouterr()
    candidates_file = tmp_path / "candidates.json"
    candidates_file.write_text(
        json.dumps(
            [
                _candidate(
                    "demo-one",
                    commented_on_us=2,
                    latest_post_url="https://blog.naver.com/demo-one/1",
                    latest_post_title="글",
                ),
                _candidate("demo-two"),
                _candidate("demo-drop", ads=True),
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert main(["engagement", "import", str(candidates_file)]) == 0
    assert "count=3" in capsys.readouterr().out

    assert main(["engagement", "vet"]) == 0
    out = capsys.readouterr().out
    assert "checked=2" in out
    assert "dropped=0" in out

    assert (
        main(["engagement", "plan", "--date", TODAY.isoformat(), "--limit", "1"]) == 0
    )
    out = capsys.readouterr().out
    assert "actions=1" in out
    assert "skipped_dropped=1" in out
    assert "demo-one" in out

    assert (
        main(["engagement", "plan", "--date", TODAY.isoformat(), "--limit", "1"]) == 0
    )
    out = capsys.readouterr().out
    assert "actions=1" in out
    cfg = load_config()
    with State(cfg.state_path) as state:
        assert len(state.list_engagement_actions(day=TODAY.isoformat())) == 1

    assert main(["engagement", "list", "--status", "planned"]) == 0
    out = capsys.readouterr().out
    assert "demo-one" in out

    assert main(["engagement", "list", "--status", "pool"]) == 0
    out = capsys.readouterr().out
    assert "demo-one" in out and "demo-two" in out

    assert main(["engagement", "list", "--status", "dropped"]) == 0
    out = capsys.readouterr().out
    assert "demo-drop" in out
    assert "ad" in out

    assert (
        main(
            [
                "engagement",
                "record",
                "demo-one",
                "--date",
                TODAY.isoformat(),
                "--status",
                "done",
                "--note",
                "좋은 글",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "status=done" in out

    assert main(["engagement", "list", "--status", "done"]) == 0
    out = capsys.readouterr().out
    assert "demo-one" in out
    assert "좋은 글" in out

    assert (
        main(
            [
                "engagement",
                "plan",
                "--date",
                TODAY.isoformat(),
                "--limit",
                "1",
                "--force",
            ]
        )
        == 0
    )
    assert "actions=0" in capsys.readouterr().out

    assert main(["engagement", "import", str(tmp_path / "missing.json")]) == 1
    assert "engagement_file_invalid" in capsys.readouterr().err

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{bad", encoding="utf-8")
    assert main(["engagement", "import", str(bad_json)]) == 1
    assert "engagement_file_invalid" in capsys.readouterr().err

    bad_rows = tmp_path / "bad-rows.json"
    bad_rows.write_text(json.dumps([{"url": "https://blog.naver.com/x"}]), encoding="utf-8")
    assert main(["engagement", "import", str(bad_rows)]) == 1
    assert "invalid_candidate_row" in capsys.readouterr().err

    assert (
        main(
            [
                "engagement",
                "record",
                "missing-blog",
                "--date",
                TODAY.isoformat(),
                "--status",
                "done",
            ]
        )
        == 1
    )
    assert "unknown_blog" in capsys.readouterr().err
