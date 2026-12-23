"""Unread items from the pipeline to the site, the blind page, and the reader-facing suggestions."""
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from weekly_paper_digest import pipeline
from weekly_paper_digest.config import load_config
from weekly_paper_digest.models import CRITERIA, Item
from weekly_paper_digest.ranking import weighted_total
from weekly_paper_digest.site.build import Site
from weekly_paper_digest.site.voting import starter_sample, suggestions, weekly_vote_items
from weekly_paper_digest.store import load_runs, save_run
from weekly_paper_digest.votes import save_votes

UTC = timezone.utc
WEEK = "2026-W48"


def _paper(item_id, title=None, abstract="neural TTS speech synthesis"):
    return Item(
        id=item_id, kind="paper", title=title or f"Paper {item_id}", url=f"https://arxiv.org/abs/{item_id[6:]}",
        sources=["arXiv"], published=datetime(2026, 11, 18, tzinfo=UTC), abstract=abstract,
    )


@pytest.fixture
def llm(monkeypatch):
    """The pipeline for real, with fake sources and LLM stages: no network, no cost."""
    crawled: list[Item] = []
    analysed: list[str] = []

    def fake_triage(_llm, cfg, items):
        for n, item in enumerate(sorted(items, key=lambda i: i.id)):
            item.promise, item.topic = max(1, 5 - n), "TTS"
        return items, []

    def fake_analyze(_llm, cfg, client, items):
        for item in items:
            item.scores = {c: 3 for c in CRITERIA}
            item.total = weighted_total(item.scores, cfg.weights)
            item.summary, item.fulltext = None, True
            analysed.append(item.id)
        return items

    monkeypatch.setattr(pipeline, "LLM", lambda: object())
    monkeypatch.setattr(pipeline, "triage", fake_triage)
    monkeypatch.setattr(pipeline, "analyze", fake_analyze)
    monkeypatch.setattr(
        pipeline, "registry",
        lambda: {"arxiv": lambda ctx: [Item.from_json(i.to_json()) for i in crawled]},
    )
    return crawled, analysed


def _config(shortlist_size):
    cfg = load_config(Path("config.yaml"))
    cfg.sources = {"arxiv": {"enabled": True}}
    cfg.shortlist_size, cfg.top_k = shortlist_size, 1
    return cfg


def _data(root):
    return json.loads((root / "data" / f"{WEEK}.json").read_text(encoding="utf-8"))


def test_relevant_items_that_miss_the_shortlist_are_stored_as_unread(tmp_path, llm):
    crawled, _ = llm
    crawled += [_paper(f"arxiv:{n}") for n in (1, 2, 3)]
    pipeline.run(_config(1), tmp_path, week=WEEK)
    data = _data(tmp_path)
    assert [r["id"] for r in data["items"]] == ["arxiv:1"]
    assert data["unread"] == [
        {
            "id": f"arxiv:{n}", "kind": "paper", "title": f"Paper arxiv:{n}", "url": f"https://arxiv.org/abs/{n}",
            "abstract": "neural TTS speech synthesis", "topic": "TTS", "promise": promise,
        }
        for n, promise in ((2, 4), (3, 3))
    ]


def test_backfill_merges_unread_and_drops_what_has_since_been_analysed(tmp_path, llm):
    crawled, analysed = llm
    crawled += [_paper(f"arxiv:{n}") for n in (1, 2, 3)]
    pipeline.run(_config(1), tmp_path, week=WEEK)

    # arxiv:2 comes back and now gets read; arxiv:4 is new and misses; arxiv:3 is not crawled again.
    crawled[:] = [_paper("arxiv:2"), _paper("arxiv:4")]
    analysed.clear()
    pipeline.run(_config(1), tmp_path, week=WEEK)

    data = _data(tmp_path)
    assert analysed == ["arxiv:2"]
    assert {r["id"] for r in data["items"]} == {"arxiv:1", "arxiv:2"}
    assert [r["id"] for r in data["unread"]] == ["arxiv:4", "arxiv:3"]   # by promise


def test_backfill_drops_an_unread_entry_that_another_week_analysed(tmp_path, llm):
    crawled, _ = llm
    crawled += [_paper(f"arxiv:{n}") for n in (1, 2)]
    pipeline.run(_config(1), tmp_path, week=WEEK)
    later = _paper("arxiv:2")
    later.scores, later.total, later.topic = {c: 3 for c in CRITERIA}, 50.0, "TTS"
    since, until = pipeline.week_window("2026-W49")
    save_run(tmp_path / "data" / "2026-W49.json", _config(1), "2026-W49", since, until, [later], [later], {}, [])

    crawled[:] = []
    pipeline.run(_config(1), tmp_path, week=WEEK)
    assert _data(tmp_path)["unread"] == []


@pytest.mark.parametrize("old, new", [
    ({"id": "arxiv:2"}, {"id": "arxiv:2", "title": "Renamed"}),                      # same id
    ({"id": "arxiv:2", "title": "Old title"}, {"id": "arxiv:3", "merged_ids": ["arxiv:2"]}),
    ({"id": "arxiv:2", "merged_ids": ["arxiv:3"], "title": "Old title"}, {"id": "arxiv:3"}),
    ({"id": "arxiv:2", "title": "Same Title"}, {"id": "arxiv:3", "title": "same title"}),
])
def test_backfill_keeps_only_the_newest_record_of_an_unread_item(tmp_path, old, new):
    cfg = _config(1)
    since, until = pipeline.week_window(WEEK)
    path = tmp_path / "data" / f"{WEEK}.json"
    rows = []
    for spec in (old, new):
        item = _paper(spec["id"], spec.get("title"))
        item.merged_ids, item.promise = spec.get("merged_ids", []), 3
        rows.append(item)
    save_run(path, cfg, WEEK, since, until, [], [], {}, [], unread=[rows[0], _paper("arxiv:9")])
    save_run(path, cfg, WEEK, since, until, [], [], {}, [], kept=_data(tmp_path), unread=[rows[1]])
    unread = {r["id"]: r for r in _data(tmp_path)["unread"]}
    assert set(unread) == {new["id"], "arxiv:9"}
    assert unread[new["id"]]["title"] == rows[1].title


def test_a_down_vote_under_a_merged_id_keeps_the_item_out_of_the_suggestions():
    items = [
        {"id": "arxiv:1", "merged_ids": ["hf-model:a/b"], "rank": None, "fit": 0.9, "total": 50.0},
        {"id": "arxiv:2", "rank": None, "fit": 0.1, "total": 50.0},
    ]
    down = {"hf-model:a/b": {"vote": -1, "issue": 2, "at": None}}
    assert [i["id"] for i in suggestions(items, down)] == ["arxiv:2"]
    newer_up = {**down, "arxiv:1": {"vote": 1, "issue": 3, "at": None}}           # the newest decision counts
    assert [i["id"] for i in suggestions(items, newer_up)] == ["arxiv:1", "arxiv:2"]


def test_below_the_threshold_the_pipeline_writes_the_same_week(tmp_path, llm):
    crawled, _ = llm
    crawled += [_paper(f"arxiv:{n}") for n in range(1, 8)]
    rows = []
    for name, votes in (("without", {}), ("with", {f"arxiv:{n}": {"vote": 1, "issue": 1, "at": None} for n in range(1, 8)})):
        root = tmp_path / name
        save_votes(root, votes)
        pipeline.run(_config(3), root, week=WEEK)
        rows.append(_data(root))
    assert rows[0] == rows[1]


# --- the site ------------------------------------------------------------------------------------

def _build(root: Path) -> Path:
    cfg = load_config(Path("config.yaml"))
    Site(cfg, root, root / "docs").build()
    return root / "docs"


def _pages(out: Path) -> dict[str, str]:
    skip = {"feed.xml", "assets/votes.json"}   # feed.xml carries the build time
    return {
        str(p.relative_to(out)): p.read_text(encoding="utf-8")
        for p in sorted(out.rglob("*")) if p.is_file() and str(p.relative_to(out)) not in skip
    }


def test_the_real_archive_builds_and_looks_the_same_below_the_threshold(tmp_path):
    """data/ predates unread and fit: it must load, build, and ignore too few votes."""
    shutil.copytree("data", tmp_path / "data")
    without = _pages(_build(tmp_path))
    ids = sorted({row["id"] for run in load_runs(tmp_path / "data") for row in run["items"]})
    votes = {item_id: {"vote": 1 if n < 14 else -1, "issue": 1, "at": None} for n, item_id in enumerate(ids[:20])}
    save_votes(tmp_path, votes)
    out = _build(tmp_path)

    assert _pages(out) == without
    assert json.loads((out / "assets" / "votes.json").read_text(encoding="utf-8")) == {
        item_id: [record["vote"], 0] for item_id, record in votes.items()
    }
    assert "Hợp với anh" not in without["index.html"] and 'data-sort-chip="fit"' not in without["feed.html"]
    assert "Bài liên quan chưa đọc kỹ" not in without["digest/2026-W52.html"]


def _site_root(tmp_path, *, up=0, down=0) -> tuple[Path, list[Item]]:
    """One week: 16 analysed items with unmistakable totals, 6 unread ones, and some votes."""
    cfg = load_config(Path("config.yaml"))
    items = []
    for n in range(16):
        words = "neural codec vocoder" if n % 2 else "agent orchestration benchmark"
        item = _paper(f"arxiv:{n:02}", f"Study {n:02}", f"{words} study number {n}")
        item.topic, item.fulltext, item.summary = "TTS", True, None
        item.scores, item.reasons = {c: 3 for c in CRITERIA}, {c: "reason" for c in CRITERIA}
        item.total = 93.7 - n
        items.append(item)
    unread = []
    for n in range(20, 26):
        item = _paper(f"arxiv:{n}", f"Unread {n}", "neural codec vocoder for edge devices")
        item.topic, item.promise = "TTS", 3
        unread.append(item)
    since, until = pipeline.week_window(WEEK)
    save_run(tmp_path / "data" / f"{WEEK}.json", cfg, WEEK, since, until, items, items[:10], {"sau dedup": 22}, [], unread=unread)
    voted = [i.id for i in items if i.title[-1] in "13579"][:up] + [i.id for i in items if i.title[-1] in "02468"][:down]
    save_votes(tmp_path, {
        item_id: {"vote": 1 if n < up else -1, "issue": 1, "at": None} for n, item_id in enumerate(voted)
    })
    return tmp_path, items


@pytest.fixture
def low_threshold(monkeypatch):
    monkeypatch.setattr("weekly_paper_digest.preferences.MIN_UP", 3)
    monkeypatch.setattr("weekly_paper_digest.preferences.MIN_DOWN", 3)


def test_blind_page_reveals_no_score_rank_or_fit(tmp_path, low_threshold):
    root, items = _site_root(tmp_path, up=4, down=4)
    out = _build(root)
    html = (out / "vote.html").read_text(encoding="utf-8")
    assert "Hợp với anh" in (out / "index.html").read_text(encoding="utf-8")   # the model is active
    assert 'data-vote-id="arxiv:' in html
    for leak in ("data-score", "data-fit", "data-slug", "data-rank", "items/", "RANK", "TOP ", "vu-bar", "cmd-palette", "data-cmd-open"):
        assert leak not in html, leak
    for item in items:
        assert f"{item.total:.1f}" not in html
    assert "data-footer-kbd" not in html and "CTRL+K" not in html
    for page in ("index.html", "feed.html"):                                    # other pages keep the search
        other = (out / page).read_text(encoding="utf-8")
        assert "cmd-palette" in other and "data-footer-kbd" in other


def test_weekly_set_mixes_top_others_and_unread():
    run_items = [{"id": f"r{n}", "rank": n + 1 if n < 10 else None} for n in range(30)]
    unread = [{"id": f"u{n}"} for n in range(20)]
    chosen = weekly_vote_items(WEEK, run_items, unread)
    ids = [r["id"] for r in chosen]
    assert len(ids) == len(set(ids)) == 20
    assert {f"r{n}" for n in range(10)} <= set(ids)
    assert sum(i.startswith("u") for i in ids) == 5
    assert chosen == weekly_vote_items(WEEK, run_items, unread)               # a rebuild does not reshuffle
    # Shuffled: the order says nothing about rank or about which ones were never read.
    groups = ["top" if i.get("rank") else "other" if i["id"].startswith("r") else "unread" for i in chosen]
    assert groups[:10] != ["top"] * 10 and len(set(groups[:7])) > 1 and len(set(groups[-7:])) > 1


def test_starter_set_is_spread_over_topics_and_score_bands():
    topics = ["TTS", "Voice Agent", "Speech LLM"]
    items = [{"id": f"{t}-{n}", "topic": t, "total": n} for t in topics for n in range(30)]
    items.append({"id": "old", "topic": "ASR", "total": 50})
    ids = starter_sample(items, topics, size=18)
    assert ids == starter_sample(list(reversed(items)), topics, size=18)
    picked = [i for i in items if i["id"] in ids]
    assert {t: sum(i["topic"] == t for i in picked) for t in topics} == dict.fromkeys(topics, 6)
    for low, high in ((0, 10), (10, 20), (20, 30)):
        assert sum(low <= i["total"] < high for i in picked) == 6
    assert len(starter_sample(items[:5], topics, size=40)) == 5


def test_committed_starter_set_holds_forty_items_of_the_archive():
    ids = json.loads(Path("state/vote-starter.json").read_text(encoding="utf-8"))["ids"]
    archive = {row["id"] for run in load_runs(Path("data")) for row in run["items"]}
    assert len(ids) == len(set(ids)) == 40 and set(ids) <= archive


def test_suggestions_are_this_weeks_items_outside_the_top_that_were_not_voted_down(tmp_path, low_threshold):
    root, items = _site_root(tmp_path, up=4, down=4)
    out = _build(root)
    home = (out / "index.html").read_text(encoding="utf-8")
    section = home.split('id="fit-h"')[1].split("</section>")[0]
    suggested = re.findall(r'data-vote-id="(arxiv:\d+)" data-vote-value="1"', section)
    votes = json.loads((out / "assets" / "votes.json").read_text(encoding="utf-8"))
    assert 1 <= len(suggested) <= 5
    assert set(suggested) <= {i.id for i in items[10:]}
    assert all(votes.get(item_id, [0])[0] != -1 for item_id in suggested)
    assert suggested[0] in {i.id for i in items[10:] if "codec" in i.abstract}
    feed = (out / "feed.html").read_text(encoding="utf-8")
    assert 'data-sort-chip="fit"' in feed and 'data-fit="' in feed


def test_week_page_lists_unread_items_with_their_original_link(tmp_path):
    root, _ = _site_root(tmp_path)
    out = _build(root)
    page = (out / "digest" / f"{WEEK}.html").read_text(encoding="utf-8")
    section = page.split('id="unread-h"')[1].split("</section>")[0]
    assert section.count('class="unread-item"') == 6
    assert 'href="https://arxiv.org/abs/20"' in section and 'data-vote-id="arxiv:20"' in section
    assert "items/" not in section
    paper = next((out / "items").glob("arxiv-00-*.html")).read_text(encoding="utf-8")
    assert 'data-vote-id="arxiv:00"' in paper
