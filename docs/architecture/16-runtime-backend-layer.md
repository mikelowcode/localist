## 16. Runtime Backend Layer (BaseRuntimeClient)

### 16.1 Available Backends

`base_runtime_client.py` defines the `BaseRuntimeClient` Protocol (`infer`, `embed`,
`infer_stream`) that every concrete runtime client satisfies structurally, without inheritance.
`runtime_factory.py`'s `create_runtime()` is the single entry point that constructs the active
backend at process startup, selected via `LOCALIST_RUNTIME_BACKEND`. Concurrency posture is
swap-only: exactly one backend is active per process; dual-runtime/concurrent-backend operation is
explicitly out of scope for all backends below.

Three backends are registered in `_REGISTRY` today:

- **`OMLXRuntimeClient`** (`omlx_runtime_client.py`) — oMLX local inference, fixed port 8000,
  OpenAI-compatible SSE streaming, native MarkItDown file ingestion (`infer_with_file()`, an
  oMLX-only capability not part of the Protocol).
- **`OllamaRuntimeClient`** (`ollama_runtime_client.py`, added 2026-07-08) — Ollama local
  inference, fixed port 11434, native NDJSON streaming (not OpenAI-compatible SSE). See §16.2.
- **`OpenRouterRuntimeClient`** (`openrouter_runtime_client.py`, added 2026-11-10) — hosted chat
  through OpenRouter (`https://openrouter.ai/api/v1`), OpenAI-compatible SSE shared with oMLX via
  `openai_compat.py`, `OPENROUTER_API_KEY`, default model `nvidia/nemotron-3-ultra-550b-a55b:free`.
  Chat only: its embeddings come from local Ollama (§16.32). `is_local = False`. Added when Ollama
  Cloud's free plan ended (2026-11-09). See §16.33–§16.34.

**Known-working oMLX chat models.** Model IDs below are exactly as oMLX's `GET /v1/models` lists
them. Each one shows up in the Settings Chat Model dropdown (§16.6) with no code change.
`max_model_len` is the value `OMLXRuntimeClient` reads for the per-model working-memory budget
(§16.10, §16.11).

| Model ID | `max_model_len` | Status |
|---|---|---|
| `gemma-4-e4b-it-4bit` | 131072 | Baseline. The original oMLX chat model; the Gemma 4B behavioral constraints in §4.7 and the diagnostic numbers in §14.8 were measured on it. |
| `gemma-4-12B-it-MLX-4bit` | 262144 | Available and working (added 2026-10-18). Listed by the desktop app's Chat Model dropdown and selectable there. Performance evaluation is in progress. None of the model-specific findings for the E4B model (§4.7, §14.8) have been re-measured on it yet. |

### 16.2 OllamaRuntimeClient — Added 2026-07-08

> **Superseded in part (2026-07-14) — see §16.4.** `embed()` is no longer a permanent stub (it now
> implements `POST /api/embed`, with a real "not yet configured" `embedding_model` parameter
> mirroring oMLX's convention) and the "chat model left as an unfilled constructor default" framing
> below was superseded first by a hardcoded `gemma4:e4b-mlx` default (2026-07-08, later in this
> section) and then by a fail-fast `ValueError` (2026-07-14). The scoping narrative below is
> retained as a historical record of what was decided and why at the time.

**Scoping decisions (made before any code was written).** Full interchangeable-backend tier, same
as Foundry/oMLX — not an offload-style secondary backend as sketched in earlier dual-runtime
planning (the Apfel spec). Concurrency: swap-only, no dual-runtime logic added. `embed()`: stubbed
to always raise `NotImplementedError`, not left as a "not configured yet" placeholder the way
oMLX's empty-`embedding_model` case is — this backend has no path to an embedding model at all
under this scope, so its constructor doesn't even accept an `embedding_model` parameter. Chat
model left as an unfilled constructor default pending live confirmation rather than guessed up
front.

**Live verification before writing the Claude Code prompt.** Base URL confirmed as Ollama's actual
default (`http://localhost:11434` — no port conflict with 8000/8001/8003/5173). `GET /api/tags`
response shape confirmed via live `curl`: `{"models": [{"model": "...", "name": "...", ...}]}` — a
`models`/`model` shape, not oMLX's `{"data": [{"id": "..."}]}`. `POST /api/chat` streaming
confirmed via live `curl` to be NDJSON (one raw JSON object per line, terminated on `"done":
true`), not an SSE `data: {...}` envelope — meaning `foundry_runtime_client.py`'s
`_iter_sse_chunks` could not be reused; `ollama_runtime_client.py` implements its own
`_iter_ndjson_chunks`.

**Model selection — a live correction, not an assumption.** Initial framing considered Gemma 3
variants (the assistant's most recent reliable training knowledge). The user corrected this:
Ollama's model library now lists native Gemma 4 MLX-format models, and `gemma4:e4b-mlx` was chosen
specifically to match the oMLX baseline's `gemma-4-e4b-it-4bit` architecture class (E4B
effective-parameter size, 4-bit-class quantization) — not picked arbitrarily. This surfaced that
both Gemma 4 and Ollama's native MLX backend support post-date the assistant's reliable training
data; the live-verification step above, rather than the assistant's own knowledge of what Ollama
supports, is why the final choice held up.

**Implementation.** New file `backend/ollama_runtime_client.py`, structurally mirroring
`omlx_runtime_client.py` (docstring conventions, method ordering, `__repr__`,
`_assert_protocol_conformance()`). One flagged deviation from the `_make_omlx` registration
pattern: `_make_ollama` (`runtime_factory.py`) does not pass an `embedding_model` kwarg at all,
since `OllamaRuntimeClient.__init__` has no such parameter — `embed()` here is a permanent stub,
not an unconfigured state, so there is nothing to configure.

**Two mount-staleness false alarms surfaced and resolved during this work, not implementation
defects:**

- The assistant initially flagged the `label: str = ""` parameter (present in
  `BaseRuntimeClient`, `FoundryRuntimeClient`, and `OMLXRuntimeClient`, and carried into
  `OllamaRuntimeClient`) as a possibly-hallucinated, unverified claim — based on a stale
  project-knowledge mount that didn't contain it. A live `grep` against the actual repo confirmed
  `label` is genuinely present in all three; the original implementation report was correct
  throughout, and the mount, not the code, was stale.
- Separately, the assistant's mount showed `env_prefix="LORA_"` in `main.py`; a live `grep`
  confirmed the actual prefix is `env_prefix="LOCALIST_"`. Caught and corrected before any `.env`
  edit was made.

**Full live-verification chain, in order:** `GET /api/tags` reachable → backend startup with
`LOCALIST_RUNTIME_BACKEND=ollama` (clean init log chain, no errors) → health-check equivalent
confirmed via startup log (`chat_found=True embed_found=None`) → `POST /task` non-streaming, real
content, correct answer ("7 times 6 is 42") → `POST /task/stream` SSE relay, correct
token-by-token streaming, clean `[DONE]` termination. One call returning empty content
(`warmup.py`'s cache-warm call, `max_tokens=16`) was investigated and confirmed expected —
`run_cache_warmup()` deliberately discards completion content by design (KV-prefill exercise only),
not a bug in the new client.

**Test suite:** 595 tests collected/passed before this change, 595 passed after (file-scoped count
via a direct `.venv` pytest run, not carried forward from an earlier baseline). No new dedicated
test file was in scope for this addition.

**Open items — both closed 2026-07-08. OllamaRuntimeClient has no known open items as of this
update.**

**1. `LOCALIST_CHAT_MODEL` coupling. CLOSED 2026-07-08.**

*Originally:* `main.py`'s `Settings.chat_model` defaulted to the Foundry-specific string
`"Phi-4-mini-instruct-generic-gpu:5"` and was always passed explicitly to `create_runtime()`, so
`runtime_factory.py`'s per-backend `kwargs.get("chat_model", default)` fallback never triggered —
the key was never absent.

*Fix:* `Settings.chat_model` changed to `str | None = None`; `runtime_factory.py`'s
`_make_foundry`/`_make_omlx`/`_make_ollama` changed from `kwargs.get("chat_model", default)` to
`kwargs.get("chat_model") or default`, so `None`/empty string now correctly falls through to each
backend's own default.

*Live-verified:* with `LOCALIST_CHAT_MODEL` unset and `LOCALIST_RUNTIME_BACKEND=ollama`, the
constructed `OllamaRuntimeClient` reports `chat_model="gemma4:e4b-mlx"` (not the Foundry string,
not `None`). Foundry/oMLX fallback and explicit-override passthrough also spot-checked with no
regression.

*Test suite:* 595 passed (before and after).

**2. Missing `LOCALIST_OLLAMA_URL`. CLOSED 2026-07-08.**

*Originally:* `Settings` had `foundry_url` and `omlx_url` fields but no `ollama_url` field;
`create_runtime()` had no `ollama_url` kwarg wired in for the `ollama` backend.

*Fix:* added `ollama_url: str = "http://localhost:11434"` to `Settings`, documented
`LOCALIST_OLLAMA_URL` in the module docstring's environment variable list, and passed
`ollama_url=settings.ollama_url` into the `create_runtime()` call.

*Live-verified:* with `runtime_backend="ollama"` and `ollama_url` overridden to
`http://localhost:19999`, `health_check()` returns `base_url: 'http://localhost:19999'` — the
override, not the hardcoded `11434` default — confirmed even with nothing listening on that port,
since `health_check()` never raises.

*Test suite:* 595 passed (before and after).

### 16.3 Proposed — Live-Switchable Runtime Backend from Settings (scoped, not built, 2026-07-13)

> **Built and live-verified 2026-07-15 — see §16.5.** The proposal below was implemented
> essentially as scoped, with both open decisions resolved (persist to `.env`, not session-scoped;
> independent switch/pin endpoints, not folded together) and point 6's concurrency claim now
> live-verified rather than assumed. The narrative below is retained as the historical record of
> what was scoped and why; §16.5 is the current-state record of what shipped, and §16.6 closes the
> two follow-on items code review found there (the frontend now wired, the lock now `asyncio.Lock`).

**Status: proposal only. No code has been changed for this item.** The Settings page's Runtime
Backend segmented control (§7.10) is a display preference — selecting oMLX/Ollama/Foundry there
updates only the appbar's status-chip label, not the actual active runtime. This subsection records
a scoping pass done at the user's explicit request ("don't perform any edits, just scope out how
many steps it would take"). Full narrative: `sessions-log.md` §34.

**Why this is a real rebuild-and-replace, not a one-line state mutation.** At startup,
`main.py`'s `lifespan()` constructs one `runtime` object via `create_runtime()` and passes it **by
value** into the constructors of `WikiAgent`, `ConversationalAgent`, and `ControllerAgent`
(`self._runtime = runtime`). `ControllerAgent.__init__` further constructs its own
`Synthesizer(runtime)` and `_RulePlanner(runtime=runtime, ...)` from that same captured reference.
None of these look the runtime back up dynamically. The sole exception is `GET /health`, which reads
`_state.runtime` fresh via `_require_runtime()` on every call. So mutating `_state.runtime` alone
post-startup would make `/health` report a new backend while every actual chat turn kept running
inference through the *original* client.

**Proposed implementation shape:**
1. Extract the agent-construction block currently inline in `lifespan()` into a reusable function
   (e.g. `_build_controller(settings, runtime, memory_manager, embed_fn)`).
2. New `POST /settings/runtime-backend`: validate the target backend name; call `create_runtime()`
   for it; call `.health_check()` on the *new* client before committing anything, so an unreachable
   target fails cleanly and leaves the current backend running.
3. Rebuild `WikiAgent`/`ConversationalAgent`/`ControllerAgent` via the function from step 1 (which
   transparently rebuilds `Synthesizer`/`_RulePlanner` too, since they're constructed inside
   `ControllerAgent.__init__`).
4. Re-run `_run_cache_warmup` against the new controller/runtime, since persona caching
   (`ControllerAgent._load_persona()`) is per-instance and would otherwise start cold.
5. Atomically swap `_state.runtime`/`_state.wiki_agent`/`_state.controller` only after steps 3–4
   succeed, under a lock (so two rapid switch requests can't interleave).
6. In-flight requests are expected to be safe by construction — each request resolves
   `_state.controller` once at request time, so an active stream should finish on the pre-swap
   controller rather than crashing. **Live-verified 2026-07-15 (§16.5):** a switch fired mid-stream
   let the in-flight request complete its entire lifecycle on the pre-switch client, unaffected by
   the concurrent rebuild — no hang, no cross-contamination.

**The `chat_model`-per-backend interaction with §16.2's existing fix.** §16.2 already fixed the
*unset* case (`Settings.chat_model = None` correctly falls through to each backend's own hardcoded
default). This proposal is about the *explicit-override* case: a `LOCALIST_CHAT_MODEL` value set
for one backend would still get handed unchanged to whichever backend is live-switched to next
(e.g. a Foundry model id passed into `OllamaRuntimeClient`). Proposed fix: per-backend chat-model
storage (three settings fields or a dict) plus a new small `GET
/settings/runtime-backend/{backend}/models` endpoint — builds a throwaway client for that backend,
calls `.health_check()`, returns its `models` list, discards the client without touching `_state` —
letting the Settings UI's "Chat model ID" free-text field become a dropdown of models actually
available on the target backend instead of a field a user can mistype.

**A separate finding from the same scoping conversation, already acted on.** While tracing whether
Ollama could serve as an alternative embedding backend (unrelated to the switch proposal itself, but
raised in the same conversation), it became clear the Settings page's "Embedding model ID" field is
fully inert today — see `sessions-log.md` §33 for the finding and the fix (a `requirements.txt`
dependency gap, unrelated to runtime-backend switching). Recorded here only because it materially
affects what "fold Model Configuration into backend-switch config" should mean: that field should
likely be retired rather than made per-backend.

**Open decisions blocking a build session:**
- Does a live switch persist across a process restart (would need writing back to `.env` or a small
  runtime-config store), or is it session-scoped only?
- Accept the per-backend hardcoded chat-model fallback always, or let users pin a model per backend
  via the proposed dropdown?

**If built, would also require:** dedicated unit tests for the new endpoint(s) (unknown backend
rejected; unreachable backend rejected without side effects; successful swap updates `_state`);
updating `CLAUDE.md`'s current "Swapping backends is a config change only" line; updating this
section; updating the README's Configuration section, which currently and correctly describes the
control as display-only.

### 16.4 Embedding Support Across Backends, Chat-Model Fail-Fast, and Platform-Gated MLX
Fallback — Added 2026-07-14

`OllamaRuntimeClient.embed()` is no longer a permanent stub. It POSTs to Ollama's native
`/api/embed` endpoint (distinct from the OpenAI-compatible `/v1/embeddings` used internally by
`FoundryRuntimeClient` and `OMLXRuntimeClient` — Ollama's own API returns a plural `embeddings`
list rather than the singular `data[0].embedding` shape). The client accepts an `embedding_model`
constructor argument, defaulting to `""` ("not yet configured" — same convention as
`OMLXRuntimeClient`, not "this backend can never do this").

**Chat model configuration is now mandatory, not defaulted.** `OllamaRuntimeClient.DEFAULT_CHAT_MODEL`
was previously `"gemma4:e4b-mlx"` — a silent 8.8GB local-model fallback whenever `LOCALIST_CHAT_MODEL`
was unset. This has been removed. The constructor now raises `ValueError` immediately if
`chat_model` is falsy, failing at construction time (and therefore at FastAPI startup, surfacing as
`Application startup failed. Exiting.` with a clear traceback) rather than producing a confusing
failure on the first chat request. `runtime_factory._make_ollama()` was updated to match. This is
deliberate: a chat application should never start without a chat model configured, and Ollama in
particular spans model sizes from tiny local quantizations to 700B-parameter cloud models — there
is no safe default to assume. Live-verified 2026-07-14: unsetting `LOCALIST_CHAT_MODEL` produces a
clean startup crash with the expected `ValueError` message; restoring it produces normal startup.

> **Superseded in part (2026-10-19, §16.24).** There is still no default model, but the check moved
> from the constructor to `infer()`/`infer_stream()`, which raise `RuntimeError`. The
> construction-time `ValueError` crashed startup and 500'd a live switch before §16.20's first-run
> auto-pick could run.

**Embedding source precedence (all backends) — current as of the 2026-09 MLX retirement, see
§16.18:**

At startup, `lifespan()` in `main.py` selects an embedding source via
`_configure_embedding_source(settings, runtime, health)` (extracted 2026-07-14 into a standalone,
unit-testable function — see Testing note below) in this order:

1. **Runtime-backend embed** — if `Settings.embedding_model` (`LOCALIST_EMBEDDING_MODEL`) is set
   and the active runtime's `health_check()` reports the model present, `MemoryManager.embed_fn`
   is bound to `runtime.embed`. This is wired through for the Ollama backend. **Not yet wired for
   the oMLX backend** —
   `runtime_factory._make_omlx()` hardcodes `embedding_model=""` regardless of
   `Settings.embedding_model`, so this tier can never actually engage while `runtime_backend="omlx"`
   is active, even though `OMLXRuntimeClient.embed()` itself supports a configurable
   `embedding_model` when constructed directly. Closing this gap is a follow-up, not part of this
   change.
2. **Keyword-only** — universal fallback when tier 1 isn't available. The true zero-config default
   on every platform.

(Historical note: a third tier, `EmbeddingEngine` — a standalone, Apple-Silicon-only local MLX
EmbeddingGemma path — sat between these two from 2026-07-14 until it was retired 2026-09; see
§16.18 for what was removed and why.)

`GET /health`'s `embed_model_found` field mirrors this same precedence (fixed 2026-07-14 —
previously hardcoded to check `EmbeddingEngine` only, which misreported `false` whenever tier 1 was
actually active).

**Testing note:** the project's test suite convention (established in
`test_main_memory_episodes.py`) is to never trigger the real FastAPI `lifespan()` in tests — tests
swap `AppState` fields directly instead. The embedding-source selection was therefore extracted out
of `lifespan()`'s inline body into `_configure_embedding_source()` specifically to make it
unit-testable without violating that convention. `tests/api/test_embedding_settings.py`
covers both branches.

**Verified configuration (2026-07-14, fully live end-to-end):** cloud chat model
(`gemma4:31b-cloud`, proxied through ollama.com — never resident locally) + local embedding model
(`nomic-embed-text:latest`, served on-device via `/api/embed`), both routed through the same local
Ollama daemon at `localhost:11434`. A real turn produced ~30 real embed calls (768-dim vectors)
plus a completed chat response and working-state extraction, all logged and confirmed via
`GET /health`. This is the reference configuration for Localist PC (non-Apple-Silicon) users, since
MLX/`EmbeddingEngine` is unavailable on that hardware entirely — Ollama's `/api/embed` is the only
local embedding path on Windows/Linux, and the platform gate above ensures those hosts never
attempt (and fail) an MLX load. One tag-mismatch false start along the way (`.env` needed the
`:latest` suffix Ollama's `/api/tags` actually reports) — corrected, not a code defect. Full
narrative: `sessions-log.md` §24 (2026-07-14 entry).

**Test suite:** 728 passed / 0 failed after `embed()` + wiring + `/health` fix; 732 passed / 0
failed after the chat-model fail-fast change (+4 new tests); 739 passed / 0 failed after the
platform-gating change (+7 new tests).

**Open items:**
- ~~Corpus-retrieval similarity thresholds may need to become embedding-model-aware~~ — **confirmed,
  2026-07-16.** The low top-score corpus miss (`0.028` under `nomic-embed-text`) noted below was the
  first hint; live testing the same day made it unambiguous: the identical `lookup_request`
  utterance scored `0.7119` under `mlx-community/embeddinggemma-300m-4bit` (the model
  `planner.py`'s semantic-gating thresholds were tuned against) vs `0.578` under `nomic-embed-text`
  — a swing large enough to flip `gate_fired` from `True` to `False` for the same input. Two more
  diagnostics required assuming a fixed embedding model to be meaningful at all:
  `diagnostics/reports/research_intent_threshold_assessment_2026-07-16*.md` and
  `diagnostics/reports/negative_filter_tiebreak_assessment_2026-07-16.md`. Cosine similarity is not
  portable across embedding models' geometries; a threshold tuned on one model's score distribution
  has no guaranteed meaning on another's.

  **Fixed on the Planner side (2026-07-16; superseded 2026-09, see §16.18).** `planner.py`
  originally declared `_TUNED_EMBEDDING_MODEL = "mlx-community/embeddinggemma-300m-4bit"` and
  disabled semantic search-intent gating outright for any other model. §16.18's retirement replaced
  this all-or-nothing guard with the per-gate tiered resolution described in §16.15/§16.17
  (`resolve_gate_tiers()`: validated → auto-calibrated → lexical-fallback → disabled) — there is no
  longer a single "tuned" model constant. `main.py` still derives the active model name via
  `_derive_active_embedding_model_name()` (mirroring `_configure_embedding_source()`'s own
  precedence), stores it on `_state.active_embedding_model_name`, and threads it through
  `_build_controller()` into `ControllerAgent` at every construction site — startup (`lifespan()`)
  and both live-switch endpoints (`/settings/runtime-backend`,
  `/settings/runtime-backend/{backend}/chat-model`), read fresh from `_state` at request time rather
  than captured once. `embedding_model_name=None` (keyword-only mode, no embedding source
  configured) now resolves through the same per-gate loop as any other unrecognized model, landing
  on the model-independent lexical/BM25 fallback tier for all four gates.

  **Fixed on the MemoryManager side too (2026-07-16).** A new `embedding_provenance` table
  (`store TEXT PRIMARY KEY` — `'corpus'` | `'episodes'` — `model TEXT NOT NULL`, schema v8) records
  which embedding model actually produced the vectors currently stored in `document_index` and
  `episodes`.

  **Extended to `'chat_turns'` (2026-07-21), Episode Browsing UI Phase 1.** Schema v9 adds an
  `embedding BLOB` column to `chat_turns`; `add_chat_turn()` embeds `content` (truncated to 500
  chars, same convention as `index_document()`/`reembed_corpus()`) whenever `embed_fn` is
  configured. `'chat_turns'` follows the same never-automatic path as `'corpus'` below — chat
  history can grow arbitrarily large under the `"forever"` eviction preset — with its own
  `self._chat_turns_stale` flag and `MemoryManager.reembed_chat_turns()` (exposed as
  `POST /memory/reembed-chat-turns`). `MemoryManager.get_chat_turns(mode="semantic")` does a
  full-table cosine scan (no `token_set`-style pre-filter column exists on `chat_turns` the way it
  does on `document_index`) and checks `not self._chat_turns_stale` before taking the embedding
  path — same fail-safe-to-keyword/FTS posture as the other two stores.

  `MemoryManager.__init__` gains `embedding_model_name`, threaded from `main.py`'s
  `_state.active_embedding_model_name` (the same value `ControllerAgent`/`Planner` now receive), and
  runs `_check_embedding_provenance()` once at construction time. Per store, per the recorded row:

  - No row, no embedded data yet → nothing to compare against — deferred; `'corpus'` seeds its own
    row the first time `index_document()` actually writes an embedding
    (`_maybe_seed_corpus_provenance()`).
  - No row, but embedded data already present → the pre-existing-database migration case (provenance
    tracking shipped after data was already embedded under whatever model was active at the time).
    Seeded silently, no warning, no re-embed — treating this as a mismatch would have triggered a
    surprise re-embed for every existing user on their very next boot.
  - Row present and it matches → no-op.
  - Row present and it disagrees → a genuine mismatch, handled per the decided split:
    - **`'corpus'`** (wiki/raw documents): potentially large/expensive to re-embed, so never
      automatic. `logger.warning`, `self._corpus_stale = True`, and an immediate retrieval-cache
      flush (stale rankings from the old model are wrong the instant the mismatch is detected, even
      before any re-embed happens). `query_corpus()` checks `not self._corpus_stale` alongside its
      existing `self._embed_fn is not None` check before taking the embedding re-rank path — same
      fail-safe-to-keyword-only posture as no `embed_fn` at all. Cleared only by the new
      `MemoryManager.reembed_corpus()` (exposed as `POST /memory/reembed`), which re-embeds every
      `document_index` row, flushes the cache, updates the provenance row, and clears
      `_corpus_stale` — idempotent, callable regardless of whether the corpus is currently flagged
      stale. *(2026-10-18, §16.23: `POST /memory/reembed` now also re-embeds chat_turns and
      episodes, retries failed rows, and advances provenance / clears the flag only when every row
      succeeded.)*
    - **`'episodes'`**: small and bounded, so auto-corrected in place before `__init__` returns —
      every `episodes` row is re-embedded via the active `embed_fn` (`"{subject}. {content}"`, the
      same convention `EpisodicMemoryWriter.insert()` uses) and the provenance row is advanced to the
      new model. Provenance only advances if every row succeeded; a partial failure leaves the old
      provenance value in place so the mismatch is detected and retried on the next boot rather than
      claiming a clean re-embed that didn't fully happen. A row-count tripwire
      (`_EPISODES_REEMBED_WARN_ROW_COUNT`) logs a warning if this ever needs revisiting at scale, but
      re-embedding runs regardless.

  This is the same detect-and-fail-safe pattern as the Planner-side fix above — a tuned-model
  comparison at construction time, disabling (not silently degrading) on a mismatch — applied to
  stored vectors instead of threshold constants, split into an automatic path where the fix is cheap
  and a manual path where it isn't.

  **`chat_turns.embedding` schema-drift bug found live, and a broader self-heal added (2026-07-22).**
  A running instance hit `sqlite3.OperationalError: table chat_turns has no column named embedding`
  from `add_chat_turn()`'s `INSERT` — its `schema_version` row already reported `9` (current), but the
  `chat_turns` table was physically missing the `embedding` column migration v8→v9 is supposed to add.
  `_init_db()`'s `row["version"] < _SCHEMA_VERSION` gate (§16.4 above) never re-triggers `_migrate()`
  once a DB reports the current version, so the `ALTER TABLE` never ran — the exact class of drift the
  `_check_embedding_provenance()` self-heal above already exists to catch, just on a different
  table/column than the one it was written for (the `embedding_provenance` table's own
  `CREATE TABLE IF NOT EXISTS`). Root cause on the affected DB: an `embedding_provenance` row for
  `'chat_turns'` already existed (seeded from an earlier state before the column was lost), so the
  `if row is None:` branch containing the vulnerable `embedding IS NOT NULL` query was never reached
  either — the provenance check itself couldn't have surfaced this at construction time on this
  particular DB. **Impact was low but real:** `add_chat_turn()`'s `INSERT` names all columns in one
  statement, so the missing column failed the entire insert, not just the embedding — every chat turn
  (both roles) silently stopped persisting to `chat_turns` since the drift happened, caught only by
  `main.py`'s best-effort `_persist_chat_turn()` try/except (never affecting the live response, but
  invisible to conversation history / the Episode Browsing UI's `chat_turns` search, §20). **Fix:** an
  unconditional self-heal added directly in `_init_db()` (not gated by `embedding_model_name`, since
  `add_chat_turn()`'s `INSERT` always names this column regardless of whether an embed source is
  configured) — a `PRAGMA table_info(chat_turns)` check + `ALTER TABLE ... ADD COLUMN embedding BLOB`
  if missing, cheap no-op on a healthy DB, runs on every construction. Live-verified, not just
  unit-tested: uvicorn's `--reload` picked up the code change on the user's actual running backend,
  the self-heal fired for real (`logs/backend.log`: `"chat_turns missing 'embedding' column despite
  schema_version=9 — self-healing via ALTER TABLE"`), and a follow-up `PRAGMA table_info` confirmed the
  column present with no restart required.
- Apple-Silicon skip branch remains verified only via mocked `platform` calls; real non-Darwin
  hardware verification is still outstanding, pending access to such a machine.
- oMLX's `embedding_model` wiring gap noted above (tier 1 never engages for that backend) — a
  follow-up, not yet scheduled.

### 16.5 Live-Switchable Runtime Backend — Built and Live-Verified, 2026-07-15

§16.3's proposal shipped as scoped. Implemented entirely in `backend/main.py`;
`runtime_factory.py`'s existing `create_runtime()`/`available_backends()` required no changes.
Full narrative, including the step-by-step live-verification checklist: `sessions-log.md` §36.

**What was built.** `_build_controller(settings, runtime, memory_manager, embed_fn, project_root,
templates_dir)` — the WikiAgent/ConversationalAgent/ControllerAgent construction + cache-warmup
block, extracted out of `lifespan()` so both startup and a live switch share one code path.
`_resolve_chat_model(settings, backend)` — single precedence rule: `Settings.chat_model` (global
override) beats a new per-backend pin (`chat_model_omlx`/`chat_model_ollama`/`chat_model_foundry`,
`LOCALIST_CHAT_MODEL_OMLX`/`_OLLAMA`/`_FOUNDRY`) beats `None` (falls through to
`runtime_factory.py`'s existing hardcoded per-backend default). `_write_env_var(project_root, key,
value)` — atomic (`tempfile` + `os.replace()`) read-modify-write against `.env`, preserving
comments/blank lines/unrelated keys, skipping commented-out lines when matching the target key.
`_runtime_switch_lock` (`threading.Lock`) serializes any sequence that reads-then-swaps
`_state.runtime`/`.wiki_agent`/`.controller`.

Three new endpoints:
- `POST /settings/runtime-backend` `{backend, chat_model?}` — validates the backend name;
  health-checks the candidate client before mutating anything; on success, rebuilds via
  `_build_controller()`, atomically swaps `_state`, then persists `LOCALIST_RUNTIME_BACKEND` to
  `.env`. An optional `chat_model` on the request also pins that backend (not a one-shot override —
  see the open call noted in the original Claude Code prompt, resolved this way to keep one source
  of truth). If the in-memory swap succeeds but the `.env` write itself fails, the swap is **not**
  rolled back — the response returns `persisted: false` plus a warning instead.
- `GET /settings/runtime-backend/{backend}/models` — builds a throwaway client for `backend`,
  health-checks it, returns its reported models, discards the client. Never touches `_state`.
- `POST /settings/runtime-backend/{backend}/chat-model` `{chat_model}` — always persists the pin
  (Settings field + `.env`) regardless of which backend is active; additionally triggers a live
  rebuild via the same lock/health-check/`_build_controller()` sequence if — and only if —
  `backend` is the currently active one.

**Test suite:** 757 passed / 0 failed (739 baseline + 18 new,
`backend/tests/api/test_main_runtime_backend_switch.py`), covering unknown-backend rejection,
unreachable-target rejection without side effects, successful-switch state/`.env` assertions, both
chat-model-pin paths (active vs. inactive backend), and `_write_env_var()`/`_resolve_chat_model()`
directly.

**Live verification (2026-07-15, full 9-step checklist against real oMLX/Ollama/Foundry
services):** every mechanic in the proposal confirmed working end to end — health-check-before-swap,
zero-side-effect read-only model listing, `.env` persistence surviving an actual process restart,
clean rejection of an unreachable target with the prior backend provably untouched, and (closing
§16.3 point 6's open item) an in-flight streaming request completing unaffected by a concurrent
switch. Full step-by-step results, including three findings that turned out to be pre-existing
design decisions or environmental constraints rather than defects (the Ollama fail-fast/pin
interaction, oMLX's memory ceiling, and `chmod`'s inability to trigger the `persisted: false` path
via POSIX rename semantics) are in `sessions-log.md` §36.

**Open items:**
- *Revised 2026-10-19 (§16.25):* a switch now moves `embed_fn` to the target backend when that
  backend's own embedding pin is set and served. The "never re-derive" rule below still applies
  when it isn't, so a switch never drops a working embedder.
- **`embed_fn` staleness across a switch — confirmed already-correct behavior, now hardened.**
  A follow-up code review found that neither `switch_runtime_backend()` nor
  `set_runtime_backend_chat_model()` ever re-derives or reassigns the embedding function from the
  candidate/new runtime: both read it once from `MemoryManager` and thread it through unchanged
  into `_build_controller()`. So a chat-backend switch already never touched the embedding source —
  this was not the bug the original finding above described, just an implicit consequence of how
  the code happened to be written. Hardened rather than fixed: `MemoryManager` gained a read-only
  public `embed_fn` property (replacing a private-attribute reach-through via
  `getattr(memory_manager, "_embed_fn", None)` at both call sites), both call sites gained an inline
  comment stating the decoupling is deliberate, and
  `backend/tests/api/test_main_runtime_backend_switch.py` gained two identity-check tests
  (`test_successful_switch_leaves_embed_fn_untouched`,
  `test_pin_for_active_backend_leaves_embed_fn_untouched`) asserting `embed_fn` is the exact same
  object before and after a live switch/pin. This guarantee is now explicit and test-covered instead
  of an accidental side effect a future edit could casually "fix" into a coupling bug. See
  `sessions-log.md` §37.
- ~~**Lock held across `await`.**~~ **Closed in §16.6** — `_runtime_switch_lock` is now an
  `asyncio.Lock`, acquired via `async with`.
- The `persisted: false` `.env`-write-failure path needs a different provocation technique for any
  future repeatable verification — a read-only *directory* (not a read-only file) would trigger it
  per POSIX rename semantics; not yet tried.
- ~~The Settings UI (`localist-ui`, §7.10) is not wired to any of these three endpoints.~~
  **Closed in §16.6** — the Runtime Backend segmented control, Chat Model dropdown, and per-backend
  model preview are now wired to all three endpoints.

### 16.6 Settings UI Wired to the Live Switch, and the Lock-Across-`await` Item Closed (2026-07-15)

Two remaining §16.5 open items closed in one pass — full narrative in `sessions-log.md` §38.

**Lock fix.** `_runtime_switch_lock` (`backend/main.py`) changed from `threading.Lock()` to
`asyncio.Lock()`, and both call sites from `with _runtime_switch_lock:` to
`async with _runtime_switch_lock:`. The prior synchronous lock, held across
`await asyncio.to_thread(...)`, didn't just serialize two overlapping switch/pin requests — it
busy-blocked the *entire event loop* while the second waited to acquire, since a plain
`threading.Lock.acquire()` has no cooperative-yield path back to the loop. Confirmed by hand: with
the lock reverted to `threading.Lock`, a new regression test
(`TestConcurrentSwitchRequestsDoNotBlockEventLoop` in
`backend/tests/api/test_main_runtime_backend_switch.py`) deadlocks outright rather than merely running
slow — the loop can never process the `asyncio.to_thread` completion callback that would let the
lock-holding coroutine resume and release, so nothing ever unblocks. That test now runs the
switch/heartbeat coroutines inside a daemon thread with an external `join(timeout=...)`, since an
in-process `asyncio` timeout can't fire either once the loop itself is frozen. With the
`asyncio.Lock` fix, the same test passes: two concurrent `switch_runtime_backend()` calls both
complete, and a concurrent heartbeat coroutine keeps ticking throughout (proving the loop stayed
responsive) rather than stalling for the ~150ms one request holds the lock.

**Backend prerequisite for the frontend.** `HealthResponse` (`backend/main.py`) gained a `backend:
str` field, sourced from `settings.runtime_backend` in `get_health()` — the one authoritative
signal the frontend needs to know which of `omlx`/`ollama`/`foundry` is actually live; `base_url`
alone can't disambiguate if two backends happen to share a host/port shape.

**Frontend — `localist-ui`.**
- `server.ts`'s `HealthState` gained the matching `backend: string` field (default `''`); no other
  change needed since `checkHealth()` already spreads the full response into the store.
- `model.ts`: `readStoredBackend()`'s `localStorage` value is now only a paint-before-first-health-
  check cache, not the record of truth. A new `health.subscribe(...)` sets `modelConfig.backend =
  $health.backend` whenever `$health.reachable` is true and `$health.backend` is non-empty — so a
  process restart (which reverts to `.env`) or an out-of-band switch (e.g. via `curl`) is reflected
  once the next health poll lands, not just whatever the browser last remembered.
- New `runtimeBackendSwitch.ts` store (follows `chatHistorySettings.ts`'s pattern — loading/error
  writables, no optimistic update on failure): `switchRuntimeBackend(backend, chatModel?)` →
  `POST /api/settings/runtime-backend`; `fetchBackendModels(backend)` →
  `GET /api/settings/runtime-backend/{backend}/models` (returns `[]` on failure rather than
  throwing); `pinChatModel(backend, chatModel)` → `POST /api/settings/runtime-backend/{backend}/chat-model`.
- `routes/settings/+page.svelte`: the Runtime Backend segmented control now calls
  `switchRuntimeBackend()` for real, gated by a plain `confirm()` dialog naming the target backend
  and noting in-flight requests are unaffected but the switch itself takes a few seconds; a no-op
  guard skips the confirm/switch entirely when the clicked backend is already active. The control
  disables and shows a spinner while `runtimeBackendSwitchLoading` is true. A new `selectedUiBackend`
  local variable — deliberately independent of the real active backend — lets a segmented-control
  click preview a *different* backend's models (via `fetchBackendModels()`, re-run whenever
  `selectedUiBackend` changes) before or even without confirming an actual switch to it; a
  `previewing` CSS modifier (`app.css`) distinguishes "previewing" from "active" on the segmented
  buttons. The former read-only "Chat Model" card is now a `<select>` sourced from that backend's
  real model list, `onchange` calling `pinChatModel()`; an inline note states whether the pin applies
  immediately (selected backend is the active one) or only takes effect on a future switch. The
  free-text "Embedding model ID" field (and the rest of the now-empty "Model Configuration" card) was
  deleted — confirmed inert for every backend per §33/§34, and there is still no independent
  embedding-source switch endpoint (out of scope, tracked separately).

**Test suite:** 761 passed / 0 failed (759 baseline + 2 new — the asyncio.Lock type assertion and
the concurrent-requests-don't-block-the-loop regression test). `npm run check` and `npm run build`
both clean.

**Live verification (2026-07-15).** No browser-automation tool is available in this environment
(same limitation §7.10 already flags), so verification was: (1) structural — SSR HTML for
`/settings` diffed for the expected segmented-control/dropdown markup; (2) direct, against the real
running backend (Ollama active) and through the Vite dev server's `/api` proxy — `GET /health`
confirmed the new `backend` field; two genuinely concurrent `POST
.../ollama/chat-model` requests (idempotent re-pin of the already-active model, so no functional
change) both returned `200`/`applied_live: true` in ~3s total with no hang, exercising the fixed
lock on the live server rather than only the mocked test; a `POST` through the `:5173/api` proxy
confirmed the frontend's exact fetch path reaches the backend correctly. `.env` was restored
byte-for-byte after each test. No live click-through/visual QA pass was performed — flagged as a
limitation, not asserted as done, consistent with §7.10's own posture.

**Open items:**
- No live human browser/visual QA pass of the wired Settings UI has been performed as of this
  writing — structural/API-level verification only (see above).
- The `persisted: false` `.env`-write-failure path still needs a different provocation technique
  (carried forward from §16.5 — a read-only *directory*, not a read-only file, would trigger it).

### 16.7 `is_local` — Backend-Tier Classification for Context-Window Ceilings (2026-07-18)

Every concrete `BaseRuntimeClient` now exposes a public `is_local: bool` attribute, set once at
construction and never recomputed per request. It is the single flag `context_profile.py`'s
`ContextProfile` (local/cloud ceiling pairs — Working Memory turn/token caps) keys off;
see §3's Slot 6 for the consuming side. Added specifically to stop truncating conversation history
to a small fixed budget regardless of what the active model can actually hold — the prior ceilings
(5 turns / 300 tokens) were sized for the 16GB Apple-Silicon local-inference case and applied
identically even when Ollama Cloud (~128K real context) was active.

**Exception (2026-11-14, §16.37):** `HybridOllamaRuntimeClient.is_local` is a property that follows the
active tier of the current conversation, so it can differ between turns (and between concurrent
requests). Every other client still sets it once at construction.

**Per-backend derivation — grounded in live code, not assumed:**

- **`OMLXRuntimeClient.is_local = True`, always.** oMLX only ever runs on-device; no branching.
- **`OllamaRuntimeClient.is_local`** — **not derivable from `base_url`.** The obvious-looking
  signal (a `localhost` vs. a cloud hostname) is wrong for this backend: §16.4's live-verified
  reference configuration runs a cloud chat model (`gemma4:31b-cloud`, "proxied through
  ollama.com — never resident locally") through the *same* local daemon at
  `http://localhost:11434` as any local pull. `base_url` is identical in both cases. The actual
  signal is the model tag itself — Ollama Cloud models carry a `-cloud` suffix on their tag (the
  part after `:`, e.g. `"31b-cloud"` in `"gemma4:31b-cloud"`); local pulls don't. `is_local` is
  computed once from `chat_model` at construction (`_is_cloud_model()` in
  `ollama_runtime_client.py`) and never re-derived from `base_url`.

**Consumers, threaded from `is_local` via `context_profile.profile_for()`:**
- `ControllerAgent._execute_plan()` resolves the profile once per turn (defaulting to local —
  `getattr(self._runtime, "is_local", True)` — so any test double lacking the attribute keeps
  today's behavior rather than silently landing in the cloud tier) and passes
  `working_memory_limit`/`working_memory_tokens` into `MemoryManager.get_context_window()` and
  `working_memory_tokens` into `PromptBuilder.build(working_memory_ceiling=...)`.
- `OllamaRuntimeClient` *used to* also set `options.num_ctx` on every chat request from its own
  resolved profile — **superseded by §16.9 (2026-07-19): confirmed inert and removed.** See §16.9
  for the corrected picture; the rest of this section is left as the historical record of what was
  built at the time, not a live description of current `options.num_ctx` behavior.

**`MemoryManager.get_context_window()`'s `limit` parameter now accepts `None`** (unbounded — no
`LIMIT` clause at all), used only by the cloud profile. The pre-existing `limit=50` default and its
other caller (`format_for_prompt()`'s Synthesizer/multi-agent-research path, `controller_agent.py`
line ~580 — a separate, unrelated code path from the Working Memory slot) are untouched; only the
one Working Memory call site was changed to pass an explicit profile-derived value instead of the
old hardcoded `limit=5, max_tokens=300`.

**Two independent truncation passes, both must scale together.** `MemoryManager.get_context_window()`'s
`max_tokens` trims rows before assembly; `PromptBuilder._slot6_working_memory()`'s own ceiling
(previously the hardcoded class constant `_CEIL_WORKING=300`, now an optional `ceiling` parameter
defaulting to that same constant) truncates again at render time. Raising only one silently leaves
the other re-truncating back down — `PromptBuilder.build()` gained a `working_memory_ceiling`
parameter for exactly this reason, always passed explicitly by `ControllerAgent` alongside the
`get_context_window()` call so the two stay in lockstep.

**Values chosen (`context_profile.py`), not copied from the model's raw ceiling — as of this
session's original implementation (superseded by §16.9 for `total_context_tokens`, since removed):**

| | Local | Cloud |
|---|---|---|
| `working_memory_tokens` | 300 (unchanged) | 60,000 |
| `working_memory_limit` | 5 (unchanged) | None (unbounded) |
| ~~`total_context_tokens` (→ Ollama `num_ctx`)~~ | ~~8,000~~ | ~~100,000~~ |

`total_context_tokens` and its ~28K-headroom-under-128K budget math (described in the paragraph
below, left for historical context) were removed in §16.9 after `num_ctx` was confirmed to have no
effect on Ollama, local or cloud.

Cloud's working_memory_tokens=60,000 was originally budgeted against a 100,000 `total_context_tokens`
figure (100,000 chosen to leave ~28K headroom under Gemma-4-31B's ~128K stated ceiling for
framework/tokenizer overhead), reserving the rest for the other slots' worst case (session files up
to 20K, persona/RAG/tool/graph/working-state slots combined ~3K, output generation ~4K) plus a
safety margin — a deliberate allocation, not the literal model ceiling. The 60,000 figure itself is
unchanged by §16.9's removal (it was never derived *from* `total_context_tokens` at runtime — only
documented alongside it); only the now-dead `total_context_tokens` field and its Ollama `num_ctx`
consumer were removed. Confirmed with the user before the original implementation (three options
presented; the above was selected over both a more conservative 30K/60K pairing and a more
aggressive 100K/128K pairing).

**Deliberately out of scope.** No cost-based guardrail was added for the cloud tier. The RAM-bloat
protection the original local ceilings existed for doesn't apply under cloud — the host Mac's RAM
never held the KV cache to begin with. A cloud prompt of ~60K tokens has a real, non-zero request
cost/latency on Ollama Cloud; this is a known, flagged trade-off, not a guardrail gap to close in
this pass.

**Test suite:** 871 passed / 0 failed (851 baseline + 20 new — `tests/runtime/test_runtime_is_local.py`
covering `is_local` per backend and `ContextProfile` value sanity; new cases in
`tests/runtime/test_ollama_client.py::TestIsLocalAndNumCtx` covering cloud/local model-name
derivation and the resulting `options.num_ctx`; `tests/memory/test_memory_manager.py`'s
`test_limit_none_returns_every_row`; two new cases in `test_controller.py`'s
`TestContextProfileTiering` confirming the local tier's 5-row cap is unchanged and the cloud tier
removes it end-to-end through a real `ControllerAgent.handle_task()` call).

**Open items:**
- ~~**Live verification against real Ollama Cloud**: confirm `num_ctx` is actually honored
  server-side~~ — **closed by `diagnostics/diag_ollama_num_ctx_probe.py` / `diagnostics/reports/
  ollama_cloud_num_ctx_findings.md`: it is not honored, in either direction, on either tier. See
  §16.9.**
- Whether Ollama Cloud's serving stack does cross-request prefix-hash KV-cache reuse at all is
  unconfirmed — see §3's Slot 6 note. If it doesn't, the cloud profile still delivers the
  reasoning-quality half of the original goal but not a latency/cost win from cache reuse.
- The 60,000/100,000 cloud figures are a deliberate starting budget, not empirically tuned against
  real long-conversation traffic — may need revisiting once there's live usage data.

### §16.8 — LOCAL_PROFILE working-memory ceiling investigated, left unchanged (2026-07-19)

Investigated whether `LOCAL_PROFILE`'s 300-token/5-turn working-memory ceiling (unchanged since
the pre-`ContextProfile` hardcoded behavior — see §16.7 above) could be safely raised. Full
methodology and data: `diagnostics/reports/local_working_memory_ram_findings.md`; the resulting
rationale also lives directly in `context_profile.py`'s module docstring.

**Result: no safe increase.** Built `diagnostics/diag_local_working_memory_ram_probe.py`, which
sends real `conversation_log` text (not synthetic filler) at working-memory sizes from 300 to
3,000 tokens against both local backends — oMLX and local (non-`-cloud`) Ollama — 3 trials each,
measuring per-process memory footprint and `vm_stat` swap-in/out deltas during live generation.

A real methodology bug surfaced and was fixed during this investigation: on Apple Silicon,
`psutil`'s per-process RSS does not capture Metal/unified-memory GPU-resident allocations — it
reported ~200MB for the Ollama runner process at the same instant `top`'s memory-footprint column
reported ~8.3GB for that same pid, a ~40x undercount. The probe uses `top -l 1 -pid <pid> -stats
mem` as ground truth instead.

Marginal cost came out modest in isolation (~320MB/1,000 tokens for local Ollama, ~190MB/1,000 for
oMLX — confirming the two local serving stacks have meaningfully different memory profiles, as
expected), but every single trial at every token size tested — including at today's unchanged
300-token baseline — produced measurable swap activity under this machine's ordinary real
(non-idle) background load. Per this project's own standard for this class of measurement (watch
the actual failure precursor, not just headroom arithmetic), that outweighs the naive "there's
still N GB free" calculation. `LOCAL_PROFILE` values are unchanged: `working_memory_tokens=300`,
`working_memory_limit=5`.

Also confirmed against the live `conversation_log` table: the turn-count and token ceilings are
both real, coupled constraints today — 107/318 (34%) of real conversation windows already hit the
300-token trim at 5 rows, so raising the row-count limit alone (without the token ceiling) would be
a near-total no-op for a third of real usage.

Added `context_profile.check_local_ram_headroom()` — not gating a raised budget (there isn't one),
but a lightweight, warn-only startup check (wired into `main.py`'s `lifespan()`, gated on the
active runtime's `is_local` flag) that surfaces the same already-happening swap-under-load
condition on whatever machine the app next runs on, mirroring `lifespan()`'s existing
reachable/not-reachable warn-and-continue pattern for runtime health. Thresholds
(`available < 8.0GB` or `swap > 40%`) are set from this session's own measured numbers (this
machine's pre-test state — 6.60GB available, 61.3% swap — already produced swapping throughout),
with margin added so the check doesn't always- or never-fire.

**Open items:**
- One-machine, one-session snapshot, taken under real (not synthetic-idle) background load — not
  a permanent hardware constant. Re-run the probe script if RAM changes, the local model changes,
  or a specifically quieter/busier baseline needs characterizing.
- `top`'s memory-footprint reporting has ~0.1GB quantization noise at the gigabyte boundary; the
  marginal-cost figures above are directional, not exact to the MB.

### §16.9 — `total_context_tokens`/`num_ctx` removed; `LOCAL_PROFILE.working_memory_tokens` made RAM-tiered (2026-07-19)

Two changes, done together because the second built directly on the first's cleanup.

**Part 1 — `total_context_tokens` deleted (confirmed-dead parameter).**
`diagnostics/reports/ollama_cloud_num_ctx_findings.md` (a prior session's investigation) found that
`options.num_ctx` — the field §16.7 describes `OllamaRuntimeClient` setting from this profile field
— has **zero observed effect on Ollama, local or cloud**: identical `prompt_eval_count` across a
25x range of requested `num_ctx` values, including a request smaller than the actual prompt with no
truncation; the real, always-enforced ceiling is each model's hardcoded native context length,
completely independent of what the client sends. §16.7's description of this mechanism (and the
open item asking to verify it) is now known incorrect and has been corrected in place above, not
rewritten — this section is the actual current state.

Removed: the `total_context_tokens` field from `ContextProfile`, its values from `LOCAL_PROFILE`
(8,000) and `CLOUD_PROFILE` (100,000), `OllamaRuntimeClient._num_ctx`, and the `"num_ctx"` key from
its request payload — rather than leave a dead parameter (and the now-unjustifiable "~28K headroom"
budget narrative built around it) in place. `tests/runtime/test_runtime_is_local.py` and
`tests/runtime/test_ollama_client.py` (formerly `TestIsLocalAndNumCtx`) updated to stop asserting on
the removed field/behavior and instead assert `"num_ctx"` is **absent** from the Ollama request
payload, so a future change can't silently reintroduce it without a test noticing.

**Part 2 — `LOCAL_PROFILE.working_memory_tokens` made RAM-tiered, fail-closed.**
§16.8's finding (no safe increase on this 16GB Mac) is a fact about *this machine*, not a formula for
other RAM sizes — memory headroom doesn't scale linearly with total RAM (OS overhead, background
apps, and the model's own fixed footprint don't scale with it either), so a 32GB budget needs its
own measurement, not "300 × 2".

`context_profile.py` now resolves `LOCAL_PROFILE.working_memory_tokens` at import time from
detected total RAM (`psutil.virtual_memory().total` — a system-wide read, confirmed *not* subject to
the per-process Metal/unified-memory RSS-undercount bug found in §16.8, since that bug is specific
to per-process RSS, a different metric) against `_VALIDATED_LOCAL_TIERS`, a dict seeded with
**exactly one entry: `{16: 300}`**, the §16.8 measurement. `resolve_local_working_memory_tokens()`
fails closed: any RAM size without its own validated entry — above 16GB (e.g. 32GB) or below it —
gets the same conservative 300-token value rather than an extrapolated guess, and logs clearly
(`logger.warning`) that it did so, distinguishing "below the smallest validated tier" (more
concerning — even the fallback is unproven at a smaller size) from "above the largest validated
tier" (falling back to the smaller machine's known-safe number). A machine that actually matches the
validated tier (within a 4GB margin, to absorb macOS's decimal-GB-vs-marketed-GiB rounding — this
dev Mac reports `total=17.18GB` for hardware sold as "16GB") logs an informational match instead.

**No 32GB (or other) tier was added — this ships the mechanism, not a second number.** The
follow-up is explicit and small: re-run `diagnostics/diag_local_working_memory_ram_probe.py` (already
backend- and machine-agnostic by construction, no changes needed) on real hardware of a new size and
add the measured result to `_VALIDATED_LOCAL_TIERS`.

**A real logging-visibility bug caught and fixed while wiring this in:** `context_profile.py` is
imported (resolving `LOCAL_PROFILE` and logging the tier match/fallback) before `main.py`'s
`lifespan()` calls `logging.basicConfig()` — Python's default no-handler-configured behavior only
surfaces WARNING+ via a last-resort stderr handler, so the common-case INFO "matched validated
tier" line would never reach the app's real log output, only the rarer WARNING fallback lines
would (by accident, not design). Added `context_profile.log_local_working_memory_tier()`, called
from `lifespan()` (alongside `check_local_ram_headroom()`) purely to re-emit the same resolution's
log line after logging is actually configured, so it's genuinely visible at startup rather than
lost to import ordering.

**Test suite:** 871 passed / 0 failed, unchanged from §16.8's baseline (removed/updated assertions
replaced 1:1, new tier-resolution tests added — `resolve_local_working_memory_tokens(16.0) == 300`,
a sub-16GB input falls back to 300 with a warning log, and a 32GB input falls back to 300 with a
distinct "no validated tier" warning log; deliberately no test asserts a specific 32GB token value).

### §16.10 — `OMLXRuntimeClient` exposes `max_model_len` from `health_check()` (2026-07-19)

`GET /v1/models` on oMLX returns a vLLM-compatible extension per model entry, `max_model_len` (the
loaded model's real effective context window; can be `null`, e.g. for oMLX's markitdown
pseudo-model entry). `health_check()`'s existing model-listing call now also locates the active
chat model's entry and caches its `max_model_len` onto a new `self.max_model_len` instance
attribute — the same plain-attribute pattern already used for `self.is_local`, not a new getter
method, so callers read it the same way. `null` and a missing field are treated identically (both
just mean "not reported") and fall back to a new `_DEFAULT_MAX_MODEL_LEN = 8192` module constant —
a safe floor most local chat models meet or exceed — via an explicit `isinstance(x, int)` check
rather than a falsy/truthy check, so a `0` or unexpected type can't silently pass through as if it
were a real reported value. This value stays at the fallback until the first successful health
check; nothing in this codebase calls `health_check()` synchronously before the first inference, so
early requests use the fallback rather than blocking on one.

This is the enabling change for §16.11 below — `context_profile.py`'s `LOCAL_PROFILE` budget is
built directly from this value rather than from detected host RAM.

**Test suite:** 878 passed / 0 failed (877 baseline + 1 net new — three new `health_check()` tests
for the real-integer/null/missing-field cases, offset by no removals).

### §16.11 — `LOCAL_PROFILE` retires RAM-tiering for a real per-model budget; `profile_for()` signature change (2026-07-19)

§16.8/§16.9's RAM-tiered lookup (`_VALIDATED_LOCAL_TIERS`, `resolve_local_working_memory_tokens()`)
is **retired outright, not re-measured or extended to a second tier.** It was confirmed to be
measuring the wrong layer: oMLX runs as a separate process with its own paged KV cache and memory
enforcer that already manages RAM dynamically per-machine, independent of total system RAM, so a
host-RAM-keyed lookup was never actually bounding the thing that matters. §16.10's `max_model_len`
gives a real, per-model, server-reported number to budget against instead.

`LOCAL_PROFILE.working_memory_tokens` is now `max_model_len - 27,000`, floored at `300`. The
27,000-token reservation is the same per-slot breakdown `CLOUD_PROFILE`'s docstring already used —
session files up to 20K (`PromptBuilder._CEIL_SESSION_FILES_TOTAL`), persona/RAG/tool/graph/
working-state slots combined ~3K, output generation ~4K — reused here because those slot ceilings
are shared `PromptBuilder` constants, not backend-tier-dependent; unlike `CLOUD_PROFILE` there is no
further "inexact context-length" safety margin stacked on top, since `max_model_len` is a value the
server reports for the model it actually loaded, not an assumption. The 300-token floor exists so a
small or unreported `max_model_len` (e.g. §16.10's own conservative fallback, before a health check
or on an oMLX version that never reports the field) can't drive the reservation past the window and
leave working memory at zero or negative — 300 is deliberately the same figure this profile used
under the retired RAM-tiered approach, so the degraded case lands on a familiar, previously-live
number rather than an untested new one. `working_memory_limit` is now `None` on **both** profiles —
the local tier's fixed 5-turn cap is gone; the token budget above is the only real limiter, matching
`CLOUD_PROFILE`'s existing pattern (that 5-turn number was never derived from anything about the
model or the machine in the first place, just carried over unexamined from the original 300-token/
5-turn pair).

**`profile_for()`'s signature changed**, from `profile_for(is_local: bool)` to
`profile_for(runtime: object)` — necessary, not cosmetic: the local budget now depends on a second
live value, `runtime.max_model_len`, which can change after a runtime-backend swap
(`POST /settings/runtime-backend`, §16.5/§16.6) or once the first health check completes, so
`LOCAL_PROFILE` can no longer be a fixed module-level constant resolved once at import time — it's
rebuilt fresh on every call from whatever the passed-in runtime currently reports. Both `is_local`
and `max_model_len` are read via `getattr` with a documented fallback rather than direct attribute
access: `is_local` defaults to `True` when absent (fails toward the more conservative tier, same
posture as the pre-existing pattern this replaces); `max_model_len` defaults to
`_LOCAL_MAX_MODEL_LEN_FALLBACK` (also `8192`) when absent *or present but not an int* — the
`isinstance` guard matters concretely for test doubles: a bare `MagicMock`'s unconfigured attribute
access returns another `MagicMock`, not an `AttributeError`, so a plain `getattr(..., default)`
alone would silently pass a non-numeric value into the subtraction below and raise `TypeError` at
call time — confirmed by a real test failure while wiring this in (`controller_agent.py`'s
`_dispatch_conversational_with_empty_guard` — renamed `_dispatch_conversational_with_answer_guard` 2026-11-11, §4.6.2 — a separate method/scope from the primary
`_execute_plan` call site, hadn't recomputed the runtime-type check it needed independently).

`controller_agent.py`'s one call site (`profile_for(getattr(self._runtime, "is_local", True))` →
`profile_for(self._runtime)`) and `main.py`'s startup log line (previously
`log_local_working_memory_tier()`, now removed — logging the resolved profile no longer needs the
import-time-vs-`logging.basicConfig()` ordering workaround §16.9 added, since `profile_for()` is no
longer resolved at import time at all) were both updated accordingly.
`check_local_ram_headroom()` **stays, but is now purely a startup observability log line** — its
docstring is updated to say so explicitly; nothing that computes `working_memory_tokens` reads its
return value any more.

**Test suite:** 884 passed / 0 failed (878 baseline + 6 net new — `test_runtime_is_local.py`
rewritten around a `_FakeRuntime` double covering the real-`max_model_len`, floor-triggering,
missing-attribute, and non-int fallback cases plus an integration check against a real
pre-health-check `OMLXRuntimeClient()`; `test_controller.py`'s
`TestContextProfileTiering::test_local_runtime_keeps_5_turn_cap` — asserting the now-retired 5-turn
cap — rewritten to assert token-budget trimming with no row cap instead).

### §16.12 — oMLX real multi-turn `messages` array, and "Prompt too long" 400 recovery (2026-07-19)

oMLX's own web UI sends a genuine multi-turn `messages` array — one leading system message, then
one array entry per prior conversation turn, then the live query last — which is what lets its
prefix cache reuse KV blocks turn-over-turn. `OMLXRuntimeClient.infer_stream()` previously packed
the *entire* assembled prompt (including all flattened working-memory turns) into one system
message + one user message, foreclosing that reuse for the working-memory portion of the prompt
entirely; see §3.7d in `03-unified-prompt-contract.md` for the prompt-assembly side of this change
and how it relates to §3.7b's speculative "future engine" framing.

`infer()`/`infer_stream()` gained an oMLX-only `working_memory_turns: list[Turn] | None = None`
keyword. This is invisible to Ollama/Foundry: `@runtime_checkable` Protocol conformance
(`base_runtime_client.py`) only checks member *presence*, not signatures, so an extra optional
parameter on one concrete client doesn't affect `isinstance()` checks against `BaseRuntimeClient`,
and `conversational_agent.py` only ever passes this kwarg when
`context["_prebuilt_working_memory_turns"]` is present — which `controller_agent.py` only sets when
`isinstance(self._runtime, OMLXRuntimeClient)` is true (checked independently at both the primary
`_execute_plan` call site and the separate-scope empty-answer retry path). Ollama/Foundry files have
zero diff from this change.

When provided, each turn becomes its own `messages` entry — chronological, oldest first — with
`turn.role` mapped `"agent"` → `"assistant"` (`memory_manager.py`'s `add_agent_result()` stores
`role="agent"`, the correct value everywhere else in this codebase — DB rows, `PromptBuilder`'s
flattened `[WORKING MEMORY]` text — but not a role oMLX's OpenAI-compatible endpoint recognizes;
mapped at this message-building boundary only). `None` (every non-oMLX call site) reproduces the
prior single system+user message shape exactly.

**"Prompt too long" 400 handling.** oMLX's `server.py` `validate_context_window()` 400s with a body
shaped `{"detail": "Prompt too long: {N} tokens exceeds max context window of {M} tokens"}`. A new
`_is_prompt_too_long_response()` matches on the distinctive `"Prompt too long:"` marker (JSON
`detail` field first, falling back to raw response text) so this is distinguishable from every other
400. On a match: drops the single oldest working-memory message from the outgoing array — tracked
via a `working_memory_start_idx`, never the system message or the current query — and retries
exactly once through a new shared `_post_chat_completion()` helper (factored out so the initial
attempt and the retry use identical transport/error-normalization code). A second "Prompt too long"
400 raises a clear, distinguishable `RuntimeError` (does not loop, does not drop a second turn); if
there was no working-memory turn available to drop in the first place, the same clear error is
raised immediately without attempting a retry. Any other non-200 (including a differently-shaped
400) is untouched — same generic-error handling as before this change.

**Test suite:** 888 passed / 0 failed (884 baseline + 4 net new, in
`test_omlx_runtime_client_concurrency.py::TestPromptTooLongRetry` — normal 200 never triggers the
retry path; a "Prompt too long" 400 then 200 drops exactly the oldest turn and returns the retried
response; two "Prompt too long" 400s in a row raise a distinguishable error with no third attempt;
a differently-shaped 400 falls through to the pre-existing generic-error path untouched). No live
oMLX server was used for any of this — all HTTP is mocked, consistent with the rest of this suite
per `CLAUDE.md`. Real end-to-end KV-cache-reuse verification (e.g. via oMLX's `/admin/api/cache/probe`,
§3.7c) was not performed this session and remains an explicit open item.

### §16.13 — Scoped and rejected: oMLX Context Benchmark API integration (decision record, 2026-07-31)

**No code changes.** oMLX v0.5.4rc1's release notes introduced a "Context Benchmark" tool
("measures the largest context the current Mac can prefill, verifies it with a real request, and
applies the result to model settings," available via "Admin API, web dashboard, and macOS app") —
a natural-looking candidate to feed §16.10/§16.11's `max_model_len`-based budget from a fresher,
Localist-triggered measurement instead of just reading oMLX's own reported value. Investigated live
against a real oMLX 0.5.4rc1 instance (upgraded in-place via `brew upgrade omlx` from 0.4.4, no
re-tap needed) to determine whether the "Admin API" claim was a stable, scriptable contract or just
the dashboard hitting its own internal routes.

**Findings.** The routes are real, live under `/admin/api/bench/context/`
(`start`/`active`/`{bench_id}/results`/`{bench_id}/stream` SSE/`{bench_id}/cancel`) — confirmed via
`/openapi.json` (one combined schema for `/v1/*` and `/admin/*`; no separate `/admin/openapi.json`)
and by reading the installed package source directly, since every one of these routes has an
untyped (`{}`) response schema in OpenAPI. Four properties make this a poor integration target:

- **No dry-run.** Every successful run ends by writing `max_context_window` into the model's own
  settings as a side effect (`context_benchmark.py`'s "apply" phase) — there is no request field to
  read the measured number without oMLX applying it.
- **Disruptive side effect.** Starting a run force-unloads every other currently-loaded model first
  (needed for a clean memory measurement), then reloads — not safe to trigger silently or on a
  schedule against a live system something else might be using.
- **Fragile surface.** `POST start` with no/malformed body threw an unhandled 500, not a clean 4xx,
  during testing — rc-quality, not a hardened contract.
- **Environment-dependent auth.** `/admin/*` routes gate on a session cookie via `/admin/api/login`
  (`require_admin`), not the bearer-token scheme `/v1/*` uses — a heavier flow than this codebase's
  existing runtime clients implement, and the test machine's `skip_api_key_verification=true` (which
  bypasses it entirely) can't be assumed for other installs.

No CLI equivalent exists (`omlx --help` exposes only `{start, stop, restart, serve, launch,
diagnose}`) — this feature is HTTP-only. **Stability verdict: low-to-medium confidence** — the
routes live under `/admin/api/`, not the versioned `/v1/` surface §16.10 already reads from, with
untyped responses and rc-quality error handling; expect the contract to move without notice across
oMLX releases.

**Decision: Localist will not integrate with the Context Benchmark API.** Separation of concerns
stays exactly where §16.11 already put it — oMLX (the inference engine) owns measuring and setting
its own context ceiling; a user who wants to run the Context Benchmark does so directly in oMLX's
own admin panel, which can present its own model-unload warning and apply its own result. Localist
stays a consumer only, reading `max_model_len` via `OMLXRuntimeClient.health_check()` (§16.10) and
deriving `working_memory_tokens` from it (§16.11), unchanged. No `OMLXBenchmarkClient`, no
admin-session-cookie auth handling, no SSE/polling logic, no version-compatibility shim for an
unstable rc endpoint was added. This also means Localist never calls `start`, so it never triggers
the disruptive multi-model unload or the no-dry-run auto-apply behavior described above.

**Reopen only if:** oMLX moves this benchmark under the versioned `/v1/` surface with typed
responses (a real stability signal), or a concrete product reason emerges for Localist to trigger
benchmarking on the user's behalf rather than pointing them at oMLX's own panel — and re-verify the
endpoint shapes fresh against whatever oMLX version is current at that time rather than trusting
this section's specifics indefinitely; they were measured against one rc build on one machine.

### §16.14 — `POST /settings/embedding-model`: a live, Ollama-backed embedding-model switch (2026-09-05)

Closes the "no independent embedding-source switch endpoint (out of scope, tracked separately)" gap
§16.6 left open. Built specifically for the packaged Tauri desktop build (see
`docs/architecture/07-localist-ui.md`'s packaging notes): the base-only PyInstaller freeze ships
with no `mlx-embeddings` at all (kept out deliberately for license/bundle-size reasons —
`THIRD_PARTY_LICENSES.md`), so tier 2 (`EmbeddingEngine`) can never engage there regardless of
`LOCALIST_EMBEDDING_ENGINE_ENABLED`. Ollama's `/api/embed` (tier 1, §16.4) is the only local
embedding path the desktop build can actually offer, and until this endpoint there was no UI or API
surface to configure it after first launch — only the CLI/dev-only `start_localist.sh` first-run
prompt, which the Tauri shell never runs (it spawns the frozen backend binary directly, per
`localist-ui/src-tauri/src/lib.rs`, not through the shell script).

**What was built.** `POST /settings/embedding-model` (`main.py`), request `{model: string}`. A
non-empty `model` health-checks it against the *currently active* runtime backend before committing
anything (`_create_and_check_embedding_candidate()`, mirroring `_create_and_check_backend()` but
overriding `embedding_model` instead of `backend`); an empty `model` clears the tier-1 override.
oMLX is rejected up front with a 409 (not left to surface as a confusing "model not found" 422) —
`runtime_factory._make_omlx()` hardcodes `embedding_model=""` regardless of what's requested
(§16.4's already-documented, still-unscheduled gap), so a health-check-based error there would blame
the wrong thing. Rebuilds `_state.runtime`/`.wiki_agent`/`.controller` under the same
`_runtime_switch_lock` a runtime-backend switch uses — even though the chat backend/model are
unchanged — specifically so `GET /health`'s `embed_model_found`/`embedding_model` (the latter field
newly added to `HealthResponse`, sourced from `settings.embedding_model`) reflect the change
immediately: each concrete runtime client's `health_check()` compares against the `embedding_model`
baked in at its own construction, not something passed fresh per call, so leaving `_state.runtime`
pointed at the old client would have left the health badge silently stale.

**Clearing falls back to tier 2, not straight to tier 3 — a live-caught bug, not a design choice
made correctly the first time.** The first implementation set `embed_fn = None` unconditionally
when `model` was empty, which is wrong whenever `_state.embedding_engine` already holds a loaded,
available instance from startup (the common case on the full dev build, where tier 2 engages
because `LOCALIST_EMBEDDING_MODEL` is normally unset) — clearing a tier-1 override would have
silently dropped a working embedder straight to keyword-only instead of restoring the
already-loaded `EmbeddingEngine`. Caught by manually exercising the real endpoint against a live
Ollama daemon (set → `nomic-embed-text:latest`, confirmed via `/api/embed`; clear → checked
`GET /health` came back `embed_model_found: false` when it should have stayed `true` via
`EmbeddingEngine`), not by the first pass of unit tests, which had mocked `_state.embedding_engine`
to `None` throughout and so never exercised the fallback path at all. Fixed: clearing now re-derives
`embed_fn` from `_state.embedding_engine.embed` when that instance is non-`None` and `.available`,
exactly mirroring what `_configure_embedding_source()` would produce for an unset
`LOCALIST_EMBEDDING_MODEL` at a fresh boot. Does not attempt to *newly construct* an `EmbeddingEngine`
live — only reuses one already loaded at startup — so this fallback is a no-op (falls through to
keyword-only) on the desktop build, where no such instance ever exists.

**A second, related bug caught in the same pass: naming, not just selection.**
`_derive_active_embedding_model_name(settings, embed_fn, embedding_engine)` checks
`embedding_engine is not None` *before* checking `embed_fn is not None` — a contract that only holds
because `_configure_embedding_source()` guarantees the two are mutually exclusive at startup
(`embedding_engine` is never constructed at all when tier 1 engages). This endpoint's rebuild path
doesn't share that guarantee automatically: `_state.embedding_engine` stays whatever `lifespan()`
left it as regardless of which tier this endpoint activates, so passing it through unconditionally
when *setting* a tier-1 model would have made the derived name resolve to the stale
`EmbeddingEngine`'s `model_path` instead of the actual Ollama model — silently defeating the
Planner's `_TUNED_EMBEDDING_MODEL` mismatch guard (§16.4) by comparing against the wrong name and
never warning on a real mismatch. Fixed by passing `embedding_engine=None` to the naming call
whenever a tier-1 `model` is set (restoring the mutual-exclusivity the function assumes) and the
real `_state.embedding_engine` only when clearing. The derived name — not the raw `model` string —
is what's threaded into `MemoryManager.set_embedding_source()`, so provenance checking (below)
compares against the vectors' actual source model in both directions.

**`MemoryManager.set_embedding_source(embed_fn, embedding_model_name)`** — new public method,
`memory_manager.py`. `embed_fn` is a read-only *property* (§16.5: a runtime-backend switch must
never implicitly change it), but this is the dedicated, intentional path for actually changing it on
a deliberate embedding-model switch. Re-runs `_check_embedding_provenance()` whenever
`embedding_model_name` is not `None`, so a live switch gets the exact same mismatch handling a fresh
restart with the new model configured would: episodes re-embed in place immediately (small, bounded
cost); corpus and chat_turns are flagged stale for a manual `POST /memory/reembed` /
`POST /memory/reembed-chat-turns` (both already existed, unchanged) rather than silently re-ranking
with vectors from a different model's geometry.

**Frontend.** New `embeddingModelSwitch.ts` store (`setEmbeddingModel()`,
`embeddingModelSwitchLoading`/`Error` writables) following `runtimeBackendSwitch.ts`'s
no-optimistic-update-on-failure pattern. `HealthResponse` gained `embedding_model: string`
(mirrored into `localist-ui`'s `HealthState`) specifically so the Settings UI has something to
select against — there was previously no GET surface for the configured value at all, only the
boolean `embed_model_found`. `routes/settings/+page.svelte` gained an "Embedding Model — Ollama"
card, shown only when `$modelConfig.backend === 'ollama'` (the *real* active backend, not the Chat
Model card's preview-only `selectedUiBackend` — an embedding-model switch always targets whichever
backend is actually live, there is no "preview a different backend's embedding models" concept
the way chat-model preview has). Model choices are fetched via the existing
`GET /settings/runtime-backend/{backend}/models` (unfiltered by embedding-capability, same
established convention the Chat Model dropdown already uses — Ollama's `/api/tags` doesn't cleanly
separate chat- from embedding-capable models). oMLX is the only backend excluded from this UI, per
the 409 above.

**Live-verified end-to-end (2026-09-05), not just unit-tested** — against the real Ollama daemon,
real `.env`, and the real dev `localist_memory.db`: set → `nomic-embed-text:latest`
(`GET /health` reflected it immediately, `.env` persisted, corpus/chat_turns correctly flagged
stale — a genuine cross-model mismatch); clear → confirmed falls back to the already-loaded
`EmbeddingEngine` (`embed_model_found` stayed `true`, `embedding_model` reported `""`) rather than
keyword-only; browser-driven (Playwright, no project-specific run skill existed for this yet)
click-through of the new Settings card confirmed the dropdown reflects `$health.embedding_model`,
selecting a model shows the "Embedding model set to …" confirmation and the pre-existing "Corpus
embeddings out of date" badge, and re-selecting "None" clears back to it. Real corpus/chat_turns
re-embedded back to a consistent state (`POST /memory/reembed` / `-chat-turns`) after testing so the
user's actual dev database was left exactly as found.

**Test suite:** `backend/tests/api/test_main_embedding_model_switch.py` (new — oMLX rejection,
unreachable-backend rejection, model-not-found rejection, successful set, the
embedding-engine-fallback-on-clear case, the stale-embedding-engine-ignored-for-naming case, and the
`.env`-write-failure/`persisted: false` path) plus three new cases in
`tests/memory/test_embedding_provenance.py::TestSetEmbeddingSource` covering `set_embedding_source()`
directly (re-embeds episodes on a new model, flags corpus stale on mismatch, clearing skips the
provenance check). 1551 passed / 0 failed full-suite after this change (1540 baseline).

**Open items:**
- No first-run/onboarding surface points a new desktop user at this control the way
  `start_localist.sh`'s interactive prompt does on the CLI/dev build — a fresh packaged install
  still defaults to keyword-only with no in-app nudge to configure Ollama embeddings. Tracked
  alongside the broader "first-run config UX" item already open for the Tauri shell (top-level
  `README.md`'s Roadmap, `backend/packaging/README.md`).
- **Closed 2026-09-06 (§16.17):** switching to a non-tuned embedding model with no validated
  threshold set used to mean permanently-disabled semantic gating for it, short of a developer
  manually re-running the offline diagnostic and shipping a hardcoded fix — live, in-app
  calibration now runs automatically on switch (and re-runs on demand via "Re-embed Corpus Now"),
  with results surfaced as a Settings UI trust badge.

### §16.15 — `window.confirm()` is a silent no-op in the packaged Tauri webview; fixed via `tauri-plugin-dialog` (2026-09-05)

Found immediately after §16.14 shipped: a user selected `nomic-embed-text:latest` in the new
Embedding Model card (correctly flagging `corpus_stale`, per §16.4's designed behavior — not a
bug), then clicked "Re-embed Corpus Now" and reported the warning never cleared. Backend-side
`POST /memory/reembed` was proven fully functional in isolation (direct `curl` against the running
packaged app: 41/41 documents re-embedded in under 2 seconds, `corpus_stale` correctly flipped to
`false`) — ruling out the user's own hypothesis that Ollama needed the model "loaded" first (Ollama
loads a pulled model into memory on first request automatically; no explicit load step exists or is
needed, and the health-check gate on the switch endpoint already requires the model to be present in
`ollama list`/`/api/tags` before the switch is even accepted).

**Root cause, proven empirically, not assumed.** `EpisodesPanel`/Settings' `handleReembedCorpus()`
and `selectRuntimeBackend()` both gate on the browser-native `window.confirm(...)`. Verified live by
temporarily injecting a bare `confirm('...')` call into `app.html`'s `<head>` (a synchronous call
that should block all further script execution and page rendering until dismissed) and rebuilding:
the packaged app's window rendered a fully-interactive page straight through it — no dialog ever
appeared, proving the packaged app's WKWebView instance has no `WKUIDelegate` wired up for JS
dialogs at all, so `confirm()` returns immediately (falsy) with nothing shown. This silently hit
every `if (!proceed) return;` gate in the codebase — both the Corpus re-embed button and the Runtime
Backend segmented-control switch were affected identically, the confirm-dialog bug is unrelated to
this session's embedding-model work and would have existed since §16.6's original Tauri wiring; it
simply had no prior report because nobody had hit a `confirm()`-gated control in the packaged app
and noticed the silence before now. The `:5173` dev flow was never affected — real browsers
implement `window.confirm()` natively.

**Fix.** Added `tauri-plugin-dialog` (`src-tauri/Cargo.toml`, registered via
`.plugin(tauri_plugin_dialog::init())` in `lib.rs`; `dialog:allow-confirm`/`dialog:allow-ask`
permissions added to `capabilities/default.json`) plus the `@tauri-apps/plugin-dialog` /
`@tauri-apps/api` npm packages — the first genuine use of any Tauri-specific JS API in this
frontend; previously the Rust shell was entirely invisible to the Svelte code. New
`localist-ui/src/lib/confirmDialog.ts` exports `confirmDialog(message, title?): Promise<boolean>`,
branching on `@tauri-apps/api/core`'s `isTauri()`: inside the packaged app it calls the plugin's
`confirm()` (a real native `NSAlert`-backed dialog, confirmed via the same injection technique —
this time the dialog rendered, showed Cancel/OK, and blocked as expected); in the browser dev flow
it falls back to `window.confirm()` unchanged. Both call sites in
`routes/settings/+page.svelte` (`handleReembedCorpus`, `selectRuntimeBackend`) now `await
confirmDialog(...)` instead of calling `confirm()` synchronously.

**Live-verified end-to-end (2026-09-05)**, both before and after, via the same startup-injection
technique (temporary, reverted before landing) against real debug builds — not just unit/type
checks: pre-fix, an injected `confirm()` call was silently skipped with no dialog; post-fix, an
injected `confirmDialog()` call showed a real native dialog and correctly blocked. Real corpus and
chat_turns staleness on the user's actual desktop install were then cleared directly via
`POST /memory/reembed` / `-chat-turns` (203/204 chat turns — one row's embed call failed and was
skipped per `reembed_chat_turns()`'s existing per-row try/except, left for a future manual retry,
not investigated further this session) so their real data reflects `nomic-embed-text:latest`
end-to-end.

**A related latent bug, not yet hit but now visible from the same root cause:**
`reembed_corpus()`/`reembed_chat_turns()` (`memory_manager.py`) unconditionally clear
`_corpus_stale`/`_chat_turns_stale` and advance the `embedding_provenance` row after a run,
regardless of how many individual documents actually failed to embed (`reembedded < total`). A
corpus where *every* row's embed call failed (e.g. a genuinely unreachable Ollama daemon mid-run)
would still be marked fresh and provenance-advanced, leaving stale vectors under a false "not stale"
flag. Not triggered here — the live run above succeeded for all but one row — but flagged as a
pre-existing gap worth closing (e.g., only clearing the flag when `reembedded == total`, or
surfacing a partial-failure warning distinct from full success) rather than assumed fixed by this
session's changes.

**Test suite:** no backend changes in this entry — frontend/Rust only.
`localist-ui`'s `npm run check` clean (0 errors/warnings) before and after.

**Open items:**
- The `reembedded < total` silent-success gap above (`memory_manager.py`) — not closed this
  session. **Closed 2026-10-18 in §16.23:** provenance advances only when every row succeeded,
  with per-row retry.
- No automated test covers the Tauri-webview dialog path (inherently hard to unit-test — this was
  caught and fixed via live injection against a real build, not a test file). A future regression
  here would need the same manual technique to catch, or a Tauri-specific e2e harness this project
  doesn't have yet.

### §16.17 — Live, in-app semantic-gating threshold calibration (2026-09-06)

**The gap this closes.** §16.15's `_VALIDATED_MODEL_THRESHOLDS` dict (planner.py) gave
`nomic-embed-text:latest` its own validated threshold set instead of falling all the way through to
disabled semantic gating — but that dict is populated entirely by a developer manually running
`diagnostics/nomic_embed_text_threshold_probe.py` against a real embedding model, reading a
markdown report, and hand-transcribing four numbers into source. A user who picks any *other*
Ollama embedding model via `POST /settings/embedding-model` (§16.14) had no way, from inside the
running app, to get real semantic gating for it — permanently stuck disabled unless a developer
repeated that whole manual cycle and shipped a new build. Full design record:
`PLAN_semantic_gating_calibration.md`.

**`threshold_calibration.py` — `calibrate_thresholds(embed_fn) -> CalibrationResult`.** Reuses the
exact same fixture battery as the offline diagnostic (extracted into
`threshold_calibration_fixtures.py`, the single source of truth both paths read from, so a live
result stays directly comparable to a hand-reviewed one) and `planner.py`'s own
`_cosine_similarity`/template constants. For each of the four gates
(`explicit_search_action`/`lookup_request`/`research_intent`/`episodic_relevance`), scores every
fixture utterance and picks a threshold via **Youden's J statistic** (max TPR−FPR over a fixed
grid, matching the diagnostic script's own grid so live and offline results stay comparable) —
chosen over a stricter "lowest threshold with zero false positives" rule because this tier is
realistically the dominant experience for most end users, who are unlikely to know they need two
different Ollama models (one chat, one embedding) loaded to get real semantic gating at all, so it
earns the same statistical rigor as the hand-tuned thresholds, not a cheaper heuristic.

A gate whose best achievable separation doesn't clear `_MIN_ACCEPTABLE_J` (0.5) comes back marked
**degenerate** (`threshold=None`) rather than shipping an unreviewed, possibly-harmful value —
resolution is **per-gate**, not per-model: a model can calibrate cleanly for `lookup_request` while
`episodic_relevance` stays degenerate for it. `explicit_search_action` has no dedicated
true-positive category in the original battery (a gap inherited from the hand-tuning diagnostics,
which never built one either); it reuses `lookup_request`'s positive pool as a proxy, exactly how
the original hand-tuning comments already framed that relationship — a model that doesn't actually
treat "look up X" phrasing as ESA-positive will legitimately calibrate degenerate for it rather than
getting a guessed threshold. `_cosine_similarity` normalizes internally, so calibration doesn't
inherit any assumption that a new, untested model returns unit-length vectors. An `embed_fn`
failure or empty-vector response mid-battery is caught per-utterance and just thins the affected
gate's pool (tending it toward degenerate) rather than raising — a wider range of user-picked
models means more chances of a timeout/error/wrong-dimension response than the two models
(`embeddinggemma`, `nomic-embed-text`) actually tested against this feature so far.

**Persistence — schema v17, `embedding_model_thresholds`.** One row per model
(`model TEXT PRIMARY KEY`, one nullable `REAL` column per gate, `calibrated_at REAL NOT NULL`).
Nullable, not `NOT NULL` as originally sketched — a fixed requirement caught while implementing:
the per-gate degenerate design means a row must be able to hold a partial result, and `NULL` means
"degenerate as of `calibrated_at`", not "unset". `MemoryManager.get_calibrated_thresholds(model)`
returns `None` only when the model has never been calibrated at all, distinct from an empty dict
(calibrated, every gate came back degenerate) — this distinction is what lets the auto-calibration
trigger below avoid repeatedly re-attempting a model that's already been tried and failed.
`set_calibrated_thresholds(model, thresholds)` always replaces the full row, so re-running
calibration correctly clears a gate that used to calibrate cleanly but no longer does (e.g. the
battery/methodology improved, or a model was re-pulled under the same tag with different weights).

**`Planner`'s tiered resolution, extended.** Previously two-tier (tuned model's own constants →
`_VALIDATED_MODEL_THRESHOLDS` → disabled, all-or-nothing per model). Now resolved **per gate**,
independently, across five tiers: tuned → validated (highest trust, hand-reviewed) →
**auto-calibrated (persisted, `Planner`'s new `calibrated_thresholds` constructor param,
threaded through `ControllerAgent` from `main.py`'s `_build_controller()` via a new
`_derive_calibrated_thresholds()` helper, mirroring `_derive_active_embedding_model_name()`)** →
**lexical-fallback (built same day, `PLAN_semantic_gating_calibration.md` §9 —
`planner._LEXICAL_FALLBACK_THRESHOLDS`, Youden's J applied to `bm25.score_documents()` scores
instead of cosine, calibrated ONCE offline via `diagnostics/calibrate_lexical_fallback_thresholds.py`/
`threshold_calibration.calibrate_lexical_thresholds()` and checked into source since BM25 doesn't
shift per embedding model — all four gates calibrated cleanly)** → disabled. The tier-resolution
logic itself was extracted into a standalone, pure
`planner.resolve_gate_tiers(embedding_model_name, calibrated_thresholds) -> dict[str, str]`
function so `Planner.__init__` and `GET /health` (below) can never disagree about which tier is
active for a given gate.

**Lexical-fallback scoring — additive, not a rewrite.** `Planner._lexical_search_intent_scores()`
(Priority 3) / `_lexical_episodic_relevance()` (Priority 5) score `lowered` via BM25 against the
same `_SEARCH_INTENT_TEMPLATES`/`_EPISODIC_RELEVANCE_TEMPLATES` trigger phrases cosine similarity
uses, computed only when `Planner._lexical_fallback_active(gate_name)` is true, and wired into
`_priority3_tool()`/`_priority5_episodic()` as new code additive to the existing cosine logic —
deliberately not merged into `_semantic_search_intent()`/`_episodic_semantic_relevance()` itself,
since a BM25 score and a cosine score are on two entirely incomparable scales (mixing them into one
dict risks silently comparing a BM25 threshold like `2.83` against a cosine score that can never
exceed `1.0`). Priority 3's lexical path reuses the cosine path's negative-filter collision list
(`_ALL_SEARCH_NEGATIVE_FILTERS`) as a conservative pre-filter, but without that path's model-based
tie-break (`_resolve_negative_filter_conflict`) — a known collision phrase just suppresses the
lexical signal outright, matching this file's general fail-closed posture rather than adding a
second inference-based escalation path.

**True keyword-only coverage — landed same day, after an initial deliberate deferral.** The first
cut of this tier only activated `_lexical_fallback_active(name)` for a real, *named*, non-tuned
embedding model with no validated/auto-calibrated entry for that specific gate — not for true
keyword-only (`embedding_model_name is None`, `embed_fn is None`), even though
`_LEXICAL_FALLBACK_THRESHOLDS` covers every gate. That first, broader attempt (wiring the check
through `resolve_gate_tiers()` itself, so `embedding_model_name is None` resolved per-gate to
lexical-fallback/disabled like any other non-tuned case) broke ~28 pre-existing tests: a very large
surface (P3's github/hacker-news/url-fetch guard tests, the explicit-date signal tests, and others)
constructs a keyword-only `Planner` specifically to test unrelated literal-keyword logic in
isolation, with zero additional signal expected.

Rather than permanently drop the keyword-only half, the fix was narrowed and finished the same day:
`resolve_gate_tiers(None, …)` still reports `"tuned"` (labeling-only — that value is inert without
embed_fn regardless), but `Planner._lexical_fallback_active(name)` now ALSO returns true whenever
`self._embed_fn is None`, checked directly rather than inferred from the tier label. Of the ~28
originally-broken tests, ~21 were already resolved by an earlier fix in this same pass (the
cosine-scale/lexical-scale threshold-mixing bug below); the remaining 7 were updated forward, not
worked around:
- `_planner_with_mocked_semantic()` (the shared test helper backing `TestPriority3SemanticGating`/
  `TestExplicitDateSignal`) now also stubs `_lexical_fallback_active` to `False` — those tests exist
  specifically to test the mocked cosine gate boundary in isolation, and a real BM25 score against
  the literal instruction text would otherwise be a second, uncontrolled signal source defeating
  that isolation.
- Two genuine keyword-only routing tests (`TestPlannerP3GithubRelease::test_file_op_guard_defers_to_p3`,
  `TestPlannerP1cPinnedDiff::test_pinned_page_with_tool_need_routes_compound`) had their
  `tools_to_call` assertions relaxed from exact-list equality to membership checks — a keyword-only
  session can now legitimately pick up an additional `web_search` signal from BM25 alongside its
  guarded tool (`file_op`/`url_fetch`), which is the intended, if lower-precision-than-cosine,
  behavior of this tier, not a bug.

**Two triggers, one shared code path (`main.py`'s `_calibrate_and_persist()`).** Automatic,
zero-extra-clicks first-time calibration on `POST /settings/embedding-model` — runs only when the
new model has neither a validated entry nor an existing persisted row (`_needs_first_time_
calibration()`), and runs *before* `_build_controller()` so the freshly-persisted thresholds are
what the new `Planner` instance actually resolves. Manual, always-re-runs recalibration bundled
into `POST /memory/reembed`'s existing "fix things after switching embedding models" flow — the
button users already associate with that task — as a second phase after the corpus re-embed
completes, followed by a controller rebuild so the refreshed thresholds take effect immediately
rather than waiting for a restart. Both endpoints' response bodies gained a `calibration` field
(the four thresholds plus per-gate `degenerate`/`reason`/sample-size metadata).

**Settings UI trust badge.** `GET /health` gained `active_embedding_model_name` (the *resolved*
name `Planner` actually compares against `_TUNED_EMBEDDING_MODEL`, not the raw `embedding_model`
setting — those can differ, e.g. under the `EmbeddingEngine`-fallback-on-clear case) and
`gate_tiers` (per-gate tier, via `resolve_gate_tiers()`), refreshed on every existing 15s health
poll — not just transiently after a switch/reembed response, so the badge is correct on page load
too. The Settings page's "Embedding Model — Ollama" card shows a badge for the *worst* tier across
the four gates (reusing the existing `badge badge-{variant}` pill pattern), with a hover tooltip
breaking down each gate individually, and both the switch/reembed confirmation messages now append
a `"Recalibrated semantic gating for {model} (ESA=…, LR=…, RI=…, episodic=…)."`-style summary when
calibration ran.

**Test suite:** `test_calibration.py` (15 tests — Youden's J selection math, the
degenerate floor, empty-pool handling, end-to-end `calibrate_thresholds()` behavior including
embed_fn-failure resilience and non-unit-length-vector consistency, plus
`TestCalibrateLexicalThresholds`'s 3 tests covering the real, non-stubbed BM25 calibration run and a
drift tripwire against `planner._LEXICAL_FALLBACK_THRESHOLDS`); `TestSchemaV17Migration` added to
`test_retention_sweep.py` (3 tests, mirroring `TestSchemaV16Migration`'s real-on-disk-DB
convention); `TestCalibratedModelThresholds` (updated for the new tier's presence) and
`TestLexicalFallbackTier` (9 tests — real `_priority3_tool()`/`_priority5_episodic()` routing via
BM25 for both a named-model-with-a-gap and a true-keyword-only session, positive/negative fixture
utterances each) added to `test_planner.py`;
`TestAutomaticFirstTimeCalibration`/`TestReembedRecalibration` added to
`test_main_embedding_model_switch.py` (6 tests covering both triggers' endpoint wiring);
`TestHealthGateTiers` (5 tests, updated for the new tier) covering `GET /health`'s new fields. Full
suite 1576 → 1612 passed. Three real bugs were caught by this work and fixed before landing: (1)
`_youden_calibrate()`'s "poor separation" branch was returning a real numeric `threshold` even when
`degenerate=True` (only the separate "empty pool" branch honored the module's own documented
promise that `threshold is None` whenever `degenerate` is `True`) — now consistent across both
branches; (2) a first, broader implementation of the lexical tier made `embedding_model_name is
None` resolve per-gate through `resolve_gate_tiers()` itself, which broke ~28 pre-existing tests
that construct a keyword-only `Planner` as a test shortcut — narrowed to check `embed_fn is None`
directly in `_lexical_fallback_active()` instead, as described above; (3) the shared mocked-cosine
test helper (`_planner_with_mocked_semantic()`) needed to explicitly neutralize the new lexical path
once keyword-only coverage landed, or its isolation guarantee (only the mocked score can fire) would
have been silently broken by real BM25 scoring against the literal instruction text.

**Open items:**
- No UI surface yet for *triggering* recalibration independent of a corpus re-embed (e.g. if only
  the calibration methodology changes, not the corpus) — bundled into "Re-embed Corpus Now" per an
  explicit decision that a separate action wasn't worth the added UI surface, but revisit if that
  assumption turns out wrong in practice.
- `_VALIDATED_MODEL_THRESHOLDS`'s own addition (§16.15's cross-reference, `nomic-embed-text:latest`)
  was never actually documented in this file under its own section — a pre-existing doc gap noticed
  while writing this entry, not fixed here (out of scope for this pass).

### §16.18 — MLX EmbeddingGemma retired: `EmbeddingEngine` and the "tuned" gate tier removed (2026-09-06)

Followed through on a decision already reflected in `README.md` from a prior session (embeddings
documented as "Ollama-served, or zero-config BM25 keyword-only" — no MLX option): removed
`EmbeddingEngine` (`backend/src/localist/embedding_engine.py`, the standalone MLX-LM/EmbeddingGemma
wrapper) both as a packaging dependency (`backend/pyproject.toml`'s `[mlx]` extra) and as a
user-facing embedding option (`Settings.embedding_engine_enabled` /
`LOCALIST_EMBEDDING_ENGINE_ENABLED`). See `PLAN_retire_mlx_embeddinggemma.md` (repo root) for the
full inventory this pass worked from.

**Why this was more than a routine dependency removal:** `planner.py`'s entire hand-tuned
semantic-gating threshold system (`_SEMANTIC_GATE_THRESHOLDS`, `_RESEARCH_INTENT_THRESHOLD`,
`_EPISODIC_RELEVANCE_THRESHOLD`, and the `_TUNED_EMBEDDING_MODEL`-keyed "tuned" tier described in
§16.4/§16.15/§16.17 above) was calibrated specifically against
`mlx-community/embeddinggemma-300m-4bit`. Deleting model support without deciding what replaced
that tier would have left dead, unreachable code and stale threshold constants tied to a model no
longer in the codebase.

**Decision: collapsed 5 tiers to 4, no new pinned "tuned" model.** The prior resolution order —
tuned → validated → auto-calibrated → lexical-fallback → disabled — is now **validated →
auto-calibrated → lexical-fallback → disabled**. `_VALIDATED_MODEL_THRESHOLDS`'s existing
`nomic-embed-text:latest` entry (§16.15, same hand-reviewed rigor "tuned" ever had, just added via
the newer per-model dict shape) becomes the top tier as-is — no new diagnostic work was needed.
`resolve_gate_tiers()`'s old `embedding_model_name is None or embedding_model_name ==
_TUNED_EMBEDDING_MODEL: return "tuned"` special case is gone; `None` (true keyword-only) now flows
through the same general per-gate loop as any other unrecognized model, landing on
"lexical-fallback" for all four gates since `_LEXICAL_FALLBACK_THRESHOLDS` (§16.17) covers all of
them. Rejected alternative: promoting a new model into a renamed `_TUNED_EMBEDDING_MODEL` constant —
would have required fresh diagnostic work for no material trust improvement over the existing
validated-tier shape, and reintroduced the "assume one canonical model" framing this multi-session
project was deliberately moving away from.

**A real bug fix, not just a refactor:** before this change, a true keyword-only session was
labeled `"tuned"` by `resolve_gate_tiers()`, which the Settings UI's trust-badge logic rendered as a
green "hand-validated" badge — actively misleading, since no cosine scoring ever ran in that case.
It now correctly shows "keyword fallback."

**What changed, by file:**
- `planner.py` — deleted `_TUNED_EMBEDDING_MODEL`, `_SEMANTIC_GATE_THRESHOLDS`,
  `_RESEARCH_INTENT_THRESHOLD`, `_EPISODIC_RELEVANCE_THRESHOLD` and their tuned-tier-specific
  comment blocks; `resolve_gate_tiers()` and `Planner.__init__`'s per-gate resolution now run
  unconditionally (no more "only if not the tuned model" branch), defaulting to empty/`None`
  thresholds rather than tuned-tier constants.
- `main.py` — removed the `EmbeddingEngine` import, `Settings.embedding_engine_enabled`,
  `AppState.embedding_engine`; `_configure_embedding_source()` and
  `_derive_active_embedding_model_name()` collapsed from three tiers to two (runtime-backend embed /
  keyword-only); `GET /health` and `POST /settings/embedding-model` simplified to match — clearing
  the runtime-backend embedding model now drops straight to keyword-only, no second tier to fall
  back to.
- Deleted `embedding_engine.py`, plus the standalone `backfill_embeddings.py` /
  `backfill_episode_embeddings.py` scripts (found during the sweep, not in the original inventory —
  both imported `embedding_engine` directly and had no purpose left once it was gone).
- `backend/pyproject.toml` — removed the `[mlx]` extra.
- `start_localist.sh` — removed the first-run EmbeddingGemma-download prompt block.
- `localist-ui/src/routes/settings/+page.svelte` — the Embedding Model card's hardcoded
  `mlx-community/embeddinggemma-300m-4bit` status string now reports whichever model is actually
  active (`$health.active_embedding_model_name`); nearby copy referencing MLX/EmbeddingEngine as an
  alternative reworded.
- Tests: `test_planner.py` (`TestTunedEmbeddingModelGuard` replaced with a smaller
  `TestNoneModelNameFallsToLexical`; ~10 tests updated to pass an explicit
  `embedding_model_name="nomic-embed-text:latest"` now that an unset model name no longer gets
  tuned-tier cosine defaults); `test_embedding_settings.py` (full rewrite for the
  two-tier shape); `test_main_embedding_model_switch.py` and `test_main_health_gate_tiers.py`
  (dropped tuned/`EmbeddingEngine`-fallback-specific cases); `test_embedding_provenance.py` /
  `test_chat_turns_semantic_search.py` / `test_chat_turns_endpoints.py` /
  `test_main_memory_reembed.py` (repointed hardcoded `embeddinggemma` fixture strings at a neutral
  model name — fixture data only, no tier-specific behavior involved).
- `THIRD_PARTY_LICENSES.md` — removed the `mlx-embeddings` (GPLv3) dependency row and the
  EmbeddingGemma model-weights section; noted the remaining `mlx`/`mlx-lm`/etc. rows in the full
  package table are incidental to the dev venv (pulled in by other local tooling), not a declared
  dependency of this repo.
- `CLAUDE.md` — setup command drops `[mlx]`; embedding precedence description updated to two-tier.

**Not touched (explicitly out of scope, low priority):** `test_graph.py` / `test_wiki_doc.py`
still contain EmbeddingGemma mentions inside *sample wiki-page fixture content* (parsing test
fixtures, not functional assertions) — left as-is per the original plan's own priority call.

**Test suite:** full backend suite 1599 passed / 0 failed after this pass; frontend
`svelte-check` 0 errors / 0 warnings.

### §16.19 — Foundry backend retired (2026-09-13)

Azure AI Foundry support removed entirely. `FoundryRuntimeClient`
(`foundry_runtime_client.py`) deleted; its `_iter_sse_chunks` SSE helper moved verbatim into
`omlx_runtime_client.py`, its only remaining consumer. `_REGISTRY` in `runtime_factory.py`
reduced to `omlx`/`ollama`. `Settings.chat_model_foundry` and `Settings.foundry_url` fields
removed from `main.py`; `LOCALIST_RUNTIME_BACKEND` default changed from `"foundry"` to `"omlx"`.
Frontend `RUNTIME_BACKENDS`/`RUNTIME_BACKEND_LABELS` (`model.ts`) reduced to two entries, with
`readStoredBackend()`'s fallback changed to `"omlx"`. `backend/.env.example` updated to match.
`backend/tests/runtime/test_runtime_is_local.py`'s `test_foundry_is_always_local` case removed, along
with related fixture fields across the runtime-backend-switch/health-gate/embedding-switch test
files. Full backend suite: 1598 passed / 0 failed after this change.

### §16.20 — First-run chat-model auto-selection (2026-10-17)

**Problem.** A fresh desktop install starts with no `.env` in `~/Library/Application Support/Localist`,
so `_resolve_chat_model()` returns `None` and `runtime_factory.py`'s hardcoded per-backend default
applies: oMLX → `gemma-4-e4b-it-4bit` (one specific build), Ollama → `""`. Any user whose backend
serves a different model got a reachable backend with `chat_model_found: false`. Chat then never
reached a model, and nothing explained why. The trigger was a report against the packaged app. In
that case a stray global `LOCALIST_CHAT_MODEL=gemma4:31b-cloud` (carried over from a dev `.env`
during the §25 migration) shadowed the correct `LOCALIST_CHAT_MODEL_OMLX` pin. That exact variant
can't occur on a fresh install, because nothing writes the global override, but the hardcoded-default
variant can.

**Fix.** Two new helpers in `main.py`:
- `_pick_default_chat_model(models)` skips non-chat catalog entries (`_NON_CHAT_MODEL_MARKERS`: any
  id containing `embed`, `rerank` or `markitdown`, case-insensitive) and prefers local models over
  Ollama Cloud ones (`-cloud`/`:cloud`, which need `ollama signin`). It falls back to a cloud model
  only when nothing local qualifies.
- `_autopick_chat_model_if_unconfigured(settings, backend, runtime, health)` (renamed
  `_recover_missing_chat_model()` and generalized in §16.22) acts only when the
  backend is reachable, its chat model wasn't found, and **nothing was configured for it** (no
  global override, no per-backend pin). It then picks a model, persists it as that backend's pin
  (Settings field + `.env`, so the choice is stable across restarts) and returns a rebuilt,
  re-checked runtime. An explicitly configured model is never replaced; that case only logs a
  warning naming the models the backend actually serves.

Wired into `lifespan()` (before `_state.runtime` is set) and `POST /settings/runtime-backend`
(inside `_runtime_switch_lock`, after the reachability check; the response's `chat_model` is now
resolved after the auto-pick). Deliberately **not** wired into `GET .../models`, which must never
mutate state, or into `POST .../chat-model`, where the pin is explicit by definition.

**Corrected 2026-10-19 (§16.24):** for Ollama, the hardcoded default `""` never reached the auto-pick.
`OllamaRuntimeClient` raised `ValueError` on an empty `chat_model` at construction (§16.4), so
startup crashed and a live switch returned a 500. Until §16.24 the auto-pick only ever worked on oMLX.

**Not addressed here (planned follow-ups):** a chat-view banner when the backend is reachable but no
usable chat model is found (phase 2); a missing explicit global override shadowing a valid
per-backend pin (phase 3).

Tests: `TestPickDefaultChatModel`, `TestAutopickChatModelIfUnconfigured` and
`TestSwitchAutopicksUnconfiguredChatModel` in `tests/api/test_main_runtime_backend_switch.py`. Full suite
1609 passed.

### §16.21 — Chat-view model status banner (2026-10-17)

**Problem.** When the runtime backend was reachable but its chat model wasn't found (or it wasn't
reachable at all), the only signal anywhere in the UI was the conversation appbar chip turning
yellow or red. Chat just silently failed. §16.20 removes the most common first-run cause, but an
explicitly configured model can still go missing (unloaded, renamed, or a stale `.env`).

**Fix.**
- `GET /health` gains `chat_model`: the id the active runtime is actually configured with, after
  `_resolve_chat_model()` and `runtime_factory.py`'s fallback. Both runtime clients' `health_check()`
  now include it in their result dict, reachable or not.
- New `localist-ui/src/lib/components/ModelStatusBanner.svelte`, mounted at the top of `ChatPanel`.
  It is driven entirely by the existing 15s health poll and clears itself on the next healthy poll.
  It has four states:
  - **Localist backend down:** `GET /api/health` itself failed, tracked by a new `api_ok` flag on the
    `health` store.
  - **Runtime backend unreachable:** shows `base_url`.
  - **Reachable, but no chat models listed at all.**
  - **Reachable, configured model missing:** names `chat_model`, lists the available chat models
    (filtered with the same markers as `_NON_CHAT_MODEL_MARKERS`) and links to `/settings#chat-model`.
  - Every state has a "Check again" button that calls `checkHealth()` without waiting for the poll.
  - Hidden until the first poll answers, so a normal launch never flashes it.
  - **Corrected 2026-10-17 (v0.1.1 live test):** the line above was wrong. In the packaged
    app the UI's first poll ran before the backend sidecar was up, so every launch showed the red
    "Can't reach the Localist backend" banner for up to one 15s interval. Fixed in `stores/server.ts`:
    - Polling is now a `setTimeout` chain. It checks every 2s until the backend first answers, then
      every 15s.
    - New `ever_ok` and `startup_grace_over` fields (20s grace from when polling starts) feed
      `isStillStarting()`. While it returns true, the banner stays hidden and the appbar chip shows
      "checking" instead of "offline".
    - After the grace period, or if the backend answered before and then stopped, the banner reads
      "Can't reach the Localist backend. Try restarting Localist…".
    - Verified live with the dev UI against a backend started late: no banner at about 4s, banner
      after 20s, cleared on the next check once the backend came up.
  - **Updated 2026-10-18 (§7, Settings startup race):** the 2s polling now continues until the
    backend first answers, rather than stopping when the 20s grace runs out. The new
    `backendReady()` gates the UI's fetch-once loaders on that first answer, so a slow cold launch
    shouldn't add up to a full 15s interval on top. The banner's grace behavior is unchanged.

**Known gap (closed in §16.22):** §16.20's auto-pick runs only at startup and on a backend switch. If a
new user launches Localist before starting oMLX/Ollama, startup sees an unreachable backend and
skips the auto-pick. When the backend later comes up, its hardcoded default may be missing, and this
banner (correctly) reports it. The auto-pick doesn't retry on its own.

Tests: `TestHealthCheckReportsChatModel` (`test_omlx_runtime_client_concurrency.py`) and
`TestHealthChatModel` (`test_main_health_gate_tiers.py`). Frontend has no test runner;
`npm run check` reports 0 errors.

### §16.22 — Stale global chat-model override demoted; poll-time chat-model recovery (2026-10-17)

**Problems.**
- **Stale global override.** A global `LOCALIST_CHAT_MODEL` that the active backend doesn't serve
  shadowed a valid per-backend pin, because `_resolve_chat_model()` always gives the override
  priority. This was the original incident behind §16.20: `gemma4:31b-cloud` was carried over from a
  dev `.env` and hid `LOCALIST_CHAT_MODEL_OMLX=gemma-4-e4b-it-4bit`.
- **Backend started late.** §16.21's known gap: recovery ran only at startup and on a backend
  switch, so a backend that came up after Localist never got one.

**Fix.** §16.20's helper is now split into three:
- **`_plan_chat_model_recovery(settings, backend, models)`** decides what to do and has no side
  effects. It returns one of:
  - `("demote-override", pin)`: the override isn't served here but this backend's pin is.
  - `("autopick", model)`: nothing is configured; this is §16.20's behavior, unchanged.
  - `None`: not recoverable without the user.
- **`_demote_global_chat_model_override(settings)`** works **in-process only**. It copies the
  override onto every per-backend pin that is still unset, so each other backend keeps resolving to
  exactly what the override gave it, then clears the override. `.env` is never touched, so the
  demotion and its warning re-run on every startup until the user removes the line.
  `_resolve_chat_model()`'s documented precedence is unchanged.
- **`_recover_missing_chat_model(..., *, warn_if_unrecoverable=True)`** carries out the plan, then
  rebuilds and re-checks the runtime.

New `_recover_chat_model_on_poll()` hooks this into `GET /health`:
- It runs on the existing 15s UI poll and takes `_runtime_switch_lock` only when the pure plan says
  there is something to do, so a steady-state poll never contends with a real switch.
- Under the lock it bails out if `_state.runtime` changed while it waited.
- On success it rebuilds the controller exactly as `switch_runtime_backend()` does, never
  re-deriving `embed_fn` (§16.5).
- It passes `warn_if_unrecoverable=False` so an unfixable state doesn't log every 15s; the §16.21
  banner reports it instead.

An explicitly chosen model is still never replaced by an auto-pick.

Tests: `TestPlanChatModelRecovery`, `TestDemoteGlobalChatModelOverride`,
`TestRecoverMissingChatModelDemotesStaleOverride` and `TestHealthPollRecoversChatModel` in
`tests/api/test_main_runtime_backend_switch.py`. One §16.21 test (`TestHealthChatModel`) now pins an
explicit model so its missing model stays unrecoverable. Full suite 1624 passed.

### §16.23 — One re-embed covers every store; partial failures stay stale (2026-10-18)

**Problem.** Two gaps came up after moving the desktop install to oMLX with
`embeddinggemma-300m-4bit` (the 768-dim model oMLX serves on `/v1/embeddings`; listed
alongside the oMLX chat models in §16.1):
- **The Settings re-embed button skipped chat history.** It called only `POST /memory/reembed`,
  which re-embedded the wiki/raw corpus. `POST /memory/reembed-chat-turns` had no UI caller, so
  chat history stayed on the previous model's vectors (`chat_turns_stale`, keyword-only search)
  after every embedding switch. Confirmed live: after a button re-embed, 62 of 78 rows still held
  nomic vectors, 14 had none, and the `chat_turns` provenance row still read
  `nomic-embed-text:latest`.
- **A partial failure was recorded as success.** This is the open item from §16.15.
  `reembed_corpus()`/`reembed_chat_turns()` skipped any row whose embed call failed, then still
  advanced provenance and cleared the stale flag. The store was left mixing two models' vectors,
  with nothing flagging it.

**Fix.** Changes are in `memory_manager.py` and `main.py`.
- **`POST /memory/reembed` re-embeds every store.** It runs corpus, then chat_turns, then
  episodes, then calibration as before.
  - Episodes go through a new public `MemoryManager.reembed_episodes()`. It shares
    `_reembed_episodes_locked()` with the startup auto-correct, so a partially failed startup run
    doesn't have to wait for the next boot.
  - The response keeps its top-level corpus `reembedded`/`total`/`model` and adds `chat_turns` and
    `episodes` (`ReembedStoreCounts`).
  - `POST /memory/reembed-chat-turns` stays for direct callers.
- **Per-row retry.** All three stores go through `_reembed_rows_locked()` →
  `_embed_with_retry()`.
  - Each row gets `1 + len(_REEMBED_RETRY_DELAYS_S)` attempts (currently 3, sleeping 0.5s then
    2s).
  - A wrong-dimension vector is not retried, since it's deterministic.
  - After `_REEMBED_ABORT_AFTER_CONSECUTIVE_FAILURES` (3) consecutive rows fail every attempt, the
    store gives up and reports every remaining row as failed. The run holds `self._lock`, so
    retrying a whole large corpus against a dead backend would stall all DB access.
  - The startup episodes auto-correct uses the same path, so it costs up to 2.5s per failing row,
    and nothing extra when no row fails.
- **All-rows rule for every store.** `_finish_store_reembed_locked()` advances provenance only
  when no row failed, matching what episodes already did.
  - On a partial failure the store stays stale, unless its provenance already names the active
    model. In that same-model refresh case the failed rows' old vectors are still in the right
    space, so dropping to keyword-only would be a regression.
  - Rows that succeeded keep their new vectors, so re-running the button only has the failures
    left to fix.
  - Every store result carries `failed_ids`.

**UI (§7, Settings).**
- The "Corpus Embeddings" card is now **"Re-embed Memory"** ("Re-embed Memory Now").
- It shows a stale badge for documents and for chat history (`chat_turns_stale` was already on
  `GET /memory/stats`, just unused).
- The result line is per store, e.g. "Documents 42/42 · Chat history 78/78 · Episodes 69/69".
- A partial failure shows a warning listing failed counts per store, with a re-run hint.

**Tests.**
- `test_embedding_provenance.py`:
  - `TestReembedEpisodes`
  - `TestReembedRetry`: transient retry, persistent failure stays stale, re-run completes,
    same-model refresh not stale, consecutive-failure abort, no retry on wrong dimension, chat_turns
    partial failure.
- `test_main_memory_reembed.py`: the endpoint re-embeds chat_turns and episodes and surfaces
  `failed_ids`.
- Seven existing exact-dict assertions were updated for the new `failed_ids` field, by design.
- Full suite 1641 passed. `localist-ui` `npm run check` clean.

**Not yet live-verified.** The desktop app runs the packaged backend and UI, so this ships with
the next build. Verify there by re-embedding once after an embedding-model switch and confirming
all three provenance rows advance.

**Open items:**
- **Closed 2026-10-19 (§16.26):** episodes still have no stale flag. After a partial failure
  their provenance stays on the old model (retried at next boot), but episodic retrieval keeps
  using the mixed vectors until then. Adding the flag would change retrieval behavior, so it was
  left out of this change. *Resolution:* with per-model storage a store can no longer hold two
  models' vectors. A failed row is empty, falls back to keyword scoring on its own, and is retried
  on the next model check or re-embed. Episodes still need no flag.
- **Closed 2026-10-19 (§16.25), except the re-embed cost:** `settings.embedding_model` is still
  one global value rather than per-backend pins (cf. the chat model's §16.20/§16.22). Switching
  backends carries an embedding model ID the other backend doesn't serve, and every switch back and
  forth needs another full re-embed. Pins are in place. The re-embed cost on a switch between
  different models remains, and is the next phase (per-model vector storage).
- **Closed 2026-10-19 (§16.27), except the recall-floor measurement:** `POST
  /settings/embedding-model` still refuses oMLX with a 409, and the Embedding Model card is
  Ollama-only. On oMLX the model can only be set via `.env` plus a restart, and first-time
  semantic-gating calibration (which only that endpoint triggers) never runs, so all four gates
  stay `lexical-fallback`. *Still open, separately:* the `min_score=0.45` episodic recall floor was set for nomic.
  EmbeddingGemma scored the right episode 0.387 on a live turn, below the floor. It also gets no
  task-prefix formatting (`task: … | query: …`), which the model was trained to expect. Measure
  both before changing the floor.

### §16.24 — Settings shows the chat model in use; an unconfigured Ollama reaches the auto-pick (2026-10-19)

**Problems.**
- **The Chat Model dropdown showed "Select a model…"** instead of the model in use (§7's open item
  from the Settings startup race). It read `modelConfig.chat_model`, which nothing ever set. A
  previewed (inactive) backend had no source for its model at all, since `GET /health` only
  describes the active backend.
- **An unconfigured Ollama crashed startup.** Found during this change's live check, after removing a
  stale `LOCALIST_CHAT_MODEL` and an unserved `LOCALIST_CHAT_MODEL_OLLAMA` from the dev `.env`.
  `OllamaRuntimeClient.__init__` raised `ValueError` on an empty `chat_model` (§16.4), so
  `lifespan()` died in `create_runtime()` before §16.20's auto-pick could run. A live switch to an
  unconfigured Ollama took the same path and returned a 500.

**Fix.**
- **`GET /settings/runtime-backend/{backend}/models`** gains:
  - `chat_model`: the id the candidate client was built with, taken from its `health_check()`. This
    is the model the backend runs, or would run once switched to, after `_resolve_chat_model()` and
    `runtime_factory.py`'s fallback. For the active backend it matches `GET /health`'s `chat_model`.
  - `chat_model_source`: `"override"`, `"pin"` or `"default"`, from the new
    `_chat_model_source(settings, backend)`. It names the `_resolve_chat_model()` precedence step that
    decided the model.
  - The endpoint still never reads `_state`.
- **`OllamaRuntimeClient`** constructs with an empty `chat_model`. `health_check()` then reports
  `chat_model_found: false`, so the auto-pick (startup, live switch and poll-time, §16.22) can pick
  and pin a served model. `infer_stream()`, and so `infer()`, raise `RuntimeError` before sending
  anything while no model is set. There is still no default model, so §16.4's reason for the check
  (never silently pull a multi-gigabyte model) still holds.
- Frontend changes are in §7 (Chat Model dropdown, 2026-10-19).

**Verified live (2026-10-19).** Dev backend on a spare port with a second Vite, the packaged app
untouched:
- With the stale override still in `.env`: the dropdown showed `gemma4:31b-cloud` plus the override
  note. An oMLX preview (backend down) read "No models reported by this backend". Switching back
  restored the model.
- With both lines removed: the backend started (before the fix it exited with the `ValueError`),
  auto-picked `gemma4:e4b-mlx` and wrote `LOCALIST_CHAT_MODEL_OLLAMA=gemma4:e4b-mlx`.
- Picking `gemma4:31b-cloud` in the dropdown applied live. `.env` and `GET /health` both followed,
  and no other `.env` line changed.

**Tests.**
- `TestGetRuntimeBackendModels`: the inactive backend's pin, and the override beating the pin.
  `TestChatModelSource` covers the precedence.
- `test_ollama_client.py` is rewritten. An empty model now constructs, `infer()`
  and `infer_stream()` raise before any request, and `health_check()` reports not found.
- `TestUnconfiguredOllamaReachesAutopick` runs the real factory and client, with only Ollama's HTTP
  calls faked: the startup path auto-picks a local model, and a live switch returns 200.
- Two tests expecting the construction-time `ValueError` were removed by design. Full suite 1652
  passed. `localist-ui` `npm run check` clean.

### §16.25 — Per-backend embedding-model pins; the embedder follows the backend (2026-10-19)

**Problem.** §16.23's open item. `settings.embedding_model` was one value for both backends:
- A live switch kept the previous backend's `embed_fn` (§16.5), so embeddings kept working
  in-process. But a restart on the other backend built that client with an embedding model ID it
  doesn't serve, and fell back to keyword-only.
- The only way to give each backend its own model was editing `.env` on every switch.
- `GET /health` reported `embed_model_found` from the active client alone. After a switch that kept
  the old embedder, it read "keyword-only" while embeddings were working.

**Fix.**
- **Pins.** `embedding_model_omlx` / `embedding_model_ollama` (`LOCALIST_EMBEDDING_MODEL_OMLX` /
  `_OLLAMA`), resolved by `_resolve_embedding_model(settings, backend)`. The precedence is the
  reverse of the chat model's: the pin wins, and the legacy `LOCALIST_EMBEDDING_MODEL` is only a
  fallback for a backend with no pin. A global that beat the pin would carry one backend's ID into
  the other, the bug being fixed. Startup, `_create_and_check_backend()`,
  `_configure_embedding_source()` and `_derive_active_embedding_model_name()` (new optional
  `backend` argument) all resolve through it.
- **One-time legacy migration, persisted.** `_migrate_legacy_embedding_model()` runs in `lifespan()`
  after the startup health check. When the active backend has no pin and serves the legacy value,
  it writes `LOCALIST_EMBEDDING_MODEL_<BACKEND>` and blanks `LOCALIST_EMBEDDING_MODEL` in `.env`.
  - This deliberately differs from §16.22's in-process-only chat demotion. Handled in-process only,
    nothing records which backend the value belonged to, so a restart on the other backend would
    apply it there again.
  - Otherwise nothing changes, and the legacy value stays a fallback.
  - If the `.env` write fails, the pin applies in-process, the legacy value is kept, and the next
    start retries.
- **Switching backends** (`_plan_embedding_for_switch()`, which has no side effects, then
  `_apply_embedding_source()`):
  - **Follow:** the target's resolved model is served there. `embed_fn` moves to the new client.
    `MemoryManager.set_embedding_source()` runs, so episodes re-embed in place and corpus/chat_turns
    go stale on a model change. A model with no thresholds gets first-time calibration. This
    happens under `_runtime_switch_lock`, before `_build_controller`.
  - **Keep:** there's no pin, or a pin the target doesn't serve. The current embedder stays, per
    §16.5's original rule. A pin that isn't served produces `embedding_warning`.
  - `RuntimeBackendSwitchResponse` gains `embedding_model`, `embedding_backend`,
    `embedding_warning` and `calibration`.
- **`_state.active_embedding_backend`** records which backend's `embed()` is in use. `GET /health`
  reports it as `active_embedding_backend`. `embed_model_found` is `true` for an embedder kept from
  another backend. `embedding_model` is now the active backend's own resolved choice.
- **`POST /settings/embedding-model`** writes the active backend's pin. Clearing it means "none for
  this backend", not "use the legacy fallback". Any explicit choice retires the legacy global
  (in-process, and written empty in `.env`). It shares `_apply_embedding_source()` with the switch,
  and now runs `set_embedding_source()` off the event loop. The oMLX 409 is unchanged; that's the
  next phase.
- **Switching back clears stale (`memory_manager.py`), a bug found live.**
  `_check_embedding_provenance()` did nothing on a provenance match. So after a switch away and
  back, corpus/chat_turns stayed stale (keyword-only) while every vector was in the active model's
  space. It now clears that store's in-process flag on a match and invalidates the corpus cache.
  - Exception: a store in the new `_mixed_vector_stores`. That's one whose last re-embed into a
    different model failed partway, so its provenance names the old model but some rows hold the
    new model's vectors (§16.23).
  - A completed re-embed lifts that guard.
  - A restart already starts with clean flags, so the in-process guard is no looser than the
    existing behavior. Per-model vector storage removes the mix entirely.

**UI (§7).** The switch shows `embedding_warning` and `warning` in `var(--warning)` under the
Runtime Backend control (`runtimeBackendSwitchWarning`). The Embeddings health badge's tooltip adds
"via <backend>" when the embedder is kept from the other backend. `HealthState` gains
`active_embedding_backend`.

**Verified live (2026-10-19).** Real oMLX (`embeddinggemma-300m-4bit`) and Ollama
(`nomic-embed-text:latest`). The backend ran in a sandbox (`LOCALIST_BACKEND_ROOT` set to a scratch
directory holding copies of the dev `.env`, a snapshot of the 69-episode / 92-turn / 41-document
database, and `wiki/`/`raw/`). The dev `.env`'s `LOCALIST_MEMORY_DB` points at the packaged app's
own database, so running in place would have mutated it.
1. The legacy value migrated to `LOCALIST_EMBEDDING_MODEL_OLLAMA` at startup.
2. Switching to oMLX with no oMLX pin kept nomic via Ollama, and nothing went stale.
3. An unserved oMLX pin kept nomic and returned the warning naming both models.
4. The embeddinggemma pin: the embedder followed, 69 episodes re-embedded in about 3s, corpus and
   chat_turns went stale, and three gates resolved `auto-calibrated` from embeddinggemma's
   already-persisted thresholds, so no calibration ran.
5. Switching back to Ollama re-embedded the episodes to nomic, cleared both stale flags (after the
   fix above), and semantic chat search worked immediately.
6. In Safari: the amber switch warning, and "… via Ollama" on the Embeddings tooltip.

**Tests.**
- New `test_embedding_settings.py` (20 tests): resolution, migration (served, unserved,
  existing pin, write failure), the follow/keep/warn switch cases including calibration, legacy not
  leaking, switching back, `/health` for a kept embedder and for keyword-only, and the endpoint
  writing the pin and retiring the legacy value.
- `TestSwitchBackClearsStale` (4 tests) in `test_embedding_provenance.py`.
- Existing tests updated by design: the endpoint now writes `embedding_model_ollama` /
  `LOCALIST_EMBEDDING_MODEL_OLLAMA`, and the source-selection fixture has the pin fields.
- Full suite 1676 passed. `npm run check` clean.

**Open items:**
- **Closed 2026-10-19 (§16.26):** the re-embed cost on a switch between different models is still
  there. Each direction re-embeds episodes and leaves corpus/chat_turns needing a manual re-embed.
  That's the next phase: per-model vector storage, schema v18, Option A.
- **Closed 2026-10-19 (§16.27):** oMLX still can't be pinned from the UI (the 409, §16.14). In
  the meantime the oMLX pin is set via `.env` plus a restart. That's the phase after.
- The switch response's `chat_model` is the configured value (`None` when the factory default
  applies), unlike the models endpoint's resolved `chat_model` (§16.24). Seen live on oMLX. Cosmetic;
  the UI doesn't read it.

### §16.26 — Per-model vector storage: switching back costs nothing (2026-10-19)

**Problem.** §16.25 made the embedder follow the backend, but each store kept one vector per row.
Every switch between two different embedding models (Ollama `nomic-embed-text:latest` ↔ oMLX
`embeddinggemma-300m-4bit`) therefore re-embedded every episode, and left documents and chat
history stale (keyword-only) until a manual full re-embed, in both directions. The user chose
Option A: keep each model's vectors.

**Design.** Each table's `embedding` column still holds the active model's vectors, so every
existing read and write path is unchanged: `query_corpus()`, chat-history semantic search, episode
similarity, `index_document()`, `add_chat_turn()` and `EpisodicMemoryWriter`. Other models' vectors
live in a new archive. This avoided threading a model name through the roughly ten
`EpisodicMemoryReader`/`EpisodicMemoryWriter` construction sites across four modules, which a
design reading straight from a model-keyed table would have needed.
- **Schema v18** (`_ensure_embedding_archive_schema()`, called from the fresh-DB path, the v17→v18
  migration and the self-heal pass):
  - `embedding_archive(store, row_id, model, vector)`, primary key `(store, row_id, model)`.
  - `trg_archive_drop_<table>` AFTER DELETE triggers, so a deleted document, episode or chat turn
    takes its archived vectors with it. Each is created only if its table exists, since tests'
    minimal old-version fixtures lack some tables.
  - `embedding_provenance.complete` (default 1).
- **Model change** (`_check_embedding_provenance()` → `_swap_store_vectors_locked()`, at
  construction and on every `set_embedding_source()`), when provenance names a different model:
  1. Archive the column under that model.
  2. Load each row's archived vector for the active model (NULL if none).
  3. Point provenance at the active model, with `complete = 0` if there were gaps.
  - A gap is a row that had a vector and has none archived for the new model. A row with no vector
    before (an embed that failed at write time) isn't a gap; as before, it's scored by keyword on
    its own.
  - On a corpus model change the retrieval cache is invalidated.
- **Staleness = `complete`, persisted.** `_corpus_stale` / `_chat_turns_stale` mirror
  `complete = 0`, now across restarts. Before, a restart reset them and depended on the provenance
  mismatch being re-detected. Stale still means keyword-only for the whole store: raw BM25 scores are
  unbounded and would outrank every cosine-scored row in a partly embedded store. Episode gaps are
  filled immediately, as episodes always were.
- **Re-embed fills gaps only.** `reembed_corpus()` / `reembed_chat_turns()` / `reembed_episodes()`
  (via `_rows_needing_vectors_locked()`) embed only rows whose column is NULL, and never overwrite
  an existing vector. Results add `already_current`. `total` is now the rows that needed a vector.
  - `_finish_store_reembed_locked()`: with no failures, provenance is set complete. With failures,
    it's left as it was: still stale if there were gaps, not stale if the failed rows were only
    write-time failures.
- **Content changes.** `index_document()` deletes a changed document's archived vectors for every
  model before updating it. Chat turns and episodes have no content-update path.
- **Removed:** §16.25's in-process `_mixed_vector_stores` guard. A store can no longer hold two
  models' vectors, because a re-embed only writes the active model into empty rows.
- **API and UI.** `ReembedStoreCounts`, `ReembedCorpusResponse` and `ReembedChatTurnsResponse` gain
  `already_current`. The Settings result line reads "Documents: 3 of 3 embedded, 38 already current
  · Chat history: up to date · …". The Re-embed Memory card copy and confirm dialog say vectors are
  kept per model (§7).

**Verified live (2026-10-19).** Real oMLX and Ollama, run in the §16.25 sandbox
(`LOCALIST_BACKEND_ROOT` set to scratch copies) against a fresh snapshot of the packaged app's
schema-v17 database: 69 episodes, 92 chat turns, and 57 documents once the sandbox wiki/raw were
indexed.
1. **Startup:** migrated v17→v18. Archive empty, all stores complete, nothing stale.
2. **Switch to oMLX (first use of embeddinggemma), 7.0s:** archived 57/92/69 nomic vectors.
   Episodes filled (69 embeds). Corpus and chat_turns `complete = 0`, stale.
3. **`POST /memory/reembed`, 5.3s:** documents 57 of 57, chat history 92 of 92, episodes 0 needed
   (69 already current). Everything complete, nothing stale.
4. **Switch to Ollama, 1.2s, and back to oMLX, 1.3s:** every store logged "0 row(s) have no archived
   … vector". No embeds at all, and nothing stale either way.
5. **Spot check:** two rows per store compared with fresh embeddings, cosine 1.0000 in every case.
   The column held fresh embeddinggemma vectors and the archive held fresh nomic vectors.

**Tests.**
- `test_embedding_provenance.py`:
  - Rewritten to the archive contract: mismatch archives and marks incomplete; episode gaps fill
    automatically; re-embed fills only empty rows; partial failure leaves the store incomplete; a
    write-time-failed row on a complete store isn't stale.
  - New: round trip with no embeds once filled; rows added since are the only gaps; stale survives a
    restart; delete trigger; changed content drops every model's vectors; `TestSchemaV18Migration`
    (v17 DB migrates complete, and the first model change archives v17 vectors and switches back).
- The chat_turns and endpoint re-embed tests now build a real post-switch gap state instead of
  re-embedding already-current rows, and their exact dicts include `already_current`.
- `test_retention_sweep.py`'s v17 test no longer pins the version number.
- Full suite 1681 passed. `npm run check` clean.

**Open items:**
- The archive grows by one vector per row per model used (3 KB at 768 dimensions). Nothing prunes a
  model that's never coming back. Negligible at current sizes; a "forget model X" control would be
  the fix if it matters.
- Re-embed never refreshes an existing vector, so a model re-pulled under the same tag with
  different weights keeps its old vectors. Clearing that model's archive rows and column would
  force a refresh. No UI for this.
- `_EMBEDDING_DIM` is still one fixed value (768) for every model. Both models in use are 768. A
  different-dimension model's vectors fail the existing dimension check and become gaps.

### §16.27 — oMLX embedding model and calibration from Settings (2026-10-19)

**Problem.** §16.23's third open item. `POST /settings/embedding-model` refused oMLX with a 409, so
the Embedding Model card was Ollama-only. On oMLX the embedding model could only be set in `.env`
followed by a restart. First-time semantic-gating calibration, which only that endpoint triggers,
never ran, so all four gates stayed `lexical-fallback`. The 409's stated reason, "`_make_omlx()`
hardcodes `embedding_model=""`", stopped being true some time ago: the factory passes the model
through, `OMLXRuntimeClient.embed()` calls `/v1/embeddings`, and its `health_check()` reports
`embed_model_found` from `/v1/models`. §16.25 used it live.

**Fix.**
- **Backend:** the 409 and its stale docstring are removed. oMLX now goes through the same path as
  Ollama: health-check the candidate, set the active backend's pin (`LOCALIST_EMBEDDING_MODEL_OMLX`,
  §16.25), `_apply_embedding_source()`, then first-time calibration for a model with no
  thresholds, all before the controller rebuild.
- **UI (§7):** the Embedding Model card shows for the active backend ("Embedding Model —
  oMLX/Ollama"). The dropdown groups ids containing `embed` under "Embedding models", then "Other
  models", since both backends list chat and embedding models together. The hint names that
  backend's endpoint (`/v1/embeddings` or `/api/embed`) and explains per-backend choices and
  per-model vectors. A `var(--warning)` note appears when embeddings still come from the other
  backend (§16.25's kept embedder).

**Verified live (2026-10-19).** Real oMLX, run in the §16.25 sandbox. Starting state: oMLX active
with no oMLX embedding pin (keyword-only, all four gates `lexical-fallback`, the §16.23 symptom),
and embeddinggemma's thresholds deleted from the sandbox database so calibration would really run.
Checked in Safari:
- The card read "Embedding Model — oMLX", with `embeddinggemma-300m-4bit` under "Embedding models".
- Picking it ran first-time calibration: 3 of 4 gates calibrated cleanly (`explicit_search_action`
  degenerate). The thresholds 0.50/0.52/0.48 match the set stored earlier from the packaged app, so
  calibration is reproducible. The badge left "keyword fallback". `LOCALIST_EMBEDDING_MODEL_OMLX`
  was written.
- Nothing went stale: provenance already named embeddinggemma, whose vectors were archived in
  §16.26's run.
- Switching to Ollama retitled the card "Embedding Model — Ollama" with nomic selected. Every store
  restored from the archive with 0 gaps.

**Tests.** `TestOmlxRejectedUpFront` is replaced by `TestOmlxSupported` in
`test_main_embedding_model_switch.py`: an oMLX model is set, pinned to `embedding_model_omlx` only,
calibrated, and written to `.env`; an oMLX model that isn't served returns 422 and changes nothing.
Full suite 1682 passed. `npm run check` clean.

**Open items:**
- **Measured 2026-10-19 (§16.28); the fix is not built yet:** *carried from §16.23, not built
  (optional Phase 6):* the `min_score=0.45` episodic recall floor was tuned for nomic. EmbeddingGemma scored the right episode 0.387 on a live turn, below the floor, and
  gets no `task: … | query: …` prefix formatting, which the model was trained to expect. Measure both
  with a read-only `diagnostics/` script before changing either.

### §16.28 — Episodic recall floor measured per model (measurement record, 2026-10-19)

**Question.** §16.27's open item. Is the single `min_score=0.45` floor on episodic recall
(`ControllerAgent` → `EpisodicMemoryReader.by_similarity(task.instruction, top_n=5,
min_score=0.45)`) right for EmbeddingGemma, and do its trained task prefixes help? A live turn had
dropped the right episode at 0.387.

**Method.** A read-only diagnostic, `diagnostics/diag_embeddinggemma_episodic_recall_floor.py`,
against real oMLX and Ollama. It uses a synthetic fixture: 30 episodes shaped like real ones and
embedded exactly as `EpisodicMemoryWriter` does, 31 paraphrased positive queries and 15 off-topic
negatives. Four variants: EmbeddingGemma and nomic, each without and with its trained prefixes.
Full results: `diagnostics/reports/episodic_recall_floor_assessment_2026-10-19.md`.

**Findings.**
- **EmbeddingGemma at 0.45:** 52% recall, even though the right episode was in the top 5 for every
  query. It ranks well but scores low. Without prefixes the usable floor is about 0.37: 87% recall,
  0% off-topic false positives, 0.7 wrong episodes per question. That's a knife edge, since the
  worst off-topic score is 0.367.
- **EmbeddingGemma with task prefixes at 0.30:** 90% recall, 0% off-topic false positives, 0.9 wrong
  episodes per question. The best balance measured, with somewhat wider separation.
- **nomic at 0.45 (today's default setup):** 94% recall, but it injects memory into 60% of
  off-topic questions and about 3 wrong episodes into every real question. At about 0.55: 68%
  recall, 7% false positives, 0.4 wrong episodes. This prompt noise existed before this work.
- **No single floor fits both models.** Like the gate thresholds, the recall floor needs to be per
  model.

**Decision.** The options are in the report: A, a hand-validated per-model floor (nomic ≈ 0.55,
EmbeddingGemma ≈ 0.37); B, per-model calibration alongside `threshold_calibration.py`; C,
EmbeddingGemma prefixes stored under a distinct archive key (they need a re-embed), which pairs with
A or B. Synthetic fixture with small N, so the floors are estimates. The user chose A first, then a
retest before B.

**Option A, built (2026-10-19).**
- `planner._EPISODIC_RECALL_FLOORS` holds `nomic-embed-text:latest` 0.55 and
  `embeddinggemma-300m-4bit` 0.37.
- `resolve_episodic_recall_floor()` returns `_DEFAULT_EPISODIC_RECALL_FLOOR` (0.45) for unlisted
  models and keyword-only.
- `ControllerAgent` resolves the floor once in `__init__` (it's rebuilt on every embedding change),
  passes it as Mode 3's `min_score`, and logs it on the "episodic retrieval complete" line.
- The profile-facts threshold (`_score_profile_facts`, also 0.45) is unchanged and unmeasured.
- Tests: `TestEpisodicRecallFloor` in `test_controller.py`, covering resolution and the floor
  reaching `by_similarity()` per model. Full suite 1689 passed.

**Retest** (details in the report's "Retest after option A"):
- **Diagnostic:** EmbeddingGemma recall went from 52% to 87%, with 0% off-topic false positives.
  nomic's off-topic false positives fell from 60% to 7% and wrong episodes per question from 3.0 to
  0.4, but its recall fell from 94% to 68%. nomic's right and off-topic scores overlap (0.50–0.57),
  so an absolute floor is a blunt tool for it. A relative cut (margin or rank) is worth considering
  in option B.
- **Real episodes in the sandbox:** the right episode is still ranked first for every personal
  question on both models, and nomic's off-topic noise went to 0.
- **Live turns:** the log confirmed floor 0.55 on nomic and 0.37 on EmbeddingGemma.
- **New pre-existing finding:** for a `project_fact` question, semantic recall found the episode on
  both backends, but `select_top_episodes()` (type priority first, then confidence, capped at 5)
  kept the 5 recency-primed preference/workflow episodes instead. Both models answered "I don't have
  that information". Whenever the user has 5 or more such episodes, Mode 3's facts never reach the
  prompt, whatever the floor. This dates from the 2026-09-06 cap fix. Not fixed; needs a decision
  before option B, since B tunes something this cap hides.

**Episode cap fixed: relevant episodes before recency (2026-10-19).** The user chose ordering
option 1.
- `select_top_episodes()` takes an optional `relevant` list. The order is now eligible corrections
  first, then `relevant` in relevance order, then everything else by type priority and confidence,
  capped at 5.
- `ControllerAgent` passes the semantic hits, then the graph neighbours, as `relevant`. That
  includes a semantic hit recency also returned.
- Without `relevant`, `format_episodic_summary()` and any other caller behave as before.
- Live re-run in the sandbox: the `project_fact` question both models had answered "I don't have
  that information" now came back "M1 MacBook with 16G RAM" on Ollama/nomic and oMLX/EmbeddingGemma,
  with the same 3 semantic hits and 5 bullets, now including the relevant ones.
- Tests: `TestRelevantEpisodesRankAheadOfRecency` (ordering, unchanged default, and a regression test
  where a semantic fact beats 5 recency preferences into the prompt).

**Option B, built: the recall floor is calibrated per model (2026-10-19).**
- **Fixture:** moved verbatim from the diagnostic into `threshold_calibration_fixtures.RECALL_*`.
  The diagnostic now imports it, so offline and live calibration score the same battery, as the gate
  fixtures already do.
- **`threshold_calibration.calibrate_recall_floor(embed_fn)`:** the diagnostic's objective, run as a
  pure `_recall_floor_from_scores()`.
  - Recall counts the right episode in the top 5 at or above the floor; FP counts off-topic queries
    with any episode at or above it. It maximises recall − FP over 0.10–0.90.
  - Ties go to the highest floor, which admits the fewest wrong extras.
  - A floor counts as clean only above `_MIN_ACCEPTABLE_J` (0.5); otherwise it's degenerate and
    unused.
  - It runs inside `calibrate_thresholds()` as `CalibrationResult.recall_floor`, kept out of `gates`
    so the four gate tiers and the badge are unaffected. `thresholds` adds `episodic_recall_floor`
    when clean.
- **Schema v19:** `embedding_model_thresholds.episodic_recall_floor` (fresh DB, migration, and the
  `_ensure_recall_floor_column()` self-heal). Rows from before v19 stay NULL until the next
  calibration, which runs on a switch to a never-calibrated model or on Re-embed Memory.
  `get/set_calibrated_thresholds()` carry the key via `_CALIBRATED_THRESHOLD_KEYS`.
- **Precedence:** `resolve_episodic_recall_floor(model, calibrated_thresholds)` uses the
  hand-validated table, then this model's calibrated floor, then 0.45. `ControllerAgent` passes its
  `calibrated_thresholds`.
- **API and UI:** `CalibrationResponse` gains `recall_floor` (this calibration's outcome) and
  `recall_floor_in_use`. The Settings calibration summary appends "Memory recall floor 0.37.", or
  says when a hand-validated floor overrides the measured one, or "calibration inconclusive".

**Verified live (option B).**
- Calling `calibrate_recall_floor()` directly reproduced option A exactly: EmbeddingGemma 0.37
  (87% / 0%), nomic 0.55 (68% / 7%).
- In the sandbox: migrated v18→v19. `POST /memory/reembed` on each backend returned
  `recall_floor` 0.55 / 0.37 with `recall_floor_in_use` equal, and stored them.
- Not live-tested: the case calibration exists for, a model with no hand-validated floor. Only
  `nomic-embed-text:latest` and `embeddinggemma-300m-4bit` are installed, and both are in the table.
  That case is covered by `TestControllerUsesCalibratedFloor`, `TestPrecedence` and a
  perfect-embedder calibration test.

**Tests.** New `test_calibration.py` (18 tests): selection, degenerate cases,
the persisted key, storage round trip, recalibration clearing a floor, v18→v19 migration,
precedence, the controller using a calibrated floor, and the response's in-use floor. Two migration
tests updated by design for the new column and version. Full suite 1710 passed. `npm run check`
clean.

**Open items.**
- ~~An absolute floor stays blunt for nomic, whose right and off-topic scores overlap (0.50–0.57). A
  relative cut (margin over the next episode, or rank) is the next lever if nomic's 68% recall
  matters in practice.~~ Measured 2026-10-20 and not built: no recall gain on real episodes (§16.29).
- ~~The profile-facts threshold (`_score_profile_facts`, 0.45) is still single and unmeasured.~~
  Measured and made per model 2026-10-20 (§16.29).
- The live test of a model with no hand-validated floor (see "Verified live (option B)" above) was
  done 2026-10-20 with `embeddinggemma-2:latest` (§16.29).
- EmbeddingGemma task prefixes (option C) are not built.

### §16.29 — Calibration for every model: unlisted models, relative recall cut, profile threshold, versioned rows (2026-10-20)

Three of §16.28's open items, worked in phases. Each measurement phase was read-only, came before any
build, and checked synthetic-fixture results against real data before deciding.

**Phase 1 — calibration on a model no table lists.**
- *Method.* `diagnostics/diag_unlisted_model_calibration.py` runs the production
  `calibrate_thresholds()` against real Ollama. Report:
  `diagnostics/reports/unlisted_model_calibration_assessment_2026-10-20.md`.
  - Test model: `embeddinggemma-2:latest` (744M parameters, nvfp4; 768-dimension unit vectors,
    although `ollama show` reports `embedding length 512`).
  - Control: `embeddinggemma:latest`, the EmbeddingGemma 300M weights behind the hand-validated
    oMLX `embeddinggemma-300m-4bit`, under a name no table lists.
  - Then an end-to-end check in a sandbox (`LOCALIST_BACKEND_ROOT` pointed at a copy of the live
    DB, `.env`, wiki/ and raw/).
- *Findings.*
  - `embeddinggemma-2` scores high, unlike its predecessor. At the 0.45 default it put memory into
    100% of off-topic questions, with about 4 wrong episodes per real question. Calibration picked
    0.71: 84% recall, 0% false positives, 0.5 wrong per question. That is 0.005 above its worst
    off-topic score, the same thin margin as the 300M model's 0.37.
  - Two gates (`explicit_search_action`, `lookup_request`) were inconclusive and fall back to the
    lexical tier.
  - The control calibrated to 0.36 (hand-validated: 0.37), and nomic reproduced its 0.55, so live
    calibration matches the hand-validated values.
  - In the sandbox the full path worked: model switch → calibration → v19 row → resolver → the
    controller's `floor 0.71` log line. Live turns behaved as expected: the right episode was
    recalled for a personal question, and nothing for an off-topic one.
- *Decision.* `embeddinggemma-2` stays out of the hand-validated tables, so it remains the live test
  case for unlisted models.

**Phase 2 — relative recall cut (measured; not built, by decision).**
- *Method.* `diagnostics/diag_relative_recall_cut.py` compared five ways of cutting on the shared
  `RECALL_*` battery, with leave-one-out cross-validation (LOOCV). Report:
  `relative_recall_cut_assessment_2026-10-20.md`.
  - A: absolute floor (today's behaviour).
  - B: floor plus a margin below the top score.
  - C: floor plus a cut at the first big score gap.
  - D: floor plus a rank cap.
  - E: a gated cut — inject anything only if the top score clears a high floor, or stands out from
    the background (s₁ − mean(s₂..s₁₀)).
- *Findings on the battery.*
  - B–D always keep the top episode once it passes the floor, so they can't lower off-topic false
    positives. Their reduction in wrong extras is an artefact: every battery question has exactly one
    right episode.
  - The simplest E (floor + prominence) lifted nomic's LOOCV J from 0.25 to 0.70, and helped neither
    EmbeddingGemma model.
- *Findings on real data.* The sandbox's 21 real episodes, with 16 labelled personal and 10
  off-topic questions, using battery parameters without retuning:
  - nomic's 0.55 already recalls a relevant episode for 94% of real questions with 0% off-topic
    false positives.
  - The gate added no recall and doubled wrong episodes, 1.2 → 2.4 per question.
- *Decision (user).* Skip the build. The cheap follow-up, if the question returns, is to log the
  top-5 scores and prominence on live turns.

**Phase 4 — profile-fact threshold measured.**
- *Method.*
  - New synthetic battery `threshold_calibration_fixtures.PROFILE_*`: 30 lines in profile-style
    sections; 30 positive questions, some with several relevant lines; 16 general-knowledge
    negatives.
  - Following §3.6, any line injected on a general question counts as a false positive, style
    lines included.
  - `diagnostics/diag_profile_fact_threshold.py` selects with `_recall_floor_from_scores()` and
    reports LOOCV. Report: `profile_fact_threshold_assessment_2026-10-20.md`.
  - Out-of-sample check against the real 88-line profile.
- *Findings.* Recall and off-topic injection on the real profile:

  | Model | At 0.45 | Change | Recall |
  |---|---|---|---|
  | `embeddinggemma-2` | the maximum 5 lines on every off-topic question | 0.72 → 20% of off-topic questions, 0.4 lines | unchanged |
  | nomic | lines on 70% of off-topic questions | 0.52 → 20% | unchanged |
  | EmbeddingGemma 300M | already right: 10% | its calibrated 0.40 → **50%** | no gain |

  - The real profile is about 80% style/meta lines, and those are what leak.
  - Spec drift found: §3.6 said P6 turns don't get profile facts, but Step 5b runs on every route,
    so this threshold is the only gate.
- *Decisions (user).*
  - Hand-validated values where measured, calibration for every other model, 0.45 default.
  - P6 keeps getting profile facts, bounded by the threshold. §3.6 was updated to match the code.

**Phase 5 — per-model profile threshold, built.**
- `planner._PROFILE_FACT_THRESHOLDS` (hand-validated values):

  | Model | Threshold |
  |---|---|
  | `nomic-embed-text:latest` | 0.52 |
  | `embeddinggemma-300m-4bit` | 0.45 |
  | `embeddinggemma:latest` | 0.45 |

  EmbeddingGemma 300M is listed under both names, so calibration can't move it to the worse 0.40.
- `resolve_profile_fact_threshold()` returns the hand-validated value, then the calibrated one, then
  0.45.
- `threshold_calibration.calibrate_profile_threshold()` runs inside `calibrate_thresholds()` as
  `CalibrationResult.profile_threshold`. It is persisted as `profile_fact_threshold` (schema v20)
  when it calibrates cleanly.
- `ControllerAgent` resolves the threshold once in `__init__`, passes it to `_score_profile_facts()`
  and logs it.
- `CalibrationResponse` gains `profile_threshold` and `profile_threshold_in_use`. The Settings
  calibration summary adds "Profile threshold 0.72.", formatted by the same helper as the recall
  floor.

**Calibration versioning; every model calibrates; startup calibrates (built).** Phase 5 left two gaps.
A row calibrated before v20 has no profile threshold and kept 0.45 indefinitely. And a model with
hand-validated *gates* was never calibrated at all, so any value it lacked a hand-validated entry for
would run on an unmeasured default.
- *Version stamp.* `threshold_calibration.CALIBRATION_VERSION` (currently 1: four gates, recall
  floor, profile threshold) is stamped on every row `main._calibrate_and_persist()` writes, in
  `embedding_model_thresholds.calibration_version`.
  - It's folded into the same v20 migration, since v20 was never released.
  - Bump it whenever calibration starts measuring something new or changes method.
- *Trigger.* `main._needs_calibration()` (formerly `_needs_first_time_calibration()`) fires when a
  model has no row, or a row whose version is missing or older than `CALIBRATION_VERSION`.
  - It no longer exempts `_VALIDATED_MODEL_THRESHOLDS` models. Hand-validated values still win at
    resolve time, so calibration only fills in what has no hand-validated value.
  - A current-version row is never retried automatically, inconclusive or not. Re-embed Memory
    retries it, as before.
- *Where it runs.*
  - When a model becomes active through `POST /settings/embedding-model` or
    `POST /settings/runtime-backend`, via `_apply_embedding_source()`.
  - **At startup**, which never calibrated before: `_calibrate_if_needed_at_startup()` runs in
    `lifespan()` before the controller is built. It is non-fatal.
  - Cost: about 2–3 s per model per calibration version.
- *Settings.* `CalibrationResponse.gate_tiers` (from `resolve_gate_tiers()`) lets the summary name
  hand-validated gates rather than present measured values that are overridden. For nomic it reads
  "Semantic gating for nomic-embed-text:latest uses hand-validated thresholds (ESA, LR, RI,
  episodic)".
- The "Calibration for …" log now counts gates only, plus the recall floor and the profile
  threshold. It had reported "4/4 gates" when only 2 calibrated.

**Verified live (sandbox).**
- Snapshot migrated v19 → v20, with the self-heal adding the new columns.
- `embeddinggemma-2`:
  - Re-embed calibrated profile threshold 0.72, stored next to recall floor 0.71.
  - Live turns: "Where do I live?" got 2 profile facts and the right answer. The photosynthesis
    question (P6) got **0** facts; it got 5 at 0.45. "What tone do I want from you?" got 5 style
    lines.
- nomic: the hand-validated 0.52 was used, giving 1 fact for "Where do I live?" and 0 for
  photosynthesis.
- Startup with a stale `embeddinggemma-2` row recalibrated it in about 2 s and stamped version 1. A
  second start didn't calibrate.
- Startup with nomic's unversioned row calibrated it once. It measured 0.55 / 0.52, matching the
  hand-validated values, and the live turn used them. A second start didn't calibrate.

**Tests.**
- New `test_calibration.py` (25): fixture integrity, calibration on perfect,
  inseparable and failing embedders, the persisted key, storage, v19→v20 migration (rows start
  stale), precedence, the controller passing the resolved threshold (P6 included), and the
  response's in-use value.
- `test_main_embedding_model_switch.py` adds stale-row recalibration (unversioned and older), no
  retry for current-version inconclusive rows, hand-validated models calibrating once while keeping
  their values, `gate_tiers` in the response, and every startup case including failure.
- Updated by design:
  - The "already calibrated" switch test now seeds a current-version row.
  - The v16 migration test's column set.
  - The validated-model test now asserts one calibration rather than none.
- Full suite 1746 passed. `npm run check` clean.

**Upgrade effect.** Every model calibrated before v20 recalibrates once, the next time it's active.
On the packaged app that's nomic and oMLX EmbeddingGemma.

**Open items.**
- About 80% of the real profile is style/meta lines. Similarity gating surfaces them only when a
  question happens to be about style. If they're meant to shape every answer, they belong in a
  static slot (persona), not behind a threshold. That's a design question; not scoped.
- Both EmbeddingGemma recall floors sit within 0.005 of their worst off-topic score on the synthetic
  battery. They held 0% off-topic false positives on real episodes; worth re-measuring as the
  episode bank grows.
- EmbeddingGemma task prefixes (option C) are not built.

### §16.30 — Memory check tightened, honest episodic chip, per-model document RAG cutoff (2026-10-20)

Follows the search-intent work (§10.6). Each part was measured read-only first, on synthetic
fixtures and then on the user's real data (personal data, kept out of the repo; only aggregates
are recorded).

**Part 1 — memory check and the "episodic" chip.** Report:
`diagnostics/reports/memory_check_assessment_2026-10-20.md`.

- **What the check does now.** Priority 5 (`_priority5_episodic`) no longer decides whether memory is
  recalled: Step 5 recall runs on every turn (§4.3a). It only sets `fetch_episodic`, which drove the
  chat's "◎ episodic" chip and makes a turn P5 instead of P6.
- **Keyword list (built).** The substring list's generic words ("before", "wrong", "decided",
  "previously", …) fired on 4 of the user's 32 real requests needing no memory, and on 4 of 14
  held-out negatives. It is replaced by `_EPISODIC_RECALL_RE`: recall phrases matched on word
  boundaries, plus "my <up to two words> preference / setup / workflow / …". This fires on none of
  them and catches the same positives. Existing routing tests caught "what is my workflow
  preference?" during the build, which led to the "my …" pattern.
- **Embedding gate (unchanged).** Revised templates and a keyword-coverage gate both measured worse,
  so the gate is unchanged. embeddinggemma-2's gate remains loose: 7 of 32 real requests.
- **Chip (built).** A replay of 55 stored turns found the `fetch_episodic` chip shown once with no
  relevant memory recalled, and silent on 34 turns where memory was injected.
  - New `RoutingPlan.episodic_recalled`, set by `ControllerAgent` after Step 5, counts the
    relevance-selected episodes (semantic hits, graph neighbours — not recency priming) that reached
    the prompt.
  - It goes into response metadata, and the chip now follows it. Older stored replies keep their
    chip.
- **Recall floor vs. near-topic questions (measured; not changed — user chose to accept).** Report:
  `recall_floor_adjacent_assessment_2026-10-20.md`.
  - On real tech-news traffic, about half the episodes clearing nomic's 0.55 floor were only loosely
    related.
  - With `RECALL_ADJACENT_NEGATIVES` (same domain as an episode, different subject), near-topic
    questions score inside the right-episode range on every model. Floors don't move when
    re-selected.
  - On real data, memory is injected into 41–56% of typed requests needing none. The prominence gate
    helps only nomic: news-button turns drop from 17 to 11 of 23.
  - Injection is bounded (5 bullets, 150 tokens, relevance first) and is now visible through the
    chip.

**Part 2 — per-model document RAG cutoff.** Report: `rag_cutoff_assessment_2026-10-20.md`.

- **What the cutoff controls.** One fixed 0.55 decided three things:
  - Priority 4 Path B routing;
  - Priority 3b's corpus-miss check;
  - the controller's Slot 4 source filters (Step 4, Step 3b fallback, Step 4b graph assist).
- **Measurement.** The synthetic `RAG_*` battery has 12 wiki pages with OKF front matter plus 6 raw
  copies, 24 positives, and 20 general and near-topic negatives. It was indexed into a temporary
  `MemoryManager` and queried through the real `query_corpus()`, then checked on the user's 14 real
  documents.
  - nomic: 0.55 is right (calibration lands at 0.56–0.57).
  - EmbeddingGemma 300M scores low: at 0.55 it kept half the right documents on real questions.
  - embeddinggemma-2 scores high: at 0.55 every question, off-topic included, got documents and a RAG
    route.
- **Built — thresholds and calibration.**
  - `planner._RAG_SOURCE_FLOORS` (hand-validated: `nomic-embed-text:latest` 0.55, by user decision)
    and `resolve_rag_floor()`: hand-validated, then calibrated, then `_CORPUS_SCORE_THRESHOLD` (0.55).
  - `threshold_calibration.calibrate_rag_floor()` measures through the real code path, as above. It
    is persisted as `embedding_model_thresholds.rag_source_floor` (schema v21).
  - `CALIBRATION_VERSION` is 3.
- **Built — wiring and UI.**
  - The Planner resolves the cutoff in `__init__` (`_rag_floor`) for both Path B and Priority 3b.
  - `ControllerAgent._rag_floor` serves the three source filters.
  - `CalibrationResponse` gains `rag_floor` / `rag_floor_in_use`, and Settings shows "Document
    cutoff 0.xx".
- **Shipped values (whole-battery calibration):** embeddinggemma 0.40, embeddinggemma-2 0.72.
  - On real documents, both keep every right document with 0% general off-topic. 22% of news-button
    turns draw documents, against 17% and 4% at the Phase 2A calibration-split values. The single
    procedure is kept over per-model tuning.
  - Live in a sandbox, under embeddinggemma-2: a Localist question routed to RAG (0.869 ≥ 0.72), and
    "How does photosynthesis work?" got no documents.

**Tests.**

- `test_memory_check.py` (31): the phrase match, and `episodic_recalled` counting.
- `test_calibration.py` (17): precedence; calibration on perfect, inseparable and failing
  768-dimension embedders; storage; v20→v21 migration; Planner P4 / P3b and controller filters
  using the floor; the response.
- Migration and column tests updated for v21.
- Full suite 1808 passed; `npm run check` clean.

**Upgrade effect.** Every model recalibrates once on its next activation (`CALIBRATION_VERSION` 3).

**Open items.**

- ~~**Duplicate document rows.**~~ Resolved 2026-10-20 (§16.31).
- **embeddinggemma-2's episodic gate stays loose** (7 / 32 real false alarms).
- **`EpisodicMemoryReader.best_match()`** (retraction matching) still uses a fixed 0.55, with the same
  cross-model risk.

### §16.31 — Duplicate documents: one set of files, startup pruning, de-duplicated search (2026-10-20)

**Problem.** A source checkout whose `.env` pointed `LOCALIST_MEMORY_DB` at the packaged app's
database still indexed its own `backend/wiki` and `backend/raw`. Both backends therefore indexed
separate copies of the same files into one `document_index`.

- **What the user's live database held:**
  - 15 identical-content duplicate pairs;
  - 4 rows for raw files deleted outside the app;
  - 3 rows for generated wiki housekeeping files (`index.md`, `logs.md`, `MEMORY.md`).
- **Effect.** RAG could fill all three Slot 4 sources with copies of one page.
- **Scope.** Only a setup running two backends against one database produces cross-root duplicates.
  Dead raw rows and indexed housekeeping files can happen to anyone.

**Data fix (user's machine, option A: one set of files).**

- The dev `.env` now points `LOCALIST_WIKI_DIR` and `LOCALIST_RAW_DIR` at the packaged app's folders.
- The repo copies were moved, not deleted, to
  `~/Library/Application Support/Localist/backups/repo-wiki-raw-2026-10-20/`.
  - All pages and raw files were byte-identical.
  - Only the generated `MEMORY.md`, `index.md` and `logs.md` differed; the repo's `logs.md` was a
    subset of the packaged one.
- The 23 repo-path rows were deleted and the retrieval cache invalidated, after a `.backup` of the
  database. The live index now has 16 documents and no duplicates.

**Code fixes.**

- **Configured wiki folder honoured.** `ControllerAgent` read the user profile and wrote `MEMORY.md`
  under `<backend root>/wiki` even when `LOCALIST_WIKI_DIR` pointed elsewhere, which would have left
  a dev backend with no profile. A new `wiki_dir` parameter, fed from `_state.wiki_dir` by
  `_build_controller()`, now decides both. `main._memory_md_path()` does the same for the startup
  retention sweep and the memory endpoints.
- **Search de-duplication.** `query_corpus()` keeps the first document per `content_hash` before the
  cosine re-rank, so identical copies can't take re-rank or result slots, whatever the setup. The
  retrieval-cache key gained a version tag (`dedupe-v1`) so results cached before the change aren't
  served.
- **Raw pruning at startup.** `MemoryManager.prune_missing_documents(doc_type)` removes rows whose
  file no longer exists. Startup runs it for raw after seeding; `reconcile_wiki()` already did this
  for wiki. Rows under another backend root are kept while their files exist.
- **Housekeeping purge.** `reconcile_wiki()` removes indexed housekeeping files (new summary key
  `housekeeping_removed`). `index_directory()` already skipped them; other indexing paths could
  still add them.

**Test isolation found on the way.**

- The dev backend's first start ran its intended one-time `.env` migration
  (`LOCALIST_EMBEDDING_MODEL` → `LOCALIST_EMBEDDING_MODEL_OLLAMA`), and that value leaked into a
  model-switch test.
- `conftest.py` now clears `LOCALIST_EMBEDDING_MODEL_OLLAMA` / `_OMLX` and, preventively,
  `LOCALIST_WIKI_DIR` / `LOCALIST_RAW_DIR`, so no test indexes real folders.
- That test's `_settings()` pins both embedding pins, because `Settings` reads `backend/.env` through
  `env_file`, bypassing `os.environ`.
- `test_actual_persona_prefix_byte_identical` now reads `persona.md` from the configured wiki folder
  and skips when there is none, instead of failing on any checkout without local wiki data.

**Verified.**

- Live (shared database, dev backend): indexing the packaged folders added no rows; the profile
  loaded from the packaged wiki (88/88 lines).
- Sandbox with copies from three roots: startup pruned 13 raw and 11 wiki rows for missing files
  (57 → 32), and a RAG question returned three distinct documents where it had returned three copies
  of one page.
- Tests: `test_wiki_dir_paths.py` (4), `test_duplicate_documents.py` (5). Full suite 1817 passed.

---

### §16.32 — Embedding host: local embeddings for chat-only backends (2026-11-10)

**Why.** Phase 1 of the OpenRouter-backend plan (Phase 0 findings:
`diagnostics/reports/openrouter_free_tier_2026-11-10.md`). Until now `embed_fn` was always the chat
runtime's own `embed()`. A hosted chat API can't embed locally, so starting on one would have dropped
to keyword-only retrieval, and calling its embeddings would break "embeddings always run locally".

**Design.**

- **Embedding host.** `runtime_factory.embedding_host_for(backend)` names the backend whose `embed()`
  serves embeddings. It is the backend itself when it's in `_EMBEDDING_CAPABLE` (`omlx`, `ollama`),
  and otherwise `LOCAL_EMBEDDING_FALLBACK` (`ollama`). A new registered backend is chat-only unless
  it's added to that set.
- **Embed-only client.** For a chat-only backend, `_resolve_embedding_host()` builds a separate
  Ollama client through `_create_and_check_embedder()`, with no chat model and Ollama's own pin
  (`LOCALIST_EMBEDDING_MODEL_OLLAMA`). It is kept as `_state.embedder_runtime`, which is `None`
  whenever the chat runtime is its own host.
- **All §16.25 rules apply to the host, not the chat backend.**
  - Startup: `_configure_embedding_source()` takes the host's runtime, health and name.
  - Live switch: `_plan_embedding_for_switch()` follows the host when it serves its pin, and otherwise
    keeps the current embedder.
  - `POST /settings/embedding-model` sets the host's pin. With a chat-only backend active, it
    validates against an embed-only Ollama client and leaves the chat runtime untouched.
  - Switching from Ollama to a chat-only backend keeps the same model, so nothing re-embeds.
- **`GET /health`** gains `embedding_host` and `embedding_warning`.
  - With a separate host, each poll also health-checks `_state.embedder_runtime`.
  - The warning is set while the host isn't serving: not running, no model set, or the model isn't
    installed. It is suppressed while an embedder kept from another backend is still in use.
- **Recovery.** `_recover_embedder_on_poll()` turns embeddings on (and rebuilds the controller) once
  Ollama starts serving the pinned model after Localist did. It is the embedding counterpart of
  §16.22's poll-time chat-model recovery.
- **UI.** `ModelStatusBanner` shows "Memory search is limited" with the backend's warning text. It is
  the lowest-priority problem, shown only when chat itself is healthy, and clears on the next healthy
  poll (user decision 2026-11-10: warn, rather than fall back silently).

**Not yet exercised live.** No chat-only backend exists until Phase 2 (OpenRouter). With Ollama or
oMLX active, the host is the chat backend and behaviour is unchanged. The Phase 0 diagnostic
(Part A) did run the real `ControllerAgent` with a cloud chat client and a local Ollama embedder
(`nomic-embed-text`), confirming the pairing works.

**Tests.** `test_main_embedding_host.py` (21, with a fake `chatonly` backend registered). Full suite
1914 passed.

---

### §16.33 — `OpenRouterRuntimeClient` and the shared OpenAI-compatible helpers (2026-11-10)

**Why.** Phase 2 of the OpenRouter-backend plan. Ollama Cloud's free plan ended 2026-11-09; OpenRouter's
free tier is the replacement. The client exists and is tested; registering it as a backend, with its
settings and API key, is Phase 3.

**`openai_compat.py` (new, shared with `OMLXRuntimeClient`).**

- `build_messages()`: system, then working-memory turns (`agent` → `assistant`), then the prompt.
- `iter_sse_events()` / `iter_content_deltas()`: OpenAI-style SSE parsing. Comment keep-alives
  (`: OPENROUTER PROCESSING`) are skipped and parsing stops at `[DONE]`.
- **SSE lines are read as bytes and decoded as UTF-8.** `iter_lines(decode_unicode=True)` uses the
  declared charset. OpenRouter's `text/event-stream` declares none, so `requests` fell back to
  ISO-8859-1 and "–" arrived as "â\x80\x93" (Phase 0).
- oMLX now uses the same helpers (`_iter_sse_chunks` delegates to them). oMLX is a FastAPI server and
  Starlette adds `charset=utf-8` to `text/*` responses, so oMLX was probably not affected, but the
  explicit decode is correct either way. Its behaviour, tests and "Prompt too long" retry are
  unchanged.

**`OpenRouterRuntimeClient`.**

- Chat only. `embed()` raises; embeddings come from local Ollama (§16.32). `is_local = False`.
- Default model `nvidia/nemotron-3-ultra-550b-a55b:free` (user decision 2026-11-10: Gemma 4 31B free
  was rate-limited upstream on every Phase 0 request; it stays selectable).
- Every request sends `reasoning: {"enabled": false}`, the counterpart of Ollama's `think: false`
  (§4.6.2). `{"exclude": true}` only hides reasoning, and the model still spends the tokens.
- `infer()` joins `infer_stream()`, so there is one code path. Usage from the final chunk is kept
  in `last_usage`.
- Headers: the Bearer key, `Content-Type` and `X-Title: Localist`. Nothing identifying.
- **Errors** are `OpenRouterError(RuntimeError)` with a `kind` and a message meant for people:
  - `no_key`
  - `auth` (401/403)
  - `credits` (402)
  - `daily_limit` / `minute_limit` (free-models-per-day / -per-min)
  - `upstream_busy` (`metadata.limit_source == "upstream_provider_shared_pool"`)
  - `rate_limited` (any other 429), `no_endpoint` (404), `transport`, `stream` (an error event
    mid-stream), `other`

  Only `upstream_busy` is retried: once, after `Retry-After` or 2 s, capped at 10 s. The most recent
  failure is kept in `last_error` and cleared by the next success.
- **`health_check()`**: `GET /key` (costs no quota) decides reachability and key validity, and
  `GET /models/{id}/endpoints` decides `chat_model_found`. It adds `key_info` (free-tier status,
  free requests used/limit/remaining, spend limit; no label, user or workspace ID) and `last_error`.
- **`list_models(free_only)`**: chat models with tool support and text output, free models first,
  cached for 10 min. OpenRouter's own routers (`openrouter/free`, `openrouter/auto`) are excluded:
  they change model per request, which defeats prompt caching.

**Verified.**

- Tests: `test_openrouter_runtime_client.py` (36). Full suite 1950 passed.
- Live, 2026-11-10:
  - Nemotron answered "Tomatoes need 6–8 hours of sun daily." in 1.4 s, with `reasoning_tokens` 0.
  - Health reported 22 of 50 free requests left.
  - The list held 14 free tool-capable models.
  - Gemma 4 31B free was still busy upstream: classified `upstream_busy` and retried once.

**Free-model reliability (finding, 2026-11-11).** Free endpoints can fail *silently*: a reply that
ends normally (HTTP 200, `finish_reason: "stop"`, no `error` event) but isn't an answer, which this
client cannot tell apart from a real one.
- Nemotron 3 Ultra free returned junk or nothing after 0–8 tokens on 4 of 6 diagnostic requests,
  including a plain web-search prompt. The prompts were clean. Later the same day it produced
  1,000+ characters of token soup.
- Turning reasoning back on (`reasoning` omitted) fixed one failure and not the other (N=2,
  inconclusive).
- Nemotron 3.5 Lightning free once produced a "Let me search…" stub and stopped.

Recovery is backend-agnostic and lives above this client: the non-answer guard (§4.6.2,
2026-11-11) retries once and then falls back. §16.35 records `finish_reason` and token counts per
reply. Report: `diagnostics/reports/openrouter_news_feed_garbage_2026-11-11.md`.

---

### §16.34 — OpenRouter registered as a runtime backend (2026-11-10)

**Why.** Phase 3 of the OpenRouter-backend plan: make the §16.33 client selectable. The Settings UI
is Phase 4.

**Backend.**

- `runtime_factory._REGISTRY["openrouter"]` (`_make_openrouter`). The key is `OPENROUTER_API_KEY`
  from the process environment, read at construction unless passed as `openrouter_api_key`. The
  model is `LOCALIST_CHAT_MODEL_OPENROUTER`, else `DEFAULT_CHAT_MODEL`. It isn't in
  `_EMBEDDING_CAPABLE`, so its embedding host is local Ollama (§16.32).
- `Settings.chat_model_openrouter` and the `_CHAT_MODEL_*` maps gain `openrouter`. Pins, the live
  switch and chat-model recovery work as for the other backends.
- **Switching** health-checks first, as before. Without a key the client reports unreachable, so
  the switch is refused (502) and the current backend is untouched. The 502 detail now includes the
  health check's error ("No OpenRouter API key is set.").
- **No cache warm-up for OpenRouter.** `_build_controller()` skips `run_cache_warmup()` when the
  runtime sets `wants_cache_warmup = False`. Each warm-up would spend one of the free tier's daily
  requests on every start and switch, and the free endpoints report no implicit prompt caching.
- **`GET /settings/runtime-backend/{backend}/models?free_only=`**: a client with a catalog
  (`list_models()`, looked up on its class) returns that instead of the health check's list, with
  `model_details` (`id`, `name`, `free`, `context_length`).
- **`GET /health`** passes through `runtime_key_info` (free-tier status, free requests left today)
  and `runtime_last_error` (`{kind, message, at}` of the most recent failed request). Both are
  `None` for oMLX and Ollama.

**API key.**

- `openrouter_api_key` ↔ `OPENROUTER_API_KEY` in `PUT /settings/api-keys` / `GET` status.
- It is checked like `GITHUB_TOKEN` (`openrouter_runtime_client.validate_api_key()`, `GET /key`,
  no quota): rejected → 400 and nothing saved; OpenRouter unreachable → saved with a warning.
- It is read only by this process. It is in `_BACKEND_ONLY_API_KEYS`, kept out of localist-mcp's
  reload list, and saving only it doesn't trigger an MCP reload.
- A new key is handed to the live client (`set_api_key()`) when OpenRouter is active. The packaged
  app writes it to its own `.env` through the same path as the other keys.
- `tests/conftest.py` now clears `OPENROUTER_API_KEY` and `LOCALIST_CHAT_MODEL_OPENROUTER` before
  every test: `main`'s `load_dotenv()` had carried the real key into
  `test_main_api_keys_endpoints`.

**Verified.**

- Tests: `test_main_openrouter_backend.py` (13), plus OpenRouter-key cases in
  `test_main_api_keys_endpoints.py` and validator/key-swap cases in
  `test_openrouter_runtime_client.py`. Full suite 1975 passed.
- Live (sandbox backend on :8011, temp DB and folders, started with
  `LOCALIST_RUNTIME_BACKEND=openrouter`):
  - Startup: OpenRouter chat with Nemotron, embeddings on local Ollama (`nomic-embed-text`), no
    warm-up, healthy, `runtime_key_info` showing the free requests left.
  - One `POST /task`: a correct answer in 3 OpenRouter calls (classifier, `main_dispatch`,
    `working_state`), with `runtime_last_error` still null.

### §16.35 — Per-reply completion record: why a reply ended (2026-11-11)

**Why.** Phase 2 of the non-answer guard plan (§4.6.2, 2026-11-11 update). On 2026-11-11, free
OpenRouter models ended junk replies cleanly: `finish_reason: "stop"` after 1 completion token,
HTTP 200, no error. Nothing recorded `finish_reason` or token counts, and the packaged app keeps
no backend log on disk, so explaining it took a live diagnostic
(`diagnostics/diag_openrouter_news_feed_garbage.py`). Each reply now carries that record in its
turn metadata.

**Record.** `completion_record.py` defines one backend-neutral dict, built with `make_record()`:

| Key | Value |
|---|---|
| `backend` | `"openrouter"`, `"ollama"` or `"omlx"` |
| `model` | The model that served the reply. OpenRouter and oMLX report it in the stream; otherwise the configured chat model. |
| `finish_reason` | `"stop"`, `"length"`, … Ollama reports it as `done_reason`. |
| `prompt_tokens`, `completion_tokens` | Ollama reports these as `prompt_eval_count` and `eval_count`. |
| `reasoning_tokens` | OpenRouter only, when reported. |
| `provider` | OpenRouter's upstream provider, e.g. `"Nvidia"`. |

A field the backend doesn't report is `None`.

**Clients.** Each client exposes the record as a read-only `last_completion` property. It is
cleared when a request starts and set when the stream ends, so a failed request never leaves an
old record behind.

| Client | Where the values come from |
|---|---|
| `OpenRouterRuntimeClient` | `openai_compat.update_stream_meta()`, which folds each SSE event's `finish_reason`, `native_finish_reason`, `usage`, `provider` and `model` into a dict. The client also logs one INFO line per completion. |
| `OMLXRuntimeClient` | The same helper, via `iter_content_deltas(response, meta=…)`. Token counts are filled only if oMLX's stream includes `usage`. |
| `OllamaRuntimeClient` | The `meta` that `_iter_ndjson_chunks()` already filled for the 2026-08-04 zero-content warning (§4.6.2). |

**Thread-local storage.** `CompletionRecorder` keeps one record per thread. A single client serves
the main answer, the post-answer hooks (working state, implicit extraction) and background jobs,
from different worker threads. A plain attribute would let a hook overwrite the main answer's
record before the controller reads it. The streaming generators run on the consuming thread, so
the record lands on the thread that made the call.

**Not a Protocol member.** `last_completion` is deliberately not added to `BaseRuntimeClient`.
Callers read it with `getattr(runtime, "last_completion", None)` and accept only a dict, so test
doubles (a bare `MagicMock` returns a `MagicMock`) and any future client without it keep working.

**Controller.** `_dispatch_conversational_with_answer_guard()` reads `self._runtime.last_completion`
immediately after each main-answer attempt. The controller is rebuilt together with its agents on a
live backend switch, so this is the client that served the call. It stores the record on
`AgentResult.diagnostics`, which `_build_conversational_result()` merges into the turn metadata
(persisted in `chat_turns.metadata_json`):

- `completion`: the attempt whose answer was used. If the fallback message was shown, it is the last
  attempt.
- `completion_first`: the rejected first attempt, set only when the guard retried a non-answer.

One INFO log line per turn summarises the record.

**Verified.**

- Tests: `tests/runtime/test_completion_record.py` (11), covering:
  - the recorder, including that a record set on another thread doesn't overwrite this thread's
  - `update_stream_meta()` on the real 2026-11-11 junk shape
  - all three clients from faked streams
  - controller metadata, including `completion_first` on a retried turn and no key when the runtime
    has no record
- Full suite 2026 passed.
- Live (real ControllerAgent with `OpenRouterRuntimeClient`, temp DB, News Feed context):
  Lightning's turn recorded `finish_reason: "stop"`, 429→666 tokens, provider `Nvidia`. That is the
  main answer's numbers, not the `working_state` call that followed on the same client.

### §16.36 — Ollama "Keep model loaded", prefix-cache probing, and the 2026-11-12 engine measurements

**Why.** Part of the 2026-11-12 KV-cache work (§3.7e). Localist sent Ollama no `keep_alive`, so Ollama unloaded the chat model after its default 5 idle minutes. An unload also discards Ollama's prompt cache, so the next message paid a reload plus a full prefill. Measured on Gemma 4 12B (`diagnostics/diag_kv_levers_phase1.py`, part b): 3.02 s to the first token after a 5.5-minute gap (0.9 s of it reloading), against 1.69 s with `keep_alive: "30m"`, which held ~9.1 GB while idle. That is a trade of memory for responsiveness, so it is a user setting, **off by default**.

**Setting.** `LOCALIST_OLLAMA_KEEP_ALIVE` (`Settings.ollama_keep_alive`), one of `ollama_runtime_client.KEEP_ALIVE_CHOICES`:

| Choice | Sent as the request's top-level `keep_alive` |
|---|---|
| `off` (default) | nothing — Ollama's own default applies (`OLLAMA_KEEP_ALIVE` if the user set one, else 5 minutes), exactly as before this setting |
| `1m`, `5m`, `15m`, `30m`, `1h`, `4h` | the same string (`1m`/`5m` added 2026-11-13; `5m` pins 5 minutes even over a custom `OLLAMA_KEEP_ALIVE`) |
| `always` | `-1` |

- `OllamaRuntimeClient(keep_alive=…)` validates with `normalize_keep_alive()`. The public `keep_alive` attribute is read on every request, so `PUT /settings/ollama-keep-alive` updates the live client in place, with no controller rebuild (`applied_live` in the response).
- `runtime_factory._make_ollama()` passes the setting at all three chat-client construction sites in `main.py`. An invalid hand-edited value logs a warning and falls back to `off` instead of failing startup. The embed-only Ollama client for chat-only backends (§16.32) doesn't take it: it never chats.
- `GET /settings/ollama-keep-alive` returns the choice and the list of choices; Settings → Chat Model shows the control when Ollama is selected (§7.31).

**Ollama keeps the last-set duration when a request omits `keep_alive`.** Confirmed live: a request with `"30m"`, then one with no `keep_alive`, left the model on 30 minutes; an explicit `"5m"` reset it. So a switch to `off` alone would leave a loaded model on its longer timer until it next unloaded. On a change from any other choice to `off`, the endpoint calls `OllamaRuntimeClient.reset_keep_alive_to_default()` once:
- It checks `GET /api/ps` and acts only if the chat model is loaded, so it never loads a model just to set its timer.
- It sends a prompt-less `POST /api/generate` with `keep_alive` set to the user's own Ollama default, which only updates the timer (`done_reason: "load"`). `resolve_ollama_default_keep_alive()` reads `OLLAMA_KEEP_ALIVE` from the backend's environment, then from `launchctl getenv` (macOS — how Ollama.app picks up `OLLAMA_*` settings), else `OLLAMA_DEFAULT_KEEP_ALIVE` (`"5m"`). A bare integer is sent as an int (seconds): the API's `keep_alive` only parses strings with a unit.
- Local models only. It never raises; a failure logs a warning.
- Until 2026-11-13 the reset always sent `"5m"`, overriding a custom `OLLAMA_KEEP_ALIVE` (e.g. `1m`) until the model next loaded. Remaining limitation: an `ollama serve` started by hand with a different value than the launchd/backend environment isn't visible to the resolver.

Live check through the real backend (`diagnostics/diag_kv_levers_phase3_live.py`): `30m` → `/api/ps` showed 29.9 minutes left; switching back to `off` → 4.9 minutes.

**Prefix-cache probing (§3.7e).** Two optional, duck-typed client members. Like `last_completion` (§16.35), neither is in the `BaseRuntimeClient` Protocol, because a new Protocol method would make every `MagicMock` runtime fail `isinstance()`:
- `OMLXRuntimeClient.probe_prefix_cache(system)` → `{"prefix_tokens", "block_size"}` or `None`. It calls `POST /admin/api/cache/probe` twice, once with the system message plus a one-character user turn and once with the user turn alone, and subtracts the second, adding back the shared BOS token. The probe needs the model loaded, so the warm-up calls it after its inference. It returns `None` on any failure, including oMLX's "model not loaded" 200 reply that has no token counts.
- `OllamaRuntimeClient.prefix_cache_granularity`: `"token"` for local models (Ollama reuses a cached prefix token by token), `"unknown"` for cloud models.

`warmup.prefix_cache_status()` accepts only real `int`/`str` values from these, so a mock runtime reads as "unknown".

**Engine measurements behind this work (2026-11-12, Gemma 4 12B on a 24 GB M6).** Recorded here because they shaped what was and wasn't built. The two engines didn't run byte-identical weights: Ollama's `gemma4:12b-mlx` is nvfp4 (7.7 GB), oMLX's `gemma-4-12B-it-MLX-4bit` is MLX affine 4-bit (6.3 GB).
- **Speed** (`diagnostics/diag_engine_bench_phase1.py`): prompt reading was the same on both, ~530–670 tok/s. Ollama generated ~1.5× faster (25–35 vs 17.6–19.4 tok/s).
- **RAM:** both ~7.6–8.0 GB once loaded. Per 1k prompt tokens in a single request, Ollama grew ~175 MB and oMLX far less. At 28k tokens Ollama peaked at 19.5 GB and swapped; oMLX peaked at ~12.3 GB with no swap. `top` rounds per-process footprints above 10 GB to whole GB, so oMLX's figures there are ±1 GB.
- **Ollama's reported `context_length` of 4096 doesn't truncate** with this MLX model: 28k-token prompts were processed whole, and `num_ctx` had no effect. That matches the earlier `num_ctx` finding.
- **Prompt cache** (`diagnostics/diag_engine_bench_phase2.py`): both engines kept their cache through Localist's interleaved `working_state`/`implicit_extraction` calls and across three other conversations. Ollama is not limited to one cached sequence. After four other ~3k-token conversations, neither reused the first. Only oMLX survived a model unload (its SSD tier). Each extra conversation Ollama kept added ~0.6 GB.
- **Ollama memory settings don't help:** `OLLAMA_NUM_PARALLEL` already defaults to 1, and `OLLAMA_KV_CACHE_TYPE=q8_0` with flash attention changed nothing measurable for the MLX runner. Measured against `ollama serve` started directly with each variable, verified to have served the requests; Ollama.app ignores a normal quit and respawns its own server.
- **oMLX's 4-bit KV cache (`turboquant_kv`)** gave no measurable RAM saving, ~2% slower generation and slightly reworded answers, so it was not adopted.

### §16.37 — Ollama hybrid inference: local until a conversation passes a token cap, then cloud (2026-11-14)

**What.** With hybrid inference on, the Ollama backend answers on a local model (Gemma 4 12B) until a conversation grows past a user-set token cap (default 4,000), then answers that conversation on an Ollama Cloud model (`gemma4:31b-cloud`) for the rest of its life. A new conversation starts local again. Both models are served by the same Ollama daemon, so a swap is just a different `model` on the next request: no restart, no controller rebuild, and the embedding model is never touched. Off by default.

**Why the cap measures the whole conversation, not the prompt sent.** Local Ollama reported no `max_model_len`, so `context_profile.py` fell back to 8,192 and the local history budget sat at its 300-token floor (§16.11; since 2026-12-19 the local tier's history budget is the cap itself, §16.39). The prompt actually sent barely grows with the conversation, so a cap on it would almost never trip. `ControllerAgent._conversation_size()` sums `len(content)//4` over every `conversation_log` entry for the conversation (user turns, answers, agent/tool results; the new message is already logged) plus attached session files. Once a conversation moves to cloud it gets `CLOUD_PROFILE`'s 60,000-token history budget, which is the real gain: long conversations stop losing their earlier context.

**Phase 0 measurements** (2026-11-14, `diagnostics/diag_ollama_hybrid_swap.py`, results in `diagnostics/ollama_hybrid_swap_*_results.json`):
- **Prefill, nothing cached** (time to first token): local 12B 3.4 s at 2K tokens, 6.6 s at 4K, 13.4 s at 8K, 29.2 s at 16K, 67.8 s at 32K (~650 tok/s); cloud 0.3–1.3 s at every size. A needle at the start of the 32K prompt was recalled, so the local model doesn't truncate. `len//4` comes out ~6% under Ollama's `prompt_eval_count`.
- **Swap:** local → cloud mid-conversation (10K tokens) 0.49 s to first token; back to a warm local model 0.31 s; to a cold one after a 1-minute keep-alive expired 2.2 s (1.9 s reload). The embedding model (`nomic-embed-text`) stayed loaded throughout and was never reloaded.
- **Real conversation sizes** (26 conversations from chat history): p50 1.3K, p90 3.8K, max 8.9K tokens. A 4,000 cap moves ~4% of conversations and ~7% of turns to cloud; 2,000 would move 20% of turns, 8,000 only 2%. 4,000 was chosen: below it the local model is still quick on a cached turn, and above it the local model was already keeping only ~300 tokens of history.

**Components** (`backend/src/localist/ollama_hybrid.py`):
- `HybridOllamaRuntimeClient` wraps two `OllamaRuntimeClient`s (local, cloud) on one base URL and satisfies `BaseRuntimeClient`. Every call goes to the tier in a `ContextVar` set by `use_tier()`. `asyncio.to_thread` copies the caller's context, so every inference call a turn makes (routing classifiers, main answer, working state, episodic extraction) follows that conversation's tier; code that never sets one (warm-up, news brief, ingestion) runs local. `embed()` and `reset_keep_alive_to_default()` always go to the local client; the `keep_alive` setter applies to both. `last_completion` reports the client that served this thread's last call. Construction rejects an empty model, a cloud model as local, and a non-`-cloud` model as cloud.
- **`is_local` follows the active tier** — the one client where it isn't fixed at construction (§16.7). That's what makes `profile_for()` give a cloud-tier conversation the cloud budget.
- `ConversationTierTracker`: once a conversation's size exceeds the cap it is latched to cloud (it never moves back, even if its measured size drops). Thread-safe, bounded to 512 conversations; a forgotten conversation, or any after a restart, is re-measured on its next turn and goes straight back to cloud if still over. The cap is read on every decision, so a change applies next turn and leaves existing latches alone. Range 1,000–100,000; presets 2K/4K/8K/16K.
- `list_chat_models(base_url)`: the served models that can chat (`POST /api/show` capabilities include `completion`), split local/cloud, for the Settings pickers. Embedding-only models are left out; a model whose capabilities can't be read is kept.

**Per turn** (`controller_agent.py`). `_hybrid_turn_scope()` wraps `_execute()` (`handle_task`) and `_execute_plan()` (`handle_task_with_plan`): it measures the conversation, calls `decide_tier()`, and runs the block under `use_tier()`. The turn's info — `tier`, `model` (what answered), `size`, `cap`, `swapped` (this turn moved it to cloud), `fell_back` — goes into the reply's `metadata.hybrid`, via the answer guard's `diagnostics` (so the stream's early `done` event carries it) and `handle_task*`'s `metadata.setdefault` for other agents. `route_task()`, which the streaming endpoint runs before `handle_task_with_plan`, only reads the latch (`tracker.tier_of`) so it doesn't consume the turn's `swapped` signal; on the turn that crosses the cap its few small classifier calls run local.

**Cloud failure.** If the cloud model fails before its first token:
- A prompt ≤ the cap (episodic extraction, working state, classifiers) is retried on the local client inside `infer_stream()` (`last_fell_back`).
- A larger one raises `CloudTierUnavailableError` (a `RuntimeError`) and sets `last_cloud_unavailable`, since `agent.run()` turns exceptions into a failed `AgentResult`. The answer guard (`_dispatch_conversational_with_answer_guard`, which now receives `build_kwargs`) sees that, sends the status "Cloud model unavailable — answering on the local model…", switches the rest of the turn to local (`switch_tier`), rebuilds the prompt with history re-fetched at the local budget (`_local_fallback_subtask`) and answers locally. Sending a 60K-token cloud prompt to a ~650 tok/s local prefill isn't a fallback.
- Either way the conversation stays latched, so the next turn tries cloud again. A failure after the first token isn't retried.

**Settings** (`main.py`). `LOCALIST_OLLAMA_HYBRID_ENABLED` / `_LOCAL_MODEL` / `_CLOUD_MODEL` / `_TOKEN_CAP` (`Settings.ollama_hybrid_*`), passed by `_ollama_hybrid_kwargs()` at the three chat-client construction sites. `runtime_factory._make_ollama()` builds the hybrid client when enabled; an invalid config logs a warning and builds the plain single-model client instead of failing startup.
- `GET /settings/ollama-hybrid`: saved values, cap presets/range, `active` (the running runtime is the hybrid client), and `local_models` / `cloud_models` / `models_error` from `list_chat_models()`.
- `PUT /settings/ollama-hybrid` (unset fields keep their value): 400 for a cloud model as local, a non-cloud model as cloud, a cap out of range, or turning on without both models / with a model Ollama doesn't serve / with a non-chat model; 502 when Ollama is unreachable on turning on. Nothing is persisted on a rejection. While Ollama is active, a cap-only change sets `tracker.cap` on the live client; turning on/off, a model change while on, or "on but not live" rebuilds via `_rebuild_active_controller()` — the live-rebuild helper factored out of the chat-model pin endpoint, which now uses it too. Saving models while off rebuilds nothing. With another backend active the settings are saved and apply on the next switch to Ollama.
- `GET /health` gains `hybrid`, `hybrid_cloud_model`, `hybrid_cloud_model_found`, `hybrid_token_cap`; `chat_model` is the local model while hybrid is on.

**Tests:** `test_ollama_hybrid.py` (client, tracker, fallback, model listing), `test_ollama_hybrid.py` (factory, controller tier per turn, metadata, local rebuild on cloud failure, route latch, keep-alive), `test_ollama_hybrid.py` (endpoints, health).

**Live check (2026-11-14, real backend + Ollama, `/task/stream`).** Turning hybrid on through `PUT` rebuilt the controller live (`active: true`) and `/health` reported it. A conversation: short question → local (17 tokens, 4.6 s first token, cold load); a long pasted excerpt → **cloud, swapped** (4,099 tokens, 3.3 s); a follow-up → cloud (4,197, 0.55 s), which recalled a name from the conversation's first message; a new chat → local (13 tokens, 2.1 s). The embedding model stayed loaded throughout. Not exercised live: cloud failure (covered by tests).

**Known limits.**
- Size uses `len//4`, ~6% under Ollama's real count; the cap is a user-chosen threshold, so that's acceptable.
- The latch lives in memory: after a restart a conversation is re-measured, which gives the same answer unless the cap was raised.
- `LOCALIST_CHAT_MODEL_OLLAMA` isn't used for chat while hybrid is on (Settings says so).
- The local model is not unloaded on a swap to cloud; "Keep model loaded" decides when it goes (with 1 minute, about a minute after the swap).

### §16.38 — `RuntimeUnavailableError`: telling "no model can answer" apart (2026-12-09)

`base_runtime_client.RuntimeUnavailableError(RuntimeError)` carries `reason`, `backend` and
`base_url`:

- **`reason`:** `"unreachable"` (connection refused or timed out) or `"model_missing"` (the server
  answered HTTP 404 for the configured model).
- **Who raises it:** `OMLXRuntimeClient` and `OllamaRuntimeClient` raise it in place of a bare
  `RuntimeError` for those two cases. Since it subclasses `RuntimeError`, existing handlers are
  unchanged.
- **`is_runtime_unavailable(exc)`:** also returns true for `OpenRouterError` kinds `no_key`,
  `auth` and `transport`.
- **Where it's reported:** `ConversationalAgent` adds
  `diagnostics["runtime_unavailable"] = {reason, backend, base_url}` to its failed result, and
  `ControllerAgent` answers from the setup guide when every result failed this way (§26.5).

### §16.39 — Local Ollama history budget: a ceiling instead of the 300-token floor (2026-12-19)

**Problem.** Local Ollama reported no `max_model_len`, so `context_profile.profile_for()` used its
8,192 fallback, and `8,192 − 27,000` hit the 300-token floor (§16.11). In the 2026-12-19 DMG test (local
tier, `gemma4:12b-mlx`), each previous answer, a 300–425-token headline list, was dropped from the
prompt (`working_turns=1`). "Tell me more about the second one" was answered without the list, and
"I want to know more about Google's Gemini Helium" without the two answers that described it. Plan:
`PLAN_followups_and_history.md`, Phase A.

**Measured first** (`diagnostics/reports/local_history_budget_2026-12-19.md`): about +1 s to the first
token per 1,000 tokens of history on the 12B (300 → 1.8 s, 4,000 → 6.1 s, 8,000 → 11.0 s). Ollama
re-evaluated the whole prompt on every call, so there's no cached-prefix discount on this model; see the
report's second finding.

**Change.**
- **`OllamaRuntimeClient`** gains `local_history_tokens` (from `LOCALIST_LOCAL_HISTORY_TOKENS`, Settings
  `local_history_tokens`, default `DEFAULT_LOCAL_HISTORY_TOKENS` = 4,000). It's a `.env` line only, and an
  invalid value falls back to the default with a warning. A cloud model gets `None`.
- **`health_check()`** reads the chat model's context length from `POST /api/show` (`model_info`
  `<family>.context_length`) into `max_model_len`, for a local model that `/api/tags` lists. It never
  raises; when the length isn't reported, `max_model_len` stays `None` and the ceiling alone applies.
  `gemma4:12b-mlx` reports 262,144.
- **`HybridOllamaRuntimeClient`** gains `local_history_tokens`, which is the token cap. The local tier
  only serves a conversation while its whole size is under the cap (§16.37), so the cap bounds the
  history it can need, and the property is read live, so a Settings cap change applies next turn. It
  also gains `max_model_len`, which comes from the local client.
- **`profile_for()`**: a local runtime with a positive `local_history_tokens` gets that as
  `working_memory_tokens`, lowered to `max(max_model_len − 27,000, 300)` when a context length was
  reported. oMLX (no `local_history_tokens`) is unchanged.
- The startup line now reads `LOCAL_PROFILE working_memory_tokens=4000 (max_model_len=262144)`.
- A cloud-tier turn that falls back to local after a cloud failure (§16.37) is rebuilt with up to the cap
  in history, where it used to get 300 tokens.

**Live check** (dev backend, scratch DB, hybrid on as in the app, local 12B): "What are today's top
business headlines?" → "Tell me more about the second one." answered about Google Gemini Helium, the
second item (`working_turns=3`, 6.0 s). "I want to know more about Google's Gemini Helium." answered from
the earlier results without claiming a search (7.7 s). It still offered "Would you like me to run a new
search…?", which is Phase B's job.

**Tests.** `tests/runtime/test_runtime_is_local.py`: `TestLocalOllamaHistoryCeiling`,
`TestOllamaContextLengthFromShow` and `TestPreviousAnswerReachesLocalHistory`.
`tests/runtime/test_ollama_hybrid.py`: three tests for the hybrid ceiling. One existing assertion was
updated: the cloud-failure rebuild no longer halves the prompt. 12 of the new tests fail on the code
before the change. Full suite: 3255 passed.

**Update 2026-12-19: history as chat messages (§3.7f).** "No cached-prefix discount" above was too
strong. Ollama's MLX runner does reuse a cached prompt, but only up to the first changed token, and
history sat after `[CURRENT DATETIME]` with renumbering labels, so only the system message was
reused. Now:
- `OllamaRuntimeClient.infer()`/`infer_stream()` and `HybridOllamaRuntimeClient` (both tiers, and
  the cloud-failure retry) take `working_memory_turns`, sent through
  `openai_compat.build_messages()` like oMLX (§16.12). `OpenRouterRuntimeClient` takes them too.
  Each of the four classes carries `accepts_working_memory_turns = True`, which the controller
  reads from the class.
- `build_messages()` now keeps user/assistant alternation (drops an answer whose question was
  trimmed, joins same-role neighbours, folds an unanswered last question into the current
  message). This also changes oMLX's message list in those cases; its "Prompt too long" retry
  still drops the oldest message.
- The hybrid's cloud-failure size check counts the turns, and its local rebuild replaces the cloud
  attempt's turns.
- The 4,000-token history is now trimmed at fixed cut points (§3.7f), from the whole conversation.

Replayed on the 12B, the same 15 recorded prompts took 37.9 s of prompt reading instead of 78.1 s.

### §16.40 — `RuntimeOutOfMemoryError`: oMLX's memory guard, explained (2026-12-24)

**Problem.** oMLX refuses a prompt, or stops a running one, when the Mac is short of memory. As an HTTP
400 it showed as "Task failed." After the stream had opened it arrives as a `data: {"error": …}` event,
which the client skipped: the turn looked like an empty reply, and the §3 answer guard retried it with a
forced web search on the user's words.

- `openai_compat.iter_content_deltas()` raises `StreamErrorEvent` on an error event (only the oMLX client
  uses it; OpenRouter already checked its own).
- `OMLXRuntimeClient.infer_stream()` and `infer_with_file()` raise `RuntimeOutOfMemoryError` when
  `error.omlx_code`/`code` starts with `prefill_memory`, in either form. Other in-stream errors raise a
  plain `RuntimeError`, so a reply cut off by a server error is now a failed turn, not a short answer.
- `ConversationalAgent` and `WikiAgent` report `diagnostics["out_of_memory"]`. `_execute_plan` answers
  with `setup_help.answer_out_of_memory()`, `metadata.route = "out_of_memory"` (label **Not enough
  memory**), and skips the post-answer hooks. No retry, no web search. It also applies when a retry
  after an ordinary bad reply is the one refused.
- oMLX's own text, with the sizes, goes to `backend.log` as a WARNING.

### §16.41 — Unloading the previous engine after a switch (2026-12-24)

**Problem.** After a live switch the old backend kept its model until its own idle timer ran out: 15
minutes on the dev Mac's oMLX, "Keep model loaded" on Ollama. The new backend then loaded a second one.
One engine in memory at a time is the rule since §22.19.

When the backend really changes and the old one runs models on this Mac (oMLX, Ollama, the hybrid),
`switch_runtime_backend()` unloads it **before** building the new controller, whose cache warm-up (§3.7c)
loads the new model. If the old backend is mid-reply, the warm-up is skipped and
`_unload_previous_engine()` does both in the background: wait, unload, then warm up. That task always
runs once, in case a message sent during the switch loaded the old model again.

- **What:** only models Localist uses there (`_models_to_unload()`): the chat model (the hybrid's local
  one), the embedding model unless embeddings still come from that backend (§16.25, §16.32), and on
  Ollama the image describer. Cloud models and models other apps loaded are left alone.
- **When:** at once if the old backend is idle. Otherwise it waits, because oMLX aborts a model's running
  requests when unloading it: until the old controller's `active_turns` is 0 and oMLX's `/api/status`
  shows no requests (from any app), for 3 s, since one turn makes several calls. After 15 minutes it
  gives up. Switching back cancels it. The unload itself holds `_runtime_switch_lock`.
- **How:** oMLX `POST /v1/models/{id}/unload`; Ollama a prompt-less `/api/generate` with
  `keep_alive: 0`, then waits (up to 10 s) for `/api/ps` to drop it. Both check
  what's loaded first. A failure is a WARNING; the idle timer still applies.
- **Not covered:** while the old backend finishes a reply, both models can be loaded if you send a
  message on the new one. Changing `.env` by hand and restarting unloads nothing. An embedding model kept on the old backend stays (it is small).
