from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATES_DIR = REPO_ROOT / "templates"
EXAMPLE_CONFIG_PATH = REPO_ROOT / "config" / "example.yaml"
EXAMPLE_SOURCES_PATH = REPO_ROOT / "config" / "sources.example.yaml"
EXAMPLE_KNOWLEDGE_PATH = REPO_ROOT / "knowledge" / "example.md"
DEFAULT_HOME_NAME = ".naver-blog-automation"
DEFAULT_BLOG_ID = "your-naver-blog-id"
DEFAULT_MODEL = "your/openrouter-model-id"


class ConfigError(Exception):
    pass


class MediaConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    width: int = Field(default=1200, gt=0)
    height: int = Field(default=630, gt=0)


class PersonaConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active: str | None = None


class CommentsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_per_day: int = Field(default=10, ge=0)
    min_interval_seconds: int = Field(default=300, ge=0)
    require_polite: bool = True
    max_length: int = Field(default=220, gt=0)
    max_pending: int = Field(default=50, ge=0)
    delay_ms: int = Field(default=500, ge=0)


class ExposureConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    top_n: int = Field(default=30, gt=0)
    delay_seconds: float = Field(default=2.0, ge=0)


class GrowthConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_days: int = Field(default=30, gt=0)


class EngagementConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_actions_per_day: int = Field(default=5, ge=0)
    cooldown_days: int = Field(default=14, ge=0)
    focus_tags: list[str] = Field(default_factory=list)


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    home: Path
    blog_id: str = DEFAULT_BLOG_ID
    cdp_endpoint: str = "http://127.0.0.1:9222"
    model: str = DEFAULT_MODEL
    draft_weekdays: list[int] = Field(default_factory=lambda: [0, 2, 4])
    min_score: int = 30
    official_suffixes: list[str] = Field(default_factory=lambda: [".go.kr", ".korea.kr"])
    official_hosts: list[str] = Field(default_factory=lambda: ["korea.kr"])
    visibility: Literal["private", "public"] = "private"
    knowledge_dir: str = "knowledge"
    media: MediaConfig = Field(default_factory=MediaConfig)
    persona: PersonaConfig = Field(default_factory=PersonaConfig)
    comments: CommentsConfig = Field(default_factory=CommentsConfig)
    exposure: ExposureConfig = Field(default_factory=ExposureConfig)
    growth: GrowthConfig = Field(default_factory=GrowthConfig)
    engagement: EngagementConfig = Field(default_factory=EngagementConfig)
    keywords: list[str] = Field(default_factory=list)
    off_audience_keywords: list[str] = Field(
        default_factory=lambda: ["연예", "스포츠", "부고", "운세"]
    )

    @field_validator("draft_weekdays")
    @classmethod
    def _validate_weekdays(cls, value: list[int]) -> list[int]:
        if any(not isinstance(day, int) or day < 0 or day > 6 for day in value):
            raise ValueError("draft_weekdays must be integers in 0..6")
        return value

    @property
    def config_dir(self) -> Path:
        return self.home / "config"

    @property
    def config_path(self) -> Path:
        return self.config_dir / "config.yaml"

    @property
    def sources_path(self) -> Path:
        return self.config_dir / "sources.yaml"

    @property
    def state_path(self) -> Path:
        return self.home / "state.db"

    @property
    def runs_dir(self) -> Path:
        return self.home / "runs"

    @property
    def posts_dir(self) -> Path:
        return self.home / "posts"

    @property
    def receipts_dir(self) -> Path:
        return self.home / "receipts"

    @property
    def knowledge_path(self) -> Path:
        return resolve_knowledge_dir(self)

    @property
    def persona_dir(self) -> Path:
        return self.home / "persona"


def default_home(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    raw = (source.get("NAVER_BLOG_HOME") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / DEFAULT_HOME_NAME


def resolve_knowledge_dir(cfg: Config) -> Path:
    raw = Path(cfg.knowledge_dir)
    if raw.is_absolute():
        return raw
    repo_candidate = REPO_ROOT / raw
    if repo_candidate.is_dir():
        return repo_candidate
    return cfg.home / raw


def load_dotenv(path: Path, env: dict[str, str] | None = None) -> dict[str, str]:
    """Fill missing keys from a simple KEY=VALUE .env file; existing values win."""
    target = env if env is not None else {}
    dotenv_path = Path(path)
    if not dotenv_path.is_file():
        return target
    for line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and key not in target:
            target[key] = value
    return target


def load_config(
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Config:
    """Load config with precedence: defaults < config.yaml < environment (and .env)."""
    if env is None:
        merged: dict[str, str] = dict(os.environ)
        home_path = Path(home).expanduser() if home is not None else default_home(merged)
        load_dotenv(Path.cwd() / ".env", merged)
        load_dotenv(home_path / ".env", merged)
    else:
        merged = dict(env)
        home_path = Path(home).expanduser() if home is not None else default_home(merged)
        load_dotenv(home_path / ".env", merged)

    raw: dict = {}
    config_path = home_path / "config" / "config.yaml"
    if config_path.exists():
        try:
            loaded = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            raise ConfigError(f"invalid_config_yaml:{exc}") from exc
        if not isinstance(loaded, dict):
            raise ConfigError("config_not_mapping")
        raw.update(loaded)

    if merged.get("NAVER_BLOG_ID"):
        raw["blog_id"] = merged["NAVER_BLOG_ID"]
    if merged.get("NAVER_CDP_ENDPOINT"):
        raw["cdp_endpoint"] = merged["NAVER_CDP_ENDPOINT"]
    if merged.get("NAVER_BLOG_MODEL"):
        raw["model"] = merged["NAVER_BLOG_MODEL"]

    try:
        return Config(home=home_path, **raw)
    except ValidationError as exc:
        raise ConfigError(f"invalid_config:{exc.errors()[0].get('loc')}:{exc.errors()[0].get('msg')}") from exc


def _default_config_yaml() -> str:
    return (
        "blog_id: your-naver-blog-id\n"
        'cdp_endpoint: "http://127.0.0.1:9222"\n'
        'model: "your/openrouter-model-id"\n'
        "draft_weekdays: [0, 2, 4]\n"
        "min_score: 30\n"
        'official_suffixes: [".go.kr", ".korea.kr"]\n'
        'official_hosts: ["korea.kr"]\n'
        "visibility: private\n"
        'knowledge_dir: "knowledge"\n'
        "media:\n"
        "  width: 1200\n"
        "  height: 630\n"
        "persona:\n"
        "  active: null\n"
        "comments:\n"
        "  max_per_day: 10\n"
        "  min_interval_seconds: 300\n"
        "  require_polite: true\n"
        "  max_length: 220\n"
        "  max_pending: 50\n"
        "  delay_ms: 500\n"
        "exposure:\n"
        "  top_n: 30\n"
        "  delay_seconds: 2.0\n"
        "growth:\n"
        "  default_days: 30\n"
        "engagement:\n"
        "  max_actions_per_day: 5\n"
        "  cooldown_days: 14\n"
        "  focus_tags: []\n"
        "keywords: []\n"
        'off_audience_keywords: ["연예", "스포츠", "부고", "운세"]\n'
    )


def _default_sources_yaml() -> str:
    return (
        "sources:\n"
        "  - id: example-official\n"
        '    name: "Example official feed"\n'
        "    type: rss\n"
        '    url: "https://example.go.kr/rss.xml"\n'
        "    weight: 1.2\n"
        "    official: true\n"
    )


def init_home(home: Path) -> list[Path]:
    """Create the state home layout and example config/sources files when absent."""
    home = Path(home).expanduser()
    created: list[Path] = []
    for directory in (
        home,
        home / "config",
        home / "knowledge",
        home / "runs",
        home / "posts",
        home / "receipts",
    ):
        directory.mkdir(parents=True, exist_ok=True)

    config_path = home / "config" / "config.yaml"
    if not config_path.exists():
        text = (
            EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8")
            if EXAMPLE_CONFIG_PATH.exists()
            else _default_config_yaml()
        )
        config_path.write_text(text, encoding="utf-8")
        created.append(config_path)

    sources_path = home / "config" / "sources.yaml"
    if not sources_path.exists():
        text = (
            EXAMPLE_SOURCES_PATH.read_text(encoding="utf-8")
            if EXAMPLE_SOURCES_PATH.exists()
            else _default_sources_yaml()
        )
        sources_path.write_text(text, encoding="utf-8")
        created.append(sources_path)

    knowledge_path = home / "knowledge" / "example.md"
    if not knowledge_path.exists() and EXAMPLE_KNOWLEDGE_PATH.exists():
        knowledge_path.write_text(
            EXAMPLE_KNOWLEDGE_PATH.read_text(encoding="utf-8"), encoding="utf-8"
        )
        created.append(knowledge_path)
    return created
