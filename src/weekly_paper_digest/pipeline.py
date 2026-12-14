from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import Config
from .http import make_client
from .llm import LLM
from .models import Item, title_key
from .ranking import dedupe, shortlist, top_k
from .render import render
from .sources import WINDOWED_SOURCES, PartialFailure, SourceContext, catch_up_start, registry, settle_gap
from .stages import analyze, triage
from .state import State
from .store import item_from_row, load_week, save_run

log = logging.getLogger(__name__)

# The weekly cron fires Monday 08:00 Asia/Saigon (01:00 UTC); a week's digest covers the seven days
# before that instant, so --week reproduces the window of the real run.
WEEKLY_RUN_HOUR_UTC = 1
# Sources whose failed window is remembered as a whole; rss tracks its gaps per feed instead.
GAP_TRACKED_SOURCES = frozenset({"arxiv", "hf_papers"})


@dataclass
class RunResult:
    week: str
    digest_path: Path | None
    stats: dict[str, int]
    warnings: list[str]
    candidates: list[Item]


def iso_week(now: datetime) -> str:
    year, week, _ = now.isocalendar()
    return f"{year}-W{week:02d}"


def crawl(
    ctx: SourceContext, week: str, only: frozenset[str] | None = None,
) -> tuple[list[Item], dict[str, int], list[str]]:
    """All enabled sources -> deduped, unseen, keyword-matching candidates.

    A windowed source that failed in an earlier run left a gap in the state: it starts again at
    the gap's start (unless this is an explicit backfill) and clears the gap once it succeeds
    over the missed window. Already-published items are dropped below by the seen check.
    """
    raw: list[Item] = []
    stats: dict[str, int] = {}
    warnings: list[str] = []
    for name, fetch in registry().items():
        if not ctx.cfg.source(name) or (only is not None and name not in only):
            continue
        tracked = name in GAP_TRACKED_SOURCES
        start = catch_up_start(ctx, name) if tracked else ctx.since
        src_ctx = replace(ctx, since=start) if start < ctx.since else ctx
        if start < ctx.since:
            log.info("catching up %s from %s (failed in %s)", name, start.isoformat(), ctx.state.source_gaps[name]["week"])
        log.info("crawling %s", name)
        failed = True
        try:
            got = fetch(src_ctx)
            failed = False
        except PartialFailure as exc:
            got = exc.items
            warnings.append(f"{name}: lỗi một phần — {exc}")
        except Exception as exc:  # noqa: BLE001 - a dead source must not kill the digest
            got = []
            warnings.append(f"{name}: không crawl được — {type(exc).__name__}: {exc}")
        if tracked:
            known = ctx.state.gap(name) is not None
            settle_gap(ctx, name, start, ok=not failed)
            if failed and not ctx.backfill and not known:
                warnings.append(f"{name}: đã ghi cửa sổ bị lỡ, lần chạy sau sẽ crawl bù từ {start:%Y-%m-%d}.")
        stats[f"crawled · {name}"] = len(got)
        raw.extend(got)

    items = dedupe(raw)
    stats["sau dedup"] = len(items)
    items = [i for i in items if not ctx.state.is_seen(i, week)]
    kw = ctx.cfg.keyword_regex()
    # Repos/models already come from speech-specific topics/tags.
    items = [i for i in items if i.kind in ("repo", "model") or kw.search(f"{i.title} {i.abstract}")]
    stats["qua keyword filter (chưa từng đăng)"] = len(items)
    return items, stats, warnings


def parse_moment(value: str) -> datetime:
    """YYYY-MM-DD (midnight) or a full ISO timestamp -> aware UTC datetime; naive means UTC."""
    moment = datetime.fromisoformat(value)
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)


def week_window(week: str) -> tuple[datetime, datetime]:
    """Window the weekly cron covers for an ISO week label such as 2026-W48.

    2026-W48 -> 2026-11-16T01:00Z .. 2026-11-23T01:00Z: the run fires Monday of that week.
    """
    try:
        monday = datetime.strptime(f"{week}-1", "%G-W%V-%u").replace(tzinfo=timezone.utc)
    except ValueError:
        raise ValueError(f"tuần phải có dạng YYYY-Www, ví dụ 2026-W48 (nhận được {week!r})") from None
    end = monday + timedelta(hours=WEEKLY_RUN_HOUR_UTC)
    return end - timedelta(days=7), end


def run(
    cfg: Config,
    root: Path,
    *,
    lookback_days: int | None = None,
    dry_run: bool = False,
    since: datetime | None = None,
    until: datetime | None = None,
    week: str | None = None,
    only: frozenset[str] | None = None,
) -> RunResult:
    """One digest run.

    `week`, or `since`/`until`, select an explicit window (backfill). Only date-windowed sources are
    crawled and the result is merged into that ISO week's existing digest, never replacing it:
    existing items keep their analyses and are re-ranked together with the new ones.
    """
    now = datetime.now(timezone.utc)
    backfill = any(x is not None for x in (since, until, week))
    if week is not None:
        if since is not None or until is not None:
            raise ValueError("--week cannot be combined with --since/--until")
        since, until = week_window(week)
    if backfill:
        since = since or (until or now) - timedelta(days=lookback_days or cfg.lookback_days)
        if until is not None and until < since:
            raise ValueError("--until must not be before --since")
        only = (only or WINDOWED_SOURCES) & WINDOWED_SOURCES
    else:
        since = now - timedelta(days=lookback_days or cfg.lookback_days)
    window_end = until or now
    week = week or iso_week(window_end)
    digest = root / "digests" / f"{week}.md"
    data_path = root / "data" / f"{week}.json"
    previous = load_week(data_path) if backfill else None
    if backfill and previous is None and digest.exists():
        raise FileExistsError(f"{digest} có nhưng thiếu {data_path}; không thể gộp, nên dừng để không mất dữ liệu")
    state = State.load(root / "state" / "seen.json")
    # Validate credentials before spending minutes crawling.
    llm = None if dry_run else LLM()

    with make_client() as client:
        ctx = SourceContext(
            client=client, cfg=cfg, since=since, now=now, week=week, state=state, until=until, backfill=backfill,
        )
        items, stats, warnings = crawl(ctx, week, only)
        if previous:
            # The week already analysed these: only genuinely new items are triaged and scored.
            have_ids = {row["id"] for row in previous["items"]}
            have_titles = {title_key(row["title"]) for row in previous["items"]}
            items = [i for i in items if i.id not in have_ids and title_key(i.title) not in have_titles]
            stats["chưa có trong tuần đã dựng"] = len(items)
        if llm is None:
            return RunResult(week, None, stats, warnings, items)

        relevant, triage_warnings = triage(llm, cfg, items)
        warnings += triage_warnings
        stats["LLM triage: liên quan"] = len(relevant)
        short = shortlist(relevant, cfg.shortlist_size)
        scored = analyze(llm, cfg, client, short)
        stats["phân tích + chấm điểm full-text"] = sum(i.fulltext for i in scored)
        if len(scored) < len(short):
            warnings.append(f"{len(short) - len(scored)} mục phân tích thất bại (lỗi LLM).")
        no_fulltext = [i.title for i in scored if not i.fulltext]
        if no_fulltext:
            warnings.append(f"Chấm điểm trên abstract vì không lấy được full-text: {'; '.join(no_fulltext)}")
        if previous:
            # Re-rank old and new rows together; the stored rows themselves are kept untouched.
            ranked = [*scored, *(item_from_row(r) for r in previous["items"])]
            since = min(since, datetime.fromisoformat(previous["since"]))
            window_end = max(window_end, datetime.fromisoformat(previous["generated_at"]))
            stats = {k: stats.get(k, 0) + previous["stats"].get(k, 0) for k in {*stats, *previous["stats"]}}
            warnings = [
                *previous["warnings"], *warnings,
                f"Backfill {since:%Y-%m-%d %H:%M} → {window_end:%Y-%m-%d %H:%M} UTC: thêm {len(scored)} mục vào tuần đã dựng.",
            ]
        else:
            ranked = scored
        top = top_k(ranked, cfg.top_k)

    digest.parent.mkdir(parents=True, exist_ok=True)
    digest.write_text(render(cfg, week, since, window_end, top, stats, warnings), encoding="utf-8")
    save_run(data_path, cfg, week, since, window_end, scored, top, stats, warnings, kept=previous)
    if previous:
        state.republish(top, week)
    else:
        state.mark_published(top, week)
    state.save()
    return RunResult(week, digest, stats, warnings, top)
