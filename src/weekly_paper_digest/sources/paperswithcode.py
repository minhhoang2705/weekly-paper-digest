from __future__ import annotations

from datetime import datetime, timezone

from ..models import Item
from . import SourceContext

API = "https://paperswithcode.co/api/v1/papers/"
SITE = "https://paperswithcode.co/paper"


def _item(r: dict) -> Item:
    """One catalog paper. arXiv papers share the `arxiv:` id, so dedupe folds these signals into them."""
    arxiv_id = r.get("arxiv_id")
    published = datetime.fromisoformat(r["published"]).replace(tzinfo=timezone.utc) if r.get("published") else None
    repos = r.get("repositories") or []
    official = next((x for x in repos if x.get("is_official")), repos[0] if repos else None)
    signals: dict = {}
    if official:
        signals["pwc_official_code" if official.get("is_official") else "pwc_code"] = True
        if official.get("num_stars") is not None:
            signals["github_stars"] = int(official["num_stars"])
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
        signals=signals,
    )


def fetch(ctx: SourceContext) -> list[Item]:
    """Every catalog paper published in the window, with its code repos, HF artifacts and tasks.

    The speech keyword filter in the pipeline narrows these down like the other broad sources.
    """
    src = ctx.cfg.source("paperswithcode")
    items: list[Item] = []
    page: int | None = 1
    while page:
        resp = ctx.client.get(API, params={
            "start_date": ctx.since.date().isoformat(),
            "end_date": ctx.now.date().isoformat(),
            "order_by": "date_published",
            "include_resources": "true",
            "page_size": src["page_size"],
            "page": page,
        })
        resp.raise_for_status()
        data = resp.json()
        items.extend(_item(r) for r in data["results"])
        page = data.get("next_page")
    return items
