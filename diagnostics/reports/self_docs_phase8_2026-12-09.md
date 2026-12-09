# Self-docs Phase 8: packaged-build verification (PLAN_self_docs_wiki.md), 2026-12-09

**What was run:** the same 35 questions as the Phase 1 baseline (`diagnostics/self_docs_questions.json`,
20 architecture, 15 setup), each in a new conversation, via `diagnostics/diag_self_docs_baseline.py`.
The backend was the **frozen `localist-sidecar`** (PyInstaller, built with `backend/.venv-packaging`
from the working tree), so the built-in pages came from the bundle's `_internal/builtin_docs/`, not
the repo. Data: a sandbox copy of the live data after Phase 7 (`LOCALIST_BACKEND_ROOT`, cwd = the
sandbox), the packaged app's `.env` with gemma4:31b-cloud and hybrid off, embeddinggemma. Live data
untouched. Raw results: `diagnostics/self_docs_phase8_packaged_2026-12-09.json`.

Comparison baseline: the 31b rerun, `diagnostics/self_docs_baseline_31b_2026-12-09.json`.

## Results

| | Correct | Partial | Wrong / no answer |
|---|---|---|---|
| Architecture, baseline (31b) | 0 | 5 | 15 |
| **Architecture, Phase 8** | **19** | **1** (A12) | **0** |
| Setup, baseline (31b) | 2 | 5 | 8 |
| **Setup, Phase 8** | **14** | **1** (S07) | **0** |

- **Routing:** all 35 went to P4 on the built-in docs (baseline: 19 P4, 13 P6, 3 web search). No
  question about Localist went to the web.
- **Retrieval:** the expected page was cited first for 32 of 35 and in the top three for 35 of 35.
  A02, A09 and S10 rank second. In each case the page ranked first (where files live, adding
  documents) is also relevant.
- **Partials:**
  - A12 doesn't mention that edits to existing pages are offered as a diff.
  - S07 doesn't mention picking or downloading the chat model.
  Both are in the pages; the model left them out.
- **A08** said model-extracted memories are written only "if write-approval is enabled". The page
  was ambiguous. It was reworded, and A08 was re-asked on a rebuilt sidecar: the answer is now
  correct (counted correct above).

## No model reachable (first launch)

An empty data folder with no `.env` (a fresh install; it defaults to oMLX, which wasn't running):

- **Every chat question got a reply:** all 35 got a setup-guide reply (`setup_help_no_model`)
  instead of an error.
- **Right page first:** 14 of 15 setup questions showed the expected page first. S10 showed
  "adding documents", with "documents ignored" as an alternative.
- **`/help`** listed the guide.
- **Finding:** a one-word topic (`/help ollama`, `/help embeddings`, `/help backup`) never reaches
  `MATCH_FLOOR` (3.0), so it falls back to listing all 15 pages. One common term can't score 3.0 under BM25.

## Bug found and fixed in this phase

**Bad YAML in one page silently dropped all of a turn's sources.** Two descriptions tuned in this
phase contained an unquoted `: `, which isn't valid YAML. `parse_wiki_doc` raised `yaml.YAMLError` while
the controller built RAG sources, and the whole fetch was abandoned ("RAG fetch failed … continuing
without context"). On the first rebuilt sidecar, 8 of 35 answers had no sources at all.

This was not new code: the RAG path always parsed front matter, so a user's own wiki page with bad
YAML had the same effect. Fixes:

- `parse_wiki_doc(content, lenient=True)`: invalid or non-mapping front matter becomes `{}`, and
  the body is still the text after the closing fence. Strict parsing (ingestion, the graph) is
  unchanged.
- It is used in `controller_agent._rag_source`, in the `ConversationalAgent` legacy RAG path, and
  in `setup_help.load_setup_pages`, so `/help` and the no-model reply also survive a bad page.
- **Tests:**
  - A controller test with one bad page and one good page. It fails without the fix.
  - A `setup_help` test with an invalid page.
  - `TestBundledPagesParse`: every shipped page must parse strictly, with a title and a
    description. It caught both broken pages.
- **Suite:** 2,793 passed.

## Page changes in this phase

- `localist-planner-routing`:
  - The title names "the Localist Planner" and "routing priorities" (A04).
  - The description lists the slash commands (A05).
  - New: `/help`; questions about Localist go to the built-in docs (**P4 · Localist docs**); the
    no-model reply (**Setup guide · no model**).
  - Trimmed to fit the 2,000-character body cut.
- `localist-document-retrieval`: "document search" added to the title and description (A09).
- `localist-user-interface`: `/help` added to the slash commands.
- `localist-episodic-memory`: model-extracted memories are saved straight away; write-approval
  holds them for review instead.
- `troubleshoot-runtime-unreachable`: mentions `/help` works without a model.
- A ports sentence added to `localist-overview`'s description was reverted, because A01 lost the
  overview page.
