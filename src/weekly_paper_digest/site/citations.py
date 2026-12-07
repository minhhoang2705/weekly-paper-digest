"""OpenAlex citation & reference cache for arXiv items (free, no API key, offline-safe at build time)."""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

OPENALEX_BATCH = 45
_ARXIV_ID_RE = re.compile(r"^arxiv:(\d{4}\.\d{4,5})(?:v\d+)?$", re.I)
_DOI_ARXIV_RE = re.compile(r"10\.48550/arxiv\.(\d{4}\.\d{4,5})(?:v\d+)?$", re.I)


def arxiv_base_id(item_id: str) -> str | None:
    m = _ARXIV_ID_RE.match((item_id or "").strip())
    return m.group(1) if m else None


def load_citation_cache(cache_path: Path) -> dict[str, dict[str, Any]]:
    if not cache_path.exists():
        return {}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_citation_cache(cache_path: Path, cache: dict[str, dict[str, Any]]) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(
        json.dumps(cache, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def _short_work_id(openalex_url: str) -> str:
    return openalex_url.rsplit("/", 1)[-1] if openalex_url else ""


def fetch_openalex_citations(
    item_ids: list[str],
    cache_path: Path,
    *,
    force_refresh: bool = False,
    timeout: float = 12.0,
) -> dict[str, dict[str, Any]]:
    """Batch-fetch OpenAlex metadata (work id, cited_by_count, referenced_works) for arXiv items."""
    cache = load_citation_cache(cache_path)
    targets: list[tuple[str, str]] = []
    for item_id in item_ids:
        aid = arxiv_base_id(item_id)
        if not aid:
            continue
        if force_refresh or aid not in cache:
            targets.append((item_id, aid))

    if not targets:
        return cache

    headers = {"User-Agent": "WeeklyPaperDigest/1.0 (https://github.com/minhhoang2705/weekly-paper-digest)"}
    for start in range(0, len(targets), OPENALEX_BATCH):
        chunk = targets[start : start + OPENALEX_BATCH]
        dois = "|".join(f"https://doi.org/10.48550/arXiv.{aid}" for _, aid in chunk)
        params = urllib.parse.urlencode(
            {
                "filter": f"doi:{dois}",
                "per-page": str(len(chunk)),
                "select": "id,doi,cited_by_count,referenced_works",
            }
        )
        url = f"https://api.openalex.org/works?{params}"
        found_aids: set[str] = set()
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            for w in payload.get("results") or []:
                doi = str(w.get("doi") or "")
                m = _DOI_ARXIV_RE.search(doi)
                if not m:
                    continue
                aid = m.group(1)
                found_aids.add(aid)
                refs = [_short_work_id(r) for r in (w.get("referenced_works") or []) if r]
                cache[aid] = {
                    "openalex_id": _short_work_id(str(w.get("id") or "")),
                    "cited_by_count": int(w.get("cited_by_count") or 0),
                    "referenced_works": refs,
                }
        except Exception:
            # Never fail a build if OpenAlex is unreachable; keep what we have.
            continue

        # Record checked misses as empty entries so repeated builds don't hammer the API.
        for _, aid in chunk:
            if aid not in found_aids and aid not in cache:
                cache[aid] = {"openalex_id": "", "cited_by_count": 0, "referenced_works": []}
        if start + OPENALEX_BATCH < len(targets):
            time.sleep(0.15)

    save_citation_cache(cache_path, cache)
    return cache
