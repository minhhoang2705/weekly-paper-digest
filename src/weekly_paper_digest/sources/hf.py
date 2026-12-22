from __future__ import annotations

import re
from datetime import datetime, time, timedelta, timezone

import httpx

from ..fulltext import excerpt, extract_report_link, hf_model_card
from ..http import get_with_retry
from ..models import Item, title_key
from ..ranking import _owner_related
from . import PartialFailure, SourceContext

DAILY_API = "https://huggingface.co/api/daily_papers"
MODELS_API = "https://huggingface.co/api/models"
GITHUB_LINK_RE = re.compile(r"https?://github\.com/([\w.-]+)/([\w.-]+)", re.I)


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def own_repo_link(model_id: str, card: str | None) -> str | None:
    """The model card's link to the model's own GitHub repo, not a dependency.

    Exact normalized repo-name match wins first; otherwise, if the card links to exactly one unique
    GitHub `owner/repo` whose owner is related to the HF author, return that repo URL.
    """
    author, _, model_name = model_id.partition("/")
    name = title_key(model_name or author)
    same_owner: dict[str, str] = {}
    for owner, repo in GITHUB_LINK_RE.findall(card or ""):
        repo = repo.rstrip(".").removesuffix(".git")
        if title_key(repo) == name:
            return f"https://github.com/{owner}/{repo}"
        if model_name and _owner_related(author, owner):
            same_owner.setdefault(f"{owner.lower()}/{repo.lower()}", f"https://github.com/{owner}/{repo}")
    if len(same_owner) == 1:
        return next(iter(same_owner.values()))
    return None


def _daily_item(p: dict, listed: datetime) -> Item:
    signals: dict = {"hf_upvotes": int(p.get("upvotes") or 0)}
    if p.get("githubStars") is not None:
        signals["github_stars"] = int(p["githubStars"])
    return Item(
        id=f"arxiv:{p['id']}",
        kind="paper",
        title=" ".join(p["title"].split()),
        url=f"https://huggingface.co/papers/{p['id']}",
        sources=["HF Daily Papers"],
        published=_dt(p.get("publishedAt")),
        found=listed,
        authors=[a["name"] for a in p.get("authors", []) if a.get("name")],
        abstract=" ".join((p.get("summary") or "").split()),
        pdf_url=f"https://arxiv.org/pdf/{p['id']}",
        code_url=p.get("githubRepo") or None,
        signals=signals,
    )


def fetch_papers(ctx: SourceContext) -> list[Item]:
    """HF Daily Papers for every day in the window; upvotes are a community-impact signal.

    `found` is the listing day; `published` stays the arXiv date, which can predate the window.
    """
    items: list[Item] = []
    end = ctx.window_end.astimezone(timezone.utc)
    today = ctx.now.astimezone(timezone.utc).date()
    day = ctx.since.astimezone(timezone.utc).date()
    while day <= end.date():
        listed = datetime.combine(day, time.min, tzinfo=timezone.utc)
        try:
            resp = get_with_retry(ctx.client, DAILY_API, params={"date": day.isoformat(), "limit": 100})
            # HF rejects dates past its latest listing day with 400; today's listing may not exist yet.
            if resp.status_code == 400 and day == today:
                break
            resp.raise_for_status()
            # The whole day is parsed before any of it is kept, so a bad entry never leaves half a day.
            day_items = []
            for entry in resp.json():
                item = _daily_item(entry["paper"], listed)
                if item.published and item.published > end:
                    continue  # the last day is fetched whole; keep only what the window covers
                day_items.append(item)
        # ValueError: body is not JSON or a date is malformed; the rest: an unexpected response shape.
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
            if not items:
                raise
            # Keep the days already fetched instead of losing the whole window.
            raise PartialFailure(items, [f"{type(exc).__name__} tại ngày {day}"]) from exc
        items.extend(day_items)
        day += timedelta(days=1)
    return items


def _safe_report_link(card: str | None, *, own_url: str, own_title: str) -> str | None:
    try:
        return extract_report_link(card, own_url=own_url, own_title=own_title)
    except (ValueError, httpx.InvalidURL):
        return None


def _model_item(m: dict, created: datetime, card: str | None, ctx: SourceContext, tag: str | None) -> Item:
    model_id = m["id"]
    url = f"https://huggingface.co/{model_id}"
    signals: dict[str, int | str | bool] = {
        "hf_likes": int(m.get("likes") or 0),
        "hf_downloads": int(m.get("downloads") or 0),
        "hf_trending": int(m.get("trendingScore") or 0),
    }
    if tag:
        signals["pipeline_tag"] = tag
    fallback = f"Hugging Face model, pipeline: {tag} (no model card)." if tag else "Hugging Face model (no model card)."
    return Item(
        id=f"hf-model:{model_id}",
        kind="model",
        title=model_id,
        url=url,
        sources=["HF Models"],
        published=created,
        found=ctx.now,
        authors=[model_id.split("/")[0]],
        code_url=own_repo_link(model_id, card),
        report_url=_safe_report_link(card, own_url=url, own_title=model_id),
        # The model card is the only description: triage/scoring would otherwise see just the id.
        abstract=excerpt(card) if card else fallback,
        signals=signals,
    )


def fetch_models(ctx: SourceContext) -> list[Item]:
    """Trending speech models plus recent speech models from watched lab orgs."""
    src = ctx.cfg.source("hf_models")
    created_after = ctx.now - timedelta(days=src["created_within_days"])
    watched_tags = set(src.get("pipeline_tags", []))
    kw = ctx.cfg.keyword_regex()
    items: dict[str, Item] = {}
    failures: list[str] = []
    first_exc: Exception | None = None
    succeeded = 0

    for tag in src.get("pipeline_tags", []):
        try:
            resp = get_with_retry(ctx.client, MODELS_API, params={
                "pipeline_tag": tag, "sort": "trendingScore", "limit": src["per_tag"],
            })
            resp.raise_for_status()
            rows = resp.json()
            if not isinstance(rows, list):
                raise TypeError(f"expected list for tag {tag}")
            for m in rows:
                created = _dt(m.get("createdAt"))
                likes = int(m.get("likes") or 0)
                if created is None or created < created_after or likes < src["min_likes"] or m["id"] in items:
                    continue
                card = hf_model_card(ctx.client, m["id"])
                items[m["id"]] = _model_item(m, created, card, ctx, tag)
            succeeded += 1
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError, AttributeError) as exc:
            first_exc = first_exc or exc
            failures.append(f"{type(exc).__name__} tại tag {tag}")

    for org in src.get("watched_orgs", []):
        try:
            resp = get_with_retry(ctx.client, MODELS_API, params={
                "author": org,
                "sort": "createdAt",
                "direction": "-1",
                "limit": src.get("watched_per_org", 20),
            })
            resp.raise_for_status()
            rows = resp.json()
            if not isinstance(rows, list):
                raise TypeError(f"expected list for org {org}")
            for m in rows:
                created = _dt(m.get("createdAt"))
                if created is None:
                    continue
                if created < created_after:
                    break  # sorted newest-first by createdAt
                if m["id"] in items:
                    continue
                card = hf_model_card(ctx.client, m["id"])
                m_tag = m.get("pipeline_tag")
                if m_tag not in watched_tags and not kw.search(f"{m['id']} {excerpt(card or '')}"):
                    continue
                items[m["id"]] = _model_item(m, created, card, ctx, m_tag)
            succeeded += 1
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError, AttributeError) as exc:
            first_exc = first_exc or exc
            failures.append(f"{type(exc).__name__} tại org {org}")

    if failures:
        if succeeded == 0 and not items and first_exc is not None:
            raise first_exc
        raise PartialFailure(list(items.values()), failures)
    return list(items.values())
