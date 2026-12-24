# §26 — Built-in Docs and Setup Help

**Status: Authoritative** | **Last updated:** 2026-12-23

Localist answers questions about itself ("How does Localist route a question?", "Localist can't
reach Ollama") from pages that ship inside the app, and it can show its setup guide when no model
is reachable at all. Built by PLAN_self_docs_wiki.md (Phases 1–9, 2026-12-09); first shipped in
v0.1.10. This replaces the old hand-ingested Localist pages in the user's wiki, which drifted out
of date (they named Azure AI Foundry, the retired MLX embedding engine and `lora_memory.db`).

## 26.1 The two doc sets

| Folder (repo) | doc_type | What it holds |
|---|---|---|
| `docs/wiki-seed/` | `app_docs` | 20 pages on how Localist works: overview, request flow, routing, prompt contract, memory, retrieval, graph, ingestion, tools, backends, attachments, feeds, daily news brief, follow-up buttons, calendar, UI, desktop app, privacy, design philosophy, release history (the brief and follow-up pages added 2026-12-21, the calendar page 2026-12-23) |
| `docs/user-setup-guide/` | `setup_guide` | 15 pages, one task or problem each: `setup-*` (first launch, backend choice, API keys, embeddings, documents, where files live, updating, backup/reset) and `troubleshoot-*` (runtime unreachable, web search, slow/memory, documents ignored, OCR/images, Ollama Cloud, reporting problems) |

- **Ordinary wiki pages:** each page is an ordinary OKF-style wiki page (§19), with `type`,
  `title`, `description`, `tags` and dates in its front matter. Setup pages also carry an `asks:`
  list of 4–6 phrasings a user might type. BM25 runs over the whole file, so these widen recall
  for the no-model path (§26.5).
- **Contributor notes:** each folder's `README.md` holds the writing rules for that set and is
  never indexed.
- **Written for retrieval:**
  - Only the first 500 characters of a file are embedded, so the title and description must
    carry the page's subject.
  - The RAG slot takes at most 3 sources, and each body is cut at 2,000 characters
    (`_rag_source`), so pages stay short. One page per subject.
  - `TestBundledPagesParse` (tests/wiki/test_builtin_docs.py) requires every shipped page's front matter
    to parse strictly, with a title and a description (see §26.7).

## 26.2 Bundling and the docs root

`paths.get_builtin_docs_root()` resolves, in order:

1. **`LOCALIST_BUILTIN_DOCS_ROOT`**, for tests and overrides.
2. **Frozen:** `<bundle>/builtin_docs`. `localist-sidecar.spec` copies both folders in through
   `datas` (`builtin_docs/wiki-seed`, `builtin_docs/user-setup-guide`), adding about 40 KB.
3. **Source tree:** the repo's `docs/`.

The pages are **read-only inside the app and never copied into the user's wiki** (decision 6). The
user's folders stay theirs, and a new release replaces the pages outright, so they can't go stale
against the code they describe.

## 26.3 Indexing: `builtin:` keys and startup sync

- **Startup sync:** `builtin_docs.sync_builtin_docs(memory_manager, embed=…)` runs in `main.py`'s
  startup.
  - It indexes each page into `document_index` with its doc_type.
  - Unchanged pages are skipped by content hash, so there's no re-embedding.
  - Rows whose page has gone are deleted (`remove_documents_by_type(doc_type, keep=…)`).
  - The startup log reads: `Built-in docs indexed from … — app_docs=17 setup_guide=15`.
- **Keys are logical:** `builtin:<folder>/<file>`, e.g. `builtin:user-setup-guide/setup-api-keys.md`.
  A filesystem path won't do, because development and the packaged app share one database (see
  CLAUDE.md) and their files live in different places, so real paths would index every page twice.
  The key has no `//`, so it survives a `Path()` round trip.
- **Kill switch:** `LOCALIST_BUILTIN_DOCS_ENABLED=false` (default on) deletes every built-in row at
  the next startup.
- **Invisible to user-file features:**
  - The Files sidebar and `list_files` read the folders on disk.
  - WikiAgent and `reconcile_wiki()` ask only for doc_type `wiki`.
  - The graph is built from the wiki folder.
  - `/files` delete refuses anything outside the user's folders.
- **Persona lookup:** `_load_persona()` queries doc_type `wiki` only, with a fallback, because the
  built-in pages were crowding `persona.md` out of its top 3.

## 26.4 Answering with a model: Priority 0b and labelled sources

- **Priority 0b (`Planner._priority0b_about_localist`, §4.2):** a message that contains the word
  "Localist" *and* setup or troubleshooting wording (`setup_help.SETUP_CUE_RE`) routes like P4,
  with `RoutingPlan.rag_doc_types = ("app_docs", "setup_guide")` and no tools.
  - **Order:** it runs after P0 and before compound detection. Before this rule, "Where do I put my
    web search API key in Localist?" matched P3 web search, found an unrelated events product also
    called Localist, and answered "I do not know".
  - **Defers when the message:**
    - has a link, "remember"/"forget", or an explicit web-search request (`_ABOUT_LOCALIST_DEFER_RE`);
    - or contains an ingest, diff or memory keyword.
- **Other questions about Localist** ("How does Localist work?") have no setup wording. They reach
  the docs through ordinary P4 path B: the built-in pages simply score above the relevance cutoff.
- **Scoped retrieval:** `MemoryManager.query_corpus(doc_type=...)` takes a string or a tuple
  (`IN (...)`). The retrieval cache key is the joined doc types.
- **Labels:**
  - **In the prompt:** `RagSource.label` (§3) gives Slot 4 a readable source line,
    "Localist docs: <title>" or "Localist setup guide: <title>" (`builtin_source_label`), instead
    of the `builtin:` key. `active_artifacts` uses the label too, so answers don't quote keys.
  - **In the reply:** the scoped route sets `metadata.route = "localist_docs"`, which the UI shows
    as **P4 · Localist docs** (§7). Source chips for built-in pages have type `builtin` and no file
    to open.

## 26.5 Answering without a model: `setup_help.py`

The setup guide must work for a first-time user who has no model yet. A fresh install defaults to
oMLX, which may not be running. `setup_help.py` answers with no inference at all.

- **Engine:**
  - `load_setup_pages()` reads the bundled pages directly, not the database.
  - `rank_pages()` runs BM25 over each whole file, `asks:` included. An exact page name ranks
    first.
- **`/help` (Priority 0, §4.2; `metadata.route = "setup_help"`, label **P0 · /help**):**
  - **`/help` on its own:** lists every page, grouped "Setting up" and "Fixing problems".
  - **`/help <question or page name>`:** shows the best page in full, plus 2 alternatives. Headings
    are demoted one level, and `[[links]]` become `/help <page>` commands.
  - **Below `MATCH_FLOOR` (3.0):**
    - If any pages score above 0, it offers the top 3 as "Did you mean one of these?", with their
      `/help` commands (2026-12-09, Phase 9). A one-word topic (`/help ollama`, `/help backup`)
      can't reach 3.0 under BM25 but usually names the right few pages.
    - With no scoring page at all, it lists every page.
- **Out of memory** (`metadata.route = "out_of_memory"`, label **Not enough memory**, 2026-12-24): a
  short fixed reply plus a link to `troubleshoot-slow-or-memory` (§16.40).
- **No model reachable** (`metadata.route = "setup_help_no_model"`, label **Setup guide · no
  model**):
  - **Detection:** after dispatch, `ControllerAgent` checks whether every agent result failed
    because no model could answer.
    - Runtimes raise `RuntimeUnavailableError` (§16) with reason `unreachable` or
      `model_missing`, plus backend and base_url.
    - `is_runtime_unavailable()` also accepts `OpenRouterError` kinds `no_key`, `auth` and
      `transport`.
    - `ConversationalAgent` records this as `diagnostics["runtime_unavailable"]`.
  - **The reply** (`answer_without_model`): a status line (what's wrong and the fix), then:
    - **Setup questions** (`SETUP_CUE_RE` plus a page at or above `MATCH_FLOOR`) get the best page
      and 2 alternatives.
    - **Any other question** gets the default page for the failure reason
      (`troubleshoot-runtime-unreachable`, or `setup-api-keys` for an OpenRouter key problem),
      introduced with "Your question needs a model to answer".
  - **Why the setup-wording check:** BM25 alone can't tell a setup question from ordinary chat.
    111 of 123 real chat-history messages cleared `MATCH_FLOOR`. Product names (Ollama, oMLX) are
    left out of `SETUP_CUE_RE` because they matched release-notes chat.
- **Pointers in the UI:** `ModelStatusBanner` says "Type /help in the chat for setup help", and
  Tips has a `slash-help` entry (§7).
- **`/docs`** does the same for the architecture pages (§26.10).

## 26.6 Graph pruning

The old Localist pages were deleted from the wiki in Phase 6. Their graph nodes survived, because
`build_graph` cleared edges but only upserted nodes. `MemoryManager.prune_missing_graph_nodes()` now
runs after `clear_graph_edges()` in every build (§8). It deletes non-episode nodes whose file is gone
or whose name is in `META_WIKI_FILENAMES`. The build summary and startup log report `pruned`.

**Closed 2026-12-09 (§8.11):** every rebuild cleared all edges, including episode→wiki edges,
which came back only when an episode was next written. The rebuild now re-links every active
memory itself and drops nodes for inactive ones.

## 26.7 Front matter that isn't valid YAML

`parse_wiki_doc(content, lenient=True)` treats invalid or non-mapping front matter as `{}` and
still returns the body after the closing fence. Strict parsing (ingestion, the graph) is unchanged.
Lenient parsing is used wherever a page becomes a prompt source:

- `controller_agent._rag_source`
- the `ConversationalAgent` legacy RAG path
- `setup_help.load_setup_pages`

Before this (found in Phase 8), one retrieved page with an unquoted `: ` in a front-matter value made
the whole RAG fetch fail ("RAG fetch failed … continuing without context"), so the reply had no
sources at all. That applied to any page in the user's own wiki too, not only built-in ones.

## 26.8 Verification (2026-12-09)

- **Questions:** 35 (`diagnostics/self_docs_questions.json`, 20 architecture and 15 setup), asked of
  the frozen `localist-sidecar` on a sandbox copy of live data, gemma4:31b-cloud, hybrid off,
  embeddinggemma. Report: `diagnostics/reports/self_docs_phase8_2026-12-09.md`.

| | Correct | Partial | Wrong |
|---|---|---|---|
| Architecture, before (old wiki pages) | 0 | 5 | 15 |
| Architecture, built-in docs | 19 | 1 | 0 |
| Setup, before | 2 | 5 | 8 |
| Setup, built-in docs | 14 | 1 | 0 |

- **Retrieval:** the expected page was first for 32 of 35 and in the top three for 35 of 35.
- **No model:** with an empty data folder, all 35 questions got a setup-guide reply, and 14 of 15
  setup questions showed the expected page first.

## 26.9 Keeping the pages current

When a change alters behaviour a page describes, update the matching `docs/wiki-seed/` or
`docs/user-setup-guide/` page in the same change (CONTRIBUTING.md). Every release also adds its
entry to `localist-release-history`. Rerun `diagnostics/diag_self_docs_baseline.py` against a
sandbox after large page edits. A new page also needs a `CHIP_LABELS` entry (§26.10);
`TestChipLabels` fails without one.

## 26.10 `/docs` and clickable links (2026-12-10)

Built by PLAN_clickable_help_links.md (4 phases, ships in v0.1.10). The v0.1.10 draft DMG showed
users being told to type commands: the `/help` list was 15 commands to copy and paste, and a model
answer ended with a bare `[[localist-planner-routing]]` that nothing could open. The UI side is §7.39.

- **`/docs` (Priority 0, §4.2; `metadata.route = "docs"`, label **P0 · /docs**).** It works like
  `/help`, with no inference, but for the architecture pages (`load_app_pages()`, doc_type
  `app_docs`):
  - **`/docs` on its own** lists the pages and points to `/help`.
  - **`/docs <topic or page name>`** shows the best page and 2 alternatives, or "did you mean" below
    `MATCH_FLOOR`.
  - **A setup page's exact name** (`/docs setup-api-keys`) shows that setup page.
  - **Code:** `docs_query`, `is_doc_command` (the planner's P0 check, covering `/help` and
    `/docs`), and `answer_command` (the controller's single entry point for both).
- **Ranking boost.** Architecture pages have no `asks:` examples and are longer, so BM25 alone sent
  short topics to the wrong page ("planner" → request-flow, "how does routing work" →
  graph-retrieval).
  - `_rank_app_pages` adds `MATCH_FLOOR` for each query word (3 letters or more; "localist", "and"
    and "the" excluded) that is part of a page's file name.
  - 19 of 20 probe topics now open the right page first, and the 20th has it second.
  - `/help` ranking is unchanged.
- **Links across the two sets.** `SetupPage` now carries `doc_type` and `command`. `[[page]]` in
  either set renders as the command that opens it (`/help` for a setup page, `/docs` for an
  architecture page). Before this, a setup page's link to an architecture page showed a bare name.
- **Chip labels.** The full titles run up to 104 characters, so a builtin source carries:
  - `name`: a short label from `builtin_docs.CHIP_LABELS`, at most 28 characters, such as "Choosing
    a backend".
  - `title`: the full front-matter title (`builtin_page_title`, cached), for the chip's tooltip.
  - **Why the labels are in code:** indexing embeds each page's first 500 characters, front matter
    included, so a new front-matter field would have shifted retrieval for all 32 pages.
    `TestChipLabels` checks that every page has a label and every label has a page.
- **Verified.**
  - 25 new tests in `test_setup_help.py` and `test_builtin_docs.py`; full suite 2,850 passed.
  - The clicks themselves are UI (§7.39), and the user checks them in the rebuilt draft DMG.
