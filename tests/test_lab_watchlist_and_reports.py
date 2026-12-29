from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from weekly_paper_digest import pipeline, stages
from weekly_paper_digest.config import load_config
from weekly_paper_digest.fulltext import (
    FullText,
    _html_text,
    extract_report_link,
    fetch_fulltext,
)
from weekly_paper_digest.http import is_safe_public_url, parse_http_url, safe_stream_get
from weekly_paper_digest.models import Item
from weekly_paper_digest.ranking import _owner_repo, dedupe
from weekly_paper_digest.render import render
from weekly_paper_digest.site.analytics import has_code_or_weights, markdown_brief
from weekly_paper_digest.site.build import Site
from weekly_paper_digest.sources import PartialFailure, SourceContext, github, hf, paperswithcode
from weekly_paper_digest.state import State
from weekly_paper_digest.store import save_run

UTC = timezone.utc
NOW = datetime(2026, 12, 21, 1, 0, tzinfo=UTC)
SINCE = NOW - timedelta(days=10)


def _item(id_: str, title: str = "T", kind: str = "paper", **kw) -> Item:
    return Item(
        id=id_,
        kind=kind,
        title=title,
        url=kw.pop("url", f"https://example.org/{id_}"),
        sources=kw.pop("sources", ["Test"]),
        **kw,
    )


def _ctx(tmp_path: Path, handler, cfg=None, state: State | None = None, week: str = "2026-W52") -> SourceContext:
    return SourceContext(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        cfg=cfg or load_config(Path("config.yaml")),
        since=SINCE,
        now=NOW,
        week=week,
        state=state or State(path=tmp_path / "seen.json"),
    )


# ------------------------------------------------------------------ Performance & Non-backtracking


def test_extract_report_link_linear_time_on_large_and_adversarial_inputs():
    badge_row = "| [![Arch Details](https://img.shields.io/badge/a-b-blue)](moss_tts_delay/README.md) | note |\n"
    large_md = (
        "# MOSS-TTS\n\n"
        "See https://arxiv.org/abs/2603.18090 for details.\n\n"
        "## Overview\n\n"
        "| Col1 | Col2 |\n|---|---|\n"
        + badge_row * 650
    )
    assert len(large_md) >= 60_000

    unterminated = "[paper](https://" + ("a" * 5000)
    curly_attrs = "Check [paper](https://example.org/r.pdf {target=_blank}) and (url {target=_blank})"

    t0 = time.perf_counter()
    got_large = extract_report_link(large_md, own_title="OpenMOSS/MOSS-TTS")
    got_unterm = extract_report_link(unterminated)
    got_curly = extract_report_link(curly_attrs)
    elapsed = time.perf_counter() - t0

    assert elapsed < 0.2, f"extract_report_link took {elapsed:.3f}s (expected < 0.2s)"
    assert got_large == "https://arxiv.org/abs/2603.18090"
    assert got_unterm is None
    assert got_curly is None


# ------------------------------------------------------------------ S1 precision & recall


@pytest.mark.parametrize(
    "md,own_title",
    [
        ("Built on top of Matcha-TTS (https://arxiv.org/abs/2309.03199).", "org/MyTTS"),
        ("Our model follows the design of this [paper](https://arxiv.org/abs/2309.03199).", "org/MyTTS"),
        ("# Demo\n\n## 7. References\n\n- [paper](https://arxiv.org/abs/2309.03199)\n", "org/MyTTS"),
        ("# Demo\n\n## 🙏 Acknowledgements\n\nThanks to [paper](https://arxiv.org/abs/2309.03199).\n", "org/MyTTS"),
        ("# Demo\n\n## Special Thanks\n\nSee [Technical Report](https://arxiv.org/abs/2309.03199).\n", "org/MyTTS"),
        ("# Demo\n\n**Acknowledgements**\n\n[paper](https://arxiv.org/abs/2309.03199)\n", "org/MyTTS"),
        (
            "# Demo\n\n| Model | Link |\n|---|---|\n| F5-TTS | [paper](https://arxiv.org/abs/2410.06885) |\n",
            "org/MyTTS",
        ),
        (
            "# Demo\n\n## Results\n\n| Model | Link |\n|---|---|\n| F5-TTS | [paper](https://arxiv.org/abs/2410.06885) |\n",
            "org/MyTTS",
        ),
        ("We use the codec from the [Mimi paper](https://arxiv.org/abs/2410.00001).", "kyutai/moshi"),
        ("Read our [blog](https://example.com/blog/).", "org/MyTTS"),
        ("```markdown\n[Technical Report](https://arxiv.org/abs/2601.00001)\n```", "org/MyTTS"),
        ("[Technical Report](http://[abc/x.pdf)", "org/MyTTS"),
        ("[Technical Report](https://host:abc/r.pdf)", "org/MyTTS"),
        ("Links: https://arxiv.org/abs/2601.00001 and https://arxiv.org/abs/2601.00002", "org/MyTTS"),
    ],
)
def test_extract_report_link_rejects_false_positives(md: str, own_title: str):
    assert extract_report_link(md, own_title=own_title) is None


@pytest.mark.parametrize(
    "md,own_title,expected",
    [
        (
            "[![arXiv](https://img.shields.io/badge/arXiv-2603.18090-b31b1b.svg)](https://arxiv.org/abs/2603.18090)",
            "OpenMOSS/MOSS-TTS",
            "https://arxiv.org/abs/2603.18090",
        ),
        (
            "See our [Technical Report](https://arxiv.org/pdf/2603.18090v2.pdf).",
            "OpenMOSS/MOSS-TTS",
            "https://arxiv.org/abs/2603.18090",
        ),
        (
            "Details in [Our paper](https://arxiv.org/abs/2603.18090).",
            "org/MyTTS",
            "https://arxiv.org/abs/2603.18090",
        ),
        (
            "[Read the paper](https://example.org/files/Foo_(bar).pdf)",
            "org/Foo",
            "https://example.org/files/Foo_(bar).pdf",
        ),
        (
            "[CosyVoice Paper](https://arxiv.org/abs/2407.05407)",
            "FunAudioLLM/CosyVoice",
            "https://arxiv.org/abs/2407.05407",
        ),
        (
            "# MyTTS\n\nOfficial weights for https://arxiv.org/abs/2603.18090.\n\n## Install\n",
            "org/MyTTS",
            "https://arxiv.org/abs/2603.18090",
        ),
        (
            "# CSM\n\nRead our [blog post](https://www.sesame.com/research/crossing_the_uncanny_valley_of_voice).",
            "SesameAILabs/csm",
            "https://www.sesame.com/research/crossing_the_uncanny_valley_of_voice",
        ),
        (
            "# CSM\n\n[Conversational Speech Generation](https://www.sesame.com/research/crossing_the_uncanny_valley_of_voice)",
            "SesameAILabs/csm",
            "https://www.sesame.com/research/crossing_the_uncanny_valley_of_voice",
        ),
        (
            "| [Paper](https://arxiv.org/abs/2603.18090) | [Demo](https://example.org/demo) |\n|---|---|\n",
            "org/MyTTS",
            "https://arxiv.org/abs/2603.18090",
        ),
    ],
)
def test_extract_report_link_accepts_true_reports(md: str, own_title: str, expected: str):
    assert extract_report_link(md, own_title=own_title) == expected


# ------------------------------------------------------------------ URL safety, SSRF, streaming, GBK HTML


def test_parse_http_url_and_ssrf_guards():
    assert parse_http_url("http://[abc/x.pdf") is None
    assert parse_http_url("https://host:abc/r.pdf") is None
    assert parse_http_url("ftp://example.org/paper.pdf") is None
    assert parse_http_url("https://example.org/a b.pdf") is None
    assert parse_http_url("https://arxiv.org/abs/2603.18090") == "https://arxiv.org/abs/2603.18090"

    for bad in (
        "http://localhost/secret",
        "http://service.internal/x",
        "http://127.0.0.1/x",
        "http://127.1/x",
        "http://0x7f000001/x",
        "http://2130706433/x",
        "http://10.0.0.1/x",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/x",
        "http://[::1]/x",
        "http://127.0.0.1.nip.io/x",
    ):
        assert not is_safe_public_url(bad, resolve_dns=False), bad
    assert is_safe_public_url("https://example.org/report.pdf", resolve_dns=False)


def test_safe_stream_get_blocks_private_redirect_size_limit_and_bad_pdf():
    hit_private = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal hit_private
        if request.url.host == "127.0.0.1":
            hit_private = True
            return httpx.Response(200, content=b"secret")
        if request.url.path == "/redir":
            return httpx.Response(302, headers={"Location": "http://127.0.0.1/secret"})
        if request.url.path == "/big":
            return httpx.Response(200, content=b"%PDF-" + (b"x" * 200))
        if request.url.path == "/notpdf":
            return httpx.Response(200, content=b"<html>not a pdf</html>")
        return httpx.Response(200, content=b"%PDF-1.7 valid")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert safe_stream_get(client, "https://example.org/redir", max_bytes=1024) is None
    assert not hit_private
    assert safe_stream_get(client, "https://example.org/big", max_bytes=100, require_pdf_magic=True) is None
    assert safe_stream_get(client, "https://example.org/notpdf", max_bytes=1024, require_pdf_magic=True) is None
    got = safe_stream_get(client, "https://example.org/ok.pdf", max_bytes=1024, require_pdf_magic=True)
    assert got is not None and got[0].startswith(b"%PDF-")


def test_html_text_handles_gbk_without_replacement_characters():
    gbk_html = (
        "<html><head><meta charset='gbk'><title>中文语音合成报告</title></head>"
        "<body><article><h1>中文语音合成技术报告</h1>"
        + "<p>本文提出一种低延迟端到端语音合成架构，在自然度与流式首包延迟方面显著提升。</p>" * 25
        + "</article></body></html>"
    ).encode("gbk")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=gbk_html, headers={"Content-Type": "text/html"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    text = _html_text(client, "https://example.org/gbk-report.html")
    assert text is not None
    assert "语音合成" in text
    assert "\ufffd" not in text


def test_fetch_fulltext_fallbacks_and_unofficial_pwc_guard_and_analyze_bundling(monkeypatch):
    long_article = (
        "<html><body><article><h1>Speech Paper</h1>"
        + "".join(
            f"<p>Section {n}: Detailed speech synthesis architecture, training recipe, evaluation benchmarks, and ablation results for component {n}.</p>"
            for n in range(1, 20)
        )
        + "</article></body></html>"
    ).encode("utf-8")
    readme_hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://example.org/report.pdf" or url == "https://arxiv.org/pdf/2603.18090":
            return httpx.Response(200, content=b"%PDF-1.7 report bytes")
        if url == "https://example.org/paper.html":
            return httpx.Response(200, content=long_article)
        if url == "https://api.github.com/repos/org/official/readme":
            readme_hits.append(url)
            return httpx.Response(200, text="# Official README\n" + "details " * 80)
        if url == "https://api.github.com/repos/thirdparty/unofficial/readme":
            readme_hits.append(url)
            return httpx.Response(200, text="# Unofficial README\n" + "details " * 80)
        if url == "https://huggingface.co/org/MyTTS/raw/main/README.md":
            return httpx.Response(200, text="# Model Card\nMyTTS weights and usage.")
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))

    # Non-PDF paper falls back to report_url HTML
    p_html = _item("pwc:1", url="https://paperswithcode.co/paper/1", report_url="https://example.org/paper.html")
    ft_html = fetch_fulltext(client, p_html)
    assert ft_html is not None and ft_html.text and "speech synthesis" in ft_html.text

    # Unofficial PwC code_url is NEVER used as fulltext for a paper
    p_unofficial = _item(
        "pwc:2",
        url="https://example.org/missing",
        code_url="https://github.com/thirdparty/unofficial",
        signals={"pwc_code": True},
    )
    assert fetch_fulltext(client, p_unofficial) is None
    assert "https://api.github.com/repos/thirdparty/unofficial/readme" not in readme_hits

    # Official code_url IS used as README fallback when no PDF/HTML
    p_official = _item(
        "pwc:3",
        url="https://example.org/missing",
        code_url="https://github.com/org/official",
        signals={"pwc_official_code": True},
    )
    ft_readme = fetch_fulltext(client, p_official)
    assert ft_readme is not None and ft_readme.label == "GitHub README"

    # Model with linked PDF report bundles BOTH pdf and model card text into stages.analyze
    m = _item(
        "hf-model:org/MyTTS",
        kind="model",
        title="org/MyTTS",
        report_url="https://arxiv.org/abs/2603.18090",
    )
    ft_model = fetch_fulltext(client, m)
    assert ft_model == FullText(
        "model card + PDF",
        pdf=b"%PDF-1.7 report bytes",
        text="# Model Card\nMyTTS weights and usage.",
    )

    captured_contents: list[list] = []

    class FakeLLM:
        def structured(self, model, system, contents, schema, *, thinking_level=None):
            captured_contents.append(contents)
            crit = stages.Criterion(score=4, reason="solid")
            return stages.Analysis(
                summary=stages.Summary(
                    tldr="t", problem="p", method="m", setup="s",
                    results=["r1"], limitations="l", takeaways="tk",
                    strengths=["st"], weaknesses=["w"], context="c",
                ),
                scores=stages.ScoreCard(novelty=crit, credibility=crit, technical=crit, impact=crit, evidence=crit),
            )

    cfg = load_config(Path("config.yaml"))
    bad_item = _item("arxiv:bad", title="Bad")

    orig_fetch = stages.fetch_fulltext

    def flaky_fetch(c, it):
        if it.id == "arxiv:bad":
            raise ValueError("unexpected parser crash")
        return orig_fetch(c, it)

    monkeypatch.setattr(stages, "fetch_fulltext", flaky_fetch)
    analyzed = stages.analyze(FakeLLM(), cfg, client, [m, bad_item])
    assert [i.id for i in analyzed] == ["hf-model:org/MyTTS", "arxiv:bad"]
    model_contents = next(c for c in captured_contents if any(isinstance(p, str) and "org/MyTTS" in p for p in c))
    assert len(model_contents) == 2
    assert "Model Card" in model_contents[1]


# ------------------------------------------------------------------ state.py integrity


def test_state_save_preserves_isca_volumes_and_sorts_seen_keys(tmp_path: Path):
    seen_path = tmp_path / "seen.json"
    st = State(path=seen_path, seen={"z": "2026-W51", "a": "2026-W50"}, isca_volumes={"interspeech_2026": "2026-W52"})
    st.save("2026-W52")
    raw = json.loads(seen_path.read_text(encoding="utf-8"))
    assert raw["isca_volumes"] == {"interspeech_2026": "2026-W52"}
    assert list(raw["seen"].keys()) == ["a", "z"]


# ------------------------------------------------------------------ B1 + S2 cross-week, same-week, sibling models


def test_cross_week_seen_and_pre_dedupe_filtering(tmp_path: Path, monkeypatch):
    cfg = load_config(Path("config.yaml"))
    cfg.sources = {"arxiv": {"enabled": True}, "hf_models": {"enabled": True}, "github": {"enabled": True}}

    # Week 51: paper + model merged and published
    st = State(path=tmp_path / "seen.json")
    paper = _item("arxiv:2612.00001", title="VoiceGen TTS", published=NOW)
    model = _item(
        "hf-model:org/VoiceGen",
        kind="model",
        title="org/VoiceGen",
        url="https://huggingface.co/org/VoiceGen",
        report_url="https://arxiv.org/abs/2612.00001",
        published=NOW,
    )
    [merged] = dedupe([paper, model])
    assert merged.id == "arxiv:2612.00001"
    assert "hf-model:org/VoiceGen" in merged.merged_ids
    st.mark_published([merged], "2026-W51")

    # Week 52: model alone is skipped by is_seen
    assert st.is_seen(model, "2026-W52")
    # Same-week rerun of W51 reproduces it
    assert not st.is_seen(model, "2026-W51")

    # Scenario 2: model published ALONE in W51 -> in W52 new arxiv paper + re-crawled model + gh-release arrive:
    # pre-dedupe is_seen drops old model so new paper AND new gh-release are KEPT and NOT suppressed!
    st2 = State(path=tmp_path / "seen2.json")
    solo_model = _item(
        "hf-model:org/Foo",
        kind="model",
        title="org/Foo",
        url="https://huggingface.co/org/Foo",
        report_url="https://arxiv.org/abs/2612.00002",
        published=NOW - timedelta(days=7),
    )
    st2.mark_published([solo_model], "2026-W51")
    new_paper = _item(
        "arxiv:2612.00002",
        title="Foo: Expressive Conversational TTS",
        abstract="Neural TTS speech synthesis",
        published=NOW,
    )
    new_release = _item(
        "gh-release:org/foo@v2.0",
        kind="repo",
        title="org/foo v2.0",
        url="https://github.com/org/foo/releases/tag/v2.0",
        code_url="https://github.com/org/foo",
        published=NOW,
    )
    monkeypatch.setattr(
        pipeline,
        "registry",
        lambda: {
            "arxiv": lambda ctx: [new_paper],
            "hf_models": lambda ctx: [solo_model],
            "github": lambda ctx: [new_release],
        },
    )
    ctx = SourceContext(client=httpx.Client(), cfg=cfg, since=SINCE, now=NOW, week="2026-W52", state=st2)
    items, _, _ = pipeline.crawl(ctx, "2026-W52")
    assert {i.id for i in items} == {"arxiv:2612.00002", "gh-release:org/foo@v2.0"}


def test_a_gh_release_and_an_hf_model_stay_separate():
    assert _owner_repo(_item("gh-release:owner/repo@release/v2.0", kind="repo")) == ("owner", "repo")
    m = _item(
        "hf-model:org/Foo",
        kind="model",
        title="org/Foo",
        url="https://huggingface.co/org/Foo",
        code_url="https://github.com/org/foo",
        signals={"hf_likes": 120},
    )
    rel = _item(
        "gh-release:org/foo@v2.0",
        kind="repo",
        title="org/foo v2.0",
        url="https://github.com/org/foo/releases/tag/v2.0",
        code_url="https://github.com/org/foo",
        signals={"github_stars": 500},
    )
    model, release = dedupe([m, rel])
    assert model.signals == {"hf_likes": 120} and release.signals == {"github_stars": 500}
    assert not model.merged_ids and not release.merged_ids


def test_cross_kind_dedupe_guards_and_sibling_extra_model_urls():
    # OpenReview query params must NOT collide
    p_a = _item("pwc:a", title="Paper A", url="https://openreview.net/forum?id=AAA")
    p_b = _item("pwc:b", title="Paper B", url="https://openreview.net/forum?id=BBB")
    m_b = _item(
        "hf-model:org/B",
        kind="model",
        title="org/B",
        url="https://huggingface.co/org/B",
        report_url="https://openreview.net/forum?id=BBB&utm_source=readme",
    )
    out = dedupe([p_a, p_b, m_b])
    assert [i.id for i in out] == ["pwc:a", "pwc:b"]
    assert p_a.model_url is None and p_b.model_url == "https://huggingface.co/org/B"

    # Unofficial PwC code_url must NOT merge with repo
    p_unoff = _item("arxiv:1", title="P1", code_url="https://github.com/x/y", signals={"pwc_code": True}, published=NOW)
    repo_y = _item("gh:x/y", kind="repo", title="x/y", url="https://github.com/x/y", code_url="https://github.com/x/y", published=NOW)
    assert len(dedupe([p_unoff, repo_y])) == 2

    # Paper and repo > 45 days apart must NOT merge via code_url
    p_old = _item("arxiv:old", title="Old", code_url="https://github.com/x/z", published=NOW - timedelta(days=90))
    repo_z = _item("gh:x/z", kind="repo", title="x/z", url="https://github.com/x/z", code_url="https://github.com/x/z", published=NOW)
    assert len(dedupe([p_old, repo_z])) == 2

    # Two papers claiming same code_url must NOT merge with repo via code_url
    p1 = _item("arxiv:c1", title="C1", code_url="https://github.com/x/shared", published=NOW)
    p2 = _item("arxiv:c2", title="C2", code_url="https://github.com/x/shared", published=NOW)
    repo_s = _item("gh:x/shared", kind="repo", title="x/shared", url="https://github.com/x/shared", code_url="https://github.com/x/shared", published=NOW)
    assert len(dedupe([p1, p2, repo_s])) == 3

    # Sibling models (7B + 32B) merged into one paper keep BOTH URLs and prefer higher hf_likes
    p_sib = _item("arxiv:2612.11111", title="MegaTTS", published=NOW)
    m_7b = _item(
        "hf-model:org/MegaTTS-7B",
        kind="model",
        title="org/MegaTTS-7B",
        url="https://huggingface.co/org/MegaTTS-7B",
        report_url="https://arxiv.org/abs/2612.11111",
        signals={"hf_likes": 50},
    )
    m_32b = _item(
        "hf-model:org/MegaTTS-32B",
        kind="model",
        title="org/MegaTTS-32B",
        url="https://huggingface.co/org/MegaTTS-32B",
        report_url="https://arxiv.org/pdf/2612.11111v1.pdf",
        signals={"hf_likes": 500},
    )
    [merged_sib] = dedupe([p_sib, m_7b, m_32b])
    assert merged_sib.model_url == "https://huggingface.co/org/MegaTTS-32B"
    assert merged_sib.extra_model_urls == ["https://huggingface.co/org/MegaTTS-7B"]
    assert merged_sib.signals["hf_likes"] == 500
    assert set(merged_sib.merged_ids) == {"hf-model:org/MegaTTS-7B", "hf-model:org/MegaTTS-32B"}


# ------------------------------------------------------------------ GitHub, HF, PwC sources


def test_github_watched_orgs_emits_all_in_window_releases_isolates_malformed_and_skips_seen_readmes(tmp_path: Path):
    cfg = load_config(Path("config.yaml"))
    cfg.sources["github"] = {
        "enabled": True,
        "topics": ["tts"],
        "min_stars": 50,
        "created_within_days": 30,
        "watched_orgs": ["LabA"],
        "watched_per_org": 15,
    }
    st = State(path=tmp_path / "seen.json")
    st.seen["gh:seenorg/oldtopicrepo"] = "2026-W50"
    readme_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/search/repositories":
            return httpx.Response(200, json={"items": [
                {
                    "full_name": "SeenOrg/OldTopicRepo",
                    "html_url": "https://github.com/SeenOrg/OldTopicRepo",
                    "owner": {"login": "SeenOrg"},
                    "created_at": "2026-12-15T00:00:00Z",
                    "stargazers_count": 200,
                    "forks_count": 10,
                    "topics": ["tts"],
                    "description": "already seen",
                }
            ]})
        if path == "/users/LabA/repos":
            return httpx.Response(200, json=[
                {"description": "malformed row without full_name"},
                {
                    "full_name": "LabA/VoiceEngine",
                    "html_url": "https://github.com/LabA/VoiceEngine",
                    "owner": {"login": "LabA"},
                    "created_at": "2025-01-01T00:00:00Z",
                    "pushed_at": "2026-12-19T00:00:00Z",
                    "stargazers_count": 1200,
                    "forks_count": 100,
                    "topics": ["tts"],
                    "description": "Speech synthesis engine",
                },
            ])
        if path == "/repos/LabA/VoiceEngine/releases":
            return httpx.Response(200, json=[
                {
                    "tag_name": "v2.0.1",
                    "name": "v2.0.1 bugfix",
                    "html_url": "https://github.com/LabA/VoiceEngine/releases/tag/v2.0.1",
                    "published_at": "2026-12-20T00:00:00Z",
                    "draft": False,
                    "body": "Bugfix changelog: " + ("fixed edge case in tokenizer; " * 20),
                },
                {
                    "tag_name": "v2.0",
                    "name": "VoiceEngine 2.0",
                    "html_url": "https://github.com/LabA/VoiceEngine/releases/tag/v2.0",
                    "published_at": "2026-12-18T00:00:00Z",
                    "draft": False,
                    "body": "New 7B TTS weights. [Technical Report](https://arxiv.org/abs/2612.99999)",
                },
                {
                    "tag_name": "v1.0",
                    "name": "Old release",
                    "html_url": "https://github.com/LabA/VoiceEngine/releases/tag/v1.0",
                    "published_at": "2026-10-01T00:00:00Z",
                    "draft": False,
                    "body": "Out of window",
                },
            ])
        if path.endswith("/readme"):
            readme_calls.append(path)
            return httpx.Response(200, text="# VoiceEngine\nStreaming TTS.")
        return httpx.Response(404)

    with pytest.raises(PartialFailure) as caught:
        github.fetch(_ctx(tmp_path, handler, cfg=cfg, state=st))

    ids = [i.id for i in caught.value.items]
    assert "gh-release:laba/voiceengine@v2.0" in ids
    assert "gh-release:laba/voiceengine@v2.0.1" in ids
    assert "gh-release:laba/voiceengine@v1.0" not in ids
    v2 = next(i for i in caught.value.items if i.id == "gh-release:laba/voiceengine@v2.0")
    assert v2.report_url == "https://arxiv.org/abs/2612.99999"
    assert readme_calls == ["/repos/LabA/VoiceEngine/readme"]


def test_github_new_repo_folds_release_and_rate_limit_stops_early(tmp_path: Path):
    cfg = load_config(Path("config.yaml"))
    cfg.sources["github"] = {
        "enabled": True,
        "topics": [],
        "min_stars": 50,
        "created_within_days": 30,
        "watched_orgs": ["LabNew", "LabRateLimited", "LabSkipped"],
        "watched_per_org": 15,
    }
    requested_orgs: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/users/"):
            org = path.split("/")[2]
            requested_orgs.append(org)
            if org == "LabRateLimited":
                return httpx.Response(403, headers={"X-RateLimit-Remaining": "0"})
            if org == "LabNew":
                return httpx.Response(200, json=[{
                    "full_name": "LabNew/NewTTS",
                    "html_url": "https://github.com/LabNew/NewTTS",
                    "owner": {"login": "LabNew"},
                    "created_at": "2026-12-16T00:00:00Z",
                    "pushed_at": "2026-12-19T00:00:00Z",
                    "stargazers_count": 30,
                    "forks_count": 2,
                    "topics": [],
                    "description": "Zero-shot streaming TTS",
                }])
        if path == "/repos/LabNew/NewTTS/readme":
            return httpx.Response(200, text="# NewTTS\nReal-time neural TTS.")
        if path == "/repos/LabNew/NewTTS/releases":
            return httpx.Response(200, json=[{
                "tag_name": "v0.1",
                "name": "Initial",
                "html_url": "https://github.com/LabNew/NewTTS/releases/tag/v0.1",
                "published_at": "2026-12-18T00:00:00Z",
                "draft": False,
                "body": "See [Technical Report](https://arxiv.org/abs/2612.88888).",
            }])
        return httpx.Response(404)

    with pytest.raises(PartialFailure) as caught:
        github.fetch(_ctx(tmp_path, handler, cfg=cfg))
    assert [i.id for i in caught.value.items] == ["gh:labnew/newtts"]
    assert caught.value.items[0].report_url == "https://arxiv.org/abs/2612.88888"
    assert caught.value.items[0].signals.get("release_tag") == "v0.1"
    assert "LabSkipped" not in requested_orgs


def test_hf_watched_orgs_and_own_repo_link_and_pwc_report_url(tmp_path: Path):
    assert hf.own_repo_link("OpenMOSS-Team/MOSS-TTS-7B", "Code: https://github.com/OpenMOSS/MOSS-TTS") == "https://github.com/OpenMOSS/MOSS-TTS"
    assert hf.own_repo_link("kyutai/mimi-1b", "Code: https://github.com/kyutai-labs/moshi") == "https://github.com/kyutai-labs/moshi"

    cfg = load_config(Path("config.yaml"))
    cfg.sources["hf_models"] = {
        "enabled": True,
        "pipeline_tags": ["text-to-speech"],
        "per_tag": 5,
        "min_likes": 20,
        "created_within_days": 30,
        "watched_orgs": ["GoodLab", "BadLab"],
        "watched_per_org": 10,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/models":
            if request.url.params.get("author") == "BadLab":
                return httpx.Response(500)
            if request.url.params.get("author") == "GoodLab":
                return httpx.Response(200, json=[
                    {"id": "GoodLab/Voice-7B", "createdAt": "2026-12-18T00:00:00Z", "likes": 3, "pipeline_tag": ""},
                    {"id": "GoodLab/VisionOnly", "createdAt": "2026-12-17T00:00:00Z", "likes": 100, "pipeline_tag": "image-classification"},
                    {"id": "GoodLab/OldVoice", "createdAt": "2026-01-01T00:00:00Z", "likes": 999, "pipeline_tag": "text-to-speech"},
                ])
            return httpx.Response(200, json=[])
        if request.url.path == "/GoodLab/Voice-7B/raw/main/README.md":
            return httpx.Response(200, text="Expressive TTS model. [Technical Report](https://arxiv.org/abs/2612.55555)")
        if request.url.path == "/GoodLab/VisionOnly/raw/main/README.md":
            return httpx.Response(200, text="Pure image classifier for cats and dogs.")
        return httpx.Response(404)

    with pytest.raises(PartialFailure) as caught:
        hf.fetch_models(_ctx(tmp_path, handler, cfg=cfg))
    assert [i.id for i in caught.value.items] == ["hf-model:GoodLab/Voice-7B"]
    assert caught.value.items[0].report_url == "https://arxiv.org/abs/2612.55555"

    # PwC non-arXiv paper preserves url_abs as report_url and keeps unofficial code_url
    pwc_item = paperswithcode._item({
        "id": "custom-1",
        "arxiv_id": None,
        "title": "Non-arXiv Speech Paper",
        "published": "2026-12-18T00:00:00Z",
        "url_abs": "https://openreview.net/forum?id=XYZ123",
        "repositories": [{"url": "https://github.com/someone/unofficial", "is_official": False, "num_stars": 12}],
    })
    assert pwc_item.report_url == "https://openreview.net/forum?id=XYZ123"
    assert pwc_item.code_url == "https://github.com/someone/unofficial"
    assert pwc_item.signals.get("pwc_code") is True


# ------------------------------------------------------------------ Rendering & Site links


def test_render_and_site_display_report_and_multiple_model_links(tmp_path: Path):
    cfg = load_config(Path("config.yaml"))
    item = _item(
        "arxiv:2612.77777",
        title="Multi-Model TTS",
        url="https://arxiv.org/abs/2612.77777",
        pdf_url="https://arxiv.org/pdf/2612.77777",
        report_url="https://lab.example.org/research/multi-model-tts",
        code_url="https://github.com/org/multi-model-tts",
        model_url="https://huggingface.co/org/Multi-32B",
        extra_model_urls=["https://huggingface.co/org/Multi-7B"],
        topic="TTS",
        scores={c: 4 for c in ("novelty", "credibility", "technical", "impact", "evidence")},
        reasons={c: "good" for c in ("novelty", "credibility", "technical", "impact", "evidence")},
        total=75.0,
        fulltext=True,
        fulltext_source="PDF",
        summary={
            "tldr": "t", "problem": "p", "method": "m", "setup": "s",
            "results": ["r"], "limitations": "l", "takeaways": "tk",
            "strengths": ["st"], "weaknesses": ["w"], "context": "c",
        },
    )

    md = render(cfg, "2026-W52", SINCE, NOW, [item], {}, [])
    assert "[Report](https://lab.example.org/research/multi-model-tts)" in md
    assert "[Model](https://huggingface.co/org/Multi-32B)" in md
    assert "[Model 2](https://huggingface.co/org/Multi-7B)" in md

    row = item.to_json()
    assert has_code_or_weights({"kind": "paper", "model_url": row["model_url"]})
    row["slug"] = "arxiv-2612-77777"
    row["week"] = "2026-W52"
    brief = markdown_brief(row, lambda s: s)
    assert "[Report](https://lab.example.org/research/multi-model-tts)" in brief
    assert "[Model](https://huggingface.co/org/Multi-32B)" in brief
    assert "[Model 2](https://huggingface.co/org/Multi-7B)" in brief

    save_run(tmp_path / "data" / "2026-W52.json", cfg, "2026-W52", SINCE, NOW, [item], [item], {}, [])
    (tmp_path / "state").mkdir(exist_ok=True)
    out = tmp_path / "site"
    Site(cfg, tmp_path, out).build()
    item_pages = list((out / "items").glob("*.html"))
    assert len(item_pages) == 1
    html_page = item_pages[0].read_text(encoding="utf-8")
    assert "https://lab.example.org/research/multi-model-tts" in html_page
    assert "https://huggingface.co/org/Multi-32B" in html_page
    assert "https://huggingface.co/org/Multi-7B" in html_page
    assert "Model 2" in html_page
    cmp_data = json.loads((out / "assets" / "compare-index.json").read_text(encoding="utf-8"))
    assert cmp_data[0]["model_url"] == "https://huggingface.co/org/Multi-32B"
    assert cmp_data[0]["extra_model_urls"] == ["https://huggingface.co/org/Multi-7B"]


# ------------------------------------------------------------------ Round-1 Review Regressions (B1, S1-S4, Nits)


def test_b1_idna_unicode_hosts_and_underscores_and_dedupe_safety():
    for bad in (
        "https://💩.la/",
        "https://☃.net/x",
        "http://xn--a.com/x",
        "https://ａbc.com",
    ):
        assert parse_http_url(bad) is None, bad
        assert extract_report_link(f"[Technical Report]({bad})") is None, bad

    assert parse_http_url("https://my_org.github.io/project/") == "https://my_org.github.io/project/"
    assert (
        extract_report_link("[Project Page](https://my_org.github.io/project/)")
        == "https://my_org.github.io/project/"
    )

    p = _item("arxiv:2612.12345", title="Speech Paper")
    m = _item(
        "hf-model:org/BadUrl",
        kind="model",
        title="org/BadUrl",
        url="https://huggingface.co/org/BadUrl",
        report_url="https://xn--a.com/x.pdf",
    )
    out = dedupe([p, m])
    assert len(out) == 2


def test_b1_hf_per_item_isolation_in_watched_org_and_trending(tmp_path: Path):
    cfg = load_config(Path("config.yaml"))
    cfg.sources["hf_models"] = {
        "enabled": True,
        "pipeline_tags": ["text-to-speech"],
        "per_tag": 5,
        "min_likes": 10,
        "created_within_days": 30,
        "watched_orgs": ["MixedLab"],
        "watched_per_org": 10,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/models":
            if request.url.params.get("author") == "MixedLab":
                return httpx.Response(200, json=[
                    {"createdAt": "2026-12-19T00:00:00Z"},  # malformed: missing "id"
                    {"id": "MixedLab/GoodTTS", "createdAt": "2026-12-18T00:00:00Z", "likes": 5, "pipeline_tag": "text-to-speech"},
                ])
            return httpx.Response(200, json=[
                {"createdAt": "2026-12-19T00:00:00Z", "likes": 50},  # malformed: missing "id"
                {"id": "TrendLab/TrendTTS", "createdAt": "2026-12-18T00:00:00Z", "likes": 50, "pipeline_tag": "text-to-speech"},
            ])
        if request.url.path.endswith("/README.md"):
            return httpx.Response(200, text="Neural TTS model.")
        return httpx.Response(404)

    with pytest.raises(PartialFailure) as caught:
        hf.fetch_models(_ctx(tmp_path, handler, cfg=cfg))
    assert {i.id for i in caught.value.items} == {"hf-model:TrendLab/TrendTTS", "hf-model:MixedLab/GoodTTS"}


def test_s1_folded_release_merged_ids_prevent_week2_reemission(tmp_path: Path):
    cfg = load_config(Path("config.yaml"))
    cfg.sources["github"] = {
        "enabled": True,
        "topics": [],
        "min_stars": 50,
        "created_within_days": 30,
        "watched_orgs": ["LabS1"],
        "watched_per_org": 15,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/users/LabS1/repos":
            return httpx.Response(200, json=[{
                "full_name": "LabS1/NewTTS",
                "html_url": "https://github.com/LabS1/NewTTS",
                "owner": {"login": "LabS1"},
                "created_at": "2026-12-16T00:00:00Z",
                "pushed_at": "2026-12-19T00:00:00Z",
                "stargazers_count": 30,
                "forks_count": 2,
                "topics": ["tts"],
                "description": "Streaming TTS",
            }])
        if request.url.path == "/repos/LabS1/NewTTS/readme":
            return httpx.Response(200, text="# NewTTS\nNeural TTS.")
        if request.url.path == "/repos/LabS1/NewTTS/releases":
            return httpx.Response(200, json=[{
                "tag_name": "v1.0",
                "name": "v1.0",
                "html_url": "https://github.com/LabS1/NewTTS/releases/tag/v1.0",
                "published_at": "2026-12-18T00:00:00Z",
                "draft": False,
                "body": "Initial TTS weights.",
            }])
        return httpx.Response(404)

    st = State(path=tmp_path / "seen.json")
    week1_items = github.fetch(_ctx(tmp_path, handler, cfg=cfg, state=st, week="2026-W51"))
    assert len(week1_items) == 1
    assert week1_items[0].id == "gh:labs1/newtts"
    assert "gh-release:labs1/newtts@v1.0" in week1_items[0].merged_ids

    st.mark_published(week1_items, "2026-W51")
    # Week 2: gh:labs1/newtts is already seen -> github.fetch emits gh-release:labs1/newtts@v1.0,
    # which is_seen catches immediately thanks to merged_ids!
    week2_raw = github.fetch(_ctx(tmp_path, handler, cfg=cfg, state=st, week="2026-W52"))
    assert [i.id for i in week2_raw] == ["gh-release:labs1/newtts@v1.0"]
    assert st.is_seen(week2_raw[0], "2026-W52")
    assert not st.is_seen(_item("gh-release:labs1/newtts@v2.0", kind="repo", title="LabS1/NewTTS v2.0"), "2026-W52")


def test_s2_gh_release_analysis_receives_release_notes_and_readme():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/org/voice/readme":
            return httpx.Response(200, text="# Old Repo README\nOriginal v1 architecture.")
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    rel = _item(
        "gh-release:org/voice@v2.0",
        kind="repo",
        title="org/voice v2.0",
        url="https://github.com/org/voice/releases/tag/v2.0",
        code_url="https://github.com/org/voice",
        abstract="Speech repo\n\nRelease v2.0: UNIQUE_RELEASE_NOTE_TOKEN_V2 new streaming decoder.\n\nREADME: Old Repo README",
        signals={"release_tag": "v2.0"},
    )
    ft = fetch_fulltext(client, rel)
    assert ft is not None
    assert ft.label == "release + README"
    assert ft.text and "UNIQUE_RELEASE_NOTE_TOKEN_V2" in ft.text and "Original v1 architecture." in ft.text

    captured: list[list] = []

    class FakeLLM:
        def structured(self, model, system, contents, schema, *, thinking_level=None):
            captured.append(contents)
            crit = stages.Criterion(score=4, reason="solid")
            return stages.Analysis(
                summary=stages.Summary(
                    tldr="t", problem="p", method="m", setup="s",
                    results=["r1"], limitations="l", takeaways="tk",
                    strengths=["st"], weaknesses=["w"], context="c",
                ),
                scores=stages.ScoreCard(novelty=crit, credibility=crit, technical=crit, impact=crit, evidence=crit),
            )

    cfg = load_config(Path("config.yaml"))
    analyzed = stages.analyze(FakeLLM(), cfg, client, [rel])
    assert len(analyzed) == 1
    assert any(isinstance(c, str) and "UNIQUE_RELEASE_NOTE_TOKEN_V2" in c for c in captured[0])


def test_s3_and_s4_hf_papers_headings_derivative_and_inline_html_anchors():
    # S3: HF Papers links normalize to arXiv
    assert (
        extract_report_link("[**Technical Report**](https://huggingface.co/papers/2603.08823)", own_title="fishaudio/s2-pro")
        == "https://arxiv.org/abs/2603.08823"
    )
    assert (
        extract_report_link("[Technical Report](https://hf.co/papers/2603.08823)", own_title="fishaudio/s2-pro")
        == "https://arxiv.org/abs/2603.08823"
    )

    # S4.1: H1 and Benchmark/Evaluation prose sections are NOT excluded
    assert (
        extract_report_link("# Speech Benchmark\n\nRead our [Technical Report](https://arxiv.org/abs/2603.08823).")
        == "https://arxiv.org/abs/2603.08823"
    )
    assert (
        extract_report_link("# Demo\n\n## Evaluation\n\nDetails in our [Technical Report](https://arxiv.org/abs/2603.08823).")
        == "https://arxiv.org/abs/2603.08823"
    )
    # Comparison tables inside ## Evaluation are STILL rejected
    assert (
        extract_report_link("# Demo\n\n## Evaluation\n\n| Model | Link |\n|---|---|\n| F5-TTS | [paper](https://arxiv.org/abs/2410.06885) |")
        is None
    )

    # S4.2: Tightened derivative guard (allows "using" & title words, rejects "fine-tune of ...")
    assert (
        extract_report_link("To get started using X read the [Technical Report](https://arxiv.org/abs/2603.08823).")
        == "https://arxiv.org/abs/2603.08823"
    )
    assert (
        extract_report_link("[Zero-shot TTS Using Flow Matching](https://arxiv.org/abs/2603.08823)")
        == "https://arxiv.org/abs/2603.08823"
    )
    assert (
        extract_report_link("This is a fine-tune of F5-TTS ([paper](https://arxiv.org/abs/2410.06885)).")
        is None
    )

    # S4.3: Inline HTML <a href="...">Technical Report</a> paired across inline.children
    assert (
        extract_report_link('Check out <a href="https://arxiv.org/abs/2603.08823">Technical Report</a> for details.')
        == "https://arxiv.org/abs/2603.08823"
    )


def test_nits_excerpt_blank_lines_fast_and_official_pwc_code_merge():
    from weekly_paper_digest.fulltext import excerpt

    t0 = time.perf_counter()
    assert excerpt("\n" * 8000) == ""
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.05, f"excerpt on 8000 blank lines took {elapsed:.3f}s"

    # Nit 2: official HF Daily Papers code_url merged with unofficial PwC code keeps official repo and clears pwc_code
    hf_p = _item(
        "arxiv:2612.44444",
        title="Official Speech Model",
        sources=["HF Daily Papers"],
        code_url="https://github.com/org/official-speech",
        published=NOW,
    )
    pwc_p = _item(
        "arxiv:2612.44444",
        title="Official Speech Model",
        sources=["Papers with Code"],
        code_url="https://github.com/someone/unofficial",
        signals={"pwc_code": True},
        published=NOW,
    )
    repo = _item(
        "gh:org/official-speech",
        kind="repo",
        title="org/official-speech",
        url="https://github.com/org/official-speech",
        code_url="https://github.com/org/official-speech",
        published=NOW,
    )
    [merged] = dedupe([pwc_p, hf_p, repo])
    assert merged.code_url == "https://github.com/org/official-speech"
    assert not merged.signals.get("pwc_code")
    assert "gh:org/official-speech" in merged.merged_ids


def test_r1_hf_without_code_url_does_not_promote_unofficial_pwc_code():
    arxiv_p = _item(
        "arxiv:2612.55555",
        title="Spontaneous Speech Synthesis",
        url="https://arxiv.org/abs/2612.55555",
        sources=["arXiv"],
        code_url=None,
        published=NOW,
    )
    hf_p = _item(
        "arxiv:2612.55555",
        title="Spontaneous Speech Synthesis",
        url="https://arxiv.org/abs/2612.55555",
        sources=["HF Daily Papers"],
        code_url=None,
        signals={"hf_likes": 15},
        published=NOW,
    )
    pwc_p = _item(
        "arxiv:2612.55555",
        title="Spontaneous Speech Synthesis",
        url="https://arxiv.org/abs/2612.55555",
        sources=["Papers with Code"],
        code_url="https://github.com/someone/unofficial",
        signals={"pwc_code": True},
        published=NOW,
    )
    unrelated_model = _item(
        "hf-model:other/unrelated",
        kind="model",
        title="other/unrelated",
        url="https://huggingface.co/other/unrelated",
        code_url="https://github.com/someone/unofficial",
        sources=["HF Models"],
        published=NOW,
    )

    out = dedupe([arxiv_p, hf_p, pwc_p, unrelated_model])
    by_id = {it.id: it for it in out}
    assert set(by_id) == {"arxiv:2612.55555", "hf-model:other/unrelated"}

    merged = by_id["arxiv:2612.55555"]
    assert merged.code_url == "https://github.com/someone/unofficial"
    assert merged.signals.get("pwc_code") is True
    assert "hf-model:other/unrelated" not in merged.merged_ids

    requested_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        if request.url.path == "/repos/someone/unofficial/readme":
            return httpx.Response(200, text="# Unofficial reimplementation")
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert fetch_fulltext(client, merged) is None
    assert "/repos/someone/unofficial/readme" not in requested_paths


def test_r1_pwc_unofficial_and_hf_official_code_merge_is_commutative():
    def make_pair() -> tuple[Item, Item]:
        hf_item = _item(
            "arxiv:2612.66666",
            title="Official Code Paper",
            sources=["HF Daily Papers"],
            code_url="https://github.com/lab/official",
            published=NOW,
        )
        pwc_item = _item(
            "arxiv:2612.66666",
            title="Official Code Paper",
            sources=["Papers with Code"],
            code_url="https://github.com/someone/unofficial",
            signals={"pwc_code": True},
            published=NOW,
        )
        return hf_item, pwc_item

    hf1, pwc1 = make_pair()
    hf1.merge(pwc1)
    assert hf1.code_url == "https://github.com/lab/official"
    assert "pwc_code" not in hf1.signals

    hf2, pwc2 = make_pair()
    pwc2.merge(hf2)
    assert pwc2.code_url == "https://github.com/lab/official"
    assert "pwc_code" not in pwc2.signals


def test_r2_level1_excluded_headings_block_links_while_benchmark_h1_stays_open():
    assert (
        extract_report_link("# Acknowledgements\n\n[paper](https://arxiv.org/abs/2309.03199)")
        is None
    )
    assert (
        extract_report_link("# References\n\n[paper](https://arxiv.org/abs/2309.03199)")
        is None
    )
    assert (
        extract_report_link("# Speech Synthesis Benchmark\n\n[Technical Report](https://arxiv.org/abs/2603.08823)")
        == "https://arxiv.org/abs/2603.08823"
    )

def test_r2_anchored_excluded_headings_allow_tts_titles_and_reset_after_h1():
    # TTS titles/headings containing reference/baseline substrings MUST NOT be excluded
    for md in (
        "# Reference-Free Speech Quality\n\n[Technical Report](https://arxiv.org/abs/2603.08823)",
        "# Zero-Shot TTS from a Short Reference\n\n## Overview\n\n[Technical Report](https://arxiv.org/abs/2603.08823)",
        "# FooTTS: Stronger Baselines for TTS\n\n## Paper\n\n[Technical Report](https://arxiv.org/abs/2603.08823)",
        "## Reference Audio\n\n[Technical Report](https://arxiv.org/abs/2603.08823)",
    ):
        assert extract_report_link(md) == "https://arxiv.org/abs/2603.08823", md

    # Exact bibliography/credit headings (including numbered, emoji, combined, bold) MUST be excluded
    for heading in (
        "# Acknowledgements",
        "# References",
        "## 7. References",
        "## \U0001f64f Acknowledgements",
        "## Citation & License",
        "## Baseline Models",
        "**Acknowledgements**",
    ):
        md = f"{heading}\n\n[paper](https://arxiv.org/abs/2309.03199)"
        assert extract_report_link(md) is None, heading

    # Non-excluded H2 after an excluded H1 clears exclusion; H3 under excluded H2 stays excluded
    assert (
        extract_report_link(
            "# Acknowledgements\n\n[paper](https://arxiv.org/abs/2309.03199)\n\n"
            "## Overview\n\n[Technical Report](https://arxiv.org/abs/2603.08823)"
        )
        == "https://arxiv.org/abs/2603.08823"
    )
    assert (
        extract_report_link(
            "## References\n\n### Speech Systems\n\n[paper](https://arxiv.org/abs/2309.03199)"
        )
        is None
    )
