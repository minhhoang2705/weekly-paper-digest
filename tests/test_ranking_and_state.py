from pathlib import Path

from weekly_paper_digest.models import Item
from weekly_paper_digest.ranking import dedupe, rank_labels, top_k, weighted_total
from weekly_paper_digest.state import State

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


def test_dedupe_keeps_same_repo_name_from_unrelated_owners_apart():
    model = _item("hf-model:alice/parakeet-redux", title="alice/parakeet-redux", kind="model")
    repo = _item("gh:bob/parakeet-redux", title="bob/parakeet-redux", kind="repo", url="https://github.com/bob/parakeet-redux")
    # A shared word prefix is not an owner relation: `meta` is not `metavoice`.
    repo2 = _item("gh:metavoice/tts", title="metavoice/tts", kind="repo", url="https://github.com/metavoice/tts")
    model2 = _item("hf-model:meta/tts", title="meta/tts", kind="model")
    assert len(dedupe([model, repo, model2, repo2])) == 4


def test_dedupe_merges_model_whose_card_links_the_repo():
    model = _item("hf-model:moondream/parakeet-redux", title="moondream/parakeet-redux", kind="model",
                  code_url="https://github.com/vikhyat/parakeet-redux")
    repo = _item("gh:vikhyat/parakeet-redux", title="vikhyat/parakeet-redux", kind="repo",
                 url="https://github.com/vikhyat/parakeet-redux")
    assert len(dedupe([model, repo])) == 1


def test_tied_totals_rank_deterministically_and_display_as_ties():
    a, b, c = _scored("b-item", evidence=3), _scored("a-item", evidence=3), _scored("c-item", evidence=3)
    a.total = b.total = c.total = 70.0
    strong = _scored("z-item", evidence=5)
    strong.total = 70.0
    first = [i.id for i in top_k([a, b, c, strong], 4)]
    assert first == ["z-item", "a-item", "b-item", "c-item"]            # evidence, then id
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


def test_analysis_is_reused_by_id_with_its_scores(tmp_path: Path):
    state = State.load(tmp_path / "seen.json")
    done = _scored("gh:x/y", novelty=5)
    done.topic, done.promise, done.analyzed_week, done.summary = "ASR", 4, "2026-W40", {"tldr": "t"}
    state.store_analysis(done)

    later = State.load(tmp_path / "seen.json")
    again = _item("gh:x/y", title="x/y")          # re-crawled next week, unanalyzed
    assert later.reuse_analysis(again, {"ASR": "..."})
    assert again.scores == done.scores and again.analyzed_week == "2026-W40" and again.topic == "ASR"
    assert not later.reuse_analysis(_item("gh:other/z"), {"ASR": "..."})
    # A topic dropped from the config invalidates the old analysis.
    assert not later.reuse_analysis(_item("gh:x/y"), {"TTS": "..."})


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
