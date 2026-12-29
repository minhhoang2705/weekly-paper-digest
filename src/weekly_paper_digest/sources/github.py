from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone

import httpx

from ..fulltext import excerpt, extract_report_link, github_readme
from ..http import github_headers
from ..models import Item
from ..releases import choose_release_report
from . import PartialFailure, SourceContext

SEARCH_API = "https://api.github.com/search/repositories"
USER_REPOS_API = "https://api.github.com/users/{org}/repos"
RELEASES_API = "https://api.github.com/repos/{full_name}/releases"


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _is_rate_limited(resp: httpx.Response) -> bool:
    return resp.status_code in (403, 429) and resp.headers.get("X-RateLimit-Remaining") == "0"


def _safe_readme(client: httpx.Client, full_name: str) -> str | None:
    try:
        return github_readme(client, full_name)
    except httpx.HTTPError:
        return None


def _in_window_releases(ctx: SourceContext, full_name: str) -> tuple[list[dict], bool]:
    """Fetch up to 5 recent releases; return (up to 3 non-draft releases in [since, window_end], rate_limited)."""
    resp = ctx.client.get(RELEASES_API.format(full_name=full_name), headers=github_headers(), params={"per_page": 5})
    if _is_rate_limited(resp):
        return [], True
    resp.raise_for_status()
    out: list[dict] = []
    for rel in resp.json():
        if not isinstance(rel, dict) or rel.get("draft"):
            continue
        pub = _dt(rel.get("published_at"))
        if pub is None or not (ctx.since <= pub <= ctx.window_end):
            continue
        out.append(rel)
        if len(out) >= 3:
            break
    return out, False


def fetch(ctx: SourceContext) -> list[Item]:
    """Recently created popular speech repos + watched lab org repos & in-window releases."""
    src = ctx.cfg.source("github")
    created_after_dt = ctx.now - timedelta(days=src["created_within_days"])
    created_after = created_after_dt.date().isoformat()
    speech_topics = {t.lower() for t in (src.get("topics") or ())}
    kw = ctx.cfg.keyword_regex()
    # Search API: 30 req/min with a token, 10 without.
    pause = 2.5 if os.environ.get("GITHUB_TOKEN") else 7.0
    items: dict[str, Item] = {}
    failures: list[str] = []
    succeeded = False

    for i, topic in enumerate(src["topics"]):
        if i:
            time.sleep(pause)
        resp = ctx.client.get(SEARCH_API, headers=github_headers(), params={
            "q": f"topic:{topic} created:>={created_after} stars:>={src['min_stars']}",
            "sort": "stars", "order": "desc", "per_page": 20,
        })
        resp.raise_for_status()
        succeeded = True
        for r in resp.json().get("items", []):
            if r["full_name"] in items or r.get("fork") or r.get("archived"):
                continue
            item = Item(
                id=f"gh:{r['full_name'].lower()}",
                kind="repo",
                title=r["full_name"],
                url=r["html_url"],
                sources=["GitHub"],
                published=_dt(r["created_at"]),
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
            if ctx.state.is_seen(item, ctx.week):
                continue
            items[r["full_name"]] = item

    for item in items.values():
        # One-line descriptions are too thin to triage/score; the README carries the substance.
        readme = _safe_readme(ctx.client, item.id.removeprefix("gh:"))
        if readme:
            item.abstract = f"{item.abstract}\n\nREADME: {excerpt(readme)}".strip()
            item.report_url = extract_report_link(readme, own_url=item.url, own_title=item.title)

    watched_orgs = src.get("watched_orgs") or []
    watched_per_org = int(src.get("watched_per_org") or 15)
    rate_limited = False

    for org in watched_orgs:
        if rate_limited:
            failures.append(f"org {org}: rate limited")
            continue
        try:
            resp = ctx.client.get(
                USER_REPOS_API.format(org=org),
                headers=github_headers(),
                params={"sort": "pushed", "direction": "desc", "per_page": watched_per_org},
            )
            if _is_rate_limited(resp):
                rate_limited = True
                failures.append(f"org {org}: rate limited")
                continue
            resp.raise_for_status()
            repos = resp.json()
            if not isinstance(repos, list):
                raise TypeError("expected list of repos")
            succeeded = True
        except Exception as exc:  # noqa: BLE001 - isolate per-org errors
            failures.append(f"org {org}: {type(exc).__name__}")
            continue

        for r in repos:
            if rate_limited:
                break
            try:
                if not isinstance(r, dict):
                    raise TypeError("repo row is not a dict")
                if r.get("fork") or r.get("archived"):
                    continue
                full_name = r["full_name"]
                html_url = r["html_url"]
                owner_login = r["owner"]["login"]
                created_at = _dt(r["created_at"])
                pushed_at = _dt(r.get("pushed_at"))
                if created_at is None:
                    continue
                repo_id = f"gh:{full_name.lower()}"
                repo_probe = Item(id=repo_id, kind="repo", title=full_name, url=html_url, sources=["GitHub"])
                seen_repo = ctx.state.is_seen(repo_probe, ctx.week)
                repo_topics = [t.lower() for t in (r.get("topics") or ()) if isinstance(t, str)]
                has_speech_topic = bool(speech_topics & set(repo_topics))
                desc = r.get("description") or ""

                if created_at >= created_after_dt and not seen_repo:
                    if full_name in items:
                        items[full_name].signals.setdefault("watched_org", org)
                        continue
                    readme = _safe_readme(ctx.client, full_name)
                    readme_excerpt = excerpt(readme) if readme else ""
                    if not has_speech_topic and not kw.search(f"{full_name} {desc} {readme_excerpt}"):
                        continue
                    report_url = extract_report_link(readme, own_url=html_url, own_title=full_name)
                    abstract = f"{desc}\n\nREADME: {readme_excerpt}".strip() if readme_excerpt else desc
                    signals: dict = {
                        "github_stars": int(r.get("stargazers_count") or 0),
                        "github_forks": int(r.get("forks_count") or 0),
                        "topics": ", ".join(r.get("topics") or ()),
                        "watched_org": org,
                    }
                    # Fold any in-window non-draft releases into the new repo item (no duplicate gh-release).
                    folded_release_ids: list[str] = []
                    in_win, hit_limit = _in_window_releases(ctx, full_name)
                    if hit_limit:
                        rate_limited = True
                        failures.append(f"repo {full_name}: rate limited")
                    elif in_win:
                        rel_notes: list[str] = []
                        for rel in in_win:
                            tag = (rel.get("tag_name") or "").strip()
                            if tag:
                                rel_id = f"gh-release:{full_name.lower()}@{tag}"
                                if rel_id not in folded_release_ids:
                                    folded_release_ids.append(rel_id)
                            body = rel.get("body") or ""
                            if not report_url:
                                report_url = extract_report_link(body, own_url=html_url, own_title=full_name)
                            note = excerpt(body, limit=600) if body else (rel.get("name") or tag)
                            if tag or note:
                                rel_notes.append(f"{tag}: {note}".strip(": "))
                        if first_tag := (in_win[0].get("tag_name") or "").strip():
                            signals["release_tag"] = first_tag
                        if rel_notes:
                            abstract = f"{abstract}\n\nReleases: {' | '.join(rel_notes)}".strip()
                    items[full_name] = Item(
                        id=repo_id,
                        kind="repo",
                        title=full_name,
                        url=html_url,
                        sources=["GitHub"],
                        published=created_at,
                        found=ctx.now,
                        authors=[owner_login],
                        abstract=abstract,
                        code_url=html_url,
                        report_url=report_url,
                        merged_ids=folded_release_ids,
                        signals=signals,
                    )
                elif pushed_at is not None and pushed_at >= ctx.since:
                    in_win, hit_limit = _in_window_releases(ctx, full_name)
                    if hit_limit:
                        rate_limited = True
                        failures.append(f"repo {full_name}: rate limited")
                        break
                    if not in_win:
                        continue
                    readme = _safe_readme(ctx.client, full_name)
                    readme_excerpt = excerpt(readme) if readme else ""
                    for rel in in_win:
                        tag = (rel.get("tag_name") or "").strip()
                        if not tag:
                            continue
                        rel_name = (rel.get("name") or "").strip()
                        rel_body = rel.get("body") or ""
                        rel_excerpt = excerpt(rel_body) if rel_body else ""
                        if not has_speech_topic and not kw.search(
                            f"{full_name} {desc} {rel_name} {rel_excerpt} {readme_excerpt}"
                        ):
                            continue
                        rel_id = f"gh-release:{full_name.lower()}@{tag}"
                        if rel_id in items:
                            continue
                        rel_title = (
                            f"{full_name} {tag} — {rel_name}"
                            if rel_name and rel_name.lower() != tag.lower()
                            else f"{full_name} {tag}"
                        )
                        parts = [desc]
                        if rel_excerpt:
                            parts.append(f"Release {tag}: {rel_excerpt}")
                        if readme_excerpt:
                            parts.append(f"README: {readme_excerpt}")
                        released = _dt(rel.get("published_at"))
                        rel_report, rel_background = choose_release_report(
                            rel_body, readme, released=released, own_url=html_url, project=full_name,
                            max_age_days=ctx.cfg.release_report_max_age_days,
                        )
                        items[rel_id] = Item(
                            id=rel_id,
                            kind="repo",
                            title=rel_title,
                            url=rel.get("html_url") or html_url,
                            sources=["GitHub"],
                            published=released,
                            found=ctx.now,
                            authors=[owner_login],
                            abstract="\n\n".join(p for p in parts if p),
                            code_url=html_url,
                            report_url=rel_report,
                            background_url=rel_background,
                            signals={
                                "github_stars": int(r.get("stargazers_count") or 0),
                                "github_forks": int(r.get("forks_count") or 0),
                                "topics": ", ".join(r.get("topics") or ()),
                                "watched_org": org,
                                "release_tag": tag,
                            },
                        )
            except Exception as exc:  # noqa: BLE001 - isolate bad repo row/API error
                failures.append(f"repo {org}: {type(exc).__name__}")

    if failures:
        if items or succeeded:
            raise PartialFailure(list(items.values()), failures)
        raise RuntimeError("; ".join(failures))
    return list(items.values())
