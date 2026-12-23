## 2. Episodic Memory Schema

### 2.1 Design Principles

An **episode** is a meaningful, durable semantic event extracted from a
conversation. It is not a session log, a turn record, or a summary of what
was said. It is a specific, typed fact that is worth remembering across
sessions.

Episodes are **sparse by design**. Most turns produce no episode. A turn
that contains a user preference, a correction, a decision, or a workflow
pattern produces one or more episodes. The goal is a store of high-value
records, not a compressed transcript.

### 2.2 Table Definition

```sql
CREATE TABLE IF NOT EXISTS episodes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    episode_type    TEXT    NOT NULL,
    subject         TEXT    NOT NULL,
    content         TEXT    NOT NULL,
    confidence      REAL    NOT NULL DEFAULT 1.0,
    source          TEXT    NOT NULL,
    task_id         TEXT,
    conversation_id TEXT,
    project_context TEXT,
    status          TEXT    NOT NULL DEFAULT 'active',
    created_at      REAL    NOT NULL,
    last_accessed   REAL,
    embedding       BLOB,
    expires_at      REAL            -- added in schema v22 (2026-12-23, §27.4)
);

CREATE INDEX IF NOT EXISTS idx_episodes_type_status
    ON episodes (episode_type, status);

CREATE INDEX IF NOT EXISTS idx_episodes_subject
    ON episodes (subject, status);

CREATE INDEX IF NOT EXISTS idx_episodes_project
    ON episodes (project_context, status);
```

### 2.3 Field Reference

| Field | Type | Description |
|---|---|---|
| `id` | INTEGER | Auto-incrementing primary key. |
| `episode_type` | TEXT | One of the seven canonical types. See §2.4. |
| `subject` | TEXT | What the episode is about. Normalized to a clean third-person fact by the extraction pipeline. Used for exact-match retrieval and deduplication. |
| `content` | TEXT | The durable fact or event, in plain language. One sentence preferred. |
| `confidence` | REAL | 0.0–1.0. Code-extracted events = 1.0. Model-extracted events = 0.6–0.9. |
| `source` | TEXT | `"explicit"` for code-detected signals. `"model_extracted"` for inference-detected signals. |
| `task_id` | TEXT | The `task_id` of the originating request. Nullable. |
| `conversation_id` | TEXT | The originating conversation identifier. Nullable. |
| `project_context` | TEXT | Scopes retrieval. e.g. `"localist"`, `"general"`. Nullable defaults to `"general"`. |
| `status` | TEXT | `"active"` \| `"pending"` \| `"superseded"` \| `"retracted"` \| `"expired"`. See §2.5. |
| `created_at` | REAL | Unix timestamp (from `time.time()`). |
| `expires_at` | REAL | Unix timestamp after which the row is no longer recalled, or NULL (never expires, every type but `reminder`). Set by the calendar (§27.4): the end of the entry's day; NULL for repeating (weekly, monthly, yearly) entries. Added in schema v22. |
| `last_accessed` | REAL | Updated on every retrieval. Enables LRU decay. Nullable until first access. |
| `embedding` | BLOB | Optional 768-dim float vector, same encoding as `document_index`. Populated by `EpisodicMemoryWriter.insert()` whenever it holds an `embed_fn` (embeds `"{subject}. {content}"`). Nullable — rows written before embedding support existed, or written with no `embed_fn` available, fall back to keyword scoring in Mode 3 (§2.6) on a per-row basis. |

### 2.4 Type Taxonomy

The `episode_type` field is a **closed set**. Adding a new type is a
deliberate architectural decision, not an ad-hoc extraction choice.

| Type | Meaning | Example content |
|---|---|---|
| `preference` | A stated or inferred user preference about style, process, or output. | `"Prefers step-by-step swap instructions over inline diffs"` |
| `correction` | A factual correction the user made to a prior assistant output or assumption. | `"raw_path is passed explicitly from the UI, not resolved by fuzzy match"` |
| `decision` | An architectural or design decision that has been committed to. | `"Committed to SQLite-backed MemoryManager over in-process shim"` |
| `workflow` | A repeating pattern or process the user follows. | `"Always uploads source files before accepting generated code"` |
| `project_fact` | A durable fact about an ongoing project or its components. | `"oMLX 0.4.2 is the current inference runtime running Gemma 4B quantized"` |
| `task_completion` | A task or milestone that has been reached. | `"File ingestion pipeline is functional end-to-end"` |
| `naming_convention` | A naming or terminology rule that must be respected. | `"The local inference server is called oMLX, not OMLX or omlx"` |
| `reminder` | A calendar entry, written only by `CalendarStore` (never by extraction), with `subject = "calendar:<entry id>"` and usually an `expires_at` (§2.14, §27.4). Added 2026-12-23. | `"Reminder: Call the dentist on Friday, January 8, 2027 at 3:00 PM."` |

### 2.5 Lifecycle Rules

Episodes are **never deleted**. The `status` field manages their lifecycle.

| Status | Meaning | Transition |
|---|---|---|
| `active` | Trusted. Eligible for injection into context, retrieval, and `MEMORY.md` (§2.9). | Default on creation, set by `EpisodicMemoryWriter.approve()` from `pending`, or set by `EpisodicMemoryWriter.reactivate()` from `retracted` (2026-07-31, below). |
| `pending` | Staged, unreviewed. **Not** eligible for injection, retrieval, or `MEMORY.md` — invisible to every retrieval mode in §2.6 until resolved. | Set on creation only when the write-approval gate is active for that write (§2.11); never a transition target. |
| `superseded` | Replaced by a newer episode with the same `subject` and `episode_type`. | Set on the old record when a conflicting new **`active`** record is inserted, or when `reactivate()` restores an older retracted record for the same `(subject, episode_type)` over a currently-active one — a `pending` write does not supersede or get superseded by anything until it is approved (§2.11). |
| `retracted` | Explicitly invalidated by user command, a `pending` write that was rejected, or expired by the global retention TTL sweep (`docs/architecture/20-episode-browsing-ui.md` §20.10). | Set directly; no new record required. Reversible via `reactivate()`, below. |
| `expired` | A one-off `reminder` whose day has passed, or that was ticked done in the calendar (§27.4). A repeating entry's memory never expires, and ticking one of its days leaves it `active` (§27.9). **Not** eligible for injection, retrieval, `MEMORY.md` or the graph. No Reactivate: unticking or re-dating the calendar entry writes a fresh `active` row instead. Added 2026-12-23. | `EpisodicMemoryWriter.expire_by_id()` when ticked done; `sweep_expired_memory()` at startup for any `active` row past `expires_at`. An `active` row past `expires_at` is already treated as expired by every read (the expiry rule below), so the stored status only has to catch up. |

**Supersession rule:** When a new episode is inserted with `initial_status =
'active'` and an `active` record with the same `subject` and `episode_type`
already exists, the existing record is updated to `status = 'superseded'`
before the new record is inserted. Both records are retained for audit.
Writes with `initial_status = 'pending'` skip this step entirely — an
unreviewed guess must never retire a confirmed fact.

**Reactivation rule (2026-07-31) — `retracted → active`, the one reversal
transition.** `EpisodicMemoryWriter.reactivate(episode_id)` treats any
`retracted` row the same regardless of how it got there — an explicit
`retract()`/`retract_by_id()`, a rejected `pending` write, or the global
retention TTL sweep all land a row at `status='retracted'`, and
`reactivate()` doesn't distinguish between them. Unlike `approve()` (which
does **not** run the supersession step, and documents the resulting
two-simultaneously-active-rows edge case as unresolved), `reactivate()`
*does* run it: if a different episode is currently `active` for the same
`(subject, episode_type)` — e.g. a correction was written after the
original was retracted — that newer row is marked `superseded` first, so
reactivating a row can never leave two active rows for one subject. This
asymmetry with `approve()` is deliberate: approving accepts a new,
previously-unreviewed guess (safer to leave for a human to resolve),
whereas reactivating is a deliberate choice to restore this exact row as
canonical. `POST /memory/episodes/{id}/reactivate` (`main.py`) exposes
this, retriggering the same Phase B graph hook `approve()` does (§8.9;
safe to call unconditionally since `upsert_graph_node_for_episode()` is an
upsert). Frontend: `EpisodesPanel.svelte`'s new "Retracted" filter chip and
a "Reactivate" button per card (`/memory` route only — the separate
read-only `/episodes` browsing route, §20, only ever surfaces
`status='active'` rows by design and is unaffected).

**Expiry rule (2026-12-23).** Every read that returns only active rows also requires
`_NOT_EXPIRED_SQL`: `(expires_at IS NULL OR expires_at > now)`. That covers `by_subject`,
`by_recency`, `_score_all_active` (Mode 3, `best_match`), `get_by_ids` (Mode 4),
`_write_memory_md`, `list_active_episode_texts` and `prune_inactive_episode_nodes`. So a reminder
leaves the prompt the moment its day ends, mid-session, without waiting for the sweep.
`list_episodes`/`count_episodes` (`_status_condition()`) list an active-but-past row under
`expired`, not `active`. The global retention TTL (§20.10) still applies on top.

**Retraction rule:** Explicit user commands (`"forget that"`,
`"that's no longer true"`) trigger a retraction write. The record is marked
`status = 'retracted'`; no replacement is inserted unless the user provides
a corrected value.

Retraction resolution went through two implementations. The original one
matched `(subject, episode_type)` exactly, with `episode_type` hardcoded to
`"preference"` — meaning retraction silently no-opped for every other type.
The current implementation (`process_explicit_signal()`'s retraction branch
in `episodic_extractor.py`) instead calls
`EpisodicMemoryReader.best_match(subject, min_score=0.55)` — a semantic
lookup across every active episode regardless of type, using the same
cosine-with-keyword-fallback scoring as Mode 3 (§2.6) — and retracts the
single best-scoring record by primary key via
`EpisodicMemoryWriter.retract_by_id()`, which is strictly precise (no
string-matching ambiguity). This also fixes a second, independent problem:
the retraction path's model-extracted "what to retract" phrasing rarely
matched the stored `subject` string character-for-character, so exact-match
retraction was fragile even for the one type it covered. When no `embed_fn`
is available, or nothing clears the 0.55 threshold, retraction falls back to
looping `retract(subject, episode_type)` over every `VALID_EPISODE_TYPES`
value (cheap and safe — each call is a no-op `UPDATE ... WHERE` if it
doesn't match).

### 2.6 Retrieval Modes

Three retrieval modes cover all Planner use cases. All three implicitly
exclude `pending` rows — none of them filter on `status = 'active'` loosely;
`'active'` is the only status any of them accept.

**Mode 1 — Exact subject match**
Used when the Planner knows the specific subject to retrieve.

```sql
SELECT * FROM episodes
WHERE subject = :subject
  AND status = 'active'
ORDER BY confidence DESC, created_at DESC
LIMIT 5;
```

**Mode 2 — Type-filtered recency**
Used for session priming. Loads high-priority durable context. Deliberately
scoped to the four "durable stance" types — `preference`, `correction`,
`decision`, `workflow` — and **not** `project_fact`, `task_completion`, or
`naming_convention`. This scoping is intentional (session priming should
front-load how the user wants to be worked with, not every fact about the
project), but it has a sharp edge covered in Mode 3 below: for a long time,
Mode 2 was the *only* retrieval mode wired into the live pipeline
(`controller_agent.py`'s `_execute_plan`), which meant those three excluded
types were retrievable in principle but unreachable in practice — a
`project_fact` episode could be written, shown correctly in the Memory UI
tab, and still be reported as "no memory of that" the moment the user asked
about it. Fixed by wiring Mode 3 in alongside Mode 2 — see below.

```sql
SELECT * FROM episodes
WHERE episode_type IN ('preference', 'correction', 'decision', 'workflow')
  AND status = 'active'
  AND project_context = :project_context
ORDER BY last_accessed DESC, confidence DESC
LIMIT 5;
```

Since Mode 2's result set depends only on `project_context` — never on the
current instruction — `ControllerAgent` caches it in-memory per
`project_context`, invalidated (cleared entirely, not per-key) on any
episodic write. This is a backend-efficiency measure only (fewer redundant
SQLite reads/`last_accessed` touch-writes on consecutive turns with no
write in between) — it is explicitly **not** a KV-cache prefix-stability
win for the LLM runtime, because the assembled `[EPISODIC MEMORY]` block
combines Mode 2's (now-cacheable) results with Mode 3's
(instruction-dependent, still varies every turn) results before injection,
so the prompt slot downstream of Slot 2 still breaks the runtime's prefix
cache every turn regardless. See §3's stable-prefix/dynamic-suffix
investigation for the actual KV-cache contract; a genuine prefix-cache win
here would require restructuring slot order, which is out of scope for this
section.

**Mode 3 — Semantic similarity**
Used for open-ended queries, and — as of this fix — merged into every
`fetch_episodic` turn in `controller_agent.py` alongside Mode 2, specifically
so `project_fact`/`task_completion`/`naming_convention` episodes are
reachable at all. `EpisodicMemoryReader._score_all_active(query)` is the
shared scoring core: it embeds `query` once (via the reader's `embed_fn`, if
supplied) and scores every active episode — real cosine similarity
(`_cosine_similarity`) against any row with a stored `embedding`, falling
back to BM25 keyword scoring (`bm25.py`, §2.13) for un-embedded rows or when
no `embed_fn` is available at all. `by_similarity(query, top_n, min_score,
exclude_task_id)` slices the top N above threshold, optionally dropping any
episode whose `task_id` matches `exclude_task_id` first (§2.13 — used by the
Related Memory lookup so a turn's own episode(s) don't show up in their own
"related" results); `best_match(query, min_score)` (used by retraction,
§2.5) returns just the single top scorer.

`controller_agent.py`'s Step 5 calls both Mode 2 and Mode 3 per turn
(`by_similarity(task.instruction, top_n=5, min_score=0.45)`), merges the
two lists by `id` (deduplicating), and builds `[EPISODIC MEMORY]` from the
union. The 0.45 threshold mirrors the profile-fact scoring threshold used
elsewhere in `controller_agent.py` (`_score_profile_facts`); retraction's
`best_match()` uses a stricter 0.55, since a false-positive retraction
silently destroys the wrong memory where a false-negative in recall is
merely a miss.

Existing rows written before embedding support existed have `embedding =
NULL` and score via keyword fallback until backfilled —
`backend/backfill_episode_embeddings.py` is a one-off script that embeds
every active row missing a vector and regenerates `MEMORY.md` (§2.9) from
current state; safe to re-run.

**Mode 4 — Graph-neighbor expansion (2026-07-24, Episodic Injection rule,
§4.3a of the Planner Routing Model doc).** Not a query-shaped retrieval mode
like Modes 1–3 — a graph traversal that runs immediately after Mode 3 in
`controller_agent.py`'s Step 5, narrow by design (mirrors §8.9 Phase A's
"only the single top doc" restraint): takes the single top-scoring Mode 3
candidate (if any), looks up its episode graph node
(`get_graph_node_by_doc_path("episode://<id>")`, §8.9 Phase B), follows its
resolved outgoing edge(s) to the wiki concept(s) it's linked to, then pulls
that concept's backlinks — including sibling episode-sourced ones
(`get_backlinks(..., include_episode_sources=True)`) — to surface other
episodes tied to the same concept that wouldn't otherwise score high enough
against *this* instruction to appear via Mode 3 alone. Sibling ids are
resolved back to full records via the new `EpisodicMemoryReader.get_by_ids()`
(exact-id batch lookup, `status='active'` only — not a scoring method).
Silent, best-effort degrade on any failure. Mode 4 only ever adds
*candidates* to the merge; the existing confidence>=0.7 / max-5-bullet /
type-priority injection contract (§2.7) is unchanged and still decides what
actually surfaces in Slot 3a.

### 2.7 Summarization Contract

When episodic memory is injected into the prompt, it must conform to this
contract exactly. The contract is a token budget constraint, not a display
preference.

| Rule | Value |
|---|---|
| Maximum bullets | 5 |
| Maximum tokens per bullet | 20 |
| Minimum confidence threshold | 0.7 |
| Priority order | `correction` > `decision` > `preference` > `workflow` > `project_fact` > `naming_convention` > `task_completion` |
| Eligible statuses | `active` only |

**Output format:**

```
[EPISODIC MEMORY]
- Prefers explicit raw_path passing over fuzzy vault resolution (preference, 1.0)
- XML pre-validation must shield Markdown content blocks before parsing (correction, 1.0)
- oMLX 0.4.2 is the current inference runtime, Gemma 4B quantized (project_fact, 1.0)
```

The `[EPISODIC MEMORY]` label is mandatory. It tells the model the
provenance of these bullets. Without it, the model may weight them as
user-provided facts rather than retrieved memory.

The type annotation and confidence score in parentheses are mandatory. They
tell the model how to weight each bullet. A `correction` should override the
model's prior. A `preference` should shape style. A `project_fact` is
background context.

### 2.8 Explicit Extraction Subject Normalization

When a Priority 2 explicit memory command fires (`"remember that"`,
`"my preference is"`, etc.), the raw instruction must not be stored as the
episode `subject`. The extraction pipeline normalizes it through the same
model-based extraction used by the implicit path:

- The already-normalized `content` string (output of `extract_content_from_instruction`)
  is used as the `subject` value (truncated to 80 chars).
- This ensures `subject` is always a clean third-person fact
  (e.g. `"The user's name is Michael."`) rather than the raw command
  (e.g. `"My name is Michael. Please remember that."`).
- Confidence for explicit episodes remains `1.0` regardless of normalization.
- If the model call fails, the pipeline falls back to the raw instruction — the
  write is never blocked.

### 2.9 MEMORY.md — Human-Readable Snapshot

`EpisodicMemoryWriter` regenerates a single Markdown file
(`backend/wiki/MEMORY.md` by default, path supplied at construction as
`memory_md_path`) after every successful `insert()`, `retract()`,
`retract_by_id()`, `approve()`, and `reject()` call. It is a **generated
view, not a source of truth** — SQLite remains canonical, including the
full superseded/retracted audit trail; `MEMORY.md` deliberately only shows
`active` episodes (matching what the Memory UI tab shows), grouped by
calendar date (newest first), one line per episode:
`- **{episode_type}** ({confidence}%, {project_context}, {source}) — {content}`.
A `regenerate_memory_md()` public method exists for on-demand rebuilds
outside the write path (used by the backfill script, §2.6, and available
for any future one-off resync). The file header states plainly that it is
auto-generated and will be overwritten — it is not meant to be hand-edited.

This exists because episodic memory before this point was only inspectable
through the Memory UI tab's paginated card view or direct SQL — there was
no single place to read the full current state of "what does LORA
currently believe" at a glance.

### 2.10 Content Safety Scanning on Write

`EpisodicMemoryWriter.insert()` scans both `subject` and `content` (via
`backend/content_safety.py`'s `scan_content()`) before writing, rejecting
the write (`insert()` returns `None`, no row written) if either matches a
known threat pattern: prompt-injection phrasing (e.g. "ignore previous
instructions", forged role-marker strings), credential/key-material
patterns (API key prefixes, PEM/SSH key headers, high-entropy token runs),
or invisible/control Unicode (category `Cf` characters). This is a bounded,
regex/pattern-based check — not an inference call, and not a full
prompt-injection classifier — deliberately kept synchronous and fast since
it runs on every write.

The motivating concern: episodic memory content is replayed forward into
every future system prompt (`[EPISODIC MEMORY]`, `MEMORY.md`, and now
`[USER PROFILE]`-adjacent context). A single unreviewed `model_extracted`
episode containing injected or malicious content, once written, would
re-inject itself into every subsequent session indefinitely. Blocked writes
degrade to "nothing was remembered" — `process_explicit_signal()` and
`process_implicit_extraction()` both treat a `None` return the same as any
other no-op extraction outcome (no durable fact, model said NONE), never
raising.

Out of scope, deliberately: retroactively scanning rows written before this
check existed. If wanted, that should be a separate, explicit one-off
script in the shape of `backfill_episode_embeddings.py`, not a silent side
effect of a future write.

### 2.11 Write-Approval Gate (Pending Review)

Configurable via `LOCALIST_EPISODIC_WRITE_APPROVAL`
(`Settings.episodic_write_approval`, default `false`). When enabled,
`process_implicit_extraction()` (the `model_extracted` path only —
`process_explicit_signal()` is never gated, since an explicit "remember
that X" is direct user consent already) writes with `initial_status =
"pending"` instead of `"active"`, via a `require_approval` parameter
threaded from `Settings` through `ControllerAgent.__init__` →
`self._episodic_write_approval` → the implicit-write call site in
`_execute_plan`.

Two endpoints resolve a pending episode:

```
POST /memory/episodes/{id}/approve   → pending → active  (EpisodicMemoryWriter.approve())
POST /memory/episodes/{id}/reject    → pending → retracted (EpisodicMemoryWriter.reject())
```

Both are idempotent — a repeat call on an already-resolved or nonexistent
id returns `updated: false` rather than a 404/409, consistent with this
being a single-user local app where race conditions are not a primary
concern. `GET /memory/episodes` already accepted an arbitrary `status`
filter and needed no changes to serve `status=pending`, except one fix
along the way: its `total` field was `len(rows)` (silently capped by
`limit`), which meant a `?status=pending&limit=1` query — the exact shape
the UI badge/count needs — could only ever report `0` or `1`, never the
real count. `MemoryManager.count_episodes()` (a true `SELECT COUNT(*)` with
the same filters as `list_episodes()`) fixed this.

The Memory UI tab (`localist-ui/src/lib/components/EpisodesPanel.svelte`)
surfaces this with a distinct "Pending (N)" status filter (separate
dimension from the existing type filters), Approve/Reject buttons on
pending cards, and a live pending count synced via a shared store
(`episodes.ts`'s `pendingCount`) — read by both the Memory tab itself and a
badge next to the "Memory" item in the left sidebar nav
(`Sidebar.svelte`), so a newly staged episode is noticeable without having
to navigate into the tab.

This is the mechanism, not a claim that model-extracted writes are
currently gated by default — they are not (`false` by default, matching
Hermes Agent's own default of "write freely"). Turning it on trades
immediacy for review: a `model_extracted` fact sits invisible to every
retrieval mode in §2.6 until a human resolves it.

### 2.12 Explicit Signal Detection — Bare-"Remember" Pattern (2026-07-23)

Live bug: "I want you to remember I'm participating in a Claude Impact Lab
on August 6th." never wrote an episode. Root cause: **two independent**
deterministic gates both required the literal phrase `"remember that"`, and
this instruction has no "that":

- `planner.py` Priority 2 (`_priority2_memory()` / `_MEMORY_KEYWORDS`) —
  decides `RoutingPlan.write_episode`; missed, so `controller_agent.py`
  never even called `process_explicit_signal()`.
- `episodic_extractor.py`'s `_EXPLICIT_SIGNALS` / `detect_explicit_signal()`
  — called *inside* `process_explicit_signal()`, independently re-scanning
  the instruction; would have missed it too even if the first gate had
  fired.

Both had to be fixed for the write to actually happen. Semantic
(embedding-cosine) gating was tried first, mirroring the same-day Planner
Priority 5 fix (§4.3), and **rejected on measured evidence**: two rounds of
template tuning against the real embedding model both found the negative
ceiling exceeded the positive floor (e.g. "Do you remember my name?" scored
higher than genuine write commands) — unlike P5's problem, write-intent vs.
recall-intent shares too much surface vocabulary ("remember", "I") for
short-phrase cosine similarity to discriminate. Full data both rounds:
`diagnostics/reports/explicit_memory_write_gate_2026-07-23.md`.

**Adopted instead** — a deterministic rule, `planner._has_explicit_remember_signal()`:
bare word "remember", excluded when preceded by an interrogative
(`do/does/did/can/could/would/will/what do (you)? remember` — recall
questions), when the instruction ends in `"?"`, or when the phrase `"i
remember"` appears (the user reminiscing, not directing the assistant).
6/6 true positives, 12/12 true negatives on the same battery. Defined once
in `planner.py` and imported into `episodic_extractor.py` so the two
independent gates can't drift apart. Also added two zero-collision-risk
literal phrases to both `_MEMORY_KEYWORDS` and `_EXPLICIT_SIGNALS`: `"keep
in mind"` (→ `preference`), `"make a note"` (→ `project_fact`).

**"Don't forget" retraction collision — found and CLOSED same day
(2026-07-23), per explicit follow-up request.** `_RETRACTION_SIGNALS` (§2.5)
contains the substring `"forget that"`, checked *before* `_EXPLICIT_SIGNALS`.
"Don't forget that I have a dentist appointment" — a request to *remember*
something — substring-matched `"forget that"` and routed to **retraction
(delete)**, the opposite of what the user means. A real, pre-existing,
higher-stakes bug (silent data deletion) found while scoping the
bare-"remember" fix above and initially left deliberately unaddressed.

Fix: `planner._MEMORY_NEGATED_FORGET`
(`\b(don'?t|do not|never)\s+forget\b`) is checked in
`detect_explicit_signal()` *before* the `_RETRACTION_SIGNALS` loop runs,
short-circuiting a negated-forget instruction to an insert-type signal
(`episode_type="preference"`) instead. Folded into
`_has_explicit_remember_signal()` (now covers both the bare-"remember" and
negated-"forget" cases, still one shared function so Planner P2 and
`detect_explicit_signal()` can't drift). Deliberately narrow — only
`"forget"` is handled; `_RETRACTION_SIGNALS`' other phrases (`"ignore
that"`, `"disregard that"`, `"scratch that"`) were not reported as
colliding and are far less naturally used with a `"don't"` negation in this
sense, so left untouched. Genuine (unnegated) `"forget that"` still
retracts correctly — regression-tested alongside the fix
(`test_episodic.py::TestDetectExplicitSignalBareRememberPattern`,
`test_planner.py::TestNegatedForgetPattern`). Full detail:
`diagnostics/reports/explicit_memory_write_gate_2026-07-23.md`.

### 2.13 Related Memory Query Fix + BM25 Keyword-Fallback Upgrade (2026-07-24)

Two sequential, dependency-ordered changes to Mode 3 and its consumers.

**Related Memory query fix.** The Episode Browsing UI's "Related Memory"
panel (`EpisodeAnnotations.svelte`, §20.5) previously queried `GET
/memory/episodes?task_id=<selected turn's task_id>&status=active` — an
exact `task_id` match. Because episodes are sparse by design (§2.1), most
turns produce zero episodes of their own, so this almost always returned
empty: a query-design gap, not a retrieval-quality one — it asked "what
else came from this exact turn" instead of "what else is semantically
related to this." Fixed by a new `GET /memory/episodes/related?content=
<turn content>&task_id=<turn task_id>&limit=5` endpoint (`main.py`) built
on the existing Mode 3 scoring path unchanged: `EpisodicMemoryReader.
by_similarity()` scored against the selected turn's own `content`, at the
same `min_score=0.45` threshold `controller_agent.py`'s own Mode 3 call
already uses. `by_similarity()` gained an `exclude_task_id` parameter for
this: episodes sharing the selected turn's `task_id` are dropped before the
top-N slice — they were extracted from this exact content, so are
trivially "related" (and were already what the old exact-match query
surfaced); the case this fixes is everything else. `EpisodeAnnotations.svelte`
now takes a `content` prop (the selected turn's own text) alongside
`taskId`, passed through from `EpisodeDetailPane.svelte`.

**BM25 keyword-fallback upgrade.** The Jaccard set-overlap scoring
previously used wherever no embedding is available — `document_index`'s
stage-1 prefilter in `MemoryManager.query_corpus()`, and `EpisodicMemoryReader.
_score_all_active()`'s per-row fallback for un-embedded episodes or when no
`embed_fn` is configured — is replaced by Okapi BM25, in a new
dependency-free module, `backend/bm25.py` (`score_documents(query,
[(key, content), ...])`, standard `IDF · tf-saturation · document-length-
normalization` formula, `k1=1.5`/`b=0.75` defaults). No third-party library:
the corpus here is small and fetched fresh every call (no persistent index
to justify an index-then-retrieve library API — see `bm25.py`'s own
module docstring for the full reasoning). Unlike `document_index.token_set`
(a deduplicated set built for Jaccard), BM25 needs term *frequency*, so
`bm25.py` tokenizes raw `content` fresh at query/score time rather than
reusing that column; IDF and average-document-length are computed once per
call over the exact row set being scored (matching `_keyword_score()`'s
existing per-call scoping, just batched instead of evaluated one row at a
time, since BM25's corpus-wide terms can't be computed per-row). The
`query_corpus()` embedding re-rank stage and `EpisodicMemoryReader`'s
cosine-scoring branch are both unchanged — this is a stage-1/fallback
scoring swap only. Existing tests asserting specific Jaccard-bounded scores
(e.g. "1.0 is unreachable") were updated for BM25's unbounded range, not
regressions. New tests cover BM25's actual differentiation from plain
overlap — a document with one rare matching term outranking a document
padded with a common matching term repeated many times — both directly
(`test_retrieval.py`) and through `query_corpus()`/`by_similarity()`.

**Fallout: the 0.55/0.45 absolute relevance floors, and why they're now
conditional.** `controller_agent.py` gates RAG-source inclusion (2 call
sites) and the graph-assist neighborhood lookup on `relevance_score >=
0.55`; `EpisodicMemoryReader.by_similarity()`'s Mode 3 recall merge uses
`min_score=0.45`. Both were tuned against scores that were always bounded
to roughly `[0, 1]` — cosine similarity, or the old Jaccard overlap. Raw
BM25 has no such bound, so once it became the *primary* signal in
keyword-only mode (not "a fallback of a fallback" — every result in that
mode is BM25-scored), these absolute thresholds stopped meaning anything
for it. A ceiling-based normalization (dividing by the score's own
supremum as term-frequency → infinity, so results would land back in
`[0, 1)`) was tried first and rejected on concrete evidence: it
mathematically caps a document that mentions every query term exactly
once — a perfectly good single-mention match, the common case for a short
wiki page — at roughly 40% of scale, which pushed several genuinely
relevant real documents below 0.55 and broke previously-passing tests
(`test_rag_sources_appear_in_prompt`, the corpus-fallback tests in
`test_mcp_integration.py`).

Adopted instead: `DocumentResult` (`memory_manager.py`) and
`EpisodicMemoryReader._score_all_active()` both now carry a
`scored_by_embedding: bool` alongside each score. Callers applying an
absolute floor skip it entirely when `scored_by_embedding` is `False`,
trusting BM25's relative ranking instead (`query_corpus()` already returns
only the top `max_results` candidates, so "no floor" still means "the best
of what's here," not "everything unfiltered"). `by_similarity()` follows
this policy — Mode 3 recall is low-stakes when imperfect. `best_match()`
(used only by retraction, §2.5) deliberately does **not**: a false-positive
retraction silently destroys the wrong memory, so its floor stays
unconditional even against an uncalibrated BM25 score, at the cost of
degrading more often to the exact `(subject, episode_type)` fallback loop
in keyword-only mode — a known, accepted tradeoff (embed_fn is configured
by default in this app; the no-embedding case is already the less-precise
path by design, see §2.5's retraction note). `query_corpus()`'s retrieval
cache persists `scored_by_embedding` per cached result so a cache hit
doesn't silently lose the distinction.

### 2.14 Expiring Reminder Memories (2026-12-23)

Calendar entries (§27) are copied into episodic memory so ordinary chat can recall upcoming
plans. Schema v22 adds `episodes.expires_at` (`_ensure_calendar_schema()`, also on the fresh-install
and self-heal paths). It also adds the `reminder` type (`VALID_EPISODE_TYPES`; priority 7 in
`_EPISODE_TYPE_PRIORITY`), the `expired` status (`VALID_STATUSES`),
`insert(..., expires_at=None)`, and `EpisodicMemoryWriter.expire_by_id()`. That last one moves
`active → expired` and sets `expires_at = min(existing, now)`. `sweep_expired_memory()` reports
`episodes_expired`, and startup regenerates `MEMORY.md` when it or `episodes_retracted` is above
0. `EpisodeItem` (`GET /memory/episodes`) carries `expires_at`, and `?status=expired` is accepted
(§20.13). Pinned by `tests/memory/test_memory_manager.py::TestEpisodeExpiry`.

**Part 2 (2026-12-23, §27.9).** Weekly and monthly calendar entries are `reminder` episodes too,
with `expires_at = NULL` ("Reminder: Write a LinkedIn post, every Monday."). Done is now per
occurrence for repeating entries, so ticking one day doesn't expire the series' memory. Schema
v23's migration (`_move_repeating_done()`) sets back to `active`, with `expires_at = NULL`, any
repeating entry's memory that a v22 tick had expired. It's a direct repair of rows the old rule
expired by mistake, not a user-facing Reactivate.
