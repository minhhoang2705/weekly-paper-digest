from __future__ import annotations

import calendar
import logging
import re
import time
from datetime import datetime, timedelta, timezone

import feedparser
import httpx

from ..http import get_with_retry
from ..models import Item
from . import PartialFailure, SourceContext

log = logging.getLogger(__name__)

API = "https://export.arxiv.org/api/query"
PAGE = 200
# `audio` reaches omni-modal / audio-LLM papers; the local keyword filter still decides.
ABS_TERMS = ("speech", "spoken", "voice", "TTS", "audio")
EMPTY_RETRIES = 2
MIN_INTERVAL = 3.0  # arXiv API etiquette: at most one request every 3 seconds


def _query(categories: list[str], keyword_categories: list[str], window: tuple[datetime, datetime] | None = None) -> str:
    parts = [f"cat:{c}" for c in categories]
    if keyword_categories:
        cats = " OR ".join(f"cat:{c}" for c in keyword_categories)
        terms = " OR ".join(f"abs:{t}" for t in ABS_TERMS)
        parts.append(f"(({cats}) AND ({terms}))")
    query = " OR ".join(parts)
    if window:
        # arXiv reads submittedDate in GMT at minute resolution: round the end up a minute so the
        # window's last seconds are not cut; fetch() then filters to the exact instants.
        lo = window[0].astimezone(timezone.utc)
        hi = window[1].astimezone(timezone.utc) + timedelta(minutes=1)
        query = f"({query}) AND submittedDate:[{lo:%Y%m%d%H%M} TO {hi:%Y%m%d%H%M}]"
    return query


def _entry_to_item(e) -> Item:
    arxiv_id = re.sub(r"v\d+$", "", e.id.rsplit("/abs/", 1)[-1])
    published = datetime.fromtimestamp(calendar.timegm(e.published_parsed), tz=timezone.utc)
    return Item(
        id=f"arxiv:{arxiv_id}",
        kind="paper",
        title=" ".join(e.title.split()),
        url=f"https://arxiv.org/abs/{arxiv_id}",
        sources=["arXiv"],
        published=published,
        found=published,
        authors=[a.name for a in e.get("authors", [])],
        abstract=" ".join(e.summary.split()),
        pdf_url=f"https://arxiv.org/pdf/{arxiv_id}",
    )


def _page(ctx: SourceContext, query: str, start: int) -> list:
    """One result page. The export API intermittently returns an empty 200 feed, so retry."""
    for attempt in range(EMPTY_RETRIES + 1):
        time.sleep(3 if start or attempt else 0)  # arXiv API etiquette
        resp = get_with_retry(ctx.client, API, params={
            "search_query": query,
            "sortBy": "submittedDate",
            "sortOrder": "descending",
            "start": start,
            "max_results": PAGE,
        }, min_delay=MIN_INTERVAL)
        resp.raise_for_status()
        entries = feedparser.parse(resp.content).entries
        if entries:
            return entries
    return []


def fetch(ctx: SourceContext) -> list[Item]:
    src = ctx.cfg.source("arxiv")
    # A backfill window is pushed into the query so a past week is reached without paging through newer papers.
    window = (ctx.since, ctx.window_end) if ctx.until else None
    query = _query(src["categories"], src.get("keyword_categories", []), window)
    items: list[Item] = []
    try:
        _crawl(ctx, src["max_results"], query, window is not None, items)
    except httpx.HTTPError as exc:
        if not items:
            raise
        raise PartialFailure(items, [f"{type(exc).__name__}: {exc}"]) from exc
    return items


def _crawl(ctx: SourceContext, max_results: int, query: str, windowed: bool, items: list[Item]) -> None:
    since = ctx.since
    start = 0
    while start < max_results:
        entries = _page(ctx, query, start)
        if not entries and windowed:
            # A bounded window can legitimately hold nothing (a weekend) or end exactly on a page boundary.
            if not start:
                log.warning("arxiv: cửa sổ %s → %s không có bài nào", since, ctx.window_end)
            return
        if not entries:
            # The open-ended window is never empty for these categories: an empty page is an API failure.
            raise PartialFailure(items, [f"feed rỗng tại start={start} sau {EMPTY_RETRIES + 1} lần thử"])
        page = [_entry_to_item(e) for e in entries]
        items.extend(i for i in page if since <= i.published <= ctx.window_end)
        if page[-1].published < since or len(entries) < PAGE:
            return
        start += PAGE
    # Stopped at the cap while the oldest paper is still inside the window: the rest was never seen.
    raise PartialFailure(items, [f"dừng ở max_results={max_results} khi bài cũ nhất vẫn nằm trong cửa sổ (từ {since:%Y-%m-%d})"])
