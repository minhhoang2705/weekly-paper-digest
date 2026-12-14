# W50 Prompt Tightening & Stability Test (`run_A` vs `run_B` on `gemini-4-neon`, effort `medium`)

- **Official run selected for W50 merge:** `run_B` (`45/45 OK`, `0` errors; `run_A` had `1` transient network `RemoteProtocolError` on `arxiv:2612.01613`, `0` parse errors).

## 1. Stability (`run_A` vs `run_B`, 44 common OK items)

| Metric | Value |
|---|---:|
| Pearson (total score) | **0.9739** |
| Spearman (total / rank order) | **0.9529** / **0.9536** |
| Exact total score match | **29 / 44 (65.9%)** |
| MAE (total score, 0-100) / Max |Δ| | **1.82** / 11.2 |
| Mean |Δrank| (44 common) | **2.50** |
| Top 10 overlap A vs B (raw / 44-common) | **8/10** / **9/10** |

### Per-criterion A vs B Agreement

| Criterion | Exact Match % | Within ±1 % | MAE |
|---|---:|---:|---:|
| Novelty | 90.9% | 100.0% | 0.091 |
| Credibility | 90.9% | 100.0% | 0.091 |
| Technical | 88.6% | 100.0% | 0.114 |
| Impact | 100.0% | 100.0% | 0.000 |
| Evidence | 88.6% | 100.0% | 0.114 |

## 2. Run A & Run B Metrics vs Old Live (`gemini-3.8-flash`)

| Metric | `run_A` (44/45 OK) | `run_B` (45/45 OK, Official) |
|---|---:|---:|
| Wall-clock runtime | 904.16s (mean 59.0s) | 930.07s (mean 60.7s) |
| Tokens (Prompt / Thoughts / Output / **Total**) | 898,830 / 167,588 / 114,228 / **1,180,646** | 993,401 / 189,432 / 117,433 / **1,300,266** |
| Parse / API / Quota errors | 0 / 1 / 0 | 0 / 0 / 0 |
| `audit_math.mjs` spans / errors | 524 / 0 | 626 / 0 |
| Mean score vs old (`61.55`) | 56.98 (-3.89) | 57.38 (-4.17) |
| Pearson / Spearman vs old | 0.8812 / 0.8211 | 0.8949 / 0.8336 |
| Top 10 overlap vs old live | 7/10 | 8/10 |
| Avg `tldr` length (old `409.2`) | 426.7 (+4.3%) | 437.1 (+6.8%) |
| Avg total summary chars (old `4,601.4`) | 6,438.3 (+41.0%) | 6,435.8 (+39.9%) |

## 3. Top 10 Before (`gemini-3.8-flash`) vs After (`run_B` Official Live)

| New# | Item ID | Old# | Old Score | Run A | Run B (Live) | Change |
|---:|---|---:|---:|---:|---:|---|
| #1 | `arxiv:2612.00514` | #4 | 85.0 | 90.0 | 90.0 | stayed |
| #2 | `arxiv:2612.05689` | #2 | 91.3 | 70.0 | 75.0 | stayed |
| #3 | `arxiv:2612.01613` | #1 | 91.3 | ERR | 75.0 | stayed |
| #4 | `arxiv:2612.05293` | #13 | 70.0 | 75.0 | 75.0 | ENTERED |
| #5 | `arxiv:2612.01594` | #3 | 87.5 | 71.2 | 71.2 | stayed |
| #6 | `arxiv:2612.04598` | #7 | 76.2 | 71.2 | 71.2 | stayed |
| #7 | `arxiv:2611.41621` | #5 | 80.0 | 70.0 | 70.0 | stayed |
| #8 | `arxiv:2612.01296` | #6 | 80.0 | 70.0 | 70.0 | stayed |
| #9 | `arxiv:2612.01740` | #10 | 75.0 | 70.0 | 70.0 | stayed |
| #10 | `arxiv:2612.04940` | #21 | 66.2 | 66.2 | 70.0 | ENTERED |

### Dropped from Top 10

- `arxiv:2612.02084`: Old `#8` (75.0) → New `#12` (68.8)
- `hf-model:salesforce-sovereign-intelligence/SOV-Omni-1-Mini`: Old `#9` (75.0) → New `#17` (63.7)
