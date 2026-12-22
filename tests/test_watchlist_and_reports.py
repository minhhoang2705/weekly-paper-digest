from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from weekly_paper_digest.config import load_config
from weekly_paper_digest.fulltext import FullText, extract_report_link, fetch_fulltext
from weekly_paper_digest.models import Item, arxiv_id_from_url
from weekly_paper_digest.ranking import _owner_repo, dedupe
from weekly_paper_digest.render import render
from weekly_paper_digest.sources import PartialFailure, SourceContext, github, hf, paperswithcode
from weekly_paper_digest.stages import Analysis, Criterion, ScoreCard, Summary, analyze
from weekly_paper_digest.state import State

UTC = timezone.utc
NOW = datetime(2026, 12, 22, 1, 0, tzinfo=UTC)
SINCE = NOW - timedelta(days=10)


def _ctx(tmp_path: Path, handler, *, cfg=None) -> SourceContext:
    return SourceContext(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        cfg=cfg or load_config(Path("config.yaml")),
        since=SINCE,
        now=NOW,
        week="2026-W52",
        state=State(path=tmp_path / "seen.json"),
    )


def _long_html(title: str, body_sentence: str) -> str:
    paragraphs = "".join(f"<p>{body_sentence} Section {i} details model architecture, latency, and MOS evaluation.</p>" for i in range(15))
    return f"<!doctype html><html><head><title>{title}</title></head><body><article><h1>{title}</h1>{paragraphs}</article></body></html>"


# ---------------------------------------------------------------- A. HF watched_orgs & own_repo_link

def test_own_repo_link_prefers_exact_name_and_falls_back_to_sole_related_owner():
    # Exact normalized name wins even when other same-owner repos are linked.
    card_exact = (
        "Check https://github.com/fishaudio/fish-realtime and "
        "https://github.com/fishaudio/realtime1-mini-thinker for code."
    )
    assert hf.own_repo_link("fishaudio/realtime1-mini-thinker", card_exact) == (
        "https://github.com/fishaudio/realtime1-mini-thinker"
    )

    # Sole same-owner repo fallback (repeated links / subpaths still count as one repo).
    card_sole = (
        "Code: [GitHub](https://github.com/fishaudio/fish-realtime) and "
        "issues at https://github.com/fishaudio/fish-realtime/issues. "
        "Dependency: https://github.com/pytorch/pytorch."
    )
    assert hf.own_repo_link("fishaudio/realtime1-mini-thinker", card_sole) == (
        "https://github.com/fishaudio/fish-realtime"
    )

    # Multiple distinct same-owner repos without exact match -> ambiguous -> None.
    card_multi = (
        "See https://github.com/fishaudio/fish-realtime and "
        "https://github.com/fishaudio/fish-speech."
    )
    assert hf.own_repo_link("fishaudio/realtime1-mini-thinker", card_multi) is None

    # Related owner via word-prefix (`Qwen` vs `QwenLM` is not prefix, `oruk` vs `Oruk-AI` is).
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
            # Newly created repo (<50 stars, no topics) WITH a release in window -> single `gh:` item, no duplicate release.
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
            # Existing old repo with a new major release inside [SINCE, NOW].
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
            # Existing old repo with only an out-of-window release -> ignored.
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
            # Non-speech newly created repo -> filtered out by noise gate.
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
            # Existing non-speech repo with an in-window release -> filtered out by noise gate.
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


# ---------------------------------------------------------------- C. extract_report_link & fetch_fulltext

def test_extract_report_link_rules_and_exclusions():
    # 1. Explicitly labeled arXiv badge -> normalized abs URL (no version/.pdf).
    md_badge = (
        "# Model\n"
        "[![arXiv](https://img.shields.io/badge/arXiv-2612.21664-b31b1b.svg)](https://arxiv.org/pdf/2612.21664v2.pdf)\n"
        "[![Discord](https://img.shields.io/badge/Discord-join-blue)](https://discord.gg/abc)"
    )
    assert extract_report_link(md_badge) == "https://arxiv.org/abs/2612.21664"

    # 2. Direct PDF technical report link.
    md_pdf = "# Lab TTS\nRead our [Technical Report](https://cdn.lab.ai/papers/tts_v2_report.pdf) for benchmarks."
    assert extract_report_link(md_pdf) == "https://cdn.lab.ai/papers/tts_v2_report.pdf"

    # 3. Sole arXiv link in top intro block (before first ## heading).
    md_intro = "# Model\nIntroduced in [Fish-Realtime](https://arxiv.org/html/2612.21664v1).\n## Usage\nRun python."
    assert extract_report_link(md_intro) == "https://arxiv.org/abs/2612.21664"

    # Multiple unlabeled arXiv links in intro -> ambiguous -> do NOT pick a baseline.
    md_multi = (
        "# Model\nBuilt on [VALL-E](https://arxiv.org/abs/2301.02111) and "
        "[SoundStorm](https://arxiv.org/abs/2305.09636).\n"
    )
    assert extract_report_link(md_multi) is None

    # 4. Labeled blog / project page link (HTML and Markdown).
    md_blog = (
        "# Qwen3-TTS\n"
        "<p><a href=\"https://qwenlm.github.io/blog/qwen3-tts/\">Technical Report</a> | "
        "<a href=\"https://huggingface.co/spaces/Qwen/Qwen3-TTS\">Demo</a></p>"
    )
    assert extract_report_link(md_blog) == "https://qwenlm.github.io/blog/qwen3-tts/"

    # 5. Exclusions: Acknowledgements / References / Citation / code blocks / Discord / Spaces / Colab / own_url.
    md_excluded = (
        "# Wrapper\n"
        "[Demo](https://huggingface.co/spaces/org/demo) "
        "[Dataset](https://huggingface.co/datasets/org/data) "
        "[Twitter](https://x.com/org) "
        "[Paper](https://colab.research.google.com/drive/123)\n"
        "```bibtex\n@article{x, url={https://arxiv.org/abs/2612.99999}}\n```\n"
        "## Acknowledgements\n"
        "Based on [CosyVoice Paper](https://arxiv.org/abs/2407.05407).\n"
        "## References\n"
        "[Paper](https://arxiv.org/abs/2401.00001)\n"
    )
    assert extract_report_link(md_excluded) is None
    assert extract_report_link(
        "[Technical Report](https://blog.example.org/post)",
        own_url="https://blog.example.org/post/",
    ) is None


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

    # Verify stages.analyze forwards BOTH pdf_part AND model card text to llm.structured.
    seen_contents: list = []
    ok = Analysis(
        summary=Summary(
            tldr="t", problem="p", method="m", setup="s", results=["r"],
            limitations="l", takeaways="k", strengths=["st"], weaknesses=["wk"], context="c",
        ),
        scores=ScoreCard(**{c: Criterion(score=4, reason="ok")
                            for c in ("novelty", "credibility", "technical", "impact", "evidence")}),
    )

    class _CaptureLLM:
        def structured(self, model, system, contents, schema, *, thinking_level=None):
            seen_contents.append(contents)
            return ok

    analyzed = analyze(_CaptureLLM(), load_config(Path("config.yaml")), client, [item])
    assert len(analyzed) == 1
    assert analyzed[0].fulltext is True and analyzed[0].fulltext_source == "model card + PDF"
    assert len(seen_contents) == 1 and len(seen_contents[0]) == 2
    assert seen_contents[0][0].inline_data.mime_type == "application/pdf"
    assert seen_contents[0][0].inline_data.data == pdf_bytes
    assert "Neural TTS" in seen_contents[0][1]


def test_fetch_fulltext_repo_html_report_and_graceful_fallback():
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

    # When linked report 404s or errors, gracefully fall back to base README.
    def handler_err(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/org/mytts/readme":
            return httpx.Response(200, text=readme_md)
        raise httpx.ConnectError("unreachable", request=request)

    ft_fallback = fetch_fulltext(httpx.Client(transport=httpx.MockTransport(handler_err)), item)
    assert ft_fallback is not None
    assert ft_fallback.label == "README"
    assert ft_fallback.text == readme_md

    # GitHub release item bundles release notes + full README + linked PDF.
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


def test_fetch_fulltext_pwc_non_arxiv_paper_falls_back_to_report_url_then_github_readme():
    # Case 1: PwC paper has external url_abs -> report_url HTML extracted.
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

    # Case 2: No PDF and blog 404s -> falls back to GitHub README via code_url.
    def handler_readme(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/naklecha/caramel-2/readme":
            return httpx.Response(200, text="# Caramel-2\nFull README with architecture details and benchmarks.")
        return httpx.Response(404)

    ft2 = fetch_fulltext(httpx.Client(transport=httpx.MockTransport(handler_readme)), item)
    assert ft2 is not None and ft2.label == "README" and "Full README" in (ft2.text or "")


# ---------------------------------------------------------------- D. Cross-kind dedupe & render

def test_dedupe_merges_model_repo_and_arxiv_paper_regardless_of_order():
    for order in (
        ("model", "repo", "paper"),
        ("repo", "paper", "model"),
        ("paper", "model", "repo"),
    ):
        parts = {
            "model": Item(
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


def test_dedupe_merges_pwc_and_model_by_unique_code_url_but_guards_shared_monorepos():
    pwc = Item(
        id="pwc:136860",
        kind="paper",
        title="Caramel-2",
        url="https://paperswithcode.co/paper/136860",
        sources=["Papers with Code"],
        code_url="https://github.com/naklecha/caramel-2",
        signals={"github_stars": 150},
    )
    model = Item(
        id="hf-model:naklecha/caramel-2",
        kind="model",
        title="naklecha/caramel-2",
        url="https://huggingface.co/naklecha/caramel-2",
        sources=["HF Models"],
        code_url="https://github.com/naklecha/caramel-2",
        signals={"hf_likes": 95},
    )
    [merged] = dedupe([model, pwc])
    assert merged.id == "pwc:136860"
    assert merged.kind == "paper"
    assert merged.model_url == "https://huggingface.co/naklecha/caramel-2"
    assert merged.signals["hf_likes"] == 95 and merged.signals["github_stars"] == 150

    # Shared monorepo guard: two papers referencing huggingface/transformers must NOT swallow a repo/model.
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
            total_rows += 1
    assert total_rows >= 400
