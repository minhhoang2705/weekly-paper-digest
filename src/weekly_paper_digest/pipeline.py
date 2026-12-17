from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import Config
from .http import make_client
from .llm import LLM
from .models import Item
from .ranking import dedupe, shortlist, top_k, weighted_total
from .render import render
from .sources import PartialFailure, SourceContext, registry
from .stages import analyze, triage
from .state import State
from .store import save_run

log = logging.getLogger(__name__)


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


def crawl(ctx: SourceContext, week: str) -> tuple[list[Item], dict[str, int], list[str]]:
    """All enabled sources -> deduped, unseen, keyword-matching candidates."""
    raw: list[Item] = []
    stats: dict[str, int] = {}
    warnings: list[str] = []
    for name, fetch in registry().items():
        if not ctx.cfg.source(name):
            continue
        log.info("crawling %s", name)
        try:
            got = fetch(ctx)
        except PartialFailure as exc:
            got = exc.items
            warnings.append(f"{name}: lỗi một phần — {exc}")
        except Exception as exc:  # noqa: BLE001 - a dead source must not kill the digest
            got = []
            warnings.append(f"{name}: không crawl được — {type(exc).__name__}: {exc}")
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


def run(cfg: Config, root: Path, *, lookback_days: int | None = None, dry_run: bool = False) -> RunResult:
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=lookback_days or cfg.lookback_days)
    week = iso_week(now)
    state = State.load(root / "state" / "seen.json")
    # Validate credentials before spending minutes crawling.
    llm = None if dry_run else LLM()

    with make_client() as client:
        ctx = SourceContext(client=client, cfg=cfg, since=since, now=now, week=week, state=state)
        items, stats, warnings = crawl(ctx, week)
        if llm is None:
            return RunResult(week, None, stats, warnings, items)

        isca = cfg.source("isca") or {}
        crawled = {i.id for i in items}
        # Backlog items were triaged in an earlier week: drop those whose topic left the config.
        fed = [i for i in state.feed_backlog(week, isca.get("backlog_per_week", 0))
               if i.topic in cfg.topics and not state.is_seen(i, week) and i.id not in crawled]
        stats["ISCA backlog đưa vào"] = len(fed)

        # Analyses are paid once per item. One from an earlier week rides along outside the
        # shortlist (no cost, stable score); one from an earlier run of THIS week keeps competing
        # for its shortlist slot, so a rerun reproduces the shortlist instead of buying more.
        cached = [i for i in items + fed if state.reuse_analysis(i, cfg.topics)]
        for item in cached:
            item.total = weighted_total(item.scores, cfg.weights)
        carried = [i for i in cached if i.analyzed_week != week]
        this_week = [i for i in cached if i.analyzed_week == week]
        stats["dùng lại phân tích tuần trước"] = len(carried)

        relevant, triage_warnings = triage(llm, cfg, [i for i in items if not i.scores])
        warnings += triage_warnings
        stats["LLM triage: liên quan"] = len(relevant)
        short = shortlist(relevant + [i for i in fed if not i.scores] + this_week, cfg.shortlist_size)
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
        # Relevant ISCA papers that missed the shortlist wait for a later week (volumes are scanned once).
        shortlisted = {i.id for i in short}
        state.add_backlog([i for i in relevant if "ISCA Archive" in i.sources and i.id not in shortlisted], week)
        stats["ISCA backlog còn chờ"] = sum(e["fed"] is None for e in state.backlog.values())
        scored = reused + analyzed + carried
        top = top_k(scored, cfg.top_k)

    digest = root / "digests" / f"{week}.md"
    digest.parent.mkdir(parents=True, exist_ok=True)
    digest.write_text(render(cfg, week, since, now, top, stats, warnings), encoding="utf-8")
    save_run(root / "data" / f"{week}.json", cfg, week, since, now, scored, top, stats, warnings)
    state.mark_published(top, week)
    state.save(week)
    return RunResult(week, digest, stats, warnings, top)
