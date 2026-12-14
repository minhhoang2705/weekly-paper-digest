# Triage Validation: Old vs New TTS & Voice AI Scope (`gemini-3.5-flash-lite`)

- **Candidate pool (W50 window + existing 45 W50 items, read-only):** `154` union candidates (`old_prefilter=150`, `new_prefilter=151`, `only_in_old=3`, `only_in_new=4`).
- **End-to-end kept (prefilter + triage):** Old `103` → New `82` (`79` kept by both, **`24` dropped**, **`3` newly kept**).
- **Existing 45 W50 items (`data/2026-W50.json`):** Old kept `42` → New kept `37` e2e (`39` prompt-only), **`5` dropped**.
- **Broad RSS vendor check (OpenAI, Google Research, DeepMind, Microsoft Research, NVIDIA, AWS, Apple, HF Blog):** `29/29` generic/non-speech/ASR-only posts dropped (`100%`).
- **Timing:** Old triage `6.44s`, New triage `8.65s`.

## Dropped Examples (kept by old → dropped by new)

| Item ID | Kind | Old Topic (Promise) | New Drop Reason | Title |
|---|---|---|---|---|
| `arxiv:2611.39519` | paper | Speech LLM (3) | dropped: generic omni-modal LLM visual/audio token compression method | Omni-modal Compression can be Surprisingly Simple |
| `arxiv:2611.41267` | paper | Speech LLM (3) | dropped: audio-language model evaluation study on positional bias | Where You Put It Matters: Characterizing Positional Sensitivity in Large Audio L |
| `arxiv:2611.41298` | paper | Speech Understanding (2) | dropped: code-based audio-video editing benchmark for multimodal agents | AVCodeEdit: Benchmarking Coding Agents on Audio-Video Editing |
| `arxiv:2611.41580` | paper | Voice Agent (3) | dropped: generic multi-session omni-modal agent memory benchmark | OmniMemBench: Towards Scalable Evaluation of Long-Term Omni-Modal Agent Memory |
| `arxiv:2612.00731` | paper | Speech Understanding (2) | dropped: self-supervised speech representation learning / SSL pre-training | Auto-BiRQ: Automatic Self-Label Selection Bilevel Random Quantization for Speech |
| `arxiv:2612.01053` | paper | TTS (3) | dropped: deepfake detection and speaker attribution study focused on short vocalizations | Do Fillers Reveal Generator Fingerprints? Shared Traces, Condition Shift and Tra |
| `arxiv:2612.01164` | paper | Speech Understanding (2) | dropped: linguistic analysis and diagnostic probing of speech SSL representations | Recoverability Is Not Rule Learning: A Diagnostic Framework for Phonological Pro |
| `arxiv:2612.01391` | paper | Voice Agent (2) | dropped: low-signal hardware SoC implementation for keyword spotting | EchoChat: An Intelligent Audio SoC Featuring an Ultra-Low Latency, Low-Power Key |
| `arxiv:2612.01856` | paper | Speech Understanding (3) | dropped: generic LLM news | DEBISS-eval: Expert-Annotated Assessment of Brazilian Portuguese Debate Data for |
| `arxiv:2612.01910` | paper | Speech Understanding (3) | dropped: speaker verification alone | Noise Disentanglement via Cross-Reconstruction for Noise-Robust Speaker Verifica |

## Newly Kept Examples (missed/dropped by old → kept by new)

| Item ID | Kind | Source | New Topic (Promise) | Reason | Title |
|---|---|---|---|---|---|
| `gh:cordstafftitle/ai-voice-changer` | repo | new-kw/gh | TTS (1) | Portable Windows real-time voice changer using local voice conversion | cordstafftitle/ai-voice-changer |
| `gh:taocrypt/micmask` | repo | new-kw/gh | TTS (3) | Real-time on-device voice conversion software using RVC inference on mobile | Taocrypt/MicMask |
| `pwc:134250` | paper | prompt-flip | Voice Agent (3) | Introduces real-time speech recognition models featuring end-of-turn detection and speaker diarization for agentic applications. | Voxtral Transcribe 3: Under the hood. |
