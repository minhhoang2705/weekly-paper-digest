from __future__ import annotations

import math
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit

from .fulltext import normalize_arxiv_url
from .http import parse_http_url
from .models import CRITERIA, Item, title_key

# Shortlist slots filled by the order used without votes, so the model cannot narrow what gets read
# down to what was already liked.
EXPLORE_SLOTS = 5

_TRACKING_PARAMS = frozenset({"ref", "fbclid", "gclid"})
_HF_PAPER_PATH_RE = re.compile(r"^/papers/(\d{4}\.\d{4,5})(?:v\d+)?/?$", re.I)


def dedupe(items: list[Item]) -> list[Item]:
    """Merge the same work across sources: by id, normalized title, project, and linked report."""
    by_id: dict[str, Item] = {}
    for item in items:
        if item.id in by_id:
            by_id[item.id].merge(item)
        else:
            by_id[item.id] = item
    by_title: dict[str, Item] = {}
    for item in by_id.values():
        key = title_key(item.title)
        # A release and a model that share a title stay two items, as in same_project.
        if (other := by_title.get(key)) and {other.kind, item.kind} == {"model", "repo"} and (other.is_release or item.is_release):
            key = f"{key} {item.kind}"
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
    merged_projects = _merge_projects(list(by_title.values()))
    return _merge_linked_releases(merged_projects)


def _owner_repo(item: Item) -> tuple[str, str]:
    """`owner/name` of a model or repo item (`hf-model:o/n`, `gh:o/n`, `gh-release:o/n@tag`)."""
    owner, _, rest = item.id.split(":", 1)[1].partition("/")
    name = rest.split("@", 1)[0]
    return owner, name


def _owner_related(a: str, b: str) -> bool:
    """Same owner, or one is a word-prefix of the other (`oruk` / `Oruk-AI`); `meta` vs `metavoice` is not."""
    if title_key(a) == title_key(b):
        return True
    ta, tb = (re.split(r"[^a-z0-9]+", s.lower()) for s in (a, b))
    short, long = sorted((ta, tb), key=len)
    return long[: len(short)] == short


def _links_to(model: Item, repo: Item) -> bool:
    if not model.code_url:
        return False
    m = model.code_url.lower().rstrip("/")
    targets = {u.lower().rstrip("/") for u in (repo.url, repo.code_url) if u}
    return m in targets


def same_project(a: Item, b: Item) -> bool:
    """A Hugging Face model and a GitHub repo that are one release.

    Repo names alone collide, so also require a related owner or the model card linking that exact repo.
    A release of an existing project is never merged with a model: one item would mix the project's old
    report and stars into the model, or lose the release notes.
    """
    if {a.kind, b.kind} != {"model", "repo"} or a.is_release or b.is_release:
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


def _norm_report_url(url: str | None) -> str | None:
    valid = parse_http_url(url)
    if not valid:
        return None
    if arxiv_abs := normalize_arxiv_url(valid):
        return arxiv_abs
    u = urlsplit(valid)
    host = (u.hostname or "").lower().removeprefix("www.")
    if host == "huggingface.co" and (m := _HF_PAPER_PATH_RE.match(u.path)):
        return f"https://arxiv.org/abs/{m.group(1)}"
    port = f":{u.port}" if u.port and u.port not in (80, 443) else ""
    path = u.path.rstrip("/") or "/"
    kept_q = sorted(
        (k, v)
        for k, v in parse_qsl(u.query, keep_blank_values=True)
        if not (k.lower().startswith("utm_") or k.lower() in _TRACKING_PARAMS)
    )
    query = f"?{urlencode(kept_q)}" if kept_q else ""
    return f"https://{host}{port}{path}{query}"


def _norm_code_url(url: str | None) -> str | None:
    valid = parse_http_url(url)
    if not valid:
        return None
    u = urlsplit(valid)
    if (u.hostname or "").lower().removeprefix("www.") != "github.com":
        return None
    parts = [p for p in u.path.split("/") if p]
    if len(parts) < 2:
        return None
    return f"github:{parts[0].lower()}/{parts[1].removesuffix('.git').lower()}"


def _within_45_days(a: datetime | None, b: datetime | None) -> bool:
    if a is None or b is None:
        return True
    da = a.replace(tzinfo=timezone.utc) if a.tzinfo is None else a.astimezone(timezone.utc)
    db = b.replace(tzinfo=timezone.utc) if b.tzinfo is None else b.astimezone(timezone.utc)
    return abs((da - db).total_seconds()) <= 45 * 86400


def _merge_linked_releases(items: list[Item]) -> list[Item]:
    """Merge model/repo items into their linked paper/blog in the same batch; paper/blog always stays keeper."""
    by_report: dict[str, Item] = {}
    by_code: dict[str, list[Item]] = {}
    for item in items:
        if item.kind not in ("paper", "blog"):
            continue
        keys: list[str] = []
        if item.arxiv_id:
            keys.append(f"https://arxiv.org/abs/{item.arxiv_id}")
        for u in (item.url, item.pdf_url, item.report_url):
            if norm := _norm_report_url(u):
                keys.append(norm)
        for key in keys:
            by_report.setdefault(key, item)
        if item.code_url and not item.signals.get("pwc_code"):
            if ckey := _norm_code_url(item.code_url):
                by_code.setdefault(ckey, []).append(item)

    merged_objs: set[int] = set()
    for item in items:
        if item.kind not in ("model", "repo"):
            continue
        target: Item | None = None
        for link in (item.report_url, item.background_url):
            if target is None and (rkey := _norm_report_url(link)):
                target = by_report.get(rkey)
        if target is None and not item.id.startswith("gh-release:"):
            ckey = _norm_code_url(item.code_url) or (_norm_code_url(item.url) if item.kind == "repo" else None)
            if ckey and len(by_code.get(ckey, ())) == 1:
                cand = by_code[ckey][0]
                if _within_45_days(cand.published, item.published):
                    target = cand
        if target is not None:
            target.merge(item)
            merged_objs.add(id(item))

    return [item for item in items if id(item) not in merged_objs]


def popularity(item: Item) -> float:
    """Log-scaled community signal, used only to break triage ties."""
    raw = sum(int(item.signals.get(k, 0) or 0) for k in ("hf_upvotes", "github_stars", "hf_likes"))
    return math.log1p(raw)


def shortlist(items: list[Item], size: int, fit: Mapping[str, float] | None = None) -> list[Item]:
    """Highest triage promise; `fit` (item id -> reader preference) only breaks ties in it.

    With a fit, the last EXPLORE_SLOTS places go to the best remaining items of the order without one.
    """
    plain = sorted(items, key=lambda i: (-i.promise, -popularity(i), i.id))
    if not fit:
        return plain[:size]
    by_fit = sorted(items, key=lambda i: (-i.promise, -fit.get(i.id, 0.0), -popularity(i), i.id))
    chosen = by_fit[: max(size - EXPLORE_SLOTS, 0)]
    taken = {i.id for i in chosen}
    return chosen + [i for i in plain if i.id not in taken][: size - len(chosen)]


def weighted_total(scores: dict[str, int], weights: dict[str, float]) -> float:
    """Weighted mean of 1-5 criterion scores, mapped to 0-100."""
    wsum = sum(weights[c] for c in CRITERIA)
    mean = sum(weights[c] * scores[c] for c in CRITERIA) / wsum
    return round((mean - 1) / 4 * 100, 1)


def top_k(items: list[Item], k: int, fit: Mapping[str, float] | None = None) -> list[Item]:
    """Highest totals; ties fall back to reader fit, popularity, evidence, then id, so reruns give the same order."""
    fit = fit or {}
    scored = [i for i in items if i.scores]
    return sorted(
        scored,
        key=lambda i: (-i.total, -fit.get(i.id, 0.0), -popularity(i), -i.scores.get("evidence", 0), i.id),
    )[:k]


def rank_labels(totals: list[float]) -> list[str]:
    """Display rank for scores already sorted best-first; tied scores share a rank marked with "=".

    Standard competition ranking: [90, 90, 80] -> ["=1", "=1", "3"].
    """
    return [
        f"{'=' if totals.count(total) > 1 else ''}{totals.index(total) + 1}"
        for total in totals
    ]
