from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from contextlib import nullcontext
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx

from . import __version__
from .browser import SELECTORS as BROWSER_SELECTORS
from .collectors import CollectResult, SourceError, collect, load_sources
from .comments import (
    CommentError,
    approve_reply,
    blocking_comment_reason,
    check_comment_caps,
    collect_comments,
    comment_stats,
    draft_replies,
    import_comments,
    reject_reply,
    require_approved_reply,
    run_comment_post,
    verify_reply,
)
from .compose import ComposeError, build_compose_plan, compose, preview_html
from .config import Config, ConfigError, default_home, init_home, load_config
from .content import ContentError, generate_post, load_knowledge
from .engagement import (
    EngagementError,
    import_candidates,
    list_candidates,
    make_plan,
    record_action,
    vet_candidate,
)
from .exposure import ExposureError, run_checks
from .gate import (
    DigestMismatch,
    NotApproved,
    approve,
    post_digest,
    record_verification,
    reject,
    require_approved,
)
from .growth import (
    GrowthError,
    build_snapshot,
    import_metrics,
    render_report,
    save_snapshot,
)
from .llm import LLMError
from .media import render_cover, render_preview
from .models import PublishAttempt, Source, Topic, utc_now_iso
from .notify import notify
from .ops import doctor, format_selfcheck, login_check, selfcheck, stats
from .persona import (
    PersonaError,
    extract_from_files,
    get_active_persona,
    list_personas,
    load_persona,
    save_persona,
    set_active_persona,
)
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
    persona=None,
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
        post = generate_post(prompt_topic, cfg, knowledge, persona=persona)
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


def cmd_selfcheck(args) -> int:
    cfg = load_config()
    report = selfcheck(
        cfg,
        SimpleNamespace(path=cfg.state_path),
        live=bool(getattr(args, "live", False)),
    )
    if getattr(args, "json", False):
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(format_selfcheck(report))
    return 0 if report["ok"] else 1


def cmd_login_check(args) -> int:
    cfg = load_config()
    result = login_check(cfg)
    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["ok"] else 1
    state = result.get("state")
    if state == "logged_in":
        print(f"logged_in {result.get('blog_id') or ''}")
    elif state == "needs_login":
        print(f"needs_login {result.get('blog_id') or ''}")
    else:
        print(f"error: {result.get('detail') or 'error'}")
    return 0 if result["ok"] else 1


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
        persona = None
        if getattr(args, "persona", None):
            persona = load_persona(state, args.persona)
            if persona is None:
                print(f"error: persona_not_found:{args.persona}", file=sys.stderr)
                return 1
        else:
            persona = get_active_persona(state, cfg)
        try:
            info = _save_generated_post(cfg, state, day, candidate, post_id, persona=persona)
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

            record = publish_mod.run_publish(
                cfg,
                post,
                approval,
                mode=mode,
                allow_restore_cancel=bool(getattr(args, "allow_restore_cancel", False)),
            )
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
        persona = get_active_persona(state, cfg)
        info = _save_generated_post(cfg, state, day, candidate, post_id, persona=persona)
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



# persona and comments commands


def cmd_persona_extract(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        try:
            profile = extract_from_files(
                args.from_files,
                name=args.name,
                identity_terms=args.identity_term or (),
                llm=True if args.llm else None,
                cfg=cfg,
            )
        except PersonaError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        save_persona(state, profile)
        path = cfg.persona_dir / f"{profile.name}.json"
    print(
        f"persona {profile.name}: samples={profile.sample_count} tone={profile.tone} "
        f"habits={','.join(profile.structure_habits) or 'none'}"
    )
    print(f"saved {path}")
    return 0


def _active_persona_name(cfg: Config, state: State) -> str | None:
    name = state.get_setting("active_persona")
    if not name and cfg.persona.active:
        name = cfg.persona.active
    return str(name) if name else None


def cmd_persona_show(args) -> int:
    cfg = load_config()
    with _make_state(cfg, dry_run=False) as state:
        name = args.name or _active_persona_name(cfg, state)
        if not name:
            print("error: no_persona_selected", file=sys.stderr)
            return 1
        profile = load_persona(state, name)
        if profile is None:
            print(f"error: persona_not_found:{name}", file=sys.stderr)
            return 1
        print(json.dumps(profile.model_dump(), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def cmd_persona_list(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        profiles = list_personas(state)
        active = _active_persona_name(cfg, state)
    if not profiles:
        print("(no personas)")
        return 0
    for profile in profiles:
        marker = "*" if profile.name == active else " "
        print(
            f"{marker} {profile.name}\ttone={profile.tone}\tsamples={profile.sample_count}"
            f"\tcreated_at={profile.created_at}"
        )
    return 0


def cmd_persona_use(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        if load_persona(state, args.name) is None:
            print(f"error: persona_not_found:{args.name}", file=sys.stderr)
            return 1
        set_active_persona(state, args.name)
    print(f"active persona: {args.name}")
    return 0


def cmd_comments_import(args) -> int:
    cfg = load_config()
    try:
        data = json.loads(Path(args.file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"error: comment_file_invalid:{exc}", file=sys.stderr)
        return 1
    if isinstance(data, dict) and "comments" in data:
        data = data["comments"]
    if not isinstance(data, list):
        print("error: comment_file_not_list", file=sys.stderr)
        return 1
    with _make_state(cfg) as state:
        try:
            result = import_comments(state, data, cfg=cfg)
        except CommentError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    print(
        f"comments import: imported={result['imported']} "
        f"duplicates={result['duplicates']} skipped={len(result['skipped'])}"
    )
    if result["skipped"]:
        print("skipped: " + ",".join(result["skipped"]))
    return 0


def cmd_comments_collect(args) -> int:
    cfg = load_config()
    if args.dry_run:
        selectors = ",".join(
            BROWSER_SELECTORS[key]
            for key in ("comment_item", "comment_author", "comment_text")
        )
        print(f"comments collect dry-run: post_url={args.post_url} selectors={selectors}")
        print("no browser opened; no changes made")
        return 0
    from . import browser as browser_mod

    try:
        work = browser_mod.attach(cfg.cdp_endpoint)
    except Exception as exc:  # noqa: BLE001
        print(f"error: comment_browser_failed:{type(exc).__name__}:{exc}", file=sys.stderr)
        return 1
    try:
        page = work.page
        page.goto(args.post_url, wait_until="domcontentloaded")
        items = collect_comments(page, args.post_url)
    finally:
        work.close()
    with _make_state(cfg) as state:
        try:
            result = import_comments(state, items, cfg=cfg)
        except CommentError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    print(
        f"comments collect: collected={len(items)} imported={result['imported']} "
        f"duplicates={result['duplicates']} skipped={len(result['skipped'])}"
    )
    return 0


def cmd_comments_list(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        comments = state.list_comments(args.status)
    if not comments:
        print("(no comments)")
        return 0
    for comment in comments:
        text = " ".join(str(comment["text"]).split())[:80]
        print(
            f"{comment['comment_id']}\t{comment['status']}\t{comment['topic_class']}\t"
            f"{comment['post_url']}\t{comment.get('author') or ''}\t{text}"
        )
    return 0


def cmd_comments_show(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        reply = state.get_comment_reply_detail(args.reply_id)
    if reply is None:
        print(f"error: reply_not_found:{args.reply_id}", file=sys.stderr)
        return 1
    print(f"reply_id: {reply['reply_id']}")
    print(f"comment_id: {reply['comment_id']}")
    print(f"status: {reply['status']}")
    print(f"digest: {reply['digest']}")
    print(f"post_url: {reply.get('post_url') or ''}")
    print(f"note: {reply.get('note') or ''}")
    print(f"created_at: {reply['created_at']}")
    print(f"decided_at: {reply.get('decided_at') or ''}")
    print("--- reply text ---")
    print(reply["text"])
    if reply.get("comment_text"):
        print("--- comment ---")
        print(reply["comment_text"])
    return 0


def cmd_comments_draft(args) -> int:
    cfg = load_config()
    dry_run = bool(args.dry_run)
    with _make_state(cfg, dry_run=dry_run) as state:
        ids = [args.comment_id] if args.comment_id else None
        if dry_run:
            if ids:
                all_comments = state.list_comments()
                selected = []
                for comment_id in ids:
                    matches = [
                        comment
                        for comment in all_comments
                        if comment["comment_id"] == comment_id
                    ]
                    if not matches:
                        print(f"error: comment_not_found:{comment_id}", file=sys.stderr)
                        return 1
                    selected.extend(matches)
                explicit_ids = True
            else:
                selected = [
                    comment
                    for comment in state.list_comments()
                    if comment.get("status") == "new"
                    and comment.get("topic_class") != "spam"
                ]
                explicit_ids = False
            pending = len(state.list_comment_replies(status="pending"))
            if pending >= cfg.comments.max_pending:
                print(
                    f"error: comment_backlog_cap_reached:{pending}/{cfg.comments.max_pending}",
                    file=sys.stderr,
                )
                return 1
            count = 0
            for comment in selected:
                if comment.get("topic_class") == "spam" or comment.get("status") == "skipped":
                    continue
                blocked = blocking_comment_reason(
                    state, str(comment["post_url"]), str(comment["comment_id"])
                )
                if blocked:
                    if explicit_ids:
                        print(f"error: {blocked}:{comment['comment_id']}", file=sys.stderr)
                        return 1
                    continue
                count += 1
                print(
                    f"would draft comment={comment['comment_id']} post_url={comment['post_url']} "
                    f"topic_class={comment['topic_class']}"
                )
            print(f"comments draft dry-run: would_draft={count} no changes made")
            return 0
        try:
            results = draft_replies(state, cfg, ids)
        except (CommentError, LLMError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if not results:
            print("no_new_comments")
            return 0
        for item in results:
            print(f"drafted {item['reply_id']} comment={item['comment_id']} digest={item['digest']}")
        return 0


def cmd_comments_approve(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        try:
            reply = approve_reply(state, args.reply_id, args.digest)
        except CommentError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    print(f"approved {reply['reply_id']} digest={reply['digest']}")
    return 0


def cmd_comments_reject(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        try:
            reply = reject_reply(state, args.reply_id, args.note or "")
        except CommentError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    print(f"rejected {reply['reply_id']} digest={reply['digest']}")
    return 0


def cmd_comments_post(args) -> int:
    cfg = load_config()
    dry_run = bool(args.dry_run)
    with _make_state(cfg, dry_run=dry_run) as state:
        try:
            if dry_run:
                reply = require_approved_reply(state, args.reply_id)
                check_comment_caps(state, cfg)
                print(
                    f"comments post dry-run {reply['reply_id']}: status={reply['status']} "
                    f"digest={reply['digest']} chars={len(reply['text'])} "
                    f"target={reply.get('post_url') or ''}"
                )
                print("no changes made")
                return 0
            if args.rehearse:
                reply = state.get_comment_reply_detail(args.reply_id)
                if reply is None:
                    raise CommentError("reply_not_found", args.reply_id)
                approval = reply if reply.get("status") == "approved" else None
                mode = "rehearse"
            else:
                reply = require_approved_reply(state, args.reply_id)
                approval = reply
                mode = "post"
            record = run_comment_post(cfg, state, reply, approval, mode=mode)
        except CommentError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        except Exception as exc:  # noqa: BLE001
            print(f"error: comment_post_failed:{type(exc).__name__}:{exc}", file=sys.stderr)
            return 1
    print(
        f"comments {mode} {record['reply_id']}: status={record['status']} "
        f"attempt={record['attempt_id']}"
    )
    if record.get("target_url"):
        print(f"receipt {record['target_url']}")
    if record.get("error"):
        print(f"error: {record['error']}", file=sys.stderr)
    if record["status"] not in ("posted", "rehearsed"):
        return 1
    return 0


def cmd_comments_verify(args) -> int:
    cfg = load_config()
    from . import browser as browser_mod

    with _make_state(cfg) as state:
        reply = state.get_comment_reply_detail(args.reply_id)
        if reply is None:
            print(f"error: reply_not_found:{args.reply_id}", file=sys.stderr)
            return 1
        attempt = state.latest_comment_attempt(args.reply_id)
        if attempt is None:
            print(f"error: no_comment_attempt:{args.reply_id}", file=sys.stderr)
            return 1
        work = None
        try:
            if browser_mod.is_loopback_endpoint(cfg.cdp_endpoint):
                try:
                    work = browser_mod.attach(cfg.cdp_endpoint)
                except Exception:  # noqa: BLE001
                    work = None
            driver = work.page if work is not None else None
            outcome = verify_reply(
                driver,
                str(reply.get("post_url") or ""),
                reply,
                posted_comment_id=attempt.get("posted_comment_id"),
                receipts_dir=cfg.receipts_dir / "comments" / args.reply_id,
            )
        finally:
            if work is not None:
                work.close()
    print(f"comments verify {outcome.reply_id}: {outcome.status}")
    if outcome.receipt_path:
        print(f"receipt {outcome.receipt_path}")
    return 0 if outcome.status == "verified" else 1


def cmd_comments_stats(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        data = comment_stats(state)
    for key, value in data.items():
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False, sort_keys=True)
        print(f"{key}: {value}")
    return 0

def cmd_exposure_check(args) -> int:
    cfg = load_config()
    queries = list(args.query or [])
    dry_run = bool(args.dry_run)
    with _make_state(cfg, dry_run=dry_run) as state:
        try:
            checks = run_checks(
                cfg,
                state,
                queries,
                target_url=args.url,
                post_id=args.post_id,
                top_n=args.top_n,
                dry_run=dry_run,
            )
        except ExposureError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        except httpx.HTTPError as exc:
            print(f"error: exposure_fetch_failed:{type(exc).__name__}", file=sys.stderr)
            return 1
        if not dry_run:
            for check in checks:
                rank = "not_found" if check.rank is None else str(check.rank)
                print(
                    f"exposure query={check.query!r} rank={rank} "
                    f"top_n={check.top_n} target={check.target_url}"
                )
    return 0


def cmd_growth_import(args) -> int:
    cfg = load_config()
    try:
        data = json.loads(Path(args.file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"error: growth_file_invalid:{exc}", file=sys.stderr)
        return 1
    if isinstance(data, dict) and "metrics" in data:
        data = data["metrics"]
    if not isinstance(data, list):
        print("error: growth_file_not_list", file=sys.stderr)
        return 1
    with _make_state(cfg) as state:
        try:
            count = import_metrics(state, data)
        except GrowthError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    print(f"growth import: count={count}")
    return 0


def cmd_growth_snapshot(args) -> int:
    cfg = load_config()
    days = args.days if args.days is not None else cfg.growth.default_days
    with _make_state(cfg) as state:
        try:
            snapshot = build_snapshot(state, day=args.day, days=days)
            save_snapshot(state, snapshot)
        except GrowthError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    print(
        f"growth snapshot saved: day={snapshot['day']} "
        f"window_days={snapshot['window_days']}"
    )
    return 0


def cmd_growth_report(args) -> int:
    cfg = load_config()
    days = args.days if args.days is not None else cfg.growth.default_days
    fmt = "markdown" if args.format in (None, "md", "markdown") else args.format
    try:
        with _make_state(cfg, dry_run=True) as state:
            snapshot = build_snapshot(state, days=days)
        text = render_report(snapshot, fmt)
    except GrowthError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    output = text if text.endswith("\n") else text + "\n"
    if args.out:
        out_path = Path(args.out)
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(output, encoding="utf-8")
        except OSError as exc:
            print(f"error: growth_output_failed:{exc}", file=sys.stderr)
            return 1
        print(out_path)
    else:
        sys.stdout.write(output)
    return 0


def cmd_engagement_import(args) -> int:
    cfg = load_config()
    try:
        data = json.loads(Path(args.file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"error: engagement_file_invalid:{exc}", file=sys.stderr)
        return 1
    if isinstance(data, dict) and "candidates" in data:
        data = data["candidates"]
    if not isinstance(data, list):
        print("error: engagement_file_not_list", file=sys.stderr)
        return 1
    with _make_state(cfg) as state:
        try:
            count = import_candidates(state, data, own_blog_id=cfg.blog_id)
        except EngagementError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    print(f"engagement import: count={count}")
    return 0


def cmd_engagement_vet(args) -> int:
    cfg = load_config()
    today = _today_kst()
    with _make_state(cfg) as state:
        checked = 0
        dropped = 0
        for candidate in state.list_engagement_candidates():
            if candidate["status"] != "pool":
                continue
            checked += 1
            status, reason = vet_candidate(candidate, own_blog_id=cfg.blog_id, today=today)
            if status == "dropped":
                dropped += 1
            if status != candidate["status"] or reason != (candidate.get("reason") or ""):
                state.set_engagement_candidate_status(candidate["blog_id"], status, reason)
    print(f"engagement vet: checked={checked} dropped={dropped}")
    return 0


def cmd_engagement_plan(args) -> int:
    cfg = load_config()
    day = _parse_date(args.date) if args.date else _today_kst()
    with _make_state(cfg) as state:
        try:
            result = make_plan(
                state,
                day.isoformat(),
                limit=args.limit,
                cooldown_days=None,
                own_blog_id=cfg.blog_id,
                force=bool(args.force),
                cfg=cfg,
            )
        except EngagementError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    actions = result["actions"]
    print(
        f"engagement plan {result['day']}: actions={len(actions)} "
        f"skipped_dropped={result['skipped_dropped']} "
        f"remaining_pool={result['remaining_pool']}"
    )
    for action in actions:
        print(
            f"{action['blog_id']}\t{action['kind']}\t{action['status']}\t"
            f"{action.get('reason') or ''}\t{action.get('name') or ''}"
        )
    return 0


def cmd_engagement_record(args) -> int:
    cfg = load_config()
    day = _parse_date(args.date)
    with _make_state(cfg) as state:
        try:
            action = record_action(
                state, args.blog_id, day.isoformat(), args.status, args.note or ""
            )
        except EngagementError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    print(f"engagement record {action['blog_id']} day={action['day']} status={action['status']}")
    return 0


def cmd_engagement_list(args) -> int:
    cfg = load_config()
    with _make_state(cfg) as state:
        if args.status in ("planned", "done", "skipped"):
            actions = [
                action
                for action in state.list_engagement_actions()
                if action["status"] == args.status
            ]
            if not actions:
                print("(no engagement actions)")
                return 0
            for action in actions:
                print(
                    f"{action['blog_id']}\t{action['day']}\t{action['kind']}\t"
                    f"{action['status']}\t{action.get('reason') or ''}"
                )
            return 0
        candidates = list_candidates(state, args.status)
    if not candidates:
        print("(no engagement candidates)")
        return 0
    for candidate in candidates:
        print(
            f"{candidate['blog_id']}\t{candidate['status']}\t{candidate['url']}\t"
            f"{candidate.get('name') or ''}\t{candidate.get('reason') or ''}\t"
            f"commented_on_us={candidate['commented_on_us']}"
        )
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
    selfcheck_parser = sub.add_parser("selfcheck", help="hermetic capability self-check")
    selfcheck_parser.add_argument(
        "--live",
        action="store_true",
        help="read-only config, state and CDP diagnostics",
    )
    selfcheck_parser.add_argument("--json", action="store_true")
    selfcheck_parser.set_defaults(func=cmd_selfcheck)
    login_check_parser = sub.add_parser(
        "login-check", help="read-only login and target check; never types credentials"
    )
    login_check_parser.add_argument("--json", action="store_true")
    login_check_parser.set_defaults(func=cmd_login_check)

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
    draft_parser.add_argument("--persona", default=None)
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
    publish_parser.add_argument(
        "--allow-restore-cancel",
        action="store_true",
        help=(
            "explicitly cancel a leftover auto-save draft-restore prompt "
            "(discards that draft); default refuses restore_prompt_present"
        ),
    )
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

    persona_parser = sub.add_parser("persona", help="persona extraction and selection")
    persona_sub = persona_parser.add_subparsers(dest="persona_command", required=True)
    persona_extract = persona_sub.add_parser("extract", help="extract a persona profile")
    persona_extract.add_argument("--name", required=True)
    persona_extract.add_argument(
        "--from", dest="from_files", action="extend", nargs="+", required=True
    )
    persona_extract.add_argument("--identity-term", action="append", default=[])
    persona_extract.add_argument("--llm", action="store_true")
    persona_extract.set_defaults(func=cmd_persona_extract)
    persona_show = persona_sub.add_parser("show", help="show a persona profile")
    persona_show.add_argument("name", nargs="?", default=None)
    persona_show.set_defaults(func=cmd_persona_show)
    persona_sub.add_parser("list", help="list persona profiles").set_defaults(
        func=cmd_persona_list
    )
    persona_use = persona_sub.add_parser("use", help="set the active persona")
    persona_use.add_argument("name")
    persona_use.set_defaults(func=cmd_persona_use)

    comments_parser = sub.add_parser("comments", help="comment triage, replies and posting")
    comments_sub = comments_parser.add_subparsers(dest="comments_command", required=True)
    comments_import = comments_sub.add_parser("import", help="import comments from JSON")
    comments_import.add_argument("file")
    comments_import.set_defaults(func=cmd_comments_import)
    comments_collect = comments_sub.add_parser("collect", help="read rendered comments")
    comments_collect.add_argument("--post-url", required=True)
    comments_collect.add_argument("--dry-run", action="store_true")
    comments_collect.set_defaults(func=cmd_comments_collect)
    comments_list = comments_sub.add_parser("list", help="list imported comments")
    comments_list.add_argument("--status", default=None)
    comments_list.set_defaults(func=cmd_comments_list)
    comments_show = comments_sub.add_parser("show", help="show a reply draft")
    comments_show.add_argument("reply_id")
    comments_show.set_defaults(func=cmd_comments_show)
    comments_draft = comments_sub.add_parser("draft", help="draft replies for new comments")
    comments_draft.add_argument("--comment-id", default=None)
    comments_draft.add_argument("--all", action="store_true")
    comments_draft.add_argument("--dry-run", action="store_true")
    comments_draft.set_defaults(func=cmd_comments_draft)
    comments_approve = comments_sub.add_parser("approve", help="approve a reply digest")
    comments_approve.add_argument("reply_id")
    comments_approve.add_argument("--digest", required=True)
    comments_approve.set_defaults(func=cmd_comments_approve)
    comments_reject = comments_sub.add_parser("reject", help="reject a reply draft")
    comments_reject.add_argument("reply_id")
    comments_reject.add_argument("--note", default="")
    comments_reject.set_defaults(func=cmd_comments_reject)
    comments_post = comments_sub.add_parser("post", help="post an approved reply")
    comments_post.add_argument("reply_id")
    comments_post_group = comments_post.add_mutually_exclusive_group()
    comments_post_group.add_argument("--dry-run", action="store_true")
    comments_post_group.add_argument("--rehearse", action="store_true")
    comments_post.set_defaults(func=cmd_comments_post)
    comments_verify = comments_sub.add_parser("verify", help="verify a posted reply")
    comments_verify.add_argument("reply_id")
    comments_verify.set_defaults(func=cmd_comments_verify)
    comments_sub.add_parser("stats", help="comment state counts").set_defaults(
        func=cmd_comments_stats
    )

    exposure_parser = sub.add_parser("exposure", help="Naver blog search exposure checks")
    exposure_sub = exposure_parser.add_subparsers(dest="exposure_command", required=True)
    exposure_check = exposure_sub.add_parser("check", help="check search rank for queries")
    exposure_check.add_argument("--query", action="append", default=[])
    exposure_target = exposure_check.add_mutually_exclusive_group()
    exposure_target.add_argument("--url", default=None)
    exposure_target.add_argument("--post-id", default=None)
    exposure_check.add_argument("--top-n", type=int, default=None)
    exposure_check.add_argument("--dry-run", action="store_true")
    exposure_check.set_defaults(func=cmd_exposure_check)

    growth_parser = sub.add_parser("growth", help="import metrics and render growth reports")
    growth_sub = growth_parser.add_subparsers(dest="growth_command", required=True)
    growth_import = growth_sub.add_parser("import", help="import metrics JSON")
    growth_import.add_argument("file")
    growth_import.set_defaults(func=cmd_growth_import)
    growth_snapshot = growth_sub.add_parser("snapshot", help="build and save a snapshot")
    growth_snapshot.add_argument("--day", default=None)
    growth_snapshot.add_argument("--days", type=int, default=None)
    growth_snapshot.set_defaults(func=cmd_growth_snapshot)
    growth_report = growth_sub.add_parser("report", help="render a growth report")
    growth_report.add_argument("--days", type=int, default=None)
    growth_report.add_argument(
        "--format", choices=["md", "markdown", "html", "json"], default="markdown"
    )
    growth_report.add_argument("--out", default=None)
    growth_report.set_defaults(func=cmd_growth_report)

    engagement_parser = sub.add_parser(
        "engagement", help="neighbor/comment-habit candidate planning"
    )
    engagement_sub = engagement_parser.add_subparsers(dest="engagement_command", required=True)
    engagement_import = engagement_sub.add_parser("import", help="import candidates JSON")
    engagement_import.add_argument("file")
    engagement_import.set_defaults(func=cmd_engagement_import)
    engagement_sub.add_parser("vet", help="re-vet pool candidates").set_defaults(
        func=cmd_engagement_vet
    )
    engagement_plan = engagement_sub.add_parser("plan", help="make a daily engagement plan")
    engagement_plan.add_argument("--date", default=None)
    engagement_plan.add_argument("--limit", type=int, default=None)
    engagement_plan.add_argument("--force", action="store_true")
    engagement_plan.set_defaults(func=cmd_engagement_plan)
    engagement_record = engagement_sub.add_parser("record", help="record a done/skipped action")
    engagement_record.add_argument("blog_id")
    engagement_record.add_argument("--date", required=True)
    engagement_record.add_argument("--status", choices=["done", "skipped"], required=True)
    engagement_record.add_argument("--note", default="")
    engagement_record.set_defaults(func=cmd_engagement_record)
    engagement_list = engagement_sub.add_parser("list", help="list candidates or actions")
    engagement_list.add_argument(
        "--status",
        choices=["pool", "dropped", "planned", "done", "skipped"],
        default=None,
    )
    engagement_list.set_defaults(func=cmd_engagement_list)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except (
        CLIError,
        ConfigError,
        SourceError,
        ComposeError,
        CommentError,
        PersonaError,
        ExposureError,
        GrowthError,
        EngagementError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
