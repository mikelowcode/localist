## 7. Localist UI

### 7.1 Overview

Localist UI is the SvelteKit frontend sub-product. It communicates with
the Localist backend exclusively via the REST/SSE API on port 8001. All
rendering is client-side; the backend has no knowledge of the UI.

**Tech stack:** SvelteKit, TypeScript, IBM Plex Sans / IBM Plex Mono,
CSS custom properties (no Tailwind, no component library).

**Directory:** `localist-ui/` at the project root.

**Dev server:** `npm run dev` from `localist-ui/` (port 5173).

### 7.2 Routes

| Route | Component | Purpose |
|---|---|---|
| `/conversation` | `ChatPanel.svelte` | Primary chat interface. Streams SSE responses. |
| `/memory` | `EpisodesPanel.svelte` | Episodic memory browser. |
| `/files` | `FileBrowser.svelte` | Full-width file preview pane. Wiki/Raw/Generated listing, upload, and ingest moved into the sidebar's Files sub-nav (§7.11, 2026-07-13) — no longer part of this route's own component. |
| `/settings` | Settings | Runtime backend status/health, live runtime-backend switch + per-backend chat-model dropdown (§7.10, §16.6), chat-history eviction preset, theme. |

### 7.3 Provenance Bar

Every completed assistant turn renders a **provenance bar** between the
response body and the source chips. It is driven by the `metadata` field
in the SSE `"done"` event.

**Chips rendered:**

| Chip | Condition | Colour |
|---|---|---|
| `P1 · Direct` | `priority === 1` | Muted |
| `P2 · Memory write` | `priority === 2` | Green |
| `P3 · Web search` / `P3 · File operation` / `P3 · Page fetch` / `P3 · Tool` | `priority === 3`, labeled by whichever tool fired (see below) | Blue |
| `P4 · Vault` | `priority === 4` | Purple |
| `P5 · Episodic` | `priority === 5` | Amber |
| `P6 · Inference` | `priority === 6` | Muted |
| `⚙ {tool_name}` | each entry in `tools_fired`; also rendered for a deferred `file_op` (see below) | Orange |
| `◎ episodic` | `fetch_episodic === true` | Amber |
| `◈ grounded` | `grounded === true` | Green |

Source chips (wiki/raw type + human-readable name) are rendered below the
provenance bar from the `sources` array.

**Correction 2026-07-07 — P3 chip was hardcoded to "Web search" regardless
of which tool actually fired.** Priority 3 (§4.2) is a generic tool-signal
priority — `web_search`, `file_op`, or `url_fetch` can each independently
match it — but `ChatPanel.svelte`'s provenance bar rendered a literal
`"P3 · Web search"` string for every Priority-3 turn, including ones where
only `file_op` or `url_fetch` had fired. Fix: a new `p3Provenance()`
helper reads `tools_fired` and picks the label from whichever tool actually
matched (`"P3 · Web search"` / `"P3 · File operation"` / `"P3 · Page
fetch"`), falling back to a generic `"P3 · Tool"` when none or more than
one match (compound turns). A deferred `file_op` (§4.4b) counts as a
`file_op` match for this purpose even though `tools_fired` stays empty for
it — the write happens after generation completes, so `file_op` never
enters `tools_to_call` — by checking `metadata.file_op_deferred` alongside
`tools_fired`. The same deferred case previously showed *no* tool chip at
all (the `⚙ {tool_name}` loop iterates `tools_fired`, which is empty here);
a matching `⚙ file_op` chip is now rendered explicitly whenever
`file_op_deferred` is true and `file_op` isn't already in `tools_fired`.
Verified by code-trace of `ResponseMetadata` (§4.4a) plus inspecting the
live task metadata for the `moon.md`/`ocean.md` deferred-dispatch repros
from §4.4b (`file_op_deferred: true`, `tools_fired: []`, chip renders `⚙
file_op` with no duplicate). A headless-browser screenshot check
(Playwright) was attempted for full pixel-level confirmation but the
install stalled in this environment; this is noted as a limitation on the
verification depth, not skipped as a shortcut — the API-level metadata
trace plus source-read of `p3Provenance()`'s branch logic against every
`tools_fired`/`file_op_deferred` combination is the verification actually
performed.

### 7.4 Episodic Memory Panel

The `/memory` route renders `EpisodesPanel.svelte`, which calls
`GET /api/memory/episodes` on mount and on manual refresh.

**State management:** `localist-ui/src/lib/stores/episodes.ts`
- `episodesStore` — writable store with episodes list, loading/error state,
  pagination, and active type filter
- `loadEpisodes(opts)` — fetches from `/api/memory/episodes` with optional
  `episode_type`, `offset`, `limit` query params
- `EPISODE_TYPES`, `TYPE_LABELS`, `TYPE_COLORS` — constants for the 7
  canonical episode types

**Episode card fields displayed:** type chip (colour-coded), subject,
date, content, confidence percentage, project context, source.

**Type filter bar:** All | Preference | Correction | Decision | Workflow |
Fact | Relationship | Context

### 7.5 API Proxy

Localist UI proxies all `/api/*` requests to `http://localhost:8001` via
the Vite dev server config. Production deployments should configure an
equivalent reverse proxy. The `/api` prefix is stripped before forwarding.

### 7.6 Status Bar & Live Turn Rendering

#### Header status chips

**Superseded 2026-07-13 — see §7.10.** The three-chip layout described in this subsection
(agents/model/connectivity) was replaced by a single consolidated chip (green dot + active
inference-engine name, Chat screen only) plus a separate pending-count chip (Memory screen only)
as part of the 1a desktop-UI port. The agents chip/popover described below no longer exists in the
UI at all — `agents.ts`'s store and polling are still running but unconsumed by any component (see
§7.10's open items). The rest of this subsection is retained as the historical record of the
pre-2026-07-13 SSE/status-event mechanics, which are unchanged by the redesign.

`StatusBar.svelte` (`localist-ui/src/lib/components/StatusBar.svelte`) renders three chip types in the right section of the application header: agents, model, and connectivity. A fourth chip — a "streaming" indicator driven by `$tasksStore.streaming` — existed in earlier versions and was removed 2026-06-28. It duplicated the in-bubble status line already present in `ChatPanel.svelte`; the in-bubble status line is now the canonical live-status indicator for in-flight tasks.

**Agents chip.** Reads `$agents.agents` (a `string[]` of agent names) and `$agents.loaded` (boolean) from `$lib/stores/server`. Hidden until `$agents.loaded === true && $agents.agents.length > 0`. The store exposes agent names only — not per-agent activity state, task assignment, or health. The chip label is the agent count (e.g. `2 agents`). Clicking it toggles a popover anchored below the chip (`position: absolute; top: calc(100% + 6px); right: 0`) listing each name as a `role="menuitem"` row. The button carries `aria-expanded` and `aria-haspopup="true"`.

**Popover close behavior.** Three paths close the popover: re-clicking the chip (`on:click={() => (agentsOpen = !agentsOpen)}`), clicking outside the `.agents-wrap` container, and pressing Escape. Click-away and Escape are handled via `window.addEventListener` calls registered in `onMount`. Cleanup runs in `onDestroy`, guarded by `if (browser)` — where `browser` is imported from `$app/environment`:

```svelte
onDestroy(() => {
  if (browser) {
    window.removeEventListener('click', handleWindowClick);
    window.removeEventListener('keydown', handleWindowKeydown);
  }
});
```

The guard is necessary because `onDestroy` runs during SSR teardown (SvelteKit pre-renders routes on the server), not only during client-side unmount. `window` is undefined in the server environment. An earlier unguarded version of this code caused a live `ReferenceError: window is not defined` crash on `/conversation` page load (2026-06-28); the `browser` guard was the direct fix.

#### SSE status event sequence

The streaming endpoint (`POST /api/task/stream`, `_stream_task()` in `backend/main.py`) yields the following sequence for a normal chat request:

| Order | Event type | `message` / payload | Emitted after |
|---|---|---|---|
| 1 | `status` | `"Planning task…"` | Immediately, before any blocking work |
| 2 | `status` | `"Routed to {agent}"` | `controller.route_task()` returns |
| 3–N | `token` | one chunk per event | Real-time from `on_token` drain loop; ConversationalAgent routes only (see §7.7) |
| N+1 | `status` | `"Updating working memory…"` | Before `process_working_state_update()`; conditional on post-dispatch gate (see §7.7) |
| N+2 | `sources` | sources array | After `handle_task_with_plan()` returns |
| N+3 | `done` | task_id, status, metadata, answer | — |
| N+4 | `task_complete` | task_id | Only after the full task — including `process_implicit_extraction()` and `process_working_state_update()` — has resolved. Emitted on every terminal path, success or error alike (see §7.7 Update 2026-07-05). |
| N+5 | `[DONE]` | (raw sentinel, not JSON) | — |

Event 1 is emitted unconditionally at the top of `_stream_task()` (`main.py:885`). Events 2 onward follow only after the corresponding blocking work completes. `task_complete` always immediately precedes `[DONE]` and is distinct from `done`: `done` can fire as soon as the visible answer is ready (see `on_answer_ready`, below), while `task_complete` fires only once the entire backend pipeline — memory hooks included — has actually finished. Clients must not treat `done` as the signal that it is safe to submit another task; see §7.7 Update 2026-07-05.

**Routing split.** The "Routed to {agent}" event is emitted after `controller.route_task()` (`controller_agent.py:836`) returns. `route_task()` is a thin wrapper around `self._planner.route()`, dispatched via `asyncio.to_thread` because some priority branches in `Planner.route()` call `embed_fn` or `runtime.infer()`, both synchronous. Once `route_task()` returns a `RoutingPlan`, `_stream_task()` yields event 2, then dispatches `controller.handle_task_with_plan()` (`controller_agent.py:847`) in a second `asyncio.to_thread`. `handle_task_with_plan()` calls `_execute_plan()` directly with the precomputed `RoutingPlan`, bypassing `_execute()` and therefore not calling `_planner.route()` again. Routing runs exactly once per streaming request.

**Unchanged surface.** `controller.handle_task()` (`controller_agent.py:786`) retains its original signature. `POST /task` (non-streaming) still calls `handle_task()` via `asyncio.to_thread`, unchanged.

#### Known limitation — word-replay resolved for ConversationalAgent; WikiAgent buffer path retained by design

**RESOLVED for ConversationalAgent (2026-06-28).** `_stream_task()` now uses a real producer/consumer bridge: an `asyncio.Queue[dict[str, str]]` populated from the worker thread via `loop.call_soon_threadsafe`, drained by `await asyncio.wait_for(queue.get(), timeout=0.05)` while the producer task runs. `ConversationalAgent.run()` calls `on_token(chunk)` for each chunk emitted by `infer_stream()`, and those chunks reach the SSE layer in real time — not as a post-hoc buffer replay. The word-split loop and its `asyncio.sleep(0)` separator are removed entirely. Full architecture in §7.7.

**WikiAgent — buffer path retained permanently.** WikiAgent's output contract is structured XML consumed by `parse_model_xml()`; streaming partial XML before the full response is available would surface malformed output to the user. For WikiAgent-routed plans, `on_token` is never called and the drain loop terminates promptly with an empty queue once `producer_task.done()`.

*Historical record of the pre-2026-06-28 word-replay approach (superseded):* `_stream_task()`'s former token loop split the completed answer on whitespace and yielded one `"token"` event per word, separated only by `await asyncio.sleep(0)`. Because both agents called `self._runtime.infer()` synchronously, the full answer was already in memory when the loop began; it completed faster than a single browser paint cycle, making the "Streaming answer…" status frame and the full answer content effectively simultaneous in the UI. The routing-status frames were the only phases where visible progressive rendering occurred. Documented as an accepted cosmetic gap in the original §7.6 entry.

**Correction to in-session pacing/streaming diagnosis (2026-06-28).** During this session — after the `infer_stream()` wiring described in the RESOLVED block above was already applied — specific test cases appeared to show "no visible word-by-word streaming" or "all arrived at once." An earlier draft of this subsection tentatively attributed this to residual blocking-`infer()` usage (the same causal mechanism as the pre-fix era, based on a stale in-session read of `conversational_agent.py`). **This diagnosis was wrong.** Confirmed against current on-disk `conversational_agent.py`: both the prebuilt-prompt branch (lines 219–229) and the main RAG branch (lines 364–375) call `self._runtime.infer_stream()` when `on_token` is not `None`. The wiring was complete at the time the incorrect diagnosis was made — the apparent "missing streaming" was not caused by `infer()` usage or missing pacing/`sleep(0)`. The pacing-and-sleep explanation was removed rather than softened; it was simply not the actual mechanism. The actual cause was a separate bug: the fabrication-correction propagation gap, documented in the next subsection. Garbled fabricated-tool-call text was being streamed live to the client with no correction ever arriving, which made genuine streaming look like "nothing is happening" or "all arrived at once" in the specific test cases triggered during this session.

#### Fabrication-correction propagation gap (fixed 2026-06-28)

A companion bug to the open-item fabrication detection (§8.8 Open Item 11): even when `_is_fabricated_toolcall()` correctly detected fabricated tool-call syntax and substituted `_SEARCH_UNAVAILABLE_FALLBACK`, the corrected answer never reached the client's chat bubble.

**Detection sequence (unchanged, pre-existing).** In `ConversationalAgent.run()`, both the prebuilt-prompt branch and the main RAG branch run the `on_token` streaming loop first, yielding each chunk to the SSE queue as inference progresses. `_is_fabricated_toolcall()` is called *after* that loop completes, on the fully-assembled `answer` string. On a positive match, the method returns an `AgentResult` with `output["answer"] = _SEARCH_UNAVAILABLE_FALLBACK`, `output["sources"] = []`, `output["grounded"] = False`. This correctly threads through `controller_agent.py`'s `_execute_plan()` fast-path into `ControllerResult.answer` → `result["answer"]` in the dict returned by `handle_task_with_plan()`.

**The bug.** `_stream_task()` in `main.py` emitted the `"done"` SSE event with only `task_id`, `status`, and `metadata`. The corrected `result["answer"]` existed in scope at that point but was never included in the event payload. `tasks.ts`'s `case 'done'` handler received no `answer` field, so it never overwrote the task's accumulated streamed text. The chat bubble permanently displayed whatever garbled fabricated-tool-call chunks had already been streamed, with no correction arriving — ever.

**Fix.**
- `main.py` (`_stream_task()`): The `"done"` SSE event now includes `"answer": result.get("answer", "")`. (See `main.py` lines 974–982, which also updated the SSE event table above from `task_id, status, metadata` to `task_id, status, metadata, answer`.)
- `tasks.ts` (`case 'done'`): Conditionally overwrites `task.answer` and clears `task.tokens` only when `event.answer` is present and differs from the already-accumulated streamed answer. For the normal (no fabrication) case, the condition `correctedAnswer !== t.answer` evaluates false and the patch is a no-op — no disruption to correctly streamed turns.
- `ChatPanel.svelte`: No changes required. Its existing reactive block already syncs bubble content from `tasksStore` on any store change.

**Live verification (same day).** The same incident shape was re-triggered after the fix: LangSearch returned a 500, the model fabricated tool-call syntax as its entire output, `_is_fabricated_toolcall()` detected and substituted the fallback. The chat bubble now shows `_SEARCH_UNAVAILABLE_FALLBACK` ("I don't have live search results for that — here's what I know from training, which may be stale or incomplete.") instead of the permanently garbled text seen before the fix.

#### Turn/task_id reconciliation — historical fix (2026-06-28)

**Prior bug.** `ChatPanel.svelte`'s `handleSubmit()` previously created the assistant turn with a temporary placeholder id (`const tempId = \`pending-${Date.now()}\``). The real `task_id` was only available once `submitTask()` resolved, which on the SSE path does not happen until the `[DONE]` sentinel arrives. `ChatPanel.svelte`'s reactive block (lines 30–46) matches live store updates to turns by `t.task_id === activeTask.task_id`; because the turn held `tempId` and `tasksStore` was keyed by the real UUID, no match ever occurred during an in-flight request. Every SSE status event updated the store correctly but nothing in `turns` reflected any of it until the stream ended. Only the final committed state was ever rendered; live status transitions and token-by-token content were never visible.

**Fix.** `submitTask()` in `tasks.ts` now accepts an optional third parameter (`task_id?: string`, line 88). Internally it uses `const id = task_id ?? crypto.randomUUID()` (line 90) for all store operations and the request body. `handleSubmit()` in `ChatPanel.svelte` generates `const task_id = crypto.randomUUID()` before creating either turn and passes it as the third argument to `submitTask(text, {}, task_id)`. Both the user turn and assistant turn receive the real `task_id` at creation time, so the reactive block finds a match from the first SSE event onward. The `tempId` variable and the post-`await` `turns.map(...)` reconciliation patch were removed entirely — no remaining references to `tempId` exist in `ChatPanel.svelte`.

This bug predated 2026-06-28's other changes. It was only surfaced when the addition of the "Routed to {agent}" status event created a visible gap: for the first time there was a status transition (routing → execution) that should have been visible mid-stream but was not, revealing that no live update ever reached the turn.

**Update 2026-06-29 — submitTask() resolves on 'done', not [DONE].** After the on_answer_ready fix caused `tasksStore.streaming` to flip false at the `'done'` SSE event, a secondary gap emerged: `submitTask()` in `tasks.ts` still resolved its `Promise<string>` only on the `[DONE]` sentinel, which `main.py` emits only after `producer_task` fully resolves (hooks included). This meant `submitting` in `ChatPanel.svelte`'s `handleSubmit()` stayed `true` for the full hooks duration — the textarea re-enabled visually but a fast follow-up Send was silently swallowed by the guard clause (`if (!text || submitting || $tasksStore.streaming) return`).

**Fix:** `submitTask()` restructured from `async function` to `function returning new Promise<string>((resolve) => { (async () => { ... })(); })`. `resolve(id)` is called at the `'done'` event (after `handleSSEEvent`'s store patch completes; the SSE read loop continues running un-awaited by the caller) and at `[DONE]` as a no-op safety-net (Promise spec: subsequent settle calls are silently ignored). Three additional safety-net resolves cover abrupt stream close, fetch error, and non-200 response. External signature (`(instruction, context?, task_id?) => Promise<string>`) is unchanged; the single call site in `ChatPanel.svelte` (`const task_id = await submitTask(text, {}, task_id)`) required no change.

*Minor open item:* a network drop after `'done'` resolves but before `[DONE]` causes `catch` to run post-resolve; `patchTask({status: 'failed'})` still executes, meaning a task the user experienced as complete could transiently show `status: 'failed'` in the store. Pre-existing race shape — the window is slightly wider now. Revisit on live evidence only.

---

### 7.7 Real-Time Token Streaming and In-Flight Status Visibility (2026-06-28)

#### Real-time token streaming — ConversationalAgent only

**Callback threading.** `handle_task_with_plan()` in `controller_agent.py` gained a fourth optional parameter `on_token: Callable[[str], None] | None = None`, and `_execute_plan()` gained the same parameter. When `on_token` is not None, `_execute_plan()` injects it into `subtask_context` under the key `"_on_token"`, alongside the existing `"_prebuilt_prompt"`, `"_prebuilt_system"`, and `"_routing"` keys. The `AgentInterface.run()` Protocol signature and `_dispatch()` are **unchanged** — the callback travels via `SubTask.context`, not the dispatch layer.

**`ConversationalAgent.run()`.** `on_token = context.get("_on_token")` is read once at the top of `run()`. At both existing `infer()` call sites — the prebuilt-prompt branch and the main RAG branch:
- If `on_token` is None: `self._runtime.infer(...)` is called exactly as before; behavior is unchanged.
- If `on_token` is not None: `self._runtime.infer_stream(...)` is called instead. Each yielded chunk is passed to `on_token(chunk)` and appended to a local list; the list is joined into the same `answer` variable that all downstream lines — `AgentResult` construction, `output["answer"]`, sources, grounded — already read. Both branches are wrapped in the same `try/except Exception` as the original blocking path.

**WikiAgent exclusion — permanent.** WikiAgent is not touched. Its output is raw XML consumed by `parse_model_xml()`; streaming partial XML before the full response is parseable would surface malformed output. This exclusion is structural: it falls out of WikiAgent never receiving `"_on_token"` in its `SubTask.context`.

**Queue-based SSE bridge in `main.py`.** `_stream_task()` uses an `asyncio.Queue[dict[str, str]]` (named `event_queue`) populated from the worker thread via `loop.call_soon_threadsafe(event_queue.put_nowait, item)`. Items are tagged dicts:
- `{"_kind": "token", "chunk": chunk}` — pushed by `on_token`
- `{"_kind": "status", "message": message}` — pushed by `on_status` (see next section)

`call_soon_threadsafe` was chosen over per-get `asyncio.to_thread` to avoid thread-crossing overhead for every token. The drain loop uses `await asyncio.wait_for(event_queue.get(), timeout=0.05)` while `producer_task.done()` is False, then a final synchronous `get_nowait()` drain after the task completes. A `_drain_item(item)` helper dispatches on `_kind`: `"status"` items yield `_sse({"type": "status", "message": ..., "task_id": ...})`; `"token"` items yield `_sse({"type": "token", "token": item["chunk"]})`. Both the live loop and the post-completion drain call `_drain_item()`.

For WikiAgent-routed plans, `on_token` is never called, the queue stays empty, the drain loop exhausts its 50 ms timeout on each iteration until `producer_task.done()`, and terminates immediately — no stall.

`handle_task_with_plan` is called with keyword arguments for both optional callbacks — `on_token=on_token, on_status=on_status` — making the binding explicit and position-safe against any future signature change.

#### on_status visibility event

A fifth optional parameter `on_status: Callable[[str], None] | None = None` follows `on_token` in both `handle_task_with_plan()` and `_execute_plan()`, threaded identically to `on_token`. Unlike `on_token`, it is **not** injected into `SubTask.context` — its sole call site is inside `_execute_plan()` itself, after the implicit extraction phase completes.

`on_status` is called exactly once per request at most: immediately after the `"TIMING implicit_extraction_end"` log line and before the `"TIMING working_state_start"` log line — i.e., right before `process_working_state_update()` runs. The call:
```python
if on_status is not None:
    on_status("Updating working memory…")
```
fires only inside the existing post-dispatch gate:
```python
if (db_path is not None and not plan.write_episode
        and results and results[0].status == TaskStatus.COMPLETE):
```
Turns where `plan.write_episode` is True, WikiAgent turns, failed results, or missing MemoryManager never enter this block — `on_status` is simply never called and no SSE event is emitted. No "done" counterpart is emitted for this status; the existing `"done"` SSE event already covers completion.

**Update 2026-06-29 — silently dropped after on_answer_ready.** Once `answer_ready_emitted` is set to `True` in `main.py`'s drain loop, subsequent queue events — including this `on_status("Updating working memory…")` — are dropped before reaching the SSE layer. The `'done'` event has already been sent by the time `on_status` fires (hooks run after `on_answer_ready` returns), so this status event no longer reaches the frontend on any qualifying conversational turn. The call site in `_execute_plan()` is unchanged; the suppression is entirely in the drain loop.

**Frontend compatibility — zero changes required.** `tasks.ts`'s `handleSSEEvent()` has a `case 'status'` handler at line 164 that patches `status_message` for any message string. `"Updating working memory…"` is rendered by the same in-bubble status line as `"Planning task…"` and `"Routed to {agent}"` — no frontend change was needed. This was confirmed by reading `tasks.ts` directly before writing code.

#### TIMING instrumentation

Seven `logger.info("TIMING %s t=%.4f", label, time.monotonic())` lines were added to `_execute_plan()` in `controller_agent.py` as permanent diagnostic instrumentation (not stripped). `import time` was added at module level. Labels and positions:

| Label | Position in `_execute_plan()` |
|---|---|
| `dispatch_start` | Immediately before `results = self._dispatch(...)` |
| `dispatch_end` | Immediately after `_dispatch()` returns |
| `implicit_extraction_start` | Before the `process_implicit_extraction` try block (inside the post-dispatch gate) |
| `implicit_extraction_end` | After that try/except closes |
| `working_state_start` | Before the `process_working_state_update` try block |
| `working_state_end` | After that try/except closes |
| `execute_plan_end` | Before the `if effective_agent_name == "conversational_agent"` final branching block |

`dispatch_end` marks the moment the full answer is already known — `ConversationalAgent.run()` has returned its complete `AgentResult` and `_dispatch()` has unblocked. For ConversationalAgent routes with streaming enabled, the last token was sent to the SSE queue before `_dispatch()` returned. The wall-clock gap `dispatch_end → execute_plan_end` is the total post-dispatch hook cost visible to the user as tail latency.

Grep pattern to isolate: `grep "TIMING" <server-log>`.

#### Tail-latency finding — process_working_state_update() dominates post-dispatch cost

Live timing (2026-06-28) confirmed `process_working_state_update()` accounts for the observed pause between the last streamed token and the "done" SSE event. Two live data points (normal conversational turns, `plan.write_episode=False`, `results[0].status=COMPLETE`):

| Turn | `working_state_start → working_state_end` | Outcome |
|---|---|---|
| 1 | 23.134 s | CHANGED |
| 2 | 18.835 s | CHANGED |

Both produced real state changes. Cross-reference: §9.5 Open Item 1 (pre-gate decision) and §9.5 Open Item 4 (reasoning-token exhaustion mechanism, previously confirmed at the inference layer). The `on_status("Updating working memory…")` event above was added specifically because of this finding — a 20+ second silent pause was the user-visible symptom.

*Update 2026-06-29 — user-visible impact closed.* The `on_answer_ready` early-completion callback (see next section) causes the `'done'` SSE event to fire immediately after dispatch, before either memory hook runs. The 18–23s pause still occurs server-side but `tasksStore.streaming` flips to `false` and the input re-enables before the hooks begin. Cross-reference: §9.5 Open Item 1 (pre-gate decision) remains open — this fix removes the user-visible consequence of the latency, not the latency itself.

#### Early-completion callback — on_answer_ready (2026-06-29)

The tail-latency finding above (18–23s post-dispatch pause) was confirmed to also cause full input lockout — the chat textarea and send button remained disabled for the entire duration of both memory hooks on every turn, not just during active streaming. Root cause: `on_status("Updating working memory…")` fired before `process_working_state_update()` ran, but the `'done'` SSE event (which flips `tasksStore.streaming` to `false` in `tasks.ts`, which drives `ChatPanel.svelte`'s `disabled` bindings) was only emitted after `_execute_plan()` returned — which required both hooks to complete first.

**Fix:** new `on_answer_ready: Callable[[dict[str, Any]], None] | None = None` parameter added to both `handle_task_with_plan()` and `_execute_plan()`, threaded identically to `on_token`/`on_status`. A new `_build_conversational_result()` helper (factored from the conversational_agent fast-path synthesizer block) constructs the `answer`/`sources`/`status`/`metadata` payload used by both the early callback and the final return path. `on_answer_ready` is called immediately after `results = self._dispatch(...)` returns, before either memory hook runs. Only fires on complete single-agent conversational dispatch — WikiAgent, failed, and synthesizer paths are unchanged.

In `main.py`, `on_answer_ready` bridges to `event_queue` via `call_soon_threadsafe` (same pattern as `on_token`/`on_status`). The drain loop handles `_kind == "answer_ready"` by immediately yielding `sources` + `done` SSE events and setting `answer_ready_emitted = True`. Subsequent queue events after this point (including the `on_status("Updating working memory…")` from the hooks) are silently dropped to avoid flickering the task status back to `'planning'` after `'done'`. After `await producer_task` completes (hooks finished), only the `[DONE]` sentinel is emitted. If `producer_task` raises after `'done'` was already sent, the error is logged but no error SSE event is emitted over the already-completed stream. All failure paths (routing exception, producer exception before `'done'`, `result.status == 'failed'`) are unaffected — they apply only when `on_answer_ready` was never called.

#### Update 2026-07-05 — runtime-level serialization + `finalizing` gate close the concurrency gap `on_answer_ready` reopened

`on_answer_ready` (above) removed the user-visible *wait*, but unlocking `tasksStore.streaming` at the same moment as `'done'` reopened a concurrency hazard: a user could submit turn N+1 while turn N's `process_implicit_extraction()` / `process_working_state_update()` were still running. Both calls invoke `runtime.infer()` against `omlx_runtime_client.py`, which talks to a single oMLX instance (port 8000, one Gemma 4B model) — so turn N+1's `main_dispatch` call and turn N's still-running background hook call ended up contending for the same instance. Confirmed by direct timestamp cross-reference (turn N+1's submission falling inside turn N's still-open `working_state_start`→`working_state_end` window) across two independent live sessions; full investigation trail, including the ruled-out call-frequency and thermal-throttling hypotheses that preceded this finding, is in `sessions-log.md` §16.

**Fix, defense in depth — either layer alone is sufficient:**
- **Backend — `omlx_runtime_client.py`.** A module-level `threading.Lock` (not `asyncio.Lock`: the full call chain from `conversational_agent.run()` down to the runtime client is synchronous, dispatched via `asyncio.to_thread()` from `main.py`, so serialization has to hold across worker threads, not coroutines) brackets the HTTP call + SSE consumption inside `infer_stream()`. `infer()` delegates to `infer_stream()`, so it is covered without separate locking. A `label` parameter (`"main_dispatch"`, `"implicit_extraction"`, `"working_state"`) threads through from each call site for diagnostic correlation with the existing `_log_infer_throughput()` lines. A `RUNTIME_OVERLAP` warning logs if any call ever finds the lock already held — structurally, this should never fire once the lock is in place (a contending call blocks at `.acquire()` rather than reaching the check); it ships as a live tripwire, not an expected event.
- **Backend — `main.py`.** New `task_complete` SSE event (see updated table, §7.6), emitted on every terminal path — success and error alike — only after `await producer_task` resolves, i.e. only after both memory hooks have actually finished.
- **Frontend — `tasks.ts` / `ChatPanel.svelte` / `ResearchView.svelte`.** New `finalizing` store field, separate from `streaming` (`streaming` is unchanged and still drives token-visible UI state). `finalizing` starts `true` at submission and clears only on `task_complete`, with fail-safes on `error`, `[DONE]`, and dropped-connection paths so a missed event cannot permanently disable submission. **`finalizing` gates only the submit action** — `handleSubmit()`'s guard clause and the send/query button's `disabled` binding in both components. The compose textarea (`ChatPanel.svelte`) and query input (`ResearchView.svelte`) are never disabled by it and remain freely editable throughout, including during the post-`'done'` finalizing window; the attach button in `ChatPanel.svelte` is likewise ungated by `finalizing` (only by the pre-existing local `submitting` flag), since attaching a file is a compose-time action, not a submission. A first pass disabled the whole textarea for the finalizing window and swapped its placeholder to a "saving" message; this was corrected same-day after review — for a sub-30s window, a disabled send button (with a native `title` tooltip explaining why) was judged sufficient, and a disabled compose box was not. `streaming` retains its prior meaning and call sites unchanged.

**Net effect:** `process_implicit_extraction()` and `process_working_state_update()` are now guaranteed to run without contending against the next turn's `main_dispatch` call, enforced at two independent layers (backend lock, frontend gate) so that either one holding is sufficient defense in depth. Live-verified via a deliberately fast-paced session (turn N+1 submitted during turn N's `working_state` window): zero `RUNTIME_OVERLAP` warnings, and a visible serialization gap in the timestamps (turn N+1's `main_dispatch` call blocked ~27s at the lock before its own HTTP POST completed) — the expected shape for a working blocking mutex.

*Scope note.* This closes the confirmed concurrency bug and its UX side effect (premature input unlock) only. The investigation that led here started from a laptop-heat observation; thermal throttling was directly tested and explicitly *not* confirmed as the mechanism (throughput varied non-monotonically across live samples, falsifying simple throttling before any fix was built around it). No heat/thermal claim is made here beyond what was verified: no concurrent runtime calls, no premature UI unlock. See `sessions-log.md` §16 for the full ruled-out-hypothesis trail.

#### Process note — mount staleness (recurring pattern, 2026-06-28)

Context staleness from mount-time reads recurred across multiple files in this session: `main.py`, `ChatPanel.svelte`, `controller_agent.py`, and `episodic_extractor.py` each exhibited stale-context issues traceable to reading file or variable state at initialization rather than at use time. Each instance was a new occurrence of the pattern documented in §3.7 (persona-cache staleness), §8.8 Open Item 6 (database-path disambiguation), and §8.8 Open Item 9 (cache-read disambiguation) — not a new principle. The existing discipline — verify the mechanism from current on-disk source, not from earlier in-context descriptions — applied uniformly across all four files. No new architectural rule is warranted.

### 7.8 Chat History Persistence (2026-06-29)

Conversation history (`turns: Turn[]`) was previously local component state in `ChatPanel.svelte`. Because Conversations and Files are separate SvelteKit routes (`+page.svelte` files rendered into `+layout.svelte`'s `<slot />`), navigating between tabs unmounted and remounted `ChatPanel`, resetting `turns` to `[]` on every navigation.

**Fix:** new `$lib/stores/chatHistory.ts` exports `chatHistoryStore: writable<Turn[]>([])` and the `Turn` interface (moved from `ChatPanel.svelte`). `ChatPanel.svelte` reads and writes through `$chatHistoryStore` / `chatHistoryStore.update()` exclusively — no local `turns` variable remains. The store lives at module level and survives any number of route navigations, resetting only on full page reload (by design — `SESSION_ID` in `tasks.ts` has the same lifecycle).

**Open item:** `chatHistoryStore` has no programmatic clear/reset path. Only a full page reload empties it. Not yet addressed; flagged for live observation.

*Forward reference: durable, cross-session, searchable persistence of chat turns — a separate concern from this session-only store — shipped later as the Chat History Tab; see §12.*

### 7.9 File Browser — `type` Discriminator Fix & Generated Files Listing (2026-07-07)

*Numbering note:* the File Browser (`/files`, §7.2) previously had no
dedicated subsection in this document — only a one-line row in the §7.2
routes table. Given this, the `type`-field fix below is filed as its own
new numbered entry rather than shoehorned into an unrelated existing
section; the provenance-badge fix above (§7.3) had a natural existing home
and was handled as a sub-entry there instead — different treatment for two
genuinely different situations, not an inconsistency.

**Bug: undefined preview badge and dead ingest-footer gating.**
`FileBrowser.svelte`'s content pane has always keyed off `selectedFile.type`
— a badge (`{selectedFile.type === 'wiki' ? 'badge-success' :
'badge-warning'}`) and a footer that only renders raw-file-only ingest
controls when `selectedFile.type === 'raw'`. But `FileEntry` (both the
Pydantic model in `main.py` and the TypeScript interface in
`stores/files.ts`) never actually had a `type` field — `/files/raw` and
`/files/wiki` returned metadata with no type discriminator at all, so
`selectedFile.type` was always `undefined`: the badge rendered the literal
text "undefined" with the `badge-warning` fallback style, and the
raw-only ingest footer never rendered for any file, `.type === 'raw'`
being false for every entry. Discovered live this session by opening
`generated_files/water.md` (created the prior session, 2026-07-06 18:39,
still 0 bytes — see `sessions-log.md`) in the browser and observing the
broken badge directly.

**Fix.** `FileEntry.type: Literal["raw", "wiki", "generated"]` added to
both the backend model (`main.py`) and the frontend interface
(`stores/files.ts`). `_file_entry()` (`main.py`) now takes an explicit
`type` parameter, threaded through from each call site (`get_files_raw`
→ `"raw"`, `get_files_wiki` → `"wiki"`, `post_file_upload` → `"raw"`, and
the new `get_files_generated` below → `"generated"`) rather than being
inferred — no ambiguity about which directory a listing came from.

**Shipped alongside: Generated Files listing.** Files written by `file_op`
(§4.6, §4.4b) land in `mcp_server/file_ops.py`'s sandboxed
`generated_files/` directory (§14.7) but had no UI surface at all before
this session — `water.md`'s 0-byte state was only discoverable by direct
filesystem inspection. New `GET /files/generated` endpoint (`main.py`,
mirrors `/files/raw`/`/files/wiki`'s shape exactly) backed by a new
`_state.generated_dir` (defaults to `project_root/generated_files`,
overridable via `LOCALIST_GENERATED_DIR`), and a matching entry added to
`/files/content`'s `allowed_roots` sandbox check. Frontend: new
`generatedFiles`/`generatedLoading`/`generatedError` stores and
`loadGeneratedFiles()` in `stores/files.ts`, and a new "Generated Files"
section in `FileBrowser.svelte` (loaded on mount alongside raw/wiki),
giving the file browser three panes total.

**Live-verified:** `GET /files/generated` confirmed returning `water.md`
(0 bytes, `type: "generated"`) both before and after the backend restart
that shipped this fix (`logs/backend.log`, `GET /files/generated` calls
either side of the `10:20:37` restart); `GET /files/content` for
`water.md` confirmed serving correctly through the sandbox check.

**Test suite:** no dedicated backend test added for the `type` field or
the new endpoint in this pass — covered only by the existing
`FilesResponse`/`FileEntry` Pydantic validation (a missing `type` on
construction is a hard `ValidationError`, not a silent gap) and the live
`GET /files/generated` round trip above. Flagged here as a real gap, not
elided silently: add an explicit `test_get_files_generated` case
alongside the existing `/files/raw`/`/files/wiki` tests if this endpoint
grows more logic than a directory listing.


### 7.10 Desktop UI Direction "1a — Inline Provenance" Ported to Web (2026-07-13)

A desktop-app UI direction, designed and approved separately as an HTML/React click-through
reference (`design_handoff_desktop_ui/reference.dc.html` + accompanying `README.md`), was ported
into this SvelteKit app as a visual/structural pass — existing stores' data-fetching logic, backend
contracts, and SSE handling were explicitly out of scope. Full session narrative and rationale for
individual decisions: `sessions-log.md` §30. This subsection is the current-state reference.

**Design tokens (`app.css`).** New dark palette (`--bg: #121214`, `--bg-panel: #1a1a1d`, etc.), a
new `--accent-2` (logo gradient only), `color-mix()`-based `--accent-dim/-mid/-glow`, and a
`[data-theme="light"]` override block (the `theme` store/`data-theme` attribute mechanism already
existed; only the light-theme values were added). `--topbar-h` 44px, `--radius`/`--radius-lg`
8px/12px, `--sidebar-w` default 236px.

**Sidebar (`Sidebar.svelte`).** Two-tone CSS gradient logo mark (`.brand-mark`, no image asset);
20×20 mono-letter nav icons (C/M/F/S). Chat and Files nav rows expand their sub-lists in place on
click (local `chatHistoryExpanded`/`filesNavExpanded` state) rather than always rendering them.
Files' sub-list contains the Wiki/Raw/Generated listing, upload, and per-file ingest that used to
live in `FileBrowser.svelte` — see §7.11. New `$lib/stores/sidebar.ts` (`sidebarWidth`,
`sidebarCollapsed`, both `localStorage`-persisted) backs a drag-to-resize divider (180–320px,
collapses fully below a 120px threshold) and the sidebar footer's theme-toggle switch.
`+layout.svelte` applies `sidebarWidth`/`sidebarCollapsed` to `#app-shell`'s `grid-template-columns`
directly via `document.getElementById('app-shell')` (necessary because `#app-shell` is defined in
`app.html`, outside the component tree `+layout.svelte` renders into) — animating between two fixed-
length grid tracks this way needs no `@property` registration, unlike animating the `--sidebar-w`
custom property value itself would have.

**Appbar (`StatusBar.svelte`).** Single consolidated chip (green dot + active inference-engine
name — `Ollama`/`oMLX`, not the model id), shown only on the Chat screen; a separate
"N pending" chip shown only on Memory. New sidebar show/hide toggle button at the start of the bar.
Screen title now derives from `$page.url.pathname` rather than the component's previously-unused
`<slot />`. See §7.6 for what this replaced.

**Chat (`ChatPanel.svelte`).** The always-visible provenance bar (§7.3) is now collapsed by default:
a single `prov-toggle` pill (priority label + chevron) per completed assistant turn, expanding on
click to reveal the same tool/episodic/grounded/source chips §7.3 already documents — same
`metadata`/`sources` data and `p3Provenance()` labeling, purely a disclosure restructuring. Per-turn
expand state is a local `expandedProv` map keyed by `task_id` (falling back to `timestamp`).

**Memory (`EpisodesPanel.svelte`, `episodes.ts`).** `TYPE_COLORS` for `preference`/`decision`/
`workflow`/`correction` now reference `var(--accent-dim/mid)` / success / warning / error tokens
instead of bespoke hex triples. `fact`/`relationship`/`context` keep their pre-existing bespoke hex
colors — not covered by the design handoff, a known gap. Active filter-pill state is now solid
`--accent` background + white text; the pre-existing amber-tinted `Pending` chip's distinct active
state was intentionally preserved rather than unified into the same treatment.

**Settings.** Restyled as stacked cards. Runtime Backend segmented control
(`RUNTIME_BACKENDS`/`RUNTIME_BACKEND_LABELS`/`runtimeBackendLabel` in `model.ts`) drives the appbar
chip's label. **Live-wired as of §16.6 (2026-07-15)** — clicking a backend other than the active one
now calls `switchRuntimeBackend()` (a new `runtimeBackendSwitch.ts` store) against the real
`POST /settings/runtime-backend`, gated by a `confirm()` dialog; a no-op guard skips the confirm/
switch when the clicked backend is already active. The real active backend is synced from
`GET /health`'s new `backend` field (`model.ts`'s `health.subscribe(...)`), not just read from
`localStorage` — the browser's cached value is now only a paint-before-first-poll placeholder. The
former read-only "Chat Model" card is now a `<select>` populated from `fetchBackendModels()` for
whichever backend is currently selected in the segmented control (independent of which one is
actually active, so a different backend's models can be previewed before switching to it);
`onchange` calls `pinChatModel()` against `POST /settings/runtime-backend/{backend}/chat-model`. The
free-text "Embedding model ID" field (and the rest of the by-then-empty "Model Configuration" card)
was deleted — confirmed inert for every backend per §33/§34. New Streaming-responses /
Episodic-write-approval toggles are UI-only placeholders with no backing endpoint — flagged in the
code as such.

**Corpus Embeddings (2026-07-17).** New card directly below Runtime Backend, wired to the real
`POST /memory/reembed` (§16.4) via a new `reembedCorpus.ts` store — not a placeholder. A
"Re-embed Corpus Now" button, gated by the same `confirm()`-dialog pattern as the Runtime Backend
switch, calls `reembed_corpus()` and blocks (single `asyncio.to_thread` call, no progress
callback) until every wiki/raw document has been re-embedded; an indeterminate spinner covers the
wait, matching the Runtime Backend card's loading treatment. A `corpus_stale` badge — sourced from
the new `corpus_stale` field on `GET /memory/stats`, fetched once on mount and refreshed after a
re-embed completes — reads "Corpus embeddings out of date — re-ranking is running keyword-only"
when `MemoryManager._corpus_stale` is set. On success the card shows "Re-embedded X of Y
documents."; on failure it shows `reembedError` in `var(--error)`, same as the Runtime Backend
card's error paragraph.

**Updated 2026-10-18 (§16.23): renamed "Re-embed Memory".**
- The button is now "Re-embed Memory Now". It still calls `POST /memory/reembed`, which now covers
  wiki/raw documents, chat history and episodes. Previously chat history was never re-embedded
  from the UI, since nothing called `POST /memory/reembed-chat-turns`.
- A second stale badge, sourced from `GET /memory/stats`'s `chat_turns_stale`, reads "Chat history
  embeddings out of date — history search is running keyword-only." Episodes have no stale flag,
  so no badge.
- The result line is per store: "Re-embedded Documents X/Y · Chat history X/Y · Episodes X/Y."
  It's followed by the calibration summary.
- When any store returns `failed_ids`, a `var(--warning)` paragraph gives the failed count per
  store and says that running it again redoes only the remaining items.
- `reembedCorpus.ts` gained `ReembedStoreCounts`. The response's new fields are optional, so an
  older backend's corpus-only response still parses.

**Settings startup race (2026-10-18).**

*Problem.* The packaged app opens its window at the same time as it starts the backend sidecar.
The Settings page's six loaders (retention, memory stats, news preferences, assistant name, GitHub
pins, API key status) fetch once when the page mounts, with no retry. When Settings opened before
the sidecar was listening, every fetch failed silently. The cards kept their defaults ("Not set" on
every API key, empty news and GitHub fields), which looked like the `.env` had been wiped, until
the page was reopened. Seen live on the rebuilt v0.1.2 app. The chat-model and embedding-model
dropdowns fetch the same way, and so does the root layout's assistant name.

*Fix.*
- `stores/server.ts` gains `backendReady()`, a promise that resolves once `health.ever_ok` is set,
  i.e. once `GET /api/health` has succeeded. It resolves immediately after that, so later
  navigation costs nothing.
- The Settings loaders, both model-dropdown fetches (keyed on a primitive `backendUp`, so they
  don't re-run on every 15s poll) and the layout's `loadAssistantName()` all wait on it.
- On the first health response, Settings also syncs the previewed backend (`selectedUiBackend`) to
  the real active one. This is skipped if the user has already picked one.
- While waiting, the page shows "Waiting for the Localist backend to start…". Once
  `startup_grace_over` is set, the note turns into a `var(--warning)` "still hasn't answered — check
  that the backend is running" message, and the page keeps waiting.

*Two live-test corrections.* Both were caught in dev with Safari against a backend started late,
not by `npm run check`:
1. The first version also released `backendReady()` when the 20s grace ran out. A backend that
   answered at about 25s then got every fetch-once loader firing at it while it was still down, which
   is the original bug, only later. Fixed so it releases on `ever_ok` only.
2. After the grace, health polling dropped to 15s, so loading lagged up to 15s behind a slow
   backend. The 2s startup polling now continues until the first answer (§16.21 updated).

*Verified live.*
- Dev UI, backend down: the waiting note is shown.
- Backend started about 25s later, no reload: the warning variant is shown, then every card filled
  in within about 4s of the backend coming up. That covers all three API keys "(configured)",
  retention, assistant name, news (us / Oceanside / 3 topics), GitHub pins and the chat-model list.
- There's no frontend test runner, so this is a manual check. `npm run check` is clean.

*Open items.*
- **Closed 2026-10-19 (below):** the Episodes page's `loadEpisodeTurns()` has the same fetch-once
  shape and isn't gated.
- **Closed 2026-10-19 (Chat Model dropdown, below):** the chat-model dropdown shows "Select a
  model…" instead of the pinned model. `chatModel` is read from `modelConfig.chat_model`, which
  nothing ever populates from health, since only `backend` is synced. This predates this change.

**Episodes, Memory and layout startup race (2026-10-19).**

*Problem.* The Settings fix above left other fetch-once loaders ungated. A live check (dev UI with
the backend started about 25s late) listed every proxied request that failed while the backend was
down. Besides the Episodes page, it found loaders mounted in the root layout, so they misfire on
every launch whatever page opens first:
- `/episodes`: `loadEpisodeTurns()` (page) and `loadConversationsList()` (`EpisodeFilterPane`).
- `/memory`: `EpisodesPanel`'s `loadEpisodes()`, `refreshPendingCount()` and
  `refreshAllEpisodesTotal()`.
- Sidebar: `refreshPendingCount()`, the Memory nav badge.
- `PreviewsPanel`: the three Live Feed previews (news brief, GitHub watch, Hacker News). In the
  packaged app this left the Live Feed empty after a cold launch.

The sidebar's file lists already go through `loadWithRetry()` and recover on their own, so they're
unchanged. `/agents` is polled, so it recovers too.

*Fix.*
- Each loader above now waits on `backendReady()`.
- The waiting note is now a shared `BackendWaitingNote.svelte` (`subject` prop for the noun, and
  `padded` for pages without a padded content column). Settings uses it in place of its inline
  copy. `/episodes` and `/memory` show it above their content.

*Verified live.* Dev UI on a second Vite, proxied to a port that a TCP forwarder to the backend
opened only after the 20s grace. With the backend down, the note showed, then the warning variant.
After a reload, the Vite proxy log showed no Episodes, Memory badge or preview requests, only
`/health`, `/agents` and the retried file lists. Once the forwarder opened, with no reload, the
`/episodes` list and filter, the Live Feed, the Memory badge, and `/memory`'s list and total all
filled in (checked by hand in Safari). `npm run check` is clean.

**Sidebar file lists startup race (2026-12-08).**

*Problem.* The 2026-10-19 fix above left the sidebar's WIKI, RAW and GENERATED lists on
`loadWithRetry()` alone: 5 attempts, 500 ms apart. A refused connection fails at once, so that
budget runs out about 2s after launch. In the v0.1.9 app, a launch from closed showed "Load failed"
with Retry on all three lists, and Retry then worked. `backend.log` for that launch shows why: the
backend doesn't open port 8001 until the lifespan's prompt-cache warm-up finishes, and that
warm-up took 7,043 ms because Ollama had to load `gemma4:12b-mlx` from cold. With a 1-minute
keep-alive, the model is never still loaded at launch. The port opened 9s after the process
started.

*Fix* (`Sidebar.svelte`):
- The three lists now wait on `backendReady()` before `loadWithRetry()` runs. The retries stay, for
  a backend that answers health but fails a list call briefly.
- While waiting, the three loading flags are set, so the lists read "Loading…" rather than an empty
  0-file list. The chat panel's wiki list shares `wikiLoading`, so it also reads "Loading…" then.
- The wait is capped at `FILE_LIST_WAIT_MS` (30s). `backendReady()` never resolves for a backend
  that never answers, and without the cap the lists would stay on "Loading…" forever. Past the cap
  the lists try anyway and end in "Load failed" with Retry, as before.

*Verified.* `npm run check` is clean. Checked by the user in the v0.1.9 draft DMG (ebffbf4,
2026-12-08): after a launch from closed the lists read "Loading…", then fill in with no Retry.

*Open item.* Running the warm-up in the background would open the port about 7s sooner for every
startup-gated loader. Not done, because it changes when the prompt cache is ready for the first
message.

**Chat Model dropdown shows the model in use (2026-10-19, §16.24).**
- The selected value is `$health.chat_model` for the active backend, so a poll-time recovery
  (§16.22) shows without reopening Settings. A previewed backend uses the `chat_model` returned by
  `GET /settings/runtime-backend/{backend}/models`.
- `fetchBackendModels()` now returns `{models, chatModel, chatModelSource}`. The Embedding Model
  card takes only `models`.
- A model the backend doesn't list shows as "<id> (not found on this backend)" rather than "Select a
  model…".
- When `chat_model_source` is `override`, a `var(--warning)` hint says `LOCALIST_CHAT_MODEL` in
  `.env` overrides the pick for every backend. Without it, a per-backend pick just snapped back.
- A pick is not optimistic. After `pinChatModel()`, the card calls `checkHealth()` if the backend is
  active, re-reads the models endpoint, and puts the `<select>` back on whatever the backend now
  resolves. That also covers a failed pin.
- Removed as dead code: `ModelState.chat_model`/`embedding_model` and the unused
  `activeModelName`/`modelLabel` stores. `activeModelName` was the first listed model, not the one
  in use.
- Verified live: see §16.24.

**Embedder after a backend switch (2026-10-19, §16.25).**
- The runtime switch can now move, or keep, the embedding source. A non-fatal note from the switch
  (`embedding_warning` when the target's embedding pin isn't served, or the `.env`-write `warning`)
  shows in `var(--warning)` under the Runtime Backend control, from a new
  `runtimeBackendSwitchWarning` store. It's cleared at the start of each switch.
- `HealthState` gains `active_embedding_backend`. The Embeddings health badge's tooltip appends
  "via <backend>" when embeddings still come from the backend that was active before the switch.
- Verified live in Safari: see §16.25.

**Re-embed Memory with per-model vectors (2026-10-19, §16.26).** Re-embedding now fills only items
with no vector for the active model, and vectors are kept per model.
- The result line reads e.g. "Documents: 3 of 3 embedded, 38 already current · Chat history: up to
  date · Episodes: up to date." It falls back to the old "X/Y" when an older backend omits
  `already_current`.
- `ReembedStoreCounts` and `ReembedCorpusResponse` (`reembedCorpus.ts`) gain an optional
  `already_current`.
- The card copy and confirm dialog say that switching back to a model you've used before needs
  nothing, and that the button is only needed after switching to a model that hasn't embedded
  everything yet.
- The failure warning drops "still use the previous embeddings", since failed items are now empty
  rather than holding another model's vector.
- Not checked visually in a browser this pass. The backend responses it formats were verified live
  (§16.26), and `npm run check` is clean.

**Embedding Model card for both backends (2026-10-19, §16.27).** This supersedes the Ollama-only
scoping from 2026-09-05 (below).
- The card shows for the active backend (`$modelConfig.backend`) and is titled "Embedding Model —
  oMLX" or "— Ollama".
- `refreshEmbeddingModels()` fetches that backend's models and splits them into "Embedding models"
  (ids containing `embed`) and "Other models" `<optgroup>`s.
- The hint names the backend's endpoint and explains per-backend choices and per-model vectors.
- A `var(--warning)` note says when embeddings still come from the other backend
  (`active_embedding_backend` ≠ the active backend).
- Verified live in Safari (§16.27): picking embeddinggemma on oMLX calibrated it and moved the
  badge off "keyword fallback"; switching to Ollama retitled the card with nomic selected.

**Embedding Model (2026-09-05, §16.14).** New card directly below Chat Model, shown only when
`$modelConfig.backend === 'ollama'` (the real active backend, not the Chat Model card's preview-only
`selectedUiBackend` — an embedding-model switch always targets whichever backend is actually live).
A `<select>` sourced from the same `fetchBackendModels()` used by Chat Model, `onchange` calling a
new `embeddingModelSwitch.ts` store's `setEmbeddingModel()` against `POST /settings/embedding-model`.
Closes the gap the "Embedding model ID" field's 2026-07-15 deletion above left open — that field was
removed for being inert everywhere; this replacement is wired to a real, working backend path (tier
1 of §16.4's precedence) and was specifically motivated by the packaged Tauri desktop build, whose
base-only PyInstaller freeze has no MLX `EmbeddingEngine` available at all, leaving Ollama's
`/api/embed` as the only local-embedding option that build can offer. Selected value reflects a new
`embedding_model` field on `GET /health` (there was previously no GET surface for the configured
value, only the boolean `embed_model_found`). oMLX is left out of the UI for this
pass, per its documented backend-side gap (§16.4).

**Episode Browsing — Superseded filter + total count (2026-09-05).** `EpisodesPanel.svelte` gained a
"Superseded" filter chip alongside the existing All/type/Pending/Retracted chips, and a total-episode
count (`allEpisodesTotal` in `episodes.ts`, sourced from `GET /memory/episodes?status=all&limit=1`)
shown next to the panel title regardless of the active filter. Motivated by a support case where a
user migrating their SQLite DB into the desktop build saw only 3 (of 68) episodes and suspected data
loss on transfer — the data had transferred completely; the UI simply had no way to see anything
outside the default `status=active` filter, and no chip at all for the `superseded` status
(`_supersede_existing()`'s normal fact-replacement lifecycle, not an error state). No backend change
needed — `status=superseded`/`status=all` already existed on `GET /memory/episodes`.

**Files.** See §7.11.

**Verification posture.** `npm run check` and a production `npm run build` both clean throughout.
No browser-automation tool is available in this environment; verification was structural (SSR HTML
diffed for expected markup against a live backend) rather than a rendered visual/pixel check —
explicitly flagged as a limitation, not asserted as a full visual pass.

**Open items:**
- `fact`/`relationship`/`context` episode-type colors don't participate in the token system.
- `agents.ts`'s `loadAgents()` polling is now unconsumed by any component (the agents chip/popover
  it fed no longer exists in the UI) — not removed this session.
- No live human browser/visual QA pass has been performed as of this writing.

### 7.11 File Browser Restructure: Sidebar-Driven Listing, Download, and Two-Step Delete (2026-07-13)

Continuation of §7.10's Files change, with two new real capabilities added in the same session.
Full narrative: `sessions-log.md` §31.

**Structure.** `FileBrowser.svelte` is now a full-width preview-only pane. Wiki/Raw/Generated
listing, upload, and per-file ingest live in `Sidebar.svelte`'s expandable Files sub-nav instead —
each group independently collapsible, all expanded by default. Selection state moved to a new
`$lib/stores/fileSelection.ts` (`selectedFile`, `fileContent`, `fileContentLoading`,
`fileContentError`, `selectFile()`, `closeFile()`), shared between the sidebar (selection UI) and
`FileBrowser.svelte` (preview rendering) — previously this was local component state inside
`FileBrowser.svelte` alone.

**New endpoint — `GET /files/download`.** Returns a `FileResponse` with an explicit
`Content-Disposition: attachment` header and a `mimetypes.guess_type()`-derived media type, so the
browser performs a real download (Safari's Downloads queue, specifically) rather than navigating to
raw content the way `GET /files/content`'s JSON response would. Gated by the same raw/wiki/generated
allowed-roots check as `/files/content`, but using `Path.is_relative_to()` rather than those
endpoints' string-prefix check (`str(target).startswith(str(root))`) — the prefix check is
vulnerable to a sibling-directory bypass (an allowed root of `/data/wiki` also matches
`/data/wiki_evil`); `/files/content` and `/files/upload` still use the older, narrower check
(flagged as an open item below, not fixed in this pass). Frontend: a plain `<a
href=".../files/download?path=..." download="filename">` in `FileBrowser.svelte`'s footer for
`type === 'generated'` files — no blob/JS handling; the anchor's `download` attribute plus the
response header alone trigger the native download.

**New endpoint — `DELETE /files`.** Same `is_relative_to()`-gated path check. Unlinks the file and
calls `MemoryManager.remove_document()` to purge any `document_index` row for that path — a no-op
for generated files (never indexed), necessary for raw/wiki so a deleted file doesn't linger in RAG
retrieval. Frontend: every sidebar file row gets a trash-icon button. First click swaps that row in
place for an inline `Delete "<filename>"?` / Confirm / Cancel prompt (`confirmDeletePath` local
state in `Sidebar.svelte`) — a two-step confirmation by design requirement, using the app's existing
inline-review pattern (cf. the wiki diff apply/discard flow, §17) rather than a browser-native
`confirm()` dialog. Confirming refreshes the affected list and closes the preview pane if the
deleted file was open.

**Verification.** Both endpoints exercised directly against the running backend: correct headers
and byte-identical content for download; real throwaway files created and deleted for the delete
path, confirmed removed from disk; a path-traversal attempt (`/etc/passwd` / `/etc/hosts`) 403s on
both. Each check repeated through the Vite dev server's `/api` proxy — the actual path the browser
UI uses — not just direct-to-backend, to rule out a proxy-layer discrepancy.

**Test suite.** No backend unit tests added for either endpoint — covered only by the live-request
verification above, following the same precedent set by §7.9's `GET /files/generated` (which also
shipped without dedicated tests). Flagged as a real gap.

**Open items:**
- No backend test coverage for `/files/download` or `DELETE /files`.
- `/files/content` and `/files/upload`'s path-containment checks remain on the older, narrower
  string-prefix pattern — not fixed in this pass, worth a consistency sweep later.

### 7.12 Math Rendering (KaTeX) in `MarkdownRenderer.svelte` (2026-07-18)

Live use surfaced literal LaTeX source (e.g. `$\rightarrow$`, quote-escape commands) appearing
verbatim in assistant replies instead of the symbols they encode. Investigation (full trail:
`sessions-log.md` §41) traced the entire backend prompt-assembly path — user-profile injection,
episodic memory, `PromptBuilder`'s slot rendering — and found no formatting bug there; the model
itself emits real LaTeX/MathJax source (`\rightarrow` is the standard command for →, wrapped in
`$...$` inline-math delimiters) because its training data biases arrow/symbol notation toward math
mode even in plain prose. This only surfaces as broken text because `MarkdownRenderer.svelte`
renders CommonMark, not KaTeX/MathJax — the delimiters previously passed through uninterpreted.
Since model output can't be controlled from this side, the fix is scoped entirely to the renderer.

**Fix.** `katex` (0.18.0) added as `localist-ui`'s first runtime dependency — a deliberate,
documented exception to this file's previous "no third-party deps" design comment, not a silent
violation of it. `katex/dist/katex.min.css` is imported once at the top of the component; Vite
bundles KaTeX's font files as hashed static assets, so there is no CDN dependency (consistent with
the project's local-first constraint).

`inlineFormat()` extracts math spans to placeholder tokens *before* the existing bold/italic/
code/link regexes run, then swaps in the real KaTeX HTML at the end — otherwise KaTeX's own markup
(full of literal `< > " '`) would get mangled by the later substitutions. Tokens use a
Private-Use-Area sentinel (`U+E000`) that survives `escape()` untouched and can't collide with
anything the other regexes match. A new `renderMath()` helper wraps `katex.renderToString()` with
`throwOnError: false, trust: false`; on any unexpected exception it falls back to the literal
source, so malformed LaTeX degrades to an inline KaTeX error span rather than breaking the render.

**Currency disambiguation.** `$$…$$` is always treated as display math — plain prose never doubles
dollar signs like that. Single `$…$` is only treated as inline math when its content contains a
backslash command, which covers every LaTeX symbol a model emits this way (`\rightarrow`,
quote/accent commands, `\alpha`, …) while leaving plain currency mentions (`$5`, `$10 total`)
completely untouched.

**Known gap.** No change to the pre-existing per-line paragraph architecture — a `$$...$$` display
block spanning multiple lines within one paragraph won't be recognized, since paragraph lines are
still formatted independently (§ design predates this change). Accepted rather than fixed: the
reported symptom is always single-line inline math embedded in prose, not multi-line display blocks.

**Verification.** `npm run check` (0 errors) and `npm run build` (succeeds, KaTeX assets bundle
correctly) both clean. A standalone Node smoke test against the real `katex` package confirmed
`$\rightarrow$` renders to a proper `→` glyph, `$5 and $10 total` passes through unchanged, and a
malformed math span degrades to an inline error span without crashing. No browser-automation tool
was available to screenshot the live UI directly (same limitation noted at §7.3, §7.10) — but the
user live-confirmed it afterward with a real chat transcript showing LORA's own
`Request → Tool/Vault Search → Grounding against Local Truth → Cited Response → Memory Update`
summary rendering with actual `→` glyphs instead of literal `$\rightarrow$` text.

### 7.13 Chart Rendering (`ChartRenderer.svelte`) (2026-07-20)

New `ChartRenderer.svelte` renders `turn.metadata.chart.chart_config` (bar/line/pie) via Chart.js —
`chart.js` added as this UI's second runtime dependency after KaTeX (§7.12), same "deliberate,
documented exception" posture. Full design (schema, color-token choice, wiring position, and the
end-to-end live verification against the real running stack) lives at §14.8, the `generate_chart`
MCP tool's own section, not duplicated here — this UI-side piece is the last of six steps in that
feature, not a standalone one. In short: `Task.metadata`/`Turn.metadata` gained an optional `chart`
field (§4.4a's `ChartArtifact`), inherited by the existing provenance-sync plumbing with no
pass-through code changes; the component reads this app's own CSS custom properties for series
colors rather than a separate palette, so charts track the live theme like every other surface; and
it's wired into `ChatPanel.svelte` right after the provenance-bar block (§7.3).

### 7.14 Daily News Brief UI: Header Button Retired in Favor of a Right-Side "Previews" Tab (2026-07-22)

Full feature design (data model, preferences endpoints, brief-generation/caching endpoints, rate-limit
budget, and the working-memory/`conversation_log` seeding fix) lives at `docs/daily-news-brief-plan.md`
(§6, §11) — not duplicated here. This section covers only the UI surface, which went through two
live-bug-driven revisions the same day it first shipped.

**Settings — two real bugs found via live use, not code review:**
- The "Local area" text input (`settings/+page.svelte`) had no `autocomplete` attribute, so Chrome/
  Safari's address-autofill heuristics (triggered by the nearby "Home country" field + a "city"-shaped
  label/placeholder) offered the user's real saved addresses in a native dropdown. Fixed with
  `autocomplete="off"`.
- A second, more serious bug survived that first fix: typing in the field was effectively disabled
  entirely, not just the autofill-selection case. Root-caused by compiling a minimal repro of the
  page's actual pattern with the real Svelte 4 compiler and reading the generated output directly
  (not guessed from behavior alone): a `$: { homeCountryInput = $newsPreferences.home_country; ... }`
  reactive block mixed a store-subscription read with variables that were also `bind:value` targets.
  Svelte's compiled `input` event handler for a two-way-bound variable invalidates *both* that
  variable and any store subscription read in the same reactive block — so every keystroke
  re-triggered the block, which immediately snapped the field back to the stale store value on the
  next tick. This is a general Svelte pitfall (mixing store-derived reactive assignment with
  `bind:value` in one block), not specific to this field. Fixed by deleting the reactive block
  entirely and replacing it with a one-time imperative sync inside `onMount`'s
  `loadNewsPreferences().then(...)` — local form state is meant to be freely editable until an
  explicit Save, so a continuous reactive mirror was never the right tool here.

**UI redesign — hover popover replaced by a persistent right-side tab.** The original build put a
📰 header button in `StatusBar.svelte` next to the runtime-backend chip, with a hover popover showing
a cosmetic progressive-reveal preview. Live use (a screenshot from the user) showed the popover was too
small and truncated real headlines. Rather than resize a popover, the preview content was relocated
into a new persistent, collapsible right-side panel:
- `$lib/stores/previewsPanel.ts` — a `previewsPanelCollapsed` writable, localStorage-persisted
  (`lora-previews-panel-collapsed`), defaulting to collapsed. Deliberately simpler than `sidebar.ts`
  (§7.10): two fixed widths (`--previews-w-collapsed: 40px` / `--previews-w: 320px` in `app.css`), no
  drag-resize, since nothing asked for one.
- `#app-shell`'s CSS grid gained a third column (`app.css`, `+layout.svelte`) sized the same way the
  sidebar's column already is — the existing `grid-template-columns` transition on `#app-shell` applies
  to this column for free, so expand/collapse animates consistently with the sidebar.
- `PreviewsPanel.svelte` (new) — collapsed state renders a slim always-visible vertical tab
  (`writing-mode: vertical-rl`) that expands on click; expanded state renders a header plus a
  scrollable stack of "blob blocks." The Daily News Brief block shows up to 3 full article
  title+source links per section (World/National/Local/topics), not the popover's one-truncated-line
  summary — confirmed live by the user clicking an article link and having it open correctly in a new
  Safari tab. Two further blocks, **GitHub** and **Hacker News**, are reserved layout only (`Coming
  soon` badge, no live data) per explicit instruction to scope the multi-block layout now and wire
  real daily-update APIs into it later.
- The 📰 header button was removed from `StatusBar.svelte` entirely (its hover-popover CSS and
  progressive-reveal timer went with it) — the only remaining trigger is a single underlined text
  link inside the panel's News block, reading "Daily News Brief Refresh," calling the same
  `openNewsBrief()`/navigate-to-conversation flow the old button used.

Verified via `svelte-check`/`vite build` only (0 errors/warnings both times across all three
revisions) — same no-frontend-test-framework posture as §20.9. No automated browser click-through was
possible in this environment (no `chromium-cli`/Playwright/Puppeteer installed); the user performed the
real interactive verification themselves (Safari, real article links).

### 7.15 Live Feed Refresh Not Populating the Panel Live (2026-07-23)

Live use surfaced a gap §7.14's redesign didn't catch: clicking "Daily News Brief Refresh" correctly
populated a new chat conversation, but the Live Feed panel itself stayed stale until a full browser
reload.

`PreviewsPanel.svelte`'s `handleOpenBrief()` awaited `openNewsBrief()` (`POST /news/brief/open`) and
navigated to the new conversation, but never re-touched the `newsBriefPreview` store that actually
backs the panel's rendered article list — that store is populated exactly once, in `onMount`
(`fetchNewsBriefPreview()`). Because `PreviewsPanel.svelte` lives in `+layout.svelte`, it persists
across the `goto()` navigation instead of remounting, so `onMount` never refires on a client-side route
change; only a full page reload re-ran it. The backend side was already correct — `/news/brief/open`
(`main.py:2303`) writes the fresh sections into `news_brief_cache` before it responds, so `GET
/news/brief/preview` was already serving current data. Nothing client-side was asking for it again.

Fixed by having `handleOpenBrief()` call `fetchNewsBriefPreview()` immediately after `openNewsBrief()`
resolves, before navigating away (`PreviewsPanel.svelte:21-29`) — no backend change needed. Verified via
`svelte-check` (0 errors).

### 7.16 Send a Single Live Feed Article to Chat for a Detailed Summary (2026-07-23)

An "Ask about this" button next to each Live Feed article sends just that one story into the currently
open conversation and prompts the model to look up more detail on it specifically, rather than making
the user retype the headline into chat. Backend `news_search` tool changes (the new `url` pin param)
are covered at §14.10, not duplicated here; this section covers only the UI/dispatch surface.

Built entirely on existing plumbing rather than new endpoints: Planner's Priority 3-news routing (§4.2)
is pure keyword match, so an instruction containing "news" already routes to `news_search` — the
synthetic instruction (`Tell me more about this news story: "<title>"`) is worded to guarantee this,
load-bearing, not cosmetic. `MCPToolDispatcher._derive_initial_query()` (§14.3) already prefers
`context["web_search_queries"][0]` over deriving a query from instruction text, giving a ready-made hook
to force the exact article title as the query rather than trusting the model's phrasing.
`currentConversationId` always holds a value, so there's always a target conversation — no
new-conversation branch needed.

`PreviewsPanel.svelte`'s `handleAskAboutArticle()` mirrors `ChatPanel.svelte`'s `handleSubmit()` pattern
(read `currentConversationId`/`isFirstTurnOfConversation`, push an optimistic user turn + empty
assistant turn into `chatHistoryStore` under one `task_id`, call `submitTask()`) rather than
`files.ts`'s `ingestFile()` pattern, which duplicates its own SSE parsing and only backfills chat
history once a task fully completes — the user is expected to watch this stream in live, not land on it
after the fact. `ChatPanel`'s existing reactive block already patches any task's assistant turn live
regardless of which component called `submitTask()`, so nothing in `ChatPanel.svelte` itself needed to
change. `submitTask()` is called with `context = { web_search_queries: [title], news_article_url: url }`
— the second key is new, consumed only by §14.10's pinning logic. After submitting, the handler
navigates to `/conversation/<id>` since there's no root route in this app (only `conversation/[id]`
mounts `ChatPanel`) — so a user elsewhere (e.g. Settings) still lands somewhere they can watch the reply
arrive.

The button itself is a small hover-revealed control per article, deliberately separate from the
existing `<a>` that opens the source URL in a new tab — chosen over converting that link into a
click-then-popover menu, so the pre-existing single-click-opens-source behavior stays untouched.

Verified via `npm run check` (0 errors). Live NewsAPI click-through not yet performed.

### 7.17 Settings "Local Area" Save Silently Gated by an Incomplete Topics Selection (2026-07-23)

A reported "the city field won't stick, it keeps showing Seattle" turned out to have no bug anywhere in
the actual persistence pipeline (frontend store → `PUT /news/preferences` → SQLite `news_preferences`
row → `GET /news/preferences` — confirmed no caching, no mismatch, no hardcoded default). The real cause
was UX: `main.py`'s `PUT /news/preferences` requires exactly 3 topics on every request (422 otherwise) —
a genuine backend contract — and `settings/+page.svelte` mirrored that gate but only surfaced it as a
small error *after* a click. A user who had never completed the one-time topic selection would have
every city-only save attempt silently fail, leaving the field empty — which then displays its own
`placeholder="Seattle"` hint, easily mistaken for a stuck real value.

Fixed, keeping the backend contract unchanged (the user chose this over decoupling city saves from the
topics requirement, which would have needed a backend change): the Save button is now `disabled`
whenever `selectedTopics.length !== 3`, with a persistent inline hint visible before any click
explaining the two are saved together in one request; the placeholder changed from `"Seattle"` to `"e.g.
Seattle"`; and the success message now echoes the actual saved city back
(`Saved — Local area set to "X".`). Verified via `npm run check` (0 errors); user tested and confirmed
live.

### 7.18 "Daily News Brief Refresh" No Longer Opens a Chat Conversation (2026-07-24)

Since §7.16 shipped the per-article "Ask about this" button, dumping the *entire* brief into a new Chat
Conversation on every "Daily News Brief Refresh" click had become redundant — a user who wants to
discuss a specific story now clicks that story directly, so auto-populating the chat transcript with
every headline was, per live feedback, "just noise without context."

`POST /news/brief/open` (`main.py`) previously wrote two `chat_turns` rows (a synthetic user instruction
+ the full brief markdown as the assistant reply, backing the visible Chat Conversation history) and,
when a `session_id` was supplied, also seeded `conversation_log` (Slot 6 working memory) with the same
exchange so a same-session follow-up question had brief content in context. Both writes are removed.
The endpoint now does exactly one thing: regenerate the brief and overwrite `news_brief_cache` (still not
idempotent within a day, same "Refresh means refresh" rationale as §7.14/§7.15) so `GET
/news/brief/preview` reflects it. `NewsBriefOpenRequest` (the `session_id` payload) and
`_NEWS_BRIEF_USER_INSTRUCTION` were deleted as dead code; `NewsBriefOpenResponse` now returns
`{"success": true}` instead of a `conversation_id`, since no conversation is created.

Frontend: `newsBrief.ts`'s `openNewsBrief()` returns a plain `boolean` instead of a `conversation_id`,
and posts with no body (the `SESSION_ID` payload is gone). `PreviewsPanel.svelte`'s `handleOpenBrief()`
still calls `fetchNewsBriefPreview()` after a successful refresh (§7.15's fix, still needed since the
panel's store only populates once on mount) but no longer calls `goto()` — the click now stays on
whatever page the user was on, since there is no conversation to navigate to. `handleAskAboutArticle()`
(§7.16, per-article chat) is unaffected — it never wrote to `chat_turns` directly and still runs through
the normal `submitTask()` pipeline. Backend regression tests updated in
`tests/api/test_feed_endpoints.py`'s `TestBriefOpen` to assert `chat_turns`/`conversation_log` stay
empty across a refresh. Verified via `pytest tests/` (1160 passed) and `npm run check` (0 errors).

### 7.19 Collapsed the Duplicative World/National Sections into One "Top Stories" Section (2026-07-24)

`docs/daily-news-brief-plan.md` §2 flagged this live during the feature's original build (2026-07-22)
and shipped it anyway as a documented "known limitation": NewsAPI's top-headlines endpoint has no
"world" category, so the World section's `category=general` call (no `country` param) returned the same
US-outlet results as the National section's `country=home_country` call for a US `home_country` —
two calls, one set of headlines, shown twice under different labels. Live use in the Live Feed panel
surfaced this as a real, reported redundancy rather than an acceptable tradeoff.

Fixed in `backend/news_brief.py`'s `build_brief()`: the World and National calls are replaced with one
call, section key `top_stories` / label "Top Stories", using the same params National always used
(`{"country": home_country}`) — i.e. the World call was simply dropped, not replaced with something new,
since National's country-anchored query was already the more meaningful of the two. Cuts a brief with
all 3 topics selected from 6 NewsAPI calls to 5. `PreviewsPanel.svelte` needed no change — the Live Feed
panel renders sections generically by `section.label`/`section.key` from the backend response, no
per-section frontend logic existed to update. `settings/+page.svelte`'s Daily News Brief card description
updated to describe "Top Stories" instead of "World and National." Backend tests in
`tests/tools/test_news_brief.py`'s `TestBuildBrief` updated for the single section (was two), plus a new test
asserting the call is still anchored to `home_country`. Verified via `pytest tests/` (1161 passed) and
`npm run check` (0 errors).

### 7.20 GitHub Watch Feed — the Live Feed Panel's "GitHub" Block Goes Live (2026-07-29)

§7.14's reserved "🐙 GitHub — Coming soon" block is wired up: a per-repo feed of the user's own
GitHub-watched repos' latest releases, the structural twin of the Daily News Brief block right above it
in the same panel. Full backend design (why classic PATs over fine-grained, `github_watch_cache` schema,
endpoint contracts) is not duplicated here — see this feature's build session and `sessions-log.md`
under 2026-07-29; this section covers only the UI surface. The companion on-demand `github_search`/
`github_read` MCP tools (chat-triggered public-repo crawling, unrelated to this panel) are documented at
§14.11, not here — this block never touches chat, same as the News Brief block's own §7.18 change.

**Store.** `$lib/stores/githubWatch.ts`, structurally identical to `newsBrief.ts` (§7.14): a
`githubWatchPreview` writable populated by `fetchGithubWatchPreview()` (`GET /api/github/watch/preview`,
read-only, never calls GitHub) and `openGithubWatch()` (`POST /api/github/watch/refresh`, always fetches
fresh — same "a button literally labeled Refresh should never silently reuse stale content" rationale
§7.14/§7.18 already established for the News block).

**Panel.** `PreviewsPanel.svelte`'s reserved GitHub block (§7.14) is replaced with a live one, same shape
as the News block (§7.14) rather than the still-reserved Hacker News block below it: a single underlined
"GitHub Watch Feed Refresh" link, then each watched repo as a row reusing the existing
`preview-news-article-*` CSS classes unchanged (repo name linked to its GitHub page, latest release
tag/name + date, or "no releases yet", or "unavailable" on a per-repo error) — no new CSS needed. No
"Ask about this" button (§7.16) — that pattern is specific to feeding a news article into chat context;
this feed has no chat involvement at all. `onMount` now fires both `fetchNewsBriefPreview()` and
`fetchGithubWatchPreview()`.

(§7.28 later replaced the raw error text with messages pointing to Settings → API Keys.) A whole-feed
failure (most commonly `GITHUB_TOKEN` unset or invalid) comes back from the backend as a
single sentinel repo entry (`key: "_error"`) rather than an HTTP error — the panel special-cases that key
and renders its `error` message alone in the same italic "unavailable" style used elsewhere, rather than
one confusing-looking repo row named `_error`.

**Known gap, accepted as-is.** `repos.length === 0` means either "never refreshed" or "refreshed, but you
aren't watching any repos on GitHub" — both show the same "No watch feed generated yet — click the link
above to generate" message. Same class of minor ambiguity the News block doesn't hit (a brief always
produces at least a Top Stories section), left unfixed for now since it's cosmetic, not incorrect.

Verified via `npm run check` (0 errors) and a headless-browser pass (Playwright, installed standalone in
a scratchpad directory — not added as a project dependency) driving the actual running dev server:
confirmed the refresh link renders and behaves identically to the News Brief link, and that a missing
`GITHUB_TOKEN` degrades to the `"GITHUB_TOKEN not configured"` message with zero console errors rather
than a broken UI. Live-verified again after the user generated a real classic PAT and added repos to
their GitHub watch list — confirmed real repo rows with real release data render correctly.

### 7.21 Hacker News Live Feed Block, Per-Block Collapse, and "Ask about this" Parity (2026-07-30)

§7.14's remaining reserved block ("💬 Hacker News — Coming soon", positioned *after* the GitHub block) is
replaced with a live one, moved to sit *between* the News Brief and GitHub Watch blocks per an explicit
user requirement — unlike GitHub Watch (§7.20), this block *does* touch chat, via the new
`hacker_news_search` MCP tool (§14.13), so it was built with News Brief's fuller feature set as the
template, not GitHub Watch's chat-free one.

**Store.** `$lib/stores/hackerNews.ts`, structurally identical to `githubWatch.ts`/`newsBrief.ts`:
`hackerNewsPreview` populated by `fetchHackerNewsPreview()` (`GET /api/hacker-news/top/preview`,
read-only) and `openHackerNews()` (`POST /api/hacker-news/top/refresh`, always fetches fresh — same
"Refresh never silently reuses stale content" rationale). Backend data source is
`backend/hacker_news.py` — HN's public Firebase API (`topstories.json` + per-item lookup, no key), top
10 stories, `hacker_news_cache` table (schema v11→v12). Zero inference cost, zero chat involvement at
this layer — same "lives in the main backend process, not `mcp_server/`" split `github_watch.py`/
`news_brief.py` already establish; the separate chat-callable `hacker_news_search` MCP tool (§14.13) is
an intentionally independent implementation, not a wrapper around this one.

**Panel.** Same row shape as GitHub Watch (§7.20) — each story's title links to its external article URL
(or the HN discussion page for a self-post with no external link), with points/author as a subtitle line
— plus a per-story "Ask about this" button (hover-reveal, `preview-news-article-ask`), the same control
the News Brief block has (§7.16) and GitHub Watch correctly lacks. Sends an instruction naming "Hacker
News" explicitly (so Planner's P3-hacker-news gate fires, §14.13) plus `context.hn_story_url` to pin the
answer to the exact clicked story via `hacker_news_search`'s new `url` param.

**Per-block collapse/expand — new, and applied to all three Live Feed blocks, not just this one.** New
store `$lib/stores/previewBlocks.ts`: a `{news, github, hackerNews}` collapsed-state record, persisted to
`localStorage` (`lora-preview-blocks-collapsed`), defaulting all three to expanded — a sibling to
`previewsPanel.ts` (§7.14), which owns the *whole-panel* collapse and defaults to collapsed instead, since
that's the "don't eat space until the user opts in" default for a whole new panel, whereas per-block
collapse is a decluttering action once the panel is already open. Each of the three `preview-block`
sections gained a header row (title + a small chevron toggle button, `preview-block-collapse-btn`,
visually consistent with the panel's own `previews-collapse-btn`) — the refresh link and body render only
when that block isn't collapsed; the header always renders so a collapsed block stays identifiable and
reversible. The previously-unused `.preview-block-reserved`/`.preview-block-badge` CSS (only ever
referenced by the now-removed "Coming soon" placeholder) was deleted as dead code.

**Real bug found and fixed via live testing (see §14.13 for the tool-side detail): comment fabrication.**
The first live test of the "Ask about this" button surfaced the model inventing a specific, plausible
"one commenter noted..." paraphrase with zero real grounding — `hacker_news_search`'s pinned-story result
carried only a bare comment count at the time, never comment text. Root-caused by reproducing the exact
tool call directly (confirmed the raw `result_text` had no comment content at all) rather than accepting
the plausible-looking output at face value. Fixed at the tool layer (§14.13's `fetch_top_comments()`); no
frontend change was needed here since the panel just renders whatever `result_text` the model was given.

**Test coverage / verification.** `npm run check`: 0 errors throughout all three build passes. Backend:
1330 → 1371 passed across the panel, MCP tool, URL-pinning, and comment-fix work combined (full breakdown
at §14.13). Live-verified end to end through the real running stack at each pass: the three-block
ordering and collapse/expand behavior confirmed visually by the user; the "Ask about this" flow confirmed
via a direct `/task` call reproducing exactly what the button sends, both before the comment fix
(fabricated paraphrase, now understood) and after (real comments, real usernames, grounded).

### 7.22 Chat Turn "Save As": Direct-Write Generated-File Endpoint + In-Place Turn Editor (2026-08-03)

Michael asked for every assistant chat turn to be saveable as a file into `generated_files/`, with a
custom name, a `.md`/`.txt` choice, and the ability to edit the content before saving. Scoped and
planned first (an Explore-agent research pass mapped `ChatPanel.svelte`'s per-turn rendering, the
already-fully-built-but-write-only `generated_files/` read path, `mcp_server/file_ops.py`'s
sandboxing/versioning, and confirmed no editable-text or per-message-toolbar precedent existed
anywhere in the frontend), then built one approved phase at a time per Michael's established cadence.
Two scoping decisions were resolved via `AskUserQuestion` before planning: editing is **export-only**
(the draft never writes back to the live chat turn) and the file-type control is a fixed `.md`/`.txt`
dropdown, not free-text extensions.

**Phase 1 — Backend: `POST /files/generated`.** The direct-write counterpart to the model-driven
`file_op write_file` MCP tool, for a user-triggered action rather than an agent tool call — no MCP
round trip. Body: `{filename, extension: "txt"|"md", content}`. New `_sanitize_filename_stem()`
(`main.py`) collapses arbitrary input to `[A-Za-z0-9_-]`, blocking path traversal (`../../etc/passwd`
→ `etc-passwd`) and, by construction, ensuring the sanitized name never contains a space — which
matters because the endpoint parses `file_ops.write_file()`'s human-readable return string (`"OK:
wrote N characters to <name>"`) to learn the *actual* saved filename when a collision auto-versions it
(`name_2.ext`, …), and a space in the name would make that parse ambiguous. Real correctness gap
closed at startup, not just at the endpoint: `mcp_server/file_ops.py`'s sandbox root is resolved
independently (`LOCALIST_MCP_PROJECT_ROOT`, read inside the standalone `localist-mcp` process) from
`main.py`'s own `_state.generated_dir` (`LOCALIST_GENERATED_DIR`) — the two happen to coincide by
default but aren't guaranteed to if configured differently. Since `main.py` now imports `file_ops`
directly as a library (not over MCP) to reuse its sandboxing/never-overwrite logic, a one-line
`file_ops.set_project_root(generated_dir)` call was added right after `_state.generated_dir` is
resolved at startup — this only rebinds `file_ops`'s in-process module-global inside `main.py`'s own
process, leaving the separate `localist-mcp` process's copy (and its own `LOCALIST_MCP_PROJECT_ROOT`
resolution) untouched — guaranteeing the new endpoint always writes into the exact directory
`GET /files/generated`/`/files/download`/`DELETE /files` already read from. 7 new tests
(`tests/api/test_files_endpoints.py`, fixture pattern mirrors §7.11's precedent): both
extensions, collision auto-versioning, path-traversal sanitization, empty-content/empty-filename
rejection, invalid-extension rejection. Full suite 1492 passed, 0 failed.

**Phase 2 — Frontend, first cut: `SaveAsButton.svelte` (superseded within the same session, see
below).** A small save icon overlaid top-right on a completed assistant bubble (hover-revealed),
opening a floating popover with a textarea pre-filled from `turn.content`, a filename input, and the
extension dropdown. `stores/files.ts` gained `saveGeneratedFile()`, mirroring `uploadFile()`'s
POST-then-refresh-the-list pattern. Live-verified against the real running dev server (backend,
`localist-mcp`, and frontend were all already up from a prior session) via a Playwright script —
`chromium-cli` wasn't registered in this environment, so Playwright was installed ad hoc into the
session's scratchpad directory only, the same recipe §79/§80 used, never touching the project's own
`package.json`. Confirmed the full round trip: popover opens, content prefilled, save succeeds, file
appears via `GET /files/generated`, no console errors.

**Redesign — `EditableTurnContent.svelte` replaces the popover entirely.** Michael's live feedback
after trying it: the popover's textarea was "not somewhere a user would want to draft their document
edits" — too small, and structurally the wrong shape, since the original intent was editing the
*actual chat turn paragraph* in place, with Save appearing top-right only once toggled into edit mode.
Rebuilt as a single component now responsible for a turn's entire view↔edit lifecycle, replacing both
`SaveAsButton.svelte` and the direct `<MarkdownRenderer>` call in `ChatPanel.svelte`: view mode renders
the markdown as before, with a hover-revealed pencil toggle (`.turn-edit-toggle`, same top-right
corner); clicking it swaps the rendered markdown for a full-width, auto-growing textarea (min 160px,
grows with content to a 560px cap via a resize handler mirroring the composer's own
`autoResizeTextarea()`, then becomes manually resizable/scrollable beyond that) with the filename input
and extension dropdown directly beneath it, inline — not a second popup step. The pencil is replaced by
a green checkmark (Save) and an X (Cancel) in the same corner only while editing. Editing remains
export-only exactly as scoped — `draft` is local component state, never written to `chatHistoryStore`;
Cancel discards it, and a completed Save shows an inline "Saved as `<name>`" confirmation with a Done
button that returns to view mode, the live turn unchanged either way. A stale-error UX rough edge
caught during this pass's own verification (a validation error like "Enter a file name" used to linger
after the user started retyping) was fixed by clearing `error` on input to either the name field or the
textarea.

**Real CSS bug caught by Michael, not by the automated verification pass.** The first redesign
verification only exercised a two-line response, which looked fine. A real long (6-paragraph) response
came back looking "long and skinny vertical — a noticeable departure from the landscape orientated box
it normally is." Root cause: `.bubble`/`.turn` are shrink-to-fit flex items with no explicit width
(sized by content, up to a `max-width` cap) — `.turn-edit-textarea`'s `width: 100%` can't resolve
against an undetermined ancestor width, so browsers fall back to the textarea's tiny default intrinsic
column width (~20ch) in that ambiguous case; wrapping a long response into that narrow width then drove
`scrollHeight` (and the JS-computed height, capped at 560px) far taller than the box was ever wide,
producing exactly the observed skinny column. Fixed with an explicit `width: 600px; max-width: 100%;
box-sizing: border-box` on the textarea instead of a percentage — a definite width gives shrink-to-fit
ancestors a concrete value to size around, sidestepping the percentage-in-shrink-to-fit ambiguity
entirely, while `max-width: 100%` keeps it responsive on narrower viewports. Re-verified against the
same 6-paragraph response via Playwright bounding-box measurements: bubble width recovered from the
collapsed narrow box to 634px (vs. 680px in plain view mode — a normal, minor difference, not a
regression), textarea correctly capped at 560px tall with an internal scrollbar.

**Verification.** `npm run check`: 0 errors, 0 warnings, throughout every iteration (initial popover,
redesign, and the width fix). Every pass live-verified against the real running dev server via
Playwright (installed ad hoc in the scratchpad, per the §79/§80 recipe) rather than mocked: hover
reveal, in-place edit swap, content prefill, inline validation (including the stale-error fix),
save-round-trip confirmed on disk through `GET /files/generated`, collision auto-versioning (`_2.md`)
preserved from Phase 1, export-only behavior explicitly confirmed (the rendered turn is unchanged after
an edit-then-cancel and after an edit-then-save), and the width-fix regression check on real long
content. No console/page errors at any pass. All test-created files were deleted from `generated_files/`
after each verification round, leaving no leftover artifacts.

**Open items:**
- No frontend automated test coverage for `EditableTurnContent.svelte`'s edit/save/cancel state
  machine — no frontend test framework exists in this repo (same precedent as §20.9); verified only via
  `svelte-check` plus live Playwright runs, not a checked-in regression suite.
- Each turn's editor is fully self-contained local component state — nothing prevents multiple turns
  from being in edit mode simultaneously. Not restricted, not tested; low risk given the single-user,
  one-conversation-at-a-time usage pattern, but worth a deliberate decision if it ever surfaces as a
  real point of confusion.

### 7.23 Compose Mode: Multi-Turn Document Accumulation (2026-08-04)

Michael asked to extend §7.22's per-turn editor into a "compose mode" — the assistant generates a long
document across several chat turns, and the user assembles/edits the whole accumulated artifact as one
document before saving. Scoped first, not built blind: an Explore-agent research pass confirmed no
existing backend concept fits this (Slot 6A's `active_artifacts`, §9, is a same-turn RAG-source-path
snapshot rebuilt every turn, not an accumulating document — repurposing it would break its actual
semantics; `workflow_id`, §18.10, correlates steps within one tool dispatch, not across separate chat
turns) and that `Turn`/`Task.metadata` was the only existing hook shaped right for a new
turn-grouping concept. Two product decisions were put to Michael via `AskUserQuestion` before planning,
since both meaningfully shaped the build: turns join the document via an explicit **manual "Add to
document"** control per turn (not auto-capture-while-active, so incidental replies never land in the
draft unasked), and the accumulating document lives in a **persistent side-by-side panel** (reusing
`PreviewsPanel.svelte`/`previewsPanel.ts`'s collapsible-column mechanism, §7.14), not a bottom drawer.
Built in three approved phases.

**Realized scope: zero backend changes.** The entire feature is frontend-only — turn content
concatenates client-side into a draft string, and saving reuses §7.22's exact `POST /files/generated` +
`saveGeneratedFile()` path. No new endpoint, no new `chat_turns` column, no server-side document state.

**Phase 1 — Panel shell.** New `stores/composeDocument.ts`: `{active, draft}`, scoped per
`conversation_id` (mirrors `chatHistoryStore`'s reset-on-conversation-switch pattern in
`conversation/[id]/+page.svelte`) and `localStorage`-persisted per conversation, so switching
conversations swaps in that conversation's own draft and a reload doesn't lose an in-progress document.
New `ComposeDocumentPanel.svelte` — structurally parallel to `PreviewsPanel.svelte` (same header/body
shape, same `--previews-w` sizing) but **not** folded into it: a genuinely separate concern (an
in-progress document vs. external live feeds), and unlike Previews' always-present collapsed-to-a-strip
default, this panel is contextual — "off" means the `#app-shell` grid's new 4th column goes to `0px`,
not a persistent discoverable strip, since there's nothing to keep visible across every route when no
compose session exists. `+layout.svelte` grew a 4th `gridTemplateColumns` track
(`$composeDocument.active ? 'var(--previews-w)' : '0px'`); `app.css`'s `#app-shell` initial rule updated
to match. New composer-row toggle button in `ChatPanel.svelte` (document icon, next to attach/pin,
highlighted `var(--accent)` while active). No route-gating — the panel deliberately stays open across
navigation away from `/conversation` (e.g. to Settings) while a session is active, rather than forcing
it closed, since the document isn't tied to `ChatPanel` being mounted.

**Phase 2 — Turn wiring.** `composeDocument.ts` gained `addedTaskIds: string[]` and
`addTurnToDocument(turnKey, content)` — idempotent per turn key (`ChatPanel.svelte`'s existing
`provKey(turn)`, i.e. `task_id` falling back to `timestamp`), and critically **always appends to
whatever the draft currently is**, never recomputed from the included-turns list — a prior hand-edit in
the panel can never be silently clobbered by a later addition. This also means there's no structured
"remove one turn's contribution" once added (a deliberate simplification, consistent with the manual-add
decision): undoing means editing the draft text directly, the same capability the panel needs anyway.
`EditableTurnContent.svelte` gained `composeActive`/`alreadyAdded`/`onAddToDocument` props — view mode
shows a "+" control next to the existing pencil when compose mode is on, becoming a disabled green
checkmark once that turn's been added.

**Real bug caught by live verification, fixed before the phase shipped:** the checkmark was initially
designed to stay permanently visible (not hover-gated like everything else in this corner), reasoned as
an "at-a-glance record of what's already in the document." Playwright verification against a real short
single-line answer ("The capital of France is Paris. (From my training)") showed the permanently-visible
checkmark overlapping the bubble's own last word — a real, common case for terse answers, not an edge
case. Fixed by making it hover-gated like the pencil toggle always was; only the resting color (green)
reads as "added" once revealed via hover, same accepted hover-reveal tradeoff §7.22 already established
for short content.

**Phase 3 — Clear/reset and a styling pass.** `composeDocument.ts` gained `clearComposeDraft()`
(resets both `draft` and `addedTaskIds`, keeps `active` — starts a fresh document in the same session
rather than accumulating forever, e.g. after already saving one document). `ComposeDocumentPanel.svelte`
gained a "Clear" link in the header (only shown once the draft has content) behind a two-step inline
confirm banner — same destructive-action convention as Sidebar's file/conversation delete (§7.11),
adapted to a banner rather than an in-row swap since the header has less room. Verified both dark and
light themes (all colors are existing CSS custom properties, no new hardcoded values) and the two-panel
case (Previews expanded alongside the Document panel at 1440px width) — chat column narrows but nothing
overlaps or clips.

**Verification, cumulative across all three phases.** `npm run check`: 0 errors, 0 warnings, at every
step. Every functional pass live-verified against the real running dev server via Playwright (ad hoc in
the scratchpad, per the §79/§80/§81 recipe): panel open/close, manual typing, save round-trip, reload
persistence (both `active` and `draft` survive), two real chat turns added independently with correct
separator formatting, idempotency (repeat-add is a no-op), hand-edit-after-add non-clobbering, confirm/
cancel/clear, and the light-theme + dual-panel layout checks. Zero console/page errors at any pass. All
test-created files deleted from `generated_files/` after each round; the directory's real pre-existing
contents confirmed unchanged throughout.

**Open items:**
- No frontend automated test coverage (same precedent as §7.22/§20.9 — no test framework in this repo).
- No structured way to remove a single already-added turn's contribution from the draft short of
  editing the text by hand — an accepted simplification of the manual-add design, not an oversight, but
  worth revisiting if it becomes a real friction point.
- The Document panel has no route-gating — it stays mounted and visible while navigating away from the
  conversation it belongs to. Intentional per Phase 1's reasoning, but not explicitly re-confirmed with
  Michael as a final product decision.

### 7.24 Font Size Accessibility Setting (2026-08-05)

First accessibility-scoped feature (scoped as a standalone control, not the start of a broader
accessibility initiative — the broader-push option was explicitly declined via `AskUserQuestion`). A new
Settings card, "Font Size," offering four presets (Small/Medium/Large/X-Large) as a segmented control,
placed directly under the existing Theme toggle.

**Realized scope: zero backend changes**, purely client-side — cloned `stores/theme.ts`'s exact pattern
rather than the SQLite-singleton-table pattern (`retentionSettings.ts`/§20.10) or the `.env`-persisted
pattern (`runtimeBackendSwitch.ts`/§16.5), since font size is cosmetic/per-device rendering with no
server-side behavioral implication (that split — `.env` for runtime infra, SQLite `*_settings` tables for
retention/assistant-name, `localStorage` for theme/streaming/episodic-approval/backend-url — was
confirmed against the actual current code before picking, not assumed). New `stores/fontSize.ts`:
`localStorage['localist-font-size']` (renamed from `lora-font-size`, see §7.25) + a `writable` store,
mirrored onto `document.documentElement`'s
`data-font-size` attribute (parallel to `data-theme`) both on `set()` and again in `+layout.svelte`'s
`onMount` for post-hydration correctness. `app.css` gained three `:root[data-font-size="sm|lg|xl"]`
override blocks (sibling to the existing `:root[data-theme="light"]` block) remapping the eight
`--text-*` typography tokens; `md` is the pre-existing default scale, untouched. `svelte-check`: 0
errors/warnings. Live-verified by Michael directly against the running dev server (segmented-control
active-state highlighting and no overflow/clipping at every preset, including X-Large).

**Known limitation, scoped and accepted up front, not discovered after the fact:** only 86 of the
frontend's 169 total `font-size` declarations use `var(--text-*)` tokens — the other 81 are hardcoded
px literals in component-local `<style>` blocks (heaviest in `Sidebar.svelte`, `ChatPanel.svelte`,
`PreviewsPanel.svelte`, `ComposeDocumentPanel.svelte`, `EpisodesPanel.svelte`, `settings/+page.svelte`).
This setting scales prose/headings/primary copy; sidebar labels and a good deal of chat/preview-panel
meta text stay fixed size. Michael explicitly accepted this gap rather than requesting the wider
migration in the same pass.

**Proposed future design (scoped, not built) — hardcoded-`font-size` token migration.** The 81 literal
values don't land on the 8 existing tokens (`xs:11 / sm:13 / base:14 / md:15 / lg:17 / xl:20 / 2xl:24 /
3xl:30`), so a naive nearest-token remap would visibly shift sizes even at the Medium default. Proposed
fix: add three new intermediate tokens sized to exactly match today's most common literals (zero visual
change at Medium), each gaining its own row in the three `sm`/`lg`/`xl` override blocks so it actually
scales:

| New token | Medium (= today's literal) | Absorbs |
|---|---|---|
| `--text-3xs` | 10px | 9.5px, 10px, 10.5px (13 call sites) |
| `--text-2sm` | 12px | 12px, 12.5px (15 call sites) |
| `--text-md-plus` | 16px | 16px (1 call site, `ComposeDocumentPanel.svelte`) |

The remaining literals (11/11.5 → `xs`, 13/13.5 → `sm`, 14 → `base`, 15 → `md`) already land on an
existing token within ≤0.5px, an accepted sub-pixel rounding tolerance. `html`'s root `font-size: 16px`
(the `rem` anchor, `app.css:157` at the time of this scoping) and the handful of `em`-relative
declarations are explicitly out of scope — the former is a deliberate fixed anchor independent of the
`--text-*` scale, the latter already scale proportionally with whatever token their ancestor uses.
Estimated ~80 mechanical edits across ~15 component files plus the 3 new token rows. **Deferred at
Michael's request** (2026-08-05) — no code changes made; this section exists so the mapping table and
the "why not just remap onto existing tokens" reasoning don't have to be re-derived if picked up later.

### 7.25 New Logo (Place-Marker Mark), Sidebar Nav-Icon Cleanup, and Remaining "LORA" → "Localist" Text (2026-08-05)

Michael supplied a new logo kit (monochrome place-marker mark, dark tile `#111318` / mark `#F5F4F0`;
`icon.svg`, `logomark-tile.svg`, `lockup-light.svg`, `lockup-dark.svg` + kit `README.md`) and asked to
scope its implementation. Auditing first, rather than assuming prior branding existed to replace, found
two placeholders instead of real branding: `app.html`'s `<link rel="icon" href="%sveltekit.assets%/
favicon.png">` was a dead link (`localist-ui` had no `static/` directory at all — 404 in both dev and
prod), and `Sidebar.svelte`'s wordmark rendered `<span class="brand-mark">L</span>` with **no CSS rule
for `.brand-mark` anywhere in the file** — an unstyled bare letter, not a mark.

**Assets.** New `localist-ui/static/brand/` holds the kit verbatim (all four SVGs + README) as the
canonical, servable copy.

**Favicon.** `app.html`'s dead link replaced with `<link rel="icon" type="image/svg+xml"
href="%sveltekit.assets%/brand/logomark-tile.svg">` plus a matching `apple-touch-icon` —
`logomark-tile.svg` was picked over `icon.svg` specifically because it's self-contained (tile baked
in), unlike `icon.svg`'s `fill="currentColor"` which needs a CSS color context a favicon `<link>`
doesn't provide.

**Sidebar mark.** `icon.svg`'s path data is inlined directly as markup in `Sidebar.svelte` (not
imported — `static/` isn't part of Vite's module graph, so a `?raw` import isn't available for it),
`fill="currentColor"`, replacing the bare `L`. The previously-nonexistent `.brand-mark` CSS rule was
added (20×20px, `flex-shrink: 0`, `color: var(--text-primary)`) — it now actually tracks both themes
automatically, the same pattern the kit's own README documents.

**Nav-icon-sq removal.** Follow-up ask: the five single-bold-letter nav badges (`C`/`M`/`E`/`F`/`S` next
to Chat/Memory/Episodes/Files/Settings) read as redundant against the adjacent text label and clashed
with the new minimalist mark. Removed all five `<span class="nav-icon-sq">` markup instances, the
now-orphaned `.nav-link.active .nav-icon-sq` override in `Sidebar.svelte`, and the base `.nav-icon-sq`
rule in `app.css` (confirmed unused anywhere else in the frontend before deleting).

**Remaining "LORA" text.** `app.html`'s `<title>`/meta description were the last user-visible "LORA"
strings in the UI — every per-route `<title>` (`Conversation — Localist`, `Settings — Localist`, etc.)
already said "Localist". Updated to `<title>Localist</title>` /
`"Localist — a local-first, agentic general assistant"`.

**`lora-*` → `localist-*` localStorage key rename.** At Michael's explicit request (single-user, an
in-place preferences reset on next load was an accepted tradeoff, not a bug) — every remaining
`lora-*` localStorage key was renamed to `localist-*`: `theme.ts` (`lora-theme`), `sidebar.ts`
(`lora-sidebar-width`/`lora-sidebar-collapsed`), `fontSize.ts` (`lora-font-size`, §7.24),
`composeDocument.ts` (`lora-compose-doc-` prefix, `lora-compose-panel-width`, §7.23),
`previewBlocks.ts` (`lora-preview-blocks-collapsed`, §7.21), `previewsPanel.ts`
(`lora-previews-panel-collapsed`, §7.14), `model.ts` (`lora-runtime-backend`), and
`settings/+page.svelte` (`lora-backend-url`, `lora-streaming`, `lora-episodic-approval`) — 8 files, 17
call sites, confirmed via full-repo grep both before (to enumerate) and after (to verify zero `lora-`
keys remained).

**Verification.** `svelte-check`: 0 errors/warnings after each step. Live-verified by Michael directly
against the running dev server: favicon renders correctly (confirmed via the served HTML's `<link>`
tags, not just file presence), sidebar mark renders correctly in both themes, nav spacing/alignment
holds with the letter badges gone, and — after a hard refresh — all settings (theme, sidebar
width/collapsed, font size) cleanly reset to defaults under the new key names with no leftover stale
values or console errors.

### 7.26 Pinned GitHub Repos — Release Tracking Without a GitHub "Watch" (2026-08-22)

§7.20's GitHub Watch Feed block only ever showed repos the user had clicked "Watch" on in GitHub —
which also subscribes them to every PR/issue email for that repo. Michael isn't a contributor to any of
the repos he wanted release visibility for (Ollama, an MLX fork, a Microsoft Foundry repo), so watching
them just for release notes meant unwanted notification noise. This adds a second, independent way to
track a repo's releases — pinning it by `owner/repo` slug directly, with no GitHub-side state change and
no emails. Full backend design (schema, endpoint contracts, merge/dedupe logic) is not duplicated here —
see this feature's build session and `sessions-log.md` under 2026-08-22; this section covers only the UI
surface.

**Store.** New `$lib/stores/githubWatchPins.ts`, kept separate from `githubWatch.ts` (same split as
`newsBrief.ts`/`newsPreferences.ts`: one store owns the read-only Live Feed preview/refresh pair, the
other owns the user-editable settings list). `loadGithubWatchPins()` (`GET /api/github/watch/pinned-repos`)
and `setGithubWatchPins()` (`PUT /api/github/watch/pinned-repos`, whole-list replace). Saving here does
not itself refresh the feed — same "takes effect on next generation" posture §7.18 established for the
News Brief — the user triggers that via the existing "GitHub Watch Feed Refresh" link.

**Settings card.** New "Pinned GitHub Repos" card on the Settings page, placed after "Daily News Brief".
Unlike that card's fixed chip-grid (§7.14) — there's no fixed pool of valid pinned repos, any
`owner/repo` slug is legal — this is a free-text list editor: a text input + "Add" button appending to a
local array (client-side regex check for early feedback, `owner/repo` shape only), each entry rendered
as a removable chip, gated "Save" button matching the `assistantNameUnchanged`-style disabled pattern
(disabled when the local list matches the loaded store state).

**Live Feed badge.** `GithubWatchRepo`'s TS interface (`githubWatch.ts`) gained a `source: 'watched' |
'pinned'` field matching the backend model. `PreviewsPanel.svelte`'s GitHub block (§7.20) originally
rendered a small 📌 badge next to a repo's label when `source === 'pinned'`, distinguishing it from an
actually-watched repo — reuses the existing `preview-news-article-*` row markup unchanged otherwise. The
badge was removed and an "Ask about this" button added in §7.27; the `source` field itself is unchanged
and still distinguishes the two at the data level.

**Caveat.** Pinned repos still require `GITHUB_TOKEN` to be configured, same as watched repos (the
release-lookup call is the same authenticated endpoint either way) — a user with zero watched repos but
several pinned ones still needs a token set.

**Verification.** `svelte-check`: 0 errors/warnings. Live-verified against the running dev server and
real GitHub data: pinned `ollama/ollama`, `jundot/omlx`, and `microsoft/foundry-local` via the new
Settings card, triggered a refresh, and confirmed all three resolved real release data and rendered with
the 📌 badge in the Live Feed panel (one iteration corrected `ml-explore/mlx` to `jundot/omlx` after
Michael flagged it as the wrong repo for "oMLX" — the pinned-repos feature itself is slug-agnostic, so
this was a one-line data fix via the Settings card, not a code change).

**Follow-up: link straight to Releases, not the repo homepage.** Both `repo_url` construction sites in
`build_watch_feed()` (`backend/github_watch.py`) originally pointed at the bare repo (GitHub's own
`html_url` for watched repos, a synthesized `https://github.com/{full_name}` for pinned ones) — clicking
a row took you to the repo's homepage, one extra click from the release info the row is actually about.
Changed both to `https://github.com/{full_name}/releases` (applied to watched entries too, for
consistency, at Michael's request — this block only ever shows release data, so both entry types should
land on the same page). Live-verified: all three pinned repos' links now open directly on their Releases
tab.

### 7.27 GitHub Watch Feed "Ask about this" + Pin Badge Removal (2026-08-23)

§7.20/§7.26 both explicitly noted the GitHub Watch Feed block had no "Ask about this" button and never
touched chat, unlike the News Brief (§7.16) and Hacker News (§7.21) blocks — `github_watch.py` itself has
no Planner/`MCPToolDispatcher` involvement. This closes that gap using backend plumbing that turned out
to already be in place: `MCPToolDispatcher._run_github_release()` (§14.12) already accepted a
caller-supplied `context["github_repo"]` ("owner/repo") and `context["github_tag"]` pin, and
`_priority3_github_release` (`planner.py`) already routes to `github_release` on `"release notes"` /
`"latest release"` phrasing — the same caller-supplied-pin convention `news_search`'s
`context["news_article_url"]` (§14.10) established, just never wired to a frontend caller for this tool
before now. No backend changes were needed.

**Frontend.** New `handleAskAboutRepo(repo: GithubWatchRepo)` in `PreviewsPanel.svelte`, same shape as
`handleAskAboutArticle`/`handleAskAboutHackerNewsStory`: sends `Summarize the release notes for the
latest release of {repo.label}` (deliberately containing both `"release notes"` and `"latest release"` so
the Planner gate fires regardless of future keyword-list edits) with
`context: { github_repo: repo.key, github_tag: repo.latest_release.tag_name }`. Pinning the tag as well as
the repo — not just "latest" — means the summary can't drift onto a newer release landing between the
click and the model's tool call. A per-row "Ask about this" button (reusing the existing
`preview-news-article-ask` styling) is shown for both `watched` and `pinned` entries alike whenever
`repo.latest_release` exists and `repo.error` doesn't — nothing to summarize otherwise.

**Pin badge removal.** At Michael's request, the 📌 emoji badge introduced in §7.26 was removed from the
GitHub block entirely (`.preview-pin-badge` CSS rule deleted along with it) — `source: 'watched' |
'pinned'` still exists on the data model, it just isn't surfaced visually anymore.

**Verification.** `svelte-check`: 0 errors/warnings.

### 7.28 GitHub Token in Settings → API Keys (2026-11-04)

`GITHUB_TOKEN` was the one key the Live Feed needs that could only be set by editing `.env`. On the
packaged app that means a file under `~/Library/Application Support/Localist/`, separate from the repo's
`backend/.env`. Rotating the token in only `backend/.env` left the desktop app on the old one and showed
a raw `401 Unauthorized` in the feed, which prompted this work.

**Backend.** `PUT /settings/api-keys` accepts `github_token`, and `GET` reports `github_token_set`. Every
key in a request is checked before any is written, so a refused request changes nothing:

- `_normalize_api_key()` trims each value and returns 400 for whitespace, control or non-ASCII characters.
  `_write_env_var()` writes values as-is, so a pasted line break could otherwise add lines to `.env`. A
  whitespace-only value is refused rather than treated as a clear; an explicit empty string still clears.
- `github_watch.validate_token()` calls `GET /user/subscriptions?per_page=1`, the endpoint the feed depends
  on, because a fine-grained PAT authenticates but is documented to 403 there.

| GitHub's response | Status | Save |
|---|---|---|
| 2xx | `valid` | Saved; the response gives the expiry date when GitHub sends one |
| 401 | `rejected` | Refused with a 400; the current token stays |
| 403, not rate limited | `rejected` | Refused with a 400, naming the classic-token requirement |
| 403 with `x-ratelimit-remaining: 0` or `retry-after`, or 429 | `unverified` | Saved with a warning |
| Other error, or GitHub unreachable | `unverified` | Saved with a warning |

The expiry date is only shown in the save result; it isn't stored and nothing warns ahead of time.

**Feed errors.** `build_watch_feed()` now turns a missing token, a 401, a 403 and a rate limit into plain
messages, with the auth cases pointing to Settings → API Keys, instead of `str(exc)`. Save-time versions
of the 401/403 messages say what happened to the save, since the user is already on that card.

**UI.** The API Keys card gains the field, help text and a "Create a token on GitHub" link through
`openExternal()` (`target="_blank"` no-ops in the packaged app's WKWebView; see `openExternal.ts`). Save shows "Saving…"
during the check. A rejected save keeps what was pasted and shows the error; a successful GitHub save also
calls `openGithubWatch()` and `fetchGithubWatchPreview()` without blocking the save, because the feed
otherwise keeps showing the old token's cached error until the next refresh. "saved to backend/.env" is
gone from the card and `tips.ts`, since that path is wrong on the packaged app.

**Known gap, accepted as-is.** Like the other keys, the UI can replace a token but not remove it. The
backend supports clearing with an empty string.

**Verification.** `svelte-check`: 0 errors/warnings. 1893 backend tests pass. Headless browser against
sandboxed dev services and real GitHub: a fake token was refused with the input kept and the feed
unchanged; the real token saved, showed "(configured)" and its expiry, and the feed updated to real release
data with no click. The packaged app's sidecars were checked with `LOCALIST_BACKEND_ROOT` pointed at a
scratch folder; see §14.18.

Michael hand-checked the two things that needed the packaged app's own window and a real token: the
"Create a token" link opens GitHub's new-token page in the default browser, and a real fine-grained token is
refused with the classic-token message.

### 7.29 OpenRouter in Settings, the chat banner and the status chip (2026-11-10)

Phase 4 of the OpenRouter-backend plan; backend in §16.32–§16.34.

- **Runtime Backend card.** Gains OpenRouter (`RUNTIME_BACKENDS`, `HOSTED_BACKENDS` /
  `isHostedBackend()` in `stores/model.ts`).
  - Without a saved key, clicking it previews its models and says to add a key under API Keys,
    rather than sending a switch that would fail.
  - The confirm dialog for a hosted backend says chat goes over the internet to OpenRouter and the
    model's provider, that providers of free models may use prompts for training, and that memory
    and document search stay on the Mac.
- **Chat Model card (OpenRouter).**
  - A "Free models only" checkbox, on by default; the list comes from
    `GET …/openrouter/models?free_only=`.
  - Options show the model's name and "(free)" alongside its ID.
  - A hint covers the request limits, with free requests left today when OpenRouter is active.
  - Always shown: the training disclosure (user decision 2026-11-10: allow training on free
    models, disclose it in Settings).
- **Embedding Model card.** Follows `/health`'s `embedding_host`, not the chat backend: with
  OpenRouter active it lists and sets Ollama's models and says embeddings run locally through
  Ollama. The "embeddings still come from …" warning compares against the host.
- **API Keys card.** An `OPENROUTER_API_KEY` field with a "Create a key on OpenRouter" link
  (`openExternal`). Saving clears a "no key" switch error, refreshes the OpenRouter model list, and
  re-polls health when OpenRouter is active.
- **ModelStatusBanner.**
  - A hosted backend that's unreachable shows the health check's reason (no key, or a rejected
    key) and links to the key field.
  - A hosted model with no provider links to the model picker.
  - New `request-failed` problem: `runtime_last_error`'s message (busy upstream, daily or
    per-minute free limit, no credits …), with a link where one helps. It clears after the next
    successful reply.
  - Priority order: backend down > chat model > last request failed > embeddings off.
- **Status chip.** "OpenRouter · N free left" while a `:free` model is in use, from
  `runtime_key_info.free_requests_remaining`.

**Verified.**

- `npm run check`: 0 errors, 0 warnings.
- Live, through a dev frontend on :5174 proxied to a sandbox backend on :8011. The sandbox used
  `LOCALIST_BACKEND_ROOT` with its own `.env`, DB and folders, so Settings writes stayed out of the
  real `backend/.env`.
  - `/health`: OpenRouter with Nemotron, Ollama embeddings, free requests left.
  - The free model list held 13 models with names.
  - Key status configured.
  - Pinning Gemma 4 31B free and sending a message produced the "busy at its provider" error and
    `runtime_last_error.kind == "upstream_busy"`. Re-pinning Nemotron cleared it.

### 7.30 Desktop Log Files and Settings → Logs (2026-11-11)

**Problem.** Nothing the packaged app logged survived. The Tauri shell starts both frozen sidecars with
stdout/stderr set to `/dev/null`. That was deliberate: inheriting LaunchServices' file descriptors
crashed the backend at startup (`localist-ui/src-tauri/src/lib.rs`), and that choice is unchanged.
`tauri_plugin_log` ran only in debug builds. Investigating the 2026-11-11 OpenRouter junk replies
therefore needed a live diagnostic to learn what a log line would have said (§4.6.2).

**Log folder.** Everything goes to `~/Library/Logs/Localist/`:

| File | Written by | Rotation |
|---|---|---|
| `backend.log` | backend sidecar (`run_backend.py`) | 5 MB, `.1`–`.3` kept |
| `mcp.log` | localist-mcp sidecar (`run_mcp_server.py`) | 5 MB, `.1`–`.3` kept |
| `app.log` | Tauri shell (sidecar start/failure) | 5 MB, 3 dated `app_<date>.log` kept |

The plugin's cleanup only touches its own `app_<date>.log` files, so it can share the folder with the
sidecar logs.

**Python side (`backend/src/localist/log_file.py`).**
- `install_file_logging(name)` adds a `RotatingFileHandler` with full-date timestamps to the root
  logger. It's idempotent, and returns `None` instead of raising when the folder can't be created.
- **Folder.** The default is the folder above. `LOCALIST_LOG_DIR` overrides it, and the Tauri shell
  sets it for both sidecars so the path is defined in one place.
- **Called only by the frozen launchers,** before the app module is imported, so an import-time
  failure in the bundle is logged too. `start_localist.sh` never calls it, so source runs still log
  to the terminal.
- **Uvicorn.** The launchers pass `log_config=None` and `access_log=False`. Uvicorn's own startup and
  error lines then reach the file, and the UI's constant `/health` polling doesn't.
- **Level.** A handler on the root logger makes each service's `basicConfig()` a no-op, including its
  level. So `apply_configured_level()` sets the root level once the service has read `.env`. It does
  nothing unless file logging is installed. A first version set it unconditionally, which made
  importing `mcp_server.main` under pytest set the root logger to the dev `.env`'s DEBUG and broke 5
  `caplog` tests.
- **Noisy loggers held at INFO.** These are `sse_starlette`, `httpcore`, `mcp.client.sse`,
  `mcp.server.sse` and `readability`. The packaged `.env` sets `LOCALIST_LOG_LEVEL=DEBUG`. Measured
  live at DEBUG, one news lookup wrote about 35 KB, almost all of it `readability`'s node-scoring
  trace and `mcp.server.sse`'s raw JSON-RPC dumps (full article text).

**Tauri side (`lib.rs`).**
- `tauri_plugin_log` now runs in release builds too, with a `Folder` target for `app.log` (plus
  stdout in debug), 5 MB files and `KeepSome(3)`.
- `spawn_sidecar` passes `LOCALIST_LOG_DIR` to both sidecars.

**Settings → Logs card.**
- Shows the folder (`~` for home), the current `backend.log`/`mcp.log`/`app.log` sizes, and a
  **Show logs** button.
- Explains that logs stay on the Mac and include questions and fetched pages, never API keys.
- Running from source, it notes that logs go to the terminal.
- **Endpoints.** `GET /settings/logs` returns `enabled` (whether this backend writes a file), `dir` and
  `files`. `POST /settings/logs/open` runs `open <dir>`. It returns 404 "No log files yet." if the
  folder doesn't exist, and 501 off macOS.
- **Why a backend endpoint rather than the Tauri opener.** The same button then works in the browser
  dev UI, and no path-scoped opener capability is needed.

**Verified.**
- `test_log_file.py`, 20 tests: handler, rotation settings, idempotence, unwritable folder, level
  rules, file listing and the endpoints. Full suite 2037 → 2057.
- `npm run check` clean, `cargo check` clean.
- **Live, localist-mcp.** The real `run_mcp_server.py` ran from source on port 8013 with
  `LOCALIST_LOG_DIR` set to a scratch folder. It wrote nothing to stdout. `mcp.log` held uvicorn's
  startup lines, the NewsAPI request and the article fetch. None of the six configured keys appeared
  in it.
- **Live, backend.** `run_backend.py` created `backend.log` before the app loaded. It wasn't started
  on 8001, because the installed app was running there.
- **Not verified:** a packaged `.app` build (`app.log`, and Show logs opening Finder), which needs the
  next release build.


### 7.31 Settings → Chat Model: Keep Model Loaded and Prompt-Cache Status (2026-11-12)

Two additions to the Chat Model card (`localist-ui/src/routes/settings/+page.svelte`), from the 2026-11-12 KV-cache work (§3.7e, §16.36).

**Keep model loaded** (shown when the selected backend is Ollama). A select bound to `GET`/`PUT /api/settings/ollama-keep-alive`: Off (the default, labelled as Ollama's own default: 5 idle minutes unless `OLLAMA_KEEP_ALIVE` is set), 1 minute, 5 minutes (both added 2026-11-13), 15 minutes, 30 minutes, 1 hour, 4 hours, Always.
- On a failed save the select snaps back to the server's last value and shows the error; there's no optimistic update.
- The hint states the trade: unloading frees memory but makes the next message wait for a reload and lose Ollama's prompt cache.
- Switching back to Off also resets a loaded model's timer (§16.36).

**Prompt-cache status** (shown for the active backend, once a warm-up has measured it). One line from `GET /api/settings/prefix-cache`:

| Status | Line |
|---|---|
| Block engine, 0 full blocks | Warning colour: the shared system message is N tokens, shorter than this model's B-token block, so none of it is cached; lengthen `persona.md` past B tokens. |
| Block engine, ≥1 block | "N of the shared system message's M tokens are reused on every reply (k × B-token block)." |
| Token-level (local Ollama) | "The shared system message (~M tokens) is reused on every reply." |
| Unknown / unavailable | nothing |

Both are re-read when the active backend or chat model changes. The page reacts to primitive copies of `$modelConfig.backend` and `$health.chat_model`, so the 15-second health poll doesn't re-fetch them. Calls use the `/api/settings/...` form so they work through the Vite dev proxy as well as in the desktop app.

**Not verified:** type-checked (`npm run check`, 0 errors) but not yet looked at in a browser or the packaged app.

### 7.32 Ollama Hybrid Inference: Settings Card, Local/Cloud Chip and Chat Notices (2026-11-14)

UI for Ollama hybrid inference (§16.37): a local model until a conversation passes a token cap, then a cloud model.

**Settings → "Hybrid Inference — Ollama"** (`localist-ui/src/routes/settings/+page.svelte`), a card below Chat Model, shown when the selected backend is Ollama. Bound to `GET`/`PUT /api/settings/ollama-hybrid`; every change saves at once, and a rejected save snaps the controls back and shows the error (no optimistic update).
- **Move long conversations to Ollama Cloud** (checkbox). Turning it on the first time preselects the current chat model where it fits, else the first model of each kind.
- **Local model** / **Cloud model** selects, listing only chat models Ollama serves (embedding-only models are left out by the backend). A saved model Ollama no longer serves shows as "(not found)".
- **Move to cloud after**: 2,000 / 4,000 / 8,000 / 16,000 tokens, or Custom… (number field + Save, 1,000–100,000).
- Hints: what the size counts, that a conversation stays on cloud until a new chat, the ~60,000-token cloud history per reply and its Ollama Cloud usage, and that a failed cloud reply comes from the local model.
- Status line: "On — new chats use X and move to Y past N tokens" (noting the Chat Model choice above isn't used while on); "Saved, but not running" (warning) when on but not live; "Saved — takes effect when Ollama is the active backend" when another backend is active.
- Re-read with the keep-alive and prefix-cache status, when the active backend or chat model changes. A save calls `checkHealth()` so the chip updates.

**Appbar chip** (`StatusBar.svelte`, `backendChip` in `lib/stores/model.ts`). For Ollama it reads **Ollama Local** or **Ollama Cloud**:
- Hybrid on (`/health` `hybrid`): the tier of the current conversation's latest reply (`metadata.hybrid.tier`), Local for a new chat. Conversations reopened from History keep it, since metadata is stored with each turn. Tooltip: the conversation's size against the cap and the model, or that cloud was unavailable and the local model answered.
- Hybrid off: Cloud when the chat model's tag ends in `-cloud`.
- Other backends: unchanged.

**Chat replies** (`ChatPanel.svelte`):
- On the reply that moved the conversation to cloud (`swapped`): "☁ Moved to Ollama Cloud (model): this conversation passed N tokens. It stays on cloud until you start a new chat."
- When cloud failed and the local model answered (`fell_back`), in the warning colour: "Ollama Cloud was unavailable, so (model) answered this one. The next message tries the cloud model again."
- The reply's provenance details gain a model chip, ☁ (cloud) or ⌂ (local), with the conversation size and cap on hover.

`HealthState` gains `hybrid`, `hybrid_cloud_model`, `hybrid_cloud_model_found`, `hybrid_token_cap`; `Task.metadata` gains `hybrid`.

**Verified:** `npm run check` (0 errors). The backend half was checked live (§16.37). The UI itself has not yet been looked at in a browser or the packaged app.

### 7.33 Settings → Wikipedia, and Route Labels for Slash Commands (2026-11-15/16)

**Settings → Wikipedia** (`localist-ui/src/routes/settings/+page.svelte`, after API Keys; backend §14.21.8)
- **Two labelled checkboxes**, in the style the Hybrid card uses for a card with several controls:
  - **Use Wikipedia** (`enabled`). Its hint covers the keyword, `/wikipedia` and `/research` use. It
    also says two things that are true either way: Wikipedia links are always read through the API
    (localist-mcp's `fetch_url` resolver ignores the switch), and `/wikipedia` still works when the
    switch is off.
  - **Background summary on web searches** (`enrich`). Its hint warns it can occasionally pick the
    wrong article, which is why it's off by default (§14.21.4). The row is disabled and muted (new
    `.checkbox-row.muted`) while Use Wikipedia is off, and the hint says so. Its saved value is kept
    and restored when Wikipedia is switched back on.
- **Loading.** The card loads from `GET /api/settings/wikipedia` in the same `backendUp` block as
  keep-alive and hybrid, and stays hidden until the backend answers.
- **Saving.**
  - Each tick sends `PUT` with just that field.
  - The update is optimistic: the box changes at once and reverts on failure with "Couldn't save: …".
  - On success the card says "Saved — applies from your next message". Both flags are read per
    request, so there is no restart or reload.

**Chat route labels** (`ChatPanel.svelte`, 2026-11-15)
- `priorityInfo()` had no Priority 0 case, so `/research` and `/chart` replies fell through to "P6 ·
  Inference".
- New `p0Provenance()` labels them "P0 · /research", "P0 · /chart" and "P0 · /wikipedia".
  `p3Provenance()` labels a `wikipedia_search` turn "P3 · Wikipedia".
- `tips.ts` lists `/wikipedia` and the "wikipedia" keyword.

**Verified.**
- `npm run check` (0 errors) and `npm run build`.
- The backend round trip was checked live (§14.21.8).
- The card itself has not been looked at in a browser; check it in the v0.1.8 draft build.

### 7.34 Settings Split into General and Advanced (2026-11-17)

The Settings page had grown to about 20 cards in one column. For v0.1.8 it is split into two tabs,
and two cards are merged (`localist-ui/src/routes/settings/+page.svelte`).

**Tabs.**
- A **General | Advanced** switch sits at the top of the page, in the existing `.segmented` style
  (`role="tab"`). There is no new sidebar entry.
- **General** keeps choices made day to day and on/off preferences, in this order: Runtime Backend,
  Chat Model, Hybrid Inference (Ollama only), Assistant Name, Embedding & Memory, Data Retention,
  Streaming responses, Episodic write-approval, Theme, Font Size.
- **Advanced** holds keys, integrations and setup: API Keys, Wikipedia, Pinned GitHub Repos, Daily
  News Brief, Backend Connection, Logs. Wikipedia started on General and was moved here after a
  review in the dev build (2026-11-17), as an integration rather than an everyday preference.
- **Version** shows under both tabs.
- The tab is rendered with `{#if}`, so the other tab's cards are not in the DOM. Their state lives in
  the page script and survives a tab switch.

**Remembering the tab.** A click saves the tab in `localStorage` (`localist-settings-tab`). Reads
and writes are wrapped in `try/catch`; without storage the page opens on General.

**Anchor links.** Links such as `ModelStatusBanner`'s `/settings#openrouter-key-input` and
`/settings#chat-model` still land on their field.
- `ADVANCED_ANCHORS` lists the element ids inside Advanced cards. Any other non-empty hash means
  General.
- On first render the hash wins over the saved tab, so the target exists before SvelteKit scrolls.
- A reactive statement on `$page.url.hash` handles links followed while Settings is open: it switches
  tab, waits a `tick()`, then calls `scrollIntoView`. A hash-driven switch is not saved.
- A new field with an `id` inside an Advanced card must be added to `ADVANCED_ANCHORS`.

**Embedding & Memory card.** The Embedding Model and Re-embed Memory cards are now one card.
- From top to bottom: the model picker and gate-tier badge, then one combined explanation (the two
  old hints repeated each other), then a "Re-embed Memory" sub-heading (`.card-subtitle`, with a
  top border), the out-of-date badges, the **Re-embed Memory Now** button and its result messages.
- Behaviour is unchanged.

**Create-a-key links.** LangSearch (`langsearch.com/api-keys`), Brave
(`api-dashboard.search.brave.com/app/keys`, which asks you to log in first) and NewsAPI
(`newsapi.org/register`) each get a one-line hint and a link under their field, like GitHub and
OpenRouter already had (§7.28). They open through `openExternal` via a shared `openKeyPage()`.

**Plain-language hints.** Card hints no longer name API routes, spec sections or internals
(`POST /settings/runtime-backend`, `/api/embed`, "semantic gating", BM25, FastAPI). Each now says
what the setting does for the user in a sentence or two.
- Kept on purpose: `LOCALIST_CHAT_MODEL` and `.env` in the override warning (the user has to find
  that line), and `persona.md` in the prompt-cache warning (the file to lengthen).
- Messages filled in at runtime (errors, results, live counts) are unchanged. The internal
  references stay in code comments.

**Text updated with the move.**
- In `tips.ts`, the API Keys, Pinned GitHub Repos and Daily News Brief tips now read "Settings →
  Advanced → …", and the embedding tip reads "Settings → Embedding & Memory".
- `github_watch.py`'s token messages now say "Settings → Advanced → API Keys".
- Earlier sections that say "Settings → API Keys" (§7.28 and others) are left as written, since they
  record history.

**Verified.**
- `npm run check` (0 errors) and `npm run build`.
- The GitHub-related backend tests pass.
- Not yet checked in a browser: tab switching, the remembered tab, and the banner's OpenRouter-key
  link opening Advanced.

### 7.35 Settings → Image Understanding, and "Reading image…" (2026-12-04)

For v0.1.9, images attached to a chat are described and labelled at upload (§22.16). One new card
and one changed status line (`localist-ui/src/routes/settings/+page.svelte`,
`src/lib/components/ChatPanel.svelte`).

**Card.** On the **General** tab, right after Hybrid Inference (before Assistant Name). It reads
`GET /settings/image-model` once the backend is up and stays hidden until it answers, like the
Wikipedia card.
- One picker, "Describe images with":
  - **Automatic — a model on this Mac**, which shows the model it picks now in brackets;
  - **Off — Apple's analysis only**;
  - an **On this Mac** group and an **Ollama Cloud — sends the image to Ollama** group, listing only
    models that can both see images and write text.
  - A saved model Ollama no longer serves shows as "(not found)", with a warning that images get
    Apple's analysis only until it's back.
- A change saves at once (`PUT /settings/image-model`), optimistically, and snaps back on a failed
  save; "Saved — applies to the next image you attach."
- Hints: a warning when the model in use is a cloud model (images go to Ollama Cloud); a note that a
  local model takes a few seconds and unloads a minute later; a note when no local model can read
  images; a note when Apple's analysis isn't available (not Apple silicon); Ollama's reachability
  error.
- No `id` is in `ADVANCED_ANCHORS`, so `#image-model` opens General.

**With oMLX active** (2026-12-24, §22.19). `GET /settings/image-model` returns `engine: "omlx"` with
empty model lists, without reading Ollama. The picker then has two choices: **Your oMLX chat model**
(named in brackets) and **Off**. Hints: images stay on the Mac and Ollama isn't used; the chat model
can't read images; oMLX isn't reachable. A saved Ollama model shows as the oMLX choice and is kept for
switching back, unless the picker is changed: Off then on again saves automatic. The card reloads
when the backend or chat model changes.

**Chat pill.** The placeholder pill shown while an upload is read says **Reading image…** for images
and keeps **Extracting text…** for PDFs (§22.5).

**Waiting for a read, and a clear "done"** (added after the first DMG test, 2026-12-04). The user
found that the pill just disappeared into the normal pill when reading finished, and that a message
sent while an image was still being read reached the model first, so it answered "please share the
image".
- **Send is blocked** while any attachment is being read: the Send button is disabled, Enter does
  nothing, and the typed text stays. The "Enter to send" hint is replaced by "Reading <file> — you
  can send when it is ready." After 10 s it adds "The first image can take up to a minute while the
  model loads." Not queued: the user sends once it's ready. A failed read removes the pill, which
  lifts the block.
- **Seconds counter** on the reading pill ("Reading image… 12 s"), ticking only while something is
  being read.
- **Ready:** on success the pill shows a check mark and "Ready" in the success colour for 4 s, then
  the normal pill.
- Image pills get an image icon instead of "+". The pill's tooltip says what read it: "described by
  <model>, plus Apple Vision", "no description (<reason>); Apple Vision only", or "read with Apple
  Vision (no description model)". `POST /chat/files` returns `described_by` and
  `description_error` for images, taken from the first line of `read_image`'s output.

**Verified.** `npm run check` (0 errors) and `npm run build`. The endpoints behind the card were
exercised end to end against a source backend in a throwaway data folder (§22.16). The user tested
image uploads in the v0.1.9 draft DMG (accurate local description; the first image took about a
minute, the second much less) and confirmed the Image Understanding card looks correct. The
waiting/Ready pill changes (9eaac40) were checked by the user in the next draft DMG: Send stays
blocked while an image is read, the seconds counter, the "Ready" flash, and the tooltip naming the
describing model.

### 7.36 Images and PDFs in the Message, with a Full-Size View (2026-12-07)

For v0.1.9, an image or PDF you attach appears in your message bubble and stays there when you come
back to the conversation (storage, linking and cleanup: §11.10).

**Shared component** `src/lib/components/MessageAttachments.svelte`, with helpers in
`src/lib/utils/attachments.ts` (`MessageAttachment`, `attachmentUrl`, `attachmentsOf`,
`formatBytes`). Used by the chat's user bubbles and the Episodes detail pane, so both look and
behave the same.
- **Images:** thumbnails 160 px high (up to 260 px wide), rounded, `object-fit: cover`, `alt` = file
  name.
- **PDFs:** a card with a document icon, the file name (ellipsis when long) and "PDF · size". No page
  count (§11.10).
- A file that fails to load (removed from disk) shows as a card saying "No longer available".
- URLs go through `apiUrl('/api/chat/attachments/<id>')`, so dev (Vite proxy) and the desktop app
  (Tauri) both work. Styling uses theme variables only, so light and dark both work.

**Full-size view.** Clicking a thumbnail or PDF card opens a floating window over the whole app: a
dark backdrop, a title bar with the file name and a close button, and the whole image (uncropped,
shrunk to fit the window), or the PDF in the browser's PDF viewer in a taller window. Esc, the close
button or a click on the backdrop closes it.
- The user chose this over expanding the image inside the chat, or no expanding at all: a thumbnail
  is cropped and 160 px tall, a bubble is at most 680 px wide, and a PDF card has no other way to
  show the document.
- **The overlay is moved to `<body>`** (a small `portal` action). Left inside the message, it was
  boxed into the bubble: each chat turn's `.fade-in` animation (`app.css`, `animation-fill-mode:
  both`) leaves a `transform` on the turn, and a transformed ancestor becomes the containing block of
  a `position: fixed` child. Found in the user's visual check.

**Chat panel** (`ChatPanel.svelte`).
- Each attached file keeps its `attachment` (`{id, filename, mime_type, kind, size_bytes}`, from
  `POST /chat/files`) and a `sent` flag.
- On send, the attachments not yet sent go with the message: their ids to `submitTask()` (new
  `attachment_ids` argument, sent in the JSON body), and their entries onto the live user turn as
  `metadata.attachments`, so the thumbnails appear at once, not only after a reload. They are then
  marked `sent` and not sent again; the model still sees every attachment's text, as before.
- Detaching an unsent image or PDF passes `?attachment_id=` so its kept copy is deleted (§11.10).
- Image pills under the input show a 16 px thumbnail instead of the image icon.
- Reloaded conversations need no change: `routes/conversation/[id]/+page.svelte` already carries
  `metadata` through.

**Episodes** (`EpisodeDetailPane.svelte`): a user turn with attachments shows the same thumbnails
and cards above its text. Types: `Task['metadata']` (`stores/tasks.ts`) and
`EpisodeTurn['metadata']` (`stores/episodeBrowser.ts`) gain `attachments?`.

**Verified.** `npm run check` (0 errors). The user checked in Chrome against the dev stack:
thumbnails and the PDF card in the bubble, still there after reopening the conversation, the
two-message test (only the first message has the images), Episodes, and the full-size view after the
fix ("a vast improvement"). Checked by the user in the v0.1.9 draft DMG (fcb4ea9): a HEIC photo
shows as a normal thumbnail (served as is, no JPEG copy), and a PDF card opens the whole document in
the full-size view in WebKit, so the card stays clickable.

### 7.37 "P2 · Files" and "P0 · /files" Labels, and `/files` in Tips (2026-12-08)

Asking what's in your folders ("list the files in my wiki", `/files`) now answers from the real
folders (§4.2 Priority 2b, §14.22). The UI changes are small:

- **Reply labels** (`ChatPanel.svelte`, `priorityInfo()` / `p0Provenance()`). Priority 2b shares the
  number 2 with memory commands, so the label checks `tools_fired` first: "P2 · Files" when it
  includes `list_files`, otherwise "P2 · Memory write" as before. `/files` shows "P0 · /files". Both
  use the `prov-tool` style.
- **Tips** (`lib/data/tips.ts`): a `/files` slash-command tip after `/wikipedia` (example
  `/files wiki`), and a keyword tip, "list the files in my wiki / what's in my raw folder".

No other UI change: the answer is an ordinary reply. There's no Settings switch for the route;
`LOCALIST_LIST_FILES_ENABLED` is a `.env` line only.

*Verified.* `npm run check` clean. Live in dev through `/task/stream`, the five listing messages came
back with `priority` 2 or 0 and `tools_fired: ["list_files"]`, which these labels read. Checked by the
user in the v0.1.9 draft DMG (ebffbf4, 2026-12-08): listing requests and `/files` answer with the real
files.

### 7.38 Setup Help, "Localist docs" Labels and Built-in Source Chips (2026-12-09)

These are the UI side of §26 (built-in docs and setup help).

- **Reply labels** (`ChatPanel.svelte`, `priorityInfo()`). Three routes share their priority
  number with other routes, so they are told apart by `metadata.route` (`tasks.ts`: `route?: string`):
  - `setup_help` → **P0 · /help** (`prov-tool`)
  - `setup_help_no_model` → **Setup guide · no model** (`prov-tool`)
  - `localist_docs` → **P4 · Localist docs** (`prov-rag`)
- **Source chips.** A built-in page arrives with source type `builtin` (`_source_entry`). It is shown
  as a muted 📘 badge with the page name. *(2026-12-10: clickable, with a short label; see §7.39.)*
- **Model status banner** (`ModelStatusBanner.svelte`). Both the "can't reach" and the "no chat
  model" messages end with "Type /help in the chat for setup help."
- **Tips** (`lib/data/tips.ts`). A `slash-help` entry, with example `/help where do I put my API key`.
- **Settings → API Keys, Brave hint.** It now reads "Used instead of LangSearch only when
  `SEARCH_PROVIDER=brave` is set in Localist's `.env` file; a Brave key on its own isn't used."
  The old wording said Brave was a backup when LangSearch fails, which was never true: one provider
  is used, chosen by `SEARCH_PROVIDER`.

*Verified.* `npm run check` is clean. Built into a local DMG on 2026-12-09; the UI itself is still
to be checked by the user in that build.

### 7.39 Clickable `/help` and `/docs` Links, and Clickable 📘 Chips (2026-12-10)

These are the UI side of §26.10. A new user never has to copy and paste a command to read a page.

- **Command links** (`MarkdownRenderer.svelte`, new `onCommand` and `commandsDisabled` props).
  - **What becomes a link:** an inline code span holding `/help` or `/docs`, alone or followed by a
    page name or short question (`COMMAND_RE`, letters, digits, spaces, `-` and `?`). It renders as
    a `<button class="help-link" data-cmd>`, styled like inline code with a dotted underline, and
    shows the command itself.
  - **Allowlist:** only those two commands are linked, so model text can't trigger any other
    command.
  - **Placeholders stay code:** `/help <question>` is escaped first, so it never matches.
  - **Click handling:** one delegated click listener on the `.md-render` wrapper.
  - **When links appear:** only when the caller passes `onCommand`, and only once the reply has
    finished streaming. ResearchView passes none, so its code spans stay plain.
- **`[[page]]` links in replies.**
  - `[[setup-*]]` and `[[troubleshoot-*]]` become `/help <page>` links, and `[[localist-*]]` become
    `/docs <page>` links, inside or outside a code span. Models copy these links from the pages
    they read.
  - Any other `[[page]]` (the user's own wiki) shows as its plain name.
- **Sending** (`ChatPanel.runCommand`). The command goes through `submitInstruction`, exactly as if
  it were typed. That makes a normal turn, kept in history, that works with no model. It's ignored
  while a send is in progress (`submitting`, `finalizing`, `reading`), and links look disabled then.
  The input box is left alone.
- **📘 chips.**
  - Each built-in chip is now a `<button>` that sends `/help <page>` (`builtin:user-setup-guide/…`)
    or `/docs <page>` (`builtin:wiki-seed/…`), with the same guards as the links.
  - The chip shows the short label (`name`), and the tooltip shows the full `title` (new optional
    `Source.title` in `tasks.ts`).
  - Chips on older turns work too, because the command comes from the path; they keep their old
    names.
- **Reply label.** `metadata.route = "docs"` shows as **P0 · /docs** (`priorityInfo()`).
- **Tips.** A `slash-docs` entry, with example `/docs how does routing work`.

*Verified.*
- `npm run check` is clean.
- `MarkdownRenderer` was server-rendered through Vite on real replies:
  - today's `/help` list gave 17 links, none with no handler and none while streaming;
  - turn 1728's `[[localist-planner-routing]]` became a `/docs` link;
  - `/files`, placeholders and an attribute-injection string stayed plain.
- Clicking in the app is checked by the user in the rebuilt draft DMG.

### 7.40 Follow-up Buttons, Tab to Fill, and New-Chat Starters (2026-12-20)

Phase C of `PLAN_news_brief_and_followups.md` (v0.2.0). Replies already ended with "you can ask me to
search for "X"", but that wording often runs no tool when typed back. Buttons now offer follow-ups
that do.

- **Built in code, not by the model** (`backend/src/localist/suggestions.py`, no inference).
  `ControllerAgent._suggestions` adds up to 3 `{label, instruction}` to `metadata.suggestions`,
  best first, from:
  1. an article that couldn't be read → "Do a web search for <title>";
  2. a quoted search the reply offers ("search for "X"", or a quoted "search Hacker News for X") →
     "Do a web search for X" (or "Search Hacker News/Wikipedia for X"); other quotes, such as
     "provide the remaining 3 items", give none;
  3. with 2 or more results: "Tell me more about <whole title>" (at most 2, from different outlets,
     skipping outlets Localist can't read: Washington Post, Axios, WSJ, FT, NYT, Bloomberg,
     Economist, Reuters) and "Summarize the comments on <title>" for a Hacker News story whose
     result shows comments (`result_refs.extract_refs` now keeps an optional `comments` count).
     The brief offers one story and one discussion;
  4. a GitHub repo found but not read → "Summarize the README of owner/repo";
  5. last, on a news reply that wasn't the brief → "Daily news brief".
  None after a failed answer (`non_answer_reason` without recovery), and none that repeat the
  question. `_build_conversational_result` runs twice per turn, so this is deterministic.
- **Checked before showing.** Each instruction goes through `Planner.preview_route` with this turn's
  results as the earlier results. That runs the wording-only priorities (P0 to P3-wikipedia, now
  `_route_deterministic`, shared with `route()`) plus the web-search keywords, and records nothing.
  A button is kept only if it reaches the tool it names and, for a story, the same `earlier_ref`
  link.
- **Whole titles route exactly** (`result_refs.exact_title_ref`). "Tell me more about" or
  "Summarize the comments on" followed by an earlier item's whole title (3+ words) is that item,
  checked before the keyword guards of P3-earlier. Without it, 4 of 15 live brief headlines lost
  their button to words like "Tell HN" or "California Highway Patrol".
- **Query cleanup.** "do a web search for " joins the web-search filler prefixes, so only X is
  searched.
- **UI** (`ChatPanel.svelte`).
  - Buttons sit under the latest completed reply only, sent through `runCommand` →
    `submitInstruction` as if typed, then focus returns to the input box. They're disabled
    during a send, and the list scrolls once more when they appear.
  - Labels are clipped to 60 characters; the full instruction is the tooltip and what's sent.
  - **New chat:** the empty state shows starters (`src/lib/data/starters.ts`): Daily news brief,
    Hacker News front page, List my wiki files, Setup help (`/help`). Each routes by wording alone
    (`test_new_chat_starters_route`).
  - **Tab:** with the box empty, the placeholder shows the first suggestion and Tab fills it without
    sending; the hint line reads "Tab to use the suggestion · Esc to skip it". Escape restores the
    normal placeholder until the suggestion changes. With text in the box, or after Escape, and
    with Shift+Tab, focus moves as usual.
  - Buttons are saved with the reply (chat_turns metadata), so they return when a conversation is
    reopened. `Task.metadata.suggestions` and a `Suggestion` type are in `tasks.ts`.
- **Tips.** A `follow-up-buttons` entry.

*Verified (2026-12-20).*
- Backend suite 3521 passed; `npm run check` clean.
- Live brief (California, Technology, Science): all 15 stories gave a button that routes to the
  right story.
- The real UI in WebKit (Playwright), scratch DB, gemma4:31b-cloud: starters and placeholder, Tab
  fill, Tab after text and after Escape, Shift+Tab, click sends at once, no buttons while running,
  buttons after the brief (a story and a Hacker News discussion), each click reaching
  `hacker_news_search` / `url_fetch` with the right story, the US reply ending with "Daily news
  brief", buttons only on the latest reply, buttons after reload, and the scroll.
- Not checked: the packaged app.

### 7.41 Buttons for Every Kind of Tool Reply (2026-12-20)

Phase A of `PLAN_followup_suggestions.md` (v0.2.0). In the user's first v0.2.0 session only 5 of 13 replies had
buttons, "Daily news brief" was the lone button after Live Feed articles, and one reply offered the same story
from two outlets. `build_suggestions` (`suggestions.py`) now has one rule per kind of reply, each button still
checked with `Planner.preview_route` (§7.40):

| Reply | Buttons |
|---|---|
| Daily news brief | a story, a Hacker News discussion, a second story |
| News list (2+ different stories) | "Tell me more about" up to 2 stories the reply didn't already read, from different outlets, stories the reply talks about first; "Daily news brief" last when there are 3+ different stories |
| One article (an earlier story, a Live Feed "Tell me more about this news story", or several outlets' copies of one story) | "Do a web search for <headline>" (label "Other coverage: …"); never "Daily news brief" |
| Hacker News | "Summarize the comments on" stories with comments (not right after their comments were summarized); for one story, a web search for its headline |
| Web search | "Tell me more about" the best result not already read; "Find news about <names in the request>" |
| Wikipedia article | "Find news about <article>", "Do a web search for <article>" |
| Wikipedia miss (the article doesn't match the request's names) | "Do a web search for <names>", "Find news about <names>" |
| GitHub release / README / repo | README / latest release / both |
| Help, docs, setup, memory, file edits, errors, replies with no tool | none (plain replies are Phase B) |

- **Which results count.** A request that names an item by its whole title ("Tell me more about this Hacker
  News story: "…"") limits buttons to that item. Pages the turn already read (`url_fetch` steps, passed as
  `steps`) aren't offered again. Single article versus list is decided from all results, readable or not;
  only "Tell me more" needs a readable, non-section page.
- **One button per story.** Two results are one story when `news_pick.same_story` says so after the outlet
  suffix is removed ("… | AP News", "… - Los Angeles Times").
- **Names from the request only** (`request_subject`): headlines are capitalised throughout, so names are
  taken from the user's own words, without tool words, and a final "'s" is dropped ("Tracebit's official
  website" -> "Tracebit").
- **"Daily news brief"** is first only in a new chat (starters). In a conversation it is the last button,
  only after a broad news reply: no earlier story, 3 or more different news stories (home pages count, so
  "What's happening in the news today?" answered from home pages offers it).

*Verified (2026-12-20).* Backend suite 3544 passed. The user's 13 turns from 13:14 replayed through the new
rules from a scratch copy of the app database: every tool reply now has buttons; help and docs pages and the one
plain reply have none. Live on a scratch DB with gemma4:31b-cloud, one turn of each kind (9 turns): every button
reached its tool.

### 7.42 Follow-ups the Model Suggests, Checked by Code (2026-12-20)

Phase B of `PLAN_followup_suggestions.md` (v0.2.0). §7.41's rules give buttons after tool replies only; a plain
answer ("Why would an AI agent get distracted by a game like Pong?") got none, and code can't guess what a
person would ask next. Now, after every reply, the model that answered suggests follow-ups and code decides
which become buttons.

- **When.** `ControllerAgent._model_followups`, right after the reply is sent (`on_answer_ready`) and before the
  memory hooks, while the model is still loaded. Skipped after a failed answer, an ingest or wiki edit, a memory
  command or a file operation (`_followups_allowed`); help and docs replies never reach it.
- **The call** (`suggestions.followup_prompt`, `FOLLOWUP_SYSTEM`): the question, the answer cut to 6,000
  characters (about 1,500 tokens) and up to 10 result titles; asks for 3 follow-ups in the user's voice, using
  the phrasings that route ("Do a web search for", "Find news about", "Search Hacker News for", "Search
  Wikipedia for", "Tell me more about <exact title>"). 120 tokens at most, temperature 0.3, 20 s timeout, label
  `followups`. A failed call keeps §7.41's buttons.
- **Checks** (`check_model_lines`), in order: strip numbering, quotes and a final full stop; drop lines over 90
  characters, with a link, or asking for what Localist can't or shouldn't do (reminders, email, images, files,
  "remember", "ingest", "the remaining items"); rewrite "Search for X" / "Look up X" to "Do a web search for
  X"; drop the question again and near-repeats (75% of words shared). Then `preview_route`: a line that routes
  to a tool must reach only search and reading tools (web, news, Hacker News, Wikipedia, page fetch, GitHub) and
  name something (a name in it, an earlier result, owner/repo); one that routes to P0–P2, setup help or a write
  is dropped; one that routes nowhere is kept as a plain question unless it promises a lookup ("Can you find
  the original paper?"). Questions get a "?".
- **Merge** (`merge_suggestions`): up to 2 of the model's, then the code's best button (an exact item such as
  "Summarize the README of astral-sh/uv", which three model lines had crowded out in the live run), then
  "Daily news brief" last when §7.41 offered it. No near-repeats.
- **Delivery.** `on_suggestions` → a `suggestions` SSE event after `done` (`main.py`, also when draining after the
  producer ends), saved onto the reply (`MemoryManager.set_chat_turn_suggestions`), and in the final result's
  metadata for `POST /task`. The UI (`tasks.ts`) replaces the reply's buttons; they are disabled until
  `task_complete` anyway, so a person sees them change but can't click a stale one. The scroll-once key includes
  the buttons.
- **Mode** (`LOCALIST_FOLLOWUPS`, read per call): `smart` (default), `simple` (§7.41 only, no call), `off`
  (no buttons). The test suite runs `simple` (`tests/conftest.py`), so call counts in other tests are unchanged.
  Settings → General → **Suggested follow-ups** (Smart / Simple / Off; v0.2.0) reads and writes it through
  `GET`/`PUT /settings/followups` (`FollowupsSettings`, `.env` plus `os.environ`, so it applies from the next
  message). The replay also added two line checks: an unbalanced quote left by the edge strip is removed
  ('Do a web search for "Second Google…'), and a tool line aimed at something only the conversation identifies
  ("…the other discussion ChrisArchitect mentioned": `_VAGUE_TARGET_RE`) is dropped. Off hides only the buttons
  under replies; the new-chat starters (`starters.ts`) stay. The 12B uses
  Smart too: its 1–2 s comes after the reply is on screen.

*Measured (2026-12-20).* `diagnostics/diag_followup_call_cost.py` on the user's 10 tool and plain replies:
median 0.4 s on gemma4:31b-cloud, 1.7 s on gemma4:12b-mlx (5.7 s with the model loading); 300–1,100 tokens in,
20–50 out. Live through `/task/stream` on a scratch DB (7 turns each): every reply ended with 2 or 3 buttons,
3 of them plain answers that had none; the buttons arrived 0.3–0.6 s after `done` on cloud and 0.9–2.3 s on the
12B (hybrid on), adding that much to the wait before the next message. In WebKit: a plain question's buttons
matched what was saved, survived a reload, set the Tab placeholder, and a click sent the first one. Backend
suite 3575 passed; `npm run check` clean. Not checked: the packaged app.

*Replay (2026-12-20, Phase C, folded into v0.2.0).* Scratch DB, 38 turns per model: the user's 13 turns of the
day plus two button clicks, the v0.2.0 brief set and the v0.1.12 set of 15. 31b-cloud with no gaps, then
gemma4:12b-mlx (hybrid on) with 40 s between turns. Both: 35 of 38 replies had 2 or 3 buttons; the 3 without
were `/help` and `/docs`. On the 12B the follow-up call took a median 1.6 s (max 2.6 s) of 35. Generations per
reply that uses the model: 3.9 (answer, follow-ups, working state, and the episodic yes/no check on tool turns),
from 2.9 before Phase B. The first cloud pass found three routing faults (§14.44: quoted headlines pinned to
another story, Wikipedia reading an unrelated article, "Summarize the comments on Tell HN: …") and three line
faults (an unbalanced quote; "…ChrisArchitect mentioned"; an item number, "…for item 50975131"; lowercase
lines are now capitalised; a site suffix with a hyphenated word); all fixed and re-run. The day's NewsAPI quota
ran out during the 12B pass, so its news turns used the Brave fallback. Settings card checked in WebKit: saves,
writes `.env`, survives a reload, no page errors (after fixing the Logs card's missing `/api` prefix, which
404'd in the dev server only).

### 7.43 Blue Section Headings in the Daily News Brief (2026-12-21)

At the user's request after testing the rebuilt v0.2.0 DMG. A brief reply's metadata now has
`route = "daily_brief"` (`ControllerAgent._build_conversational_result`, when `news_search` ran and the
dispatcher built a brief), saved with the chat turn. `ChatPanel.svelte` adds `brief-reply` to that reply's
bubble, and `.brief-reply :global(.md-render h2)` uses `--text-accent` (#4f8cff, both themes). Other replies'
headings and the story text are unchanged; the reply label is unchanged (an unknown `route` falls through to
the priority label). Checked in WebKit on 31b-cloud: US, World, Business, Technology and Hacker News blue,
story text and a plain reply's heading not, and still blue after a reload.

Same day: the brief's stories ran together in one paragraph per section, because the model writes them as "• …"
lines and `MarkdownRenderer.svelte` made lists only from `-`, `*` and `+`. "•" now starts a list item too (and
ends a paragraph), in every reply. New built-in pages `localist-daily-news-brief` and
`localist-follow-up-suggestions` (§26) explain both features.


### 7.44 Sidebar Calendar, Reminder Banner and the Chat Card (2026-12-23)

PLAN_calendar.md Phase 4; full design in §27. Ships in v0.2.1.

- **`CalendarPanel.svelte`** sits in `Sidebar.svelte` between `</nav>` and the Tips panel, inside
  `{#if $calendarVisible}`. It has a header (collapse chevron, month name → today, ‹ ›), a
  weekday row that follows `weekStart`, and a 7-column grid at 180–320 px.
  - **Marked days:** the number in bold `--accent`, faded (0.55) when every entry that day is done.
  - **Today:** the only day with a box (1 px `--accent` border). The open day gets `--bg-active`
    and past days `--text-tertiary`.
  - First built with marked days as an `--accent-mid` filled box. The user found it read as a
    second "today", so on 2026-12-23 only today keeps a box.
  - Below the grid: the "Today: N reminders" line, and a day panel with tick-done, delete and the
    Add form (title, `<input type="time">`, Reminder / Important date, Repeats every year).
  - It loads on `backendReady()`.
- **`stores/calendar.ts`** holds:
  - the `/api/calendar` calls, which refetch the month and today's list after every change;
  - local-date helpers (never `toISOString()`, which is UTC);
  - the persisted `calendarVisible`, `calendarCollapsed` and `weekStart` stores;
  - the reminder watcher (`startReminderWatch()`): a 30 s check, a 5 min refresh, and a refresh at
    midnight; dismissed reminders are kept per day in `localist-calendar-dismissed`.
- **`ReminderBanner.svelte`** goes in `+layout.svelte` under `StatusBar`. The layout loads today's
  entries and starts the watcher on `backendReady()`, so the banner works with the sidebar
  calendar hidden.
- **Chat.** `tasks.ts` types `metadata.calendar` (`CalendarChatMeta`) and calls `refreshCalendar()`
  on a `done` event whose `calendar.changed` is true. `ChatPanel.svelte` labels routes
  `calendar_save`/`calendar_list` as "P2 · Calendar", or "P0 · /calendar" at priority 0. It shows
  `CalendarSavedCard.svelte` under a reply whose `calendar.action` is `saved`. The card's Undo
  calls `deleteEntry()`, which returns `'missing'` on a 404 ("Already removed").
- **Settings → General → Calendar** (after Font Size): a "Show calendar in sidebar" switch and a
  "Week starts on" segmented control. Both are kept in localStorage.

*Checked (2026-12-23).* `npm run check` clean. With the backend and the Vite dev server running,
every call went through the `/api` proxy against the real DB:

- sidebar add: the day was marked, the today line appeared, and the memory expires at 23:59:59;
- done → the memory moved under Expired; delete 200, then 404;
- a chat save reached the done event and `/chat/history`;
- `/calendar` and "what's on my calendar this week?" both listed it;
- Undo cleared the mark and retracted the memory.

The user checked the screens in the dev app and approved, after the marked-day style change above.

*Part 2 (2026-12-23, §27.9).* The Add form's "Repeats every year" checkbox became a full-width Repeats
`<select>`, with short options for 180 px named from the open day: "Doesn't repeat", "Weekly · Mon",
"Monthly · 23rd", "Yearly · Dec 23". Day-list tags read "every week" / "every month" / "every year"
(`repeatTag()`). `CalendarSavedCard` reads "Every Monday · from Mon, Dec 28 · 9:00 AM"
(`repeatPhrase()`, the backend's wording). The day panel and the banner send `occurs_on` when ticking,
so only that day is done. `CalendarChatMeta.action` gained `unsupported_repeat` (no card).
`svelte-check` is clean. The user tried it in the dev app (a weekly entry) before going on to R5.

### 7.45 Settings → Advanced → Persona (2026-12-23)

A Persona card above Logs on the Advanced tab (`routes/settings/+page.svelte`). It shows the
persona's path and one of three states from `GET /settings/persona`: "Using the default persona"
(byte-identical to `templates/persona.md`), "Using your own persona", or "No persona: the assistant
has only its one-line description". **Show in Finder** (`POST /settings/persona/reveal`) selects the
file, or opens the wiki folder when there is none. **Restore default** (`POST
/settings/persona/restore`) is confirm-gated through `confirmDialog()`, disabled while the default
is already in use or the template is missing, and reports where the previous persona was moved
("…/backups/persona-backup-<date>-<time>.md"). Backend and seeding: §3.7g. `svelte-check` is clean;
the endpoints were checked live on a scratch wiki.

### 7.46 No Web-Search Buttons Without a Search Key (2026-12-23, v0.2.1)

Found by `diagnostics/diag_fresh_install_smoke.py --chat` (PLAN_fresh_install_smoke.md F3), twice:
on a fresh install with no search key, follow-ups still offered "Do a web search for Apple" (and "…for
Ollama"), once right after a reply saying search isn't set up. Clicking one could only fail.

- `mcp_tool_dispatcher.web_search_available()`: the active `SEARCH_PROVIDER`'s key is set, or
  `OLLAMA_API_KEY` is (the Ollama Cloud fallback; with `WEB_SEARCH_PROVIDER=ollama`, the only
  source). Read fresh on every call, so a key saved in Settings applies to the next reply.
- `suggestions.drop_web_searches(buttons, preview)`: drops a button whose route
  (`Planner.preview_route`) would call `web_search`. It goes by route, not wording, so "Search Hacker
  News for…", "Search Wikipedia for…" and "Search GitHub for…" (no key needed) stay.
- Applied in both places buttons come from when no search is available:
  `ControllerAgent._suggestions` (§7.41's code buttons, e.g. `offered_searches`) and
  `_model_followups` (§7.42's model lines, before `merge_suggestions`).
- Tests: `tests/agents/test_suggestions.py` `TestNoSearchKey` (6); the smart-mode test now sets a
  placeholder key. Full suite 4,144. Live: the fresh-install run's web-search WARNs are gone (42 PASS,
  2 WARN); the buttons offered instead were Hacker News and Wikipedia searches.
- Not changed: "Find news about…" buttons with no NewsAPI key (news also falls back to Brave and
  Ollama Cloud, so it isn't the same case).
