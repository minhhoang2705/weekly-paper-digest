from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

from weekly_paper_digest.config import load_config
from weekly_paper_digest.models import Item
from weekly_paper_digest.ranking import top_k, weighted_total
from weekly_paper_digest.render import render
from weekly_paper_digest.state import State
from weekly_paper_digest.store import save_run

ROOT = Path.cwd()
TRIAL_DIR = ROOT / "state" / "analyses_neon_trial"
OFFICIAL_RUN_DIR = TRIAL_DIR / "run_B"  # 45/45 OK, 0 errors (run_A had 1 transient network error)


def slug_for(item_id: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", item_id.lower()).strip("-")[:80]
    return f"{base}-{hashlib.sha1(item_id.encode()).hexdigest()[:8]}"


def main() -> None:
    cfg = load_config(ROOT / "config.yaml")
    assert cfg.models["analyze"] == "gemini-4-neon", f"Unexpected model: {cfg.models}"

    # Verify official run has 0 errors before touching live
    run_sum = json.loads((OFFICIAL_RUN_DIR / "run_summary.json").read_text(encoding="utf-8"))
    assert run_sum["ok"] == run_sum["total_items"] == 45, f"Official run incomplete: {run_sum}"
    assert run_sum["parse_errors"] == 0 and run_sum["api_errors"] == 0, f"Official run has errors: {run_sum}"

    stab = json.loads((TRIAL_DIR / "stability_comparison.json").read_text(encoding="utf-8"))
    assert stab["audit_math"]["run_B"]["totalErrors"] == 0, "Official run has audit_math errors!"

    week = "2026-W50"
    w50_path = ROOT / "data" / f"{week}.json"
    orig_run = json.loads(w50_path.read_text(encoding="utf-8"))
    since = datetime.fromisoformat(orig_run["since"])
    now = datetime.fromisoformat(orig_run["generated_at"])
    stats = dict(orig_run["stats"])
    warnings = list(orig_run.get("warnings") or [])

    state = State.load(ROOT / "state" / "seen.json")

    scored: list[Item] = []
    for raw in orig_run["items"]:
        item = Item.from_json(raw)
        rec = json.loads((OFFICIAL_RUN_DIR / "items" / f"{slug_for(item.id)}.json").read_text(encoding="utf-8"))
        assert rec["status"] == "ok" and rec["id"] == item.id
        item.summary = rec["summary"]
        item.scores = rec["scores"]
        item.reasons = rec["reasons"]
        item.total = weighted_total(item.scores, cfg.weights)
        item.fulltext_source = rec["fulltext_source"]
        item.fulltext = rec["fulltext"]
        item.analyzed_week = week
        state.store_analysis(item)
        scored.append(item)

    stats["dùng lại phân tích tuần trước"] = 0
    stats["phân tích + chấm điểm full-text"] = sum(1 for i in scored if i.fulltext)

    top = top_k(scored, cfg.top_k)

    digest_path = ROOT / "digests" / f"{week}.md"
    digest_path.write_text(render(cfg, week, since, now, top, stats, warnings), encoding="utf-8")
    save_run(w50_path, cfg, week, since, now, scored, top, stats, warnings)
    state.mark_published(top, week)
    state.save(week)

    print(f"Merged {len(scored)} W50 items from run_B -> state/analyses/, data/{week}.json, digests/{week}.md, state/seen.json")
    print("New W50 Top 10:")
    for idx, it in enumerate(top, 1):
        print(f"  #{idx:2d}  {it.total:5.1f}  {it.id}  ({it.topic})")


if __name__ == "__main__":
    main()
