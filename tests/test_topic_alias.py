from __future__ import annotations

import json
from pathlib import Path

from weekly_paper_digest.config import load_config
from weekly_paper_digest.site.build import Site, topic_label


def test_topic_label_maps_voice_agent_only() -> None:
    assert topic_label("Voice Agent") == "Voice & Duplex"
    assert topic_label("TTS") == "TTS"
    assert topic_label("Speech LLM") == "Speech LLM"
    assert topic_label("Speech Understanding") == "Speech Understanding"


def test_site_renders_voice_and_duplex_alias_while_preserving_slugs_and_filters(tmp_path: Path) -> None:
    root = Path.cwd()
    cfg = load_config(root / "config.yaml")
    # Underlying YAML key and GitHub topic remain untouched
    assert "Voice Agent" in cfg.topics
    assert "voice-conversion" in cfg.sources["github"]["topics"]

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    for wk in ("2026-W50", "2026-W40"):
        (data_dir / f"{wk}.json").write_text((root / f"data/{wk}.json").read_text(encoding="utf-8"), encoding="utf-8")

    out_dir = tmp_path / "docs"
    Site(cfg, tmp_path, out_dir).build()

    # 1. Index & W50/W40 digests display "Voice & Duplex" while keeping CSS slug voice-agent and ?topic=Voice%20Agent
    for rel in ("index.html", "digest/2026-W50.html", "digest/2026-W40.html"):
        html = (out_dir / rel).read_text(encoding="utf-8")
        assert "Voice &amp; Duplex" in html
        assert "topic-fg-voice-agent" in html or "topic-bg-voice-agent" in html
        assert "feed.html?topic=Voice%20Agent" in html

    # 2. Feed keeps data-topic="Voice Agent" and data-topic-chip="Voice Agent" for W40-W50 filtering, displays "Voice & Duplex"
    feed_html = (out_dir / "feed.html").read_text(encoding="utf-8")
    assert 'data-topic-chip="Voice Agent"' in feed_html
    assert 'data-topic-label="Voice &amp; Duplex"' in feed_html
    assert '<span>Voice &amp; Duplex</span>' in feed_html
    assert 'data-topic="Voice Agent"' in feed_html
    assert 'class="topic-label topic-fg-voice-agent">Voice &amp; Duplex</span>' in feed_html

    # 3. Graph, Trends, Settings display "Voice & Duplex" while preserving canonical option values & CSS fill classes
    graph_html = (out_dir / "graph.html").read_text(encoding="utf-8")
    assert '<option value="Voice Agent">Voice &amp; Duplex</option>' in graph_html
    assert 'topic-bg-voice-agent"></span>Voice &amp; Duplex</span>' in graph_html

    trends_html = (out_dir / "trends.html").read_text(encoding="utf-8")
    assert 'topic-bg-voice-agent"></span>Voice &amp; Duplex</span>' in trends_html
    assert 'topic-fill-voice-agent' in trends_html
    assert 'Voice &amp; Duplex:' in trends_html

    settings_html = (out_dir / "settings.html").read_text(encoding="utf-8")
    assert '<h3 class="tax-name">Voice &amp; Duplex</h3>' in settings_html
    assert 'key: Voice Agent' in settings_html

    # 4. Static JSON payloads (search, compare, graph) expose display alias while preserving canonical slugs/keys
    search_idx = json.loads((out_dir / "assets/search-index.json").read_text(encoding="utf-8"))
    va_search = [e for e in search_idx if e["topic"] == "Voice & Duplex"]
    assert va_search, "expected Voice & Duplex items in search-index.json"
    assert not [e for e in search_idx if e["topic"] == "Voice Agent"]
    assert va_search[0]["topic_key"] == "Voice Agent"
    assert "Voice &amp; Duplex" in feed_html and "Voice Agent" in feed_html

    compare_idx = json.loads((out_dir / "assets/compare-index.json").read_text(encoding="utf-8"))
    va_cmp = [e for e in compare_idx if e["topic"] == "Voice Agent"]
    assert va_cmp and all(e["topic_label"] == "Voice & Duplex" for e in va_cmp)

    graph_json = json.loads((out_dir / "assets/graph.json").read_text(encoding="utf-8"))
    assert graph_json["meta"]["topic_labels"]["Voice Agent"] == "Voice & Duplex"
    assert any(nd["topic"] == "Voice Agent" for nd in graph_json["nodes"])

    # 5. Historical W40 Voice Agent item page shows "Voice & Duplex" with canonical breadcrumb link
    item_html = (out_dir / "items/arxiv-2609-36903-2c0f95.html").read_text(encoding="utf-8")
    assert 'feed.html?topic=Voice%20Agent">Voice &amp; Duplex</a>' in item_html
    assert 'class="topic-label topic-fg-voice-agent">Voice &amp; Duplex</span>' in item_html
