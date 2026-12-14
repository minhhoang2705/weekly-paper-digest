from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import ValidationError

from weekly_paper_digest.config import load_config
from weekly_paper_digest.llm import _thinking_config, pdf_part
from weekly_paper_digest.models import CRITERIA, Item
from weekly_paper_digest.ranking import weighted_total
from weekly_paper_digest.stages import Analysis, Criterion, _analysis_system, _signals

load_dotenv(".env")

ROOT = Path.cwd()
TRIAL_DIR = ROOT / "state" / "analyses_neon_trial"
CACHE_DIR = TRIAL_DIR / "_ft_cache"


def slug_for(item_id: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", item_id.lower()).strip("-")[:80]
    return f"{base}-{hashlib.sha1(item_id.encode()).hexdigest()[:8]}"


def _is_quota_or_rate_limit(exc: Exception) -> bool:
    txt = f"{type(exc).__name__}: {exc}".lower()
    return any(tok in txt for tok in ("429", "resource_exhausted", "rate limit", "quota", "too many requests"))


def _finish_reason(resp) -> str:
    try:
        return str(resp.candidates[0].finish_reason)
    except (AttributeError, IndexError, TypeError):
        return "unknown"


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def run_pass(run_name: str, out_dir: Path, client: genai.Client, cfg, raw_items: list[dict]) -> dict:
    items_dir = out_dir / "items"
    items_dir.mkdir(parents=True, exist_ok=True)
    model = cfg.models["analyze"]
    thinking_level = cfg.thinking_levels.get("analyze")
    system = _analysis_system(cfg)
    thinking_cfg = _thinking_config(thinking_level)
    total_n = len(raw_items)
    print(f"=== Starting {run_name} on model={model} thinking_level={thinking_level} items={total_n} ===", flush=True)

    lock = threading.Lock()
    stop_event = threading.Event()
    state = {
        "done": 0,
        "ok": 0,
        "parse_errors": 0,
        "api_errors": 0,
        "quota_errors": 0,
        "consecutive_api_errors": 0,
        "aborted_reason": None,
    }
    t_start = time.perf_counter()

    def process_one(idx: int, raw: dict) -> dict:
        item = Item.from_json(raw)
        slug = slug_for(item.id)
        out_path = items_dir / f"{slug}.json"
        if out_path.exists():
            existing = json.loads(out_path.read_text(encoding="utf-8"))
            if existing.get("status") == "ok":
                with lock:
                    state["done"] += 1
                    state["ok"] += 1
                    print(f"[{run_name} {state['done']:2d}/{total_n}] CACHED OK {item.id} total={existing.get('total')}", flush=True)
                return existing

        if stop_event.is_set():
            return {"id": item.id, "slug": slug, "status": "aborted", "error": state["aborted_reason"]}

        if idx < 3:
            time.sleep(idx * 0.6)

        meta = json.loads((CACHE_DIR / f"{slug}.meta.json").read_text(encoding="utf-8"))
        authors_str = ", ".join(item.authors[:15]) or "unknown"
        sources_str = ", ".join(item.sources)
        code_str = item.code_url or "none listed"
        header = (
            f"Kind: {item.kind}\nTopic: {item.topic}\nTitle: {item.title}\nURL: {item.url}\n"
            f"Authors/owner: {authors_str}\n"
            f"Sources: {sources_str}\nSignals: {_signals(item)}\n"
            f"Code: {code_str}\n"
        )
        mode = meta["ft_mode"]
        if mode == "pdf":
            pdf_bytes = (CACHE_DIR / f"{slug}.pdf").read_bytes()
            contents = [pdf_part(pdf_bytes), header + "The attached PDF is the full document."]
            ft_label, ft_ok = meta["ft_label"], True
        elif mode == "text":
            txt = (CACHE_DIR / f"{slug}.txt").read_text(encoding="utf-8")
            contents = [header + "Full document:\n" + txt]
            ft_label, ft_ok = meta["ft_label"], True
        else:
            contents = [header + "Only the abstract/description is available:\n" + item.abstract]
            ft_label, ft_ok = "abstract/mô tả (không lấy được full-text)", False

        t0 = time.perf_counter()
        resp = None
        api_err = None
        for attempt in range(2):
            if stop_event.is_set():
                return {"id": item.id, "slug": slug, "status": "aborted", "error": state["aborted_reason"]}
            try:
                resp = client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        system_instruction=system,
                        response_mime_type="application/json",
                        response_schema=Analysis,
                        thinking_config=thinking_cfg,
                        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                    ),
                )
                api_err = None
                break
            except Exception as exc:  # noqa: BLE001
                api_err = exc
                if _is_quota_or_rate_limit(exc):
                    with lock:
                        state["quota_errors"] += 1
                        q_cnt = state["quota_errors"]
                    if q_cnt >= 2 or attempt == 1:
                        with lock:
                            state["aborted_reason"] = f"Rate limit / quota hit ({q_cnt}x): {type(exc).__name__}: {exc}"
                            stop_event.set()
                        break
                    print(f"  [{run_name}] WARN 429 on {item.id}, cooling down 12s once...", flush=True)
                    time.sleep(12)
                else:
                    break

        dt = round(time.perf_counter() - t0, 2)
        rec: dict = {
            "run": run_name,
            "id": item.id,
            "slug": slug,
            "kind": item.kind,
            "topic": item.topic,
            "title": item.title,
            "analyzed_week": raw.get("analyzed_week"),
            "old_total": raw.get("total"),
            "old_rank": raw.get("rank"),
            "model": model,
            "thinking_level": thinking_level,
            "fulltext_source": ft_label,
            "fulltext": ft_ok,
            "latency_s": dt,
            "model_version": None,
            "finish_reason": None,
            "usage_metadata": None,
            "status": "api_error",
            "error": None,
            "parse_error": None,
            "summary": None,
            "scores": None,
            "reasons": None,
            "total": None,
        }

        if api_err is not None or resp is None:
            rec["status"] = "api_error"
            rec["error"] = f"{type(api_err).__name__}: {api_err}" if api_err else "No response"
            _write_json(out_path, rec)
            with lock:
                state["done"] += 1
                state["api_errors"] += 1
                state["consecutive_api_errors"] += 1
                if state["consecutive_api_errors"] >= 3 and not stop_event.is_set():
                    state["aborted_reason"] = f"3 consecutive API errors; last={rec['error']}"
                    stop_event.set()
                err_short = (rec["error"] or "")[:140]
                print(f"[{run_name} {state['done']:2d}/{total_n}] API_ERR {item.id} ({dt:.1f}s): {err_short}", flush=True)
            return rec

        rec["model_version"] = getattr(resp, "model_version", None)
        rec["finish_reason"] = _finish_reason(resp)
        um = getattr(resp, "usage_metadata", None)
        if um is not None:
            rec["usage_metadata"] = um.model_dump(exclude_none=True)

        parsed: Analysis | None = None
        parse_err: str | None = None
        try:
            if isinstance(resp.parsed, Analysis):
                parsed = resp.parsed
            elif resp.text:
                parsed = Analysis.model_validate_json(resp.text)
            else:
                parse_err = f"Empty response text (finish={rec['finish_reason']})"
        except (ValidationError, ValueError, TypeError) as exc:
            parse_err = f"{type(exc).__name__}: {exc}"

        if parsed is None:
            rec["status"] = "parse_error"
            rec["parse_error"] = parse_err
            rec["raw_text_preview"] = (getattr(resp, "text", None) or "")[:500]
            _write_json(out_path, rec)
            with lock:
                state["done"] += 1
                state["parse_errors"] += 1
                state["consecutive_api_errors"] = 0
                print(f"[{run_name} {state['done']:2d}/{total_n}] PARSE_ERR {item.id} ({dt:.1f}s): {str(parse_err)[:140]}", flush=True)
            return rec

        scores: dict[str, int] = {}
        reasons: dict[str, str] = {}
        for c in CRITERIA:
            crit: Criterion = getattr(parsed.scores, c)
            scores[c] = max(1, min(5, crit.score))
            reasons[c] = crit.reason
        total = weighted_total(scores, cfg.weights)

        rec["status"] = "ok"
        rec["summary"] = parsed.summary.model_dump()
        rec["scores"] = scores
        rec["reasons"] = reasons
        rec["total"] = total
        _write_json(out_path, rec)

        um_d = rec["usage_metadata"] or {}
        pt = um_d.get("prompt_token_count", 0)
        tt = um_d.get("thoughts_token_count", 0)
        ct = um_d.get("candidates_token_count", 0)
        old_t = raw.get("total")
        s_chars = sum(len(str(v)) if not isinstance(v, list) else sum(len(str(x)) for x in v) for v in rec["summary"].values())
        with lock:
            state["done"] += 1
            state["ok"] += 1
            state["consecutive_api_errors"] = 0
            print(
                f"[{run_name} {state['done']:2d}/{total_n}] OK {item.id} old={old_t} -> new={total} "
                f"({dt:.1f}s | chars={s_chars} | tok p={pt} th={tt} out={ct})",
                flush=True,
            )
        return rec

    with ThreadPoolExecutor(max_workers=3) as pool:
        futs = [pool.submit(process_one, idx, raw) for idx, raw in enumerate(raw_items)]
        for f in as_completed(futs):
            f.result()

    wall_s = round(time.perf_counter() - t_start, 2)
    summary = {
        "run": run_name,
        "model": model,
        "thinking_level": thinking_level,
        "total_items": total_n,
        "wall_seconds": wall_s,
        "ok": state["ok"],
        "parse_errors": state["parse_errors"],
        "api_errors": state["api_errors"],
        "quota_errors": state["quota_errors"],
        "aborted_reason": state["aborted_reason"],
    }
    _write_json(out_dir / "run_summary.json", summary)
    print(f"DONE {run_name}:", json.dumps(summary, ensure_ascii=False), flush=True)
    return summary


def main() -> None:
    cfg = load_config(ROOT / "config.yaml")
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY not set")
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=300_000,
            retry_options=types.HttpRetryOptions(
                attempts=2,
                initial_delay=3,
                max_delay=15,
                http_status_codes=[408, 500, 502, 503, 504],
            ),
        ),
    )
    raw_run = json.loads((ROOT / "data" / "2026-W50.json").read_text(encoding="utf-8"))
    raw_items = raw_run["items"]

    sum_a = run_pass("run_A", TRIAL_DIR / "run_A", client, cfg, raw_items)
    if sum_a["aborted_reason"]:
        print("Aborting before run_B due to run_A abort:", sum_a["aborted_reason"], flush=True)
        return
    sum_b = run_pass("run_B", TRIAL_DIR / "run_B", client, cfg, raw_items)
    _write_json(TRIAL_DIR / "stability_runs_summary.json", {"run_A": sum_a, "run_B": sum_b})
    print("ALL STABILITY RUNS COMPLETE!", flush=True)


if __name__ == "__main__":
    main()
