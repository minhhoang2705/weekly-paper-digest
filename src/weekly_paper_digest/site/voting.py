"""Which items the reader is asked to vote on, and which ones the model suggests.

Every choice is a function of the stored data (hash order instead of a random generator), so a
rebuild after new votes shows the same papers in the same places.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from pathlib import Path

from .analytics import clean_excerpt

STARTER_SIZE = 40
WEEK_RANDOM = 5      # analysed items outside the top ranks
WEEK_UNREAD = 5
SUGGESTIONS = 5
EXCERPT_CHARS = 600


def _hash_order(rows: Iterable[dict], salt: str) -> list[dict]:
    """A stable pseudo-random order. Picking and displaying must use different salts: the rows picked
    as smallest under one salt would otherwise also be displayed first."""
    return sorted(rows, key=lambda r: hashlib.sha1(f"{salt}:{r['id']}".encode()).hexdigest())


def starter_sample(items: list[dict], topics: list[str], size: int = STARTER_SIZE) -> list[str]:
    """Ids spread evenly over topics and score bands (the archive's thirds)."""
    pool = [i for i in items if i.get("topic") in topics]
    if not pool:
        return []
    totals = sorted(i["total"] for i in pool)
    low, high = totals[len(totals) // 3], totals[len(totals) * 2 // 3]
    strata = [
        _hash_order(
            (i for i in pool if i["topic"] == topic and (i["total"] >= low) + (i["total"] >= high) == band),
            "starter-pick",
        )
        for topic in topics
        for band in (0, 1, 2)
    ]
    picked: list[str] = []
    while len(picked) < size and any(strata):
        for stratum in strata:
            if stratum and len(picked) < size:
                picked.append(stratum.pop(0)["id"])
    return picked


def starter_items(root: Path, items: list[dict], topics: list[str]) -> list[dict]:
    """The first-time set. state/vote-starter.json freezes it, so new weeks do not reshuffle it."""
    path = root / "state" / "vote-starter.json"
    ids = json.loads(path.read_text(encoding="utf-8"))["ids"] if path.exists() else starter_sample(items, topics)
    by_id = {i["id"]: i for i in items}
    return _hash_order((by_id[i] for i in ids if i in by_id), "starter-show")


def weekly_vote_items(week: str, run_items: list[dict], unread: list[dict]) -> list[dict]:
    """The weekly set: the top ranks, a few other analysed items and a few unread ones, mixed."""
    top = [i for i in run_items if i["rank"]]
    others = _hash_order((i for i in run_items if not i["rank"]), f"{week}-pick")[:WEEK_RANDOM]
    extra = _hash_order(unread, f"{week}-pick")[:WEEK_UNREAD]
    return _hash_order([*top, *others, *extra], f"{week}-show")


def blind_card(row: dict) -> dict:
    """The only fields a blind card gets, so score, rank and fit cannot reach its markup.

    The abstract is shown for every card: summaries exist only for analysed items and would give away
    which ones were not.
    """
    abstract = " ".join((row.get("abstract") or "").split())
    excerpt = clean_excerpt(abstract, EXCERPT_CHARS)
    return {
        **{k: row.get(k) for k in ("id", "kind", "topic", "title", "url")},
        "excerpt": excerpt,
        "abstract": abstract if excerpt.endswith("…") else "",
    }


def suggestions(run_items: list[dict], votes: Mapping[str, dict]) -> list[dict]:
    """Best fit among this week's items outside the top ranks, leaving out the ones voted down."""
    def voted_down(item: dict) -> bool:
        # An id merged into this item may hold the vote; as in training, the newest decision counts.
        records = [(votes[k]["issue"], k, votes[k]["vote"]) for k in (item["id"], *item.get("merged_ids", ())) if k in votes]
        return bool(records) and max(records)[2] == -1

    pool = [i for i in run_items if not i["rank"] and i["fit"] is not None and not voted_down(i)]
    return sorted(pool, key=lambda i: (-i["fit"], -i["total"], i["id"]))[:SUGGESTIONS]
