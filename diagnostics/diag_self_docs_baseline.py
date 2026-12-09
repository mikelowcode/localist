"""
Ask the self-docs question set (diagnostics/self_docs_questions.json) to a
running Localist backend and record route, sources and answer per question.

PLAN_self_docs_wiki.md Phase 1 (baseline, pre-change wiki) and Phase 8
(rerun against the built-in docs). Read-only toward this repo; it does write
chat turns (and possibly episodes) into whatever DB the target backend uses,
so point it at a sandbox backend (LOCALIST_BACKEND_ROOT = a scratch copy), not
the live app, unless you mean to.

Each question gets its own fresh conversation_id, so answers don't lean on
earlier ones.

Usage:
    python diagnostics/diag_self_docs_baseline.py --out diagnostics/self_docs_baseline_<date>.json
    python diagnostics/diag_self_docs_baseline.py --ids A01,S07 --out /tmp/x.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent


def ask(client: httpx.Client, base: str, question: str) -> dict:
    conv = f"self-docs-{uuid.uuid4()}"
    t0 = time.monotonic()
    try:
        r = client.post(f"{base}/task", json={
            "instruction": question,
            "conversation_id": conv,
            "conversation_title": "self-docs baseline",
        })
        elapsed = time.monotonic() - t0
        r.raise_for_status()
        body = r.json()
    except Exception as exc:  # recorded, not raised: a failure is a finding
        return {"conversation_id": conv, "error": repr(exc),
                "elapsed_s": round(time.monotonic() - t0, 1)}
    md = body.get("metadata") or {}
    completion = md.get("completion") or {}
    return {
        "conversation_id": conv,
        "elapsed_s":       round(elapsed, 1),
        "status":          body.get("status"),
        "priority":        md.get("priority"),
        "agent":           md.get("agent"),
        "tools_fired":     md.get("tools_fired"),
        "fetch_rag":       md.get("fetch_rag"),
        "fetch_episodic":  md.get("fetch_episodic"),
        "grounded":        md.get("grounded"),
        "model":           completion.get("model"),
        "sources":         [s.get("path") or s.get("name") or s for s in body.get("sources") or []],
        "answer":          body.get("answer", ""),
        "error":           body.get("error"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8001")
    ap.add_argument("--questions", default=str(HERE / "self_docs_questions.json"))
    ap.add_argument("--ids", default="", help="comma-separated ids to run (default: all)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--label", default="")
    ap.add_argument("--strip-root", default="",
                    help="data root to replace with <sandbox>/ in recorded source paths")
    args = ap.parse_args()

    qs = json.loads(Path(args.questions).read_text())["questions"]
    if args.ids:
        wanted = set(args.ids.split(","))
        qs = [q for q in qs if q["id"] in wanted]

    out_path = Path(args.out)
    results = []
    with httpx.Client(timeout=600) as client:
        health = client.get(f"{args.base}/health").json()
        for i, q in enumerate(qs, 1):
            res = ask(client, args.base, q["question"])
            if args.strip_root:
                prefix = args.strip_root.rstrip("/") + "/"
                res["sources"] = [
                    s.replace(prefix, "<sandbox>/") if isinstance(s, str) else s
                    for s in res.get("sources") or []
                ]
            res.update({"id": q["id"], "set": q["set"], "question": q["question"],
                        "expected_page": q["expected_page"]})
            results.append(res)
            print(f"[{i}/{len(qs)}] {q['id']} P{res.get('priority')} "
                  f"tools={res.get('tools_fired')} rag={res.get('fetch_rag')} "
                  f"src={len(res.get('sources') or [])} {res.get('elapsed_s')}s "
                  f"{'ERR ' + str(res['error']) if res.get('error') else ''}", flush=True)
            # Written after every question so a crash keeps what's done.
            out_path.write_text(json.dumps({
                "label": args.label, "base": args.base,
                "ran_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "health": {k: health.get(k) for k in ("backend", "chat_model",
                           "active_embedding_model_name", "active_embedding_backend")},
                "results": results,
            }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
