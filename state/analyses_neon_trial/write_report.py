from __future__ import annotations

import json
from pathlib import Path

ROOT = Path.cwd()
TRIAL_DIR = ROOT / "state" / "analyses_neon_trial"
cmp = json.loads((TRIAL_DIR / "comparison.json").read_text(encoding="utf-8"))
agg = cmp["aggregate"]
items = cmp["items"]
by_id = {x["id"]: x for x in items}

w30 = [x for x in items if x["analyzed_week"] == "2026-W50"]
p30 = sum(x["prompt_tokens"] for x in w30)
t30 = sum(x["thoughts_tokens"] for x in w30)
c30 = sum(x["candidates_tokens"] for x in w30)
g30 = sum(x["total_tokens"] for x in w30)


def _fmt_move(iid: str) -> str:
    x = by_id[iid]
    orank = x["old_rank"]
    nrank = x["new_rank"]
    otot = x["old_total"]
    ntot = x["new_total"]
    return f"`{iid}` (#{orank} -> #{nrank}, {otot} -> {ntot})"


lines: list[str] = []
a = lines.append

a("# W50 Trial Comparison: `gemini-3.8-flash` (live) vs `gemini-4-neon` (effort `medium`)")
a("")
a("- **Date:** 2026-12-07")
a("- **Dataset:** `data/2026-W50.json` (**45 items** total: 30 newly analyzed in `2026-W50` + 15 carried from `W47-W49`; 21 PDF papers = 457 pages, 14 GitHub READMEs, 10 HF model cards)")
a("- **Backup (verified identical to live):** `/home/minhtranh/works/projects/weekly-paper-digest/state/_backup-2026-12-07/`")
a("- **Trial output directory:** `/home/minhtranh/works/projects/weekly-paper-digest/state/analyses_neon_trial/`")
a("- **Live state untouched:** `state/analyses/` and `data/2026-W50.json` verified byte-identical against backup; no commits, no deploys.")
a("")

a("## 1. Aggregate Metrics")
a("")
a("| Metric | `gemini-3.8-flash` (live) | `gemini-4-neon` (`medium`) | Delta / Notes |")
a("|---|---:|---:|---|")
rs = agg["run_summary"]
lat = agg["latency"]
tok = agg["tokens"]
sc = agg["scores"]
ln = agg["lengths"]
ma = agg["math_audit"]
len_pct = (ln["avg_new"]["total_chars"] / ln["avg_old"]["total_chars"] - 1) * 100
math_pct = (ma["new_4neon"]["totalMathSpans"] / ma["old_38flash"]["totalMathSpans"] - 1) * 100

a(f"| Items processed / OK | 45 / 45 | {rs['total_items']} / {rs['ok']} | 0 API errors, 0 quota/429, 0 parse/schema errors |")
a(f"| Wall-clock runtime (3 workers) | — | {lat['wall_seconds']:.2f}s (16m 02s) | Sum item latency: {lat['sum_item_seconds']:.1f}s |")
a(f"| Per-item latency (mean / median / min-max) | — | {lat['mean_s']:.2f}s / {lat['median_s']:.2f}s / {lat['min_s']:.1f}-{lat['max_s']:.1f}s | PDF mean: {lat['pdf_mean_s']:.1f}s · non-PDF mean: {lat['non_pdf_mean_s']:.1f}s |")
a(f"| Prompt tokens (45 items) | — | {tok['prompt_total']:,} | PDF avg: {tok['pdf_prompt_avg']:,.0f} · non-PDF avg: {tok['non_pdf_prompt_avg']:,.0f} |")
a(f"| Thoughts tokens (45 items) | — | {tok['thoughts_total']:,} | avg {tok['thoughts_avg']:,.0f}/item |")
a(f"| Candidates/output tokens (45 items) | — | {tok['candidates_total']:,} | avg {tok['candidates_avg']:,.0f}/item |")
a(f"| **Total tokens (45 items)** | — | **{tok['grand_total']:,}** | Subset 30 W50-new items: **{g30:,}** (p={p30:,}, th={t30:,}, out={c30:,}) |")
a(f"| Mean total score (0-100) | {sc['old_mean']:.2f} | {sc['new_mean']:.2f} | **{sc['mean_delta']:+.2f}** (median {sc['median_delta']:+.1f}, range {sc['min_delta']:+.1f} to {sc['max_delta']:+.1f}) |")
a(f"| Score correlation (Pearson total / Spearman rank) | — | {sc['pearson_total']:.4f} / {sc['spearman_rank']:.4f} | Mean abs rank shift: {sc['mean_abs_rank_shift']:.2f} places |")
a(f"| Top 10 overlap | — | **{agg['top10']['overlap_count']} / 10** | 3 entered, 3 dropped |")
a(f"| Avg summary total length (chars) | {ln['avg_old']['total_chars']:,.1f} | {ln['avg_new']['total_chars']:,.1f} | **+{len_pct:.1f}%** |")
a(f"| `scripts/audit_math.mjs` spans / errors (46 files) | {ma['old_38flash']['totalMathSpans']} spans / {ma['old_total_errors']} errors | {ma['new_4neon']['totalMathSpans']} spans / {ma['new_total_errors']} errors | +{math_pct:.0f}% math spans, 0 errors |")
a("")

a("## 2. Score Calibration by Criterion (1-5) & Section Lengths")
a("")
a("| Criterion | Old avg (`3.8-flash`) | New avg (`4-neon`) | Mean Delta |")
a("|---|---:|---:|---:|")
for c in ("novelty", "credibility", "technical", "impact", "evidence"):
    a(f"| {c.capitalize()} | {sc['criteria_avg_old'][c]:.2f} | {sc['criteria_avg_new'][c]:.2f} | {sc['criteria_avg_delta'][c]:+.2f} |")
a("")

a("| Summary section | Old avg | New avg | Change |")
a("|---|---:|---:|---:|")
for f in ("tldr", "problem", "method", "setup", "results_chars", "results_count", "limitations", "takeaways", "total_chars"):
    ov = ln["avg_old"][f]
    nv = ln["avg_new"][f]
    pct = (nv / ov - 1) * 100 if ov else 0
    a(f"| `{f}` | {ov:,.1f} | {nv:,.1f} | {pct:+.1f}% |")
a("")

a("## 3. Top 10 Comparison")
a("")
stayed_s = ", ".join(f"`{i}`" for i in agg["top10"]["stayed"])
entered_s = ", ".join(_fmt_move(i) for i in agg["top10"]["entered"])
dropped_s = ", ".join(_fmt_move(i) for i in agg["top10"]["dropped"])
a(f"- **Stayed (7):** {stayed_s}")
a(f"- **Entered Top 10 (3):** {entered_s}")
a(f"- **Dropped out of Top 10 (3):** {dropped_s}")
a("")
a("| New Rank | Item ID | Topic | Old Rank | Old Score | New Score | Score Delta | Status |")
a("|---:|---|---|---:|---:|---:|---:|---|")
for entry in agg["top10"]["new"]:
    x = by_id[entry["id"]]
    st = "ENTERED" if entry["id"] in agg["top10"]["entered"] else "stayed"
    a(f"| #{entry['rank']} | `{entry['id']}` | {x['topic']} | #{entry['old_rank']} | {entry['old_total']:.1f} | {entry['new_total']:.1f} | {x['total_delta']:+.1f} | {st} |")
a("")
a("### Dropped from Top 10")
a("")
a("| Old Rank | Item ID | Topic | New Rank | Old Score | New Score | Score Delta |")
a("|---:|---|---|---:|---:|---:|---:|")
for iid in agg["top10"]["dropped"]:
    x = by_id[iid]
    a(f"| #{x['old_rank']} | `{iid}` | {x['topic']} | #{x['new_rank']} | {x['old_total']:.1f} | {x['new_total']:.1f} | {x['total_delta']:+.1f} |")
a("")

a("## 4. Notable Qualitative Differences (Grounded Side-by-Side)")
a("")
a("1. **[Tốt hơn rõ rệt — Chấm Evidence & Credibility sắc bén hơn, bắt lỗi thiếu eval / README mâu thuẫn]:**")
a("   - `arxiv:2612.01594` (*Can a Voice Change Its Medium?*, `#3 -> #11`, `87.5 -> 66.2`, `-21.3`): `3.8-flash` chấm `5/5` Evidence dù không có đánh giá thính giác người; `4-neon` hạ xuống `3/5` vì chỉ rõ thiếu hoàn toàn MOS/ABX và tập đánh giá chính chỉ có 15-40 mẫu.")
a("   - `hf-model:salesforce-sovereign-intelligence/SOV-Omni-1-Mini` (`#9 -> #15`, `75.0 -> 63.7`, `-11.3`): `4-neon` hạ Novelty (`4->3`) và Evidence (`4->3`) vì chỉ đúng kiến trúc kế thừa Ultravox và model card thiếu bảng so sánh baseline, ablation, cũng như đo latency/TTFT của reasoning router.")
a("   - `gh:niruthiya04/echomind-voice-assistant` (`#43 -> #45`, `28.7 -> 11.2`, `-17.5`): `4-neon` hạ Credibility (`3->1`) vì vạch ra mâu thuẫn nghiêm trọng giữa badge `Apache-2.0` + Windows/PowerShell ở đầu README với mục `MIT License` + `Windows Planned / macOS Reference target` ở dưới, cùng tín hiệu bất thường 163 stars / 0 forks.")
a("2. **[Tốt hơn rõ rệt — Độ sâu kỹ thuật & chi tiết tái lập]:**")
a("   - `arxiv:2612.04940` (*CA2D*, `#21 -> #4`, `66.2 -> 75.0`): `4-neon` trích đầy đủ bộ tham số `(n_fft, hop_length)` cho cả 3 tần số `(510, 160)` / `(766, 240)` / `(1534, 480)` và chỉ thêm hạn chế mỗi bitrate vẫn cần model riêng theo `$\\lambda$` mà `3.8-flash` bỏ sót.")
a("   - `arxiv:2612.00514` (*LFM3 Technical Report*, `#4 -> #1`, `85.0 -> 85.0`): `4-neon` bắt được điểm tinh vi ở Evidence (`5->4`): thiếu MOS người cho TTS cuối, một số phép đo latency trộn serving engine (RIPL vs vLLM), và spoken tool calling dùng bộ nội bộ.")
a("3. **[Trade-off / Mặt cần lưu ý — Phình độ dài +75% & hơi rộng tay ở `impact`]:**")
a("   - Trung bình tổng ký tự summary tăng từ `4,601 -> 8,064` (`+75%`); các bài lớn như `arxiv:2612.00514` lên `14,995` ký tự (`2.57x`), riêng `tldr` lên tới `922` ký tự (gần gấp đôi `471` của bản cũ, dễ làm dày card feed UI dù schema ghi `2-3 sentences`).")
a("   - `impact` tăng trung bình `+0.42` trong khi `evidence` giảm `-0.67`: ví dụ `arxiv:2612.04940` chưa mở mã nguồn/weights và chưa hỗ trợ streaming nhưng vẫn được `4/5` Impact & `4/5` Credibility, nhảy lên `#4` ngang điểm `75.0` với `arxiv:2612.05689` (Mahjong, có 4 human GENEA evals và 11 baselines).")
a("")

a("## 5. Full 45-Item Table (sorted by New Rank)")
a("")
a("| New# | Old# | Δ# | Item ID | Kind | Topic | Old | New | ΔScore | N/C/T/I/E Δ | Chars Old→New | Lat(s) | Prompt | Thoughts | Output | Status |")
a("|---:|---:|---:|---|---|---|---:|---:|---:|---|---|---:|---:|---:|---:|---|")
for x in sorted(items, key=lambda d: d["new_rank"]):
    sd = x["score_deltas"]
    sd_str = f"{sd['novelty']:+d}/{sd['credibility']:+d}/{sd['technical']:+d}/{sd['impact']:+d}/{sd['evidence']:+d}"
    oc = x["old_lengths"]["total_chars"]
    nc = x["new_lengths"]["total_chars"]
    a(
        f"| {x['new_rank']} | {x['old_rank']} | {x['rank_delta']:+d} | `{x['id']}` | {x['kind']} | {x['topic']} "
        f"| {x['old_total']:.1f} | {x['new_total']:.1f} | {x['total_delta']:+.1f} | `{sd_str}` "
        f"| {oc}→{nc} | {x['latency_s']:.1f} "
        f"| {x['prompt_tokens']:,} | {x['thoughts_tokens']:,} | {x['candidates_tokens']:,} | {x['status']} |"
    )

out_path = TRIAL_DIR / "comparison.md"
out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
print(f"Wrote {out_path} ({out_path.stat().st_size} bytes)")
