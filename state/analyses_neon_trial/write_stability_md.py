from __future__ import annotations

import json
from pathlib import Path

TRIAL_DIR = Path.cwd() / "state" / "analyses_neon_trial"
d = json.loads((TRIAL_DIR / "stability_comparison.json").read_text(encoding="utf-8"))
ab = d["stability_A_vs_B"]
ra = d["run_A"]
rb = d["run_B"]
t10 = d["top10_overlap"]

lines: list[str] = []
a = lines.append
a("# W50 Prompt Tightening & Stability Test (`run_A` vs `run_B` on `gemini-4-neon`, effort `medium`)")
a("")
a(f"- **Official run selected for W50 merge:** `{d['official_recommended_run']}` (`45/45 OK`, `0` errors; `run_A` had `1` transient network `RemoteProtocolError` on `arxiv:2612.01613`, `0` parse errors).")
a("")
a("## 1. Stability (`run_A` vs `run_B`, 44 common OK items)")
a("")
a("| Metric | Value |")
a("|---|---:|")
a(f"| Pearson (total score) | **{ab['pearson_total']:.4f}** |")
a(f"| Spearman (total / rank order) | **{ab['spearman_total']:.4f}** / **{ab['spearman_rank_order']:.4f}** |")
a(f"| Exact total score match | **{ab['exact_total_match_count']} / {ab['common_ok_items']} ({ab['exact_total_match_pct']:.1f}%)** |")
a(f"| MAE (total score, 0-100) / Max |Δ| | **{ab['mae_total']:.2f}** / {ab['max_abs_delta_total']:.1f} |")
a(f"| Mean |Δrank| (44 common) | **{ab['mean_abs_rank_diff_common44']:.2f}** |")
a(f"| Top 10 overlap A vs B (raw / 44-common) | **{ab['top10_overlap_raw']}/10** / **{ab['top10_overlap_common44']}/10** |")
a("")
a("### Per-criterion A vs B Agreement")
a("")
a("| Criterion | Exact Match % | Within ±1 % | MAE |")
a("|---|---:|---:|---:|")
for c, v in ab["criteria_agreement"].items():
    a(f"| {c.capitalize()} | {v['exact_match_pct']:.1f}% | {v['within_1_pct']:.1f}% | {v['mae']:.3f} |")
a("")
a("## 2. Run A & Run B Metrics vs Old Live (`gemini-3.8-flash`)")
a("")
a("| Metric | `run_A` (44/45 OK) | `run_B` (45/45 OK, Official) |")
a("|---|---:|---:|")
a(f"| Wall-clock runtime | {ra['latency']['wall_s']:.2f}s (mean {ra['latency']['mean_s']:.1f}s) | {rb['latency']['wall_s']:.2f}s (mean {rb['latency']['mean_s']:.1f}s) |")
a(f"| Tokens (Prompt / Thoughts / Output / **Total**) | {ra['tokens']['prompt']:,} / {ra['tokens']['thoughts']:,} / {ra['tokens']['candidates']:,} / **{ra['tokens']['total']:,}** | {rb['tokens']['prompt']:,} / {rb['tokens']['thoughts']:,} / {rb['tokens']['candidates']:,} / **{rb['tokens']['total']:,}** |")
a(f"| Parse / API / Quota errors | {ra['summary']['parse_errors']} / {ra['summary']['api_errors']} / {ra['summary']['quota_errors']} | {rb['summary']['parse_errors']} / {rb['summary']['api_errors']} / {rb['summary']['quota_errors']} |")
a(f"| `audit_math.mjs` spans / errors | {d['audit_math']['run_A']['summary']['totalMathSpans']} / {d['audit_math']['run_A']['totalErrors']} | {d['audit_math']['run_B']['summary']['totalMathSpans']} / {d['audit_math']['run_B']['totalErrors']} |")
a(f"| Mean score vs old (`61.55`) | {ra['vs_old']['new_mean']:.2f} ({ra['vs_old']['mean_delta']:+.2f}) | {rb['vs_old']['new_mean']:.2f} ({rb['vs_old']['mean_delta']:+.2f}) |")
a(f"| Pearson / Spearman vs old | {ra['vs_old']['pearson_total']:.4f} / {ra['vs_old']['spearman_total']:.4f} | {rb['vs_old']['pearson_total']:.4f} / {rb['vs_old']['spearman_total']:.4f} |")
a(f"| Top 10 overlap vs old live | {t10['A_vs_old']}/10 | {t10['B_vs_old']}/10 |")
a(f"| Avg `tldr` length (old `409.2`) | {ra['lengths']['avg_new']['tldr']:.1f} ({ra['lengths']['pct_vs_old']['tldr']:+.1f}%) | {rb['lengths']['avg_new']['tldr']:.1f} ({rb['lengths']['pct_vs_old']['tldr']:+.1f}%) |")
a(f"| Avg total summary chars (old `4,601.4`) | {ra['lengths']['avg_new']['total_chars']:,.1f} ({ra['lengths']['pct_vs_old']['total_chars']:+.1f}%) | {rb['lengths']['avg_new']['total_chars']:,.1f} ({rb['lengths']['pct_vs_old']['total_chars']:+.1f}%) |")
a("")
a("## 3. Top 10 Before (`gemini-3.8-flash`) vs After (`run_B` Official Live)")
a("")
a("| New# | Item ID | Old# | Old Score | Run A | Run B (Live) | Change |")
a("|---:|---|---:|---:|---:|---:|---|")
old_top_set = {x["id"] for x in t10["old_top10"]}
for x in t10["B_top10"]:
    a_val = f"{x['A']:.1f}" if x["A"] is not None else "ERR"
    tag = "ENTERED" if x["id"] not in old_top_set else "stayed"
    a(f"| #{x['rank']} | `{x['id']}` | #{x['old_rank']} | {x['old']:.1f} | {a_val} | {x['B']:.1f} | {tag} |")
a("")
a("### Dropped from Top 10")
a("")
b_top_set = {x["id"] for x in t10["B_top10"]}
for x in t10["old_top10"]:
    if x["id"] not in b_top_set:
        a(f"- `{x['id']}`: Old `#{x['rank']}` ({x['old']:.1f}) → New `#{x['B_rank']}` ({x['B']:.1f})")

out = TRIAL_DIR / "stability_comparison.md"
out.write_text("\n".join(lines) + "\n", encoding="utf-8")
print(f"Wrote {out} ({out.stat().st_size} bytes)")
