"""Which technical report, if any, a GitHub release may be judged by.

A repository README keeps linking the original paper of its project. Taking that link for every
release would summarise and score the old paper again as this week's work.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from urllib.parse import urlsplit

from .fulltext import extract_report_link, is_excluded_url, normalize_arxiv_url, report_links
from .http import parse_http_url
from .models import title_key

# A report may follow its release by about a month; a later date is a typo or some other document.
MAX_DAYS_AFTER_RELEASE = 31
# 2026-10-20 or 2026/10 in a URL path.
_URL_DATE_RE = re.compile(r"(?<!\d)(20\d\d)[-/](0[1-9]|1[0-2])(?:[-/](0[1-9]|[12]\d|3[01]))?(?!\d)")
_URL_RE = re.compile(r"https?://[^\s<>\"'()\[\]`]+")
# Bare URLs, which GitHub renders as links but CommonMark does not parse.
_BARE_URL_RE = re.compile(r"(?<![<(\[=\"'])\bhttps?://[^\s<>()\[\]\"'`]+")
_TRAILING_PUNCTUATION = ".,;:!?*_"
_MEDIA_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".mp3", ".mp4", ".wav")


def report_date(url: str | None) -> date | None:
    """The date a link carries, without fetching it; None when it carries none.

    An arXiv id (YYMM.NNNNN) gives the month, counted from its first day, so an accepted paper is
    never older than the limit. Other links give the date written in their path.
    """
    valid = parse_http_url(url)
    if not valid:
        return None
    try:
        if abs_url := normalize_arxiv_url(valid):
            arxiv_id = abs_url.rsplit("/", 1)[-1]
            return date(2000 + int(arxiv_id[:2]), int(arxiv_id[2:4]), 1)
        if found := _URL_DATE_RE.search(urlsplit(valid).path):
            return date(int(found[1]), int(found[2]), int(found[3] or 1))
    except ValueError:  # digits that are not a calendar date
        return None
    return None


def is_recent_report(url: str | None, released: datetime | None, max_age_days: int) -> bool:
    """Whether the link is known to be dated close to the release."""
    dated = report_date(url)
    if dated is None or released is None:
        return False
    return -MAX_DAYS_AFTER_RELEASE <= (released.date() - dated).days <= max_age_days


def _dated_writeups(readme: str, own_url: str, project: str) -> list[str]:
    """README links whose path names the project, such as /blog/2026-10-20-<project>-small."""
    name = title_key(project.rsplit("/", 1)[-1])
    if len(name) < 4:  # too short to tell the project from any other word
        return []
    found = []
    for raw in _URL_RE.findall(readme):
        url = parse_http_url(raw.rstrip(_TRAILING_PUNCTUATION))
        if not url or normalize_arxiv_url(url) or is_excluded_url(url, own_url):
            continue
        parts = urlsplit(url)
        host, path = (parts.hostname or "").removeprefix("www."), parts.path.lower()
        if path.endswith(_MEDIA_SUFFIXES):
            continue
        # A GitHub page is a report only as a PDF; a Hugging Face page only as a blog post.
        if (host == "github.com" and not path.endswith(".pdf")) or (host == "huggingface.co" and not path.startswith("/blog/")):
            continue
        if name in title_key(path):
            found.append(url)
    return found


def choose_release_report(
    notes: str, readme: str | None, *,
    released: datetime | None, own_url: str, project: str, max_age_days: int,
) -> tuple[str | None, str | None]:
    """(the report this release is judged by, an older link kept as background).

    A link the authors put in the release notes as the report belongs to this release, unless its
    date says otherwise. A README link has to prove it is recent. An old paper hides neither.
    """
    def recent(url: str) -> bool:
        return is_recent_report(url, released, max_age_days)

    notes_links = report_links(
        _BARE_URL_RE.sub(lambda m: f"<{m[0].rstrip(_TRAILING_PUNCTUATION)}>", notes),
        own_url=own_url, own_title=project, unlabelled_blogs=False,
    )
    readme_arxiv = [u for u in report_links(readme, own_url=own_url, own_title=project) if normalize_arxiv_url(u)]
    candidates = [
        *(u for u in notes_links if recent(u) or (not normalize_arxiv_url(u) and report_date(u) is None)),
        *(u for u in readme_arxiv if recent(u)),
        *(u for u in _dated_writeups(readme or "", own_url, project) if recent(u)),
    ]
    report = candidates[0] if candidates else None
    # What the notes or the README present as the report, shown as background when it is not this release's.
    standing = (extract_report_link(text, own_url=own_url, own_title=project) for text in (notes, readme))
    return report, next((u for u in standing if u and u != report and not recent(u)), None)
