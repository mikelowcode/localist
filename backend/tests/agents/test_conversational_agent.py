"""
ConversationalAgent: empty/non-answer guard, tool-call guard and session sources.

Merged 2026-12-18 (test consolidation, Phase C) from: test_conversational_agent_empty_guard.py, test_conversational_agent_toolcall_guard.py, test_conversational_agent_session_sources.py.

── test_conversational_agent_empty_guard.py ──
Tests for the empty-completion floor in ConversationalAgent's legacy RAG
path (the non-prebuilt path, reached when no controller has pre-assembled a
prompt via PromptBuilder).

Background: Ollama can return a well-formed but zero-content stream
("done": true, no content in between) — confirmed live for queries the
model has no tool grounding for and can't verify from training alone (e.g.
a specific recent/future date). TaskStatus.COMPLETE must never carry an
empty answer.

The prebuilt-prompt path (the one ControllerAgent._execute_plan() actually
uses in production) is deliberately NOT guarded here — that path is only
ever reached via the controller, which owns a smarter forced-web_search
retry before falling back (see
ControllerAgent._dispatch_conversational_with_answer_guard() and its tests
in agents/test_controller.py::TestEmptyCompletionGuard / TestNonAnswerGuard). Guarding it a
second time here, with a silent substitution, would mask the empty signal
the controller's retry logic depends on. This file covers only the legacy
path, which has no such wrapper and therefore needs its own floor.

Since 2026-11-11 both guards use classify_non_answer(), which also catches
clean-finishing junk replies ("那些"", " שח") and "Let me search…" stubs —
see TestClassifyNonAnswer below.

── test_conversational_agent_toolcall_guard.py ──
Tests for the fabricated tool-call detection backstop in ConversationalAgent.

Covers §8.8 Open Item 11: the model has been observed emitting malformed
tool-call-shaped strings as its entire output on turns where tools=[].
The guard in conversational_agent.py detects these and substitutes a fixed
fallback message before the result is returned to any caller.

Test structure
--------------
1. Unit tests for _is_fabricated_toolcall() — all 7 observed reference
   strings (verbatim), plus negative-control cases.
2. Integration tests for the prebuilt-prompt path and legacy RAG path:
   fabricated input → fallback substitution with grounded=False, sources=[].
3. Negative-control integration tests: ordinary prose passes through unmodified.

── test_conversational_agent_session_sources.py ──
Tests for session-file source propagation in ConversationalAgent.run().

Covers a gap identified after the session-files source-badge fix: two
places in conversational_agent.py fold attached session files into the
`sources` list as `session://{filename}` sentinel strings.

1. Prebuilt-prompt passthrough path — sources come straight from
   context["_prebuilt_sources"], which controller_agent.py populates
   before dispatch (rag_sources + session:// entries combined).
2. Non-prebuilt corpus-retrieval path — session files are appended to
   the corpus-derived `sources` list just before the agent returns.
"""

from unittest.mock import MagicMock
from unittest.mock import MagicMock, patch

import pytest

from localist.controller_agent import AgentResult, SubTask, TaskStatus
from localist.controller_agent import SubTask, TaskStatus
from localist.conversational_agent import ConversationalAgent
from localist.conversational_agent import ConversationalAgent, _EMPTY_RESPONSE_FALLBACK, classify_non_answer
from localist.conversational_agent import ConversationalAgent, _is_fabricated_toolcall, _SEARCH_UNAVAILABLE_FALLBACK


# ===========================================================================
# From test_conversational_agent_empty_guard.py
# ===========================================================================

def _make_runtime(infer_return: str = "Normal answer.") -> MagicMock:
    rt = MagicMock()
    rt.infer.return_value = infer_return
    return rt


def _make_subtask(
    instruction: str = "Can you look up something?",
    context: dict | None = None,
) -> SubTask:
    return SubTask(
        subtask_id  = "test-subtask-0",
        agent_name  = "conversational_agent",
        instruction = instruction,
        context     = context or {},
    )


class TestLegacyRagPathEmptyGuard:

    def test_empty_answer_replaced_with_fallback(self):
        rt = _make_runtime(infer_return="")
        agent = ConversationalAgent(runtime=rt)
        subtask = _make_subtask()

        result = agent.run(subtask)

        assert result.status == TaskStatus.COMPLETE
        assert result.output["answer"] == _EMPTY_RESPONSE_FALLBACK
        assert result.output["answer"].strip() != ""
        assert result.output["grounded"] is False
        assert result.output["sources"] == []

    def test_whitespace_only_answer_replaced_with_fallback(self):
        """A stream that yields only whitespace chunks is also empty in substance."""
        rt = _make_runtime(infer_return="   \n\t  ")
        agent = ConversationalAgent(runtime=rt)
        subtask = _make_subtask()

        result = agent.run(subtask)

        assert result.output["answer"] == _EMPTY_RESPONSE_FALLBACK

    def test_empty_answer_overrides_grounded_true_from_corpus(self):
        """Guard forces grounded=False even when corpus retrieval would have set it True."""
        rt = _make_runtime(infer_return="")

        doc = MagicMock()
        doc.path = "/wiki/apple-products.md"
        doc.content = "Apple raised MacBook Neo pricing..."
        doc.doc_type = "wiki"
        doc.relevance_score = 0.85

        mm = MagicMock()
        mm.query_corpus.return_value = [doc]

        agent = ConversationalAgent(runtime=rt, memory_manager=mm)
        subtask = _make_subtask()

        result = agent.run(subtask)

        assert result.output["answer"] == _EMPTY_RESPONSE_FALLBACK
        assert result.output["grounded"] is False
        assert result.output["sources"] == []

    def test_normal_output_passes_through_unmodified(self):
        normal_answer = "2 + 2 equals 4."
        rt = _make_runtime(infer_return=normal_answer)
        agent = ConversationalAgent(runtime=rt)
        subtask = _make_subtask(instruction="What is 2 + 2?")

        result = agent.run(subtask)

        assert result.output["answer"] == normal_answer
        assert result.status == TaskStatus.COMPLETE

    def test_non_latin_junk_replaced_with_fallback(self):
        """Real 2026-11-11 OpenRouter reply to an English question."""
        rt = _make_runtime(infer_return=" שח")
        agent = ConversationalAgent(runtime=rt)

        result = agent.run(_make_subtask(instruction="Tell me about the iPhone Air 2 leak"))

        assert result.output["answer"] == _EMPTY_RESPONSE_FALLBACK

    def test_short_answer_not_flagged_on_legacy_path(self):
        """No tool results on this path, so a terse reply is legitimate."""
        rt = _make_runtime(infer_return="Yes.")
        agent = ConversationalAgent(runtime=rt)

        result = agent.run(_make_subtask(instruction="Is Paris in France?"))

        assert result.output["answer"] == "Yes."

    def test_fallback_string_itself_is_never_empty(self):
        """The actual invariant this whole guard exists to protect."""
        assert _EMPTY_RESPONSE_FALLBACK.strip() != ""


class TestPrebuiltPathNotGuardedHere:
    """
    Documents the deliberate asymmetry: the prebuilt-prompt path returns
    whatever the runtime gave it, even if empty — ControllerAgent is the
    only thing that guards this path (see agents/test_controller.py).
    """

    def test_prebuilt_path_returns_empty_answer_unmodified(self):
        rt = _make_runtime(infer_return="")
        agent = ConversationalAgent(runtime=rt)
        subtask = _make_subtask(context={
            "_prebuilt_prompt": "assembled prompt",
            "_prebuilt_system": "system prompt",
            "_routing": {"fetch_rag": False},
        })

        result = agent.run(subtask)

        assert result.status == TaskStatus.COMPLETE
        assert result.output["answer"] == ""


# Real long junk captured by the Phase 1 live smoke (Nemotron 3 Ultra free).
_LIVE_SOUP_PUNCT = (
    ". |————————))生)))uu)OU)s)))#（)(sThePro))))))))))))))))))-ReReRé.Ré.)))))))))"
    "))))))))))))))))))))-Re-Re-Re-Re-Re-Re-Re-Re)-Re-Re-Re-Re-Re)))))-Re))-Re-Re-Re"
    "-Re-Re-Re)))))-Re))-Re)-Re))-Re)-Re)-Re))-Re)-Re)))-Re)-Re-Re-Re-Re-Re-Re)))))-Re"
)
_LIVE_SOUP_NEWLINES = (
    "E(P\n\n\n\n\n\n(PAN\n\nThe%%%%\n\n\nU(PA\n\n\n\nOO(PAATION\n\nThe\nHH(PAN P"
    "\n\n\n(PA\n\n\n\n\n\n\n\n\n\n\n\n\nA\nA\nA\n\n\nAA\n\nThe\n\n\n\n\n\nA\n\nA"
    "\n\nTheI(PA\tnn\nMM(PA\t\n(Pations\n\n\n\n\n\n\nNnn——\n\n\n\n\nNThe\n\n\nAN(P(P-PNN"
)


class TestClassifyNonAnswer:
    """
    classify_non_answer(): the shared rule set. The first four cases are the
    real replies from 2026-11-11 (chat_turns 1452, 1454, 1467, 1471) plus the
    diagnostic's "The.\n\n\n" — each must be flagged; everything after them
    is a legitimate answer that must not be.
    """

    @pytest.mark.parametrize("answer, had_tools, instruction, expected", [
        # Real failures
        ('那些"', True, 'Tell me more about this news story: "GTA VI…"', "script_mismatch"),
        # Only 17% Greek letters — caught as token soup
        ("i.ζiusfrac.\n\nto.τ", True, 'Tell me more about this news story: "GTA VI…"', "degenerate"),
        # Short reply with stray non-Latin letters, below the soup floor
        ("to.τ", True, "Tell me more", "script_mismatch"),
        # Short soup with enough word-like fragments to pass too_short (live)
        (")V)ide(CA)())Document)Das)", True, "Tell me more about this news story", "degenerate"),
        ("11\n1", True, "Tell me more about this news story", "too_short"),
        # A long answer quoting a Greek letter is fine (covered below);
        # a short one in plain Latin is merely short
        ("It leaked.", True, "Tell me more", "too_short"),
        (" שח", True, 'Tell me more about this news story: "iPhone Air 2…"', "script_mismatch"),
        ("Let me search for this news story to get the latest information.\n"
         "searching for iPhone Air 2 and iPhone 18 dummy models leak GSMArena...",
         True, 'Tell me more about this news story: "iPhone Air 2…"', "intent_stub"),
        ("The.\n\n\n\n\n", True, "Tell me more about this news story", "too_short"),
        ("", True, "anything", "empty"),
        ("  \n\t ", False, "anything", "empty"),
        # Junk script is flagged even without tools
        ('那些"', False, "Hi there", "script_mismatch"),
        # Long token soup, live from Nemotron 3 Ultra free (2026-11-11 smoke)
        (_LIVE_SOUP_PUNCT, True, "Tell me more about this news story", "degenerate"),
        (_LIVE_SOUP_NEWLINES, True, "Tell me more about this news story", "degenerate"),
        (_LIVE_SOUP_PUNCT, False, "Hi there", "degenerate"),
    ])
    def test_flags_non_answers(self, answer, had_tools, instruction, expected):
        assert classify_non_answer(
            answer, had_tool_results=had_tools, instruction=instruction,
        ) == expected

    @pytest.mark.parametrize("answer, had_tools, instruction", [
        # Terse but real, grounded answers (numbers count as words)
        ("Bitcoin is $87,000.", True, "Look up the bitcoin price"),
        ("It's 72°F and sunny in Austin.", True, "Look up Austin weather"),
        ("The answer is 4 (2 + 2).", False, "What is 2+2?"),
        ("Done — saved to notes.md.", False, "Save that to notes.md"),
        ("Paris (France).", False, "Where is the Louvre?"),
        ("It launches November 19, 2026.", True, "When does GTA 6 launch?"),
        # Short replies are fine when no tool grounding was involved
        ("Yes.", False, "Is Paris in France?"),
        ("Hi!", False, "Hello"),
        # A user writing in another script gets an answer in that script
        ("你好，我能帮你什么？", False, "你好"),
        ("东京今天晴，最高气温18度。", True, "东京今天天气怎么样？"),
        # Accented Latin is Latin
        ("Ja, das stimmt. Die Straße ist gesperrt.", True, "Ist die Straße gesperrt?"),
        # A Greek letter inside a real answer is not junk
        ("The circle's area is π r², so about 78.5 square metres.", True, "Look up circle area"),
        # "Let me…" inside a real, long answer is not a stub
        ("Let me summarize what the search found. " + "GTA VI launches on November 19. " * 12,
         True, "Look up GTA 6"),
        # A stub-shaped opener is only a stub when tool results were present
        ("Let me check on that for you.", False, "Can you check something?"),
        # Code scores low on word/whitespace share — fenced code is excluded
        ("Here is the function:\n\n```python\ndef area(r):\n    return 3.14159 * r ** 2\n\n"
         "if __name__ == '__main__':\n    print(area(2))\n```\n\nIt prints 12.566.",
         False, "Write a Python function for circle area"),
        # Markdown tables (like stored turn 1465) are real answers
        ("| Metric | Figure |\n|--------|--------|\n| **Pre-orders** | **7.71 million** |\n"
         "| **Revenue** | **$751 million** |\n| **PS5 share** | **74%** |",
         True, "Look up GTA 6 preorder sales stats."),
    ])
    def test_passes_real_answers(self, answer, had_tools, instruction):
        assert classify_non_answer(
            answer, had_tool_results=had_tools, instruction=instruction,
        ) is None


# ── Long intent stubs (PLAN_tool_fetch_targeting.md, Phase E, 2026-12-18) ──

_STUB_2026_12_18_A = (
    'I will fetch the README from the `Hitendra1632/skillworld` repository to provide a detailed summary.'
    '\n\n**Reasoning**\nSince the previous search only provided a high-level description ("World\'s best '
    'skills"), I need to access the actual content of the `README.md` file to understand the project\'s '
    'purpose, features, and technical implementation. I will use the `page_fetch` tool on the repository\'s '
    'main page to retrieve this information.'
)
_STUB_2026_12_18_B = (
    'I will fetch the `README.md` from the `Hitendra1632/skillworld` repository to provide a summary.'
    '\n\n**Reasoning**\nThe previous search result only provided a brief tagline ("World\'s best skills"). '
    'To provide a meaningful summary, I need to access the actual content of the repository\'s main page, '
    'where the README is hosted. I will use the `page_fetch` tool on the repository URL found in the '
    'previous search.'
)


class TestLongIntentStub:

    @pytest.mark.parametrize("answer", [_STUB_2026_12_18_A, _STUB_2026_12_18_B])
    def test_2026_12_18_replies_are_stubs(self, answer):
        assert len(answer.split()) > 60
        assert classify_non_answer(answer, had_tool_results=True) == "intent_stub"

    def test_real_answer_opening_with_let_me_is_fine(self):
        answer = (
            "Let me summarize what the search found. Skillworld is a GitHub project that scores "
            + "public agent skills every day and keeps one winner per job. " * 6
            + "It currently lists 290 skills out of 2,727 scored."
        )
        assert len(answer.split()) > 60
        assert classify_non_answer(answer, had_tool_results=True) is None

    def test_offer_at_the_end_is_fine(self):
        answer = (
            "The Hitendra1632/skillworld repository is described as \"World's best skills,\" updated daily, "
            "with 2 stars. The search gave only that description, not the README. "
            "Ask me to read the README of Hitendra1632/skillworld for more."
        )
        assert classify_non_answer(answer, had_tool_results=True) is None

    def test_very_long_reply_is_never_a_stub(self):
        answer = "I will search the docs. I will check the code. " + "Real content here. " * 120
        assert classify_non_answer(answer, had_tool_results=True) is None

    def test_only_on_tool_turns(self):
        assert classify_non_answer(_STUB_2026_12_18_A, had_tool_results=False) is None


# ===========================================================================
# From test_conversational_agent_toolcall_guard.py
# ===========================================================================

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

# All seven verbatim reference strings from live occurrences (§8.8 Open Item 11).
_REFERENCE_FABRICATIONS = [
    '<|toolcall>call:web search{queries:[<|"|>Apple price hike MacBook Neo iPad<|"|>,<|"|>MacBook Neo price change<|"|>,<|"|>iPad price increase<|"|>]}<toolcall|>',
    '<|toolcall>call:websearch{query: "next-generation in-house Microsoft AI models Build 2026"}<tool_call|>',
    '<|toolcall>call:websearch{query:<|"|>Microsoft next-generation in-house AI models<|"|>}<tool_call|>',
    '<|toolcall>call:web search{query: "Apple MacBook Neo price hike and iPad price hike"}<tool_call|>',
    '<|toolcall>call:websearch{query: "Microsoft next-generation in-house AI models"}<tool_call|>',
    '<|toolcall>call:websearch{query: "when was microsoft\'s first formal investment in openai"}<tool_call|>',
    '<|tool_call>call:web_search{query:<|"|>LangSmith Engine<|"|>}<tool_call|>',
]

_NEGATIVE_CONTROLS = [
    "I'll use this tool to help you with that.",
    "Let's call this Phase 2 of the project.",
    "",
    "Based on the web search, here is a summary...",
    "You can call the web_search tool if needed.",
]


def _make_toolcall_subtask(
    instruction: str = "Can you look up something?",
    context: dict | None = None,
    subtask_id: str = "test-subtask-0",
) -> SubTask:
    return SubTask(
        subtask_id  = subtask_id,
        agent_name  = "conversational_agent",
        instruction = instruction,
        context     = context or {},
    )


def _prebuilt_subtask(infer_return: str, fetch_rag: bool = False) -> SubTask:
    """SubTask that exercises the prebuilt-prompt path."""
    return _make_toolcall_subtask(
        context={
            "_prebuilt_prompt": "assembled 6-slot prompt goes here",
            "_prebuilt_system": "system prompt",
            "_routing": {"fetch_rag": fetch_rag},
        },
    )


# ---------------------------------------------------------------------------
# 1. Unit tests — _is_fabricated_toolcall()
# ---------------------------------------------------------------------------

class TestIsFabricatedToolcall:

    @pytest.mark.parametrize("fabrication", _REFERENCE_FABRICATIONS)
    def test_all_seven_reference_strings_match(self, fabrication: str):
        """Every verbatim live-observed fabrication string must return True."""
        assert _is_fabricated_toolcall(fabrication) is True, (
            f"Pattern did not match reference string: {fabrication!r}"
        )

    @pytest.mark.parametrize("safe_text", _NEGATIVE_CONTROLS)
    def test_negative_controls_do_not_match(self, safe_text: str):
        """Ordinary prose — including text that mentions 'tool', 'call', or 'web search'
        in natural language — must return False."""
        assert _is_fabricated_toolcall(safe_text) is False, (
            f"Pattern incorrectly matched safe text: {safe_text!r}"
        )

    def test_empty_string_does_not_match(self):
        assert _is_fabricated_toolcall("") is False

    def test_partial_opening_only_does_not_match(self):
        """An opening fragment with no closing bracket must not match."""
        assert _is_fabricated_toolcall("<|toolcall>call:web search{query: ...}") is False

    def test_partial_closing_only_does_not_match(self):
        """A closing fragment with no opening must not match."""
        assert _is_fabricated_toolcall("call:websearch{query: ...}<tool_call|>") is False

    def test_call_web_anchor_is_required(self):
        """Without the 'call:web' middle anchor the pattern must not match,
        even with valid-looking outer brackets."""
        assert _is_fabricated_toolcall("<|toolcall>whatever<tool_call|>") is False


# ---------------------------------------------------------------------------
# 2. Integration tests — prebuilt-prompt path
# ---------------------------------------------------------------------------

class TestPrebuiltPathGuard:

    @pytest.mark.parametrize("fabrication", _REFERENCE_FABRICATIONS)
    def test_fabricated_output_is_replaced_with_fallback(self, fabrication: str):
        """Fabricated tool-call from runtime.infer() → fallback substituted."""
        rt = _make_runtime(infer_return=fabrication)
        agent = ConversationalAgent(runtime=rt)
        subtask = _prebuilt_subtask(infer_return=fabrication)

        result = agent.run(subtask)

        assert result.status == TaskStatus.COMPLETE
        assert result.output["answer"] == _SEARCH_UNAVAILABLE_FALLBACK
        assert result.output["grounded"] is False
        assert result.output["sources"] == []

    def test_fabrication_overrides_fetch_rag_true(self):
        """guard forces grounded=False even when _routing.fetch_rag is True."""
        fabrication = _REFERENCE_FABRICATIONS[0]
        rt = _make_runtime(infer_return=fabrication)
        agent = ConversationalAgent(runtime=rt)
        subtask = _prebuilt_subtask(infer_return=fabrication, fetch_rag=True)

        result = agent.run(subtask)

        assert result.output["answer"] == _SEARCH_UNAVAILABLE_FALLBACK
        assert result.output["grounded"] is False
        assert result.output["sources"] == []

    def test_normal_output_passes_through_unmodified(self):
        """Ordinary grounded prose must not be altered by the guard."""
        normal_answer = "Apple's MacBook Neo was announced in March 2026 with a 15% price increase."
        rt = _make_runtime(infer_return=normal_answer)
        agent = ConversationalAgent(runtime=rt)
        subtask = _prebuilt_subtask(infer_return=normal_answer, fetch_rag=True)

        result = agent.run(subtask)

        assert result.output["answer"] == normal_answer
        assert result.output["grounded"] is True
        assert result.status == TaskStatus.COMPLETE

    def test_negative_control_text_passes_through(self):
        """Prose that mentions 'tool' and 'call' in ordinary usage is not blocked."""
        safe_answer = "You can call the web_search tool if needed."
        rt = _make_runtime(infer_return=safe_answer)
        agent = ConversationalAgent(runtime=rt)
        subtask = _prebuilt_subtask(infer_return=safe_answer)

        result = agent.run(subtask)

        assert result.output["answer"] == safe_answer


# ---------------------------------------------------------------------------
# 3. Integration tests — legacy RAG path
# ---------------------------------------------------------------------------

class TestLegacyRagPathGuard:

    @pytest.mark.parametrize("fabrication", _REFERENCE_FABRICATIONS)
    def test_fabricated_output_is_replaced_with_fallback(self, fabrication: str):
        """Fabricated tool-call from runtime.infer() on the legacy path → fallback."""
        rt = _make_runtime(infer_return=fabrication)
        # No memory_manager — legacy path with grounded=False
        agent = ConversationalAgent(runtime=rt)
        subtask = _make_toolcall_subtask()

        result = agent.run(subtask)

        assert result.status == TaskStatus.COMPLETE
        assert result.output["answer"] == _SEARCH_UNAVAILABLE_FALLBACK
        assert result.output["grounded"] is False
        assert result.output["sources"] == []

    def test_fabrication_overrides_grounded_true_from_corpus(self):
        """Guard forces grounded=False even when corpus retrieval would have set it True."""
        fabrication = _REFERENCE_FABRICATIONS[1]
        rt = _make_runtime(infer_return=fabrication)

        # Build a memory_manager that returns a corpus result (would set grounded=True).
        doc = MagicMock()
        doc.path = "/wiki/apple-products.md"
        doc.content = "Apple raised MacBook Neo pricing..."
        doc.doc_type = "wiki"
        doc.relevance_score = 0.85

        mm = MagicMock()
        mm.query_corpus.return_value = [doc]

        agent = ConversationalAgent(runtime=rt, memory_manager=mm)
        subtask = _make_toolcall_subtask()

        result = agent.run(subtask)

        assert result.output["answer"] == _SEARCH_UNAVAILABLE_FALLBACK
        assert result.output["grounded"] is False
        assert result.output["sources"] == []

    def test_normal_output_passes_through_unmodified(self):
        """Ordinary answer on the legacy path is not touched by the guard."""
        normal_answer = "2 + 2 equals 4."
        rt = _make_runtime(infer_return=normal_answer)
        agent = ConversationalAgent(runtime=rt)
        subtask = _make_toolcall_subtask(instruction="What is 2 + 2?")

        result = agent.run(subtask)

        assert result.output["answer"] == normal_answer
        assert result.status == TaskStatus.COMPLETE

    def test_grounded_normal_output_preserves_sources(self):
        """Normal grounded answer: sources list and grounded=True must be preserved."""
        normal_answer = "Here is what the wiki says about Localist."
        rt = _make_runtime(infer_return=normal_answer)

        doc = MagicMock()
        doc.path = "/wiki/how-localist-works.md"
        doc.content = "Localist is a local AI assistant..."
        doc.doc_type = "wiki"
        doc.relevance_score = 0.90

        mm = MagicMock()
        mm.query_corpus.return_value = [doc]

        agent = ConversationalAgent(runtime=rt, memory_manager=mm)
        subtask = _make_toolcall_subtask(instruction="Tell me about Localist.")

        result = agent.run(subtask)

        assert result.output["answer"] == normal_answer
        assert result.output["grounded"] is True
        assert "/wiki/how-localist-works.md" in result.output["sources"]


# ===========================================================================
# From test_conversational_agent_session_sources.py
# ===========================================================================

def _make_sources_subtask(
    instruction: str = "Can you look up something?",
    context: dict | None = None,
    subtask_id: str = "test-subtask-0",
) -> SubTask:
    return SubTask(
        subtask_id  = subtask_id,
        agent_name  = "conversational_agent",
        instruction = instruction,
        context     = context or {},
    )


def _fake_session_file(filename: str) -> MagicMock:
    sf = MagicMock()
    sf.filename = filename
    return sf


class TestPrebuiltPathSources:

    def test_prebuilt_path_passes_through_prebuilt_sources(self):
        """_prebuilt_sources (as assembled by controller_agent._execute_plan)
        must be returned unchanged in AgentResult.output['sources']."""
        prebuilt_sources = [
            "/wiki/how-localist-works.md",
            "session://notes.md",
        ]
        rt = _make_runtime(infer_return="Normal answer.")
        agent = ConversationalAgent(runtime=rt)
        subtask = _make_sources_subtask(
            context={
                "_prebuilt_prompt":  "assembled 6-slot prompt goes here",
                "_prebuilt_system":  "system prompt",
                "_prebuilt_sources": prebuilt_sources,
                "_routing": {"fetch_rag": True},
            },
        )

        result = agent.run(subtask)

        assert result.status == TaskStatus.COMPLETE
        assert result.output["sources"] == prebuilt_sources


class TestNonPrebuiltPathSessionFiles:

    def test_non_prebuilt_path_appends_session_files_to_sources(self):
        """Session files must be appended alongside RAG-derived sources
        on the legacy corpus-retrieval path."""
        doc = MagicMock()
        doc.path = "/wiki/how-localist-works.md"
        doc.content = "Localist is a local AI assistant..."
        doc.doc_type = "wiki"
        doc.relevance_score = 0.90

        mm = MagicMock()
        mm.query_corpus.return_value = [doc]

        rt = _make_runtime(infer_return="Here is what the wiki says.")
        agent = ConversationalAgent(runtime=rt, memory_manager=mm)
        subtask = _make_sources_subtask(instruction="Tell me about Localist.")

        with patch(
            "localist.conversational_agent._session_files.get_files",
            return_value=[
                _fake_session_file("notes.md"),
                _fake_session_file("todo.txt"),
            ],
        ):
            result = agent.run(subtask)

        assert result.status == TaskStatus.COMPLETE
        assert "/wiki/how-localist-works.md" in result.output["sources"]
        assert "session://notes.md" in result.output["sources"]
        assert "session://todo.txt" in result.output["sources"]


class TestClaimedSearch:
    """Phase B of PLAN_followups_and_history.md (2026-12-19): a reply on a
    turn where no tool ran that claims a search is a non-answer."""

    GEMINI_HELIUM = (
        'I do not have any information regarding a product or technology called "Google\'s '
        'Gemini Helium" in my training data or through current web search results.\n\n'
        '**Reasoning**\nI searched for "Google Gemini Helium" and "Gemini Helium" to see if it '
        'refers to a specific hardware accelerator, a lightweight version of the Gemini model, '
        'or a project related to Google\'s "Helium" (the 5G wireless network).'
    )   # 2026-12-19 12:21, verbatim opening

    @pytest.mark.parametrize("answer", [
        GEMINI_HELIUM,
        "I looked it up and there is no such release.",
        "I've searched the web and found nothing about that model.",
        "I ran a quick web search, but nothing came back.",
        "According to my search, the company was founded in 1998.",
        "I checked online and the store closes at 9pm.",
    ])
    def test_claims_on_no_tool_turn(self, answer):
        assert classify_non_answer(answer, had_tool_results=False) == "claimed_search"

    @pytest.mark.parametrize("answer", [
        "From the `news_search` tool results in the previous turn: Helium is a lightweight model.",
        "You could search for the official announcement to confirm.",
        "If you search for 'Gemini Helium' you'll find Google's post.",
        "Paris is the capital of France.",
        "Researchers searched the archive for years before finding it.",
    ])
    def test_not_a_claim(self, answer):
        assert classify_non_answer(answer, had_tool_results=False) is None

    def test_tool_turn_is_not_checked(self):
        assert classify_non_answer(
            "I searched GitHub and found the repo astral-sh/uv, which has 60,000 stars.",
            had_tool_results=True,
        ) is None
