import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from weekly_paper_digest import pipeline
from weekly_paper_digest.config import load_config
from weekly_paper_digest.models import Item
from weekly_paper_digest.stages import analyze

NOW = datetime(2026, 11, 30, 1, 0, tzinfo=timezone.utc)


def _item(n: int) -> Item:
    return Item(id=f"arxiv:2611.{n:05d}", kind="paper", title=f"Neural TTS {n}", url="u", sources=["arXiv"],
                published=NOW - timedelta(days=2), abstract="neural TTS speech synthesis", topic="TTS")


class _FailingLLM:
    def structured(self, *args, **kwargs):
        raise RuntimeError("404 model not found")


@pytest.fixture(autouse=True)
def no_fulltext(monkeypatch):
    monkeypatch.setattr("weekly_paper_digest.stages.fetch_fulltext", lambda client, item: None)


def test_analyze_raises_when_every_analysis_fails():
    cfg = load_config(Path("config.yaml"))
    with pytest.raises(RuntimeError, match="analysis failed for every item"):
        analyze(_FailingLLM(), cfg, None, [_item(1), _item(2)])  # type: ignore[arg-type]


def test_analyze_has_nothing_to_fail_without_items():
    assert analyze(_FailingLLM(), load_config(Path("config.yaml")), None, []) == []  # type: ignore[arg-type]


def test_analyze_keeps_the_successes_when_only_some_fail():
    from weekly_paper_digest.stages import Analysis, Criterion, ScoreCard, Summary

    ok = Analysis(
        summary=Summary(tldr="t", problem="p", method="m", setup="s", results=["r"], limitations="l",
                        takeaways="k", strengths=["st"], weaknesses=["wk"], context="c"),
        scores=ScoreCard(**{c: Criterion(score=4, reason="ok")
                            for c in ("novelty", "credibility", "technical", "impact", "evidence")}),
    )

    class _FlakyLLM:
        def structured(self, model, system, contents, schema, *, thinking_level=None):
            if "Neural TTS 1" in str(contents):
                raise RuntimeError("one bad response")
            return ok

    out = analyze(_FlakyLLM(), load_config(Path("config.yaml")), None, [_item(1), _item(2)])  # type: ignore[arg-type]
    assert [i.id for i in out] == ["arxiv:2611.00002"]


def test_a_run_whose_analysis_fails_writes_nothing_and_leaves_state_untouched(tmp_path: Path, monkeypatch):
    """No digest means the week is not marked built, so the next scheduled run retries it."""
    from weekly_paper_digest.stages import analyze as real_analyze

    monkeypatch.setattr(pipeline, "registry", lambda: {"arxiv": lambda ctx: [_item(1), _item(2)]})
    monkeypatch.setattr(pipeline, "LLM", lambda: _FailingLLM())

    def triage_keeps_everything(llm, cfg, items):
        for i in items:
            i.promise = 4
        return items, []

    monkeypatch.setattr(pipeline, "triage", triage_keeps_everything)
    monkeypatch.setattr(pipeline, "analyze", real_analyze)

    state_dir = tmp_path / "state"
    state_dir.mkdir()
    seen = state_dir / "seen.json"
    backlog = state_dir / "isca_backlog.json"
    seen.write_text('{"seen": {}, "isca_volumes": {}, "source_gaps": {}}\n')
    # One waiting ISCA paper: the run feeds it into this week (marking it fed in memory) before the
    # analysis fails, so only an unsaved state keeps it waiting for the retry.
    waiting = _item(9)
    waiting.id, waiting.sources, waiting.promise = "isca:waiting", ["ISCA Archive"], 5
    backlog.write_text(json.dumps({waiting.id: {"item": waiting.to_json(), "added": "2026-W47", "fed": None}}, indent=1) + "\n")
    backlog_before = backlog.read_text()

    cfg = load_config(Path("config.yaml"))
    cfg.sources = {"arxiv": {"enabled": True}, "isca": {"enabled": True, "backlog_per_week": 5}}
    with pytest.raises(RuntimeError, match="analysis failed for every item"):
        pipeline.run(cfg, tmp_path)

    assert not (tmp_path / "digests").exists()
    assert not (tmp_path / "data").exists()
    assert not (state_dir / "analyses").exists()
    assert seen.read_text() == '{"seen": {}, "isca_volumes": {}, "source_gaps": {}}\n'
    assert backlog.read_text() == backlog_before
    assert json.loads(backlog.read_text())["isca:waiting"]["fed"] is None
