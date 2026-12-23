## 4. Planner Routing Model

### 4.1 Design Principles

The Planner is a **rule engine**, not a classifier and not a free-form
inference call. It evaluates a priority-ordered set of conditions against
the instruction and current context. The first matching condition wins.

The Planner **never answers**. It produces a `RoutingPlan`. The
`ControllerAgent` executes the plan.

### 4.2 Priority-Ordered Decision Tree

Conditions are evaluated in strict priority order. The first match wins.
All lower priorities are skipped.

---

**PRIORITY 0 — EXPLICIT SLASH-COMMAND TOOL BYPASS** *(added 2026-07-20)*

| | |
|---|---|
| **Condition** | Instruction, after stripping surrounding whitespace and lowercasing, either equals or begins with a leading `/chart`, `/research`, `/wikipedia` or `/files` token (`_SLASH_COMMAND_TOOL_MAP`, `Planner._priority0_slash_command()`). *(2026-12-23: also `/calendar`, optionally followed by today/tomorrow/week/next week/month. It returns a `calendar_action = "list"` plan rather than a tool, answered in code (§27.5), whatever `LOCALIST_CALENDAR_ENABLED` says.)* A mid-sentence occurrence (not a leading token) does not match. *(2026-12-08: `/files` added — see Priority 2b. Words after it pick the folders: `wiki`, `raw`, `generated`/`saved`, `vault` = wiki + raw; none = all three. They go in `RoutingPlan.list_files_kinds`. It ignores `LOCALIST_LIST_FILES_ENABLED`.)* *(2026-12-09: `/help` added. It is answered by `setup_help.py` with no model call and no tool; see §26.5.)* |
| **Action** | Route directly to `ConversationalAgent` with `tools_to_call = [<mapped tool>]`, `compound = True`, `priority = 0`, `tool_signal_source = "slash_command"`. Runs before `_detect_compound()` and every other priority — nothing below Priority 0 is evaluated once it matches. |
| **Rationale** | An explicit, user-invoked escape hatch to force a specific tool regardless of what the normal detection paths would otherwise decide. `/chart` bypasses `_CHART_KEYWORDS` keyword matching entirely (fires even on a bare `/chart` with no data). `/research` bypasses **both** the `research_intent` semantic-upgrade threshold and `LOCALIST_RESEARCH_LOOP_ENABLED` (§18.2) — the research loop runs even when that flag is off, since the user asked for it directly. `/wikipedia` (2026-11-15) forces `wikipedia_search` regardless of `LOCALIST_WIKIPEDIA_ENABLED`, by the same rule (§14.21.2). |
| **Notes** | *(2026-11-15: query derivation now strips it — `_derive_initial_query()` for research/web search and `_derive_wikipedia_query()` for `/wikipedia`, §18.11/§14.21.2; the instruction itself still reaches prompt slots unchanged.)* The leading slash token is deliberately **not** stripped from the instruction text passed downstream in this version — `task.instruction` is used as-is by dispatch-time argument/query derivation and prompt slots. Live-tested and found not to cause observable extraction/query-derivation problems for either command; revisit only if a future case shows otherwise. `tool_signal_source` joins the existing `"keyword"`/`"classifier_fallback"` provenance values (§15.1) — same field, one more value, not a parallel mechanism. Full research-loop-side detail and live verification (including a real `/research` request executing the loop with the flag off) at §18.2. |

---

**PRIORITY 0b — QUESTION ABOUT LOCALIST ITSELF** *(added 2026-12-09, §26.4)*

| | |
|---|---|
| **Condition** | The message contains the word "localist" (`_LOCALIST_NAME_RE`) **and** setup or troubleshooting wording (`setup_help.SETUP_CUE_RE`). It does not have a link, "remember"/"forget", or an explicit web-search request (`_ABOUT_LOCALIST_DEFER_RE`), and it has no ingest, diff or memory keyword (`Planner._priority0b_about_localist()`). |
| **Action** | Return a P4 plan (`priority = 4`, `fetch_rag = True`, `fetch_episodic = False`, no tools) with `rag_doc_types = ("app_docs", "setup_guide")`, so retrieval reads only the built-in docs. The reply carries `metadata.route = "localist_docs"` (label **P4 · Localist docs**). Runs after Priority 0 and before `_detect_compound()`. |
| **Rationale** | Without it, "Where do I put my web search API key in Localist?" matched P3 web search, found an unrelated product also called Localist, and answered "I do not know" (Phase 1 baseline, S03/S08). Questions about Localist without setup wording ("How does Localist work?") reach the same pages through ordinary P4 path B. |

---

**PRIORITY 1 — INGEST SIGNAL**

| | |
|---|---|
| **Condition** | Explicit file path present in context (`raw_path` key) OR ingest keyword detected in instruction (`"ingest"`, `"process this file"`, `"add to wiki"`, `"index this"`) |
| **Action** | Route to `WikiAgent`. Set `fetch_rag = False`, `fetch_episodic = False`. |
| **Rationale** | Ingest is never ambiguous. Fast-pathing prevents any possibility of incorrect agent scheduling. |

---

**PRIORITY 2-CALENDAR — SAVE A REMINDER OR READ THE CALENDAR** *(added 2026-12-23, §27.5)*

| | |
|---|---|
| **Condition** | `LOCALIST_CALENDAR_ENABLED` is not off (default on), and `calendar_chat.detect()` (`Planner._priority2_calendar()`) matches. A **save** needs either a strong save phrase ("remind me to/about", "set a reminder", "add/put … on my calendar", "save the date", "don't let me forget"; not "remind me what/who/how…", not a how-to question), or a P2 memory phrase (`_MEMORY_KEYWORDS` / `_has_explicit_remember_signal()`) together with a date that is today or later, or a weekly/monthly repeat (`calendar_dates.parse_repeat()`, 2026-12-23), and no past-tense wording. "Set a weekly/monthly/recurring reminder" is a strong save phrase too. Daily and other repeats the calendar can't keep are still routed here and answered with a refusal that saves nothing (§27.5). A **list** needs "my calendar/schedule/agenda/reminders" with a question or list verb, or "what/any (upcoming) reminders". |
| **Action** | Return a plan with `priority = 2`, `fetch_rag = False`, `fetch_episodic = False`, `calendar_action` (`"save"` \| `"list"`) and `calendar_range`. `ControllerAgent._calendar_result()` saves or lists through `CalendarStore` and builds the reply in code. The model is called only when a save has no date the parser can read. Labels: **P2 · Calendar**, **P0 · /calendar**. |
| **Order** | After P0, P0b, compound detection, P1, P1c and P1b, and just before P2. So "remember that my dentist appointment is Jan 5" saves to the calendar (and its expiring memory, §27.4), and "remember that we decided on Jan 5" stays a P2 memory. |
| **Rationale** | A date to remember needs a day on a calendar, not just a memory. Wording decides the route and code writes the reply, so a save takes about 0.1 s and the reply's wording can't drift. |
| **Notes** | Replaying 194 stored user turns changed no route. Of 67 memory phrasings (the 2026-07-23 report, the diagnostic, the tests), exactly the 4 dated ones move here. Three P2 tests whose sentences carry dates now set the flag off. Pinned by `tests/routing/test_calendar_routing.py`. |

---

**PRIORITY 2 — EXPLICIT MEMORY COMMAND**

| | |
|---|---|
| **Condition** | Explicit memory signal detected: `"remember that"`, `"my preference is"`, `"that's wrong"`, `"the correct value is"`, `"forget that"`, `"mark complete"`, `"that's no longer true"` |
| **Action** | Route to `EpisodicMemoryWriter` first (extract and store, with subject normalization per §2.8). Then proceed to Priority 4 or 6 for the response. Set `write_episode = True`. |
| **Rationale** | These signals are deterministic and safe. The memory write always precedes the response. |

---

**PRIORITY 2B — LIST THE USER'S OWN FOLDERS** *(added 2026-12-08)*

| | |
|---|---|
| **Condition** | All of these (`Planner._priority2b_list_files()`): `LOCALIST_LIST_FILES_ENABLED` is not off (default on; a `.env` line only, no Settings switch, by the user's choice); no "wikipedia", `_FILE_OP_KEYWORDS`/`_FILE_OP_PATH_PATTERNS`, fetch keyword or URL; no sign the question is about what the files say (`_LIST_FILES_CONTENT_RE`: about, say, link, mention, reference, cover, contain, summarize, explain, describe, "related to", "page on/for"); a listing ask (`_LIST_FILES_ASK_RE`: a leading "list", "list all/the/my", "list of", "show me (the/my) … files/pages", "show me my wiki", "what/which (…) files/pages/documents", "what's in", "what do I have in", "how many files/pages", "file names"); and a folder word (`list_files_kinds_for()`). |
| **Action** | Route to `ConversationalAgent` with `tools_to_call = ["list_files"]`, `fetch_rag = False`, `fetch_episodic = False`, `compound = True`, `priority = 2`, `tool_signal_source = "keyword"`, `list_files_kinds` = the folders named. The tool runs on localist-mcp (§14.22). |
| **Folders** | "wiki" → wiki; "raw" → raw; "generated" or "saved files" → generated; "vault" → wiki + raw (the persona's definition: wiki pages and ingested documents); "my files", "my documents", "all files" → all three (`[]`). `\bwiki\b` never matches inside "wikipedia". |
| **Order** | After Priorities 1, 1c, 1b and 2, which act on the wiki rather than ask what's in it (an ingest or "remember that…" message mentioning the wiki keeps its route). Before P3c, so "which pages are in my wiki" isn't read as a graph query; link/mention/reference questions are excluded here and still reach P3c. |
| **Rationale** | On 2026-12-07 "Give me list of the files in currently in my wiki." and "List all the file names in my wiki." fell to P6: no route or tool could list a folder, P4's corpus check missed (0.207/0.194 against 0.4, since a question about file names doesn't resemble page text), and the model made the answer up ("no files", "share the path"). The wiki had 9 pages, loaded normally. |
| **Notes** | Checked read-only against all 117 stored user messages: exactly those two route here, nothing else. Pinned by `tests/routing/test_list_files_routing.py` (both phrasings verbatim, 16 more positives, 15 negatives). |

---

**PRIORITY 3-NEWS — NEWS QUERY** *(added 2026-07-22)*

| | |
|---|---|
| **Condition** | `_NEWS_KEYWORDS` present in the instruction (`"news"`, `"headline"`, `"headlines"`, `"breaking"`, `"latest news"`, `"latest headlines"`, `"what's happening with"`, `"top stories"`), via `_any_whole_word()`. Same inline file_op/url_fetch/raw-URL guard Priority 3c uses (see below) — an explicit "fetch this article" or "read the file" instruction defers to Priority 3 instead of being hijacked into a news search. |
| **Action** | Route to `ConversationalAgent` with `tools_to_call = ["news_search"]`, `compound = True`, `priority = 3`, `tool_signal_source = "keyword"`. |
| **Rationale** | `news`/`headlines`/`breaking` etc. describe a fundamentally different retrieval need than generic web search — a purpose-built news index with publish dates and source attribution, not Brave's general-purpose ranking. Runs before Priority 3 so a news match wins outright rather than merging with a `web_search`-only Priority 3 match on the same turn (e.g. "recent" + "news" in the same instruction routes to `news_search` only, not `["web_search", "news_search"]`). Still loses to Priority 3c (graph-query, §8) and everything above it — same ordering rule §8 already documents for Priority 3c relative to Priority 3. |
| **Notes** | `"news"` moved out of `_WEB_SEARCH_KEYWORDS` into `_NEWS_KEYWORDS` as part of this change — see the 2026-07-22 update below. The `news_search` MCP tool itself (NewsAPI, falling back to the existing Brave-backed `web_search` tool on a miss) is documented at §14.9; nothing beyond the tool name reaches the Planner — the fallback chain lives entirely inside `MCPToolDispatcher`. A semantic `news_request` secondary signal (mirroring `lookup_request`/`explicit_search_action`, §10) is scoped but deliberately not built yet — no threshold has been tuned against real utterances, and guessing one was explicitly rejected during scoping. |


---

**PRIORITY 3-GITHUB-RELEASE / 3-GITHUB — GITHUB QUERY** *(added 2026-07-29; statement guard 2026-12-11)*

| | |
|---|---|
| **Condition** | 3-github-release: `_GITHUB_RELEASE_KEYWORDS` (`"release notes"`, `"changelog"`, `"latest release"`, `"new release"`; bare `"release"` deliberately excluded). 3-github: `_GITHUB_KEYWORDS` (`"github"`, `"repo"`, `"repository"`, `"repositories"`, `"pull request"`, `"readme"`, `"github issue"`, `"github repo"`). Both have the same inline file_op/url_fetch/raw-URL guard as Priority 3-news; 3-github-release also defers on a chart keyword (§14.12). |
| **Action** | Route to `ConversationalAgent` with `tools_to_call = ["github_release"]` or `["github_search"]`, `compound = True`, `priority = 3`, `tool_signal_source = "keyword"`. |
| **Rationale** | The Planner only detects a GitHub-shaped request. Which repo it means, and the search text, are the dispatcher's job (§14.11, §14.12, §14.23). |
| **Notes** | **Statement guard (2026-12-11):** 3-github returns None when only a weak keyword (`_GITHUB_WEAK_KEYWORDS`: `repo`, `repository`, `repositories`, `readme`) matches, the turn is a statement about a repo (`_GITHUB_REPO_STATEMENT_RE`: an optional "no/ok/fyi/btw/just so you know…", then "my/our/the/this/that [up to 3 words] repo(sitory)" followed by is/was/lives/sits/can be found/name is or `=`/`:`), and there's no "?". "My repository is mikelowcode/localist" was firing a search nobody asked for. "My repo is X, what's in it?" and "my github repo is X" still search. Order: after P3-hacker-news and P3-news, release before plain GitHub. `_priority3_github_release()`, `_priority3_github()`; tests in `TestPlannerP3Github`/`TestPlannerP3GithubRelease` (`tests/routing/test_planner.py`). |

---

**PRIORITY 3-WIKIPEDIA — INSTRUCTION NAMES WIKIPEDIA** *(added 2026-11-15)*

| | |
|---|---|
| **Condition** | `LOCALIST_WIKIPEDIA_ENABLED` is not off (default on, read per call), and the whole word `"wikipedia"` (`_WIKIPEDIA_KEYWORDS`, via `_any_whole_word()`, so `"wikipedia's"` matches too) is present. The same inline file_op/url_fetch/raw-URL guard as Priority 3-news, so a pasted wikipedia.org link stays a `url_fetch` (§14.21.3 reads it through the API). |
| **Action** | Route to `ConversationalAgent` with `tools_to_call = ["wikipedia_search"]`, `compound = True`, `priority = 3`, `tool_signal_source = "keyword"`. |
| **Rationale** | Naming Wikipedia is an explicit source choice. The dispatcher searches, reads the best article with its cited sources, and falls back to `web_search` on a miss (§14.21.2). |
| **Notes** | Bare `"wiki"` never matches — it means the user's own wiki (P1/P1b/P1c, RAG). Order: after P3-hacker-news, P3-news, P3-github-release and P3-github, so a request *about* Wikipedia through one of those sources stays there ("news about wikipedia", "github repo for a wikipedia client"); before generic Priority 3. `_priority3_wikipedia()`; tests in `tests/routing/test_wikipedia_routing.py`. |
---

**PRIORITY 3 — TOOL SIGNAL**

| | |
|---|---|
| **Condition** | Web search keywords (`"latest"`, `"current price"`, `"current version"`, `"current ceo"`, `"current status"`, `"current rate"`, `"recent"`); OR file operation keywords (`"read the file"`, `"read file"`, `"open the file"`, `"create a file"`); OR URL fetch keywords (`"fetch this"`, `"fetch the url"`, `"read this link"`, `"read this url"`, `"open this link"`, `"summarize this url"`, `"summarize this link"`, `"extract this"`); OR any `http://` or `https://` URL present in the instruction. |
| **Action** | Dispatch appropriate tool(s). Populate `RoutingPlan.tools_to_call`. Tool results populate Slot 5 before ConversationalAgent runs. |
| **Rationale** | Tool results are the freshest possible evidence and must be gathered before any RAG retrieval. |
| **Notes** | All single-word keywords use `_any_whole_word()` with `\b` regex anchors to prevent substring false positives. Multi-word phrases (`"current version"`, `"read the file"`) carry no false-positive risk. The URL regex (`https?://`) automatically triggers `url_fetch` when any link is dropped into the instruction. `"news"` removed 2026-07-22 (see update below) — now exclusively a Priority 3-news signal. |

---

*Update 2026-07-17 — explicit-date signal added, independent of both the
literal keyword list above and the semantic gate (§4.2a).* Live bug: "Look
up TSM's July 16 2026 earnings and report back a summary" hit no
`_WEB_SEARCH_KEYWORDS` entry and scored `lookup_request=0.573` — just under
the 0.60 semantic gate — so `_priority3_tool` returned `None`, no tool
fired, and the model (Ollama backend) returned a well-formed but
zero-content completion with no grounding to work from. Fix, in
`planner.py`: `_has_explicit_date()` matches a specific calendar date
(month name + year, optional day, either order; or an ISO `YYYY-MM-DD`
date) via `_EXPLICIT_DATE_PATTERN`, and fires `web_search` on its own,
independent of the keyword/semantic OR. Deliberately excludes a bare
4-digit year with no month — a bare year is too weak a signal and risks
false positives on version/model numbers ("Windows 2000", "the SR-2026
model"). This is treated as close to a hard rule rather than a threshold
tuning problem: the model structurally cannot verify a specific date from
training alone, so no semantic-gate threshold value would be principled
here. Neither `_SEMANTIC_GATE_THRESHOLDS` value was touched by this change.
See `_has_explicit_date()`'s tests in `TestExplicitDateSignal`
(`test_planner.py`) for the false-positive cases checked. This fix
narrows the gap but is explicitly not expected to catch every phrasing
that should trigger a tool call — §4.6.2 documents the independent
empty-completion safety net that holds regardless of what the Planner
gate missed.

*Correction 2026-07-06 — bare `"today"`/`"write"`/`"save"` pruned from the keyword lists above.* Live traffic showed the deterministic keyword branch firing independently of, and before, the semantic gate's judgment: an utterance like "Did you know I added a new file read / write / append tool to my Localist app today?" correctly scored non-search by the semantic gate (`lookup_request=0.532 < 0.65`, `gate_fired=False`) but still triggered both `web_search` (on bare `"today"`) and `file_op` (on bare `"write"`) via the keyword branch, which runs unconditionally regardless of the semantic result. Fix: removed `"today"` from `_WEB_SEARCH_KEYWORDS` and `"write"`/`"save"` from `_FILE_OP_KEYWORDS` — all three were too common in ordinary conversational sentences to serve as reliable single-word tool signals. No replacement phrases were added; instructions that used to hit these bare words now fall through to P3b/P4/P5/§15.1's P6 classifier, which is the intended effect, not a gap to be immediately recaptured. Two tests keyed to the removed words (`test_file_op_guard_defers_to_p3`, `test_p3c_beats_web_search_p3` in `test_planner.py`) were rewritten to use surviving keywords (`"create a file"`, `"recent"`) — same P3c-ordering behavior under test, just a different trigger word; full suite restored to the 572 passed / 2 failed baseline (the 2 being the pre-existing, unrelated failures tracked in §14.6).

*Update 2026-07-20 — chart keyword signal added, third member of the P3 keyword OR.* A new `_CHART_KEYWORDS` frozenset (`"chart this"`, `"make a chart"`, `"make a bar/line/pie chart"`, `"plot this/these"`, `"graph this/these"`, `"visualize this/these"`), checked via `_any_whole_word()` alongside `ws_kw`, appends `"chart"` to `tools_to_call` — full design, the diagnostic corpus behind the keyword choices, the extraction pipeline this feeds, and the accepted-failure behavior when extraction fails are documented at §14.8, not duplicated here. Compounds with `web_search`/`file_op` the same way those two already do.

*Update 2026-07-22 — `"news"` moved out of `_WEB_SEARCH_KEYWORDS`, new Priority 3-news added above.* Same pruning rationale as the 2026-07-06 correction below: leaving `"news"` in both `_WEB_SEARCH_KEYWORDS` and the new `_NEWS_KEYWORDS` would just have Priority 3-news and Priority 3 racing on the same word, and Priority 3-news needs to win (it runs first), so `"news"` now lives in exactly one set. Two pre-existing tests keyed to `"...latest news..."` instructions (`test_literal_keyword_still_fires_with_embed_fn` in `test_planner.py`, `test_route_populates_gate1_state_for_next_turn` in `test_planner_tool_fallback_classifier.py`) were rewritten to use `"...latest price..."` — same literal-`web_search`-keyword invariant under test, just a trigger word `news_search` doesn't now intercept. Full suite: 1042 → 1059 passed. Full design and live verification at §14.9.

---

**PRIORITY 3b — FACTUAL QUERY + CORPUS MISS**

| | |
|---|---|
| **Condition** | Instruction contains a factual query keyword (`"when did"`, `"what year"`, `"who founded"`, `"who invented"`, `"who created"`, `"where was"`, `"how many"`, `"what is the"`, `"which company"`, `"who was the first"`, `"what was the first"`) AND `MemoryManager.query_corpus()` returns no result at or above the active embedding model's document cutoff (`resolve_rag_floor()`: hand-validated, else calibrated, else 0.55; per model since 2026-10-20, §16.30). |
| **Action** | Schedule `web_search` via `tools_to_call`. Route to `ConversationalAgent`. |
| **Rationale** | Factual queries about the external world should go to web search when the corpus has no strong hit. Corpus is checked first to avoid unnecessary API calls when the answer is already in the vault. |
| **Notes** | Requires `MemoryManager` to be available. Skipped entirely when no MemoryManager is present. When corpus returns a hit (score at or above the cutoff), Priority 3b returns `None` and evaluation falls through to Priority 4. |

---

**PRIORITY 4 — CORPUS SIGNAL**

| | |
|---|---|
| **Condition** | **Path A:** Instruction contains an explicit wiki/vault trigger keyword (`"check the wiki"`, `"search the wiki"`, `"from the wiki"`, `"in the wiki"`, `"vault"`, etc.). **Path B:** `MemoryManager.query_corpus()` returns a top result at or above the active embedding model's document cutoff (`Planner._rag_floor`, from `resolve_rag_floor()`; was a fixed 0.55 until 2026-10-20, §16.30). Either path is sufficient to match. |
| **Action** | Run RAG retrieval. Set `fetch_rag = True`. Snippets populate slot 4. Path A also sets `fetch_episodic = True`. Path B sets `fetch_episodic = False` (episodic is evaluated independently at P5). |
| **Rationale** | Path A keeps routing deterministic for explicit wiki requests. Path B restores score-based RAG injection for natural-language corpus queries that carry no trigger keyword (e.g. "summarize the Localist Master Project Outline"). Without Path B, ingested documents are unreachable unless the user knows to say "check the wiki". |

---

**PRIORITY 5 — EPISODIC RELEVANCE**

| | |
|---|---|
| **Condition** | Instruction contains a personal reference or episodic relevance keyword. Personal reference keywords (always return `fetch_episodic=True` immediately): `"my name"`, `"do you remember"`, `"who am i"`, `"what do you know about me"`, `"my preference"`, `"my setup"`, `"what did i tell you"`, `"what have i told you"`. General episodic keywords: `"preference"`, `"preferences"`, `"remember"`, `"remembered"`, `"you know about me"`, `"what do you know"`, `"decision"`, `"decisions"`, `"decided"`, `"correction"`, `"corrections"`, `"wrong"`, `"workflow"`, `"workflows"`, `"last time"`, `"previously"`, `"before"`, `"my project"`, `"my environment"`. |
| **Action** | Run episodic retrieval. Set `fetch_episodic = True`. Bullets populate Slot 3. |
| **Rationale** | Deterministic keyword matching is faster and cheaper than a model-based relevance call. Personal reference phrases are unambiguous and bypass keyword evaluation — they always fetch episodic memory. |
| **Session flag:** | Once episodic bullets have been injected this session, `mark_episodic_injected()` is called. **Session flag caching:** Once episodic bullets have been injected this session, the relevance inference call is skipped on subsequent turns — but keyword evaluation still runs. A turn with no episodic keyword returns `None` and falls through to P6. The flag suppresses the inference cost only, not the routing decision. |

---

**PRIORITY 6 — DIRECT ANSWER**

| | |
|---|---|
| **Condition** | None of the above triggered. |
| **Action** | Route to `ConversationalAgent` with Slots 1–3 only (system + working memory + instruction). |
| **Rationale** | General knowledge questions need no retrieval. The model answers from its own weights plus working memory. |

---

*Note: Priority 4a (`_priority4a_identity()`) was removed on 2026-06-26. Identity-style questions now fall through to P4 Path B (corpus scoring, threshold ≥ 0.55) or P6 (direct answer fallback) depending on corpus score. See Open Item 12 (§8.8) for the full removal record.*

---

### 4.3 Priority 5 — Deterministic Episodic Relevance Check + Semantic Gate

Priority 5 fires on either of two independent signals — a deterministic
keyword check, or (2026-07-23) a semantic cosine-similarity gate. Neither
makes an inference call.

> **Updated 2026-10-20.** Signal 1 is now a word-boundary phrase match, and
> `fetch_episodic` no longer drives the chat's "episodic" chip. Both changes are
> described after the caching rule below.

**Signal 1 — keyword check.** Scan the lowercased instruction for
`_EPISODIC_RECALL_RE` (`planner.py`). Returns `fetch_episodic=True` on the
first match. It replaces the original substring-matched `_EPISODIC_KEYWORDS`;
see "Tightened phrase check" below.

**Signal 2 — semantic gate (added 2026-07-23).** Live bug: "Help me prepare
for the upcoming Claude Impact Lab on August 6th." matched no keyword, so
`fetch_episodic` never turned on and a real matching episode in the episodes
bank was never retrieved. `Planner._episodic_semantic_relevance()` embeds the
instruction and scores it by cosine similarity against
`_EPISODIC_RELEVANCE_TEMPLATES` (7 phrases, e.g. "help me prepare for my
upcoming event", "what did we decide about this before" — anchored on an
explicit personal/calendar referent after a first round using bare "help
me"/"remind me" verb phrasing collided with generic requests like "Remind me
how photosynthesis works."); a score `>= _EPISODIC_RELEVANCE_THRESHOLD`
(0.70) also returns `fetch_episodic=True`. Threshold picked empirically
against the live tuned embedding model, not guessed — see
`diagnostics/reports/episodic_relevance_semantic_gate_2026-07-23.md` (8/10
true positives, 19/20 true negatives on a 30-utterance battery; small-N, ship
to observe, revisit if live behavior disagrees, same posture already used for
`explicit_search_action`'s threshold history in §4.2a).

Structurally mirrors §4.2a's `_semantic_search_intent()` pattern (own
precomputed template embeddings, same `_TUNED_EMBEDDING_MODEL`/
`_semantic_gating_disabled` guard) but is kept as an entirely separate
mechanism — own template list, own threshold, own instance state
(`_episodic_template_embeddings`) — rather than folded into
`_SEARCH_INTENT_TEMPLATES`/`_SEMANTIC_GATE_THRESHOLDS`. Those carry P3-
specific negative-filter/tie-break collision handling for search-intent
phrasing that has nothing to do with episodic relevance; reusing that path
risked a P3-specific filter match silently suppressing this unrelated signal.

**Caching rule (`_episodic_injected`):** the comment/docstring describing
this flag previously claimed that once episodic bullets have been injected
this session, "all subsequent turns return `fetch_episodic=True` without
[keyword] evaluation." That was stale — corrected 2026-07-23. The flag has
never done that since Priority 5 moved off inference to the deterministic
keyword check; it's now vestigial except as a log-suppression signal. Every
turn always evaluates both signals above.

**Tightened phrase check (2026-10-20).**

- **Why.** The original `_EPISODIC_KEYWORDS` matched substrings and included
  generic words — "before", "wrong", "decided", "previously", "what do you know",
  "preference", "workflow", "correction". It fired on requests needing no
  memory ("what's wrong with this regex", "what happened before the french
  revolution"): 4 of the user's 32 real typed requests and 4 of 14 held-out
  negatives (`diagnostics/reports/memory_check_assessment_2026-10-20.md`).
- **What replaced it.** `_EPISODIC_RECALL_RE` matches, on word boundaries:
  - `_EPISODIC_RECALL_PHRASES`, phrases that refer to what the user told the
    assistant or to the user's own context ("do you remember", "what did i tell
    you", "we decided", "my setup", …);
  - "my" followed by up to two words and a context noun
    (`_EPISODIC_CONTEXT_NOUNS`: "my formatting preferences", "my dev setup").
- **Results.** It catches the same held-out positives with 0 false alarms on
  the 44-phrase battery's negatives and on the 32 real requests.
- **The semantic gate (Signal 2) is unchanged.** Revised templates and a keyword-coverage gate were measured
  and both raised real false alarms. Its false alarms on `embeddinggemma-2`
  (7 of 32 real requests at its calibrated 0.74) remain.

**What `fetch_episodic` controls now.** Since §4.3a, recall runs on every
conversational turn whatever Priority 5 decides, so `fetch_episodic` only
routes: it makes the turn P5 rather than P6, which pre-empts the optional P6
tool-fallback classifier (§15), and it is reported in metadata.

- **The chat's "◎ episodic" chip** now follows `RoutingPlan.episodic_recalled`,
  set by `ControllerAgent` after Step 5. It counts the relevance-selected
  episodes (semantic hits and graph neighbours, not recency priming) that
  reached the prompt.
- **Why the chip moved.** Replaying the user's 55 stored turns found the old
  `fetch_episodic` chip shown once with no relevant memory recalled, and
  silent on 34 turns where memory was injected.
- **Older replies.** Replies stored before the field existed keep their original
  chip.

**Why inference was removed:** Gemma 4B (`gemma-4-e4b-it-4bit`) requires
`max_tokens ≥ 300` to produce reliable output on binary classification
prompts. Below this threshold the model consistently returns a bare newline.
A 300-token budget for a yes/no routing decision is incompatible with the
**Sparse** and **Predictable** constraints in §1. The semantic gate keeps
this constraint: it's a local cosine-similarity comparison against
precomputed embeddings, not a model call, so it costs nothing beyond one
embedding call per turn — the same cost every P3 semantic-gated turn already
pays.

### 4.3a Episodic Injection Rule — Recall Decoupled from `fetch_episodic` (2026-07-24)

**Named rule, per §0's Auditable constraint.** Formalizes what
`controller_agent.py`'s Step 5 does after routing, independent of which
Planner priority matched. Scoped and built from a live request to name this
as an explicit, auditable rule rather than leaving it as unlabeled
controller-side plumbing.

**Trigger.** Step 5 (episodic retrieval) now runs on **every** turn where
`plan.agent == "conversational_agent"` and `plan.graph_query is None` —
i.e., every conversational turn except a P3c graph-query turn (§5b's
mutual-exclusivity guarantee is preserved explicitly, not incidentally: P3c
also routes to `conversational_agent`, so the agent check alone would not
have been sufficient). This is unconditional with respect to
`plan.fetch_episodic` — the P4/P5/P6 outcome that used to gate whether this
step ran at all.

**Rationale — decoupling "should we look" from "should we show."** Before
this rule, episodic retrieval only ran when Priority 5's keyword or semantic
gate (§4.3) fired. A true P6 fallback turn — no episodic keyword, no
semantic-gate match — got no episodic attempt whatsoever, even when a
strongly relevant episode existed in the store. §4.3's semantic gate
narrowed this gap by adding a smarter "should we look" signal, but a
gate remains a gate: some real matches will always fall under any threshold.
This rule removes that gate's execution-gating role entirely. Recall now
always runs (cheap — one embedding call, the same cost class §4.3 already
accepted for gated turns); `plan.fetch_episodic` stays computed by the
Planner and reported in `ResponseMetadata` for audit/UX purposes (e.g. the
"personal reference keyword always fetches" signal), but no longer decides
whether Step 5 executes. All quality control shifts to the existing,
unchanged confidence>=0.7 / max-5-bullet / type-priority formatting contract
(`format_episodic_summary()`, §2.7) — the "should we show" decision.

**The four recall modes, run in sequence inside Step 5:**

1. **Mode 2 — recency** (`by_recency()`, cached per `project_context`, §2.6).
2. **Mode 3 — semantic similarity** (`by_similarity(task.instruction, top_n=5, min_score=0.45)`, §2.6), merged into the Mode 2 result set by id.
3. **Mode 4 — graph-neighbor expansion** (new, §2.6): takes the single top-scoring Mode 3 candidate, walks its episode graph node's resolved outgoing edge(s) to a wiki concept, then pulls that concept's episode-sourced backlinks in as further candidates via the new `EpisodicMemoryReader.get_by_ids()`. Silent, best-effort degrade on failure.
4. **Injection formatting** (unchanged): `format_episodic_summary()` filters the merged candidate set to `confidence >= 0.7`, orders by type priority, caps at 5 bullets / ~150 tokens (Slot 3a).

**Explicitly out of scope.** Retraction is untouched — it remains the
separate Priority 2 → `EpisodicMemoryReader.best_match(min_score=0.55)`
mechanism (§2.5), not triggered by or related to this rule. The injection
confidence floor stays 0.7, not lowered.

### 4.4 RoutingPlan Structure

```python
@dataclass
class RoutingPlan:
    agent:             str            # "wiki_agent" | "conversational_agent"
    fetch_episodic:    bool           # True → retrieve from episodes table
    fetch_rag:         bool           # True → query_corpus() before responding
    tools_to_call:     list[str]      # tool names in dispatch order; [] if none
    write_episode:     bool           # True → EpisodicMemoryWriter runs first
    episode_type:      str | None     # type hint for extraction; None if not write
    compound:          bool           # True → multiple signal types detected
    priority:          int            # 1–6; which priority rule matched (default 6)
    file_op_deferred:  bool           # True → file_op content must be generated
                                       # first; see §4.4b. Default False.
    file_op_path:      str | None     # deferred file_op destination; None unless
                                       # file_op_deferred
    file_op_action:    str | None     # "write" | "append"; None unless
                                       # file_op_deferred
    list_files_kinds:  list[str]      # "wiki" / "raw" / "generated" for a
                                       # list_files plan (P2b or /files); [] =
                                       # all three. Passed to the dispatcher as
                                       # context["list_files_kinds"] (2026-12-08)
    setup_help:        bool           # "/help": answered from the setup guide,
                                       # no model call (§26.5, 2026-12-09)
    rag_doc_types:     tuple[str, ...] # limit retrieval to these doc types;
                                       # () = all. P0b sets ("app_docs",
                                       # "setup_guide") (§26.4, 2026-12-09)
    calendar_action:   str | None     # "save" | "list": answered by
                                       # ControllerAgent._calendar_result(),
                                       # no agent (§27.5, 2026-12-23)
    calendar_range:    str | None     # list range word: "today", "week",
                                       # "month", … (calendar_chat._range_word)
```

**Execution contract for `ControllerAgent.handle_task()`:**

1. Receive `RoutingPlan` from Planner.
2. If `write_episode`: run `EpisodicMemoryWriter`, wait for completion.
3. If `tools_to_call`: dispatch tools in listed order, collect results.
4. If `fetch_rag`: run `MemoryManager.query_corpus()`, collect snippets for Slot 4.
   RAG results are filtered by the active model's document cutoff
   (`ControllerAgent._rag_floor`, same value as the Planner's; cosine-scored
   documents only), and `persona.md` and the user profile are excluded.
   Maximum 3 sources.
5. If `fetch_episodic`: run episodic retrieval, collect bullets for Slot 3.
6. Call `PromptBuilder.build()` with all collected content; persona is loaded
   from `_load_persona()` (cached) and passed as `persona=` for Slot 1b.
7. Call `RoutingPlan.agent` with the assembled prompt.

The Planner never calls agents, never calls tools, and never touches the
database. It is pure decision logic.

### 4.4a ControllerResult — API Response Schema

`ControllerAgent.handle_task()` returns a `ControllerResult` dict that is
serialised directly to the HTTP response by `main.py`.

```python
{
    "task_id":  str,
    "status":   "complete" | "failed",
    "answer":   str,
    "sources":  list[SourceItem],   # see below
    "metadata": ResponseMetadata,   # see below
    "error":    str | None,
}
```

**`SourceItem`** — typed source reference:
```python
{
    "path": str,              # absolute path on disk
    "type": "wiki" | "raw",  # classified by path prefix
    "name": str,              # human-readable title derived from filename
}
```

**`ResponseMetadata`** — routing provenance:
```python
{
    "agent":          str,         # agent that produced the answer
    "priority":       int,         # 1–6; which Planner rule matched
    "fetch_rag":      bool,        # True if RAG retrieval ran
    "fetch_episodic": bool,        # True if episodic memory was injected
    "tools_fired":    list[str],   # tool names that executed this turn
    "grounded":       bool,        # True if any corpus context was injected
    "file_op_deferred": bool,      # True if a deferred file_op ran this turn
                                    # (§4.4b) — tools_fired stays [] for it,
                                    # since file_op never entered tools_to_call
    "chart":          ChartArtifact | omitted,  # §14.8 — present only on a
                                    # successful chart dispatch; the key is
                                    # omitted entirely (never null) otherwise
}
```

**`ChartArtifact`** (§14.8) — present only when this turn's tool dispatch produced a chart:
```python
{
    "png_path":     str,    # relative path under generated_files/charts/
    "chart_config": {
        "chart_type": "bar" | "line" | "pie",
        "title":      str,
        "labels":     list[str],
        "datasets":   list[{"label": str, "data": list[float]}],
    },
}
```

This metadata is emitted in the SSE stream as the `"done"` event payload
and consumed by Localist UI's provenance bar (see §7.3).

### 4.4b Deferred file_op — Content-Present vs. Generation-Required (2026-07-07)

**New capability, not a bug fix.** Builds directly on §14.7 Open Item 1
(silent empty-file write, RESOLVED) and Open Item 3 (`[TOOL FAILED]` slot,
RESOLVED) — both of those fixes made a content-less `file_op` fail loudly
instead of silently; this feature is what stops the failure from happening
in the first place for the single largest class of instruction that caused
it: "write a haiku about the sea and save it as haiku.md," where the content
doesn't exist anywhere in the instruction for `_derive_file_op_content()`
(§4.6/§14.3) to extract, because the model has to compose it first.

**Design.** `Planner._priority3_tool()` (`planner.py`) now imports
`_derive_file_op_action/_path/_content()` and `_FILE_OP_PATH_PATTERNS`
directly from `mcp_tool_dispatcher.py` rather than re-implementing them, so
the planning-time content-present check can never drift from what dispatch
time actually derives. Once a `file_op` match is found (literal
`_FILE_OP_KEYWORDS` hit, or a destination phrase like `"save it as X.ext"`
via `_FILE_OP_PATH_PATTERNS`), a `write`/`append` action additionally checks
whether content is already derivable from the instruction (fenced block,
quoted span, or `"with the content"`/`"containing"`/`"that says"` phrasing):

- **Content present** → unchanged old behavior: `"file_op"` is added to
  `tools_to_call`, dispatched pre-generation exactly as before.
- **Content generation-required** → `"file_op"` is deliberately *not* added
  to `tools_to_call` (there is nothing to dispatch yet). Instead
  `RoutingPlan.file_op_deferred = True`, with `file_op_path`/`file_op_action`
  pre-resolved via the same derivation functions, so a later controller step
  can dispatch once the answer exists. A bare `read` action never needs
  content and always takes the immediate-dispatch path regardless.

**Controller-side dispatch (`controller_agent.py`, `_execute_plan` Step
7b).** Runs after the agent's answer has been generated, before the
early-completion signal fires (the SSE `'done'` event). `_extract_file_op_content()`
strips model meta-commentary framing the answer before it's saved:
an optional leading title-style label line (`"Haiku about the sea:\n\n"`)
and an optional trailing parenthetical aside (`"(Saved to haiku.md)"`),
each strip guarded so it can never zero out real content if the pattern
false-positives. The extracted content is dispatched through the same
`MCPToolDispatcher` path the content-present case already used (§4.6),
and a deterministic, code-generated result line — never model-narrated, so
it can't be fabricated — is appended to the answer: `*(Saved to {filename})*`
on success (filename read from `write_file`'s own `"OK: wrote N characters
to {name}"` response text, so a version-collision rename like `haiku_2.md`
is reported correctly) or `*(Could not save — {reason})*` on failure.

**Content-extraction bug caught live during verification, fixed same
session.** The first live test (task `a44232b3-9f87-422e-b689-d24c01c8e9c9`,
13:50:51, "write a haiku about the sea and save it as haiku.md") wrote the
model's *entire* answer — including its own trailing aside — verbatim to
disk: `write_file` received `content='Blue expanse so wide,\nWaves crash on
the sandy shore,\nSalt wind fills the air.\n\n*(This haiku has been
generated and is ready to be saved as \`haiku.md\`.)*'` (153 characters).
Root cause: the model wrapped its whole aside in markdown italics with a
backticked filename — `*(...)*` — and the trailing-parenthetical regex only
matched a bare `(...)`, not one wrapped in `*...*`. Fixed by making the
regex's surrounding `\*` optional. Re-run immediately after the fix
(`controller_agent.py` reload at 13:52:12; task `b176493e-5d22-4882-876b-79541d20be67`,
13:52:48, same instruction) wrote a clean 78-character haiku with no
meta-commentary. New test `test_markdown_italicized_trailing_aside_is_stripped`
in `TestExtractFileOpContent` (`test_controller.py`) locks this in.

**Three further live repros, same session, after the italics fix:**

- **Version-cap failure** (task `7f4efc0f-23f5-43eb-a61c-1c0dd56eb500`,
  13:54:58, same haiku.md instruction repeated past `write_file`'s
  10-version collision cap — see §14.4/§4.6) — `write_file` returned
  `"ERROR: version cap reached — 10 versions of 'haiku.md' already exist"`;
  `_execute_plan: deferred file_op dispatched — action=write path=haiku.md
  success=False.` The model's clean (non-fabricated) haiku content was
  generated correctly; only the save failed, and failed loudly.
- **Content-present regression check** (task `bf84eac2-5a83-4dea-8001-b5400409cfe4`,
  13:55:49, "create a file called regression_check.md with the content
  hello world from water") — confirmed the content-present path still
  dispatches immediately, not deferred: `Planner: Priority 3 — file_op
  signal detected (kw='create a file' dest_match=None action='write'
  content_present=True)`, `tools=['file_op']` in the plan, 28 characters
  written in the same turn.
- **Clean success, no regression** (task `a411f1aa-1d09-46c1-99bf-3b7fff6e21d5`,
  14:05:07, "Write a haiku about autumn and save it as autumn.md") — 86
  characters written with no meta-commentary; this file is still on disk at
  `backend/generated_files/autumn.md` as of this writing. Two further clean
  repros followed the same session (`moon.md`, 14:11:45; `ocean.md`,
  14:46:44), the latter also used for §7.3's provenance-badge verification.

**Test suite:** 3 new `Planner` tests
(`test_p3_file_op_content_present_quoted_dispatches_immediately`,
`test_p3_file_op_content_present_fenced_dispatches_immediately`,
`test_p3_file_op_generation_required_is_deferred`, all in
`test_planner.py`) plus 15 new `controller_agent.py` tests across
`TestExtractFileOpContent` (8), `TestFileOpConfirmationLine` (4), and
`TestDeferredFileOpDispatch` (3, in `test_controller.py`) — 595
tests total, 593 passed / 2 failed, same 2 pre-existing network-dependent
failures tracked in §14.6, unchanged before and after.

**Blocker hit mid-session, resolved same session.** `test_file_op_guard_defers_to_p3`
(`test_planner.py`, part of §21's 2026-07-06 keyword prune — see
`sessions-log.md`) still asserted against `"save the results"`, a phrase
that only worked as a `file_op` trigger back when `"save"` was in
`_FILE_OP_KEYWORDS`; that keyword was already pruned in this same
uncommitted working tree, so the test was exercising dead wording rather
than the P3c-deferral behavior it was meant to cover. Rewritten to
`"create a file with the results"` and re-asserted against the new
`file_op_deferred`/`tools_to_call` split rather than the old single
`"file_op" in tools_to_call` check — the graph-query result ("the
results") is exactly the generation-required case this feature exists for.

**Known coverage gap, left for backlog, not fixed this session.** No test
(and no live repro) exercises an `append`-shaped generation-required
instruction — e.g. "write a haiku and append it to notes.md" — end to end.
`_derive_file_op_action()`'s `append` keyword group (`"append"`, `"add to
the file"`, `"add this to"`) is exercised by existing dispatch-time tests,
and the deferred-split logic itself is action-agnostic (it only branches on
whether `action in ("write", "append")` needs content), so this is assessed
as low-risk, not a known-broken path — but it has not been live-verified,
unlike the `write` case above.

### 4.5 Compound Instruction Handling

A compound instruction triggers two or more priority conditions simultaneously.

**Tool + Ingest compound**
Example: *"Search for the latest oMLX release notes and update the wiki."*

Triggers: Priority 1 (ingest) and Priority 3 (tool).

Resolution: Tool call executes first. Result is passed as `raw_path`
context to `WikiAgent`. The `RoutingPlan` sets
`tools_to_call = ["web_search"]`, `agent = "wiki_agent"`,
`compound = True`.

**Episodic + RAG compound**
Example: *"What did we decide about the vault resolver?"*

Triggers: Potentially Priority 4 (explicit wiki query) and Priority 5
(episodic, if stored as a decision).

Resolution: Both `fetch_rag=True` and `fetch_episodic=True` are set on
the same `RoutingPlan`. Both retrievals run before the agent call.

### 4.6 Tool Dispatcher

> **Superseded (Phases 1–4, 2026-07-03).** `ToolDispatcher` (`tool_dispatcher.py`)
> was the original in-process implementation described below through 2026-06-28.
> It has been fully migrated to `MCPToolDispatcher` calling out to the
> `localist-mcp` service over MCP, and the legacy class was deleted in Phase 4
> once nothing referenced it. See §14 for the current architecture — this
> section is kept as the historical record of the pre-MCP design.

`MCPToolDispatcher` (`mcp_tool_dispatcher.py`) executes tool calls specified
in a `RoutingPlan` and returns `ToolResult` objects for injection into
Slot 5. All three registered tools are served by the `localist-mcp` MCP
server (port 8003) — see §14 for the full tool contracts, transport, and
error-shape details; the table below is kept at the same level of detail
the original `ToolDispatcher` table had, pointed at the real
implementation.

**Registered tools:**

| Tool name | Trigger | Implementation |
|---|---|---|
| `web_search` | P3 web keywords or P3b factual + corpus miss | MCP tool `web_search` on `localist-mcp` — LangSearch API (`https://api.langsearch.com/v1/web-search`), ported verbatim from the original implementation. Returns top 3 results as formatted bullets. Missing `LANGSEARCH_API_KEY` now raises a clean error (`success=False`) — the old inference-stub hallucination fallback was removed in Phase 3 (see §4.6.1). Max 3 queries per dispatch call. |
| `file_op` | P3 file keywords (`"read the file"`, `"write"`, `"open the file"`, `"save"`, `"create a file"`) | MCP tools `read_file`/`write_file`/`append_file` on `localist-mcp`. Paths resolved relative to a sandbox root and validated — no path traversal outside it permitted. Max 4000 chars on read. |
| `url_fetch` | P3 URL fetch keywords or any `https?://` URL in instruction | MCP tool `fetch_url` on `localist-mcp` — readability extraction ported in-process from the retired standalone Fetcher microservice (§5). Returns title, source URL, word count, and full extracted text. PromptBuilder enforces Slot 5 ceiling. |

**LangSearch integration (unchanged request/response contract, now async):**
- Endpoint: `POST https://api.langsearch.com/v1/web-search`
- Auth: `Authorization: Bearer {LANGSEARCH_API_KEY}` (from `backend/.env`, loaded by `localist-mcp`'s own `load_dotenv()` call — a separate process from the main backend, so it does not inherit the backend's dotenv load)
- Request: `{"query": q, "summary": true, "count": 3, "freshness": "noLimit"}`
- Result format: `• {name}\n  {body[:300]}\n  [{displayUrl}]` per result
- Call made via `httpx.AsyncClient`, not the legacy synchronous `requests` call

#### 4.6.1 Corpus fallback on `web_search` failure (added 2026-06-28)

**Design constraint.** `Planner.route()` commits to one priority branch per turn before any tool executes. It has no way to know in advance whether `web_search` will fail, so a routing-layer fix is not possible — the fallback lives in `_execute_plan()`, after tool dispatch and before final answer generation.

**`ToolResult.success` field.** `ToolResult` in `prompt_builder.py` gained a `success: bool = True` field, defaulting `True`. All pre-existing construction sites in `tool_dispatcher.py` required zero changes. The two `web_search` exception-handling branches — the LangSearch API exception path and the inference-stub exception path — now set `success=False` alongside the existing `result = f"ERROR: ..."` string. The string is retained for logging and Slot 5 display; the boolean is the structured signal `_execute_plan()` checks.

**Step 3b in `_execute_plan()`.** Inserted between Step 3 (tool dispatch) and Step 4 (RAG fetch). If any dispatched result has `tool_name == "web_search"` and `success == False`, `_execute_plan()` calls `self._memory_manager.query_corpus()` directly using the original instruction (`max_results=3`, `use_embeddings=True`). Results with `relevance_score ≥ 0.55` that do not match `lora-persona.md` are wrapped as `RagSource` objects and injected into `rag_sources` — the same list that Step 4 populates for normal P4 routes, and that PromptBuilder reads as Slot 4 RAG context. The 0.55 threshold and persona-exclusion guard are identical to those applied in Step 4; corpus fallback is intentionally a like-for-like substitute for normal RAG grounding. If no results clear the threshold, `rag_sources` stays empty and the pipeline falls through unchanged to its existing honest "I don't have live results" framing. Scoped to `web_search` failures only — `file_op` and `url_fetch` failures are explicitly out of scope for this mechanism. (The `research` tool's bounded search loop also feeds this same check via its own synthetic `tool_name="research"` failure result on exhaustion, without changing the check itself — see §18.)

**Verification status (superseded — see update below).** 436/436 tests passed before and after this change (confirmed by Claude Code). Live verification is partial: a LangSearch outage occurred once on the same day *before* this fix shipped (confirmed during fabrication-correction-fix testing) and once *after* it shipped, but the second occurrence was a LangSearch SUCCESS (3 real results returned), not a failure — the new fallback code path has **not yet been exercised under real failure conditions**. This is an open verification gap; the fix is not confirmed-working under live outage conditions.

#### 4.6.1 Update — Corpus Fallback Live-Verified Under Real Failure (2026-07-03)

**The verification gap above is closed.** Phase 3 (web_search migration to
`localist-mcp`, 2026-07-03) live-verified Step 3b end-to-end under a real
failure condition: with `LANGSEARCH_API_KEY` forced empty, a `web_search`
instruction produced `success=False`, `_execute_plan()`'s log confirmed
`"web_search failed — corpus fallback found 3 relevant source(s)"`, and
the assembled prompt's `[CONTEXT]` slot contained real indexed wiki
content (`how-localist-works.md`) that visibly grounded the model's
answer. Zero `runtime.infer()` calls occurred on this path, confirmed by
log inspection between the tool failure and final prompt assembly.

**Locked behavior change, not a preservation.** Prior to Phase 3, a missing
`LANGSEARCH_API_KEY` triggered a fallback that called `runtime.infer()` to
generate plausible-sounding bullet points and returned them as
`success=True` — model-hallucinated content indistinguishable from a real
search result to every downstream consumer, including this very corpus
fallback (a hallucinated "success" would never have triggered Step 3b at
all). That fallback was removed entirely in Phase 3: a missing API key now
always produces a clean `success=False` `ToolResult`
(`"ERROR: LANGSEARCH_API_KEY not configured"`), with no inference call
anywhere on that path. This is what makes Step 3b reliably reachable under
the exact condition it was designed for.

Open Item 5 in §10.4 (SUCCESS with irrelevant results) is a distinct,
still-open failure mode — see that section; it is not addressed by this
update.

#### 4.6.1 Update — `news_search` Extends the Fallback Check (2026-07-22)

The new `news_search` tool (§14.9) reuses this exact Step 3b mechanism —
NewsAPI is a tier ahead of `web_search`, not a parallel fallback path — but
its Brave-fallback `ToolResult` is retagged `tool_name="news_search:
brave_fallback"` for provenance (so a transcript makes it visible when
NewsAPI's key/quota needs attention, rather than looking identical to a
plain `web_search` call). That rename would have silently escaped Step 3b's
exact `tool_name == "web_search"` check — the identical gap the `research`
tool already hit and fixed with its own `or r.tool_name == "research"`
clause (documented above). Fixed the same way: the check gained a third
clause, `or (r.tool_name.startswith("news_search") and not r.success)`,
catching both the tier-1 `"news_search"` miss entry and, on a double miss,
the retagged tier-2 entry too. Live-verified against real NewsAPI/Brave
traffic (not just mocks): a genuine NewsAPI query returned real dated
articles; a forced nonsense-query miss correctly fell through to a real,
successful Brave result tagged `news_search:brave_fallback`; a dedicated
test (`test_news_search_double_miss_triggers_corpus_fallback` in
`test_mcp_integration.py`) proves a full double-miss still reaches
Step 3b's corpus grounding using real embeddings, not a mocked score.

#### 4.6.2 Empty-completion guard + forced-tool retry (added 2026-07-17)

*Generalised 2026-11-11 to junk, stub and too-short replies (non-answers),
and renamed `_dispatch_conversational_with_answer_guard()`. See the
2026-11-11 update at the end of this section.*

**Bug.** Confirmed live: for a query the Planner's P3 gate doesn't
recognize as needing a tool (see §4.2's 2026-07-17 update above), Ollama
can return a well-formed but zero-content stream — `"done": true` with no
content in between, a valid stream by `OllamaRuntimeClient`'s own
correctness check, not an exception. Nothing downstream validated
`answer` for emptiness before returning `TaskStatus.COMPLETE`, so an empty
string could reach the user as the final response.

**Two-layer fix, deliberately asymmetric across the two places
`ConversationalAgent.run()` can be reached from:**

1. **`ControllerAgent._dispatch_conversational_with_empty_guard()`** (renamed
   `_dispatch_conversational_with_answer_guard()` 2026-11-11) — the
   real fix, and the only one with retry capability, because tool dispatch
   (`MCPToolDispatcher`) and prompt assembly (`PromptBuilder.build()`) both
   live in `ControllerAgent`, not `ConversationalAgent`. Used for
   `_execute_plan()`'s Step 7 dispatch whenever
   `effective_agent_name == "conversational_agent"`, replacing the generic
   `self._dispatch()` call for that case only (other agents, e.g.
   `wiki_agent`, are unaffected). When the first `agent.run()` result is
   `COMPLETE` with an empty/whitespace-only `answer`: retries exactly once
   (`_EMPTY_RESPONSE_RETRY_LIMIT = 1` — its own constant, deliberately not
   a reuse of `mcp_tool_dispatcher._MAX_RESEARCH_ITERATIONS`, which bounds
   the unrelated multi-turn `research` loop scoped to a tool that's
   already fired) with `web_search` forced into `tools_to_call` if not
   already present, a fresh `MCPToolDispatcher.dispatch()` call, and the
   prompt rebuilt via `PromptBuilder.build()` with the new tool results —
   not a bare re-run of the identical ungrounded prompt, which would risk
   reproducing the same empty output for no reason. If the retry is also
   empty (or the retry's tool dispatch raises), the result is replaced
   with `conversational_agent._EMPTY_RESPONSE_FALLBACK`, forcing
   `grounded=False, sources=[]` — same substitution shape as the existing
   fabricated-tool-call guard (§8.8 Open Item 11), but a distinct string:
   `_SEARCH_UNAVAILABLE_FALLBACK` promises training-knowledge content to
   follow ("here's what I know from training"), which would be a
   non-sequitur for a genuinely empty completion with nothing to follow it.

   **Why this bypasses `self._dispatch()` entirely, not just wraps it.**
   `MemoryManager.add_agent_result()` serializes `result.output` into
   SQLite synchronously, at call time — mutating `result.output` after the
   fact does not retroactively fix what's already persisted. Going through
   `self._dispatch()` for the first attempt would have already written the
   empty answer into working memory before any retry could run. The
   guard's `_run()` helper mirrors `self._dispatch()`'s per-subtask
   behavior (agent lookup, `agent.run()`, exception → `FAILED` conversion,
   `"Dispatching subtask..."` log line) but defers
   `memory.add_agent_result()` until the final outcome — original,
   retried, or fallback-substituted — is decided, and writes it exactly
   once. Verified directly:
   `TestEmptyCompletionGuard::test_memory_receives_exactly_one_entry_not_two`
   in `test_controller.py`.

2. **`ConversationalAgent.run()`'s legacy (non-prebuilt) RAG path only** —
   a narrower, non-retrying floor: `if not answer.strip():` substitutes
   `_EMPTY_RESPONSE_FALLBACK` immediately, same shape as the
   fabricated-tool-call guard it sits next to. This path has no
   tool-dispatch capability of its own and nothing wraps it with a retry
   (it's reached directly, without going through
   `ControllerAgent._execute_plan()`, whenever `context["_prebuilt_prompt"]`
   is absent — the "rare non-prebuilt path" per §11), so a single
   substitution is the best available guarantee for it.

   **Deliberately not added to the prebuilt-prompt path.**
   `context["_prebuilt_prompt"]` is set by exactly one caller —
   `ControllerAgent._execute_plan()` — which is the layer that now owns
   retry-then-fallback for that path (see 1. above). Adding a second,
   silently-substituting guard directly in `ConversationalAgent.run()`'s
   prebuilt-prompt branch would substitute the fallback text *before* the
   controller ever saw the true empty signal it needs to decide whether to
   retry — masking the condition the retry logic depends on, not
   protecting against it. This asymmetry is intentional, not an oversight;
   see the module docstring in `test_conversational_agent.py`
   and `TestPrebuiltPathNotGuardedHere` in that file for the explicit
   regression guard on this behavior.

**No change to `ollama_runtime_client.py`.** It correctly reports what
Ollama returned — raising on a genuinely broken stream (mid-stream error,
or closing without `"done": true`) and passing through a validly-terminated
zero-content stream as an empty string. The gap was entirely in the layers
above not validating the result before completing the task.

*Update 2026-07-30 — recurrence with real tool grounding present; the
stated trigger condition doesn't fully explain it. OPEN, not yet
investigated.* Live-observed again while verifying the Hacker News Live
Feed/MCP-tool work (§7.21, §14.13): a turn routed to `tools_to_call =
["hacker_news_search"]` only built a well-formed 1276-char prebuilt prompt
carrying real, on-topic tool grounding (title, points, comment count, and
— after that same day's comment-fetch fix — real top-comment text), and
`infer_stream()` still returned `0` chars (`ollama_runtime_client: infer()
← 0 chars received.`, ~1s round trip, no timeout, no exception — a
validly-terminated empty stream, same shape this section already
describes). `ControllerAgent._execute_plan()`'s retry-then-fallback (1.
above) caught it and succeeded on the next attempt (`web_search` forced
in, 1000 chars back) — the guard performed exactly as designed; nothing
user-visible broke.

This is the same *mechanism* as the original 2026-07-17 bug, but not
obviously the same *trigger*: the original finding above attributes the
zero-content stream to "the model has no tool grounding for a query it
structurally can't answer from training alone" — this occurrence had real,
populated tool grounding already in the prompt, which the model would only
need to summarize, not answer from bare training knowledge. Worth logging
as a discrepancy from the documented rationale rather than silently folding
into it — the true trigger condition may be broader than "no grounding,"
or there may be a second, distinct cause producing an identical symptom.

**Not yet investigated:** no diagnostic run, no reproduction rate
established, no correlation tested against prompt length/shape, tool
identity, temperature (`0.30` here, same as the 2026-07-17 baseline),
model, or backend (`OllamaRuntimeClient` specifically — unconfirmed
whether `OMLXRuntimeClient` shares this behavior at
all). The existing retry/fallback machinery already absorbs every known
occurrence transparently, so there is no user-visible failure today; this
item exists to scope *whether the zero-content completion itself* is
worth root-causing (cost: one extra full inference round-trip + prompt
rebuild per occurrence, paid silently) or whether the current fallback is
a sufficient permanent mitigation on its own.

**Suggested future scope:** (1) passive instrumentation — log the full
prompt/params on every zero-content completion (not just the current
generic warning), so a real occurrence can be diagnosed from captured
state rather than reconstructed after the fact, same discipline §8.8 Open
Item 11 wishes it had had; (2) once several real occurrences are logged, a
diagnostic sweep varying temperature/prompt length/tool identity/backend
to establish an actual reproduction rate and any correlating factor,
rather than a single anecdotal data point per incident; (3) decide
whether a fix (if warranted at all) belongs in `OllamaRuntimeClient`
(backend-specific) or stays entirely at the `ControllerAgent` retry layer
(backend-agnostic, today's approach, and arguably sufficient on its own
regardless of root cause).

*Update 2026-08-04 — item (1) done.* `_iter_ndjson_chunks()` in
`ollama_runtime_client.py` previously read only `content` and `done` off
the terminal NDJSON line and discarded everything else; it now accepts an
optional `meta` out-param and, on the `"done": true` line, writes
`done_reason`, `eval_count`, `prompt_eval_count`, and `total_duration`
into it (each `None` if Ollama omitted it — observed on at least the
Ollama Cloud proxy path). `infer_stream()` passes this through and, when
zero characters were yielded across the whole stream, escalates from the
old bare debug-level `"infer() ← 0 chars received."` to a `logger.warning`
carrying that metadata plus `model`, `max_tokens`, `temperature`,
`prompt_chars`, `label`, and the full prompt text. `eval_count` is the
load-bearing field to watch on the next occurrence: `0` means Ollama
never generated a token at all (a request/prompt-shape problem upstream
of generation), a nonzero value with empty `content` would mean tokens
were generated but never surfaced as message content (a
response-parsing/transport problem) — the two point to entirely different
root causes and today's log line couldn't distinguish them. Purely
additive: no behavior change, `ControllerAgent`'s retry-then-fallback
guard (§4.6.2 above) still owns recovery. Covered by
`TestDoneMeta`/`TestZeroContentWarning` in
`tests/runtime/test_ollama_client.py`; full suite green (1498 passed) at
implementation time. Item (3) remains not started.

*Update 2026-08-05 — `think:false` decision re-tested live for an unrelated job, reconfirmed.*
A pilot for a proposed "scratchpad" feature (`ConversationalAgent` reasoning to an ephemeral doc
before answering) considered re-enabling `thinking` on `gemma4:e4b-mlx` and ran a live A/B
(`diagnostics/diag_ollama_thinking_fabrication_repro.py`, N=20 per condition, same
`temp=0.30`/`max_tokens=1024` as production) to check its effect on a different failure mode —
`_is_fabricated_toolcall()` fabrication rate (§8.8 Open Item 11), not the zero-content bug this
section is about. The fabrication result was inconclusive (0/20 in both arms — too rare to detect
at this N; full detail logged at Open Item 11), but the run reconfirmed this section's `think:false`
decision from a cost angle: under `think:true`, mean wall time rose ~3.4x (10.25s → 35.29s) and
20%/5% of trials hit the exact budget-exhaustion/zero-content shapes Finding A above describes,
live, on the same model. No code change resulted; `think:false` remains the default.

*Update 2026-08-04 — item (2) done: live reproduction sweep run, two
distinct findings, one repro count each.* `diagnostics/
diag_ollama_zero_content_repro.py` built real `(system_prompt,
user_prompt)` pairs via the actual `PromptBuilder.build()` (not
hand-rolled strings) and sent 68 trials directly to the live Ollama
endpoint, crossing 4 prompt shapes (bare ungrounded, `hacker_news_search`-
grounded, `web_search`-grounded, long ungrounded) × 2 models
(`gemma4:31b-cloud` — the actual production model per
`LOCALIST_CHAT_MODEL` — and `gemma4:e4b-mlx`, the only other chat model
present in this machine's Ollama) × temperature (0.30 baseline, plus 0.0/
0.70 secondary sweep on the two most relevant shapes, cloud-only). Raw
results: `diagnostics/ollama_zero_content_repro_results.csv` (one row per
trial); full run log:
`diagnostics/ollama_zero_content_repro_run.log`.

**Finding A — a new, 100%-reproducible, previously-unknown bug on
`gemma4:e4b-mlx`, mechanistically distinct from the original mystery.
FIXED 2026-08-04.** Every trial against this model (24/24, all four
shapes, temp=0.30) came back `content_chars=0`, `done_reason="length"`,
`eval_count=200` (exactly `num_predict`). Root cause was not a mystery
for this one: this Ollama model streams a separate `"thinking"` field on
each NDJSON line (chain-of-thought), confirmed directly against the raw
stream — e.g. `{"message": {"content": "", "thinking": "Thinking"},
"done": false}` — which `_iter_ndjson_chunks()` never read; it only ever
inspected `message.content`. At `num_predict=200` the model's entire
visible token budget was consumed by hidden reasoning tokens before it
ever emitted real content, so the stream terminated validly (`done:
true`) with zero `content` — the identical externally-observable symptom
this section already describes, produced by a completely different and
fully understood mechanism. Not the production model, but a live risk:
§16.5's live runtime-backend switch (`POST /settings/runtime-backend`)
could point at this model at any time with no restart, and it would have
failed every single completion, not rarely.

**Fix (deliberately scoped to just closing the bug — see decision
below):** `OllamaRuntimeClient.infer_stream()` (and, by delegation,
`infer()`) now sends `"think": false` in every request payload. Confirmed
live: this suppresses the `thinking` field entirely — the same shape that
100%-reproduced above now returns real content immediately (verified
directly through the real `OllamaRuntimeClient`, not just raw
`requests`). Confirmed harmless (HTTP 200, no-op) against
`gemma4:31b-cloud`, which never emitted `thinking` in any of Finding B's
trials, so this is safe to send unconditionally rather than needing a
per-model branch. Covered by `TestThinkDisabled` in
`tests/runtime/test_ollama_client.py`; full suite green (1501 passed) at
implementation time.

**Explicitly rejected: surfacing `thinking` live in the UI.** The
alternative — keep `think: true` and stream reasoning deltas to the
frontend so the user sees why they're waiting — was considered and
declined. It would require a second, thinking-specific callback path
alongside the existing `on_token` threading (`ConversationalAgent` →
`ControllerAgent` → `main.py`'s SSE bridge → frontend), which only
`OllamaRuntimeClient` could ever populate — `OMLXRuntimeClient`
has no equivalent concept. That would make the
streaming contract backend-specific for the first time; every other
piece of it (`on_token`, the plain-`str` `Generator` return, the SSE
`"token"` event) is deliberately backend-agnostic today. Rejected to
preserve that, not on cost grounds — `think: false` alone fully closes
the bug.

**Finding B — genuine reproduction of the original bug, on the actual
production model (`gemma4:31b-cloud`).** Rare at the documented baseline
temperature: 0/24 trials at temp=0.30 in the formal sweep, but it did
fire once in an ad hoc smoke-test call immediately before the formal
sweep, under identical conditions (shape A, temp=0.30) — consistent with
a low but nonzero base rate at 0.30, not zero; a formal N of 24-25 simply
isn't enough to reliably catch a rare event. At temp=0.70 it reproduced
in 2/10 trials (20%), both on the plainest shape (bare ungrounded
question); 0/10 at temp=0.0. Every genuine cloud repro shares one exact
signature: `content=""`, `done_reason="stop"` (natural termination — the
model was **not** hitting a `max_tokens` cap the way Finding A's model
was), `eval_count` small but nonzero (27, 28) — real tokens were
generated and the model chose to stop, yet nothing ever reached
`content`. No `"thinking"` field appears anywhere in this model's raw
stream at any point in the sweep, so Finding A's mechanism does not
explain Finding B. Prompt length and tool-grounding presence showed no
correlation at all — the bug never fired on the long (7.9K-char) or
either grounded shape, only ever on the short bare-question shape, and
only at elevated temperature. Current best-supported lead: **temperature-
correlated**, not grounding- or length-correlated — the opposite of what
the original 2026-07-17 "no grounding" hypothesis predicted, and
consistent with the 2026-07-30 recurrence already having falsified that
hypothesis once. Still not root-caused at the token/sampling level (why a
handful of real tokens at higher temperature would fail to surface as
content is not yet understood) — status stays OPEN. Given the still-thin
repro count (2 cloud occurrences from this sweep, on top of the 2
original production incidents) and that `ControllerAgent`'s retry-then-
fallback guard already absorbs every known occurrence transparently, no
code fix is being attempted from this data alone; item (3)'s fix-location
decision stays deferred until either a larger temperature-focused sweep
or more real occurrences (now diagnosable via the Phase 1 warning log)
firm up the correlation further.

*Update 2026-11-11 — generalised from empty completions to non-answers.*
**What prompted it.** On the OpenRouter backend (§16.33), free models
returned replies that finished cleanly (HTTP 200, `finish_reason: "stop"`,
no error) but were not answers, and every one was delivered to the user,
because the guard only checked for an empty string:
- Nemotron 3 Ultra free: `"那些\""`, `"i.ζiusfrac.\n\nto.τ"`, `" שח"`,
  `"The.\n\n\n"`, or nothing, after 0–8 completion tokens. Later the same
  day it produced 1,000+ characters of token soup (`")))-Re-Re-Re…"`).
- Nemotron 3.5 Lightning free: `"Let me search for this news story…"` and
  then stopped, although the search results were already in its prompt.

A live diagnostic (`diagnostics/diag_openrouter_news_feed_garbage.py`,
report `diagnostics/reports/openrouter_news_feed_garbage_2026-11-11.md`)
reproduced it on 4 of 6 requests, including a plain web-search prompt.
The prompts were clean, so the cause is the model/provider, not the News
Feed path or Localist's prompt.

**Classifier.** `conversational_agent.classify_non_answer(answer, *,
had_tool_results, instruction)` returns the first matching reason, or
`None`:

| Reason | Rule | Applies on |
|---|---|---|
| `empty` | Blank after strip (the original rule). | Every turn |
| `script_mismatch` | More than 20% of the reply's letters are non-Latin while the instruction is Latin-script. Also: a short reply (fewer than 3 words) that contains any non-Latin letter. A user writing in another script is never flagged. | Every turn |
| `degenerate` | Token soup, measured outside ``` code fences on 12+ non-space characters: under 80% of the content characters belong to words or numbers (markdown syntax and sentence punctuation are not counted), or more than 35% of the text is whitespace. | Every turn |
| `claimed_search` | First person says it searched when no tool ran: "I searched / looked it up / googled / ran a web search / checked online", or "according to / based on / in my search" (`_CLAIMED_SEARCH_PATTERN`; added 2026-12-19, see below). "The search results above" or "you could search for" don't count. | No-tool turns only |
| `intent_stub` | Opening with "let me / I'll / I will / I'm going to / searching / looking up / one moment" followed by search/look/check/find/fetch/pull, and either under 60 words, or under 200 words with at least two promised actions in all ("I will use…", "I need to access…"; added 2026-12-18, see below). | Tool-result turns only |
| `too_short` | Fewer than 3 words. A word is 2+ Latin letters or a number; non-Latin replies are measured in letters and digits instead (fewer than 4). | Tool-result turns only |

Validated read-only against all 94 stored assistant turns (55 with
tools): it flags exactly the four 2026-11-11 failures and no real answer.
Real answers scored at least 0.905 on the word-share measure and at most
0.19 on whitespace share; the live soup scored 0.46–0.70 and 0.51.

**Guard.** `_dispatch_conversational_with_empty_guard()` is renamed
`ControllerAgent._dispatch_conversational_with_answer_guard()` and still
makes one bounded retry (`_EMPTY_RESPONSE_RETRY_LIMIT = 1`), now chosen
by reason:
- `empty` with no tool results in the prompt: unchanged. The retry
  forces `web_search` and rebuilds the prompt.
- Every other case (junk, stub or short reply, or an empty reply despite
  tool results): re-run the same prebuilt prompt. That is one more
  inference request and no repeated tool calls.

After the retry:
- A real answer is used.
- A retry that is only `too_short` is also kept, because a terse answer
  must never be replaced by an error message.
- Anything else falls back to `_EMPTY_RESPONSE_FALLBACK`, as before.

`had_tool_results` comes from the same filtered tool-result list the
prompt was built from.

**What the guard records.** The verdict goes on a new
`AgentResult.diagnostics` dict, deliberately **not** on `output`:
`add_agent_result()` serialises `str(output)` into working memory, which
is fed back into later prompts. `_build_conversational_result()` merges
`diagnostics` into the turn metadata:
- `non_answer_reason`, `non_answer_retried`, `non_answer_recovered`
- `completion` and `completion_first` (the per-reply telemetry, §16.35)

**Streaming.** Junk tokens have already been streamed by the time the
guard sees them. Before retrying, the guard calls `on_answer_reset`, which
is threaded `handle_task_with_plan()` → `_execute_plan()` → guard.
`main._stream_task` turns it into an `{"type": "answer_reset"}` SSE event,
which `tasks.ts` handles by clearing the streamed tokens. The guard then
calls `on_status("Retrying — the model's reply was unusable…")`.

**Legacy RAG path.** The non-prebuilt path in `ConversationalAgent.run()`
uses the same classifier, for substitution only. It never has tool
results, so only `empty`, `script_mismatch` and `degenerate` can fire
there.

**Verification.** Tests:
- `TestClassifyNonAnswer` in `test_conversational_agent.py`,
  using the real failure strings plus terse, non-English, code-block and
  table-only answers that must pass.
- `TestNonAnswerGuard` in `test_controller.py`.

Live smoke (real ControllerAgent and OpenRouter, temp DB, News Feed
context):
- Nemotron 3 Ultra replied `"11\n1"`. The guard reset, retried, got junk
  again, and fell back, recording `non_answer_reason: "too_short"` and
  `non_answer_recovered: false`.
- Lightning's real answers were not flagged.

Not seen live: the `answer_reset` event clearing text in the desktop UI
(type-checked only).

**Long intent stubs (2026-12-18, `PLAN_tool_fetch_targeting.md` Phase E).** Two replies made only of
promises ("I will fetch the README … **Reasoning** … I need to access the actual content … I will use the
`page_fetch` tool …") ran 62–63 words, so the 60-word limit let them through. The retry's equally long
stub was then logged `non_answer_recovered: true`, because the retry is judged by the same classifier. A
reply under 200 words that opens like a stub and makes at least two promised actions
(`_FUTURE_ACTION_PATTERN`, `_INTENT_STUB_MIN_PROMISES = 2`) is now a stub too. A real answer that opens
"Let me summarize what the search found" makes one promise and passes. Two such stubs in a row end in the
fallback reply with `non_answer_recovered: false`. Tests: `TestLongIntentStub` (the two verbatim replies)
and `test_long_stub_twice_is_not_recovered`.

**Tool steps on every tool turn (2026-12-18).** `workflow_steps` (tool, parameters, success, first 500
chars of the result) used to be saved only for research-loop workflows (those with a `workflow_id`). The
2026-12-18 Hacker News and GitHub turns therefore stored no record of the query they sent. Every tool turn
now records its steps: a workflow's own when there is one, otherwise all of the turn's results.

**Claimed searches (2026-12-19, `PLAN_followups_and_history.md` Phase B).** On a no-tool (P6) turn
the local 12B answered "I searched for 'Google Gemini Helium'… The search results do not return any
official Google products", although no tool had run. A reply on a turn with no tool results that claims a
search in the first person is now classified `claimed_search`. The guard treats it like an empty reply with
no tool results: one retry that forces a real `web_search` and rebuilds the prompt. If the retry is still
unusable, the fallback is `_CLAIMED_SEARCH_FALLBACK` ("I didn't run a search for that… Ask me to \"search
for\" the topic"), never a reply that claims a search. Prevention comes first: Slot 5c's `[NO TOOLS]` note
(§3.8) tells the model no search ran. In the live check (3/3 turns), the guard never fired. Tests:
`TestClaimedSearch` (claims and non-claims, including references to an earlier real search) and three
controller tests: the retry runs a real `web_search`, the first prompt carries the note, and an unusable
retry gets the honest fallback.
`workflow_id` and the "Workflow" badge are unchanged. The Episode Browser's step view now also appears
for single-tool turns.

**P3-news secondary signals (2026-12-18, `PLAN_tool_fetch_targeting.md` Phase F).** With no
`_NEWS_KEYWORDS` match, `_priority3_news` also routes to `news_search` on either of two signals:
- a named outlet (`news_targets.find_outlet`) together with news wording (`_OUTLET_NEWS_WORDING_RE`);
- "the biggest/top/main/latest … stories" (`_TOP_STORIES_RE`).
"What is CNBC reporting about Nvidia?" and "the front page of the New York Times" had gone untooled. See
§14.30 for how the dispatcher then targets the outlet or the top headlines.
A third signal was added on 2026-12-19 (Phase I, §14.34): "have/has/got … on/about" (`_OUTLET_HAVE_ON_RE`),
which counts only when the outlet comes before it. `_TOP_STORIES_RE` also accepts "today's", "today’s" and
"todays" (Phase H, §14.32).

**P3-github without a GitHub keyword (2026-12-19, `PLAN_tool_fetch_targeting.md` Phase K, §14.35).** With
no `_GITHUB_KEYWORDS` match, `_priority3_github` routes to `github_search` on either of two signals:
- a typed owner/repo plus repo wording (`github_typed_repo_fact`: stars, forks, license, contributors,
  open issues, language, "written in"…), as in "Search for star count of allenai/molmoweb";
- a repo-stats question that points back and names nothing (`github_stats_points_back`, e.g. "How many
  stars does it have?"), when `context["github_route_repo"]` holds a repo.
`ControllerAgent._route` sets that key from the conversation log (`_conversation_github_repo`). It reads
the log only for such a question, and removes the key after routing. Release wording still goes to
P3-github-release first. A bare owner/repo, "TCP/IP" or "and/or" doesn't route.

**Priority 3-earlier: follow-ups that point at an earlier result (2026-12-19,
`PLAN_followups_and_history.md` Phase C, §14.38).** In the second v0.1.11 DMG test, "Summarize the top
comments on that story" (after a Hacker News result) and "Tell me more about the second one" (after
headlines) named no tool and fell to P6. `_priority3_earlier_result` runs after P3c and before
P3-hacker-news, and returns a plan only when `result_refs.resolve_reference` picks one earlier result:
- an ordinal ("the second one", "the 2nd story", "number 3", "#3", "the last one"; a noun is required, so
  "the first time" isn't one). It is counted in the answer's own top-level list, from the newest answer that
  listed two or more results, because answers often group results by theme. The bullet must clearly match one
  result: at least 40% of the title's words, and better than every other result. Otherwise nothing is
  picked and the model answers from history (Phase A);
- "tell me more about X" (also "know/learn/hear more about", "more on", "expand on"), where X's names all
  appear in one result's title, the latest turn's first;
- "that/the … story/article", or a question about the comments: a named item by title; with no name, the
  latest turn's result when it had exactly one.
The tool follows the item: a Hacker News story → `hacker_news_search`; a GitHub repo → `github_search` +
`github_read`; anything else → `url_fetch`. The plan carries the item as `RoutingPlan.earlier_ref`,
`tool_signal_source="earlier_result"`. Apart from ordinals, the route stands down for any
HN/news/GitHub/release/Wikipedia/web-search keyword (those routes resolve earlier results themselves,
§14.29), and for a URL, file operation or fetch keyword. `ControllerAgent._route` reads the conversation's
results (`_route_result_refs`: `route_last_results`/`route_last_answer`, `route_list_results`/
`route_list_answer`, `route_earlier_results`) only when `result_refs.looks_like_reference` says the
request might point back, and removes them after routing. "Tell me more about rust" with nothing matching
is unchanged.

**Broad news, whole titles and button checks (2026-12-20, `PLAN_news_brief_and_followups.md`, v0.2.0).**
- **"Daily news brief"** needs no planner change: "news" already routes it to P3-news, and the dispatcher
  runs the pooled brief for that phrase (§14.41, §14.42). Other ways of asking for the day's news route as
  before. A new chat offers the phrase as its first button (§7.40).
- **Section ordinals** ("the first Hacker News story") count inside the named section of the answer
  (`result_refs.section_ordinal`, §14.42) and, like plain ordinals, override the keyword stand-down.
- **Whole titles.** "Tell me more about" or "Summarize the comments on" followed by an earlier result's
  whole title (3+ words, `result_refs.exact_title_ref`) resolves to that result before the keyword and
  URL/file guards, so a headline such as "Tell HN: …" or "… California Highway Patrol …" isn't taken for a
  Hacker News or web-search request. In the live brief, 4 of 15 headlines had been misrouted this way.
- **`Planner.preview_route(instruction, context)`**: the plan a follow-up button would get, used to check
  each button before it is shown (§7.40). It runs `_route_deterministic`, which is P0 to P3-wikipedia,
  shared with `route()`, then the plain web-search keyword check, and returns None for anything that would
  need the semantic gates or a model call. It records nothing (`tools_fired` stays as it was), so it can't
  change the next turn's routing.

### 4.7 Gemma 4B Behavioral Constraints

Live testing revealed several behavioral constraints of `gemma-4-e4b-it-4bit`
that affect prompt and inference call design. These are architectural
constraints, not implementation details.

**Binary classification floor (`max_tokens`)**
Gemma 4B returns a bare newline (`'\n'`) on binary yes/no classification
tasks when `max_tokens < 300`. All bounded inference calls that expect short
output must use `max_tokens ≥ 200` or be replaced with deterministic Python
logic. The preference is always deterministic Python over a model call for
binary decisions.

**Extraction call minimum (`max_tokens`)**
The episodic extraction call requires `max_tokens = 200` to reliably produce
a one-sentence output.

**PromptBuilder `[USER]\n` wrapper incompatibility**
The `[USER]\n` slot label combined with imperative instructions causes Gemma 4B
to return bare newlines on short-budget inference calls. Extraction calls
construct their user prompt directly rather than passing through
`PromptBuilder.build()`. This is a documented architectural exception.

**Temperature**
`temperature = 0.0` produces degenerate output on extraction tasks. All
bounded extraction calls use `temperature = 0.1` as the minimum viable value.

**Separate normalization prompt incompatibility**
A standalone normalization prompt (`max_tokens=60`, `temperature=0.1`)
reliably returns `'\n'` from Gemma 4B 4-bit — insufficient output budget
for the model to produce a complete sentence. Subject normalization must
derive from the already-normalized `content` string produced by the main
extraction call, not from a separate model call. See §2.8.

**Structured-output field label "SUMMARY" triggers EOS at position 1 (word-level sensitivity)**
Controlled A/B testing at `temperature=0.0` on the Slot 6A working-state
extraction prompt revealed that adding a `SUMMARY:` field as a fourth
structured-output label causes Gemma 4B to emit near-100%-probability EOS
at the first output token — producing zero content — on every sample (0/3
success rate). The same prompt with only three labels (`FOCUS:`,
`OPEN_LOOPS:`, `DECISIONS:`) succeeded on every sample (3/3). All other
variables were held constant: system prompt structure, user prompt format,
`max_tokens`, and `temperature=0.0`.

This is evidence for word-level prompt sensitivity, not a token-budget issue.
The `SUMMARY` label itself — not the added length — appears to trigger the
failure. `max_tokens` was unchanged between the A and B conditions.

**Working theory (unverified hypothesis):** "SUMMARY" carries
document-closing semantics from pretraining — summary sections
characteristically appear near the end of documents, making EOS a
high-probability continuation after that token. This hypothesis is consistent
with all observed evidence but the underlying mechanism has not been confirmed.
Do not treat it as established fact.

**Distinction from the nearby temperature finding above:** The entry
"Temperature — `temperature = 0.0` produces degenerate output on extraction
tasks" refers to episodic extraction tasks and concerns output quality across
a general extraction contract. This finding concerns a specific structured-output
prompt where a single field label name drives near-certain EOS independently of
temperature or token budget. These are not the same root cause and should not
be conflated. See §9.2 for the full diagnostic arc and the decision to remove
the SUMMARY field entirely from Slot 6A Tier 2.

**Implication for the rest of the codebase:** Any structured-output prompt that
includes a `SUMMARY:` or similar document-closing field label should be treated
as a risk for this failure mode, particularly at `temperature=0.0`.

