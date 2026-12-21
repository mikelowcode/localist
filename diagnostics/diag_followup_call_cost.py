"""
diag_followup_call_cost.py — what a model call for follow-up suggestions
costs, and what it proposes (PLAN_followup_suggestions.md, Phase B, step 1).

Read-only live measurement: for each assistant reply in a copy of the app
database, sends one short completion to a running Ollama model with the
question, the answer (cut to about 1,500 tokens) and the titles of that
turn's results, asking for 3 likely follow-ups. Records wall time, prompt and
output tokens, and the raw lines, as JSON Lines. Nothing is written to the
database.

Usage (pass a COPY of the database, never the live one):
    python diagnostics/diag_followup_call_cost.py <db copy> <model> <out.jsonl> \
        [--since "YYYY-MM-DD HH:MM"] [--gap 40]

A slow or odd result is the finding; don't edit this script to improve it.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import time

from localist.ollama_runtime_client import OllamaRuntimeClient

ANSWER_CHARS = 6000          # about 1,500 tokens
MAX_TITLES = 10

SYSTEM = (
    "You suggest what the user is most likely to type next in a chat with Localist, an assistant that "
    "can search the web, the news, Hacker News, GitHub and Wikipedia, read web pages, and answer from "
    "the conversation.\n"
    "Write exactly 3 follow-ups the user would plausibly send next, one per line, in the user's own "
    "voice, at most 12 words each. Make them specific to the names, stories or items in the answer.\n"
    "When one needs a tool, start it with one of: \"Do a web search for\", \"Find news about\", "
    "\"Search Hacker News for\", \"Search Wikipedia for\", \"Tell me more about\" followed by an exact "
    "title from the results.\n"
    "No numbering, quotes or explanations. Nothing the assistant can't do: no reminders, email, images, "
    "purchases or files."
)


def build_prompt(question: str, answer: str, titles: list[str]) -> str:
    parts = [f"Question: {question.strip()}", f"Answer: {answer.strip()[:ANSWER_CHARS]}"]
    if titles:
        parts.append("Results shown:\n" + "\n".join(f"- {t}" for t in titles[:MAX_TITLES]))
    return "\n\n".join(parts)


def turns(db_path: str, since: str) -> list[dict]:
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    rows = db.execute(
        "SELECT role, content, metadata_json FROM chat_turns "
        "WHERE created_at > strftime('%s', ?, 'utc') ORDER BY created_at", (since,),
    ).fetchall()
    out, question = [], None
    for row in rows:
        if row["role"] == "user":
            question = row["content"]
            continue
        meta = json.loads(row["metadata_json"] or "{}")
        if question is None or meta.get("route") in ("setup_help", "docs", "setup_help_no_model"):
            continue
        titles = []
        for step in meta.get("workflow_steps") or []:
            for line in str(step.get("result", "")).splitlines():
                if line.startswith("• "):
                    titles.append(line[2:].split(" — ")[0].strip())
        out.append({"question": question, "answer": row["content"], "titles": titles,
                    "tools": meta.get("tools_fired") or []})
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("db")
    ap.add_argument("model")
    ap.add_argument("out")
    ap.add_argument("--since", default="2026-12-20 13:14")
    ap.add_argument("--gap", type=float, default=40.0)
    args = ap.parse_args()

    client = OllamaRuntimeClient(chat_model=args.model, keep_alive="1m", stream_timeout=120.0)
    with open(args.out, "w") as out:
        for i, turn in enumerate(turns(args.db, args.since)):
            if i:
                time.sleep(args.gap)
            prompt = build_prompt(turn["question"], turn["answer"], turn["titles"])
            started = time.time()
            try:
                text, error = client.infer(prompt=prompt, system=SYSTEM, max_tokens=120, temperature=0.3,
                                           label="followup_probe"), None
            except Exception as exc:          # the failure is part of the finding
                text, error = "", str(exc)
            record = {
                "model": args.model, "question": turn["question"], "tools": turn["tools"],
                "secs": round(time.time() - started, 2), "completion": client.last_completion,
                "prompt_chars": len(prompt) + len(SYSTEM), "lines": [l for l in text.splitlines() if l.strip()],
                "error": error,
            }
            out.write(json.dumps(record) + "\n")
            out.flush()
            print(f"[{args.model}] {record['secs']:5.1f}s  {turn['question'][:60]!r} -> {record['lines']}", flush=True)


if __name__ == "__main__":
    main()
