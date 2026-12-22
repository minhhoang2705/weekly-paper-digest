from __future__ import annotations

import json
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from weekly_paper_digest import pipeline
from weekly_paper_digest.config import load_config
from weekly_paper_digest.fulltext import MAX_PDF_BYTES, extract_report_link, fetch_fulltext
from weekly_paper_digest.http import is_safe_public_url, normalize_url, parse_http_url, safe_stream_get
from weekly_paper_digest.models import Item, arxiv_id_from_url
from weekly_paper_digest.ranking import _owner_repo, dedupe, same_project
from weekly_paper_digest.render import render
from weekly_paper_digest.sources import PartialFailure, SourceContext, github, hf, paperswithcode
from weekly_paper_digest.stages import Analysis, Criterion, ScoreCard, Summary, analyze
from weekly_paper_digest.state import State
from weekly_paper_digest.store import other_weeks_items, save_run

UTC = timezone.utc
NOW = datetime(2026, 12, 22, 1, 0, tzinfo=UTC)
SINCE = NOW - timedelta(days=10)


def _ctx(tmp_path: Path, handler, *, cfg=None, state: State | None = None, week: str = "2026-W52") -> SourceContext:
    return SourceContext(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        cfg=cfg or load_config(Path("config.yaml")),
        since=SINCE,
        now=NOW,
        week=week,
        state=state or State(path=tmp_path / "seen.json"),
    )


def _long_html(title: str, body_sentence: str) -> str:
    paragraphs = "".join(
        f"<p>{body_sentence} Section {i} details model architecture, latency, and MOS evaluation.</p>"
        for i in range(15)
    )
    return f"<!doctype html><html><head><title>{title}</title></head><body><article><h1>{title}</h1>{paragraphs}</article></body></html>"


def _ok_analysis() -> Analysis:
    return Analysis(
        summary=Summary(
            tldr="t", problem="p", method="m", setup="s", results=["r"],
            limitations="l", takeaways="k", strengths=["st"], weaknesses=["wk"], context="c",
        ),
        scores=ScoreCard(**{
            c: Criterion(score=4, reason="ok")
            for c in ("novelty", "credibility", "technical", "impact", "evidence")
        }),
    )


# ---------------------------------------------------------------- A. HF watched_orgs & own_repo_link

def test_own_repo_link_prefers_exact_name_and_falls_back_to_sole_related_owner():
    card_exact = (
        "Check https://github.com/fishaudio/fish-realtime and "
        "https://github.com/fishaudio/realtime1-mini-thinker for code."
    )
    assert hf.own_repo_link("fishaudio/realtime1-mini-thinker", card_exact) == (
        "https://github.com/fishaudio/realtime1-mini-thinker"
    )

    card_sole = (
        "Code: [GitHub](https://github.com/fishaudio/fish-realtime) and "
        "issues at https://github.com/fishaudio/fish-realtime/issues. "
        "Dependency: https://github.com/pytorch/pytorch."
    )
    assert hf.own_repo_link("fishaudio/realtime1-mini-thinker", card_sole) == (
        "https://github.com/fishaudio/fish-realtime"
    )

    card_multi = (
        "See https://github.com/fishaudio/fish-realtime and "
        "https://github.com/fishaudio/fish-speech."
    )
    assert hf.own_repo_link("fishaudio/realtime1-mini-thinker", card_multi) is None

    card_prefix = "Repo: https://github.com/Oruk-AI/voice-engine"
    assert hf.own_repo_link("oruk/oruk-tts-v2", card_prefix) == "https://github.com/Oruk-AI/voice-engine"


def test_hf_watched_orgs_catches_untagged_speech_models_and_filters_non_speech(tmp_path: Path):
    cfg = load_config(Path("config.yaml"))
    cfg.sources["hf_models"] = {
        "enabled": True,
        "pipeline_tags": ["text-to-speech"],
        "per_tag": 10,
        "min_likes": 20,
        "created_within_days": 30,
        "watched_orgs": ["SWivid", "fishaudio", "Qwen"],
        "watched_per_org": 20,
    }

    cards = {
        "SWivid/Habibi-TTS": (
            "# Habibi-TTS\n[![arXiv](https://img.shields.io/badge/arXiv-2612.11111-red)](https://arxiv.org/abs/2612.11111)\n"
            "Multilingual text-to-speech flow-matching model."
        ),
        "fishaudio/realtime1-mini-atd": (
            "# Realtime1 Mini ATD\nStreaming audio tokenizer and neural speech codec for low-latency TTS.\n"
            "Code: https://github.com/fishaudio/fish-realtime"
        ),
        "Qwen/Qwen4-35B-A3B": "# Qwen4-35B-A3B\nGeneral-purpose vision-language reasoning model for math and coding.",
        "Qwen/Qwen3-Old-TTS": "# Old TTS\nText-to-speech model.",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/models":
            if request.url.params.get("pipeline_tag") == "text-to-speech":
                return httpx.Response(200, json=[])
            author = request.url.params.get("author")
            if author == "SWivid":
                return httpx.Response(200, json=[
                    {"id": "SWivid/Habibi-TTS", "createdAt": "2026-12-20T10:00:00Z", "likes": 2, "pipeline_tag": None},
                ])
            if author == "fishaudio":
                return httpx.Response(200, json=[
                    {
                        "id": "fishaudio/realtime1-mini-atd",
                        "createdAt": "2026-12-19T10:00:00Z",
                        "likes": 2,
                        "pipeline_tag": "feature-extraction",
                    },
                ])
            if author == "Qwen":
                return httpx.Response(200, json=[
                    {
                        "id": "Qwen/Qwen4-35B-A3B",
                        "createdAt": "2026-12-21T08:00:00Z",
                        "likes": 900,
                        "pipeline_tag": "image-text-to-text",
                    },
                    {
                        "id": "Qwen/Qwen3-Old-TTS",
                        "createdAt": "2026-01-01T00:00:00Z",
                        "likes": 500,
                        "pipeline_tag": "text-to-speech",
                    },
                ])
        for model_id, md in cards.items():
            if request.url.path == f"/{model_id}/raw/main/README.md":
                return httpx.Response(200, text=md)
        return httpx.Response(404)

    items = hf.fetch_models(_ctx(tmp_path, handler, cfg=cfg))
    by_id = {i.id: i for i in items}
    assert set(by_id) == {"hf-model:SWivid/Habibi-TTS", "hf-model:fishaudio/realtime1-mini-atd"}
    assert by_id["hf-model:SWivid/Habibi-TTS"].report_url == "https://arxiv.org/abs/2612.11111"
    assert by_id["hf-model:fishaudio/realtime1-mini-atd"].code_url == "https://github.com/fishaudio/fish-realtime"


def test_hf_fetch_models_preserves_partial_results_on_later_org_error(tmp_path: Path):
    cfg = load_config(Path("config.yaml"))
    cfg.sources["hf_models"] = {
        "enabled": True,
        "pipeline_tags": [],
        "per_tag": 10,
        "min_likes": 20,
        "created_within_days": 30,
        "watched_orgs": ["SWivid", "BrokenOrg"],
        "watched_per_org": 20,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/models":
            if request.url.params.get("author") == "SWivid":
                return httpx.Response(200, json=[
                    {"id": "SWivid/Habibi-TTS", "createdAt": "2026-12-20T10:00:00Z", "likes": 3},
                ])
            return httpx.Response(404)
        if request.url.path == "/SWivid/Habibi-TTS/raw/main/README.md":
            return httpx.Response(200, text="# Habibi-TTS\nExpressive neural TTS model.")
        return httpx.Response(404)

    with pytest.raises(PartialFailure) as caught:
        hf.fetch_models(_ctx(tmp_path, handler, cfg=cfg))
    assert [i.id for i in caught.value.items] == ["hf-model:SWivid/Habibi-TTS"]


# ---------------------------------------------------------------- B. GitHub watched_orgs & Releases

def test_github_watched_orgs_new_repos_and_existing_repo_releases(tmp_path: Path):
    cfg = load_config(Path("config.yaml"))
    cfg.sources["github"] = {
        "enabled": True,
        "topics": [],
        "min_stars": 50,
        "created_within_days": 30,
        "watched_orgs": ["fishaudio", "FunAudioLLM", "QwenLM"],
        "watched_per_org": 15,
    }

    repos_by_org = {
        "fishaudio": [
            {
                "full_name": "fishaudio/fish-realtime",
                "html_url": "https://github.com/fishaudio/fish-realtime",
                "owner": {"login": "fishaudio"},
                "description": "Low-latency streaming voice synthesis",
                "topics": [],
                "stargazers_count": 12,
                "forks_count": 2,
                "fork": False,
                "archived": False,
                "created_at": "2026-12-18T00:00:00Z",
                "pushed_at": "2026-12-21T00:00:00Z",
            },
        ],
        "FunAudioLLM": [
            {
                "full_name": "FunAudioLLM/CosyVoice",
                "html_url": "https://github.com/FunAudioLLM/CosyVoice",
                "owner": {"login": "FunAudioLLM"},
                "description": "Multilingual large voice generation model",
                "topics": ["tts"],
                "stargazers_count": 12000,
                "forks_count": 1100,
                "fork": False,
                "archived": False,
                "created_at": "2024-07-01T00:00:00Z",
                "pushed_at": "2026-12-20T12:00:00Z",
            },
            {
                "full_name": "FunAudioLLM/SenseVoice",
                "html_url": "https://github.com/FunAudioLLM/SenseVoice",
                "owner": {"login": "FunAudioLLM"},
                "description": "Speech foundation model",
                "topics": [],
                "stargazers_count": 5000,
                "forks_count": 400,
                "fork": False,
                "archived": False,
                "created_at": "2024-07-01T00:00:00Z",
                "pushed_at": "2026-12-19T12:00:00Z",
            },
        ],
        "QwenLM": [
            {
                "full_name": "QwenLM/Qwen-Coder-Bench",
                "html_url": "https://github.com/QwenLM/Qwen-Coder-Bench",
                "owner": {"login": "QwenLM"},
                "description": "Code generation evaluation harness",
                "topics": ["llm"],
                "stargazers_count": 400,
                "forks_count": 30,
                "fork": False,
                "archived": False,
                "created_at": "2026-12-19T00:00:00Z",
                "pushed_at": "2026-12-21T00:00:00Z",
            },
            {
                "full_name": "QwenLM/Qwen-Agent",
                "html_url": "https://github.com/QwenLM/Qwen-Agent",
                "owner": {"login": "QwenLM"},
                "description": "Browser tool-use agent framework",
                "topics": ["agent"],
                "stargazers_count": 8000,
                "forks_count": 700,
                "fork": False,
                "archived": False,
                "created_at": "2024-03-01T00:00:00Z",
                "pushed_at": "2026-12-20T00:00:00Z",
            },
        ],
    }

    releases_by_repo = {
        "fishaudio/fish-realtime": [
            {
                "tag_name": "v0.1.0",
                "name": "Initial Preview",
                "html_url": "https://github.com/fishaudio/fish-realtime/releases/tag/v0.1.0",
                "draft": False,
                "published_at": "2026-12-20T08:00:00Z",
                "body": "Technical Report: https://arxiv.org/abs/2612.21664\nStreaming duplex weights released.",
            },
        ],
        "FunAudioLLM/CosyVoice": [
            {
                "tag_name": "v3.1-draft",
                "name": "Draft",
                "html_url": "https://github.com/FunAudioLLM/CosyVoice/releases/tag/v3.1-draft",
                "draft": True,
                "published_at": "2026-12-21T08:00:00Z",
                "body": "Draft notes",
            },
            {
                "tag_name": "v3.0",
                "name": "CosyVoice 3.0 Release",
                "html_url": "https://github.com/FunAudioLLM/CosyVoice/releases/tag/v3.0",
                "draft": False,
                "published_at": "2026-12-20T10:00:00Z",
                "body": "Zero-shot multilingual TTS weights. [Technical Report](https://example.org/cosyvoice3.pdf)",
            },
        ],
        "FunAudioLLM/SenseVoice": [
            {
                "tag_name": "v1.0",
                "name": "Old Release",
                "html_url": "https://github.com/FunAudioLLM/SenseVoice/releases/tag/v1.0",
                "draft": False,
                "published_at": "2026-11-01T10:00:00Z",
                "body": "Too old",
            },
        ],
        "QwenLM/Qwen-Agent": [
            {
                "tag_name": "v0.9.0",
                "name": "Agent Tools Update",
                "html_url": "https://github.com/QwenLM/Qwen-Agent/releases/tag/v0.9.0",
                "draft": False,
                "published_at": "2026-12-20T09:00:00Z",
                "body": "New browser MCP connector and SQL sandbox.",
            },
        ],
    }

    readmes = {
        "fishaudio/fish-realtime": "# Fish Realtime\nRealtime streaming TTS and speech synthesis engine.",
        "FunAudioLLM/CosyVoice": "# CosyVoice\nExpressive neural text-to-speech.",
        "QwenLM/Qwen-Coder-Bench": "# Qwen Coder Bench\nPython and Rust coding benchmark suite.",
        "QwenLM/Qwen-Agent": "# Qwen Agent\nWeb search and code interpreter orchestration.",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/users/") and path.endswith("/repos"):
            org = path.split("/")[2]
            return httpx.Response(200, json=repos_by_org.get(org, []))
        if path.startswith("/repos/") and path.endswith("/releases"):
            slug = "/".join(path.split("/")[2:4])
            return httpx.Response(200, json=releases_by_repo.get(slug, []))
        if path.startswith("/repos/") and path.endswith("/readme"):
            slug = "/".join(path.split("/")[2:4])
            if slug in readmes:
                return httpx.Response(200, text=readmes[slug])
        return httpx.Response(404)

    items = github.fetch(_ctx(tmp_path, handler, cfg=cfg))
    by_id = {i.id: i for i in items}
    assert set(by_id) == {"gh:fishaudio/fish-realtime", "gh-release:funaudiollm/cosyvoice@v3.0"}

    new_repo = by_id["gh:fishaudio/fish-realtime"]
    assert new_repo.report_url == "https://arxiv.org/abs/2612.21664"
    assert "Initial Preview" in new_repo.abstract
    assert new_repo.signals["release_tag"] == "v0.1.0"

    rel_item = by_id["gh-release:funaudiollm/cosyvoice@v3.0"]
    assert rel_item.title == "FunAudioLLM/CosyVoice (CosyVoice 3.0 Release)"
    assert rel_item.url == "https://github.com/FunAudioLLM/CosyVoice/releases/tag/v3.0"
    assert rel_item.code_url == "https://github.com/FunAudioLLM/CosyVoice"
    assert rel_item.report_url == "https://example.org/cosyvoice3.pdf"
    assert rel_item.signals["release_tag"] == "v3.0"


# ---------------------------------------------------------------- S1. Strict extract_report_link probes

def test_extract_report_link_rules_and_exclusions():
    # Badge with alt or shields.io img text -> normalized arXiv URL.
    md_badge = (
        "# Model\n"
        "[![arXiv](https://img.shields.io/badge/arXiv-2612.21664-b31b1b.svg)](https://arxiv.org/pdf/2612.21664v2.pdf)\n"
        "[![Discord](https://img.shields.io/badge/Discord-join-blue)](https://discord.gg/abc)"
    )
    assert extract_report_link(md_badge) == "https://arxiv.org/abs/2612.21664"

    # Empty alt badge whose image URL names Technical_Report.
    md_img_badge = "[![](https://img.shields.io/badge/Technical_Report-PDF-red)](https://cdn.lab.ai/report.pdf)"
    assert extract_report_link(md_img_badge) == "https://cdn.lab.ai/report.pdf"

    # Direct PDF with balanced parentheses (Nit 2).
    md_parens = "# Lab TTS\nRead our [Technical Report](https://cdn.lab.ai/papers/Foo_(bar).pdf) for details."
    assert extract_report_link(md_parens) == "https://cdn.lab.ai/papers/Foo_(bar).pdf"

    # Own-project prefixed anchor accepted only when matching own_title/own_url.
    md_own = "# Habibi-TTS\nRead the [Habibi-TTS Paper](https://arxiv.org/abs/2612.11111)."
    assert extract_report_link(md_own, own_title="SWivid/Habibi-TTS") == "https://arxiv.org/abs/2612.11111"
    assert extract_report_link(md_own, own_title="other/unrelated-tts") is None

    # Explicit metadata key-value line.
    md_kv = "# Fish Realtime\n- **Technical Report**: [Fish-Realtime](https://arxiv.org/html/2612.21664v1)"
    assert extract_report_link(md_kv) == "https://arxiv.org/abs/2612.21664"

    # Labeled blog / project page link (HTML and Markdown).
    md_blog = (
        "# Qwen3-TTS\n"
        "<p><a href=\"https://qwenlm.github.io/blog/qwen3-tts/\">Technical Report</a> | "
        "<a href=\"https://huggingface.co/spaces/Qwen/Qwen3-TTS\">Demo</a></p>"
    )
    assert extract_report_link(md_blog) == "https://qwenlm.github.io/blog/qwen3-tts/"

    # S1 probes: baseline prose, intro markdown link, emoji headings, bold headings, [Mimi paper], bare [blog].
    assert extract_report_link("# Repo\nBuilt on top of Matcha-TTS (https://arxiv.org/abs/2309.03199).") is None
    assert extract_report_link("# Repo\nWe evaluate against [F5-TTS](https://arxiv.org/abs/2410.06885).") is None
    assert extract_report_link("# Repo\nBuilt on [Paper](https://arxiv.org/abs/2309.03199).") is None
    assert extract_report_link("# My-TTS\nUses [Mimi paper](https://arxiv.org/abs/2410.00037).", own_title="org/my-tts") is None
    assert extract_report_link("# My-TTS\nSee our [blog](https://example.org/blog).", own_title="org/my-tts") is None
    assert extract_report_link(
        "# Wrapper\n"
        "## 🙏 Acknowledgements\n"
        "[Technical Report](https://arxiv.org/abs/2407.05407)\n"
        "## 📚 Citation\n"
        "[Paper](https://arxiv.org/abs/2401.00001)\n"
        "**Acknowledgements**\n"
        "[Technical Report](https://arxiv.org/abs/2402.00002)\n"
    ) is None
    assert extract_report_link(
        "[Technical Report](https://blog.example.org/post)",
        own_url="https://blog.example.org/post/",
    ) is None


# ---------------------------------------------------------------- B1. Cross-week merged_ids / merged_titles

def test_b1_cross_week_dedupe_blocks_republication_in_both_orders_and_backfill(tmp_path: Path):
    # Forward order: Week 51 merges arxiv + hf-model -> published. Week 52 crawls hf-model alone -> seen!
    state = State(path=tmp_path / "seen.json")
    paper_w51 = Item(
        id="arxiv:2612.21664",
        kind="paper",
        title="Fish-Realtime Technical Report",
        url="https://arxiv.org/abs/2612.21664",
        sources=["arXiv"],
    )
    model_w51 = Item(
        id="hf-model:fishaudio/realtime1-mini-thinker",
        kind="model",
        title="fishaudio/realtime1-mini-thinker",
        url="https://huggingface.co/fishaudio/realtime1-mini-thinker",
        sources=["HF Models"],
        report_url="https://arxiv.org/abs/2612.21664",
    )
    [merged_w51] = dedupe([paper_w51, model_w51])
    assert merged_w51.id == "arxiv:2612.21664"
    assert "hf-model:fishaudio/realtime1-mini-thinker" in merged_w51.merged_ids
    state.mark_published([merged_w51], "2026-W51")
    state.save("2026-W51")

    reloaded = State.load(tmp_path / "seen.json")
    model_w52 = Item(
        id="hf-model:fishaudio/realtime1-mini-thinker",
        kind="model",
        title="fishaudio/realtime1-mini-thinker",
        url="https://huggingface.co/fishaudio/realtime1-mini-thinker",
        sources=["HF Models"],
    )
    assert reloaded.is_seen(model_w52, "2026-W52") is True
    assert reloaded.is_seen(model_w52, "2026-W51") is False  # same-week rerun still reproduces

    # Reverse order: Week 51 publishes hf-model alone. Week 52 crawls arxiv + hf-model -> merged -> seen!
    state2 = State(path=tmp_path / "seen2.json")
    state2.mark_published([model_w51], "2026-W51")
    [merged_w52] = dedupe([
        Item(id="arxiv:2612.21664", kind="paper", title="Fish-Realtime Technical Report",
             url="https://arxiv.org/abs/2612.21664", sources=["arXiv"]),
        Item(id="hf-model:fishaudio/realtime1-mini-thinker", kind="model", title="fishaudio/realtime1-mini-thinker",
             url="https://huggingface.co/fishaudio/realtime1-mini-thinker", sources=["HF Models"],
             report_url="https://arxiv.org/abs/2612.21664"),
    ])
    assert state2.is_seen(merged_w52, "2026-W52") is True

    # Backfill store check: other_weeks_items includes merged_ids & merged_titles.
    cfg = load_config(Path("config.yaml"))
    data_dir = tmp_path / "data"
    merged_w51.scores = {c: 4 for c in ("novelty", "credibility", "technical", "impact", "evidence")}
    merged_w51.total = 75.0
    save_run(data_dir / "2026-W51.json", cfg, "2026-W51", SINCE, NOW, [merged_w51], [merged_w51], {}, [])
    other_ids, other_titles = other_weeks_items(data_dir, "2026-W52")
    assert "hf-model:fishaudio/realtime1-mini-thinker" in other_ids
    assert "fishaudiorealtime1minithinker" in other_titles


# ---------------------------------------------------------------- B2. Malformed URLs never crash

def test_b2_malformed_urls_never_crash_extract_github_or_analyze(tmp_path: Path):
    bad_md = (
        "# Broken TTS\n"
        "[Technical Report](http://[abc/x.pdf)\n"
        "[Paper](https://host:abc/r.pdf)\n"
        "Expressive neural text-to-speech engine."
    )
    assert parse_http_url("http://[abc/x.pdf") is None
    assert parse_http_url("https://host:abc/r.pdf") is None
    assert normalize_url("http://[abc/x.pdf") is None
    assert extract_report_link(bad_md) is None

    # github.fetch handles malformed links in README/release without raising.
    cfg = load_config(Path("config.yaml"))
    cfg.sources["github"] = {
        "enabled": True,
        "topics": [],
        "min_stars": 50,
        "created_within_days": 30,
        "watched_orgs": ["badorg"],
        "watched_per_org": 15,
    }

    def gh_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/users/badorg/repos":
            return httpx.Response(200, json=[{
                "full_name": "badorg/bad-tts",
                "html_url": "https://github.com/badorg/bad-tts",
                "owner": {"login": "badorg"},
                "description": "Neural TTS",
                "topics": ["tts"],
                "stargazers_count": 5,
                "forks_count": 0,
                "fork": False,
                "archived": False,
                "created_at": "2026-12-20T00:00:00Z",
                "pushed_at": "2026-12-21T00:00:00Z",
            }])
        if request.url.path == "/repos/badorg/bad-tts/readme":
            return httpx.Response(200, text=bad_md)
        if request.url.path == "/repos/badorg/bad-tts/releases":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    [repo] = github.fetch(_ctx(tmp_path, gh_handler, cfg=cfg))
    assert repo.id == "gh:badorg/bad-tts" and repo.report_url is None

    # stages.analyze degrades cleanly when an item carries a malformed report_url or pdf_url.
    bad_item = Item(
        id="arxiv:2612.88888",
        kind="paper",
        title="Bad URL Paper",
        url="https://arxiv.org/abs/2612.88888",
        pdf_url="https://host:abc/r.pdf",
        report_url="http://[abc/x.pdf",
        sources=["arXiv"],
        abstract="Fallback abstract text",
        topic="TTS",
    )
    good_item = Item(
        id="arxiv:2612.88889",
        kind="paper",
        title="Good Paper",
        url="https://arxiv.org/abs/2612.88889",
        sources=["arXiv"],
        abstract="Good abstract",
        topic="TTS",
    )

    class _OkLLM:
        def structured(self, *args, **kwargs):
            return _ok_analysis()

    client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(404)))
    out = analyze(_OkLLM(), cfg, client, [bad_item, good_item])
    assert {i.id for i in out} == {"arxiv:2612.88888", "arxiv:2612.88889"}


# ---------------------------------------------------------------- S2. GitHub Releases not silently lost

def test_s2_releases_survive_seen_model_patch_bump_and_young_seen_repo(tmp_path: Path):
    # 1. `gh-release:` never collapses into an HF model via same_project.
    model = Item(id="hf-model:org/Foo", kind="model", title="org/Foo", url="https://huggingface.co/org/Foo",
                 sources=["HF Models"], code_url="https://github.com/org/Foo")
    rel = Item(id="gh-release:org/foo@v2.0", kind="repo", title="org/Foo (v2.0)",
               url="https://github.com/org/Foo/releases/tag/v2.0", code_url="https://github.com/org/Foo",
               sources=["GitHub"])
    assert same_project(model, rel) is False
    assert len(dedupe([model, rel])) == 2

    # 2. `v2.0` + tiny bugfix `v2.0.1` in same window picks `v2.0` (not `v2.0.1`).
    # 3. Repo <30d old already seen in Week 50 emits `gh-release:@v2.0` in Week 52.
    cfg = load_config(Path("config.yaml"))
    cfg.sources["github"] = {
        "enabled": True,
        "topics": [],
        "min_stars": 50,
        "created_within_days": 30,
        "watched_orgs": ["org"],
        "watched_per_org": 15,
    }
    state = State(path=tmp_path / "seen.json")
    state.mark_published([
        Item(id="gh:org/young-tts", kind="repo", title="org/young-tts",
             url="https://github.com/org/young-tts", sources=["GitHub"]),
    ], "2026-W50")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/users/org/repos":
            return httpx.Response(200, json=[
                {
                    "full_name": "org/old-tts",
                    "html_url": "https://github.com/org/old-tts",
                    "owner": {"login": "org"},
                    "description": "Neural TTS",
                    "topics": ["tts"],
                    "stargazers_count": 500,
                    "forks_count": 20,
                    "fork": False,
                    "archived": False,
                    "created_at": "2024-01-01T00:00:00Z",
                    "pushed_at": "2026-12-21T00:00:00Z",
                },
                {
                    "full_name": "org/young-tts",
                    "html_url": "https://github.com/org/young-tts",
                    "owner": {"login": "org"},
                    "description": "Expressive TTS",
                    "topics": ["tts"],
                    "stargazers_count": 120,
                    "forks_count": 10,
                    "fork": False,
                    "archived": False,
                    "created_at": "2026-12-05T00:00:00Z",  # <30 days old, already seen in W50!
                    "pushed_at": "2026-12-20T00:00:00Z",
                },
            ])
        if request.url.path == "/repos/org/old-tts/releases":
            return httpx.Response(200, json=[
                {
                    "tag_name": "v2.0.1",
                    "name": "v2.0.1",
                    "html_url": "https://github.com/org/old-tts/releases/tag/v2.0.1",
                    "draft": False,
                    "published_at": "2026-12-21T10:00:00Z",
                    "body": "Fix typo in setup.py",
                },
                {
                    "tag_name": "v2.0",
                    "name": "v2.0 Major Model Release",
                    "html_url": "https://github.com/org/old-tts/releases/tag/v2.0",
                    "draft": False,
                    "published_at": "2026-12-20T10:00:00Z",
                    "body": "New streaming neural TTS weights and benchmarks. [Technical Report](https://arxiv.org/abs/2612.55555)",
                },
            ])
        if request.url.path == "/repos/org/young-tts/releases":
            return httpx.Response(200, json=[
                {
                    "tag_name": "v2.0",
                    "name": "Young TTS v2.0",
                    "html_url": "https://github.com/org/young-tts/releases/tag/v2.0",
                    "draft": False,
                    "published_at": "2026-12-20T12:00:00Z",
                    "body": "New multilingual voice cloning checkpoint.",
                },
            ])
        if request.url.path.endswith("/readme"):
            return httpx.Response(200, text="# TTS\nNeural text-to-speech repository.")
        return httpx.Response(404)

    items = github.fetch(_ctx(tmp_path, handler, cfg=cfg, state=state, week="2026-W52"))
    assert {i.id for i in items} == {"gh-release:org/old-tts@v2.0", "gh-release:org/young-tts@v2.0"}


# ---------------------------------------------------------------- S3. Official code_url & date-gap / gh-release guards

def test_s3_unofficial_pwc_repo_and_old_framework_repo_do_not_merge_or_supply_readme():
    unofficial_pwc = paperswithcode._item({
        "id": "99999",
        "arxiv_id": None,
        "title": "An App Using Fish Speech",
        "published": "2026-12-20T00:00:00Z",
        "abstract": "Wrapper app built with Fish Speech.",
        "url_pdf": None,
        "url_abs": None,
        "repositories": [{"url": "https://github.com/fishaudio/fish-speech", "is_official": False, "num_stars": 20000}],
    })
    assert unofficial_pwc.code_url is None
    assert unofficial_pwc.signals.get("pwc_code") is True
    assert not unofficial_pwc.signals.get("pwc_official_code")

    # Even if a paper had a code_url, it must NOT swallow a `gh-release:` via code_url alone.
    paper_with_code = Item(
        id="arxiv:2612.77777",
        kind="paper",
        title="App Using Fish Speech",
        url="https://arxiv.org/abs/2612.77777",
        sources=["arXiv"],
        published=datetime(2026, 12, 20, tzinfo=UTC),
        code_url="https://github.com/fishaudio/fish-speech",
    )
    framework_rel = Item(
        id="gh-release:fishaudio/fish-speech@v3.0",
        kind="repo",
        title="fishaudio/fish-speech (v3.0)",
        url="https://github.com/fishaudio/fish-speech/releases/tag/v3.0",
        code_url="https://github.com/fishaudio/fish-speech",
        published=datetime(2026, 12, 20, tzinfo=UTC),
        sources=["GitHub"],
    )
    assert len(dedupe([paper_with_code, framework_rel])) == 2

    # Old framework repo (>45 days apart) must NOT merge with a new paper via code_url alone.
    old_repo = Item(
        id="gh:fishaudio/fish-speech",
        kind="repo",
        title="fishaudio/fish-speech",
        url="https://github.com/fishaudio/fish-speech",
        code_url="https://github.com/fishaudio/fish-speech",
        published=datetime(2025, 1, 1, tzinfo=UTC),
        sources=["GitHub"],
    )
    assert len(dedupe([paper_with_code, old_repo])) == 2

    # Non-arXiv paper without pwc_official_code must NOT fall back to code_url README.
    unofficial_paper = Item(
        id="pwc:99999",
        kind="paper",
        title="Unofficial Paper",
        url="https://paperswithcode.co/paper/99999",
        code_url="https://github.com/fishaudio/fish-speech",
        sources=["Papers with Code"],
    )
    client = httpx.Client(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, text="# Fish Speech README") if req.url.path.endswith("/readme") else httpx.Response(404)
    ))
    assert fetch_fulltext(client, unofficial_paper) is None


# ---------------------------------------------------------------- S4. Query strings preserved in URL dedupe

def test_s4_distinct_query_params_do_not_merge_while_tracking_params_collapse():
    assert normalize_url("https://openreview.net/forum?id=AAA") != normalize_url("https://openreview.net/forum?id=BBB")
    assert normalize_url("https://openreview.net/forum?id=AAA&utm_source=x&ref=hf") == normalize_url(
        "https://openreview.net/forum?id=AAA"
    )

    p_a = Item(id="url:or-a", kind="paper", title="Paper A", url="https://openreview.net/forum?id=AAA", sources=["RSS"])
    m_b = Item(id="hf-model:org/b", kind="model", title="org/b", url="https://huggingface.co/org/b",
               report_url="https://openreview.net/forum?id=BBB", sources=["HF Models"])
    assert len(dedupe([p_a, m_b])) == 2


# ---------------------------------------------------------------- S5. SSRF guard & stream cap

def test_s5_ssrf_blocks_private_ips_redirects_dns_and_caps_stream_size(monkeypatch):
    fetched: list[str] = []
    chunks_sent = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        fetched.append(str(request.url))
        if str(request.url) == "https://public.example.org/redir":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
        if str(request.url) == "https://public.example.org/huge.pdf":
            return httpx.Response(200, headers={"Content-Length": str(MAX_PDF_BYTES + 1)}, content=b"%PDF-1.7")
        if str(request.url) == "https://public.example.org/stream-huge.pdf":

            class _OversizedStream(httpx.SyncByteStream):
                def __iter__(self):
                    yield b"%PDF-1.7\n"
                    for _ in range(50):
                        chunks_sent["n"] += 1
                        yield b"A" * 1024

            return httpx.Response(200, stream=_OversizedStream())
        return httpx.Response(200, content=b"%PDF-1.7\nsecret")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    for bad in (
        "http://169.254.169.254/r.pdf",
        "http://localhost/r.pdf",
        "http://127.0.0.1/r.pdf",
        "http://[::1]/r.pdf",
        "http://10.0.0.1/r.pdf",
        "http://192.168.1.1/r.pdf",
    ):
        assert safe_stream_get(client, bad, max_bytes=MAX_PDF_BYTES, prefix=b"%PDF-") is None
    assert fetched == []  # none of those private/loopback URLs were ever contacted!

    # Redirect from public URL to link-local metadata IP is blocked on the second hop.
    assert safe_stream_get(client, "https://public.example.org/redir", max_bytes=MAX_PDF_BYTES) is None
    assert fetched == ["https://public.example.org/redir"]

    # Content-Length exceeding cap aborts immediately.
    assert safe_stream_get(client, "https://public.example.org/huge.pdf", max_bytes=MAX_PDF_BYTES, prefix=b"%PDF-") is None

    # Streamed body exceeding max_bytes aborts mid-stream without buffering the whole payload.
    assert safe_stream_get(client, "https://public.example.org/stream-huge.pdf", max_bytes=4096, prefix=b"%PDF-") is None
    assert 0 < chunks_sent["n"] < 50

    # DNS resolution returning private IP blocks fetch.
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 0))],
    )
    assert is_safe_public_url("https://rebind.example.org/r.pdf", resolve_dns=True) is False


# ---------------------------------------------------------------- S6. Per-repo error isolation & seen README skip

def test_s6_per_repo_error_isolation_and_seen_topic_repo_skips_readme(tmp_path: Path):
    cfg = load_config(Path("config.yaml"))
    cfg.sources["github"] = {
        "enabled": True,
        "topics": ["tts"],
        "min_stars": 50,
        "created_within_days": 30,
        "watched_orgs": ["org"],
        "watched_per_org": 15,
    }
    state = State(path=tmp_path / "seen.json")
    state.mark_published([
        Item(id="gh:other/already-seen", kind="repo", title="other/already-seen",
             url="https://github.com/other/already-seen", sources=["GitHub"]),
    ], "2026-W50")

    readme_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/search/repositories":
            return httpx.Response(200, json={"items": [
                {
                    "full_name": "other/already-seen",
                    "html_url": "https://github.com/other/already-seen",
                    "owner": {"login": "other"},
                    "description": "Seen TTS",
                    "topics": ["tts"],
                    "stargazers_count": 200,
                    "forks_count": 10,
                    "fork": False,
                    "archived": False,
                    "created_at": "2026-12-10T00:00:00Z",
                },
            ]})
        if path == "/users/org/repos":
            return httpx.Response(200, json=[
                {
                    "full_name": "org/broken-repo",
                    "html_url": "https://github.com/org/broken-repo",
                    "owner": {"login": "org"},
                    "description": "Broken TTS",
                    "topics": ["tts"],
                    "stargazers_count": 100,
                    "forks_count": 5,
                    "fork": False,
                    "archived": False,
                    "created_at": "2024-01-01T00:00:00Z",
                    "pushed_at": "2026-12-20T00:00:00Z",
                },
                {
                    "full_name": "org/healthy-repo",
                    "html_url": "https://github.com/org/healthy-repo",
                    "owner": {"login": "org"},
                    "description": "Healthy TTS",
                    "topics": ["tts"],
                    "stargazers_count": 100,
                    "forks_count": 5,
                    "fork": False,
                    "archived": False,
                    "created_at": "2024-01-01T00:00:00Z",
                    "pushed_at": "2026-12-20T00:00:00Z",
                },
            ])
        if path == "/repos/org/broken-repo/releases":
            return httpx.Response(403, json={"message": "Forbidden"})
        if path == "/repos/org/healthy-repo/releases":
            return httpx.Response(200, json=[{
                "tag_name": "v2.0",
                "name": "v2.0",
                "html_url": "https://github.com/org/healthy-repo/releases/tag/v2.0",
                "draft": False,
                "published_at": "2026-12-20T10:00:00Z",
                "body": "New neural TTS weights.",
            }])
        if path.endswith("/readme"):
            readme_calls.append(path)
            return httpx.Response(200, text="# Healthy TTS\nNeural TTS.")
        return httpx.Response(404)

    with pytest.raises(PartialFailure) as caught:
        github.fetch(_ctx(tmp_path, handler, cfg=cfg, state=state, week="2026-W52"))
    assert [i.id for i in caught.value.items] == ["gh-release:org/healthy-repo@v2.0"]
    assert "org/broken-repo" in str(caught.value)
    assert "/repos/other/already-seen/readme" not in readme_calls


# ---------------------------------------------------------------- C. fetch_fulltext & stages.analyze

def test_fetch_fulltext_bundles_model_card_and_pdf_and_analyze_passes_both():
    pdf_bytes = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF"
    card_md = "# Realtime1\n[![Paper](https://img.shields.io/badge/Paper-arXiv-red)](https://arxiv.org/abs/2612.21664)\nNeural TTS."

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/fishaudio/realtime1-mini-thinker/raw/main/README.md":
            return httpx.Response(200, text=card_md)
        if str(request.url) == "https://arxiv.org/pdf/2612.21664":
            return httpx.Response(200, content=pdf_bytes)
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    item = Item(
        id="hf-model:fishaudio/realtime1-mini-thinker",
        kind="model",
        title="fishaudio/realtime1-mini-thinker",
        url="https://huggingface.co/fishaudio/realtime1-mini-thinker",
        sources=["HF Models"],
        topic="TTS",
    )
    ft = fetch_fulltext(client, item)
    assert ft is not None
    assert ft.label == "model card + PDF"
    assert ft.pdf == pdf_bytes
    assert ft.text and "Neural TTS" in ft.text

    seen_contents: list = []

    class _CaptureLLM:
        def structured(self, model, system, contents, schema, *, thinking_level=None):
            seen_contents.append(contents)
            return _ok_analysis()

    analyzed = analyze(_CaptureLLM(), load_config(Path("config.yaml")), client, [item])
    assert len(analyzed) == 1
    assert analyzed[0].fulltext is True and analyzed[0].fulltext_source == "model card + PDF"
    assert len(seen_contents) == 1 and len(seen_contents[0]) == 2
    assert seen_contents[0][0].inline_data.mime_type == "application/pdf"
    assert seen_contents[0][0].inline_data.data == pdf_bytes
    assert "Neural TTS" in seen_contents[0][1]


def test_fetch_fulltext_repo_html_report_graceful_fallback_and_release_pdf():
    readme_md = "# MyTTS\n[Technical Report](https://lab.example.org/mytts-blog)\nFast streaming TTS."
    blog_html = _long_html("MyTTS Technical Report", "MyTTS achieves 90ms TTFA on RTX 4070 Ti.")

    def handler_ok(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/org/mytts/readme":
            return httpx.Response(200, text=readme_md)
        if str(request.url) == "https://lab.example.org/mytts-blog":
            return httpx.Response(200, text=blog_html)
        return httpx.Response(404)

    item = Item(
        id="gh:org/mytts",
        kind="repo",
        title="org/mytts",
        url="https://github.com/org/mytts",
        sources=["GitHub"],
    )
    ft = fetch_fulltext(httpx.Client(transport=httpx.MockTransport(handler_ok)), item)
    assert ft is not None
    assert ft.label == "README + technical report"
    assert ft.pdf is None and ft.text and "Fast streaming TTS" in ft.text and "90ms TTFA" in ft.text

    def handler_err(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/org/mytts/readme":
            return httpx.Response(200, text=readme_md)
        raise httpx.ConnectError("unreachable", request=request)

    ft_fallback = fetch_fulltext(httpx.Client(transport=httpx.MockTransport(handler_err)), item)
    assert ft_fallback is not None
    assert ft_fallback.label == "README"
    assert ft_fallback.text == readme_md

    pdf_bytes = b"%PDF-1.7\n%%EOF"
    rel_item = Item(
        id="gh-release:funaudiollm/cosyvoice@v3.0",
        kind="repo",
        title="FunAudioLLM/CosyVoice (CosyVoice 3.0)",
        url="https://github.com/FunAudioLLM/CosyVoice/releases/tag/v3.0",
        code_url="https://github.com/FunAudioLLM/CosyVoice",
        report_url="https://example.org/cosyvoice3.pdf",
        sources=["GitHub"],
        abstract="Voice model\n\nRelease CosyVoice 3.0: New zero-shot weights.\n\nREADME: short excerpt",
    )

    def handler_rel(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/funaudiollm/cosyvoice/readme":
            return httpx.Response(200, text="# CosyVoice\nFull repository README text.")
        if str(request.url) == "https://example.org/cosyvoice3.pdf":
            return httpx.Response(200, content=pdf_bytes)
        return httpx.Response(404)

    ft_rel = fetch_fulltext(httpx.Client(transport=httpx.MockTransport(handler_rel)), rel_item)
    assert ft_rel is not None
    assert ft_rel.label == "release + README + PDF"
    assert ft_rel.pdf == pdf_bytes
    assert ft_rel.text and "New zero-shot weights" in ft_rel.text and "Full repository README text" in ft_rel.text


def test_fetch_fulltext_pwc_non_arxiv_paper_falls_back_to_report_url_then_official_readme():
    pwc_row = {
        "id": "136860",
        "arxiv_id": None,
        "title": "Caramel-2",
        "published": "2026-12-18T00:00:00Z",
        "abstract": "Spontaneous conversational TTS.",
        "url_pdf": None,
        "url_abs": "https://blog.caramel.ai/caramel-2",
        "repositories": [{"url": "https://github.com/naklecha/caramel-2", "is_official": True, "num_stars": 200}],
    }
    item = paperswithcode._item(pwc_row)
    assert item.id == "pwc:136860"
    assert item.report_url == "https://blog.caramel.ai/caramel-2"

    blog_html = _long_html("Caramel-2 Report", "Caramel-2 learns spontaneous conversational speech without tags.")

    def handler_blog(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://blog.caramel.ai/caramel-2":
            return httpx.Response(200, text=blog_html)
        return httpx.Response(404)

    ft = fetch_fulltext(httpx.Client(transport=httpx.MockTransport(handler_blog)), item)
    assert ft is not None and ft.label == "bài viết gốc" and "Caramel-2 learns spontaneous" in (ft.text or "")

    def handler_readme(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/naklecha/caramel-2/readme":
            return httpx.Response(200, text="# Caramel-2\nFull README with architecture details and benchmarks.")
        return httpx.Response(404)

    ft2 = fetch_fulltext(httpx.Client(transport=httpx.MockTransport(handler_readme)), item)
    assert ft2 is not None and ft2.label == "README" and "Full README" in (ft2.text or "")


# ---------------------------------------------------------------- D. Cross-kind dedupe, Nit 1 & render

def test_dedupe_merges_model_repo_and_arxiv_paper_and_prefers_higher_likes_model_url():
    for order in (
        ("atd", "thinker", "repo", "paper"),
        ("paper", "repo", "atd", "thinker"),
        ("thinker", "atd", "paper", "repo"),
    ):
        parts = {
            "atd": Item(
                id="hf-model:fishaudio/realtime1-mini-atd",
                kind="model",
                title="fishaudio/realtime1-mini-atd",
                url="https://huggingface.co/fishaudio/realtime1-mini-atd",
                sources=["HF Models"],
                code_url="https://github.com/fishaudio/fish-realtime",
                report_url="https://arxiv.org/abs/2612.21664",
                signals={"hf_likes": 12},
            ),
            "thinker": Item(
                id="hf-model:fishaudio/realtime1-mini-thinker",
                kind="model",
                title="fishaudio/realtime1-mini-thinker",
                url="https://huggingface.co/fishaudio/realtime1-mini-thinker",
                sources=["HF Models"],
                code_url="https://github.com/fishaudio/fish-realtime",
                report_url="https://arxiv.org/abs/2612.21664",
                signals={"hf_likes": 466},
            ),
            "repo": Item(
                id="gh:fishaudio/fish-realtime",
                kind="repo",
                title="fishaudio/fish-realtime",
                url="https://github.com/fishaudio/fish-realtime",
                sources=["GitHub"],
                code_url="https://github.com/fishaudio/fish-realtime",
                signals={"github_stars": 234},
            ),
            "paper": Item(
                id="arxiv:2612.21664",
                kind="paper",
                title="Fish-Realtime: Streaming Voice Foundation Model",
                url="https://arxiv.org/abs/2612.21664",
                sources=["arXiv"],
                pdf_url="https://arxiv.org/pdf/2612.21664",
                signals={"hf_upvotes": 80},
            ),
        }
        [merged] = dedupe([parts[k] for k in order])
        assert merged.id == "arxiv:2612.21664"
        assert merged.kind == "paper"
        assert merged.model_url == "https://huggingface.co/fishaudio/realtime1-mini-thinker"
        assert merged.code_url == "https://github.com/fishaudio/fish-realtime"
        assert merged.signals["hf_likes"] == 466
        assert merged.signals["github_stars"] == 234
        assert set(merged.sources) == {"arXiv", "HF Models", "GitHub"}
        assert {
            "hf-model:fishaudio/realtime1-mini-thinker",
            "hf-model:fishaudio/realtime1-mini-atd",
            "gh:fishaudio/fish-realtime",
        } <= set(merged.merged_ids)


def test_dedupe_merges_pwc_and_model_by_unique_code_url_but_guards_shared_monorepos():
    pwc = Item(
        id="pwc:136860",
        kind="paper",
        title="Caramel-2",
        url="https://paperswithcode.co/paper/136860",
        sources=["Papers with Code"],
        code_url="https://github.com/naklecha/caramel-2",
        published=datetime(2026, 12, 18, tzinfo=UTC),
        signals={"github_stars": 150},
    )
    model = Item(
        id="hf-model:naklecha/caramel-2",
        kind="model",
        title="naklecha/caramel-2",
        url="https://huggingface.co/naklecha/caramel-2",
        sources=["HF Models"],
        code_url="https://github.com/naklecha/caramel-2",
        published=datetime(2026, 12, 19, tzinfo=UTC),
        signals={"hf_likes": 95},
    )
    [merged] = dedupe([model, pwc])
    assert merged.id == "pwc:136860"
    assert merged.kind == "paper"
    assert merged.model_url == "https://huggingface.co/naklecha/caramel-2"
    assert merged.signals["hf_likes"] == 95 and merged.signals["github_stars"] == 150

    p1 = Item(id="arxiv:2612.00001", kind="paper", title="Paper One", url="https://arxiv.org/abs/2612.00001",
              sources=["arXiv"], code_url="https://github.com/huggingface/transformers")
    p2 = Item(id="arxiv:2612.00002", kind="paper", title="Paper Two", url="https://arxiv.org/abs/2612.00002",
              sources=["arXiv"], code_url="https://github.com/huggingface/transformers")
    mono = Item(id="gh:huggingface/transformers", kind="repo", title="huggingface/transformers",
                url="https://github.com/huggingface/transformers", sources=["GitHub"],
                code_url="https://github.com/huggingface/transformers")
    out = dedupe([p1, p2, mono])
    assert {i.id for i in out} == {"arxiv:2612.00001", "arxiv:2612.00002", "gh:huggingface/transformers"}


def test_owner_repo_strips_release_tag_and_render_includes_model_and_report_links():
    rel = Item(
        id="gh-release:funaudiollm/cosyvoice@v3.0",
        kind="repo",
        title="FunAudioLLM/CosyVoice (v3.0)",
        url="https://github.com/FunAudioLLM/CosyVoice/releases/tag/v3.0",
        sources=["GitHub"],
    )
    assert _owner_repo(rel) == ("funaudiollm", "cosyvoice")
    assert arxiv_id_from_url("https://arxiv.org/pdf/2612.21664v3.pdf") == "2612.21664"

    item = Item(
        id="arxiv:2612.21664",
        kind="paper",
        title="Fish-Realtime",
        url="https://arxiv.org/abs/2612.21664",
        sources=["arXiv", "HF Models", "GitHub"],
        pdf_url="https://arxiv.org/pdf/2612.21664",
        code_url="https://github.com/fishaudio/fish-realtime",
        model_url="https://huggingface.co/fishaudio/realtime1-mini-thinker",
        report_url="https://blog.fish.audio/realtime-1",
        topic="TTS",
        scores={c: 4 for c in ("novelty", "credibility", "technical", "impact", "evidence")},
        reasons={c: "solid" for c in ("novelty", "credibility", "technical", "impact", "evidence")},
        total=75.0,
    )
    md = render(load_config(Path("config.yaml")), "2026-W52", SINCE, NOW, [item], {}, [])
    assert "[Model](https://huggingface.co/fishaudio/realtime1-mini-thinker)" in md
    assert "[Report](https://blog.fish.audio/realtime-1)" in md


# ---------------------------------------------------------------- E. Backwards compatibility

def test_item_from_json_roundtrips_all_existing_weekly_data_files():
    repo = Path(__file__).resolve().parents[1]
    files = sorted((repo / "data").glob("2026-W*.json"))
    assert files, "expected historical weekly data files"
    total_rows = 0
    for path in files:
        payload = json.loads(path.read_text(encoding="utf-8"))
        for row in payload["items"]:
            restored = Item.from_json(row)
            assert restored.id == row["id"]
            assert restored.report_url == row.get("report_url")
            assert restored.model_url == row.get("model_url")
            assert restored.merged_ids == (row.get("merged_ids") or [])
            assert restored.merged_titles == (row.get("merged_titles") or [])
            total_rows += 1
    assert total_rows >= 400
