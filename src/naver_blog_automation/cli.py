from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from contextlib import nullcontext
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from . import __version__
from .collectors import CollectResult, SourceError, collect, load_sources
from .compose import ComposeError, build_compose_plan, compose, preview_html
from .config import Config, ConfigError, default_home, init_home, load_config
from .content import ContentError, generate_post, load_knowledge
from .gate import (
    DigestMismatch,
    NotApproved,
    approve,
    post_digest,
    record_verification,
    reject,
    require_approved,
)
from .llm import LLMError
from .media import render_cover, render_preview
from .models import PublishAttempt, Source, Topic, utc_now_iso
from .notify import notify
from .ops import doctor, stats
from .schedule import render_schedule
from .state import LockBusy, RunLock, State
from .topics import is_draft_day, load_coverage, pick_eligible, score_item
from .verify import check_post

KST = ZoneInfo("Asia/Seoul")


class CLIError(Exception):
    pass


def _today_kst() -> date:
    return datetime.now(KST).date()


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise CLIError(f"invalid_date:{value}") from None


def _parse_since(value: str | None) -> datetime | None:
    if not value:
        return None
    raw = value.strip()
    try:
        if len(raw) == 10:
            parsed = datetime.fromisoformat(raw)
        else:
            parsed = datetime.fromisoformat(raw)
    except ValueError:
        raise CLIError(f"invalid_iso_datetime:{raw}") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _make_state(cfg: Config, *, dry_run: bool = False) -> State:
    if dry_run and not cfg.state_path.exists():
        return State(Path(":memory:"))
    return State(cfg.state_path, runs_dir=None if dry_run else cfg.runs_dir)


def _load_post_for(state: State, post_id: str) -> tuple[dict, dict]:
    draft = state.get_draft(post_id)
    if draft is None:
        raise CLIError(f"draft_not_found:{post_id}")
    path = Path(draft["path"])
    if not path.is_file():
        raise CLIError(f"draft_file_missing:{path}")
    try:
        post = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise CLIError(f"draft_file_invalid_json:{path}") from exc
    if not isinstance(post, dict):
        raise CLIError(f"draft_file_not_object:{path}")
    return draft, post


def _post_id_for(day: date, title: str, topic_id: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40].strip("-") or "post"
    suffix = hashlib.sha256((topic_id + "\n" + day.isoformat()).encode("utf-8")).hexdigest()[:4]
    return f"{day.isoformat()}-{slug}-{suffix}"


def _draft_for_day(state: State, day: date) -> dict | None:
    prefix = day.isoformat() + "-"
    for draft in state.list_drafts():
        if draft["post_id"].startswith(prefix):
            return draft
    return None


def _source_map(cfg: Config) -> dict[str, Source]:
    try:
        return {source.id: source for source in load_sources(cfg.sources_path)}
    except SourceError:
        return {}


def _save_generated_post(
    cfg: Config,
    state: State,
    day: date,
    topic: Topic,
    post_id: str,
) -> dict:
    knowledge = load_knowledge(cfg)
    item = state.get_item(topic.item_id) if topic.item_id else None
    prompt_topic = topic.model_copy(
        update={
            "url": item.url if item is not None else "",
            "summary": item.summary if item is not None else "",
        }
    )
    started = utc_now_iso()
    try:
        post = generate_post(prompt_topic, cfg, knowledge)
    except (ContentError, LLMError) as exc:
        reason = getattr(exc, "reason", str(exc))
        state.record_run(
            "draft",
            started,
            utc_now_iso(),
            "error",
            {"post_id": post_id, "reason": reason},
        )
        raise
    post["post_id"] = post_id
    if cfg.visibility == "private" or post.get("visibility") == "private":
        post["visibility"] = "private"
    digest = post_digest(post)
    draft_dir = cfg.posts_dir / post_id
    draft_dir.mkdir(parents=True, exist_ok=True)
    draft_path = draft_dir / "draft.json"
    draft_path.write_text(
        json.dumps(post, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    state.save_draft(post_id, topic.topic_id, digest, post["title"], draft_path)
    state.set_topic_status(topic.topic_id, "drafted")
    state.record_run(
        "draft",
        started,
        utc_now_iso(),
        "ok",
        {"post_id": post_id, "topic_id": topic.topic_id, "digest": digest},
    )
    return {"post_id": post_id, "post": post, "digest": digest, "path": draft_path}


# commands


def cmd_init(args) -> int:
    home = default_home()
    created = init_home(home)
    if created:
        print(f"initialized {home}")
        for path in created:
            print(f"created {path}")
    else:
        print(f"already initialized {home}")
    return 0


def cmd_doctor(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        checks = doctor(cfg, state)
    for check in checks:
        symbol = "✓" if check.ok else ("△" if check.skipped else "✗")
        print(f"{symbol}\t{check.name}\t{check.detail}")
    return 0 if all(check.ok or check.skipped for check in checks) else 1


def cmd_sources_list(args) -> int:
    cfg = load_config()
    sources = load_sources(cfg.sources_path)
    if not sources:
        print("(no sources)")
        return 0
    for source in sources:
        kind = "official" if source.official else "press"
        print(f"{source.id}\t{source.type}\t{kind}\t{source.url}")
    return 0


def cmd_collect(args) -> int:
    cfg = load_config()
    dry_run = getattr(args, "dry_run", False)
    with _make_state(cfg, dry_run=dry_run) as state:
        sources = load_sources(cfg.sources_path)
        since = _parse_since(args.since)
        started = utc_now_iso()
        if sources:
            with httpx.Client(timeout=20.0, follow_redirects=True) as client:
                result = collect(
                    sources, state=state, since=since, client=client, dry_run=dry_run
                )
        else:
            result = CollectResult(fetched=0, new_items=[], errors=[])
        for error in result.errors:
            print(f"error: {error}", file=sys.stderr)
        prefix = "would_insert" if dry_run else "inserted"
        print(
            f"collect: fetched={result.fetched} {prefix}={len(result.new_items)} "
            f"errors={len(result.errors)}"
        )
        if not dry_run:
            state.record_run(
                "collect",
                started,
                utc_now_iso(),
                "ok" if not result.errors else "error",
                {
                    "fetched": result.fetched,
                    "new": len(result.new_items),
                    "errors": result.errors,
                },
            )
        return 1 if result.errors else 0


def cmd_rank(args) -> int:
    cfg = load_config()
    dry_run = getattr(args, "dry_run", False)
    dates = [_parse_date(value) for value in (args.date or [])] or [_today_kst()]
    with _make_state(cfg, dry_run=dry_run) as state:
        started = utc_now_iso()
        sources = _source_map(cfg)
        items = state.items()
        total = 0
        for day in dates:
            scored = []
            for item in items:
                source = sources.get(item.source_id) or Source(
                    id=item.source_id, url=item.canonical_url
                )
                topic = score_item(item, source, cfg)
                scored.append(topic)
                if not dry_run:
                    state.upsert_topic(
                        Topic(
                            topic_id=topic.topic_id,
                            item_id=item.item_id,
                            day=day.isoformat(),
                            title=topic.title,
                            score=topic.score,
                            topic_class=topic.topic_class,
                            reasons=topic.reasons,
                        )
                    )
            total += len(scored)
            eligible = [
                topic
                for topic in scored
                if topic.topic_class != "off_audience" and topic.score >= cfg.min_score
            ]
            marker = " (dry-run)" if dry_run else ""
            print(
                f"rank {day.isoformat()}: items={len(items)} scored={len(scored)} "
                f"eligible={len(eligible)}{marker}"
            )
        if not dry_run:
            state.record_run(
                "rank",
                started,
                utc_now_iso(),
                "ok",
                {"dates": [day.isoformat() for day in dates], "topics": total},
            )
    return 0


def cmd_draft(args) -> int:
    cfg = load_config()
    dry_run = getattr(args, "dry_run", False)
    day = _parse_date(args.date) if args.date else _today_kst()
    with _make_state(cfg, dry_run=dry_run) as state:
        candidate: Topic | None = None
        if args.topic:
            candidate = state.get_topic(args.topic)
            if candidate is None:
                print(f"error: topic_not_found:{args.topic}", file=sys.stderr)
                return 1
            existing = state.get_draft(_post_id_for(day, candidate.title, candidate.topic_id))
            if existing is not None and not args.force:
                print(f"draft_exists:{existing['post_id']}")
                return 0
        else:
            existing = _draft_for_day(state, day)
            if existing is not None and not args.force:
                print(f"draft_exists:{existing['post_id']}")
                return 0
            if not is_draft_day(day, cfg) and not args.force:
                print(
                    f"draft: {day.isoformat()} is not a draft weekday "
                    f"(draft_weekdays={cfg.draft_weekdays})"
                )
                return 0
            topics = state.topics(day=day.isoformat())
            if args.force and existing is not None:
                candidate = state.get_topic(existing["topic_id"])
            else:
                if args.force:
                    covered_ids: set[str] = set()
                    covered_urls: set[str] = set()
                else:
                    covered_ids, covered_urls = load_coverage(state)
                candidate = pick_eligible(topics, covered_ids, covered_urls, cfg)
        if candidate is None:
            print("no_eligible_topic")
            return 0
        post_id = _post_id_for(day, candidate.title, candidate.topic_id)
        if dry_run:
            regeneration = " (would regenerate existing draft)" if state.get_draft(post_id) else ""
            print(
                f"would draft {post_id} topic={candidate.topic_id} "
                f"title={candidate.title!r}{regeneration}"
            )
            return 0
        try:
            info = _save_generated_post(cfg, state, day, candidate, post_id)
        except (ContentError, LLMError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"drafted {info['post_id']} digest={info['digest']}")
    return 0


def cmd_check(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        _draft, post = _load_post_for(state, args.post_id)
        started = utc_now_iso()
        result = check_post(post, cfg)
        record_verification(state, args.post_id, result)
        state.record_run(
            "check",
            started,
            utc_now_iso(),
            "ok" if result.passed else "error",
            {"post_id": args.post_id, "passed": result.passed, "reasons": result.reasons},
        )
        print(f"check {args.post_id}: {'passed' if result.passed else 'failed'}")
        for reason in result.reasons:
            print(f"  - {reason}")
        return 0 if result.passed else 1


def cmd_preview(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        _draft, post = _load_post_for(state, args.post_id)
        started = utc_now_iso()
        out_dir = cfg.runs_dir / f"{args.post_id}-preview"
        out_dir.mkdir(parents=True, exist_ok=True)
        html_path = out_dir / "preview.html"
        try:
            plan = build_compose_plan(post, preview_path=str(html_path))
            html_path.write_text(preview_html(post), encoding="utf-8")
            png_path = render_preview(post, out_dir, cfg)
        except ComposeError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        except Exception as exc:  # noqa: BLE001
            print(f"error: media_failed:{type(exc).__name__}:{exc}", file=sys.stderr)
            return 1
        plan_path = out_dir / "compose_plan.json"
        plan_path.write_text(
            json.dumps(
                {
                    "post_id": plan.post_id,
                    "digest": plan.digest,
                    "blocks": plan.blocks,
                    "preview_path": plan.preview_path,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        state.save_compose_plan(args.post_id, plan.digest, plan_path)
        state.record_run(
            "preview",
            started,
            utc_now_iso(),
            "ok",
            {"post_id": args.post_id, "preview": str(png_path), "plan": str(plan_path)},
        )
        print(f"preview_html {html_path}")
        print(f"preview_png {png_path}")
        print(f"compose_plan {plan_path}")
    return 0


def cmd_review_list(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        drafts = state.list_drafts()
    if not drafts:
        print("(no drafts)")
        return 0
    for draft in drafts:
        print(f"{draft['post_id']}\t{draft['status']}\t{draft['digest'][:12]}\t{draft['title']}")
    return 0


def cmd_review_show(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        draft, post = _load_post_for(state, args.post_id)
        print(f"post_id: {draft['post_id']}")
        print(f"status: {draft['status']}")
        print(f"digest: {draft['digest']}")
        print(f"path: {draft['path']}")
        verification = state.get_verification(args.post_id)
        if verification:
            print(
                f"verification: passed={verification['passed']} "
                f"checked_at={verification['checked_at']}"
            )
            for reason in verification["reasons"]:
                print(f"  - {reason}")
        else:
            print("verification: none")
        approval = state.get_approval(args.post_id)
        if approval:
            print(
                f"approval: status={approval.status} digest={approval.digest} "
                f"note={approval.note!r} decided_at={approval.decided_at}"
            )
        else:
            print("approval: none")
        print("--- draft.json ---")
        print(json.dumps(post, ensure_ascii=False, indent=2))
    return 0


def cmd_approve(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        try:
            approval = approve(state, args.post_id, args.digest, args.note or "")
        except (NotApproved, DigestMismatch) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    print(f"approved {approval.post_id} digest={approval.digest}")
    return 0


def cmd_reject(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        try:
            approval = reject(state, args.post_id, args.note or "")
        except (NotApproved, DigestMismatch) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    print(f"rejected {approval.post_id} digest={approval.digest}")
    return 0


def cmd_publish(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        _draft, post = _load_post_for(state, args.post_id)
        try:
            approval = require_approved(state, args.post_id)
        except (NotApproved, DigestMismatch) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        digest = post_digest(post)
        if digest != approval.digest:
            print(f"error: digest_mismatch:{args.post_id}", file=sys.stderr)
            return 1
        if args.dry_run:
            blocks = compose(post)
            print(
                f"publish dry-run {args.post_id}: "
                f"visibility={post.get('visibility', 'private')} "
                f"blocks={len(blocks)} digest={digest}"
            )
            print("no changes made")
            return 0
        mode = "rehearse" if args.rehearse else "publish"
        try:
            from . import publish as publish_mod

            record = publish_mod.run_publish(cfg, post, approval, mode=mode)
        except NotImplementedError as exc:
            print(f"error: publish_not_implemented: {exc}", file=sys.stderr)
            return 2
        except Exception as exc:  # noqa: BLE001
            reason = getattr(exc, "reason", None)
            if reason:
                print(f"error: {exc}", file=sys.stderr)
            else:
                print(f"error: publish_failed:{type(exc).__name__}:{exc}", file=sys.stderr)
            return 1
        print(f"publish {args.post_id}: status={record.status} attempt={record.attempt_id}")
        if mode == "rehearse" and record.target_url:
            print(f"receipt {record.target_url}")
        if record.error:
            print(f"error: {record.error}", file=sys.stderr)
        if record.status not in ("published", "rehearsed"):
            return 1
    return 0


def cmd_verify(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        _draft, post = _load_post_for(state, args.post_id)
        attempt_row = state.latest_publish_attempt(args.post_id)
        if attempt_row is None:
            print(f"error: no_publish_attempt:{args.post_id}", file=sys.stderr)
            return 1
        attempt = PublishAttempt(**attempt_row)
        try:
            from . import outcome as outcome_mod

            outcome = outcome_mod.verify_post(cfg, post, attempt)
        except NotImplementedError as exc:
            print(f"error: verify_not_implemented: {exc}", file=sys.stderr)
            return 2
        state.save_outcome(
            args.post_id,
            attempt.attempt_id,
            outcome.status,
            outcome.observed,
            outcome.receipt_path,
            outcome.checked_at,
        )
        print(f"verify {args.post_id}: {outcome.status}")
        for problem in outcome.observed.get("mismatches", []):
            print(f"  - {problem}")
        if outcome.receipt_path:
            print(f"receipt {outcome.receipt_path}")
    return 0 if outcome.status == "verified" else 1


def _run_pipeline(cfg: Config, state: State, day: date, args) -> int:
    dry = args.dry_run
    run_started = utc_now_iso()
    try:
        sources = load_sources(cfg.sources_path)
    except SourceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        if not dry:
            state.record_run(
                "run", run_started, utc_now_iso(), "error", {"error": str(exc)}
            )
        return 1

    started = utc_now_iso()
    if sources:
        with httpx.Client(timeout=20.0, follow_redirects=True) as client:
            result = collect(sources, state=state, since=None, client=client, dry_run=dry)
    else:
        result = CollectResult(fetched=0, new_items=[], errors=[])
    for error in result.errors:
        print(f"error: {error}", file=sys.stderr)
    prefix = "would_insert" if dry else "inserted"
    print(
        f"collect: fetched={result.fetched} {prefix}={len(result.new_items)} "
        f"errors={len(result.errors)}"
    )
    if not dry:
        state.record_run(
            "collect",
            started,
            utc_now_iso(),
            "ok" if not result.errors else "error",
            {
                "fetched": result.fetched,
                "new": len(result.new_items),
                "errors": result.errors,
            },
        )

    started = utc_now_iso()
    source_map = _source_map(cfg)
    items = state.items()
    scored = []
    for item in items:
        source = source_map.get(item.source_id) or Source(
            id=item.source_id, url=item.canonical_url
        )
        topic = score_item(item, source, cfg)
        scored.append(topic)
        if not dry:
            state.upsert_topic(
                Topic(
                    topic_id=topic.topic_id,
                    item_id=item.item_id,
                    day=day.isoformat(),
                    title=topic.title,
                    score=topic.score,
                    topic_class=topic.topic_class,
                    reasons=topic.reasons,
                )
            )
    eligible = [
        topic
        for topic in scored
        if topic.topic_class != "off_audience" and topic.score >= cfg.min_score
    ]
    marker = " (dry-run)" if dry else ""
    print(
        f"rank {day.isoformat()}: items={len(items)} scored={len(scored)} "
        f"eligible={len(eligible)}{marker}"
    )
    if not dry:
        state.record_run(
            "rank",
            started,
            utc_now_iso(),
            "ok",
            {"day": day.isoformat(), "topics": len(scored)},
        )

    if not is_draft_day(day, cfg):
        print(f"run: skipped draft ({day.isoformat()} is not a draft weekday)")
        if not dry:
            state.record_run(
                "run",
                run_started,
                utc_now_iso(),
                "ok",
                {"day": day.isoformat(), "skipped": "not_draft_day"},
            )
        return 0
    existing = _draft_for_day(state, day)
    if existing is not None and not args.force:
        print(f"run: draft already exists {existing['post_id']}")
        if not dry:
            state.record_run(
                "run",
                run_started,
                utc_now_iso(),
                "ok",
                {
                    "day": day.isoformat(),
                    "skipped": "draft_exists",
                    "post_id": existing["post_id"],
                },
            )
        return 0
    topics = state.topics(day=day.isoformat())
    if args.force and existing is not None:
        candidate = state.get_topic(existing["topic_id"])
    elif args.force:
        candidate = pick_eligible(topics, set(), set(), cfg)
    else:
        covered_ids, covered_urls = load_coverage(state)
        candidate = pick_eligible(topics, covered_ids, covered_urls, cfg)
    if candidate is None:
        print("run: no eligible topic")
        if not dry:
            state.record_run(
                "run",
                run_started,
                utc_now_iso(),
                "ok",
                {"day": day.isoformat(), "skipped": "no_eligible_topic"},
            )
        return 0
    post_id = _post_id_for(day, candidate.title, candidate.topic_id)
    if dry:
        print(
            f"run: would draft {post_id} topic={candidate.topic_id} title={candidate.title!r}"
        )
        return 0
    try:
        info = _save_generated_post(cfg, state, day, candidate, post_id)
    except (ContentError, LLMError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        state.record_run(
            "run",
            run_started,
            utc_now_iso(),
            "error",
            {"day": day.isoformat(), "error": str(exc)},
        )
        return 1
    post = info["post"]
    post_id = info["post_id"]

    started = utc_now_iso()
    result = check_post(post, cfg)
    record_verification(state, post_id, result)
    state.record_run(
        "check",
        started,
        utc_now_iso(),
        "ok" if result.passed else "error",
        {"post_id": post_id, "passed": result.passed, "reasons": result.reasons},
    )
    print(f"check {post_id}: {'passed' if result.passed else 'failed'}")
    for reason in result.reasons:
        print(f"  - {reason}")
    if not result.passed:
        notify(
            cfg,
            "verification_failed",
            post_id,
            f"verification failed: {len(result.reasons)} reason(s)",
            level="warning",
        )
        state.record_run(
            "run",
            run_started,
            utc_now_iso(),
            "error",
            {"day": day.isoformat(), "post_id": post_id, "stage": "check"},
        )
        return 1

    started = utc_now_iso()
    out_dir = cfg.runs_dir / post_id
    try:
        plan = build_compose_plan(post, preview_path=str(out_dir / "preview.html"))
        cover_path = render_cover(post, out_dir / "media", cfg)
        preview_path = render_preview(post, out_dir, cfg)
        plan_path = out_dir / "compose_plan.json"
        plan_path.write_text(
            json.dumps(
                {
                    "post_id": plan.post_id,
                    "digest": plan.digest,
                    "blocks": plan.blocks,
                    "preview_path": plan.preview_path,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        state.save_compose_plan(post_id, plan.digest, plan_path)
    except ComposeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        state.record_run(
            "run",
            run_started,
            utc_now_iso(),
            "error",
            {"day": day.isoformat(), "post_id": post_id, "stage": "media", "error": str(exc)},
        )
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"error: media_failed:{type(exc).__name__}:{exc}", file=sys.stderr)
        state.record_run(
            "run",
            run_started,
            utc_now_iso(),
            "error",
            {
                "day": day.isoformat(),
                "post_id": post_id,
                "stage": "media",
                "error": f"{type(exc).__name__}:{exc}",
            },
        )
        return 1
    state.record_run(
        "media",
        started,
        utc_now_iso(),
        "ok",
        {"post_id": post_id, "cover": str(cover_path), "preview": str(preview_path)},
    )
    notify(
        cfg,
        "post_needs_review",
        post["title"],
        f"post {post_id} passed verification and awaits review (digest {info['digest'][:12]})",
    )
    state.record_run(
        "run",
        run_started,
        utc_now_iso(),
        "ok",
        {
            "day": day.isoformat(),
            "post_id": post_id,
            "digest": info["digest"],
            "cover": str(cover_path),
            "preview": str(preview_path),
        },
    )
    print(f"run: drafted {post_id} digest={info['digest']} (needs review)")
    return 0


def cmd_run(args) -> int:
    cfg = load_config()
    day = _parse_date(args.date) if args.date else _today_kst()
    with _make_state(cfg, dry_run=args.dry_run) as state:
        lock = nullcontext() if args.dry_run else RunLock(cfg.home / "run.lock")
        try:
            with lock:
                return _run_pipeline(cfg, state, day, args)
        except LockBusy as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1


def cmd_status(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        if args.post:
            draft = state.get_draft(args.post)
            if draft is None:
                print(f"error: draft_not_found:{args.post}", file=sys.stderr)
                return 1
            verification = state.get_verification(args.post)
            approval = state.get_approval(args.post)
            plan = state.get_compose_plan(args.post)
            attempt = state.latest_publish_attempt(args.post)
            outcome = state.get_outcome(args.post)
            print(f"post_id: {draft['post_id']}")
            print(f"status: {draft['status']}")
            print(f"digest: {draft['digest']}")
            print(f"title: {draft['title']}")
            print(f"path: {draft['path']}")
            if verification is None:
                print("verification: none")
            else:
                print(f"verification: {'passed' if verification['passed'] else 'failed'}")
            print(
                "approval: "
                + (f"{approval.status} {approval.digest[:12]}" if approval else "none")
            )
            print(f"compose_plan: {plan['path'] if plan else 'none'}")
            print(
                "latest_attempt: "
                + (f"{attempt['status']} {attempt['attempt_id']}" if attempt else "none")
            )
            print(f"outcome: {outcome['status'] if outcome else 'none'}")
            return 0
        drafts = state.list_drafts()
    print(f"drafts: {len(drafts)}")
    for draft in drafts:
        print(f"{draft['post_id']}\t{draft['status']}\t{draft['digest'][:12]}\t{draft['title']}")
    return 0


def cmd_stats(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        data = stats(state)
    for key, value in data.items():
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False, sort_keys=True)
        print(f"{key}: {value}")
    return 0


def cmd_schedule_print(args) -> int:
    cfg = load_config()
    text = render_schedule(cfg, args.format)
    sys.stdout.write(text if text.endswith("\n") else text + "\n")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="naver-blog", description="Naver Blog automation kit")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the state home layout and example config").set_defaults(
        func=cmd_init
    )
    sub.add_parser("doctor", help="check config, env, state and CDP endpoint").set_defaults(
        func=cmd_doctor
    )

    sources = sub.add_parser("sources", help="source registry commands")
    sources_sub = sources.add_subparsers(dest="sources_command", required=True)
    sources_sub.add_parser("list").set_defaults(func=cmd_sources_list)

    collect_parser = sub.add_parser("collect", help="fetch configured sources into state")
    collect_parser.add_argument("--dry-run", action="store_true")
    collect_parser.add_argument("--since", default=None)
    collect_parser.set_defaults(func=cmd_collect)

    rank_parser = sub.add_parser("rank", help="score collected items into topics")
    rank_parser.add_argument("--date", action="append", default=None)
    rank_parser.add_argument("--dry-run", action="store_true")
    rank_parser.set_defaults(func=cmd_rank)

    draft_parser = sub.add_parser("draft", help="generate a draft for an eligible topic")
    draft_parser.add_argument("--date", default=None)
    draft_parser.add_argument("--topic", default=None)
    draft_parser.add_argument("--force", action="store_true")
    draft_parser.add_argument("--dry-run", action="store_true")
    draft_parser.set_defaults(func=cmd_draft)

    check_parser = sub.add_parser("check", help="verify a draft")
    check_parser.add_argument("post_id")
    check_parser.set_defaults(func=cmd_check)

    preview_parser = sub.add_parser("preview", help="render preview/compose plan for a draft")
    preview_parser.add_argument("post_id")
    preview_parser.set_defaults(func=cmd_preview)

    review = sub.add_parser("review", help="human review commands")
    review_sub = review.add_subparsers(dest="review_command", required=True)
    review_sub.add_parser("list").set_defaults(func=cmd_review_list)
    review_show = review_sub.add_parser("show")
    review_show.add_argument("post_id")
    review_show.set_defaults(func=cmd_review_show)

    approve_parser = sub.add_parser("approve", help="approve a draft digest")
    approve_parser.add_argument("post_id")
    approve_parser.add_argument("--digest", required=True)
    approve_parser.add_argument("--note", default="")
    approve_parser.set_defaults(func=cmd_approve)

    reject_parser = sub.add_parser("reject", help="reject a draft")
    reject_parser.add_argument("post_id")
    reject_parser.add_argument("--note", default="")
    reject_parser.set_defaults(func=cmd_reject)

    publish_parser = sub.add_parser("publish", help="publish an approved draft")
    publish_parser.add_argument("post_id")
    publish_group = publish_parser.add_mutually_exclusive_group()
    publish_group.add_argument("--dry-run", action="store_true")
    publish_group.add_argument("--rehearse", action="store_true")
    publish_parser.set_defaults(func=cmd_publish)

    verify_parser = sub.add_parser("verify", help="verify a published post outcome")
    verify_parser.add_argument("post_id")
    verify_parser.set_defaults(func=cmd_verify)

    run_parser = sub.add_parser("run", help="run the collect-to-review pipeline")
    run_parser.add_argument("--dry-run", action="store_true")
    run_parser.add_argument("--force", action="store_true")
    run_parser.add_argument("--date", default=None)
    run_parser.set_defaults(func=cmd_run)

    status_parser = sub.add_parser("status", help="show draft and publish status")
    status_parser.add_argument("--post", default=None)
    status_parser.set_defaults(func=cmd_status)

    sub.add_parser("stats", help="show state counts").set_defaults(func=cmd_stats)

    schedule = sub.add_parser("schedule", help="schedule templates")
    schedule_sub = schedule.add_subparsers(dest="schedule_command", required=True)
    schedule_print = schedule_sub.add_parser("print")
    schedule_print.add_argument("--format", choices=["launchd", "cron"], default="launchd")
    schedule_print.set_defaults(func=cmd_schedule_print)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except (CLIError, ConfigError, SourceError, ComposeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
