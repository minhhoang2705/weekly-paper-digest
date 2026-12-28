"""A release is analysed with a technical report only when that report is recent."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from weekly_paper_digest import stages
from weekly_paper_digest.config import load_config
from weekly_paper_digest.fulltext import fetch_fulltext
from weekly_paper_digest.models import Item
from weekly_paper_digest.pipeline import crawl
from weekly_paper_digest.releases import report_month, set_aside_old_report
from weekly_paper_digest.render import render
from weekly_paper_digest.sources import SourceContext
from weekly_paper_digest.state import State

UTC = timezone.utc
RELEASED = datetime(2026, 12, 24, 18, 44, tzinfo=UTC)
OLD_REPORT = "https://arxiv.org/abs/2410.06885"
NEW_REPORT = "https://arxiv.org/abs/2612.01234"
NOTES = "Feature/train speed and a mask sampling fix"


def _release(report_url: str | None, released: datetime | None = RELEASED, notes: str = NOTES) -> Item:
    parts = ["Official code", f"Release 1.2.1: {notes}" if notes else "", "README: Flow matching TTS"]
    return Item(
        id="gh-release:swivid/f5-tts@1.2.1", kind="repo", title="SWivid/F5-TTS 1.2.1",
        url="https://github.com/SWivid/F5-TTS/releases/tag/1.2.1", sources=["GitHub"], published=released,
        code_url="https://github.com/SWivid/F5-TTS", report_url=report_url, topic="TTS",
        abstract="\n\n".join(p for p in parts if p),
        signals={"github_stars": 15835, "github_forks": 2335, "release_tag": "1.2.1"},
    )


def _client(requested: list[str] | None = None) -> httpx.Client:
    """README and arXiv PDF only; `requested` records every URL asked for."""
    def handler(request: httpx.Request) -> httpx.Response:
        if requested is not None:
            requested.append(str(request.url))
        if request.url.path.endswith("/readme"):
            return httpx.Response(200, text="# F5-TTS\nDiffusion transformer with ConvNeXt V2.")
        if request.url.host == "arxiv.org" and request.url.path.startswith("/pdf/"):
            return httpx.Response(200, content=b"%PDF-1.7 report", headers={"content-type": "application/pdf"})
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(("report", "released", "recent"), [
    (NEW_REPORT, RELEASED, True),
    (OLD_REPORT, RELEASED, False),
    # Counted from the first day of the report's month: 2026-10-01 + 60 days is 2026-11-30.
    ("https://arxiv.org/abs/2610.00001", datetime(2026, 11, 30, 23, 59, tzinfo=UTC), True),
    ("https://arxiv.org/abs/2610.00001", datetime(2026, 12, 1, 0, 1, tzinfo=UTC), False),
    # Across a year boundary: 2026-11-01 + 60 days is 2026-12-31.
    ("https://arxiv.org/abs/2611.00001", datetime(2026, 12, 31, tzinfo=UTC), True),
    ("https://arxiv.org/abs/2611.00001", datetime(2027, 1, 1, tzinfo=UTC), False),
    # A report that appears the month after the release is new work.
    ("https://arxiv.org/abs/2701.00001", RELEASED, True),
    ("https://huggingface.co/papers/2612.01234", RELEASED, True),
    ("https://arxiv.org/pdf/2612.01234v2.pdf", RELEASED, True),
    # No date in the link, or none for the release: never recent.
    ("https://lab.example.org/blog/new-model", RELEASED, False),
    ("https://github.com/o/n/blob/main/report.pdf", RELEASED, False),
    ("https://arxiv.org/abs/2613.00001", RELEASED, False),
    (NEW_REPORT, None, False),
])
def test_only_a_recent_report_stays_the_report_of_a_release(report, released, recent):
    item = _release(report, released)
    set_aside_old_report(item, 60)
    assert (item.report_url, item.background_url) == ((report, None) if recent else (None, report))
    assert item.judged_on_notes is not recent


def test_the_report_month_comes_from_the_arxiv_id_without_any_request():
    assert report_month(OLD_REPORT) == date(2024, 10, 1)
    assert report_month("https://openreview.net/forum?id=abc") is None
    assert report_month(None) is None


@pytest.mark.parametrize("item_id", ["gh:swivid/f5-tts", "hf-model:swivid/f5-tts", "arxiv:2410.06885"])
def test_items_that_are_not_releases_keep_an_old_report(item_id):
    item = _release(OLD_REPORT)
    item.id = item_id
    set_aside_old_report(item, 60)
    assert item.report_url == OLD_REPORT and item.background_url is None and not item.judged_on_notes


def test_crawl_sets_the_old_report_aside_using_the_configured_age(tmp_path: Path):
    now = datetime(2026, 12, 28, 1, 0, tzinfo=UTC)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/users/SWivid/repos":
            return httpx.Response(200, json=[{
                "full_name": "SWivid/F5-TTS", "html_url": "https://github.com/SWivid/F5-TTS",
                "owner": {"login": "SWivid"}, "created_at": "2024-10-07T00:00:00Z",
                "pushed_at": "2026-12-24T00:00:00Z", "topics": ["tts"], "stargazers_count": 15835,
                "forks_count": 2335, "description": "Official code for F5-TTS speech synthesis",
            }])
        if path.endswith("/readme"):
            return httpx.Response(200, text=f"# F5-TTS\n[Paper]({OLD_REPORT})")
        if path.endswith("/releases"):
            return httpx.Response(200, json=[{
                "tag_name": "1.2.1", "name": "1.2.1", "draft": False, "body": NOTES,
                "html_url": "https://github.com/SWivid/F5-TTS/releases/tag/1.2.1",
                "published_at": "2026-12-24T18:44:24Z",
            }])
        return httpx.Response(404)

    cfg = load_config(Path("config.yaml"))
    assert cfg.release_report_max_age_days == 60
    cfg.sources = {"github": {**cfg.sources["github"], "topics": [], "watched_orgs": ["SWivid"]}}

    def crawled() -> Item:
        ctx = SourceContext(
            client=httpx.Client(transport=httpx.MockTransport(handler)), cfg=cfg,
            since=now - timedelta(days=10), now=now, week="2026-W53", state=State(path=tmp_path / "seen.json"),
        )
        (item,), _, warnings = crawl(ctx, "2026-W53")
        assert not warnings
        return item

    item = crawled()
    assert item.id == "gh-release:swivid/f5-tts@1.2.1"
    assert item.report_url is None and item.background_url == OLD_REPORT

    cfg.release_report_max_age_days = 10_000
    assert crawled().report_url == OLD_REPORT


@pytest.mark.parametrize("report_url", [OLD_REPORT, None])
def test_without_a_recent_report_the_document_is_the_notes_with_the_readme_as_background(report_url):
    requested: list[str] = []
    item = _release(report_url)
    set_aside_old_report(item, 60)

    ft = fetch_fulltext(_client(requested), item)

    assert ft.pdf is None and ft.label == "release + README"
    notes, background = ft.text.split("# Background only:")
    assert NOTES in notes and "ConvNeXt" not in notes
    assert "ConvNeXt" in background
    assert not any("arxiv.org" in url for url in requested)


def test_a_release_without_change_notes_never_presents_the_readme_as_notes():
    ft = fetch_fulltext(_client(), _release(None, notes=""))
    notes, _ = ft.text.split("# Background only:")
    assert "published no change notes" in notes
    assert "Flow matching" not in notes and "ConvNeXt" not in notes


class _RecordingLLM:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list]] = []

    def structured(self, model, system, contents, schema, *, thinking_level=None):
        self.calls.append((system, contents))
        crit = stages.Criterion(score=2, reason="small fix")
        return stages.Analysis(
            summary=stages.Summary(
                tldr="t", problem="p", method="m", setup="s", results=["r"], limitations="l",
                takeaways="k", strengths=["s"], weaknesses=["w"], context="c",
            ),
            scores=stages.ScoreCard(novelty=crit, credibility=crit, technical=crit, impact=crit, evidence=crit),
        )


def _analyzed(item: Item) -> tuple[str, list]:
    llm = _RecordingLLM()
    set_aside_old_report(item, 60)
    stages.analyze(llm, load_config(Path("config.yaml")), _client(), [item])  # type: ignore[arg-type]
    return llm.calls[0]


@pytest.mark.parametrize("report_url", [OLD_REPORT, None])
def test_the_scorer_is_told_to_judge_only_what_the_release_adds(report_url):
    system, contents = _analyzed(_release(report_url))

    assert stages.RELEASE_RULES in system
    header = contents[0]
    assert len(contents) == 1 and isinstance(header, str)  # no PDF part
    assert "Report:" not in header and "2410.06885" not in header
    assert "github_stars" not in header and "github_forks" not in header
    assert "release_tag=1.2.1" in header


def test_a_release_with_a_recent_report_is_analysed_as_before():
    system, contents = _analyzed(_release(NEW_REPORT))

    assert stages.RELEASE_RULES not in system
    pdf, header = contents
    assert not isinstance(pdf, str)
    assert f"Report: {NEW_REPORT}" in header and "github_stars=15835" in header


def test_the_digest_shows_an_old_report_as_background_only():
    item = _release(OLD_REPORT)
    set_aside_old_report(item, 60)
    item.scores = {c: 2 for c in ("novelty", "credibility", "technical", "impact", "evidence")}
    cfg = load_config(Path("config.yaml"))

    out = render(cfg, "2027-W01", RELEASED, RELEASED, [item], {}, [])

    assert f"[Tài liệu nền, không phải report mới]({OLD_REPORT})" in out
    assert "[Report]" not in out


def _cache(tmp_path: Path, item: Item, week: str) -> State:
    state = State(path=tmp_path / "seen.json")
    item.analyzed_week, item.scores = week, {"novelty": 4}
    state.store_analysis(item)
    return state


def test_a_release_analysis_from_older_rules_is_not_carried_into_a_later_week(tmp_path: Path):
    state = _cache(tmp_path, _release(OLD_REPORT), "2026-W53")
    path = next(state.analyses_dir.glob("*.json"))
    record = json.loads(path.read_text(encoding="utf-8"))
    del record["release_rules"]  # what a run before these rules wrote
    path.write_text(json.dumps(record), encoding="utf-8")

    assert not state.reuse_analysis(_release(None), {"TTS": ""}, "2027-W01")
    # A rerun of the week that analysed it has to reproduce what was published.
    assert state.reuse_analysis(_release(None), {"TTS": ""}, "2026-W53")


def test_a_release_analysis_under_current_rules_is_reused(tmp_path: Path):
    state = _cache(tmp_path, _release(None), "2027-W01")
    assert state.reuse_analysis(_release(None), {"TTS": ""}, "2027-W02")
