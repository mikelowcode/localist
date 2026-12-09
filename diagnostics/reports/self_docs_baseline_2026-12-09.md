# Self-docs baseline (PLAN_self_docs_wiki.md, Phase 1), 2026-12-09

**What was run:** the 35 questions in `diagnostics/self_docs_questions.json` (20 architecture,
15 setup), each in its own new conversation, using `diagnostics/diag_self_docs_baseline.py`. The
backend was the source tree at ebffbf4 (= v0.1.9), pointed at a **sandbox copy** of the live data
(`LOCALIST_BACKEND_ROOT`, copied from the Phase 1 backup) with the packaged app's `.env`:
Ollama hybrid, gemma4:12b-mlx (every answer stayed local; none passed the 4,000-token cap),
embeddinggemma embeddings. All 35 answers were from gemma4:12b-mlx. Raw results are in
`diagnostics/self_docs_baseline_2026-12-09.json`.

**Live data untouched:** the real DB's mtime and size were identical before and after the run. The
sandbox gained 72 chat turns and 1 episode.

**Backup:** `~/Library/Application Support/Localist/backups/self-docs-2026-12-09/`
(wiki/, raw/, `localist_memory.db` via SQLite online backup, integrity ok: 16 docs, 81 episodes,
243 chat turns; the app `.env` as `app.env`).

## Routing

| Route | Count | Questions |
|---|---|---|
| P4 corpus (RAG) | 19 | A01, A03–A10, A13, A14, A18, S02, S04, S05, S09, S10, S12, S14 |
| P6 direct | 13 | A02, A11, A12, A15, A17, A19, A20, S01, S06, S07, S11, S13, S15 |
| P3 web_search | 3 | A16, S03, S08 |

P4 fires either on a wiki/vault keyword or when the top document's relevance clears the model's
cutoff (`_priority4_corpus`, path B). Today, many self-questions find nothing relevant enough and
fall to P6, where the model answers from episodes and general knowledge.

## Scores (read by hand against expected_facts)

| | Correct | Partial | Wrong / no answer |
|---|---|---|---|
| Architecture (20) | 0 | 5 (A01, A03, A08, A14, A18) | 15 |
| Setup (15) | 1 (S15) | 6 (S01, S02, S05, S07, S09, S14) | 8 |

## What goes wrong, and why

1. **Out-of-date pages, used with confidence.** A06 and S02 list "Azure AI Foundry" and miss
   OpenRouter. A10 and S04 describe the retired MLX `embedding_engine.py`. S14 names `lora_memory.db`.
   A14 calls the assistant "LORA" and lists the June tool set. The new pages fix this directly.
2. **No page covers the topic.** P4 was asked about priorities (A04), slash commands (A05), hybrid
   inference (A07), the graph (A13); the retrieved pages don't mention them. The model either says
   so (A04, A05) or makes things up (A07, A13).
3. **Name collision on web search.** A16 ("What is the Feed in Localist?") went to web search and
   answered about an unrelated events-calendar product also called Localist. S03 and S08 searched
   the web too and found nothing relevant. **Questions about the app itself should not go to web
   search.** This is the case for Phase 5's setup/self rule.
4. **Stale episodes fill the gap at P6.** A02, A11, A19 and A20 answered from episodic memory
   ("oMLX, Ollama, and Foundry Local", "the user is the architect") and general knowledge. A19 (design
   principles) didn't even retrieve the Design Philosophy page. Phase 7 matters.
5. **Generic answers to setup questions.** S06 ("data lives in the project directory"), S13
   ("git pull"), and S11 (blames a text-only model; the real cause is Apple Vision / a vision
   model) answer for a developer checkout, not the packaged app.

## Notes for later phases

- **Phase 2:** the sandbox needed hand repair. The copied DB's `document_index` and `graph_nodes`
  rows carried real paths, so the sandbox indexed every file a second time under its own path
  (32 rows, with persona loaded from the real path). That's the same duplicate-path problem the
  `builtin://` logical paths are designed to avoid. It confirms the design.
- **Phase 4:** the app's web search provider is **Brave** (`web_search_provider=Brave Search` in
  the persona log), not LangSearch. Fix S03's expected facts and any page that says LangSearch
  only. Check which providers the Settings UI offers.
- **Phase 5:** rerun the setup set once the built-in docs are indexed before deciding on the rule.
  Path B may pick up several of today's P6 questions by score alone. The web-search collision
  (A16, S03, S08) won't fix itself, because P3 runs before P4.

## Rerun on gemma4:31b-cloud (the baseline Phase 8 compares against)

The user moved test runs off the local 12B, so the baseline was rerun on **gemma4:31b-cloud**
with hybrid off, on a clean sandbox rebuilt from the Phase 1 backup. This time the copied DB's
paths were rewritten to the sandbox before startup, so there were no duplicate rows (16 documents
indexed). The code was the Phase 2 code with no built-in pages yet (`builtin=0`), so the docs were
the same as the 12B run. Results: `diagnostics/self_docs_baseline_31b_2026-12-09.json`.
All 35 answers came from gemma4:31b-cloud (1–3 s each). The live DB was unchanged.

**Routing: identical to the 12B run, question for question** (P4 ×19, P6 ×13, P3 web search ×3).
Routing doesn't depend on the chat model, so this was expected.

| | Correct | Partial | Wrong / no answer |
|---|---|---|---|
| Architecture (20) | 0 | 5 (A01, A03, A08, A14, A18) | 15 |
| Setup (15) | 2 (S01, S15) | 5 (S02, S05, S06, S07, S09) | 8 |

**What changes with the bigger model:** fewer invented answers. Where the 12B made something up
(A07 hybrid inference, A13 concept graph), the 31B mostly says it doesn't know: A04, A05, A11, A12,
A13, A17 and A20 are honest misses, and A16 notices that the web results are about "a completely
different product". It still repeats out-of-date pages confidently (A06 Foundry, A10 and S04 MLX
`embedding_engine.py`, S14 `lora_memory.db`, S13 "git pull"). S01 (Open Anyway) is correct from
general knowledge. S06 guesses `~/Library/Application Support/` but can't confirm it. The diagnosis
in the 12B section holds: the gap is the docs, not the model.
