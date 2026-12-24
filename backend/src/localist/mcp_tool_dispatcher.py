"""
Localist — MCP Tool Dispatcher
============================
Was originally a drop-in replacement for the now-deleted ToolDispatcher
(tool_dispatcher.py) at the controller_agent.py dispatch seam; as of Phase
4 (cleanup, 2026-07-03) that legacy class is gone entirely — "file_op",
"url_fetch", "web_search", "research", "chart", "news_search",
"github_search"/"github_read"/"github_release", and "hacker_news_search"
are the only tool names Planner ever routes to tools_to_call (see
planner.py's P3/P3-news/P3-github/P3-github-release/P3-hacker-news/P3b),
and all are served over the
localist-mcp service (mcp_server/, port 8003) via the MCP SSE transport
(research is a client-side loop over the same web_search/url_fetch MCP
tools, not a distinct MCP tool of its own). Any other tool name is
unrecognized and produces an inline error ToolResult — the one remaining
piece of what used to be ToolDispatcher's "else" branch, ported inline
rather than kept as an excuse to hold onto a whole extra class.

github_search/github_read/github_release: public-repo GitHub REST reads
(search, file/README/directory content, and release notes) — the GitHub
counterpart to news_search, minus a fallback tier (GitHub's Search API
has no NewsAPI-style miss/error split worth a second provider).
github_search and github_release are routed by Planner keyword gates
(P3-github, P3-github-release); github_read follows github_search when a
P3-github turn asks to read a repo (README, summary, a named file —
PLAN_tool_fetch_targeting.md, Phase D) and reads the repo that search
confirmed, a typed owner/repo, or a caller-pinned context["github_repo"]
(the Feed panel's pin), since Planner's keyword gates can only detect that
a GitHub-shaped request was made, not which repo — github_release works around this for
its own case by chaining a github_search call to resolve a bare project
name to owner/repo (see _run_github_release). An owner/repo typed in the
instruction skips that search, and makes github_search an exact
"repo:owner/name" lookup (_extract_github_owner_repo). See mcp_server/github.py
for the tool implementations — all three are read-only (GET-only), no
archive/CLI paths.

news_search (news-query-routing plan, 2026-07-22): tries the NewsAPI-backed
news_search MCP tool first; on a miss (NewsAPI empty/errored result — see
mcp_server/news_search.py's is_miss) or on localist-mcp being unreachable,
falls through to the same _execute_web_search_query() helper web_search
already uses, reusing the original derived query rather than re-deriving a
generic one. Both the failed tier-1 attempt and the fallback attempt are
returned (not just the winner) so Slot 5 and controller_agent.py's Step 3b
corpus fallback see the full picture — same "return every ToolResult
produced, not just the winning one" convention _run_research_loop already
established. The fallback ToolResult is retagged tool_name="news_search:
brave_fallback" for provenance (so a transcript/log makes it visible when
NewsAPI's key/quota needs attention); Step 3b's web_search-failure check
was extended with an `r.tool_name.startswith("news_search")` clause to
keep matching it after the rename, mirroring the `or r.tool_name ==
"research"` clause already added there for the same reason.

url_fetch (Phase 2): extracts the first http(s):// URL from the
instruction (or context["fetch_url"] if already resolved upstream), calls
the fetch_url MCP tool, and formats the result the same way the legacy
ToolDispatcher._run_url_fetch did. This retired the standalone Fetcher
microservice (port 8002) — fetch_url ports its /extract path in-process on
localist-mcp instead.

url_fetch / Ollama Cloud (ollama-web-search-mcp-tool-scoping.md §5,
2026-07-31): Ollama Cloud's web_fetch API is a fallback-only tier
underneath fetch_url — no primary mode, no config toggle, no Planner
visibility (§5.4), unlike web_search's WEB_SEARCH_PROVIDER. When
_execute_fetcher_url_fetch's result has success=False — and the failure
isn't localist-mcp itself being unreachable (_MCP_UNREACHABLE_PREFIX, same
suppression rule as web_search's fallback) — _run_url_fetch falls through
to the shared _run_ollama_url_fetch() helper, retagging the result
tool_name="url_fetch:ollama_fallback". Note there is no distinct
"successful but empty" case to detect here the way web_search has
result_count==0: mcp_server/url_fetch.py's _extract() already raises
ValueError on empty extraction (paywalls/login walls), which surfaces as
is_error=True indistinguishable from any other tool-level failure by the
time it reaches this dispatcher — so the fallback trigger is simply "not
success", confirmed by reading the actual extraction code rather than
assumed. ollama_web_fetch's MCP-layer response is pre-normalized to
fetch_url's own dict shape (mcp_server/ollama_web_fetch.py), so both
tiers share one result-formatting helper (_format_fetch_result_text) —
nothing downstream needs to branch on which tier answered.

§14.20 (2026-11-14) narrowed that tier: Ollama Cloud web_fetch now runs
only when no key is saved for the active SEARCH_PROVIDER
(_search_key_available). Every fetch first gets one local retry on a
transient error (_fetch_url_local_with_retry). With a key saved, a direct
"url_fetch" falls back to a web search for the URL
(_run_url_search_fallback, tagged "url_fetch:search_fallback"), while
_fetch_pinned_article and _run_research_loop (search_fallback=False) just
report the local failure — they have search results of their own to fall
back on. _enrich_top_result never uses _run_url_fetch: it is local-only,
moving to the next search-result URL instead, and never calls Ollama.

web_search (Phase 3): ports ToolDispatcher._run_web_search's query
resolution verbatim (explicit context["web_search_queries"], else derived
from the instruction) and calls the web_search MCP tool once per query, up
to _MAX_WEB_QUERIES. Locked decision: the legacy runtime.infer()
hallucination fallback for a missing LANGSEARCH_API_KEY is gone — that
path now produces a clean success=False ToolResult, same as any other
web_search failure, so controller_agent.py's existing corpus fallback
(Step 3b) is what grounds the answer instead.

web_search / Ollama Cloud (ollama-web-search-mcp-tool-scoping.md,
2026-07-31): Ollama Cloud is a second provider underneath web_search,
selected by WEB_SEARCH_PROVIDER (default "brave", read fresh on every
call — see _execute_web_search_query). "ollama" makes it the sole
primary — Brave is never called, works with BRAVE_API_KEY entirely
absent. "brave" (default) tries the existing web_search tool first and
falls through to the same _run_ollama_web_search() helper when Brave's
result is empty (result_count == 0) or failed, retagging the fallback
tool_name="web_search:ollama_fallback" (primary-Ollama results are
tagged "web_search:ollama_primary") — the Planner-facing tool identity
never changes; tools_to_call is still only ever "web_search". Since
_execute_web_search_query is the single per-query call point shared by
_run_web_search, _run_news_search's tier-2 fallback, and
_run_research_loop, all three transparently gained Ollama coverage from
one change.

research: a bounded search/evaluate/reformulate/fetch loop
(_run_research_loop) that Planner routes to instead of "web_search" when
the instruction's cosine similarity to planner.py's research_intent
template group clears _RESEARCH_INTENT_THRESHOLD (gated behind
LOCALIST_RESEARCH_LOOP_ENABLED, off by default) — for requests that need a
specific, extractable fact (price, spec, plan tier) run down rather than a
single search-and-answer. Up to _MAX_RESEARCH_ITERATIONS rounds of
web_search, each followed by a cheap runtime.infer() yes/no gate check
(and, if inconclusive, a url_fetch of the top candidate result re-checked
against the same gate) and, on failure, a runtime.infer() query
reformulation before retrying. Every ToolResult produced along the way is
returned — not just the winning one — so it drops into the same
dispatched_tool_results handling web_search already uses.

chart (_run_chart): promotes diagnostics/diag_shadow_chart_toolcall_v4_full.
py's measured pipeline to production — a bounded runtime.infer() call with
chart_tool_schema.SYSTEM_PROMPT_FEWSHOT at temperature=0.0 to extract
generate_chart arguments from the instruction, repaired via
json_envelope_repair.repair_envelope() and validated via
chart_tool_schema.validate_chart_arguments(); on a malformed envelope, one
retry at temperature=0.3 (final). On success, dispatches to the
generate_chart MCP tool and returns a ToolResult whose .result is only the
tool's "summary" field (png_path/chart_config ride in .artifact instead —
see prompt_builder.ToolResult.artifact — never in the prompt-facing
.result). On failure (post-retry still malformed, schema-invalid, or the
model legitimately declines), returns None rather than an ERROR-shaped
ToolResult — a deliberate deviation from every other tool here, see
_dispatch_async's chart branch for why.

Session lifecycle: dispatch() opens one MCP ClientSession (SSE transport)
and reuses it for every tool invocation made during that dispatch() call —
including multiple web_search queries and a research loop's internal
search/fetch calls — closing it on the way out regardless of outcome.
Session reuse is scoped to a single dispatch() call only; it is not
persisted across separate HTTP requests/dispatch() invocations (see
MCPToolDispatcher._dispatch_async's docstring).

Reference: §6 of LOCALIST-Architecture.md; Phase 1 MCP migration; Phase 2
url_fetch wiring + Fetcher retirement; Phase 3 web_search migration; Phase
4 cleanup (ToolDispatcher deletion); MCP follow-up (session reuse); research
loop addition (2026-07-16).
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import uuid
from contextlib import AsyncExitStack
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from mcp import ClientSession
from mcp.client.sse import sse_client

from .chart_tool_schema import KNOWN_TOOL_NAMES, SYSTEM_PROMPT_FEWSHOT, validate_chart_arguments
from .json_envelope_repair import repair_envelope
from . import wikipedia_match
from .news_targets import TODAY_WORD, NewsShape, find_outlet, is_daily_brief_request, news_request_shape, normalize_apostrophes, wants_fresh_brief
from .result_refs import find_repo_ref, find_story_ref, github_repo_from_url, hn_story_id, refers_back
from .query_text import (
    key_terms,
    mentions_subject,
    narrower_query,
    quoted_title,
    result_blocks,
    strip_request_framing,
    subject_terms,
)
from .mcp_server.news_search import _normalize_article_url
from .prompt_builder import ToolResult

logger = logging.getLogger(__name__)

# localist-mcp service endpoint (standalone service on port 8003)
_MCP_SERVER_URL: str = os.environ.get(
    "LOCALIST_MCP_URL", "http://localhost:8003"
) + "/sse"

# file_op_action -> MCP tool name
_FILE_OP_TOOL_MAP: dict[str, str] = {
    "read":   "read_file",
    "write":  "write_file",
    "append": "append_file",
}

# Straightforward http(s):// URL extraction from an instruction — same
# pattern legacy ToolDispatcher._run_url_fetch used.
#
# 2026-07-16: ] and ) added to the excluded-character class after a live
# research loop run confirmed mcp_server/web_search.py's result formatting
# (f"• {title}\n  {body}\n  [{url}]") — every URL wrapped in literal
# [...] — caused this regex to capture the trailing "]" as part of the URL
# (e.g. ".../apple]"), which then 404'd when passed to url_fetch. Markdown
# links and parenthetical citations wrap URLs in ()/[] the same way, so
# this is a shared-regex fix, not a research-loop-specific one — this
# pattern also backs _run_url_fetch's instruction-text extraction, where a
# user pasting a bracket- or paren-wrapped URL would hit the identical bug,
# just not yet observed live.
#
# 2026-11-15 (§14.21): ")" is allowed again when it closes a "(" opened
# inside the URL itself. Wikipedia titles carry parentheses
# ("…/wiki/Mercury_(planet)"), and the blanket exclusion cut that to
# "…/Mercury_(planet" — a different page. An unbalanced ")" (the one
# wrapping "(https://…)" in prose) still ends the match, as before.
_URL_CHAR = r"[^\s\"'>\]()]"
_URL_RE = re.compile(rf"https?://(?:{_URL_CHAR}|\({_URL_CHAR}*\))+")

# github_release repo resolution — specifically the *bracketed* [{url}]
# line search_format.py's docstring documents as load-bearing, not "the
# first URL anywhere in the text" the way _URL_RE/_extract_first_url()
# scan (an existing, narrower vulnerability those two share: a hit's own
# description/summary text can legitimately contain an unrelated URL —
# e.g. a project linking its Twitter/docs page — that appears earlier in
# the string than the bracketed repo URL itself). Caught live, 2026-07-29:
# searching "httpie" surfaced a top hit whose description embedded
# "https://twitter.com/httpie" before its own "[https://github.com/
# httpie/http-prompt]" line, and _URL_RE.search() (unanchored) grabbed
# the Twitter URL first, which parses to only one path segment and
# correctly fails the owner/repo check — but for the wrong reason, and
# would have silently resolved to a bogus repo entirely if the stray URL
# had happened to have two path segments instead of one. Anchoring to the
# `[...]` wrapper specifically avoids this whole class of false match.
_GITHUB_SEARCH_BRACKETED_URL_RE = re.compile(r"\[(https?://[^\s\]]+)\]")

# Typed owner/repo in the instruction (github query fixes, Phase A,
# 2026-12-11). Before this, only a context["github_repo"] pin (set by the
# Watch Feed card) skipped the free-text search, so a user typing
# "mikelowcode/localist" still had the whole sentence sent to GitHub's
# repo search, which ANDs every word and found nothing. Owner: GitHub's
# username rule (letters/digits, single inner hyphens, max 39). Repo:
# letters/digits/"."/"_"/"-" (dots are real: vercel/next.js, socket.io).
_GITHUB_OWNER_SEGMENT_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$")
_GITHUB_REPO_SEGMENT_RE  = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_GITHUB_HOST_PREFIX_RE   = re.compile(r"^(?:https?://)?(?:www\.)?github\.com/", re.IGNORECASE)
# Punctuation peeled off a whitespace-split token before it's checked:
# prose wrapping ("(owner/repo)", "`owner/repo`", "owner/repo.") — not
# part of either name.
_GITHUB_TOKEN_STRIP = "\"'`()[]{}<>,;:!?*"
# A bare "a/b" that's really a file path: the repo part ends in a common
# file extension. "js"/"io" are deliberately absent (vercel/next.js,
# socketio/socket.io are real repos).
_GITHUB_FILE_EXTENSIONS: frozenset[str] = frozenset({
    "py", "md", "txt", "json", "yaml", "yml", "toml", "ts", "tsx", "jsx",
    "svelte", "html", "css", "sh", "swift", "c", "h", "cpp", "java", "rb",
    "pdf", "png", "jpg", "jpeg", "gif", "heic", "csv", "log", "env", "lock",
    "cfg", "ini", "xml", "sql", "dmg", "zip",
})
# Bare (no github.com prefix) slash pairs that are prose or paths, not
# repos. Lowercased "owner/repo" compare, plus path-ish first segments.
_GITHUB_NOT_REPO_PAIRS: frozenset[str] = frozenset({
    "and/or", "either/or", "he/she", "his/her", "him/her", "she/her",
    "he/him", "they/them", "w/o", "n/a", "i/o", "tcp/ip", "yes/no",
    "on/off", "input/output", "read/write", "client/server", "true/false",
    "pros/cons", "am/pm", "km/h", "mi/h",
})
_GITHUB_NOT_OWNER_SEGMENTS: frozenset[str] = frozenset({
    "src", "lib", "docs", "doc", "tests", "test", "bin", "etc", "usr",
    "home", "var", "tmp", "users", "volumes", "library", "applications",
    "backend", "frontend", "scripts", "wiki", "raw",
})


def _extract_github_owner_repo(instruction: str) -> tuple[str, str, str] | None:
    """
    First typed owner/repo in the instruction, as (owner, repo, token) —
    token is the raw whitespace-split text it came from, so callers can
    drop it before other derivation (e.g. version-tag matching). None when
    there isn't one.

    Accepts "owner/repo" and "github.com/owner/repo[/...]" (with or
    without https:// or www.; extra path segments after a github.com
    prefix are ignored, so a releases/blob link still names its repo).
    A bare token must be exactly two segments, so "a/b/c" paths and
    "12/11/2026" dates never match. Also rejected: a digits-only owner
    ("24/7", "12/11"), a repo with a common file extension ("src/main.py"),
    prose pairs ("and/or"), path-ish owners ("docs/setup"), and any other
    URL host. A trailing ".git" and sentence-ending "." are dropped.
    """
    for raw_token in instruction.split():
        # Trailing "." goes with the other trailing punctuation (a
        # sentence-ending "owner/repo." or "`owner/repo`."); a leading one
        # stays, so ".github/workflows" never turns into "github/workflows".
        token = raw_token.lstrip(_GITHUB_TOKEN_STRIP).rstrip(_GITHUB_TOKEN_STRIP + ".")
        if "/" not in token:
            continue
        host_match = _GITHUB_HOST_PREFIX_RE.match(token)
        if host_match:
            segments = token[host_match.end():].split("/")[:2]
        elif "://" in token or token.lower().startswith("www."):
            continue
        else:
            segments = token.split("/")
            if len(segments) != 2:
                continue
        if len(segments) != 2:
            continue
        owner, repo = segments
        if repo.lower().endswith(".git"):
            repo = repo[:-4]
        if not owner or not repo or repo in (".", ".."):
            continue
        if not _GITHUB_OWNER_SEGMENT_RE.match(owner) or not _GITHUB_REPO_SEGMENT_RE.match(repo):
            continue
        if owner.isdigit():
            continue
        if not host_match:
            if f"{owner}/{repo}".lower() in _GITHUB_NOT_REPO_PAIRS:
                continue
            if owner.lower() in _GITHUB_NOT_OWNER_SEGMENTS:
                continue
            if "." in repo and repo.rsplit(".", 1)[1].lower() in _GITHUB_FILE_EXTENSIONS:
                continue
        return owner, repo, raw_token
    return None


# GitHub query cleanup (github query fixes, Phase B, 2026-12-11). Before
# this, github_search reused web search's _derive_initial_query, whose
# filler list has "search for " but not "search github for ", so "Search
# Github for Localist." went to GitHub verbatim, and GitHub's repo search
# (every word must match) found nothing. Same idea as
# _WIKIPEDIA_FRAMING_RES: remove the "GitHub" wording, keep the topic.
# Kept apart from _WEB_SEARCH_FILLER_PREFIXES, which web/news search share.
#
# A follow-on clause asking for something else ("… and read me the release
# notes", "…, then summarize it") is cut first: it's the request, not the
# thing to search for.
_GITHUB_ACTION_VERBS = (
    r"(?:read|show|tell|summari[sz]e|give|list|explain|describe|compare|"
    r"get|fetch|open|check|find)"
)
_GITHUB_FOLLOW_ON_RE = re.compile(
    rf"(?:\s+(?:and|then)\s+|\s*,\s*(?:and\s+|then\s+)?|\s*[.;]\s+(?:and\s+|then\s+)?)"
    rf"(?:also\s+)?{_GITHUB_ACTION_VERBS}\b.*$",
    re.IGNORECASE | re.DOTALL,
)
_GITHUB_REPO_NOUN = r"(?:repos?|repository|repositories|projects?)"
_GITHUB_FRAMING_RES: tuple[re.Pattern[str], ...] = (
    # "search github for X", "look on GitHub for X", "can you check github about X"
    re.compile(
        r"^\s*(?:(?:please|can you|could you|would you)\s+)*"
        r"(?:search|look|check|browse|find|hunt)\s+(?:on\s+|in\s+|through\s+)?"
        r"github(?:\.com)?(?:\s+(?:for|about))?\b\s*",
        re.IGNORECASE,
    ),
    # "find the repo for X", "show me the github repository called X"
    re.compile(
        rf"^\s*(?:(?:please|can you|could you|would you)\s+)*"
        rf"(?:find|show|get|look up|search for|search)\s+(?:me\s+)?(?:the\s+|a\s+)?"
        rf"(?:github\s+)?{_GITHUB_REPO_NOUN}\s+(?:for|of|called|named|about|on)\s+",
        re.IGNORECASE,
    ),
    # "… on GitHub", "… from github.com"
    re.compile(r"\s*\b(?:on|in|from|via|at|using)\s+github(?:\.com)?\b", re.IGNORECASE),
    # "the FastAPI github repo", "GitHub's project page"
    re.compile(rf"\s*\bgithub(?:'s|’s)?\s+(?:{_GITHUB_REPO_NOUN}|page)\b", re.IGNORECASE),
)
_GITHUB_TRAILING_REPO_NOUN_RE = re.compile(rf"\s+{_GITHUB_REPO_NOUN}\s*$", re.IGNORECASE)
# Repo-stats wording (Phase J of PLAN_tool_fetch_targeting.md, 2026-12-19):
# "How many stars does the repo have?" was searched word for word.
#   "how many stars does fastapi have"  -> "fastapi"
#   "star count of allenai/molmoweb"    -> "allenai/molmoweb"
#   "what's the license of pallets/flask" -> "pallets/flask"
_GITHUB_STAT = (
    r"(?:stars?|stargazers?|forks?|watchers?|contributors?|licen[sc]e|"
    r"(?:star|fork|stargazer|watcher|contributor)\s+count)"
)
_GITHUB_STATS_LEADING_RE = re.compile(
    rf"^(?:how\s+many|what(?:'s|’s|\s+is|\s+are)?(?:\s+the)?(?:\s+number\s+of)?|"
    rf"(?:the\s+)?number\s+of)?\s*{_GITHUB_STAT}\s+(?:does|do|did|has|have|of|for|on|in|to)\s+",
    re.IGNORECASE,
)
_GITHUB_STATS_TRAILING_RE = re.compile(r"\s+(?:have|has|got|get)\s*\??\s*$", re.IGNORECASE)
_GITHUB_TRAILING_JUNK_RE      = re.compile(r"(?:[\s.,;:!?]|\bplease\b)+$", re.IGNORECASE)
_GITHUB_QUERY_FILLER_PREFIXES: tuple[str, ...] = (
    "what's the ", "what is the ", "what are the ", "what's ", "what is ",
    "is there a ", "is there an ", "are there any ", "are there ",
    "find me ", "find the ", "find ", "show me the ", "show me ",
    "look up the ", "look up ", "search for ", "tell me about ",
    "get me ", "get the ", "get ", "check out ",
)


# Read wording around the repo name (Phase D of PLAN_tool_fetch_targeting.md):
# "summarize the ollama repo" searched for "summarize the ollama", which no
# repo name matches exactly, so the follow-on github_read had nothing
# confirmed to read. Only _derive_github_query uses these; github_release's
# derivation keeps its own shape.
_GITHUB_READ_FRAMING_RES: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"^(?:(?:yes|ok|okay|please|now|so)[,.!]?\s+)*(?:i\s+(?:want|need|would like|'d like)\s+"
        r"|can you\s+|could you\s+|give me\s+|get me\s+|show me\s+)?"
        r"(?:(?:a|an|the)\s+)?(?:quick\s+|short\s+|brief\s+)?"
        r"(?:summ?ar(?:y|ize|ise)|summery|overview|rundown)\s+(?:on|of|for|about)?\s*",
        re.IGNORECASE,
    ),
    re.compile(r"^(?:summ?ari[sz]e|summery|explain|describe)\s+", re.IGNORECASE),
    re.compile(
        r"^(?:(?:yes|ok|okay|please|now|so)[,.!]?\s+)*(?:can you\s+|could you\s+)?"
        r"(?:fetch|read|get|show me|open|pull up|search for)\s+(?:me\s+)?(?:the\s+)?"
        r"read[\s-]?me(?:\.\w+)?\s+(?:of|for|from|in)\s+",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:(?:yes|ok|okay|please|now|so)[,.!]?\s+)*(?:can you\s+|could you\s+)?"
        r"(?:fetch|read|get|show me|pull up)\s+(?:me\s+)?",
        re.IGNORECASE,
    ),
    re.compile(r"^what(?:'s|\s+is)\s+in\s+", re.IGNORECASE),
    re.compile(r"^what\s+(?:does|do)\s+", re.IGNORECASE),
    re.compile(r"\s+(?:do|about|for)\s*\??\s*$", re.IGNORECASE),
    re.compile(r"\s+read[\s-]?me(?:\.\w+)?\b.*$", re.IGNORECASE),
    re.compile(r"\s+and\s+(?:summ?ari[sz]e|explain|describe)\b.*$", re.IGNORECASE),
)


def _strip_github_framing(instruction: str) -> str:
    """The instruction with any follow-on clause cut and the "GitHub"
    wording removed (see _GITHUB_FRAMING_RES). Filler words and articles
    are left alone: github_release's own derivation still needs its
    "release notes for X" shape intact. "" when nothing is left."""
    text = _LEADING_SLASH_COMMAND_RE.sub("", instruction).strip()
    text = _GITHUB_FOLLOW_ON_RE.sub("", text)
    for pattern in _GITHUB_FRAMING_RES:
        text = pattern.sub(" ", text, count=1)
    text = _GITHUB_TRAILING_JUNK_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


_GITHUB_SEARCH_MISS_PREFIX = "ERROR: github_search found no"

# github_release: a derived repo query that starts with "my"/"our" ("my
# public-beta repo") points at the user's own repo, not a searchable name.
_GITHUB_OWN_REPO_QUERY_RE = re.compile(r"^\s*(?:my|our)\b", re.IGNORECASE)


# Remembered repo (PLAN_remember_stated_repo.md, Phase 1, 2026-12-11).
# controller_agent sets context["github_conversation_repo"] to the newest
# owner/repo the user typed in this conversation (find_conversation_github_repo).
# The dispatcher uses it only when the instruction names no repo itself and
# no Feed-card pin is set, and only for a request that refers to the user's
# own repo, points back at it, names no project, or names that repo — never
# for a request about some other project.
_GITHUB_OWN_REPO_MENTION_RE = re.compile(
    r"\b(?:my|our)\s+(?:[\w.-]+\s+){0,3}?(?:repo|repository|project)\b", re.IGNORECASE,
)
_GITHUB_DEICTIC_WORDS: frozenset[str] = frozenset({"it", "its", "this", "that", "there"})
_GITHUB_DEICTIC_REPO_RE = re.compile(
    r"\b(?:the|this|that)\s+(?:repo|repository|project)\b", re.IGNORECASE,
)
# Words that say what to do or what kind of thing, not which project. What's
# left after removing these (and the framing) is the request's subject.
_GITHUB_NON_SUBJECT_WORDS: frozenset[str] = frozenset({
    "a", "an", "the", "me", "us", "i", "you", "we", "my", "our", "your", "it", "its",
    "this", "that", "these", "those", "there", "one", "ones",
    "read", "show", "tell", "give", "get", "fetch", "summarize", "summarise", "check",
    "find", "search", "look", "see", "open", "list", "explain", "describe", "compare",
    "go", "want", "like", "need", "please", "can", "could", "would", "will", "do",
    "does", "did", "is", "are", "was", "were", "be", "what", "whats", "what's", "how",
    "about", "for", "of", "on", "in", "at", "to", "from", "with", "up", "out", "and",
    "then", "also", "now", "again", "so", "ok", "okay", "no", "yes", "hey", "any",
    "latest", "last", "newest", "new", "current", "recent", "release", "releases",
    "notes", "note", "changelog", "changes", "changed", "version", "tag",
    "github", "repo", "repos", "repository", "repositories", "project", "page",
    # Repo stats (Phase J, 2026-12-19): "How many stars does the repo have?"
    # read as a request about a project called "many stars have", so the
    # remembered repo was skipped. Not "open" ("open webui") or "issues"
    # ("issues with X" can name a topic).
    "stars", "star", "stargazers", "forks", "fork", "watchers", "count", "number",
    "many", "much", "have", "has", "size", "license", "language", "languages",
    "contributors", "updated", "which", "use", "uses", "using",
    # What to read (Phase D of PLAN_followups_and_history.md, 2026-12-19):
    # "Summarize the README" read as a project called "readme", so the
    # remembered repo was skipped and GitHub was searched for the sentence.
    # A file name ("setup.py") is dropped in _github_subject_words.
    "readme", "file", "files", "docs", "code", "source", "summary", "overview",
    "content", "contents",
})
# Read wording with no project named: "Summarize the README", "show me the
# file setup.py". With a remembered repo, that repo; with none, ask.
_GITHUB_READ_WORDING_RE = re.compile(
    r"\b(?:read[\s-]?me(?:\.\w+)?|summ?ar(?:y|ize|ise)|summery|overview|contents?|files?|source|docs)\b",
    re.IGNORECASE,
)
_GITHUB_SUBJECT_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9._'-]*")


def _turn_linked_repos(entry: dict[str, Any]) -> list[str]:
    """Distinct GitHub repos linked by one answer entry's earlier results
    (metadata["result_refs"]), in result order. GitHub search listings
    don't count: a list of five candidate repos names none of them."""
    repos: list[str] = []
    for ref in (entry.get("metadata") or {}).get("result_refs") or []:
        if not isinstance(ref, dict) or str(ref.get("tool", "")).startswith("github_search"):
            continue
        repo = github_repo_from_url(str(ref.get("url") or ""))
        if repo and repo.lower() not in {r.lower() for r in repos}:
            repos.append(repo)
    return repos


def _answer_names_repo(content: str, repo: str) -> bool:
    """Whether an answer's text names `repo` ("owner/repo" or its bare
    name, as a whole word, any case)."""
    name = repo.partition("/")[2]
    return any(
        re.search(rf"(?<![\w.-]){re.escape(word)}(?![\w-])", content, re.IGNORECASE)
        for word in (repo, name)
    )


def find_conversation_github_repo(entries: list[dict[str, Any]]) -> str | None:
    """
    The newest repo in a conversation, as "owner/repo", or None. `entries`
    are conversation-log dicts (role, content, metadata) in chronological
    order, as get_context_window() returns them. Three kinds count, newest
    first whichever it is:

      - an owner/repo the user typed (Phase 1). The text of an answer never
        counts by itself: the model can name any repo.
      - a repo a GitHub tool confirmed on an earlier turn (Phase 2): a
        fetched release or an exact repo: hit, stored as
        metadata["github_repo"] on that turn's answer entry. Never in the
        answer text, so it never reaches a prompt.
      - a repo linked by that turn's results (metadata["result_refs"]; Phase
        D of PLAN_followups_and_history.md, 2026-12-19): "Look up its repo"
        after a Show HN post linking github.com/sergiotapia/magnetissimo
        used the older astral-sh/uv. One linked repo counts. Several count
        only if the answer names exactly one of them (the Magnetissimo
        result also linked asciimoo/hister); otherwise the newest reference
        is ambiguous and None is returned, so an older repo can't win and
        "its repo" gets asked which.
    """
    for entry in reversed(entries):
        role = entry.get("role")
        if role == "user":
            found = _extract_github_owner_repo(str(entry.get("content") or ""))
            if found is not None:
                return f"{found[0]}/{found[1]}"
        elif role == "agent":
            confirmed = (entry.get("metadata") or {}).get("github_repo")
            if isinstance(confirmed, str) and "/" in confirmed:
                return confirmed
            linked = _turn_linked_repos(entry)
            if len(linked) == 1:
                return linked[0]
            if linked:
                content = str(entry.get("content") or "")
                named = [repo for repo in linked if _answer_names_repo(content, repo)]
                return named[0] if len(named) == 1 else None
    return None


def _github_subject_words(instruction: str) -> list[str]:
    """What's left of the instruction once the GitHub framing, versions and
    every _GITHUB_NON_SUBJECT_WORDS word are gone: the project it names, if
    any. [] means it names none ("read me the release notes")."""
    text = _strip_github_framing(instruction).lower()
    text = _GITHUB_VERSION_RE.sub(" ", text)
    # A file the request names isn't a project (Phase D of PLAN_followups_
    # and_history.md): "show me the file setup.py" names none.
    read_path = _derive_github_read_path(instruction, None)
    if read_path:
        text = text.replace(read_path.lower(), " ")
    text = re.sub(r"\bread[\s-]?me(?:\.\w+)?\b", " ", text)
    return [
        token.strip("'.-")
        for token in _GITHUB_SUBJECT_TOKEN_RE.findall(text)
        if token.strip("'.-") and token.strip("'.-") not in _GITHUB_NON_SUBJECT_WORDS
    ]


def _github_uses_remembered_repo(instruction: str, remembered: str, tool: str) -> bool:
    """
    Whether a GitHub request with no repo of its own means the remembered
    one (owner/repo from earlier in the conversation). Rules, in order:

      1. It refers to the user's own repo ("my public-beta repo"). For
         github_release always; for github_search only when nothing else
         is named ("search my repo", not "a PDF parser for my project").
      2. It names nothing and points back: "it", "this", "that", "the repo".
      3. It names nothing at all ("read me the release notes") —
         github_release always; github_search when it asks to read
         ("Summarize the README", Phase D of PLAN_followups_and_history.md).
         A search with no topic and nothing to read isn't a request.
      4. It names the remembered repo: its name, owner, or "owner-repo"
         ("release notes for Localist" when it's mikelowcode/localist).
    """
    owner, _, repo = remembered.partition("/")
    subject = _github_subject_words(instruction)
    own = bool(_GITHUB_OWN_REPO_MENTION_RE.search(instruction))
    if own and (tool == "github_release" or not subject):
        return True
    if not subject:
        words = set(_GITHUB_SUBJECT_TOKEN_RE.findall(instruction.lower()))
        if words & _GITHUB_DEICTIC_WORDS or _GITHUB_DEICTIC_REPO_RE.search(instruction):
            return True
        return tool == "github_release" or bool(_GITHUB_READ_WORDING_RE.search(instruction))
    joined = {"-".join(subject), "".join(subject), " ".join(subject)}
    return bool(joined & {owner.lower(), repo.lower(), f"{owner}-{repo}".lower()})


def _github_points_back(instruction: str) -> bool:
    """Whether a request names no project and only points back at one ("How
    many stars does the repo have?", "what's in it?"). Not the user's own
    repo: _GITHUB_OWN_REPO_MENTION_RE has its own handling."""
    if _github_subject_words(instruction) or _GITHUB_OWN_REPO_MENTION_RE.search(instruction):
        return False
    words = set(_GITHUB_SUBJECT_TOKEN_RE.findall(instruction.lower()))
    return bool(
        words & _GITHUB_DEICTIC_WORDS
        or _GITHUB_DEICTIC_REPO_RE.search(instruction)
        or _GITHUB_READ_WORDING_RE.search(instruction)   # "Summarize the README" (Phase D)
    )


# Phase K of PLAN_tool_fetch_targeting.md (2026-12-19): repo wording with no
# GitHub keyword. "Search for star count of allenai/molmoweb" went to
# web_search; "How many stars does it have?" (after reading a repo) had no
# GitHub signal at all. Planner P3-github uses these two with a typed
# owner/repo or a repo remembered in this conversation.
GITHUB_REPO_FACT_RE = re.compile(
    r"\b(?:stars?|stargazers?|star\s+count|forks?|fork\s+count|watchers?|contributors?|"
    r"licen[sc]e[ds]?|open\s+issues|issues|pull\s+requests?|commits?|"
    r"(?:written|coded)\s+in|languages?|topics?)\b",
    re.IGNORECASE,
)
_GITHUB_REPO_STATS_RE = re.compile(
    r"\b(?:stars?|stargazers?|star\s+count|forks?|fork\s+count|watchers?|contributors?|"
    r"licen[sc]e[ds]?|open\s+issues)\b",
    re.IGNORECASE,
)


def github_typed_repo_fact(instruction: str) -> bool:
    """A typed owner/repo plus repo wording ("star count of allenai/molmoweb",
    "What's the license of pallets/flask?"). A bare owner/repo isn't enough."""
    return (
        _extract_github_owner_repo(instruction) is not None
        and GITHUB_REPO_FACT_RE.search(instruction) is not None
    )


def github_stats_points_back(instruction: str) -> bool:
    """A repo-stats question that names no project and points back ("How
    many stars does it have?", "what license does the repo use?"). It means
    a GitHub repo only if the conversation has one; the caller checks."""
    return (
        _GITHUB_REPO_STATS_RE.search(instruction) is not None
        and _github_points_back(instruction)
    )


def _github_no_repo_to_point_at_text(instruction: str) -> str:
    """[TOOL FAILED] text for a request that points back at a repo when this
    conversation hasn't named one (Phase J, 2026-12-19). Searching GitHub
    for "repo" would list unrelated repos."""
    return (
        f"ERROR: github_search — nothing was searched: {instruction.strip()[:80]!r} refers to "
        f"\"the repo\", \"it\" or a repo's README or files, but no repo was named earlier in "
        f"this conversation. "
        f"Ask the user which repo (owner/repo) they mean. Don't suggest repos from memory or "
        f"earlier answers as guesses."
    )


def _github_nothing_to_search_text(instruction: str) -> str:
    """[TOOL FAILED] text for a GitHub request that names nothing to search
    for ("search github"; Phase D of PLAN_followups_and_history.md)."""
    return (
        f"ERROR: github_search — nothing was searched: {instruction.strip()[:80]!r} doesn't say "
        f"what to look for on GitHub. Ask the user which repo (owner/repo) or topic they mean. "
        f"Don't suggest repos from memory or earlier answers as guesses."
    )


def _github_remembered_hint(remembered: str) -> str:
    """Appended to a search miss when this conversation named a repo the
    request didn't use (Phase J): the one repo worth offering."""
    return (
        f" If they meant {remembered} (named earlier in this conversation), offer that "
        f"repo; don't suggest any other."
    )


def _github_name_matches(query: str, repo: str) -> bool:
    """Whether a search query is exactly a repo's name, ignoring case and
    treating spaces as hyphens ("open webui" matches open-webui)."""
    normalized = re.sub(r"\s+", "-", query.strip().lower())
    return bool(normalized) and normalized == repo.lower()


_NOTE_REMEMBERED = "the repo named earlier in this conversation"
_NOTE_OWNED      = "the user's own repo (the only one of theirs they watch or pin on GitHub)"
_NOTE_KNOWN      = "a repo the user watches or pins on GitHub"
_NOTE_EARLIER    = "the repo an earlier result in this conversation linked to"


def _repo_note(full_name: str, why: str) -> str:
    """First line of a result whose repo didn't come from the message
    itself, so the reply can say where it came from and the user can
    correct it."""
    return f"(Using {full_name}, {why}.)\n"


# Watched and pinned repos as a name book (PLAN_remember_stated_repo.md,
# Phase 3). controller_agent passes context["github_known_repos"] (the
# Watch feed cache plus Settings → Pinned repos, "owner/repo" strings) and,
# only for a "my repo" request with nothing remembered,
# context["github_login"] (the token's GitHub username).

def _github_known_repos(context: dict[str, Any]) -> list[str]:
    known = context.get("github_known_repos") or []
    return [r for r in known if isinstance(r, str) and r.count("/") == 1]


def _github_known_repo_for_name(query: str, known: list[str]) -> str | None:
    """The one known repo whose name is exactly `query` (see
    _github_name_matches), or None when there's none or more than one."""
    matches = [r for r in known if _github_name_matches(query, r.partition("/")[2])]
    return matches[0] if len(matches) == 1 else None


def _github_owned_known_repos(known: list[str], login: Any) -> list[str]:
    """Known repos owned by the user's GitHub login ([] with no login)."""
    if not isinstance(login, str) or not login:
        return []
    return [r for r in known if r.partition("/")[0].lower() == login.lower()]


def _own_repo_unknown_text(query: str, owned: list[str]) -> str:
    """Failure text for a "my repo" request that can't be pinned to one repo."""
    if owned:
        return (
            f"ERROR: github_release — the request refers to the user's own repo ({query!r}), "
            f"and they watch or pin several of their own: {', '.join(owned)}. Nothing was "
            f"searched. Ask which one they mean."
        )
    return (
        f"ERROR: github_release — the request refers to the user's own repo ({query!r}), and "
        f"which repo that is isn't known, so nothing was searched. Ask the user for the exact "
        f"owner/repo name."
    )


def _github_search_miss_text(query: str, kind: str) -> str:
    """The [TOOL FAILED] text for a GitHub search with zero hits."""
    noun = "repositories" if kind == "repositories" else "code results"
    return (
        f"{_GITHUB_SEARCH_MISS_PREFIX} {noun} for {query!r}. Tell the user what was "
        f"searched; if they meant a specific repo, ask for its exact owner/repo name. "
        f"Don't guess why the search missed, and don't suggest repos from memory or "
        f"earlier answers as guesses."
    )


# github_read from chat (PLAN_tool_fetch_targeting.md, Phase D). A file the
# user names: a token with a "/" (other than the repo itself) or a known
# source/doc extension. "js"/"io"-style project names ("Node.js",
# "socket.io") are only taken with a folder ("src/index.js").
_GITHUB_READ_FILE_EXTENSIONS: frozenset[str] = frozenset({
    "md", "rst", "txt", "py", "ts", "tsx", "jsx", "json", "toml", "yaml", "yml",
    "cfg", "ini", "rs", "go", "java", "kt", "swift", "c", "h", "cpp", "hpp", "rb",
    "php", "sh", "html", "css", "svelte", "vue", "lock", "xml", "gradle", "mod",
    "sum", "env", "sql", "ipynb", "cs", "m", "mm", "zig", "lua", "ex", "exs",
})
_GITHUB_READ_PATH_TOKEN_RE = re.compile(r"^\.?[\w.-]+(?:/[\w.-]+)*/?$")
_GITHUB_README_TOKEN_RE = re.compile(r"^read[-_]?me(?:\.\w+)?$", re.IGNORECASE)
_GITHUB_READ_UNRESOLVED_PREFIX = "ERROR: github_read — nothing was read"


def _derive_github_read_path(instruction: str, repo_token: str | None) -> str | None:
    """
    The file or folder a chat request names inside a repo, or None for
    the README. A README token ("README", "README.md", "readme") is the
    README itself, so None. URLs, the repo's own owner/repo token and
    version numbers are skipped.

      "show me the file setup.py in o/r"   -> "setup.py"
      "what's in src/localist/ of o/r"     -> "src/localist/"
      "summarize the o/r README.md"        -> None
      "what does Node.js do"               -> None
    """
    for raw in instruction.split():
        token = raw.strip(_GITHUB_TOKEN_STRIP).rstrip(".")
        if not token or "://" in token or token.lower().startswith(("www.", "github.com")):
            continue
        if repo_token and token.strip(_GITHUB_TOKEN_STRIP + ".") == repo_token.strip(_GITHUB_TOKEN_STRIP + "."):
            continue
        if _GITHUB_README_TOKEN_RE.match(token) or not _GITHUB_READ_PATH_TOKEN_RE.match(token):
            continue
        if not re.search(r"[A-Za-z]", token):
            continue
        if "/" in token:
            # A two-segment token is the repo itself unless it ends in a
            # file extension ("docs/setup.md").
            if _extract_github_owner_repo(token) is not None:
                continue
            return token.lstrip("/")
        stem, dot, ext = token.rpartition(".")
        if dot and stem and ext.lower() in _GITHUB_READ_FILE_EXTENSIONS:
            return token
    return None


def _derive_github_query(instruction: str) -> str:
    """
    A GitHub search query from a chat instruction: _strip_github_framing,
    then leading filler ("what's the", "find me", …), a leading article,
    and a trailing "repo"/"project" are removed. GitHub qualifiers
    ("language:python", "stars:>100") pass through untouched. "" when
    cleanup leaves nothing ("Summarize the README."): searching the whole
    sentence found five "README summarizer" repos (Phase D of
    PLAN_followups_and_history.md), so the caller asks which repo instead.

      "Search Github for Localist."                    -> "Localist"
      "look up the FastAPI github repo"                -> "FastAPI"
      "Is there a markdown linter on GitHub?"          -> "markdown linter"
      "search github for github actions examples"      -> "github actions examples"
      "How many stars does fastapi have?"              -> "fastapi"
    """
    text = _strip_github_framing(instruction)
    for pattern in _GITHUB_READ_FRAMING_RES:
        text = pattern.sub(" ", text)
    # Shared request cleanup (Phase A of PLAN_tool_fetch_targeting.md):
    # "I want you to find the skillworld repo" searched "I want you to find
    # the skillworld". Read framing runs again after it, since a preamble
    # can hide a "summarize" ("please summarize the ollama repo").
    text = strip_request_framing(text)
    for pattern in _GITHUB_READ_FRAMING_RES:
        text = pattern.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    stats = _GITHUB_STATS_LEADING_RE.match(text)
    if stats:
        text = _GITHUB_STATS_TRAILING_RE.sub("", text[stats.end():])
    for filler in _GITHUB_QUERY_FILLER_PREFIXES:
        if text.lower().startswith(filler):
            text = text[len(filler):]
            break
    text = re.sub(r"^\s*(?:the|a|an)\b\s*", "", text, flags=re.IGNORECASE)
    text = _GITHUB_TRAILING_REPO_NOUN_RE.sub("", text)
    text = _GITHUB_TRAILING_JUNK_RE.sub("", text).strip()
    return text[:120]

# Maximum number of web_search queries per dispatch call — same cap as
# legacy ToolDispatcher._run_web_search.
_MAX_WEB_QUERIES: int = 3

# Bounded research loop — hard cap on search+evaluate+reformulate cycles.
# Same rationale as _MAX_WEB_QUERIES: an unbounded loop against a live
# search provider is a cost and latency risk, not just a correctness one.
_MAX_RESEARCH_ITERATIONS: int = 3

# Cap on one enrichment fetch_url's contribution to Slot 5's shared token
# budget (see _enrich_top_result) — a full article's cleaned_text could
# otherwise dominate the whole [TOOL RESULTS] block on its own.
_ENRICH_EXCERPT_CHARS: int = 3000

# 2026-07-25: live testing showed a top search result whose top URL was
# bot-blocked (HTTP 403 from a news portal's anti-scraping defense) meant
# zero enrichment for that turn, even though the same result had other,
# perfectly fetchable URLs a few lines below. _enrich_top_result now tries
# up to this many candidate URLs (in result order) before giving up.
_ENRICH_MAX_ATTEMPTS: int = 3

# 2026-11-14 (§14.20): fetch_url error codes worth one immediate retry of
# the same URL — failures that can clear on their own. Everything else
# (http_client_error 4xx bot blocks, extraction_failed paywalls,
# javascript_required app shells) fails identically a second time, so a
# retry would only add latency. Codes are mcp_server/url_fetch.py's
# FetchUrlError taxonomy, read off the "ERROR: <code> — ..." prefix.
_TRANSIENT_FETCH_ERROR_CODES: frozenset[str] = frozenset(
    {"timeout", "connection_error", "http_server_error"}
)
_FETCH_ERROR_CODE_RE = re.compile(r"^ERROR:\s*([a-z_]+)")

# §14.20: the key each SEARCH_PROVIDER value (mcp_server/web_search.py,
# default "langsearch") needs. With no key saved for the active provider,
# Ollama Cloud web_fetch takes url_fetch's fallback slot; with one, a web
# search does and Ollama is never called (_run_url_fetch).
_SEARCH_PROVIDER_KEY_ENV: dict[str, str] = {
    "langsearch": "LANGSEARCH_API_KEY",
    "brave":      "BRAVE_API_KEY",
}

# Leads every url_fetch:search_fallback result (§14.20) so the model never
# presents a search hit or another site's copy as the requested page.
_SEARCH_FALLBACK_NOTE: str = (
    "NOTE: The requested page ({url}) could not be read ({error}). "
    "The text below is NOT that page."
)

# 2026-10-21 (§14.17): Ollama Cloud web_fetch can "succeed" on a page the
# fetcher already rejected by returning the unrendered shell itself — live,
# an MSN article came back as 1 word ("MSN"). The fallback only runs after
# the fetcher failed, so a result this thin is treated as a failure too.
# Same bar as mcp_server/url_fetch.py's _JS_SHELL_TINY_WORD_COUNT.
_MIN_FALLBACK_FETCH_WORDS: int = 40

# Chart argument extraction — matches diag_shadow_chart_toolcall_v4_full.py's
# measured pipeline exactly. _CHART_RETRY_TEMPERATURE is a second,
# independent inference sample on a MALFORMED_ENVELOPE first pass, not a
# repeat of the deterministic temperature=0.0 attempt.
_CHART_MAX_TOKENS:        int   = 400
_CHART_RETRY_TEMPERATURE: float = 0.3

# 2026-07-17: live testing showed a gate-check call inside
# _evaluate_pricing_gate (max_tokens=10) stall for the full 60s
# LOCALIST_STREAM_TIMEOUT before timing out — confirmed via logs that the
# Ollama daemon itself stayed responsive throughout (health-check polling
# to /api/tags kept succeeding every 15s during the stall), so this was a
# cloud-model-side stall, not a local hang. The 60s default is sized for
# the full 1024-token main-dispatch answer; a max_tokens=10/40 classifier
# call sharing that same budget means a stuck one burns a full minute
# before the loop can recover, when it should fail fast and let the loop
# reformulate instead. Applied only to _evaluate_pricing_gate and
# _reformulate_query — every other infer()/infer_stream() call site in the
# codebase keeps the default timeout unchanged.
_RESEARCH_CLASSIFIER_TIMEOUT: float = 15.0

_RESEARCH_GATE_SYSTEM_PROMPT: str = (
    "You are a fact-extraction classifier, not a conversational assistant. "
    "You will be given the ORIGINAL QUESTION the user asked, and a block of "
    "search-result or page TEXT. Decide whether the TEXT contains concrete, "
    "specific information that directly answers the ORIGINAL QUESTION — not "
    "just any pricing-shaped or spec-shaped content in general. A page that "
    "mentions a price or number for a DIFFERENT product, a different "
    "tier/trim than the one asked about, or that only says pricing exists "
    "without stating the number, does NOT count. If the question asks about "
    "a specific tier, trim, plan, or variant, the text must address THAT "
    "specific one, not a different one. Respond with exactly one word: yes "
    "or no."
)

_RESEARCH_REFORMULATE_SYSTEM_PROMPT: str = (
    "You are a search-query rewriter, not a conversational assistant. "
    "The previous web search did not surface concrete pricing information. "
    "Given the original request and the queries already tried, write ONE "
    "new, more specific search query likely to surface a pricing page "
    "with actual numbers (e.g. add \"pricing\", \"plans\", \"per month\", "
    "or the vendor's likely domain). Respond with the query text only, "
    "nothing else."
)

# §14.21 Phase 5 / §18: the two prompts above are price/spec-shaped (the
# gate even asks for "a specific number"), so a "/research <topic>" that
# isn't about price or specs could never pass and always exhausted the loop
# with "without finding concrete pricing information". A deterministic
# check (_research_kind) now keeps those prompts — unchanged, as tuned in
# the §18.9 QA pass — for price/spec requests only, and gives every other
# request the factual pair below.
_RESEARCH_PRICING_RE = re.compile(
    r"\b(?:prices?|priced|pricing|costs?|costing|how much|cheap(?:er|est)?|"
    r"expensive|fees?|charges?|subscriptions?|per month|monthly|msrp|tiers?|"
    r"specs?|specifications?|benchmarks?|going rate)\b|\$\s?\d",
    re.IGNORECASE,
)

_RESEARCH_FACT_GATE_SYSTEM_PROMPT: str = (
    "You are a fact-extraction classifier, not a conversational assistant. "
    "You will be given the ORIGINAL QUESTION the user asked, and a block of "
    "search-result or page TEXT. Decide whether the TEXT contains concrete, "
    "specific information that directly answers the ORIGINAL QUESTION. Text "
    "about a different person, thing, or event with a similar name, or that "
    "only mentions the topic without answering what was asked, does NOT "
    "count. Respond with exactly one word: yes or no."
)

_RESEARCH_FACT_REFORMULATE_SYSTEM_PROMPT: str = (
    "You are a search-query rewriter, not a conversational assistant. "
    "The previous web search did not surface a direct answer. Given the "
    "original request, the queries already tried, and any background "
    "provided, write ONE new, more specific search query likely to surface "
    "a page that answers it (use the subject's precise name and the key "
    "terms of the question). Respond with the query text only, nothing else."
)

# Up to this many of a confidently-matched Wikipedia article's cited links
# are read when a round's own search/page doesn't answer (§14.21 Phase 5).
_RESEARCH_MAX_CITATIONS: int = 2

# A leading slash command is the user's routing choice, not search text.
_LEADING_SLASH_COMMAND_RE = re.compile(r"^\s*/(?:research|wikipedia|chart)\b\s*", re.IGNORECASE)

# Filler prefixes stripped when deriving a single query from the
# instruction — ported verbatim from ToolDispatcher._run_web_search.
_WEB_SEARCH_FILLER_PREFIXES: tuple[str, ...] = (
    "what are the ", "what is the ", "what is ", "find the ",
    "do a web search for ", "search for ", "look up ", "tell me about ",
)

# After a filler prefix, "more details on" / "more information about"
# says how much to find, not what (2026-12-20: "Search for more details on
# the cyber security company Tracebit" searched "more details on the cyber
# security company Tracebit."). Stripped with a leading article.
_WEB_SEARCH_DETAIL_LEAD_RE = re.compile(
    r"^(?:(?:some|any)\s+)?more\s+(?:details?|information|info|facts|background|news)"
    r"\s+(?:on|about|regarding|for)\s+(?:(?:the|a|an)\s+)?",
    re.IGNORECASE,
)


def _web_search_query_from(instruction: str) -> str:
    """One web_search query from the instruction: a filler prefix, then a
    "more details on" lead, then trailing sentence punctuation removed."""
    derived = instruction.strip()
    for filler in _WEB_SEARCH_FILLER_PREFIXES:
        if derived.lower().startswith(filler):
            derived = derived[len(filler):]
            break
    stripped = _WEB_SEARCH_DETAIL_LEAD_RE.sub("", derived).strip()
    if stripped:
        derived = stripped.rstrip(" .!")
    return derived[:120]

# wikipedia_search query derivation (§14.21) — strip the "Wikipedia"
# framing so the search is for the topic alone: "what does wikipedia say
# about the transistor" -> "the transistor". Applied in order; the last
# pattern removes any leftover bare mention.
_WIKIPEDIA_SLASH_RE = re.compile(r"^\s*/wikipedia\b", re.IGNORECASE)
_WIKIPEDIA_FRAMING_RES: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\bwhat (?:does|did|do) wikipedia(?:'s)? (?:say|says|have to say|know|have|has|got)"
        r"(?: about| on| regarding| for)?\b", re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:search|check|look (?:up|in)|ask|use) (?:on )?wikipedia"
        r"(?: for| about| on)?\b", re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:the )?wikipedia(?:'s)? (?:page|article|entry|summary|definition)"
        r"(?: for| on| about| of)?\b", re.IGNORECASE,
    ),
    re.compile(r"\b(?:according to|on|from|in|via|using|per) wikipedia\b", re.IGNORECASE),
    re.compile(r"\bwikipedia(?:'s)?\b", re.IGNORECASE),
)
_WIKIPEDIA_LEADING_FILLER_RE = re.compile(
    r"^(?:please |can you |could you |pull up |show me |give me |get me |get |find |"
    r"look up |tell me about |tell me |what is |what are |what's |who is |who was |"
    r"who are |summari[sz]e |explain )+",
    re.IGNORECASE,
)

# news_search query derivation (PLAN_tool_fetch_targeting.md, Phase A,
# 2026-12-18). news_search used _derive_initial_query, which only strips a
# few "what is the" prefixes, so NewsAPI (every word must match) got "What
# top stories is TechCrunch running right now?" and "I want you to get live
# top headlines in the US right now." word for word: the first matched
# nothing, the second matched unrelated stories. These remove the news
# framing; strip_request_framing removes the request around it.
_NEWS_NOUN = r"(?:news|headlines?|stories|story|articles?|reports?|coverage|updates?)"
_NEWS_FRAMING_RES: tuple[re.Pattern[str], ...] = (
    # "what (top) stories is TechCrunch running" -> "TechCrunch"
    re.compile(
        rf"^\s*what(?:'s|\s+is|\s+are)?\s+(?:the\s+)?(?:top|latest|main|big(?:gest)?|breaking\s+)?\s*"
        rf"{_NEWS_NOUN}\s+(?:is|are|does|do|has|have)\s+(.+?)\s+"
        r"(?:running|reporting|covering|saying|publishing|posting|got|have|has|leading with|featuring)\b.*$",
        re.IGNORECASE,
    ),
    # "daily news brief on X" -> "X" (the phrase alone is news_targets' brief)
    re.compile(r"\b(?:my\s+|the\s+)?daily\s+news\s+brief(?:\s+(?:about|on|for|regarding))?\b", re.IGNORECASE),
    # "what's happening with/in X", "what's going on with X"
    re.compile(r"^\s*what(?:'s|\s+is)\s+(?:happening|going on|new)\s+(?:with|in|at|on)\s+", re.IGNORECASE),
    # "(the) (latest|top|breaking|live) (news|headlines…) (about|on|from|for|regarding)"
    re.compile(
        rf"\b(?:the\s+)?(?:(?:latest|top|breaking|recent|current|{TODAY_WORD}|live|major|big)\s+)*"
        rf"{_NEWS_NOUN}(?:\s+(?:about|on|from|for|regarding|concerning|involving|of))?\b",
        re.IGNORECASE,
    ),
    # "the latest on/about X", "any updates on X"
    re.compile(r"\b(?:the\s+)?latest\s+(?:on|about|from|regarding)\b", re.IGNORECASE),
)
# "What is CNBC reporting about Nvidia?" -> "Nvidia" for a known outlet
# (searched by its domain, news_targets), "Semafor Nvidia" for an unknown one.
# Phase I (2026-12-19): also "What does CNBC have on Nvidia?" and "Does
# Reuters have anything new about the Fed?", which derived "What does have on
# Nvidia" (the outlet name is removed later, the rest wasn't).
_NEWS_OUTLET_REPORTING_RE = re.compile(
    r"^\s*(?:what(?:'s|\s+is|\s+are|\s+does|\s+do|\s+has)?|does|do|has)\s+((?:the\s+)?\S+(?:\s+\S+)?)\s+"
    r"(?:reporting|saying|running|covering|publishing|posting|report|say|cover|"
    r"(?:have|has)\s+got|have|has|got)"
    r"(?:\s+(?:anything|something|much|any\s+news)(?:\s+new)?)?"
    r"(?:\s+(?:about|on|regarding|concerning))?\s+(.+?)[\s?.!]*$",
    re.IGNORECASE,
)
# Politeness and "I want you to" only, before the news patterns (which
# need their own leading "what's …" intact).
_PREAMBLE_ONLY_RE = re.compile(
    r"^(?:(?:yes|ok|okay|so|now|please|(?:can|could|would) you(?: please)?|"
    r"i\s+(?:want|need|would like|'d like)(?:\s+you)?(?:\s+to)?)[,.!]?\s+)+",
    re.IGNORECASE,
)
# What the noun patterns leave in front: "in the US", "any AI …", "today's"
# (Phase H: "What are today's Live US top headlines?" searched "today's Live
# US"). Not "live": "Live Nation news" is about Live Nation.
_NEWS_LEADING_LEFTOVER_RE = re.compile(
    rf"^(?:(?:in|from|on|about|for|at|of|regarding|concerning|any|some|with|{TODAY_WORD})\s+)+(?:the\s+)?",
    re.IGNORECASE,
)

# hacker_news_search query derivation (§14.13) — Algolia's HN search only
# returns stories containing every query word, so a whole sentence ("Tell
# me more about this Hacker News story: ...", "what is hacker news saying
# about X") matched nothing — every "Tell me more" click from the Live Feed
# failed this way until 2026-12-03. Strip the Hacker News framing so the
# search is for the topic alone. Applied in order; the last pattern removes
# any leftover bare mention. The name alternation mirrors planner.py's
# _HACKER_NEWS_KEYWORDS.
_HN_NAME = r"(?:hacker\s*news|hn|y\s*combinator)"
_HACKER_NEWS_FRAMING_RES: tuple[re.Pattern[str], ...] = (
    re.compile(
        rf"\btell me (?:more )?about (?:this|that|the) {_HN_NAME} "
        r"(?:story|post|thread|article|discussion|link)\b\s*:?", re.IGNORECASE,
    ),
    re.compile(
        rf"\bwhat(?:'s|\s+is|\s+are|\s+does|\s+do|\s+did)?\s+(?:people\s+on\s+|folks\s+on\s+)?"
        rf"{_HN_NAME}(?:'s)?\s+(?:saying|say|said|says|think|thinking|thinks)"
        r"(?:\s+about|\s+on|\s+of|\s+regarding)?\b", re.IGNORECASE,
    ),
    re.compile(
        rf"\b(?:search|check|look (?:up|on|at|in)|browse|scan) (?:on )?{_HN_NAME}"
        r"(?: for| about| on)?\b", re.IGNORECASE,
    ),
    re.compile(
        rf"\b{_HN_NAME}(?:'s)? (?:stories|story|posts?|threads?|discussions?|articles?|"
        r"comments?|submissions?|links?)(?: about| on| for| regarding| of)?\b", re.IGNORECASE,
    ),
    re.compile(rf"\b(?:on|from|in|via|at|over at) {_HN_NAME}\b", re.IGNORECASE),
    re.compile(rf"\b(?:the )?{_HN_NAME}(?:'s)?\b", re.IGNORECASE),
)
# A Hacker News title in the request ("Summarize the comments on Tell HN:
# Opus 5.5 refuses…") is the query from its prefix on. 2026-12-20: the
# framing patterns removed the "HN" and kept the request wording, so it
# searched "Summarize the comments on Tell : Opus 5.5 refuses…".
_HN_TITLE_IN_REQUEST_RE = re.compile(r"\b(?:Show|Ask|Tell|Launch)\s+HN\s*:\s*\S.*", re.IGNORECASE)

# Each filler word ends in whitespace or at the end of the text, so a
# leftover "what's" or "today" alone strips to "" (the front page).
_HACKER_NEWS_LEADING_FILLER_RE = re.compile(
    r"^(?:(?:please|can you|could you|show me|give me|get me|find|look up|"
    r"tell me more about|tell me about|tell me|what's|what is|what are|summari[sz]e|"
    r"(?:the\s+)?(?:top\s+)?comments?(?=\s+(?:about|on|regarding|of|for)\b)|for|"
    r"is there|are there|any|anything|the latest|latest|new|top|"
    r"(?:posts?|stories|story|threads?|articles?|discussions?|links?|submissions?)"
    r"(?=\s+(?:about|on|regarding|of)\b)|"
    r"about|on|regarding|today|right now|now|currently|this week)(?:\s+|$))+",
    re.IGNORECASE,
)

def _earlier_note(ref: dict[str, str]) -> str:
    """First line of a result found through an earlier result (Phase C),
    so the reply can say which item it took and the user can correct it."""
    return f"(This is the item listed earlier in this conversation: {ref['title']!r}.)\n"


# Hacker News discussions (Phase E of PLAN_followups_and_history.md,
# 2026-12-19). "Find the Hacker News discussion about Anthropic's biology
# grants" found one story with 0 comments and the reply called its article
# link "the discussion"; the story people discussed (3 comments) was another
# submission of the same news that an every-word search for "grants" missed.
_HN_DISCUSSION_RE = re.compile(
    r"\b(?:discussions?|comments?|commenters?|thread|reactions?|"
    r"what\s+(?:is|are|'s|’s)\s+(?:hn|hacker\s+news|people|everyone|folks|commenters)\s+saying)\b",
    re.IGNORECASE,
)
_HN_COMMENT_COUNT_RE = re.compile(r"\b(\d+)\s+comments?\b")
_HN_DISCUSSION_HINT = (
    "(Each story's \"Discussion:\" link is its Hacker News comment thread; the bracketed link is "
    "the article it points to.)\n\n"
)
# At most this many narrower searches when no matching story has comments.
_HN_DISCUSSION_RETRIES: int = 2


def _hn_block_comments(block: str) -> int:
    """The comment count on one hacker_news_search result block (0 when
    absent)."""
    match = _HN_COMMENT_COUNT_RE.search(block)
    return int(match.group(1)) if match else 0


def _hn_block_title(block: str) -> str:
    header = block.lstrip().removeprefix("•").strip().split("\n", 1)[0]
    return header.split(" — ")[0].strip()


def _hn_discussion_queries(query: str) -> list[str]:
    """Narrower searches for a story with comments: the query with one
    subject word dropped, last word first, never a name (key term). Algolia
    needs every word, so "Anthropic's biology grants" misses the story
    titled "Anthropic Releases a Trove of Hypotheses in Biology…", which
    "Anthropic biology" finds. Dropping the name instead ("biology
    grants") would search outside the subject. Possessives are dropped:
    Algolia matched "Anthropic's biology" to a different set of stories
    (live, 2026-12-19)."""
    terms = [re.sub(r"['’]s$", "", t) for t in subject_terms(query)]
    if len(terms) < 2:
        return []
    keys = {re.sub(r"['’]s$", "", t).lower() for t in key_terms(query)}
    queries: list[str] = []
    for drop in reversed(range(len(terms))):
        if terms[drop].lower() in keys:
            continue
        queries.append(" ".join(t for i, t in enumerate(terms) if i != drop))
        if len(queries) >= _HN_DISCUSSION_RETRIES:
            break
    return queries


def _hn_discussion_match(block: str, query: str) -> int:
    """How many of the query's subject words a story's title mentions, when
    it is a close enough match to stand in for the asked-for story: every
    name and all but one word. 0 otherwise."""
    terms = subject_terms(query)
    title = _hn_block_title(block)
    if not all(mentions_subject(title, k) for k in key_terms(query)):
        return 0
    matched = sum(mentions_subject(title, t) for t in terms)
    return matched if matched >= max(len(terms) - 1, 1) else 0


def _hn_miss_text(query: str, *, off_topic: bool = False) -> str:
    """[TOOL FAILED] text for a Hacker News search with nothing on topic."""
    what = f" for {query!r}" if query else ""
    why = " (the search returned only stories about something else)" if off_topic else ""
    return (
        f"ERROR: no Hacker News story matched this search{what}{why}. Say that "
        "nothing was found on Hacker News; do not describe the story, "
        "its points or its comments, and do not say you will search."
    )


# An outlet's front page counts only with at least this many extracted
# words (Phase F; see _run_news_search).
_OUTLET_PAGE_MIN_WORDS: int = 80

# "the Skillworld post on HN" -> "Skillworld" once "on HN" is gone.
_HACKER_NEWS_TRAILING_NOUN_RE = re.compile(
    r"\s+(?:posts?|stories|story|threads?|articles?|discussions?|submissions?|links?)\s*$",
    re.IGNORECASE,
)

# wikipedia_read body cap in the prompt — the tool already caps at 6000;
# a little above web_search enrichment's _ENRICH_EXCERPT_CHARS since the
# user asked for Wikipedia specifically.
_WIKIPEDIA_READ_PROMPT_CHARS: int = 4000
_WIKIPEDIA_REFERENCES_SHOWN: int = 5

# Phase 4 (§14.21): a Wikipedia background summary alongside web_search
# results, only on a confident match (localist.wikipedia_match). Off by
# default — the 2026-11-15 replay (diagnostics/reports/
# wikipedia_enrich_replay_2026-11-15.md) found 2 wrong articles in 31
# attachments and 1 attachment in 9 real searches. Read at call time.
# LOCALIST_WIKIPEDIA_ENABLED=false turns this off too.
_WIKIPEDIA_ENRICH_ENV_VAR: str = "LOCALIST_WIKIPEDIA_ENRICH"
_WIKIPEDIA_SUMMARY_PROMPT_CHARS: int = 1200


def _wikipedia_globally_enabled() -> bool:
    """LOCALIST_WIKIPEDIA_ENABLED (default on) — the master switch."""
    return os.environ.get("LOCALIST_WIKIPEDIA_ENABLED", "true").strip().lower() not in (
        "false", "0", "no", "off",
    )


def _wikipedia_enrich_enabled() -> bool:
    if os.environ.get("LOCALIST_WIKIPEDIA_ENABLED", "true").strip().lower() in ("false", "0", "no", "off"):
        return False
    return os.environ.get(_WIKIPEDIA_ENRICH_ENV_VAR, "false").strip().lower() in ("true", "1", "yes", "on")

# github_release — bare version/tag extraction from an instruction, e.g.
# "fetch the oMLX 0.5.3 release notes" -> "0.5.3". Optional leading "v"
# (some repos tag "v0.5.3", others "0.5.3" — github.py's github_release()
# retries with the other form on a 404, so either is fine here) followed
# by a 2- or 3-segment dotted numeric version.
_GITHUB_VERSION_RE = re.compile(r"\bv?\d+\.\d+(?:\.\d+)?\b", re.IGNORECASE)

# github_release query derivation — two strategies, tried in order:
#
# 1. _GITHUB_RELEASE_SUBJECT_RE: a trailing "for/of/on/about X" object at
#    the very end of the instruction — the common "release notes FOR X"/
#    "changelog OF X"/"latest release ON X" phrasing, where the project
#    name comes *after* the release marker. Tried first since it's an
#    unambiguous, deliberately-named subject when present.
# 2. _GITHUB_RELEASE_MARKER_RE (fallback, see _derive_github_release_query):
#    truncate at the first release-marker/version match, assuming the
#    project name *precedes* it instead — "fetch the oMLX 0.5.3 release
#    notes ..." truncates before "0.5.3", leaving "oMLX" once filler is
#    stripped.
#
# Between the two, most natural phrasings of "get me the release notes
# for/of X" or "X's release notes" are covered. Neither is a general
# parser — a phrasing this doesn't handle (e.g. the project name and a
# version both trailing a marker in the same clause, "release notes for X
# 0.5.3") derives an imperfect query. Accepted as a known limitation, same
# posture as this file's other simple, heuristic derivation helpers
# (_derive_file_op_path, etc.).
_GITHUB_RELEASE_SUBJECT_RE = re.compile(
    r"\b(?:for|of|on|about|in)\s+([A-Za-z][\w.\-]*(?:\s+[A-Za-z][\w.\-]*){0,2})\s*[?.!]?\s*$",
    re.IGNORECASE,
)

_GITHUB_RELEASE_MARKER_RE = re.compile(
    r"\b(release notes|changelog|latest release|new release|release)\b",
    re.IGNORECASE,
)

# github_release query derivation — filler prefixes stripped from the
# candidate left after truncating at the first _GITHUB_RELEASE_MARKER_RE/
# _GITHUB_VERSION_RE match. Kept separate from _WEB_SEARCH_FILLER_PREFIXES
# (which web_search/news_search/research also use) rather than extending
# that shared list, since "fetch"/"get" phrasing is specific to how people
# ask for a release and has no reason to affect unrelated tools' query
# derivation.
_GITHUB_RELEASE_FILLER_PREFIXES: tuple[str, ...] = (
    "fetch the ", "fetch ", "get the ", "get ", "find the ", "look up ",
    "what are the ", "what is ", "show me ", "summarize the ", "summarize ",
    "check the ", "check ",
)

# file_op action derivation — keyword groups checked in this priority order
# (append > write > read: append/write are less ambiguous signals than a
# bare "read"). Checked against the lowercased instruction; only used when
# context["file_op_action"] is absent.
_FILE_OP_APPEND_KEYWORDS: tuple[str, ...] = ("append", "add to the file", "add this to")
_FILE_OP_WRITE_KEYWORDS:  tuple[str, ...] = ("write", "create", "save", "make a file")
_FILE_OP_READ_KEYWORDS:   tuple[str, ...] = ("read", "open", "show me the file", "what's in the file")

# file_op path derivation — patterns tried in order, first match wins; falls
# back to a bare filename token anywhere in the instruction. Only used when
# context["file_op_path"] is absent.
_FILE_OP_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"name it (?:.*?\s)?([\w\-]+\.\w+)", re.IGNORECASE),
    re.compile(r"call it (?:.*?\s)?([\w\-]+\.\w+)", re.IGNORECASE),
    re.compile(r"save (?:it |this )?as (?:.*?\s)?([\w\-]+\.\w+)", re.IGNORECASE),
)
_FILE_OP_PATH_FALLBACK_RE = re.compile(r"\b[\w\-]+\.\w+\b")

# file_op content derivation — patterns tried in order, first match wins.
# Only used when context["file_op_content"] is absent.
_FILE_OP_CONTENT_CODEBLOCK_RE = re.compile(r"```(.*?)```", re.DOTALL)
_FILE_OP_CONTENT_QUOTED_RE    = re.compile(r'"([^"]*)"|\'([^\']*)\'')
_FILE_OP_CONTENT_PHRASE_RE    = re.compile(
    r"(?:with the content|containing|that says)\s+(.*)$", re.IGNORECASE
)


def _derive_file_op_action(instruction: str) -> str:
    lowered = instruction.lower()
    if any(kw in lowered for kw in _FILE_OP_APPEND_KEYWORDS):
        return "append"
    if any(kw in lowered for kw in _FILE_OP_WRITE_KEYWORDS):
        return "write"
    if any(kw in lowered for kw in _FILE_OP_READ_KEYWORDS):
        return "read"
    return "read"


def _derive_file_op_path(instruction: str) -> str:
    for pattern in _FILE_OP_PATH_PATTERNS:
        match = pattern.search(instruction)
        if match:
            return match.group(1).strip()
    match = _FILE_OP_PATH_FALLBACK_RE.search(instruction)
    return match.group(0) if match else ""


def _derive_file_op_content(instruction: str) -> str:
    match = _FILE_OP_CONTENT_CODEBLOCK_RE.search(instruction)
    if match:
        return match.group(1).strip()
    match = _FILE_OP_CONTENT_QUOTED_RE.search(instruction)
    if match:
        return match.group(1) if match.group(1) is not None else match.group(2)
    match = _FILE_OP_CONTENT_PHRASE_RE.search(instruction)
    if match:
        return match.group(1).strip()
    return ""

# FastMCP wraps every raised tool exception as "Error executing tool <name>: <msg>"
# (mcp/server/fastmcp/tools/base.py). Our tool implementations always raise
# ValueError("ERROR: ..."), so stripping this wrapper recovers the exact
# "ERROR: ..." shape ToolDispatcher used to produce — which is what
# controller_agent.py's startswith("ERROR:") slot-6 filter matches on.
_FASTMCP_ERROR_WRAPPER_RE = re.compile(r"^Error executing tool \S+: ")


def _normalize_mcp_error_text(text: str) -> str:
    stripped = _FASTMCP_ERROR_WRAPPER_RE.sub("", text, count=1)
    return stripped if stripped.startswith("ERROR:") else text


# Literal prefix every "session is None" / "_call_mcp_tool raised" branch in
# this file uses for its result text (ad hoc f-string at each of ~15 call
# sites, not currently a shared constant elsewhere — introduced for
# _execute_web_search_query's use, see its docstring, and reused by
# _run_url_fetch's Ollama fallback for the identical reason: distinguishes
# "localist-mcp itself is unreachable" from "the tool call reached
# localist-mcp and failed there", since only the latter should trigger a
# fallback).
_MCP_UNREACHABLE_PREFIX = "ERROR: localist-mcp unreachable"


def _is_transient_fetch_error(result_text: str) -> bool:
    """
    True when a failed url_fetch ToolResult's text carries a fetch_url
    error code worth retrying (_TRANSIENT_FETCH_ERROR_CODES). localist-mcp
    being unreachable is never transient here — its prefix has no
    FetchUrlError code, and retrying a dead session can't help.
    """
    match = _FETCH_ERROR_CODE_RE.match(result_text)
    return bool(match) and match.group(1) in _TRANSIENT_FETCH_ERROR_CODES


def _search_key_available() -> bool:
    """
    True when the active SEARCH_PROVIDER has its API key set (§14.20).
    Read fresh on every call: PUT /settings/api-keys updates this process's
    os.environ, so a key saved (or cleared) in Settings applies to the
    next request without a restart. An unknown SEARCH_PROVIDER counts as
    no key — mcp_server/web_search.py rejects it anyway.
    """
    key_env = _active_search_key_env()
    return bool(key_env and os.environ.get(key_env, "").strip())


def web_search_available() -> bool:
    """
    True when a web search can actually run: the active SEARCH_PROVIDER's
    key is set, or OLLAMA_API_KEY is (the Ollama Cloud fallback, and the
    only source when WEB_SEARCH_PROVIDER=ollama). A fresh install has
    neither. Read fresh on every call, like _search_key_available().
    Used to leave web-search follow-up buttons out when they could only
    fail (2026-12-23, found by diagnostics/diag_fresh_install_smoke.py).
    """
    ollama_key = bool(os.environ.get("OLLAMA_API_KEY", "").strip())
    if os.environ.get("WEB_SEARCH_PROVIDER", "brave").lower() == "ollama":
        return ollama_key
    return _search_key_available() or ollama_key


def _active_search_key_env() -> str | None:
    """The env var holding the active SEARCH_PROVIDER's key, or None for an
    unknown provider."""
    provider = os.environ.get("SEARCH_PROVIDER", "langsearch").lower()
    return _SEARCH_PROVIDER_KEY_ENV.get(provider)


def _format_fetch_result_text(url: str, data: dict) -> str:
    """
    Render a fetch_url-shaped response dict ({"title", "url", "word_count",
    "cleaned_text", ...}) as the "Title/Source/Words/body" text every
    url_fetch ToolResult uses. Shared verbatim between
    _execute_fetcher_url_fetch (the in-process fetch_url tool) and
    _run_ollama_url_fetch (the Ollama Cloud fallback tier) — the latter's
    MCP-layer response is pre-normalized to this same dict shape (see
    mcp_server/ollama_web_fetch.py) specifically so this one function can
    format both tiers identically, with nothing downstream able to tell
    which tier answered.

    A "via" key (fetch_url's MSN resolution, §14.17) adds a "Via:" line so
    the model knows the text came by way of a republisher — absent on every
    other fetch, which keeps the default shape byte-identical.
    """
    via_line = f"Via: {data['via']}\n" if data.get("via") else ""
    return (
        f"Title: {data.get('title', '')}\n"
        f"Source: {data.get('url', url)}\n"
        f"{via_line}"
        f"Words: {data.get('word_count', 0)}\n\n"
        f"{data.get('cleaned_text', '')}"
    )


# list_files prompt text (2026-12-08). Slot 5 holds about 6,000 characters
# (prompt_builder._CEIL_TOOL * 4) and cuts mid-line past that, so the listing
# stops itself well short, at a line boundary, with an explicit "…and N more".
_LIST_FILES_MAX_ENTRIES = 80
_LIST_FILES_MAX_CHARS   = 4500
_LIST_FILES_NAME_CHARS  = 80
_LIST_FILES_TITLE_CHARS = 60
_LIST_FILES_NOUN = {"wiki": ("page", "pages")}


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _format_file_listing(data: dict[str, Any]) -> str:
    """
    list_files' JSON as Slot 5 text, e.g.

        wiki — 9 pages (folder: wiki):
        - afm-ecosystem.md — "AFM Ecosystem" — changed 2026-08-01
        raw — no files (folder: raw)

    Every folder asked for gets its header line, even past the cut-off, so
    the model always has each folder's true count.
    """
    lines: list[str] = []
    used_entries = 0
    used_chars = 0
    for folder in data.get("folders", []):
        kind  = str(folder.get("kind", "?"))
        where = str(folder.get("folder", kind))
        total = int(folder.get("total", 0))
        files = folder.get("files") or []
        one, many = _LIST_FILES_NOUN.get(kind, ("file", "files"))

        if not folder.get("exists", True):
            header = f"{kind} — the folder doesn't exist yet, so no {many} (folder: {where})"
        elif total == 0:
            header = f"{kind} — no {many} (folder: {where})"
        else:
            header = f"{kind} — {total} {one if total == 1 else many} (folder: {where}):"
        lines.append(header)
        used_chars += len(header) + 1

        shown = 0
        for f in files:
            name  = _clip(str(f.get("filename", "")), _LIST_FILES_NAME_CHARS)
            title = f.get("title")
            entry = f"- {name}"
            if title:
                entry += f' — "{_clip(str(title), _LIST_FILES_TITLE_CHARS)}"'
            if f.get("modified"):
                entry += f" — changed {f['modified']}"
            if (
                used_entries >= _LIST_FILES_MAX_ENTRIES
                or used_chars + len(entry) + 1 > _LIST_FILES_MAX_CHARS
            ):
                break
            lines.append(entry)
            used_entries += 1
            used_chars += len(entry) + 1
            shown += 1

        if 0 < total and shown < total:
            more = f"- …and {total - shown} more (see the Files sidebar)"
            lines.append(more)
            used_chars += len(more) + 1

    return "\n".join(lines)

class MCPToolDispatcher:
    """
    "file_op", "url_fetch", "web_search", "chart", and
    "github_search"/"github_read"/"github_release" are served by the
    localist-mcp MCP server; any other tool name is unrecognized (Planner
    never routes tools_to_call to anything else — see planner.py's
    P3/P3b/P3-github/P3-github-release) and produces an inline error
    ToolResult, same shape the legacy
    ToolDispatcher's "else" branch used to produce.

    "ocr_extract" is also served by localist-mcp but is never planner-routed
    at all — Planner's tools_to_call never names it. It exists solely for
    backend/main.py's POST /chat/files to call directly at upload time
    (dispatcher.dispatch(["ocr_extract"], "", {"ocr_file_path": ...,
    "ocr_mime_type": ...})), reusing this same dispatch() entry point since
    it already resolves real tool arguments from context when present (see
    _run_file_op below) rather than requiring a natural-language instruction
    to parse. See mcp_server/ocr.py and
    docs/architecture/22-local-ocr-service.md. "read_image" works the same
    way for image uploads (§22.16), with an optional
    context["image_describe_model"] and context["ollama_url"] or
    context["omlx_url"] (which engine serves that model).

    Parameters
    ----------
    runtime :
        RuntimeClient. Used by the research loop's pricing-gate evaluation
        and query reformulation (see _run_research_loop) and by chart
        argument extraction (see _run_chart) via a blocking runtime.infer()
        call — the same synchronous-call-from-async-context pattern
        planner.py's _classify_tool_fallback already uses, accepted here for
        the same reason (single-user, non-production app). Prior to the
        research loop's addition, this parameter was accepted but never
        stored — web_search's runtime.infer() hallucination fallback was
        removed in Phase 3 and nothing else here used it.
    project_root :
        Accepted for interface stability; not currently used by any tool
        path here. (file_op's actual sandbox root lives on the MCP server
        — see mcp_server/file_ops.py — and is configured independently via
        LOCALIST_MCP_PROJECT_ROOT.)
    mcp_server_url :
        Override the localist-mcp SSE endpoint. Defaults to
        LOCALIST_MCP_URL env var or http://localhost:8003/sse.
    """

    def __init__(
        self,
        runtime:        Any,
        project_root:   Path | str | None = None,
        mcp_server_url: str | None = None,
    ) -> None:
        self._runtime         = runtime
        self._mcp_server_url  = mcp_server_url or _MCP_SERVER_URL

    # -----------------------------------------------------------------------
    # Public API
    # -----------------------------------------------------------------------

    def dispatch(
        self,
        tools_to_call: list[str],
        instruction:   str,
        context:       dict[str, Any] | None = None,
    ) -> list[ToolResult]:
        """
        Execute the requested tools and return results. Never raises.

        "file_op", "url_fetch", and "web_search" are served over MCP; any
        other tool name is unrecognized and produces an error ToolResult.
        """
        # The caller's own dict, not a copy (even when empty): tools can
        # report back through it, e.g. github_confirmed_repo.
        ctx = context if context is not None else {}
        return asyncio.run(self._dispatch_async(tools_to_call, instruction, ctx))

    async def _dispatch_async(
        self,
        tools_to_call: list[str],
        instruction:   str,
        ctx:           dict[str, Any],
    ) -> list[ToolResult]:
        """
        Open one MCP ClientSession for this dispatch() call, reuse it for
        every tool invocation made during it, and close it cleanly on the
        way out — happy path or not. Scoped to a single dispatch() call;
        not persisted across separate HTTP requests (see module docstring).
        """
        session:       ClientSession | None = None
        connect_error: Exception | None     = None

        async with AsyncExitStack() as stack:
            try:
                session = await self._open_session(stack)
            except Exception as exc:
                logger.warning(
                    "MCPToolDispatcher: localist-mcp unreachable — %s", exc
                )
                session, connect_error = None, exc

            results: list[ToolResult] = []
            for tool_name in tools_to_call:
                if tool_name == "file_op":
                    results.append(
                        await self._run_file_op(session, connect_error, instruction, ctx)
                    )
                elif tool_name in ("ocr_extract", "read_image"):
                    results.append(
                        await self._run_ocr_extract(
                            session, connect_error, instruction, ctx, tool=tool_name,
                        )
                    )
                elif tool_name == "url_fetch":
                    results.append(
                        await self._run_url_fetch(session, connect_error, instruction, ctx)
                    )
                elif tool_name == "web_search":
                    results.extend(
                        await self._run_web_search(session, connect_error, instruction, ctx)
                    )
                elif tool_name == "news_search":
                    results.extend(
                        await self._run_news_search(session, connect_error, instruction, ctx)
                    )
                elif tool_name == "github_search":
                    results.append(
                        await self._run_github_search(session, connect_error, instruction, ctx)
                    )
                elif tool_name == "github_read":
                    results.append(
                        await self._run_github_read(session, connect_error, instruction, ctx)
                    )
                elif tool_name == "github_release":
                    results.extend(
                        await self._run_github_release(session, connect_error, instruction, ctx)
                    )
                elif tool_name == "hacker_news_search":
                    results.append(
                        await self._run_hacker_news_search(session, connect_error, instruction, ctx)
                    )
                elif tool_name == "wikipedia_search":
                    results.extend(
                        await self._run_wikipedia_search(session, connect_error, instruction, ctx)
                    )
                elif tool_name == "list_files":
                    results.append(
                        await self._run_list_files(session, connect_error, instruction, ctx)
                    )
                elif tool_name == "research":
                    results.extend(
                        await self._run_research_loop(session, connect_error, instruction, ctx)
                    )
                elif tool_name == "chart":
                    chart_result = await self._run_chart(session, connect_error, instruction, ctx)
                    # A failed chart extraction/dispatch degrades to a normal
                    # prose answer rather than surfacing an ERROR: result to
                    # the model — see _run_chart's docstring and
                    # claude/chart-mcp-tool-scoping.md's "Failure handling"
                    # section. Every other tool branch here appends an
                    # ERROR-shaped ToolResult on failure (visible to the
                    # model in Slot 5a); chart deliberately does not.
                    if chart_result is not None:
                        results.append(chart_result)
                    else:
                        logger.warning(
                            "MCPToolDispatcher: chart — extraction/dispatch "
                            "failed; no ToolResult appended (accepted "
                            "residual failure rate — see "
                            "claude/chart-mcp-tool-scoping.md)."
                        )
                else:
                    logger.warning(
                        "MCPToolDispatcher: unknown tool %r — skipping.", tool_name
                    )
                    results.append(ToolResult(
                        tool_name  = tool_name,
                        parameters = "",
                        result     = f"ERROR: unknown tool '{tool_name}'",
                        success    = False,
                    ))

            _succeeded = sum(1 for r in results if r.success)
            _failed    = len(results) - _succeeded
            logger.info(
                "MCPToolDispatcher: dispatch complete — tools=%s succeeded=%d failed=%d",
                tools_to_call, _succeeded, _failed,
            )
            return results

    async def _open_session(self, stack: AsyncExitStack) -> ClientSession:
        """
        Open the SSE transport + ClientSession for this dispatch() call,
        registering both on `stack` so AsyncExitStack tears them down
        together when the dispatch finishes. Split out from
        _dispatch_async as its own method purely as a test seam — tests
        patch this to hand back a fake session without touching the
        network, while still exercising real connect/teardown behavior in
        live verification.
        """
        read, write = await stack.enter_async_context(sse_client(self._mcp_server_url))
        session = await stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        return session

    # -----------------------------------------------------------------------
    # file_op — served by localist-mcp
    # -----------------------------------------------------------------------

    async def _run_file_op(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        instruction:   str,
        context:       dict[str, Any],
    ) -> ToolResult:
        action = (
            context["file_op_action"] if "file_op_action" in context
            else _derive_file_op_action(instruction)
        )
        rel_path = (
            context["file_op_path"] if "file_op_path" in context
            else _derive_file_op_path(instruction)
        )
        content = (
            context["file_op_content"] if "file_op_content" in context
            else _derive_file_op_content(instruction)
        )
        params_str = f"action={action!r} path={rel_path!r}"

        mcp_tool = _FILE_OP_TOOL_MAP.get(action)
        if mcp_tool is None:
            return ToolResult(
                tool_name  = "file_op",
                parameters = params_str,
                result     = f"ERROR: unknown file_op action '{action}'",
                success    = False,
            )

        if not rel_path:
            return ToolResult(
                tool_name  = "file_op",
                parameters = params_str,
                result     = "ERROR: file_op_path not provided in context",
                success    = False,
            )

        if session is None:
            return ToolResult(
                tool_name  = "file_op",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {connect_error}",
                success    = False,
            )

        arguments: dict[str, Any] = {"path": rel_path}
        if mcp_tool in ("write_file", "append_file"):
            arguments["content"] = content
        if mcp_tool == "append_file":
            arguments["turn_id"] = context.get("task_id")

        try:
            text, is_error = await self._call_mcp_tool(session, mcp_tool, arguments)
        except Exception as exc:
            logger.warning(
                "MCPToolDispatcher: localist-mcp unreachable for action=%r path=%r: %s",
                action, rel_path, exc,
            )
            return ToolResult(
                tool_name  = "file_op",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {exc}",
                success    = False,
            )

        if is_error:
            text = _normalize_mcp_error_text(text)

        return ToolResult(
            tool_name  = "file_op",
            parameters = params_str,
            result     = text,
            success    = not is_error,
        )

    # -----------------------------------------------------------------------
    # ocr_extract — served by localist-mcp. Never planner-routed (see class
    # docstring); the caller always supplies both context values, never an
    # instruction to parse.
    # -----------------------------------------------------------------------

    async def _run_ocr_extract(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        instruction:   str,
        context:       dict[str, Any],
        tool:          str = "ocr_extract",
    ) -> ToolResult:
        """
        ocr_extract, or read_image (§22.16) — the same call shape plus
        read_image's optional describe_model and engine URL, taken from
        context["image_describe_model"] and context["ollama_url"] or
        context["omlx_url"]. omlx_url means oMLX is the active backend: it is
        sent even with no describe_model, because it also keeps read_image
        from using Ollama for anything (§22.19).
        """
        file_path = context.get("ocr_file_path", "")
        mime_type = context.get("ocr_mime_type", "")
        params_str = f"path={file_path!r} mime_type={mime_type!r}"
        arguments: dict[str, Any] = {"path": file_path, "mime_type": mime_type}
        if tool == "read_image":
            describe_model = context.get("image_describe_model", "")
            omlx_url = context.get("omlx_url", "")
            if omlx_url:
                arguments["omlx_url"] = omlx_url
            if describe_model:
                arguments["describe_model"] = describe_model
                if not omlx_url:
                    arguments["ollama_url"] = context.get("ollama_url", "")
                params_str += f" describe_model={describe_model!r}"

        if not file_path or not mime_type:
            return ToolResult(
                tool_name  = tool,
                parameters = params_str,
                result     = "ERROR: ocr_file_path and ocr_mime_type must both be provided in context",
                success    = False,
            )

        if session is None:
            return ToolResult(
                tool_name  = tool,
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {connect_error}",
                success    = False,
            )

        try:
            text, is_error = await self._call_mcp_tool(
                session, tool, arguments
            )
        except Exception as exc:
            logger.warning(
                "MCPToolDispatcher: localist-mcp unreachable for %s path=%r: %s",
                tool, file_path, exc,
            )
            return ToolResult(
                tool_name  = tool,
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {exc}",
                success    = False,
            )

        if is_error:
            text = _normalize_mcp_error_text(text)

        return ToolResult(
            tool_name  = tool,
            parameters = params_str,
            result     = text,
            success    = not is_error,
        )

    # -----------------------------------------------------------------------
    # url_fetch — served by localist-mcp
    # -----------------------------------------------------------------------

    async def _run_url_fetch(
        self,
        session:         ClientSession | None,
        connect_error:   Exception | None,
        instruction:     str,
        context:         dict[str, Any],
        *,
        search_fallback: bool = True,
    ) -> ToolResult:
        """
        Resolve the target URL (context["fetch_url"] override, else the
        first http(s):// URL in the instruction) and fetch it with the
        local fetch_url tool, retrying once on a transient error
        (_fetch_url_local_with_retry). When that still fails, what comes
        next depends on whether a web-search key is saved (§14.20,
        2026-11-14 — Ollama Cloud web_fetch is kept to a minimum):

          - Search key saved for the active SEARCH_PROVIDER
            (_search_key_available): if search_fallback is True (the
            direct "url_fetch" dispatch), search for the URL and use what
            that finds (_run_url_search_fallback). If False
            (_fetch_pinned_article, _run_research_loop — callers that
            already have search results of their own to fall back on),
            return the local failure as-is. Ollama is never called.
          - No search key: Ollama Cloud web_fetch takes the fallback slot
            (_run_ollama_url_fetch), as before §14.20.

        No fallback runs when localist-mcp itself is unreachable — same
        suppression rule _execute_web_search_query uses. Whenever every
        tier fails, the result leads with the fetcher's own error and
        carries the fallback's as secondary detail (§14.17): the fetcher's
        diagnosis is the one that describes the target page (e.g. an HTTP
        200 JavaScript shell); returning only the fallback's error once
        led the model to report a "404" for a page that had actually
        loaded.
        """
        url: str = context.get("fetch_url", "")
        if not url:
            match = _URL_RE.search(instruction)
            url = match.group(0) if match else ""

        if not url:
            logger.warning(
                "MCPToolDispatcher: url_fetch — no URL found in instruction or context."
            )
            return ToolResult(
                tool_name  = "url_fetch",
                parameters = "",
                result     = "ERROR: no URL found in instruction",
                success    = False,
            )

        fetch_result = await self._fetch_url_local_with_retry(session, connect_error, url)
        if fetch_result.success or fetch_result.result.startswith(_MCP_UNREACHABLE_PREFIX):
            return fetch_result

        if _search_key_available():
            if not search_fallback:
                return fetch_result
            return await self._run_url_search_fallback(session, connect_error, url, fetch_result)

        logger.info(
            "MCPToolDispatcher: url_fetch (fetcher) failed for url=%r and no "
            "web-search key is saved — falling back to Ollama Cloud.",
            url,
        )
        fallback = await self._run_ollama_url_fetch(session, connect_error, url)
        if not fallback.success:
            logger.info(
                "MCPToolDispatcher: url_fetch Ollama fallback also failed for url=%r — "
                "reporting the fetcher's error first.",
                url,
            )
            fallback = replace(
                fallback,
                result = (
                    f"{fetch_result.result} "
                    f"(Ollama Cloud fallback also failed: {fallback.result})"
                ),
            )
        return replace(fallback, tool_name="url_fetch:ollama_fallback")

    async def _run_url_search_fallback(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        url:           str,
        fetch_result:  ToolResult,
    ) -> ToolResult:
        """
        Search-based fallback for a direct url_fetch the local fetcher
        couldn't read (§14.20). Searches for the URL itself with the
        web_search MCP tool (Brave or LangSearch, per SEARCH_PROVIDER —
        called via _execute_brave_web_search_query directly, so an empty
        search can't turn into an Ollama web search either), then fetches
        the first result that's a different page — often a syndicated or
        mirrored copy of the same article — with the local fetcher. If that
        fails too, the search snippets themselves are the result.

        Every successful result opens with _SEARCH_FALLBACK_NOTE so the
        model knows it did not read the requested page itself, and is
        tagged "url_fetch:search_fallback". If the search finds nothing,
        the fetcher's own error leads (§14.17) with the search's as
        secondary detail, success=False, tagged "url_fetch".
        """
        logger.info(
            "MCPToolDispatcher: url_fetch (fetcher) failed for url=%r — "
            "falling back to a web search for it.",
            url,
        )
        search = await self._execute_brave_web_search_query(session, connect_error, url)
        if not search.success:
            logger.info(
                "MCPToolDispatcher: url_fetch search fallback found nothing for url=%r (%s).",
                url, search.result,
            )
            return replace(
                fetch_result,
                result = f"{fetch_result.result} (Web search fallback also failed: {search.result})",
            )

        note = _SEARCH_FALLBACK_NOTE.format(url=url, error=fetch_result.result)
        target = _normalize_article_url(url)
        tried: set[str] = {url}
        candidate = self._extract_first_url(search.result, tried)
        while candidate is not None and _normalize_article_url(candidate) == target:
            tried.add(candidate)
            candidate = self._extract_first_url(search.result, tried)

        if candidate is not None:
            copy = await self._fetch_url_local_with_retry(session, connect_error, candidate)
            if copy.success:
                logger.info(
                    "MCPToolDispatcher: url_fetch search fallback read %r in place of %r.",
                    candidate, url,
                )
                return ToolResult(
                    tool_name  = "url_fetch:search_fallback",
                    parameters = fetch_result.parameters,
                    result     = f"{note} It is from a different page the search found:\n\n{copy.result}",
                    success    = True,
                )
            logger.info(
                "MCPToolDispatcher: url_fetch search fallback could not read %r either (%s) — "
                "returning the search snippets.",
                candidate, copy.result,
            )

        return ToolResult(
            tool_name  = "url_fetch:search_fallback",
            parameters = fetch_result.parameters,
            result     = f"{note} It is web search results about that page:\n\n{search.result}",
            success    = True,
        )

    async def _execute_fetcher_url_fetch(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        url:           str,
    ) -> ToolResult:
        """
        Execute one fetch against the in-process fetch_url MCP tool (ports
        the retired port-8002 Fetcher microservice's /extract path — see
        mcp_server/url_fetch.py). Empty extraction (paywalls/login walls)
        already raises ValueError inside that tool's own _extract(),
        surfacing here as is_error=True indistinguishable from a
        transport/HTTP failure — confirmed by reading the actual
        extraction code, not assumed. So there is no separate "successful
        but empty" branch to check for, unlike
        _execute_brave_web_search_query's result_count==0.
        """
        params_str = f"url={url!r}"

        if session is None:
            return ToolResult(
                tool_name  = "url_fetch",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {connect_error}",
                success    = False,
            )

        try:
            text, is_error = await self._call_mcp_tool(session, "fetch_url", {"url": url})
        except Exception as exc:
            logger.warning(
                "MCPToolDispatcher: localist-mcp unreachable for url_fetch url=%r: %s",
                url, exc,
            )
            return ToolResult(
                tool_name  = "url_fetch",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {exc}",
                success    = False,
            )

        if is_error:
            return ToolResult(
                tool_name  = "url_fetch",
                parameters = params_str,
                result     = _normalize_mcp_error_text(text),
                success    = False,
            )

        try:
            data = json.loads(text)
        except Exception as exc:
            return ToolResult(
                tool_name  = "url_fetch",
                parameters = params_str,
                result     = f"ERROR: failed to parse fetch_url response — {exc}",
                success    = False,
            )

        result_text = _format_fetch_result_text(url, data)

        logger.info(
            "MCPToolDispatcher: url_fetch complete — url=%r  words=%d  chars=%d",
            url, data.get("word_count", 0), len(result_text),
        )
        return ToolResult(
            tool_name  = "url_fetch",
            parameters = params_str,
            result     = result_text,
            success    = True,
        )

    async def _run_ollama_url_fetch(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        url:           str,
    ) -> ToolResult:
        """
        Call the ollama_web_fetch MCP tool (Ollama Cloud) for one URL —
        the fallback tier when _execute_fetcher_url_fetch fails. Unlike
        web_search's Ollama helper, there is no "primary" mode here: the
        scoping doc's Track B (§5) is fallback-only, no config toggle, no
        Planner visibility (§5.4). ollama_web_fetch's MCP-layer response
        is already normalized to fetch_url's own dict shape (see
        mcp_server/ollama_web_fetch.py), so _format_fetch_result_text
        formats both tiers identically — this method has no opinion on
        being the fallback tier; the caller retags .tool_name afterward
        ("url_fetch:ollama_fallback"). A response under
        _MIN_FALLBACK_FETCH_WORDS is returned as a failure, not a success
        (see that constant).
        """
        params_str = f"url={url!r}"

        if session is None:
            return ToolResult(
                tool_name  = "url_fetch",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {connect_error}",
                success    = False,
            )

        try:
            text, is_error = await self._call_mcp_tool(session, "ollama_web_fetch", {"url": url})
        except Exception as exc:
            logger.warning(
                "MCPToolDispatcher: localist-mcp unreachable for ollama_web_fetch url=%r: %s",
                url, exc,
            )
            return ToolResult(
                tool_name  = "url_fetch",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {exc}",
                success    = False,
            )

        if is_error:
            return ToolResult(
                tool_name  = "url_fetch",
                parameters = params_str,
                result     = _normalize_mcp_error_text(text),
                success    = False,
            )

        try:
            data = json.loads(text)
        except Exception as exc:
            return ToolResult(
                tool_name  = "url_fetch",
                parameters = params_str,
                result     = f"ERROR: failed to parse ollama_web_fetch response — {exc}",
                success    = False,
            )

        word_count = data.get("word_count", 0)
        if word_count < _MIN_FALLBACK_FETCH_WORDS:
            logger.info(
                "MCPToolDispatcher: ollama_web_fetch returned only %d words for url=%r — "
                "treating as failed.",
                word_count, url,
            )
            return ToolResult(
                tool_name  = "url_fetch",
                parameters = params_str,
                result     = (
                    f"ERROR: ollama_web_fetch returned only {word_count} "
                    f"word{'' if word_count == 1 else 's'} — "
                    "not the page's content"
                ),
                success    = False,
            )

        result_text = _format_fetch_result_text(url, data)

        logger.info(
            "MCPToolDispatcher: ollama_web_fetch complete — url=%r  words=%d  chars=%d",
            url, data.get("word_count", 0), len(result_text),
        )
        return ToolResult(
            tool_name  = "url_fetch",
            parameters = params_str,
            result     = result_text,
            success    = True,
        )

    # -----------------------------------------------------------------------
    # web_search — served by localist-mcp
    # -----------------------------------------------------------------------

    async def _enrich_top_result(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        search_result: ToolResult,
        tried_urls:    set[str],
    ) -> ToolResult | None:
        """
        Best-effort depth boost for one successful web_search/news_search
        result: follow up with a fetch_url call on the first URL found in
        its result text, so the model gets real article text instead of
        relying solely on the search provider's own short snippet (Brave's
        `description` in particular is a short meta description, not a
        summary — no truncation-cap tuning can lengthen it, only a real
        fetch can).

        Local fetcher only (§14.20, 2026-11-14): each candidate goes
        through _fetch_url_local_with_retry — one retry on a transient
        error, never the Ollama Cloud web_fetch fallback _run_url_fetch
        uses. Enrichment is the highest-volume fetch caller (up to
        _ENRICH_MAX_ATTEMPTS per query, up to _MAX_WEB_QUERIES queries per
        turn), and a failed candidate's real fallback is simply the next
        search-result URL, which costs nothing extra. If localist-mcp
        itself is unreachable, enrichment stops at once — every later
        candidate would fail the same way.

        Silent-fail by design — unlike _run_research_loop's candidate
        fetch (whose failure is itself diagnostic information for the
        pricing gate), a blocked/slow/paywalled fetch here just means no
        bonus depth this round: the search snippet already grounds the
        answer, so there's nothing for the model to hedge against. Tries
        up to _ENRICH_MAX_ATTEMPTS candidate URLs, in result order, before
        giving up entirely — a single bot-blocked/timed-out URL (news
        portals routinely 403 non-browser fetches) shouldn't cost the
        whole enrichment when other, perfectly fetchable URLs are sitting
        right below it in the same result. Returns None (nothing to
        append) when there's no URL left to try, the search itself didn't
        succeed, or every candidate's fetch failed.
        """
        if not search_result.success:
            return None

        for _ in range(_ENRICH_MAX_ATTEMPTS):
            url = self._extract_first_url(search_result.result, tried_urls)
            if not url:
                return None
            tried_urls.add(url)

            fetch_result = await self._fetch_url_local_with_retry(session, connect_error, url)
            if fetch_result.success:
                return self._clip_enrichment(fetch_result)
            if fetch_result.result.startswith(_MCP_UNREACHABLE_PREFIX):
                logger.info(
                    "MCPToolDispatcher: enrichment stopped — localist-mcp unreachable (%s).",
                    fetch_result.result,
                )
                return None
            logger.info(
                "MCPToolDispatcher: enrichment fetch failed for url=%r — "
                "trying next candidate, if any (%s).",
                url, fetch_result.result,
            )

        return None

    async def _fetch_url_local_with_retry(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        url:           str,
    ) -> ToolResult:
        """
        Fetch one URL with the local fetch_url tool, retrying it once when
        the first failure is transient (_TRANSIENT_FETCH_ERROR_CODES).
        Never calls Ollama Cloud — callers decide what comes next (§14.20).
        Returns the last attempt's ToolResult, tagged "url_fetch".
        """
        result = await self._execute_fetcher_url_fetch(session, connect_error, url)
        if result.success or not _is_transient_fetch_error(result.result):
            return result
        logger.info(
            "MCPToolDispatcher: fetch_url transient failure for url=%r — retrying once (%s).",
            url, result.result,
        )
        return await self._execute_fetcher_url_fetch(session, connect_error, url)

    @staticmethod
    def _clip_enrichment(fetch_result: ToolResult) -> ToolResult:
        if len(fetch_result.result) > _ENRICH_EXCERPT_CHARS:
            excerpt = fetch_result.result[:_ENRICH_EXCERPT_CHARS].rsplit(" ", 1)[0] + "…"
            fetch_result = replace(fetch_result, result=excerpt)
        return fetch_result

    async def _fetch_pinned_article(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        url:           str,
        tried_urls:    set[str],
    ) -> ToolResult | None:
        """
        Fetch a caller-pinned article URL (§14.19) — same silent-fail and
        excerpt-clipping contract as _enrich_top_result. The URL is added to
        tried_urls either way, so a failed fetch isn't retried as an
        ordinary enrichment candidate (news_search's pin-miss note quotes
        it at the top of its result text).
        """
        url = html.unescape(url.strip())
        tried_urls.add(url)
        # search_fallback=False (§14.20): news_search's own results are this
        # path's fallback — the caller enriches from them on a miss.
        fetch_result = await self._run_url_fetch(
            session, connect_error, "", {"fetch_url": url}, search_fallback=False,
        )
        if not fetch_result.success:
            logger.info(
                "MCPToolDispatcher: pinned article fetch failed for url=%r — "
                "falling back to search-result enrichment (%s).",
                url, fetch_result.result,
            )
            return None
        return self._clip_enrichment(fetch_result)

    async def _run_web_search(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        instruction:   str,
        context:       dict[str, Any],
    ) -> list[ToolResult]:
        """
        Execute web_search for up to _MAX_WEB_QUERIES queries.

        Query resolution order (ported verbatim from
        ToolDispatcher._run_web_search):
          1. context["web_search_queries"] — explicit list (max 3 used)
          2. Derive a single query from the instruction by stripping known
             filler phrases and taking the first 120 characters.

        Each query's search result that succeeds and contains a URL gets
        one follow-up fetch_url enrichment (see _enrich_top_result).
        tried_urls is shared across every query in this call so two
        similar queries surfacing the same top hit don't fetch it twice.
        A workflow_id is stamped across every result in this call, but
        only when at least one enrichment actually happened — a plain,
        un-enriched search stays a single unwrapped ToolResult exactly as
        before, so the Episode Browsing UI's step-chain view only appears
        when there's a real multi-step chain to show.
        """
        raw_queries: list[str] = context.get("web_search_queries") or []

        if not raw_queries:
            raw_queries = [_web_search_query_from(instruction)]

        queries = raw_queries[:_MAX_WEB_QUERIES]
        tried_urls: set[str] = set()
        results: list[ToolResult] = []
        background: ToolResult | None = None
        for i, query in enumerate(queries):
            if i == 0 and session is not None and _wikipedia_enrich_enabled():
                # §14.21 Phase 4: the Wikipedia lookup runs alongside the
                # first query's search, so it adds no latency of its own.
                search_result, background = await asyncio.gather(
                    self._execute_web_search_query(session, connect_error, query),
                    self._wikipedia_background(session, query),
                )
            else:
                search_result = await self._execute_web_search_query(session, connect_error, query)
            results.append(search_result)
            enrichment = await self._enrich_top_result(session, connect_error, search_result, tried_urls)
            if enrichment is not None:
                results.append(enrichment)
        if background is not None and not self._article_already_read(background, results):
            results.append(background)

        if len(results) > len(queries):
            workflow_id = str(uuid.uuid4())
            results = [replace(r, workflow_id=workflow_id) for r in results]

        return results

    @staticmethod
    def _article_already_read(background: ToolResult, results: list[ToolResult]) -> bool:
        """
        True when a url_fetch in this turn already read the same Wikipedia
        article in full (the search's top hit was that page; §14.21 Phase 3
        reads it through the API) — the summary would only repeat its lead.
        """
        match = re.search(r"^\[(https?://\S+)\]$", background.result, re.MULTILINE)
        if not match:
            return False
        key = lambda u: unquote(u.split("#", 1)[0]).replace(" ", "_").rstrip("/").lower()  # noqa: E731
        want = key(match.group(1))
        for r in results:
            if r.tool_name.startswith("url_fetch") and r.success:
                src = re.search(r"^Source: (\S+)$", r.result, re.MULTILINE)
                if src and key(src.group(1)) == want:
                    return True
        return False

    async def _wikipedia_background(
        self,
        session: ClientSession | None,
        query:   str,
    ) -> ToolResult | None:
        """
        A "wikipedia_summary" ToolResult for `query` when Wikipedia's best
        match passes localist.wikipedia_match.decide(), else None. Never
        raises and never reports a failure: the background is optional, so
        a miss, an API error or an unreachable localist-mcp is just None.
        """
        match = await self._wikipedia_confident_match(session, query)
        return self._wikipedia_summary_result(match, query) if match else None

    async def _wikipedia_citations(
        self,
        session: ClientSession | None,
        title:   str,
    ) -> list[str]:
        """The matched article's cited source URLs (wikipedia_read's
        filtered references), or [] on any failure."""
        if session is None or not title:
            return []
        data = await self._call_wikipedia_tool(
            session, None, "wikipedia_read", {"title": title}, f"title={title!r}",
        )
        if not isinstance(data, dict):
            return []
        return [u for u in data.get("references") or [] if isinstance(u, str) and u]

    async def _wikipedia_confident_match(
        self,
        session: ClientSession | None,
        query:   str,
    ) -> dict[str, Any] | None:
        """wikipedia_search's best_match for `query` when it passes
        localist.wikipedia_match.decide(), else None. Never raises."""
        if session is None or not query.strip():
            return None
        try:
            data = await self._call_wikipedia_tool(
                session, None, "wikipedia_search", {"query": query}, f"query={query!r}",
            )
        except Exception as exc:  # defensive: _call_wikipedia_tool already catches
            logger.debug("MCPToolDispatcher: wikipedia background failed (%s).", exc)
            return None
        if not isinstance(data, dict) or data.get("is_miss"):
            return None
        best = data.get("best_match") or {}
        decision = wikipedia_match.decide(
            query, best.get("title", ""), bool(best.get("disambiguation")),
        )
        logger.info(
            "MCPToolDispatcher: wikipedia background query=%r best=%r -> %s (coverage %.2f).",
            query, best.get("title"), decision.reason, decision.coverage,
        )
        if not decision.attach:
            return None
        return best

    @staticmethod
    def _wikipedia_summary_result(best: dict[str, Any], query: str) -> ToolResult | None:
        """Format a confident best_match as the "wikipedia_summary" result."""
        summary = (best.get("summary") or "").strip()
        if not summary:
            return None
        if len(summary) > _WIKIPEDIA_SUMMARY_PROMPT_CHARS:
            summary = summary[:_WIKIPEDIA_SUMMARY_PROMPT_CHARS].rsplit(" ", 1)[0] + "…"
        url = best.get("url", "")
        text = (
            f"Wikipedia background (encyclopedic; may not cover recent events): "
            f"{best.get('title', '')}\n[{url}]\n{summary}\n\n"
            f"Source: Wikipedia — {url} (CC BY-SA 4.0)"
        )
        return ToolResult(
            tool_name  = "wikipedia_summary",
            parameters = f"query={query!r}",
            result     = text,
            success    = True,
        )

    async def _execute_web_search_query(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        query:         str,
    ) -> ToolResult:
        """
        Execute one web_search query via the configured provider.

        WEB_SEARCH_PROVIDER (default "brave") is read fresh on every call,
        not cached at import time — same convention already used for
        SEARCH_PROVIDER (controller_agent.py, mcp_server/web_search.py):
        this is live-swappable config, so it must be resolved at request
        time rather than captured once and held onto (CLAUDE.md's runtime
        backend rule applies to any config that can change without a
        process restart, not just LOCALIST_RUNTIME_BACKEND).

        provider == "ollama": Ollama Cloud answers directly as primary via
        _run_ollama_web_search() — Brave is never called, not even as a
        fallback, so this works correctly even with BRAVE_API_KEY entirely
        absent from the environment. Result is retagged tool_name=
        "web_search:ollama_primary".

        provider == "brave" (default): Brave answers first via
        _execute_brave_web_search_query(). If that result is empty or
        failed (success=False — see that method's docstring for the exact
        "empty or failed" definition, using Brave/LangSearch's actual
        result_count field, not an assumed shape), falls through to the
        same _run_ollama_web_search() helper the primary-mode branch above
        uses — one shared helper, not two separate Ollama-calling code
        paths — and retags the fallback's result tool_name="web_search:
        ollama_fallback". Mirrors _run_news_search's NewsAPI→Brave
        tiered-fallback shape, just one layer further down inside
        web_search itself (ollama-web-search-mcp-tool-scoping.md §0.2). On
        a genuine Brave success, the result is returned completely
        unchanged — tool_name stays "web_search", no new tagging for the
        unchanged common-case path.

        Exception: when Brave's failure is localist-mcp itself being
        unreachable (session is None, or _call_mcp_tool raised — see
        _MCP_UNREACHABLE_PREFIX) rather than a Brave-specific problem, the
        Ollama fallback is skipped — Ollama is served by the same
        localist-mcp process, so retrying through an already-known-dead
        session would just fail identically. This preserves the existing
        "one call, fail fast" contract for a total outage (see
        TestSessionReuse.test_connection_down_degrades_every_tool_call_not_
        just_first / TestWebSearch.test_connection_failure_returns_graceful_
        error / TestResearchLoop.test_connectivity_failure_stops_
        immediately_without_synthetic_result) — the fallback exists to
        route around a Brave-side problem, not to double up on retries
        during an infrastructure outage.

        Because this is the single point _run_web_search(), _run_news_search
        (tier-2 fallback), and _run_research_loop (each iteration) all call
        for one query, all three transparently gain Ollama coverage from
        this one change — none of their own bodies need to change.
        """
        provider = os.environ.get("WEB_SEARCH_PROVIDER", "brave").lower()

        if provider == "ollama":
            primary = await self._run_ollama_web_search(session, connect_error, query)
            return replace(primary, tool_name="web_search:ollama_primary")

        # §14.20: with no key saved for the active SEARCH_PROVIDER the
        # web_search tool can only fail ("ERROR: <KEY> not configured"), so
        # skip that call and go straight to Ollama Cloud. Same tag and the
        # same final result as before — one wasted round-trip fewer.
        if not _search_key_available():
            key_env = _active_search_key_env()
            logger.info(
                "MCPToolDispatcher: web_search — no %s saved; using Ollama Cloud for query=%r.",
                key_env, query,
            )
            fallback = await self._run_ollama_web_search(session, connect_error, query)
            if not fallback.success and not fallback.result.startswith(_MCP_UNREACHABLE_PREFIX):
                fallback = replace(
                    fallback,
                    result = (
                        f"ERROR: {key_env} not configured "
                        f"(Ollama Cloud fallback also failed: {fallback.result})"
                    ),
                )
            return replace(fallback, tool_name="web_search:ollama_fallback")

        brave_result = await self._execute_brave_web_search_query(session, connect_error, query)
        if brave_result.success or brave_result.result.startswith(_MCP_UNREACHABLE_PREFIX):
            return brave_result

        logger.info(
            "MCPToolDispatcher: web_search (Brave) empty/failed for query=%r — "
            "falling back to Ollama Cloud.",
            query,
        )
        fallback = await self._run_ollama_web_search(session, connect_error, query)
        return replace(fallback, tool_name="web_search:ollama_fallback")

    async def _execute_brave_web_search_query(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        query:         str,
    ) -> ToolResult:
        """
        Execute one query against the generic "web_search" MCP tool — the
        "brave" branch of _execute_web_search_query()'s provider dispatch.

        Note this calls the MCP tool literally named "web_search"
        regardless of whether that tool is itself backed by Brave or
        LangSearch — SEARCH_PROVIDER (mcp_server/web_search.py) is a
        separate, MCP-server-local setting this dispatcher doesn't
        inspect. WEB_SEARCH_PROVIDER's "brave" branch name just means
        "try the existing web_search tool before reaching for Ollama" —
        it happens to be Brave in this deployment's current .env
        (SEARCH_PROVIDER=brave), same as the scoping doc's framing.

        A successful call with zero results — result_count == 0, both
        mcp_server/web_search.py's _web_search_brave and
        _web_search_langsearch return
        {"result_text": "No results found.", "result_count": 0} on an
        empty response, grepped directly rather than assumed — is treated
        as a miss: success=False, result_text preserved as-is. This is
        the new "successful-but-zero-results" case
        _execute_web_search_query()'s fallback needs to catch, distinct
        from the transport/MCP/parse failures below (unchanged, already
        existing) which also produce success=False but with an
        "ERROR: ..." result_text instead of "No results found.".
        """
        params_str = f"query={query!r}"

        if session is None:
            return ToolResult(
                tool_name  = "web_search",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {connect_error}",
                success    = False,
            )

        try:
            text, is_error = await self._call_mcp_tool(session, "web_search", {"query": query})
        except Exception as exc:
            logger.warning(
                "MCPToolDispatcher: localist-mcp unreachable for web_search query=%r: %s",
                query, exc,
            )
            return ToolResult(
                tool_name  = "web_search",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {exc}",
                success    = False,
            )

        if is_error:
            return ToolResult(
                tool_name  = "web_search",
                parameters = params_str,
                result     = _normalize_mcp_error_text(text),
                success    = False,
            )

        try:
            data = json.loads(text)
        except Exception as exc:
            return ToolResult(
                tool_name  = "web_search",
                parameters = params_str,
                result     = f"ERROR: failed to parse web_search response — {exc}",
                success    = False,
            )

        return ToolResult(
            tool_name  = "web_search",
            parameters = params_str,
            result     = data.get("result_text", ""),
            success    = data.get("result_count", 0) > 0,
        )

    async def _run_ollama_web_search(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        query:         str,
    ) -> ToolResult:
        """
        Call the ollama_web_search MCP tool (Ollama Cloud) for one query.

        Used identically by _execute_web_search_query() whether Ollama is
        running as the configured primary (WEB_SEARCH_PROVIDER=ollama) or
        as the fallback tier when Brave is empty/failed (default config)
        — this method has no opinion on which case it's being called for;
        the caller retags .tool_name afterward ("web_search:ollama_primary"
        / "web_search:ollama_fallback") to distinguish the two in logs and
        transcripts. Same shape as _execute_brave_web_search_query, just
        against the "ollama_web_search" MCP tool instead of "web_search".
        """
        params_str = f"query={query!r}"

        if session is None:
            return ToolResult(
                tool_name  = "web_search",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {connect_error}",
                success    = False,
            )

        try:
            text, is_error = await self._call_mcp_tool(session, "ollama_web_search", {"query": query})
        except Exception as exc:
            logger.warning(
                "MCPToolDispatcher: localist-mcp unreachable for ollama_web_search query=%r: %s",
                query, exc,
            )
            return ToolResult(
                tool_name  = "web_search",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {exc}",
                success    = False,
            )

        if is_error:
            return ToolResult(
                tool_name  = "web_search",
                parameters = params_str,
                result     = _normalize_mcp_error_text(text),
                success    = False,
            )

        try:
            data = json.loads(text)
        except Exception as exc:
            return ToolResult(
                tool_name  = "web_search",
                parameters = params_str,
                result     = f"ERROR: failed to parse ollama_web_search response — {exc}",
                success    = False,
            )

        return ToolResult(
            tool_name  = "web_search",
            parameters = params_str,
            result     = data.get("result_text", ""),
            success    = data.get("result_count", 0) > 0,
        )

    # -----------------------------------------------------------------------
    # news_search — NewsAPI first, falling back to web_search (Brave) on a miss
    # -----------------------------------------------------------------------

    async def _run_news_search(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        instruction:   str,
        context:       dict[str, Any],
    ) -> list[ToolResult]:
        """
        Execute news_search: NewsAPI (tier 1) first, falling through to the
        existing Brave-backed web_search tool (tier 2) on a miss — see
        news-query-routing plan §4.1/§4.2. Single query only (unlike
        web_search's up-to-_MAX_WEB_QUERIES loop) — reuses
        _derive_initial_query so both tiers see the same derived text; a
        miss on "latest news on X" still asks the fallback tier about "X",
        not a generic re-derivation.

        Always returns the tier-1 ToolResult. Only calls tier 2 (and
        appends its result) when tier 1 didn't succeed — mirrors
        _run_research_loop's "return every ToolResult produced, not just
        the winning one" convention so Slot 5 and controller_agent.py's
        Step 3b corpus fallback see the full picture.

        Whichever tier actually succeeds gets one follow-up fetch_url
        enrichment (see _enrich_top_result) — never both, since a tier-1
        success means tier 2 never runs. This also transparently benefits
        the §14.10 URL-pinning case (Live Feed "Ask about this"): the
        pinned article's own URL is already in news_result.result, so
        enrichment fetches that same article's full text on top of
        NewsAPI's own short `content` field.

        §14.19 (2026-11-11): when context["news_article_url"] is set, that
        URL is fetched directly (_fetch_pinned_article) and used as the
        enrichment on whichever tier answers — NewsAPI doesn't always
        return the clicked article, and its top result may be another
        outlet's copy. Search-result enrichment runs only if that fetch
        fails.
        """
        # Phase C: "that Chipotle story" names an article an earlier result
        # listed. Pin it like a Live Feed click (§14.19): its title is the
        # query and its own page is fetched.
        earlier = (
            None if context.get("news_article_url") or is_daily_brief_request(instruction)
            else self._earlier_story_ref(instruction, context)
        )
        if earlier is not None:
            context = {
                **context,
                "web_search_queries": [earlier["title"]],
                "news_article_url": earlier["url"],
            }
            logger.info(
                "MCPToolDispatcher: news_search pinned to an earlier result — %r.", earlier["url"],
            )
        query = self._derive_news_query(instruction, context)
        article_url = context.get("news_article_url") or None
        # Phase F of PLAN_tool_fetch_targeting.md: a typed request for top
        # headlines goes to NewsAPI's top-headlines endpoint, and one that
        # names an outlet searches only that outlet's site (news_targets).
        # A Live Feed click (pinned URL or headline) stays a plain search.
        shape = (
            NewsShape(query=query) if article_url or context.get("web_search_queries")
            else news_request_shape(instruction, query)
        )
        query = shape.query or (shape.outlet.name if shape.outlet else "top headlines")

        # The pooled daily news brief (PLAN_news_brief_and_followups.md,
        # Phase B). Only when it comes back with nothing at all does the
        # request go on as plain top headlines, with the failure kept.
        brief_failure: list[ToolResult] = []
        if shape.brief:
            brief = await self._run_daily_brief(session, connect_error, instruction, context)
            if brief.success:
                context["daily_brief"] = True
                return [brief]
            brief_failure = [brief]
        news_result = await self._execute_news_search_query(
            session, connect_error, shape.query, article_url, shape=shape,
        )
        # Relevance check (Phase B of PLAN_tool_fetch_targeting.md): NewsAPI
        # also matches article bodies we don't see, so only an all-off-topic
        # result is treated as a miss, which sends the search to the Brave
        # tier below. A Live Feed pin (article_url) is the user's own pick.
        if news_result.success and not article_url and shape.query:
            blocks = result_blocks(news_result.result)
            if blocks and not any(mentions_subject(b, query) for b in blocks):
                logger.info(
                    "MCPToolDispatcher: news_search hits for query=%r are all off-topic — "
                    "treating as a miss.", query,
                )
                news_result = replace(news_result, result="", success=False)
        tried_urls: set[str] = set()
        results: list[ToolResult] = [*brief_failure, news_result]

        # §14.19 (2026-11-11): a caller-supplied article URL (Live Feed
        # "Tell me more") is fetched directly, regardless of whether NewsAPI
        # returned it — a NewsAPI search on the headline can surface only
        # another outlet's copy (live: a 403-ing Slashdot repost of a Verge
        # story), and enrichment's "first URL in the results" then never
        # reaches the article the user actually clicked. Only when that
        # fetch fails does the normal search-result enrichment run.
        pinned_fetch = (
            await self._fetch_pinned_article(session, connect_error, article_url, tried_urls)
            if article_url else None
        )

        # Top headlines answer "what's happening", so no single article is
        # fetched: on 2026-12-20 the one that was took over the reply, and on
        # another turn two timeouts cost 20 s.
        if news_result.success and shape.top_headlines:
            return results

        if news_result.success:
            enrichment = pinned_fetch or await self._enrich_top_result(
                session, connect_error, news_result, tried_urls
            )
            if enrichment is not None:
                results.append(enrichment)
            if len(results) > 1:
                workflow_id = str(uuid.uuid4())
                results = [replace(r, workflow_id=workflow_id) for r in results]
            return results

        query = shape.fallback_query or query
        logger.info(
            "MCPToolDispatcher: news_search miss/failure for query=%r — "
            "falling back to web_search (Brave).",
            query,
        )
        brave_result = await self._execute_web_search_query(session, connect_error, query)
        # Retag for provenance (§4.3) — Step 3b's corpus-fallback check in
        # controller_agent.py matches on tool_name.startswith("news_search"),
        # so this stays visible to it even after the rename.
        brave_result = replace(brave_result, tool_name="news_search:brave_fallback")
        results.append(brave_result)

        # An outlet NewsAPI and the web search both missed: its front page,
        # as a last resort (Phase F). Only a page that extracts to real text
        # counts — live 2026-12-18, readability got 25 words from
        # techcrunch.com, 5 words of ticker labels from cnbc.com, and a 403
        # from apnews.com, which is why this runs after the web search
        # rather than before it.
        if shape.outlet is not None and not brave_result.success:
            page = await self._run_url_fetch(
                session, connect_error, "", {"fetch_url": shape.outlet.front_page},
                search_fallback=False,
            )
            tried_urls.add(shape.outlet.front_page)
            words = re.search(r"^Words:\s*(\d+)", page.result or "", re.MULTILINE)
            if page.success and words and int(words.group(1)) >= _OUTLET_PAGE_MIN_WORDS:
                clipped = self._clip_enrichment(page)
                results.append(replace(
                    clipped,
                    tool_name = "news_search:outlet_page",
                    result    = (
                        f"{shape.outlet.name}'s front page right now "
                        f"({shape.outlet.front_page}):\n{clipped.result}"
                    ),
                ))
                workflow_id = str(uuid.uuid4())
                return [replace(r, workflow_id=workflow_id) for r in results]

        enrichment = pinned_fetch or await self._enrich_top_result(
            session, connect_error, brave_result, tried_urls
        )
        if enrichment is not None:
            results.append(enrichment)

        if len(results) > 2:
            workflow_id = str(uuid.uuid4())
            results = [replace(r, workflow_id=workflow_id) for r in results]

        return results

    async def _run_daily_brief(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        instruction:   str,
        context:       dict[str, Any],
    ) -> ToolResult:
        """
        The pooled daily news brief (localist-mcp's news_digest), built from
        the Live Feed's saved news settings (context["news_preferences"],
        set by the controller): home country, local area and topics. The
        "news_search:" name keeps Step 3b's failed-search check working.
        """
        prefs = context.get("news_preferences") or {}
        args: dict[str, Any] = {
            "country":     prefs.get("home_country") or "us",
            "local_query": prefs.get("local_query") or "",
            "topics":      list(prefs.get("topics") or []),
        }
        if wants_fresh_brief(instruction):
            args["refresh"] = True
        params_str = ", ".join(f"{k}={v!r}" for k, v in args.items())

        def failed(reason: str) -> ToolResult:
            logger.warning("MCPToolDispatcher: daily news brief failed — %s", reason)
            return ToolResult(
                tool_name="news_search:daily_brief", parameters=params_str, result=reason, success=False,
            )

        if session is None:
            return failed(f"ERROR: localist-mcp unreachable — {connect_error}")
        try:
            text, is_error = await self._call_mcp_tool(session, "news_digest", args)
            if is_error:
                return failed(_normalize_mcp_error_text(text))
            data = json.loads(text)
        except Exception as exc:
            return failed(f"ERROR: the daily news brief failed — {exc}")
        if data.get("is_miss") or not data.get("result_text"):
            reasons = "; ".join(data.get("failed") or []) or "no stories found"
            return failed(f"ERROR: the daily news brief is empty — {reasons}")
        return ToolResult(
            tool_name="news_search:daily_brief", parameters=params_str,
            result=data["result_text"], success=True,
        )

    async def _execute_news_search_query(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        query:         str,
        url:           str | None = None,
        *,
        shape:         NewsShape | None = None,
    ) -> ToolResult:
        params_str = f"query={query!r}" if not url else f"query={query!r}, url={url!r}"
        extra_args: dict[str, Any] = {}
        if shape is not None and shape.domains:
            extra_args["domains"] = shape.domains
        if shape is not None and shape.top_headlines:
            extra_args["top_headlines"] = True
            extra_args["country"] = shape.country or "us"
            if shape.category:
                extra_args["category"] = shape.category
        for key, value in extra_args.items():
            params_str += f", {key}={value!r}"

        if session is None:
            return ToolResult(
                tool_name  = "news_search",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {connect_error}",
                success    = False,
            )

        tool_args: dict[str, Any] = {"query": query}
        if url:
            tool_args["url"] = url
        tool_args.update(extra_args)

        try:
            text, is_error = await self._call_mcp_tool(session, "news_search", tool_args)
        except Exception as exc:
            logger.warning(
                "MCPToolDispatcher: localist-mcp unreachable for news_search query=%r: %s",
                query, exc,
            )
            return ToolResult(
                tool_name  = "news_search",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {exc}",
                success    = False,
            )

        if is_error:
            return ToolResult(
                tool_name  = "news_search",
                parameters = params_str,
                result     = _normalize_mcp_error_text(text),
                success    = False,
            )

        try:
            data = json.loads(text)
        except Exception as exc:
            return ToolResult(
                tool_name  = "news_search",
                parameters = params_str,
                result     = f"ERROR: failed to parse news_search response — {exc}",
                success    = False,
            )

        if data.get("is_miss", False):
            return ToolResult(
                tool_name  = "news_search",
                parameters = params_str,
                result     = "",
                success    = False,
            )

        return ToolResult(
            tool_name  = "news_search",
            parameters = params_str,
            result     = data.get("result_text", ""),
            success    = True,
        )

    # -----------------------------------------------------------------------
    # github_search / github_read / github_release — served by localist-mcp
    # -----------------------------------------------------------------------

    async def _run_github_search(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        instruction:   str,
        context:       dict[str, Any],
    ) -> ToolResult:
        """
        Execute one github_search query — public repo/code search via the
        GitHub Search API. Single query only, no _MAX_WEB_QUERIES-style
        loop and no NewsAPI-style fallback tier (GitHub's Search API has no
        "miss vs. error" distinction worth a second provider). The query is
        context["web_search_queries"][0] when supplied, else
        _derive_github_query(instruction), which removes the "search
        github for …" wording web search's _derive_initial_query (used here
        until Phase B, 2026-12-11) left in.

        A typed owner/repo (see _extract_github_owner_repo) becomes a
        "repo:owner/name" query instead, for a repositories search with no
        explicit context["web_search_queries"] — an exact lookup that
        returns just that repo. GitHub answers a repo: qualifier naming a
        repo that doesn't exist (or is private) with HTTP 422, not an empty
        result, so that one failure is rewritten into a plain "no public
        repository" error the model can relay.
        """
        kind  = context.get("github_search_kind") or "repositories"
        owner_repo = (
            _extract_github_owner_repo(instruction)
            if kind == "repositories" and not context.get("web_search_queries")
            else None
        )
        # Remembered repo (Phase 1 of PLAN_remember_stated_repo.md): only
        # when nothing more specific applies; see _github_uses_remembered_repo.
        remembered = str(context.get("github_conversation_repo") or "")
        used_remembered = False
        own_note = ""
        # An earlier result the follow-up points at ("tell me more about the
        # second one" after a repo listing; Priority 3-earlier, Phase C of
        # PLAN_followups_and_history.md): that repo, exactly.
        earlier_pin = str(context.get("github_earlier_repo") or "")
        if owner_repo is None and kind == "repositories" and "/" in earlier_pin:
            p_owner, _, p_repo = earlier_pin.partition("/")
            owner_repo = (p_owner, p_repo, earlier_pin)
            own_note = _repo_note(earlier_pin, _NOTE_EARLIER)
        if (
            owner_repo is None
            and kind == "repositories"
            and not context.get("web_search_queries")
            and "/" in remembered
            and _github_uses_remembered_repo(instruction, remembered, "github_search")
        ):
            r_owner, _, r_repo = remembered.partition("/")
            owner_repo = (r_owner, r_repo, remembered)
            used_remembered = True
        # Phase C: a bare name matching the one repo an earlier result
        # linked to ("Look up the skillworld repo" after the Show HN story
        # linking Hitendra1632/skillworld). Pointing back ("the … repo")
        # makes it the exact lookup; otherwise it just goes first.
        earlier_repo = None
        if (
            owner_repo is None
            and kind == "repositories"
            and not context.get("web_search_queries")
            and context.get("earlier_results")
        ):
            earlier_repo = find_repo_ref(context["earlier_results"], _derive_github_query(instruction))
            if earlier_repo and refers_back(instruction):
                e_owner, _, e_repo = earlier_repo.partition("/")
                owner_repo = (e_owner, e_repo, earlier_repo)
                own_note = _repo_note(earlier_repo, _NOTE_EARLIER)
                earlier_repo = None
        known_repos = _github_known_repos(context)
        if (
            owner_repo is None
            and kind == "repositories"
            and not context.get("web_search_queries")
            and _GITHUB_OWN_REPO_MENTION_RE.search(instruction)
            and not _github_subject_words(instruction)
        ):
            # "search my repo" with nothing remembered (Phase 3): the user's
            # one watched/pinned repo; several → ask which; none → the
            # normal search below, whose miss is reported honestly.
            owned = _github_owned_known_repos(known_repos, context.get("github_login"))
            if len(owned) == 1:
                o_owner, _, o_repo = owned[0].partition("/")
                owner_repo = (o_owner, o_repo, owned[0])
                own_note = _repo_note(owned[0], _NOTE_OWNED)
            elif len(owned) > 1:
                return ToolResult(
                    tool_name  = "github_search",
                    parameters = f"query={instruction[:60]!r} kind={kind!r}",
                    result     = _own_repo_unknown_text(instruction.strip()[:60], owned).replace(
                        "github_release", "github_search", 1,
                    ),
                    success    = False,
                )
        if (
            owner_repo is None
            and earlier_repo is None
            and kind == "repositories"
            and not context.get("web_search_queries")
            and "/" not in remembered
            and _github_points_back(instruction)
        ):
            return ToolResult(
                tool_name  = "github_search",
                parameters = f"query={instruction[:60]!r} kind={kind!r}",
                result     = _github_no_repo_to_point_at_text(instruction),
                success    = False,
            )
        if owner_repo is None:
            query = (
                context["web_search_queries"][0]
                if context.get("web_search_queries")
                else _derive_github_query(instruction)
            )
            if not query.strip():
                # Nothing left to search for (Phase D of PLAN_followups_and_
                # history.md): ask, rather than search the sentence.
                return ToolResult(
                    tool_name  = "github_search",
                    parameters = f"query={instruction[:60]!r} kind={kind!r}",
                    result     = (
                        _github_no_repo_to_point_at_text(instruction)
                        if _github_points_back(instruction)
                        else _github_nothing_to_search_text(instruction)
                    ),
                    success    = False,
                )
            result = await self._execute_github_search_query(session, connect_error, query, kind)
            if kind == "repositories":
                result = await self._github_relevance_check(session, connect_error, result, query)
            known_match = (
                _github_known_repo_for_name(query, known_repos)
                if kind == "repositories" and not context.get("web_search_queries")
                else None
            )
            if known_match is not None:
                result = await self._put_known_repo_first(
                    session, connect_error, result, known_match,
                )
            elif earlier_repo is not None:
                result = await self._put_known_repo_first(
                    session, connect_error, result, earlier_repo, why=_NOTE_EARLIER,
                )
            # A bare-name search confirms its top hit only when that repo's
            # name is exactly what was searched ("Ollama" -> ollama/ollama;
            # not "Localist" -> clips/metameric). Without this, "Search
            # GitHub for Ollama" then "read me the release notes" used an
            # older confirmed repo (live check, 2026-12-11).
            if result.success and kind == "repositories":
                top = self._extract_owner_repo_from_search_result(result.result)
                if top is not None and _github_name_matches(query, top[1]):
                    context["github_confirmed_repo"] = f"{top[0]}/{top[1]}"
            if (
                not result.success
                and "/" in remembered
                and (result.result or "").startswith(_GITHUB_SEARCH_MISS_PREFIX)
            ):
                result = replace(result, result=result.result + _github_remembered_hint(remembered))
            return result

        owner, repo, _ = owner_repo
        query  = f"repo:{owner}/{repo}"
        result = await self._execute_github_search_query(session, connect_error, query, kind)
        if not result.success and "422" in (result.result or ""):
            result = replace(
                result,
                result = (
                    f"ERROR: github_search — no public GitHub repository named "
                    f"{owner}/{repo} (it doesn't exist, or it's private)"
                ),
            )
        if result.success:
            # An exact repo: hit confirms the repo (Phase 2 of PLAN_remember_
            # stated_repo.md); controller_agent logs it with this turn.
            context["github_confirmed_repo"] = f"{owner}/{repo}"
        if used_remembered and result.success:
            result = replace(result, result=_repo_note(f"{owner}/{repo}", _NOTE_REMEMBERED) + result.result)
        elif own_note and result.success:
            result = replace(result, result=own_note + result.result)
        return result

    async def _github_relevance_check(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        result:        ToolResult,
        query:         str,
    ) -> ToolResult:
        """
        Phase B of PLAN_tool_fetch_targeting.md: a bare-name repo search
        whose hits *all* fail to mention what was searched (name,
        description or URL) is treated as a miss. GitHub also matches on
        README text we can't see, so a mix is left alone; one search where
        nothing is on topic is retried with the key terms alone
        ("Skillworld launch tracker" -> "Skillworld"), then reported as a
        miss naming the query.
        """
        blocks = result_blocks(result.result) if result.success else []
        if not blocks or any(mentions_subject(b, query) for b in blocks):
            return result
        retry_query = narrower_query(query)
        logger.info(
            "MCPToolDispatcher: github_search hits for query=%r are all off-topic%s.",
            query, f" — retrying with {retry_query!r}" if retry_query else "",
        )
        if retry_query:
            retry = await self._execute_github_search_query(
                session, connect_error, retry_query, "repositories",
            )
            retry_blocks = result_blocks(retry.result) if retry.success else []
            if any(mentions_subject(b, retry_query) for b in retry_blocks):
                return replace(retry, parameters=f"{retry.parameters} retry_of={query!r}")
        return replace(
            result,
            result  = _github_search_miss_text(query, "repositories").replace(
                "Tell the user", "(The closest hits were about something else.) Tell the user", 1,
            ),
            success = False,
        )

    async def _put_known_repo_first(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        result:        ToolResult,
        known:         str,
        why:           str = "",
    ) -> ToolResult:
        """
        A bare-name search whose name is exactly one of the user's watched
        or pinned repos (Phase 3 of PLAN_remember_stated_repo.md): that repo
        goes first, the other hits stay. Nothing changes when it's already
        the top hit. Otherwise one repo: lookup fetches its entry, which
        replaces any lower copy of it. If that lookup fails (private, gone),
        the search result is returned unchanged.
        """
        top = self._extract_owner_repo_from_search_result(result.result) if result.success else None
        if top is not None and f"{top[0]}/{top[1]}".lower() == known.lower():
            return result
        exact = await self._execute_github_search_query(
            session, connect_error, f"repo:{known}", "repositories",
        )
        if not exact.success:
            return result
        marker = f"[https://github.com/{known}]".lower()
        others = [
            block for block in (result.result.split("\n\n") if result.success else [])
            if marker not in block.lower()
        ]
        merged = "\n\n".join([exact.result, *others])
        return replace(
            result,
            result  = _repo_note(known, why or _NOTE_KNOWN) + merged,
            success = True,
        )

    async def _execute_github_search_query(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        query:         str,
        kind:          str = "repositories",
    ) -> ToolResult:
        """
        Run one github_search call and wrap the result as a ToolResult.
        Split out from _run_github_search so _run_github_release() can
        reuse this same single-call path to resolve a bare repo name (e.g.
        "oMLX") to a concrete owner/repo before fetching a release — same
        "extracted, reusable single-query helper" shape
        _execute_web_search_query()/_execute_news_search_query() already
        established.
        """
        params_str = f"query={query!r} kind={kind!r}"

        if session is None:
            return ToolResult(
                tool_name  = "github_search",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {connect_error}",
                success    = False,
            )

        try:
            text, is_error = await self._call_mcp_tool(
                session, "github_search", {"query": query, "kind": kind}
            )
        except Exception as exc:
            logger.warning(
                "MCPToolDispatcher: localist-mcp unreachable for github_search query=%r: %s",
                query, exc,
            )
            return ToolResult(
                tool_name  = "github_search",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {exc}",
                success    = False,
            )

        if is_error:
            return ToolResult(
                tool_name  = "github_search",
                parameters = params_str,
                result     = _normalize_mcp_error_text(text),
                success    = False,
            )

        try:
            data = json.loads(text)
        except Exception as exc:
            return ToolResult(
                tool_name  = "github_search",
                parameters = params_str,
                result     = f"ERROR: failed to parse github_search response — {exc}",
                success    = False,
            )

        if data.get("is_miss", False):
            # Phase C (github query fixes, 2026-12-11): a miss used to be
            # result="", which controller_agent drops from both Slot 5 and
            # Slot 5a ([TOOL FAILED] only takes "ERROR:" text), so the model
            # never learned a search ran and invented a reason. Now it gets
            # the query and what to do next; the advice lives here rather
            # than in the system prompt, so it costs nothing on other turns.
            return ToolResult(
                tool_name  = "github_search",
                parameters = params_str,
                result     = _github_search_miss_text(query, kind),
                success    = False,
            )

        return ToolResult(
            tool_name  = "github_search",
            parameters = params_str,
            result     = data.get("result_text", ""),
            success    = True,
        )

    async def _run_github_read(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        instruction:   str,
        context:       dict[str, Any],
    ) -> ToolResult:
        """
        Read a public repo's README/file/directory listing. Scheduled by
        Planner after github_search on a P3-github turn with read intent
        (Phase D of PLAN_tool_fetch_targeting.md), or by a caller that pins
        context["github_repo"] ("owner/repo"). The repo is the pin, else
        the one github_search confirmed in this dispatch, else a typed
        owner/repo; with none, nothing is read and the model is told to ask
        which repo. The path is context["github_path"], else a file or
        folder named in the message (_derive_github_read_path), else the
        README.
        """
        # Which repo (Phase D of PLAN_tool_fetch_targeting.md): a caller pin
        # wins; then the repo github_search confirmed earlier in this same
        # dispatch (an exact repo: hit, or a bare-name search whose top hit
        # has exactly that name); then an owner/repo typed in the message.
        # A search that found several unrelated repos confirms none, so
        # nothing is read rather than guessing.
        typed = _extract_github_owner_repo(instruction)
        pinned = str(context.get("github_repo") or "")
        if "/" in pinned:
            repo_spec = pinned
        elif "/" in str(context.get("github_confirmed_repo") or ""):
            repo_spec = str(context["github_confirmed_repo"])
        elif typed is not None:
            repo_spec = f"{typed[0]}/{typed[1]}"
        else:
            repo_spec = ""
        path = context.get("github_path") or (
            None if "/" in pinned else _derive_github_read_path(instruction, typed[2] if typed else None)
        )
        params_str = f"repo={repo_spec!r} path={path!r}"

        if "/" not in repo_spec:
            return ToolResult(
                tool_name  = "github_read",
                parameters = params_str,
                result     = (
                    f"{_GITHUB_READ_UNRESOLVED_PREFIX}: the request doesn't pin down one "
                    f"GitHub repository (no owner/repo was given and the search didn't find "
                    f"a repo with exactly that name). Show the user the repositories the "
                    f"search found, if any, and ask which owner/repo to read. Don't describe "
                    f"a README or file you haven't been given."
                ),
                success    = False,
            )

        owner, _, repo = repo_spec.partition("/")

        if session is None:
            return ToolResult(
                tool_name  = "github_read",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {connect_error}",
                success    = False,
            )

        arguments: dict[str, Any] = {"owner": owner, "repo": repo}
        if path:
            arguments["path"] = path

        try:
            text, is_error = await self._call_mcp_tool(session, "github_read", arguments)
        except Exception as exc:
            logger.warning(
                "MCPToolDispatcher: localist-mcp unreachable for github_read repo=%r path=%r: %s",
                repo_spec, path, exc,
            )
            return ToolResult(
                tool_name  = "github_read",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {exc}",
                success    = False,
            )

        if is_error:
            return ToolResult(
                tool_name  = "github_read",
                parameters = params_str,
                result     = _normalize_mcp_error_text(text),
                success    = False,
            )

        try:
            data = json.loads(text)
        except Exception as exc:
            return ToolResult(
                tool_name  = "github_read",
                parameters = params_str,
                result     = f"ERROR: failed to parse github_read response — {exc}",
                success    = False,
            )

        # A label so the model knows what it's reading, and that the text
        # may be cut short. The repo now counts as confirmed for this
        # conversation (logged by controller_agent, PLAN_remember_stated_repo).
        content = data.get("content", "")
        if data.get("kind") == "directory":
            label = f"Folder listing of {path or '/'} in {owner}/{repo}"
        elif path:
            label = f"Contents of {path} in {owner}/{repo}"
        else:
            label = f"README of {owner}/{repo}"
        if data.get("truncated"):
            label += " (cut short — only the beginning is shown)"
        context["github_confirmed_repo"] = f"{owner}/{repo}"
        return ToolResult(
            tool_name  = "github_read",
            parameters = params_str,
            result     = f"{label} [https://github.com/{owner}/{repo}]:\n{content}",
            success    = True,
        )

    def _derive_github_release_tag(self, instruction: str, context: dict[str, Any]) -> str | None:
        """context["github_tag"] wins if supplied; otherwise the first
        version-shaped token in the instruction (see _GITHUB_VERSION_RE).
        None means "latest release" — github_release()'s own default."""
        explicit = context.get("github_tag")
        if explicit:
            return explicit
        match = _GITHUB_VERSION_RE.search(instruction)
        return match.group(0) if match else None

    def _derive_github_release_query(self, instruction: str) -> str:
        """
        Derive a repo-name search query from a release-shaped instruction
        with no explicit context["github_repo"] pin. Two strategies, see
        _GITHUB_RELEASE_SUBJECT_RE's module comment for both:

          1. "release notes/changelog FOR/OF X" (name trails the marker)
             -> subject_match captures "X" directly, used as-is.
          2. "fetch the X 0.5.3 release notes ..." (name precedes the
             marker) -> truncate before the earliest marker/version match,
             strip filler.
        """
        # Phase B (2026-12-11): both strategies run on the instruction with
        # its "GitHub" wording and follow-on clause removed first, so
        # "Search Github for X and read me the release notes." derives "X"
        # (it used to derive "Search Github for X and read me the"). The
        # subject rule also gets one try on the original text, because a
        # cut follow-on clause can be where the name was ("compare the
        # release notes and show me what changed in ollama").
        original = instruction
        instruction = _strip_github_framing(instruction) or instruction

        for text in (instruction, original):
            subject_match = _GITHUB_RELEASE_SUBJECT_RE.search(text.strip())
            if subject_match:
                return subject_match.group(1).strip()[:120]

        marker_match  = _GITHUB_RELEASE_MARKER_RE.search(instruction)
        version_match = _GITHUB_VERSION_RE.search(instruction)
        cut_points = [m.start() for m in (marker_match, version_match) if m]
        candidate = instruction[:min(cut_points)] if cut_points else instruction

        # Deliberately lstrip() only, not strip() — a filler prefix like
        # "fetch the " carries its own trailing space, and pre-stripping
        # the candidate's trailing space made that exact (longer, more
        # complete) prefix fail to match, silently falling through to a
        # shorter one ("fetch ") that left a dangling "the" behind as the
        # whole "query" (caught live, 2026-07-29: "fetch the release notes
        # for cli/cli" derived "the" instead of falling back to the full
        # instruction). Trailing whitespace is trimmed at the very end
        # instead, after all stripping is done.
        stripped = candidate.lstrip()
        for filler in _GITHUB_RELEASE_FILLER_PREFIXES:
            if stripped.lower().startswith(filler):
                stripped = stripped[len(filler):]
                break
        # \b\s* (not \s+) so a leftover bare article with nothing after it
        # ("the" alone) is still stripped, not just one followed by more text.
        stripped = re.sub(r"^\s*(the|a|an)\b\s*", "", stripped, flags=re.IGNORECASE)
        stripped = stripped.strip()
        return stripped[:120] or instruction.strip()[:120]

    def _extract_owner_repo_from_search_result(self, result_text: str) -> tuple[str, str] | None:
        """
        Pulls the top hit's owner/repo out of a github_search ToolResult's
        formatted text via the first *bracketed* URL specifically (see
        _GITHUB_SEARCH_BRACKETED_URL_RE — deliberately not _URL_RE, which
        would also match an unrelated URL embedded in a hit's own
        description/summary text if one appears earlier in the string).
        Returns None if no bracketed URL is found or it doesn't have at
        least two path segments.
        """
        match = _GITHUB_SEARCH_BRACKETED_URL_RE.search(result_text)
        if not match:
            return None
        parts = urlparse(match.group(1)).path.strip("/").split("/")
        if len(parts) < 2 or not parts[0] or not parts[1]:
            return None
        return parts[0], parts[1]

    async def _run_github_release(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        instruction:   str,
        context:       dict[str, Any],
    ) -> list[ToolResult]:
        """
        Fetch one release's notes — the latest release, or a specific
        tagged one when the instruction (or context["github_tag"]) names
        a version.

        Unlike github_search/github_read, this is a two-step chain when
        no explicit context["github_repo"] pin is supplied: a
        github_search call first resolves a bare project name (e.g.
        "oMLX") to a concrete owner/repo from its top hit, then
        github_release fetches that repo's release. Same "search, then
        fetch a specific record off the top hit" shape
        _enrich_top_result() already established for web_search/
        news_search — both ToolResults are returned (not just the
        winner), stamped with a shared workflow_id, mirroring that
        convention. The search step is skipped entirely, and only the
        release ToolResult is returned (no workflow_id), when the repo is
        already known: a context["github_repo"] pin (the Watch Feed card
        sets one, PreviewsPanel.svelte), or else an owner/repo typed in the
        instruction itself (_extract_github_owner_repo, Phase A of the
        github query fixes, 2026-12-11). The typed token is removed before
        the version tag is read from the instruction, so digits inside a
        repo name can never become the tag.
        """
        repo_spec = context.get("github_repo") or ""
        typed = None if "/" in repo_spec else _extract_github_owner_repo(instruction)
        tag_source = instruction.replace(typed[2], " ", 1) if typed else instruction
        tag = self._derive_github_release_tag(tag_source, context)
        search_result: ToolResult | None = None
        # Remembered repo (Phase 1 of PLAN_remember_stated_repo.md): after a
        # Feed pin and a typed repo, before any search or the own-repo guard.
        remembered = str(context.get("github_conversation_repo") or "")
        used_remembered = (
            "/" not in repo_spec
            and typed is None
            and "/" in remembered
            and _github_uses_remembered_repo(instruction, remembered, "github_release")
        )

        known_repos = _github_known_repos(context)
        note = _repo_note(remembered, _NOTE_REMEMBERED) if used_remembered else ""
        query = ""
        resolved_without_search = True

        if "/" in repo_spec:
            owner, _, repo = repo_spec.partition("/")
        elif typed is not None:
            owner, repo, _ = typed
        elif used_remembered:
            owner, _, repo = remembered.partition("/")
        else:
            query = self._derive_github_release_query(instruction)
            known_match = _github_known_repo_for_name(query, known_repos)
            if _GITHUB_OWN_REPO_QUERY_RE.match(query):
                # "my public-beta repo" names the user's own repo. Searching
                # it resolved a stranger's repo live (2026-12-11), so it is
                # never searched: use the user's one watched/pinned repo
                # (Phase 3 of PLAN_remember_stated_repo.md), else ask.
                owned = _github_owned_known_repos(known_repos, context.get("github_login"))
                if len(owned) != 1:
                    return [ToolResult(
                        tool_name  = "github_release",
                        parameters = f"query={query!r} tag={tag!r}",
                        result     = _own_repo_unknown_text(query, owned),
                        success    = False,
                    )]
                owner, _, repo = owned[0].partition("/")
                note = _repo_note(owned[0], _NOTE_OWNED)
            elif known_match is not None:
                # A bare name that is exactly one watched/pinned repo's name:
                # that repo, not whatever tops a search (Phase 3).
                owner, _, repo = known_match.partition("/")
                note = _repo_note(known_match, _NOTE_KNOWN)
            else:
                resolved_without_search = False

        if not resolved_without_search:
            search_result = await self._execute_github_search_query(
                session, connect_error, query, "repositories"
            )
            if not search_result.success:
                # A miss gets its own wording (Phase C): the user asked for
                # release notes, so say no repo matched rather than relaying
                # a search error they never asked for. Network/HTTP errors
                # pass through as before.
                if (search_result.result or "").startswith(_GITHUB_SEARCH_MISS_PREFIX):
                    failure = (
                        f"ERROR: github_release — no GitHub repo matched {query!r}, so no "
                        f"release notes were fetched. Tell the user, and ask for the exact "
                        f"owner/repo name. Don't guess why."
                    )
                else:
                    failure = search_result.result or f"ERROR: could not resolve a repo for {query!r}"
                return [ToolResult(
                    tool_name  = "github_release",
                    parameters = f"query={query!r} tag={tag!r}",
                    result     = failure,
                    success    = False,
                )]

            resolved = self._extract_owner_repo_from_search_result(search_result.result)
            if resolved is None:
                return [search_result, ToolResult(
                    tool_name  = "github_release",
                    parameters = f"query={query!r} tag={tag!r}",
                    result     = f"ERROR: could not resolve owner/repo from github_search result for {query!r}",
                    success    = False,
                )]
            owner, repo = resolved

        params_str = f"owner={owner!r} repo={repo!r} tag={tag!r}"

        def _finish(release_result: ToolResult) -> list[ToolResult]:
            if release_result.success:
                # A fetched release confirms the repo, however it was found
                # (Phase 2); a bare-name search alone never does.
                context["github_confirmed_repo"] = f"{owner}/{repo}"
            if note and release_result.success:
                release_result = replace(
                    release_result,
                    result = note + release_result.result,
                )
            if search_result is None:
                return [release_result]
            workflow_id = str(uuid.uuid4())
            return [
                replace(search_result, workflow_id=workflow_id),
                replace(release_result, workflow_id=workflow_id),
            ]

        if session is None:
            return _finish(ToolResult(
                tool_name  = "github_release",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {connect_error}",
                success    = False,
            ))

        arguments: dict[str, Any] = {"owner": owner, "repo": repo}
        if tag:
            arguments["tag"] = tag

        try:
            text, is_error = await self._call_mcp_tool(session, "github_release", arguments)
        except Exception as exc:
            logger.warning(
                "MCPToolDispatcher: localist-mcp unreachable for github_release "
                "owner=%r repo=%r tag=%r: %s",
                owner, repo, tag, exc,
            )
            return _finish(ToolResult(
                tool_name  = "github_release",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {exc}",
                success    = False,
            ))

        if is_error:
            return _finish(ToolResult(
                tool_name  = "github_release",
                parameters = params_str,
                result     = _normalize_mcp_error_text(text),
                success    = False,
            ))

        try:
            data = json.loads(text)
        except Exception as exc:
            return _finish(ToolResult(
                tool_name  = "github_release",
                parameters = params_str,
                result     = f"ERROR: failed to parse github_release response — {exc}",
                success    = False,
            ))

        header = f"{owner}/{repo} {data.get('name') or data.get('tag_name', '')} — {data.get('published_at', '')}"
        result_text = f"{header}\n{data.get('body', '')}\n[{data.get('html_url', '')}]"

        return _finish(ToolResult(
            tool_name  = "github_release",
            parameters = params_str,
            result     = result_text,
            success    = True,
        ))

    # -----------------------------------------------------------------------
    # hacker_news_search — served by localist-mcp
    # -----------------------------------------------------------------------

    async def _run_hacker_news_search(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        instruction:   str,
        context:       dict[str, Any],
    ) -> ToolResult:
        """
        Execute one hacker_news_search query — Hacker News story/discussion
        search via Algolia's HN Search API. Single query only, same
        "no NewsAPI-style fallback tier" shape as github_search (Algolia's
        HN Search API has no "miss vs. error" distinction worth a second
        provider) — reuses the same query resolution web_search/
        news_search/github_search already use via _derive_initial_query.

        context["hn_story_url"], when supplied (the Live Feed panel's
        "Ask about this" button on a Hacker News story), pins the result to
        that one already-known story — same caller-supplied-pin convention
        as news_search's context["news_article_url"]. The panel also sends
        the story title as context["web_search_queries"][0], which is the
        search text (see _derive_hacker_news_query).

        A miss (no matching story) is a failed result with a plain reason,
        so the [TOOL FAILED] slot tells the model nothing was found rather
        than handing it an empty failure it narrated as "I will search…".
        """
        # Phase C of PLAN_tool_fetch_targeting.md: "the Skillworld Hacker
        # News article" names a story an earlier result already listed.
        # Search its exact title, pinned to its link; if that finds nothing
        # the normal search below runs.
        earlier = self._earlier_story_ref(instruction, context, hacker_news=True)
        if earlier is not None:
            pinned_ctx = {
                **{k: v for k, v in context.items() if k != "earlier_results"},
                "web_search_queries": [earlier["title"]],
                "hn_story_url": earlier["url"],
            }
            story_id = hn_story_id(earlier["url"])
            if story_id:
                pinned_ctx["hn_story_id"] = story_id
            from_earlier = await self._run_hacker_news_search(
                session, connect_error, instruction, pinned_ctx,
            )
            if from_earlier.success:
                return replace(
                    from_earlier,
                    parameters = f"{from_earlier.parameters}, from_earlier_result=True",
                    result     = _earlier_note(earlier) + from_earlier.result,
                )
            logger.info(
                "MCPToolDispatcher: earlier-result HN lookup for %r found nothing — normal search.",
                earlier["title"],
            )

        query = self._derive_hacker_news_query(instruction, context)
        story_url = context.get("hn_story_url") or None
        # context["hn_story_id"] (2026-12-03): the Live Feed story's Hacker
        # News id. The tool reads that exact story first, so a story renamed
        # since the feed's last refresh is still found; the title search is
        # the fallback. Digits only — anything else is ignored.
        story_id = str(context.get("hn_story_id") or "").strip()
        story_id = story_id if story_id.isdigit() else None
        params_str = f"query={query!r}"
        if story_url:
            params_str += f", url={story_url!r}"
        if story_id:
            params_str += f", story_id={story_id!r}"

        if session is None:
            return ToolResult(
                tool_name  = "hacker_news_search",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {connect_error}",
                success    = False,
            )

        tool_args: dict[str, Any] = {"query": query}
        if story_url:
            tool_args["url"] = story_url
        if story_id:
            tool_args["story_id"] = story_id

        try:
            text, is_error = await self._call_mcp_tool(
                session, "hacker_news_search", tool_args
            )
        except Exception as exc:
            logger.warning(
                "MCPToolDispatcher: localist-mcp unreachable for hacker_news_search query=%r: %s",
                query, exc,
            )
            return ToolResult(
                tool_name  = "hacker_news_search",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {exc}",
                success    = False,
            )

        if is_error:
            return ToolResult(
                tool_name  = "hacker_news_search",
                parameters = params_str,
                result     = _normalize_mcp_error_text(text),
                success    = False,
            )

        try:
            data = json.loads(text)
        except Exception as exc:
            return ToolResult(
                tool_name  = "hacker_news_search",
                parameters = params_str,
                result     = f"ERROR: failed to parse hacker_news_search response — {exc}",
                success    = False,
            )

        if data.get("is_miss", False):
            return ToolResult(
                tool_name  = "hacker_news_search",
                parameters = params_str,
                result     = _hn_miss_text(query),
                success    = False,
            )

        result_text = data.get("result_text", "")
        # Relevance check (Phase B of PLAN_tool_fetch_targeting.md): a
        # story pinned by the Live Feed is the user's own pick, and an empty
        # query is the front page; anything else keeps only stories that
        # mention what was searched. All off-topic → one retry with the key
        # terms alone, then an honest miss. On 2026-12-18 "Small world
        # Health…" was the only hit for "me the Skillworld" and was handed
        # to the model as the Skillworld article.
        if query and not story_url and not story_id:
            kept = [b for b in result_blocks(result_text) if mentions_subject(b, query)]
            dropped = len(result_blocks(result_text)) - len(kept)
            retry_query = narrower_query(query) if not kept else None
            if retry_query:
                try:
                    retry_text, retry_error = await self._call_mcp_tool(
                        session, "hacker_news_search", {"query": retry_query}
                    )
                    retry_data = {} if retry_error else json.loads(retry_text)
                except Exception as exc:
                    logger.debug("hacker_news_search: narrower retry failed (%s).", exc)
                    retry_data = {}
                kept = [
                    b for b in result_blocks(retry_data.get("result_text", ""))
                    if mentions_subject(b, retry_query)
                ]
                params_str += f", retry={retry_query!r}"
            if dropped:
                logger.info(
                    "MCPToolDispatcher: hacker_news_search dropped %d off-topic result(s) "
                    "for query=%r; kept=%d%s.",
                    dropped, query, len(kept),
                    f" (after retry {retry_query!r})" if retry_query else "",
                )
            if not kept:
                return ToolResult(
                    tool_name  = "hacker_news_search",
                    parameters = params_str,
                    result     = _hn_miss_text(query, off_topic=True),
                    success    = False,
                )
            result_text = "\n\n".join(kept)

        # A request for the discussion (Phase E of PLAN_followups_and_
        # history.md): stories with comments first; if none has any, look
        # once more for another submission of the same news that does, and
        # bring its top comments.
        if query and not story_url and not story_id and _HN_DISCUSSION_RE.search(instruction):
            blocks = result_blocks(result_text)
            discussed = [b for b in blocks if _hn_block_comments(b) > 0]
            if discussed:
                result_text = "\n\n".join(discussed + [b for b in blocks if b not in discussed])
            else:
                found = await self._hn_find_discussion(session, query)
                if found is not None:
                    found_block, found_text, found_query = found
                    params_str += f", discussion_retry={found_query!r}"
                    # Only the story with the discussion: live, with both
                    # listed, the 12B still answered with the 0-comment one,
                    # and "that story" next turn had two to choose from.
                    names = "; ".join(f'"{_hn_block_title(b)}"' for b in blocks[:2])
                    result_text = (
                        f"(The closest match{'es' if len(blocks) > 1 else ''}, {names}, "
                        f"{'have' if len(blocks) > 1 else 'has'} no comments on Hacker News. The discussion "
                        f"is on another submission of the same news, below.)\n\n{found_text}"
                    )
            result_text = _HN_DISCUSSION_HINT + result_text

        return ToolResult(
            tool_name  = "hacker_news_search",
            parameters = params_str,
            result     = result_text,
            success    = True,
        )

    async def _hn_find_discussion(
        self, session: ClientSession | None, query: str,
    ) -> tuple[str, str, str] | None:
        """For a discussion request whose matching stories have no comments
        (Phase E of PLAN_followups_and_history.md): up to
        _HN_DISCUSSION_RETRIES narrower searches (_hn_discussion_queries)
        for a story that has comments and whose title still matches
        (_hn_discussion_match), best match then most comments; then that
        story by id, with its top comments. (block, story text, query) or
        None. Never raises."""
        best: tuple[int, int, str, str] | None = None
        for narrower in _hn_discussion_queries(query):
            try:
                text, is_error = await self._call_mcp_tool(session, "hacker_news_search", {"query": narrower})
                data = {} if is_error else json.loads(text)
            except Exception as exc:
                logger.debug("hacker_news_search: discussion retry %r failed (%s).", narrower, exc)
                continue
            for block in result_blocks(data.get("result_text", "")):
                comments = _hn_block_comments(block)
                matched = _hn_discussion_match(block, query)
                if comments > 0 and matched and (best is None or (matched, comments) > best[:2]):
                    best = (matched, comments, block, narrower)
            if best is not None:
                break
        if best is None:
            return None
        _, _, block, narrower = best
        story_id = hn_story_id(block)
        if story_id is None:
            return block, block, narrower
        try:
            text, is_error = await self._call_mcp_tool(
                session, "hacker_news_search", {"query": _hn_block_title(block), "story_id": story_id},
            )
            story_text = "" if is_error else str(json.loads(text).get("result_text") or "")
        except Exception as exc:
            logger.debug("hacker_news_search: discussion story %s failed (%s).", story_id, exc)
            story_text = ""
        logger.info(
            "MCPToolDispatcher: hacker_news_search found a discussion for %r via %r: item %s.",
            query, narrower, story_id,
        )
        return block, story_text or block, narrower

    # -----------------------------------------------------------------------
    # list_files — served by localist-mcp (2026-12-08)
    # -----------------------------------------------------------------------

    async def _run_list_files(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        instruction:   str,
        context:       dict[str, Any],
    ) -> ToolResult:
        """
        List the user's wiki / raw / generated folders via localist-mcp's
        list_files tool. context["list_files_kinds"] picks the folders (the
        router sets it); absent or empty means all three. The tool takes
        folder kinds only, never a path.

        The result is plain text for Slot 5 (_format_file_listing): one block
        per folder, an empty folder said in words, long lists cut off at a
        line boundary. On 2026-12-07 "list the files in my wiki" got a
        made-up answer because nothing listed the folder; an explicit
        "no files" line matters as much as the names.
        """
        kinds = [str(k) for k in (context.get("list_files_kinds") or [])]
        params_str = f"kinds={kinds!r}" if kinds else "kinds=all"

        if session is None:
            return ToolResult(
                tool_name  = "list_files",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {connect_error}",
                success    = False,
            )

        tool_args: dict[str, Any] = {"kinds": kinds} if kinds else {}
        try:
            text, is_error = await self._call_mcp_tool(session, "list_files", tool_args)
        except Exception as exc:
            logger.warning(
                "MCPToolDispatcher: localist-mcp unreachable for list_files kinds=%r: %s",
                kinds, exc,
            )
            return ToolResult(
                tool_name  = "list_files",
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {exc}",
                success    = False,
            )

        if is_error:
            return ToolResult(
                tool_name  = "list_files",
                parameters = params_str,
                result     = _normalize_mcp_error_text(text),
                success    = False,
            )

        try:
            data = json.loads(text)
            result_text = _format_file_listing(data)
        except Exception as exc:
            return ToolResult(
                tool_name  = "list_files",
                parameters = params_str,
                result     = f"ERROR: failed to parse list_files response — {exc}",
                success    = False,
            )

        return ToolResult(
            tool_name  = "list_files",
            parameters = params_str,
            result     = result_text,
            success    = True,
        )

    # -----------------------------------------------------------------------
    # wikipedia_search — served by localist-mcp (§14.21)
    # -----------------------------------------------------------------------

    @staticmethod
    def _derive_hacker_news_query(instruction: str, context: dict[str, Any]) -> str:
        """
        The text to search Hacker News for. context["web_search_queries"][0]
        wins when a caller supplies one (the Live Feed panel sends the story
        title); otherwise the instruction minus a leading slash command,
        every Hacker News framing phrase, leading filler and edge
        punctuation. Returns "" when nothing is left ("what's on hacker
        news"), which hacker_news_search treats as "today's front page".
        """
        raw_queries: list[str] = context.get("web_search_queries") or []
        explicit = (raw_queries[0] if raw_queries else "").strip()
        if explicit:
            return explicit[:200]

        # A quoted title of 3+ words is the story itself (Phase A of
        # PLAN_tool_fetch_targeting.md).
        title = quoted_title(instruction)
        if title:
            return title[:200]
        hn_title = _HN_TITLE_IN_REQUEST_RE.search(instruction)
        if hn_title:
            return hn_title.group(0).strip(" \t\n,.;:!?-—\"'“”")[:200]

        text = _LEADING_SLASH_COMMAND_RE.sub(" ", instruction)
        for pattern in _HACKER_NEWS_FRAMING_RES:
            text = pattern.sub(" ", text)
        text = re.sub(r"\s+", " ", text).strip(" \t\n,.;:!?-—\"'“”")
        # Shared request cleanup (Phase A): "Find me the Skillworld" was
        # searched as "me the Skillworld" on 2026-12-18, because this list
        # knew "find" but not the "me the" after it. Two passes, since
        # each step can expose the other's words ("the latest about …").
        for _ in range(2):
            text = strip_request_framing(text)
            text = _HACKER_NEWS_LEADING_FILLER_RE.sub("", text).strip(" ,.;:!?-—\"'“”")
            text = _HACKER_NEWS_TRAILING_NOUN_RE.sub("", text).strip(" ,.;:!?-—\"'“”")
        return text[:200]

    def _earlier_story_ref(
        self, instruction: str, context: dict[str, Any], *, hacker_news: bool = False,
    ) -> dict[str, str] | None:
        """The earlier result (context["earlier_results"], Phase C) a
        request points back at: only when it refers to one item ("the …
        article/story/post") and isn't already pinned by a caller, matched
        on the subject of the derived query."""
        refs = context.get("earlier_results") or []
        if not refs or not refers_back(instruction):
            return None
        if context.get("hn_story_url") or context.get("hn_story_id") or context.get("web_search_queries"):
            return None
        query = (
            self._derive_hacker_news_query(instruction, context) if hacker_news
            else self._derive_news_query(instruction, context)
        )
        return find_story_ref(
            refs, query, hacker_news=hacker_news, quoted=quoted_title(instruction) is not None,
        )

    @staticmethod
    def _derive_news_query(instruction: str, context: dict[str, Any]) -> str:
        """
        The text to search news for (Phase A of PLAN_tool_fetch_targeting.md).
        context["web_search_queries"][0] wins (the Live Feed sends the
        headline); then a quoted title of 3+ words; then the instruction
        minus news framing (_NEWS_FRAMING_RES) and request wording
        (strip_request_framing). When only framing was there ("get me the
        top headlines"), the old _WEB_SEARCH_FILLER_PREFIXES derivation is
        used, as before, since NewsAPI's /everything needs some query.

          "What top stories is TechCrunch running right now?" -> "TechCrunch"
          "latest news on the Fed rate decision"              -> "Fed rate decision"
          "what's happening with Tesla"                       -> "Tesla"
        """
        raw_queries: list[str] = context.get("web_search_queries") or []
        if raw_queries and raw_queries[0].strip():
            return raw_queries[0][:120]
        title = quoted_title(instruction)
        if title:
            return title[:120]

        text = _LEADING_SLASH_COMMAND_RE.sub(" ", normalize_apostrophes(instruction)).strip()
        text = _PREAMBLE_ONLY_RE.sub("", text)
        outlet = _NEWS_FRAMING_RES[0].match(text)
        if outlet:
            text = outlet.group(1)
        else:
            reporting = _NEWS_OUTLET_REPORTING_RE.match(text)
            if reporting:
                # A known outlet is searched by its domain (news_targets),
                # so only the topic is left; an unknown one stays in the
                # query ("Semafor Nvidia"). Phase I: keeping "The Verge" in
                # the text lost "The" to the article strip below, and
                # "Verge" then counted as the topic.
                source, topic = reporting.group(1), reporting.group(2)
                text = topic if find_outlet(source) is not None else f"{source} {topic}"
        for pattern in _NEWS_FRAMING_RES[1:]:
            text = pattern.sub(" ", text)
        text = strip_request_framing(re.sub(r"\s+", " ", text))
        text = _NEWS_LEADING_LEFTOVER_RE.sub("", text).strip(" ,.;:!?-—\"'“”")
        if text:
            return text[:120]

        derived = _LEADING_SLASH_COMMAND_RE.sub("", instruction).strip()
        for filler in _WEB_SEARCH_FILLER_PREFIXES:
            if derived.lower().startswith(filler):
                derived = derived[len(filler):]
                break
        return derived[:120]

    @staticmethod
    def _derive_wikipedia_query(instruction: str, context: dict[str, Any]) -> str:
        """
        The topic to search Wikipedia for. context["wikipedia_query"] wins
        when a caller supplies one; otherwise the instruction minus a
        leading "/wikipedia", every "Wikipedia" framing phrase, leading
        filler ("tell me about", "who was", ...) and edge punctuation.
        Returns "" when nothing is left (a bare "/wikipedia").
        """
        explicit = (context.get("wikipedia_query") or "").strip()
        if explicit:
            return explicit[:200]

        text = _WIKIPEDIA_SLASH_RE.sub(" ", instruction)
        for pattern in _WIKIPEDIA_FRAMING_RES:
            text = pattern.sub(" ", text)
        text = re.sub(r"\s+", " ", text).strip(" \t\n,.;:!?-—\"'")
        text = _WIKIPEDIA_LEADING_FILLER_RE.sub("", text).strip(" ,.;:!?-—\"'")
        return text[:200]

    async def _run_wikipedia_search(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        instruction:   str,
        context:       dict[str, Any],
    ) -> list[ToolResult]:
        """
        Wikipedia lookup for an instruction that names Wikipedia (Planner
        P3-wikipedia) or starts with "/wikipedia" (P0).

          1. wikipedia_search on the derived topic.
          2. Hit: when the best match is an article (not a disambiguation
             page), wikipedia_read it and append the body + cited sources
             as a second result — the same "search, then read the top hit"
             shape as web_search's enrichment. A failed read keeps the
             search result alone.
          3. Miss, tool error, or localist-mcp unreachable: fall back to
             web_search on the same topic, retagged
             tool_name="wikipedia_search:web_fallback" (provenance, same
             convention as news_search:brave_fallback), with the usual
             enrichment. The failed Wikipedia result is returned too, so
             the model is told Wikipedia had nothing and the answer comes
             from the web.

        Every result is returned (not just the winner); a workflow_id is
        stamped when more than one is.
        """
        query = self._derive_wikipedia_query(instruction, context)
        if not query:
            return [ToolResult(
                tool_name  = "wikipedia_search",
                parameters = "query=''",
                result     = "ERROR: no topic given — ask e.g. '/wikipedia the transistor'.",
                success    = False,
            )]

        params_str = f"query={query!r}"
        results: list[ToolResult] = []
        search_result = await self._call_wikipedia_tool(
            session, connect_error, "wikipedia_search", {"query": query}, params_str,
        )

        data: dict[str, Any] | None = None
        if isinstance(search_result, dict):
            data = search_result
            best = data.get("best_match") or {}
            # Full-text search returns *something* for most queries: on
            # 2026-12-20 "Tracebit" read "Kung Fu Hustle". The best match
            # counts only if its title or intro mentions the subject (a
            # redirect such as JFK still does, in the intro).
            unrelated = (
                not data.get("is_miss", False) and best and not best.get("disambiguation")
                and not mentions_subject(f"{best.get('title', '')} {best.get('summary', '')}", query)
            )
            if unrelated:
                logger.info(
                    "MCPToolDispatcher: wikipedia_search best match %r doesn't mention %r — "
                    "treated as a miss.", best.get("title"), query,
                )
            if data.get("is_miss", False) or unrelated:
                search_tr = ToolResult(
                    tool_name  = "wikipedia_search",
                    parameters = params_str,
                    result     = f"ERROR: no Wikipedia article matched {query!r}.",
                    success    = False,
                )
            else:
                search_tr = ToolResult(
                    tool_name  = "wikipedia_search",
                    parameters = params_str,
                    result     = data.get("result_text", ""),
                    success    = True,
                )
        else:
            search_tr = search_result   # an error ToolResult
        results.append(search_tr)

        if search_tr.success:
            best = (data or {}).get("best_match") or {}
            title = best.get("title") or ""
            if title and not best.get("disambiguation"):
                read_tr = await self._run_wikipedia_read(session, connect_error, title)
                if read_tr is not None:
                    results.append(read_tr)
        else:
            logger.info(
                "MCPToolDispatcher: wikipedia_search miss/failure for query=%r — "
                "falling back to web_search.",
                query,
            )
            fallback = await self._execute_web_search_query(session, connect_error, query)
            fallback = replace(fallback, tool_name="wikipedia_search:web_fallback")
            results.append(fallback)
            enrichment = await self._enrich_top_result(session, connect_error, fallback, set())
            if enrichment is not None:
                results.append(enrichment)

        if len(results) > 1:
            workflow_id = str(uuid.uuid4())
            results = [replace(r, workflow_id=workflow_id) for r in results]
        return results

    async def _call_wikipedia_tool(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        name:          str,
        arguments:     dict[str, Any],
        params_str:    str,
    ) -> dict[str, Any] | ToolResult:
        """
        Call one Wikipedia MCP tool. Returns the parsed JSON dict, or an
        ERROR ToolResult (tool_name=name) for unreachable/tool-error/
        unparseable — the same three failure shapes every other runner
        here produces.
        """
        if session is None:
            return ToolResult(
                tool_name  = name,
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {connect_error}",
                success    = False,
            )
        try:
            text, is_error = await self._call_mcp_tool(session, name, arguments)
        except Exception as exc:
            logger.warning(
                "MCPToolDispatcher: localist-mcp unreachable for %s %s: %s",
                name, params_str, exc,
            )
            return ToolResult(
                tool_name  = name,
                parameters = params_str,
                result     = f"ERROR: localist-mcp unreachable — {exc}",
                success    = False,
            )
        if is_error:
            return ToolResult(
                tool_name  = name,
                parameters = params_str,
                result     = _normalize_mcp_error_text(text),
                success    = False,
            )
        try:
            data = json.loads(text)
        except Exception as exc:
            return ToolResult(
                tool_name  = name,
                parameters = params_str,
                result     = f"ERROR: failed to parse {name} response — {exc}",
                success    = False,
            )
        if not isinstance(data, dict):
            return ToolResult(
                tool_name  = name,
                parameters = params_str,
                result     = f"ERROR: unexpected {name} response shape",
                success    = False,
            )
        return data

    async def _run_wikipedia_read(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        title:         str,
    ) -> ToolResult | None:
        """
        Read the best-match article and format it for the prompt: title,
        [url] line, body (capped at _WIKIPEDIA_READ_PROMPT_CHARS), up to
        _WIKIPEDIA_REFERENCES_SHOWN cited sources, and the CC BY-SA
        attribution line. Returns None on any failure — the search result
        already carries the intro, so a failed read is not worth an ERROR
        in the prompt.
        """
        params_str = f"title={title!r}"
        data = await self._call_wikipedia_tool(
            session, connect_error, "wikipedia_read", {"title": title}, params_str,
        )
        if not isinstance(data, dict):
            logger.info(
                "MCPToolDispatcher: wikipedia_read failed for %r — keeping the "
                "search result alone: %s", title, data.result,
            )
            return None

        content = (data.get("content") or "").strip()
        if not content:
            return None
        if len(content) > _WIKIPEDIA_READ_PROMPT_CHARS:
            content = content[:_WIKIPEDIA_READ_PROMPT_CHARS].rsplit(" ", 1)[0] + "…"

        url = data.get("url") or ""
        lines = [f"Wikipedia article: {data.get('title') or title}", f"[{url}]", "", content]
        refs = (data.get("references") or [])[:_WIKIPEDIA_REFERENCES_SHOWN]
        if refs:
            lines += ["", "Cited sources:"] + [f"- {r}" for r in refs]
        lines += ["", data.get("attribution") or f"Source: Wikipedia — {url} (CC BY-SA 4.0)"]

        return ToolResult(
            tool_name  = "wikipedia_read",
            parameters = params_str,
            result     = "\n".join(lines),
            success    = True,
        )

    # -----------------------------------------------------------------------
    # research — bounded search / evaluate / reformulate / fetch loop
    # -----------------------------------------------------------------------

    async def _run_research_loop(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        instruction:   str,
        context:       dict[str, Any],
    ) -> list[ToolResult]:
        """
        Loop up to _MAX_RESEARCH_ITERATIONS times: web_search -> evaluate
        (cheap yes/no classifier call, same pattern as
        controller_agent._execute_plan's P5 episodic-relevance check) ->
        if the result text already contains concrete pricing, url_fetch the
        top candidate page and re-run the gate on the full text; if not,
        reformulate the query (one more bounded infer call) and retry.

        Returns every ToolResult produced along the way (all search/fetch
        attempts, not just the winning one) so controller_agent's existing
        logging/fallback logic (Step 3b: corpus fallback when every
        web_search result failed) keeps working unmodified.

        Every ToolResult returned carries the same freshly-generated
        `workflow_id` (see ToolResult.workflow_id) — this method is already
        a single bounded call representing one research "workflow", so the
        id is generated once here and stamped on every constituent result
        rather than needing a correlation key threaded in from outside.
        Read by controller_agent.py to build metadata["workflow_steps"] for
        the Episode Browsing UI's step-chain view
        (episode-browsing-ui-plan.md, Phase 2).

        Two distinct "didn't work" outcomes are handled differently:
          - A search/fetch call itself fails (provider/connectivity error):
            the failing ToolResult already has tool_name="web_search"/
            "url_fetch" and success=False, so it's indistinguishable from a
            plain web_search failure — Step 3b's existing
            `r.tool_name == "web_search" and not r.success` check already
            catches it with no changes needed there.
          - Every iteration's search/fetch call *succeeds* but the pricing
            gate never passes (loop exhausts, or reformulation degenerates
            to a repeat): every individual ToolResult in that case has
            success=True (the searches worked; they just didn't find
            pricing), so nothing in the returned list would trip Step 3b's
            web_search check. A synthetic trailing ToolResult
            (tool_name="research", result starting with "ERROR:",
            success=False) is appended in that case only — same
            "ERROR: ..." shape every other failure path in this file uses,
            so it flows into controller_agent's tool_failures prompt slot
            (letting the model honestly say it couldn't find pricing rather
            than guessing) and, via the added `or r.tool_name == "research"`
            in Step 3b, also triggers the corpus fallback.
        """
        results: list[ToolResult] = []
        tried_queries: list[str] = []
        tried_urls:    set[str]  = set()
        connectivity_failed = False
        workflow_id = str(uuid.uuid4())

        query = self._derive_initial_query(instruction, context)
        kind = self._research_kind(instruction)

        # §14.21 Phase 5 — Wikipedia, for factual requests only (a price/
        # spec request keeps the §18.9-tuned path exactly as it was).
        use_wikipedia = (
            kind == "factual" and session is not None and _wikipedia_globally_enabled()
        )
        background_hint = ""
        citations: list[str] = []
        citations_used = 0

        for iteration in range(_MAX_RESEARCH_ITERATIONS):
            tried_queries.append(query)
            if iteration == 0 and use_wikipedia:
                # The lookup runs alongside the first search — no added latency.
                search_result, match = await asyncio.gather(
                    self._execute_web_search_query(session, connect_error, query),
                    self._wikipedia_confident_match(session, query),
                )
            else:
                search_result = await self._execute_web_search_query(
                    session, connect_error, query
                )
                match = None
            search_result.workflow_id = workflow_id
            results.append(search_result)

            if match is not None:
                background = self._wikipedia_summary_result(match, query)
                if background is not None:
                    background.workflow_id = workflow_id
                    results.append(background)
                background_hint = " — ".join(
                    x for x in (match.get("title", ""), match.get("description", "")) if x
                )
                citations = await self._wikipedia_citations(session, match.get("title", ""))
                logger.info(
                    "MCPToolDispatcher: research loop — Wikipedia background %r, "
                    "%d citation candidate(s).", match.get("title"), len(citations),
                )

            if not search_result.success:
                # Provider/connectivity failure, not a "no answer found"
                # outcome — stop the loop, let controller_agent's Step 3b
                # corpus fallback take over exactly as it does for a plain
                # web_search failure today.
                connectivity_failed = True
                break

            gate_pass = await self._evaluate_research_gate(kind, instruction, search_result.result)

            candidate_url = self._extract_first_url(search_result.result, tried_urls)

            if not gate_pass and candidate_url:
                # Search snippet alone was inconclusive but pointed at a
                # page — pull the full page before giving up on this query.
                tried_urls.add(candidate_url)
                # search_fallback=False (§14.20): the loop's next search
                # round is this fetch's fallback.
                fetch_result = await self._run_url_fetch(
                    session, connect_error, instruction,
                    {**context, "fetch_url": candidate_url},
                    search_fallback=False,
                )
                fetch_result.workflow_id = workflow_id
                results.append(fetch_result)
                if fetch_result.success:
                    gate_pass = await self._evaluate_research_gate(kind, instruction, fetch_result.result)

            if not gate_pass and citations_used < _RESEARCH_MAX_CITATIONS:
                # §14.21 Phase 5: next, one of the matched article's cited
                # sources — vetted pages, often the primary source itself.
                citation = next((u for u in citations if u not in tried_urls), None)
                if citation:
                    citations_used += 1
                    tried_urls.add(citation)
                    cite_result = await self._run_url_fetch(
                        session, connect_error, instruction,
                        {**context, "fetch_url": citation},
                        search_fallback=False,
                    )
                    cite_result = replace(
                        cite_result,
                        tool_name   = "url_fetch:wikipedia_citation",
                        workflow_id = workflow_id,
                    )
                    results.append(cite_result)
                    if cite_result.success:
                        gate_pass = await self._evaluate_research_gate(kind, instruction, cite_result.result)

            if gate_pass:
                logger.info(
                    "MCPToolDispatcher: research loop (%s) — answer found after "
                    "%d iteration(s), queries=%s.",
                    kind, iteration + 1, tried_queries,
                )
                return self._drop_repeated_background(results)

            if iteration == _MAX_RESEARCH_ITERATIONS - 1:
                break

            query = await self._reformulate_query(
                instruction, tried_queries, kind, background_hint,
            )
            if query in tried_queries:
                # Reformulation degenerated to a repeat — stop rather than
                # spend another round-trip on a query we know fails.
                break

        what = "concrete pricing information" if kind == "pricing" else "a direct answer"
        logger.info(
            "MCPToolDispatcher: research loop (%s) — exhausted %d iteration(s) "
            "without %s, queries=%s.",
            kind, len(tried_queries), what, tried_queries,
        )
        if not connectivity_failed:
            results.append(ToolResult(
                tool_name   = "research",
                parameters  = f"queries={tried_queries!r}",
                result      = (
                    f"ERROR: research loop exhausted {len(tried_queries)} "
                    f"iteration(s) without finding {what} "
                    f"(queries tried: {tried_queries})."
                ),
                success     = False,
                workflow_id = workflow_id,
            ))
        return self._drop_repeated_background(results)

    def _drop_repeated_background(self, results: list[ToolResult]) -> list[ToolResult]:
        """Remove the wikipedia_summary when the same article was read in
        full later in the turn (see _article_already_read)."""
        return [
            r for r in results
            if not (r.tool_name == "wikipedia_summary" and self._article_already_read(r, results))
        ]

    def _derive_initial_query(self, instruction: str, context: dict[str, Any]) -> str:
        # Reuse the exact same resolution order _run_web_search already
        # uses (explicit context["web_search_queries"][0], else derived
        # from the instruction) so "research" and "web_search" behave
        # identically on turn one and only diverge once evaluation kicks in.
        raw_queries: list[str] = context.get("web_search_queries") or []
        if raw_queries:
            return raw_queries[0]
        derived = _LEADING_SLASH_COMMAND_RE.sub("", instruction).strip()
        for filler in _WEB_SEARCH_FILLER_PREFIXES:
            if derived.lower().startswith(filler):
                derived = derived[len(filler):]
                break
        return derived[:120]

    @staticmethod
    def _research_kind(instruction: str) -> str:
        """"pricing" for a price/spec request, else "factual" (see
        _RESEARCH_PRICING_RE). Deterministic, no inference."""
        return "pricing" if _RESEARCH_PRICING_RE.search(instruction) else "factual"

    async def _evaluate_fact_gate(self, instruction: str, text: str) -> bool:
        """The factual counterpart of _evaluate_pricing_gate: same bounded
        yes/no call, timeout and fail-to-"no" posture, without the
        "specific number" requirement."""
        try:
            raw = self._runtime.infer(
                system      = _RESEARCH_FACT_GATE_SYSTEM_PROMPT,
                prompt      = (
                    f"Original question:\n\n{instruction}\n\n"
                    f"Text:\n\n{text[:3000]}\n\n"
                    f"Does the text directly answer the original question (yes/no):"
                ),
                max_tokens  = 10,
                temperature = 0.1,
                timeout     = _RESEARCH_CLASSIFIER_TIMEOUT,
            )
            return raw.strip().lower().startswith("yes")
        except Exception as exc:
            logger.debug("MCPToolDispatcher: research fact gate check failed (%s).", exc)
            return False

    async def _evaluate_research_gate(self, kind: str, instruction: str, text: str) -> bool:
        if kind == "pricing":
            return await self._evaluate_pricing_gate(instruction, text)
        return await self._evaluate_fact_gate(instruction, text)

    async def _evaluate_pricing_gate(self, instruction: str, text: str) -> bool:
        """Single bounded yes/no inference call. Never raises — a failed
        gate check is treated as "no", same fail-open-to-continue posture
        as every other try/except in this file.

        `instruction` is the original question, passed alongside `text` so
        the classifier can judge relevance (does this text specifically
        answer THIS question) rather than merely detecting that some
        pricing/spec-shaped content is present somewhere in `text` — see
        _RESEARCH_GATE_SYSTEM_PROMPT and
        diagnostics/reports/research_loop_qa_assessment_2026-07-20.md for
        the false-positive pattern this fixes (e.g. gate-passing on a
        different product's price, or on content that never actually
        states the requested number)."""
        try:
            raw = self._runtime.infer(
                system      = _RESEARCH_GATE_SYSTEM_PROMPT,
                prompt      = (
                    f"Original question:\n\n{instruction}\n\n"
                    f"Text:\n\n{text[:3000]}\n\n"
                    f"Does the text directly answer the original question with a "
                    f"specific number (yes/no):"
                ),
                max_tokens  = 10,
                temperature = 0.1,
                timeout     = _RESEARCH_CLASSIFIER_TIMEOUT,
            )
            return raw.strip().lower().startswith("yes")
        except Exception as exc:
            logger.debug("MCPToolDispatcher: research gate check failed (%s).", exc)
            return False

    async def _reformulate_query(
        self,
        instruction: str,
        tried:       list[str],
        kind:        str = "pricing",
        background:  str = "",
    ) -> str:
        if kind == "pricing":
            system = _RESEARCH_REFORMULATE_SYSTEM_PROMPT
            prompt = (
                f"Original request: {instruction}\n"
                f"Queries already tried: {tried}\n\nNew query:"
            )
        else:
            system = _RESEARCH_FACT_REFORMULATE_SYSTEM_PROMPT
            hint = f"Background (Wikipedia): {background}\n" if background else ""
            prompt = (
                f"Original request: {instruction}\n"
                f"{hint}"
                f"Queries already tried: {tried}\n\nNew query:"
            )
        try:
            raw = self._runtime.infer(
                system      = system,
                prompt      = prompt,
                max_tokens  = 40,
                temperature = 0.3,
                timeout     = _RESEARCH_CLASSIFIER_TIMEOUT,
            )
            return raw.strip().strip('"')[:120]
        except Exception as exc:
            logger.debug("MCPToolDispatcher: query reformulation failed (%s).", exc)
            return tried[-1]  # fall through to the repeat-guard, which stops the loop

    @staticmethod
    def _extract_first_url(text: str, exclude: set[str]) -> str | None:
        for match in _URL_RE.finditer(text):
            # _URL_RE already excludes ]/) from the match itself (2026-07-16
            # fix), but a URL pulled out of running text can still end in
            # trailing sentence punctuation a URL is very unlikely to
            # legitimately end with (e.g. "...pricing." at a sentence
            # boundary) — stripped here as a second, cheap layer of defense
            # against a differently-formatted future source hitting the
            # same class of bug the bracket-wrapping case did.
            url = match.group(0).rstrip(".,;:")
            if url not in exclude:
                return url
        return None

    # -----------------------------------------------------------------------
    # chart — served by localist-mcp (generate_chart)
    # -----------------------------------------------------------------------

    async def _run_chart(
        self,
        session:       ClientSession | None,
        connect_error: Exception | None,
        instruction:   str,
        context:       dict[str, Any],
    ) -> ToolResult | None:
        """
        Extract generate_chart arguments from `instruction` via a bounded
        few-shot inference call, then dispatch to the generate_chart MCP
        tool. Promotes diag_shadow_chart_toolcall_v4_full.py's measured
        pipeline to production, unchanged — see the module docstring's
        "chart" paragraph and claude/chart-mcp-tool-scoping.md for the
        reliability numbers this is based on (66.7% MATCH on
        chart-expected instructions, 12.1% residual failure accepted by
        design).

        Returns None — not an ERROR-shaped ToolResult — on any failure
        (post-retry still malformed, schema-invalid, the model legitimately
        declining via {"tool_call": null}, an unreachable localist-mcp
        server, or the generate_chart tool call itself failing). See
        _dispatch_async's chart branch: a failed chart never reaches the
        model as a visible tool error, it just means the turn ends up with
        no chart — the accepted residual-failure behavior.
        """
        arguments = await self._extract_chart_arguments(instruction)
        if arguments is None:
            return None

        params_str = f"chart_type={arguments.get('chart_type')!r}"

        if session is None:
            logger.warning(
                "MCPToolDispatcher: chart — localist-mcp unreachable (%s).",
                connect_error,
            )
            return None

        try:
            text, is_error = await self._call_mcp_tool(session, "generate_chart", arguments)
        except Exception as exc:
            logger.warning("MCPToolDispatcher: chart — localist-mcp call failed: %s", exc)
            return None

        if is_error:
            logger.warning(
                "MCPToolDispatcher: chart — generate_chart tool failed: %s",
                _normalize_mcp_error_text(text),
            )
            return None

        try:
            data = json.loads(text)
        except Exception as exc:
            logger.warning(
                "MCPToolDispatcher: chart — failed to parse generate_chart response: %s", exc
            )
            return None

        logger.info(
            "MCPToolDispatcher: chart complete — %s", params_str,
        )
        return ToolResult(
            tool_name  = "chart",
            parameters = params_str,
            # Only "summary" ever reaches the model (Slot 5's 500-token
            # ceiling) — png_path/chart_config ride in .artifact instead,
            # read directly by controller_agent.py, never rendered into
            # prompt-facing text. See prompt_builder.ToolResult.artifact.
            result     = data.get("summary", ""),
            success    = True,
            artifact   = {
                "png_path":     data.get("png_path"),
                "chart_config": data.get("chart_config"),
            },
        )

    async def _extract_chart_arguments(self, instruction: str) -> dict[str, Any] | None:
        """
        Run the infer -> repair -> validate pipeline at temperature=0.0; on
        a malformed envelope, retry once at _CHART_RETRY_TEMPERATURE. The
        retry's outcome is final — no second retry (matches the "one
        retry" scope diag_shadow_chart_toolcall_v4_full.py measured).

        Returns valid chart arguments, or None on any other outcome
        (schema-invalid, the model declining via null, or still malformed
        after the retry).
        """
        attempt = await self._run_chart_extraction_attempt(instruction, temperature=0.0)
        if attempt["outcome"] == "malformed":
            attempt = await self._run_chart_extraction_attempt(
                instruction, temperature=_CHART_RETRY_TEMPERATURE
            )
        return attempt["arguments"] if attempt["outcome"] == "match" else None

    async def _run_chart_extraction_attempt(
        self, instruction: str, temperature: float
    ) -> dict[str, Any]:
        """
        One infer -> repair -> classify pass. Returns
        {"outcome": ..., "arguments": ...}, where outcome is one of:
          "malformed"      — envelope missing/wrong-shaped/unknown tool
                              name (retry-eligible on the first attempt).
          "no_tool"        — well-formed {"tool_call": null} — the model
                              declined to chart.
          "schema_invalid" — well-formed tool_call, but
                              validate_chart_arguments() found problems.
          "match"          — valid chart arguments ready to dispatch.

        Ported verbatim from diag_shadow_chart_toolcall_v4_full.py's
        _run_one()/_classify_envelope() — same envelope-shape checks,
        same KNOWN_TOOL_NAMES/validate_chart_arguments() calls.
        """
        try:
            raw = self._runtime.infer(
                prompt      = instruction,
                system      = SYSTEM_PROMPT_FEWSHOT,
                max_tokens  = _CHART_MAX_TOKENS,
                temperature = temperature,
            )
        except Exception as exc:
            logger.debug("MCPToolDispatcher: chart — infer() failed (%s).", exc)
            return {"outcome": "malformed", "arguments": None}

        obj, _repair_outcome = repair_envelope(raw)

        if not isinstance(obj, dict) or "tool_call" not in obj:
            return {"outcome": "malformed", "arguments": None}

        call = obj["tool_call"]
        if call is None:
            return {"outcome": "no_tool", "arguments": None}

        if (
            not isinstance(call, dict)
            or "name" not in call
            or "arguments" not in call
            or not isinstance(call["name"], str)
            or not isinstance(call["arguments"], dict)
            or call["name"] not in KNOWN_TOOL_NAMES
        ):
            return {"outcome": "malformed", "arguments": None}

        problems = validate_chart_arguments(call["arguments"])
        if problems:
            return {"outcome": "schema_invalid", "arguments": None}

        return {"outcome": "match", "arguments": call["arguments"]}

    async def _call_mcp_tool(
        self, session: ClientSession, name: str, arguments: dict[str, Any]
    ) -> tuple[str, bool]:
        """
        Call an MCP tool on an already-open session. Returns (result_text,
        is_error).

        session.call_tool() internally issues a "tools/list" request the
        first time it validates a successful result's output schema against
        a tool name it hasn't seen yet in this session's cache (see
        mcp.client.session.ClientSession._validate_tool_result) — this is
        the SDK's own bookkeeping, not something we invoke here. With one
        session reused for a whole dispatch() call, that fires at most once
        per dispatch (on the first successful call) instead of once per
        tool call, and it's no longer cancelled mid-flight by an immediate
        session teardown.
        """
        result = await session.call_tool(name, arguments)
        text = "\n".join(
            block.text for block in result.content if hasattr(block, "text")
        )
        return text, result.isError
