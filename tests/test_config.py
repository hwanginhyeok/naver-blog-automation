from __future__ import annotations

import pytest

from naver_blog_automation.config import (
    DEFAULT_BLOG_ID,
    ConfigError,
    default_home,
    init_home,
    load_config,
    load_dotenv,
)


def test_defaults_without_config_file(tmp_path):
    home = tmp_path / "home"
    cfg = load_config(home=home, env={})
    assert cfg.blog_id == DEFAULT_BLOG_ID
    assert cfg.cdp_endpoint == "http://127.0.0.1:9222"
    assert cfg.model == "your/openrouter-model-id"
    assert cfg.draft_weekdays == [0, 2, 4]
    assert cfg.min_score == 30
    assert cfg.official_suffixes == [".go.kr", ".korea.kr"]
    assert cfg.official_hosts == ["korea.kr"]
    assert cfg.visibility == "private"
    assert cfg.media.width == 1200
    assert cfg.media.height == 630
    assert cfg.persona.active is None
    assert cfg.comments.max_per_day == 10
    assert cfg.comments.min_interval_seconds == 300
    assert cfg.comments.require_polite is True
    assert cfg.comments.max_length == 220
    assert cfg.comments.max_pending == 50
    assert cfg.comments.delay_ms == 500
    assert cfg.exposure.top_n == 30
    assert cfg.exposure.delay_seconds == 2.0
    assert cfg.growth.default_days == 30
    assert cfg.engagement.max_actions_per_day == 5
    assert cfg.engagement.cooldown_days == 14
    assert cfg.engagement.focus_tags == []
    assert cfg.persona_dir == home / "persona"
    assert cfg.state_path == home / "state.db"
    assert cfg.sources_path == home / "config" / "sources.yaml"


def test_config_file_overrides_defaults(tmp_path):
    home = tmp_path / "home"
    (home / "config").mkdir(parents=True)
    (home / "config" / "config.yaml").write_text(
        "blog_id: file-blog\n"
        "model: example/model\n"
        "min_score: 42\n"
        "draft_weekdays: [1]\n"
        "media:\n"
        "  width: 800\n"
        "  height: 400\n",
        encoding="utf-8",
    )
    cfg = load_config(home=home, env={})
    assert cfg.blog_id == "file-blog"
    assert cfg.model == "example/model"
    assert cfg.min_score == 42
    assert cfg.draft_weekdays == [1]
    assert cfg.media.width == 800
    assert cfg.media.height == 400


def test_env_overrides_config_file(tmp_path):
    home = tmp_path / "home"
    (home / "config").mkdir(parents=True)
    (home / "config" / "config.yaml").write_text("blog_id: file-blog\n", encoding="utf-8")
    cfg = load_config(
        home=home,
        env={
            "NAVER_BLOG_ID": "env-blog",
            "NAVER_CDP_ENDPOINT": "http://127.0.0.1:9333",
            "NAVER_BLOG_MODEL": "env/model",
        },
    )
    assert cfg.blog_id == "env-blog"
    assert cfg.cdp_endpoint == "http://127.0.0.1:9333"
    assert cfg.model == "env/model"


def test_dotenv_loader_fills_only_missing(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "# comment\n"
        "A=from-file\n"
        "export B=\"quoted value\"\n"
        "C='single'\n"
        "D=plain\n"
        "not a pair\n",
        encoding="utf-8",
    )
    env = {"A": "from-env"}
    result = load_dotenv(dotenv, env)
    assert result["A"] == "from-env"
    assert result["B"] == "quoted value"
    assert result["C"] == "single"
    assert result["D"] == "plain"
    assert load_dotenv(tmp_path / "missing.env", {}) == {}


def test_load_config_reads_home_dotenv_and_env_wins(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".env").write_text("NAVER_BLOG_ID=dotenv-blog\n", encoding="utf-8")
    cfg = load_config(home=home, env={})
    assert cfg.blog_id == "dotenv-blog"
    cfg2 = load_config(home=home, env={"NAVER_BLOG_ID": "env-blog"})
    assert cfg2.blog_id == "env-blog"


def test_invalid_config_raises(tmp_path):
    home = tmp_path / "home"
    (home / "config").mkdir(parents=True)
    (home / "config" / "config.yaml").write_text("draft_weekdays: [9]\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(home=home, env={})
    (home / "config" / "config.yaml").write_text("unknown_field: 1\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(home=home, env={})


def test_default_home_and_init_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("NAVER_BLOG_HOME", str(tmp_path / "custom-home"))
    assert default_home() == tmp_path / "custom-home"
    monkeypatch.delenv("NAVER_BLOG_HOME")
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    assert default_home() == tmp_path / "user" / ".naver-blog-automation"

    home = tmp_path / "init-home"
    created = init_home(home)
    assert (home / "config" / "config.yaml").exists()
    assert (home / "config" / "sources.yaml").exists()
    assert (home / "knowledge" / "example.md").exists()
    assert (home / "runs").is_dir()
    assert any(path.name == "config.yaml" for path in created)
    assert init_home(home) == []
