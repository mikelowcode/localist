"""
Local history budget probe (PLAN_followups_and_history.md, Phase A, 2026-12-19).

Question: how much does chat history cost the local model in time to first
token? Today the local tier keeps 300 tokens of history (context_profile's
floor, since local Ollama reports no max_model_len); the plan raises it to
a ceiling (default 4,000) and this sets that default from measurement.

For each history size it sends a prompt shaped like a real Localist turn to
Ollama /api/chat, streamed, and records time to first token plus Ollama's
own prompt_eval_count / prompt_eval_duration:

  - system: ~1,100 tokens (identity + persona size, unchanged across calls)
  - user:   ~1,000 tokens of other slots + N tokens of history + a question

Two cases per size:
  cold — a nonce at the start of the user message, so only the system
         prompt can come from Ollama's prompt cache: the whole history is
         prefilled (worst case: today history sits after the tool slots,
         which change every turn);
  warm — the same prompt again with a different question at the end, so
         everything before the question is a cached prefix (best case).

Read-only. Talks to a local Ollama only; keep_alive 1m so the model leaves
RAM a minute after the run. Text is neutral filler, no user data.

Usage (backend venv):
  python diagnostics/diag_local_history_budget.py [--model gemma4:12b-mlx]
      [--sizes 300,2000,4000,8000] [--reps 3] [--out results.json]
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
import uuid

import requests

OLLAMA = "http://localhost:11434"

_SENTENCES = (
    "The committee reviewed the quarterly figures and asked for a revised forecast. ",
    "Several analysts noted that shipping costs had eased since the spring. ",
    "A new storage format promises faster reads for large archives. ",
    "The city council approved funding for two additional bus routes. ",
    "Researchers published a dataset of annotated satellite images. ",
    "The release adds support for three more languages and fixes a crash on startup. ",
    "Officials said the bridge repairs would finish ahead of schedule. ",
    "The team described the change as a small but welcome improvement. ",
)


def filler(tokens: int) -> str:
    """About `tokens` tokens of plain prose (≈4 chars per token)."""
    out, i = [], 0
    while sum(len(s) for s in out) < tokens * 4:
        out.append(_SENTENCES[i % len(_SENTENCES)])
        i += 1
    return "".join(out)


def history_block(tokens: int) -> str:
    """Alternating user/agent turns adding up to about `tokens` tokens."""
    turns, used, n = [], 0, 1
    while used < tokens:
        q = f"Turn -{n} [user]: Tell me more about item {n}.\n"
        a = f"Turn -{n} [agent]: " + filler(min(350, tokens - used)) + "\n"
        turns.append(q + a)
        used += (len(q) + len(a)) // 4
        n += 1
    return "[WORKING MEMORY]\n" + "".join(reversed(turns))


def one_call(model: str, system: str, user: str) -> dict:
    t0 = time.perf_counter()
    ttft = None
    final: dict = {}
    with requests.post(
        f"{OLLAMA}/api/chat",
        json={
            "model": model, "stream": True, "keep_alive": "1m", "think": False,
            "options": {"num_predict": 24, "temperature": 0},
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
        },
        stream=True, timeout=600,
    ) as resp:
        resp.raise_for_status()
        for line in resp.iter_lines():
            if not line:
                continue
            chunk = json.loads(line)
            if ttft is None and (chunk.get("message") or {}).get("content"):
                ttft = time.perf_counter() - t0
            if chunk.get("done"):
                final = chunk
    return {
        "ttft_s":           round(ttft if ttft is not None else time.perf_counter() - t0, 3),
        "prompt_eval_count": final.get("prompt_eval_count"),
        "prompt_eval_s":    round((final.get("prompt_eval_duration") or 0) / 1e9, 3),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="gemma4:12b-mlx")
    ap.add_argument("--sizes", default="300,2000,4000,8000")
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    system = "You are a helpful local assistant.\n" + filler(1100)
    other_slots = "[TOOL RESULTS]\n" + filler(1000)

    # Load the model and cache the system prompt before measuring.
    one_call(args.model, system, "Say ready.")

    rows = []
    for size in [int(s) for s in args.sizes.split(",")]:
        hist = history_block(size)
        for rep in range(args.reps):
            nonce = f"[request {uuid.uuid4()}]\n"
            base = nonce + other_slots + "\n" + hist + "\n"
            cold = one_call(args.model, system, base + "Question: summarise the last answer.")
            warm = one_call(args.model, system, base + "Question: what was the first item about?")
            rows.append({"history_tokens": size, "rep": rep, "cold": cold, "warm": warm})
            print(f"history={size:>5}  rep={rep}  cold ttft={cold['ttft_s']:>6}s "
                  f"(eval {cold['prompt_eval_count']} tok, {cold['prompt_eval_s']}s)  "
                  f"warm ttft={warm['ttft_s']:>6}s (eval {warm['prompt_eval_count']} tok)",
                  flush=True)

    print("\nmedian time to first token (s):")
    print(f"{'history':>8} {'cold':>8} {'warm':>8} {'cold prompt tok':>16}")
    summary = []
    for size in sorted({r["history_tokens"] for r in rows}):
        rs = [r for r in rows if r["history_tokens"] == size]
        cold = statistics.median(r["cold"]["ttft_s"] for r in rs)
        warm = statistics.median(r["warm"]["ttft_s"] for r in rs)
        tok = statistics.median(r["cold"]["prompt_eval_count"] or 0 for r in rs)
        summary.append({"history_tokens": size, "cold_ttft_s": cold, "warm_ttft_s": warm,
                        "cold_prompt_eval_tokens": tok})
        print(f"{size:>8} {cold:>8.2f} {warm:>8.2f} {tok:>16.0f}")

    if args.out:
        with open(args.out, "w") as fh:
            json.dump({"model": args.model, "rows": rows, "summary": summary}, fh, indent=2)


if __name__ == "__main__":
    main()
