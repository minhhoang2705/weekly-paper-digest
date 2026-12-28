"""The preference model: when it is allowed to act, what it may reorder, and the keep-or-remove rule."""
import random
import shutil
from pathlib import Path

import numpy as np

from weekly_paper_digest import preferences
from weekly_paper_digest.models import CRITERIA, Item
from weekly_paper_digest.preferences import (
    Doc, blind_ids, evaluate, fit_scores, load_corpus, load_preference, main, train, vote_labels,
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
            votes[item_id] = {"vote": vote, "issue": 1, "at": None, "blind": True}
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


def test_shortlist_smaller_than_the_exploration_slots_is_the_order_without_votes():
    items = [_item(f"p{n}", upvotes=n) for n in range(10)]
    fit = {f"p{n}": 1 - n / 10 for n in range(10)}
    for size in (0, 3, 5):
        assert shortlist(items, size, fit) == _shortlist_without_votes(items, size)


# --- which votes the rule may be judged on -------------------------------------------------------

class _FixedFit:
    """Stands in for a trained model, so a test controls exactly what fit says."""

    def __init__(self, fit):
        self.fit = fit

    def score(self, texts):
        return {item_id: self.fit[item_id] for item_id in texts}


def _weeks_case(weeks: list[list[tuple[int, float, float]]]):
    """Per week, (vote, fit, total) rows: a corpus, blind votes and the fit of every item."""
    corpus, votes, fit = {}, {}, {}
    for week, rows in enumerate(weeks):
        for n, (vote, item_fit, total) in enumerate(rows):
            item_id = f"w{week:02}-{n:02}"
            corpus[item_id] = Doc(item_id, item_id, f"2026-W{week:02}", total)
            votes[item_id] = {"vote": vote, "issue": 1, "at": None, "blind": True}
            fit[item_id] = item_fit
    return corpus, votes, fit


def _use_fit(monkeypatch, fit):
    monkeypatch.setattr(preferences, "train", lambda corpus, labels, exclude=frozenset(): _FixedFit(fit))


def test_one_sided_weeks_cannot_carry_a_verdict():
    """44 up in one week, 14 down in another and one pair in a third: 60 votes, two of them comparable."""
    corpus, votes = {}, {}
    for week, vote, count in (("2026-W52", 1, 44), ("2026-W50", -1, 14), ("2026-W51", 1, 1), ("2026-W51", -1, 1)):
        words = "neural codec vocoder prosody" if vote == 1 else "agent orchestration tooling retrieval"
        for n in range(count):
            item_id = f"{week}-{vote}-{n}"
            # The score is wrong about the one comparable pair and the text is right about it.
            corpus[item_id] = Doc(item_id, f"{words} study{n}", week, 50.0 if vote == 1 else 90.0)
            votes[item_id] = {"vote": vote, "issue": 1, "at": None, "blind": True}

    result = evaluate(corpus, votes)

    assert result.verdict.startswith("not enough votes") and result.auc_fit is None
    assert (result.weeks_compared, result.weeks_skipped, result.skipped_votes) == (1, 2, 58)
    assert (result.counted_up, result.counted_down) == (1, 1)
    report = result.report()
    assert "skipped 2 with one-sided votes, dropping 58 votes" in report
    assert "votes counted: 2 (1 up, 1 down)" in report and "AUC" not in report


def test_the_minimums_apply_to_the_votes_that_are_compared(monkeypatch):
    two_sided = [(1, 0.9, 80.0)] * 8 + [(-1, 0.1, 40.0)] * 4              # 12 votes, 4 down
    one_sided = [(1, 0.9, 80.0)] * 6 + [(1, 0.9, 80.0)] * 6
    corpus, votes, fit = _weeks_case([two_sided] * 4 + [one_sided])
    _use_fit(monkeypatch, fit)
    result = evaluate(corpus, votes)
    assert result.scored_up + result.scored_down == 60                     # enough before the week is dropped
    assert result.counted_up + result.counted_down == 48
    assert result.verdict.startswith("not enough votes")


def test_fewer_than_four_compared_weeks_give_no_verdict(monkeypatch):
    week = [(1, 0.9, 40.0)] * 12 + [(-1, 0.1, 80.0)] * 10                  # 22 votes, 10 down
    for weeks, decided in ((3, False), (4, True)):
        corpus, votes, fit = _weeks_case([week] * weeks)
        _use_fit(monkeypatch, fit)
        result = evaluate(corpus, votes)
        assert result.counted_up + result.counted_down >= 60 and result.counted_down >= 15
        assert (result.verdict == "keep") is decided
        assert result.verdict.startswith("not enough votes") is not decided


def test_a_small_lead_that_resampling_can_undo_is_unclear(monkeypatch):
    plain = [(1, 1.0, 80.0)] * 8 + [(-1, 0.0, 40.0)] * 8
    total_wrong = [(1, 1.0, 10.0)] * 2 + plain[2:]                         # the score misses two up-votes
    fit_wrong = [(1, -1.0, 80.0)] + plain[1:]                              # fit misses one
    corpus, votes, fit = _weeks_case([total_wrong, fit_wrong, plain, plain])
    _use_fit(monkeypatch, fit)
    result = evaluate(corpus, votes)
    low, high = result.interval
    assert result.auc_fit > result.auc_total and result.auc_fit >= 0.65
    assert low <= 0 < high
    assert result.verdict == "unclear: collect 4 more weeks"


def test_only_blind_votes_are_judged_but_every_vote_trains(monkeypatch):
    corpus, votes = _evaluation_case(text_predicts=True, total_predicts=False, weeks=6)
    seen = [i for i in votes if i.startswith("w0-")]          # one whole week was voted with scores in sight
    for item_id in seen[:10]:
        votes[item_id]["blind"] = False
    for item_id in seen[10:]:
        del votes[item_id]["blind"]                           # a record without the flag is not blind either
    calls = []
    real_train = preferences.train

    def spy(corpus_, labels, exclude=frozenset()):
        calls.append((dict(labels), exclude))
        return real_train(corpus_, labels, exclude)

    monkeypatch.setattr(preferences, "train", spy)
    result = evaluate(corpus, votes)

    assert (result.not_blind, result.weeks_compared) == (20, 5)
    assert result.counted_up + result.counted_down == 100
    assert "left out as not blind: 20" in result.report()
    assert all(set(seen) <= set(labels) for labels, _ in calls)


def test_the_held_out_week_never_enters_training(monkeypatch):
    corpus, votes = _evaluation_case(text_predicts=True, total_predicts=False)
    # Unique texts, so a text names its week.
    corpus = {i: Doc(d.id, f"{d.text} id{i.replace('-', 'n')}", d.week, d.total) for i, d in corpus.items()}
    fitted: list[tuple[set[str], set[str]]] = []
    real_train, real_score = preferences.train, preferences.PreferenceModel.score

    def spy_train(corpus_, labels, exclude=frozenset()):
        texts = {corpus_[i].text for i in set(corpus_) - exclude}
        model = real_train(corpus_, labels, exclude)
        model.trained_on = texts
        return model

    def spy_score(model, texts):
        fitted.append((model.trained_on, set(texts.values())))
        return real_score(model, texts)

    monkeypatch.setattr(preferences, "train", spy_train)
    monkeypatch.setattr(preferences.PreferenceModel, "score", spy_score)
    evaluate(corpus, votes)
    assert len(fitted) == 5
    for trained_on, held_out in fitted:
        weeks = {doc.week for doc in corpus.values() if doc.text in held_out}
        assert len(weeks) == 1
        assert len(trained_on) == 80 and not trained_on & held_out


def test_an_item_is_blind_only_if_every_vote_under_any_of_its_ids_was():
    corpus = {"arxiv:1": Doc("arxiv:1", "t", "w", 50.0, aliases=("hf-model:a/b",)), "arxiv:2": Doc("arxiv:2", "u", "w", 50.0)}
    votes = {
        "arxiv:1": {"vote": 1, "issue": 2, "at": None, "blind": True},
        "hf-model:a/b": {"vote": 0, "issue": 1, "at": None, "blind": False},
        "arxiv:2": {"vote": 1, "issue": 1, "at": None, "blind": True},
    }
    assert blind_ids(corpus, votes) == {"arxiv:2"}


# --- the interval --------------------------------------------------------------------------------

def test_resampling_draws_weeks_then_votes_and_keeps_the_columns_paired():
    weeks = [
        (np.array([[1.0, 10.0], [0.0, 20.0]]), np.array([True, False])),
        (np.array([[3.0, 30.0], [2.0, 40.0]]), np.array([True, False])),
    ]
    rows = {(1.0, 10.0, True), (0.0, 20.0, False), (3.0, 30.0, True), (2.0, 40.0, False)}
    rng = np.random.default_rng(0)
    one_sided, repeated_week = False, False
    for _ in range(500):
        sample = preferences._resample(weeks, rng)
        assert any(is_up.any() and not is_up.all() for _, is_up in sample)      # a round without pairs is redrawn
        for values, is_up in sample:
            assert {(*row, up) for row, up in zip(values.tolist(), is_up.tolist())} <= rows
            one_sided |= bool(is_up.all() or not is_up.any())                   # class counts are not fixed
        repeated_week |= len({values[0, 0] > 1.5 for values, _ in sample}) == 1  # weeks come with replacement
    assert one_sided and repeated_week


def test_weeks_of_one_pair_each_still_give_an_interval_with_width(monkeypatch):
    good = [(1, 1.0, 40.0), (-1, 0.0, 80.0)]          # fit right, score wrong
    both = [(1, 1.0, 80.0), (-1, 0.0, 40.0)]          # both right
    corpus, votes, fit = _weeks_case([good] * 6 + [both] * 4)
    _use_fit(monkeypatch, fit)
    monkeypatch.setattr(preferences, "MIN_EVAL_VOTES", 20)
    monkeypatch.setattr(preferences, "MIN_EVAL_DOWN", 10)
    low, high = evaluate(corpus, votes).interval
    assert 0 < low < high <= 1
