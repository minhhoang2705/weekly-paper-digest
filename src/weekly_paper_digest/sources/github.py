from __future__ import annotations

import os
import re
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
PATCH_TAG_RE = re.compile(r"^v?\d+\.\d+\.([1-9]\d*)(?:[-+].*)?$", re.I)
MINOR_PATCH_BODY_MAX = 400


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def _safe_report_link(markdown: str | None, *, own_url: str, own_title: str) -> str | None:
    try:
        return extract_report_link(markdown, own_url=own_url, own_title=own_title)
    except (ValueError, httpx.InvalidURL):
        return None


def _is_rate_limit_exhausted(exc: Exception) -> bool:
    if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
        resp = exc.response
        return resp.status_code in (403, 429) and resp.headers.get("X-RateLimit-Remaining") == "0"
    return False


def _is_patch_only_tag_with_short_body(tag: str, body: str) -> bool:
    return bool(PATCH_TAG_RE.match(tag.strip())) and len(body.strip()) < MINOR_PATCH_BODY_MAX


def _release_rank(rel: dict, published: datetime, *, own_url: str, own_title: str) -> tuple:
    tag = rel.get("tag_name") or ""
    body = (rel.get("body") or "").strip()
    has_report = bool(_safe_report_link(body, own_url=own_url, own_title=own_title))
    not_minor_patch = not _is_patch_only_tag_with_short_body(tag, body)
    return (has_report, not_minor_patch, len(body), published)


def _best_release_in_window(ctx: SourceContext, full_name: str, repo_url: str) -> tuple[dict, datetime] | None:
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
    in_window: list[tuple[dict, datetime]] = []
    for rel in rows:
        if rel.get("draft"):
            continue
        published = _dt(rel.get("published_at") or rel.get("created_at"))
        if published is None or not (ctx.since <= published <= ctx.window_end):
            continue
        in_window.append((rel, published))
    if not in_window:
        return None
    return max(
        in_window,
        key=lambda pair: _release_rank(pair[0], pair[1], own_url=repo_url, own_title=full_name),
    )


def _join_parts(*parts: str) -> str:
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


def _is_seen(ctx: SourceContext, item: Item) -> bool:
    return ctx.state is not None and ctx.state.is_seen(item, ctx.week)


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
    rate_limited = False

    def record_failure(label: str, exc: Exception) -> bool:
        nonlocal first_exc, rate_limited
        first_exc = first_exc or exc
        failures.append(f"{label}: {type(exc).__name__}")
        if _is_rate_limit_exhausted(exc):
            rate_limited = True
            return True
        return False

    topic_candidates: list[Item] = []
    for i, topic in enumerate(src.get("topics", [])):
        if rate_limited:
            break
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
                item = Item(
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
                if _is_seen(ctx, item):
                    continue
                items[key] = item
                topic_candidates.append(item)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError, AttributeError) as exc:
            if record_failure(f"topic {topic}", exc):
                break

    for item in topic_candidates:
        if rate_limited:
            break
        try:
            # One-line descriptions are too thin to triage/score; the README carries the substance.
            readme = github_readme(ctx.client, item.id.removeprefix("gh:"))
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
            if record_failure(item.title, exc):
                break
            readme = None
        if readme:
            item.abstract = f"{item.abstract}\n\nREADME: {excerpt(readme)}".strip()
            item.report_url = item.report_url or _safe_report_link(readme, own_url=item.url, own_title=item.title)

    cutoff_pushed = min(created_after_dt, ctx.since)
    for org in src.get("watched_orgs", []):
        if rate_limited:
            break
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
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError, AttributeError) as exc:
            if record_failure(f"org {org}", exc):
                break
            continue

        for r in repos:
            if rate_limited:
                break
            if r.get("fork") or r.get("archived"):
                continue
            pushed_at = _dt(r.get("pushed_at"))
            if pushed_at is not None and pushed_at < cutoff_pushed:
                break  # sorted by pushed desc
            full_name = r["full_name"]
            try:
                created_at = _dt(r.get("created_at"))
                repo_key = f"gh:{full_name.lower()}"
                description = r.get("description") or ""
                r_topics = [t.lower() for t in (r.get("topics") or [])]
                has_speech_topic = bool(set(r_topics) & speech_topics)

                # Case 1: Newly created repo in the watched org (no min_stars or topic gate required).
                # If this <30d repo was already published in an earlier week, fall through to Case 2
                # so a newer major GitHub Release in this window is still emitted as `gh-release:`.
                if created_at is not None and created_at >= created_after_dt:
                    probe = Item(
                        id=repo_key,
                        kind="repo",
                        title=full_name,
                        url=r["html_url"],
                        sources=["GitHub"],
                    )
                    if not _is_seen(ctx, probe):
                        if repo_key in items:
                            continue
                        readme = github_readme(ctx.client, full_name)
                        readme_excerpt = excerpt(readme) if readme else ""
                        if not has_speech_topic and not kw.search(f"{full_name} {description} {readme_excerpt}"):
                            continue
                        rel_hit: tuple[dict, datetime] | None = None
                        if pushed_at is None or pushed_at >= ctx.since:
                            try:
                                rel_hit = _best_release_in_window(ctx, full_name, r["html_url"])
                            except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError) as exc:
                                if record_failure(full_name, exc):
                                    break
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
                            _safe_report_link(rel_body, own_url=r["html_url"], own_title=full_name)
                            or _safe_report_link(readme, own_url=r["html_url"], own_title=full_name)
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

                # Case 2: Existing repo (or <30d repo already published in an earlier week) with recent push ->
                # check for substantive non-draft GitHub Releases in [since, window_end].
                if pushed_at is None or pushed_at < ctx.since:
                    continue
                rel_hit = _best_release_in_window(ctx, full_name, r["html_url"])
                if rel_hit is None:
                    continue
                rel, rel_published_at = rel_hit
                tag = rel["tag_name"]
                rel_key = f"gh-release:{full_name.lower()}@{tag}"
                if rel_key in items:
                    continue
                rel_title = (rel.get("name") or "").strip() or tag
                title = rel_title if rel_title.lower().startswith(full_name.lower()) else f"{full_name} ({rel_title})"
                rel_probe = Item(id=rel_key, kind="repo", title=title, url=rel["html_url"], sources=["GitHub"])
                if _is_seen(ctx, rel_probe):
                    continue
                rel_body = (rel.get("body") or "").strip()
                readme = github_readme(ctx.client, full_name)
                readme_excerpt = excerpt(readme) if readme else ""
                rel_excerpt = excerpt(rel_body) if rel_body else ""
                if not has_speech_topic and not kw.search(
                    f"{full_name} {rel_title} {rel_excerpt} {description} {readme_excerpt}"
                ):
                    continue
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
                    _safe_report_link(rel_body, own_url=rel["html_url"], own_title=full_name)
                    or _safe_report_link(readme, own_url=r["html_url"], own_title=full_name)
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
            except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError, AttributeError) as exc:
                if record_failure(full_name, exc):
                    break

    if failures:
        if items:
            raise PartialFailure(list(items.values()), failures)
        if first_exc is not None:
            raise first_exc
        raise RuntimeError("; ".join(failures))
    return list(items.values())
