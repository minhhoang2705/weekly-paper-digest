from __future__ import annotations

import json
from pathlib import Path

from weekly_paper_digest.config import load_config
from weekly_paper_digest.site.build import (
    Site,
    build_search_text,
    split_inline_subheadings,
    split_telemetry,
)


def test_split_inline_subheadings_breaks_dense_prose_but_keeps_math():
    dense = (
        "**1. Kiến trúc**: Mô hình dùng backbone $d_{\\text{model}} = 2048$ và "
        "tối ưu trên 14 cấu hình phần cứng cùng nhiều bước huấn luyện phức tạp "
        "với mục tiêu tối ưu hóa độ trễ trên thiết bị biên và giảm tiêu thụ bộ nhớ KV cache. "
        "**2. Huấn luyện**: Chạy SFT kèm GRPO trên 9.3M mẫu hội thoại. "
        "**3. Triển khai**: Hỗ trợ `llama.cpp` và định dạng Q4_0."
    )
    out = split_inline_subheadings(dense)
    paragraphs = out.split("\n\n")
    assert len(paragraphs) == 3
    assert paragraphs[0].startswith("**1. Kiến trúc**")
    assert paragraphs[1].startswith("**2. Huấn luyện**")
    assert paragraphs[2].startswith("**3. Triển khai**")
    assert r"$d_{\text{model}} = 2048$" in paragraphs[0]


def test_split_inline_subheadings_leaves_short_or_list_markdown_untouched():
    short = "**A**: ngắn thôi. **B**: cũng ngắn."
    assert split_inline_subheadings(short) == short
    bullet = "- **A**: dòng dài " + ("x" * 240) + ". **B**: vẫn trong cùng bullet."
    assert split_inline_subheadings(bullet) == bullet


def test_build_search_text_indexes_vietnamese_summary_and_benchmarks():
    item = {
        "title": "LFM3 Technical Report",
        "authors": ["Mayank Agarwal"],
        "sources": ["arXiv"],
        "topic": "Speech LLM",
        "kind": "paper",
        "week": "2026-W50",
        "summary": {
            "tldr": "Codec streaming **LiquidCodec** cho giọng nói trên thiết bị biên.",
            "setup": "Đánh giá trên FLEURS và Seed-TTS-eval với $R^2 = 0.9$.",
            "results": ["Đạt UTMOSv2 3.83 trên VoiceBench."],
        },
    }
    blob = build_search_text(item)
    assert "liquidcodec" in blob
    assert "giọng nói" in blob
    assert "fleurs" in blob
    assert "voicebench" in blob
    assert "$R^2" not in blob


def test_split_telemetry_separates_raw_sources_and_funnel():
    stats = {
        "crawled · arxiv": 129,
        "crawled · hf_papers": 398,
        "sau dedup": 651,
        "LLM triage: liên quan": 71,
        "phân tích + chấm điểm full-text": 45,
    }
    sources, funnel = split_telemetry(stats)
    assert sources == [("arXiv", 129), ("Hugging Face Papers", 398)]
    assert funnel == [
        ("After deduplication", 651),
        ("LLM triage: in scope", 71),
        ("Full-text analyzed & scored", 45),
    ]


def _weeks_and_item_count(root: Path) -> tuple[list[str], int]:
    """Weeks with data (oldest first) and distinct items across them: both grow every week."""
    files = sorted((root / "data").glob("2026-W*.json"))
    ids = {row["id"] for f in files for row in json.loads(f.read_text(encoding="utf-8"))["items"]}
    return [f.stem for f in files], len(ids)


def test_built_site_covers_group_a_and_b_ux_fixes(tmp_path: Path):
    root = Path(__file__).resolve().parents[1]
    weeks, _ = _weeks_and_item_count(root)
    latest, previous = weeks[-1], weeks[-2]
    cfg = load_config(root / "config.yaml")
    out = tmp_path / "docs"
    Site(cfg, root, out).build()

    index_html = (out / "index.html").read_text(encoding="utf-8")
    assert f"digest/{latest}.html#telemetry" in index_html
    assert "TOP 10 BY TOPIC" in index_html
    assert "Methodology" in index_html
    assert "gemini-4-neon" not in index_html

    feed_html = (out / "feed.html").read_text(encoding="utf-8")
    assert 'data-topic-chip="ASR"' in feed_html
    assert "data-feed-pager" in feed_html
    assert ">TYPE<" in feed_html and ">SORT<" in feed_html
    assert "giọng nói" in feed_html

    latest_html = (out / f"digest/{latest}.html").read_text(encoding="utf-8")
    assert "CURRENT ISSUE" in latest_html
    assert 'id="telemetry"' in latest_html
    assert "RAW SOURCES CRAWLED" in latest_html
    assert "PIPELINE FUNNEL" in latest_html

    previous_html = (out / f"digest/{previous}.html").read_text(encoding="utf-8")
    assert "ARCHIVED ISSUE" in previous_html

    lfm3_html = (out / "items/arxiv-2612-00514-f1c3a1.html").read_text(encoding="utf-8")
    assert "Source paper" in lfm3_html
    assert "Open source" not in lfm3_html
    assert '<details class="chapter abstract-panel abstract-collapsible" id="sec-summary">' in lfm3_html
    assert 'class="article-pager"' in lfm3_html

    settings_html = (out / "settings.html").read_text(encoding="utf-8")
    assert "OF 100%" in settings_html
    assert "width: 25%" in settings_html
    assert "All daily Hugging Face papers" in settings_html

    search_index = json.loads((out / "assets/search-index.json").read_text(encoding="utf-8"))
    lfm3_entry = next(e for e in search_index if e["slug"] == "arxiv-2612-00514-f1c3a1")
    assert "LiquidCodec" in lfm3_entry["search"]
    assert "FLEURS" in lfm3_entry["search"]


def test_built_site_covers_roadmap_phases_1_to_3(tmp_path: Path):
    import xml.etree.ElementTree as ET
    from weekly_paper_digest.site.analytics import bibtex_entry, extract_tags
    from weekly_paper_digest.site.build import plain_tex

    root = Path(__file__).resolve().parents[1]
    _, item_count = _weeks_and_item_count(root)
    cfg = load_config(root / "config.yaml")
    out = tmp_path / "docs"
    Site(cfg, root, out).build()

    # Phase 1: paper detail PDF, BibTeX, Brief, Related Papers, RSS feed.xml, feed Has Code & Tags
    lfm3_html = (out / "items/arxiv-2612-00514-f1c3a1.html").read_text(encoding="utf-8")
    assert "PDF " in lfm3_html
    assert "Related Papers" in lfm3_html
    assert "data-copy-bibtex" in lfm3_html
    assert "data-copy-brief" in lfm3_html
    assert "graph.html?focus=arxiv-2612-00514-f1c3a1" in lfm3_html

    feed_html = (out / "feed.html").read_text(encoding="utf-8")
    assert 'name="code"' in feed_html
    assert 'name="tag"' in feed_html
    assert 'data-state-chip="saved"' in feed_html
    assert "data-compare-btn=" in feed_html

    rss_text = (out / "feed.xml").read_text(encoding="utf-8")
    rss_root = ET.fromstring(rss_text)
    assert rss_root.tag == "rss"
    assert len(rss_root.findall("./channel/item")) >= 10

    # Phase 2: Graph + Compare pages and JSON payloads
    graph_html = (out / "graph.html").read_text(encoding="utf-8")
    assert "data-graph-canvas" in graph_html
    assert "assets/graph.js?v=" in graph_html
    assert "assets/style.css?v=" in graph_html
    graph_data = json.loads((out / "assets/graph.json").read_text(encoding="utf-8"))
    assert graph_data["meta"]["node_count"] == item_count
    assert graph_data["meta"]["edge_count"] > 100
    assert graph_data["meta"]["citation_edges"] >= 1
    assert all("x" in nd and "y" in nd for nd in graph_data["nodes"])

    compare_html = (out / "compare.html").read_text(encoding="utf-8")
    assert "data-compare-root" in compare_html
    assert "assets/compare.js?v=" in compare_html
    compare_data = json.loads((out / "assets/compare-index.json").read_text(encoding="utf-8"))
    assert len(compare_data) == item_count

    # Phase 3: Trends page with inline SVG charts and author leaderboard
    trends_html = (out / "trends.html").read_text(encoding="utf-8")
    assert "Weekly Volume by Topic" in trends_html
    assert "Score &amp; Open-Code Trajectory" in trends_html
    assert "Techniques &amp; Benchmarks Momentum" in trends_html
    assert "Most Active Authors" in trends_html

    # Helper sanity: BibTeX & tag extraction
    bib = bibtex_entry(
        {"id": "arxiv:2612.00514", "title": "LFM3 Technical Report", "authors": ["Mayank Agarwal"], "published": "2026-11-30", "url": "https://arxiv.org/abs/2612.00514"},
        plain_tex,
    )
    assert bib.startswith("@article{agarwal2026lfm3,")
    assert "archivePrefix={arXiv}" in bib
    tech, bench = extract_tags({"title": "Flow-Matching Streaming TTS", "abstract": "Evaluated on Seed-TTS-eval and FLEURS."})
    assert "Flow Matching" in tech and "Streaming" in tech
    assert "Seed-TTS-eval" in bench and "FLEURS" in bench
