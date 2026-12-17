from __future__ import annotations

import math
import re

from .models import CRITERIA, Item, title_key


def dedupe(items: list[Item]) -> list[Item]:
    """Merge the same work across sources: by id, by normalized title, then model/repo by project."""
    by_id: dict[str, Item] = {}
    for item in items:
        if item.id in by_id:
            by_id[item.id].merge(item)
        else:
            by_id[item.id] = item
    by_title: dict[str, Item] = {}
    for item in by_id.values():
        key = title_key(item.title)
        if key and key in by_title:
            keeper = by_title[key]
            # Prefer arXiv identity: it has a stable PDF and HF signals.
            if item.arxiv_id and not keeper.arxiv_id:
                item.merge(keeper)
                by_title[key] = item
            else:
                keeper.merge(item)
        else:
            by_title[key] = item
    return _merge_projects(list(by_title.values()))


def _owner_repo(item: Item) -> tuple[str, str]:
    """`owner/name` of a model or repo item, from its id (`hf-model:owner/name`, `gh:owner/name`)."""
    owner, _, name = item.id.split(":", 1)[1].partition("/")
    return owner, name


def _owner_related(a: str, b: str) -> bool:
    """Same owner, or one is a word-prefix of the other (`oruk` / `Oruk-AI`); `meta` vs `metavoice` is not."""
    if title_key(a) == title_key(b):
        return True
    ta, tb = (re.split(r"[^a-z0-9]+", s.lower()) for s in (a, b))
    short, long = sorted((ta, tb), key=len)
    return long[: len(short)] == short


def _links_to(model: Item, repo: Item) -> bool:
    return bool(model.code_url) and model.code_url.lower().rstrip("/") == repo.url.lower().rstrip("/")


def same_project(a: Item, b: Item) -> bool:
    """A Hugging Face model and a GitHub repo that are one release.

    Repo names alone collide, so also require a related owner or the model card linking that exact repo.
    """
    if {a.kind, b.kind} != {"model", "repo"}:
        return False
    model, repo = (a, b) if a.kind == "model" else (b, a)
    (m_owner, m_name), (r_owner, r_name) = _owner_repo(model), _owner_repo(repo)
    if not title_key(m_name) or title_key(m_name) != title_key(r_name):
        return False
    return _owner_related(m_owner, r_owner) or _links_to(model, repo)


def _merge_projects(items: list[Item]) -> list[Item]:
    out: list[Item] = []
    for item in items:
        twin = next((k for k in out if same_project(k, item)), None) if item.kind in ("model", "repo") else None
        if twin is None:
            out.append(item)
        else:
            twin.merge(item)
    return out


def popularity(item: Item) -> float:
    """Log-scaled community signal, used only to break triage ties."""
    raw = sum(int(item.signals.get(k, 0) or 0) for k in ("hf_upvotes", "github_stars", "hf_likes"))
    return math.log1p(raw)


def shortlist(items: list[Item], size: int) -> list[Item]:
    ranked = sorted(items, key=lambda i: (-i.promise, -popularity(i), i.id))
    return ranked[:size]


def weighted_total(scores: dict[str, int], weights: dict[str, float]) -> float:
    """Weighted mean of 1-5 criterion scores, mapped to 0-100."""
    wsum = sum(weights[c] for c in CRITERIA)
    mean = sum(weights[c] * scores[c] for c in CRITERIA) / wsum
    return round((mean - 1) / 4 * 100, 1)


def top_k(items: list[Item], k: int) -> list[Item]:
    """Highest totals; ties fall back to popularity, then evidence, then id, so reruns give the same order."""
    scored = [i for i in items if i.scores]
    return sorted(scored, key=lambda i: (-i.total, -popularity(i), -i.scores["evidence"], i.id))[:k]


def rank_labels(totals: list[float]) -> list[str]:
    """Display ranks for totals already in rank order; tied totals share a rank shown as `=n`."""
    labels = []
    for n, total in enumerate(totals):
        first = totals.index(total)
        tied = totals.count(total) > 1
        labels.append(f"={first + 1}" if tied else str(n + 1))
    return labels
