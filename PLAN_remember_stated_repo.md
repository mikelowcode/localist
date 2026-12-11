# PLAN: Remember the repo you named in this conversation

Status: APPROVED 2026-12-11. Decisions: 1 include Phase 2, 2 include Phase 3 (search shows your repo
first and keeps the other hits), 3 look up the GitHub login once (cached) for "my repo", 4 ships in
v0.1.10 (move the local tag again; the user force-pushes and rebuilds the draft DMG).
Phase 1 DONE 2026-12-11. Phase 2 DONE 2026-12-11. Phase 3 DONE 2026-12-11. Phase 4 DONE 2026-12-11. ALL PHASES DONE; committed, and the local v0.1.10 tag
moved (the user force-pushes and rebuilds the draft DMG). Follows
PLAN_github_query_fixes.md (decision 3 there: "plan it later").

## Goal

Once you've named a repo in a chat ("My repository is mikelowcode/localist"), a later GitHub request in
the same chat that doesn't name one ("read me the release notes", "what's the latest release of my
repo") uses that repo, and the reply says so. A different chat starts fresh. Naming another repo
replaces the remembered one.

## What happens today (v0.1.10, after the query fixes)

- "My repository is mikelowcode/localist" → no tool (correct since Phase D), but nothing is kept.
- Next turn, "Read me the release notes." → github_release with no repo. The derived query is the
  whole sentence, so a random top hit or a miss follows.
- "…my public-beta repo. Compare the release notes" → no search (the Phase E guard), and the model
  asks for owner/repo. That's honest, but you told it two turns earlier.
- Episodic memory did save a fact ("The user provided a link to the localist repository…"), but it's
  model-extracted, crosses conversations, and is only injected when similarity scores pass. Tool
  routing shouldn't depend on it.

## Where the repo comes from (no new table)

The **conversation log** already has it. `conversation_log` keeps every user turn for the
conversation (`mem_key`), up to 200 entries, and they're deleted with the conversation. Phase A's
`_extract_github_owner_repo()` already recognises a typed `owner/repo` or a github.com link. So the
newest user turn in this chat that names a repo is the remembered repo. That means:
- no schema migration, and nothing to clean up
- it survives an app restart and resuming a chat
- "latest mention wins" makes correcting it automatic ("no, I meant octo-org/other")

A second source, your **watched and pinned repos** (the GitHub Watch feed cache and Settings →
Pinned repos), already sits in the database. It serves as a name book for bare names. See Phase 3.

## When the remembered repo is used

Decided in the dispatcher with deterministic rules, no model call. Only when the instruction names no
`owner/repo` itself and no Feed-card pin is set, and only if the request:
1. refers to your own repo: "my/our … repo" (today's guard case), or
2. points back to it: "the repo", "this project", "it", "that one", or
3. names no project at all: "read me the release notes", "latest release?", or
4. names the remembered repo's own name: "release notes for Localist" when the remembered repo is
   mikelowcode/localist.

Anything that names a different project ("release notes for oMLX", "Search GitHub for Ollama") is
untouched. The tool result says where the repo came from ("mikelowcode/localist, named earlier in this
conversation"), so the reply can say so and you can correct it.

## Phases

### Phase 1: Repos you typed in this chat
- `controller_agent._execute_plan`: when `github_search` or `github_release` is about to run, scan
  this conversation's user turns, newest first (`get_context_window(mem_key, limit=None)`), for the
  first `_extract_github_owner_repo` match. Set `context["github_conversation_repo"]` on every
  turn, empty when there's none, so a reused context can't carry it over. This runs only on GitHub
  turns, so other turns pay nothing.
- `mcp_tool_dispatcher`: a small `_github_refers_to_remembered()` implementing rules 1–4.
  - `github_release`: use the repo directly, with no search.
  - `github_search`: rules 1, 2 and 4 → `repo:owner/name`. Rule 3 doesn't apply to search (a
    search with no topic isn't a request).
  - The Phase E "my/our repo" guard now applies only when there's nothing remembered.
- The result header says "(repo named earlier in this conversation)".
- Tests: rules 1–4 each, newest mention wins, another project overrides, a Feed pin still wins,
  separate conversations don't leak, and a non-GitHub turn doesn't scan.
- **Done 2026-12-11.**
  - Dispatcher: `find_conversation_github_repo()` (user turns only, newest first),
    `_github_subject_words()` (what's left once framing, versions and a stop-list of
    action/release/pronoun words are removed), `_github_uses_remembered_repo()` (rules 1–4; "the/
    this/that repo|project" counts as pointing back) and `_remembered_repo_note()`. Order in
    `github_release`: Feed pin, then typed repo, then remembered repo, then search (the own-repo
    guard now applies only when nothing is remembered). `github_search`: typed repo, then
    remembered repo (as `repo:`), then a normal search. The note is added only to successful
    results.
  - Controller: `_conversation_github_repo()` reads the conversation log (`limit=200`, the log's
    own cap) and sets `context["github_conversation_repo"]` on GitHub turns only. The key is
    popped first on every dispatch.
  - Tests: `tests/test_github_remembered_repo.py`, 31 new: 17 rule cases, 3 scan cases, 8
    dispatcher cases, and 3 controller cases running real turns through `handle_task` with a
    throwaway database (named in conv-a then used in conv-a; not seen in conv-b; no key on a
    web_search turn). Full suite 2,960 passed, 0 failed.
  - Live check: today's chat replayed in order as one in-memory conversation, with the real
    planner, the real scan, real GitHub (unauthenticated) and gemma4:31b-cloud:
    - "My repository is mikelowcode/localist" → no tool.
    - "…my public-beta repo. Compare the release notes" → mikelowcode/localist v0.1.9 notes, no
      search (this morning: a stranger's repo; earlier today: "give me owner/repo").
    - "Read me the release notes." → the same notes, no search.
    - "Search Github for Localist." → `repo:mikelowcode/localist`, one hit, your repo.
    - "Search Github for Ollama." and "release notes for oMLX" → unchanged (ollama/ollama;
      jundot/omlx 0.8.6rc1).
  - Seen: the replies used the notes but didn't mention that the repo came from earlier in the
    chat, even though the result's first line says so. Watch it in the DMG; a reply-side nudge
    could be added if it matters.

### Phase 2: Repos a GitHub tool confirmed in this chat
- After a successful `github_release` or `repo:` search, write `"github_repo": "owner/repo"` into
  that turn's agent log-entry **metadata** (`meta_json`). It never appears in prompt text. The
  Phase 1 scan reads it too, and the newest of typed or confirmed wins. Then "Search GitHub for
  Ollama" followed by "read me its release notes" works without typing `ollama/ollama`.
- Bare-name searches don't count, because a top hit can be wrong. Only a release fetch or an exact
  `repo:` hit is confirmed.
- Tests: metadata written only on those two successes, read back by the scan, and newest wins
  across the two kinds.
- **Done 2026-12-11.**
  - Dispatcher: a successful release fetch (typed, remembered, or resolved by search) or an exact
    `repo:` hit writes `context["github_confirmed_repo"]`. `dispatch()` now keeps the caller's dict
    even when it's empty (`context if context is not None else {}`; it used to be
    `context or {}`), so the value always reaches the controller.
  - Controller: pops `github_confirmed_repo` before each dispatch. Both answer-logging sites (the
    streaming answer guard and `_dispatch`) pass `extra_metadata=_answer_log_metadata(...)`, read
    from the subtask context (built from `task.context`).
  - `add_agent_result(…, extra_metadata=None)` on `MemoryManager` and `_EphemeralMemory`; the
    value is merged into `meta_json`, which no prompt reads. `find_conversation_github_repo`
    also reads `metadata["github_repo"]` on agent entries; newest of the two kinds wins. The
    answer's text still never counts.
  - Tests: 12 new (4 scan, 5 dispatcher, 3 controller, including a real `MemoryManager` with the
    repo in metadata and not in the text). Full suite 2,972 passed, 0 failed.
  - Live check (in-memory conversation; the controller's own `_answer_log_metadata` applied to
    what the real dispatcher wrote back; real GitHub; gemma4:31b-cloud):
    - "Search GitHub for ollama/ollama" → `ollama/ollama` logged.
    - "Read me its release notes." → Ollama v0.40.22, no search.
    - "release notes for oMLX" → jundot/omlx (a search-resolved release confirms it).
    - "What's the latest release?" → oMLX 0.8.6rc1, no search.
  - **Open question:** "Search GitHub for Ollama." (bare name, top hit ollama/ollama) isn't
    confirmed, by the plan's rule. So the next turn, "Now read me the release notes.", fetched
    **oMLX** (the older confirmed repo), not Ollama. Proposed narrowing: a bare-name search
    confirms its top hit only when that hit's repo name equals the query exactly ("Ollama" →
    ollama/ollama yes; "Localist" → clips/metameric no).
  - **Fix (approved 2026-12-11):** `_github_name_matches()`. A repositories search with no typed
    or remembered repo confirms its top hit when that repo's name equals the query, ignoring case,
    with spaces treated as hyphens ("open webui" → open-webui). Code searches never confirm.
    3 tests; suite 2,975. Live rerun of the same six turns: "Search GitHub for Ollama." now logs
    ollama/ollama, and "Now read me the release notes." gives Ollama v0.40.22. The other five
    turns are unchanged.

### Phase 3 (decision 2): Your watched and pinned repos as a name book
- A bare name that equals the name of exactly one watched or pinned repo ("Localist" →
  mikelowcode/localist, "Ollama" → ollama/ollama):
  - `github_release`: use it directly instead of the top search hit. This also fixes
    "changelog for httpie"-type mismatches for repos you follow.
  - `github_search`: run the normal search, and put your repo first if it isn't already in the
    results. That fixes "Search Github for Localist." without losing the other hits.
- "My repo" with nothing remembered: if the watched and pinned list holds exactly one repo owned
  by you, use it; if several, the failure text lists them so the model can ask which one. Knowing
  "owned by you" needs your GitHub login, from one cached `GET /user` call with the token you
  already saved (decision 3).
- Reads the existing cache only. It doesn't refresh the feed or add GitHub calls, apart from the
  one cached `/user`.
- **Done 2026-12-11.**
  - Controller: `_known_github_repos()` reads the Watch feed cache keys plus the pinned list,
    deduplicated ignoring case, with no GitHub call. On GitHub turns it sets
    `context["github_known_repos"]`. It sets `context["github_login"]` only when the instruction
    mentions "my/our … repo" and nothing is remembered. All four keys are popped before every
    dispatch.
  - `github_watch.github_login()`: synchronous `GET /user` with a 5 s timeout, cached per token
    hash for the process. A failure is remembered for 10 minutes. It returns None with no token
    and never raises.
  - Dispatcher, `github_release`: after the Feed pin, typed repo and remembered repo, a "my/our"
    query uses the user's one owned known repo; several → a failure listing them ("Ask which
    one"); none → the existing ask-for-owner/repo text. A bare name that is exactly one known
    repo's name is used directly, with no search. Notes are generalised (`_repo_note` with
    remembered/owned/known wording).
  - Dispatcher, `github_search`: "search my repo" (nothing else named) → `repo:` for the one owned
    repo, or several → ask. A bare name matching one known repo → `_put_known_repo_first()`:
    nothing changes if it's already the top hit; otherwise one extra `repo:` lookup goes first,
    any lower copy is dropped, and the other hits stay. If the lookup fails, the result is
    unchanged.
  - Tests: 22 new (helpers, 10 dispatcher, 3 controller with a real `MemoryManager` watch cache
    and pins, 3 login cache). Full suite 2,997 passed, 0 failed.
  - Live check: your real watched list (ollama/ollama, jundot/omlx, microsoft/foundry-local,
    mikelowcode/localist; read-only from the app database), the real login lookup with the
    desktop app's token → `mikelowcode`, real GitHub, gemma4:31b-cloud:
    - "Search Github for Localist." → mikelowcode/localist first, then the 4 other hits.
    - "release notes for oMLX" → jundot/omlx 0.8.6rc1, no search.
    - New chat, "Compare the release notes of my public-beta repo" → mikelowcode/localist v0.1.9
      ("your public-beta repo").
    - New chat, "search my repo" → `repo:mikelowcode/localist`.

### Phase 4: Docs and release
- §14.23 (or a new §14.24), the §4.2 note, `localist-tools.md` ("name a repo once per chat"), a
  CHANGELOG bullet, sessions log, index rows.
- Live check on gemma4:31b-cloud with today's chat replayed in order, in one conversation.
- **Done 2026-12-11.** §14.24 (new) and a pointer in §14.23, index row 14, `localist-tools.md`,
  `localist-feeds.md`, `localist-privacy-and-data.md`, `setup-api-keys.md` (the token's new
  use), `PRIVACY.md` (the `/user` call), a CHANGELOG bullet (v0.1.10), release history, and
  sessions-log §113. §4.2 is unchanged: the planner wasn't touched. Suite 2,997 passed; the
  built-in docs checks pass. The live checks are in Phases 1–3.

## Known limits
- A follow-up with no GitHub words ("what changed in it?") isn't routed to a GitHub tool at all.
  The planner has no GitHub follow-up rule (its tool-fallback classifier skips any turn after a
  tool turn), so this plan doesn't fix it. Saying "release notes" or "repo" is still needed.
- Only GitHub-hosted repos. A pasted GitLab link isn't remembered.

## Decisions (resolved 2026-12-11; see Status)

1. **Phase 2 (repos a tool confirmed):** include it? (Recommended: yes. "Search Ollama" then "its
   release notes" is the natural next step.)
2. **Phase 3 (watched and pinned repos):** include it? And for search: (a) normal results with your
   repo put first (recommended: keeps the other hits), or (b) only your repo?
3. **"My repo" with nothing remembered:** look up your GitHub login once (cached) to pick your own
   repo from the watched list? (Recommended: yes. Only your saved token is sent to GitHub, which
   the Watch feed already does.) Or keep asking.
4. **Release:** v0.1.11 (recommended, since v0.1.10 is tagged and waiting for approval), or move
   the tag again?
