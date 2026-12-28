from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import Config
from .http import make_client
from .llm import LLM
from .models import Item, title_key
from .preferences import fit_scores, load_preference
from .ranking import dedupe, shortlist, top_k, weighted_total
from .releases import set_aside_old_report
from .render import render
from .sources import WINDOWED_SOURCES, PartialFailure, SourceContext, catch_up_start, registry, settle_gap
from .stages import analyze, triage
from .state import State
from .store import item_from_row, load_week, merge_stats, other_weeks_items, save_run

log = logging.getLogger(__name__)

# The weekly cron fires Monday 08:00 Asia/Saigon (01:00 UTC); a week's digest covers the seven days
# before that instant, so --week reproduces the window of the real run.
WEEKLY_RUN_HOUR_UTC = 1
# Sources whose failed window is remembered as a whole; rss tracks its gaps per feed instead.
GAP_TRACKED_SOURCES = frozenset({"arxiv", "hf_papers", "paperswithcode"})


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

    unseen_raw = [i for i in raw if not ctx.state.is_seen(i, week)]
    items = dedupe(unseen_raw)
    stats["sau dedup"] = len(items)
    items = [i for i in items if not ctx.state.is_seen(i, week)]
    kw = ctx.cfg.keyword_regex()
    # Repos/models already come from speech-specific topics/tags.
    items = [i for i in items if i.kind in ("repo", "model") or kw.search(f"{i.title} {i.abstract}")]
    stats["qua keyword filter (chưa từng đăng)"] = len(items)
    # After dedupe, which still needs the link to fold a release into a paper found in the same crawl.
    for item in items:
        set_aside_old_report(item, ctx.cfg.release_report_max_age_days)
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
        monday = None
    end = monday + timedelta(hours=WEEKLY_RUN_HOUR_UTC) if monday else None
    # strptime accepts "2026-W1" and the non-existent "2025-W53"; the label must round-trip.
    if end is None or iso_week(end) != week:
        raise ValueError(f"tuần phải có dạng YYYY-Www của một tuần ISO có thật, ví dụ 2026-W48 (nhận được {week!r})")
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
    args_week = week is not None
    if week is not None:
        if since is not None or until is not None:
            raise ValueError("--week cannot be combined with --since/--until")
        since, until = week_window(week)
    if backfill:
        since = since or (until or now) - timedelta(days=lookback_days or cfg.lookback_days)
        if until is not None and until < since:
            raise ValueError("--until must not be before --since")
        if only is not None and not only <= WINDOWED_SOURCES:
            raise ValueError(f"only accepts: {', '.join(sorted(WINDOWED_SOURCES))}")
        only = only or WINDOWED_SOURCES
    else:
        since = now - timedelta(days=lookback_days or cfg.lookback_days)
    window_end = until or now
    week = week or iso_week(window_end)
    digest = root / "digests" / f"{week}.md"
    data_path = root / "data" / f"{week}.json"
    previous = load_week(data_path) if backfill else None
    if backfill and previous is None and digest.exists():
        raise FileExistsError(f"{digest} có nhưng thiếu {data_path}; không thể gộp, nên dừng để không mất dữ liệu")
    backfill_since, backfill_until = since, window_end
    if previous and args_week:
        # --week means "that week's run": cover the window the run recorded too (its clock is a
        # few seconds past Monday 01:00), so the gaps it left behind count as covered.
        since = min(since, datetime.fromisoformat(previous["since"]))
        until = window_end = max(window_end, datetime.fromisoformat(previous["generated_at"]))
    state = State.load(root / "state" / "seen.json")
    # None until enough votes are in; trained before any paid call, so a broken votes file fails early.
    preference = load_preference(root)
    # Validate credentials before spending minutes crawling.
    llm = None if dry_run else LLM()

    with make_client() as client:
        ctx = SourceContext(
            client=client, cfg=cfg, since=since, now=now, week=week, state=state, until=until, backfill=backfill,
        )
        items, stats, warnings = crawl(ctx, week, only)
        def _item_keys(item: Item) -> tuple[set[str], set[str]]:
            item_ids = {k for k in (item.id, *item.merged_ids) if k}
            item_titles = {t for t in (title_key(item.title), *item.merged_titles) if t}
            return item_ids, item_titles

        if backfill:
            # Items another week already analysed (ranked or not) stay there: the site resolves each
            # item to its newest week, so a second copy here would shadow or be shadowed by it.
            other_ids, other_titles = other_weeks_items(root / "data", week)
            fresh = [
                i for i in items
                if not (_item_keys(i)[0] & other_ids) and not (_item_keys(i)[1] & other_titles)
            ]
            stats["bỏ qua (đã có ở tuần khác)"] = len(items) - len(fresh)
            items = fresh
        if previous:
            # The week already analysed these: only genuinely new items are triaged and scored.
            have_ids: set[str] = set()
            have_titles: set[str] = set()
            for row in previous["items"]:
                have_ids.add(row["id"])
                have_ids.update(mid for mid in (row.get("merged_ids") or ()) if mid)
                if key := title_key(row["title"]):
                    have_titles.add(key)
                have_titles.update(mt for mt in (row.get("merged_titles") or ()) if mt)
            items = [
                i for i in items
                if not (_item_keys(i)[0] & have_ids) and not (_item_keys(i)[1] & have_titles)
            ]
            stats["chưa có trong tuần đã dựng"] = len(items)
        if llm is None:
            return RunResult(week, None, stats, warnings, items)

        fed: list[Item] = []
        if not backfill:
            isca = cfg.source("isca") or {}
            crawled = {mid for i in items for mid in (i.id, *i.merged_ids)}
            # Backlog items were triaged in an earlier week: drop those whose topic left the config.
            fed = [i for i in state.feed_backlog(week, isca.get("backlog_per_week", 0))
                   if i.topic in cfg.topics and not state.is_seen(i, week) and i.id not in crawled]
            stats["ISCA backlog đưa vào"] = len(fed)

        # Analyses are paid once per item. One from an earlier week rides along outside the
        # shortlist (no cost, stable score); one from an earlier run of THIS week keeps competing
        # for its shortlist slot, so a rerun reproduces the shortlist instead of buying more.
        score_weights = (previous or {}).get("weights", cfg.weights) if backfill else cfg.weights
        cached = [i for i in items + fed if state.reuse_analysis(i, cfg.topics, week)]
        for item in cached:
            item.total = weighted_total(item.scores, score_weights)
        carried = [i for i in cached if i.analyzed_week != week]
        this_week = [i for i in cached if i.analyzed_week == week]
        if not backfill or carried:
            stats["dùng lại phân tích tuần trước"] = len(carried)

        relevant, triage_warnings = triage(llm, cfg, [i for i in items if not i.scores])
        warnings += triage_warnings
        stats["LLM triage: liên quan"] = len(relevant)
        candidates = relevant + [i for i in fed if not i.scores] + this_week
        short = shortlist(candidates, cfg.shortlist_size, fit_scores(preference, candidates))
        reused = [i for i in short if i.scores]
        pending = [i for i in short if not i.scores]
        analyzed = analyze(llm, cfg, client, pending)
        for item in analyzed:
            item.analyzed_week = week
            state.store_analysis(item)
        stats["phân tích + chấm điểm full-text"] = sum(i.fulltext for i in analyzed + reused)
        if len(analyzed) < len(pending):
            warnings.append(f"{len(pending) - len(analyzed)} mục phân tích thất bại (lỗi LLM).")
        no_fulltext = [i.title for i in analyzed + reused if not i.fulltext]
        if no_fulltext:
            warnings.append(f"Chấm điểm trên abstract vì không lấy được full-text: {'; '.join(no_fulltext)}")
        if not backfill:
            # Relevant ISCA papers that missed the shortlist wait for a later week (volumes are scanned once).
            shortlisted = {i.id for i in short}
            state.add_backlog([i for i in relevant if "ISCA Archive" in i.sources and i.id not in shortlisted], week)
            stats["ISCA backlog còn chờ"] = sum(e["fed"] is None for e in state.backlog.values())
        scored = reused + analyzed + carried
        # Related but not read in full (missed the shortlist, or its analysis failed): kept for the site.
        unread = [i for i in relevant + fed if not i.scores]
        render_cfg = cfg
        if previous:
            # Re-rank old and new rows together; the stored rows themselves are kept untouched.
            ranked = [*scored, *(item_from_row(r) for r in previous["items"])]
            note = (
                f"Backfill {backfill_since:%Y-%m-%d %H:%M} → {backfill_until:%Y-%m-%d %H:%M} UTC: "
                f"thêm {len(scored)} mục vào tuần đã dựng."
            )
            since = min(since, datetime.fromisoformat(previous["since"]))
            window_end = max(window_end, datetime.fromisoformat(previous["generated_at"]))
            stats = merge_stats(previous["stats"], stats)
            warnings = [*previous["warnings"], *warnings]
            if note not in warnings:  # re-running the same backfill must not stack identical lines
                warnings.append(note)
            # The data file keeps the week's own models and weights; the digest must say the same.
            render_cfg = replace(cfg, models=previous["models"], weights=previous["weights"])
        else:
            ranked = scored
        top = top_k(ranked, cfg.top_k, fit_scores(preference, ranked))

    digest.parent.mkdir(parents=True, exist_ok=True)
    digest.write_text(render(render_cfg, week, since, window_end, top, stats, warnings), encoding="utf-8")
    save_run(data_path, cfg, week, since, window_end, scored, top, stats, warnings, kept=previous, unread=unread)
    state.mark_published(top, week, replace=not backfill)
    state.save(None if backfill else week)
    return RunResult(week, digest, stats, warnings, top)
