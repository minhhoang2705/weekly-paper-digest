"""Reader taste: TF-IDF over title and abstract, then logistic regression.

Voted items are the training labels; every other item in the archive is a weak negative, the way
Scholar Inbox treats unrated papers. The fit score only ever breaks ties: it never changes a score.
`weekly-preferences --evaluate` measures whether it predicts votes better than the score does.
"""
from __future__ import annotations

import argparse
from collections.abc import Iterable, Mapping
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

# Keep-or-remove rule, applied to votes on analysed items (only those have a total score to beat).
MIN_EVAL_VOTES, MIN_EVAL_DOWN = 60, 15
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


def vote_labels(corpus: Mapping[str, Doc], votes: Mapping[str, dict]) -> dict[str, int]:
    """Corpus id -> 1 or -1. Withdrawn votes and ids the archive no longer holds are left out."""
    by_alias = {alias: doc.id for doc in corpus.values() for alias in doc.aliases}
    labels: dict[str, int] = {}
    # Oldest first, so the newest decision wins when two ids name the same item.
    for item_id, record in sorted(votes.items(), key=lambda kv: (kv[1]["issue"], kv[0])):
        target = item_id if item_id in corpus else by_alias.get(item_id)
        if target:
            labels[target] = record["vote"]
    return {item_id: vote for item_id, vote in labels.items() if vote}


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
    weeks_compared: int = 0
    weeks_skipped: int = 0
    auc_fit: float | None = None
    auc_total: float | None = None
    interval: tuple[float, float] | None = None
    verdict: str = "not enough votes"

    def report(self) -> str:
        lines = [
            f"votes: {self.up + self.down} ({self.up} up, {self.down} down, {self.withdrawn} withdrawn)",
            f"on analysed items: {self.scored_up + self.scored_down} ({self.scored_up} up, {self.scored_down} down)",
        ]
        if self.auc_fit is not None:
            low, high = self.interval
            lines += [
                f"weeks compared: {self.weeks_compared} (skipped {self.weeks_skipped} with one-sided votes)",
                f"AUC fit:   {self.auc_fit:.3f}",
                f"AUC total: {self.auc_total:.3f}",
                f"difference: {self.auc_fit - self.auc_total:+.3f}, 90% CI [{low:+.3f}, {high:+.3f}]",
            ]
        lines.append(f"verdict: {self.verdict}")
        return "\n".join(lines)


def _pooled_auc(weeks: list[tuple[np.ndarray, np.ndarray]]) -> np.ndarray:
    """[AUC of fit, AUC of total] over the (up, down) pairs of the same week; a tie counts half.

    Each week is (up rows, down rows) with columns fit, total. Pairs never cross weeks: every held-out
    week has its own model, so fit values of two weeks are not comparable.
    """
    correct, pairs = np.zeros(2), 0
    for up, down in weeks:
        margin = up[:, None, :] - down[None, :, :]
        correct += (margin > 0).sum(axis=(0, 1)) + 0.5 * (margin == 0).sum(axis=(0, 1))
        pairs += len(up) * len(down)
    return correct / pairs


def evaluate(corpus: Mapping[str, Doc], votes: Mapping[str, dict]) -> Evaluation:
    """Leave one week out at a time, train on the rest, and compare fit with total on that week's votes."""
    labels = vote_labels(corpus, votes)
    scored = {i: vote for i, vote in labels.items() if corpus[i].total is not None}
    result = Evaluation(
        up=sum(v == 1 for v in labels.values()),
        down=sum(v == -1 for v in labels.values()),
        withdrawn=sum(record["vote"] == 0 for record in votes.values()),
        scored_up=sum(v == 1 for v in scored.values()),
        scored_down=sum(v == -1 for v in scored.values()),
    )
    if len(scored) < MIN_EVAL_VOTES or result.scored_down < MIN_EVAL_DOWN:
        result.verdict = (
            f"not enough votes: need {MIN_EVAL_VOTES} on analysed items, {MIN_EVAL_DOWN} of them down"
        )
        return result

    weeks: list[tuple[np.ndarray, np.ndarray]] = []
    for week in sorted({corpus[i].week for i in scored}):
        held_out = [i for i in sorted(scored) if corpus[i].week == week]
        model = train(corpus, labels, frozenset(i for i, doc in corpus.items() if doc.week == week))
        if model is None or {scored[i] for i in held_out} != {1, -1}:
            result.weeks_skipped += 1
            continue
        fit = model.score({i: corpus[i].text for i in held_out})
        rows = {
            vote: np.array([[fit[i], corpus[i].total] for i in held_out if scored[i] == vote])
            for vote in (1, -1)
        }
        weeks.append((rows[1], rows[-1]))
    result.weeks_compared = len(weeks)
    if not weeks:
        result.verdict = "unclear: no week has both an up-vote and a down-vote; collect 4 more weeks"
        return result

    result.auc_fit, result.auc_total = (float(a) for a in _pooled_auc(weeks))
    # Paired bootstrap: resample the votes of each week and class, keeping fit and total together.
    rng = np.random.default_rng(RANDOM_STATE)
    differences = []
    for _ in range(BOOTSTRAP_ROUNDS):
        sample = [tuple(rows[rng.integers(len(rows), size=len(rows))] for rows in week) for week in weeks]
        auc_fit, auc_total = _pooled_auc(sample)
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
