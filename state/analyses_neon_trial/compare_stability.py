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
from weekly_paper_digest.ranking import rank_labels, top_k
from weekly_paper_digest.site.build import Site

ROOT = Path.cwd()
TRIAL_DIR = ROOT / "state" / "analyses_neon_trial"


def slug_for(item_id: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", item_id.lower()).strip("-")[:80]
    return f"{base}-{hashlib.sha1(item_id.encode()).hexdigest()[:8]}"


def summary_lengths(summary: dict | None) -> dict[str, int]:
    if not summary:
        return {k: 0 for k in ("tldr", "problem", "method", "setup", "results_chars", "results_count", "limitations", "takeaways", "total_chars")}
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
    }
    lens["total_chars"] = (
        lens["tldr"] + lens["problem"] + lens["method"] + lens["setup"]
        + lens["results_chars"] + lens["limitations"] + lens["takeaways"]
        + sum(len(str(x)) for x in str_list)
        + sum(len(str(x)) for x in wk_list)
        + len(summary.get("context") or "")
    )
    return lens


def pearson(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    mx, my = statistics.mean(xs), statistics.mean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    return round(num / (dx * dy), 4) if dx and dy else 0.0


def avg_ranks(vals: list[float]) -> list[float]:
    indexed = sorted(enumerate(vals), key=lambda kv: -kv[1])
    ranks = [0.0] * len(vals)
    i = 0
    while i < len(indexed):
        j = i
        while j + 1 < len(indexed) and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_r = (i + 1 + j + 1) / 2.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_r
        i = j + 1
    return ranks


def spearman(xs: list[float], ys: list[float]) -> float:
    return pearson(avg_ranks(xs), avg_ranks(ys))


def load_run_records(run_dir: Path, old_raw_items: list[dict]) -> tuple[dict[str, dict], dict]:
    recs: dict[str, dict] = {}
    for r in old_raw_items:
        iid = r["id"]
        p = run_dir / "items" / f"{slug_for(iid)}.json"
        recs[iid] = json.loads(p.read_text(encoding="utf-8"))
    summary = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
    return recs, summary


def build_items_from_recs(old_raw_items: list[dict], recs: dict[str, dict]) -> tuple[list[Item], list[dict]]:
    items: list[Item] = []
    raws: list[dict] = []
    for r in old_raw_items:
        rec = recs[r["id"]]
        if rec["status"] != "ok":
            continue
        nr = copy.deepcopy(r)
        nr["summary"] = rec["summary"]
        nr["scores"] = rec["scores"]
        nr["reasons"] = rec["reasons"]
        nr["total"] = rec["total"]
        nr["fulltext_source"] = rec["fulltext_source"]
        nr["fulltext"] = rec["fulltext"]
        nr["rank"] = None
        raws.append(nr)
        items.append(Item.from_json(nr))
    ordered = top_k(items, len(items))
    pos = {it.id: idx for idx, it in enumerate(ordered, 1)}
    top10_ids = {it.id: idx for idx, it in enumerate(ordered[:10], 1)}
    for nr in raws:
        nr["rank"] = top10_ids.get(nr["id"])
    raws.sort(key=lambda r: pos[r["id"]])
    return ordered, raws


def render_and_audit(cfg, old_run: dict, raws: list[dict], tag: str) -> dict:
    run_copy = copy.deepcopy(old_run)
    run_copy["models"] = {**old_run.get("models", {}), "analyze": "gemini-4-neon", "analyze_effort": "medium"}
    run_copy["items"] = raws
    tmp_root = TRIAL_DIR / f"_tmp_site_{tag}"
    data_dir = tmp_root / "data"
    out_dir = tmp_root / "docs"
    data_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "2026-W50.json").write_text(json.dumps(run_copy, ensure_ascii=False, indent=2), encoding="utf-8")
    Site(cfg, tmp_root, out_dir).build()
    proc = subprocess.run(
        ["node", str(ROOT / "scripts" / "audit_math.mjs"), str(out_dir)],
        capture_output=True,
        text=True,
        check=False,
    )
    return json.loads(proc.stdout)


def run_stats(recs: dict[str, dict], summary: dict, old_by_id: dict[str, dict]) -> dict:
    ok_recs = [rec for rec in recs.values() if rec["status"] == "ok"]
    prompt_t = sum((r.get("usage_metadata") or {}).get("prompt_token_count", 0) for r in ok_recs)
    thought_t = sum((r.get("usage_metadata") or {}).get("thoughts_token_count", 0) for r in ok_recs)
    cand_t = sum((r.get("usage_metadata") or {}).get("candidates_token_count", 0) for r in ok_recs)
    tot_t = sum((r.get("usage_metadata") or {}).get("total_token_count", 0) for r in ok_recs)
    lats = [r["latency_s"] for r in ok_recs]
    lens = [summary_lengths(r["summary"]) for r in ok_recs]
    old_lens = [summary_lengths(old_by_id[r["id"]]["summary"]) for r in ok_recs]
    len_fields = ("tldr", "problem", "method", "setup", "results_chars", "results_count", "limitations", "takeaways", "total_chars")
    avg_len = {f: round(statistics.mean(x[f] for x in lens), 1) for f in len_fields}
    avg_old_len = {f: round(statistics.mean(x[f] for x in old_lens), 1) for f in len_fields}
    len_pct = {f: round((avg_len[f] / avg_old_len[f] - 1) * 100, 1) if avg_old_len[f] else 0.0 for f in len_fields}

    old_totals = [old_by_id[r["id"]]["total"] for r in ok_recs]
    new_totals = [r["total"] for r in ok_recs]
    deltas = [round(n - o, 1) for n, o in zip(new_totals, old_totals)]
    crit_old = {c: round(statistics.mean(old_by_id[r["id"]]["scores"][c] for r in ok_recs), 2) for c in CRITERIA}
    crit_new = {c: round(statistics.mean(r["scores"][c] for r in ok_recs), 2) for c in CRITERIA}
    crit_delta = {c: round(crit_new[c] - crit_old[c], 2) for c in CRITERIA}

    return {
        "summary": summary,
        "failed_ids": [{"id": r["id"], "status": r["status"], "error": r.get("error"), "parse_error": r.get("parse_error")} for r in recs.values() if r["status"] != "ok"],
        "tokens": {"prompt": prompt_t, "thoughts": thought_t, "candidates": cand_t, "total": tot_t},
        "latency": {"wall_s": summary["wall_seconds"], "mean_s": round(statistics.mean(lats), 2), "median_s": round(statistics.median(lats), 2), "min_s": min(lats), "max_s": max(lats)},
        "lengths": {"avg_new": avg_len, "avg_old": avg_old_len, "pct_vs_old": len_pct},
        "vs_old": {
            "n": len(ok_recs),
            "old_mean": round(statistics.mean(old_totals), 2),
            "new_mean": round(statistics.mean(new_totals), 2),
            "mean_delta": round(statistics.mean(deltas), 2),
            "median_delta": round(statistics.median(deltas), 2),
            "pearson_total": pearson(old_totals, new_totals),
            "spearman_total": spearman(old_totals, new_totals),
            "criteria_old": crit_old,
            "criteria_new": crit_new,
            "criteria_delta": crit_delta,
        },
    }


def main() -> None:
    cfg = load_config(ROOT / "config.yaml")
    old_run = json.loads((ROOT / "data" / "2026-W50.json").read_text(encoding="utf-8"))
    old_raw = old_run["items"]
    old_by_id = {r["id"]: r for r in old_raw}
    old_ordered = top_k([Item.from_json(r) for r in old_raw], len(old_raw))
    old_pos = {it.id: idx for idx, it in enumerate(old_ordered, 1)}
    old_top10 = [it.id for it in old_ordered[:10]]

    recs_a, sum_a = load_run_records(TRIAL_DIR / "run_A", old_raw)
    recs_b, sum_b = load_run_records(TRIAL_DIR / "run_B", old_raw)

    ord_a, raws_a = build_items_from_recs(old_raw, recs_a)
    ord_b, raws_b = build_items_from_recs(old_raw, recs_b)

    pos_a = {it.id: idx for idx, it in enumerate(ord_a, 1)}
    pos_b = {it.id: idx for idx, it in enumerate(ord_b, 1)}
    top10_a = [it.id for it in ord_a[:10]]
    top10_b = [it.id for it in ord_b[:10]]

    # Common OK items between A and B
    common_ids = [r["id"] for r in old_raw if recs_a[r["id"]]["status"] == "ok" and recs_b[r["id"]]["status"] == "ok"]
    a_vals = [recs_a[i]["total"] for i in common_ids]
    b_vals = [recs_b[i]["total"] for i in common_ids]
    ab_abs = [round(abs(a - b), 1) for a, b in zip(a_vals, b_vals)]
    ab_exact = sum(1 for d in ab_abs if d == 0.0)

    # Rankings over common 44 items
    ord_a_c = [it for it in ord_a if it.id in set(common_ids)]
    ord_b_c = [it for it in ord_b if it.id in set(common_ids)]
    pos_a_c = {it.id: idx for idx, it in enumerate(ord_a_c, 1)}
    pos_b_c = {it.id: idx for idx, it in enumerate(ord_b_c, 1)}
    top10_a_c = [it.id for it in ord_a_c[:10]]
    top10_b_c = [it.id for it in ord_b_c[:10]]

    crit_ab = {}
    for c in CRITERIA:
        diffs = [abs(recs_a[i]["scores"][c] - recs_b[i]["scores"][c]) for i in common_ids]
        crit_ab[c] = {
            "exact_match_pct": round(100.0 * sum(1 for d in diffs if d == 0) / len(diffs), 1),
            "within_1_pct": round(100.0 * sum(1 for d in diffs if d <= 1) / len(diffs), 1),
            "mae": round(statistics.mean(diffs), 3),
        }

    audit_a = render_and_audit(cfg, old_run, raws_a, "run_A")
    audit_b = render_and_audit(cfg, old_run, raws_b, "run_B")

    stats_a = run_stats(recs_a, sum_a, old_by_id)
    stats_b = run_stats(recs_b, sum_b, old_by_id)

    # Check impact cap compliance in Run B (items with no code_url and kind=='paper')
    b_impact_gt3 = [
        {"id": r["id"], "impact": recs_b[r["id"]]["scores"]["impact"], "code_url": r.get("code_url"), "reason": recs_b[r["id"]]["reasons"]["impact"]}
        for r in old_raw
        if recs_b[r["id"]]["scores"]["impact"] >= 4 and not r.get("code_url") and r["kind"] == "paper"
    ]

    result = {
        "official_recommended_run": "run_B" if sum_b["ok"] > sum_a["ok"] else "run_A",
        "stability_A_vs_B": {
            "common_ok_items": len(common_ids),
            "pearson_total": pearson(a_vals, b_vals),
            "spearman_total": spearman(a_vals, b_vals),
            "spearman_rank_order": pearson([pos_a_c[i] for i in common_ids], [pos_b_c[i] for i in common_ids]),
            "exact_total_match_count": ab_exact,
            "exact_total_match_pct": round(100.0 * ab_exact / len(common_ids), 1),
            "mae_total": round(statistics.mean(ab_abs), 2),
            "max_abs_delta_total": max(ab_abs),
            "mean_abs_rank_diff_common44": round(statistics.mean(abs(pos_a_c[i] - pos_b_c[i]) for i in common_ids), 2),
            "top10_overlap_raw": len(set(top10_a) & set(top10_b)),
            "top10_overlap_common44": len(set(top10_a_c) & set(top10_b_c)),
            "top10_A_only": [i for i in top10_a if i not in top10_b],
            "top10_B_only": [i for i in top10_b if i not in top10_a],
            "criteria_agreement": crit_ab,
        },
        "top10_overlap": {
            "A_vs_old": len(set(top10_a) & set(old_top10)),
            "B_vs_old": len(set(top10_b) & set(old_top10)),
            "A_vs_B_raw": len(set(top10_a) & set(top10_b)),
            "A_vs_B_common44": len(set(top10_a_c) & set(top10_b_c)),
            "old_top10": [{"rank": idx, "id": i, "old": old_by_id[i]["total"], "A": recs_a[i]["total"], "B": recs_b[i]["total"], "B_rank": pos_b[i]} for idx, i in enumerate(old_top10, 1)],
            "A_top10": [{"rank": idx, "id": i, "old": old_by_id[i]["total"], "A": recs_a[i]["total"], "B": recs_b[i]["total"], "old_rank": old_pos[i]} for idx, i in enumerate(top10_a, 1)],
            "B_top10": [{"rank": idx, "id": i, "old": old_by_id[i]["total"], "A": recs_a[i]["total"], "B": recs_b[i]["total"], "old_rank": old_pos[i]} for idx, i in enumerate(top10_b, 1)],
        },
        "run_A": stats_a,
        "run_B": stats_b,
        "audit_math": {
            "run_A": {"summary": audit_a["summary"], "totalErrors": audit_a["totalErrors"], "details": {k: v for k, v in audit_a["details"].items() if isinstance(v, list) and v}},
            "run_B": {"summary": audit_b["summary"], "totalErrors": audit_b["totalErrors"], "details": {k: v for k, v in audit_b["details"].items() if isinstance(v, list) and v}},
        },
        "run_B_papers_no_code_url_impact_ge4": b_impact_gt3,
    }

    (TRIAL_DIR / "stability_comparison.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
