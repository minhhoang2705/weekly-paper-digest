from datetime import datetime, timezone
from pathlib import Path

import httpx

from weekly_paper_digest.config import load_config
from weekly_paper_digest.models import Item
from weekly_paper_digest.ranking import dedupe, rank_labels, top_k, weighted_total
from weekly_paper_digest.sources import WINDOWED_SOURCES, SourceContext, paperswithcode
from weekly_paper_digest.state import State
from weekly_paper_digest.store import item_from_row, load_week, save_run

WEIGHTS = {"novelty": 25, "technical": 20, "evidence": 20, "impact": 20, "credibility": 15}


def _item(id_, title="T", kind="paper", **kw):
    return Item(id=id_, kind=kind, title=title, url=kw.pop("url", "u"), sources=[kw.pop("source", "s")], **kw)


def _scored(id_, **scores):
    item = _item(id_, title=id_)
    item.scores = {c: scores.get(c, 3) for c in WEIGHTS}
    item.total = weighted_total(item.scores, WEIGHTS)
    return item


def test_weighted_total_bounds():
    assert weighted_total({c: 1 for c in WEIGHTS}, WEIGHTS) == 0.0
    assert weighted_total({c: 5 for c in WEIGHTS}, WEIGHTS) == 100.0


def test_weights_decide_ranking():
    novel = _scored("novel", novelty=5, credibility=1)       # heavy weight up, light weight down
    credible = _scored("credible", novelty=1, credibility=5)
    assert [i.id for i in top_k([credible, novel], 2)] == ["novel", "credible"]


def test_top_k_skips_unscored_and_truncates():
    items = [_scored(f"p{n}", novelty=1 + n % 5) for n in range(12)] + [_item("unscored")]
    top = top_k(items, 10)
    assert len(top) == 10 and all(i.scores for i in top)
    assert [i.total for i in top] == sorted((i.total for i in top), reverse=True)


def test_dedupe_merges_arxiv_and_hf_signals():
    arxiv = _item("arxiv:2509.1", title="Fast ASR", source="arXiv", abstract="short")
    hf = _item("arxiv:2509.1", title="Fast ASR", source="HF Daily Papers", abstract="a longer abstract",
               signals={"hf_upvotes": 42}, code_url="https://github.com/x/y")
    [merged] = dedupe([arxiv, hf])
    assert merged.sources == ["arXiv", "HF Daily Papers"]
    assert merged.signals["hf_upvotes"] == 42 and merged.code_url and merged.abstract == "a longer abstract"


def test_dedupe_by_title_prefers_arxiv_identity():
    isca = _item("isca:interspeech_2026/x", title="Streaming TTS, Revisited!", source="ISCA Archive",
                 signals={"venue": "Proc. Interspeech 2026"})
    arxiv = _item("arxiv:2606.9", title="Streaming TTS revisited", source="arXiv")
    [merged] = dedupe([isca, arxiv])
    assert merged.id == "arxiv:2606.9"
    assert merged.signals["venue"] == "Proc. Interspeech 2026"


def test_dedupe_merges_hf_model_and_github_repo_of_one_project():
    model = _item("hf-model:oruk/orukeet", title="oruk/orukeet", kind="model", source="HF Models",
                  signals={"hf_likes": 300})
    repo = _item("gh:oruk-ai/orukeet", title="Oruk-AI/orukeet", kind="repo", source="GitHub",
                 url="https://github.com/Oruk-AI/orukeet", signals={"github_stars": 900})
    [merged] = dedupe([model, repo])
    assert merged.sources == ["HF Models", "GitHub"]
    assert merged.signals["hf_likes"] == 300 and merged.signals["github_stars"] == 900

    # Unrelated owners merge only when the model card links that exact GitHub repo.
    unrelated = _item("hf-model:alice/demo", title="alice/demo", kind="model", source="HF Models")
    other = _item("gh:bob/demo", title="bob/demo", kind="repo", source="GitHub", url="https://github.com/bob/demo")
    assert len(dedupe([unrelated, other])) == 2
    unrelated.code_url = "https://github.com/bob/demo"
    assert len(dedupe([unrelated, other])) == 1

    # Shared substring without a word boundary ("meta" vs "metavoice") is not a related owner.
    a = _item("hf-model:meta/speech", title="meta/speech", kind="model", source="HF Models")
    b = _item("gh:metavoice/speech", title="metavoice/speech", kind="repo", source="GitHub",
              url="https://github.com/metavoice/speech")
    assert len(dedupe([a, b])) == 2


def test_top_k_is_deterministic_on_ties_and_rank_labels_show_ties():
    a = _scored("arxiv:a", novelty=4, technical=4, evidence=3, impact=4, credibility=4)
    b = _scored("arxiv:b", novelty=4, technical=4, evidence=4, impact=3, credibility=4)  # same total, higher evidence
    c = _scored("arxiv:c", novelty=4, technical=4, evidence=3, impact=4, credibility=4)  # tied with a on everything
    strong = _scored("arxiv:top", novelty=5, technical=5, evidence=5, impact=5, credibility=5)
    first = [i.id for i in top_k([c, a, b, strong], 4)]
    assert first == ["arxiv:top", "arxiv:b", "arxiv:a", "arxiv:c"]
    assert [i.id for i in top_k([c, strong, b, a], 4)] == first        # input order is irrelevant
    assert rank_labels([91.3, 91.3, 87.5, 70.0, 70.0]) == ["=1", "=1", "3", "=4", "=4"]


def test_state_excludes_earlier_weeks_but_not_current(tmp_path: Path):
    path = tmp_path / "seen.json"
    state = State.load(path)
    state.mark_published([_item("arxiv:1", title="Old Paper")], "2026-W39")
    state.save("2026-W39")

    state = State.load(path)
    assert state.is_seen(_item("arxiv:1", title="Old Paper"), "2026-W40")
    # Same work reached via a different source is still recognized by title.
    assert state.is_seen(_item("url:blog/old", title="Old paper"), "2026-W40")
    # Re-running the week that published it must reproduce, not exclude, its picks.
    assert not state.is_seen(_item("arxiv:1", title="Old Paper"), "2026-W39")


def test_same_week_rerun_replaces_that_weeks_published_items(tmp_path: Path):
    a, b, c = (_item(f"arxiv:{n}", title=f"Paper {n}") for n in "abc")
    state = State.load(tmp_path / "seen.json")
    state.mark_published([a, b], "2026-W40")
    state.mark_published([b, c], "2026-W40")   # the rerun picked a different top
    assert not state.is_seen(a, "2026-W41")
    assert state.is_seen(b, "2026-W41") and state.is_seen(c, "2026-W41")


def test_mark_published_replace_false_keeps_bumped_items_while_replace_true_replaces(tmp_path: Path):
    a, b, c = (_item(f"arxiv:{n}", title=f"Paper {n}") for n in "abc")
    state = State.load(tmp_path / "seen.json")
    state.mark_published([a, b], "2026-W40")
    state.mark_published([b, c], "2026-W40", replace=False)  # backfill bumped `a` out of top
    assert state.is_seen(a, "2026-W41")
    assert state.is_seen(b, "2026-W41") and state.is_seen(c, "2026-W41")

    state.mark_published([b, c], "2026-W40", replace=True)   # normal rerun replaces
    assert not state.is_seen(a, "2026-W41")
    assert state.is_seen(b, "2026-W41") and state.is_seen(c, "2026-W41")


def test_analysis_is_reused_by_id_with_its_scores(tmp_path: Path):
    state = State.load(tmp_path / "seen.json")
    done = _scored("gh:x/y", novelty=5)
    done.topic, done.promise, done.analyzed_week, done.summary = "ASR", 4, "2026-W40", {"tldr": "t"}
    state.store_analysis(done)

    later = State.load(tmp_path / "seen.json")
    again = _item("gh:x/y", title="x/y")          # re-crawled next week, unanalyzed
    assert later.reuse_analysis(again, {"ASR": "..."}, "2026-W41")
    assert again.scores == done.scores and again.analyzed_week == "2026-W40" and again.topic == "ASR"
    assert not later.reuse_analysis(_item("gh:other/z"), {"ASR": "..."}, "2026-W41")
    # A topic dropped from the config invalidates the old analysis.
    assert not later.reuse_analysis(_item("gh:x/y"), {"TTS": "..."}, "2026-W41")


def test_isca_backlog_offers_each_item_once_and_reruns_reproduce(tmp_path: Path):
    path = tmp_path / "seen.json"
    state = State.load(path)
    papers = [_item(f"isca:v/{n}", title=f"P{n}", promise=p) for n, p in (("a", 3), ("b", 5), ("c", 4))]
    state.add_backlog(papers, "2026-W40")
    assert state.feed_backlog("2026-W40", 2) == []     # never fed back into the week that added it
    state.add_backlog(papers[:2], "2026-W40")          # a rerun's additions replace the first run's
    assert set(state.backlog) == {"isca:v/a", "isca:v/b"}
    state.add_backlog(papers, "2026-W40")
    state.save("2026-W40")

    state = State.load(path)
    assert [i.id for i in state.feed_backlog("2026-W41", 2)] == ["isca:v/b", "isca:v/c"]   # promise first
    assert [i.id for i in state.feed_backlog("2026-W41", 2)] == ["isca:v/b", "isca:v/c"]   # same-week rerun
    state.save("2026-W41")

    state = State.load(path)
    assert [i.id for i in state.feed_backlog("2026-W42", 2)] == ["isca:v/a"]
    state.save("2026-W42")
    assert State.load(path).feed_backlog("2026-W43", 2) == []


def test_state_save_without_week_preserves_waiting_isca_backlog(tmp_path: Path):
    path = tmp_path / "seen.json"
    state = State.load(path)
    papers = [_item("isca:v/a", title="Pa", promise=4), _item("isca:v/b", title="Pb", promise=5)]
    state.add_backlog(papers, "2026-W40")
    state.save("2026-W40")

    reloaded = State.load(path)
    reloaded.save()  # e.g. backfill save without week must not drop waiting backlog entries
    after = State.load(path)
    assert set(after.backlog) == {"isca:v/a", "isca:v/b"}
    assert [i.id for i in after.feed_backlog("2026-W41", 2)] == ["isca:v/b", "isca:v/a"]


def test_rank_labels_mark_ties_with_equals_and_skip_ranks_like_competition_ranking():
    assert rank_labels([90.0, 80.0, 70.0]) == ["1", "2", "3"]
    assert rank_labels([90.0, 90.0, 80.0, 70.0, 70.0, 60.0]) == ["=1", "=1", "3", "=4", "=4", "6"]
    assert rank_labels([75.0, 75.0, 75.0]) == ["=1", "=1", "=1"]
    assert rank_labels([]) == []


def test_state_roundtrips_source_gaps_and_loads_files_written_before_they_existed(tmp_path: Path):
    path = tmp_path / "seen.json"
    path.write_text('{"seen": {"arxiv:1": "2026-W40"}, "isca_volumes": {}}', encoding="utf-8")
    state = State.load(path)
    assert state.source_gaps == {}

    lo, hi = datetime(2026, 11, 16, tzinfo=timezone.utc), datetime(2026, 11, 23, tzinfo=timezone.utc)
    state.record_gap("arxiv", lo, hi, "2026-W48")
    state.save()
    assert State.load(path).gap("arxiv") == (lo, hi)
    assert State.load(path).seen == {"arxiv:1": "2026-W40"}


def test_save_run_and_item_from_row_preserve_found_and_published(tmp_path: Path):
    cfg = load_config(Path("config.yaml"))
    published = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    found = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
    item = _scored("arxiv:2611.99999", novelty=5)
    item.published = published
    item.found = found
    item.analyzed_week = "2026-W48"

    data_path = tmp_path / "2026-W48.json"
    since = datetime(2026, 11, 16, 1, 0, tzinfo=timezone.utc)
    now = datetime(2026, 11, 23, 1, 0, tzinfo=timezone.utc)
    save_run(data_path, cfg, "2026-W48", since, now, [item], [item], {}, [])

    run = load_week(data_path)
    restored = item_from_row(run["items"][0])
    assert restored.published == published
    assert restored.found == found
    assert restored.analyzed_week == "2026-W48"


def test_paperswithcode_respects_window_end_and_is_windowed(tmp_path: Path):
    assert "paperswithcode" in WINDOWED_SOURCES

    asked: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(dict(request.url.params))
        return httpx.Response(200, json={
            "results": [
                {"id": "p-in", "arxiv_id": "2611.00001", "title": "In Window", "published": "2026-11-23T00:30:00Z"},
                {"id": "p-out", "arxiv_id": "2611.00002", "title": "After Window", "published": "2026-11-23T05:00:00Z"},
            ],
            "next_page": None,
        })

    cfg = load_config(Path("config.yaml"))
    since = datetime(2026, 11, 16, 1, 0, tzinfo=timezone.utc)
    until = datetime(2026, 11, 23, 1, 0, tzinfo=timezone.utc)
    now = datetime(2026, 12, 1, 1, 0, tzinfo=timezone.utc)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    ctx = SourceContext(client=client, cfg=cfg, since=since, now=now, week="2026-W48",
                        state=State(path=tmp_path / "seen.json"), until=until, backfill=True)
    items = paperswithcode.fetch(ctx)
    assert [i.id for i in items] == ["arxiv:2611.00001"]
    assert asked == [{
        "start_date": "2026-11-16",
        "end_date": "2026-11-23",
        "order_by": "date_published",
        "include_resources": "true",
        "page_size": str(cfg.source("paperswithcode")["page_size"]),
        "page": "1",
    }]
