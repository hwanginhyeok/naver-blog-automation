from __future__ import annotations

import plistlib
from pathlib import Path

import pytest

from naver_blog_automation.config import Config
from naver_blog_automation.schedule import cron_line, launchd_plist, render_schedule


def test_launchd_plist(tmp_path):
    cfg = Config(home=tmp_path / "home")
    data = plistlib.loads(launchd_plist(cfg).encode("utf-8"))
    assert data["Label"] == "com.example.naver-blog-automation"
    assert data["ProgramArguments"] == ["naver-blog", "run"]
    assert data["StartCalendarInterval"] == {"Hour": 7, "Minute": 0}
    assert data["RunAtLoad"] is False
    assert data["StandardOutPath"] == str(cfg.home / "run.out.log")
    assert data["StandardErrorPath"] == str(cfg.home / "run.err.log")
    assert data["EnvironmentVariables"]["NAVER_BLOG_HOME"] == str(cfg.home)


def test_cron_line(tmp_path):
    cfg = Config(home=tmp_path / "home")
    text = cron_line(cfg)
    assert "CRON_TZ=Asia/Seoul" in text
    assert "0 7 * * *" in text
    assert "naver-blog run" in text
    assert str(cfg.home) in text


def test_render_schedule_dispatch(tmp_path):
    cfg = Config(home=tmp_path / "home")
    assert render_schedule(cfg) == launchd_plist(cfg)
    assert render_schedule(cfg, "cron") == cron_line(cfg)
    with pytest.raises(ValueError):
        render_schedule(cfg, "windows")


def test_scripts_schedule_examples_parse():
    root = Path(__file__).resolve().parents[1] / "scripts" / "schedule"
    plist = plistlib.loads((root / "com.example.naver-blog-automation.plist").read_bytes())
    assert plist["ProgramArguments"] == ["naver-blog", "run"]
    assert plist["StartCalendarInterval"] == {"Hour": 7, "Minute": 0}
    cron = (root / "crontab.example").read_text(encoding="utf-8")
    assert "CRON_TZ=Asia/Seoul" in cron
    assert "naver-blog run" in cron
