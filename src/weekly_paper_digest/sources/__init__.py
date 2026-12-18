from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx

from ..config import Config
from ..models import Item
from ..state import State


@dataclass
class SourceContext:
    client: httpx.Client
    cfg: Config
    since: datetime
    now: datetime
    week: str
    state: State
    until: datetime | None = None  # explicit window end (backfill); None means "up to now"
    backfill: bool = False         # explicit window: never widened by, and never recorded as, a gap

    @property
    def window_end(self) -> datetime:
        return self.until or self.now


# Sources that honour an explicit since/until window; the others (GitHub and HF trending, ISCA
# volumes) only know "recent", so they neither backfill nor record gaps.
WINDOWED_SOURCES = frozenset({"arxiv", "hf_papers", "paperswithcode", "rss"})
# A source that keeps failing must not make every later run crawl an ever-longer window.
MAX_CATCHUP_DAYS = 60


def catch_up_start(ctx: SourceContext, key: str) -> datetime:
    """Where `key` (a source, or an `rss:<feed>`) should start: back at its missed window, if any."""
    gap = ctx.state.gap(key)
    if not gap or ctx.backfill:
        return ctx.since
    return min(ctx.since, max(gap[0], ctx.since - timedelta(days=MAX_CATCHUP_DAYS)))


def settle_gap(ctx: SourceContext, key: str, start: datetime, ok: bool) -> None:
    """After crawling `key` from `start`: clear a gap that was fully covered, or record a new one.

    A backfill never records a gap (it targets a past week, not the weekly run's own window); it
    may only clear a gap that its window fully covers.
    """
    gap = ctx.state.gap(key)
    if ok:
        if gap:
            needed_from = gap[0] if ctx.backfill else max(gap[0], ctx.since - timedelta(days=MAX_CATCHUP_DAYS))
            if start <= needed_from and ctx.window_end >= gap[1]:
                ctx.state.clear_gap(key)
    elif not ctx.backfill:
        ctx.state.record_gap(key, start, ctx.window_end, ctx.week)


class PartialFailure(Exception):
    """Some sub-sources failed; carries the items that did load."""

    def __init__(self, items: list[Item], failures: list[str]):
        super().__init__("; ".join(failures))
        self.items = items


Fetcher = Callable[[SourceContext], list[Item]]


def registry() -> dict[str, Fetcher]:
    from . import arxiv, github, hf, isca, paperswithcode, rss

    return {
        "arxiv": arxiv.fetch,
        "hf_papers": hf.fetch_papers,
        "paperswithcode": paperswithcode.fetch,
        "hf_models": hf.fetch_models,
        "github": github.fetch,
        "rss": rss.fetch,
        "isca": isca.fetch,
    }
