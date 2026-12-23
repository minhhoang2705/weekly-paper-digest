"""Reader taste: TF-IDF over title and abstract, then logistic regression.

Voted items are the training labels; every other item in the archive is a weak negative, the way
Scholar Inbox treats unrated papers. The fit score only ever breaks ties: it never changes a score.
`weekly-preferences --evaluate` measures whether it predicts votes better than the score does, on
blind votes only: a vote cast with the score in sight tends to agree with it.
"""
from __future__ import annotations

import argparse
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression

from .models import Item
from .store import load_runs
from .votes import load_votes

MIN_UP, MIN_DOWN = 15, 5   # below this, ranking stays exactly as it is without votes
UNVOTED_WEIGHT = 0.1
RANDOM_STATE = 0

# Keep-or-remove rule. The minimums apply to the votes that enter the comparison: blind, on analysed
# items (only those have a total score to beat), in weeks holding both an up-vote and a down-vote.
MIN_EVAL_VOTES, MIN_EVAL_DOWN, MIN_EVAL_WEEKS = 60, 15, 4
KEEP_AUC = 0.65
BOOTSTRAP_ROUNDS = 2000


@dataclass(frozen=True)
class Doc:
    id: str
    text: str
    week: str
    total: float | None   # None: related but never analysed (unread)
    aliases: tuple[str, ...] = ()


def document(title: str, abstract: str | None) -> str:
    return f"{title}\n{abstract or ''}"


def load_corpus(runs: list[dict]) -> dict[str, Doc]:
    """Every item the archive holds (`runs` come newest first). An analysed copy beats an unread one."""
    corpus: dict[str, Doc] = {}
    covered: set[str] = set()
    for key, analysed in (("items", True), ("unread", False)):
        for run in runs:
            for row in run.get(key, []):
                if row["id"] in covered:
                    continue
                aliases = tuple(row.get("merged_ids") or ())
                covered.update((row["id"], *aliases))
                corpus[row["id"]] = Doc(
                    id=row["id"],
                    text=document(row["title"], row.get("abstract")),
                    week=run["week"],
                    total=row["total"] if analysed else None,
                    aliases=aliases,
                )
    return corpus


def _records(corpus: Mapping[str, Doc], votes: Mapping[str, dict]) -> Iterator[tuple[str, dict]]:
    """(corpus id, record) for every stored vote the archive still holds, oldest decision first."""
    by_alias = {alias: doc.id for doc in corpus.values() for alias in doc.aliases}
    for item_id, record in sorted(votes.items(), key=lambda kv: (kv[1]["issue"], kv[0])):
        target = item_id if item_id in corpus else by_alias.get(item_id)
        if target:
            yield target, record


def vote_labels(corpus: Mapping[str, Doc], votes: Mapping[str, dict]) -> dict[str, int]:
    """Corpus id -> 1 or -1; withdrawn votes are left out. The newest decision wins between two ids."""
    labels = {target: record["vote"] for target, record in _records(corpus, votes)}
    return {item_id: vote for item_id, vote in labels.items() if vote}


def blind_ids(corpus: Mapping[str, Doc], votes: Mapping[str, dict]) -> set[str]:
    """Corpus ids whose every vote, under any of their ids, was cast without a score in sight."""
    records = list(_records(corpus, votes))
    return {target for target, _ in records} - {target for target, record in records if not record.get("blind")}


@dataclass
class PreferenceModel:
    vectorizer: TfidfVectorizer
    classifier: LogisticRegression

    def score(self, texts: Mapping[str, str]) -> dict[str, float]:
        """id -> probability of an up-vote, rounded so floating point noise cannot reorder a tie."""
        if not texts:
            return {}
        features = self.vectorizer.transform(texts.values())
        probabilities = self.classifier.predict_proba(features)[:, 1]
        return {item_id: round(float(p), 6) for item_id, p in zip(texts, probabilities)}


def train(corpus: Mapping[str, Doc], labels: Mapping[str, int], exclude: frozenset[str] = frozenset()) -> PreferenceModel | None:
    """Fit on everything outside `exclude`; None unless that holds both an up-vote and a down-vote."""
    ids = sorted(set(corpus) - exclude)   # a fixed row order keeps training reproducible
    voted = [i for i in ids if i in labels]
    if {labels[i] for i in voted} != {1, -1}:
        return None
    # The archive grows every week; capping the total weight of unvoted rows keeps votes in charge.
    unvoted_weight = min(UNVOTED_WEIGHT, len(voted) / max(len(ids) - len(voted), 1))
    targets = [1 if labels.get(i) == 1 else 0 for i in ids]
    weights = [1.0 if i in labels else unvoted_weight for i in ids]
    vectorizer = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, stop_words="english")
    features = vectorizer.fit_transform([corpus[i].text for i in ids])
    # Regularisation is left at the default: its parameter is `C` in scikit-learn 1.9, `alpha` in 1.10.
    classifier = LogisticRegression(max_iter=1000, random_state=RANDOM_STATE)
    classifier.fit(features, targets, sample_weight=weights)
    return PreferenceModel(vectorizer, classifier)


def is_active(labels: Mapping[str, int]) -> bool:
    ups = sum(vote == 1 for vote in labels.values())
    return ups >= MIN_UP and len(labels) - ups >= MIN_DOWN


def load_preference(root: Path, runs: list[dict] | None = None) -> PreferenceModel | None:
    """The trained model, or None while there are too few votes to trust one."""
    votes = load_votes(root)
    if not votes:
        return None
    corpus = load_corpus(load_runs(root / "data") if runs is None else runs)
    labels = vote_labels(corpus, votes)
    return train(corpus, labels) if is_active(labels) else None


def fit_scores(model: PreferenceModel | None, items: Iterable[Item]) -> dict[str, float]:
    """Fit per item id; empty without a model, which leaves every ranking untouched."""
    return model.score({i.id: document(i.title, i.abstract) for i in items}) if model else {}


# ---------------------------------------------------------------- evaluation

@dataclass
class Evaluation:
    up: int
    down: int
    withdrawn: int
    scored_up: int
    scored_down: int
    not_blind: int        # on analysed items, but cast where the score could be seen
    counted_up: int = 0
    counted_down: int = 0
    weeks_compared: int = 0
    weeks_skipped: int = 0
    skipped_votes: int = 0
    auc_fit: float | None = None
    auc_total: float | None = None
    interval: tuple[float, float] | None = None
    verdict: str = "not enough votes"

    def report(self) -> str:
        lines = [
            f"votes: {self.up + self.down} ({self.up} up, {self.down} down, {self.withdrawn} withdrawn)",
            f"on analysed items: {self.scored_up + self.scored_down} ({self.scored_up} up, {self.scored_down} down)",
            f"left out as not blind: {self.not_blind}",
            f"weeks compared: {self.weeks_compared} (skipped {self.weeks_skipped} with one-sided votes,"
            f" dropping {self.skipped_votes} votes)",
            f"votes counted: {self.counted_up + self.counted_down} ({self.counted_up} up, {self.counted_down} down)",
        ]
        if self.auc_fit is not None:
            low, high = self.interval
            lines += [
                f"AUC fit:   {self.auc_fit:.3f}",
                f"AUC total: {self.auc_total:.3f}",
                f"difference: {self.auc_fit - self.auc_total:+.3f}, 90% CI [{low:+.3f}, {high:+.3f}]",
            ]
        lines.append(f"verdict: {self.verdict}")
        return "\n".join(lines)


# One compared week: a (votes, 2) array of fit and total, and which of those votes are up-votes.
Week = tuple[np.ndarray, np.ndarray]


def _pooled_auc(weeks: list[Week]) -> np.ndarray:
    """[AUC of fit, AUC of total] over the (up, down) pairs of the same week; a tie counts half.

    Pairs never cross weeks: every held-out week has its own model, so fit values of two weeks are not
    comparable. A week holding one class only adds no pairs.
    """
    correct, pairs = np.zeros(2), 0
    for values, is_up in weeks:
        up, down = values[is_up], values[~is_up]
        margin = up[:, None, :] - down[None, :, :]
        correct += (margin > 0).sum(axis=(0, 1)) + 0.5 * (margin == 0).sum(axis=(0, 1))
        pairs += len(up) * len(down)
    return correct / pairs


def _resample(weeks: list[Week], rng: np.random.Generator) -> list[Week]:
    """One bootstrap round: weeks with replacement, then votes inside each drawn week.

    The class counts of a week are free to vary, so small weeks carry their uncertainty into the
    interval. A round without a single (up, down) pair is drawn again.
    """
    while True:
        sample = []
        for week in rng.integers(len(weeks), size=len(weeks)):
            values, is_up = weeks[week]
            rows = rng.integers(len(values), size=len(values))   # keeps each vote's fit and total together
            sample.append((values[rows], is_up[rows]))
        if any(is_up.any() and not is_up.all() for _, is_up in sample):
            return sample


def evaluate(corpus: Mapping[str, Doc], votes: Mapping[str, dict]) -> Evaluation:
    """Leave one week out at a time, train on the rest, and compare fit with total on that week's votes.

    Training uses every vote; only blind votes on analysed items serve as held-out answers.
    """
    labels = vote_labels(corpus, votes)
    scored = {i: vote for i, vote in labels.items() if corpus[i].total is not None}
    blind = blind_ids(corpus, votes)
    held = {i: vote for i, vote in scored.items() if i in blind}
    result = Evaluation(
        up=sum(v == 1 for v in labels.values()),
        down=sum(v == -1 for v in labels.values()),
        withdrawn=sum(record["vote"] == 0 for record in votes.values()),
        scored_up=sum(v == 1 for v in scored.values()),
        scored_down=sum(v == -1 for v in scored.values()),
        not_blind=len(scored) - len(held),
    )

    weeks: list[Week] = []
    for week in sorted({corpus[i].week for i in held}):
        held_out = [i for i in sorted(held) if corpus[i].week == week]
        model = None
        if {held[i] for i in held_out} == {1, -1}:
            model = train(corpus, labels, frozenset(i for i, doc in corpus.items() if doc.week == week))
        if model is None:
            result.weeks_skipped += 1
            result.skipped_votes += len(held_out)
            continue
        fit = model.score({i: corpus[i].text for i in held_out})
        weeks.append((
            np.array([[fit[i], corpus[i].total] for i in held_out]),
            np.array([held[i] == 1 for i in held_out]),
        ))
    result.weeks_compared = len(weeks)
    result.counted_up = sum(int(is_up.sum()) for _, is_up in weeks)
    result.counted_down = sum(int((~is_up).sum()) for _, is_up in weeks)
    if (
        result.counted_up + result.counted_down < MIN_EVAL_VOTES
        or result.counted_down < MIN_EVAL_DOWN
        or result.weeks_compared < MIN_EVAL_WEEKS
    ):
        result.verdict = (
            f"not enough votes: need {MIN_EVAL_VOTES} counted votes, {MIN_EVAL_DOWN} of them down,"
            f" from at least {MIN_EVAL_WEEKS} compared weeks"
        )
        return result

    result.auc_fit, result.auc_total = (float(a) for a in _pooled_auc(weeks))
    rng = np.random.default_rng(RANDOM_STATE)
    differences = []
    for _ in range(BOOTSTRAP_ROUNDS):
        auc_fit, auc_total = _pooled_auc(_resample(weeks, rng))
        differences.append(auc_fit - auc_total)
    low, high = np.percentile(differences, [5, 95])
    result.interval = (float(low), float(high))

    if result.auc_fit < KEEP_AUC or result.auc_fit <= result.auc_total:
        result.verdict = "remove: fit does not reach the bar"
    elif low > 0:
        result.verdict = "keep"
    else:
        result.verdict = "unclear: collect 4 more weeks"
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="weekly-preferences", description="Reader preference model")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--evaluate", action="store_true", required=True, help="apply the keep-or-remove rule to the votes so far")
    args = parser.parse_args(argv)
    corpus = load_corpus(load_runs(args.root / "data"))
    print(evaluate(corpus, load_votes(args.root)).report())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
