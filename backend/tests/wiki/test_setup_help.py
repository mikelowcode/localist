"""
Setup help without a model (PLAN_self_docs_wiki.md Phase 5, 2026-12-09).

Covers: RuntimeUnavailableError classification in the runtime clients, the
setup_help engine (page loading, ranking, /help, the no-model reply), the
planner's /help (P0) and "questions about Localist" (P0b) rules, the
controller's /help and no-model paths (no inference anywhere), multi-type
query_corpus filtering, and built-in source labels in the prompt.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from localist.base_runtime_client import (
    RuntimeOutOfMemoryError, RuntimeUnavailableError, is_runtime_unavailable,
)
from localist.builtin_docs import builtin_source_label
from localist.controller_agent import (
    AgentResult,
    ControllerAgent,
    TaskStatus,
    _failure_info,
)
from localist.conversational_agent import _unavailable_diagnostics
from localist.memory_manager import MemoryManager
from localist.ollama_runtime_client import OllamaRuntimeClient
from localist.omlx_runtime_client import OMLXRuntimeClient
from localist.openrouter_runtime_client import OpenRouterError
from localist.planner import Planner
from localist.prompt_builder import PromptBuilder, RagSource
from tests.support import REPO_ROOT as _REPO_ROOT
from localist.setup_help import (
    MATCH_FLOOR,
    answer_command,
    answer_docs,
    answer_help,
    docs_query,
    answer_out_of_memory,
    answer_without_model,
    help_query,
    is_doc_command,
    is_setup_question,
    load_app_pages,
    load_setup_pages,
    rank_pages,
)

_DOCS_ROOT  = _REPO_ROOT / "docs"
_QUESTIONS  = _REPO_ROOT / "diagnostics" / "self_docs_questions.json"

_UNREACHABLE = {"reason": "unreachable", "backend": "oMLX", "base_url": "http://localhost:8000"}


@pytest.fixture(scope="module")
def pages():
    return load_setup_pages(_DOCS_ROOT)


@pytest.fixture(scope="module")
def app_pages():
    return load_app_pages(_DOCS_ROOT)


def _questions(prefix: str) -> list[dict]:
    data = json.loads(_QUESTIONS.read_text())
    qs = data if isinstance(data, list) else data["questions"]
    return [q for q in qs if q["id"].startswith(prefix)]


# ---------------------------------------------------------------------------
# 1. Runtime error classification
# ---------------------------------------------------------------------------

def _response(status: int, text: str = "") -> MagicMock:
    r = MagicMock()
    r.status_code = status
    r.text = text
    return r


class TestRuntimeUnavailableError:

    def test_is_a_runtime_error(self):
        exc = RuntimeUnavailableError("x", reason="unreachable", backend="oMLX")
        assert isinstance(exc, RuntimeError)
        assert is_runtime_unavailable(exc)

    def test_plain_runtime_error_is_not_unavailable(self):
        assert not is_runtime_unavailable(RuntimeError("oMLX returned HTTP 500"))

    @pytest.mark.parametrize("kind,expected", [
        ("no_key", True), ("auth", True), ("transport", True),
        ("daily_limit", False), ("upstream_busy", False), ("no_endpoint", False),
    ])
    def test_openrouter_kinds(self, kind, expected):
        assert is_runtime_unavailable(OpenRouterError(kind, "msg")) is expected

    def test_omlx_connection_refused(self):
        client = OMLXRuntimeClient(chat_model="m", base_url="http://127.0.0.1:9")
        with patch("localist.omlx_runtime_client.requests.post",
                   side_effect=requests.ConnectionError("refused")):
            with pytest.raises(RuntimeUnavailableError) as info:
                client.infer(prompt="hi")
        assert info.value.reason == "unreachable"
        assert info.value.backend == "oMLX"
        assert info.value.base_url == "http://127.0.0.1:9"

    def test_omlx_404_is_model_missing(self):
        client = OMLXRuntimeClient(chat_model="m", base_url="http://127.0.0.1:9")
        with patch("localist.omlx_runtime_client.requests.post",
                   return_value=_response(404, "model not found")):
            with pytest.raises(RuntimeUnavailableError) as info:
                client.infer(prompt="hi")
        assert info.value.reason == "model_missing"

    def test_omlx_500_stays_a_plain_runtime_error(self):
        client = OMLXRuntimeClient(chat_model="m", base_url="http://127.0.0.1:9")
        with patch("localist.omlx_runtime_client.requests.post",
                   return_value=_response(500, "boom")):
            with pytest.raises(RuntimeError) as info:
                client.infer(prompt="hi")
        assert not is_runtime_unavailable(info.value)

    def test_ollama_connection_refused(self):
        client = OllamaRuntimeClient(chat_model="m", base_url="http://127.0.0.1:9")
        with patch("localist.ollama_runtime_client.requests.post",
                   side_effect=requests.ConnectionError("refused")):
            with pytest.raises(RuntimeUnavailableError) as info:
                client.infer(prompt="hi")
        assert info.value.reason == "unreachable"
        assert info.value.backend == "Ollama"

    def test_ollama_404_is_model_missing(self):
        client = OllamaRuntimeClient(chat_model="m", base_url="http://127.0.0.1:9")
        with patch("localist.ollama_runtime_client.requests.post",
                   return_value=_response(404, '{"error":"model not found"}')):
            with pytest.raises(RuntimeUnavailableError) as info:
                client.infer(prompt="hi")
        assert info.value.reason == "model_missing"


class TestAgentDiagnostics:

    def test_unavailable_error_flags_the_result(self):
        exc = RuntimeUnavailableError("x", reason="unreachable", backend="oMLX",
                                      base_url="http://localhost:8000")
        assert _unavailable_diagnostics(exc) == {"runtime_unavailable": {
            "reason": "unreachable", "backend": "oMLX", "base_url": "http://localhost:8000",
        }}

    def test_openrouter_key_error_flags_the_result(self):
        info = _unavailable_diagnostics(OpenRouterError("no_key", "No key"))["runtime_unavailable"]
        assert info["reason"] == "no_key"
        assert info["backend"] == "OpenRouter"

    def test_other_errors_add_nothing(self):
        assert _unavailable_diagnostics(RuntimeError("HTTP 500")) == {}

    def test_info_needs_every_result_failed(self):
        failed = AgentResult("s", "conversational_agent", TaskStatus.FAILED, {}, "e",
                             diagnostics={"runtime_unavailable": dict(_UNREACHABLE)})
        ok = AgentResult("s2", "conversational_agent", TaskStatus.COMPLETE, {"answer": "x"})
        plain = AgentResult("s3", "conversational_agent", TaskStatus.FAILED, {}, "e")
        assert _failure_info([failed], "runtime_unavailable") == _UNREACHABLE
        assert _failure_info([failed, ok], "runtime_unavailable") is None
        assert _failure_info([plain], "runtime_unavailable") is None
        assert _failure_info([], "runtime_unavailable") is None


# ---------------------------------------------------------------------------
# 2. setup_help engine
# ---------------------------------------------------------------------------

class TestPages:

    def test_loads_every_setup_page_with_example_questions(self, pages):
        assert len(pages) == 15
        for page in pages:
            assert page.title and page.body
            assert 3 <= len(page.asks) <= 6, page.name
            assert page.key == f"builtin:user-setup-guide/{page.name}.md"

    def test_missing_folder_gives_no_pages(self, tmp_path):
        assert load_setup_pages(tmp_path) == []

    def test_every_setup_question_has_its_page_in_the_top_3(self, pages):
        """Keyword-only ranking (no embeddings): the right page is offered
        among the three each reply names (measured 2026-12-09)."""
        for q in _questions("S"):
            top3 = [p.name for _, p in rank_pages(q["question"], pages)[:3]]
            assert q["expected_page"] in top3, (q["id"], top3)

    def test_exact_page_name_comes_first(self, pages):
        assert rank_pages("setup-backup-and-reset", pages)[0][1].name == "setup-backup-and-reset"


class TestHelpQuery:

    @pytest.mark.parametrize("text,expected", [
        ("/help", ""), ("  /HELP  ", ""), ("/help where are the logs", "where are the logs"),
        ("/helpme", None), ("help me", None), ("please /help", None),
    ])
    def test_parsing(self, text, expected):
        assert help_query(text) == expected


class TestAnswerHelp:

    def test_bare_help_lists_every_page(self, pages):
        answer = answer_help("", pages).answer
        for page in pages:
            assert f"`/help {page.name}`" in answer
        assert "**Setting up**" in answer and "**Fixing problems**" in answer

    def test_question_shows_best_page_and_two_alternatives(self, pages):
        result = answer_help("where are the log files", pages)
        assert result.matched
        assert result.pages[0].name == "setup-where-files-live"
        assert len(result.pages) == 3
        assert result.answer.startswith("## Where Localist keeps")
        assert "**Other pages that may help:**" in result.answer

    def test_page_headings_move_down_a_level(self, pages):
        answer = answer_help("setup-where-files-live", pages).answer
        assert "\n### Your data" in answer
        assert "\n## Your data" not in answer

    def test_links_become_help_commands(self, pages):
        answer = answer_help("setup-where-files-live", pages).answer
        assert "`/help setup-backup-and-reset`" in answer
        assert "[[" not in answer

    def test_no_match_lists_the_pages(self, pages):
        result = answer_help("zzz qqq", pages)
        assert not result.matched
        assert "couldn't match" in result.answer
        assert rank_pages("zzz qqq", pages)[0][0] < MATCH_FLOOR

    @pytest.mark.parametrize("topic, expected", [
        ("ollama",     "troubleshoot-ollama-cloud"),
        ("embeddings", "setup-embeddings"),
        ("backup",     "setup-backup-and-reset"),
    ])
    def test_one_word_topic_offers_did_you_mean(self, pages, topic, expected):
        """One common word can't reach MATCH_FLOOR; /help offers the best
        three pages instead of the whole list (Phase 9, user's choice)."""
        assert rank_pages(topic, pages)[0][0] < MATCH_FLOOR
        result = answer_help(topic, pages)
        assert not result.matched
        assert "Did you mean" in result.answer
        assert len(result.pages) == 3
        assert expected in [p.name for p in result.pages]
        assert f"`/help {expected}`" in result.answer
        assert "**Setting up**" not in result.answer   # not the full list

    def test_no_pages(self):
        assert "isn't available" in answer_help("anything", []).answer

    def test_links_to_architecture_pages_become_docs_commands(self, pages):
        """Setup pages linking an architecture page used to show its bare
        name; it's now a /docs command (2026-12-10, Phase 2)."""
        with patch("localist.setup_help.get_builtin_docs_root", return_value=_DOCS_ROOT):
            for page in pages:
                answer = answer_help(page.name, pages).answer
                assert "[[" not in answer, page.name
                for name in re.findall(r"\[\[([a-z0-9-]+)\]\]", page.body):
                    cmd = "/help" if name.startswith(("setup-", "troubleshoot-")) else "/docs"
                    assert f"`{cmd} {name}`" in answer, (page.name, name)


# ---------------------------------------------------------------------------
# 2b. /docs: the architecture pages (2026-12-10, PLAN_clickable_help_links.md)
# ---------------------------------------------------------------------------

class TestDocsQuery:

    @pytest.mark.parametrize("text,expected", [
        ("/docs", ""), ("  /DOCS  ", ""), ("/docs how does routing work", "how does routing work"),
        ("/docsx", None), ("docs please", None), ("read the /docs", None),
    ])
    def test_parsing(self, text, expected):
        assert docs_query(text) == expected

    @pytest.mark.parametrize("text,expected", [
        ("/help", True), ("/docs tools", True), ("/files", False), ("hello", False),
    ])
    def test_is_doc_command(self, text, expected):
        assert is_doc_command(text) is expected

    def test_answer_command_ignores_other_text(self):
        assert answer_command("what is Localist?") is None


class TestAnswerDocs:

    def test_loads_every_architecture_page(self, app_pages):
        assert len(app_pages) >= 15
        assert all(p.name.startswith("localist-") for p in app_pages)
        assert all(p.key.startswith("builtin:wiki-seed/") for p in app_pages)
        assert all(p.command == "/docs" for p in app_pages)

    def test_bare_docs_lists_every_page_and_points_to_help(self, app_pages):
        answer = answer_docs("", app_pages, []).answer
        for page in app_pages:
            assert f"`/docs {page.name}`" in answer
        assert "`/help`" in answer

    def test_exact_name_shows_the_page(self, app_pages):
        result = answer_docs("localist-planner-routing", app_pages, [])
        assert result.matched
        assert result.pages[0].name == "localist-planner-routing"
        assert result.answer.startswith("## How the Localist Planner")
        assert "---" not in result.answer.split("\n")[0]      # no front matter

    def test_links_become_docs_commands(self, app_pages, pages):
        with patch("localist.setup_help.get_builtin_docs_root", return_value=_DOCS_ROOT):
            answer = answer_docs("localist-request-flow", app_pages, pages).answer
        assert "`/docs localist-planner-routing`" in answer
        assert "[[" not in answer

    @pytest.mark.parametrize("query, expected", [
        ("how does routing work",   "localist-planner-routing"),
        ("planner",                 "localist-planner-routing"),
        ("memory",                  "localist-episodic-memory"),
        ("privacy",                 "localist-privacy-and-data"),
        ("how are embeddings used", "localist-document-retrieval"),
        ("what is the graph",       "localist-graph-retrieval"),
        ("release history",         "localist-release-history"),
    ])
    def test_topics_open_the_right_page(self, app_pages, query, expected):
        """Short topics used to land on the wrong page under BM25 alone;
        a word from the file name now counts (2026-12-10)."""
        result = answer_docs(query, app_pages, [])
        assert result.matched
        assert result.pages[0].name == expected

    def test_and_in_a_query_boosts_nothing(self, app_pages):
        plain = answer_docs("tools", app_pages, [])
        with_and = answer_docs("tools and", app_pages, [])
        assert plain.pages[0].name == with_and.pages[0].name == "localist-tools"

    def test_setup_page_name_shows_the_setup_page(self, app_pages, pages):
        result = answer_docs("setup-api-keys", app_pages, pages)
        assert result.pages[0].name == "setup-api-keys"
        assert result.pages[0].command == "/help"

    def test_no_match_lists_the_pages(self, app_pages):
        result = answer_docs("zzz qqq", app_pages, [])
        assert not result.matched
        assert "`/docs localist-overview`" in result.answer

    def test_no_pages(self):
        assert "aren't available" in answer_docs("anything", [], []).answer


class TestAnswerWithoutModel:

    def test_setup_question_gets_status_and_its_page(self, pages):
        result = answer_without_model("Where do I put my web search API key in Localist?",
                                      _UNREACHABLE, pages)
        assert result.matched
        assert result.answer.startswith(
            "> **Localist can't reach oMLX at `http://localhost:8000`, so no AI model can answer"
        )
        assert result.pages[0].name == "setup-api-keys"

    def test_other_question_gets_the_fix_page(self, pages):
        result = answer_without_model("write a poem about the sea", _UNREACHABLE, pages)
        assert not result.matched
        assert "needs a model to answer" in result.answer
        assert [p.name for p in result.pages] == [
            "troubleshoot-runtime-unreachable", "setup-choose-backend", "troubleshoot-ollama-cloud",
        ]

    def test_model_missing_wording(self, pages):
        info = {"reason": "model_missing", "backend": "Ollama", "base_url": "http://localhost:11434"}
        answer = answer_without_model("hello", info, pages).answer
        assert "Ollama is running, but it doesn't have the chat model" in answer
        assert "Settings → General → Chat Model" in answer

    def test_openrouter_key_wording_and_page(self, pages):
        info = {"reason": "no_key", "backend": "OpenRouter", "base_url": ""}
        result = answer_without_model("hello", info, pages)
        assert "OpenRouter needs a valid API key" in result.answer
        assert result.pages[0].name == "setup-api-keys"

    def test_first_timer_question_matches(self, pages):
        assert is_setup_question("How do I get started?", pages)
        assert not is_setup_question("write a poem about the sea", pages)


# ---------------------------------------------------------------------------
# 3. Planner rules
# ---------------------------------------------------------------------------

@pytest.fixture
def planner():
    return Planner(runtime=MagicMock())


class TestPlannerHelp:

    @pytest.mark.parametrize("text", ["/help", "/help where are my logs", "/HELP setup-api-keys"])
    def test_help_is_priority_0_setup_help(self, planner, text):
        plan = planner.route(text, {})
        assert plan.priority == 0
        assert plan.setup_help is True
        assert plan.tools_to_call == []
        assert not plan.fetch_rag

    def test_helpme_is_not_help(self, planner):
        assert planner.route("/helpme", {}).setup_help is False

    @pytest.mark.parametrize("text", ["/docs", "/docs how does routing work", "/DOCS localist-tools"])
    def test_docs_is_priority_0_too(self, planner, text):
        plan = planner.route(text, {})
        assert plan.priority == 0
        assert plan.setup_help is True
        assert plan.tools_to_call == [] and not plan.fetch_rag


class TestPlannerAboutLocalist:

    def test_every_setup_question_routes_to_the_builtin_docs(self, planner):
        for q in _questions("S"):
            plan = planner.route(q["question"], {})
            assert plan.rag_doc_types == ("app_docs", "setup_guide"), q["id"]
            assert plan.fetch_rag and plan.tools_to_call == [] and plan.priority == 4

    def test_web_search_wording_no_longer_goes_to_the_web(self, planner):
        """The 2026-12-09 failure: S03 and S08 routed to P3 web search."""
        for text in ("Where do I put my web search API key in Localist?",
                     "Web search isn't working in Localist. How do I fix it?"):
            plan = planner.route(text, {})
            assert plan.tools_to_call == [] and plan.rag_doc_types

    @pytest.mark.parametrize("text", [
        "Summarize the release notes for the latest release of mikelowcode/localist",
        "Remember that Localist settings live in the .env file",
        "Search the web for Localist setup guides",
        "add to wiki: how to set up Localist",
        "fix the error on https://example.com/localist",
        "Describe the evolution of the Localist app since its original form.",
        "my app won't start, how do I fix it?",
    ])
    def test_stands_aside(self, planner, text):
        assert planner.route(text, {}).rag_doc_types == ()


# ---------------------------------------------------------------------------
# 4. Controller
# ---------------------------------------------------------------------------

def _failing_agent(diagnostics: dict) -> MagicMock:
    agent = MagicMock()
    agent.name = "conversational_agent"
    agent.can_handle.return_value = True
    agent.run.side_effect = lambda st: AgentResult(
        subtask_id = st.subtask_id,
        agent_name = "conversational_agent",
        status     = TaskStatus.FAILED,
        output     = {},
        error      = "Inference error: Cannot reach oMLX",
        diagnostics = diagnostics,
    )
    return agent


class TestControllerHelp:

    def test_help_answers_without_any_model_call(self):
        runtime = MagicMock()
        agent = MagicMock()
        agent.name = "conversational_agent"
        ctrl = ControllerAgent(runtime=runtime, agents=[agent], memory_manager=None)
        with patch("localist.setup_help.get_builtin_docs_root", return_value=_DOCS_ROOT):
            result = ctrl.handle_task({"instruction": "/help where are the log files"})
        assert result["status"] == "complete"
        assert result["answer"].startswith("## Where Localist keeps")
        assert result["metadata"]["route"] == "setup_help"
        assert result["sources"][0]["type"] == "builtin"
        agent.run.assert_not_called()
        runtime.infer.assert_not_called()
        runtime.infer_stream.assert_not_called()
        runtime.embed.assert_not_called()

    def test_docs_answers_without_any_model_call(self):
        runtime = MagicMock()
        agent = MagicMock()
        agent.name = "conversational_agent"
        ctrl = ControllerAgent(runtime=runtime, agents=[agent], memory_manager=None)
        with patch("localist.setup_help.get_builtin_docs_root", return_value=_DOCS_ROOT):
            result = ctrl.handle_task({"instruction": "/docs localist-planner-routing"})
        assert result["status"] == "complete"
        assert result["answer"].startswith("## How the Localist Planner")
        assert result["metadata"]["route"] == "docs"
        assert result["sources"][0]["path"] == "builtin:wiki-seed/localist-planner-routing.md"
        agent.run.assert_not_called()
        runtime.infer.assert_not_called()
        runtime.infer_stream.assert_not_called()
        runtime.embed.assert_not_called()


class TestControllerNoModel:

    def test_unavailable_runtime_replies_from_the_setup_guide(self):
        agent = _failing_agent({"runtime_unavailable": dict(_UNREACHABLE)})
        ctrl = ControllerAgent(runtime=MagicMock(), agents=[agent], memory_manager=None)
        with patch("localist.setup_help.get_builtin_docs_root", return_value=_DOCS_ROOT):
            result = ctrl.handle_task(
                {"instruction": "Where do I put my web search API key in Localist?"}
            )
        assert result["status"] == "complete"
        assert "can't reach oMLX" in result["answer"]
        assert "All sub-agents failed" not in result["answer"]
        assert result["metadata"]["route"] == "setup_help_no_model"
        assert result["metadata"]["runtime_unavailable"] == _UNREACHABLE
        assert result["sources"][0]["path"] == "builtin:user-setup-guide/setup-api-keys.md"

    def test_other_failures_are_unchanged(self):
        agent = _failing_agent({})
        ctrl = ControllerAgent(runtime=MagicMock(), agents=[agent], memory_manager=None)
        result = ctrl.handle_task({"instruction": "hello there"})
        assert result["status"] == "failed"
        assert "All sub-agents failed" in result["error"]


class TestControllerOutOfMemory:
    """A memory refusal is explained in plain words, with no retry, no web
    search and no further model calls (§16.40)."""

    _INFO = {"out_of_memory": {"backend": "oMLX"}}

    def _run(self, agent):
        runtime = MagicMock()
        ctrl = ControllerAgent(runtime=runtime, agents=[agent], memory_manager=None)
        with patch("localist.setup_help.get_builtin_docs_root", return_value=_DOCS_ROOT), \
             patch("localist.controller_agent.MCPToolDispatcher") as dispatcher:
            result = ctrl.handle_task({"instruction": "Is there any smoke or fire in this image?"})
        return result, runtime, dispatcher

    def test_explained_without_retry_or_search(self):
        agent = _failing_agent(self._INFO)
        result, runtime, dispatcher = self._run(agent)
        assert result["status"] == "complete"
        assert result["answer"].startswith("**Your Mac is short of free memory")
        assert "`/help troubleshoot-slow-or-memory`" in result["answer"]
        assert result["metadata"]["route"] == "out_of_memory"
        assert result["sources"][0]["path"] == "builtin:user-setup-guide/troubleshoot-slow-or-memory.md"
        assert agent.run.call_count == 1
        dispatcher.assert_not_called()
        runtime.infer.assert_not_called()

    def test_refused_on_the_retry_after_a_bad_reply(self):
        """An empty first reply is still retried; a retry refused for memory
        gives the memory notice, not "could you rephrase"."""
        agent = _failing_agent(self._INFO)
        fail = agent.run.side_effect
        agent.run.side_effect = lambda st: fail(st) if agent.run.call_count > 1 else AgentResult(
            st.subtask_id, "conversational_agent", TaskStatus.COMPLETE,
            {"answer": "", "sources": [], "grounded": False},
        )
        result, _, _ = self._run(agent)
        assert agent.run.call_count == 2
        assert result["metadata"]["route"] == "out_of_memory"

    def test_diagnostics(self):
        assert _unavailable_diagnostics(RuntimeOutOfMemoryError(backend="oMLX")) == self._INFO
        assert _unavailable_diagnostics(RuntimeError("x")) == {}

    def test_without_the_guide_pages(self):
        reply = answer_out_of_memory({"backend": "oMLX"}, pages=[])
        assert "/help" not in reply.answer and reply.pages == []


class TestControllerLocalistDocs:

    def test_scoped_query_and_route_metadata(self):
        mm = MagicMock()
        mm.query_corpus.return_value = []
        mm.get_all_documents.return_value = []
        agent = MagicMock()
        agent.name = "conversational_agent"
        agent.can_handle.return_value = True
        agent.run.side_effect = lambda st: AgentResult(
            st.subtask_id, "conversational_agent", TaskStatus.COMPLETE,
            {"answer": "Settings → Advanced → API Keys.", "sources": [], "grounded": True},
        )
        ctrl = ControllerAgent(runtime=MagicMock(), agents=[agent], memory_manager=mm)
        result = ctrl.handle_task({"instruction": "Where do I put my web search API key in Localist?"})
        rag_calls = [c for c in mm.query_corpus.call_args_list
                     if c.kwargs.get("doc_type") == ("app_docs", "setup_guide")]
        assert rag_calls, mm.query_corpus.call_args_list
        assert result["metadata"]["route"] == "localist_docs"


# ---------------------------------------------------------------------------
# 5. query_corpus with several document types
# ---------------------------------------------------------------------------

class TestQueryCorpusTypes:

    def test_tuple_filters_to_those_types(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "m.db")
        text = "how to set up the search key in settings"
        mm.index_document(tmp_path / "wiki" / "a.md", "wiki", content=text, embed=False)
        mm.index_document("x", "setup_guide", content=text + " guide", embed=False,
                          key="builtin:user-setup-guide/s.md")
        mm.index_document("y", "app_docs", content=text + " docs", embed=False,
                          key="builtin:wiki-seed/d.md")
        types = {d.doc_type for d in mm.query_corpus(text, max_results=5,
                                                     doc_type=("app_docs", "setup_guide"))}
        assert types == {"app_docs", "setup_guide"}
        # Same filter on a cache hit.
        again = mm.query_corpus(text, max_results=5, doc_type=("app_docs", "setup_guide"))
        assert {d.doc_type for d in again} == {"app_docs", "setup_guide"}
        assert {d.doc_type for d in mm.query_corpus(text, max_results=5, doc_type="wiki")} == {"wiki"}
        assert len(mm.query_corpus(text, max_results=5)) == 3


# ---------------------------------------------------------------------------
# 6. Built-in source labels
# ---------------------------------------------------------------------------

class TestSourceLabels:

    def test_label_for_builtin_pages(self):
        assert builtin_source_label("builtin:user-setup-guide/setup-api-keys.md", "Where to put keys") \
            == "Localist setup guide: Where to put keys"
        assert builtin_source_label("builtin:wiki-seed/localist-tools.md", None) \
            == "Localist docs: localist-tools"
        assert builtin_source_label("/data/wiki/page.md", "Title") is None

    def test_prompt_uses_the_label(self):
        slot = PromptBuilder()._slot4_rag([
            RagSource(path="builtin:user-setup-guide/x.md", content="Body.", label="Localist setup guide: X"),
            RagSource(path="/data/wiki/page.md", content="Other."),
        ])
        assert "Source: Localist setup guide: X" in slot
        assert "builtin:" not in slot
        assert "Source: /data/wiki/page.md" in slot


class TestNoKeysInThePrompt:

    def test_builtin_rag_source_is_labelled_everywhere_in_the_prompt(self):
        """2026-12-09: answers quoted "builtin:user-setup-guide/…" keys, which
        reached the prompt through Slot 4 and the working-state
        active_artifacts line."""
        doc = MagicMock()
        doc.path = "builtin:user-setup-guide/setup-api-keys.md"
        doc.content = "---\ntype: SYSTEM\ntitle: Where to put API keys\n---\n\nSettings → Advanced → API Keys."
        doc.doc_type = "setup_guide"
        doc.relevance_score = 0.9
        doc.scored_by_embedding = False
        mm = MagicMock()
        mm.query_corpus.return_value = [doc]
        mm.get_all_documents.return_value = []
        received = []
        agent = MagicMock()
        agent.name = "conversational_agent"
        agent.can_handle.return_value = True

        def run(st):
            received.append(st)
            return AgentResult(st.subtask_id, "conversational_agent", TaskStatus.COMPLETE,
                               {"answer": "ok", "sources": [], "grounded": True})
        agent.run.side_effect = run
        ctrl = ControllerAgent(runtime=MagicMock(), agents=[agent], memory_manager=mm)
        ctrl.handle_task({"instruction": "Where do I put my web search API key in Localist?"})
        prompt = received[0].context["_prebuilt_prompt"]
        prompt = prompt if isinstance(prompt, str) else str(prompt)
        assert "Localist setup guide: Where to put API keys" in prompt
        assert "builtin:" not in prompt


def test_load_setup_pages_survives_invalid_front_matter(tmp_path):
    """A setup page with invalid YAML front matter still loads (title falls
    back to the file name), so /help and the no-model reply keep working."""
    folder = tmp_path / "user-setup-guide"
    folder.mkdir()
    (folder / "setup-broken.md").write_text(
        "---\ntitle: Broken\ndescription: Ports: 8001 and 8003\n---\nThe body.\n",
        encoding="utf-8",
    )
    pages = load_setup_pages(tmp_path)
    assert [p.name for p in pages] == ["setup-broken"]
    assert pages[0].title == "setup-broken"
    assert pages[0].body == "The body."
