"""Podcast views for the site and the feed podcast apps subscribe to."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from email.utils import format_datetime
from xml.sax.saxutils import escape, quoteattr

from ..podcast.episode import timestamp

ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
ATOM_NS = "http://www.w3.org/2005/Atom"
COVER_NAME = "podcast-cover.jpg"  # square artwork, published under assets/ along with the feed
# Characters XML 1.0 does not allow at all, even escaped. Titles come from third parties.
_XML_ILLEGAL = re.compile(r"[^\t\n\r\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]")


def episode_view(episode: dict, by_id: dict[str, dict]) -> dict:
    """An episode with what the templates show: start labels and links to the archive's item pages."""
    segments = [
        {**segment, "at": timestamp(segment["start"]), "slug": by_id.get(segment.get("item_id"), {}).get("slug")}
        for segment in episode["segments"]
    ]
    return {**episode, "segments": segments, "minutes": max(1, round(episode["audio"]["seconds"] / 60))}


def _text(value: str) -> str:
    return escape(_XML_ILLEGAL.sub("", value))


def _rfc822(value: str) -> str:
    moment = datetime.fromisoformat(value)
    return format_datetime(moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc))


def build_podcast_xml(site_title: str, site_url: str, episodes: list[dict], plain_tex_fn) -> str:
    """RSS 2.0 with the iTunes tags, newest episode first. `episodes` must not be empty.

    Every link is absolute: without a public site address they point at the audio files, and the
    tags that need the site (artwork, the feed's own address) are left out.
    """
    base = site_url.rstrip("/")
    page = f"{base}/podcast.html" if base else episodes[0]["audio"]["url"]
    title = f"{site_title} · Podcast"
    about = "Bản tin nghiên cứu giọng nói hằng tuần bằng tiếng Việt. Cả hai giọng đọc đều do AI tạo."
    entries = []
    for episode in episodes:
        audio = episode["audio"]
        link = f"{base}/podcast/{episode['week']}.html" if base else audio["url"]
        chapters = "\n".join(
            f"{timestamp(s['start'])} {plain_tex_fn(s['title'])}" for s in episode["segments"]
        )
        entries.append(
            "    <item>\n"
            f"      <title>{_text(episode['title'])}</title>\n"
            f"      <link>{_text(link)}</link>\n"
            f"      <guid isPermaLink=\"false\">{_text('podcast-' + episode['week'])}</guid>\n"
            f"      <pubDate>{_rfc822(episode['generated_at'])}</pubDate>\n"
            f"      <description>{_text(about + chr(10) + chapters)}</description>\n"
            f"      <enclosure url={quoteattr(_XML_ILLEGAL.sub('', audio['url']))} "
            f"length=\"{int(audio['bytes'])}\" type={quoteattr(audio['type'])}/>\n"
            f"      <itunes:duration>{round(audio['seconds'])}</itunes:duration>\n"
            "      <itunes:explicit>false</itunes:explicit>\n"
            "    </item>"
        )
    site_tags = (
        f"    <atom:link href={quoteattr(base + '/podcast.xml')} rel=\"self\" type=\"application/rss+xml\"/>\n"
        f"    <itunes:image href={quoteattr(f'{base}/assets/{COVER_NAME}')}/>\n"
    ) if base else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<rss version="2.0" xmlns:itunes="{ITUNES_NS}" xmlns:atom="{ATOM_NS}">\n'
        "  <channel>\n"
        f"    <title>{_text(title)}</title>\n"
        f"    <link>{_text(page)}</link>\n"
        f"{site_tags}"
        "    <itunes:type>episodic</itunes:type>\n"
        f"    <description>{_text(about)}</description>\n"
        "    <language>vi</language>\n"
        f"    <itunes:author>{_text(site_title)}</itunes:author>\n"
        "    <itunes:category text=\"Technology\"/>\n"
        "    <itunes:explicit>false</itunes:explicit>\n"
        # The newest episode's date, not the build time: an unchanged feed stays byte for byte the same.
        f"    <lastBuildDate>{_rfc822(episodes[0]['generated_at'])}</lastBuildDate>\n"
        + "\n".join(entries)
        + "\n  </channel>\n</rss>\n"
    )
