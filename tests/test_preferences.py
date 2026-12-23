"""The preference model: when it is allowed to act, what it may reorder, and the keep-or-remove rule."""
import random
import shutil
from pathlib import Path

from weekly_paper_digest.models import CRITERIA, Item
from weekly_paper_digest.preferences import (
    Doc, evaluate, fit_scores, load_corpus, load_preference, main, train, vote_labels,
)
from weekly_paper_digest.ranking import popularity, shortlist, top_k
from weekly_paper_digest.store import item_from_row, load_runs
from weekly_paper_digest.votes import load_votes, save_votes

DATA = Path("data")


def _copy_archive(root: Path) -> Path:
    shutil.copytree(DATA, root / "data")
    return root


def _votes(ids: list[str], up: int, down: int) -> dict:
    chosen = ids[: up + down]
    return {item_id: {"vote": 1 if n < up else -1, "issue": 1, "at": None} for n, item_id in enumerate(chosen)}


def _archive_ids() -> list[str]:
    return sorted({row["id"] for run in load_runs(DATA) for row in run["items"]})


# The orders used before reader votes existed, written out so the test does not compare new code with itself.
def _shortlist_without_votes(items, size):
    return sorted(items, key=lambda i: (-i.promise, -popularity(i), i.id))[:size]


def _top_k_without_votes(items, k):
    scored = [i for i in items if i.scores]
    return sorted(scored, key=lambda i: (-i.total, -popularity(i), -i.scores.get("evidence", 0), i.id))[:k]


def test_below_the_threshold_real_weeks_are_ranked_exactly_as_before(tmp_path):
    root = _copy_archive(tmp_path)
    ids = _archive_ids()
    random.Random(1).shuffle(ids)
    weeks = load_runs(DATA)
    assert len(weeks) >= 13
    for up, down in ((0, 0), (14, 30), (40, 4)):   # one short of 15 up, or one short of 5 down
        save_votes(root, _votes(ids, up, down))
        model = load_preference(root)
        assert model is None
        for run in weeks:
            items = [item_from_row(row) for row in run["items"]]
            fit = fit_scores(model, items)
            for size in (10, 30):
                assert shortlist(items, size, fit) == _shortlist_without_votes(items, size)
                assert top_k(items, size, fit) == _top_k_without_votes(items, size)


def test_at_the_threshold_the_model_acts_and_training_is_reproducible(tmp_path):
    root = _copy_archive(tmp_path)
    ids = _archive_ids()
    random.Random(2).shuffle(ids)
    save_votes(root, _votes(ids, 15, 5))
    items = [item_from_row(row) for row in load_runs(DATA)[0]["items"]]
    first, second = (fit_scores(load_preference(root), items) for _ in range(2))
    assert first == second
    assert len(first) == len(items) and len(set(first.values())) > 1
    assert all(0 <= value <= 1 for value in first.values())


def test_withdrawn_and_unknown_votes_do_not_count_towards_the_threshold(tmp_path):
    root = _copy_archive(tmp_path)
    votes = _votes(_archive_ids(), 15, 5)
    first = next(iter(votes))
    votes[first]["vote"] = 0
    votes["arxiv:0000.00000"] = {"vote": 1, "issue": 1, "at": None}
    save_votes(root, votes)
    assert load_preference(root) is None


def test_a_vote_on_a_merged_id_counts_for_the_item_that_absorbed_it():
    corpus = {"arxiv:1": Doc("arxiv:1", "t", "2026-W01", 50.0, aliases=("hf-model:a/b",))}
    votes = {"hf-model:a/b": {"vote": 1, "issue": 3, "at": None}}
    assert vote_labels(corpus, votes) == {"arxiv:1": 1}
    votes["arxiv:1"] = {"vote": -1, "issue": 4, "at": None}
    assert vote_labels(corpus, votes) == {"arxiv:1": -1}


def test_corpus_prefers_the_analysed_copy_over_an_unread_one():
    row = {"id": "arxiv:1", "title": "T", "abstract": "a", "total": 60.0}
    runs = [
        {"week": "2026-W02", "items": [], "unread": [{"id": "arxiv:1", "title": "T", "abstract": "a"}]},
        {"week": "2026-W01", "items": [row]},
    ]
    assert load_corpus(runs)["arxiv:1"].total == 60.0


def test_model_scores_what_the_reader_liked_above_what_they_voted_down():
    liked = {f"l{n}": Doc(f"l{n}", f"neural codec vocoder synthesis {n}", "w", 50.0) for n in range(6)}
    disliked = {f"d{n}": Doc(f"d{n}", f"agent orchestration benchmark tooling {n}", "w", 50.0) for n in range(6)}
    labels = {**dict.fromkeys(liked, 1), **dict.fromkeys(disliked, -1)}
    model = train({**liked, **disliked}, labels)
    fit = model.score({"a": "a new neural codec vocoder", "b": "another agent orchestration benchmark"})
    assert fit["a"] > fit["b"]


# --- what fit may reorder ------------------------------------------------------------------------

def _item(item_id, *, promise=4, total=0.0, upvotes=0):
    item = Item(id=item_id, kind="paper", title=item_id, url="u", sources=["x"], promise=promise, total=total)
    item.signals = {"hf_upvotes": upvotes}
    item.scores = {c: 3 for c in CRITERIA}
    return item


def test_top_k_uses_fit_only_between_equal_totals_and_before_popularity():
    better = _item("better", total=80.0)
    liked = _item("liked", total=75.0, upvotes=0)
    popular = _item("popular", total=75.0, upvotes=900)
    fit = {"better": 0.0, "liked": 0.9, "popular": 0.1}
    assert [i.id for i in top_k([popular, liked, better], 3, fit)] == ["better", "liked", "popular"]
    assert [i.total for i in (better, liked, popular)] == [80.0, 75.0, 75.0]


def test_shortlist_fills_five_slots_the_old_way_and_promise_still_comes_first():
    # 60 candidates of equal promise: popularity rises with n, fit falls with it.
    items = [_item(f"p{n:02}", upvotes=n) for n in range(60)]
    fit = {f"p{n:02}": 1 - n / 100 for n in range(60)}
    strong = _item("strong", promise=5)
    weak = _item("weak", promise=3)
    fit.update(strong=0.0, weak=1.0)

    chosen = [i.id for i in shortlist([*items, strong, weak], 30, fit)]

    assert len(chosen) == len(set(chosen)) == 30
    assert chosen[0] == "strong" and "weak" not in chosen
    assert chosen[1:25] == [f"p{n:02}" for n in range(24)]                  # best fit
    assert chosen[25:] == ["p59", "p58", "p57", "p56", "p55"]               # most popular of the rest


def test_shortlist_with_fit_still_returns_everything_when_there_is_room():
    items = [_item(f"p{n}") for n in range(8)]
    assert {i.id for i in shortlist(items, 30, {"p1": 0.5})} == {i.id for i in items}


# --- keep or remove ------------------------------------------------------------------------------

def _evaluation_case(text_predicts: bool, total_predicts: bool, per_week: int = 20, weeks: int = 5):
    """A synthetic archive where the abstract and/or the total score follow the reader's vote."""
    rng = random.Random(7)
    corpus, votes = {}, {}
    for week in range(weeks):
        for n in range(per_week):
            item_id = f"w{week}-{n:02}"
            vote = 1 if n % 2 else -1
            topic_of_text = vote if text_predicts else rng.choice((1, -1))
            words = "neural codec vocoder prosody" if topic_of_text == 1 else "agent orchestration tooling retrieval"
            total = 70 + 10 * vote + rng.random() if total_predicts else rng.uniform(40, 90)
            corpus[item_id] = Doc(item_id, f"{words} study{rng.randrange(50)}", f"2026-W{week:02}", total)
            votes[item_id] = {"vote": vote, "issue": 1, "at": None}
    return corpus, votes


def test_evaluation_keeps_a_model_that_beats_the_score():
    result = evaluate(*_evaluation_case(text_predicts=True, total_predicts=False))
    assert result.verdict == "keep"
    assert result.auc_fit > 0.9 and result.auc_fit > result.auc_total
    low, high = result.interval
    assert 0 < low <= high
    assert result.weeks_compared == 5
    report = result.report()
    assert "AUC fit:" in report and "AUC total:" in report and "90% CI" in report
    assert "votes: 100 (50 up, 50 down, 0 withdrawn)" in report
    assert evaluate(*_evaluation_case(text_predicts=True, total_predicts=False)) == result   # reproducible


def test_evaluation_removes_a_model_that_does_not_beat_the_score():
    result = evaluate(*_evaluation_case(text_predicts=False, total_predicts=True))
    assert result.auc_total == 1.0
    assert result.verdict.startswith("remove")


def test_evaluation_asks_for_more_votes_below_sixty_or_fifteen_down():
    corpus, votes = _evaluation_case(text_predicts=True, total_predicts=False)
    ids = list(votes)
    few = evaluate(corpus, {i: votes[i] for i in ids[:59]})
    assert few.verdict.startswith("not enough votes") and few.auc_fit is None
    ups = [i for i in ids if votes[i]["vote"] == 1]
    downs = [i for i in ids if votes[i]["vote"] == -1]
    one_sided = evaluate(corpus, {i: votes[i] for i in (*ups, *downs[:14])})
    assert one_sided.verdict.startswith("not enough votes")
    assert "AUC" not in one_sided.report()


def test_votes_on_unread_items_do_not_count_as_comparable_votes():
    corpus, votes = _evaluation_case(text_predicts=True, total_predicts=False)
    corpus = {i: Doc(d.id, d.text, d.week, None) for i, d in corpus.items()}
    result = evaluate(corpus, votes)
    assert result.scored_up + result.scored_down == 0 and result.verdict.startswith("not enough votes")


def test_evaluate_command_prints_the_counts(tmp_path, capsys):
    root = _copy_archive(tmp_path)
    save_votes(root, _votes(_archive_ids(), 3, 2))
    assert main(["--root", str(root), "--evaluate"]) == 0
    out = capsys.readouterr().out
    assert "votes: 5 (3 up, 2 down, 0 withdrawn)" in out and "not enough votes" in out
    assert load_votes(root)   # evaluation only reads
