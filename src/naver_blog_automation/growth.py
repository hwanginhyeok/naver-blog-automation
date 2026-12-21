from __future__ import annotations

import html as html_lib
import json
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .models import utc_now_iso

KST = ZoneInfo("Asia/Seoul")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
METRIC_INT_FIELDS = ("views", "likes", "comments")


class GrowthError(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


def _validate_date_value(value: Any, field: str, index: int) -> str:
    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        raise GrowthError("invalid_metric_row", f"row[{index}].{field} must be YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError:
        raise GrowthError("invalid_metric_row", f"row[{index}].{field} is not a valid date") from None
    return value


def _optional_str(row: dict, field: str, index: int) -> str | None:
    value = row.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise GrowthError("invalid_metric_row", f"row[{index}].{field} must be a string or null")
    return value


def _optional_int(row: dict, field: str, index: int) -> int | None:
    value = row.get(field)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise GrowthError(
            "invalid_metric_row", f"row[{index}].{field} must be a non-negative int or null"
        )
    return value


def import_metrics(state: Any, rows: list[dict]) -> int:
    if not isinstance(rows, list):
        raise GrowthError("invalid_metrics", "rows must be a list")
    normalized: list[dict] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise GrowthError("invalid_metric_row", f"row[{index}] must be an object")
        date_value = _validate_date_value(row.get("date"), "date", index)
        url = row.get("url")
        if not isinstance(url, str) or not url.strip():
            raise GrowthError(
                "invalid_metric_row", f"row[{index}].url must be a non-empty string"
            )
        normalized.append(
            {
                "date": date_value,
                "url": url.strip(),
                "post_id": _optional_str(row, "post_id", index),
                "title": _optional_str(row, "title", index),
                "views": _optional_int(row, "views", index),
                "likes": _optional_int(row, "likes", index),
                "comments": _optional_int(row, "comments", index),
            }
        )
    return state.upsert_growth_metrics(normalized)


def _normalize_day(day: Any) -> date:
    if day is None:
        return datetime.now(KST).date()
    if isinstance(day, datetime):
        if day.tzinfo is None:
            return day.date()
        return day.astimezone(KST).date()
    if isinstance(day, date):
        return day
    if isinstance(day, str) and DATE_RE.fullmatch(day):
        try:
            return date.fromisoformat(day)
        except ValueError:
            pass
    raise GrowthError("invalid_day", str(day))


def _as_kst_date(value: Any) -> date | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if DATE_RE.fullmatch(text):
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(KST).date()


def _count_statuses(
    state: Any,
    sql: str,
    stamp_field: str,
    keys: tuple[str, ...],
    start_date: date,
    end_date: date,
    windowed: bool,
) -> dict[str, int]:
    counts = {key: 0 for key in keys}
    for row in state.query(sql):
        if windowed:
            stamp = _as_kst_date(row.get(stamp_field))
            if stamp is None or stamp < start_date or stamp > end_date:
                continue
        status = row["status"]
        counts[status] = counts.get(status, 0) + 1
    return {key: counts[key] for key in sorted(counts)}


def build_snapshot(state: Any, *, day: Any = None, days: int = 30) -> dict:
    if isinstance(days, bool) or not isinstance(days, int) or days <= 0:
        raise GrowthError("invalid_days", str(days))
    day_date = _normalize_day(day)
    start_date = day_date - timedelta(days=days - 1)

    drafts = state.list_drafts()
    draft_status: dict[str, int] = {}
    for draft in drafts:
        draft_status[draft["status"]] = draft_status.get(draft["status"], 0) + 1

    publish_attempts = _count_statuses(
        state,
        "SELECT status, started_at FROM publish_attempts",
        "started_at",
        ("published", "unknown", "failed", "started"),
        start_date,
        day_date,
        True,
    )
    outcomes = _count_statuses(
        state,
        "SELECT status, checked_at FROM outcomes",
        "checked_at",
        ("verified", "mismatch", "unverified"),
        start_date,
        day_date,
        True,
    )
    comment_replies = _count_statuses(
        state,
        "SELECT status FROM comment_replies",
        "",
        ("pending", "approved", "rejected"),
        start_date,
        day_date,
        False,
    )
    comment_attempts = _count_statuses(
        state,
        "SELECT status, started_at FROM comment_attempts",
        "started_at",
        ("posted", "unknown", "failed"),
        start_date,
        day_date,
        True,
    )

    exposure_rows = [
        row
        for row in state.list_exposure_checks()
        if (stamp := _as_kst_date(row.get("checked_at"))) is not None
        and start_date <= stamp <= day_date
    ]
    hits = [row for row in exposure_rows if row.get("found_rank") is not None]
    ranks = [int(row["found_rank"]) for row in hits]
    exposure_summary = {
        "count": len(exposure_rows),
        "hits": len(hits),
        "best_rank": min(ranks) if ranks else None,
        "hit_rate": round(len(hits) / len(exposure_rows), 4) if exposure_rows else 0.0,
    }

    metric_rows = [
        row
        for row in state.list_growth_metrics()
        if (stamp := _as_kst_date(row.get("date"))) is not None
        and start_date <= stamp <= day_date
    ]
    metric_sums = {
        field: sum(int(row[field]) for row in metric_rows if row.get(field) is not None)
        for field in METRIC_INT_FIELDS
    }
    top_map: dict[str, dict] = {}
    for row in metric_rows:
        entry = top_map.setdefault(
            row["url"],
            {
                "url": row["url"],
                "post_id": None,
                "title": None,
                "views": 0,
                "likes": 0,
                "comments": 0,
            },
        )
        if row.get("post_id") is not None:
            entry["post_id"] = row["post_id"]
        if row.get("title") is not None:
            entry["title"] = row["title"]
        for field in METRIC_INT_FIELDS:
            if row.get(field) is not None:
                entry[field] += int(row[field])
    top_posts = sorted(top_map.values(), key=lambda item: (-item["views"], item["url"]))

    return {
        "day": day_date.isoformat(),
        "window_days": days,
        "generated_at": utc_now_iso(),
        "drafts": {"total": len(drafts), "by_status": dict(sorted(draft_status.items()))},
        "publish_attempts": publish_attempts,
        "outcomes": outcomes,
        "comment_replies": comment_replies,
        "comment_attempts": comment_attempts,
        "exposure_checks": exposure_summary,
        "growth_metrics": metric_sums,
        "top_posts": top_posts,
    }


def save_snapshot(state: Any, snapshot: dict) -> None:
    day = snapshot.get("day") if isinstance(snapshot, dict) else None
    if not isinstance(day, str) or not DATE_RE.fullmatch(day):
        raise GrowthError("invalid_snapshot", "snapshot.day must be YYYY-MM-DD")
    state.save_growth_snapshot(day, snapshot)


def _status_items(mapping: Any) -> list[tuple[str, int]]:
    if not isinstance(mapping, dict):
        return []
    return [(str(key), int(value or 0)) for key, value in sorted(mapping.items())]


def _md_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return " ".join(text.split()).replace("|", "\\|")


def _md_status_table(heading: str, mapping: Any) -> list[str]:
    lines = [f"### {heading}", "", "| 상태 | 건수 |", "|---|---:|"]
    items = _status_items(mapping)
    if not items:
        lines.append("| (없음) | 0 |")
    for key, count in items:
        lines.append(f"| {_md_cell(key)} | {count} |")
    lines.append("")
    return lines


def _kpi_items(snapshot: dict) -> list[tuple[str, str]]:
    day = str(snapshot.get("day", ""))
    window_days = int(snapshot.get("window_days") or 0)
    generated_at = str(snapshot.get("generated_at", ""))
    drafts = snapshot.get("drafts") or {}
    publish_attempts = snapshot.get("publish_attempts") or {}
    outcomes = snapshot.get("outcomes") or {}
    comment_replies = snapshot.get("comment_replies") or {}
    comment_attempts = snapshot.get("comment_attempts") or {}
    exposure = snapshot.get("exposure_checks") or {}
    metrics = snapshot.get("growth_metrics") or {}
    draft_total = int(drafts.get("total") or 0) if isinstance(drafts, dict) else 0
    hit_rate = float(exposure.get("hit_rate") or 0.0)
    best_rank = exposure.get("best_rank")
    best_text = "-" if best_rank is None else str(int(best_rank))
    return [
        ("기준일", f"{day} (최근 {window_days}일)"),
        ("생성 시각(UTC)", generated_at),
        ("초안", f"총 {draft_total}건"),
        (
            "발행 시도(기간)",
            (f"published {int(publish_attempts.get('published') or 0)} · "
            f"unknown {int(publish_attempts.get('unknown') or 0)} · "
            f"failed {int(publish_attempts.get('failed') or 0)} · "
            f"started {int(publish_attempts.get('started') or 0)}"),
        ),
        (
            "발행 검증(기간)",
            (f"verified {int(outcomes.get('verified') or 0)} · "
            f"mismatch {int(outcomes.get('mismatch') or 0)} · "
            f"unverified {int(outcomes.get('unverified') or 0)}"),
        ),
        (
            "댓글 답글",
            (f"pending {int(comment_replies.get('pending') or 0)} · "
            f"approved {int(comment_replies.get('approved') or 0)} · "
            f"rejected {int(comment_replies.get('rejected') or 0)}"),
        ),
        (
            "댓글 게시 시도(기간)",
            (f"posted {int(comment_attempts.get('posted') or 0)} · "
            f"unknown {int(comment_attempts.get('unknown') or 0)} · "
            f"failed {int(comment_attempts.get('failed') or 0)}"),
        ),
        (
            "검색 노출 검사(기간)",
            (f"{int(exposure.get('count') or 0)}회 · "
            f"노출 {int(exposure.get('hits') or 0)}회 · "
            f"최고 순위 {best_text} · 적중률 {hit_rate * 100:.1f}%"),
        ),
        (
            "유입 지표 합계(기간)",
            (f"조회수 {int(metrics.get('views') or 0)} · "
            f"공감 {int(metrics.get('likes') or 0)} · "
            f"댓글 {int(metrics.get('comments') or 0)}"),
        ),
    ]


def _markdown_report(snapshot: dict) -> str:
    day = _md_cell(snapshot.get("day", ""))
    drafts = snapshot.get("drafts") or {}
    publish_attempts = snapshot.get("publish_attempts") or {}
    outcomes = snapshot.get("outcomes") or {}
    comment_replies = snapshot.get("comment_replies") or {}
    comment_attempts = snapshot.get("comment_attempts") or {}
    exposure = snapshot.get("exposure_checks") or {}
    metrics = snapshot.get("growth_metrics") or {}
    top_posts = snapshot.get("top_posts") or []
    hit_rate = float(exposure.get("hit_rate") or 0.0)
    best_rank = exposure.get("best_rank")
    lines = [
        f"# 네이버 블로그 성장 리포트 ({day})",
        "",
        "## 핵심 지표",
        "",
    ]
    for label, value in _kpi_items(snapshot):
        lines.append(f"- {_md_cell(label)}: {_md_cell(value)}")
    lines.append("")
    lines += _md_status_table("초안", drafts.get("by_status") if isinstance(drafts, dict) else {})
    lines += _md_status_table("발행 시도 (기간)", publish_attempts)
    lines += _md_status_table("발행 결과 검증 (기간)", outcomes)
    lines += _md_status_table("댓글 답글", comment_replies)
    lines += _md_status_table("댓글 게시 시도 (기간)", comment_attempts)
    lines += [
        "### 검색 노출 (기간)",
        "",
        "| 항목 | 값 |",
        "|---|---:|",
        f"| 검사 횟수 | {int(exposure.get('count') or 0)} |",
        f"| 노출 횟수 | {int(exposure.get('hits') or 0)} |",
        f"| 최고 순위 | {best_rank if best_rank is not None else '-'} |",
        f"| 적중률 | {hit_rate * 100:.1f}% |",
        "",
        "### 유입 지표 (기간)",
        "",
        "| 항목 | 합계 |",
        "|---|---:|",
        f"| 조회수 | {int(metrics.get('views') or 0)} |",
        f"| 공감 | {int(metrics.get('likes') or 0)} |",
        f"| 댓글 | {int(metrics.get('comments') or 0)} |",
        "",
        "### 조회수 상위 글",
        "",
        "| 순위 | 제목 | URL | 조회수 | 공감 | 댓글 |",
        "|---:|---|---|---:|---:|---:|",
    ]
    if not top_posts:
        lines.append("| - | (없음) | - | 0 | 0 | 0 |")
    for index, post in enumerate(top_posts, start=1):
        lines.append(
            f"| {index} | {_md_cell(post.get('title') or '')} | "
            f"{_md_cell(post.get('url') or '')} "
            f"| {int(post.get('views') or 0)} | {int(post.get('likes') or 0)} "
            f"| {int(post.get('comments') or 0)} |"
        )
    return "\n".join(lines) + "\n"


def _html_status_table(heading: str, mapping: Any) -> list[str]:
    escape = html_lib.escape
    lines = [
        f"<h3>{escape(heading)}</h3>",
        "<table><thead><tr><th>상태</th><th>건수</th></tr></thead><tbody>",
    ]
    items = _status_items(mapping)
    if not items:
        lines.append("<tr><td>(없음)</td><td>0</td></tr>")
    for key, count in items:
        lines.append(f"<tr><td>{escape(key)}</td><td>{count}</td></tr>")
    lines.append("</tbody></table>")
    return lines


def _html_report(snapshot: dict) -> str:
    escape = html_lib.escape
    day = escape(str(snapshot.get("day", "")))
    drafts = snapshot.get("drafts") or {}
    publish_attempts = snapshot.get("publish_attempts") or {}
    outcomes = snapshot.get("outcomes") or {}
    comment_replies = snapshot.get("comment_replies") or {}
    comment_attempts = snapshot.get("comment_attempts") or {}
    exposure = snapshot.get("exposure_checks") or {}
    metrics = snapshot.get("growth_metrics") or {}
    top_posts = snapshot.get("top_posts") or []
    hit_rate = float(exposure.get("hit_rate") or 0.0)
    best_rank = exposure.get("best_rank")
    best_text = "-" if best_rank is None else str(int(best_rank))

    lines = [
        "<!doctype html>",
        '<html lang="ko">',
        "<head>",
        '<meta charset="utf-8">',
        f"<title>네이버 블로그 성장 리포트 {day}</title>",
        "<style>",
        (
            "body{background:#fff;color:#222;font-family:-apple-system,BlinkMacSystemFont,"
            "'Segoe UI',sans-serif;line-height:1.5;margin:24px auto;max-width:960px;"
            "padding:0 16px}"
        ),
        "table{border-collapse:collapse;margin:8px 0 20px;width:100%}",
        "th,td{border:1px solid #d0d7de;padding:6px 10px;text-align:left}",
        "th{background:#f6f8fa}",
        "</style>",
        "</head>",
        "<body>",
        f"<h1>네이버 블로그 성장 리포트 ({day})</h1>",
        "<h2>핵심 지표</h2>",
        "<ul>",
    ]
    for label, value in _kpi_items(snapshot):
        lines.append(f"<li>{escape(label)}: {escape(value)}</li>")
    lines.append("</ul>")
    lines += _html_status_table(
        "초안", drafts.get("by_status") if isinstance(drafts, dict) else {}
    )
    lines += _html_status_table("발행 시도 (기간)", publish_attempts)
    lines += _html_status_table("발행 결과 검증 (기간)", outcomes)
    lines += _html_status_table("댓글 답글", comment_replies)
    lines += _html_status_table("댓글 게시 시도 (기간)", comment_attempts)
    lines += [
        "<h3>검색 노출 (기간)</h3>",
        "<table><thead><tr><th>항목</th><th>값</th></tr></thead><tbody>",
        f"<tr><td>검사 횟수</td><td>{int(exposure.get('count') or 0)}</td></tr>",
        f"<tr><td>노출 횟수</td><td>{int(exposure.get('hits') or 0)}</td></tr>",
        f"<tr><td>최고 순위</td><td>{escape(best_text)}</td></tr>",
        f"<tr><td>적중률</td><td>{hit_rate * 100:.1f}%</td></tr>",
        "</tbody></table>",
        "<h3>유입 지표 (기간)</h3>",
        "<table><thead><tr><th>항목</th><th>합계</th></tr></thead><tbody>",
        f"<tr><td>조회수</td><td>{int(metrics.get('views') or 0)}</td></tr>",
        f"<tr><td>공감</td><td>{int(metrics.get('likes') or 0)}</td></tr>",
        f"<tr><td>댓글</td><td>{int(metrics.get('comments') or 0)}</td></tr>",
        "</tbody></table>",
        "<h3>조회수 상위 글</h3>",
        (
            "<table><thead><tr><th>순위</th><th>제목</th><th>URL</th>"
            "<th>조회수</th><th>공감</th><th>댓글</th></tr></thead><tbody>"
        ),
    ]
    if not top_posts:
        lines.append("<tr><td>-</td><td>(없음)</td><td>-</td><td>0</td><td>0</td><td>0</td></tr>")
    for index, post in enumerate(top_posts, start=1):
        lines.append(
            f"<tr><td>{index}</td><td>{escape(str(post.get('title') or ''))}</td>"
            f"<td>{escape(str(post.get('url') or ''))}</td>"
            f"<td>{int(post.get('views') or 0)}</td>"
            f"<td>{int(post.get('likes') or 0)}</td>"
            f"<td>{int(post.get('comments') or 0)}</td></tr>"
        )
    lines += ["</tbody></table>", "</body>", "</html>"]
    return "\n".join(lines) + "\n"


def render_report(snapshot: dict, fmt: str = "markdown") -> str:
    normalized = "markdown" if fmt == "md" else fmt
    if normalized == "json":
        return json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True)
    if normalized == "markdown":
        return _markdown_report(snapshot)
    if normalized == "html":
        return _html_report(snapshot)
    raise GrowthError("unsupported_format", str(fmt))
