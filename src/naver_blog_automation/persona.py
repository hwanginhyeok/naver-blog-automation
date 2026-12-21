# ruff: noqa: BLE001, S112
from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .config import TEMPLATES_DIR, Config
from .models import utc_now_iso
from .state import State

PERSONA_USES = ("blog", "comment", "reply")
DEFAULT_BLOG_RULES = ["한국어로 자연스럽게 작성한다.", "과장·보장 표현을 쓰지 않는다."]
DEFAULT_COMMENT_RULES = [
    "댓글 답글은 해요체/존댓말로 1~2문장만 쓴다.",
    "링크·홍보·연락처를 넣지 않는다.",
]

EMOJI_RE = re.compile(
    "(?:[\U0001f000-\U0001faff]|[\u2600-\u27bf]|[\u2b00-\u2bff])"
    "(?:\ufe0f|\u200d(?:[\U0001f000-\U0001faff]|[\u2600-\u27bf])|[\U0001f3fb-\U0001f3ff])*"
)
SENTENCE_SPLIT_RE = re.compile(r"[.!?。！？]+|\n+")
BANMAL_ENDINGS = (
    "다",
    "야",
    "어",
    "아",
    "지",
    "냐",
    "라",
    "자",
    "네",
    "군",
    "까",
    "해",
    "돼",
    "봐",
    "줘",
    "음",
    "함",
    "임",
    "됨",
)
GREETING_WORDS = ("안녕하세요", "안녕하십니까", "반갑습니다", "반가워요")
CTA_WORDS = ("구독", "좋아요", "댓글", "공유", "팔로우")


class PersonaError(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


class PersonaProfile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    language: str = "ko"
    tone: str = ""
    endings: dict[str, float] = Field(default_factory=dict)
    avg_sentence_chars: float = 0.0
    avg_paragraph_chars: float = 0.0
    emoji_per_1000: float = 0.0
    exclamation_per_1000: float = 0.0
    question_per_1000: float = 0.0
    structure_habits: list[str] = Field(default_factory=list)
    forbidden: list[str] = Field(default_factory=list)
    identity_terms: list[str] = Field(default_factory=list)
    blog_rules: list[str] = Field(default_factory=list)
    comment_rules: list[str] = Field(default_factory=list)
    sample_count: int = 0
    created_at: str = ""


def _as_dict(profile: PersonaProfile | dict | None) -> dict:
    if profile is None:
        return {}
    if isinstance(profile, PersonaProfile):
        return profile.model_dump()
    if isinstance(profile, dict):
        return dict(profile)
    return PersonaProfile.model_validate(profile).model_dump()


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in SENTENCE_SPLIT_RE.split(text) if part.strip()]


def _paragraphs(text: str) -> list[str]:
    blocks = [block.strip() for block in re.split(r"\n\s*\n", text) if block.strip()]
    if not blocks:
        blocks = [line.strip() for line in text.splitlines() if line.strip()]
    return blocks


def _classify_ending(sentence: str) -> str:
    match = re.search(r"[가-힣A-Za-z0-9]+$", sentence.strip(" \"'“”‘’()[]"))
    if not match:
        return "other"
    word = match.group(0)
    if word.endswith("니다"):
        return "hamnida"
    if word.endswith(("요", "죠")):
        return "haeyo"
    if any(word.endswith(ending) for ending in BANMAL_ENDINGS):
        return "banmal"
    return "other"


def _ending_mix(sentences: Sequence[str]) -> dict[str, float]:
    if not sentences:
        return {}
    counts = {"haeyo": 0, "hamnida": 0, "banmal": 0, "other": 0}
    for sentence in sentences:
        counts[_classify_ending(sentence)] += 1
    total = sum(counts.values())
    return {key: round(value / total, 4) for key, value in counts.items()}


def _tone_from_mix(mix: dict[str, float]) -> str:
    candidates = ("haeyo", "hamnida", "banmal")
    if not mix or not any(mix.get(key, 0.0) > 0 for key in candidates):
        return "neutral"
    best = max(candidates, key=lambda key: (mix.get(key, 0.0), -candidates.index(key)))
    if best == "haeyo":
        return "friendly-polite (해요체)"
    if best == "hamnida":
        return "formal-polite (합니다체)"
    return "casual (반말)"


def _structure_habits(texts: Sequence[str]) -> list[str]:
    joined = "\n".join(texts)
    lines = [line for line in joined.splitlines() if line.strip()]
    habits: list[str] = []
    list_lines = [
        line
        for line in lines
        if re.match(r"^\s*(?:[-*•·]|\d+[.)])\s+\S", line)
    ]
    if len(list_lines) >= 2:
        habits.append("bullets")
    if any(re.match(r"^\s*#{1,6}\s+\S", line) for line in lines) or "[H2]" in joined:
        habits.append("headings")
    leading = lines[:3]
    if any(word in line for line in leading for word in GREETING_WORDS):
        habits.append("greeting")
    if any(word in joined for word in CTA_WORDS):
        habits.append("cta")
    paragraphs = _paragraphs(joined)
    if paragraphs:
        average = sum(len(part) for part in paragraphs) / len(paragraphs)
        if average >= 200:
            habits.append("long_paragraphs")
        elif average <= 60:
            habits.append("short_paragraphs")
    return habits


def _rate(count: int, text: str, scale: int = 1000) -> float:
    length = len(text)
    if length <= 0:
        return 0.0
    return round(count / length * scale, 2)


def _llm_enrich(
    deterministic: dict,
    samples: Sequence[str],
    *,
    llm: Any,
    cfg: Config | None,
    transport: Any,
    name: str,
) -> dict | None:
    if not llm:
        return None
    try:
        from jinja2 import Environment, FileSystemLoader, StrictUndefined

        env = Environment(
            loader=FileSystemLoader(str(TEMPLATES_DIR)),
            autoescape=False,
            undefined=StrictUndefined,
            keep_trailing_newline=True,
        )
        template = env.get_template("prompts/persona.md")
        rendered = template.render(
            name=name,
            stats=json.dumps(deterministic, ensure_ascii=False, indent=2, sort_keys=True),
            samples="\n\n---\n\n".join(str(sample) for sample in samples)[:20000],
        )
        messages = [
            {
                "role": "system",
                "content": "You return one JSON object describing writing style; no fences.",
            },
            {"role": "user", "content": rendered},
        ]
        if callable(llm):
            raw = llm(messages)
        else:
            if cfg is None:
                return None
            from .llm import chat_completion

            raw = chat_completion(messages, cfg, transport=transport)
        from .content import parse_llm_json

        data = parse_llm_json(raw)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    enriched: dict[str, Any] = {}
    if isinstance(data.get("tone"), str) and data["tone"].strip():
        enriched["tone"] = data["tone"].strip()
    for key in ("structure_habits", "blog_rules", "comment_rules"):
        value = data.get(key)
        if isinstance(value, list):
            cleaned = [str(item).strip() for item in value if isinstance(item, str) and item.strip()]
            if cleaned:
                enriched[key] = cleaned
    return enriched


def extract_persona(
    samples: Sequence[str],
    *,
    name: str,
    identity_terms: Iterable[str] = (),
    forbidden: Iterable[str] = (),
    llm: Any = None,
    cfg: Config | None = None,
    transport: Any = None,
) -> PersonaProfile:
    texts = [str(sample) for sample in samples if str(sample).strip()]
    joined = "\n\n".join(texts)
    sentences = [sentence for text in texts for sentence in _sentences(text)]
    paragraphs = [paragraph for text in texts for paragraph in _paragraphs(text)]
    mix = _ending_mix(sentences)
    deterministic: dict[str, Any] = {
        "name": name,
        "language": "ko",
        "tone": _tone_from_mix(mix),
        "endings": mix,
        "avg_sentence_chars": round(
            sum(len(sentence) for sentence in sentences) / len(sentences), 2
        )
        if sentences
        else 0.0,
        "avg_paragraph_chars": round(
            sum(len(paragraph) for paragraph in paragraphs) / len(paragraphs), 2
        )
        if paragraphs
        else 0.0,
        "emoji_per_1000": _rate(len(EMOJI_RE.findall(joined)), joined),
        "exclamation_per_1000": _rate(joined.count("!"), joined),
        "question_per_1000": _rate(joined.count("?"), joined),
        "structure_habits": _structure_habits(texts),
        "forbidden": [str(term).strip() for term in forbidden if str(term).strip()],
        "identity_terms": [str(term).strip() for term in identity_terms if str(term).strip()],
        "blog_rules": list(DEFAULT_BLOG_RULES),
        "comment_rules": list(DEFAULT_COMMENT_RULES),
        "sample_count": len(texts),
        "created_at": utc_now_iso(),
    }
    enriched = _llm_enrich(
        deterministic, texts, llm=llm, cfg=cfg, transport=transport, name=name
    )
    if enriched:
        if enriched.get("tone"):
            deterministic["tone"] = enriched["tone"]
        habits = list(deterministic["structure_habits"])
        for habit in enriched.get("structure_habits", []):
            if habit not in habits:
                habits.append(habit)
        deterministic["structure_habits"] = habits
        for key in ("blog_rules", "comment_rules"):
            if enriched.get(key):
                deterministic[key] = enriched[key]
    return PersonaProfile.model_validate(deterministic)


def extract_from_files(
    paths: Iterable[Path | str],
    *,
    name: str,
    identity_terms: Iterable[str] = (),
    forbidden: Iterable[str] = (),
    llm: Any = None,
    cfg: Config | None = None,
    transport: Any = None,
) -> PersonaProfile:
    samples: list[str] = []
    for raw_path in paths:
        path = Path(raw_path)
        try:
            samples.append(path.read_text(encoding="utf-8"))
        except OSError:
            continue
    return extract_persona(
        samples,
        name=name,
        identity_terms=identity_terms,
        forbidden=forbidden,
        llm=llm,
        cfg=cfg,
        transport=transport,
    )


def slice_for(profile: PersonaProfile | dict | None, use: str) -> dict:
    if use not in PERSONA_USES:
        raise PersonaError("invalid_persona_use", use)
    if profile is None:
        return {}
    data = _as_dict(profile)
    common = {
        "tone": data.get("tone", ""),
        "endings": dict(data.get("endings", {}) or {}),
        "forbidden": list(data.get("forbidden", []) or []),
        "identity_terms": list(data.get("identity_terms", []) or []),
    }
    if use == "blog":
        return {
            **common,
            "language": data.get("language", "ko"),
            "avg_sentence_chars": data.get("avg_sentence_chars", 0.0),
            "avg_paragraph_chars": data.get("avg_paragraph_chars", 0.0),
            "structure_habits": list(data.get("structure_habits", []) or []),
            "blog_rules": list(data.get("blog_rules", []) or []),
        }
    return {
        **common,
        "emoji_per_1000": data.get("emoji_per_1000", 0.0),
        "comment_rules": list(data.get("comment_rules", []) or []),
    }


_ENDING_LABELS = {"haeyo": "해요체", "hamnida": "합니다체", "banmal": "반말", "other": "기타"}


def _endings_text(endings: dict[str, float]) -> str:
    parts = []
    for key in ("haeyo", "hamnida", "banmal", "other"):
        value = float(endings.get(key, 0.0) or 0.0)
        if value > 0:
            parts.append(f"{_ENDING_LABELS[key]} {round(value * 100, 1)}%")
    return ", ".join(parts)


def persona_prompt(profile: PersonaProfile | dict | None, use: str) -> str:
    if profile is None:
        return ""
    part = slice_for(profile, use)
    lines = ["[페르소나 문체]"]
    if part.get("tone"):
        lines.append(f"- 어투: {part['tone']}")
    endings = _endings_text(part.get("endings", {}))
    if endings:
        lines.append(f"- 문장 어미 비율: {endings}")
    if use == "blog":
        if part.get("avg_sentence_chars"):
            lines.append(f"- 평균 문장 길이: {part['avg_sentence_chars']}자")
        if part.get("avg_paragraph_chars"):
            lines.append(f"- 평균 문단 길이: {part['avg_paragraph_chars']}자")
        if part.get("structure_habits"):
            lines.append(f"- 구조 습관: {', '.join(part['structure_habits'])}")
        rules = list(part.get("blog_rules", []) or [])
    else:
        if part.get("emoji_per_1000"):
            lines.append(f"- 이모지 빈도(1000자당): {part['emoji_per_1000']}")
        rules = list(part.get("comment_rules", []) or [])
    if part.get("forbidden"):
        lines.append(f"- 금지 표현: {', '.join(part['forbidden'])}")
    if part.get("identity_terms"):
        lines.append(f"- 신원 노출 금지 용어: {', '.join(part['identity_terms'])}")
    for rule in rules:
        lines.append(f"- 규칙: {rule}")
    return "\n".join(lines)


def identity_leaks(text: Any, profile: PersonaProfile | dict | None) -> list[str]:
    if profile is None or text is None:
        return []
    data = _as_dict(profile)
    haystack = str(text).lower()
    leaks: list[str] = []
    terms = list(data.get("identity_terms", []) or []) + list(data.get("forbidden", []) or [])
    for term in terms:
        needle = str(term).strip().lower()
        if needle and needle in haystack and term not in leaks:
            leaks.append(term)
    return leaks


_HEADING_MARK_RE = re.compile(r"(?m)^[ \t]*#{1,6}[ \t]*")


def strip_markup(text: Any) -> str:
    value = str(text or "")
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"\[(?:H[1-6]|unknown_[A-Za-z0-9_]+)\]", " ", value, flags=re.IGNORECASE)
    value = re.sub(r"\[\s*(?:x|X|✓|✔)?\s*\]", " ", value)
    value = re.sub(r"[☐☑☑✔✓✅■□◻◼]", " ", value)
    value = _HEADING_MARK_RE.sub("", value)
    value = value.replace("**", "").replace("__", "").replace("`", "")
    value = value.replace("#", "")
    lines = value.splitlines()
    non_empty = [line for line in lines if line.strip()]
    if len(non_empty) >= 2:
        lines = [
            re.sub(r"^\s*(?:[-*•·]|\d+[.)])\s+", "", line) for line in lines
        ]
    return " ".join(" ".join(lines).split())


def _persona_file(state: State, name: str) -> Path | None:
    raw = str(state.path)
    if raw == ":memory:":
        return None
    return Path(state.path).parent / "persona" / f"{name}.json"


def save_persona(state: State, profile: PersonaProfile) -> PersonaProfile:
    payload = profile.model_dump()
    state.save_persona(profile.name, payload, profile.created_at or utc_now_iso())
    path = _persona_file(state, profile.name)
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    return profile


def _load_from_file(path: Path, name: str) -> PersonaProfile | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    data.setdefault("name", name)
    try:
        return PersonaProfile.model_validate(data)
    except Exception:
        return None


def load_persona(state: State, name: str) -> PersonaProfile | None:
    if not name:
        return None
    row = state.get_persona(name)
    if row is not None:
        data = dict(row.get("profile") or {})
        data.setdefault("name", name)
        try:
            return PersonaProfile.model_validate(data)
        except Exception:
            return None
    path = _persona_file(state, name)
    if path is not None and path.is_file():
        return _load_from_file(path, name)
    return None


def list_personas(state: State) -> list[PersonaProfile]:
    result: list[PersonaProfile] = []
    for row in state.list_personas():
        data = dict(row.get("profile") or {})
        data.setdefault("name", row["name"])
        try:
            result.append(PersonaProfile.model_validate(data))
        except Exception:
            continue
    return result


def set_active_persona(state: State, name: str | None) -> None:
    if not name:
        state.delete_setting("active_persona")
        return
    state.set_setting("active_persona", name)


def get_active_persona(state: State, cfg: Config | None) -> PersonaProfile | None:
    name = state.get_setting("active_persona")
    if not name and cfg is not None:
        name = cfg.persona.active
    if not name:
        return None
    profile = load_persona(state, str(name))
    if profile is not None:
        return profile
    if cfg is not None:
        return _load_from_file(cfg.persona_dir / f"{name}.json", str(name))
    return None
