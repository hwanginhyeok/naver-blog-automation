from __future__ import annotations

import json
from datetime import UTC, datetime

from naver_blog_automation.cli import build_parser, main
from naver_blog_automation.config import load_config
from naver_blog_automation.gate import post_digest
from naver_blog_automation.models import Item
from naver_blog_automation.state import RunLock, State


def _seed_item(home) -> None:
    cfg = load_config()
    now = datetime.now(UTC).isoformat()
    with State(cfg.state_path, runs_dir=cfg.runs_dir) as state:
        state.insert_item(
            Item(
                item_id="0123456789abcdef",
                source_id="example-official",
                url="https://example.go.kr/news/1",
                canonical_url="https://example.go.kr/news/1",
                title="새 정책 안내",
                summary="정책 요약입니다.",
                published_at=now,
                fetched_at=now,
                content_hash="hash",
            )
        )


def test_init_sources_and_dry_run_smoke(temp_home, capsys):
    assert main(["init"]) == 0
    out = capsys.readouterr().out
    assert "initialized" in out
    assert (temp_home / "config" / "config.yaml").is_file()
    assert (temp_home / "config" / "sources.yaml").is_file()
    assert (temp_home / "knowledge" / "example.md").is_file()

    assert main(["init"]) == 0
    assert "already initialized" in capsys.readouterr().out

    assert main(["sources", "list"]) == 0
    assert "example-official" in capsys.readouterr().out

    (temp_home / "config" / "sources.yaml").write_text("sources: []\n", encoding="utf-8")

    assert main(["collect", "--dry-run"]) == 0
    assert "fetched=0" in capsys.readouterr().out
    assert not (temp_home / "state.db").exists()

    assert main(["rank", "--dry-run", "--date", "2026-01-05"]) == 0
    assert "scored=0" in capsys.readouterr().out

    assert main(["draft", "--dry-run", "--date", "2026-01-05"]) == 0
    assert "no_eligible_topic" in capsys.readouterr().out

    assert main(["run", "--dry-run", "--date", "2026-01-05"]) == 0
    out = capsys.readouterr().out
    assert "collect: fetched=0" in out
    assert "rank 2026-01-05" in out
    assert "no eligible topic" in out
    assert not (temp_home / "state.db").exists()
    assert list((temp_home / "posts").glob("*")) == []

    assert main(["run", "--dry-run", "--date", "2026-01-06"]) == 0
    assert "not a draft weekday" in capsys.readouterr().out

    assert main(["stats"]) == 0
    assert "items: 0" in capsys.readouterr().out

    assert main(["schedule", "print"]) == 0
    assert "com.example.naver-blog-automation" in capsys.readouterr().out
    assert main(["schedule", "print", "--format", "cron"]) == 0
    assert "CRON_TZ=Asia/Seoul" in capsys.readouterr().out


def test_rank_draft_and_approval_publish_flow(temp_home, capsys, make_post):
    assert main(["init"]) == 0
    (temp_home / "config" / "sources.yaml").write_text("sources: []\n", encoding="utf-8")
    capsys.readouterr()
    _seed_item(temp_home)

    assert main(["rank", "--dry-run", "--date", "2026-01-05"]) == 0
    assert "scored=1" in capsys.readouterr().out
    cfg = load_config()
    with State(cfg.state_path, runs_dir=cfg.runs_dir) as state:
        assert state.count("topics") == 0

    assert main(["rank", "--date", "2026-01-05"]) == 0
    assert "eligible=1" in capsys.readouterr().out

    assert main(["draft", "--date", "2026-01-06", "--dry-run"]) == 0
    assert "not a draft weekday" in capsys.readouterr().out

    assert main(["draft", "--date", "2026-01-05", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would draft 2026-01-05-post-" in out

    assert main(["draft", "--date", "2026-01-05"]) == 1
    err = capsys.readouterr().err
    assert "missing_api_key" in err
    with State(cfg.state_path, runs_dir=cfg.runs_dir) as state:
        assert state.count("drafts") == 0

    post_id = "2026-01-05-manual-test"
    post = make_post(post_id=post_id)
    digest = post_digest(post)
    draft_path = temp_home / "posts" / post_id / "draft.json"
    draft_path.parent.mkdir(parents=True, exist_ok=True)
    draft_path.write_text(json.dumps(post, ensure_ascii=False, indent=2), encoding="utf-8")
    with State(cfg.state_path, runs_dir=cfg.runs_dir) as state:
        state.save_draft(post_id, "topic-1", digest, post["title"], draft_path)

    assert main(["check", post_id]) == 0
    assert "passed" in capsys.readouterr().out
    assert main(["check", "missing-post"]) == 1
    capsys.readouterr()

    assert main(["approve", post_id, "--digest", "not-the-digest"]) == 1
    assert "digest_mismatch" in capsys.readouterr().err
    assert main(["approve", post_id, "--digest", digest, "--note", "ok"]) == 0
    assert "approved" in capsys.readouterr().out

    with State(cfg.state_path, runs_dir=cfg.runs_dir) as state:
        assert state.get_draft(post_id)["status"] == "approved"

    assert main(["publish", post_id, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "publish dry-run" in out
    assert "visibility=private" in out
    assert "no changes made" in out

    assert main(["review", "list"]) == 0
    assert post_id in capsys.readouterr().out
    assert main(["review", "show", post_id]) == 0
    out = capsys.readouterr().out
    assert post["title"] in out
    assert "approval: status=approved" in out

    assert main(["status", "--post", post_id]) == 0
    assert "status: approved" in capsys.readouterr().out
    assert main(["status"]) == 0
    assert "drafts: 1" in capsys.readouterr().out

    assert main(["verify", post_id]) == 1
    assert "no_publish_attempt" in capsys.readouterr().err
    with State(cfg.state_path, runs_dir=cfg.runs_dir) as state:
        state.create_publish_attempt("att1", post_id, digest, "private")
    assert main(["verify", post_id]) == 1
    out = capsys.readouterr().out
    assert f"verify {post_id}: unverified" in out
    with State(cfg.state_path, runs_dir=cfg.runs_dir) as state:
        assert state.get_outcome(post_id)["status"] == "unverified"

    with State(cfg.state_path, runs_dir=cfg.runs_dir) as state:
        state.set_draft_status(post_id, "rejected")
    assert main(["publish", post_id, "--dry-run"]) == 1
    assert "not_approved" in capsys.readouterr().err


def test_publish_refuses_without_approval(temp_home, capsys, make_post):
    assert main(["init"]) == 0
    capsys.readouterr()
    cfg = load_config()
    post_id = "2026-01-05-unapproved"
    post = make_post(post_id=post_id)
    draft_path = temp_home / "posts" / post_id / "draft.json"
    draft_path.parent.mkdir(parents=True, exist_ok=True)
    draft_path.write_text(json.dumps(post, ensure_ascii=False), encoding="utf-8")
    with State(cfg.state_path, runs_dir=cfg.runs_dir) as state:
        state.save_draft(post_id, "topic-1", post_digest(post), post["title"], draft_path)
    assert main(["publish", post_id, "--dry-run"]) == 1
    assert "not_approved" in capsys.readouterr().err
    assert main(["publish", "missing", "--dry-run"]) == 1
    assert "draft_not_found" in capsys.readouterr().err


def test_publish_lock_busy_cli_exit_1(temp_home, capsys, make_post):
    assert main(["init"]) == 0
    (temp_home / "config" / "sources.yaml").write_text("sources: []\n", encoding="utf-8")
    capsys.readouterr()
    cfg = load_config()
    post_id = "2026-01-05-locked"
    post = make_post(post_id=post_id)
    digest = post_digest(post)
    draft_path = temp_home / "posts" / post_id / "draft.json"
    draft_path.parent.mkdir(parents=True, exist_ok=True)
    draft_path.write_text(json.dumps(post, ensure_ascii=False), encoding="utf-8")
    with State(cfg.state_path, runs_dir=cfg.runs_dir) as state:
        state.save_draft(post_id, "topic-1", digest, post["title"], draft_path)
        state.save_verification(post_id, True, [])
        state.save_approval(post_id, digest, "approved")
        state.set_draft_status(post_id, "approved")
    with RunLock(cfg.home / "publish.lock"):
        assert main(["publish", post_id]) == 1
    captured = capsys.readouterr()
    assert "publish_lock_busy" in captured.err


def test_sources_with_mocked_client(monkeypatch, temp_home, capsys):
    assert main(["init"]) == 0
    capsys.readouterr()
    import httpx
    from conftest import FIXTURES

    real_client = httpx.Client

    def fake_client(*args, **kwargs):
        transport = httpx.MockTransport(
            lambda request: httpx.Response(200, content=(FIXTURES / "feed.xml").read_bytes())
        )
        return real_client(transport=transport)

    monkeypatch.setattr("naver_blog_automation.cli.httpx.Client", fake_client)
    (temp_home / "config" / "sources.yaml").write_text(
        "sources:\n"
        "  - id: example-official\n"
        "    type: rss\n"
        "    url: https://example.go.kr/rss.xml\n",
        encoding="utf-8",
    )
    assert main(["collect"]) == 0
    out = capsys.readouterr().out
    assert "inserted=2" in out
    assert main(["collect"]) == 0
    assert "inserted=0" in capsys.readouterr().out
    cfg = load_config()
    with State(cfg.state_path, runs_dir=cfg.runs_dir) as state:
        assert state.items()[0].title == "새 정책 안내"


def test_publish_parser_allow_restore_cancel_flag_defaults_false():
    parser = build_parser()
    assert parser.parse_args(["publish", "p1"]).allow_restore_cancel is False
    assert parser.parse_args(["publish", "p1", "--rehearse"]).allow_restore_cancel is False
    assert (
        parser.parse_args(["publish", "p1", "--rehearse", "--allow-restore-cancel"])
        .allow_restore_cancel
        is True
    )
