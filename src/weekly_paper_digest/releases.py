"""When a GitHub release may be judged by a technical report.

A release inherits the report linked in its repository README. For an established project that is
the original paper, which would otherwise be summarised and scored again as this week's work.
"""
from __future__ import annotations

from datetime import date, datetime

from .fulltext import normalize_arxiv_url
from .models import Item


def report_month(url: str | None) -> date | None:
    """First day of the month an arXiv report came out, read from its id (YYMM.NNNNN).

    None for every other link: its date is unknown without fetching it.
    """
    abs_url = normalize_arxiv_url(url)
    if not abs_url:
        return None
    arxiv_id = abs_url.rsplit("/", 1)[-1]
    try:
        return date(2000 + int(arxiv_id[:2]), int(arxiv_id[2:4]), 1)
    except ValueError:  # digits that are not a month, e.g. a mistyped link
        return None


def is_recent_report(url: str | None, released: datetime | None, max_age_days: int) -> bool:
    """Whether the report is known to be at most `max_age_days` older than the release.

    The id only gives the month, so the age counts from its first day: an accepted report is never
    older than the limit. A report from a month after the release is recent too.
    """
    month = report_month(url)
    if month is None or released is None:
        return False
    return (released.date() - month).days <= max_age_days


def set_aside_old_report(item: Item, max_age_days: int) -> None:
    """Turn an old or undated report of a release into a background link."""
    if item.is_release and item.report_url and not is_recent_report(item.report_url, item.published, max_age_days):
        item.background_url, item.report_url = item.report_url, None
