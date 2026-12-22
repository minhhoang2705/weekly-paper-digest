import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from weekly_paper_digest import pipeline
from weekly_paper_digest.config import load_config
from weekly_paper_digest.models import CRITERIA, Item
from weekly_paper_digest.ranking import weighted_total
from weekly_paper_digest.sources import (
    MAX_CATCHUP_DAYS, WINDOWED_SOURCES, PartialFailure, SourceContext, catch_up_start, rss,
)
from weekly_paper_digest.state import State
from weekly_paper_digest.store import save_run

UTC = timezone.utc
NOW = datetime(2026, 11, 30, 1, 0, tzinfo=UTC)
SINCE = NOW - timedelta(days=7)
ALL_SOURCES = ("arxiv", "hf_papers", "rss", "github")


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)  # retry backoff must not slow the tests


def _paper(id_, title, published=SINCE + timedelta(days=1), kind="paper", source="arXiv"):
    return Item(id=id_, kind=kind, title=title, url="u", sources=[source], published=published,
                abstract="neural TTS speech synthesis")


class FakeSources:
    """Stands in for the source registry; records the window each source was crawled with."""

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
        return {n: make(n) for n in ALL_SOURCES}


@pytest.fixture
def fake(monkeypatch):
    sources = FakeSources()
    monkeypatch.setattr(pipeline, "registry", sources.registry)
    return sources


def _ctx(tmp_path, since=SINCE, until=None, week="2026-W49", backfill=False):
    cfg = load_config(Path("config.yaml"))
    cfg.sources = {n: {"enabled": True} for n in ALL_SOURCES}
    return SourceContext(client=None, cfg=cfg, since=since, now=NOW, week=week,
                         state=State(path=tmp_path / "seen.json"), until=until, backfill=backfill)


# --- catch-up -----------------------------------------------------------------------------------

def test_failed_source_records_the_missed_window_and_survives_a_save(tmp_path, fake):
    fake.behaviour["arxiv"] = RuntimeError("429")
    ctx = _ctx(tmp_path)
    _, stats, warnings = pipeline.crawl(ctx, "2026-W49")
    assert stats["crawled · arxiv"] == 0
    assert ctx.state.gap("arxiv") == (SINCE, NOW)
    assert ctx.state.source_gaps["arxiv"]["week"] == "2026-W49"
    assert sum("crawl bù" in w for w in warnings) == 1
    assert ctx.state.gap("hf_papers") is None

    ctx.state.save()
    assert State.load(tmp_path / "seen.json").gap("arxiv") == (SINCE, NOW)


def test_partial_failure_of_a_tracked_source_records_a_gap(tmp_path, fake):
    fake.behaviour["hf_papers"] = PartialFailure([], ["HTTPStatusError tại ngày 2026-11-25"])
    ctx = _ctx(tmp_path)
    pipeline.crawl(ctx, "2026-W49")
    assert ctx.state.gap("hf_papers") == (SINCE, NOW)


def test_sources_without_a_date_window_never_record_gaps_or_promise_catch_up(tmp_path, fake):
    fake.behaviour["github"] = RuntimeError("rate limited")
    ctx = _ctx(tmp_path)
    _, _, warnings = pipeline.crawl(ctx, "2026-W49")
    assert ctx.state.source_gaps == {}
    assert not any("crawl bù" in w for w in warnings)
    assert "github" not in WINDOWED_SOURCES


def test_next_run_starts_the_failed_source_at_the_gap_and_clears_it(tmp_path, fake):
    missed_since = SINCE - timedelta(days=7)
    ctx = _ctx(tmp_path)
    ctx.state.record_gap("arxiv", missed_since, SINCE, "2026-W48")

    pipeline.crawl(ctx, "2026-W49")

    assert fake.crawled["arxiv"][0][0] == missed_since   # extended back
    assert fake.crawled["hf_papers"][0][0] == SINCE      # other sources unchanged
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
    assert fake.crawled["arxiv"][0][0] == SINCE - timedelta(days=MAX_CATCHUP_DAYS)
    assert ctx.state.gap("arxiv") is None  # the capped crawl is the best that can be done; do not retry forever


def test_catch_up_does_not_republish_items_from_earlier_digests(tmp_path, fake):
    old, fresh = _paper("arxiv:1", "Already Published"), _paper("arxiv:2", "Missed While Down")
    fake.behaviour["arxiv"] = [old, fresh]
    ctx = _ctx(tmp_path)
    ctx.state.mark_published([old], "2026-W47")

    items, _, _ = pipeline.crawl(ctx, "2026-W49")

    assert [i.id for i in items] == ["arxiv:2"]


# --- rss: one dead feed must not widen the healthy ones ------------------------------------------

class FeedClient:
    def __init__(self, dead):
        self.dead, self.asked = dead, []

    def get(self, url, params=None):
        self.asked.append(url)
        status = 503 if url in self.dead else 200
        body = (b'<rss version="2.0"><channel><item><title>New TTS post</title><link>https://b.test/p</link>'
                b"<pubDate>Tue, 24 Nov 2026 10:00:00 GMT</pubDate><description>speech</description></item></channel></rss>")
        return httpx.Response(status, content=body, request=httpx.Request("GET", url))


def _rss_ctx(tmp_path, client):
    ctx = _ctx(tmp_path)
    ctx.client = client
    ctx.cfg.sources["rss"] = {"enabled": True, "feeds": {"Good": "https://good.test/f", "Dead": "https://dead.test/f"}}
    return ctx


def test_rss_gap_is_tracked_per_feed_so_a_dead_feed_never_widens_the_healthy_ones(tmp_path):
    ctx = _rss_ctx(tmp_path, FeedClient(dead={"https://dead.test/f"}))
    with pytest.raises(PartialFailure):
        rss.fetch(ctx)
    assert set(ctx.state.source_gaps) == {"rss:Dead"}

    # Next run: the healthy feed starts at the normal window, only the dead one reaches back to its gap.
    ctx2 = _rss_ctx(tmp_path, FeedClient(dead={"https://dead.test/f"}))
    ctx2.state.source_gaps = ctx.state.source_gaps
    ctx2.state.record_gap("rss:Dead", SINCE - timedelta(days=10), SINCE, "2026-W48")
    assert catch_up_start(ctx2, "rss:Good") == SINCE
    assert catch_up_start(ctx2, "rss:Dead") == SINCE - timedelta(days=10)

    # When the dead feed recovers, its own gap closes and the rest was never touched.
    ctx3 = _rss_ctx(tmp_path, FeedClient(dead=set()))
    ctx3.state.source_gaps = ctx2.state.source_gaps
    items = rss.fetch(ctx3)
    assert ctx3.state.source_gaps == {}
    assert [i.title for i in items] == ["New TTS post", "New TTS post"]


# --- backfill -----------------------------------------------------------------------------------

def test_week_window_matches_the_real_weekly_run():
    since, until = pipeline.week_window("2026-W48")
    assert (since, until) == (datetime(2026, 11, 16, 1, tzinfo=UTC), datetime(2026, 11, 23, 1, tzinfo=UTC))
    assert pipeline.iso_week(until) == "2026-W48"
    with pytest.raises(ValueError, match="YYYY-Www"):
        pipeline.week_window("2026-48")


@pytest.mark.parametrize("label", ["2025-W53", "2026-W1", "2026-W54", "2026-W00", "W48", "2026-W48x"])
def test_week_window_rejects_labels_that_are_not_a_real_iso_week(label):
    with pytest.raises(ValueError, match="YYYY-Www"):
        pipeline.week_window(label)


def test_week_window_accepts_a_53_week_year():
    since, until = pipeline.week_window("2026-W53")
    assert pipeline.iso_week(until) == "2026-W53" and until - since == timedelta(days=7)


def test_parse_moment_accepts_dates_and_timestamps_and_normalises_to_utc():
    assert pipeline.parse_moment("2026-11-16") == datetime(2026, 11, 16, tzinfo=UTC)
    assert pipeline.parse_moment("2026-11-16T01:00") == datetime(2026, 11, 16, 1, tzinfo=UTC)
    assert pipeline.parse_moment("2026-11-16T08:00:00+07:00") == datetime(2026, 11, 16, 1, tzinfo=UTC)
    assert pipeline.parse_moment("2026-11-16T01:00:00Z") == datetime(2026, 11, 16, 1, tzinfo=UTC)


def test_backfill_crawls_only_windowed_sources_with_the_given_window(tmp_path, fake):
    since, until = pipeline.week_window("2026-W48")
    ctx = _ctx(tmp_path, since=since, until=until, week="2026-W48", backfill=True)

    pipeline.crawl(ctx, "2026-W48", WINDOWED_SOURCES)

    assert fake.crawled["arxiv"] == [(since, until)]
    assert "github" not in fake.crawled


def test_backfill_never_records_gaps_even_when_a_source_fails(tmp_path, fake):
    since, until = pipeline.week_window("2026-W48")
    fake.behaviour["arxiv"] = RuntimeError("503")
    fake.behaviour["hf_papers"] = PartialFailure([], ["boom"])
    ctx = _ctx(tmp_path, since=since, until=until, week="2026-W48", backfill=True)

    _, _, warnings = pipeline.crawl(ctx, "2026-W48", WINDOWED_SOURCES)

    assert ctx.state.source_gaps == {}
    assert not any("crawl bù" in w for w in warnings)
    assert any("arxiv" in w for w in warnings)  # the failure itself is still reported


def test_backfill_leaves_an_existing_gap_alone_when_it_fails(tmp_path, fake):
    since, until = pipeline.week_window("2026-W48")
    ctx = _ctx(tmp_path, since=since, until=until, week="2026-W48", backfill=True)
    ctx.state.record_gap("arxiv", since, NOW, "2026-W48")
    before = dict(ctx.state.source_gaps["arxiv"])
    fake.behaviour["arxiv"] = RuntimeError("503")

    pipeline.crawl(ctx, "2026-W48", WINDOWED_SOURCES)

    assert ctx.state.source_gaps["arxiv"] == before


def test_backfill_does_not_extend_by_gaps_but_clears_a_fully_covered_gap(tmp_path, fake):
    since, until = pipeline.week_window("2026-W48")
    ctx = _ctx(tmp_path, since=since, until=until, week="2026-W48", backfill=True)
    ctx.state.record_gap("arxiv", since, until, "2026-W48")
    ctx.state.record_gap("hf_papers", since - timedelta(days=30), NOW, "2026-W40")  # not covered by this window

    pipeline.crawl(ctx, "2026-W48", WINDOWED_SOURCES)

    assert fake.crawled["arxiv"] == [(since, until)]
    assert ctx.state.gap("arxiv") is None
    assert ctx.state.gap("hf_papers") is not None


def test_until_without_since_looks_back_from_until_not_from_now(tmp_path, fake):
    cfg = load_config(Path("config.yaml"))
    cfg.sources = {"arxiv": {"enabled": True}}
    until = datetime(2026, 11, 23, 1, tzinfo=UTC)
    result = pipeline.run(cfg, tmp_path, dry_run=True, until=until)
    assert result.week == "2026-W48"
    assert fake.crawled["arxiv"] == [(until - timedelta(days=cfg.lookback_days), until)]


def test_dry_run_week_backfill_crawls_without_llm_or_writes(tmp_path, fake):
    fake.behaviour["arxiv"] = [_paper("arxiv:9", "Backfilled Speech Paper", datetime(2026, 11, 20, tzinfo=UTC))]
    cfg = load_config(Path("config.yaml"))
    cfg.sources = {"arxiv": {"enabled": True}, "github": {"enabled": True}}
    result = pipeline.run(cfg, tmp_path, dry_run=True, week="2026-W48")
    assert result.week == "2026-W48"
    assert [i.id for i in result.candidates] == ["arxiv:9"]
    assert fake.crawled["arxiv"] == [pipeline.week_window("2026-W48")]
    assert "github" not in fake.crawled
    assert not (tmp_path / "state").exists() and not (tmp_path / "digests").exists()


def test_run_rejects_contradicting_window_arguments(tmp_path):
    cfg = load_config(Path("config.yaml"))
    with pytest.raises(ValueError):
        pipeline.run(cfg, tmp_path, since=datetime(2026, 11, 23, tzinfo=UTC), until=datetime(2026, 11, 16, tzinfo=UTC))
    with pytest.raises(ValueError):
        pipeline.run(cfg, tmp_path, week="2026-W48", since=datetime(2026, 11, 16, tzinfo=UTC))


def test_cli_rejects_bad_backfill_arguments():
    from weekly_paper_digest.__main__ import main

    bad = (
        ["--since", "16/11/2026"], ["--week", "48"], ["--week", "2026-W48", "--since", "2026-11-16"],
        ["--since", "2026-11-16", "--only", "github"], ["--since", "2026-11-16", "--only", ","],
        ["--since", "2026-11-16", "--only", ""], ["--only", "arxiv"],
    )
    for argv in bad:
        with pytest.raises(SystemExit) as caught:
            main(argv)
        assert caught.value.code == 2, argv


# --- backfill merges into the week that already exists --------------------------------------------

def _scored(item, **scores):
    item.scores = {c: scores.get(c, 3) for c in CRITERIA}
    item.total = weighted_total(item.scores, load_config(Path("config.yaml")).weights)
    item.topic, item.fulltext, item.summary = "TTS", True, None
    return item


def _existing_week(root: Path) -> list[Item]:
    """A W48 that was built without arXiv: a GitHub repo and an HF model are in its top picks."""
    cfg = load_config(Path("config.yaml"))
    repo = _scored(_paper("gh:a/b", "A TTS Repo", kind="repo", source="GitHub"), novelty=5, technical=5)
    model = _scored(_paper("hf-model:x/y", "A TTS Model", kind="model", source="HF Models"), novelty=4)
    blog = _scored(_paper("url:https://b.test/p", "A Blog Post", kind="blog", source="Blog"), novelty=2)
    items = [repo, model, blog]
    top = sorted(items, key=lambda i: -i.total)[:2]
    since, until = pipeline.week_window("2026-W48")
    stats = {"crawled · arxiv": 0, "crawled · github": 31, "sau dedup": 100}
    (root / "data").mkdir(parents=True)
    save_run(root / "data" / "2026-W48.json", cfg, "2026-W48", since, until, items, top, stats, ["arxiv: 429"])
    (root / "digests").mkdir()
    (root / "digests" / "2026-W48.md").write_text("old digest", encoding="utf-8")
    state = State(path=root / "state" / "seen.json")
    state.mark_published(top, "2026-W48")
    state.mark_published([_paper("arxiv:old", "Earlier Week")], "2026-W47")
    state.save()
    return items


@pytest.fixture
def merged_run(tmp_path, fake, monkeypatch):
    """Runs the pipeline for real up to the LLM, which is replaced by fakes (no network, no cost)."""
    existing = _existing_week(tmp_path)
    fake.behaviour["arxiv"] = [
        _paper("arxiv:new", "Brand New TTS Paper", datetime(2026, 11, 18, tzinfo=UTC)),
        _paper("arxiv:old", "Earlier Week", datetime(2026, 11, 18, tzinfo=UTC)),  # published in W47: stays out
    ]
    triaged, analysed = [], []

    def fake_triage(llm, cfg, items):
        triaged.extend(i.id for i in items)
        for i in items:
            i.promise, i.topic = 4, "TTS"
        return items, []

    def fake_analyze(llm, cfg, client, items):
        analysed.extend(i.id for i in items)
        return [_scored(i, novelty=5, technical=5, evidence=5, impact=5, credibility=5) for i in items]

    monkeypatch.setattr(pipeline, "LLM", lambda: object())
    monkeypatch.setattr(pipeline, "triage", fake_triage)
    monkeypatch.setattr(pipeline, "analyze", fake_analyze)
    cfg = load_config(Path("config.yaml"))
    cfg.sources = {"arxiv": {"enabled": True}, "github": {"enabled": True}}
    result = pipeline.run(cfg, tmp_path, week="2026-W48")
    return tmp_path, existing, result, triaged, analysed


def test_backfill_merges_into_the_existing_week_without_dropping_any_item(merged_run):
    root, existing, result, triaged, analysed = merged_run
    data = json.loads((root / "data" / "2026-W48.json").read_text(encoding="utf-8"))
    ids = [r["id"] for r in data["items"]]
    assert set(ids) == {"gh:a/b", "hf-model:x/y", "url:https://b.test/p", "arxiv:new"}
    assert len(ids) == len(set(ids))
    # Old rows keep their analyses; only new items were triaged and paid for.
    assert triaged == analysed == ["arxiv:new"]
    old_repo = next(r for r in data["items"] if r["id"] == "gh:a/b")
    assert old_repo["scores"] == existing[0].scores and old_repo["kind"] == "repo"
    # Re-ranked together: the new all-5 paper takes #1 and pushes the blog out of nothing.
    ranks = {r["id"]: r["rank"] for r in data["items"]}
    assert ranks["arxiv:new"] == 1 and ranks["gh:a/b"] == 2 and ranks["hf-model:x/y"] == 3
    assert sorted(r for r in ranks.values() if r) == [1, 2, 3, 4]
    assert [r["rank"] for r in data["items"]] == sorted(r["rank"] for r in data["items"])


def test_backfill_merge_keeps_digest_stats_warnings_and_window_consistent(merged_run):
    root, _, result, _, _ = merged_run
    data = json.loads((root / "data" / "2026-W48.json").read_text(encoding="utf-8"))
    digest = (root / "digests" / "2026-W48.md").read_text(encoding="utf-8")
    for title in ("Brand New TTS Paper", "A TTS Repo", "A TTS Model", "A Blog Post"):
        assert title in digest
    # arXiv was re-crawled (+2 candidates); GitHub has no date window, so its earlier count stands.
    assert data["stats"]["crawled · github"] == 31 and data["stats"]["crawled · arxiv"] == 2
    assert data["warnings"][0] == "arxiv: 429" and "Backfill" in data["warnings"][-1]
    since, until = pipeline.week_window("2026-W48")
    assert datetime.fromisoformat(data["since"]) == since and datetime.fromisoformat(data["generated_at"]) == until
    assert result.week == "2026-W48"


def test_backfill_merge_keeps_seen_state_consistent_with_the_new_top(merged_run):
    root, _, _, _, _ = merged_run
    seen = json.loads((root / "state" / "seen.json").read_text(encoding="utf-8"))["seen"]
    data = json.loads((root / "data" / "2026-W48.json").read_text(encoding="utf-8"))
    published_now = {r["id"] for r in data["items"] if r["rank"]}
    assert {k for k, v in seen.items() if v == "2026-W48" and not k.startswith("title:")} == published_now
    assert seen["arxiv:old"] == "2026-W47"
    assert json.loads((root / "state" / "seen.json").read_text(encoding="utf-8"))["source_gaps"] == {}


def test_backfill_refuses_when_a_digest_exists_without_its_data(tmp_path):
    cfg = load_config(Path("config.yaml"))
    (tmp_path / "digests").mkdir()
    (tmp_path / "digests" / "2026-W48.md").write_text("only the digest", encoding="utf-8")
    with pytest.raises(FileExistsError, match="2026-W48"):
        pipeline.run(cfg, tmp_path, week="2026-W48")
    assert (tmp_path / "digests" / "2026-W48.md").read_text(encoding="utf-8") == "only the digest"


# --- round 2: weeks that already hold an item, gap coverage, stats ------------------------------------

def test_backfill_skips_items_another_week_already_analysed_even_if_unranked(tmp_path, fake, monkeypatch):
    """The real case: arxiv:2611.30157 sits unranked in W49 yet is published inside W48's window."""
    _existing_week(tmp_path)
    cfg = load_config(Path("config.yaml"))
    cfg.sources = {"arxiv": {"enabled": True}}
    other = _scored(_paper("arxiv:w49", "Seen Only In The Next Week", datetime(2026, 11, 23, tzinfo=UTC)))
    since, until = pipeline.week_window("2026-W49")
    save_run(tmp_path / "data" / "2026-W49.json", cfg, "2026-W49", since, until, [other], [], {}, [])  # unranked
    fake.behaviour["arxiv"] = [
        _paper("arxiv:w49", "Seen Only In The Next Week", datetime(2026, 11, 23, tzinfo=UTC)),
        _paper("arxiv:fresh", "Truly New", datetime(2026, 11, 20, tzinfo=UTC)),
    ]
    analysed = []

    def fake_analyze(llm, cfg, client, items):
        analysed.extend(i.id for i in items)
        return [_scored(i, novelty=5, technical=5, evidence=5, impact=5, credibility=5) for i in items]

    monkeypatch.setattr(pipeline, "LLM", lambda: object())
    monkeypatch.setattr(pipeline, "triage", lambda llm, cfg, items: (items, []))
    monkeypatch.setattr(pipeline, "analyze", fake_analyze)

    pipeline.run(cfg, tmp_path, week="2026-W48")

    ids = {r["id"] for r in json.loads((tmp_path / "data" / "2026-W48.json").read_text(encoding="utf-8"))["items"]}
    assert analysed == ["arxiv:fresh"] and "arxiv:w49" not in ids and "arxiv:fresh" in ids
    stats = json.loads((tmp_path / "data" / "2026-W48.json").read_text(encoding="utf-8"))["stats"]
    assert stats["bỏ qua (đã có ở tuần khác)"] == 1


def test_backfilled_week_still_builds_the_site_when_the_next_week_holds_the_same_paper(tmp_path, fake, monkeypatch):
    """Real data: UUBench is unranked in W49 and would be #1 of a backfilled W48 if it were let in."""
    from weekly_paper_digest.site.build import Site

    repo = Path(__file__).resolve().parents[1]
    for rel in ("data", "digests"):
        shutil.copytree(repo / rel, tmp_path / rel, ignore=shutil.ignore_patterns("2026-W5*", "2026-W4[0-6]*"))
    (tmp_path / "state").mkdir()
    shutil.copy(repo / "state" / "seen.json", tmp_path / "state" / "seen.json")
    if (repo / "state" / "citations.json").exists():
        shutil.copy(repo / "state" / "citations.json", tmp_path / "state" / "citations.json")
    w49 = json.loads((tmp_path / "data" / "2026-W49.json").read_text(encoding="utf-8"))
    uubench = next(r for r in w49["items"] if r["id"] == "arxiv:2611.30157")
    assert uubench["rank"] is None, "precondition: the paper is unranked in W49"

    fake.behaviour["arxiv"] = [_paper(uubench["id"], uubench["title"], datetime.fromisoformat(uubench["published"]))]
    monkeypatch.setattr(pipeline, "LLM", lambda: object())
    monkeypatch.setattr(pipeline, "triage", lambda llm, cfg, items: (items, []))
    monkeypatch.setattr(
        pipeline, "analyze",
        lambda llm, cfg, client, items: [_scored(i, novelty=5, technical=5, evidence=5, impact=5, credibility=5) for i in items],
    )
    cfg = load_config(Path("config.yaml"))
    cfg.sources = {"arxiv": {"enabled": True}}
    expected_count = len(json.loads((tmp_path / "data" / "2026-W48.json").read_text(encoding="utf-8"))["items"])

    pipeline.run(cfg, tmp_path, week="2026-W48")
    out = tmp_path / "site"
    Site(load_config(Path("config.yaml")), tmp_path, out).build()

    w48 = json.loads((tmp_path / "data" / "2026-W48.json").read_text(encoding="utf-8"))
    assert uubench["id"] not in {r["id"] for r in w48["items"]} and len(w48["items"]) == expected_count
    page = (out / "digest" / "2026-W48.html").read_text(encoding="utf-8")
    assert 'dispatch-rank num">None' not in page


def test_week_backfill_clears_the_gap_the_real_cron_run_recorded_seconds_after_the_nominal_hour(tmp_path, fake):
    cron_since = datetime(2026, 11, 16, 1, 0, 2, 162774, tzinfo=UTC)
    cron_end = datetime(2026, 11, 23, 1, 0, 2, 162774, tzinfo=UTC)
    state = State(path=tmp_path / "state" / "seen.json")
    state.record_gap("arxiv", cron_since, cron_end, "2026-W48")
    state.save()
    cfg = load_config(Path("config.yaml"))
    cfg.sources = {"arxiv": {"enabled": True}}
    (tmp_path / "data").mkdir()
    save_run(tmp_path / "data" / "2026-W48.json", cfg, "2026-W48", cron_since, cron_end, [], [], {}, [])

    pipeline.run(cfg, tmp_path, week="2026-W48", dry_run=True)
    assert fake.crawled["arxiv"] == [(datetime(2026, 11, 16, 1, tzinfo=UTC), cron_end)]  # union of both windows

    # dry runs never save the state: run the crawl step itself to see the gap settle
    ctx = _ctx(tmp_path, since=datetime(2026, 11, 16, 1, tzinfo=UTC), until=cron_end, week="2026-W48", backfill=True)
    ctx.state = State.load(tmp_path / "state" / "seen.json")
    pipeline.crawl(ctx, "2026-W48", WINDOWED_SOURCES)
    assert ctx.state.gap("arxiv") is None


def test_explicit_since_until_stay_exactly_as_given_even_when_the_week_exists(tmp_path, fake):
    cfg = load_config(Path("config.yaml"))
    cfg.sources = {"arxiv": {"enabled": True}}
    (tmp_path / "data").mkdir()
    since, until = pipeline.week_window("2026-W48")
    save_run(tmp_path / "data" / "2026-W48.json", cfg, "2026-W48", since - timedelta(days=7), until + timedelta(days=1), [], [], {}, [])
    window = (datetime(2026, 11, 20, tzinfo=UTC), datetime(2026, 11, 22, tzinfo=UTC))
    pipeline.run(cfg, tmp_path, dry_run=True, since=window[0], until=window[1])
    assert fake.crawled["arxiv"] == [window]


def test_merged_stats_keep_funnel_order_and_do_not_double_count():
    from weekly_paper_digest.store import merge_stats

    previous = {"crawled · arxiv": 0, "crawled · hf_papers": 223, "sau dedup": 389,
                "qua keyword filter (chưa từng đăng)": 70, "LLM triage: liên quan": 38, "phân tích + chấm điểm full-text": 28}
    new = {"crawled · arxiv": 167, "crawled · hf_papers": 223, "sau dedup": 400,
           "qua keyword filter (chưa từng đăng)": 75, "bỏ qua (đã có ở tuần khác)": 3,
           "chưa có trong tuần đã dựng": 9, "LLM triage: liên quan": 4, "phân tích + chấm điểm full-text": 4}
    merged = merge_stats(previous, new)
    assert list(merged)[:6] == list(previous)  # original funnel order first, new keys after
    assert merged["crawled · arxiv"] == 167 and merged["crawled · hf_papers"] == 223  # re-crawl replaces
    assert merged["sau dedup"] == 389 and merged["qua keyword filter (chưa từng đăng)"] == 70  # original funnel stays
    assert merged["LLM triage: liên quan"] == 42 and merged["phân tích + chấm điểm full-text"] == 32  # new work adds
    assert merge_stats(merge_stats(previous, new), {**new, "LLM triage: liên quan": 0, "phân tích + chấm điểm full-text": 0}) == merged  # idempotent


def test_backfill_telemetry_keys_have_english_labels():
    from weekly_paper_digest.site.build import TELEMETRY_FUNNEL_LABELS

    for key in ("bỏ qua (đã có ở tuần khác)", "chưa có trong tuần đã dựng"):
        assert key in TELEMETRY_FUNNEL_LABELS


def test_merged_digest_uses_the_weeks_own_models_and_warns_with_the_real_backfill_window(merged_run):
    root, _, _, _, _ = merged_run
    digest = (root / "digests" / "2026-W48.md").read_text(encoding="utf-8")
    data = json.loads((root / "data" / "2026-W48.json").read_text(encoding="utf-8"))
    assert ", ".join(f"{k}={v}" for k, v in data["models"].items()) in digest
    assert "Backfill 2026-11-16 01:00 → 2026-11-23 01:00 UTC" in data["warnings"][-1]


def test_rerunning_the_same_backfill_does_not_stack_warnings_or_inflate_stats(merged_run, monkeypatch):
    root, _, _, _, _ = merged_run
    first = json.loads((root / "data" / "2026-W48.json").read_text(encoding="utf-8"))
    cfg = load_config(Path("config.yaml"))
    cfg.sources = {"arxiv": {"enabled": True}}
    pipeline.run(cfg, root, week="2026-W48")
    second = json.loads((root / "data" / "2026-W48.json").read_text(encoding="utf-8"))
    assert second["items"] == first["items"]
    assert second["stats"]["LLM triage: liên quan"] == first["stats"]["LLM triage: liên quan"]
    assert len([w for w in second["warnings"] if w.startswith("Backfill")]) == len([w for w in first["warnings"] if w.startswith("Backfill")]) + 1


def test_run_rejects_unwindowed_only_sources(tmp_path):
    cfg = load_config(Path("config.yaml"))
    with pytest.raises(ValueError, match="only accepts"):
        pipeline.run(cfg, tmp_path, dry_run=True, week="2026-W48", only=frozenset({"github"}))
