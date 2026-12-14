# W50 Trial Comparison: `gemini-3.8-flash` (live) vs `gemini-4-neon` (effort `medium`)

- **Date:** 2026-12-07
- **Dataset:** `data/2026-W50.json` (**45 items** total: 30 newly analyzed in `2026-W50` + 15 carried from `W47-W49`; 21 PDF papers = 457 pages, 14 GitHub READMEs, 10 HF model cards)
- **Backup (verified identical to live):** `/home/minhtranh/works/projects/weekly-paper-digest/state/_backup-2026-12-07/`
- **Trial output directory:** `/home/minhtranh/works/projects/weekly-paper-digest/state/analyses_neon_trial/`
- **Live state untouched:** `state/analyses/` and `data/2026-W50.json` verified byte-identical against backup; no commits, no deploys.

## 1. Aggregate Metrics

| Metric | `gemini-3.8-flash` (live) | `gemini-4-neon` (`medium`) | Delta / Notes |
|---|---:|---:|---|
| Items processed / OK | 45 / 45 | 45 / 45 | 0 API errors, 0 quota/429, 0 parse/schema errors |
| Wall-clock runtime (3 workers) | — | 961.69s (16m 02s) | Sum item latency: 2822.0s |
| Per-item latency (mean / median / min-max) | — | 62.71s / 56.32s / 30.9-124.4s | PDF mean: 80.2s · non-PDF mean: 47.4s |
| Prompt tokens (45 items) | — | 982,916 | PDF avg: 38,917 · non-PDF avg: 6,902 |
| Thoughts tokens (45 items) | — | 165,726 | avg 3,683/item |
| Candidates/output tokens (45 items) | — | 142,248 | avg 3,161/item |
| **Total tokens (45 items)** | — | **1,290,890** | Subset 30 W50-new items: **1,111,776** (p=879,233, th=124,931, out=107,612) |
| Mean total score (0-100) | 61.55 | 56.58 | **-4.97** (median -6.2, range -21.3 to +8.8) |
| Score correlation (Pearson total / Spearman rank) | — | 0.8966 / 0.8390 | Mean abs rank shift: 6.00 places |
| Top 10 overlap | — | **7 / 10** | 3 entered, 3 dropped |
| Avg summary total length (chars) | 4,601.4 | 8,063.6 | **+75.2%** |
| `scripts/audit_math.mjs` spans / errors (46 files) | 279 spans / 0 errors | 658 spans / 0 errors | +136% math spans, 0 errors |

## 2. Score Calibration by Criterion (1-5) & Section Lengths

| Criterion | Old avg (`3.8-flash`) | New avg (`4-neon`) | Mean Delta |
|---|---:|---:|---:|
| Novelty | 3.60 | 3.16 | -0.44 |
| Credibility | 3.16 | 3.22 | +0.07 |
| Technical | 3.91 | 3.67 | -0.24 |
| Impact | 3.09 | 3.51 | +0.42 |
| Evidence | 3.44 | 2.78 | -0.67 |

| Summary section | Old avg | New avg | Change |
|---|---:|---:|---:|
| `tldr` | 409.2 | 561.7 | +37.3% |
| `problem` | 395.6 | 548.8 | +38.7% |
| `method` | 1,194.1 | 2,187.6 | +83.2% |
| `setup` | 549.9 | 1,225.6 | +122.9% |
| `results_chars` | 874.5 | 1,559.8 | +78.4% |
| `results_count` | 4.6 | 5.8 | +26.1% |
| `limitations` | 373.1 | 788.2 | +111.3% |
| `takeaways` | 323.2 | 619.3 | +91.6% |
| `total_chars` | 4,601.4 | 8,063.6 | +75.2% |

## 3. Top 10 Comparison

- **Stayed (7):** `arxiv:2612.00514`, `arxiv:2612.01613`, `arxiv:2612.01740`, `arxiv:2612.05689`, `arxiv:2611.41621`, `arxiv:2612.04598`, `arxiv:2612.01296`
- **Entered Top 10 (3):** `arxiv:2612.04940` (#21 -> #4, 66.2 -> 75.0), `arxiv:2612.05293` (#13 -> #5, 70.0 -> 75.0), `arxiv:2612.05670` (#11 -> #6, 75.0 -> 75.0)
- **Dropped out of Top 10 (3):** `arxiv:2612.01594` (#3 -> #11, 87.5 -> 66.2), `arxiv:2612.02084` (#8 -> #14, 75.0 -> 63.7), `hf-model:salesforce-sovereign-intelligence/SOV-Omni-1-Mini` (#9 -> #15, 75.0 -> 63.7)

| New Rank | Item ID | Topic | Old Rank | Old Score | New Score | Score Delta | Status |
|---:|---|---|---:|---:|---:|---:|---|
| #1 | `arxiv:2612.00514` | Speech LLM | #4 | 85.0 | 85.0 | +0.0 | stayed |
| #2 | `arxiv:2612.01613` | TTS | #1 | 91.3 | 80.0 | -11.3 | stayed |
| #3 | `arxiv:2612.01740` | Speech Understanding | #10 | 75.0 | 75.0 | +0.0 | stayed |
| #4 | `arxiv:2612.04940` | TTS | #21 | 66.2 | 75.0 | +8.8 | ENTERED |
| #5 | `arxiv:2612.05293` | Speech Understanding | #13 | 70.0 | 75.0 | +5.0 | ENTERED |
| #6 | `arxiv:2612.05670` | Speech LLM | #11 | 75.0 | 75.0 | +0.0 | ENTERED |
| #7 | `arxiv:2612.05689` | TTS | #2 | 91.3 | 75.0 | -16.3 | stayed |
| #8 | `arxiv:2611.41621` | Voice Agent | #5 | 80.0 | 71.2 | -8.8 | stayed |
| #9 | `arxiv:2612.04598` | Voice Agent | #7 | 76.2 | 71.2 | -5.0 | stayed |
| #10 | `arxiv:2612.01296` | Speech LLM | #6 | 80.0 | 70.0 | -10.0 | stayed |

### Dropped from Top 10

| Old Rank | Item ID | Topic | New Rank | Old Score | New Score | Score Delta |
|---:|---|---|---:|---:|---:|---:|
| #3 | `arxiv:2612.01594` | TTS | #11 | 87.5 | 66.2 | -21.3 |
| #8 | `arxiv:2612.02084` | Voice Agent | #14 | 75.0 | 63.7 | -11.3 |
| #9 | `hf-model:salesforce-sovereign-intelligence/SOV-Omni-1-Mini` | Voice Agent | #15 | 75.0 | 63.7 | -11.3 |

## 4. Notable Qualitative Differences (Grounded Side-by-Side)

1. **[Tốt hơn rõ rệt — Chấm Evidence & Credibility sắc bén hơn, bắt lỗi thiếu eval / README mâu thuẫn]:**
   - `arxiv:2612.01594` (*Can a Voice Change Its Medium?*, `#3 -> #11`, `87.5 -> 66.2`, `-21.3`): `3.8-flash` chấm `5/5` Evidence dù không có đánh giá thính giác người; `4-neon` hạ xuống `3/5` vì chỉ rõ thiếu hoàn toàn MOS/ABX và tập đánh giá chính chỉ có 15-40 mẫu.
   - `hf-model:salesforce-sovereign-intelligence/SOV-Omni-1-Mini` (`#9 -> #15`, `75.0 -> 63.7`, `-11.3`): `4-neon` hạ Novelty (`4->3`) và Evidence (`4->3`) vì chỉ đúng kiến trúc kế thừa Ultravox và model card thiếu bảng so sánh baseline, ablation, cũng như đo latency/TTFT của reasoning router.
   - `gh:niruthiya04/echomind-voice-assistant` (`#43 -> #45`, `28.7 -> 11.2`, `-17.5`): `4-neon` hạ Credibility (`3->1`) vì vạch ra mâu thuẫn nghiêm trọng giữa badge `Apache-2.0` + Windows/PowerShell ở đầu README với mục `MIT License` + `Windows Planned / macOS Reference target` ở dưới, cùng tín hiệu bất thường 163 stars / 0 forks.
2. **[Tốt hơn rõ rệt — Độ sâu kỹ thuật & chi tiết tái lập]:**
   - `arxiv:2612.04940` (*CA2D*, `#21 -> #4`, `66.2 -> 75.0`): `4-neon` trích đầy đủ bộ tham số `(n_fft, hop_length)` cho cả 3 tần số `(510, 160)` / `(766, 240)` / `(1534, 480)` và chỉ thêm hạn chế mỗi bitrate vẫn cần model riêng theo `$\lambda$` mà `3.8-flash` bỏ sót.
   - `arxiv:2612.00514` (*LFM3 Technical Report*, `#4 -> #1`, `85.0 -> 85.0`): `4-neon` bắt được điểm tinh vi ở Evidence (`5->4`): thiếu MOS người cho TTS cuối, một số phép đo latency trộn serving engine (RIPL vs vLLM), và spoken tool calling dùng bộ nội bộ.
3. **[Trade-off / Mặt cần lưu ý — Phình độ dài +75% & hơi rộng tay ở `impact`]:**
   - Trung bình tổng ký tự summary tăng từ `4,601 -> 8,064` (`+75%`); các bài lớn như `arxiv:2612.00514` lên `14,995` ký tự (`2.57x`), riêng `tldr` lên tới `922` ký tự (gần gấp đôi `471` của bản cũ, dễ làm dày card feed UI dù schema ghi `2-3 sentences`).
   - `impact` tăng trung bình `+0.42` trong khi `evidence` giảm `-0.67`: ví dụ `arxiv:2612.04940` chưa mở mã nguồn/weights và chưa hỗ trợ streaming nhưng vẫn được `4/5` Impact & `4/5` Credibility, nhảy lên `#4` ngang điểm `75.0` với `arxiv:2612.05689` (Mahjong, có 4 human GENEA evals và 11 baselines).

## 5. Full 45-Item Table (sorted by New Rank)

| New# | Old# | Δ# | Item ID | Kind | Topic | Old | New | ΔScore | N/C/T/I/E Δ | Chars Old→New | Lat(s) | Prompt | Thoughts | Output | Status |
|---:|---:|---:|---|---|---|---:|---:|---:|---|---|---:|---:|---:|---:|---|
| 1 | 4 | +3 | `arxiv:2612.00514` | paper | Speech LLM | 85.0 | 85.0 | +0.0 | `+0/+0/+0/+1/-1` | 5838→14995 | 124.4 | 149,277 | 6,423 | 6,280 | ok |
| 2 | 1 | -1 | `arxiv:2612.01613` | paper | TTS | 91.3 | 80.0 | -11.3 | `-1/+0/+0/+0/-1` | 6148→12362 | 97.0 | 94,338 | 6,075 | 4,900 | ok |
| 3 | 10 | +7 | `arxiv:2612.01740` | paper | Speech Understanding | 75.0 | 75.0 | +0.0 | `+0/+0/+0/+1/-1` | 5460→9766 | 78.4 | 48,137 | 4,912 | 4,101 | ok |
| 4 | 21 | +17 | `arxiv:2612.04940` | paper | TTS | 66.2 | 75.0 | +8.8 | `+0/+1/+0/+1/+0` | 4464→9308 | 77.4 | 33,323 | 4,963 | 4,131 | ok |
| 5 | 13 | +8 | `arxiv:2612.05293` | paper | Speech Understanding | 70.0 | 75.0 | +5.0 | `+0/+0/+0/+1/+0` | 5068→8651 | 78.4 | 21,249 | 5,222 | 3,621 | ok |
| 6 | 11 | +5 | `arxiv:2612.05670` | paper | Speech LLM | 75.0 | 75.0 | +0.0 | `+0/+0/+0/+0/+0` | 6214→9886 | 102.9 | 44,180 | 6,070 | 3,654 | ok |
| 7 | 2 | -5 | `arxiv:2612.05689` | paper | TTS | 91.3 | 75.0 | -16.3 | `-1/+0/-1/+0/-1` | 6075→11076 | 84.1 | 67,694 | 5,043 | 4,334 | ok |
| 8 | 5 | -3 | `arxiv:2611.41621` | paper | Voice Agent | 80.0 | 71.2 | -8.8 | `+0/-1/+0/+0/-1` | 6105→10284 | 84.9 | 49,780 | 5,190 | 3,808 | ok |
| 9 | 7 | -2 | `arxiv:2612.04598` | paper | Voice Agent | 76.2 | 71.2 | -5.0 | `+0/+0/+0/+0/-1` | 5949→12174 | 83.6 | 28,545 | 4,162 | 4,370 | ok |
| 10 | 6 | -4 | `arxiv:2612.01296` | paper | Speech LLM | 80.0 | 70.0 | -10.0 | `+0/+0/+0/-1/-1` | 6246→10401 | 79.5 | 39,818 | 4,260 | 4,301 | ok |
| 11 | 3 | -8 | `arxiv:2612.01594` | paper | TTS | 87.5 | 66.2 | -21.3 | `-1/+0/-1/+0/-2` | 6396→13232 | 90.6 | 37,683 | 5,193 | 5,639 | ok |
| 12 | 15 | +3 | `gh:renakoni/voicebag` | repo | TTS | 66.2 | 65.0 | -1.2 | `-1/+0/+0/+1/+0` | 4377→7788 | 56.3 | 11,631 | 3,484 | 3,239 | ok |
| 13 | 19 | +6 | `arxiv:2612.01849` | paper | TTS | 66.2 | 65.0 | -1.2 | `-1/+0/+0/+1/+0` | 5575→8840 | 70.7 | 30,360 | 4,275 | 3,666 | ok |
| 14 | 8 | -6 | `arxiv:2612.02084` | paper | Voice Agent | 75.0 | 63.7 | -11.3 | `-1/+0/+0/+0/-1` | 4243→10535 | 80.5 | 26,010 | 5,194 | 3,879 | ok |
| 15 | 9 | -6 | `hf-model:salesforce-sovereign-intelligence/SOV-Omni-1-Mini` | model | Voice Agent | 75.0 | 63.7 | -11.3 | `-1/+0/+0/+0/-1` | 3302→6024 | 45.6 | 5,306 | 2,710 | 2,069 | ok |
| 16 | 12 | -4 | `arxiv:2612.05123` | paper | TTS | 70.0 | 63.7 | -6.3 | `-1/+0/-1/+1/+0` | 5387→7732 | 64.4 | 12,216 | 3,807 | 2,999 | ok |
| 17 | 24 | +7 | `hf-model:higurashi-ai/Haru-4B` | model | Voice Agent | 61.3 | 61.3 | +0.0 | `+0/+0/+0/+0/+0` | 3031→4818 | 30.9 | 2,914 | 1,691 | 1,785 | ok |
| 18 | 16 | -2 | `arxiv:2612.05410` | paper | TTS | 66.2 | 61.3 | -4.9 | `+0/+0/+0/+0/-1` | 5715→10706 | 90.7 | 29,440 | 5,769 | 4,027 | ok |
| 19 | 29 | +10 | `hf-model:Ekam/Libra-TTS` | model | TTS | 60.0 | 60.0 | +0.0 | `+0/+0/+0/+1/-1` | 3446→6323 | 48.4 | 5,633 | 3,205 | 2,757 | ok |
| 20 | 32 | +12 | `gh:marselnenaj/tiny-voca-de` | repo | TTS | 60.0 | 60.0 | +0.0 | `+0/+0/+0/+1/-1` | 4837→6119 | 46.8 | 8,360 | 2,294 | 2,703 | ok |
| 21 | 34 | +13 | `arxiv:2612.03513` | paper | Voice Agent | 60.0 | 60.0 | +0.0 | `+0/+0/+0/+0/+0` | 4181→8781 | 61.0 | 13,135 | 3,371 | 3,450 | ok |
| 22 | 23 | +1 | `hf-model:inworld/voice-isolator` | model | TTS | 65.0 | 58.8 | -6.2 | `-1/+0/+0/+0/+0` | 3255→6844 | 49.7 | 4,466 | 2,716 | 2,409 | ok |
| 23 | 14 | -9 | `arxiv:2612.05554` | paper | Voice Agent | 70.0 | 58.8 | -11.2 | `-1/+0/-1/+1/-1` | 4746→9717 | 67.8 | 23,063 | 3,756 | 3,347 | ok |
| 24 | 30 | +6 | `hf-model:sakasegawa/Haru-4B-GGUF` | model | Voice Agent | 60.0 | 57.5 | -2.5 | `-1/+1/+0/+1/-1` | 3630→6589 | 55.6 | 5,049 | 3,320 | 3,055 | ok |
| 25 | 38 | +13 | `gh:tarpetos/mimvox` | repo | TTS | 46.2 | 55.0 | +8.8 | `+0/+1/+0/+2/-1` | 3832→7595 | 56.3 | 11,590 | 3,149 | 2,729 | ok |
| 26 | 25 | -1 | `gh:threerocks/article2media` | repo | TTS | 61.3 | 55.0 | -6.3 | `-1/+0/+0/+1/-1` | 3913→6938 | 51.1 | 17,758 | 2,498 | 2,539 | ok |
| 27 | 36 | +9 | `hf-model:RightNowAI/duplex-v0` | model | Voice Agent | 50.0 | 55.0 | +5.0 | `+0/+0/+0/+1/+0` | 4264→6439 | 45.5 | 4,236 | 2,434 | 2,558 | ok |
| 28 | 35 | +7 | `hf-model:higurashi-ai/Haru-122B-A10B-Preview` | model | Voice Agent | 51.2 | 55.0 | +3.8 | `-1/+0/+0/+1/+1` | 3381→5634 | 43.3 | 4,350 | 2,767 | 2,120 | ok |
| 29 | 28 | -1 | `hf-model:higurashi-ai/Haru-122B-A10B-Preview-GGUF` | model | Voice Agent | 61.3 | 55.0 | -6.3 | `-1/+0/+0/+0/+0` | 4067→7340 | 51.9 | 5,073 | 2,613 | 2,795 | ok |
| 30 | 20 | -10 | `arxiv:2612.03229` | paper | Speech LLM | 66.2 | 55.0 | -11.2 | `-1/+0/+0/+0/-1` | 4756→9045 | 72.7 | 24,413 | 4,277 | 3,568 | ok |
| 31 | 17 | -14 | `arxiv:2612.01443` | paper | Speech LLM | 66.2 | 53.8 | -12.4 | `-1/+1/-1/+0/-1` | 5975→8849 | 60.5 | 13,025 | 3,057 | 3,521 | ok |
| 32 | 22 | -10 | `arxiv:2612.05671` | paper | TTS | 66.2 | 53.8 | -12.4 | `-1/+1/-1/+0/-1` | 5347→9027 | 68.5 | 16,948 | 4,119 | 3,704 | ok |
| 33 | 18 | -15 | `arxiv:2612.01470` | paper | Speech Understanding | 66.2 | 51.2 | -15.0 | `+0/+0/-1/+0/-2` | 4704→7801 | 65.9 | 14,621 | 4,543 | 3,088 | ok |
| 34 | 26 | -8 | `gh:yes999zc/home-mate` | repo | Voice Agent | 61.3 | 50.0 | -11.3 | `-1/+0/+0/+0/-1` | 5249→7713 | 62.2 | 12,144 | 3,913 | 3,040 | ok |
| 35 | 31 | -4 | `gh:jxlarrea/kiosk-satellite-ground-control` | repo | Voice Agent | 60.0 | 50.0 | -10.0 | `+0/+0/+0/+0/-2` | 4358→6776 | 52.4 | 9,555 | 3,332 | 2,556 | ok |
| 36 | 39 | +3 | `hf-model:TontaubeAI/TontaubeV1.1-int4` | model | TTS | 45.0 | 50.0 | +5.0 | `+0/+0/+0/+1/+0` | 4333→7345 | 49.4 | 5,252 | 3,007 | 2,642 | ok |
| 37 | 33 | -4 | `hf-model:cloud0day3/spero-1` | model | TTS | 60.0 | 50.0 | -10.0 | `+0/+0/+0/+0/-2` | 4181→6519 | 49.0 | 9,200 | 3,709 | 2,679 | ok |
| 38 | 27 | -11 | `gh:h4lo-void/bageo-call` | repo | Voice Agent | 61.3 | 45.0 | -16.3 | `-1/+0/-1/+0/-1` | 4077→6319 | 46.3 | 7,955 | 2,661 | 2,340 | ok |
| 39 | 37 | -2 | `gh:obiettivosalute/live-team-translation-in-gaming-cod-warzone` | repo | Speech Understanding | 50.0 | 43.8 | -6.2 | `-1/+0/+0/+1/-1` | 4673→6143 | 44.4 | 8,570 | 2,232 | 2,419 | ok |
| 40 | 41 | +1 | `gh:caprichooms/capricore` | repo | Voice Agent | 30.0 | 38.7 | +8.7 | `+0/+1/+0/+1/+0` | 4033→6112 | 41.7 | 6,735 | 2,161 | 2,379 | ok |
| 41 | 40 | -1 | `gh:syydaniel/kaikou` | repo | TTS | 31.2 | 31.2 | +0.0 | `+0/+0/-1/+1/+0` | 4220→5659 | 42.4 | 2,490 | 2,132 | 2,105 | ok |
| 42 | 45 | +3 | `gh:sunososobro-hub/tinglongwu` | repo | Speech Understanding | 20.0 | 25.0 | +5.0 | `+0/+0/+0/+1/+0` | 2701→3932 | 41.2 | 3,782 | 2,518 | 1,396 | ok |
| 43 | 44 | +1 | `gh:5235aa-web/pebble_companionchat` | repo | Voice Agent | 25.0 | 25.0 | +0.0 | `+0/+0/+0/+0/+0` | 3467→5061 | 38.8 | 5,719 | 2,112 | 2,005 | ok |
| 44 | 42 | -2 | `gh:suraj64x/voicebird` | repo | TTS | 30.0 | 20.0 | -10.0 | `+0/+0/-1/+0/-1` | 2473→4671 | 41.3 | 2,934 | 2,548 | 1,770 | ok |
| 45 | 43 | -2 | `gh:niruthiya04/echomind-voice-assistant` | repo | Voice Agent | 28.7 | 11.2 | -17.5 | `+0/-2/-1/-1/+0` | 3371→4995 | 47.5 | 4,959 | 2,839 | 1,771 | ok |
