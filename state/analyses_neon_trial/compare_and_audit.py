from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import statistics
import subprocess
from pathlib import Path

from weekly_paper_digest.config import load_config
from weekly_paper_digest.models import CRITERIA, Item
from weekly_paper_digest.ranking import popularity, rank_labels, top_k
from weekly_paper_digest.site.build import Site

ROOT = Path.cwd()
TRIAL_DIR = ROOT / "state" / "analyses_neon_trial"
ITEMS_DIR = TRIAL_DIR / "items"


def slug_for(item_id: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", item_id.lower()).strip("-")[:80]
    return f"{base}-{hashlib.sha1(item_id.encode()).hexdigest()[:8]}"


def summary_lengths(summary: dict | None) -> dict[str, int]:
    if not summary:
        return {k: 0 for k in ("tldr", "problem", "method", "setup", "results_chars", "results_count", "limitations", "takeaways", "strengths_count", "weaknesses_count", "context", "total_chars")}
    res = summary.get("results") or []
    str_list = summary.get("strengths") or []
    wk_list = summary.get("weaknesses") or []
    lens = {
        "tldr": len(summary.get("tldr") or ""),
        "problem": len(summary.get("problem") or ""),
        "method": len(summary.get("method") or ""),
        "setup": len(summary.get("setup") or ""),
        "results_chars": sum(len(str(x)) for x in res),
        "results_count": len(res),
        "limitations": len(summary.get("limitations") or ""),
        "takeaways": len(summary.get("takeaways") or ""),
        "strengths_count": len(str_list),
        "weaknesses_count": len(wk_list),
        "context": len(summary.get("context") or ""),
    }
    lens["total_chars"] = (
        lens["tldr"] + lens["problem"] + lens["method"] + lens["setup"]
        + lens["results_chars"] + lens["limitations"] + lens["takeaways"]
        + sum(len(str(x)) for x in str_list)
        + sum(len(str(x)) for x in wk_list)
        + lens["context"]
    )
    return lens


def rank_map(items: list[Item]) -> tuple[dict[str, int], dict[str, str], list[Item]]:
    ordered = top_k(items, len(items))
    labels = rank_labels([i.total for i in ordered])
    pos = {it.id: idx for idx, it in enumerate(ordered, 1)}
    lbl = {it.id: labels[idx - 1] for idx, it in enumerate(ordered, 1)}
    return pos, lbl, ordered


def spearman(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    mx, my = statistics.mean(xs), statistics.mean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    return round(num / (dx * dy), 4) if dx and dy else 0.0


def render_and_audit(cfg, run_data: dict, tag: str) -> dict:
    tmp_root = TRIAL_DIR / f"_tmp_site_{tag}"
    data_dir = tmp_root / "data"
    out_dir = tmp_root / "docs"
    data_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "2026-W50.json").write_text(json.dumps(run_data, ensure_ascii=False, indent=2), encoding="utf-8")
    Site(cfg, tmp_root, out_dir).build()
    proc = subprocess.run(
        ["node", str(ROOT / "scripts" / "audit_math.mjs"), str(out_dir)],
        capture_output=True,
        text=True,
        check=False,
    )
    audit = json.loads(proc.stdout)
    return audit


def main() -> None:
    cfg = load_config(ROOT / "config.yaml")
    old_run = json.loads((ROOT / "data" / "2026-W50.json").read_text(encoding="utf-8"))
    run_summary = json.loads((TRIAL_DIR / "run_summary.json").read_text(encoding="utf-8"))

    old_raw_items = old_run["items"]
    old_items = [Item.from_json(r) for r in old_raw_items]

    new_records: dict[str, dict] = {}
    new_raw_items: list[dict] = []
    new_items: list[Item] = []

    for r in old_raw_items:
        iid = r["id"]
        slug = slug_for(iid)
        rec = json.loads((ITEMS_DIR / f"{slug}.json").read_text(encoding="utf-8"))
        new_records[iid] = rec

        nr = copy.deepcopy(r)
        if rec["status"] == "ok":
            nr["summary"] = rec["summary"]
            nr["scores"] = rec["scores"]
            nr["reasons"] = rec["reasons"]
            nr["total"] = rec["total"]
            nr["fulltext_source"] = rec["fulltext_source"]
            nr["fulltext"] = rec["fulltext"]
            nr["rank"] = None
        new_raw_items.append(nr)
        new_items.append(Item.from_json(nr))

    old_pos, old_lbl, old_ordered = rank_map(old_items)
    new_pos, new_lbl, new_ordered = rank_map(new_items)

    # Set top-10 ranks in new_run for site rendering parity
    new_top10_ids = {it.id: idx for idx, it in enumerate(new_ordered[:10], 1)}
    for nr in new_raw_items:
        nr["rank"] = new_top10_ids.get(nr["id"])
    new_raw_items.sort(key=lambda r: new_pos[r["id"]])

    new_run = copy.deepcopy(old_run)
    new_run["models"] = {**old_run.get("models", {}), "analyze": "gemini-4-neon", "analyze_effort": "medium"}
    new_run["items"] = new_raw_items
    (TRIAL_DIR / "run_2026-W50_neon.json").write_text(json.dumps(new_run, ensure_ascii=False, indent=2), encoding="utf-8")

    # Render both old W50 and new neon W50 with site/build.py and audit with scripts/audit_math.mjs
    audit_old = render_and_audit(cfg, old_run, "old_38flash")
    audit_new = render_and_audit(cfg, new_run, "new_4neon")

    # Count raw $ and TeX errors per file in audit details (if any)
    old_by_id = {r["id"]: r for r in old_raw_items}
    per_item: list[dict] = []
    for r in old_raw_items:
        iid = r["id"]
        rec = new_records[iid]
        oscores = r["scores"]
        nscores = rec["scores"] or {}
        score_deltas = {c: (nscores.get(c, 0) - oscores.get(c, 0)) for c in CRITERIA}
        olens = summary_lengths(r.get("summary"))
        nlens = summary_lengths(rec.get("summary"))
        um = rec.get("usage_metadata") or {}
        per_item.append({
            "id": iid,
            "slug": rec["slug"],
            "title": r["title"],
            "kind": r["kind"],
            "topic": r["topic"],
            "analyzed_week": r.get("analyzed_week"),
            "status": rec["status"],
            "parse_error": rec.get("parse_error"),
            "api_error": rec.get("error"),
            "old_rank": old_pos[iid],
            "old_rank_label": old_lbl[iid],
            "new_rank": new_pos[iid],
            "new_rank_label": new_lbl[iid],
            "rank_delta": old_pos[iid] - new_pos[iid],  # positive = moved UP in rank
            "old_total": r["total"],
            "new_total": rec["total"],
            "total_delta": round((rec["total"] or 0.0) - r["total"], 1),
            "old_scores": oscores,
            "new_scores": nscores,
            "score_deltas": score_deltas,
            "old_lengths": olens,
            "new_lengths": nlens,
            "length_delta_total": nlens["total_chars"] - olens["total_chars"],
            "latency_s": rec["latency_s"],
            "prompt_tokens": um.get("prompt_token_count", 0),
            "thoughts_tokens": um.get("thoughts_token_count", 0),
            "candidates_tokens": um.get("candidates_token_count", 0),
            "total_tokens": um.get("total_token_count", 0),
        })

    # Aggregate statistics
    totals_old = [x["old_total"] for x in per_item]
    totals_new = [x["new_total"] for x in per_item]
    deltas = [x["total_delta"] for x in per_item]
    latencies = [x["latency_s"] for x in per_item]
    prompt_toks = sum(x["prompt_tokens"] for x in per_item)
    thought_toks = sum(x["thoughts_tokens"] for x in per_item)
    cand_toks = sum(x["candidates_tokens"] for x in per_item)
    all_toks = sum(x["total_tokens"] for x in per_item)

    crit_avg_old = {c: round(statistics.mean(x["old_scores"][c] for x in per_item), 2) for c in CRITERIA}
    crit_avg_new = {c: round(statistics.mean(x["new_scores"][c] for x in per_item), 2) for c in CRITERIA}
    crit_avg_delta = {c: round(statistics.mean(x["score_deltas"][c] for x in per_item), 2) for c in CRITERIA}

    len_fields = ("tldr", "problem", "method", "setup", "results_chars", "results_count", "limitations", "takeaways", "total_chars")
    len_avg_old = {f: round(statistics.mean(x["old_lengths"][f] for x in per_item), 1) for f in len_fields}
    len_avg_new = {f: round(statistics.mean(x["new_lengths"][f] for x in per_item), 1) for f in len_fields}

    # Subset: 30 items newly analyzed in W50 vs 15 carried
    w50_new_only = [x for x in per_item if x["analyzed_week"] == "2026-W50"]
    pdfs = [x for x in per_item if x["kind"] == "paper"]
    non_pdfs = [x for x in per_item if x["kind"] != "paper"]

    old_top10 = [it.id for it in old_ordered[:10]]
    new_top10 = [it.id for it in new_ordered[:10]]
    stayed = [i for i in new_top10 if i in old_top10]
    entered = [i for i in new_top10 if i not in old_top10]
    dropped = [i for i in old_top10 if i not in new_top10]

    agg = {
        "run_summary": run_summary,
        "item_count": len(per_item),
        "w50_newly_analyzed_count": len(w50_new_only),
        "tokens": {
            "prompt_total": prompt_toks,
            "thoughts_total": thought_toks,
            "candidates_total": cand_toks,
            "grand_total": all_toks,
            "pdf_prompt_avg": round(statistics.mean(x["prompt_tokens"] for x in pdfs), 1),
            "non_pdf_prompt_avg": round(statistics.mean(x["prompt_tokens"] for x in non_pdfs), 1),
            "thoughts_avg": round(statistics.mean(x["thoughts_tokens"] for x in per_item), 1),
            "candidates_avg": round(statistics.mean(x["candidates_tokens"] for x in per_item), 1),
        },
        "latency": {
            "wall_seconds": run_summary["wall_seconds"],
            "sum_item_seconds": round(sum(latencies), 2),
            "mean_s": round(statistics.mean(latencies), 2),
            "median_s": round(statistics.median(latencies), 2),
            "min_s": min(latencies),
            "max_s": max(latencies),
            "pdf_mean_s": round(statistics.mean(x["latency_s"] for x in pdfs), 2),
            "non_pdf_mean_s": round(statistics.mean(x["latency_s"] for x in non_pdfs), 2),
        },
        "scores": {
            "old_mean": round(statistics.mean(totals_old), 2),
            "new_mean": round(statistics.mean(totals_new), 2),
            "mean_delta": round(statistics.mean(deltas), 2),
            "median_delta": round(statistics.median(deltas), 2),
            "min_delta": min(deltas),
            "max_delta": max(deltas),
            "w50_new_only_mean_delta": round(statistics.mean(x["total_delta"] for x in w50_new_only), 2),
            "pearson_total": spearman(totals_old, totals_new),
            "spearman_rank": spearman([x["old_rank"] for x in per_item], [x["new_rank"] for x in per_item]),
            "mean_abs_rank_shift": round(statistics.mean(abs(x["rank_delta"]) for x in per_item), 2),
            "criteria_avg_old": crit_avg_old,
            "criteria_avg_new": crit_avg_new,
            "criteria_avg_delta": crit_avg_delta,
        },
        "lengths": {
            "avg_old": len_avg_old,
            "avg_new": len_avg_new,
        },
        "top10": {
            "old": [{"rank": i + 1, "id": iid, "old_total": old_by_id[iid]["total"], "new_total": new_records[iid]["total"], "new_rank": new_pos[iid]} for i, iid in enumerate(old_top10)],
            "new": [{"rank": i + 1, "id": iid, "old_total": old_by_id[iid]["total"], "new_total": new_records[iid]["total"], "old_rank": old_pos[iid]} for i, iid in enumerate(new_top10)],
            "overlap_count": len(stayed),
            "stayed": stayed,
            "entered": entered,
            "dropped": dropped,
        },
        "math_audit": {
            "old_38flash": audit_old["summary"],
            "new_4neon": audit_new["summary"],
            "old_total_errors": audit_old["totalErrors"],
            "new_total_errors": audit_new["totalErrors"],
            "new_error_details": {k: v for k, v in audit_new["details"].items() if isinstance(v, list) and v},
            "old_error_details": {k: v for k, v in audit_old["details"].items() if isinstance(v, list) and v},
        },
    }

    full_cmp = {"aggregate": agg, "items": per_item}
    (TRIAL_DIR / "comparison.json").write_text(json.dumps(full_cmp, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== AGGREGATE SUMMARY ===")
    print(json.dumps(agg, ensure_ascii=False, indent=2))
    print("\n=== BIGGEST SCORE DROPS ===")
    for x in sorted(per_item, key=lambda d: d["total_delta"])[:6]:
        print(f"  {x['id']} | old={x['old_total']} (#{x['old_rank']}) -> new={x['new_total']} (#{x['new_rank']}) | delta={x['total_delta']:+.1f} | scores_d={x['score_deltas']}")
    print("\n=== BIGGEST SCORE JUMPS ===")
    for x in sorted(per_item, key=lambda d: -d["total_delta"])[:6]:
        print(f"  {x['id']} | old={x['old_total']} (#{x['old_rank']}) -> new={x['new_total']} (#{x['new_rank']}) | delta={x['total_delta']:+.1f} | scores_d={x['score_deltas']}")


if __name__ == "__main__":
    main()
