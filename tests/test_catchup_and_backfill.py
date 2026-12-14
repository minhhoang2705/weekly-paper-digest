from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from weekly_paper_digest import pipeline
from weekly_paper_digest.config import load_config
from weekly_paper_digest.models import Item
from weekly_paper_digest.sources import PartialFailure, SourceContext
from weekly_paper_digest.state import State

NOW = datetime(2026, 11, 30, 1, 0, tzinfo=timezone.utc)
SINCE = NOW - timedelta(days=7)


def _paper(id_, title, published=SINCE + timedelta(days=1)):
    return Item(id=id_, kind="paper", title=title, url="u", sources=["arXiv"], published=published,
                abstract="neural TTS speech synthesis")


class FakeSources:
    """Stands in for the source registry; records the `since` each source was crawled from."""

    def __init__(self):
        self.behaviour = {}
        self.crawled = {}

    def registry(self):
        def make(name):
            def fetch(ctx):
                self.crawled.setdefault(name, []).append((ctx.since, ctx.until))
                result = self.behaviour.get(name, [])
                if isinstance(result, Exception):
                    raise result
                return result
            return fetch
        return {n: make(n) for n in ("arxiv", "rss", "github")}


@pytest.fixture
def fake(monkeypatch):
    sources = FakeSources()
    monkeypatch.setattr(pipeline, "registry", sources.registry)
    return sources


def _ctx(tmp_path, since=SINCE, until=None, week="2026-W49"):
    cfg = load_config(Path("config.yaml"))
    cfg.sources = {n: {"enabled": True} for n in ("arxiv", "rss", "github")}
    return SourceContext(client=None, cfg=cfg, since=since, now=NOW, week=week,
                         state=State(path=tmp_path / "seen.json"), until=until)


def test_failed_source_records_the_missed_window_and_survives_a_save(tmp_path, fake):
    fake.behaviour["arxiv"] = RuntimeError("429")
    ctx = _ctx(tmp_path)
    _, stats, warnings = pipeline.crawl(ctx, "2026-W49")
    assert stats["crawled · arxiv"] == 0
    assert ctx.state.gap("arxiv") == (SINCE, NOW)
    assert ctx.state.source_gaps["arxiv"]["week"] == "2026-W49"
    assert any("crawl bù" in w for w in warnings)
    assert ctx.state.gap("rss") is None

    ctx.state.save()
    assert State.load(tmp_path / "seen.json").gap("arxiv") == (SINCE, NOW)


def test_partial_failure_also_records_a_gap(tmp_path, fake):
    fake.behaviour["rss"] = PartialFailure([], ["feed x: HTTPError"])
    ctx = _ctx(tmp_path)
    pipeline.crawl(ctx, "2026-W49")
    assert ctx.state.gap("rss") == (SINCE, NOW)


def test_next_run_starts_the_failed_source_at_the_gap_and_clears_it(tmp_path, fake):
    missed_since = SINCE - timedelta(days=7)
    state_path = tmp_path / "seen.json"
    state = State(path=state_path)
    state.record_gap("arxiv", missed_since, SINCE, "2026-W48")
    ctx = _ctx(tmp_path)
    ctx.state.source_gaps = state.source_gaps

    pipeline.crawl(ctx, "2026-W49")

    assert fake.crawled["arxiv"][0][0] == missed_since   # extended back
    assert fake.crawled["rss"][0][0] == SINCE            # other sources unchanged
    assert ctx.state.gap("arxiv") is None                # success clears the gap


def test_gap_stays_when_the_catch_up_fails_again_and_keeps_the_earliest_start(tmp_path, fake):
    missed_since = SINCE - timedelta(days=7)
    ctx = _ctx(tmp_path)
    ctx.state.record_gap("arxiv", missed_since, SINCE, "2026-W48")
    fake.behaviour["arxiv"] = RuntimeError("429")

    pipeline.crawl(ctx, "2026-W49")

    assert ctx.state.gap("arxiv") == (missed_since, NOW)


def test_catch_up_is_capped(tmp_path, fake):
    ctx = _ctx(tmp_path)
    ctx.state.record_gap("arxiv", SINCE - timedelta(days=400), SINCE, "2026-W10")
    pipeline.crawl(ctx, "2026-W49")
    assert fake.crawled["arxiv"][0][0] == SINCE - timedelta(days=pipeline.MAX_CATCHUP_DAYS)
    assert ctx.state.gap("arxiv") is None  # the capped crawl is the best that can be done; do not retry forever


def test_catch_up_does_not_republish_items_from_earlier_digests(tmp_path, fake):
    old, fresh = _paper("arxiv:1", "Already Published"), _paper("arxiv:2", "Missed While Down")
    fake.behaviour["arxiv"] = [old, fresh]
    ctx = _ctx(tmp_path)
    ctx.state.mark_published([old], "2026-W47")

    items, _, _ = pipeline.crawl(ctx, "2026-W49")

    assert [i.id for i in items] == ["arxiv:2"]


def test_backfill_crawls_only_windowed_sources_with_the_given_window(tmp_path, fake):
    since = datetime(2026, 11, 16, tzinfo=timezone.utc)
    until = pipeline.parse_day("2026-11-23", end_of_day=True)
    ctx = _ctx(tmp_path, since=since, until=until, week="2026-W48")

    pipeline.crawl(ctx, "2026-W48", pipeline.WINDOWED_SOURCES, backfill=True)

    assert fake.crawled["arxiv"] == [(since, until)]
    assert "github" not in fake.crawled


def test_backfill_does_not_extend_by_gaps_but_clears_a_covered_gap(tmp_path, fake):
    since = datetime(2026, 11, 16, tzinfo=timezone.utc)
    until = pipeline.parse_day("2026-11-23", end_of_day=True)
    ctx = _ctx(tmp_path, since=since, until=until, week="2026-W48")
    ctx.state.record_gap("arxiv", since, datetime(2026, 11, 23, 1, tzinfo=timezone.utc), "2026-W48")
    ctx.state.record_gap("rss", since - timedelta(days=30), NOW, "2026-W40")  # not covered by this window

    pipeline.crawl(ctx, "2026-W48", pipeline.WINDOWED_SOURCES, backfill=True)

    assert fake.crawled["arxiv"] == [(since, until)]
    assert ctx.state.gap("arxiv") is None
    assert ctx.state.gap("rss") is not None


def test_backfill_week_is_the_iso_week_of_until_and_never_overwrites_silently(tmp_path):
    cfg = load_config(Path("config.yaml"))
    (tmp_path / "digests").mkdir()
    (tmp_path / "digests" / "2026-W48.md").write_text("existing", encoding="utf-8")
    window = dict(since=pipeline.parse_day("2026-11-16"), until=pipeline.parse_day("2026-11-23", end_of_day=True))
    with pytest.raises(FileExistsError, match="2026-W48"):
        pipeline.run(cfg, tmp_path, **window)
    with pytest.raises(ValueError):
        pipeline.run(cfg, tmp_path, since=pipeline.parse_day("2026-11-23"), until=pipeline.parse_day("2026-11-16"))
    assert (tmp_path / "digests" / "2026-W48.md").read_text(encoding="utf-8") == "existing"


def test_dry_run_backfill_crawls_without_llm_or_writes(tmp_path, fake, monkeypatch):
    fake.behaviour["arxiv"] = [_paper("arxiv:9", "Backfilled Speech Paper", datetime(2026, 11, 20, tzinfo=timezone.utc))]
    cfg = load_config(Path("config.yaml"))
    cfg.sources = {"arxiv": {"enabled": True}, "github": {"enabled": True}}
    result = pipeline.run(
        cfg, tmp_path, dry_run=True,
        since=pipeline.parse_day("2026-11-16"), until=pipeline.parse_day("2026-11-23", end_of_day=True),
    )
    assert result.week == "2026-W48"
    assert [i.id for i in result.candidates] == ["arxiv:9"]
    assert "github" not in fake.crawled
    assert not (tmp_path / "state").exists() and not (tmp_path / "digests").exists()


def test_cli_rejects_unknown_backfill_sources_and_bad_dates(capsys):
    from weekly_paper_digest.__main__ import main

    for argv in (["--since", "16-11-2026"], ["--since", "2026-11-16", "--only", "github"], ["--only", "arxiv"]):
        with pytest.raises(SystemExit) as caught:
            main(argv)
        assert caught.value.code == 2
