from __future__ import annotations

import plistlib
import shlex

from .config import Config

LABEL = "com.example.naver-blog-automation"
KST_ZONE = "Asia/Seoul"
SCHEDULE_HOUR = 7
SCHEDULE_MINUTE = 0


def launchd_plist(cfg: Config) -> str:
    data = {
        "Label": LABEL,
        "ProgramArguments": ["naver-blog", "run"],
        "StartCalendarInterval": {"Hour": SCHEDULE_HOUR, "Minute": SCHEDULE_MINUTE},
        "RunAtLoad": False,
        "StandardOutPath": str(cfg.home / "run.out.log"),
        "StandardErrorPath": str(cfg.home / "run.err.log"),
        "EnvironmentVariables": {"NAVER_BLOG_HOME": str(cfg.home)},
    }
    return plistlib.dumps(data, fmt=plistlib.FMT_XML).decode("utf-8")


def cron_line(cfg: Config) -> str:
    command = f"NAVER_BLOG_HOME={shlex.quote(str(cfg.home))} naver-blog run"
    return (
        f"# KST schedule: daily {SCHEDULE_HOUR:02d}:{SCHEDULE_MINUTE:02d}\n"
        f"CRON_TZ={KST_ZONE}\n"
        f"{SCHEDULE_MINUTE} {SCHEDULE_HOUR} * * * {command}\n"
    )


def render_schedule(cfg: Config, fmt: str = "launchd") -> str:
    if fmt == "launchd":
        return launchd_plist(cfg)
    if fmt == "cron":
        return cron_line(cfg)
    raise ValueError(f"unsupported_schedule_format:{fmt}")
