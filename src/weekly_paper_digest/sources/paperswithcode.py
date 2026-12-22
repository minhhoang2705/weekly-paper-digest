from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx

from ..http import get_with_retry, parse_http_url
from ..models import Item
from . import PartialFailure, SourceContext

API = "https://paperswithcode.co/api/v1/papers/"
SITE = "https://paperswithcode.co/paper"
# ~250 papers a week at page_size 500 is one page; this only stops an API that never ends its paging.
MAX_PAGES = 20


def _published(value: str | None) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _external_report_url(url_abs: str | None) -> str | None:
    parsed = parse_http_url(url_abs)
    if parsed is None:
        return None
    host = (urlsplit(str(parsed)).hostname or "").lower()
    if not host or host == "paperswithcode.co" or host.endswith(".paperswithcode.co"):
        return None
    return url_abs.strip()


def _item(r: dict) -> Item:
    """One catalog paper. arXiv papers share the `arxiv:` id, so dedupe folds these signals into them."""
    arxiv_id = r.get("arxiv_id")
    published = _published(r.get("published"))
    repos = r.get("repositories") or []
    official = next((x for x in repos if x.get("is_official")), None)
    fallback_repo = official or (repos[0] if repos else None)
    signals: dict = {}
    if official:
        signals["pwc_official_code"] = True
        if official.get("num_stars") is not None:
            signals["github_stars"] = int(official["num_stars"])
    elif fallback_repo:
        signals["pwc_code"] = True
        if fallback_repo.get("num_stars") is not None:
            signals["github_stars"] = int(fallback_repo["num_stars"])
    hf = r.get("hf_artifact_summary") or {}
    artifacts = sum(int(hf.get(k) or 0) for k in ("model_count", "dataset_count", "space_count"))
    if artifacts:
        signals["pwc_hf_artifacts"] = artifacts
    tasks = [t["name"] for t in r.get("tasks") or []]
    if tasks:
        signals["pwc_tasks"] = ", ".join(tasks)
    return Item(
        id=f"arxiv:{arxiv_id}" if arxiv_id else f"pwc:{r['id']}",
        kind="paper",
        title=" ".join(r["title"].split()),
        url=f"{SITE}/{arxiv_id or r['id']}",
        sources=["Papers with Code"],
        published=published,
        found=published,
        authors=r.get("authors") or [],
        abstract=" ".join((r.get("abstract") or "").split()),
        pdf_url=r.get("url_pdf"),
        code_url=official["url"] if official else None,
        report_url=_external_report_url(r.get("url_abs")) if not arxiv_id else None,
        signals=signals,
    )


def fetch(ctx: SourceContext) -> list[Item]:
    """Every catalog paper published in the window, with its code repos, HF artifacts and tasks.

    The speech keyword filter in the pipeline narrows these down like the other broad sources.
    """
    src = ctx.cfg.source("paperswithcode")
    end = ctx.window_end.astimezone(timezone.utc)
    start_date = ctx.since.astimezone(timezone.utc).date().isoformat()
    end_date = end.date().isoformat()
    items: list[Item] = []
    page: int | None = 1
    fetched = 0
    try:
        while page:
            if fetched == MAX_PAGES:
                raise PartialFailure(items, [f"dừng sau {MAX_PAGES} trang, còn trang {page} chưa lấy"])
            resp = get_with_retry(ctx.client, API, params={
                "start_date": start_date,
                "end_date": end_date,
                "order_by": "date_published",
                "include_resources": "true",
                "page_size": src["page_size"],
                "page": page,
            })
            resp.raise_for_status()
            data = resp.json()
            for r in data["results"]:
                item = _item(r)
                # The API filters by date only, so the first and last day can spill past the window.
                if item.published and not ctx.since <= item.published <= end:
                    continue
                items.append(item)
            fetched += 1
            page = data.get("next_page")
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
        # ValueError: body is not JSON or a date is malformed; the rest: an unexpected response shape.
        if fetched == 0:  # no page succeeded yet, so there is nothing to keep
            raise
        raise PartialFailure(items, [f"{type(exc).__name__} tại trang {page}"]) from exc
    return items
