from __future__ import annotations

import copy
import json
from pathlib import Path

from weekly_paper_digest.config import load_config
from weekly_paper_digest.site.build import Site


def test_featured_flag_renders_pinned_card_and_badge_without_altering_rank(tmp_path: Path) -> None:
    root = Path.cwd()
    cfg = load_config(root / "config.yaml")

    # Copy real W50 + W49 into an isolated temp root to test generic featured behavior
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    w50 = json.loads((root / "data/2026-W50.json").read_text(encoding="utf-8"))
    w49 = json.loads((root / "data/2026-W49.json").read_text(encoding="utf-8"))
    (data_dir / "2026-W50.json").write_text(json.dumps(w50, ensure_ascii=False), encoding="utf-8")
    (data_dir / "2026-W49.json").write_text(json.dumps(w49, ensure_ascii=False), encoding="utf-8")

    out_dir = tmp_path / "docs"
    Site(cfg, tmp_path, out_dir).build()

    # 1. Caesura stays unranked (outside Top 10) with score 66.2 and featured=True
    caesura = next(r for r in w50["items"] if r["id"] == "arxiv:2612.05410")
    assert caesura["featured"] is True
    assert caesura["rank"] is None
    assert caesura["total"] == 66.2

    # 2. Pinned featured-band appears at the top BEFORE cover-spread on digest/2026-W50.html and index.html
    for rel in ("digest/2026-W50.html", "index.html"):
        html = (out_dir / rel).read_text(encoding="utf-8")
        assert 'class="featured-band"' in html
        assert html.index('class="featured-band"') < html.index('class="cover-spread"')
        assert "Learning to Speak Before Learning to Read" in html
        assert "OUTSIDE TOP 10" in html
        assert "66.2" in html

    # 3. Item detail page has the Featured badge without faking a rank badge
    item_html = (out_dir / "items/arxiv-2612-05410-558cc8.html").read_text(encoding="utf-8")
    assert 'class="featured-badge"' in item_html
    assert "FEATURED · DEEP DIVE" in item_html
    assert "RANK #" not in item_html
    assert "LoopCALM-TTS" in item_html

    # 4. Non-featured week (W49) does NOT render featured-band
    w49_html = (out_dir / "digest/2026-W49.html").read_text(encoding="utf-8")
    assert 'class="featured-band"' not in w49_html

    # 5. Generic reusability: toggling featured=True on a W49 item pins it on W49 without code changes
    w49_mod = copy.deepcopy(w49)
    w49_mod["items"][-1]["featured"] = True
    w49_mod["items"][-1]["featured_label"] = "Editor Pick"
    (data_dir / "2026-W49.json").write_text(json.dumps(w49_mod, ensure_ascii=False), encoding="utf-8")
    Site(cfg, tmp_path, out_dir).build()
    w49_html2 = (out_dir / "digest/2026-W49.html").read_text(encoding="utf-8")
    assert 'class="featured-band"' in w49_html2
    assert "EDITOR PICK" in w49_html2
