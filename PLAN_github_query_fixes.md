# PLAN: GitHub tools get the right query

Status: APPROVED 2026-12-11. Decisions: 1 include Phase D, 2 search `repo:owner/name`, 3 remembering
a stated repo is planned separately later (no Phase F), 4 ships in v0.1.10 (move the local tag and
rebuild the draft DMG).
Phase A DONE 2026-12-11. Phase B DONE 2026-12-11. Phase C DONE 2026-12-11. Phase D DONE 2026-12-11. Phase E DONE 2026-12-11. ALL PHASES DONE; committed, and the local v0.1.10 tag
moved (the user pushes and rebuilds the draft DMG).

## Goal

When you ask Localist to search GitHub or read release notes in normal wording, GitHub receives the
repo or project name, not your whole sentence. When a search still finds nothing, the model is told
so, instead of guessing at a reason.

## What today's chat shows (backend.log + mcp.log, 2026-12-11)

The planner chose the correct GitHub tool on all 9 GitHub-shaped turns. Every failure happened
after that, in the text the dispatcher sent to GitHub:

| Your message | Tool | Text sent to GitHub | Result |
|---|---|---|---|
| Summarize the release notes for the latest release of mikelowcode/localist (11:06, 11:21) | github_release | none: the Feed card pinned the repo and tag | ✅ |
| No, the .dmg file is just the packaged Mac app available on my public-beta repo. Compare the… | github_release | `No, the .dmg file is just the packaged Mac app available on my public-beta repo. Compare the` | ❌ 0 hits |
| My repository is mikelowcode/localist | github_search | `My repository is mikelowcode/localist` | ❌ 0 hits |
| Search Github for mikelowcode/localist and read me the release notes. | github_release | `Search Github for mikelowcode/localist and read me the` | ❌ 0 hits |
| Search Github for Localist. | github_search | `Search Github for Localist.` | ❌ 0 hits |
| Search Github for Ollama. | github_search | `Search Github for Ollama.` | ✅ by luck |

GitHub repo search only returns repos that match every word, so a whole sentence almost always
finds nothing. Both successes were Watch Feed card clicks (`PreviewsPanel.svelte:192–219`). Those
clicks pass `github_repo` and `github_tag` in the request context, so no search runs. That's why
the 11:21 retry worked and the typed request a minute earlier didn't.

## Root causes

1. **A typed `owner/repo` is never used directly.** `_run_github_release` skips the search only when
   `context["github_repo"]` is set (`mcp_tool_dispatcher.py:2223`). Only the Feed card sets it.
   `github_search` has no `owner/repo` handling at all.
2. **The "GitHub" wording is never removed.** `_run_github_search` reuses the web-search helper
   `_derive_initial_query` (`:3102`). Its filler list (`_WEB_SEARCH_FILLER_PREFIXES`, `:375`) has
   `search for ` but not `search github for `, and nothing removes trailing punctuation.
   `_derive_github_release_query` (`:2298`) has its own filler list, with the same gap.
3. **The release-name rule fails on common sentence shapes.** `_GITHUB_RELEASE_SUBJECT_RE` (`:504`)
   only matches when the sentence ends with "for/of/on X". Otherwise the fallback keeps everything
   before "release notes".
4. **The model never hears about a search with no hits.** A miss becomes
   `ToolResult(result="", success=False)` (`:2190`). The controller lists a failure for the model
   only when its text starts with `ERROR:` (`controller_agent.py:2326`), so an empty miss is left
   out of both the tool-results and tool-failures slots. The 11:22:53 prompt had no tool block at
   all, which is why the model blamed "natural language."
5. **A statement can start a search.** "My repository is mikelowcode/localist" matched the bare
   keyword `repository` in `_GITHUB_KEYWORDS` (`planner.py:380`). You were giving context, not
   asking for a search.

## Phases

### Phase A: Use a typed `owner/repo` directly
- New module-level `_GITHUB_OWNER_REPO_RE` in `mcp_tool_dispatcher.py`. It matches GitHub's name
  rules (owner: letters, digits and `-`, up to 39 characters; repo: letters, digits, `.`, `_`,
  `-`), with word boundaries. Also accept `github.com/owner/repo` without the scheme. (A message
  with a full `https://` URL already goes to `url_fetch` before the GitHub rules run.)
- Guards against false matches: skip anything that looks like a file path (more than two segments,
  or a file extension on the repo part, like `src/main.py`) or a date or fraction (`12/11`,
  `1/2`), and the `and/or` pattern.
- `_run_github_release`: when `github_repo` isn't in context, check the message for `owner/repo`
  first. On a match, skip the search and fetch the release directly. A missing repo then shows the
  existing "has no releases" or 404 error, which already reaches the model.
- `_run_github_search`: on a match, search `repo:owner/name` instead of free text. This returns
  that one repo, or nothing if it doesn't exist.
- Tests (`test_mcp_tool_dispatcher.py`): today's two `owner/repo` messages, plus non-matches
  (`src/main.py`, `12/11`, `and/or`, `a/b/c`), plus "context pin still wins over the message."
- **Done 2026-12-11.**
  - `_extract_github_owner_repo()` (module level) returns `(owner, repo, token)`. It accepts
    `owner/repo` and `[https://][www.]github.com/owner/repo[/…]`, and drops a trailing `.git` and
    trailing punctuation. It rejects: anything other than exactly two segments, a digits-only
    owner, another URL host, prose pairs (`and/or`, `TCP/IP`…), path-like owners (`src`, `docs`,
    `backend`…), and a repo ending in a common file extension. `js` and `io` aren't on that
    list, so `vercel/next.js` still matches.
  - `github_search`: an `owner/repo` becomes `repo:owner/name`, but only for a repositories
    search with no explicit `web_search_queries`. Found live before building: GitHub answers a
    `repo:` search for a repo that doesn't exist with **HTTP 422**, not zero results. That error
    is rewritten to `ERROR: github_search — no public GitHub repository named owner/repo (it
    doesn't exist, or it's private)`.
  - `github_release`: a context pin still wins. Otherwise a typed `owner/repo` skips the search.
    The version tag is read with that token removed, so `octo-org/sdk-2.0` never yields `2.0`.
    Docstrings updated; the old "no chat UI sets github_repo" claim was wrong (the Feed card sets
    it).
  - Tests: 34 new (`TestGithubOwnerRepoExtraction`, `TestGithubTypedOwnerRepo`). Full suite
    2,884 passed, 0 failed.
  - Live check: real dispatcher → dev localist-mcp → GitHub, with public repos.
    `repo:ollama/ollama` → 1 hit. A repo that doesn't exist → the new plain error. Releases for
    `ollama/ollama` and `github.com/cli/cli` → fetched directly, no search. "Search Github for
    Ollama." (Phase B's case) is unchanged, and its top hit is `github-search-downloader`, not
    `ollama/ollama`, which confirms it "worked" only by luck.
  - Side finding: the dev `backend/.env` `GITHUB_TOKEN` gets **401** from GitHub (stale), so the
    live check ran unauthenticated. The desktop app's own `.env` worked today.

### Phase B: Remove the GitHub wording from queries
- New `_derive_github_query(instruction)` used by `github_search`, and by `github_release` before
  its subject rule. It follows the pattern of the Wikipedia wording rules (`_WIKIPEDIA_FRAMING_RES`):
  - Remove the framing: "search/look on/check github for", "on/in/from github", "github's",
    "github repo(s)/repository for", and a leading "find/show me/look up (the) repo for".
  - Remove trailing punctuation and a trailing "please".
  - Stop at a follow-on clause that asks for something else: `and (read|show|tell|summarize|give)…`.
  - Keep GitHub qualifiers as they are (`language:`, `topic:`, `stars:`, `user:`, `org:`).
- Add `search github for `-style entries to `_GITHUB_RELEASE_FILLER_PREFIXES`. Let
  `_GITHUB_RELEASE_SUBJECT_RE` accept a trailing follow-on clause, so "release notes for X and
  summarize them" still finds X.
- Don't change `_WEB_SEARCH_FILLER_PREFIXES`. Web search and news search use it too.
- Tests: every failing query from today, each with its expected cleaned query. "Search Github for
  Localist." → `Localist`. "Search Github for mikelowcode/localist and read me the release notes."
  → `mikelowcode/localist` (then Phase A applies).
- Known limit: "…available on my public-beta repo. Compare the…" names no project, so no cleanup
  rule can turn it into a useful query. Phase C makes that case honest instead of silent.
- **Done 2026-12-11.**
  - New module-level `_strip_github_framing()` and `_derive_github_query()`, built from
    `_GITHUB_FOLLOW_ON_RE`, `_GITHUB_FRAMING_RES` and `_GITHUB_QUERY_FILLER_PREFIXES`.
    `github_search` uses `_derive_github_query` unless `web_search_queries` is supplied.
    `_WEB_SEARCH_FILLER_PREFIXES` is untouched.
  - Removed: the follow-on clause (after "and/then/,/." plus an action verb), framing ("search/
    look/check github for", "find the repo for", "on/in/from github", "the X github repo"),
    leading filler, a leading article, a trailing "repo"/"project", and trailing punctuation or
    "please". A bare "github" inside the topic stays ("github actions examples"), as do
    qualifiers.
  - `_derive_github_release_query`: runs on the framing-stripped text. The subject rule also gets
    one try on the original text, in case the cut clause held the name. That makes the planned
    `_GITHUB_RELEASE_FILLER_PREFIXES` / subject-regex changes unnecessary, so they weren't made.
  - Tests: 24 new (`TestGithubQueryDerivation`); one Phase A test now expects `FastAPI`. Full
    suite 2,908 passed, 0 failed.
  - Live check (public repos, unauthenticated): "Search Github for Ollama." → `Ollama` →
    ollama/ollama first (before: a random repo). "look up the FastAPI github repo" →
    fastapi/fastapi. "Is there a markdown linter on GitHub?" → markdownlint/markdownlint.
    "Search GitHub for the latest release of Ollama." → ollama v0.40.22 notes.
  - Limits seen live: "Search Github for Localist." now sends `Localist` and gets 5 hits, but
    mikelowcode/localist isn't among them (other repos share the name and rank higher). Typing
    `owner/repo` (Phase A), or remembering a stated repo (deferred plan), is the fix for that.
    The "release for a bare name" chain still takes the top hit: "changelog for httpie" →
    httpie/http-prompt, not httpie/cli. That predates this plan and is left as is.

### Phase C: Tell the model when GitHub found nothing
- `_execute_github_search_query`: on a miss, return
  `ERROR: github_search found no repositories for '<query>'` instead of `""`. The existing
  `[TOOL FAILED]` slot then shows the model exactly what was searched.
- `_run_github_release`: when the search that looks up the repo misses, say so in the same way
  ("could not find a repo matching '<query>'; ask the user for owner/repo").
- In the system prompt's tool guidance (the "If a tool fails…" line), add one sentence: when a
  GitHub search finds nothing, name the query you tried and ask for the exact `owner/repo`.
  Don't speculate about why.
- Scope: GitHub only. News and web misses already have their own fallback tiers, so don't change
  them.
- Tests: a miss produces a `[TOOL FAILED]` line containing the query, and a hit is unchanged.
- **Done 2026-12-11.**
  - `_execute_github_search_query`: a miss returns `_github_search_miss_text()`, i.e.
    `ERROR: github_search found no repositories|code results for '<query>'. Tell the user what was
    searched; if they meant a specific repo, ask for its exact owner/repo name. Don't guess why
    the search missed.` Because it starts with `ERROR:`, the controller's existing filter puts it
    in `[TOOL FAILED]`.
  - `_run_github_release`: when the search that looks up the repo misses, it returns
    `ERROR: github_release — no GitHub repo matched '<query>', so no release notes were fetched…`.
    Network and HTTP errors pass through unchanged.
  - **Changed from the plan:** the system prompt is untouched. The "If a tool fails…" line lives
    in your own `wiki/persona.md` (user data, not repo code), and it already says the right
    thing. The GitHub-specific advice sits in the failure text instead, so it's in the prompt
    only on a GitHub miss and doesn't change the cached prompt prefix.
  - Tests: 4 new (`TestGithubMissReachesModel`, including rendering through `PromptBuilder` into
    `[TOOL FAILED]` without truncation), 1 extended. Full suite 2,912 passed, 0 failed.
  - Live check: a real GitHub miss (`zqxjvplorb`), prompt built with your persona, sent straight
    to gemma4:31b-cloud (no backend, so nothing written). A/B, same prompt with and without the
    failure block:
    - search, before: printed a fake `_call:langsearch:search{…}` tool call as its reply.
      After: "I searched GitHub for repositories matching "zqxjvplorb," but no results were
      found. If you are looking for a specific repository, please provide the exact owner and
      repository name."
    - release notes, before: "I do not have any information about "zqxjvplorb"… Would you like
      me to search the web…" (no idea a GitHub lookup had run). After: "I cannot read the
      release notes because no GitHub repository matched 'zqxjvplorb'." Honest, but it didn't
      ask for owner/repo. Acceptable; watch it in the DMG check.

### Phase D: Don't search when you're only stating your repo
- `planner.py` `_priority3_github`: when the only keyword match is a weak one (`repo`, `repository`,
  `repositories`, `readme`), and the sentence states something ("my/our/the repo(sitory) is/lives
  at/=…") rather than asking, return None. The turn then routes as normal conversation.
  `github`, `pull request` and `github issue` keep triggering as they do now.
- Tests (`test_planner_phase3.py`): "My repository is mikelowcode/localist" → no github tool;
  "show me my repo mikelowcode/localist", "search my repository for X" and
  "what's in the localist repo?" → github_search.
- Optional follow-on, not part of this plan: remember a stated repo for the rest of the
  conversation (working state), so "read me the release notes" on the next turn uses it. See
  decision 3.
- **Done 2026-12-11.**
  - `planner.py`: `_GITHUB_WEAK_KEYWORDS` (`repo`, `repository`, `repositories`, `readme`) and
    `_GITHUB_REPO_STATEMENT_RE`. `_priority3_github` returns None when no strong keyword matches,
    the turn starts with an optional "no/ok/fyi/btw/just so you know…" and then "my/our/the/this/
    that [up to 3 words] repo(sitory)", followed by is/was/lives/sits/can be found/name is or
    `=`/`:`, and the turn has no "?". Strong keywords are checked explicitly, because
    `_any_whole_word` returns an arbitrary frozenset member.
  - Tests: 14 new in `test_planner_phase3.py`: 7 statements that no longer search, and 7
    requests that still do (including "my repo is X, what's in it?" and "my github repo is X").
    Full suite 2,926 passed, 0 failed.
  - Live check: replayed today's 10 relevant chat messages through the planner. Only "My
    repository is mikelowcode/localist" changed (github_search → none); the other 9 route
    exactly as in today's log. Semantic scoring wasn't part of the replay, because it needs the
    real database (the dev setup shares the packaged app's database).

### Phase E: Docs and release
- Spec §14.11 and §14.12 (query handling, `owner/repo` shortcut, honest misses) and §4 for the D
  rule. Update their rows in `LOCALIST-Architecture.md`.
- Built-in docs: `docs/wiki-seed/localist-tools.md` (GitHub bullet: typing `owner/repo` gives an
  exact result).
- CHANGELOG bullet tagged with the target version. Sessions-log §112.
- Full suite plus a live check on gemma4:31b-cloud (hybrid off) with today's six messages.
- **Docs done 2026-12-11** (uncommitted): §14.23 (new), update pointers in §14.11 and §14.12, a
  §4.2 Priority 3-github / 3-github-release entry with the statement guard, index rows 4 and 14,
  `localist-tools.md` and `localist-release-history.md`, a CHANGELOG bullet (v0.1.10), sessions-log
  §112. Suite 2,926 passed; the built-in docs checks pass. Corrected the test count: Phase C added
  4 tests, not 5 (76 in total).
- **Live check (2026-12-11):** today's six messages, real planner → real GitHub → gemma4:31b-cloud.
  - "My repository is mikelowcode/localist" → no tool; the model acknowledges it.
  - "Search Github for mikelowcode/localist and read me the release notes." and "Summarize the
    release notes for the latest release of mikelowcode/localist" → v0.1.9 notes fetched
    directly and summarized. v0.1.10 is still a draft, so v0.1.9 is the latest.
  - "Search Github for Ollama." → ollama/ollama first, with an accurate summary.
  - "Search Github for Localist." → 5 other repos named Localist, listed honestly (known limit).
  - **New finding:** "…available on my public-beta repo. Compare the release notes" derives
    `my public-beta repo`, which resolves to an unrelated stranger's repo (no releases), and the
    reply talks about that repo. Before Phase B it found nothing; now it finds the wrong thing.
    "my … repo" means the user's own repo, which Localist can't know yet.
  - Minor: the persona calls GitHub results "web search returned…".
  - **Fix (approved 2026-12-11):** `_GITHUB_OWN_REPO_QUERY_RE`. A release query starting with
    "my"/"our" isn't searched; the failure text asks for the exact owner/repo. 3 tests (two
    own-repo phrasings, and `mypy` still searches). Suite 2,929. Live: the reply is now "I need the
    exact **owner/repo name** … to access your public-beta repository".
  - Committed, and the local v0.1.10 tag moved (the user pushes).

## Decisions (resolved 2026-12-11; see Status)

1. **Phase D: include it, or leave it for later?** (Recommended: include it. It's small, and today
   it fired a search you didn't ask for.)
2. **`owner/repo` in a github_search request:** (a) search `repo:owner/name` (recommended: it keeps
   the result format and the reply shape the same), or (b) go straight to `github_read` and show
   the README.
3. **Remember a stated repo for the conversation:** add it as Phase F now, or plan it separately
   later? (Recommended: plan it later. It touches working state, which is a separate area.)
4. **Release:** fold this into v0.1.10 (move the local tag again and rebuild the draft DMG), or
   ship it in v0.1.11?
