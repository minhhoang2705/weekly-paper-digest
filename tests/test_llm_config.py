from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from google.genai import types
from pydantic import BaseModel

from weekly_paper_digest.config import load_config
from weekly_paper_digest.llm import LLM, _thinking_config
from weekly_paper_digest.models import Item
from weekly_paper_digest.stages import Analysis, Criterion, ScoreCard, Summary, analyze


class _DummySchema(BaseModel):
    ok: bool


def test_repo_config_uses_gemini_4_neon_medium() -> None:
    cfg = load_config(Path("config.yaml"))
    assert cfg.models["analyze"] == "gemini-4-neon"
    assert cfg.thinking_levels["analyze"] == "medium"


def test_load_config_thinking_levels_optional_and_validated(tmp_path: Path) -> None:
    raw = yaml.safe_load(Path("config.yaml").read_text(encoding="utf-8"))
    raw.pop("thinking_levels", None)
    p = tmp_path / "cfg_no_thinking.yaml"
    p.write_text(yaml.safe_dump(raw), encoding="utf-8")
    cfg = load_config(p)
    assert cfg.thinking_levels == {}

    raw["thinking_levels"] = {"analyze": "ultra"}
    p_bad = tmp_path / "cfg_bad_thinking.yaml"
    p_bad.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="thinking_levels"):
        load_config(p_bad)


def test_llm_structured_passes_thinking_config() -> None:
    captured: list[dict] = []

    class _FakeModels:
        def generate_content(self, *, model, contents, config):
            captured.append({"model": model, "contents": contents, "config": config})
            return SimpleNamespace(parsed=_DummySchema(ok=True), text="{\"ok\": true}")

    llm = object.__new__(LLM)
    llm.client = SimpleNamespace(models=_FakeModels())

    out = llm.structured("gemini-4-neon", "sys", ["hello"], _DummySchema, thinking_level="medium")
    assert out == _DummySchema(ok=True)
    assert captured[-1]["model"] == "gemini-4-neon"
    tc = captured[-1]["config"].thinking_config
    assert isinstance(tc, types.ThinkingConfig)
    assert tc.thinking_level == types.ThinkingLevel.MEDIUM

    out2 = llm.structured("gemini-3.5-flash-lite", "sys", ["hello"], _DummySchema)
    assert out2 == _DummySchema(ok=True)
    assert captured[-1]["config"].thinking_config is None

    with pytest.raises(ValueError, match="Unsupported thinking_level"):
        _thinking_config("extreme")


def test_analyze_stage_forwards_thinking_level(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = load_config(Path("config.yaml"))
    calls: list[dict] = []

    fake_analysis = Analysis(
        summary=Summary(
            tldr="t", problem="p", method="m", setup="s",
            results=["r"], limitations="l", takeaways="k",
            strengths=["st"], weaknesses=["wk"], context="ctx",
        ),
        scores=ScoreCard(
            novelty=Criterion(score=4, reason="ok"),
            credibility=Criterion(score=4, reason="ok"),
            technical=Criterion(score=4, reason="ok"),
            impact=Criterion(score=4, reason="ok"),
            evidence=Criterion(score=4, reason="ok"),
        ),
    )

    class _StubLLM:
        def structured(self, model, system, contents, schema, *, thinking_level=None):
            calls.append({"model": model, "thinking_level": thinking_level, "schema": schema})
            return fake_analysis

    monkeypatch.setattr("weekly_paper_digest.stages.fetch_fulltext", lambda client, item: None)
    item = Item(
        id="arxiv:2612.00001", kind="paper", title="Test TTS", url="https://arxiv.org/abs/2612.00001",
        abstract="Abstract", topic="TTS", sources=["arxiv"],
    )
    out = analyze(_StubLLM(), cfg, None, [item])  # type: ignore[arg-type]
    assert len(out) == 1
    assert calls == [{"model": "gemini-4-neon", "thinking_level": "medium", "schema": Analysis}]


def test_analysis_prompt_has_length_bounds_and_impact_cap() -> None:
    from weekly_paper_digest.stages import RUBRIC, _analysis_system

    cfg = load_config(Path("config.yaml"))
    prompt = _analysis_system(cfg)
    assert "tldr: ~350-450 characters" in prompt
    assert "Cap at 3 when there is no released code/weights" in RUBRIC
    assert list(Summary.model_fields) == [
        "tldr", "problem", "method", "setup", "results",
        "limitations", "takeaways", "strengths", "weaknesses", "context",
    ]
    assert list(ScoreCard.model_fields) == [
        "novelty", "credibility", "technical", "impact", "evidence",
    ]


def test_topic_scope_config_matches_tts_voice_ai_brief() -> None:
    cfg = load_config(Path("config.yaml"))
    assert set(cfg.topics) == {"TTS", "Voice Agent", "Speech LLM", "Speech Understanding"}
    assert "EXCLUDE generic AI agent frameworks" in cfg.topics["Voice Agent"]
    assert "EXCLUDE generic LLM releases" in cfg.topics["Speech LLM"]
    assert "[LOW PRIORITY]" in cfg.topics["Speech Understanding"]
    for phrase in ("on-device TTS", "voice cloning", "code-switching TTS", "singing voice synthesis", "Vietnamese TTS", "TTFA"):
        assert phrase in cfg.topics["TTS"]

    gh_topics = cfg.sources["github"]["topics"]
    assert "voice-assistant" not in gh_topics
    for required in ("singing-voice-synthesis", "voice-conversion", "speech-codec"):
        assert required in gh_topics

    kw_re = cfg.keyword_regex()
    for sample in (
        "UTMOS benchmark", "TTFA latency", "RTF 0.3", "backchannel generation",
        "non-verbal vocalization", "code-switching TTS", "IPA phoneme input",
        "grapheme to phoneme", "singing voice synthesis", "voice conversion",
        "speech codec", "speech tokenizer", "speaker similarity", "on-device TTS",
        "streaming TTS", "full-duplex dialogue", "expressive speech",
    ):
        assert kw_re.search(sample), f"keyword regex missed: {sample}"


def test_triage_row_and_prompt_enforce_exclusions_without_item_type() -> None:
    from weekly_paper_digest.stages import TriageBatch, TriageRow, triage

    assert "reason" in TriageRow.model_fields
    assert "item_type" not in TriageRow.model_fields

    cfg = load_config(Path("config.yaml"))
    captured: list[str] = []

    class _StubLLM:
        def structured(self, model, system, contents, schema, *, thinking_level=None):
            captured.append(system)
            return TriageBatch(items=[
                TriageRow(
                    id="arxiv:1",
                    speech_evidence="neural TTS codec",
                    relevant=True,
                    reason="new low-latency TTS codec",
                    topic="TTS",
                    promise=4,
                ),
                TriageRow(
                    id="gh:2",
                    speech_evidence="none",
                    relevant=False,
                    reason="dropped: agent framework",
                    topic="Other",
                    promise=1,
                ),
            ])

    items = [
        Item(id="arxiv:1", kind="paper", title="Fast Codec TTS", url="https://arxiv.org/abs/1", abstract="TTS codec", sources=["arXiv"]),
        Item(id="gh:2", kind="repo", title="Voice Agent Framework", url="https://github.com/a/b", abstract="Generic AI agent", sources=["GitHub"]),
    ]
    kept, warnings = triage(_StubLLM(), cfg, items)  # type: ignore[arg-type]
    assert not warnings
    assert [i.id for i in kept] == ["arxiv:1"]
    sys_prompt = captured[0]
    assert "EXCLUDE AI agents" in sys_prompt
    assert "OpenAI, Google, DeepMind, Microsoft" in sys_prompt
    assert "PyTorch" in sys_prompt
    assert "benchmarks, datasets, open-source repos, speech/voice APIs, and engineering write-ups" in sys_prompt


def test_agentic_method_inside_a_speech_generation_paper_is_kept_but_agent_papers_are_dropped() -> None:
    """Locks the owner's rule: an agentic method used internally does not exclude a TTS paper."""
    from weekly_paper_digest.stages import TriageBatch, TriageRow, triage

    cfg = load_config(Path("config.yaml"))
    captured: list[str] = []

    class _StubLLM:
        def structured(self, model, system, contents, schema, *, thinking_level=None):
            captured.append(system)
            return TriageBatch(items=[TriageRow(id="arxiv:3", speech_evidence="TTS", relevant=True, reason="r", topic="TTS", promise=4)])

    kept, _ = triage(_StubLLM(), cfg, [Item(id="arxiv:3", kind="paper", title="Agentic prosody planning for TTS", url="u", abstract="TTS", sources=["arXiv"])])  # type: ignore[arg-type]
    assert [i.id for i in kept] == ["arxiv:3"]
    prompt = captured[0]
    assert "EXCLUDE AI agents as a topic entirely" in prompt
    assert "KEEP a TTS or speech-generation paper that merely uses an agentic method internally" in prompt
    assert "when its MAIN output is speech" in prompt
    assert "still drop agent papers whose main output is not speech" in prompt
    assert "KEEP a TTS/speech-generation paper that uses an agentic method internally when its main output is speech" in Path("config.yaml").read_text(encoding="utf-8")
    assert "agent papers whose main output is not speech" in cfg.topics["Speech LLM"]


def test_new_scope_covers_the_expanded_topics_without_per_track_tags() -> None:
    cfg = load_config(Path("config.yaml"))
    tts = cfg.topics["TTS"]
    for phrase in (
        "on-device TTS", "quantization", "LiteRT", "streaming text input", "incremental and dual-streaming TTS",
        "voice design", "timbre/prosody disentanglement", "MIDI", "context switching",
        "multi-turn and multi-speaker dialogue TTS", "implicit spontaneous TTS", "IPA/phoneme input",
    ):
        assert phrase in tts, phrase
    assert "full-duplex spoken dialogue" in cfg.topics["Voice Agent"] and "backchannels" in cfg.topics["Voice Agent"]
    assert set(cfg.topics) == {"TTS", "Voice Agent", "Speech LLM", "Speech Understanding"}
    assert not any("track" in key.lower() for key in cfg.topics)  # topics stay the four generic ones

    feeds = cfg.sources["rss"]["feeds"]
    assert {"ElevenLabs", "PyTorch Blog"} <= set(feeds)
    assert not {"Google Developers Blog", "Qwen"} & set(feeds)  # no pubDate / stale since 2025-09

    kw_re = cfg.keyword_regex()
    for sample in ("voice design from a description", "singing voice", "streaming text input for TTS", "incremental speech synthesis"):
        assert kw_re.search(sample), sample
    # Bare text streaming is an LLM-serving topic: it must reach the keyword filter only with a speech term.
    for sample in ("streaming text generation from an LLM", "token streaming latency"):
        assert not kw_re.search(sample), sample


def test_quantization_wording_is_consistent_between_scope_and_exclusion() -> None:
    from weekly_paper_digest.stages import TriageBatch, TriageRow, triage

    cfg = load_config(Path("config.yaml"))
    captured: list[str] = []

    class _StubLLM:
        def structured(self, model, system, contents, schema, *, thinking_level=None):
            captured.append(system)
            return TriageBatch(items=[TriageRow(id="arxiv:4", speech_evidence="TTS", relevant=True, reason="r", topic="TTS", promise=3)])

    triage(_StubLLM(), cfg, [Item(id="arxiv:4", kind="paper", title="t", url="u", abstract="TTS", sources=["arXiv"])])  # type: ignore[arg-type]
    prompt = captured[0]
    assert "novel quantization/distillation/edge or mobile deployment engineering for speech" in prompt
    assert "repackaged GGUF/quantization re-uploads with no novel speech engineering" in prompt
    assert "not bare GGUF or quantized re-uploads" in cfg.topics["TTS"]
