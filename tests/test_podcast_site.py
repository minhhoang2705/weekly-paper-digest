"""Podcast pages and feed: with episodes, without any, and with hostile text."""
import json
import re
import shutil
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

import pytest

from weekly_paper_digest.config import load_config
from weekly_paper_digest.models import CRITERIA, Item
from weekly_paper_digest.podcast.episode import release_url
from weekly_paper_digest.site import build as build_module
from weekly_paper_digest.site.build import Site

REPO = load_config(Path("config.yaml")).site["repo_url"]
ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
HOSTILE = '"><script>alert(1)</script> & <b>\x0b'


def episode(week: str, title: str = "Fast Speech", item_id: str = "arxiv:1") -> dict:
    segment = {"key": "intro", "role": "intro", "item_id": None, "kind": None, "title": "Mở đầu",
               "start": 0.0, "seconds": 20.0, "turns": [{"speaker": "host", "text": "Chào mọi người."}]}
    item = {**segment, "key": "item_01", "role": "deep", "item_id": item_id, "kind": "paper", "title": title,
            "start": 20.6, "seconds": 90.0, "turns": [{"speaker": "expert", "text": title}]}
    return {
        "week": week, "title": f"Digest tuần {week}", "description": title,
        "generated_at": "2026-12-28T02:00:00+00:00",
        "audio": {"url": release_url(REPO, week),
                  "bytes": 5_600_000, "type": "audio/mpeg", "seconds": 701.4},
        "segments": [segment, item],
    }


@pytest.fixture
def root(tmp_path):
    (tmp_path / "data").mkdir()
    item = Item(
        id="arxiv:1", kind="paper", title="Fast Speech", url="https://arxiv.org/abs/1", sources=["arXiv"],
        published=datetime(2026, 12, 27, tzinfo=timezone.utc), abstract="speech", topic="TTS", total=80.0,
        scores=dict.fromkeys(CRITERIA, 4), reasons=dict.fromkeys(CRITERIA, "Rõ."), summary={**dict.fromkeys(("tldr", "problem", "method", "setup", "limitations", "takeaways", "context"), "Đọc."),
                 **dict.fromkeys(("results", "strengths", "weaknesses"), ["Đọc nhanh."])},
    )
    run = {"week": "2026-W52", "generated_at": "2026-12-28T01:30:00+00:00", "since": "2026-12-18T01:30:00+00:00",
           "stats": {}, "warnings": [], "items": [{**item.to_json(), "rank": 1}]}
    (tmp_path / "data" / "2026-W52.json").write_text(json.dumps(run), encoding="utf-8")
    return tmp_path


def add(root: Path, record: dict) -> None:
    (root / "podcasts").mkdir(exist_ok=True)
    (root / "podcasts" / f"{record['week']}.json").write_text(json.dumps(record), encoding="utf-8")


def build(root: Path) -> Path:
    out = root / "docs"
    shutil.rmtree(out, ignore_errors=True)
    Site(load_config(Path("config.yaml")), root, out).build()
    return out


def test_without_an_episode_the_site_has_no_trace_of_the_podcast(root):
    out = build(root)
    assert not (out / "podcast.html").exists() and not (out / "podcast.xml").exists()
    assert not (out / "podcast").exists() and not (out / "assets" / "podcast-cover.jpg").exists()
    for page in out.rglob("*.html"):
        text = page.read_text(encoding="utf-8").lower()
        assert "podcast" not in text and "<audio" not in text, page


def test_a_published_episode_stays_on_the_site_while_automatic_episodes_are_off(root):
    cfg = load_config(Path("config.yaml"))
    assert cfg.podcast.enabled is False
    add(root, episode("2026-W52"))
    out = root / "docs"
    Site(cfg, root, out).build()
    audio = release_url(REPO, "2026-W52")
    assert 'id="home-player"' in (out / "index.html").read_text(encoding="utf-8")
    assert f'src="{audio}"' in (out / "podcast" / "2026-W52.html").read_text(encoding="utf-8")
    assert f'src="{audio}"' in (out / "podcast.html").read_text(encoding="utf-8")
    feed = ET.fromstring((out / "podcast.xml").read_bytes()).find("channel")
    assert [item.find("enclosure").get("url") for item in feed.findall("item")] == [audio]


def test_an_episode_gets_a_player_chapters_transcript_and_a_home_player(root):
    add(root, episode("2026-W52"))
    out = build(root)
    page = (out / "podcast.html").read_text(encoding="utf-8")
    assert f'src="{release_url(REPO, "2026-W52")}"' in page
    assert 'data-seek="20.6"' in page and ">0:20<" in page and "Chào mọi người." in page
    assert "do AI tạo ra" in page and 'href="items/arxiv-1-' in page
    home = (out / "index.html").read_text(encoding="utf-8")
    assert 'id="home-player"' in home and "do AI tạo ra" in home and 'href="podcast.html"' in home
    assert 'href="../podcast.xml"' in (out / "podcast" / "2026-W52.html").read_text(encoding="utf-8")


def test_the_feed_is_valid_and_describes_the_file(root):
    add(root, episode("2026-W51", item_id="arxiv:gone"))
    add(root, episode("2026-W52"))
    channel = ET.fromstring((build(root) / "podcast.xml").read_bytes()).find("channel")
    items = channel.findall("item")
    assert [i.findtext("guid") for i in items] == ["podcast-2026-W52", "podcast-2026-W51"]
    enclosure = items[0].find("enclosure").attrib
    assert (enclosure["length"], enclosure["type"]) == ("5600000", "audio/mpeg")
    assert enclosure["url"].endswith("/podcast-2026-W52.mp3")
    assert items[0].findtext(f"{ITUNES}duration") == "701"
    assert items[0].findtext("pubDate") == "Mon, 28 Dec 2026 02:00:00 +0000"
    assert items[0].findtext("link").endswith("/podcast/2026-W52.html")


PUBLIC = build_module._site_public_url(REPO)
ATOM_LINK = "{http://www.w3.org/2005/Atom}link"


def jpeg_shape(path: Path) -> tuple[int, int, int]:
    """(width, height, colour components) from the frame header of a JPEG."""
    data, at = path.read_bytes(), 2
    while data[at + 1] not in (0xC0, 0xC1, 0xC2):
        at += 2 + int.from_bytes(data[at + 2:at + 4], "big")
    return (int.from_bytes(data[at + 7:at + 9], "big"), int.from_bytes(data[at + 5:at + 7], "big"), data[at + 9])


def test_the_feed_carries_what_podcast_directories_ask_for(root):
    add(root, episode("2026-W52"))
    out = build(root)
    channel = ET.fromstring((out / "podcast.xml").read_bytes()).find("channel")
    assert channel.find(f"{ITUNES}image").get("href") == f"{PUBLIC}/assets/podcast-cover.jpg"
    cover = out / "assets" / "podcast-cover.jpg"
    width, height, components = jpeg_shape(cover)
    assert width == height and 1400 <= width <= 3000 and components == 3  # square, three colour channels
    assert cover.stat().st_size < 500_000
    assert channel.find(ATOM_LINK).attrib == {
        "href": f"{PUBLIC}/podcast.xml", "rel": "self", "type": "application/rss+xml"}
    assert channel.findtext(f"{ITUNES}type") == "episodic"


def test_a_feed_without_a_public_address_has_no_relative_links():
    feed = build_module.build_podcast_xml("Research Monitor", "", [episode("2026-W52")], str)
    channel = ET.fromstring(feed.encode()).find("channel")
    links = [channel.findtext("link"), channel.findtext("item/link")]
    assert all(link.startswith("https://") for link in links), links
    assert channel.find(f"{ITUNES}image") is None and channel.find(ATOM_LINK) is None


def test_the_player_itself_refuses_a_link_that_is_not_http(root):
    """A second line of defence: records with such a link are already skipped when they are read."""
    site = Site(load_config(Path("config.yaml")), root, root / "docs")
    player = site.env.from_string('{% from "_macros.html" import podcast_player %}{{ podcast_player(episode, "p") }}')
    html = player.render(episode={"audio": {"url": "javascript:alert(1)"}})
    assert "<audio" in html and "javascript:" not in html


def test_a_chapter_button_holds_no_link(root):
    add(root, episode("2026-W52", title=r"See \href{https://evil.example}{this}"))
    page = (build(root) / "podcast.html").read_text(encoding="utf-8")
    buttons = re.findall(r'<button type="button" class="podcast-chapter".*?</button>', page, re.DOTALL)
    assert len(buttons) == 2 and "See this" in buttons[1]
    assert not any("<a " in button for button in buttons)


def test_text_from_papers_is_escaped_in_pages_and_feed(root):
    add(root, episode("2026-W52", title=HOSTILE))
    out = build(root)
    page = (out / "podcast.html").read_text(encoding="utf-8")
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;" in page
    feed = ET.fromstring((out / "podcast.xml").read_bytes())  # parses despite the control character
    assert "<script>alert(1)</script>" in feed.find("channel/item/description").text


def site_text(out: Path) -> dict[str, str]:
    """Every page and feed of a build, without the digest feed's build time."""
    return {
        str(p.relative_to(out)): re.sub(r"<lastBuildDate>[^<]*</lastBuildDate>", "", p.read_text(encoding="utf-8"))
        for p in sorted(out.rglob("*")) if p.suffix in (".html", ".xml", ".json")
    }


def with_(path: str, value) -> str:
    """A good record with one field replaced, e.g. with_("audio.url", "x")."""
    record = episode("2026-W52")
    *parents, last = path.split(".")
    node = record
    for part in parents:
        node = node[int(part) if part.isdigit() else part]
    node[last] = value
    return json.dumps(record)


GOOD_URL = release_url(REPO, "2026-W52")
BAD_RECORDS = {
    "not json": "not json",
    "a list": "[]",
    "deeply nested": "[" * 100_000,
    "no audio fields": with_("audio", {"url": GOOD_URL}),
    "no segments": with_("segments", []),
    "wrong week": json.dumps(episode("2026-W51")),
    "date is not a date": with_("generated_at", "not-a-date"),
    "date is a number": with_("generated_at", 12345),
    "item id is a list": with_("segments.1.item_id", ["arxiv:1"]),
    "length is infinite": with_("audio.seconds", float("inf")),
    "length is not a number": with_("audio.seconds", float("nan")),
    "length is huge": with_("audio.seconds", 10 ** 400),
    "start is text": with_("segments.1.start", "20.6"),
    "size is a boolean": with_("audio.bytes", True),
    "size is a fraction": with_("audio.bytes", 1.5),
    "type has a control character": with_("audio.type", "audio/mpeg\x0b"),
    "type is not mp3": with_("audio.type", "text/html"),
    "segment without turns": with_("segments.1.turns", []),
    "unpaired surrogate": with_("segments.1.title", "\ud800"),
    "script url": with_("audio.url", 'javascript:alert(1)//"'),
    "plain http": with_("audio.url", GOOD_URL.replace("https:", "http:")),
    "another host": with_("audio.url", "https://evil.example/podcast-2026-W52/podcast-2026-W52.mp3"),
    "another repository": with_("audio.url", release_url("https://github.com/someone/else", "2026-W52")),
    "another week's release": with_("audio.url", release_url(REPO, "2026-W51")),
}


@pytest.mark.parametrize("damage", BAD_RECORDS.values(), ids=BAD_RECORDS.keys())
def test_a_bad_record_leaves_the_site_as_it_was(root, damage):
    before = site_text(build(root))
    (root / "podcasts").mkdir()
    (root / "podcasts" / "2026-W52.json").write_text(damage, encoding="utf-8")
    assert site_text(build(root)) == before


@pytest.mark.parametrize("broken", ["episode_view", "build_podcast_xml"])
def test_a_failure_in_the_podcast_pages_does_not_stop_the_site(root, monkeypatch, broken):
    before = site_text(build(root))
    add(root, episode("2026-W52"))

    def fail(*args, **kwargs):
        raise RuntimeError("podcast code is broken")

    monkeypatch.setattr(build_module, broken, fail)
    assert site_text(build(root)) == before


def test_audio_moved_to_another_host_needs_only_config(root):
    cfg = load_config(Path("config.yaml"))
    cfg.podcast.audio_base_urls = ["https://cdn.example/audio"]
    record = episode("2026-W52")
    record["audio"]["url"] = "https://cdn.example/audio/podcast-2026-W52/podcast-2026-W52.mp3"
    add(root, record)
    Site(cfg, root, root / "docs").build()
    assert record["audio"]["url"] in (root / "docs" / "podcast.html").read_text(encoding="utf-8")
