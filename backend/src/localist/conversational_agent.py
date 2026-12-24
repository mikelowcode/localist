"""
Localist — ConversationalAgent (Primary RAG Engine)
================================================
The single reasoning path for all non-ingest user queries.

Architecture
------------
ConversationalAgent is the primary query engine for Localist.  Every query that
is not a wiki ingest flows here.  The pipeline is:

  1. Query MemoryManager — semantic retrieval over the full corpus
     (wiki pages + raw docs, cosine re-ranked when embeddings available)
  2. Select top-k results and inject into the system prompt as grounded context
  3. Single inference call → answer

This replaces the multi-step ResearchAgent pipeline entirely.  The model
(gemma-4-e4b-it-4bit) is strong enough to reason over retrieved wiki context
in a single call.  The structured wiki pages produced by WikiAgent provide
clean, well-organised source material.

Design principles
-----------------
- Single inference call.  No loops, no sub-queries, no synthesis step.
- Corpus-first.  Every query hits MemoryManager before the model.
- Graceful degradation.  If MemoryManager is absent or corpus is empty,
  the model answers from its own knowledge — no crash, no error.
- Wiki-first context.  query_corpus() searches both wiki and raw doc_types;
  wiki pages are preferred because they are structured and agent-verified.
- Source transparency.  AgentResult.output["sources"] lists every document
  path that contributed to the answer.

AgentInterface compliance
--------------------------
    name        → "conversational_agent"
    can_handle  → True for all non-ingest instructions
    run(subtask)→ AgentResult with output["answer"], output["sources"],
                  output["grounded"]

SubTask.context keys (all optional)
------------------------------------
    max_tokens     : int   — model max tokens.              Default 1024.
    temperature    : float — sampling temperature.          Default 0.3.
    max_results    : int   — total corpus docs to inject.   Default 4.
    wiki_threshold : int   — min wiki hits before raw       Default 2.
                             fallback is skipped entirely.
    system         : str   — override system prompt.        Default: _DEFAULT_SYSTEM.

AgentResult.output schema
--------------------------
    answer     : str       — the model's response
    sources    : list[str] — document paths used as context
    grounded   : bool      — True when corpus context was injected

query_corpus() contract (memory_manager.py)
--------------------------------------------
Returns list[DocumentResult] with __slots__:
    .name            str
    .path            Path
    .doc_type        str   — "wiki" or "raw"
    .content         str
    .relevance_score float
"""

from __future__ import annotations

import logging
import os
import re
import time
import unicodedata
from datetime import datetime
from typing import Any

from . import session_files as _session_files
from .base_runtime_client import is_runtime_unavailable, out_of_memory_diagnostics
from .builtin_docs import BUILTIN_DOC_TYPES, builtin_source_label

from .episodic_extractor import _log_infer_throughput
from .prompt_builder import PromptBuilder, RagSource
from .wiki_doc import parse_wiki_doc

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Fabricated tool-call detection (§8.8 Open Item 11)
# ---------------------------------------------------------------------------

_FABRICATED_TOOLCALL_PATTERN = re.compile(
    r"<\|?tool_?call.*?call:web.*?tool_?call\|>",
    re.IGNORECASE | re.DOTALL,
)


def _is_fabricated_toolcall(text: str) -> bool:
    """
    Detect the malformed tool-call-shaped string this model has been observed
    to emit on tools=[] turns (§8.8 Open Item 11). No real tool-calling
    contract exists in this codebase for any runtime client — any match is
    fabrication, never a legitimate format to parse or honour.
    """
    return bool(_FABRICATED_TOOLCALL_PATTERN.search(text))


# ---------------------------------------------------------------------------
# Non-answer detection (2026-11-11, non-answer guard plan Phase 1)
# ---------------------------------------------------------------------------
#
# Free hosted models were observed (2026-11-11, OpenRouter) ending a
# completion cleanly — finish_reason "stop", HTTP 200, no error — after 0–8
# tokens of junk ("那些\"", "i.ζiusfrac.\n\nto.τ", " שח", "The.\n\n\n"), or
# with a "Let me search for this…" stub and nothing after it, on turns whose
# prompt already held the search results. Only a fully empty reply was
# caught before; everything else was delivered as the answer. See
# diagnostics/diag_openrouter_news_feed_garbage.py.
#
# Reasons, in check order (first match wins):
#   "empty"           — blank after strip.
#   "script_mismatch" — >20% of the reply's letters are non-Latin while the
#                       user's instruction is Latin-script (a user writing
#                       in another script is never flagged).
#   "degenerate"      — long token soup (")))-Re-Re-Re…"); any turn. See
#                       _is_degenerate().
#   "intent_stub"     — the reply only announces a search/lookup it can't
#                       perform. Tool-result turns only.
#   "too_short"       — fewer than _MIN_GROUNDED_ANSWER_WORDS words (runs of
#                       2+ Latin letters, or numbers). Tool-result turns only — a short
#                       reply to chit-chat is normal.
# Validated read-only against 94 stored assistant turns (55 with tools):
# these rules flagged exactly the four 2026-11-11 failures and nothing else.

_NON_LATIN_LETTER_RATIO = 0.2

# Deliberately low. Every observed junk reply had 0–2 such words; a real
# tool-grounded answer essentially never has fewer than 3. A false positive
# here only costs one same-prompt retry, and a retry that is merely short
# again is accepted (see ControllerAgent's answer guard), never replaced.
_MIN_GROUNDED_ANSWER_WORDS = 3
# The same floor for a reply in a non-Latin script (only reachable when the
# user wrote in one too), counted in letters/digits since e.g. Chinese
# doesn't space-separate words.
_MIN_NON_LATIN_ANSWER_CHARS = 4

# "degenerate" thresholds — see _is_degenerate() for the measured margins.
_DEGENERATE_MIN_CHARS = 12
_DEGENERATE_MIN_WORD_SHARE = 0.80
_DEGENERATE_MAX_WHITESPACE_SHARE = 0.35
_CODE_FENCE_PATTERN = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)
# Words for the word-share measure: Capitalised/lowercase words, acronyms,
# numbers. Junk like "(PAATION" or "-Re-Re" contributes little.
_PROSE_WORD_PATTERN = re.compile(r"[A-Za-z][a-z]+|[A-Z]{2,}|\d+")
# Markdown syntax and ordinary sentence punctuation, left out of the
# word-share denominator so a table-only answer or a terse sentence
# ("Bitcoin is $87,000.") isn't penalised for them. Brackets stay counted —
# junk is full of them (")V)ide(CA)())Document)Das)").
_NON_WORD_SYNTAX_CHARS = frozenset("|*-#_>~:—–.,!?;'\"$%’‘“”")

_INTENT_STUB_MAX_WORDS = 60
_INTENT_STUB_PATTERN = re.compile(
    r"^\W*(?:let me|i'll|i will|i'm going to|i am going to|searching|looking up|one moment)\b"
    r".{0,200}?\b(?:search|look|check|find|fetch|pull)",
    re.IGNORECASE | re.DOTALL,
)
# Phase E of PLAN_tool_fetch_targeting.md (2026-12-18): two replies that
# were nothing but "I will fetch the README … I need to access … I will use
# the page_fetch tool …" ran 62–63 words, just over _INTENT_STUB_MAX_WORDS,
# so they passed — and the retry's equally long stub counted as
# "recovered". A longer reply is a stub too when it opens with an
# announcement and makes at least _INTENT_STUB_MIN_PROMISES such promises
# in all; a real answer that opens "Let me summarize what the search found"
# makes one.
_INTENT_STUB_LONG_MAX_WORDS = 200
_INTENT_STUB_MIN_PROMISES = 2
_FUTURE_ACTION_PATTERN = re.compile(
    r"\b(?:i will|i'll|i'm going to|i am going to|let me|i need to|i would need to|"
    r"i'd need to|i must|i have to)\s+(?:[\w`'.-]+\s+){0,3}?"
    r"(?:fetch|search|look|check|find|pull|use|access|retrieve|read|open|browse|"
    r"query|visit|call|run|consult|grab)\b",
    re.IGNORECASE,
)
# claimed_search (PLAN_followups_and_history.md, Phase B, 2026-12-19): a
# reply on a turn where no tool ran that says it searched. Live: "I searched
# for "Google Gemini Helium" and "Gemini Helium"… The search results do not
# return any official Google products" — no search had run, and two earlier
# answers in the conversation described the product. First person only: "the
# news_search results in the previous turn" (a real earlier search) and "you
# could search for…" don't count.
_CLAIMED_SEARCH_PATTERN = re.compile(
    r"\b(?:i(?:'ve| have)?\s+(?:just\s+|also\s+|quickly\s+)?"
    r"(?:searched|looked\s+(?:it\s+|this\s+|that\s+)?up|googled|"
    r"(?:ran|did|performed|conducted)\s+(?:a|an)\s+(?:quick\s+)?(?:web\s+|online\s+|new\s+)?search|"
    r"checked\s+(?:online|the\s+web|the\s+internet))"
    r"|(?:according\s+to|based\s+on|from|in)\s+my\s+(?:web\s+|online\s+)?search(?:es)?)\b",
    re.IGNORECASE,
)

# A "word" for too_short: 2+ Latin letters, or a number ("87,000" is one) —
# so a terse factual answer like "Bitcoin is $87,000." still counts as 3.
_LATIN_WORD_PATTERN = re.compile(r"[A-Za-z]{2,}|\d[\d,.]*")


def _non_latin_letter_ratio(text: str) -> float:
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return 0.0
    non_latin = sum(
        1 for ch in letters if not unicodedata.name(ch, "").startswith("LATIN")
    )
    return non_latin / len(letters)


def _is_degenerate(text: str) -> bool:
    """
    Long token soup — the same broken-model failure as the short junk, at
    length. Seen live 2026-11-11 (Nemotron 3 Ultra free, ~1,000+ chars):
    ")))-Re-Re-Re-Re…" and "E(P\\n\\n\\n(PAN\\n\\nThe%%%%\\n\\nU(PA…".

    Measured outside ``` code fences (code legitimately scores low on both
    signals), on Latin-script text of at least _DEGENERATE_MIN_CHARS
    non-space characters (shorter replies are left to too_short). Also
    catches short soup that has enough word-like fragments to pass
    too_short, e.g. ")V)ide(CA)())Document)Das)" (live, 27 chars):
      - word share: fraction of non-space, non-markdown-syntax characters
        that belong to words or numbers. Every stored real answer scored
        >= 0.905 (a table-only answer 0.95); the live junk 0.46–0.70.
      - whitespace share: every stored real answer <= 0.19; junk 0.51.
    """
    prose = _CODE_FENCE_PATTERN.sub(" ", text)
    if _non_latin_letter_ratio(prose) > _NON_LATIN_LETTER_RATIO:
        return False
    non_space = sum(1 for ch in prose if not ch.isspace())
    if non_space < _DEGENERATE_MIN_CHARS:
        return False
    content_chars = sum(
        1 for ch in prose if not ch.isspace() and ch not in _NON_WORD_SYNTAX_CHARS
    )
    word_chars = sum(len(m) for m in _PROSE_WORD_PATTERN.findall(prose))
    whitespace = len(prose) - non_space
    return (
        content_chars == 0
        or word_chars / content_chars < _DEGENERATE_MIN_WORD_SHARE
        or whitespace / len(prose) > _DEGENERATE_MAX_WHITESPACE_SHARE
    )


def classify_non_answer(
    answer: str,
    *,
    had_tool_results: bool,
    instruction: str = "",
) -> str | None:
    """
    Return why `answer` is not a usable answer ("empty", "script_mismatch",
    "degenerate", "claimed_search", "intent_stub", "too_short"), or None
    when it is fine. Pure — no I/O.
    See the block comment above for the rules and their evidence.
    """
    stripped = answer.strip()
    if not stripped:
        return "empty"
    if (
        _non_latin_letter_ratio(stripped) > _NON_LATIN_LETTER_RATIO
        and _non_latin_letter_ratio(instruction) <= _NON_LATIN_LETTER_RATIO
    ):
        return "script_mismatch"
    if _is_degenerate(stripped):
        return "degenerate"
    if not had_tool_results:
        return "claimed_search" if _CLAIMED_SEARCH_PATTERN.search(stripped) else None
    words = len(stripped.split())
    if _INTENT_STUB_PATTERN.search(stripped) and (
        words < _INTENT_STUB_MAX_WORDS
        or (
            words < _INTENT_STUB_LONG_MAX_WORDS
            and len(_FUTURE_ACTION_PATTERN.findall(stripped)) >= _INTENT_STUB_MIN_PROMISES
        )
    ):
        return "intent_stub"
    if _non_latin_letter_ratio(stripped) > _NON_LATIN_LETTER_RATIO:
        # Only reachable when the user also wrote in a non-Latin script
        # (script_mismatch above). Word-splitting doesn't apply to e.g.
        # Chinese, so measure in letters/digits instead.
        if sum(1 for ch in stripped if ch.isalnum()) < _MIN_NON_LATIN_ANSWER_CHARS:
            return "too_short"
        return None
    if len(_LATIN_WORD_PATTERN.findall(stripped)) < _MIN_GROUNDED_ANSWER_WORDS:
        # A short reply with stray non-Latin letters ("i.ζiusfrac. to.τ",
        # 17% Greek — under the ratio bar) is junk, not a terse answer.
        # Kept to short replies so a long answer quoting π or Δ is never
        # affected. The distinction matters: the guard accepts a merely
        # short retry, but not a script_mismatch one.
        if (
            _non_latin_letter_ratio(stripped) > 0
            and _non_latin_letter_ratio(instruction) <= _NON_LATIN_LETTER_RATIO
        ):
            return "script_mismatch"
        return "too_short"
    return None


# Substituted when fabricated tool-call syntax is detected.  Grounded=False
# and sources=[] are forced alongside this message — a substituted fallback
# is never grounded in real tool or RAG content.
_SEARCH_UNAVAILABLE_FALLBACK = (
    "I don't have live search results for that — here's what I know "
    "from training, which may be stale or incomplete."
)

# Substituted when the model returns a well-formed but empty completion
# (confirmed live: Ollama can return "done": true with zero content in
# between, typically when the model has no tool grounding for a query it
# structurally can't answer from training alone — e.g. a specific recent
# or future date). Deliberately a different string from
# _SEARCH_UNAVAILABLE_FALLBACK: that message promises training-knowledge
# content to follow ("here's what I know from training"), which would be
# a non-sequitur here — there is no content to follow. Grounded=False and
# sources=[] are forced alongside this message for the same reason as
# above. This string itself must never be empty — that's the actual
# invariant the empty-completion guard exists to protect.
_EMPTY_RESPONSE_FALLBACK = (
    "I wasn't able to put together an answer for that — could you "
    "rephrase, or ask again?"
)


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------

# Instructions containing these keywords are ingest operations — they belong
# to WikiAgent.  can_handle() returns False for these so the Planner routes
# them to wiki_agent instead.
_INGEST_KEYWORDS: frozenset[str] = frozenset({
    "ingest", "update wiki", "create page", "apply diff",
})


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

# Characters of each document's content to include in the prompt.
# 2000 chars × 4 docs ≈ 8000 chars of context — comfortable for
# gemma-4-e4b-it-4bit alongside a system prompt.
_MAX_SNIPPET_CHARS = 2000

_PROMPT_BUILDER = PromptBuilder()


# ---------------------------------------------------------------------------
# ConversationalAgent
# ---------------------------------------------------------------------------

def _unavailable_diagnostics(exc: BaseException) -> dict[str, Any]:
    """Diagnostics for a failed inference: {"runtime_unavailable": {...}} when
    no model could answer (base_runtime_client.is_runtime_unavailable), which
    the controller then answers from the setup guide (setup_help.py);
    {"out_of_memory": {...}} when the Mac is short of memory; otherwise {}."""
    if not is_runtime_unavailable(exc):
        return out_of_memory_diagnostics(exc)
    return {"runtime_unavailable": {
        "reason":   getattr(exc, "reason", None) or getattr(exc, "kind", None),
        "backend":  getattr(exc, "backend", None) or "OpenRouter",
        "base_url": getattr(exc, "base_url", "") or "",
    }}


class ConversationalAgent:
    """
    Corpus-aware single-inference agent.  Primary query engine for Localist.

    Parameters
    ----------
    runtime :
        A RuntimeClient instance (OMLXRuntimeClient or OllamaRuntimeClient).
    memory_manager :
        MemoryManager instance.  When provided, query_corpus() is called
        before every inference to inject grounded wiki context.
        When None, the model answers without corpus context.
    project_root :
        Unused; present for constructor-signature parity with WikiAgent.
    """

    def __init__(
        self,
        runtime:        Any,
        memory_manager: Any | None = None,
        project_root:   Any | None = None,
    ) -> None:
        self._runtime        = runtime
        self._memory_manager = memory_manager
        self._project_root   = project_root  # parity only; not used

    # -----------------------------------------------------------------------
    # AgentInterface
    # -----------------------------------------------------------------------

    @property
    def name(self) -> str:
        return "conversational_agent"

    def can_handle(self, instruction: str) -> bool:
        """
        Return True for all non-ingest instructions.

        ConversationalAgent is the default handler — it accepts everything
        except explicit wiki ingest requests (which belong to WikiAgent).
        """
        lowered = instruction.lower()
        return not any(kw in lowered for kw in _INGEST_KEYWORDS)

    def run(self, subtask: Any) -> Any:
        """
        RAG pipeline: retrieve → inject → infer → return.

        Steps
        -----
        1. Extract parameters from subtask.context.
        2. Query MemoryManager for top-k relevant documents.
        3. Build context block from retrieved documents.
        4. Assemble final prompt (context + question).
        5. Single runtime.infer() call.
        6. Return AgentResult.
        """
        from .controller_agent import AgentResult, TaskStatus

        instruction = subtask.instruction
        context     = subtask.context or {}

        max_tokens     = int(context.get("max_tokens",   1024))
        temperature    = float(context.get("temperature",  0.3))
        max_results    = int(context.get("max_results",   4))
        assistant_name = (
            self._memory_manager.get_assistant_name()
            if self._memory_manager is not None else None
        )
        system = str(
            context.get("system") or _PROMPT_BUILDER._system_message(assistant_name)
        )

        logger.info(
            "ConversationalAgent.run() — subtask=%s  chars=%d  max_results=%d  session_files=%d",
            subtask.subtask_id, len(instruction), max_results,
            len(_session_files.get_files()),
        )

        # -- Prebuilt prompt passthrough (Phase 4 controller integration) --------
        # When the controller has pre-assembled a full 6-slot prompt via
        # PromptBuilder, it passes it here. Skip internal RAG and prompt
        # assembly entirely — use the prebuilt prompt directly.
        on_token         = context.get("_on_token")
        prebuilt_prompt  = context.get("_prebuilt_prompt")
        prebuilt_system  = context.get("_prebuilt_system")
        # Set by controller_agent.py when the active runtime takes history
        # as chat messages (`accepts_working_memory_turns`: oMLX, Ollama,
        # the hybrid, OpenRouter; PLAN_history_cache_reuse.md, Phase B).
        # Absent for any other runtime, so the kwarg below is never passed.
        prebuilt_working_memory_turns = context.get("_prebuilt_working_memory_turns")

        if prebuilt_prompt is not None:
            logger.debug(
                "ConversationalAgent: using prebuilt prompt from controller "
                "(chars=%d).", len(prebuilt_prompt),
            )
            infer_kwargs: dict[str, Any] = dict(
                prompt      = prebuilt_prompt,
                system      = prebuilt_system or system,
                max_tokens  = max_tokens,
                temperature = temperature,
                label       = "main_dispatch",
            )
            if prebuilt_working_memory_turns is not None:
                infer_kwargs["working_memory_turns"] = prebuilt_working_memory_turns
            try:
                if on_token is not None:
                    chunks: list[str] = []
                    _t0 = time.monotonic()
                    for chunk in self._runtime.infer_stream(**infer_kwargs):
                        on_token(chunk)
                        chunks.append(chunk)
                    answer = "".join(chunks)
                    _log_infer_throughput("main_dispatch", time.monotonic() - _t0, len(answer))
                else:
                    answer = self._runtime.infer(**infer_kwargs)
            except Exception as exc:
                logger.error(
                    "ConversationalAgent: inference failed (prebuilt path) "
                    "for subtask %s: %s", subtask.subtask_id, exc,
                )
                return AgentResult(
                    subtask_id = subtask.subtask_id,
                    agent_name = self.name,
                    status     = TaskStatus.FAILED,
                    output     = {},
                    error      = f"Inference error: {exc}",
                    diagnostics = _unavailable_diagnostics(exc),
                )
            if _is_fabricated_toolcall(answer):
                logger.warning(
                    "ConversationalAgent: fabricated tool-call syntax detected "
                    "(prebuilt path) for subtask %s — %d raw chars discarded.",
                    subtask.subtask_id, len(answer),
                )
                return AgentResult(
                    subtask_id = subtask.subtask_id,
                    agent_name = self.name,
                    status     = TaskStatus.COMPLETE,
                    output     = {
                        "answer":   _SEARCH_UNAVAILABLE_FALLBACK,
                        "sources":  [],
                        "grounded": False,
                    },
                )
            return AgentResult(
                subtask_id = subtask.subtask_id,
                agent_name = self.name,
                status     = TaskStatus.COMPLETE,
                output     = {
                    "answer":   answer,
                    "sources":  context.get("_prebuilt_sources", []),
                    "grounded": bool(context.get("_routing", {}).get("fetch_rag")),
                },
            )
        # -- End prebuilt prompt passthrough ------------------------------------

        # -- Step 2: Corpus retrieval (wiki-first) ---------------------------
        #
        # Strategy:
        #   1. Query wiki pages only (structured, agent-verified content).
        #   2. If wiki results >= wiki_threshold, use them exclusively —
        #      raw docs would only add duplicate content.
        #   3. If wiki results < wiki_threshold, top up with raw docs to
        #      fill the remaining slots up to max_results.
        #
        # This prevents the duplicate-content problem that occurs when both
        # "project-outline.md" (wiki) and
        # "Project Outline.md" (raw) are returned for the same
        # query, wasting context window space on identical material.

        sources:  list[str] = []
        grounded: bool      = False
        results:  list[Any] = []

        # Minimum wiki hits before raw fallback is skipped entirely.
        wiki_threshold = int(context.get("wiki_threshold", 2))

        if self._memory_manager is not None:
            try:
                # -- Pass 1: wiki pages --
                wiki_results = self._memory_manager.query_corpus(
                    instruction,
                    max_results    = max_results,
                    use_embeddings = True,
                )
                # Built-in doc pages (builtin_docs.py) are curated like wiki
                # pages, so they count toward the wiki-first pass.
                wiki_results = [
                    r for r in wiki_results
                    if r.doc_type == "wiki" or r.doc_type in BUILTIN_DOC_TYPES
                ]

                if len(wiki_results) >= wiki_threshold:
                    # Wiki corpus is sufficient — use it exclusively.
                    results = wiki_results[:max_results]
                    logger.debug(
                        "Corpus: wiki-only path (%d wiki results, threshold=%d).",
                        len(wiki_results), wiki_threshold,
                    )
                else:
                    # -- Pass 2: top up with raw docs --
                    remaining = max_results - len(wiki_results)
                    raw_results = self._memory_manager.query_corpus(
                        instruction,
                        max_results    = remaining,
                        use_embeddings = True,
                    )
                    raw_results = [r for r in raw_results if r.doc_type == "raw"]
                    results = wiki_results + raw_results[:remaining]
                    logger.debug(
                        "Corpus: wiki+raw fallback path "
                        "(%d wiki, %d raw, threshold=%d).",
                        len(wiki_results), len(raw_results), wiki_threshold,
                    )

                if results:
                    for doc in results:
                        sources.append(str(doc.path))
                    grounded = True
                    logger.debug(
                        "Corpus: %d doc(s) injected — %s",
                        len(sources), [os.path.basename(s) for s in sources],
                    )
                else:
                    logger.debug(
                        "Corpus: no results (max_results=%d) "
                        "— answering without context.",
                        max_results,
                    )

            except Exception as exc:
                logger.warning(
                    "ConversationalAgent: corpus query failed (%s) — "
                    "proceeding without context.", exc,
                )

        # -- Step 3: Assemble prompt via PromptBuilder -----------------------
        rag_sources = (
            [RagSource(
                path    = str(doc.path),
                content = doc.content[:_MAX_SNIPPET_CHARS],
                label   = builtin_source_label(
                    str(doc.path),
                    str((parse_wiki_doc(doc.content, lenient=True).frontmatter or {}).get("title") or "") or None,
                ),
            )
             for doc in results]
            if results else None
        )
        system, prompt = _PROMPT_BUILDER.build(
            instruction      = instruction,
            current_datetime = datetime.now().astimezone(),
            session_files    = _session_files.get_files(),
            rag_snippets     = rag_sources,
            assistant_name   = assistant_name,
        )

        # -- Step 4: Inference -----------------------------------------------
        try:
            if on_token is not None:
                chunks = []
                _t0 = time.monotonic()
                for chunk in self._runtime.infer_stream(
                    prompt      = prompt,
                    system      = system,
                    max_tokens  = max_tokens,
                    temperature = temperature,
                    label       = "main_dispatch",
                ):
                    on_token(chunk)
                    chunks.append(chunk)
                answer = "".join(chunks)
                _log_infer_throughput("main_dispatch", time.monotonic() - _t0, len(answer))
            else:
                answer = self._runtime.infer(
                    prompt      = prompt,
                    system      = system,
                    max_tokens  = max_tokens,
                    temperature = temperature,
                    label       = "main_dispatch",
                )
        except Exception as exc:
            logger.error(
                "ConversationalAgent: inference failed for subtask %s: %s",
                subtask.subtask_id, exc,
            )
            return AgentResult(
                subtask_id = subtask.subtask_id,
                agent_name = self.name,
                status     = TaskStatus.FAILED,
                output     = {},
                error      = f"Inference error: {exc}",
                diagnostics = _unavailable_diagnostics(exc),
            )

        if _is_fabricated_toolcall(answer):
            logger.warning(
                "ConversationalAgent: fabricated tool-call syntax detected "
                "(legacy RAG path) for subtask %s — %d raw chars discarded.",
                subtask.subtask_id, len(answer),
            )
            return AgentResult(
                subtask_id = subtask.subtask_id,
                agent_name = self.name,
                status     = TaskStatus.COMPLETE,
                output     = {
                    "answer":   _SEARCH_UNAVAILABLE_FALLBACK,
                    "sources":  [],
                    "grounded": False,
                },
            )

        # Empty-completion floor (legacy RAG path only — the prebuilt-prompt
        # path above is exclusively reached via ControllerAgent._execute_plan(),
        # which owns a smarter forced-tool retry before falling back; this
        # path has no tool-dispatch capability of its own and nothing wraps
        # it with a retry, so a single substitution is the best available
        # guarantee that TaskStatus.COMPLETE never carries an empty answer).
        # Since 2026-11-11 it also catches junk replies (classify_non_answer;
        # this path never has tool results, so only "empty" and
        # "script_mismatch" can fire here).
        non_answer = classify_non_answer(
            answer, had_tool_results=False, instruction=subtask.instruction,
        )
        if non_answer is not None:
            logger.warning(
                "ConversationalAgent: non-answer (%s) on legacy RAG path "
                "for subtask %s (%d chars) — substituting fallback.",
                non_answer, subtask.subtask_id, len(answer),
            )
            return AgentResult(
                subtask_id = subtask.subtask_id,
                agent_name = self.name,
                status     = TaskStatus.COMPLETE,
                output     = {
                    "answer":   _EMPTY_RESPONSE_FALLBACK,
                    "sources":  [],
                    "grounded": False,
                },
            )

        sources += [f"session://{sf.filename}" for sf in _session_files.get_files()]

        logger.info(
            "ConversationalAgent.run() complete — answer_chars=%d  "
            "grounded=%s  sources=%d",
            len(answer), grounded, len(sources),
        )

        return AgentResult(
            subtask_id = subtask.subtask_id,
            agent_name = self.name,
            status     = TaskStatus.COMPLETE,
            output     = {
                "answer":   answer,
                "sources":  sources,
                "grounded": grounded,
            },
        )


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _path_to_title(path: str) -> str:
    """
    Convert a file path to a readable title.

    "wiki/project-outline.md"        → "Project Outline"
    "/abs/path/raw/Build Order.md"   → "Build Order"
    """
    name = os.path.basename(path)
    name = os.path.splitext(name)[0]
    name = name.replace("-", " ").replace("_", " ")
    words = [w if w.isupper() and len(w) > 1 else w.title() for w in name.split()]
    return " ".join(words)