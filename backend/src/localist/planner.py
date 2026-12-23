"""
Localist — Planner (Rule Engine)
=============================
Deterministic routing engine. Evaluates a priority-ordered set of
conditions against the instruction and context, and produces a RoutingPlan.

The Planner never answers. It produces a RoutingPlan. The ControllerAgent
executes the plan.

Inference is invoked in exactly one place: Priority 5 (episodic relevance).
Priorities 1–4 and 6 are pure rule evaluations — no model calls.

Reference: §4 of LOCALIST-Architecture.md
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

# file_op content/path/action derivation is dispatch-time logic owned by
# mcp_tool_dispatcher.py; reused here (not duplicated) so Priority 3's
# content-present-vs-generation-required split can never drift from what
# actually runs at dispatch time.
from .news_targets import TODAY_WORD, find_outlet
from .result_refs import (
    exact_title_ref,
    github_repo_from_url,
    is_hacker_news_ref,
    ordinal_index,
    resolve_reference,
    section_ordinal,
)
from .mcp_tool_dispatcher import (
    github_stats_points_back,
    github_typed_repo_fact,
    _FILE_OP_PATH_PATTERNS,
    _derive_file_op_action,
    _derive_file_op_content,
    _derive_file_op_path,
)

# Process-global ephemeral session file cache — read-only here, to detect a
# pinned wiki page for Priority 1c. Same direct-import pattern used by
# controller_agent.py/conversational_agent.py; session_files is a module-
# level cache, not a per-request dependency, so no constructor plumbing.
from . import session_files as _session_files

# Backs the lexical/BM25 fallback tier (_LEXICAL_FALLBACK_THRESHOLDS below,
# PLAN_semantic_gating_calibration.md §9) — scores the same trigger-phrase
# templates cosine similarity uses, but via BM25, so a gate that has no
# usable embedding-based threshold (no embed_fn at all, or a model that
# calibrated degenerate for it) still gets real signal instead of nothing.
from . import bm25 as _bm25
from .builtin_docs import BUILTIN_DOC_TYPES
from .setup_help import SETUP_CUE_RE, is_doc_command
from . import calendar_chat as _calendar_chat
from . import calendar_store as _calendar_store

if TYPE_CHECKING:
    from .memory_manager import MemoryManager

logger = logging.getLogger(__name__)


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    """Cosine similarity between two equal-length float vectors."""
    import math
    if len(a) != len(b) or not a:
        return 0.0
    dot    = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(x * x for x in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


# ---------------------------------------------------------------------------
# RoutingPlan  (§4.4)
# ---------------------------------------------------------------------------

@dataclass
class RoutingPlan:
    """
    The output of the Planner. Consumed by ControllerAgent.handle_task().

    Fields
    ------
    agent :
        "wiki_agent" | "conversational_agent"
    fetch_episodic :
        True when the instruction reads as needing the user's stored memory
        (Priority 5). Routing only: Step 5 recall runs on every
        conversational turn regardless (04-planner-routing-model.md §4.3a),
        so this does not decide whether memories reach the prompt — see
        episodic_recalled.
    fetch_rag :
        True → query_corpus() before responding; results populate slot 5.
    tools_to_call :
        Tool names in dispatch order. Empty list if no tools needed.
    write_episode :
        True → EpisodicMemoryWriter runs before the agent call.
    episode_type :
        Type hint for episodic extraction. None when write_episode is False.
    compound :
        True → multiple signal types detected; ControllerAgent sequences
        execution in priority order.
    graph_query :
        (direction, node_id, resolved_stem) when Priority 3c matched a
        structural graph lookup; None otherwise. direction is "incoming"
        or "outgoing". resolved_stem is carried alongside node_id so
        downstream consumers skip a second MemoryManager round-trip just
        to recover the display name.
    tool_signal_source :
        Provenance of tools_to_call, for per-turn auditability: "keyword"
        when a deterministic P3/P3-news/P3b/compound match populated it,
        "classifier_fallback" when the feature-flagged P6-fallthrough
        tool-need classifier populated it (active mode only),
        "slash_command" when a leading "/chart"/"/research"/"/wikipedia"
        token (Priority 0) forced it, "earlier_result" when Priority
        3-earlier resolved a follow-up to an earlier result, or None when tools_to_call is empty or was set by a
        code path that predates this attribution (e.g. P3c never sets
        tools_to_call, so it stays None there too).
    file_op_deferred :
        True → Priority 3 detected a file_op-shaped instruction whose
        content must be generated by the agent before the file can be
        written (e.g. "write a haiku about the sea and save it as
        haiku.md") rather than being supplied literally in the
        instruction (fenced/quoted text, or "with the content"/
        "containing"/"that says" phrasing). "file_op" is deliberately
        NOT added to tools_to_call in this case — there's nothing to
        dispatch yet, since the content doesn't exist at planning time.
        file_op_path/file_op_action carry the pre-resolved destination so
        a future controller step can dispatch file_op once generation
        completes. False for every other RoutingPlan, including file_op
        matches where the content was already present in the instruction
        (those still take the tools_to_call=["file_op"] path unchanged).
    file_op_path :
        Destination path for a deferred file_op, resolved the same way
        _derive_file_op_path() resolves it at dispatch time. None unless
        file_op_deferred is True.
    file_op_action :
        "write" or "append" — the file_op action for a deferred file_op,
        resolved the same way _derive_file_op_action() resolves it at
        dispatch time. None unless file_op_deferred is True.
    diff_target :
        Resolved wiki page stem (e.g. "localist-software-stack") when
        Priority 1b matched a diff-only wiki-update instruction and target
        resolution succeeded. None in every other case, including a P1b
        keyword match whose target resolution failed or was ambiguous
        (that case routes to conversational_agent for clarification
        instead — see Planner._priority1b_diff()). ControllerAgent wires
        this into the wiki_agent SubTask.context as "diff_target".
    diff_target_source :
        None for every existing diff_target-producing path (including
        Priority 1b's keyword+resolve_graph_target() pipeline — left
        unset there deliberately, so P1b's construction is unchanged).
        "pinned" when Priority 1c's short-circuit set diff_target
        directly from a single wiki-pinned SessionFile, skipping
        resolve_graph_target() entirely — see Planner._priority1c_pinned_diff().
    setup_help :
        True for "/help" and "/docs" (Priority 0): ControllerAgent answers
        from the built-in setup guide or architecture pages (setup_help.py)
        without inference.
    rag_doc_types :
        Limits the RAG fetch to these corpus document types; empty means
        all. The "questions about Localist" rule (Priority 0b) sets the
        built-in docs, so its answers come from them, not the web or the
        user's own pages.
    list_files_kinds :
        The folders a list_files plan asks for, any of "wiki" / "raw" /
        "generated"; empty means all three. Set only by Priority 2b and
        "/files"; ControllerAgent passes it to the dispatcher as
        context["list_files_kinds"].
    calendar_action :
        "save" or "list" for a calendar request (Priority 2-calendar, and
        "/calendar" at Priority 0; PLAN_calendar.md Phase 3). ControllerAgent
        answers it in code (calendar_chat.handle) with no inference, unless
        a save names no date the code can read.
    calendar_range :
        For a list: "today" / "tomorrow" / "week" / "next_week" / "month" /
        "day" / "default" (the next 7 days). Informational; the controller
        works the dates out again from the instruction.
    """
    agent:          str
    fetch_episodic: bool
    fetch_rag:      bool
    tools_to_call:  list[str]  = field(default_factory=list)
    write_episode:  bool       = False
    episode_type:   str | None = None
    compound:       bool       = False
    priority:       int        = 6
    graph_query:    tuple[str, int, str] | None = None
    tool_signal_source: str | None = None
    file_op_deferred: bool       = False
    file_op_path:     str | None = None
    file_op_action:   str | None = None
    diff_target:      str | None = None
    diff_target_source: str | None = None
    list_files_kinds: list[str]  = field(default_factory=list)
    # 2026-12-09 (PLAN_self_docs_wiki.md Phase 5): "/help" — answered from
    # the setup guide by setup_help.py, with no inference at all.
    setup_help:       bool       = False
    # 2026-12-23 (PLAN_calendar.md Phase 3): a calendar save or list,
    # answered in code by calendar_chat.
    calendar_action:  str | None = None
    calendar_range:   str | None = None
    # Corpus document types the RAG fetch is limited to; empty = all. Set
    # by the "questions about Localist" rule to the built-in docs.
    rag_doc_types:    tuple[str, ...] = ()
    # Set by ControllerAgent after Step 5 recall, not by the Planner: how
    # many relevance-selected episodes (semantic hits or graph neighbours,
    # not recency priming) reached the prompt. Drives the chat's "episodic"
    # provenance chip, which used to follow fetch_episodic and so stayed
    # silent on most turns that really did use memory (memory_check_
    # assessment_2026-10-20.md).
    episodic_recalled: int = 0
    # Phase C of PLAN_followups_and_history.md (2026-12-19): the earlier
    # result a follow-up points at ({"title", "url", "source", "tool"}), set
    # by Priority 3-earlier. ControllerAgent pins the dispatch to it.
    earlier_ref: dict[str, str] | None = None
# ---------------------------------------------------------------------------
# Keyword sets  (§4.2)
# ---------------------------------------------------------------------------

# Priority 1 — ingest keywords (checked against lowercased instruction)
_INGEST_KEYWORDS: frozenset[str] = frozenset({
    "ingest",
    "process this file",
    "add to wiki",
    "index this",
})

# Priority 1b — diff-only wiki update trigger keywords (checked against
# lowercased instruction). Deliberately narrow and explicit, matching this
# module's existing "deterministic, no false-positive-risk" style for
# keyword sets (see _WEB_SEARCH_KEYWORDS comment). Only matched when
# Priority 1 (ingest) did not already fire.
_DIFF_KEYWORDS: frozenset[str] = frozenset({
    "update the wiki",
    "update page",
    "revise page",
    "modify page",
    "apply a diff to",
    "apply diffs",
    "apply this diff",
    "propose diffs",
    "propose a diff",
})

# Longest-first ordering for lead-phrase stripping in extract_diff_query(),
# mirroring _BACKLINK_LEAD_PHRASES/_OUTGOING_LEAD_PHRASES below — a shorter
# phrase must never shadow a longer, more specific one that is also a
# prefix of the instruction.
_DIFF_LEAD_PHRASES: tuple[str, ...] = tuple(
    sorted(_DIFF_KEYWORDS, key=len, reverse=True)
)

# Priority 2 — explicit memory command keywords
_MEMORY_KEYWORDS: frozenset[str] = frozenset({
    "remember that",
    "my preference is",
    "that's wrong",
    "the correct value is",
    "forget that",
    "mark complete",
    "that's no longer true",
    # Added 2026-07-23: zero collision risk with existing keywords/
    # _RETRACTION_SIGNALS (unlike "forget"/"don't forget" — see the
    # deliberately-scoped-out finding below).
    "keep in mind",
    "make a note",
})

# Priority 2 — bare "remember" write-command pattern (2026-07-23)
#
# Live bug: "I want you to remember I'm participating in a Claude Impact Lab
# on August 6th." — no "that" after "remember" — matched no _MEMORY_KEYWORDS
# entry, so write_episode never turned on and the fact was never stored (only
# an ephemeral working_state.focus field captured it). A second, independent
# gate (episodic_extractor._EXPLICIT_SIGNALS / detect_explicit_signal()) has
# the identical "remember that"-only gap and needed the same fix — this
# pattern is defined here and imported there rather than duplicated, so the
# two gates can't drift.
#
# Semantic (embedding cosine-similarity) gating was tried first, mirroring
# the Priority 5 fix, and rejected on measured evidence, not preference: two
# independent rounds of template design against the real tuned embedding
# model both failed to find ANY separating threshold — negative-max exceeded
# positive-min in both rounds (round 1: "Do you remember my name?" 0.7401 vs.
# min true positive 0.5919; round 2, avoiding bare "remember" in templates:
# "I remember when we talked about this before." 0.6842 vs. min positive
# 0.5901). Unlike P5's problem (personal-event request vs. generic task —
# semantically distant), this is write-intent vs. recall-intent about the
# same personal-fact vocabulary — too lexically similar for short-phrase
# cosine similarity to discriminate. Full methodology and both rounds' data:
# diagnostics/reports/explicit_memory_write_gate_2026-07-23.md.
#
# The deterministic rule that DOES separate cleanly (6/6 true positives,
# 12/12 true negatives on the same battery, same report): bare word
# "remember", not preceded by an interrogative ("do/can/could/would/will you
# remember", "what do you remember"), not trailing a question mark, and not
# "I remember" (the user reminiscing/stating a fact about their own memory,
# not directing the assistant to store one — e.g. "I remember when we talked
# about this before" must not fire).
_MEMORY_INTERROGATIVE_REMEMBER: re.Pattern[str] = re.compile(
    r"\b(do|does|did|can|could|would|will|what do)\s+(you\s+)?remember\b",
    re.IGNORECASE,
)

# Priority 2 — negated "don't forget" write-command pattern (2026-07-23,
# closed same day as the bare-"remember" fix above).
#
# Found while scoping that fix: _RETRACTION_SIGNALS (episodic_extractor.py)
# substring-matches "forget that" to trigger a *retraction* (delete). "Don't
# forget that I have a dentist appointment" — a request to REMEMBER
# something — contains that exact substring and was hitting the retraction
# branch first, the opposite of what the user means. Originally flagged and
# deliberately left unfixed (see diagnostics/reports/
# explicit_memory_write_gate_2026-07-23.md's "Out of scope" section); closed
# same day per follow-up request.
#
# Fix: a negated-forget instruction is detected and routed to the SAME
# insert path as "remember" (episode_type="preference", matching "remember
# that"'s existing mapping) BEFORE _RETRACTION_SIGNALS is ever checked —
# unlike the bare-"remember" pattern, this one is an unconditional positive
# match (no interrogative/question-mark exclusion): "don't forget" has no
# equivalent recall-question collision the way bare "remember" does ("Don't
# forget to bring your laptop, okay?" is still an imperative regardless of
# the trailing "?"). Scoped narrowly to "forget" only — _RETRACTION_SIGNALS'
# other phrases ("ignore that", "disregard that", "scratch that") were not
# reported as colliding and are far less naturally used with a "don't"
# negation in this sense, so left untouched rather than guessing at a fix
# nobody asked for.
_MEMORY_NEGATED_FORGET: re.Pattern[str] = re.compile(
    r"\b(don'?t|do not|never)\s+forget\b", re.IGNORECASE,
)


def _has_explicit_remember_signal(lowered: str) -> bool:
    """
    True if `lowered` (already-lowercased instruction) contains an explicit
    memory-write command not caught by the literal phrases in
    _MEMORY_KEYWORDS / _EXPLICIT_SIGNALS — either:
      1. A bare "remember" write command (no "that") — see the module-level
         comment above _MEMORY_INTERROGATIVE_REMEMBER.
      2. A negated "don't forget" / "do not forget" / "never forget" write
         command — see the module-level comment above _MEMORY_NEGATED_FORGET.
    Both are backed by diagnostics/reports/explicit_memory_write_gate_2026-07-23.md.
    """
    if _MEMORY_NEGATED_FORGET.search(lowered):
        return True
    if "remember" not in lowered:
        return False
    if _MEMORY_INTERROGATIVE_REMEMBER.search(lowered):
        return False
    if lowered.rstrip().endswith("?"):
        return False
    if re.search(r"\bi remember\b", lowered):
        return False
    return True

# Priority 3 — web search trigger keywords
# Multi-word phrases carry no false-positive risk with _any_whole_word().
# Single words ("today", "recent") are protected by \b anchors.
#
# 2026-07-22: "news" moved out of this set into _NEWS_KEYWORDS (below) now
# that news_search exists — same pruning rationale as "today" on
# 2026-07-06 (see the "Correction" note in LOCALIST-Architecture.md §4):
# leaving it in both sets would just have P3-news and P3 racing on the same
# word, and P3-news needs to win (it runs first in route()), so "news"
# lives in exactly one set now.
_WEB_SEARCH_KEYWORDS: frozenset[str] = frozenset({
    "latest",
    "current price",
    "current version",
    "current ceo",
    "current status",
    "current rate",
    "recent",
    "web search",
    "do a search",
})

# Priority 3-news — news_search trigger keywords (checked before P3 so a
# news match wins over the generic web_search-only P3 branch). Deterministic
# keyword set only for now; a semantic "news_request" secondary signal is
# scoped as a fast-follow (news-query-routing plan §3.2/§6) once a real
# threshold has been tuned via a score_news_request_templates.py diagnostic
# pass — do not add it here on a guessed number.
_NEWS_KEYWORDS: frozenset[str] = frozenset({
    "news",
    "headline",
    "headlines",
    "breaking",
    "latest news",
    "latest headlines",
    "what's happening with",
    "top stories",
})

# P3-news secondary signals (Phase F of PLAN_tool_fetch_targeting.md).
_OUTLET_NEWS_WORDING_RE = re.compile(
    r"\b(?:report(?:s|ing|ed)?|running|runs|cover(?:s|ing|ed|age)?|say(?:s|ing)?|said|"
    r"front ?page|homepage|stor(?:y|ies)|headlines?|articles?|wrote|writ(?:es|ing)|"
    r"publish(?:es|ed|ing)?|leading with|lead story)\b",
    re.IGNORECASE,
)
# "What does CNBC have on Nvidia?", "Does Reuters have anything new about
# the Fed?" (Phase I of PLAN_tool_fetch_targeting.md, 2026-12-19: went to P6
# untooled in the v0.1.11 DMG test). Counts only when the outlet comes
# before it: "Do I have anything on Reuters in my wiki?" isn't a news ask.
_OUTLET_HAVE_ON_RE = re.compile(
    r"\b(?:have|has|got)\s+(?:got\s+)?(?:(?:anything|something|much|any\s+news)\s+(?:new\s+)?)?"
    r"(?:on|about|regarding)\b",
    re.IGNORECASE,
)
_TOP_STORIES_RE = re.compile(
    rf"\b(?:biggest|big|top|main|major|latest|breaking|{TODAY_WORD})\s+(?:\w+\s+)?stories\b",
    re.IGNORECASE,
)

# Priority 3-github — github_search trigger keywords (checked alongside
# _NEWS_KEYWORDS, before P3, so a github match wins over the generic
# web_search-only P3 branch — same rationale as _NEWS_KEYWORDS above).
# Deterministic keyword set only, same as news — no semantic secondary
# signal here either.
_GITHUB_KEYWORDS: frozenset[str] = frozenset({
    "github",
    "repo",
    "repository",
    "repositories",
    "pull request",
    "readme",
    "github issue",
    "github repo",
})

# Priority 3-github statement guard (github query fixes, Phase D,
# 2026-12-11). "My repository is mikelowcode/localist" matched the bare
# keyword "repository" and fired a github_search the user never asked for:
# they were giving context. When only these weak keywords match (no
# "github", "pull request", …) and the turn is a statement about "my/our/
# the … repo" rather than a request or question, P3-github stands down and
# the turn routes as normal conversation.
_GITHUB_WEAK_KEYWORDS: frozenset[str] = frozenset({
    "repo", "repository", "repositories", "readme",
})
_GITHUB_REPO_STATEMENT_RE = re.compile(
    r"^\s*(?:(?:no|yes|ok|okay|well|so|fyi|btw|actually|just so you know)[,.!]?\s+)*"
    r"(?:my|our|the|this|that)\s+(?:[\w./-]+\s+){0,3}?(?:repo|repository)"
    r"(?:\s+(?:is|was|lives|sits|can be found|name is)(?=\s|$)|\s*[=:])",
    re.IGNORECASE,
)

# Priority 3-github read intent (PLAN_tool_fetch_targeting.md, Phase D,
# 2026-12-18). On 2026-12-18 "summarize the owner/repo repo" and "fetch
# the owner/repo README" each got only a github_search (a line of repo
# metadata): github_read was never scheduled from chat, so the model
# promised fetches it couldn't make. A P3-github turn that asks for a
# README, a summary/overview, what a repo contains or does, or a named
# file now schedules github_search then github_read; the dispatcher reads
# the repo the search confirmed (or a typed/pinned one) and says plainly
# when no single repo was identified.
_GITHUB_READ_INTENT_RE = re.compile(
    r"\b(?:read[\s-]?me|summ?ar(?:y|ies|ize|ise|ized|ised|izing|ising)|summery|overview|"
    r"what(?:'s|\s+is)\s+in\b|what\s+(?:does|do)\b.{0,80}?\bdo\b|"
    r"what(?:'s|\s+is)\s+(?:it|(?:this|that|the)(?:\s+(?:repo|repository|project))?)\s+(?:about|for)\b|"
    r"contents?\s+of|(?:show|open|read|get|fetch)\s+(?:me\s+)?(?:the\s+)?(?:file|source)\b)",
    re.IGNORECASE,
)
# "read me the release notes" is release-shaped and handled by
# P3-github-release first; this keeps a stray "read me the …" out of the
# README gate if that gate ever stands down.
_GITHUB_READ_ME_THE_RE = re.compile(r"\bread\s+me\s+(?:the|a|an|its|their|this|that)\b", re.IGNORECASE)

# Priority 3-github-release — github_release trigger keywords, checked
# before P3-github (a release-shaped instruction should get github_release,
# not a plain repo/code search) and standalone from _GITHUB_KEYWORDS — the
# whole point is that "fetch the oMLX 0.5.3 release notes" has no literal
# "github"/"repo" in it at all. Multi-word phrases only (no bare "release"
# — too weak a signal on its own, real false-positive risk against
# unrelated uses like "please release the report"); MCPToolDispatcher's
# own release-keyword strip list (used only for query derivation, after
# this gate has already fired) does include the bare word, since a false
# positive there costs nothing.
_GITHUB_RELEASE_KEYWORDS: frozenset[str] = frozenset({
    "release notes",
    "changelog",
    "latest release",
    "new release",
})

# Priority 3-hacker-news — hacker_news_search trigger keywords, same tier
# as _NEWS_KEYWORDS/_GITHUB_KEYWORDS (checked before P3 so a match wins over
# the generic web_search-only P3 branch). Bare "hn" is included (unlike
# _GITHUB_RELEASE_KEYWORDS' deliberate exclusion of bare "release") — it's
# standard tech/dev shorthand for Hacker News specifically, and
# _any_whole_word's \b-anchored matching already rules out the main false-
# positive risk (matching inside an unrelated word); accepted tradeoff:
# a rare bare "hn" used as some other two-letter token in an otherwise
# unrelated instruction would still misroute here.
# Priority 3-wikipedia — wikipedia_search trigger keywords (§14.21). Only
# the full word "wikipedia": bare "wiki" means the user's OWN wiki here
# (ingest, diff-only updates, pinned wiki pages — P1/P1b/P1c and the RAG
# corpus), so matching it would hijack those requests. _any_whole_word's
# \b anchoring still matches "wikipedia's".
# Priority 2b — list the user's own folders (2026-12-08,
# PLAN_list_files_in_chat.md). On 2026-12-07 "Give me list of the files in
# currently in my wiki." and "List all the file names in my wiki." fell to P6
# with nothing to answer from, and the model made the answer up. A match
# needs a listing ask AND a folder word, and no sign the question is about
# what the files say (that stays with P3c/P4: "what pages link to X", "what
# does my wiki say about Y").
_LIST_FILES_ENV_VAR: str = "LOCALIST_LIST_FILES_ENABLED"
# Priority 2-calendar (PLAN_calendar.md Phase 3): on unless set false.
# "/calendar" ignores it.
_CALENDAR_ENV_VAR: str = "LOCALIST_CALENDAR_ENABLED"

_APOS = r"(?:'|’)"
_LIST_FILES_NOUNS = r"(?:files?|pages?|documents?|docs|notes)"

_LIST_FILES_ASK_RE: re.Pattern[str] = re.compile(
    r"^\s*(?:(?:please|can\s+you|could\s+you|would\s+you|just)\s+)*list\b"
    r"|\blist\s+(?:all|every|out|the|my)\b"
    r"|\blist\s+of\b"
    rf"|\bshow\s+(?:me\s+)?(?:all\s+)?(?:of\s+)?(?:the\s+|my\s+)?(?:[a-z]+\s+)?{_LIST_FILES_NOUNS}\b"
    rf"|\bshow\s+(?:me\s+)?(?:everything\s+in\s+)?my\s+(?:wiki|vault|files|documents|docs)\s*[?.!]*$"
    rf"|\b(?:what|which)\s+(?:[a-z]+\s+)?{_LIST_FILES_NOUNS}\b"
    rf"|\bwhat(?:{_APOS}s|\s+is|\s+are)\s+(?:all\s+)?(?:the\s+{_LIST_FILES_NOUNS}\s+)?in\b"
    r"|\bwhat\s+do\s+i\s+have\s+in\b"
    rf"|\bhow\s+many\s+{_LIST_FILES_NOUNS}\b"
    r"|\bfile\s*names?\b"
)

# A question about what the files say, link to or cover — not a listing.
_LIST_FILES_CONTENT_RE: re.Pattern[str] = re.compile(
    r"\b(?:about|say|says|said|saying|links?|linked|linking|mentions?|mentioned"
    r"|references?|referenced|referencing|covers?|discuss(?:es)?|contains?|containing"
    r"|regarding|summar(?:y|ize|ise)|explain|describe)\b"
    r"|\brelated\s+to\b|\bpages?\s+(?:on|for)\b"
)

_LIST_FILES_WIKI_RE      = re.compile(r"\bwiki\b")      # never inside "wikipedia"
_LIST_FILES_VAULT_RE     = re.compile(r"\bvault\b")
_LIST_FILES_RAW_RE       = re.compile(r"\braw\b")
_LIST_FILES_GENERATED_RE = re.compile(r"\bgenerated\b|\bsaved\s+files\b")
_LIST_FILES_ALL_RE       = re.compile(r"\b(?:my|all)\s+(?:the\s+)?(?:files|documents|docs)\b")

_LIST_FILES_KIND_ORDER: tuple[str, ...] = ("wiki", "raw", "generated")


def list_files_kinds_for(lowered: str) -> list[str] | None:
    """
    The folders a listing request names, in wiki/raw/generated order; [] =
    all three ("my files"); None = no folder named (not a listing request).
    "vault" is the wiki plus the raw documents, as the persona defines it.
    """
    named: set[str] = set()
    if _LIST_FILES_WIKI_RE.search(lowered):
        named.add("wiki")
    if _LIST_FILES_VAULT_RE.search(lowered):
        named.update(("wiki", "raw"))
    if _LIST_FILES_RAW_RE.search(lowered):
        named.add("raw")
    if _LIST_FILES_GENERATED_RE.search(lowered):
        named.add("generated")
    if _LIST_FILES_ALL_RE.search(lowered):
        return []
    if not named:
        return None
    return [k for k in _LIST_FILES_KIND_ORDER if k in named]


def _slash_files_kinds(lowered_stripped: str) -> list[str]:
    """ "/files", "/files wiki", "/files raw generated" → kinds ([] = all three)."""
    named: set[str] = set()
    for word in re.findall(r"[a-z_]+", lowered_stripped[len("/files"):]):
        if word == "wiki":
            named.add("wiki")
        elif word == "vault":
            named.update(("wiki", "raw"))
        elif word == "raw":
            named.add("raw")
        elif word in ("generated", "generated_files", "saved"):
            named.add("generated")
    return [k for k in _LIST_FILES_KIND_ORDER if k in named]


_WIKIPEDIA_KEYWORDS: frozenset[str] = frozenset({
    "wikipedia",
})

# Kill switch for the keyword route above (default on; §14.21). Read at
# call time, same rationale as _RESEARCH_LOOP_ENV_VAR. "/wikipedia" ignores
# it — see _SLASH_COMMAND_TOOL_MAP.
_WIKIPEDIA_ENV_VAR: str = "LOCALIST_WIKIPEDIA_ENABLED"

_HACKER_NEWS_KEYWORDS: frozenset[str] = frozenset({
    "hacker news",
    "hackernews",
    "hn",
    "y combinator",
    "ycombinator",
})

# Priority 3 — explicit-date web search signal, independent of both
# _WEB_SEARCH_KEYWORDS and the semantic gates below. A query that names a
# specific calendar date (month + year, with or without a day) is a
# qualitatively different signal from the fuzzy semantic gates below: the
# model structurally cannot verify a specific date from training alone, so
# this is close to a hard rule rather than a threshold judgment call. Added
# to close a live gap where "Look up TSM's July 16 2026 earnings..." had no
# keyword hit and scored 0.573 on lookup_request — just under the 0.60
# gate — so no tool fired and the model produced an empty completion with
# zero grounding. Deliberately requires a month name (full or abbreviated)
# paired with a year, or an ISO date, rather than a bare 4-digit year —
# a bare year alone is too weak a signal and risks false positives on
# version/model numbers ("Windows 2000", "the SR-2026 model").
_MONTH_NAMES: tuple[str, ...] = (
    "january", "february", "march", "april", "may", "june", "july",
    "august", "september", "october", "november", "december",
    "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
)
_MONTH_ALTERNATION = "|".join(_MONTH_NAMES)
_EXPLICIT_DATE_PATTERN = re.compile(
    rf"""
    \b(?:{_MONTH_ALTERNATION})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+(?:19|20)\d{{2}}\b
  | \b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MONTH_ALTERNATION})\.?,?\s+(?:19|20)\d{{2}}\b
  | \b(?:{_MONTH_ALTERNATION})\.?\s+(?:19|20)\d{{2}}\b
  | \b(?:19|20)\d{{2}}-\d{{2}}-\d{{2}}\b
    """,
    re.IGNORECASE | re.VERBOSE,
)


def _has_explicit_date(text: str) -> bool:
    """
    True when `text` names a specific calendar date (month + year, with an
    optional day, in either order; or an ISO YYYY-MM-DD date). See the
    _EXPLICIT_DATE_PATTERN comment above for the false-positive rationale.
    """
    return bool(_EXPLICIT_DATE_PATTERN.search(text))

# Priority 3b — factual query keywords (trigger web search when corpus misses)
_FACTUAL_QUERY_KEYWORDS: frozenset[str] = frozenset({
    "when did",
    "what year",
    "who founded",
    "who invented",
    "who created",
    "where was",
    "how many",
    "what is the",
    "which company",
    "who was the first",
    "what was the first",
})

# Priority 4 — explicit wiki/vault query triggers
_WIKI_QUERY_KEYWORDS: frozenset[str] = frozenset({
    "check the wiki",
    "search the wiki",
    "what's in my vault",
    "what is in my vault",
    "look in the wiki",
    "from the wiki",
    "in the wiki",
    "vault",
})

# Priority 3 — URL fetch trigger keywords (explicit only)
_FETCH_KEYWORDS: frozenset[str] = frozenset({
    "fetch this",
    "fetch the url",
    "fetch this url",
    "read this link",
    "read this url",
    "open this link",
    "summarize this url",
    "summarize this link",
    "extract this",
})

# Priority 3 — file operation trigger keywords
_FILE_OP_KEYWORDS: frozenset[str] = frozenset({
    "read the file",
    "read file",
    "open the file",
    "create a file",
})

# Priority 3 — chart generation trigger keywords
# Deliberately narrow and imperative-verb-first, matching the
# chart_keyword_clear category from the diagnostic corpus
# (diagnostics/diag_shadow_chart_toolcall.py) that measured cleanly against
# real model behavior — same "deterministic, no false-positive-risk" style
# as _WEB_SEARCH_KEYWORDS/_FILE_OP_KEYWORDS above. Do not add broader/vaguer
# phrases (e.g. bare "chart", "graph", "plot") without re-running that
# diagnostic's corpus against them — see the _SEARCH_NEGATIVE_FILTER
# comments above for why vague triggers cause false positives (e.g. "explain
# what a bar chart is" must stay negative).
#
# 2026-07-20: "turn this into a {chart|bar chart|line chart|pie chart|
# graph}" and "turn this into something visual" added — a real gap between
# what the diagnostic corpus had already validated and what shipped.
# "Turn this into a pie chart: Chrome 65, Safari 19, Firefox 8, Edge 6,
# Other 2" (chart_keyword_clear, expects_tool=True) and "Turn this into
# something visual: Q1 100, Q2 150, Q3 130, Q4 180" (chart_semantic_implicit,
# expects_tool=True) are both in _CORPUS with no keyword covering them —
# caught live when the pie-chart instruction fell through to P6 instead of
# firing the chart tool. "turn this into a bar/line chart" and "turn this
# into a graph" are added alongside the corpus-confirmed pie-chart phrasing
# as the same template's other chart-type slots (same reasoning
# "make a chart"/"make a bar chart"/"make a line chart"/"make a pie chart"
# above already cover all four slots of their own template) — not
# independently corpus-validated strings, but the same pattern with the
# type swapped. Do not widen "turn this into a" further (e.g. dropping the
# chart-type/visual suffix) without a fresh diagnostic run — see the
# comment above.
_CHART_KEYWORDS: frozenset[str] = frozenset({
    "chart this",
    "make a chart",
    "make a bar chart",
    "make a line chart",
    "make a pie chart",
    "plot this",
    "plot these",
    "graph this",
    "graph these",
    "visualize this",
    "visualize these",
    "turn this into a chart",
    "turn this into a bar chart",
    "turn this into a line chart",
    "turn this into a pie chart",
    "turn this into a graph",
    "turn this into something visual",
})

# Priority 0b — questions about Localist itself (2026-12-09,
# PLAN_self_docs_wiki.md Phase 5). A message that names Localist and carries
# setup/troubleshooting wording (setup_help.SETUP_CUE_RE) is answered from
# the built-in docs, with no tools: before this, "Where do I put my web
# search API key in Localist?" matched P3 web search, found unrelated
# products and answered "I do not know". Runs before compound detection
# (which is what caught "web search") and stands aside for ingest, wiki
# edits, memory commands, links and explicit web-search requests.
_LOCALIST_NAME_RE: re.Pattern[str] = re.compile(r"\blocalist\b")
_ABOUT_LOCALIST_DEFER_RE: re.Pattern[str] = re.compile(
    r"https?://|\b(?:remember|forget)\b|\bsearch\s+(?:the\s+)?(?:web|internet|online)\b"
    r"|\bgoogle\b|\blook\s+(?:it\s+|this\s+)?up\s+online\b"
)
_BUILTIN_RAG_DOC_TYPES: tuple[str, ...] = tuple(sorted(BUILTIN_DOC_TYPES))

# Priority 0 — explicit slash-command tool bypass. A leading "/chart" or
# "/research" token forces that tool directly, ahead of every other
# priority: "/chart" bypasses _CHART_KEYWORDS matching, and "/research"
# bypasses both the research_intent semantic-upgrade threshold AND
# LOCALIST_RESEARCH_LOOP_ENABLED (normally required for "research" to ever
# enter tools_to_call at all — see _RESEARCH_LOOP_ENV_VAR below). See
# _priority0_slash_command().
_SLASH_COMMAND_TOOL_MAP: dict[str, str] = {
    "/chart":     "chart",
    "/research":  "research",
    # §14.21: forces wikipedia_search regardless of
    # LOCALIST_WIKIPEDIA_ENABLED, same "explicit command wins" rule as
    # /research and its flag.
    "/wikipedia": "wikipedia_search",
    # 2026-12-08: lists the user's folders; "/files wiki", "/files raw",
    # "/files generated" pick one. Ignores LOCALIST_LIST_FILES_ENABLED.
    "/files":     "list_files",
}

# Diagnostic Slot 1 — canonical template groups for semantic search-intent scoring.
# These strings are embedded at startup and used only for cosine-similarity logging;
# they do not gate any routing decision until a threshold prompt replaces this comment.
_SEARCH_INTENT_TEMPLATES: dict[str, tuple[str, ...]] = {
    # explicit_search_action / lookup_request: both trigger web_search, and
    # both are scored for every embedding model by keyword coverage
    # (_keyword_coverage(), _KEYWORD_COVERAGE_THRESHOLDS), not cosine — see
    # _KEYWORD_SCORED_GATES. Replaced 2026-10-20 (diagnostics/reports/
    # search_intent_v2_assessment_2026-10-20.md): the old lookup templates
    # were polite questions ("can you look up the release date for this")
    # while real searches are short commands ("look up <topic> next",
    # "search github for <thing>", "research <topic>"), and "look that up"
    # sat close enough to "look at this image" to fire on it. These are
    # lowercase, subject-free, avoid "look at" wording, and add "research
    # this topic" forms; earlier template history is in sessions-log.md.
    "explicit_search_action": (
        "search the web for this",
        "do a web search for this",
        "search online for this",
        "google this",
        "search the internet for this",
        "run a web search on this",
        "search github for this",
        "find web results about this",
    ),
    "lookup_request": (
        "look this up",
        "look up this topic",
        "look up information about this",
        "find out about this",
        "find information on this",
        "can you look this up for me",
        "what can you find out about this",
        "check online what the latest is on this",
        "research this topic",
        "do some research on this",
    ),
    "knowledge_request_open": (
        "what is this",
        "what do you know about this",
        "tell me about this",
        "explain this to me",
    ),
    "freshness_request": (
        "what's the latest on this",
        "what's the current status of this",
        "is there anything new about this",
    ),

    # New — a specialization of lookup_request: the user wants a specific,
    # extractable fact (price, spec, plan tier) run down, not a general
    # summary. Kept as its own group rather than folded into lookup_request
    # so it can carry its own threshold and be tuned independently, same
    # reasoning that already separates explicit_search_action (0.72) from
    # lookup_request (0.60). Only ever decides web_search -> research
    # upgrade in _priority3_tool — never gates whether a tool fires at
    # all, so it is intentionally scored/thresholded independently of the
    # explicit_search_action/lookup_request gates.
    #
    # v2 (2026-07-16): every template anchors on an explicit lookup/search
    # verb + a concrete object, replacing v1's bare interrogative forms
    # ("what does this cost") that syntactically collided with subjective
    # price-opinion utterances ("is this worth the price") — see
    # diagnostics/reports/research_intent_threshold_assessment_2026-07-16.md.
    "research_intent": (
        "look up the pricing for this product",
        "find out how much this subscription costs",
        "search for the price of this item",
        "check the current price of this plan",
        "find the pricing tiers for this service",
        "track down how much this product costs",
        "look up the specs and price for this product",
        "find the cost of this plan per month",
    ),
}

# Mirrors _SEARCH_NEGATIVE_FILTER below, scoped to research_intent's own
# collision: subjective price-opinion phrasing ("is this worth the price")
# shares cost/price vocabulary with real lookup requests but isn't asking
# for a number. The 2026-07-16 v1 diagnostic found this collision was
# threshold-unfixable (the negative scored above every true positive), the
# same failure shape as lookup_request's 2026-06-25 incident — so it's
# handled the same way: a substring pre-filter, not a threshold. Checked
# (alongside _SEARCH_NEGATIVE_FILTER, combined as _ALL_SEARCH_NEGATIVE_
# FILTERS below) in _semantic_search_intent() — see that method's 2026-07-16
# redesign docstring for the current two-step conflict-resolution behavior;
# a match no longer unconditionally skips scoring. The v2 diagnostic
# (research_intent_threshold_assessment_2026-07-16-v2.md) confirmed this
# fully resolves the raw collision: all 4 test utterances that match are
# intercepted before they can reach any gate absent a tie-break override.
_RESEARCH_NEGATIVE_FILTER: frozenset[str] = frozenset({
    "worth the price",
    "too expensive",
    "lot of money for",
    "can't believe how expensive",
})

_SEARCH_NEGATIVE_FILTER: frozenset[str] = frozenset({
    "search your memory",
    "search my previous messages",
    "search this conversation",
    "what did i just say",
    "what did you just say",
    "why didn't you search",
    "why did you search",
    "did you search",
    "what tool did you use",
    # 2026-06-26: identity/capability questions confirmed as false positives via
    # diagnostics/score_lookup_request_templates.py — these utterances cross the
    # lookup_request 0.60 gate due to syntactic (not semantic) similarity with the
    # four question-form templates added 2026-06-25 ("can you look up", etc.).
    "who are you",
    "what are you",
    "what can you do",
    "what can you help with",
    "what do you do",
    # 2026-06-27: greeting false positives confirmed via live diagnostic
    # (diagnostics/score_greeting_collisions.py) — these utterances cross
    # the lookup_request 0.60 gate. Live finding: "Hey LORA!" scored 0.612
    # on lookup_request, the same gate the 2026-06-25 update B threshold-
    # lowering commit named as the trigger for revisit on any live false
    # positive. Follow-up diagnostic ruled out length and greeting-category
    # as the operative mechanism; per-utterance data showed only a small
    # set of specific lead tokens ("hey", "hi", "what's up") carry the
    # anomalous score, not greetings as a class ("good morning", "hello"
    # do not collide). Bare "hi" and "hey" are deliberately NOT added here:
    # under this filter's substring-match mechanism, "hi" collides with
    # common words ("history", "this", "high", "vehicle", etc.) and would
    # silently suppress the semantic gate on unrelated legitimate queries.
    # "hey" has at least one known collision ("they"). Both are tracked as
    # a separate open item pending either a word-boundary-matched filter
    # path or a different mechanism — see LOCALIST-Architecture.md §10.4
    # open items. This entry covers only the multi-word forms, which are
    # safe under substring matching with no collisions found in testing.
    "hey lora",
    "hi there",
    "hey there",
    "what's up",
})

# Combined lookup set for the single substring-match pass in
# _semantic_search_intent()'s post-scoring negative-filter check (2026-07-16
# redesign) — one membership test covers both filters' phrases rather than
# two separate passes, since post-redesign both are handled identically
# (matched-phrase lookup -> conflict check -> optional tie-break), unlike
# the old pre-scoring behavior where they were checked as separate
# early-return blocks.
_ALL_SEARCH_NEGATIVE_FILTERS: frozenset[str] = _SEARCH_NEGATIVE_FILTER | _RESEARCH_NEGATIVE_FILTER

# Default document RAG cutoff — the cosine score a corpus document needs to
# count as relevant: Priority 4 Path B routes to RAG on it, Priority 3b treats
# the corpus as a miss below it, and ControllerAgent keeps Slot 4 sources at
# or above it. Per embedding model since 2026-10-20 — see
# resolve_rag_floor(); this is the fallback for a model with neither a
# hand-validated nor a calibrated value.
_CORPUS_SCORE_THRESHOLD: float = 0.55
# Slot [Fix 1] — semantic search-intent gating thresholds.
# knowledge_request_open and freshness_request are deliberately
# excluded from gating — see Diagnostic 2 findings: a non-search
# utterance ("Explain this code to me.") scored 0.795 on
# knowledge_request_open, higher than 5 of 10 real positive
# paraphrases, because that group's templates are generically
# conversational. freshness_request showed one ambiguous negative
# (0.642, inside the positive range) and has not been independently
# stress-tested. Both groups remain computed and logged for future
# tuning but must never gate tools_to_call until separately re-evaluated.
#
# explicit_search_action and lookup_request no longer have a bare-constant
# "tuned" tier here — see _VALIDATED_MODEL_THRESHOLDS / _LEXICAL_FALLBACK_
# THRESHOLDS below and resolve_gate_tiers() for the current per-gate,
# per-model resolution. (Historical note: this project ran a hand-tuned
# threshold tier against mlx-community/embeddinggemma-300m-4bit before that
# model was retired 2026-09 — see sessions-log.md for that history.)


# ---------------------------------------------------------------------------
# Priority 5 — episodic-relevance semantic gate (2026-07-23)
#
# Live failure: "Help me prepare for the upcoming Claude Impact Lab on
# August 6th." matched none of _EPISODIC_KEYWORDS (see
# Planner._priority5_episodic()), so fetch_episodic never turned on and a
# real matching episode in the episodes bank was never retrieved. Added a
# semantic fallback, structurally mirroring _semantic_search_intent()'s
# pattern (own template set, precomputed embeddings, tuned threshold) — but
# deliberately kept as its OWN separate mechanism, not folded into
# _SEARCH_INTENT_TEMPLATES above. Those carry
# _ALL_SEARCH_NEGATIVE_FILTERS / _resolve_negative_filter_conflict, which
# are search-intent-specific collision handling with nothing to do with
# episodic relevance — reusing that path risked an unrelated P3 filter
# match silently suppressing this signal.
#
# Template phrases are anchored on an explicit personal/calendar referent
# ("my upcoming event", "my calendar", "we planned/discussed/decided") — the
# same "object-specificity fix" already applied to lookup_request/
# research_intent above, after a first round using bare "help me"/"remind
# me" verb phrasing collided with generic requests like "Remind me how
# photosynthesis works." (see the diagnostic report for both rounds).
#
# Threshold picked empirically, not guessed:
# diagnostics/reports/episodic_relevance_semantic_gate_2026-07-23.md — 8/10
# true positives (including the exact triggering utterance, 0.7742) and
# 19/20 true negatives on a 30-utterance battery against the live tuned
# model. Small-N, not a large formal corpus — ship to observe, revisit if
# live behavior disagrees, same posture already used for
# explicit_search_action's threshold history above.
# Priority 5's deterministic signal: phrases that refer to what the user
# told the assistant or to the user's own stored context, matched on word
# boundaries. Replaced a substring-matched list (2026-10-20) whose generic
# words — "before", "wrong", "decided", "previously", "what do you know",
# "preference", "workflow", "correction" — fired on requests needing no
# memory ("what's wrong with this regex", "what happened before the french
# revolution"): 4 of 32 real typed requests and 4 of 14 held-out negatives,
# against 0 and 0 for this list, with the same positives caught
# (diagnostics/reports/memory_check_assessment_2026-10-20.md).
_EPISODIC_RECALL_PHRASES: tuple[str, ...] = (
    "do you remember", "you remember", "what do you know about me", "you know about me",
    "what did i tell you", "what have i told you", "did i tell you", "did i mention",
    "i told you", "as i mentioned", "remind me what", "who am i", "my name",
    "my project", "my setup", "my environment", "my preference", "my preferences",
    "my usual", "last time we", "we discussed", "we decided", "we talked about",
    "we planned", "what we decided",
)
# "my <up to two words> <context noun>" — "my formatting preferences",
# "my dev setup" — which the fixed phrases above would miss (existing routing
# tests caught "what is my workflow preference?" during the 2026-10-20 build).
_EPISODIC_CONTEXT_NOUNS: tuple[str, ...] = (
    "preference", "preferences", "workflow", "workflows", "setup", "environment", "usual",
)
_EPISODIC_RECALL_RE: re.Pattern[str] = re.compile(
    r"\b(" + "|".join(re.escape(p) for p in _EPISODIC_RECALL_PHRASES) + r")\b"
    r"|\b(my(?: [a-z0-9'-]+){0,2} (?:" + "|".join(_EPISODIC_CONTEXT_NOUNS) + r"))\b"
)

_EPISODIC_RELEVANCE_TEMPLATES: tuple[str, ...] = (
    "help me prepare for my upcoming event",
    "what do I have coming up on my calendar",
    "remind me what we planned for this",
    "catch me up on what we discussed before",
    "what is on my schedule this week",
    "help me get ready for my appointment",
    "what did we decide about this before",
)

# Canonical names of the four semantic gates, shared by _VALIDATED_MODEL_
# THRESHOLDS, MemoryManager's embedding_model_thresholds table, and
# threshold_calibration.CalibrationResult — used to walk the tiered
# resolution in Planner.__init__ per gate rather than all-or-nothing.
_GATE_NAMES: tuple[str, ...] = (
    "explicit_search_action", "lookup_request", "research_intent", "episodic_relevance",
)

# ---------------------------------------------------------------------------
# Per-model validated thresholds — the highest-trust threshold tier, added
# 2026-09-05 (docs/architecture/16-runtime-backend-layer.md §16.15) after a
# live report that switching the desktop build's embedding source to
# nomic-embed-text (the only local embedding path available there) silently
# disabled episodic-relevance/search-intent semantic gating entirely,
# missing a known-relevant "user owns an Xbox" memory on an Xbox-related
# question. Cosine similarity is not portable across embedding models — the
# same utterance pair can score very differently under a different model's
# geometry — so a model's thresholds are only ever read from here (or from
# the lower tiers below) when that exact model has its own measured entry;
# there is no longer a global default tier.
#
# Fails closed, same posture as context_profile.py's _VALIDATED_LOCAL_TIERS:
# only a model with its own entry here, measured against these exact
# template sets via diagnostics/nomic_embed_text_threshold_probe.py, gets a
# threshold set from THIS dict. A model with no entry here no longer falls
# straight through to full gating disablement, though — see
# PLAN_semantic_gating_calibration.md: Planner.__init__ next checks a
# persisted, in-app-measured threshold set (MemoryManager.
# embedding_model_thresholds, surfaced via the calibrated_thresholds
# constructor param) before disabling a gate outright. This dict remains
# the highest-trust tier — hand-reviewed, not just auto-measured — and takes
# priority over a persisted row for the same model/gate if both exist.
# Resolution is per-gate, not per-model: a model can be "validated" for one
# gate, "auto-calibrated" for another, and "disabled" for a third.
#
# nomic-embed-text:latest, measured 2026-09-05 (diagnostics/reports/
# nomic_embed_text_threshold_assessment_2026-09-05.md), against the real
# Ollama daemon — no clean positive/negative separation exists for any of
# the four gates under this model (same "no clean separation, ship to
# observe" character the original MLX thresholds' own history already has
# in several places in this file), so each value below is the best
# available trade-off, not a perfect split:
#   - lookup_request=0.62: preserves 3/3 Cat-C true positives at a cost of
#     4/17 Cat-A/D false positives — the same "can/could/would you + [verb]"
#     modal-question collision already known and accepted for the tuned
#     lookup_request's own 0.60 value elsewhere in this file, just a
#     larger residual under this model's geometry.
#   - explicit_search_action=0.68: no real ESA-positive battery exists in
#     the probe (a gap inherited from the original tuning diagnostics, which
#     never built one either); picked as the lowest value clearing all 17
#     Cat-A/D negatives, matching the only available positive proxy
#     (Cat-C's max ESA score here is 0.5693, well under 0.68).
#   - research_intent=0.58: 8/10 Category-T true positives survive against
#     2/16 remaining FP-pool items.
#   - episodic_relevance=0.62: 9/13 positive-battery utterances survive
#     (including "What games do I play?", 0.6179) against 0/20 negatives —
#     clean on the negative side. KNOWN GAP, not fixed by this threshold
#     choice: "What console do I own?" (0.5092) and "Tell me about my
#     Xbox." (0.5112) score too low to cross ANY threshold that also keeps
#     negatives out (max negative score in the battery is 0.6163) — this is
#     a template-coverage gap (_EPISODIC_RELEVANCE_TEMPLATES is anchored on
#     calendar/planning phrasing — "my upcoming event", "my calendar" — not
#     general personal-fact/possession phrasing), independent of embedding
#     model or threshold choice, and not addressed by this change. The
#     deterministic _EPISODIC_KEYWORDS list is the current fallback for
#     that category of query and does not include hobby/possession terms
#     either — a separate, not-yet-scoped follow-up.
_VALIDATED_MODEL_THRESHOLDS: dict[str, dict[str, float]] = {
    # explicit_search_action 0.68 / lookup_request 0.62 retired 2026-10-20:
    # those gates are keyword-scored for every model (_KEYWORD_SCORED_GATES);
    # on the v2 battery these values caught 15% of held-out searches with
    # 18% false alarms (search_intent_v2_assessment_2026-10-20.md).
    "nomic-embed-text:latest": {
        "research_intent":        0.58,
        "episodic_relevance":     0.62,
    },
}


# ---------------------------------------------------------------------------
# Episodic recall floor — the min_score ControllerAgent passes to
# EpisodicMemoryReader.by_similarity() for semantic episodic recall (Mode 3).
# Not a Planner gate: the episodic_relevance gate above decides whether
# episodic fetch runs; this floor decides which episodes it returns.
#
# Per model, because cosine scales differ (docs/architecture/
# 16-runtime-backend-layer.md §16.28, diagnostics/reports/
# episodic_recall_floor_assessment_2026-10-19.md). The old single 0.45 kept
# only 52% of right episodes for embeddinggemma-300m-4bit (it ranks well
# but scores low), while nomic-embed-text:latest at 0.45 injected memory
# into 60% of off-topic questions and ~3 wrong episodes per real question.
# Measured floors (recall / off-topic FP / wrong episodes per question):
#   nomic-embed-text:latest   0.55 — 68% / 7% / 0.4
#   embeddinggemma-300m-4bit  0.37 — 87% / 0% / 0.7  (worst off-topic 0.367:
#                                    a narrow margin; revisit with more data)
# Hand-validated from a synthetic fixture (31 positive / 15 negative
# queries, threshold_calibration_fixtures.RECALL_*), so estimates to within
# a few hundredths. Other models use their calibrated floor
# (threshold_calibration.calibrate_recall_floor(), persisted with the gate
# thresholds) when one calibrated cleanly, else the old 0.45
# (_DEFAULT_EPISODIC_RECALL_FLOOR). Live calibration reproduces both values
# below exactly.
_EPISODIC_RECALL_FLOORS: dict[str, float] = {
    "nomic-embed-text:latest":  0.55,
    "embeddinggemma-300m-4bit": 0.37,
}
_DEFAULT_EPISODIC_RECALL_FLOOR = 0.45


def resolve_episodic_recall_floor(
    embedding_model_name:  str | None,
    calibrated_thresholds: dict[str, float] | None = None,
) -> float:
    """The episodic recall min_score for `embedding_model_name`, with the
    same precedence as the gates: hand-validated (_EPISODIC_RECALL_FLOORS),
    then this model's calibrated floor (calibrated_thresholds
    ["episodic_recall_floor"], from MemoryManager.get_calibrated_thresholds()),
    then the 0.45 default — also for keyword-only (None), where
    by_similarity() scores by BM25 and the floor doesn't apply anyway."""
    if embedding_model_name is None:
        return _DEFAULT_EPISODIC_RECALL_FLOOR
    if embedding_model_name in _EPISODIC_RECALL_FLOORS:
        return _EPISODIC_RECALL_FLOORS[embedding_model_name]
    calibrated = (calibrated_thresholds or {}).get("episodic_recall_floor")
    return calibrated if calibrated is not None else _DEFAULT_EPISODIC_RECALL_FLOOR


# ---------------------------------------------------------------------------
# Profile-fact threshold — the min cosine ControllerAgent._score_profile_facts()
# needs before a user-profile line goes into Slot 3b (03-unified-prompt-
# contract §3.6). Profile injection runs on every route, P6 included, so this
# threshold is its only gate.
#
# Per model, measured 2026-10-20 (diagnostics/reports/
# profile_fact_threshold_assessment_2026-10-20.md) on the synthetic
# threshold_calibration_fixtures.PROFILE_* battery and checked against the
# real profile. The old single 0.45 put profile lines into 70% of off-topic
# questions under nomic (0.52: 20%, same recall), and the maximum 5 lines
# into every off-topic question under embeddinggemma-2 (its calibrated
# 0.72: 20%, same recall). For EmbeddingGemma 300M 0.45 is already right:
# calibration picks 0.40, which on the real profile raised off-topic
# injection from 10% to 50% with no recall gain — hence hand-validated here
# under both the oMLX and the Ollama name, so calibration can't move it.
# Other models use their calibrated threshold
# (threshold_calibration.calibrate_profile_threshold(), persisted with the
# gate thresholds) when it calibrated cleanly, else 0.45.
_PROFILE_FACT_THRESHOLDS: dict[str, float] = {
    "nomic-embed-text:latest":  0.52,
    "embeddinggemma-300m-4bit": 0.45,
    "embeddinggemma:latest":    0.45,
}
_DEFAULT_PROFILE_FACT_THRESHOLD = 0.45


# ---------------------------------------------------------------------------
# Document RAG cutoff, per model (2026-10-20, diagnostics/reports/
# rag_cutoff_assessment_2026-10-20.md). The fixed 0.55 was right for nomic
# and wrong both ways for EmbeddingGemma: EmbeddingGemma 300M scores low and
# kept only half the right documents on the user's real corpus (calibrated
# 0.42: all of them, 0% general off-topic), while embeddinggemma-2 scores
# high and gave every question — off-topic included — documents and a RAG
# route (calibrated 0.76: all right documents, 0–4% off-topic). Measured
# through the real query_corpus() on the synthetic RAG_* battery and checked
# on the user's documents. nomic keeps 0.55 by hand (its calibration lands
# one grid step away, 0.56). Other models use their calibrated floor
# (threshold_calibration.calibrate_rag_floor(), persisted with the gate
# thresholds), else _CORPUS_SCORE_THRESHOLD.
_RAG_SOURCE_FLOORS: dict[str, float] = {
    "nomic-embed-text:latest": 0.55,
}


def resolve_rag_floor(
    embedding_model_name:  str | None,
    calibrated_thresholds: dict[str, float] | None = None,
) -> float:
    """The document RAG cutoff for `embedding_model_name`: hand-validated
    (_RAG_SOURCE_FLOORS), then calibrated (calibrated_thresholds
    ["rag_source_floor"]), then _CORPUS_SCORE_THRESHOLD — also for
    keyword-only (None), where documents are BM25-scored and the source
    filter doesn't apply to them anyway."""
    if embedding_model_name is None:
        return _CORPUS_SCORE_THRESHOLD
    if embedding_model_name in _RAG_SOURCE_FLOORS:
        return _RAG_SOURCE_FLOORS[embedding_model_name]
    calibrated = (calibrated_thresholds or {}).get("rag_source_floor")
    return calibrated if calibrated is not None else _CORPUS_SCORE_THRESHOLD


def resolve_profile_fact_threshold(
    embedding_model_name:  str | None,
    calibrated_thresholds: dict[str, float] | None = None,
) -> float:
    """The profile-fact min cosine for `embedding_model_name`, with the same
    precedence as the episodic recall floor: hand-validated
    (_PROFILE_FACT_THRESHOLDS), then this model's calibrated threshold
    (calibrated_thresholds["profile_fact_threshold"]), then 0.45 — also for
    keyword-only (None), where no profile line is embedded anyway."""
    if embedding_model_name is None:
        return _DEFAULT_PROFILE_FACT_THRESHOLD
    if embedding_model_name in _PROFILE_FACT_THRESHOLDS:
        return _PROFILE_FACT_THRESHOLDS[embedding_model_name]
    calibrated = (calibrated_thresholds or {}).get("profile_fact_threshold")
    return calibrated if calibrated is not None else _DEFAULT_PROFILE_FACT_THRESHOLD


# ---------------------------------------------------------------------------
# Lexical/BM25 fallback tier — the fifth, model-independent threshold tier
# (PLAN_semantic_gating_calibration.md §9), sitting below "auto-calibrated"
# and above "disabled" in resolve_gate_tiers()'s per-gate resolution.
#
# Unlike every other threshold in this file, these don't score cosine
# similarity against embed_fn output — they score bm25.score_documents()
# against the SAME _SEARCH_INTENT_TEMPLATES / _EPISODIC_RELEVANCE_TEMPLATES
# trigger phrases (see Planner._lexical_search_intent_scores() /
# _lexical_episodic_relevance()). Since BM25 operates on the raw request
# text and never touches an embedding model at all, this tier applies
# identically regardless of which embedding model is active — or whether
# one is configured at all. That's also why it's calibrated ONCE, offline,
# and checked into source here rather than needing a live per-model
# calibration UI flow of its own: diagnostics/calibrate_lexical_fallback_
# thresholds.py, re-run only if the fixture battery or BM25 scoring itself
# changes, not per embedding model.
#
# Values below are Youden's-J-optimal (same selection method as the
# embedding-based tiers, deliberately — this tier is realistically the
# DOMINANT experience for many end users, who are unlikely to know they
# need two different Ollama models, one chat and one embedding, loaded to
# get real semantic gating at all; it earns the same rigor, not a cheaper
# heuristic) against threshold_calibration_fixtures.py, scored 2026-09-06.
# All four gates cleared _MIN_ACCEPTABLE_J (threshold_calibration.py) —
# no gate needed to fall through past this tier to disabled.
# BM25 scores are unbounded (bm25.py's module docstring), so these numbers
# have no relationship to the 0-1 cosine-similarity scale used everywhere
# else in this file — never compare a BM25 score against a value from
# _VALIDATED_MODEL_THRESHOLDS or vice versa.
#
# explicit_search_action / lookup_request left this table 2026-10-20: they
# are keyword-coverage scored for every model now (_KEYWORD_COVERAGE_
# THRESHOLDS below). BM25 was length-biased for them — long pasted messages
# scored 12–16 against ~2.7 thresholds and fired a web search
# (search_intent_baseline_2026-10-20.md).
_LEXICAL_FALLBACK_THRESHOLDS: dict[str, float] = {
    "research_intent":        3.144647104366297,
    "episodic_relevance":     3.3990800432380546,
}


# ---------------------------------------------------------------------------
# Keyword-coverage search detection (2026-10-20) — how explicit_search_action
# and lookup_request decide whether a request wants a web search, for EVERY
# embedding model and for keyword-only alike. Their resolved tier is always
# "keyword" (resolve_gate_tiers()); no hand-validated or calibrated cosine
# value applies to them, and calibration doesn't measure them.
#
# Why not cosine: on a realistic battery with hard negatives (attached
# files, opinions, follow-ups, local lookups, long pasted text) no embedding
# model separated search requests from the rest — every model's search gates
# calibrated inconclusive, and nomic's hand-validated values caught 15% of
# held-out searches with 18% false alarms. This score caught 100% / 24% on
# held-out data and 5 of 6 real searches with 1 false alarm in 32 requests
# (diagnostics/reports/search_intent_v2_assessment_2026-10-20.md, variant L3).
#
# Score: the best share, over a gate's templates, of the template's content
# words (_KEYWORD_STOPWORDS removed) that appear in the request — counted
# only when at least two of them match (one, for a one-word template, and
# then only as the request's first word: "google the hours", not "made by
# google"). A request that STARTS with a search verb
# (_KEYWORD_LEAD_VERBS: "research measures a and b") scores 0.5 even
# without a template match. Times min(1, _KEYWORD_LENGTH_PIVOT / request
# tokens) — long messages are rarely search commands. 0–1.
#
# The two-word rule is from Phase C (2026-10-20): with single-word matches
# allowed, existing routing tests showed one generic word firing a search
# ("check the wiki for …", "are you made by google", "i searched online
# for …", "read the file about that github project"). Measured through
# Planner.route(): held-out 10/13 caught, 1 false of 17; real requests 4/6
# caught, 0 false of 26; 0 false on the routing tests' phrases, against 6
# for single-word matching.
#
# Thresholds are Youden's-J-optimal on the calibration part of the v2
# search battery (threshold_calibration_fixtures.*_V2, heldout_split()),
# re-derived by threshold_calibration.calibrate_lexical_thresholds() /
# diagnostics/calibrate_lexical_fallback_thresholds.py — never per model.
_KEYWORD_SCORED_GATES: tuple[str, ...] = ("explicit_search_action", "lookup_request")
_KEYWORD_STOPWORDS: frozenset[str] = frozenset(
    "a an the this that these those it is are was be to of for on in at about and or "
    "me my you your i we can could would will please do does what how".split()
)
_KEYWORD_LENGTH_PIVOT: int = 12
_KEYWORD_LEAD_VERBS: frozenset[str] = frozenset({"search", "google", "research"})
_KEYWORD_COVERAGE_THRESHOLDS: dict[str, float] = {
    "explicit_search_action": 0.5,
    "lookup_request":         0.5,
}


def _keyword_coverage(lowered: str, phrases: tuple[str, ...]) -> float:
    """Keyword-coverage score of `lowered` against a gate's templates — see
    _KEYWORD_COVERAGE_THRESHOLDS. 0.0 when no template has a content word."""
    tokens = _bm25.tokenize(lowered)
    present = set(tokens)
    first = tokens[0] if tokens else None
    coverage = 0.0
    for phrase in phrases:
        words = {w for w in _bm25.tokenize(phrase) if w not in _KEYWORD_STOPWORDS}
        if not words:
            continue
        matched = len(words & present)
        if matched < min(2, len(words)):
            continue
        if len(words) == 1 and first not in words:
            continue
        coverage = max(coverage, matched / len(words))
    if coverage == 0.0 and first in _KEYWORD_LEAD_VERBS:
        coverage = 0.5
    return coverage * min(1.0, _KEYWORD_LENGTH_PIVOT / max(1, len(tokens)))


# ---------------------------------------------------------------------------
# research_intent upgrade  (web_search -> research, plain on/off — no
# shadow phase)
#
# Unlike the P6-fallthrough classifier below, this doesn't ship shadow-first.
# 2026-07-16 decision: single-user, non-production app — the shadow-first
# rollout discipline used elsewhere in this file exists to de-risk a
# threshold change against real multi-user traffic before it can affect a
# live answer; that risk doesn't apply here. Plain on/off switch instead,
# read at call time (not cached) so flipping backend/.env doesn't require
# reconstructing the Planner — same rationale as _TOOL_FALLBACK_ENV_VAR.
# ---------------------------------------------------------------------------
_RESEARCH_LOOP_ENV_VAR: str = "LOCALIST_RESEARCH_LOOP_ENABLED"

# research_intent's own threshold now lives in _VALIDATED_MODEL_THRESHOLDS /
# _LEXICAL_FALLBACK_THRESHOLDS like the other three gates — see
# resolve_gate_tiers() and Planner.__init__ for the per-model, per-gate
# resolution. (Historical note: the original 0.65 value was picked from
# diagnostics/reports/research_intent_threshold_assessment_2026-07-16-v2.md
# against the now-retired tuned model.)


# ---------------------------------------------------------------------------
# Negative-filter conflict resolution  (2026-07-16 redesign)
#
# _semantic_search_intent() checks _ALL_SEARCH_NEGATIVE_FILTERS AFTER
# scoring, not before — see that method's docstring for the full rationale.
# This prompt backs the single bounded inference call
# (_resolve_negative_filter_conflict) made only when a filter phrase
# matched AND some gated group's score cleared its own threshold anyway;
# validated in diagnostics/reports/negative_filter_tiebreak_assessment_
# 2026-07-16.md (11/11 accuracy on the operationally-reachable subset)
# before being wired in here.
# ---------------------------------------------------------------------------
_NEGATIVE_FILTER_TIEBREAK_SYSTEM_PROMPT: str = (
    "You are a routing classifier, not a conversational assistant. The "
    "instruction below matched a known phrase pattern that is usually NOT "
    "a request to search for or look up information (e.g. a subjective "
    "opinion, a greeting, an identity question) but also scored high on "
    "semantic similarity to real search-intent phrasing — an ambiguous "
    "case. Decide which one it actually is. Respond with exactly one "
    "word: lookup or other."
)


# ---------------------------------------------------------------------------
# P6-fallthrough tool-need classifier  (feature-flagged, shadow-first)
#
# Fires only when P1, P2, P3-news, P3/3b/3c, and P4 have all found no match for the
# turn — i.e. routing is about to fall through past Priority 5 toward
# Priority 6. Two hard gates run before any model call (see
# Planner._classify_tool_fallback); the flag below is a third, coarser gate
# checked before that method is even invoked.
# ---------------------------------------------------------------------------

# Read at call time (not cached at import/construction) so tests and ops
# tooling can flip modes without reconstructing the Planner instance.
_TOOL_FALLBACK_ENV_VAR: str = "LOCALIST_TOOL_FALLBACK_CLASSIFIER"

# Read at call time, same rationale as _TOOL_FALLBACK_ENV_VAR. Gates whether
# _classify_tool_fallback()'s Gate 1 (prior-turn tool state) check runs at
# all; default ("on"/unset) preserves existing behavior exactly. Setting
# this to "off" lets live testing observe what Gate 1 would have blocked,
# via the "would have gated if enabled" log line.
_GATE1_ENV_VAR: str = "LOCALIST_TOOL_FALLBACK_GATE1"

_TOOL_FALLBACK_VALID_MODES: frozenset[str] = frozenset({"off", "shadow", "active"})

# The only values the classifier prompt is allowed to resolve to. Anything
# else — empty string, prose, garbage — parses to None, identical to "none".
_TOOL_FALLBACK_TOOL_NAMES: frozenset[str] = frozenset({
    "web_search", "file_op", "url_fetch",
})

_TOOL_FALLBACK_SYSTEM_PROMPT: str = (
    "You are a routing classifier, not a conversational assistant. Given a "
    "user instruction, decide whether answering it requires calling an "
    "external tool. Respond with exactly one word and nothing else: "
    "web_search, file_op, url_fetch, or none."
)


# ---------------------------------------------------------------------------
# Graph-query extraction and name resolution  (P3c, Phase C Step 3a)
#
# extract_graph_query() and resolve_graph_target() are pure, stateless
# functions with zero MemoryManager dependency. The caller (ControllerAgent /
# route(), wired in Step 3b) injects the real stem list at call time.
# ---------------------------------------------------------------------------

# Pattern B — incoming backlink lead-phrases, sorted longest-first.
# Longest-first ordering is load-bearing: a shorter phrase must not
# shadow a longer, more specific one that is also a prefix of the
# instruction (even if no collision exists in the current set, any
# future addition could introduce one).
_BACKLINK_LEAD_PHRASES: tuple[str, ...] = (
    "show me backlinks for",
    "what pages link to",
    "backlinks for",
    "what links to",
    "what references",
    "what mentions",
)

# Pattern C — outgoing lead-phrases, same longest-first principle.
_OUTGOING_LEAD_PHRASES: tuple[str, ...] = (
    "show outgoing links for",
    "outgoing links for",
    "what links from",
    "links from",
)

# Token-overlap stopwords for Tier 2 name resolution.
_GRAPH_STOPWORDS: frozenset[str] = frozenset({
    "the", "a", "an", "of", "to", "in", "on", "for", "is", "are",
    "and", "or", "page", "pages", "about", "that",
})

# Pattern A compiled regex (module-level, evaluated once at import time).
_PATTERN_A_OUTGOING: re.Pattern[str] = re.compile(
    r"what does (.+?) link to\??\.?$", re.IGNORECASE
)


def _normalize_graph_text(text: str) -> str:
    # Identical to wiki_agent._validate_links() / build_graph._normalize():
    # link_text.lower().replace(" ", "-").
    # .strip() is added here because remainder may carry incidental leading/
    # trailing whitespace that the write-time normalizer never sees (link_text
    # there always comes pre-trimmed from XML parsing).
    return text.lower().strip().replace(" ", "-")


def extract_graph_query(instruction: str) -> tuple[str, str] | None:
    """
    Attempt to extract a (direction, remainder) pair from `instruction`
    using three deterministic patterns. Returns None if no pattern matches.

    direction : "incoming" | "outgoing"
    remainder : whatever text follows/is captured by the matched
                pattern — passed directly to resolve_graph_target()
                with no further cleanup, even if empty.
    """
    instruction = instruction.strip()

    # Pattern A is checked first because it is a regex anchored at both
    # ends (re.match + $ anchor) and syntactically more specific than B/C's
    # startswith checks. Checking it first avoids any ambiguity on inputs
    # that match "what does X link to" — no B/C phrase can compete with that
    # anchored form, but testing A before B/C makes the priority explicit.
    m = _PATTERN_A_OUTGOING.match(instruction)
    if m:
        return ("outgoing", m.group(1).strip())

    # Normalize for B and C: lowercase, strip surrounding whitespace, then
    # strip trailing punctuation so "What links to X?" and "what links to X"
    # reach the same startswith comparison.
    normalized = instruction.strip().lower().rstrip("?.")

    # Pattern B — incoming: longest-first ordering prevents a shorter phrase
    # from matching before a longer, more specific one.
    for phrase in _BACKLINK_LEAD_PHRASES:
        if normalized.startswith(phrase):
            return ("incoming", normalized[len(phrase):].strip())

    # Pattern C — outgoing: same longest-first principle as Pattern B.
    for phrase in _OUTGOING_LEAD_PHRASES:
        if normalized.startswith(phrase):
            return ("outgoing", normalized[len(phrase):].strip())

    return None


def extract_diff_query(instruction: str) -> str | None:
    """
    Attempt to extract the page-naming remainder from `instruction` for a
    Priority 1b diff-only wiki-update instruction. Returns None if no
    _DIFF_KEYWORDS lead phrase matches.

    Mirrors extract_graph_query()'s Pattern B/C lead-phrase stripping:
    normalize (lowercase, strip, drop trailing punctuation), then check
    _DIFF_LEAD_PHRASES longest-first so a shorter phrase never shadows a
    longer, more specific one. The returned remainder is passed directly to
    resolve_graph_target() with no further cleanup — that pipeline's Tier 1
    substring match handles a remainder that also carries trailing
    free-text description (e.g. "page x to reflect the new backend"),
    since the target stem still appears as a substring of the normalized
    remainder.
    """
    normalized = instruction.strip().lower().rstrip("?.")
    for phrase in _DIFF_LEAD_PHRASES:
        if normalized.startswith(phrase):
            return normalized[len(phrase):].strip()
    return None


def resolve_graph_target(
    remainder:       str,
    candidate_stems: list[str],
) -> str | None:
    """
    Resolve `remainder` (raw extracted text) against `candidate_stems`
    (a list of existing page stems, e.g. ["how-localist-works",
    "localist-build-order", ...]) using a three-tier deterministic
    pipeline. Returns the single matching stem, or None if resolution
    is ambiguous or finds no match (both cases are identical from the
    caller's perspective — never distinguish "zero" from "multiple").
    """
    normalized = _normalize_graph_text(remainder)

    # Tier 1 — symmetric substring match.
    # Match if: normalized remainder is a substring of the stem, OR the
    # stem is a substring of the normalized remainder (either direction).
    tier1 = [
        stem for stem in candidate_stems
        if normalized in stem or stem in normalized
    ]
    if len(tier1) == 1:
        return tier1[0]
    if len(tier1) > 1:
        # Multi-match: ambiguous. Never tiebreak — return None immediately.
        return None
    # Zero Tier 1 matches → fall through to Tier 2.

    # Tier 2 — token-overlap fallback (only reached when Tier 1 found zero).
    query_tokens = set(normalized.split("-")) - _GRAPH_STOPWORDS
    if len(query_tokens) < 2:
        # Too few meaningful tokens to score reliably; skip Tier 2 entirely
        # and fall through to Tier 3 (return None). This is the "skipped,
        # not scored" path — a low ratio is not the reason for the None here.
        return None

    # Asymmetric ratio: intersection / query-token count (NOT Jaccard).
    # Rewards stems where most of the query's meaningful words are present;
    # does not penalise stems for having more tokens than the query.
    tier2 = [
        stem for stem in candidate_stems
        if len(query_tokens & set(stem.split("-"))) / len(query_tokens) >= 0.5
    ]
    if len(tier2) == 1:
        return tier2[0]
    return None  # zero or ambiguous — Tier 3 fallthrough (return None)


def resolve_gate_tiers(
    embedding_model_name:  str | None,
    calibrated_thresholds: dict[str, float] | None = None,
) -> dict[str, str]:
    """
    Pure per-gate trust-tier resolution — _VALIDATED_MODEL_THRESHOLDS ->
    calibrated_thresholds -> _LEXICAL_FALLBACK_THRESHOLDS -> disabled.
    Returns all four _GATE_NAMES as keys, each mapped to "validated" /
    "auto-calibrated" / "lexical-fallback" / "disabled" — or "keyword" for
    _KEYWORD_SCORED_GATES, which are keyword-coverage scored for every model
    regardless of the rest of the chain.

    Extracted so GET /health can show the same per-gate trust badges
    Planner.__init__ resolves internally, without constructing a full
    Planner (which also pre-embeds every template — wasteful for a health
    check that only needs the tier labels, not the actual threshold
    values). Planner.__init__ calls this too, so the two can never drift.

    embedding_model_name=None (true keyword-only — embed_fn is also None
    in that case) has no entry in _VALIDATED_MODEL_THRESHOLDS or any
    calibrated_thresholds, so it flows through the same per-gate loop as
    any other unrecognized model and naturally resolves to
    "lexical-fallback" for all four gates (since _LEXICAL_FALLBACK_
    THRESHOLDS covers all four) — no special-casing needed.
    """
    validated  = _VALIDATED_MODEL_THRESHOLDS.get(embedding_model_name, {}) if embedding_model_name else {}
    calibrated = calibrated_thresholds or {}
    tiers: dict[str, str] = {}
    for name in _GATE_NAMES:
        if name in _KEYWORD_SCORED_GATES:
            # Keyword coverage for every model; a calibrated value persisted
            # before 2026-10-20 for these gates is ignored.
            tiers[name] = "keyword"
        elif name in validated:
            tiers[name] = "validated"
        elif name in calibrated:
            tiers[name] = "auto-calibrated"
        elif name in _LEXICAL_FALLBACK_THRESHOLDS:
            tiers[name] = "lexical-fallback"
        else:
            tiers[name] = "disabled"
    return tiers


# ---------------------------------------------------------------------------
# Planner
# ---------------------------------------------------------------------------

class Planner:
    """
    Rule engine that produces a RoutingPlan from an instruction and context.

    Priority order (first match wins):
      1.  Ingest signal      — deterministic keyword/context check
      1b. Diff-only update   — deterministic keyword check + graph-stem
                               resolution; only reached when P1 didn't match
      2.  Memory command     — deterministic keyword check
      3c. Graph-query        — structural link lookup; wins over web_search
                               but defers to file_op/url_fetch (inline guard)
      3.  Tool signal        — deterministic keyword check
      3b. Factual query      — keyword + corpus miss → web_search
      4.  Corpus signal      — deterministic score threshold check
      5.  Episodic relevance — single bounded inference call (added in 3.3)
      -.  Tool-fallback classifier — feature-flagged, shadow-first bounded
          inference call; only reached when P1–P5 all found no match
          (§ P6-fallthrough tool-need classifier). Off by default.
      6.  Direct answer      — fallback (added in 3.4)

    The Planner never calls agents, never writes to the database,
    and never assembles a prompt for the final answer.

    Parameters
    ----------
    runtime :
        RuntimeClient. Used for the Priority 5 inference call, and — only
        when LOCALIST_TOOL_FALLBACK_CLASSIFIER is "shadow" or "active" —
        the P6-fallthrough tool-need classifier's bounded inference call.
        Not used in Priority 1, 2, 4, or 6, and in Priority 3 only for
        negative-filter conflict resolution (2026-07-16 — see
        _resolve_negative_filter_conflict, reached from
        _semantic_search_intent when a _SEARCH_NEGATIVE_FILTER /
        _RESEARCH_NEGATIVE_FILTER phrase matches AND a gated group's score
        clears its own threshold anyway) — never for the base P3 keyword/
        semantic routing decision itself, and validated empirically before
        being wired in (diagnostics/reports/
        negative_filter_tiebreak_assessment_2026-07-16.md: 11/11 accuracy
        on the operationally-reachable subset).
    memory_manager :
        Optional MemoryManager. Required for Priority 4 corpus scoring.
        When absent, Priority 4 is skipped (no corpus to query).
    embedding_model_name :
        Name of the embedding model actually producing embed_fn's vectors,
        or None when no embedding source is configured at all (keyword-only
        mode — embed_fn is also None in that case, so semantic scoring is
        already short-circuited). Each of the four semantic gates
        (_GATE_NAMES) is resolved independently: that model's own validated
        threshold (_VALIDATED_MODEL_THRESHOLDS) if one exists, else its
        persisted calibrated threshold (calibrated_thresholds, below) if one
        exists, else the model-independent lexical/BM25 fallback threshold
        (_LEXICAL_FALLBACK_THRESHOLDS) if one exists, else that gate is
        disabled — see the module-level comments above
        _VALIDATED_MODEL_THRESHOLDS for why cosine-similarity thresholds
        don't transfer across embedding models without being independently
        measured.
    calibrated_thresholds :
        Live-calibration results for `embedding_model_name`, as returned by
        MemoryManager.get_calibrated_thresholds() — a partial dict (any
        subset of _GATE_NAMES; a gate absent here calibrated as degenerate
        or was never calibrated) sourced from the embedding_model_thresholds
        table (schema v17, PLAN_semantic_gating_calibration.md). Lower trust
        than _VALIDATED_MODEL_THRESHOLDS (auto-measured, never human-
        reviewed) — only consulted per gate when that gate has no entry in
        _VALIDATED_MODEL_THRESHOLDS.
    """

    # Class-level aliases so callers can access via instance (e.g. p._WEB_SEARCH_KEYWORDS)
    _WEB_SEARCH_KEYWORDS:    frozenset[str]    = _WEB_SEARCH_KEYWORDS
    _NEWS_KEYWORDS:          frozenset[str]    = _NEWS_KEYWORDS
    _GITHUB_KEYWORDS:        frozenset[str]    = _GITHUB_KEYWORDS
    _GITHUB_RELEASE_KEYWORDS: frozenset[str]   = _GITHUB_RELEASE_KEYWORDS
    _HACKER_NEWS_KEYWORDS:   frozenset[str]    = _HACKER_NEWS_KEYWORDS
    _WIKIPEDIA_KEYWORDS:     frozenset[str]    = _WIKIPEDIA_KEYWORDS
    _FILE_OP_KEYWORDS:       frozenset[str]    = _FILE_OP_KEYWORDS
    _CHART_KEYWORDS:         frozenset[str]    = _CHART_KEYWORDS
    _GATE1_ENV_VAR:          str               = _GATE1_ENV_VAR
    _SLASH_COMMAND_TOOL_MAP: dict[str, str]    = _SLASH_COMMAND_TOOL_MAP

    def __init__(
        self,
        runtime:              Any,
        memory_manager:       "MemoryManager | None" = None,
        embed_fn:             Callable[[str], list[float]] | None = None,
        embedding_model_name: str | None = None,
        calibrated_thresholds: dict[str, float] | None = None,
    ) -> None:
        self._runtime        = runtime
        self._memory_manager = memory_manager
        self._embed_fn       = embed_fn

        # Guard against silently-invalid semantic gating (docs/architecture/
        # 16-runtime-backend-layer.md §16.4): cosine-similarity thresholds
        # don't transfer across embedding models, so a gate only ever scores
        # against a threshold that was actually measured for the active
        # model — validated, then auto-calibrated, then the model-
        # independent lexical/BM25 fallback, else disabled. None (no
        # embedding source configured at all) has no validated/calibrated
        # entry for any gate, so it resolves the same way any other
        # unmeasured model would — see resolve_gate_tiers().
        self._embedding_model_name  = embedding_model_name
        # Per-model document RAG cutoff for Priority 4 Path B / Priority 3b.
        self._rag_floor: float = resolve_rag_floor(embedding_model_name, calibrated_thresholds)
        # Defaults: no gate cosine-scored until resolved below.
        self._semantic_gate_thresholds:     dict[str, float] = {}
        self._research_intent_threshold:    float | None = None
        self._episodic_relevance_threshold: float | None = None

        # Per-gate provenance ("validated" / "auto-calibrated" /
        # "lexical-fallback" / "disabled") — a model can be "validated" for
        # one gate, "auto-calibrated" for another, and "disabled" for a
        # third; this is NOT an all-or-nothing decision for the model as a
        # whole. Shared with GET /health's trust badges via
        # resolve_gate_tiers() so the two can never disagree about which
        # tier is actually active.
        self._gate_tier: dict[str, str] = resolve_gate_tiers(embedding_model_name, calibrated_thresholds)

        validated  = _VALIDATED_MODEL_THRESHOLDS.get(embedding_model_name, {}) if embedding_model_name else {}
        calibrated = calibrated_thresholds or {}
        # Only validated/auto-calibrated gates get a cosine-scale threshold
        # here -- a "lexical-fallback" gate is scored separately, via BM25
        # (_lexical_search_intent_scores() / _lexical_episodic_relevance(),
        # against _LEXICAL_FALLBACK_THRESHOLDS below), an entirely different,
        # unbounded scale that must never be compared against a cosine
        # score. Mixing the two into one dict here would silently make a
        # lexical-fallback gate's threshold value unreachable by cosine
        # scores (which never exceed 1.0) without ever raising an error.
        resolved: dict[str, float] = {
            name: (validated[name] if name in validated else calibrated[name])
            for name in _GATE_NAMES
            if self._gate_tier[name] in ("validated", "auto-calibrated")
        }

        self._semantic_gate_thresholds = {
            name: resolved[name]
            for name in ("explicit_search_action", "lookup_request")
            if name in resolved
        }
        self._research_intent_threshold    = resolved.get("research_intent")
        self._episodic_relevance_threshold = resolved.get("episodic_relevance")

        cosine_enabled  = sorted(resolved)
        lexical_enabled = [name for name in _GATE_NAMES if self._gate_tier[name] in ("keyword", "lexical-fallback")]
        disabled        = [name for name in _GATE_NAMES if self._gate_tier[name] == "disabled"]
        if cosine_enabled or lexical_enabled:
            logger.info(
                "Planner: active embedding model %r — per-gate threshold "
                "resolution: cosine=%s keyword/lexical=%s disabled=%s.",
                embedding_model_name,
                {name: (resolved[name], self._gate_tier[name]) for name in cosine_enabled},
                lexical_enabled or "none",
                disabled or "none",
            )
        else:
            logger.warning(
                "Planner: active embedding model %r has neither a validated, "
                "auto-calibrated, nor lexical-fallback threshold for any of "
                "the four semantic gates — disabling semantic gating "
                "entirely for this session.",
                embedding_model_name,
            )

        # Session state for Priority 5 caching (§4.3)
        # _episodic_injected: True once episodic bullets have been injected
        #   this session. STALE COMMENT UNTIL 2026-07-23: this used to make
        #   _priority5_episodic() return True unconditionally on every
        #   subsequent turn. It no longer does — _priority5_episodic() was
        #   rewritten to a deterministic keyword check (see that method's
        #   docstring), and this flag now only decides whether to skip
        #   logging noise for the (removed) inference call; every turn still
        #   requires a keyword or semantic-gate match regardless of this
        #   flag's value.
        # _episodic_cache_pairs: parallel list of (embedding, result)
        #   pairs — vestigial from the pre-keyword-check inference design;
        #   not read or written anywhere in the current implementation.
        self._episodic_injected: bool = False
        self._episodic_cache_pairs: list[tuple[list[float], bool]] = []

        # Gate 1 state for the P6-fallthrough tool-need classifier — the
        # tools_to_call resolved by the most recently completed route() call.
        # Updated automatically at the end of every route() invocation (see
        # record_tools_fired()), mirroring the _episodic_injected pattern:
        # Planner is a single long-lived instance for the process, so this
        # is in-memory only, not persisted across restarts.
        self._last_turn_tools_fired: list[str] = []

        # Diagnostic Slot 1 — flat list of (group_name, vector) pairs, one per
        # template string across all groups in _SEARCH_INTENT_TEMPLATES.
        # Only populated when embed_fn is available; left empty on failure so
        # _semantic_search_intent() safely returns None without logging noise.
        self._template_embeddings: list[tuple[str, list[float]]] = []
        if embed_fn is not None:
            try:
                for group_name, phrases in _SEARCH_INTENT_TEMPLATES.items():
                    for phrase in phrases:
                        vec = embed_fn(phrase)
                        self._template_embeddings.append((group_name, vec))
                logger.debug(
                    "Planner: pre-embedded %d search-intent templates across %d groups.",
                    len(self._template_embeddings), len(_SEARCH_INTENT_TEMPLATES),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Planner: failed to embed search-intent templates — "
                    "semantic search-intent check will be skipped. Error: %s", exc,
                )
                self._template_embeddings = []

        # Priority 5 episodic-relevance semantic gate — own precomputed
        # embeddings, kept separate from _template_embeddings above (see the
        # module-level comment above _EPISODIC_RELEVANCE_TEMPLATES for why).
        self._episodic_template_embeddings: list[list[float]] = []
        if embed_fn is not None:
            try:
                self._episodic_template_embeddings = [
                    embed_fn(phrase) for phrase in _EPISODIC_RELEVANCE_TEMPLATES
                ]
                logger.debug(
                    "Planner: pre-embedded %d episodic-relevance templates.",
                    len(self._episodic_template_embeddings),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Planner: failed to embed episodic-relevance templates — "
                    "semantic episodic check will be skipped. Error: %s", exc,
                )
                self._episodic_template_embeddings = []

    # -----------------------------------------------------------------------
    # Public API
    # -----------------------------------------------------------------------

    def mark_episodic_injected(self) -> None:
        """
        Signal that episodic bullets were injected into the prompt this session.

        After this is called, Priority 5 will return fetch_episodic=True for
        all subsequent instructions in the same session without making another
        inference call. Relevance is assumed to persist within a session.

        Called by ControllerAgent after a successful episodic retrieval and
        prompt injection.
        """
        self._episodic_injected = True
        logger.debug("Planner: episodic_injected flag set for this session.")

    def record_tools_fired(self, tools: list[str]) -> None:
        """
        Record the tools_to_call resolved for the turn that just finished
        routing, so the next route() call's Gate 1 check (P6-fallthrough
        tool-need classifier) can see it deterministically.

        Called automatically by route() after every turn — this is not
        something callers need to invoke manually in production. It is
        exposed publicly so tests can seed a "prior turn" fixture directly.
        """
        self._last_turn_tools_fired = list(tools)
        logger.debug(
            "Planner: record_tools_fired — last_turn_tools_fired=%r.",
            self._last_turn_tools_fired,
        )

    def _detect_compound(
        self,
        lowered: str,
        context: dict[str, Any],
    ) -> RoutingPlan | None:
        """
        Detect compound instructions that trigger multiple priority conditions
        simultaneously and require special resolution (§4.5).

        Currently handles one compound case:

        Tool + Ingest
        -------------
        Condition: instruction matches both Priority 1 (ingest) AND Priority 3
        (web search tool).
        Resolution: wiki_agent with tools_to_call=["web_search"], compound=True.
        The ControllerAgent will execute the web_search tool first and pass
        the result as context to WikiAgent.

        Returns a RoutingPlan if a compound pattern is detected, or None if
        the instruction should proceed through normal priority evaluation.
        """
        has_ingest = (
            "raw_path" in context
            or any(kw in lowered for kw in _INGEST_KEYWORDS)
        )
        has_web_search = bool(self._any_whole_word(_WEB_SEARCH_KEYWORDS, lowered))

        if has_ingest and has_web_search:
            logger.debug(
                "Planner: compound detected — Tool + Ingest "
                "(ingest=%s, web_search=%s).",
                has_ingest, has_web_search,
            )
            return RoutingPlan(
                agent          = "wiki_agent",
                fetch_episodic = False,
                fetch_rag      = False,
                tools_to_call  = ["web_search"],
                compound       = True,
                tool_signal_source = "keyword",
            )

        return None

    def _priority0_slash_command(self, lowered: str) -> RoutingPlan | None:
        """
        Priority 0 — explicit slash-command tool bypass.

        A leading "/chart" or "/research" token (case-insensitive, either
        the entire instruction or followed by whitespace) forces that tool
        directly, short-circuiting every other priority — including P3's
        _CHART_KEYWORDS keyword match and the research_intent semantic-
        upgrade threshold / LOCALIST_RESEARCH_LOOP_ENABLED gate that
        normally has to be on for "research" to ever enter tools_to_call at
        all (§18.2). Runs before _detect_compound() and every other
        priority evaluation, so it wins even on an instruction that would
        also have matched further down.

        Only a LEADING token counts: a mid-sentence occurrence ("what's a
        good site to /chart my finances") does not match.

        The leading slash token is deliberately NOT stripped from the
        instruction text passed down to tools_to_call's dispatch — this
        RoutingPlan carries only the tool name; instruction stripping is
        left as a separate concern (see the Claude Code prompt that
        introduced this feature).

        Returns a RoutingPlan or None if no match.
        """
        lowered_stripped = lowered.strip()
        if (
            lowered_stripped == _calendar_chat.SLASH_COMMAND
            or lowered_stripped.startswith(_calendar_chat.SLASH_COMMAND + " ")
        ):
            # "/calendar [today|tomorrow|week|next week|month|<date>]" lists
            # entries (PLAN_calendar.md). Ignores LOCALIST_CALENDAR_ENABLED,
            # like "/files" ignores its flag.
            intent = _calendar_chat.detect(lowered_stripped, _calendar_store.today())
            logger.debug("Planner: Priority 0 matched — /calendar (range=%s).", intent.range)
            return RoutingPlan(
                agent              = "conversational_agent",
                fetch_episodic     = False,
                fetch_rag          = False,
                priority           = 0,
                tool_signal_source = "slash_command",
                calendar_action    = "list",
                calendar_range     = intent.range,
            )
        if is_doc_command(lowered_stripped):
            logger.debug("Planner: Priority 0 matched — /help or /docs (built-in docs, no inference).")
            return RoutingPlan(
                agent              = "conversational_agent",
                fetch_episodic     = False,
                fetch_rag          = False,
                priority           = 0,
                tool_signal_source = "slash_command",
                setup_help         = True,
            )
        for command, tool_name in _SLASH_COMMAND_TOOL_MAP.items():
            if lowered_stripped == command or lowered_stripped.startswith(command + " "):
                logger.debug(
                    "Planner: Priority 0 matched — slash command %r forcing "
                    "tool %r.", command, tool_name,
                )
                return RoutingPlan(
                    agent          = "conversational_agent",
                    fetch_episodic = False,
                    fetch_rag      = False,
                    tools_to_call  = [tool_name],
                    compound       = True,
                    priority       = 0,
                    tool_signal_source = "slash_command",
                    list_files_kinds = (
                        _slash_files_kinds(lowered_stripped)
                        if tool_name == "list_files" else []
                    ),
                )
        return None

    def _priority0b_about_localist(self, lowered: str) -> RoutingPlan | None:
        """
        Priority 0b — a setup or troubleshooting question about Localist
        (see _LOCALIST_NAME_RE's comment). Routes like P4, with retrieval
        limited to the built-in docs and no tools. Returns None when the
        message doesn't name Localist, has no setup wording, or carries an
        ingest / wiki-edit / memory command, a link, or an explicit
        web-search request.
        """
        if not _LOCALIST_NAME_RE.search(lowered) or not SETUP_CUE_RE.search(lowered):
            return None
        if _ABOUT_LOCALIST_DEFER_RE.search(lowered):
            return None
        if any(kw in lowered for kw in (_INGEST_KEYWORDS | _DIFF_KEYWORDS | _MEMORY_KEYWORDS)):
            return None
        logger.debug("Planner: Priority 0b matched — question about Localist (built-in docs).")
        return RoutingPlan(
            agent          = "conversational_agent",
            fetch_episodic = False,
            fetch_rag      = True,
            priority       = 4,
            rag_doc_types  = _BUILTIN_RAG_DOC_TYPES,
        )

    def route(
        self,
        instruction: str,
        context:     dict[str, Any],
    ) -> RoutingPlan:
        """
        Evaluate priorities 1–6 in order and return the first matching plan.

        Thin wrapper around _route_impl(): records the resolved plan's
        tools_to_call after every call (record_tools_fired()) so the next
        turn's P6-fallthrough tool-need classifier Gate 1 check has a
        deterministic, in-memory view of "did the immediately preceding
        turn already fire a tool" — no new dependency, no context/DB
        plumbing required.

        Parameters
        ----------
        instruction :
            The raw user instruction string.
        context :
            The task context dict (may contain raw_path, wiki_dir, etc.).

        Returns
        -------
        RoutingPlan
            Never raises. Guaranteed to return a valid plan.
        """
        plan = self._route_impl(instruction, context)
        self.record_tools_fired(plan.tools_to_call)
        return plan

    def preview_route(self, instruction: str, context: dict[str, Any]) -> RoutingPlan | None:
        """
        The plan `instruction` would get from the keyword routes, for
        checking a follow-up button before it is shown (suggestions.py).
        None when it would need a semantic or model check to route. Unlike
        route(), records nothing, so it can't affect the next turn.
        """
        lowered = instruction.lower()
        plan = self._route_deterministic(instruction, lowered, context)
        if plan is not None:
            return plan
        if (
            self._any_whole_word(_WEB_SEARCH_KEYWORDS, lowered)
            and not self._any_whole_word(_CHART_KEYWORDS, lowered)
            and not self._any_whole_word(_FILE_OP_KEYWORDS, lowered)
            and not self._any_whole_word(_FETCH_KEYWORDS, lowered)
        ):
            return RoutingPlan(
                agent="conversational_agent", fetch_episodic=False, fetch_rag=False,
                tools_to_call=["web_search"], priority=3, tool_signal_source="keyword",
            )
        return None

    def _route_deterministic(
        self,
        instruction: str,
        lowered:     str,
        context:     dict[str, Any],
    ) -> RoutingPlan | None:
        """Priorities 0 to 3-wikipedia: the routes decided by wording and
        earlier results alone. Shared by route() and preview_route()."""
        # Priority 0 — explicit slash-command tool bypass. Must run before
        # compound detection and every other priority so a leading
        # "/chart"/"/research" always wins, regardless of what P3 (or the
        # research-loop flag) would otherwise decide for the same text.
        plan = self._priority0_slash_command(lowered)
        if plan is not None:
            return plan

        # Priority 0b — a setup/troubleshooting question about Localist
        # itself: answered from the built-in docs. Before compound detection,
        # which would otherwise send "…web search API key in Localist" to P3.
        plan = self._priority0b_about_localist(lowered)
        if plan is not None:
            return plan

        # Compound detection — must run before priority evaluation
        plan = self._detect_compound(lowered, context)
        if plan is not None:
            return plan

        # Priority 1 — Ingest signal
        plan = self._priority1_ingest(lowered, context)
        if plan is not None:
            return plan

        # Priority 1c — Pinned-wiki-page diff short-circuit (must run before
        # P1b: broader keyword match + pin-resolved target takes precedence
        # over P1b's stricter lead-phrase + stem-resolution path)
        plan = self._priority1c_pinned_diff(instruction, lowered)
        if plan is not None:
            return plan

        # Priority 1b — Diff-only wiki update (must run before Priority 2 so
        # both "write to storage" intents — ingest and diff — stay
        # deterministic and ahead of memory commands; only reached when
        # Priority 1 did not already match)
        plan = self._priority1b_diff(instruction, lowered)
        if plan is not None:
            return plan

        # Priority 2-calendar — save a reminder or list the calendar
        # (PLAN_calendar.md Phase 3, 2026-12-23). Before P2 so "remember
        # that my dentist appointment is Jan 5" becomes a calendar entry
        # (which is also saved as a memory that expires); P2 keeps every
        # memory command with no future date in it.
        plan = self._priority2_calendar(lowered)
        if plan is not None:
            return plan

        # Priority 2 — Explicit memory command
        plan = self._priority2_memory(lowered)
        if plan is not None:
            return plan

        # Priority 2b — list the user's own wiki/raw/generated folders
        # (2026-12-08). After the ingest/diff/memory commands, which act on
        # the wiki rather than ask what's in it; before P3c so "which pages
        # are in my wiki" isn't read as a graph query (P2b itself leaves
        # link/mention/reference questions to P3c).
        plan = self._priority2b_list_files(instruction, lowered)
        if plan is not None:
            return plan

        # Priority 3c — Graph-query (runs before P3 so a graph-query wins over a
        # web_search-only P3 match; P3c's inline guard defers to P3 when
        # file_op/url_fetch signals are present)
        plan = self._priority3c_graph_query(instruction, lowered)
        if plan is not None:
            return plan

        # Priority 3-earlier — a follow-up that points at an earlier result
        # ("Tell me more about the second one", "Summarize the top comments
        # on that story"; Phase C of PLAN_followups_and_history.md). Before
        # the keyword routes so "the second repo" isn't searched as
        # "second"; it defers to them unless the request is an ordinal.
        plan = self._priority3_earlier_result(instruction, lowered, context)
        if plan is not None:
            return plan

        # Priority 3-hacker-news — Hacker News query. Runs before P3-news
        # (not just before generic P3) because "hacker news" itself
        # contains the bare word "news" — every _HACKER_NEWS_KEYWORDS match
        # would otherwise get stolen by P3-news's plain "news" gate first;
        # same "more specific match wins" rationale as P3-github-release
        # running before P3-github.
        plan = self._priority3_hacker_news(instruction, lowered)
        if plan is not None:
            return plan

        # Priority 3-news — News query (runs before P3 so a news match wins
        # over a web_search-only P3 match on the same turn; defers to P3's
        # file_op/url_fetch signals via the same inline-guard pattern P3c
        # uses). Must NOT run before P3c or P1/P2 — same ordering rule P3c
        # already documents relative to P3.
        plan = self._priority3_news(instruction, lowered)
        if plan is not None:
            return plan

        # Priority 3-github-release — release-notes query ("release notes",
        # "changelog", etc.). Runs before Priority 3-github so a
        # release-shaped instruction gets github_release (which can resolve
        # a bare project name to owner/repo itself, see
        # MCPToolDispatcher._run_github_release) rather than the plain
        # repo/code search — same "more specific match wins" rationale as
        # P3c beating plain P3.
        plan = self._priority3_github_release(instruction, lowered)
        if plan is not None:
            return plan

        # Priority 3-github — GitHub query (same tier as Priority 3-news;
        # ordering between the two doesn't matter since they gate on
        # disjoint keyword sets — both must stay before generic P3 and
        # after P3c, same as P3-news documents above).
        plan = self._priority3_github(instruction, lowered, context)
        if plan is not None:
            return plan

        # Priority 3-wikipedia — the instruction names Wikipedia (§14.21).
        # After the HN/news/GitHub checks so a request ABOUT Wikipedia
        # through one of those sources ("news about wikipedia", "github
        # repo for a wikipedia client") keeps going there; before generic
        # P3 so it wins over a plain web_search.
        return self._priority3_wikipedia(instruction, lowered)

    def _route_impl(
        self,
        instruction: str,
        context:     dict[str, Any],
    ) -> RoutingPlan:
        """Priority evaluation body for route() — see route() for the public contract."""
        lowered = instruction.lower()

        plan = self._route_deterministic(instruction, lowered, context)
        if plan is not None:
            return plan

        # Priority 3 — Tool signal
        plan = self._priority3_tool(lowered, instruction)
        if plan is not None:
            return plan

        # Priority 3b — Factual query + corpus miss
        plan = self._priority3b_factual(instruction, lowered)
        if plan is not None:
            return plan

        # Priority 4 — Corpus signal
        plan = self._priority4_corpus(lowered, instruction)
        if plan is not None:
            # P4 matched — also run P5 to check episodic relevance.
            # If both match, merge into a compound plan so the controller
            # fetches both RAG context and episodic memory for this turn.
            p5 = self._priority5_episodic(instruction)
            if p5 is not None:
                logger.debug(
                    "Planner: P4+P5 compound — fetch_rag=True fetch_episodic=True."
                )
                plan.fetch_episodic = True
            return plan

        # Priority 5 — Episodic relevance (single bounded inference call)
        plan = self._priority5_episodic(instruction)
        if plan is not None:
            return plan

        # P6-fallthrough tool-need classifier — feature-flagged, shadow-first.
        # Only reached when P1, P2, P3-news, P3/3b/3c, P4, and P5 have all found no
        # match. Off by default: _maybe_tool_fallback_classifier() returns
        # None immediately without calling _classify_tool_fallback() at all.
        plan = self._maybe_tool_fallback_classifier(instruction, context)
        if plan is not None:
            return plan

        # Priority 6 — Direct answer fallback
        return self._priority6_direct()

    # -----------------------------------------------------------------------
    # Priority 1 — Ingest signal  (§4.2, Priority 1)
    # -----------------------------------------------------------------------

    def _priority1_ingest(
        self,
        lowered: str,
        context: dict[str, Any],
    ) -> RoutingPlan | None:
        """
        Match condition: raw_path key present in context OR ingest keyword
        in lowercased instruction.

        Returns a RoutingPlan routed to wiki_agent, or None if no match.
        fetch_rag and fetch_episodic are explicitly False — ingest is never
        augmented with retrieval.
        """
        has_raw_path = "raw_path" in context
        has_keyword  = any(kw in lowered for kw in _INGEST_KEYWORDS)

        if has_raw_path or has_keyword:
            logger.debug(
                "Planner: Priority 1 matched (raw_path=%s, keyword=%s).",
                has_raw_path, has_keyword,
            )
            return RoutingPlan(
                agent          = "wiki_agent",
                fetch_episodic = False,
                fetch_rag      = False,
                priority       = 1,
            )
        return None

    # -----------------------------------------------------------------------
    # Priority 1c — Pinned-wiki-page diff short-circuit
    # -----------------------------------------------------------------------

    def _priority1c_pinned_diff(
        self,
        instruction: str,
        lowered:     str,
    ) -> RoutingPlan | None:
        """
        Priority 1c — pinned-wiki-page diff short-circuit. Fires only when
        exactly one wiki-pinned SessionFile is currently attached: the pin
        has already disambiguated the target, so target-name extraction and
        resolve_graph_target() are skipped entirely. Broader diff-keyword
        match than P1b (substring anywhere, not a leading phrase) since no
        remainder needs to be parsed out — see _DIFF_KEYWORDS.

        Also folds in any Priority 3 tool signal (_priority3_tool()) present
        in the same instruction, so "fetch this URL and update the pinned
        page to reflect it" dispatches the tool and carries diff_target
        alongside tools_to_call on one compound RoutingPlan.

        Returns None (falls through to normal priority evaluation,
        including P1b unchanged) when: zero or 2+ wiki pins are attached, or
        no _DIFF_KEYWORDS substring is present in the instruction.
        """
        pinned = [
            f for f in _session_files.get_files() if f.source == "wiki_pin"
        ]
        if len(pinned) != 1:
            return None

        if not any(kw in lowered for kw in _DIFF_KEYWORDS):
            return None

        stem = pinned[0].filename.removesuffix(".md")

        tool_plan = self._priority3_tool(lowered, instruction)
        tools_to_call      = tool_plan.tools_to_call      if tool_plan else []
        tool_signal_source = tool_plan.tool_signal_source if tool_plan else None
        file_op_deferred   = tool_plan.file_op_deferred   if tool_plan else False
        file_op_path       = tool_plan.file_op_path       if tool_plan else None
        file_op_action     = tool_plan.file_op_action     if tool_plan else None

        logger.debug(
            "Planner: Priority 1c matched — diff_target=%r (pinned; tools=%s).",
            stem, tools_to_call,
        )
        return RoutingPlan(
            agent              = "wiki_agent",
            fetch_episodic     = False,
            fetch_rag          = False,
            priority           = 1,
            diff_target        = stem,
            diff_target_source = "pinned",
            tools_to_call      = tools_to_call,
            compound           = bool(tools_to_call) or file_op_deferred,
            tool_signal_source = tool_signal_source,
            file_op_deferred   = file_op_deferred,
            file_op_path       = file_op_path,
            file_op_action     = file_op_action,
        )

    # -----------------------------------------------------------------------
    # Priority 1b — Diff-only wiki update
    # -----------------------------------------------------------------------

    def _priority1b_diff(
        self,
        instruction: str,
        lowered:     str,
    ) -> RoutingPlan | None:
        """
        Priority 1b — diff-only wiki update ("update page X to reflect Y",
        with no raw file involved). Only reached when Priority 1 (ingest)
        did not already match, so an ingest instruction that happens to
        also contain a diff keyword still takes the ingest path unchanged.

        Resolves the target page name via the same resolve_graph_target()
        three-tier pipeline Priority 3c uses, fed by
        memory_manager.list_graph_node_stems(). On successful resolution,
        routes to wiki_agent with diff_target set. On a keyword match with
        failed/ambiguous resolution (or no MemoryManager to resolve
        against), routes to conversational_agent with no tools/retrieval so
        the model can ask the user which page they mean — the turn is
        claimed either way; it deliberately does NOT fall through to P2+
        on an unresolved target. Both P1 and P1b are "write to storage"
        intents and stay on the same deterministic, early footing ahead of
        P2 memory commands (Michael's decision, 2026-07-09).

        Returns None only when no _DIFF_KEYWORDS lead phrase is present.
        """
        remainder = extract_diff_query(instruction)
        if remainder is None:
            return None

        if self._memory_manager is None:
            logger.debug(
                "Planner: Priority 1b matched keyword but no MemoryManager — "
                "routing to conversational_agent for clarification."
            )
            return RoutingPlan(
                agent          = "conversational_agent",
                fetch_episodic = False,
                fetch_rag      = False,
                priority       = 1,
            )

        try:
            candidate_stems = self._memory_manager.list_graph_node_stems()
        except Exception as exc:
            logger.warning(
                "Planner: Priority 1b — list_graph_node_stems failed: %s", exc
            )
            candidate_stems = []

        resolved_stem = resolve_graph_target(remainder, candidate_stems)

        if resolved_stem is None:
            logger.debug(
                "Planner: Priority 1b — target resolution failed for %r; "
                "routing to conversational_agent for clarification.",
                remainder,
            )
            return RoutingPlan(
                agent          = "conversational_agent",
                fetch_episodic = False,
                fetch_rag      = False,
                priority       = 1,
            )

        logger.debug(
            "Planner: Priority 1b matched — diff_target=%r.", resolved_stem
        )
        return RoutingPlan(
            agent          = "wiki_agent",
            fetch_episodic = False,
            fetch_rag      = False,
            priority       = 1,
            diff_target    = resolved_stem,
        )

    # -----------------------------------------------------------------------
    # Priority 2 — Explicit memory command  (§4.2, Priority 2)
    # -----------------------------------------------------------------------

    @staticmethod
    def _calendar_enabled() -> bool:
        """LOCALIST_CALENDAR_ENABLED, read at call time. Default ON."""
        raw = os.environ.get(_CALENDAR_ENV_VAR, "true").strip().lower()
        return raw not in ("false", "0", "no", "off")

    def _priority2_calendar(self, lowered: str) -> RoutingPlan | None:
        """
        Priority 2-calendar — a request to save a reminder or important
        date, or to see the calendar (calendar_chat.detect() holds the
        wording rules). A memory command ("remember that…") counts as a save
        only with a date that is today or later and no past-tense wording;
        otherwise it is left to P2.

        Returns None if LOCALIST_CALENDAR_ENABLED is off or nothing matches.
        """
        if not self._calendar_enabled():
            return None
        memory_signal = (
            any(kw in lowered for kw in _MEMORY_KEYWORDS)
            or _has_explicit_remember_signal(lowered)
        )
        intent = _calendar_chat.detect(lowered, _calendar_store.today(), memory_signal=memory_signal)
        if intent is None:
            return None
        logger.debug(
            "Planner: Priority 2-calendar matched (action=%s range=%s memory_signal=%s).",
            intent.action, intent.range, memory_signal,
        )
        return RoutingPlan(
            agent           = "conversational_agent",
            fetch_episodic  = False,
            fetch_rag       = False,
            priority        = 2,
            calendar_action = intent.action,
            calendar_range  = intent.range,
        )

    def _priority2_memory(self, lowered: str) -> RoutingPlan | None:
        """
        Match condition: any memory command keyword present in lowercased
        instruction, OR the bare-"remember" write-command pattern (2026-07-23
        — see _has_explicit_remember_signal() for the full rationale and why
        semantic gating was tried and rejected here).

        Sets write_episode=True. The episode_type hint is left as None here
        — the EpisodicMemoryWriter will infer type from content. After
        writing, routing continues to Priority 4 or 6 for the response; the
        compound flag is set to True to signal that sequencing is needed.

        Returns a RoutingPlan or None if no match.
        """
        matched_kw = next(
            (kw for kw in _MEMORY_KEYWORDS if kw in lowered), None
        )
        matched_pattern = matched_kw is None and _has_explicit_remember_signal(lowered)

        if matched_kw is not None or matched_pattern:
            logger.debug(
                "Planner: Priority 2 matched (keyword=%r pattern=%s).",
                matched_kw, matched_pattern,
            )
            return RoutingPlan(
                agent          = "conversational_agent",
                fetch_episodic = False,
                fetch_rag      = False,
                write_episode  = True,
                episode_type   = None,   # extracted by EpisodicMemoryWriter
                compound       = True,   # write first, then respond
                priority       = 2,
            )
        return None

    # -----------------------------------------------------------------------
    # Priority 3 — Tool signal  (§4.2, Priority 3)
    # -----------------------------------------------------------------------

    @staticmethod
    def _any_whole_word(keywords: frozenset[str], text: str) -> str | None:
        """
        Return the first keyword from `keywords` that appears as a whole
        word (or whole phrase) in `text`, or None if no match.

        Multi-word keywords (e.g. "create a file") are matched as a literal
        phrase with word boundaries on each end. Single-word keywords are
        matched with \\b anchors. Matching is case-insensitive; callers
        should pass already-lowercased text.
        """
        for kw in keywords:
            pattern = r"\b" + re.escape(kw) + r"\b"
            if re.search(pattern, text):
                return kw
        return None

    def _lexical_fallback_active(self, name: str) -> bool:
        """
        Whether gate `name` should be scored via BM25 rather than cosine
        for this turn.

        True in either of two cases: (a) this gate's own resolved tier is
        "lexical-fallback" — a real, named embedding model with no
        validated/auto-calibrated threshold for THIS gate specifically (see
        resolve_gate_tiers()), even if embed_fn works fine for other gates;
        or (b) there's no embed_fn at all — true keyword-only, where
        resolve_gate_tiers() also naturally reports "lexical-fallback" for
        every gate (no model name to look up in _VALIDATED_MODEL_THRESHOLDS
        or calibrated_thresholds) since cosine scoring can never run
        either way. Checking embed_fn directly, not just the tier label,
        is what makes case (b) robust even if that resolution ever changes:
        covers the full motivation in
        PLAN_semantic_gating_calibration.md §9, including a true
        zero-config keyword-only install, not only a model with a
        gate-specific calibration gap.
        """
        if name in _KEYWORD_SCORED_GATES:
            return True
        if name not in _LEXICAL_FALLBACK_THRESHOLDS:
            return False
        return self._embed_fn is None or self._gate_tier.get(name) == "lexical-fallback"

    def _lexical_search_intent_scores(self, lowered: str) -> dict[str, float]:
        """
        Lexical score per group in _SEARCH_INTENT_TEMPLATES, scored against
        `lowered`: keyword coverage (_keyword_coverage()) for
        _KEYWORD_SCORED_GATES, BM25 max-score for the rest — the
        keyword / lexical-fallback tiers' counterpart to
        _semantic_search_intent()'s cosine group_scores.

        Always computable (no embed_fn/embedding model involved at all),
        deliberately kept separate and additive rather than merged into
        _semantic_search_intent() itself — mixing a cosine score and a BM25
        score into one dict would be comparing numbers on two entirely
        different, non-comparable scales (see _LEXICAL_FALLBACK_THRESHOLDS'
        module comment). Only called for gates whose resolved tier is
        "lexical-fallback" (see _priority3_tool) — computing it
        unconditionally on every turn would be wasted work for the common
        case of a working embedding model.
        """
        return {
            group: (
                _keyword_coverage(lowered, phrases) if group in _KEYWORD_SCORED_GATES
                else max(_bm25.score_documents(lowered, [(i, p) for i, p in enumerate(phrases)]).values())
            )
            for group, phrases in _SEARCH_INTENT_TEMPLATES.items()
        }

    def _lexical_episodic_relevance(self, lowered: str) -> float:
        """
        BM25 max score of `lowered` against _EPISODIC_RELEVANCE_TEMPLATES —
        the lexical-fallback tier's counterpart to
        _episodic_semantic_relevance(). Always computable; only called when
        episodic_relevance's resolved tier is "lexical-fallback" (see
        _priority5_episodic).
        """
        documents = [(i, p) for i, p in enumerate(_EPISODIC_RELEVANCE_TEMPLATES)]
        scores = _bm25.score_documents(lowered, documents)
        return max(scores.values()) if scores else 0.0

    def _semantic_search_intent(
        self, lowered: str
    ) -> tuple[str, float, dict[str, float]] | None:
        """
        Diagnostic-only (Slot [Diagnostic 2]): returns the best-matching
        group, its score, AND the max score per group across all groups —
        so collisions between groups can be inspected directly, not just
        inferred from the argmax.

        Returns (best_group, best_score, all_group_scores) or None under:
        no embed_fn, embedding failure, no group scored above -1, or a
        confirmed negative-filter suppression (see below).

        2026-07-16 redesign (negative-filter conflict resolution): prior to
        this, _SEARCH_NEGATIVE_FILTER / _RESEARCH_NEGATIVE_FILTER were
        checked BEFORE the embedding was computed, so (a) no score was ever
        available to log for a filtered turn, contrary to how this method
        is described elsewhere as running "on every turn", and (b) a filter
        match on one group's known collision (e.g. lookup_request's
        greeting/identity phrases) suppressed ALL groups' gating that turn,
        research_intent included, not just the group the filter targets.

        Scores are now always computed first. The negative filters are
        checked AFTER scoring, and only escalate to a model call
        (_resolve_negative_filter_conflict) when there's a genuine
        conflict — a filter phrase matched AND some gated group's score
        cleared its own threshold anyway. If nothing cleared threshold,
        the filter and the embedding already agree (nothing was going to
        fire) and no call is needed — empirically the common case: see
        diagnostics/reports/negative_filter_tiebreak_assessment_2026-07-16.md
        §3, where only 4-8 of 11 filter-matched test utterances (depending
        on LOCALIST_RESEARCH_LOOP_ENABLED) actually reached a conflict.
        """
        # Per-gate resolution (see Planner.__init__): skip the embed call
        # entirely only if NOTHING P3 depends on is enabled for this
        # session — explicit_search_action/lookup_request both absent from
        # _semantic_gate_thresholds AND research_intent has no threshold
        # either. A single enabled gate is enough to justify scoring.
        if (
            self._embed_fn is None
            or not self._template_embeddings
            or (not self._semantic_gate_thresholds and self._research_intent_threshold is None)
        ):
            return None

        try:
            query_vec = self._embed_fn(lowered)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Planner: _semantic_search_intent — embed_fn raised: %s", exc,
            )
            return None

        # Per-group max scores: accumulate highest similarity for each group.
        group_scores: dict[str, float] = {g: -1.0 for g in _SEARCH_INTENT_TEMPLATES}
        for group_name, tmpl_vec in self._template_embeddings:
            score = _cosine_similarity(query_vec, tmpl_vec)
            if score > group_scores[group_name]:
                group_scores[group_name] = score

        best_group = max(group_scores, key=lambda g: group_scores[g])
        best_score = group_scores[best_group]

        if best_score < 0:
            return None

        matched_phrase = next(
            (p for p in _ALL_SEARCH_NEGATIVE_FILTERS if p in lowered), None
        )
        if matched_phrase is not None:
            # research_intent is only a "gated" group worth resolving a
            # conflict over when the research loop is actually enabled —
            # otherwise nothing acts on its score regardless.
            gated_groups = dict(self._semantic_gate_thresholds)
            if self._research_loop_enabled() and self._research_intent_threshold is not None:
                gated_groups["research_intent"] = self._research_intent_threshold

            conflicting = [
                g for g, t in gated_groups.items() if group_scores.get(g, -1.0) >= t
            ]
            if not conflicting:
                # Filter and embedding already agree — nothing was going to
                # fire anyway. No model call needed.
                logger.debug(
                    "Planner: Priority 3 semantic check — negative filter %r "
                    "matched but no group cleared threshold; no conflict.",
                    matched_phrase,
                )
                return None

            if not self._resolve_negative_filter_conflict(lowered, matched_phrase):
                logger.debug(
                    "Planner: Priority 3 semantic check — negative filter %r "
                    "confirmed by tie-break over conflicting group(s) %s; "
                    "suppressing.",
                    matched_phrase, conflicting,
                )
                return None

            logger.debug(
                "Planner: Priority 3 semantic check — negative filter %r "
                "overridden by tie-break for group(s) %s.",
                matched_phrase, conflicting,
            )

        return (best_group, best_score, group_scores)

    def _resolve_negative_filter_conflict(
        self, lowered: str, matched_phrase: str
    ) -> bool:
        """
        Single bounded inference call — the SAME "one classifier call,
        yes/no or single-word answer" shape as the Priority 5
        episodic-relevance check and the P6-fallthrough tool-need
        classifier. Only reached when a negative-filter phrase matched AND
        at least one semantically-gated group cleared its threshold
        anyway; the common case (filter matches, nothing near threshold)
        never gets here, so this should be rare in practice, not a
        per-turn cost — confirmed empirically (not assumed) in
        diagnostics/reports/negative_filter_tiebreak_assessment_2026-07-16.md
        §3: 4/11 (research loop off) to 8/11 (on) filter-matched
        utterances actually reach this call.

        Returns True to override the filter (real lookup intent — let
        best_group/best_score through) or False to confirm the filter's
        suppression (return None from the caller).

        Fails closed: any runtime error, timeout, or unparseable response
        suppresses the match (returns False) — a live failure here should
        not accidentally let a known collision phrase through gating;
        same fail-safe direction _research_loop_enabled() and every other
        gate in this file already defaults to.

        Accuracy validated before wiring this in: 11/11 (100%) on the
        operationally-reachable subset of the 2026-07-16 diagnostic's
        37-utterance test set (0 false positives — a real Category E
        opinion incorrectly let through — and 0 false negatives — a real
        lookup incorrectly suppressed).
        """
        try:
            raw = self._runtime.infer(
                system      = _NEGATIVE_FILTER_TIEBREAK_SYSTEM_PROMPT,
                prompt      = f"Instruction: {lowered}\n\nClassification (lookup/other):",
                max_tokens  = 10,
                temperature = 0.1,
            )
            return raw.strip().lower().startswith("lookup")
        except Exception as exc:
            logger.debug(
                "Planner: negative-filter tie-break failed (%s); suppressing.", exc
            )
            return False

    @staticmethod
    def _research_loop_enabled() -> bool:
        """
        Read LOCALIST_RESEARCH_LOOP_ENABLED from the environment.

        Read at call time (not cached at construction) — same rationale as
        _tool_fallback_mode(): flipping backend/.env shouldn't require
        reconstructing the Planner. Defaults to disabled; unset or any
        value other than "true" (case-insensitive) is "off" — fail-safe to
        zero behavior change (plain web_search) rather than fail-open into
        the loop.
        """
        return os.environ.get(_RESEARCH_LOOP_ENV_VAR, "false").strip().lower() == "true"

    def _priority3_tool(
        self, lowered: str, instruction: str | None = None
    ) -> RoutingPlan | None:
        """
        Match condition: web search keyword, explicit-date pattern, semantic
        search-intent gate, chart keyword, OR file operation keyword present
        in lowercased instruction — see _WEB_SEARCH_KEYWORDS,
        _has_explicit_date(), the semantic gate thresholds, and _CHART_KEYWORDS
        respectively; any one alone is sufficient.

        Populates tools_to_call with "web_search", "chart", and/or "file_op"
        as appropriate. Sets compound=True when a tool is scheduled alongside
        a response agent, since the tool must run before the agent call.

        file_op is detected via either a literal _FILE_OP_KEYWORDS hit (read/
        open/create) or a filename-destination phrase from
        _FILE_OP_PATH_PATTERNS ("save it as X.ext", "name it X.ext", "call it
        X.ext") — the latter catches write/save instructions that don't use
        one of the narrow trigger keywords, e.g. "write a haiku about the sea
        and save it as haiku.md". Once file_op is matched, a write/append
        action additionally needs content to write. If that content is
        already present in the instruction (fenced code block, quoted span,
        or "with the content"/"containing"/"that says" phrasing — same
        signal _derive_file_op_content() extracts from at dispatch time),
        behavior is unchanged: "file_op" is added to tools_to_call. If no
        such content is present, the content must be generated by the agent
        first, so "file_op" is deliberately left out of tools_to_call (there
        is nothing to dispatch yet) and file_op_deferred/file_op_path/
        file_op_action are set instead so a future controller step can
        dispatch file_op once generation completes. A bare read action never
        needs content, so it always takes the tools_to_call=["file_op"] path
        regardless of content presence.

        `instruction` (original case) is optional and defaults to `lowered`
        when omitted — every existing direct caller of this method (tests
        included) passes only the lowered string, and content/path
        derivation below tolerates lowered input fine (quotes/fences aren't
        case-sensitive; _derive_file_op_content's phrase pattern and the
        destination patterns are already re.IGNORECASE). Passing the raw
        instruction (as route() does) only improves case fidelity of the
        derived file_op_path/file_op_action in the deferred branch.

        Returns a RoutingPlan or None if no match.
        """
        tools: list[str] = []

        ws_kw = self._any_whole_word(_WEB_SEARCH_KEYWORDS, lowered)
        if ws_kw:
            tools.append("web_search")
            logger.debug(
                "Planner: Priority 3 — web_search signal detected (%r).", ws_kw
            )

        chart_kw = self._any_whole_word(_CHART_KEYWORDS, lowered)
        if chart_kw:
            tools.append("chart")
            logger.debug(
                "Planner: Priority 3 — chart signal detected (%r).", chart_kw
            )

        semantic_result = self._semantic_search_intent(lowered)
        semantic_triggered = False
        fired_groups: list[str] = []
        if semantic_result is not None:
            best_group, best_score, all_scores = semantic_result
            fired_groups = [
                group for group, threshold in self._semantic_gate_thresholds.items()
                if all_scores.get(group, 0.0) >= threshold
            ]
            semantic_triggered = bool(fired_groups)
            logger.debug(
                "Planner: Priority 3 — semantic signal best=%r(%.3f) all=%s "
                "gate_fired=%s.",
                best_group, best_score, all_scores, semantic_triggered,
            )

        if _has_explicit_date(lowered) and "web_search" not in tools:
            tools.append("web_search")
            logger.debug(
                "Planner: Priority 3 — web_search signal detected via "
                "explicit-date pattern."
            )

        if semantic_triggered and "web_search" not in tools:
            tools.append("web_search")
            fired_str = ", ".join(
                f"{group}={all_scores[group]:.3f}(>={self._semantic_gate_thresholds[group]:.2f})"
                for group in fired_groups
            )
            logger.debug(
                "Planner: Priority 3 — web_search signal detected via semantic "
                "gate (fired=[%s]).", fired_str,
            )

        # research_intent upgrade: decide web_search vs research using the
        # SAME semantic_result already computed above; no second embed call.
        # research_intent only ever decides which tool variant fires, given
        # web_search already fired for some other reason — it is not itself
        # a gate on whether a tool fires at all (see the module-level note
        # above _RESEARCH_LOOP_ENV_VAR), which is why it lives outside
        # its own threshold tier rather than as part of the other gates.
        if (
            "web_search" in tools
            and semantic_result is not None
            and self._research_loop_enabled()
            and self._research_intent_threshold is not None
        ):
            _, _, all_scores = semantic_result
            research_score = all_scores.get("research_intent", -1.0)
            if research_score >= self._research_intent_threshold:
                tools[tools.index("web_search")] = "research"
                logger.debug(
                    "Planner: Priority 3 — upgraded web_search to research "
                    "(research_intent=%.3f >= %.2f).",
                    research_score, self._research_intent_threshold,
                )

        # Lexical/BM25 fallback (PLAN_semantic_gating_calibration.md §9) --
        # additive to the cosine path above, not a replacement: a gate
        # whose resolved tier is "lexical-fallback" (no working embed_fn at
        # all, or a model that calibrated degenerate for THIS gate
        # specifically even though embed_fn works for others) gets real
        # signal here instead of never firing. Computed lazily -- only if
        # at least one gate actually needs it -- since it's wasted work for
        # the common case of a fully-working embedding model. Reuses the
        # cosine path's negative-filter collision list as a conservative
        # pre-filter, but WITHOUT the model-based tie-break
        # (_resolve_negative_filter_conflict) that path uses for a genuine
        # conflict -- a known collision phrase just suppresses the lexical
        # signal outright here, matching this file's general fail-closed
        # posture on ambiguity rather than adding a second inference-based
        # escalation path.
        lexical_esa_lr_gates = [
            g for g in ("explicit_search_action", "lookup_request")
            if self._lexical_fallback_active(g)
        ]
        lexical_ri_gate = self._lexical_fallback_active("research_intent")
        if (lexical_esa_lr_gates or lexical_ri_gate) and not any(
            neg in lowered for neg in _ALL_SEARCH_NEGATIVE_FILTERS
        ):
            lexical_scores = self._lexical_search_intent_scores(lowered)

            if lexical_esa_lr_gates and "web_search" not in tools:
                fired_lexical = [
                    g for g in lexical_esa_lr_gates
                    if lexical_scores.get(g, 0.0) >= _KEYWORD_COVERAGE_THRESHOLDS[g]
                ]
                if fired_lexical:
                    tools.append("web_search")
                    logger.debug(
                        "Planner: Priority 3 — web_search signal detected via "
                        "keyword-coverage gate(s) %s.", fired_lexical,
                    )

            if (
                lexical_ri_gate
                and "web_search" in tools
                and self._research_loop_enabled()
                and lexical_scores.get("research_intent", 0.0) >= _LEXICAL_FALLBACK_THRESHOLDS["research_intent"]
            ):
                tools[tools.index("web_search")] = "research"
                logger.debug(
                    "Planner: Priority 3 — upgraded web_search to research via "
                    "lexical-fallback gate (research_intent=%.3f >= %.3f).",
                    lexical_scores["research_intent"], _LEXICAL_FALLBACK_THRESHOLDS["research_intent"],
                )

        raw = instruction if instruction is not None else lowered

        fo_kw = self._any_whole_word(_FILE_OP_KEYWORDS, lowered)
        fo_dest_match: str | None = None
        if not fo_kw:
            for pattern in _FILE_OP_PATH_PATTERNS:
                if pattern.search(raw):
                    fo_dest_match = pattern.pattern
                    break

        file_op_deferred = False
        file_op_path:   str | None = None
        file_op_action: str | None = None

        if fo_kw or fo_dest_match:
            action = _derive_file_op_action(raw)
            content_needed  = action in ("write", "append")
            content_present = bool(_derive_file_op_content(raw))

            if not content_needed or content_present:
                tools.append("file_op")
                logger.debug(
                    "Planner: Priority 3 — file_op signal detected "
                    "(kw=%r dest_match=%r action=%r content_present=%s).",
                    fo_kw, fo_dest_match, action, content_present,
                )
            else:
                file_op_deferred = True
                file_op_path   = _derive_file_op_path(raw)
                file_op_action = action
                logger.debug(
                    "Planner: Priority 3 — file_op signal detected but "
                    "content is generation-required (kw=%r dest_match=%r "
                    "action=%r path=%r); deferring dispatch until content "
                    "exists.",
                    fo_kw, fo_dest_match, action, file_op_path,
                )

        if self._any_whole_word(_FETCH_KEYWORDS, lowered) or re.search(
            r"https?://", lowered
        ):
            tools.append("url_fetch")
            logger.debug("Planner: Priority 3 — url_fetch signal detected.")

        if tools or file_op_deferred:
            return RoutingPlan(
                agent          = "conversational_agent",
                fetch_episodic = False,
                fetch_rag      = False,
                tools_to_call  = tools,
                compound       = True,
                priority       = 3,
                tool_signal_source = "keyword",
                file_op_deferred = file_op_deferred,
                file_op_path     = file_op_path,
                file_op_action   = file_op_action,
            )
        return None

    # -----------------------------------------------------------------------
    # Priority 3c — Graph-query  (structural link lookup)
    # -----------------------------------------------------------------------

    def _priority3c_graph_query(
        self,
        instruction: str,
        lowered:     str,
    ) -> RoutingPlan | None:
        """
        Priority 3c — Graph-query (structural "what links to X" /
        "what does X link to" lookup).

        Wins over web_search/P3b/P4a/P4 but loses to P1/P2 (handled by
        route()'s call order, not here) and to P3's file_op/url_fetch
        signals specifically (handled by the inline guard below — there is
        no standalone pre-check method for those two signals; the module-
        level note above _priority3_tool() explains the design rationale —
        do NOT remove that comment when editing nearby code).

        Returns None (deferring to normal priority evaluation) if:
          - file_op or url_fetch keywords are present (inline guard), OR
          - no MemoryManager is available, OR
          - no extraction pattern matches the instruction, OR
          - name resolution fails at all tiers (zero or ambiguous matches).

        On success, returns a RoutingPlan with graph_query set and
        fetch_rag/fetch_episodic all False — graph-query turns are deliberately
        pure/minimal, never combined with RAG or episodic context (Phase C design).
        """
        # 1. Inline file_op/url_fetch guard.
        #    Intentionally duplicates _priority3_tool()'s file_op/url_fetch
        #    detection — this duplication is deliberate (no standalone
        #    pre-check exists for those two signals without modifying
        #    _priority3_tool()). The _FILE_OP_PATH_PATTERNS check mirrors
        #    _priority3_tool()'s destination-phrase signal ("save it as
        #    X.ext" etc.) so P3c still defers to P3 for file_op instructions
        #    that only match via that signal (no _FILE_OP_KEYWORDS hit) —
        #    keep both in sync if either changes.
        #    _WEB_SEARCH_KEYWORDS is NOT guarded here: P3c must win over a
        #    web_search-only P3 match (hence its placement before P3 in route()).
        if (
            self._any_whole_word(_FILE_OP_KEYWORDS, lowered)
            or any(p.search(instruction) for p in _FILE_OP_PATH_PATTERNS)
            or self._any_whole_word(_FETCH_KEYWORDS, lowered)
            or re.search(r"https?://", lowered)
        ):
            return None

        # 2. MemoryManager availability check (same pattern as P3b/P4).
        if self._memory_manager is None:
            logger.debug("Planner: Priority 3c skipped — no MemoryManager.")
            return None

        # 3. Extraction.
        extracted = extract_graph_query(instruction)
        if extracted is None:
            return None
        direction, remainder = extracted

        # 4. Fetch candidate stems from the live graph_nodes table.
        try:
            candidate_stems = self._memory_manager.list_graph_node_stems()
        except Exception as exc:
            logger.warning(
                "Planner: Priority 3c — list_graph_node_stems failed: %s", exc
            )
            return None

        # 5. Name resolution (three-tier deterministic pipeline).
        resolved_stem = resolve_graph_target(remainder, candidate_stems)
        if resolved_stem is None:
            logger.debug(
                "Planner: Priority 3c — name resolution failed for %r.", remainder
            )
            return None

        # 6. Node id lookup.  Should always succeed since resolved_stem came
        #    from the same graph_nodes table, but guard defensively in case of
        #    a race between step 4 and step 6 in a concurrent-write scenario.
        try:
            node = self._memory_manager.resolve_node_by_stem(resolved_stem)
        except Exception as exc:
            logger.warning(
                "Planner: Priority 3c — resolve_node_by_stem failed: %s", exc
            )
            return None

        if node is None:
            logger.warning(
                "Planner: Priority 3c — resolve_node_by_stem returned None for "
                "%r (race condition or DB inconsistency).", resolved_stem
            )
            return None

        node_id = node["id"]
        logger.debug(
            "Planner: Priority 3c matched — direction=%r stem=%r node_id=%d.",
            direction, resolved_stem, node_id,
        )

        # 7. Build the plan.
        return RoutingPlan(
            agent          = "conversational_agent",
            fetch_episodic = False,
            fetch_rag      = False,
            compound       = False,
            priority       = 3,
            graph_query    = (direction, node_id, resolved_stem),
        )

    # -----------------------------------------------------------------------
    # Priority 3-news — News query
    # -----------------------------------------------------------------------

    def _priority3_news(self, instruction: str, lowered: str) -> RoutingPlan | None:
        """
        Priority 3-news — News query ("news", "headlines", "breaking",
        "top stories", etc.). Wins over a web_search-only P3 match (hence
        its placement before P3 in route()) but loses to P3c graph-query,
        to P3-hacker-news (a "hacker news" phrase always contains the bare
        word "news" too, so the more specific tool must be checked first —
        see _priority3_hacker_news's docstring), and to P1/P2 (handled by
        route()'s call order, not here).

        Deterministic keyword match only for now — see _NEWS_KEYWORDS'
        module-level comment for why the semantic "news_request" secondary
        signal is deferred rather than guessed here.

        Returns None (deferring to normal priority evaluation) if:
          - file_op or url_fetch keywords/a raw URL are present (inline
            guard, same pattern P3c uses — an explicit "fetch this
            article" or "read the file" instruction should never get
            hijacked into a news search), OR
          - no _NEWS_KEYWORDS match is present.

        On match, returns a RoutingPlan routing to news_search only —
        Brave/web_search is never separately scheduled here; the
        NewsAPI-miss fallback lives entirely inside MCPToolDispatcher
        (_run_news_search), same as web_search/research/chart are the only
        tool names Planner itself needs to know about.
        """
        # 1. Inline file_op/url_fetch guard — duplicates _priority3_tool()'s
        #    file_op/url_fetch detection, same deliberate duplication P3c
        #    already uses (see P3c's docstring for why there's no
        #    standalone pre-check for those two signals). Keep in sync with
        #    both P3c's and P3's copies if any of the three changes.
        if (
            self._any_whole_word(_FILE_OP_KEYWORDS, lowered)
            or any(p.search(instruction) for p in _FILE_OP_PATH_PATTERNS)
            or self._any_whole_word(_FETCH_KEYWORDS, lowered)
            or re.search(r"https?://", lowered)
        ):
            return None

        # 2. News keyword match — or (Phase F of PLAN_tool_fetch_targeting.md)
        #    a named outlet with news wording ("What is CNBC reporting about
        #    Nvidia?", "the front page of the New York Times"), or "the
        #    biggest/top … stories". All three went untooled on 2026-12-18's
        #    replay and were answered from the model's memory.
        news_kw = self._any_whole_word(_NEWS_KEYWORDS, lowered)
        if not news_kw:
            found_outlet = find_outlet(instruction)
            outlet_end = (
                found_outlet[1].search(instruction).end() if found_outlet is not None else -1
            )
            have_on = _OUTLET_HAVE_ON_RE.search(instruction)
            if found_outlet is not None and (
                _OUTLET_NEWS_WORDING_RE.search(instruction)
                or (have_on is not None and outlet_end <= have_on.start())
            ):
                news_kw = "outlet"
            elif _TOP_STORIES_RE.search(instruction):
                news_kw = "top stories"
            else:
                return None

        logger.debug("Planner: Priority 3-news — news_search signal detected (%r).", news_kw)

        return RoutingPlan(
            agent              = "conversational_agent",
            fetch_episodic     = False,
            fetch_rag          = False,
            tools_to_call      = ["news_search"],
            compound           = True,
            priority           = 3,
            tool_signal_source = "keyword",
        )

    def _priority3_github_release(self, instruction: str, lowered: str) -> RoutingPlan | None:
        """
        Priority 3-github-release — release-notes query ("release notes",
        "changelog", "latest release", "new release"). Runs before
        Priority 3-github so a release-shaped instruction gets
        github_release rather than the plain repo/code search; same tier
        and same inline file_op/url_fetch guard as P3-news/P3-github.

        Deterministic keyword match only — see _GITHUB_RELEASE_KEYWORDS'
        module-level comment for why the bare word "release" is
        deliberately excluded from the gate (too weak/ambiguous a signal
        on its own).

        Returns None (deferring to normal priority evaluation) if:
          - file_op or url_fetch keywords/a raw URL are present (inline
            guard, same pattern P3-news/P3-github/P3c use), OR
          - a _CHART_KEYWORDS hit is present — "release notes"/"changelog"
            are common enough phrasing for the *subject* of a chart
            request ("make a bar chart of the latest oMLX release notes")
            that this gate must not steal it into a single raw-text
            github_release call; P3's normal chart+web_search compounding
            needs to run instead. No such guard exists against plain
            _GITHUB_KEYWORDS in P3-github — this is specific to how much
            more naturally "release"-shaped words show up as a chart's
            subject than "github"/"repo" do, caught live via
            test_chart_compounds_with_web_search, OR
          - no _GITHUB_RELEASE_KEYWORDS match is present.

        On match, returns a RoutingPlan routing to github_release only.
        github_release itself resolves owner/repo via context["github_repo"]
        when supplied, or otherwise chains its own github_search call to
        resolve a bare project name — Planner doesn't need to know which
        case applies, same as it doesn't decide news_search's
        NewsAPI-vs-Brave fallback tier.
        """
        if (
            self._any_whole_word(_FILE_OP_KEYWORDS, lowered)
            or any(p.search(instruction) for p in _FILE_OP_PATH_PATTERNS)
            or self._any_whole_word(_FETCH_KEYWORDS, lowered)
            or re.search(r"https?://", lowered)
            or self._any_whole_word(_CHART_KEYWORDS, lowered)
        ):
            return None

        release_kw = self._any_whole_word(_GITHUB_RELEASE_KEYWORDS, lowered)
        if not release_kw:
            return None

        logger.debug(
            "Planner: Priority 3-github-release — github_release signal detected (%r).",
            release_kw,
        )

        return RoutingPlan(
            agent              = "conversational_agent",
            fetch_episodic     = False,
            fetch_rag          = False,
            tools_to_call      = ["github_release"],
            compound           = True,
            priority           = 3,
            tool_signal_source = "keyword",
        )

    def _priority3_earlier_result(
        self,
        instruction: str,
        lowered:     str,
        context:     dict[str, Any] | None,
    ) -> RoutingPlan | None:
        """
        Priority 3-earlier (Phase C of PLAN_followups_and_history.md,
        2026-12-19). In the 2026-12-19 DMG test "Summarize the top comments
        on that story" (after a Hacker News result) and "Tell me more about
        the second one" (after headlines) named no tool, fell to P6, and
        were answered without the item. ControllerAgent passes this
        conversation's earlier results as context["route_last_results"]
        (the latest turn's, in result order) with context["route_last_answer"],
        context["route_list_results"]/["route_list_answer"] (the newest turn
        that listed several; an ordinal counts its answer's list) and
        context["route_earlier_results"] (the last few turns', newest first),
        only when the request looks like a reference.

        result_refs.resolve_reference picks the item; the tool follows it:
        a Hacker News story → hacker_news_search pinned to it (its top
        comments come with it); a GitHub repo → github_search for it plus
        github_read; anything else → url_fetch of the article.

        None when there are no earlier results, nothing resolves, the
        request carries a URL or a file operation, or (unless it's an
        ordinal) it has a news/HN/GitHub/Wikipedia/web-search keyword: those
        routes have their own earlier-result handling. "Tell me more about"
        plus an earlier item's whole title skips those checks.
        """
        ctx = context or {}
        last = [r for r in (ctx.get("route_last_results") or []) if isinstance(r, dict)]
        earlier = [r for r in (ctx.get("route_earlier_results") or []) if isinstance(r, dict)]
        if not last and not earlier:
            return None
        # A whole earlier title can only mean that item, whatever words it
        # holds (follow-up buttons, 2026-12-20): skip the keyword guards.
        exact = exact_title_ref(last + earlier, instruction)
        if exact is None and (
            re.search(r"https?://", lowered)
            or self._any_whole_word(_FILE_OP_KEYWORDS, lowered)
            or any(p.search(instruction) for p in _FILE_OP_PATH_PATTERNS)
            or self._any_whole_word(_FETCH_KEYWORDS, lowered)
        ):
            return None
        if exact is None and ordinal_index(instruction) is None and section_ordinal(instruction) is None and any(
            self._any_whole_word(keywords, lowered)
            for keywords in (
                _HACKER_NEWS_KEYWORDS, _NEWS_KEYWORDS, _GITHUB_KEYWORDS,
                _GITHUB_RELEASE_KEYWORDS, _WIKIPEDIA_KEYWORDS, _WEB_SEARCH_KEYWORDS,
            )
        ):
            return None
        text_or_none = lambda value: value if isinstance(value, str) else None
        ref = exact or resolve_reference(
            instruction, last, earlier, text_or_none(ctx.get("route_last_answer")),
            list_refs   = [r for r in (ctx.get("route_list_results") or []) if isinstance(r, dict)],
            list_answer = text_or_none(ctx.get("route_list_answer")),
        )
        if ref is None or not ref.get("url"):
            return None
        if is_hacker_news_ref(ref):
            tools = ["hacker_news_search"]
        elif str(ref.get("tool", "")).startswith("github") or github_repo_from_url(ref["url"]):
            tools = ["github_search", "github_read"]
        else:
            tools = ["url_fetch"]
        logger.debug(
            "Planner: Priority 3-earlier — %r → %s (%s).", instruction[:60], tools, ref["url"],
        )
        return RoutingPlan(
            agent              = "conversational_agent",
            fetch_episodic     = False,
            fetch_rag          = False,
            tools_to_call      = tools,
            compound           = True,
            priority           = 3,
            tool_signal_source = "earlier_result",
            earlier_ref        = {k: str(v) for k, v in ref.items() if k in ("title", "url", "source", "tool")},
        )

    def _priority3_github(
        self,
        instruction: str,
        lowered:     str,
        context:     dict[str, Any] | None = None,
    ) -> RoutingPlan | None:
        """
        Priority 3-github — GitHub query ("github", "repo", "readme",
        "pull request", etc.). Same tier as Priority 3-news — wins over a
        web_search-only P3 match, loses to P3c graph-query and to P1/P2
        (handled by route()'s call order, not here).

        Deterministic keyword match only — see _GITHUB_KEYWORDS'
        module-level comment.

        Returns None (deferring to normal priority evaluation) if:
          - file_op or url_fetch keywords/a raw URL are present (inline
            guard, same pattern P3-news/P3c use — an explicit "fetch this
            URL" or "read the file" instruction should never get hijacked
            into a github_search), OR
          - no _GITHUB_KEYWORDS match is present, OR
          - only _GITHUB_WEAK_KEYWORDS match and the turn is a statement
            about the user's repo ("My repository is owner/repo"), not a
            request or question (_GITHUB_REPO_STATEMENT_RE, Phase D).

        On match, returns a RoutingPlan routing to github_search — plus
        github_read after it when the turn asks to read the repo (README,
        summary/overview, what it contains or does, a named file;
        _github_read_intent, Phase D of PLAN_tool_fetch_targeting.md). The
        planner can't know which repo; the dispatcher reads the one the
        search confirmed, a typed owner/repo, or a caller-pinned
        context["github_repo"] (MCPToolDispatcher._run_github_read).
        """
        # 1. Inline file_op/url_fetch guard — duplicates _priority3_tool()'s
        #    file_op/url_fetch detection, same deliberate duplication
        #    P3c/P3-news already use. Keep in sync with all three copies
        #    if any of them changes.
        if (
            self._any_whole_word(_FILE_OP_KEYWORDS, lowered)
            or any(p.search(instruction) for p in _FILE_OP_PATH_PATTERNS)
            or self._any_whole_word(_FETCH_KEYWORDS, lowered)
            or re.search(r"https?://", lowered)
        ):
            return None

        # 2. GitHub keyword match — or (Phase K of PLAN_tool_fetch_targeting.md,
        #    2026-12-19) repo wording with a typed owner/repo ("star count of
        #    allenai/molmoweb"), or a stats question that points back ("How
        #    many stars does it have?") in a conversation that has a repo:
        #    ControllerAgent puts it in context["github_route_repo"] only for
        #    such a question.
        github_kw = self._any_whole_word(_GITHUB_KEYWORDS, lowered)
        if not github_kw:
            if github_typed_repo_fact(instruction):
                github_kw = "owner/repo"
            elif (
                "/" in str((context or {}).get("github_route_repo") or "")
                and github_stats_points_back(instruction)
            ):
                github_kw = "remembered repo"
            else:
                return None

        # 3. Statement guard (Phase D): only weak keywords, the turn states
        #    "my/our/the … repo is …", and it isn't a question.
        if (
            not self._any_whole_word(_GITHUB_KEYWORDS - _GITHUB_WEAK_KEYWORDS, lowered)
            and _GITHUB_REPO_STATEMENT_RE.match(instruction)
            and "?" not in instruction
        ):
            logger.debug(
                "Planner: Priority 3-github — repo statement, not a request; no github_search."
            )
            return None

        tools = ["github_search"]
        if self._github_read_intent(instruction):
            tools.append("github_read")
        logger.debug(
            "Planner: Priority 3-github — github_search signal detected (%r)%s.",
            github_kw, " with read intent → github_read" if len(tools) > 1 else "",
        )

        return RoutingPlan(
            agent              = "conversational_agent",
            fetch_episodic     = False,
            fetch_rag          = False,
            tools_to_call      = tools,
            compound           = True,
            priority           = 3,
            tool_signal_source = "keyword",
        )

    @staticmethod
    def _github_read_intent(instruction: str) -> bool:
        """Whether a P3-github turn asks to read a repo, not just find it
        (see _GITHUB_READ_INTENT_RE). "read me the …" alone isn't a README."""
        text = _GITHUB_READ_ME_THE_RE.sub(lambda m: "read " + m.group(0).split()[-1], instruction)
        return _GITHUB_READ_INTENT_RE.search(text) is not None

    @staticmethod
    def _list_files_enabled() -> bool:
        """LOCALIST_LIST_FILES_ENABLED, read at call time. Default ON."""
        raw = os.environ.get(_LIST_FILES_ENV_VAR, "true").strip().lower()
        return raw not in ("false", "0", "no", "off")

    def _priority2b_list_files(self, instruction: str, lowered: str) -> RoutingPlan | None:
        """
        Priority 2b — the user asks what files are in their wiki / raw /
        generated folders ("list the files in my wiki", "what's in my raw
        folder", "how many pages are in my wiki"). Routes to list_files,
        which lists the real folders on localist-mcp.

        Returns None (normal priority evaluation continues) if:
          - LOCALIST_LIST_FILES_ENABLED is off ("/files" ignores it), OR
          - "wikipedia", a file_op keyword/path pattern, a fetch keyword or
            a URL is present ("read the file X in my wiki" stays file_op), OR
          - the question is about what the files say, link to or cover
            (_LIST_FILES_CONTENT_RE), OR
          - there's no listing ask or no folder word.
        """
        if not self._list_files_enabled():
            return None
        if (
            "wikipedia" in lowered
            or self._any_whole_word(_FILE_OP_KEYWORDS, lowered)
            or any(p.search(instruction) for p in _FILE_OP_PATH_PATTERNS)
            or self._any_whole_word(_FETCH_KEYWORDS, lowered)
            or re.search(r"https?://", lowered)
        ):
            return None
        if _LIST_FILES_CONTENT_RE.search(lowered):
            return None
        if not _LIST_FILES_ASK_RE.search(lowered):
            return None
        kinds = list_files_kinds_for(lowered)
        if kinds is None:
            return None

        logger.debug("Planner: Priority 2b — list_files signal detected (kinds=%s).", kinds or "all")
        return RoutingPlan(
            agent              = "conversational_agent",
            fetch_episodic     = False,
            fetch_rag          = False,
            tools_to_call      = ["list_files"],
            compound           = True,
            priority           = 2,
            tool_signal_source = "keyword",
            list_files_kinds   = kinds,
        )

    @staticmethod
    def _wikipedia_enabled() -> bool:
        """
        LOCALIST_WIKIPEDIA_ENABLED, read at call time. Default ON (§14.21:
        free public API, no key) — only an explicit "false"/"0"/"no"/"off"
        disables the keyword route.
        """
        raw = os.environ.get(_WIKIPEDIA_ENV_VAR, "true").strip().lower()
        return raw not in ("false", "0", "no", "off")

    def _priority3_wikipedia(self, instruction: str, lowered: str) -> RoutingPlan | None:
        """
        Priority 3-wikipedia — the instruction names Wikipedia ("what does
        wikipedia say about X", "search wikipedia for X", "X on wikipedia").
        Wins over a web_search-only P3 match; loses to P1/P2, P3c and the
        HN/news/GitHub checks (route()'s call order).

        Returns None (deferring to normal priority evaluation) if:
          - LOCALIST_WIKIPEDIA_ENABLED is off, OR
          - file_op or url_fetch keywords/a raw URL are present (inline
            guard, same as P3-news/P3-github — a pasted wikipedia.org link
            is a url_fetch, handled by fetch_url), OR
          - no _WIKIPEDIA_KEYWORDS match.

        On match, routes to wikipedia_search only; the dispatcher reads the
        best match and falls back to web_search on a miss
        (MCPToolDispatcher._run_wikipedia_search).
        """
        if not self._wikipedia_enabled():
            return None

        # Inline file_op/url_fetch guard — keep in sync with the copies in
        # _priority3_news/_priority3_github/_priority3c_graph_query.
        if (
            self._any_whole_word(_FILE_OP_KEYWORDS, lowered)
            or any(p.search(instruction) for p in _FILE_OP_PATH_PATTERNS)
            or self._any_whole_word(_FETCH_KEYWORDS, lowered)
            or re.search(r"https?://", lowered)
        ):
            return None

        wiki_kw = self._any_whole_word(_WIKIPEDIA_KEYWORDS, lowered)
        if not wiki_kw:
            return None

        logger.debug("Planner: Priority 3-wikipedia — wikipedia_search signal detected (%r).", wiki_kw)

        return RoutingPlan(
            agent              = "conversational_agent",
            fetch_episodic     = False,
            fetch_rag          = False,
            tools_to_call      = ["wikipedia_search"],
            compound           = True,
            priority           = 3,
            tool_signal_source = "keyword",
        )

    def _priority3_hacker_news(self, instruction: str, lowered: str) -> RoutingPlan | None:
        """
        Priority 3-hacker-news — Hacker News query ("hacker news",
        "y combinator", etc.). Runs before Priority 3-news (see route()'s
        placement comment — every _HACKER_NEWS_KEYWORDS phrase contains the
        bare word "news", which would otherwise match P3-news's own gate
        first) and before Priority 3-github; wins over a web_search-only P3
        match, loses to P3c graph-query and to P1/P2 (handled by route()'s
        call order, not here).

        Deterministic keyword match only — see _HACKER_NEWS_KEYWORDS'
        module-level comment.

        Returns None (deferring to normal priority evaluation) if:
          - file_op or url_fetch keywords/a raw URL are present (inline
            guard, same pattern P3-news/P3-github/P3c use — an explicit
            "fetch this URL" or "read the file" instruction should never
            get hijacked into a hacker_news_search), OR
          - no _HACKER_NEWS_KEYWORDS match is present.

        On match, returns a RoutingPlan routing to hacker_news_search only.
        """
        # 1. Inline file_op/url_fetch guard — duplicates _priority3_tool()'s
        #    file_op/url_fetch detection, same deliberate duplication
        #    P3c/P3-news/P3-github already use. Keep in sync with all
        #    copies if any of them changes.
        if (
            self._any_whole_word(_FILE_OP_KEYWORDS, lowered)
            or any(p.search(instruction) for p in _FILE_OP_PATH_PATTERNS)
            or self._any_whole_word(_FETCH_KEYWORDS, lowered)
            or re.search(r"https?://", lowered)
        ):
            return None

        # 2. Hacker News keyword match.
        hn_kw = self._any_whole_word(_HACKER_NEWS_KEYWORDS, lowered)
        if not hn_kw:
            return None

        logger.debug("Planner: Priority 3-hacker-news — hacker_news_search signal detected (%r).", hn_kw)

        return RoutingPlan(
            agent              = "conversational_agent",
            fetch_episodic     = False,
            fetch_rag          = False,
            tools_to_call      = ["hacker_news_search"],
            compound           = True,
            priority           = 3,
            tool_signal_source = "keyword",
        )

    # -----------------------------------------------------------------------
    # Priority 3b — Factual query + corpus miss
    # -----------------------------------------------------------------------

    def _priority3b_factual(self, instruction: str, lowered: str) -> RoutingPlan | None:
        """
        Match condition: instruction contains a factual query keyword AND
        corpus query returns no result at or above this model's document
        cutoff (self._rag_floor, resolve_rag_floor()).

        When no MemoryManager is available, this priority is skipped entirely
        (returns None) — corpus cannot be checked.

        Returns a RoutingPlan with tools_to_call=["web_search"], or None.
        """
        if not any(kw in lowered for kw in _FACTUAL_QUERY_KEYWORDS):
            return None

        if self._memory_manager is None:
            logger.debug("Planner: Priority 3b skipped — no MemoryManager.")
            return None

        try:
            results = self._memory_manager.query_corpus(
                instruction, max_results=1
            )
        except Exception as exc:
            logger.warning("Planner: Priority 3b corpus check failed: %s", exc)
            results = []

        top_score = results[0].relevance_score if results else 0.0

        if top_score >= self._rag_floor:
            logger.debug(
                "Planner: Priority 3b — corpus hit (score=%.3f), "
                "deferring to Priority 4.", top_score,
            )
            return None

        logger.debug(
            "Planner: Priority 3b matched — factual keyword, "
            "corpus miss (score=%.3f), scheduling web_search.", top_score,
        )
        return RoutingPlan(
            agent          = "conversational_agent",
            fetch_episodic = False,
            fetch_rag      = False,
            tools_to_call  = ["web_search"],
            compound       = True,
            priority       = 3,
            tool_signal_source = "keyword",
        )

    # -----------------------------------------------------------------------
    # Priority 4 — Corpus signal  (§4.2, Priority 4)
    # -----------------------------------------------------------------------

    def _priority4_corpus(self, lowered: str, instruction: str) -> RoutingPlan | None:
        """
        Match condition (either sufficient):
          A) instruction contains an explicit wiki/vault trigger keyword, OR
          B) MemoryManager is available AND query_corpus() returns a top result
             with relevance_score >= this model's document cutoff
             (self._rag_floor, resolve_rag_floor()).

        Path A keeps routing deterministic for explicit wiki requests.
        Path B restores score-based RAG injection for natural-language corpus
        queries that lack a trigger keyword (e.g. "summarize the Project
        Outline").

        Returns a RoutingPlan with fetch_rag=True, or None if no match.
        """
        # Path A — explicit keyword trigger
        matched_kw = next(
            (kw for kw in _WIKI_QUERY_KEYWORDS if kw in lowered), None
        )
        if matched_kw is not None:
            logger.debug(
                "Planner: Priority 4 matched via keyword (%r).", matched_kw
            )
            return RoutingPlan(
                agent          = "conversational_agent",
                fetch_episodic = True,
                fetch_rag      = True,
                compound       = False,
                priority       = 4,
            )

        # Path B — corpus score threshold
        if self._memory_manager is None:
            logger.debug("Planner: Priority 4 Path B skipped — no MemoryManager.")
            return None

        try:
            results = self._memory_manager.query_corpus(
                instruction, max_results=1
            )
        except Exception as exc:
            logger.warning("Planner: Priority 4 corpus check failed: %s", exc)
            return None

        top_score = results[0].relevance_score if results else 0.0

        if top_score >= self._rag_floor:
            logger.debug(
                "Planner: Priority 4 matched via corpus score (%.3f >= %.3f).",
                top_score, self._rag_floor,
            )
            return RoutingPlan(
                agent          = "conversational_agent",
                fetch_episodic = False,
                fetch_rag      = True,
                compound       = False,
                priority       = 4,
            )

        logger.debug(
            "Planner: Priority 4 — corpus miss (top_score=%.3f).", top_score
        )
        return None

    # -----------------------------------------------------------------------
    # Priority 5 — Episodic relevance  (§4.2, §4.3)
    # -----------------------------------------------------------------------

    def _episodic_semantic_relevance(self, lowered: str) -> float | None:
        """
        Best cosine similarity of `lowered` against _EPISODIC_RELEVANCE_TEMPLATES,
        or None if unavailable (no embed_fn, no precomputed templates, semantic
        gating disabled for this embedding model, or an embed_fn failure).

        Structurally parallel to _semantic_search_intent() (own precomputed
        embeddings, same disabled-model guard) but deliberately simpler and
        kept separate — a single flat template list and no negative-filter/
        tie-break machinery, since that machinery is specific to P3's
        search-intent collisions and has nothing to do with episodic
        relevance. See the module-level comment above
        _EPISODIC_RELEVANCE_TEMPLATES for the full rationale and the
        diagnostic report backing the threshold this feeds.
        """
        if (
            self._embed_fn is None
            or not self._episodic_template_embeddings
            or self._episodic_relevance_threshold is None
        ):
            return None

        try:
            query_vec = self._embed_fn(lowered)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Planner: _episodic_semantic_relevance — embed_fn raised: %s", exc,
            )
            return None

        return max(
            _cosine_similarity(query_vec, tmpl_vec)
            for tmpl_vec in self._episodic_template_embeddings
        )

    def _priority5_episodic(self, instruction: str) -> RoutingPlan | None:
        """
        Priority 5 — Episodic relevance (§4.2, §4.3).

        Two independent signals, either sufficient:
          1. Deterministic phrase check (_EPISODIC_RECALL_PHRASES, word
             boundaries; tightened 2026-10-20) — replaced an
             inference call for Gemma 4B compatibility (the model requires
             max_tokens=300 to produce binary classifier output, making
             inference-based routing too expensive for a per-turn call).
          2. Semantic gate (2026-07-23, _episodic_semantic_relevance()) —
             added after a live failure: "Help me prepare for the upcoming
             Claude Impact Lab on August 6th." matched no keyword and so
             never fetched episodic memory even though a matching episode
             existed. Catches personal/calendar-referencing phrasing the
             keyword list can't enumerate in advance. Cosine similarity
             against embeddings, not a model call — same cost profile as
             the keyword check, no extra inference.

        Returns a RoutingPlan with fetch_episodic=True if either signal
        fires, or None if neither does.

        `self._episodic_injected` (True once episodic bullets have been
        injected this session) does NOT short-circuit this method to always
        return True — see the stale-comment correction at its declaration
        in __init__. Every turn still requires a keyword or semantic match.
        """
        if self._episodic_injected:
            logger.debug(
                "Planner: Priority 5 — episodic_injected=True (session flag; "
                "does not skip evaluation — see __init__ comment)."
            )

        # Deterministic phrase check (word boundaries — see _EPISODIC_RECALL_PHRASES)
        lowered = instruction.lower()
        found = _EPISODIC_RECALL_RE.search(lowered)
        matched = found.group(0) if found else None

        if matched:
            logger.debug(
                "Planner: Priority 5 — episodic keyword matched %r → "
                "fetch_episodic=True.", matched
            )
            return RoutingPlan(
                agent          = "conversational_agent",
                fetch_episodic = True,
                fetch_rag      = False,
                priority       = 5,
            )

        semantic_score = self._episodic_semantic_relevance(lowered)
        if semantic_score is not None and semantic_score >= self._episodic_relevance_threshold:
            logger.debug(
                "Planner: Priority 5 — episodic semantic gate fired "
                "(score=%.3f >= %.2f) → fetch_episodic=True.",
                semantic_score, self._episodic_relevance_threshold,
            )
            return RoutingPlan(
                agent          = "conversational_agent",
                fetch_episodic = True,
                fetch_rag      = False,
                priority       = 5,
            )

        # Lexical/BM25 fallback (PLAN_semantic_gating_calibration.md §9) --
        # only reached when this turn hit neither the static keyword list
        # above nor a working cosine-based semantic gate. Real signal for
        # turns whose phrasing doesn't match _EPISODIC_KEYWORDS literally
        # but no embed_fn is available (or this gate specifically
        # calibrated degenerate for the active model) -- otherwise this
        # class of turn gets nothing at all.
        lexical_score: float | None = None
        if self._lexical_fallback_active("episodic_relevance"):
            lexical_score = self._lexical_episodic_relevance(lowered)
            if lexical_score >= _LEXICAL_FALLBACK_THRESHOLDS["episodic_relevance"]:
                logger.debug(
                    "Planner: Priority 5 — episodic lexical-fallback gate fired "
                    "(bm25=%.3f >= %.3f) → fetch_episodic=True.",
                    lexical_score, _LEXICAL_FALLBACK_THRESHOLDS["episodic_relevance"],
                )
                return RoutingPlan(
                    agent          = "conversational_agent",
                    fetch_episodic = True,
                    fetch_rag      = False,
                    priority       = 5,
                )

        logger.debug(
            "Planner: Priority 5 — no episodic keyword matched; semantic "
            "score=%s lexical score=%s.",
            f"{semantic_score:.3f}" if semantic_score is not None else "n/a",
            f"{lexical_score:.3f}" if lexical_score is not None else "n/a",
        )
        return None

    # -----------------------------------------------------------------------
    # P6-fallthrough tool-need classifier  (feature-flagged, shadow-first)
    # -----------------------------------------------------------------------

    @staticmethod
    def _tool_fallback_mode() -> str:
        """
        Read LOCALIST_TOOL_FALLBACK_CLASSIFIER from the environment.

        Read at call time (not cached) so tests and ops tooling can flip
        modes without reconstructing the Planner. Any value other than
        "off" / "shadow" / "active" (including unset) is treated as "off" —
        fail-safe to zero behavior change.
        """
        mode = os.environ.get(_TOOL_FALLBACK_ENV_VAR, "off").strip().lower()
        return mode if mode in _TOOL_FALLBACK_VALID_MODES else "off"

    def _classify_tool_fallback(
        self,
        instruction: str,
        context:     dict[str, Any],
    ) -> str | None:
        """
        Bounded single-inference-call classifier: "is a tool needed for this
        instruction, and which one?" Called only when P1, P2, P3-news, P3/3b/3c, and
        P4 have all found no match for this turn (i.e. routing is about to
        fall through past Priority 5 toward Priority 6) AND the
        LOCALIST_TOOL_FALLBACK_CLASSIFIER flag is "shadow" or "active" (see
        _maybe_tool_fallback_classifier — when the flag is "off", this
        method is never called at all).

        Two hard gates run before any model call:

          Gate 1 — deterministic, not a model judgment: skip if the most
          recently completed turn's tools_to_call was non-empty (tracked in
          self._last_turn_tools_fired, updated by route()/record_tools_fired()
          after every turn). This makes the "tool need was already resolved
          last turn" failure mode structurally impossible rather than
          something the model is asked to avoid.

          Gate 2 — dependency check: skip if memory_manager or runtime is
          unavailable, the same fail-open-to-existing-behavior pattern
          Priority 4/5 already use when their dependencies are absent.

        The model is asked for exactly one word — one of web_search,
        file_op, url_fetch, or none — and nothing else. Parsed via strict
        exact-match (after .strip().lower()) against that known set; any
        other output (empty, prose, garbage) parses to None, same as "none".
        No arguments are requested from or derived from the model's output;
        query/path/url resolution for whichever tool name is returned stays
        entirely with the existing deterministic derivation logic
        (MCPToolDispatcher), exactly as it already runs today for P3/P3b
        tools_to_call matches.

        Returns the parsed tool name, or None (no tool needed, gate skip,
        or any parse/inference failure). Never raises.
        """
        if os.environ.get(self._GATE1_ENV_VAR, "on").strip().lower() != "off":
            if self._last_turn_tools_fired:
                logger.info(
                    "Planner: tool-fallback classifier — instruction=%r gate1_pass=False "
                    "(prior turn tools_fired=%r); skipping.",
                    instruction, self._last_turn_tools_fired,
                )
                return None
        else:
            logger.info(
                "Planner: tool-fallback classifier — instruction=%r Gate 1 disabled via %s=off "
                "(prior turn tools_fired=%r, would have gated if enabled).",
                instruction, self._GATE1_ENV_VAR, self._last_turn_tools_fired,
            )

        if self._memory_manager is None or self._runtime is None:
            logger.info(
                "Planner: tool-fallback classifier — instruction=%r gate1_pass=True "
                "gate2_pass=False (memory_manager_present=%s, runtime_present=%s); "
                "skipping.",
                instruction,
                self._memory_manager is not None,
                self._runtime is not None,
            )
            return None

        prompt = (
            f"User instruction: {instruction}\n\n"
            "Does answering this require calling an external tool? Respond "
            "with exactly one word: web_search, file_op, url_fetch, or none."
        )

        try:
            raw = self._runtime.infer(
                prompt,
                system      = _TOOL_FALLBACK_SYSTEM_PROMPT,
                max_tokens  = 8,
                temperature = 0.0,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Planner: tool-fallback classifier — instruction=%r gate1_pass=True "
                "gate2_pass=True runtime.infer raised: %s; treating as None.",
                instruction, exc,
            )
            return None

        parsed = raw.strip().lower()
        tool = parsed if parsed in _TOOL_FALLBACK_TOOL_NAMES else None

        logger.info(
            "Planner: tool-fallback classifier — instruction=%r gate1_pass=True "
            "gate2_pass=True raw_output=%r parsed_tool=%r.",
            instruction, raw, tool,
        )
        return tool

    def _maybe_tool_fallback_classifier(
        self,
        instruction: str,
        context:     dict[str, Any],
    ) -> RoutingPlan | None:
        """
        Feature-flag wrapper around _classify_tool_fallback().

          off    (default) — returns None immediately; _classify_tool_fallback
                              is never called. Zero behavior change, zero
                              latency change.
          shadow            — _classify_tool_fallback runs (and logs), but
                              the result is discarded here: this method
                              still returns None, so route() proceeds to
                              _priority6_direct() exactly as it would with
                              the flag off. For observing real traffic
                              before the classifier is trusted to touch
                              routing.
          active            — a parsed tool name sets tools_to_call on a new
                              RoutingPlan as P3 would have, tagged
                              tool_signal_source="classifier_fallback" so
                              it is never confused with a keyword match in
                              per-turn metadata. A parsed None (no tool
                              needed) returns None here too, deferring to
                              _priority6_direct().
        """
        mode = self._tool_fallback_mode()
        if mode == "off":
            return None

        tool = self._classify_tool_fallback(instruction, context)

        if mode == "shadow":
            logger.info(
                "Planner: tool-fallback classifier — shadow mode, parsed_tool=%r "
                "discarded; RoutingPlan unaffected.", tool,
            )
            return None

        # mode == "active"
        if tool is None:
            return None

        logger.info(
            "Planner: tool-fallback classifier — active mode, tools_to_call=[%r] "
            "via classifier_fallback.", tool,
        )
        return RoutingPlan(
            agent              = "conversational_agent",
            fetch_episodic     = False,
            fetch_rag          = False,
            tools_to_call      = [tool],
            compound           = True,
            priority           = 6,
            tool_signal_source = "classifier_fallback",
        )

    # -----------------------------------------------------------------------
    # Priority 6 — Direct answer fallback  (§4.2, Priority 6)
    # -----------------------------------------------------------------------

    def _priority6_direct(self) -> RoutingPlan:
        """
        Priority 6 — Direct answer fallback (§4.2, Priority 6).

        Reached only when no prior priority matched. Routes to
        ConversationalAgent with no retrieval — the model answers from
        its own weights plus working memory (slots 1–3 only).
        """
        logger.debug("Planner: Priority 6 — direct answer fallback.")
        return RoutingPlan(
            agent          = "conversational_agent",
            fetch_episodic = False,
            fetch_rag      = False,
            priority       = 6,
        )
