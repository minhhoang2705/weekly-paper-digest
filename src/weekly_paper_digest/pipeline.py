from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import Config
from .http import make_client
from .llm import LLM
from .models import Item
from .ranking import dedupe, shortlist, top_k
from .render import render
from .sources import PartialFailure, SourceContext, registry
from .stages import analyze, triage
from .state import State
from .store import save_run

log = logging.getLogger(__name__)

# Sources that honour an explicit since/until window; the others (GitHub and HF trending, ISCA volumes)
# only know "recent", so a backfill skips them.
WINDOWED_SOURCES = frozenset({"arxiv", "hf_papers", "rss"})
# A source that keeps failing must not make every later run crawl an ever-longer window.
MAX_CATCHUP_DAYS = 60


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
    ctx: SourceContext, week: str, only: frozenset[str] | None = None, *, backfill: bool = False,
) -> tuple[list[Item], dict[str, int], list[str]]:
    """All enabled sources -> deduped, unseen, keyword-matching candidates.

    A source that failed in an earlier run left a gap in the state: it starts again at the
    gap's start (unless this is an explicit backfill) and clears the gap once it succeeds
    over the missed window. Already-published items are dropped below by the seen check.
    """
    raw: list[Item] = []
    stats: dict[str, int] = {}
    warnings: list[str] = []
    for name, fetch in registry().items():
        if not ctx.cfg.source(name) or (only is not None and name not in only):
            continue
        gap = ctx.state.gap(name)
        src_ctx = ctx
        catch_up_from = ctx.since
        if gap:
            catch_up_from = gap[0] if backfill else max(gap[0], ctx.since - timedelta(days=MAX_CATCHUP_DAYS))
        if gap and not backfill and catch_up_from < ctx.since:
            src_ctx = replace(ctx, since=catch_up_from)
            log.info("catching up %s from %s (failed in %s)", name, catch_up_from.isoformat(), ctx.state.source_gaps[name]["week"])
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
        if failed:
            ctx.state.record_gap(name, src_ctx.since, ctx.window_end, week)
            if not gap:
                warnings.append(f"{name}: đã ghi cửa sổ bị lỡ, lần chạy sau sẽ crawl bù từ {src_ctx.since:%Y-%m-%d}.")
        elif gap and src_ctx.since <= catch_up_from and ctx.window_end >= gap[1]:
            ctx.state.clear_gap(name)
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


def parse_day(value: str, *, end_of_day: bool = False) -> datetime:
    """YYYY-MM-DD -> UTC midnight (or the last microsecond of that day)."""
    day = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return day + timedelta(days=1) - timedelta(microseconds=1) if end_of_day else day


def run(
    cfg: Config,
    root: Path,
    *,
    lookback_days: int | None = None,
    dry_run: bool = False,
    since: datetime | None = None,
    until: datetime | None = None,
    only: frozenset[str] | None = None,
    overwrite: bool = False,
) -> RunResult:
    """One digest run. `since`/`until` select an explicit window (backfill): the digest is that of
    the ISO week containing `until`, and only date-windowed sources are crawled."""
    now = datetime.now(timezone.utc)
    backfill = since is not None or until is not None
    if backfill:
        since = since or now - timedelta(days=lookback_days or cfg.lookback_days)
        if until is not None and until < since:
            raise ValueError("--until must not be before --since")
        only = (only or WINDOWED_SOURCES) & WINDOWED_SOURCES
    else:
        since = now - timedelta(days=lookback_days or cfg.lookback_days)
    window_end = until or now
    week = iso_week(window_end)
    digest = root / "digests" / f"{week}.md"
    if backfill and digest.exists() and not dry_run and not overwrite:
        raise FileExistsError(f"{digest} đã có; thêm --overwrite để dựng lại tuần {week} từ cửa sổ này")
    state = State.load(root / "state" / "seen.json")
    # Validate credentials before spending minutes crawling.
    llm = None if dry_run else LLM()

    with make_client() as client:
        ctx = SourceContext(client=client, cfg=cfg, since=since, now=now, week=week, state=state, until=until)
        items, stats, warnings = crawl(ctx, week, only, backfill=backfill)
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
        top = top_k(scored, cfg.top_k)

    digest.parent.mkdir(parents=True, exist_ok=True)
    digest.write_text(render(cfg, week, since, window_end, top, stats, warnings), encoding="utf-8")
    save_run(root / "data" / f"{week}.json", cfg, week, since, window_end, scored, top, stats, warnings)
    state.mark_published(top, week)
    state.save()
    return RunResult(week, digest, stats, warnings, top)
