from __future__ import annotations

import os
import time
from datetime import datetime, timedelta

import httpx

from ..fulltext import excerpt, extract_report_link, github_readme
from ..http import get_with_retry, github_headers
from ..models import Item
from . import PartialFailure, SourceContext

SEARCH_API = "https://api.github.com/search/repositories"
USER_REPOS_API = "https://api.github.com/users/{org}/repos"
RELEASES_API = "https://api.github.com/repos/{full_name}/releases"


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def _latest_release_in_window(ctx: SourceContext, full_name: str) -> tuple[dict, datetime] | None:
    resp = get_with_retry(
        ctx.client,
        RELEASES_API.format(full_name=full_name),
        headers=github_headers(),
        params={"per_page": 5},
    )
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    rows = resp.json()
    if not isinstance(rows, list):
        raise TypeError(f"expected list of releases for {full_name}")
    best: tuple[dict, datetime] | None = None
    for rel in rows:
        if rel.get("draft"):
            continue
        published = _dt(rel.get("published_at") or rel.get("created_at"))
        if published is None or not (ctx.since <= published <= ctx.window_end):
            continue
        if best is None or published > best[1]:
            best = (rel, published)
    return best


def _join_parts(*parts: str) -> str:
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


def fetch(ctx: SourceContext) -> list[Item]:
    """Recently created popular speech repos, plus new repos and GitHub Releases from watched lab orgs."""
    src = ctx.cfg.source("github")
    created_after_dt = ctx.now - timedelta(days=src["created_within_days"])
    created_after = created_after_dt.date().isoformat()
    speech_topics = {t.lower() for t in src.get("topics", [])}
    kw = ctx.cfg.keyword_regex()
    # Search API: 30 req/min with a token, 10 without.
    pause = 2.5 if os.environ.get("GITHUB_TOKEN") else 7.0

    items: dict[str, Item] = {}
    failures: list[str] = []
    first_exc: Exception | None = None
    succeeded = 0

    for i, topic in enumerate(src.get("topics", [])):
        if i:
            time.sleep(pause)
        try:
            resp = get_with_retry(
                ctx.client,
                SEARCH_API,
                headers=github_headers(),
                params={
                    "q": f"topic:{topic} created:>={created_after} stars:>={src['min_stars']}",
                    "sort": "stars",
                    "order": "desc",
                    "per_page": 20,
                },
            )
            resp.raise_for_status()
            for r in resp.json().get("items", []):
                key = f"gh:{r['full_name'].lower()}"
                if key in items or r.get("fork") or r.get("archived"):
                    continue
                items[key] = Item(
                    id=key,
                    kind="repo",
                    title=r["full_name"],
                    url=r["html_url"],
                    sources=["GitHub"],
                    published=_dt(r.get("created_at")),
                    found=ctx.now,
                    authors=[r["owner"]["login"]],
                    abstract=r.get("description") or "",
                    code_url=r["html_url"],
                    signals={
                        "github_stars": int(r["stargazers_count"]),
                        "github_forks": int(r["forks_count"]),
                        "topics": ", ".join(r.get("topics", [])),
                    },
                )
            succeeded += 1
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
            first_exc = first_exc or exc
            failures.append(f"{type(exc).__name__} tại topic {topic}")

    for item in items.values():
        # One-line descriptions are too thin to triage/score; the README carries the substance.
        try:
            readme = github_readme(ctx.client, item.id.removeprefix("gh:"))
        except httpx.HTTPError:
            readme = None
        if readme:
            item.abstract = f"{item.abstract}\n\nREADME: {excerpt(readme)}".strip()
            item.report_url = item.report_url or extract_report_link(readme, own_url=item.url)

    cutoff_pushed = min(created_after_dt, ctx.since)
    for org in src.get("watched_orgs", []):
        try:
            resp = get_with_retry(
                ctx.client,
                USER_REPOS_API.format(org=org),
                headers=github_headers(),
                params={"sort": "pushed", "direction": "desc", "per_page": src.get("watched_per_org", 15)},
            )
            resp.raise_for_status()
            repos = resp.json()
            if not isinstance(repos, list):
                raise TypeError(f"expected list for org {org}")
            for r in repos:
                if r.get("fork") or r.get("archived"):
                    continue
                pushed_at = _dt(r.get("pushed_at"))
                if pushed_at is not None and pushed_at < cutoff_pushed:
                    break  # sorted by pushed desc
                created_at = _dt(r.get("created_at"))
                full_name = r["full_name"]
                repo_key = f"gh:{full_name.lower()}"
                description = r.get("description") or ""
                r_topics = [t.lower() for t in (r.get("topics") or [])]
                has_speech_topic = bool(set(r_topics) & speech_topics)

                # Case 1: Newly created repo in the watched org (no min_stars or topic gate required).
                if created_at is not None and created_at >= created_after_dt:
                    if repo_key in items:
                        continue
                    readme = github_readme(ctx.client, full_name)
                    readme_excerpt = excerpt(readme) if readme else ""
                    if not has_speech_topic and not kw.search(f"{full_name} {description} {readme_excerpt}"):
                        continue
                    rel_hit: tuple[dict, datetime] | None = None
                    if pushed_at is None or pushed_at >= ctx.since:
                        try:
                            rel_hit = _latest_release_in_window(ctx, full_name)
                        except (httpx.HTTPError, ValueError, KeyError, TypeError):
                            rel_hit = None
                    rel_part = ""
                    rel_body = ""
                    signals: dict[str, int | str | bool] = {
                        "github_stars": int(r.get("stargazers_count") or 0),
                        "github_forks": int(r.get("forks_count") or 0),
                    }
                    if r.get("topics"):
                        signals["topics"] = ", ".join(r["topics"])
                    if rel_hit is not None:
                        rel, _ = rel_hit
                        rel_title = (rel.get("name") or "").strip() or rel["tag_name"]
                        rel_body = (rel.get("body") or "").strip()
                        rel_part = f"Release {rel_title}: {excerpt(rel_body)}" if rel_body else f"Release {rel_title}"
                        signals["release_tag"] = rel["tag_name"]
                    readme_part = f"README: {readme_excerpt}" if readme_excerpt else ""
                    report_url = (
                        extract_report_link(rel_body, own_url=r["html_url"])
                        or extract_report_link(readme, own_url=r["html_url"])
                    )
                    items[repo_key] = Item(
                        id=repo_key,
                        kind="repo",
                        title=full_name,
                        url=r["html_url"],
                        sources=["GitHub"],
                        published=created_at,
                        found=ctx.now,
                        authors=[r["owner"]["login"]],
                        abstract=_join_parts(description, rel_part, readme_part),
                        code_url=r["html_url"],
                        report_url=report_url,
                        signals=signals,
                    )
                    continue

                # Case 2: Existing repo with recent push -> check for new GitHub Releases in [since, window_end].
                if pushed_at is None or pushed_at < ctx.since:
                    continue
                rel_hit = _latest_release_in_window(ctx, full_name)
                if rel_hit is None:
                    continue
                rel, rel_published_at = rel_hit
                tag = rel["tag_name"]
                rel_key = f"gh-release:{full_name.lower()}@{tag}"
                if rel_key in items:
                    continue
                rel_title = (rel.get("name") or "").strip() or tag
                rel_body = (rel.get("body") or "").strip()
                readme = github_readme(ctx.client, full_name)
                readme_excerpt = excerpt(readme) if readme else ""
                rel_excerpt = excerpt(rel_body) if rel_body else ""
                if not has_speech_topic and not kw.search(
                    f"{full_name} {rel_title} {rel_excerpt} {description} {readme_excerpt}"
                ):
                    continue
                title = rel_title if rel_title.lower().startswith(full_name.lower()) else f"{full_name} ({rel_title})"
                rel_part = f"Release {rel_title}: {rel_excerpt}" if rel_excerpt else f"Release {rel_title}"
                readme_part = f"README: {readme_excerpt}" if readme_excerpt else ""
                signals = {
                    "github_stars": int(r.get("stargazers_count") or 0),
                    "github_forks": int(r.get("forks_count") or 0),
                    "release_tag": tag,
                }
                if r.get("topics"):
                    signals["topics"] = ", ".join(r["topics"])
                report_url = (
                    extract_report_link(rel_body, own_url=rel["html_url"])
                    or extract_report_link(readme, own_url=r["html_url"])
                )
                items[rel_key] = Item(
                    id=rel_key,
                    kind="repo",
                    title=title,
                    url=rel["html_url"],
                    sources=["GitHub"],
                    published=rel_published_at,
                    found=ctx.now,
                    authors=[r["owner"]["login"]],
                    abstract=_join_parts(description, rel_part, readme_part),
                    code_url=r["html_url"],
                    report_url=report_url,
                    signals=signals,
                )
            succeeded += 1
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
            first_exc = first_exc or exc
            failures.append(f"{type(exc).__name__} tại org {org}")

    if failures:
        if succeeded == 0 and not items and first_exc is not None:
            raise first_exc
        raise PartialFailure(list(items.values()), failures)
    return list(items.values())
