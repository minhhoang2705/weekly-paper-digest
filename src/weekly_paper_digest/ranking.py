from __future__ import annotations

import math
import re

from .models import CRITERIA, Item, arxiv_id_from_url, title_key


def dedupe(items: list[Item]) -> list[Item]:
    """Merge the same work across sources: id, normalized title, model/repo project, then linked report."""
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
            # Prefer arXiv identity, and prefer paper/blog over model/repo when titles match.
            prefer_new = (
                (item.arxiv_id and not keeper.arxiv_id)
                or (item.kind in ("paper", "blog") and keeper.kind in ("model", "repo"))
            )
            if prefer_new:
                item.merge(keeper)
                by_title[key] = item
            else:
                keeper.merge(item)
        else:
            by_title[key] = item
    merged = _merge_projects(list(by_title.values()))
    return _merge_linked_releases(merged)


def _norm_url(url: str | None) -> str | None:
    if not url:
        return None
    clean = url.strip().split("#", 1)[0].split("?", 1)[0].rstrip("/").lower()
    if clean.startswith(("http://github.com/", "https://github.com/")) and clean.endswith(".git"):
        clean = clean[:-4]
    return clean or None


def _owner_repo(item: Item) -> tuple[str, str]:
    """`owner/name` of a model or repo item, from its id (`hf-model:owner/name`, `gh:owner/name`, `gh-release:owner/name@tag`)."""
    owner, _, name = item.id.split(":", 1)[1].partition("/")
    name = name.split("@", 1)[0]
    return owner, name


def _owner_related(a: str, b: str) -> bool:
    """Same owner, or one is a word-prefix of the other (`oruk` / `Oruk-AI`); `meta` vs `metavoice` is not."""
    if title_key(a) == title_key(b):
        return True
    ta, tb = (re.split(r"[^a-z0-9]+", s.lower()) for s in (a, b))
    short, long = sorted((ta, tb), key=len)
    return long[: len(short)] == short


def _links_to(model: Item, repo: Item) -> bool:
    repo_url = _norm_url(repo.code_url or repo.url)
    return bool(model.code_url) and _norm_url(model.code_url) == repo_url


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


def _merge_linked_releases(items: list[Item]) -> list[Item]:
    """Fold model/repo items into their matching Technical Report paper/blog when both appear in one crawl."""
    primaries = [i for i in items if i.kind in ("paper", "blog")]
    if not primaries:
        return items

    by_arxiv: dict[str, Item] = {}
    by_url: dict[str, Item] = {}
    for p in primaries:
        aid = p.arxiv_id or arxiv_id_from_url(p.report_url) or arxiv_id_from_url(p.url) or arxiv_id_from_url(p.pdf_url)
        if aid:
            by_arxiv.setdefault(aid, p)
        for u in (p.url, p.pdf_url, p.report_url):
            if nu := _norm_url(u):
                by_url.setdefault(nu, p)

    absorbed: set[int] = set()
    # Pass 1: direct report_url match (arXiv ID or normalized URL). Also populates paper.code_url from the model/repo.
    for idx, item in enumerate(items):
        if item.kind not in ("model", "repo") or not item.report_url:
            continue
        keeper: Item | None = None
        if aid := arxiv_id_from_url(item.report_url):
            keeper = by_arxiv.get(aid)
        if keeper is None and (nu := _norm_url(item.report_url)):
            keeper = by_url.get(nu)
        if keeper is not None:
            keeper.merge(item)
            absorbed.add(idx)

    # Pass 2: shared code_url claimed by exactly one paper/blog in the batch (guards against shared monorepos).
    by_code: dict[str, list[Item]] = {}
    for p in primaries:
        if nc := _norm_url(p.code_url):
            by_code.setdefault(nc, []).append(p)
    unique_code = {nc: ps[0] for nc, ps in by_code.items() if len(ps) == 1}

    for idx, item in enumerate(items):
        if idx in absorbed or item.kind not in ("model", "repo"):
            continue
        cand = _norm_url(item.code_url) or (_norm_url(item.url) if item.id.startswith("gh:") else None)
        if cand and cand in unique_code:
            unique_code[cand].merge(item)
            absorbed.add(idx)

    return [item for idx, item in enumerate(items) if idx not in absorbed]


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
    return sorted(scored, key=lambda i: (-i.total, -popularity(i), -i.scores.get("evidence", 0), i.id))[:k]


def rank_labels(totals: list[float]) -> list[str]:
    """Display rank for scores already sorted best-first; tied scores share a rank marked with "=".

    Standard competition ranking: [90, 90, 80] -> ["=1", "=1", "3"].
    """
    return [
        f"{'=' if totals.count(total) > 1 else ''}{totals.index(total) + 1}"
        for total in totals
    ]
