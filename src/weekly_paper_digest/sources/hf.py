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
    """The model card's link to the model's own GitHub repo: exact repo-name match first, else sole related-owner repo."""
    model_owner, _, model_name = model_id.partition("/")
    name = title_key(model_name or model_owner)
    unique_repos: list[tuple[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for owner, repo in GITHUB_LINK_RE.findall(card or ""):
        repo = repo.removesuffix(".git").rstrip(".,;:)")
        key = (owner.lower(), repo.lower())
        if not repo or key in seen_pairs:
            continue
        seen_pairs.add(key)
        unique_repos.append((owner, repo))
        if title_key(repo) == name:
            return f"https://github.com/{owner}/{repo}"
    if model_name:
        related = [(owner, repo) for owner, repo in unique_repos if _owner_related(model_owner, owner)]
        if len(related) == 1:
            owner, repo = related[0]
            return f"https://github.com/{owner}/{repo}"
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


def fetch_models(ctx: SourceContext) -> list[Item]:
    """Trending speech models + watched lab org releases; `found` is this crawl, `published` the creation date."""
    src = ctx.cfg.source("hf_models")
    created_after = ctx.now - timedelta(days=src["created_within_days"])
    speech_tags = set(src.get("pipeline_tags") or ())
    kw = ctx.cfg.keyword_regex()
    items: dict[str, Item] = {}
    failures: list[str] = []
    succeeded = False

    def _safe_card(model_id: str) -> str | None:
        try:
            return hf_model_card(ctx.client, model_id)
        except httpx.HTTPError:
            return None

    for tag in src["pipeline_tags"]:
        resp = ctx.client.get(MODELS_API, params={
            "pipeline_tag": tag, "sort": "trendingScore", "limit": src["per_tag"],
        })
        resp.raise_for_status()
        succeeded = True
        for m in resp.json():
            try:
                created = _dt(m.get("createdAt"))
                likes = int(m.get("likes") or 0)
                if created is None or created < created_after or likes < src["min_likes"] or m["id"] in items:
                    continue
                url = f"https://huggingface.co/{m['id']}"
                card = _safe_card(m["id"])
                items[m["id"]] = Item(
                    id=f"hf-model:{m['id']}",
                    kind="model",
                    title=m["id"],
                    url=url,
                    sources=["HF Models"],
                    published=created,
                    found=ctx.now,
                    authors=[m["id"].split("/")[0]],
                    code_url=own_repo_link(m["id"], card),
                    report_url=extract_report_link(card, own_url=url, own_title=m["id"]),
                    # The model card is the only description: triage/scoring would otherwise see just the id.
                    abstract=excerpt(card) if card else f"Hugging Face model, pipeline: {tag} (no model card).",
                    signals={
                        "hf_likes": likes,
                        "hf_downloads": int(m.get("downloads") or 0),
                        "hf_trending": int(m.get("trendingScore") or 0),
                        "pipeline_tag": tag,
                    },
                )
            except Exception as exc:  # noqa: BLE001 - isolate bad model row/card
                failures.append(f"tag {tag}: {type(exc).__name__}")

    watched_orgs = src.get("watched_orgs") or []
    watched_per_org = int(src.get("watched_per_org") or 20)
    for org in watched_orgs:
        try:
            resp = ctx.client.get(MODELS_API, params={
                "author": org, "sort": "createdAt", "direction": "-1", "limit": watched_per_org,
            })
            resp.raise_for_status()
            models = resp.json()
            if not isinstance(models, list):
                raise TypeError("expected list of models")
            succeeded = True
        except Exception as exc:  # noqa: BLE001 - isolate per-org failure
            failures.append(f"org {org}: {type(exc).__name__}")
            continue

        for m in models:
            try:
                created = _dt(m.get("createdAt"))
                if created is None:
                    continue
                if created < created_after:
                    break
                model_id = m["id"]
                if model_id in items:
                    items[model_id].signals.setdefault("watched_org", org)
                    continue
                card = _safe_card(model_id)
                tag = m.get("pipeline_tag") or ""
                card_excerpt = excerpt(card) if card else ""
                if tag not in speech_tags and not kw.search(f"{model_id} {card_excerpt}"):
                    continue
                url = f"https://huggingface.co/{model_id}"
                signals: dict = {
                    "hf_likes": int(m.get("likes") or 0),
                    "hf_downloads": int(m.get("downloads") or 0),
                    "hf_trending": int(m.get("trendingScore") or 0),
                    "watched_org": org,
                }
                if tag:
                    signals["pipeline_tag"] = tag
                items[model_id] = Item(
                    id=f"hf-model:{model_id}",
                    kind="model",
                    title=model_id,
                    url=url,
                    sources=["HF Models"],
                    published=created,
                    found=ctx.now,
                    authors=[model_id.split("/")[0]],
                    code_url=own_repo_link(model_id, card),
                    report_url=extract_report_link(card, own_url=url, own_title=model_id),
                    abstract=card_excerpt or f"Hugging Face model from {org}, pipeline: {tag or 'unspecified'} (no model card).",
                    signals=signals,
                )
            except Exception as exc:  # noqa: BLE001 - isolate single model error inside org
                failures.append(f"org {org}: {type(exc).__name__}")

    if failures:
        if items or succeeded:
            raise PartialFailure(list(items.values()), failures)
        raise RuntimeError("; ".join(failures))
    return list(items.values())
