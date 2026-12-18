"""
Phase 1 tests — MCPToolDispatcher (mcp_tool_dispatcher.py).
Phase 2 adds url_fetch coverage. Phase 3 adds web_search coverage. Phase 4
(2026-07-03) drops the legacy ToolDispatcher entirely — an unrecognized
tool name now produces an inline error ToolResult instead of delegating.

Covers:
  - file_op success path: MCP tool call succeeds, ToolResult.success=True
  - file_op error path (tool-level isError): ToolResult.success is explicitly
    set to False — this was the specific gap in the legacy ToolDispatcher's
    dataclass default that Phase 1 fixed.
  - file_op connection failure (MCP server unreachable): graceful
    ToolResult(success=False), never raises.
  - url_fetch: URL found (instruction regex or context override) success
    path, no-URL-found degraded path, tool-level error normalized via the
    same _normalize_mcp_error_text() proven correct for file_op, and
    connection-failure graceful degradation.
  - web_search: query resolution (explicit web_search_queries vs. derived
    from instruction), the 3-query cap, missing-API-key -> success=False
    (the ControllerAgent-level proof that this actually fires Step 3b's
    corpus fallback lives in test_tool_dispatcher_phase6.py), and
    connection-failure graceful degradation.
  - An unrecognized tool name returns an inline error ToolResult
    (success=False) without calling the MCP server at all.
  - research (2026-07-16): the bounded search/evaluate/reformulate/fetch
    loop (_run_research_loop and its helpers) — gate-passes-immediately,
    gate-fails-then-fetch-succeeds, iteration cap with the synthetic
    trailing tool_name="research" failure ToolResult, the reformulation
    repeat-guard, connectivity-failure short-circuit (no synthetic result),
    fail-closed behavior when the gate/reformulate infer() calls raise, the
    dispatch() "research" routing branch, and _derive_initial_query's query
    resolution order. dispatcher._runtime.infer is controlled per-test via
    side_effect, branching on the `system` kwarg
    (_RESEARCH_GATE_SYSTEM_PROMPT vs _RESEARCH_REFORMULATE_SYSTEM_PROMPT)
    since both calls share the same mock.

_call_mcp_tool is monkeypatched per-test rather than opening a real SSE
socket — the real network round-trip is covered by mcp_server's own
in-process tests (test_mcp_server.py) and by live verification.

_open_session (SSE connect + ClientSession.initialize(), the per-dispatch
session-reuse seam added in the MCP follow-up) is likewise mocked at the
`dispatcher` fixture level for every test below except TestSessionReuse,
which asserts directly on its call count/behavior — that class exercises
the real localist-mcp subprocess instead.
"""

from __future__ import annotations

import asyncio
import json
import os
from unittest.mock import MagicMock, patch

import pytest

from localist.mcp_tool_dispatcher import (
    MCPToolDispatcher,
    _CHART_RETRY_TEMPERATURE,
    _ENRICH_EXCERPT_CHARS,
    _ENRICH_MAX_ATTEMPTS,
    _MAX_RESEARCH_ITERATIONS,
    _RESEARCH_CLASSIFIER_TIMEOUT,
    _RESEARCH_GATE_SYSTEM_PROMPT,
    _RESEARCH_REFORMULATE_SYSTEM_PROMPT,
    _derive_github_query,
    _extract_github_owner_repo,
    _format_fetch_result_text,
)
from localist.prompt_builder import ToolResult

# Sentinel session object handed back by the mocked _open_session below.
# Never actually used to send protocol messages — _call_mcp_tool itself is
# mocked per-test, so this just needs to be a non-None value.
_FAKE_SESSION = object()


@pytest.fixture(autouse=True)
def _search_key_saved(monkeypatch):
    """§14.20: url_fetch/web_search fallbacks branch on whether the active
    SEARCH_PROVIDER has a key (_search_key_available, read from os.environ).
    Pin the "key saved" case so results don't depend on whether an earlier
    test's import loaded the real backend/.env. No-key tests delenv it."""
    monkeypatch.setenv("SEARCH_PROVIDER", "brave")
    monkeypatch.setenv("BRAVE_API_KEY", "test-placeholder")


@pytest.fixture()
def dispatcher(tmp_path) -> MCPToolDispatcher:
    rt = MagicMock(spec=["infer"])
    rt.infer.return_value = "• Fallback result."
    d = MCPToolDispatcher(runtime=rt, project_root=tmp_path)
    with patch.object(MCPToolDispatcher, "_open_session", return_value=_FAKE_SESSION):
        yield d


class TestFileOpSuccess:
    def test_read_success_maps_to_tool_result(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert name == "read_file"
            assert arguments == {"path": "notes.md"}
            return "file content here", False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["file_op"],
                instruction   = "read notes",
                context       = {"file_op_action": "read", "file_op_path": "notes.md"},
            )

        assert len(results) == 1
        r = results[0]
        assert r.tool_name == "file_op"
        assert r.result == "file content here"
        assert r.success is True

    def test_write_success_passes_content_argument(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert name == "write_file"
            assert arguments == {"path": "out.md", "content": "hello"}
            return "OK: wrote 5 characters to out.md", False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["file_op"],
                instruction   = "write file",
                context       = {
                    "file_op_action":  "write",
                    "file_op_path":    "out.md",
                    "file_op_content": "hello",
                },
            )

        assert results[0].success is True
        assert results[0].result.startswith("OK: wrote")


class TestFileOpErrorPaths:
    def test_tool_level_error_sets_success_false(self, dispatcher: MCPToolDispatcher):
        """MCP tool call completes but returns isError=True (e.g. file not found)."""
        async def fake_call(session, name, arguments):
            return "ERROR: file not found — /x/ghost.md", True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["file_op"],
                instruction   = "read ghost",
                context       = {"file_op_action": "read", "file_op_path": "ghost.md"},
            )

        assert results[0].success is False
        assert "ERROR" in results[0].result

    def test_connection_failure_returns_graceful_error(self, dispatcher: MCPToolDispatcher):
        """localist-mcp unreachable — must not raise; success explicitly False."""
        async def fake_call(session, name, arguments):
            raise ConnectionRefusedError("Connection refused")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["file_op"],
                instruction   = "read notes",
                context       = {"file_op_action": "read", "file_op_path": "notes.md"},
            )

        assert len(results) == 1
        assert results[0].tool_name == "file_op"
        assert results[0].success is False
        assert "unreachable" in results[0].result

    def test_missing_file_op_path_returns_error_without_calling_mcp(
        self, dispatcher: MCPToolDispatcher
    ):
        with patch.object(MCPToolDispatcher, "_call_mcp_tool") as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["file_op"],
                instruction   = "read something",
                context       = {"file_op_action": "read"},  # no file_op_path
            )

        mock_call.assert_not_called()
        assert results[0].success is False

    def test_unknown_action_returns_error_without_calling_mcp(
        self, dispatcher: MCPToolDispatcher
    ):
        with patch.object(MCPToolDispatcher, "_call_mcp_tool") as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["file_op"],
                instruction   = "do something weird",
                context       = {"file_op_action": "delete", "file_op_path": "notes.md"},
            )

        mock_call.assert_not_called()
        assert results[0].success is False


class TestReadImageRouting:
    """read_image (§22.16) shares ocr_extract's context-driven path, plus
    an optional describe model and Ollama URL."""

    def _dispatch(self, dispatcher, context, reply=("summary", False)):
        seen = {}

        async def fake_call(session, name, arguments):
            seen["name"], seen["arguments"] = name, arguments
            return reply

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(tools_to_call=["read_image"], instruction="", context=context)
        return results, seen

    def test_passes_describe_model_and_url(self, dispatcher: MCPToolDispatcher):
        results, seen = self._dispatch(dispatcher, {
            "ocr_file_path": "img.png", "ocr_mime_type": "image/png",
            "image_describe_model": "gemma4:12b-mlx", "ollama_url": "http://localhost:12345",
        })
        assert seen["name"] == "read_image"
        assert seen["arguments"] == {
            "path": "img.png", "mime_type": "image/png",
            "describe_model": "gemma4:12b-mlx", "ollama_url": "http://localhost:12345",
        }
        assert results[0].tool_name == "read_image"
        assert results[0].result == "summary"
        assert results[0].success is True

    def test_no_describe_model_sends_neither_argument(self, dispatcher: MCPToolDispatcher):
        _, seen = self._dispatch(dispatcher, {
            "ocr_file_path": "img.png", "ocr_mime_type": "image/png",
            "image_describe_model": "", "ollama_url": "http://localhost:12345",
        })
        assert seen["arguments"] == {"path": "img.png", "mime_type": "image/png"}

    def test_tool_error_keeps_the_tool_name(self, dispatcher: MCPToolDispatcher):
        results, _ = self._dispatch(
            dispatcher, {"ocr_file_path": "img.png", "ocr_mime_type": "image/png"},
            reply=("ERROR: nothing recognisable found in 'img.png'", True),
        )
        assert results[0].tool_name == "read_image"
        assert results[0].success is False
        assert "nothing recognisable" in results[0].result


class TestOcrExtractRouting:
    """ocr_extract is never planner-routed (see MCPToolDispatcher's class
    docstring) — always context-driven, no instruction-derivation to test."""

    def test_success_maps_to_tool_result(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert name == "ocr_extract"
            assert arguments == {"path": "img.png", "mime_type": "image/png"}
            return "Recognized OCR text", False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["ocr_extract"],
                instruction   = "",
                context       = {"ocr_file_path": "img.png", "ocr_mime_type": "image/png"},
            )

        assert len(results) == 1
        r = results[0]
        assert r.tool_name == "ocr_extract"
        assert r.result == "Recognized OCR text"
        assert r.success is True

    def test_tool_level_error_sets_success_false(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return "ERROR: no readable text detected in 'blank.png'", True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["ocr_extract"],
                instruction   = "",
                context       = {"ocr_file_path": "blank.png", "ocr_mime_type": "image/png"},
            )

        assert results[0].success is False
        assert "no readable text detected" in results[0].result

    def test_connection_failure_returns_graceful_error(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            raise ConnectionRefusedError("Connection refused")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["ocr_extract"],
                instruction   = "",
                context       = {"ocr_file_path": "img.png", "ocr_mime_type": "image/png"},
            )

        assert len(results) == 1
        assert results[0].tool_name == "ocr_extract"
        assert results[0].success is False
        assert "unreachable" in results[0].result

    def test_missing_context_returns_error_without_calling_mcp(
        self, dispatcher: MCPToolDispatcher
    ):
        with patch.object(MCPToolDispatcher, "_call_mcp_tool") as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["ocr_extract"],
                instruction   = "",
                context       = {},  # neither ocr_file_path nor ocr_mime_type
            )

        mock_call.assert_not_called()
        assert results[0].success is False
        assert "must both be provided" in results[0].result

    def test_missing_mime_type_only_returns_error_without_calling_mcp(
        self, dispatcher: MCPToolDispatcher
    ):
        with patch.object(MCPToolDispatcher, "_call_mcp_tool") as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["ocr_extract"],
                instruction   = "",
                context       = {"ocr_file_path": "img.png"},  # no ocr_mime_type
            )

        mock_call.assert_not_called()
        assert results[0].success is False

    def test_session_unreachable_returns_graceful_error(self, dispatcher: MCPToolDispatcher):
        """_open_session itself failing (session=None) is a distinct code
        path from _call_mcp_tool raising — both must degrade gracefully."""
        async def raising_open_session(self, stack):
            raise ConnectionError("localist-mcp down")

        with patch.object(MCPToolDispatcher, "_open_session", raising_open_session):
            results = dispatcher.dispatch(
                tools_to_call = ["ocr_extract"],
                instruction   = "",
                context       = {"ocr_file_path": "img.png", "ocr_mime_type": "image/png"},
            )

        assert results[0].success is False
        assert "unreachable" in results[0].result


class TestUrlFetch:
    def test_url_extracted_from_instruction_and_success(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert name == "fetch_url"
            assert arguments == {"url": "https://example.com/article"}
            return json.dumps({
                "url":               "https://example.com/article",
                "title":             "An Article",
                "author":            "",
                "date_published":    "",
                "cleaned_text":      "Body text here.",
                "word_count":        3,
                "fetch_duration_ms": 5.0,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["url_fetch"],
                instruction   = "summarize this link https://example.com/article please",
                context       = {},
            )

        assert len(results) == 1
        r = results[0]
        assert r.tool_name == "url_fetch"
        assert r.success is True
        assert "Title: An Article" in r.result
        assert "Source: https://example.com/article" in r.result
        assert "Words: 3" in r.result
        assert "Body text here." in r.result

    def test_bracket_wrapped_url_in_instruction_excludes_trailing_bracket(
        self, dispatcher: MCPToolDispatcher
    ):
        """
        2026-07-16 regression: _URL_RE is shared between _run_url_fetch's
        instruction-text extraction (this test) and _extract_first_url
        (the research loop's own regression tests, in TestResearchLoop) —
        a user pasting a bracket- or paren-wrapped URL into their own
        message would hit the same "]"/")" captured as part of the URL bug
        that broke the research loop against web_search's
        "[{url}]"-formatted result text.
        """
        async def fake_call(session, name, arguments):
            assert arguments == {"url": "https://www.t-mobile.com/cell-phones/brand/apple"}
            return json.dumps({
                "url":               "https://www.t-mobile.com/cell-phones/brand/apple",
                "title":             "Apple",
                "author":            "",
                "date_published":    "",
                "cleaned_text":      "Body text here.",
                "word_count":        3,
                "fetch_duration_ms": 5.0,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["url_fetch"],
                instruction   = "check out [https://www.t-mobile.com/cell-phones/brand/apple] for pricing",
                context       = {},
            )

        assert results[0].success is True

    def test_context_fetch_url_overrides_instruction_url(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert arguments == {"url": "https://override.example/page"}
            return json.dumps({
                "url": "https://override.example/page", "title": "T", "author": "",
                "date_published": "", "cleaned_text": "x", "word_count": 1,
                "fetch_duration_ms": 1.0,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["url_fetch"],
                instruction   = "fetch this https://instruction.example/ignored",
                context       = {"fetch_url": "https://override.example/page"},
            )

        assert results[0].success is True

    def test_no_url_found_returns_degraded_error_without_calling_mcp(
        self, dispatcher: MCPToolDispatcher
    ):
        with patch.object(MCPToolDispatcher, "_call_mcp_tool") as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["url_fetch"],
                instruction   = "fetch this url please",  # no actual URL
                context       = {},
            )

        mock_call.assert_not_called()
        assert results[0].tool_name == "url_fetch"
        assert results[0].success is False
        assert results[0].result == "ERROR: no URL found in instruction"

    def test_tool_level_error_normalized_via_shared_helper(self, dispatcher: MCPToolDispatcher):
        """
        Proves url_fetch reuses the same _normalize_mcp_error_text() fixed for
        file_op in the Phase 1 follow-up, rather than reintroducing the
        FastMCP-wrapping bug.
        """
        async def fake_call(session, name, arguments):
            return (
                "Error executing tool fetch_url: "
                "ERROR: connection_error — Could not connect to host. (refused)"
            ), True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["url_fetch"],
                instruction   = "fetch this https://unreachable.example",
                context       = {},
            )

        assert results[0].success is False
        assert results[0].result.startswith("ERROR: connection_error —")
        assert not results[0].result.startswith("Error executing tool")

    def test_connection_failure_returns_graceful_error(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            raise ConnectionRefusedError("Connection refused")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["url_fetch"],
                instruction   = "fetch this https://example.com",
                context       = {},
            )

        assert results[0].tool_name == "url_fetch"
        assert results[0].success is False
        assert "unreachable" in results[0].result


class TestUrlFetchOllamaFallback:
    """
    url_fetch -> Ollama Cloud web_fetch fallback tier (Track B,
    ollama-web-search-mcp-tool-scoping.md §5, 2026-07-31). Fallback-only —
    no primary mode, no config toggle (unlike web_search's
    WEB_SEARCH_PROVIDER) — fires whenever _execute_fetcher_url_fetch
    returns success=False for a reason other than localist-mcp itself
    being unreachable (that suppression rule is already covered by the
    pre-existing TestUrlFetch.test_connection_failure_returns_graceful_
    error, still green after this fallback was added — not duplicated
    here).

    There is no separate "successful but empty" fixture shape to
    construct, unlike web_search's result_count==0: confirmed while
    building this in Prompt 6 that mcp_server/url_fetch.py's _extract()
    already raises ValueError -> FetchUrlError("extraction_failed", ...)
    whenever readability produces empty content, which surfaces as an
    ordinary is_error=True tool-level failure — indistinguishable from a
    transport/HTTP failure by the time it reaches the dispatcher. Test 3
    below uses that exact real error text as its fixture.

    §14.20 (2026-11-14): Ollama is now the fallback only when no key is
    saved for the active SEARCH_PROVIDER, so every test here clears it;
    the key-saved path is TestUrlFetchSearchFallback. Transient fetcher
    errors (503 below) get one local retry before any fallback.
    """

    @pytest.fixture(autouse=True)
    def _no_search_key(self, monkeypatch):
        monkeypatch.delenv("BRAVE_API_KEY", raising=False)

    @staticmethod
    def _fetch_success(url: str, cleaned_text: str = "Real article body text.") -> tuple[str, bool]:
        return json.dumps({
            "url": url, "title": "Real Title", "author": "", "date_published": "",
            "cleaned_text": cleaned_text, "word_count": len(cleaned_text.split()),
            "fetch_duration_ms": 5.0,
        }), False

    # Article-length (≥ _MIN_FALLBACK_FETCH_WORDS): a thinner fallback body is
    # treated as a failure since 2026-10-21 (§14.17).
    _OLLAMA_BODY = "Ollama fallback body text. " + "More real article words here. " * 10

    @staticmethod
    def _ollama_fetch_success(url: str, content: str = _OLLAMA_BODY) -> tuple[str, bool]:
        return json.dumps({
            "url": url, "title": "Ollama Title", "author": "", "date_published": "",
            "cleaned_text": content, "word_count": len(content.split()),
            "fetch_duration_ms": 0.0,
        }), False

    # -- 1. fetcher success: completely unaffected ------------------------

    def test_fetcher_success_stays_plain_url_fetch(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return self._fetch_success(arguments["url"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["url_fetch"],
                instruction   = "summarize this link https://example.com/article please",
                context       = {},
            )

        assert [c.args[1] for c in mock_call.call_args_list] == ["fetch_url"]
        assert len(results) == 1
        assert results[0].tool_name == "url_fetch"
        assert results[0].success is True
        assert "Real article body text." in results[0].result

    # -- 2. forced fetcher failure (transport/HTTP-style) triggers fallback

    def test_fetcher_failure_triggers_ollama_fallback(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            if name == "fetch_url":
                return (
                    "Error executing tool fetch_url: "
                    "ERROR: http_server_error — Target returned HTTP 503. (Server Error)"
                ), True
            assert name == "ollama_web_fetch"
            return self._ollama_fetch_success(arguments["url"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["url_fetch"],
                instruction   = "fetch this https://flaky.example/page",
                context       = {},
            )

        # 503 is transient: one local retry before the Ollama fallback.
        assert [c.args[1] for c in mock_call.call_args_list] == [
            "fetch_url", "fetch_url", "ollama_web_fetch",
        ]
        assert len(results) == 1
        assert results[0].tool_name == "url_fetch:ollama_fallback"
        assert results[0].success is True
        assert "Ollama fallback body text." in results[0].result

    # -- 3. forced empty-extraction fixture (the real shape from Prompt 6) -

    def test_empty_extraction_triggers_ollama_fallback(self, dispatcher: MCPToolDispatcher):
        """
        The real "empty extraction" error text mcp_server/url_fetch.py's
        _extract() actually raises (FetchUrlError("extraction_failed",
        "Content extraction failed.", "extraction produced empty text
        after tag stripping")) once FastMCP wraps it — not an invented
        "empty" shape. Paywalls/login walls are readability's own
        motivating case for this (see _extract()'s docstring).
        """
        async def fake_call(session, name, arguments):
            if name == "fetch_url":
                return (
                    "Error executing tool fetch_url: "
                    "ERROR: extraction_failed — Content extraction failed. "
                    "(extraction produced empty text after tag stripping)"
                ), True
            assert name == "ollama_web_fetch"
            return self._ollama_fetch_success(arguments["url"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["url_fetch"],
                instruction   = "fetch this https://paywalled.example/article",
                context       = {},
            )

        assert [c.args[1] for c in mock_call.call_args_list] == ["fetch_url", "ollama_web_fetch"]
        assert len(results) == 1
        assert results[0].tool_name == "url_fetch:ollama_fallback"
        assert results[0].success is True
        assert "Ollama fallback body text." in results[0].result

    # -- 3b. both tiers fail: fetcher's error leads, fallback's is secondary

    def test_both_tiers_fail_reports_fetcher_error_first(self, dispatcher: MCPToolDispatcher):
        """
        The 2026-10-21 MSN case: the fetcher got an HTTP 200 shell and
        failed extraction, then Ollama's web_fetch failed with its own
        error. Previously only the fallback's error survived, so the model
        reported a "404" for a page that had loaded. The fetcher's
        diagnosis must lead.
        """
        async def fake_call(session, name, arguments):
            if name == "fetch_url":
                return (
                    "Error executing tool fetch_url: "
                    "ERROR: extraction_failed — Content extraction failed. "
                    "(extraction produced empty text after tag stripping)"
                ), True
            assert name == "ollama_web_fetch"
            return (
                "Error executing tool ollama_web_fetch: "
                "ERROR: ollama_web_fetch failed — Client error '404 Not Found'"
            ), True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["url_fetch"],
                instruction   = "fetch this https://shell.example/article",
                context       = {},
            )

        assert [c.args[1] for c in mock_call.call_args_list] == ["fetch_url", "ollama_web_fetch"]
        assert len(results) == 1
        result = results[0]
        assert result.tool_name == "url_fetch:ollama_fallback"
        assert result.success is False
        assert result.result.startswith("ERROR: extraction_failed — Content extraction failed.")
        assert (
            "(Ollama Cloud fallback also failed: "
            "ERROR: ollama_web_fetch failed — Client error '404 Not Found')"
        ) in result.result

    def test_thin_fallback_result_is_treated_as_failure(self, dispatcher: MCPToolDispatcher):
        """
        Live 2026-10-21: Ollama's web_fetch returned an MSN shell as a
        1-word "success" ("MSN"). That must not displace the fetcher's
        javascript_required diagnosis.
        """
        async def fake_call(session, name, arguments):
            if name == "fetch_url":
                return (
                    "Error executing tool fetch_url: "
                    "ERROR: javascript_required — This site loads its content with "
                    "JavaScript and can't be read by the fetcher."
                ), True
            return self._ollama_fetch_success(arguments["url"], content="MSN")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["url_fetch"],
                instruction   = "fetch this https://www.msn.com/en-us/news/ar-AA1",
                context       = {},
            )

        result = results[0]
        assert result.tool_name == "url_fetch:ollama_fallback"
        assert result.success is False
        assert result.result.startswith("ERROR: javascript_required —")
        assert (
            "(Ollama Cloud fallback also failed: "
            "ERROR: ollama_web_fetch returned only 1 word — not the page's content)"
        ) in result.result
        assert "Title: Ollama Title" not in result.result

    def test_unreachable_mcp_skips_fallback_and_composition(self, dispatcher: MCPToolDispatcher):
        """No fallback (and so no composed error) when localist-mcp itself is down."""
        results = asyncio.run(dispatcher._run_url_fetch(
            None, ConnectionError("refused"), "fetch https://example.com/a", {},
        ))
        assert results.tool_name == "url_fetch"
        assert results.result.startswith("ERROR: localist-mcp unreachable")
        assert "fallback also failed" not in results.result

    # -- 3c. MSN-resolved results carry a Via: line (§14.17) ---------------

    def test_via_line_rendered_only_when_present(self):
        base = {"url": "https://www.engadget.com/a", "title": "T", "word_count": 2,
                "cleaned_text": "Body text."}
        assert _format_fetch_result_text("u", base) == (
            "Title: T\nSource: https://www.engadget.com/a\nWords: 2\n\nBody text."
        )
        assert _format_fetch_result_text("u", {**base, "via": "msn.com (republished from Engadget)"}) == (
            "Title: T\nSource: https://www.engadget.com/a\n"
            "Via: msn.com (republished from Engadget)\nWords: 2\n\nBody text."
        )

    # -- 4. fallback-provenance marker present and correct -----------------

    def test_fallback_provenance_marker_present(self, dispatcher: MCPToolDispatcher):
        """
        Standalone check of the tool_name retag itself — overlaps
        mechanically with tests 2/3 above but is broken out on its own so
        a future refactor that accidentally drops the retag (while
        content/success still look fine) fails a test whose name says
        exactly what broke, rather than an assertion buried inside a
        content-focused test.
        """
        async def fake_call(session, name, arguments):
            assert name in ("fetch_url", "ollama_web_fetch")
            if name == "fetch_url":
                return "Error executing tool fetch_url: ERROR: timeout — Request timed out.", True
            return self._ollama_fetch_success(arguments["url"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["url_fetch"],
                instruction   = "fetch this https://slow.example/page",
                context       = {},
            )

        assert results[0].tool_name == "url_fetch:ollama_fallback"


class TestUrlFetchSearchFallback:
    """
    §14.20 (2026-11-14): with a key saved for the active SEARCH_PROVIDER
    (the module's autouse _search_key_saved fixture), a failed url_fetch
    never calls Ollama Cloud web_fetch. A direct url_fetch searches for the
    URL, then reads the first *different* page the search found with the
    local fetcher, else returns the snippets; the News Feed pin and the
    research loop just report the local failure (they already have search
    results of their own to fall back on). With no key, Ollama takes the
    fallback slot — see TestUrlFetchOllamaFallback.
    """

    _URL = "https://www.example.com/news/story-123"
    _BLOCKED = ("Error executing tool fetch_url: ERROR: http_client_error — "
                "Target returned HTTP 403.", True)

    @staticmethod
    def _search_hit(query: str, urls: list[str]) -> tuple[str, bool]:
        text = "\n\n".join(f"• Story copy {i} — site\n  Snippet {i}.\n  [{u}]" for i, u in enumerate(urls))
        return json.dumps({"query": query, "result_text": text, "result_count": len(urls)}), False

    def _dispatch(self, dispatcher, fake_call):
        calls: list[tuple[str, dict]] = []

        async def recording(session, name, arguments):
            calls.append((name, dict(arguments)))
            return await fake_call(session, name, arguments)

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=recording):
            results = dispatcher.dispatch(
                tools_to_call = ["url_fetch"],
                instruction   = f"summarize {self._URL}",
                context       = {},
            )
        return results, calls

    def test_search_fallback_reads_a_different_copy(self, dispatcher: MCPToolDispatcher):
        copy = "https://mirror.example.org/story-123"

        async def fake_call(session, name, arguments):
            if name == "web_search":
                return self._search_hit(arguments["query"], [copy])
            assert name == "fetch_url"
            if arguments["url"] == self._URL:
                return self._BLOCKED
            return _fetch_url_ok(arguments["url"], "Mirrored story body.")

        results, calls = self._dispatch(dispatcher, fake_call)

        assert [n for n, _ in calls] == ["fetch_url", "web_search", "fetch_url"]
        assert calls[1][1]["query"] == self._URL
        assert calls[2][1]["url"] == copy
        assert len(results) == 1
        r = results[0]
        assert r.tool_name == "url_fetch:search_fallback"
        assert r.success is True
        assert r.result.startswith(f"NOTE: The requested page ({self._URL}) could not be read")
        assert "http_client_error" in r.result
        assert "NOT that page" in r.result
        assert "Mirrored story body." in r.result

    def test_search_hit_for_the_same_page_is_skipped(self, dispatcher: MCPToolDispatcher):
        """Brave usually returns the requested page itself first, often
        spelled slightly differently (no www., trailing slash, utm_*) —
        refetching it would just fail again."""
        variants = [
            "https://example.com/news/story-123/",
            "http://www.example.com/news/story-123?utm_source=x",
        ]
        copy = "https://mirror.example.org/story-123"

        async def fake_call(session, name, arguments):
            if name == "web_search":
                return self._search_hit(arguments["query"], [*variants, copy])
            assert name == "fetch_url"
            if arguments["url"] != copy:
                return self._BLOCKED
            return _fetch_url_ok(arguments["url"])

        results, calls = self._dispatch(dispatcher, fake_call)

        assert [a.get("url") for n, a in calls if n == "fetch_url"] == [self._URL, copy]
        assert results[0].tool_name == "url_fetch:search_fallback"

    def test_copy_unreadable_returns_snippets(self, dispatcher: MCPToolDispatcher):
        copy = "https://mirror.example.org/story-123"

        async def fake_call(session, name, arguments):
            if name == "web_search":
                return self._search_hit(arguments["query"], [copy])
            assert name == "fetch_url"
            return self._BLOCKED

        results, calls = self._dispatch(dispatcher, fake_call)

        assert [n for n, _ in calls] == ["fetch_url", "web_search", "fetch_url"]
        r = results[0]
        assert r.tool_name == "url_fetch:search_fallback"
        assert r.success is True
        assert "NOT that page" in r.result
        assert "web search results about that page" in r.result
        assert "Snippet 0." in r.result

    def test_search_finds_nothing_reports_fetcher_error_first(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            if name == "web_search":
                return json.dumps({
                    "query": arguments["query"], "result_text": "No results found.", "result_count": 0,
                }), False
            assert name == "fetch_url"
            return self._BLOCKED

        results, calls = self._dispatch(dispatcher, fake_call)

        assert [n for n, _ in calls] == ["fetch_url", "web_search"]
        r = results[0]
        assert r.tool_name == "url_fetch"
        assert r.success is False
        assert r.result.startswith("ERROR: http_client_error")
        assert "Web search fallback also failed: No results found." in r.result

    def test_transient_error_retried_before_search(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            if name == "web_search":
                return self._search_hit(arguments["query"], ["https://mirror.example.org/s"])
            assert name == "fetch_url"
            if arguments["url"] == self._URL:
                return "Error executing tool fetch_url: ERROR: timeout — Request timed out.", True
            return _fetch_url_ok(arguments["url"])

        results, calls = self._dispatch(dispatcher, fake_call)

        assert [n for n, _ in calls] == ["fetch_url", "fetch_url", "web_search", "fetch_url"]
        assert results[0].tool_name == "url_fetch:search_fallback"

    def test_never_calls_ollama_even_with_ollama_key(self, dispatcher: MCPToolDispatcher, monkeypatch):
        monkeypatch.setenv("OLLAMA_API_KEY", "test-placeholder")

        async def fake_call(session, name, arguments):
            if name == "web_search":
                return json.dumps({"query": "", "result_text": "No results found.", "result_count": 0}), False
            assert name == "fetch_url"
            return self._BLOCKED

        _, calls = self._dispatch(dispatcher, fake_call)

        names = [n for n, _ in calls]
        assert "ollama_web_fetch" not in names
        assert "ollama_web_search" not in names

    def test_langsearch_key_counts_for_langsearch_provider(self, dispatcher: MCPToolDispatcher, monkeypatch):
        monkeypatch.setenv("SEARCH_PROVIDER", "langsearch")
        monkeypatch.delenv("BRAVE_API_KEY", raising=False)
        monkeypatch.setenv("LANGSEARCH_API_KEY", "test-placeholder")

        async def fake_call(session, name, arguments):
            if name == "web_search":
                return self._search_hit(arguments["query"], ["https://mirror.example.org/s"])
            assert name == "fetch_url"
            return self._BLOCKED if arguments["url"] == self._URL else _fetch_url_ok(arguments["url"])

        results, _ = self._dispatch(dispatcher, fake_call)
        assert results[0].tool_name == "url_fetch:search_fallback"

    @pytest.mark.parametrize("env", [
        {"SEARCH_PROVIDER": "langsearch", "BRAVE_API_KEY": "test-placeholder"},  # wrong provider's key
        {"SEARCH_PROVIDER": "brave", "BRAVE_API_KEY": "   "},                    # blank
        {"SEARCH_PROVIDER": "bing", "BRAVE_API_KEY": "test-placeholder"},        # unknown provider
    ])
    def test_no_usable_key_uses_ollama(self, dispatcher: MCPToolDispatcher, monkeypatch, env):
        monkeypatch.delenv("LANGSEARCH_API_KEY", raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)

        async def fake_call(session, name, arguments):
            if name == "fetch_url":
                return self._BLOCKED
            assert name == "ollama_web_fetch"
            return _fetch_url_ok(arguments["url"], "word " * 100)

        results, calls = self._dispatch(dispatcher, fake_call)

        assert [n for n, _ in calls] == ["fetch_url", "ollama_web_fetch"]
        assert results[0].tool_name == "url_fetch:ollama_fallback"

    def test_key_saved_mid_session_applies_to_next_request(self, dispatcher: MCPToolDispatcher, monkeypatch):
        """Settings' PUT /settings/api-keys updates os.environ in place; the
        check is read per call, so no restart is needed."""
        monkeypatch.delenv("BRAVE_API_KEY", raising=False)

        async def fake_call(session, name, arguments):
            if name == "fetch_url":
                return self._BLOCKED
            if name == "web_search":
                return self._search_hit(arguments["query"], [])
            return _fetch_url_ok(arguments["url"], "word " * 100)

        _, before = self._dispatch(dispatcher, fake_call)
        monkeypatch.setenv("BRAVE_API_KEY", "test-placeholder")
        _, after = self._dispatch(dispatcher, fake_call)

        assert [n for n, _ in before] == ["fetch_url", "ollama_web_fetch"]
        assert [n for n, _ in after] == ["fetch_url", "web_search"]

    def test_search_fallback_false_reports_local_failure(self, dispatcher: MCPToolDispatcher):
        """The research loop's candidate fetch (search_fallback=False): with
        a key saved, a failed fetch neither searches nor calls Ollama."""
        names: list[str] = []

        async def fake_call(session, name, arguments):
            names.append(name)
            return self._BLOCKED

        async def run():
            return await dispatcher._run_url_fetch(
                _FAKE_SESSION, None, "", {"fetch_url": self._URL}, search_fallback=False,
            )

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            result = asyncio.run(run())

        assert names == ["fetch_url"]
        assert result.tool_name == "url_fetch"
        assert result.success is False
        assert result.result.startswith("ERROR: http_client_error")


class TestWebSearch:
    def test_explicit_queries_used_over_derived(self, dispatcher: MCPToolDispatcher):
        seen_queries: list[str] = []

        async def fake_call(session, name, arguments):
            assert name == "web_search"
            seen_queries.append(arguments["query"])
            return json.dumps({
                "query": arguments["query"], "result_text": f"result for {arguments['query']}",
                "result_count": 1,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"],
                instruction   = "this text should be ignored",
                context       = {"web_search_queries": ["query one", "query two"]},
            )

        assert seen_queries == ["query one", "query two"]
        assert len(results) == 2
        assert all(r.tool_name == "web_search" and r.success is True for r in results)
        assert results[0].result == "result for query one"

    def test_query_derived_from_instruction_strips_filler(self, dispatcher: MCPToolDispatcher):
        seen_queries: list[str] = []

        async def fake_call(session, name, arguments):
            seen_queries.append(arguments["query"])
            return json.dumps({"query": arguments["query"], "result_text": "x", "result_count": 1}), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            dispatcher.dispatch(
                tools_to_call = ["web_search"],
                instruction   = "what is the latest oMLX release",
                context       = {},
            )

        assert seen_queries == ["latest oMLX release"]

    def test_max_queries_capped_at_three(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return json.dumps({"query": arguments["query"], "result_text": "x", "result_count": 1}), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"],
                instruction   = "ignored",
                context       = {"web_search_queries": ["q1", "q2", "q3", "q4", "q5"]},
            )

        assert mock_call.call_count == 3
        assert len(results) == 3

    def test_missing_api_key_produces_success_false(self, dispatcher: MCPToolDispatcher):
        """
        The locked Phase 3 decision: no runtime.infer() fallback exists on
        this path anymore. A missing LANGSEARCH_API_KEY is just another
        MCP tool-level error, normalized the same way file_op/url_fetch
        errors are — this is what lets controller_agent.py's Step 3b corpus
        fallback fire. (End-to-end proof that it actually does fire lives
        in test_tool_dispatcher_phase6.py's
        test_web_search_missing_key_triggers_corpus_fallback.)
        """
        async def fake_call(session, name, arguments):
            return (
                "Error executing tool web_search: "
                "ERROR: LANGSEARCH_API_KEY not configured"
            ), True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"],
                instruction   = "what is the latest oMLX release",
                context       = {},
            )

        assert len(results) == 1
        assert results[0].success is False
        assert results[0].result == "ERROR: LANGSEARCH_API_KEY not configured"

    def test_connection_failure_returns_graceful_error(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            raise ConnectionRefusedError("Connection refused")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"],
                instruction   = "what is the latest oMLX release",
                context       = {},
            )

        assert len(results) == 1
        assert results[0].tool_name == "web_search"
        assert results[0].success is False
        assert "unreachable" in results[0].result


class TestWebSearchProviderBranching:
    """
    WEB_SEARCH_PROVIDER (ollama-web-search-mcp-tool-scoping.md, 2026-07-31)
    — the Brave-vs-Ollama-Cloud provider branch for the web_search tool.

    The branch lives in _execute_web_search_query(), NOT in
    _run_web_search() (confirmed against the actual code, not assumed —
    _run_web_search is only the multi-query loop; _execute_web_search_query
    is the single per-query call point it invokes once per query). That
    same call point is also reused by _run_news_search's tier-2 Brave
    fallback and by _run_research_loop, which is what makes the
    cross-call-site tests at the bottom of this class meaningful — this
    branch is not duplicated per call site.

    WEB_SEARCH_PROVIDER is read fresh via os.environ.get() on every call
    (no module-level caching), so each test drives it via
    monkeypatch.setenv/delenv rather than reaching for a fixture-level
    default.

    Every "must NOT be called" assertion below reads mock_call.call_args_list
    directly (the tool names actually invoked, in order) rather than just
    inspecting the returned ToolResult content — a test that only checks
    final output could pass for the wrong reason if Brave's and Ollama's
    mocked responses happened to look alike.
    """

    @staticmethod
    def _brave_success(query: str, text: str = "• Brave result\n  a real result\n") -> tuple[str, bool]:
        return json.dumps({"query": query, "result_text": text, "result_count": 1}), False

    @staticmethod
    def _brave_empty(query: str) -> tuple[str, bool]:
        return json.dumps({"query": query, "result_text": "No results found.", "result_count": 0}), False

    @staticmethod
    def _ollama_success(query: str, text: str = "• Ollama result\n  fallback content\n") -> tuple[str, bool]:
        return json.dumps({"query": query, "result_text": text, "result_count": 1}), False

    # -- 1. Default brave, success: completely unaffected ---------------

    def test_unset_provider_brave_success_stays_plain_web_search(
        self, dispatcher: MCPToolDispatcher, monkeypatch,
    ):
        """WEB_SEARCH_PROVIDER unset entirely — must behave exactly as it
        did before this feature existed."""
        monkeypatch.delenv("WEB_SEARCH_PROVIDER", raising=False)

        async def fake_call(session, name, arguments):
            return self._brave_success(arguments["query"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"],
                instruction   = "what is the latest oMLX release",
                context       = {},
            )

        assert [c.args[1] for c in mock_call.call_args_list] == ["web_search"]
        assert len(results) == 1
        assert results[0].tool_name == "web_search"
        assert results[0].success is True
        assert results[0].result == "• Brave result\n  a real result\n"

    def test_explicit_brave_provider_success_stays_plain_web_search(
        self, dispatcher: MCPToolDispatcher, monkeypatch,
    ):
        """Same as above but with WEB_SEARCH_PROVIDER explicitly set to
        "brave" rather than left unset — both must behave identically."""
        monkeypatch.setenv("WEB_SEARCH_PROVIDER", "brave")

        async def fake_call(session, name, arguments):
            return self._brave_success(arguments["query"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"],
                instruction   = "what is the latest oMLX release",
                context       = {},
            )

        assert [c.args[1] for c in mock_call.call_args_list] == ["web_search"]
        assert len(results) == 1
        assert results[0].tool_name == "web_search"
        assert results[0].success is True

    # -- 2. Default brave, empty result: Ollama fallback fires -----------

    def test_brave_empty_result_triggers_ollama_fallback(
        self, dispatcher: MCPToolDispatcher, monkeypatch,
    ):
        monkeypatch.delenv("WEB_SEARCH_PROVIDER", raising=False)

        async def fake_call(session, name, arguments):
            if name == "web_search":
                return self._brave_empty(arguments["query"])
            assert name == "ollama_web_search"
            return self._ollama_success(arguments["query"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"],
                instruction   = "what is the latest oMLX release",
                context       = {},
            )

        assert [c.args[1] for c in mock_call.call_args_list] == ["web_search", "ollama_web_search"]
        assert len(results) == 1
        assert results[0].tool_name == "web_search:ollama_fallback"
        assert results[0].success is True
        assert results[0].result == "• Ollama result\n  fallback content\n"

    # -- 3. Default brave, Brave-side failure (localist-mcp reachable):
    #    Ollama fallback fires — must NOT be conflated with case 4 below --

    def test_brave_side_failure_with_localist_mcp_reachable_triggers_ollama_fallback(
        self, dispatcher: MCPToolDispatcher, monkeypatch,
    ):
        """
        A genuine Brave-side failure — localist-mcp itself is reached and
        answers, but the web_search tool's own Brave HTTP call blew up
        (5xx/timeout/malformed body), surfaced via
        mcp_server/web_search.py's ValueError(f"ERROR: web_search failed —
        {exc}") -> FastMCP is_error=True. _call_mcp_tool does NOT raise
        here (contrast with case 4, where it does) — this must still
        trigger the Ollama fallback.
        """
        monkeypatch.delenv("WEB_SEARCH_PROVIDER", raising=False)

        async def fake_call(session, name, arguments):
            if name == "web_search":
                return (
                    "Error executing tool web_search: "
                    "ERROR: web_search failed — 503 Service Unavailable"
                ), True
            assert name == "ollama_web_search"
            return self._ollama_success(arguments["query"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"],
                instruction   = "what is the latest oMLX release",
                context       = {},
            )

        assert [c.args[1] for c in mock_call.call_args_list] == ["web_search", "ollama_web_search"]
        assert len(results) == 1
        assert results[0].tool_name == "web_search:ollama_fallback"
        assert results[0].success is True

    # -- 4. localist-mcp itself unreachable: fallback is SKIPPED ---------

    def test_localist_mcp_unreachable_skips_ollama_fallback(
        self, dispatcher: MCPToolDispatcher, monkeypatch,
    ):
        """
        The suppression rule: when _call_mcp_tool itself raises — the
        actual signal this codebase uses for "localist-mcp the process is
        unreachable," distinct from case 3's "reached it, the tool itself
        reported failure" — _execute_web_search_query must NOT attempt the
        Ollama fallback (retrying through the same dead session/process
        would just double the failure) and must surface the original
        unreachable failure directly, tool_name unretagged.
        """
        monkeypatch.delenv("WEB_SEARCH_PROVIDER", raising=False)

        async def fake_call(session, name, arguments):
            raise ConnectionRefusedError("Connection refused")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"],
                instruction   = "what is the latest oMLX release",
                context       = {},
            )

        assert [c.args[1] for c in mock_call.call_args_list] == ["web_search"]
        assert len(results) == 1
        assert results[0].tool_name == "web_search"
        assert results[0].success is False
        assert "unreachable" in results[0].result

    # -- 5. WEB_SEARCH_PROVIDER=ollama: Brave never invoked --------------

    def test_ollama_provider_never_calls_brave(
        self, dispatcher: MCPToolDispatcher, monkeypatch,
    ):
        monkeypatch.setenv("WEB_SEARCH_PROVIDER", "ollama")

        async def fake_call(session, name, arguments):
            assert name == "ollama_web_search"
            return self._ollama_success(arguments["query"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"],
                instruction   = "what is the latest oMLX release",
                context       = {},
            )

        assert [c.args[1] for c in mock_call.call_args_list] == ["ollama_web_search"]
        assert len(results) == 1
        assert results[0].tool_name == "web_search:ollama_primary"
        assert results[0].success is True

    # -- 6. WEB_SEARCH_PROVIDER=ollama with BRAVE_API_KEY entirely absent -

    def test_ollama_provider_works_with_brave_api_key_entirely_absent(
        self, dispatcher: MCPToolDispatcher, monkeypatch,
    ):
        """
        Concrete proof of the scoping doc's §1 "no Brave account needed"
        claim: BRAVE_API_KEY is deleted from the environment entirely (not
        just set to ""), and WEB_SEARCH_PROVIDER=ollama still works
        without ever attempting to call Brave.
        """
        monkeypatch.setenv("WEB_SEARCH_PROVIDER", "ollama")
        monkeypatch.delenv("BRAVE_API_KEY", raising=False)
        assert "BRAVE_API_KEY" not in os.environ

        async def fake_call(session, name, arguments):
            assert name == "ollama_web_search"
            return self._ollama_success(arguments["query"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"],
                instruction   = "what is the latest oMLX release",
                context       = {},
            )

        assert [c.args[1] for c in mock_call.call_args_list] == ["ollama_web_search"]
        assert len(results) == 1
        assert results[0].tool_name == "web_search:ollama_primary"
        assert results[0].success is True

    # -- 8. Cross-call-site: the branch also applies inside
    #    _run_news_search's tier-2 fallback and _run_research_loop --------

    def test_provider_branch_applies_inside_news_search_tier2_fallback(
        self, dispatcher: MCPToolDispatcher, monkeypatch,
    ):
        """
        _execute_web_search_query is the single per-query call point
        _run_news_search's tier-2 fallback also calls (see
        TestNewsSearch.test_tier1_miss_falls_back_to_brave_web_search) —
        confirm WEB_SEARCH_PROVIDER=ollama applies there too: tier 2 must
        go through ollama_web_search, Brave ("web_search") never invoked
        at all. _run_news_search's own retag
        (tool_name="news_search:brave_fallback") masks the inner
        "web_search:ollama_primary" tag in the final result, so the actual
        proof has to be the MCP tool names invoked, not the final label.
        """
        monkeypatch.setenv("WEB_SEARCH_PROVIDER", "ollama")

        async def fake_call(session, name, arguments):
            if name == "news_search":
                return json.dumps({
                    "query": arguments["query"], "result_text": "", "result_count": 0,
                    "is_miss": True,
                }), False
            assert name == "ollama_web_search"
            return self._ollama_success(arguments["query"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["news_search"],
                instruction   = "what's the latest news on APC?",
                context       = {},
            )

        called_tools = [c.args[1] for c in mock_call.call_args_list]
        assert called_tools == ["news_search", "ollama_web_search"]
        assert "web_search" not in called_tools
        assert len(results) == 2
        assert results[0].tool_name == "news_search" and results[0].success is False
        assert results[1].tool_name == "news_search:brave_fallback"
        assert results[1].success is True

    def test_provider_branch_applies_inside_research_loop(
        self, dispatcher: MCPToolDispatcher, monkeypatch,
    ):
        """
        Same cross-call-site guarantee for _run_research_loop (contrast
        with TestResearchLoop.test_gate_passes_immediately_stops_after_
        one_iteration, which asserts name == "web_search" under the
        default provider) — with WEB_SEARCH_PROVIDER=ollama, the loop's
        search call must go through ollama_web_search instead, Brave
        never invoked.
        """
        monkeypatch.setenv("WEB_SEARCH_PROVIDER", "ollama")

        async def fake_call(session, name, arguments):
            assert name == "ollama_web_search"
            return json.dumps({
                "query": arguments["query"],
                "result_text": "The Basic plan costs $10/month.",
                "result_count": 1,
            }), False

        dispatcher._runtime.infer.side_effect = lambda **kw: "yes"

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["research"],
                instruction   = "what does the Basic plan cost",
                context       = {},
            )

        assert [c.args[1] for c in mock_call.call_args_list] == ["ollama_web_search"]
        assert len(results) == 1
        assert results[0].tool_name == "web_search:ollama_primary"
        assert results[0].success is True


class TestNewsSearch:
    """
    news_search (news-query-routing plan, 2026-07-22): NewsAPI (tier 1)
    first, falling through to the existing Brave-backed web_search tool
    (tier 2, via _execute_web_search_query) on a miss — empty/errored
    NewsAPI result, or localist-mcp itself unreachable. Both tiers'
    ToolResults are returned when a fallback fires (not just the winner),
    the fallback one retagged tool_name="news_search:brave_fallback" for
    provenance. The end-to-end proof that a double-miss still triggers
    controller_agent.py's Step 3b corpus fallback lives in
    test_tool_dispatcher_phase6.py.
    """

    def test_tier1_success_returns_single_result(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert name == "news_search"
            return json.dumps({
                "query": arguments["query"],
                "result_text": "• APC Headline\n  body\n  [Source] 2026-07-22\n  https://x",
                "result_count": 1,
                "is_miss": False,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["news_search"],
                instruction   = "what's the latest news on APC?",
                context       = {},
            )

        assert len(results) == 1
        assert results[0].tool_name == "news_search"
        assert results[0].success is True

    def test_tier1_miss_falls_back_to_brave_web_search(self, dispatcher: MCPToolDispatcher):
        seen_calls: list[tuple[str, str]] = []

        async def fake_call(session, name, arguments):
            seen_calls.append((name, arguments["query"]))
            if name == "news_search":
                return json.dumps({
                    "query": arguments["query"], "result_text": "", "result_count": 0,
                    "is_miss": True,
                }), False
            assert name == "web_search"
            return json.dumps({
                "query": arguments["query"], "result_text": "• Brave result", "result_count": 1,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["news_search"],
                instruction   = "what's the latest news on APC?",
                context       = {},
            )

        assert len(results) == 2
        assert results[0].tool_name == "news_search"
        assert results[0].success is False
        assert results[1].tool_name == "news_search:brave_fallback"
        assert results[1].success is True
        assert results[1].result == "• Brave result"
        # Same derived query reused for both tiers, not a generic re-derivation.
        assert seen_calls[0][1] == seen_calls[1][1]

    def test_tier1_and_tier2_both_fail(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            if name == "news_search":
                return json.dumps({
                    "query": arguments["query"], "result_text": "", "result_count": 0,
                    "is_miss": True,
                }), False
            return (
                "Error executing tool web_search: ERROR: BRAVE_API_KEY not configured"
            ), True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["news_search"],
                instruction   = "what's the latest news on APC?",
                context       = {},
            )

        assert len(results) == 2
        assert all(not r.success for r in results)
        assert results[1].tool_name == "news_search:brave_fallback"

    def test_missing_newsapi_key_triggers_fallback(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            if name == "news_search":
                return (
                    "Error executing tool news_search: "
                    "ERROR: NEWSAPI_API_KEY not configured"
                ), True
            return json.dumps({
                "query": arguments["query"], "result_text": "• Brave result", "result_count": 1,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["news_search"],
                instruction   = "what's the latest news on APC?",
                context       = {},
            )

        assert len(results) == 2
        assert results[0].result == "ERROR: NEWSAPI_API_KEY not configured"
        assert results[1].success is True

    def test_connection_failure_returns_graceful_error(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            raise ConnectionRefusedError("Connection refused")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["news_search"],
                instruction   = "what's the latest news on APC?",
                context       = {},
            )

        # Both tiers hit the same unreachable-localist-mcp path.
        assert len(results) == 2
        assert all(not r.success for r in results)
        assert "unreachable" in results[0].result
        assert "unreachable" in results[1].result


class TestGithubSearch:
    """
    github_search: single query, no fallback tier (see
    _run_github_search's docstring) — a miss or tool-level error both just
    produce one success=False ToolResult, unlike news_search's two-tier
    fallback chain.
    """

    def test_success_returns_single_result(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert name == "github_search"
            assert arguments["kind"] == "repositories"
            return json.dumps({
                "query": arguments["query"], "result_text": "• tiangolo/fastapi — GitHub\n  ...",
                "result_count": 1, "is_miss": False,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "look up the FastAPI github repo",
                context       = {},
            )

        assert len(results) == 1
        assert results[0].tool_name == "github_search"
        assert results[0].success is True

    def test_context_kind_overrides_default(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert arguments["kind"] == "code"
            return json.dumps({
                "query": arguments["query"], "result_text": "x", "result_count": 1, "is_miss": False,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "search github",
                context       = {"github_search_kind": "code"},
            )
        assert results[0].success is True

    def test_miss_returns_success_false(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return json.dumps({
                "query": arguments["query"], "result_text": "", "result_count": 0, "is_miss": True,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "look up some obscure github repo",
                context       = {},
            )
        assert len(results) == 1
        assert results[0].success is False
        # Phase C: a miss names the query and starts with "ERROR:" so
        # controller_agent routes it to [TOOL FAILED] instead of dropping it.
        assert results[0].result.startswith("ERROR: github_search found no repositories for 'obscure'")
        assert "owner/repo" in results[0].result

    def test_tool_level_error_normalized_via_shared_helper(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return "Error executing tool github_search: ERROR: github_search failed — boom", True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "search github for something",
                context       = {},
            )
        assert results[0].success is False
        assert results[0].result == "ERROR: github_search failed — boom"

    def test_connection_failure_returns_graceful_error(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            raise ConnectionRefusedError("Connection refused")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "search github for something",
                context       = {},
            )
        assert len(results) == 1
        assert results[0].success is False
        assert "unreachable" in results[0].result


class TestHackerNewsSearch:
    """
    hacker_news_search: single query, no fallback tier (see
    _run_hacker_news_search's docstring) — same shape as github_search's
    own single-call, no-fallback contract.
    """

    def test_success_returns_single_result(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert name == "hacker_news_search"
            assert "query" in arguments
            return json.dumps({
                "query": arguments["query"], "result_text": "• A Rust story — Hacker News\n  ...",
                "result_count": 1, "is_miss": False,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["hacker_news_search"],
                instruction   = "what's the latest on hacker news about rust",
                context       = {},
            )

        assert len(results) == 1
        assert results[0].tool_name == "hacker_news_search"
        assert results[0].success is True

    def test_miss_returns_success_false(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return json.dumps({
                "query": arguments["query"], "result_text": "", "result_count": 0, "is_miss": True,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["hacker_news_search"],
                instruction   = "hacker news discussion of some obscure topic",
                context       = {},
            )
        assert len(results) == 1
        assert results[0].success is False

    def test_tool_level_error_normalized_via_shared_helper(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return "Error executing tool hacker_news_search: ERROR: hacker_news_search failed — boom", True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["hacker_news_search"],
                instruction   = "search hacker news for something",
                context       = {},
            )
        assert results[0].success is False
        assert results[0].result == "ERROR: hacker_news_search failed — boom"

    def test_connection_failure_returns_graceful_error(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            raise ConnectionRefusedError("Connection refused")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["hacker_news_search"],
                instruction   = "search hacker news for something",
                context       = {},
            )
        assert len(results) == 1
        assert results[0].success is False
        assert "unreachable" in results[0].result

    def test_hn_story_url_context_pins_the_tool_call(self, dispatcher: MCPToolDispatcher):
        """
        Live Feed panel's "Ask about this" button on a Hacker News story
        supplies context["hn_story_url"] — same caller-supplied-pin
        convention as news_search's context["news_article_url"].
        """
        async def fake_call(session, name, arguments):
            assert arguments["url"] == "https://example.com/story"
            return json.dumps({
                "query": arguments["query"], "result_text": "• Story — Hacker News\n  ...",
                "result_count": 1, "is_miss": False,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["hacker_news_search"],
                instruction   = 'Tell me more about this Hacker News story: "Story"',
                context       = {"hn_story_url": "https://example.com/story"},
            )
        assert results[0].success is True
        assert "url='https://example.com/story'" in results[0].parameters

    def test_live_feed_title_is_the_search_text(self, dispatcher: MCPToolDispatcher):
        """2026-12-03: the panel sends the title as web_search_queries[0];
        the whole "Tell me more…" sentence matched no story on Algolia."""
        seen: dict = {}

        async def fake_call(session, name, arguments):
            seen.update(arguments)
            return json.dumps({
                "query": arguments["query"], "result_text": "x", "result_count": 1, "is_miss": False,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            dispatcher.dispatch(
                tools_to_call = ["hacker_news_search"],
                instruction   = 'Tell me more about this Hacker News story: "Introducing MiniMax M4"',
                context       = {
                    "web_search_queries": ["Introducing MiniMax M4"],
                    "hn_story_url": "https://example.com/m4",
                },
            )
        assert seen == {"query": "Introducing MiniMax M4", "url": "https://example.com/m4"}

    @pytest.mark.parametrize("raw, expected", [
        ("50747624", "50747624"),
        (50747624, "50747624"),
        ("not-an-id", None),
        ("", None),
    ])
    def test_hn_story_id_is_passed_through_when_numeric(
        self, dispatcher: MCPToolDispatcher, raw, expected
    ):
        seen: dict = {}

        async def fake_call(session, name, arguments):
            seen.update(arguments)
            return json.dumps({
                "query": arguments["query"], "result_text": "x", "result_count": 1, "is_miss": False,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["hacker_news_search"],
                instruction   = 'Tell me more about this Hacker News story: "Story"',
                context       = {"web_search_queries": ["Story"], "hn_story_id": raw},
            )
        assert seen.get("story_id") == expected
        assert ("story_id=" in results[0].parameters) == (expected is not None)

    def test_miss_carries_a_plain_reason_for_the_model(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return json.dumps({
                "query": arguments["query"], "result_text": "", "result_count": 0, "is_miss": True,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["hacker_news_search"],
                instruction   = "hacker news discussion of some obscure topic",
                context       = {},
            )
        assert results[0].success is False
        assert results[0].result.startswith("ERROR: no Hacker News story matched")
        assert "do not say you will search" in results[0].result

    @pytest.mark.parametrize("instruction, expected", [
        ('Tell me more about this Hacker News story: "Introducing MiniMax M4"', "Introducing MiniMax M4"),
        ("Tell me more about this Hacker News story: “How Far Behind Are Open-Weight Models?”",
         "How Far Behind Are Open-Weight Models"),
        ("What is Hacker News saying about MiniMax M4", "MiniMax M4"),
        ("what are people on HN saying about rust?", "rust"),
        ("search hacker news for open-weight models", "open-weight models"),
        ("what's the latest on hacker news about rust", "rust"),
        ("hacker news stories about local LLMs", "local LLMs"),
        ("any hacker news threads on SQLite", "SQLite"),
        ("find posts about Zig on hackernews", "Zig"),
        # 2026-12-18: searched as "me the Skillworld", which matched junk.
        ("Find me the Skillworld Hacker News article.", "Skillworld"),
        ("Can you find me the Skillworld post on HN?", "Skillworld"),
        ("what's on hacker news", ""),
        ("what's on hacker news today?", ""),
        ("what's new on HN right now", ""),
        ("anything about rust today on hacker news", "rust"),
        ("MiniMax M4 on HN", "MiniMax M4"),
    ])
    def test_derive_hacker_news_query_strips_framing(
        self, dispatcher: MCPToolDispatcher, instruction: str, expected: str
    ):
        assert dispatcher._derive_hacker_news_query(instruction, {}) == expected

    def test_derive_hacker_news_query_keeps_words_containing_hn(
        self, dispatcher: MCPToolDispatcher
    ):
        """Whole-word only: "John" and "HNSW" are left alone."""
        assert dispatcher._derive_hacker_news_query(
            "hacker news on John Carmack and HNSW indexes", {}
        ) == "John Carmack and HNSW indexes"

    def test_no_hn_story_url_omits_url_argument(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert "url" not in arguments
            return json.dumps({
                "query": arguments["query"], "result_text": "• Something new — Hacker News", "result_count": 1, "is_miss": False,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["hacker_news_search"],
                instruction   = "search hacker news for something",
                context       = {},
            )
        assert results[0].success is True


def _hn_hits(*titles_urls: tuple[str, str]) -> str:
    return json.dumps({
        "query": "q", "result_count": len(titles_urls), "is_miss": False,
        "result_text": "\n\n".join(
            f"• {t} — Hacker News\n  \n  [{u}]\n  1 points · 0 comments" for t, u in titles_urls
        ),
    })


class TestHackerNewsRelevance:
    """Phase B of PLAN_tool_fetch_targeting.md (2026-12-18): off-topic
    stories are dropped; all off-topic → one narrower retry → honest miss."""

    def _run(self, dispatcher, instruction, responses, context=None):
        queries: list[str] = []

        async def fake_call(session, name, arguments):
            queries.append(arguments["query"])
            return responses[min(len(queries), len(responses)) - 1], False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["hacker_news_search"],
                instruction   = instruction,
                context       = context or {},
            )
        return results[0], queries

    def test_off_topic_story_dropped(self, dispatcher):
        result, _ = self._run(dispatcher, "Find me the Skillworld Hacker News article.", [_hn_hits(
            ("Show HN: Skillworld – 2,727 agent skills scored", "https://github.com/Hitendra1632/skillworld"),
            ("Delaware Governor signs benefit corporation law", "http://www.forbes.com/sites/skollworldforum/2013/"),
        )])
        assert result.success is True
        assert "Skillworld" in result.result
        assert "Delaware" not in result.result

    def test_only_off_topic_is_an_honest_miss(self, dispatcher):
        # The 2026-12-18 junk hit.
        result, queries = self._run(dispatcher, "Find me the Skillworld Hacker News article.", [_hn_hits(
            ("Small world Health Body by vi 90 days challange", "http://www.smallworldhealth.ca/"),
        )])
        assert queries == ["Skillworld"]            # nothing narrower to retry
        assert result.success is False
        assert result.result.startswith("ERROR: no Hacker News story matched this search for 'Skillworld'")
        assert "only stories about something else" in result.result

    def test_narrower_retry_finds_it(self, dispatcher):
        result, queries = self._run(dispatcher, "Skillworld launch party on HN", [
            _hn_hits(("Party planning tips", "https://example.com/party")),
            _hn_hits(("Show HN: Skillworld", "https://github.com/Hitendra1632/skillworld")),
        ])
        assert queries == ["Skillworld launch party", "Skillworld"]
        assert result.success is True
        assert "retry='Skillworld'" in result.parameters

    def test_pinned_story_is_not_checked(self, dispatcher):
        result, _ = self._run(
            dispatcher, "Tell me more about this", [_hn_hits(("Renamed title", "https://example.com/a"))],
            context={"web_search_queries": ["Original title here"], "hn_story_id": "123"},
        )
        assert result.success is True

    def test_front_page_is_not_checked(self, dispatcher):
        result, _ = self._run(dispatcher, "what's on hacker news", [_hn_hits(("Anything", "https://e.com"))])
        assert result.success is True


class TestNewsQueryDerivation:
    """Phase A of PLAN_tool_fetch_targeting.md (2026-12-18): news_search
    used to send the typed sentence to NewsAPI word for word."""

    @pytest.mark.parametrize("instruction, expected", [
        ("What top stories is TechCrunch running right now?", "TechCrunch"),
        ("I want you to get live top headlines in the US right now.", "US"),
        ("latest news on the Fed rate decision", "Fed rate decision"),
        ("what's happening with Tesla", "Tesla"),
        ("Chipotle news", "Chipotle"),
        ("any news about AI regulation in the EU", "AI regulation in the EU"),
        ("what are the latest headlines from the BBC", "BBC"),
        ("breaking news in Ukraine today", "Ukraine"),
        ("What is CNBC reporting about Nvidia?", "CNBC Nvidia"),
        ("Find news about the Skillworld launch", "Skillworld launch"),
        ('Tell me more about this news story: "Chipotle moves away from nonstick grills"',
         "Chipotle moves away from nonstick grills"),
    ])
    def test_derived(self, instruction, expected):
        assert MCPToolDispatcher._derive_news_query(instruction, {}) == expected

    def test_explicit_query_wins(self):
        ctx = {"web_search_queries": ["Dow surges 1,000 points - CNBC"]}
        assert MCPToolDispatcher._derive_news_query("Tell me more about this", ctx) == "Dow surges 1,000 points - CNBC"

    def test_framing_only_keeps_old_derivation(self):
        # Phase F sends these to NewsAPI's top-headlines endpoint.
        assert MCPToolDispatcher._derive_news_query("get me the top headlines", {}) == "get me the top headlines"

    def test_all_off_topic_falls_back_to_brave(self, dispatcher):
        # Phase B: NewsAPI hits that never mention the subject count as a miss.
        calls: list[str] = []

        async def fake_call(session, name, arguments):
            calls.append(name)
            if name == "news_search":
                return json.dumps({
                    "query": arguments["query"], "result_count": 1, "is_miss": False,
                    "result_text": "• Garden tips for winter — Example — 2026-12-17\n  Mulch.\n  [https://example.com/g]",
                }), False
            if name == "web_search":
                return json.dumps({
                    "query": arguments["query"], "result_count": 1, "is_miss": False,
                    "result_text": "• Skillworld launches — Example\n  x\n  [https://example.com/s]",
                }), False
            return json.dumps({"error": "skip"}), True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["news_search"], instruction = "news about Skillworld", context = {},
            )
        assert results[0].tool_name == "news_search" and results[0].success is False
        assert "web_search" in calls
        assert any(r.tool_name == "news_search:brave_fallback" for r in results)

    def test_news_search_sends_derived_query(self, dispatcher):
        seen: list[dict] = []

        async def fake_call(session, name, arguments):
            seen.append(dict(arguments))
            return json.dumps({"query": arguments.get("query", ""), "result_text": "", "result_count": 0, "is_miss": True}), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            dispatcher.dispatch(
                tools_to_call = ["news_search"],
                instruction   = "latest news on the Fed rate decision",
                context       = {},
            )
        assert seen[0] == {"query": "Fed rate decision"}


class TestGithubRead:
    """
    github_read with a caller-pinned context["github_repo"] (the Feed
    panel's pin). Chat-routed reads (search, then read) are in
    TestGithubReadFromChat.
    """

    def test_success_passes_owner_repo_and_path(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert name == "github_read"
            assert arguments == {"owner": "anthropics", "repo": "claude-code", "path": "README.md"}
            return json.dumps({
                "owner": "anthropics", "repo": "claude-code", "path": "README.md",
                "kind": "file", "content": "hello", "truncated": False,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_read"],
                instruction   = "read the readme",
                context       = {"github_repo": "anthropics/claude-code", "github_path": "README.md"},
            )

        assert len(results) == 1
        assert results[0].tool_name == "github_read"
        assert results[0].success is True
        assert results[0].result == (
            "Contents of README.md in anthropics/claude-code "
            "[https://github.com/anthropics/claude-code]:\nhello"
        )

    def test_omitted_path_reads_readme(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert arguments == {"owner": "o", "repo": "r"}
            return json.dumps({
                "owner": "o", "repo": "r", "path": None, "kind": "file",
                "content": "readme", "truncated": False,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_read"],
                instruction   = "read this repo",
                context       = {"github_repo": "o/r"},
            )
        assert results[0].success is True

    def test_missing_github_repo_returns_error_without_calling_mcp(self, dispatcher: MCPToolDispatcher):
        fake_call = MagicMock()
        with patch.object(MCPToolDispatcher, "_call_mcp_tool", fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_read"],
                instruction   = "read the readme",
                context       = {},
            )
        assert results[0].success is False
        assert results[0].result.startswith("ERROR: github_read — nothing was read")
        assert "ask which owner/repo" in results[0].result
        fake_call.assert_not_called()

    def test_tool_level_error_normalized_via_shared_helper(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return "Error executing tool github_read: ERROR: github_read — o/r/missing.py not found", True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_read"],
                instruction   = "read this file",
                context       = {"github_repo": "o/r", "github_path": "missing.py"},
            )
        assert results[0].success is False
        assert results[0].result == "ERROR: github_read — o/r/missing.py not found"

    def test_connection_failure_returns_graceful_error(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            raise ConnectionRefusedError("Connection refused")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_read"],
                instruction   = "read this repo",
                context       = {"github_repo": "o/r"},
            )
        assert results[0].success is False
        assert "unreachable" in results[0].result


def _readme_ok(owner: str, repo: str, content: str = "# Project\nIt does things.", path=None, kind="file", truncated=False) -> str:
    return json.dumps({
        "owner": owner, "repo": repo, "path": path, "kind": kind,
        "content": content, "truncated": truncated,
    })


def _github_search_many(*full_names: str) -> str:
    return json.dumps({
        "query": "q", "result_count": len(full_names), "is_miss": False,
        "result_text": "\n\n".join(
            f"• {n} — GitHub\n  desc\n  [https://github.com/{n}]" for n in full_names
        ),
    })


class TestGithubSearchRelevance:
    """Phase B: a bare-name repo search whose hits all miss the name is a
    miss (after one narrower retry); a mix is left alone."""

    def _run(self, dispatcher, instruction, responses):
        queries: list[str] = []

        async def fake_call(session, name, arguments):
            queries.append(arguments["query"])
            return responses[min(len(queries), len(responses)) - 1], False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"], instruction = instruction, context = {},
            )
        return results[0], queries

    def test_all_off_topic_is_a_miss(self, dispatcher):
        result, queries = self._run(dispatcher, "Search Github for Skillworld.", [
            _github_search_many("acme/smallworld-health", "b/world-map"),
        ])
        assert queries == ["Skillworld"]
        assert result.success is False
        assert result.result.startswith("ERROR: github_search found no repositories for 'Skillworld'")
        assert "about something else" in result.result

    def test_mix_is_left_alone(self, dispatcher):
        result, _ = self._run(dispatcher, "Search Github for Skillworld.", [
            _github_search_many("Hitendra1632/skillworld", "acme/smallworld-health"),
        ])
        assert result.success is True
        assert "acme/smallworld-health" in result.result

    def test_narrower_retry(self, dispatcher):
        result, queries = self._run(dispatcher, "search github for Skillworld launch tracker", [
            _github_search_many("a/launch-party"),
            _github_search_many("Hitendra1632/skillworld"),
        ])
        assert queries == ["Skillworld launch tracker", "Skillworld"]
        assert result.success is True
        assert "retry_of='Skillworld launch tracker'" in result.parameters


class TestGithubQueryPreamble:
    """Phase A: request preambles are removed from GitHub search text."""

    @pytest.mark.parametrize("instruction, expected", [
        ("I want you to find the skillworld repo on Github", "skillworld"),
        ("Please look up the skillworld repo on GitHub", "skillworld"),
        ("Can you search GitHub for a markdown linter right now?", "markdown linter"),
        ("please summarize the ollama repo", "ollama"),
        ("search github for open webui", "open webui"),
        ("search github for language:python stars:>100 web scraper", "language:python stars:>100 web scraper"),
    ])
    def test_derived(self, instruction, expected):
        from localist.mcp_tool_dispatcher import _derive_github_query
        assert _derive_github_query(instruction) == expected


class TestGithubReadFromChat:
    """
    Phase D of PLAN_tool_fetch_targeting.md (2026-12-18): Planner schedules
    github_search then github_read for "summarize / README / what's in"
    requests. github_read reads the repo the search confirmed, or a typed
    one, and reads nothing when the search found no exact match.
    """

    def _run(self, dispatcher, instruction, search_text, context=None, read_text=None):
        calls: list[tuple[str, dict]] = []

        async def fake_call(session, name, arguments):
            calls.append((name, dict(arguments)))
            if name == "github_search":
                return search_text, False
            assert name == "github_read"
            return read_text or _readme_ok(arguments["owner"], arguments["repo"], path=arguments.get("path")), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search", "github_read"],
                instruction   = instruction,
                context       = context if context is not None else {},
            )
        return results, calls

    def test_typed_repo_summary_reads_its_readme(self, dispatcher):
        # The 2026-12-18 turn that got only a line of repo metadata.
        results, calls = self._run(
            dispatcher, "I want a sumary on the Hitendra1632/skillworld repo.",
            _github_search_hit("Hitendra1632/skillworld"),
        )
        assert calls[0] == ("github_search", {"query": "repo:Hitendra1632/skillworld", "kind": "repositories"})
        assert calls[1] == ("github_read", {"owner": "Hitendra1632", "repo": "skillworld"})
        assert results[1].success is True
        assert results[1].result.startswith(
            "README of Hitendra1632/skillworld [https://github.com/Hitendra1632/skillworld]:\n"
        )

    def test_readme_token_reads_readme_not_a_path(self, dispatcher):
        _, calls = self._run(
            dispatcher, "Yes fetch the Hitendra1632/skillworld README.md on Github and summarize.",
            _github_search_hit("Hitendra1632/skillworld"),
        )
        assert calls[1] == ("github_read", {"owner": "Hitendra1632", "repo": "skillworld"})

    def test_bare_name_exact_match_reads_top_hit(self, dispatcher):
        _, calls = self._run(
            dispatcher, "summarize the ollama repo",
            _github_search_many("ollama/ollama", "someone/ollama-ui"),
        )
        assert calls[1] == ("github_read", {"owner": "ollama", "repo": "ollama"})

    def test_bare_name_without_exact_match_reads_nothing(self, dispatcher):
        results, calls = self._run(
            dispatcher, "summarize the pdf parsing repo",
            _github_search_many("a/pdf-tools", "b/parse-pdf"),
        )
        assert [c[0] for c in calls] == ["github_search"]
        assert results[1].success is False
        assert results[1].result.startswith("ERROR: github_read — nothing was read")

    def test_remembered_repo_is_read(self, dispatcher):
        _, calls = self._run(
            dispatcher, "what is this repo about?",
            _github_search_hit("octo-org/sample-repo"),
            context={"github_conversation_repo": "octo-org/sample-repo"},
        )
        assert calls[0][1]["query"] == "repo:octo-org/sample-repo"
        assert calls[1] == ("github_read", {"owner": "octo-org", "repo": "sample-repo"})

    def test_named_file_is_read(self, dispatcher):
        results, calls = self._run(
            dispatcher, "show me the file src/app/main.py in octo-org/sample-repo",
            _github_search_hit("octo-org/sample-repo"),
        )
        assert calls[1] == ("github_read", {"owner": "octo-org", "repo": "sample-repo", "path": "src/app/main.py"})
        assert results[1].result.startswith("Contents of src/app/main.py in octo-org/sample-repo")

    def test_truncated_readme_is_labelled(self, dispatcher):
        results, _ = self._run(
            dispatcher, "summarize octo-org/sample-repo",
            _github_search_hit("octo-org/sample-repo"),
            read_text=_readme_ok("octo-org", "sample-repo", "x" * 10, truncated=True),
        )
        assert "(cut short — only the beginning is shown)" in results[1].result

    def test_read_confirms_repo_for_the_conversation(self, dispatcher):
        ctx: dict = {"github_repo": "octo-org/sample-repo"}
        self._run(dispatcher, "read the readme", _github_search_hit("x/y"), context=ctx)
        assert ctx["github_confirmed_repo"] == "octo-org/sample-repo"


class TestDeriveGithubReadPath:

    @pytest.mark.parametrize("instruction, repo_token, expected", [
        ("show me the file setup.py in o/r", "o/r", "setup.py"),
        ("what's in src/localist/ of o/r", "o/r", "src/localist/"),
        ("read docs/setup.md", None, "docs/setup.md"),
        ("summarize the o/r README.md", "o/r", None),
        ("summarize the o/r readme", "o/r", None),
        ("what does Node.js do in o/r", "o/r", None),
        ("what's new in v1.2.3 of o/r", "o/r", None),
        ("summarize https://github.com/o/r", None, None),
        ("show me package.json from o/r", "o/r", "package.json"),
        ("what's in Cargo.toml?", None, "Cargo.toml"),
    ])
    def test_paths(self, instruction, repo_token, expected):
        from localist.mcp_tool_dispatcher import _derive_github_read_path
        assert _derive_github_read_path(instruction, repo_token) == expected


def _github_search_hit(full_name: str) -> str:
    return json.dumps({
        "query": full_name, "result_count": 1, "is_miss": False,
        "result_text": f"• {full_name} — GitHub\n  desc\n  [https://github.com/{full_name}]",
    })


class TestGithubRelease:
    """
    github_release: reached via context["github_repo"] directly (same
    pin convention as github_read), or — the new capability this class
    mostly covers — by chaining a github_search call to resolve a bare
    project name to owner/repo first, mirroring _enrich_top_result's
    "search, then fetch a specific record off the top hit" shape.
    """

    def test_explicit_repo_skips_search(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert name == "github_release"
            assert arguments == {"owner": "anthropics", "repo": "claude-code", "tag": "0.5.3"}
            return json.dumps({
                "owner": "anthropics", "repo": "claude-code", "tag_name": "v0.5.3",
                "name": "v0.5.3", "body": "notes", "published_at": "2026-07-22",
                "html_url": "https://github.com/anthropics/claude-code/releases/tag/v0.5.3",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "fetch the 0.5.3 release notes",
                context       = {"github_repo": "anthropics/claude-code"},
            )

        assert len(results) == 1
        assert results[0].tool_name == "github_release"
        assert results[0].success is True
        assert results[0].workflow_id is None
        assert "notes" in results[0].result
        assert "[https://github.com/anthropics/claude-code/releases/tag/v0.5.3]" in results[0].result

    def test_no_explicit_repo_resolves_via_search_then_release(self, dispatcher: MCPToolDispatcher):
        seen_calls: list[tuple[str, dict]] = []

        async def fake_call(session, name, arguments):
            seen_calls.append((name, arguments))
            if name == "github_search":
                assert arguments["query"] == "oMLX"
                return _github_search_hit("anthropics/oMLX"), False
            assert name == "github_release"
            assert arguments == {"owner": "anthropics", "repo": "oMLX", "tag": "0.5.3"}
            return json.dumps({
                "owner": "anthropics", "repo": "oMLX", "tag_name": "v0.5.3", "name": "v0.5.3",
                "body": "Release notes body.", "published_at": "2026-07-22",
                "html_url": "https://github.com/anthropics/oMLX/releases/tag/v0.5.3",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "fetch the oMLX 0.5.3 release notes and summarize them",
                context       = {},
            )

        assert [name for name, _ in seen_calls] == ["github_search", "github_release"]
        assert len(results) == 2
        assert results[0].tool_name == "github_search"
        assert results[1].tool_name == "github_release"
        assert results[1].success is True
        assert "Release notes body." in results[1].result
        # Both stamped with the same workflow_id — the multi-step-chain
        # marker _enrich_top_result()/_run_research_loop() already use.
        assert results[0].workflow_id is not None
        assert results[0].workflow_id == results[1].workflow_id

    def test_url_embedded_in_description_does_not_confuse_repo_resolution(
        self, dispatcher: MCPToolDispatcher
    ):
        """
        Regression test for a real bug caught live (2026-07-29): searching
        "httpie" surfaced a top hit whose own description embedded
        "https://twitter.com/httpie" *before* its bracketed
        "[https://github.com/httpie/http-prompt]" repo-URL line.
        _extract_owner_repo_from_search_result() must anchor to the
        bracketed line specifically, not "the first URL anywhere in the
        text" — otherwise it resolves the wrong owner/repo (or, as
        happened live, fails outright when the stray URL has only one
        path segment).
        """
        search_hit_with_embedded_url = (
            "• httpie/http-prompt — GitHub\n"
            "  An interactive HTTP client. https://twitter.com/httpie\n"
            "  [https://github.com/httpie/http-prompt]\n"
            "  ⭐ 9000"
        )

        async def fake_call(session, name, arguments):
            if name == "github_search":
                return json.dumps({
                    "query": arguments["query"], "result_count": 1, "is_miss": False,
                    "result_text": search_hit_with_embedded_url,
                }), False
            assert name == "github_release"
            assert arguments["owner"] == "httpie"
            assert arguments["repo"] == "http-prompt"
            return json.dumps({
                "owner": "httpie", "repo": "http-prompt", "tag_name": "v1.0", "name": "v1.0",
                "body": "notes", "published_at": "x", "html_url": "y",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "check the changelog for httpie",
                context       = {},
            )

        assert results[-1].tool_name == "github_release"
        assert results[-1].success is True

    def test_no_tag_in_instruction_omits_tag_argument(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            if name == "github_search":
                return _github_search_hit("anthropics/oMLX"), False
            assert name == "github_release"
            assert "tag" not in arguments
            return json.dumps({
                "owner": "anthropics", "repo": "oMLX", "tag_name": "v2.0", "name": "v2.0",
                "body": "latest notes", "published_at": "x", "html_url": "y",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "what's the latest release for oMLX",
                context       = {},
            )
        assert results[-1].success is True

    def test_context_github_tag_overrides_derived_tag(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert name == "github_release"
            assert arguments["tag"] == "v9.9.9"
            return json.dumps({
                "owner": "o", "repo": "r", "tag_name": "v9.9.9", "name": "v9.9.9",
                "body": "notes", "published_at": "x", "html_url": "y",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "fetch the 0.5.3 release notes",
                context       = {"github_repo": "o/r", "github_tag": "v9.9.9"},
            )
        assert results[0].success is True

    def test_search_miss_returns_error_without_calling_release(self, dispatcher: MCPToolDispatcher):
        release_call = MagicMock()

        async def fake_call(session, name, arguments):
            if name == "github_search":
                return json.dumps({
                    "query": arguments["query"], "result_count": 0, "is_miss": True, "result_text": "",
                }), False
            release_call()
            return "", False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "fetch the zzqqxxvv 1.0.0 release notes",
                context       = {},
            )

        assert len(results) == 1
        assert results[0].tool_name == "github_release"
        assert results[0].success is False
        release_call.assert_not_called()

    def test_unparseable_search_result_returns_error(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert name == "github_search"
            return json.dumps({
                "query": arguments["query"], "result_count": 1, "is_miss": False,
                "result_text": "• something with no bracketed url at all",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "fetch the oMLX 0.5.3 release notes",
                context       = {},
            )

        assert len(results) == 2
        assert results[1].tool_name == "github_release"
        assert results[1].success is False
        assert "could not resolve owner/repo" in results[1].result

    def test_tool_level_error_normalized_via_shared_helper(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return "Error executing tool github_release: ERROR: github_release — o/r has no releases", True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "fetch the release notes",
                context       = {"github_repo": "o/r"},
            )
        assert results[0].success is False
        assert results[0].result == "ERROR: github_release — o/r has no releases"

    def test_connection_failure_returns_graceful_error(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            raise ConnectionRefusedError("Connection refused")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "fetch the release notes",
                context       = {"github_repo": "o/r"},
            )
        assert results[0].success is False
        assert "unreachable" in results[0].result


class TestGithubOwnerRepoExtraction:
    """
    _extract_github_owner_repo (github query fixes, Phase A, 2026-12-11):
    a typed owner/repo is used directly instead of searching the whole
    sentence. The first two cases are the shapes of real 2026-12-11 chat
    turns that found nothing because the full sentence was searched.
    """

    @pytest.mark.parametrize("instruction, expected", [
        ("Search Github for octo-org/sample-repo and read me the release notes.", ("octo-org", "sample-repo")),
        ("My repository is octo-org/sample-repo", ("octo-org", "sample-repo")),
        ("what's new in vercel/next.js", ("vercel", "next.js")),
        ("check (ollama/ollama) please", ("ollama", "ollama")),
        ("look at `cli/cli`.", ("cli", "cli")),
        ("the repo is octo-org/sample-repo.", ("octo-org", "sample-repo")),
        ("github.com/ollama/ollama/releases has it", ("ollama", "ollama")),
        ("clone https://github.com/ollama/ollama.git", ("ollama", "ollama")),
        ("www.github.com/octo-org/sample-repo", ("octo-org", "sample-repo")),
        ("play gabrielecirulli/2048", ("gabrielecirulli", "2048")),
        ("compare a_b/c and octo-org/sample-repo", ("octo-org", "sample-repo")),
    ])
    def test_matches(self, instruction: str, expected: tuple[str, str]):
        found = _extract_github_owner_repo(instruction)
        assert found is not None
        assert found[:2] == expected

    @pytest.mark.parametrize("instruction", [
        "open src/main.py",
        "what changed in backend/pyproject.toml",
        "the meeting is 12/11",
        "24/7 support",
        "use and/or here",
        "TCP/IP basics",
        "look in a/b/c",
        "read docs/setup",
        "see https://example.com/owner/repo",
        "No, the .dmg file is just the packaged Mac app available on my public-beta repo.",
        "compare v0.1.9/v0.1.10",
        "-bad/repo",
        "search github for ollama",
        "edit .github/workflows",
    ])
    def test_non_matches(self, instruction: str):
        assert _extract_github_owner_repo(instruction) is None


def _github_search_ok(query: str, full_name: str = "octo-org/sample-repo") -> str:
    return json.dumps({
        "query": query, "result_count": 1, "is_miss": False,
        "result_text": f"• {full_name} — GitHub\n  desc\n  [https://github.com/{full_name}]",
    })


class TestGithubTypedOwnerRepo:
    """Phase A dispatch behavior: a typed owner/repo becomes an exact
    lookup (github_search) or skips the resolving search (github_release)."""

    def test_search_uses_repo_qualifier(self, dispatcher: MCPToolDispatcher):
        seen: list[dict] = []

        async def fake_call(session, name, arguments):
            seen.append(arguments)
            return _github_search_ok(arguments["query"]), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "Search Github for octo-org/sample-repo and tell me about it.",
                context       = {},
            )
        assert seen == [{"query": "repo:octo-org/sample-repo", "kind": "repositories"}]
        assert results[0].success is True

    def test_search_without_owner_repo_uses_cleaned_query(self, dispatcher: MCPToolDispatcher):
        seen: list[str] = []

        async def fake_call(session, name, arguments):
            seen.append(arguments["query"])
            return _github_search_ok(arguments["query"]), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "look up the FastAPI github repo",
                context       = {},
            )
        # Phase B: the "github repo" wording and filler are removed.
        assert seen == ["FastAPI"]

    def test_explicit_query_in_context_wins(self, dispatcher: MCPToolDispatcher):
        seen: list[str] = []

        async def fake_call(session, name, arguments):
            seen.append(arguments["query"])
            return _github_search_ok(arguments["query"]), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "search github for octo-org/sample-repo",
                context       = {"web_search_queries": ["topic:mcp language:python"]},
            )
        assert seen == ["topic:mcp language:python"]

    def test_code_search_not_rewritten(self, dispatcher: MCPToolDispatcher):
        seen: list[str] = []

        async def fake_call(session, name, arguments):
            seen.append(arguments["query"])
            return _github_search_ok(arguments["query"]), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "octo-org/sample-repo",
                context       = {"github_search_kind": "code"},
            )
        assert seen == ["octo-org/sample-repo"]

    def test_unknown_repo_422_becomes_plain_error(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return (
                "Error executing tool github_search: ERROR: github_search failed — "
                "Client error '422 Unprocessable Entity' for url 'https://api.github.com/search/repositories'"
            ), True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "My repository is octo-org/no-such-repo",
                context       = {},
            )
        assert results[0].success is False
        assert results[0].result.startswith("ERROR:")
        assert "no public GitHub repository named octo-org/no-such-repo" in results[0].result

    def test_other_search_errors_untouched(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return "Error executing tool github_search: ERROR: github_search failed — boom", True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "search github for octo-org/sample-repo",
                context       = {},
            )
        assert results[0].result == "ERROR: github_search failed — boom"

    def test_release_skips_search(self, dispatcher: MCPToolDispatcher):
        seen: list[tuple[str, dict]] = []

        async def fake_call(session, name, arguments):
            seen.append((name, arguments))
            return json.dumps({
                "owner": "octo-org", "repo": "sample-repo", "tag_name": "v1.0", "name": "v1.0",
                "body": "notes", "published_at": "x", "html_url": "y",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "Search Github for octo-org/sample-repo and read me the release notes.",
                context       = {},
            )
        assert seen == [("github_release", {"owner": "octo-org", "repo": "sample-repo"})]
        assert len(results) == 1
        assert results[0].success is True
        assert results[0].workflow_id is None

    def test_release_tag_not_taken_from_repo_name(self, dispatcher: MCPToolDispatcher):
        seen: list[dict] = []

        async def fake_call(session, name, arguments):
            seen.append(arguments)
            return json.dumps({
                "owner": "octo-org", "repo": "sdk-2.0", "tag_name": "1.4.0", "name": "1.4.0",
                "body": "notes", "published_at": "x", "html_url": "y",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "octo-org/sdk-2.0 release notes for 1.4.0",
                context       = {},
            )
        assert seen == [{"owner": "octo-org", "repo": "sdk-2.0", "tag": "1.4.0"}]

    def test_context_pin_beats_typed_repo(self, dispatcher: MCPToolDispatcher):
        seen: list[dict] = []

        async def fake_call(session, name, arguments):
            seen.append(arguments)
            return json.dumps({
                "owner": "pinned-org", "repo": "pinned", "tag_name": "v2", "name": "v2",
                "body": "notes", "published_at": "x", "html_url": "y",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "release notes for octo-org/sample-repo",
                context       = {"github_repo": "pinned-org/pinned", "github_tag": "v2"},
            )
        assert seen == [{"owner": "pinned-org", "repo": "pinned", "tag": "v2"}]


class TestGithubQueryDerivation:
    """
    _derive_github_query / github_release's query (github query fixes,
    Phase B, 2026-12-11): the "GitHub" wording, follow-on requests and
    filler are removed so GitHub's every-word-must-match repo search gets
    just the topic. The first two cases are 2026-12-11 chat turns that
    found nothing (or the wrong repo) when sent verbatim.
    """

    @pytest.mark.parametrize("instruction, expected", [
        ("Search Github for Localist.", "Localist"),
        ("Search Github for Ollama.", "Ollama"),
        ("search github for mcp servers please", "mcp servers"),
        ("look up the FastAPI github repo", "FastAPI"),
        ("find the repo for http-prompt", "http-prompt"),
        ("show me the github repository called ripgrep", "ripgrep"),
        ("Search Github for Localist and read me the release notes.", "Localist"),
        ("Search github for Localist. Then summarize it", "Localist"),
        ("Search GitHub for Localist, and tell me what it does", "Localist"),
        ("search github for github actions examples", "github actions examples"),
        ("Can you search GitHub for a rust web framework?", "rust web framework"),
        ("Is there a markdown linter on GitHub?", "markdown linter"),
        ("what's the most popular rust web framework on github?", "most popular rust web framework"),
        ("search github for topic:mcp language:python stars:>100", "topic:mcp language:python stars:>100"),
        ("search github", "search github"),
    ])
    def test_search_query(self, instruction: str, expected: str):
        assert _derive_github_query(instruction) == expected

    @pytest.mark.parametrize("instruction, expected", [
        ("Search Github for Localist and read me the release notes.", "Localist"),
        ("Search GitHub for the latest release of Ollama.", "Ollama"),
        ("release notes for octo-tool and summarize them", "octo-tool"),
        ("compare the release notes and show me what changed in ollama", "ollama"),
        # Unchanged from before Phase B:
        ("fetch the oMLX 0.5.3 release notes and summarize them", "oMLX"),
        ("check the changelog for httpie", "httpie"),
        ("what's the latest release for oMLX", "oMLX"),
        ("Summarize the release notes for the latest release of ollama", "ollama"),
    ])
    def test_release_query(self, dispatcher: MCPToolDispatcher, instruction: str, expected: str):
        assert dispatcher._derive_github_release_query(instruction) == expected

    def test_release_dispatch_searches_cleaned_name(self, dispatcher: MCPToolDispatcher):
        seen: list[tuple[str, dict]] = []

        async def fake_call(session, name, arguments):
            seen.append((name, arguments))
            if name == "github_search":
                return _github_search_ok(arguments["query"], "octo-org/localist"), False
            return json.dumps({
                "owner": "octo-org", "repo": "localist", "tag_name": "v1", "name": "v1",
                "body": "notes", "published_at": "x", "html_url": "y",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "Search Github for Localist and read me the release notes.",
                context       = {},
            )
        assert seen[0] == ("github_search", {"query": "Localist", "kind": "repositories"})
        assert seen[1] == ("github_release", {"owner": "octo-org", "repo": "localist"})
        assert results[-1].success is True


class TestGithubMissReachesModel:
    """Phase C (github query fixes, 2026-12-11): a GitHub search with no
    hits used to come back as result="", which never reached the model, so
    it made up an explanation for the empty answer."""

    def _miss(self):
        async def fake_call(session, name, arguments):
            return json.dumps({
                "query": arguments["query"], "result_text": "", "result_count": 0, "is_miss": True,
            }), False
        return fake_call

    def test_code_search_miss_wording(self, dispatcher: MCPToolDispatcher):
        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=self._miss()):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "search github for frobnicate",
                context       = {"github_search_kind": "code"},
            )
        assert results[0].result.startswith("ERROR: github_search found no code results for")

    def test_miss_renders_in_tool_failed_slot(self, dispatcher: MCPToolDispatcher):
        from datetime import datetime

        from localist.prompt_builder import PromptBuilder

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=self._miss()):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "Search Github for Localist.",
                context       = {},
            )
        # The same filter controller_agent applies when building the prompt.
        failures = [r for r in results if r.result.startswith("ERROR:")]
        assert failures == results
        system, user = PromptBuilder().build(
            instruction      = "Search Github for Localist.",
            tool_failures    = failures,
            current_datetime = datetime.now().astimezone(),
        )
        block = system + user
        assert "[TOOL FAILED]" in block
        assert "found no repositories for 'Localist'" in block
        assert "[truncated]" not in block

    def test_release_search_miss_says_no_repo_matched(self, dispatcher: MCPToolDispatcher):
        seen: list[str] = []

        async def fake_call(session, name, arguments):
            seen.append(name)
            return json.dumps({
                "query": arguments["query"], "result_text": "", "result_count": 0, "is_miss": True,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "release notes for frobnicate",
                context       = {},
            )
        assert seen == ["github_search"]
        assert len(results) == 1
        assert results[0].tool_name == "github_release"
        assert results[0].success is False
        assert results[0].result.startswith("ERROR: github_release — no GitHub repo matched 'frobnicate'")

    @pytest.mark.parametrize("instruction", [
        "No, the .dmg file is just the packaged Mac app available on my public-beta repo. Compare the release notes",
        "what's the latest release of our main repo",
    ])
    def test_release_for_own_repo_asks_instead_of_searching(
        self, dispatcher: MCPToolDispatcher, instruction: str
    ):
        """Phase E live finding (2026-12-11): "my public-beta repo" was
        searched and resolved to a stranger's repo."""
        async def fake_call(session, name, arguments):
            raise AssertionError(f"no MCP call expected, got {name}")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = instruction,
                context       = {},
            )
        assert len(results) == 1
        assert results[0].success is False
        assert results[0].result.startswith("ERROR: github_release — the request refers to the user's own repo")
        assert "owner/repo" in results[0].result

    def test_release_named_repo_containing_my_still_searches(self, dispatcher: MCPToolDispatcher):
        seen: list[str] = []

        async def fake_call(session, name, arguments):
            seen.append(name)
            if name == "github_search":
                return _github_search_ok(arguments["query"], "octo-org/mypy"), False
            return json.dumps({
                "owner": "octo-org", "repo": "mypy", "tag_name": "v1", "name": "v1",
                "body": "notes", "published_at": "x", "html_url": "y",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "release notes for mypy",
                context       = {},
            )
        assert seen == ["github_search", "github_release"]

    def test_release_search_network_error_passes_through(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return "Error executing tool github_search: ERROR: github_search failed — boom", True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "release notes for frobnicate",
                context       = {},
            )
        assert results[0].result == "ERROR: github_search failed — boom"


def _fetch_url_ok(url: str, cleaned_text: str = "Full article body text.") -> tuple[str, bool]:
    return json.dumps({
        "url": url, "title": "T", "author": "", "date_published": "",
        "cleaned_text": cleaned_text, "word_count": len(cleaned_text.split()),
        "fetch_duration_ms": 1.0,
    }), False


class TestSearchEnrichment:
    """
    Coverage for _enrich_top_result and its wiring into _run_web_search /
    _run_news_search — a follow-up fetch_url call on the top search result's
    URL, added because Brave's `description` field is a short meta
    description (not an article summary) that no truncation-cap tuning can
    lengthen. Silent-fail by design: a blocked/slow enrichment fetch just
    means no bonus depth, not a [TOOL FAILED] entry.
    """

    def test_web_search_enrichment_appends_url_fetch_result(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            if name == "web_search":
                return json.dumps({
                    "query": arguments["query"],
                    "result_text": "• Title — example.com\n  Short snippet.\n  [https://example.com/a]",
                    "result_count": 1,
                }), False
            assert name == "fetch_url"
            assert arguments["url"] == "https://example.com/a"
            return _fetch_url_ok(arguments["url"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"],
                instruction   = "what's the latest news",
                context       = {},
            )

        assert len(results) == 2
        assert results[0].tool_name == "web_search"
        assert results[1].tool_name == "url_fetch"
        assert results[1].success is True
        assert "Full article body text." in results[1].result
        assert results[0].workflow_id is not None
        assert results[0].workflow_id == results[1].workflow_id

    def test_web_search_no_enrichment_when_no_url_in_result(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert name == "web_search"
            return json.dumps({
                "query": arguments["query"], "result_text": "• Title — example.com\n  No url here.",
                "result_count": 1,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"], instruction = "ignored", context = {},
            )

        assert mock_call.call_count == 1
        assert len(results) == 1
        assert results[0].workflow_id is None

    def test_web_search_enrichment_fetch_failure_skips_silently(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            if name == "web_search":
                return json.dumps({
                    "query": arguments["query"],
                    "result_text": "• Title — example.com\n  Short snippet.\n  [https://example.com/a]",
                    "result_count": 1,
                }), False
            assert name == "fetch_url"
            return "Error executing tool fetch_url: ERROR: connection_error", True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"], instruction = "ignored", context = {},
            )

        assert len(results) == 1
        assert results[0].tool_name == "web_search"
        assert results[0].success is True
        assert results[0].workflow_id is None

    def test_web_search_enrichment_falls_through_to_next_url_on_failure(
        self, dispatcher: MCPToolDispatcher
    ):
        """A bot-blocked/failed top URL (e.g. a 403 from a news portal's
        anti-scraping defense) shouldn't cost the whole enrichment when a
        later URL in the same result is perfectly fetchable."""
        fetch_attempts: list[str] = []

        async def fake_call(session, name, arguments):
            if name == "web_search":
                return json.dumps({
                    "query": arguments["query"],
                    "result_text": (
                        "• Title — example.com\n  Snippet.\n  [https://example.com/blocked]\n\n"
                        "• Title 2 — example.com\n  Snippet 2.\n  [https://example.com/ok]"
                    ),
                    "result_count": 2,
                }), False
            assert name == "fetch_url"
            fetch_attempts.append(arguments["url"])
            if arguments["url"] == "https://example.com/blocked":
                return "Error executing tool fetch_url: ERROR: http_client_error — 403", True
            return _fetch_url_ok(arguments["url"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"], instruction = "ignored", context = {},
            )

        assert fetch_attempts == ["https://example.com/blocked", "https://example.com/ok"]
        assert len(results) == 2
        assert results[1].tool_name == "url_fetch"
        assert results[1].success is True

    def test_web_search_enrichment_gives_up_after_max_attempts(self, dispatcher: MCPToolDispatcher):
        """Bounded retry: even with more candidate URLs available, stop
        after _ENRICH_MAX_ATTEMPTS failed fetches rather than trying every
        URL in the result."""
        fetch_attempts: list[str] = []
        urls = [f"https://example.com/{i}" for i in range(5)]
        bullets = "\n\n".join(f"• Title {i} — example.com\n  Snippet.\n  [{u}]" for i, u in enumerate(urls))

        async def fake_call(session, name, arguments):
            if name == "web_search":
                return json.dumps({
                    "query": arguments["query"], "result_text": bullets, "result_count": 5,
                }), False
            assert name == "fetch_url"
            fetch_attempts.append(arguments["url"])
            # Non-transient (§14.20), so each URL is fetched exactly once.
            return "Error executing tool fetch_url: ERROR: http_client_error — 403", True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"], instruction = "ignored", context = {},
            )

        assert len(fetch_attempts) == _ENRICH_MAX_ATTEMPTS
        assert fetch_attempts == urls[:_ENRICH_MAX_ATTEMPTS]
        assert len(results) == 1

    # -- §14.20 (2026-11-14): local-only enrichment with transient retry --

    @staticmethod
    def _two_url_search(arguments) -> tuple[str, bool]:
        return json.dumps({
            "query": arguments["query"],
            "result_text": (
                "• Title — example.com\n  Snippet.\n  [https://example.com/a]\n\n"
                "• Title 2 — example.com\n  Snippet 2.\n  [https://example.com/b]"
            ),
            "result_count": 2,
        }), False

    @pytest.mark.parametrize("code", ["timeout", "connection_error", "http_server_error"])
    def test_enrichment_transient_error_retried_then_succeeds(
        self, dispatcher: MCPToolDispatcher, code: str
    ):
        calls: list[tuple[str, str]] = []

        async def fake_call(session, name, arguments):
            if name == "web_search":
                return self._two_url_search(arguments)
            calls.append((name, arguments["url"]))
            if len(calls) == 1:
                return f"Error executing tool fetch_url: ERROR: {code} — boom", True
            return _fetch_url_ok(arguments["url"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"], instruction = "ignored", context = {},
            )

        assert calls == [("fetch_url", "https://example.com/a"), ("fetch_url", "https://example.com/a")]
        assert len(results) == 2
        assert results[1].tool_name == "url_fetch"
        assert results[1].success is True

    def test_enrichment_transient_twice_moves_to_next_url(self, dispatcher: MCPToolDispatcher):
        calls: list[tuple[str, str]] = []

        async def fake_call(session, name, arguments):
            if name == "web_search":
                return self._two_url_search(arguments)
            calls.append((name, arguments["url"]))
            if arguments["url"] == "https://example.com/a":
                return "Error executing tool fetch_url: ERROR: timeout — Request timed out.", True
            return _fetch_url_ok(arguments["url"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"], instruction = "ignored", context = {},
            )

        assert calls == [
            ("fetch_url", "https://example.com/a"),
            ("fetch_url", "https://example.com/a"),
            ("fetch_url", "https://example.com/b"),
        ]
        assert len(results) == 2
        assert results[1].success is True
        assert "example.com/b" in results[1].result

    @pytest.mark.parametrize("code", ["http_client_error", "extraction_failed", "javascript_required"])
    def test_enrichment_permanent_error_not_retried(self, dispatcher: MCPToolDispatcher, code: str):
        calls: list[tuple[str, str]] = []

        async def fake_call(session, name, arguments):
            if name == "web_search":
                return self._two_url_search(arguments)
            calls.append((name, arguments["url"]))
            if arguments["url"] == "https://example.com/a":
                return f"Error executing tool fetch_url: ERROR: {code} — nope", True
            return _fetch_url_ok(arguments["url"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"], instruction = "ignored", context = {},
            )

        assert calls == [("fetch_url", "https://example.com/a"), ("fetch_url", "https://example.com/b")]
        assert results[1].success is True

    def test_enrichment_never_calls_ollama_web_fetch(self, dispatcher: MCPToolDispatcher, monkeypatch):
        """Even with an Ollama key configured, a fully failed enrichment
        makes no ollama_web_fetch call — only local fetch_url attempts."""
        monkeypatch.setenv("OLLAMA_API_KEY", "placeholder")
        tool_names: list[str] = []

        async def fake_call(session, name, arguments):
            tool_names.append(name)
            if name == "web_search":
                return self._two_url_search(arguments)
            return "Error executing tool fetch_url: ERROR: connection_error — down", True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"], instruction = "ignored", context = {},
            )

        assert "ollama_web_fetch" not in tool_names
        assert tool_names.count("fetch_url") == 4  # 2 URLs x (attempt + 1 retry)
        assert len(results) == 1
        assert results[0].success is True

    def test_enrichment_stops_when_mcp_unreachable(self, dispatcher: MCPToolDispatcher):
        """localist-mcp dying mid-turn: the first failed fetch reports it
        unreachable, and enrichment gives up rather than trying (and
        retrying) every remaining candidate against a dead session."""
        fetch_calls: list[str] = []

        async def fake_call(session, name, arguments):
            if name == "web_search":
                return self._two_url_search(arguments)
            fetch_calls.append(arguments["url"])
            raise ConnectionError("session closed")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"], instruction = "ignored", context = {},
            )

        assert fetch_calls == ["https://example.com/a"]
        assert len(results) == 1

    def test_web_search_enrichment_excerpt_truncated(self, dispatcher: MCPToolDispatcher):
        long_text = "word " * 1000  # far exceeds _ENRICH_EXCERPT_CHARS

        async def fake_call(session, name, arguments):
            if name == "web_search":
                return json.dumps({
                    "query": arguments["query"],
                    "result_text": "• Title — example.com\n  Short snippet.\n  [https://example.com/a]",
                    "result_count": 1,
                }), False
            assert name == "fetch_url"
            return _fetch_url_ok(arguments["url"], cleaned_text=long_text)

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"], instruction = "ignored", context = {},
            )

        assert len(results) == 2
        assert results[1].result.endswith("…")
        assert len(results[1].result) <= _ENRICH_EXCERPT_CHARS + 1

    def test_web_search_tried_urls_dedup_across_queries(self, dispatcher: MCPToolDispatcher):
        fetch_calls: list[str] = []

        async def fake_call(session, name, arguments):
            if name == "web_search":
                return json.dumps({
                    "query": arguments["query"],
                    "result_text": "• Title — example.com\n  Snippet.\n  [https://example.com/same]",
                    "result_count": 1,
                }), False
            assert name == "fetch_url"
            fetch_calls.append(arguments["url"])
            return _fetch_url_ok(arguments["url"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"],
                instruction   = "ignored",
                context       = {"web_search_queries": ["query one", "query two"]},
            )

        assert fetch_calls == ["https://example.com/same"]
        assert len(results) == 3  # 2 search results + exactly 1 enrichment

    def test_news_search_tier1_success_enrichment_appended(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            if name == "news_search":
                return json.dumps({
                    "query": arguments["query"],
                    "result_text": "• Apple headline — IGN — 2026-07-21\n  Short.\n  [https://ign.com/a]",
                    "result_count": 1, "is_miss": False,
                }), False
            assert name == "fetch_url"
            return _fetch_url_ok(arguments["url"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["news_search"], instruction = "latest apple news", context = {},
            )

        assert len(results) == 2
        assert results[0].tool_name == "news_search"
        assert results[1].tool_name == "url_fetch"
        assert results[0].workflow_id == results[1].workflow_id

    def test_news_search_brave_fallback_tier_enriched_not_tier1(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            if name == "news_search":
                return json.dumps({
                    "query": arguments["query"], "result_text": "", "result_count": 0, "is_miss": True,
                }), False
            if name == "web_search":
                return json.dumps({
                    "query": arguments["query"],
                    "result_text": "• Title — example.com\n  Snippet.\n  [https://example.com/b]",
                    "result_count": 1,
                }), False
            assert name == "fetch_url"
            return _fetch_url_ok(arguments["url"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["news_search"], instruction = "latest apple news", context = {},
            )

        assert len(results) == 3
        assert results[0].tool_name == "news_search"
        assert results[0].workflow_id is not None  # stamped even on the failed tier-1 attempt
        assert results[1].tool_name == "news_search:brave_fallback"
        assert results[2].tool_name == "url_fetch"
        assert results[0].workflow_id == results[1].workflow_id == results[2].workflow_id



class TestNewsSearchPinnedArticleFetch:
    """
    §14.19 (2026-11-11): a Live Feed click passes context["news_article_url"],
    and that URL is fetched directly whether or not NewsAPI returned it.
    Live case: NewsAPI's only result for a Verge headline was a Slashdot
    firehose copy (403 on fetch), so the clicked article never reached the
    model.
    """

    _CLICKED = "https://www.theverge.com/news/1030714/gta-vi-xbox-cloud-gaming-support"
    _COPY = "https://slashdot.org/firehose.pl?op=view&id=186678444"

    def _news_hit(self, arguments, url):
        return json.dumps({
            "query": arguments["query"],
            "result_text": f"• Headline — Slashdot.org — 2026-11-10\n  Short.\n  [{url}]",
            "result_count": 1, "is_miss": False,
        }), False

    def test_clicked_url_fetched_instead_of_search_result_copy(self, dispatcher: MCPToolDispatcher):
        fetches: list[str] = []

        async def fake_call(session, name, arguments):
            if name == "news_search":
                assert arguments["url"] == self._CLICKED
                return self._news_hit(arguments, self._COPY)
            assert name == "fetch_url"
            fetches.append(arguments["url"])
            return _fetch_url_ok(arguments["url"], "Rockstar Games is making GTA VI available.")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["news_search"], instruction = "Tell me more",
                context       = {"web_search_queries": ["GTA VI"], "news_article_url": self._CLICKED},
            )

        assert fetches == [self._CLICKED]
        assert [r.tool_name for r in results] == ["news_search", "url_fetch"]
        assert "Rockstar Games" in results[1].result
        assert results[0].workflow_id == results[1].workflow_id is not None

    def test_failed_clicked_fetch_falls_back_to_search_result_enrichment(
        self, dispatcher: MCPToolDispatcher
    ):
        fetches: list[str] = []

        async def fake_call(session, name, arguments):
            if name == "news_search":
                # The pin-miss note quotes the clicked URL first — it must
                # not be retried as an ordinary enrichment candidate.
                text, err = self._news_hit(arguments, self._COPY)
                data = json.loads(text)
                data["result_text"] = f"Note: ({self._CLICKED}) not found.\n\n" + data["result_text"]
                return json.dumps(data), err
            if name != "fetch_url":  # url_fetch's own Ollama fallback tier (§14.16)
                return "Error executing tool: unavailable", True
            fetches.append(arguments["url"])
            if arguments["url"] == self._CLICKED:
                return "Error executing tool fetch_url: ERROR: http_client_error — 403", True
            return _fetch_url_ok(arguments["url"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["news_search"], instruction = "Tell me more",
                context       = {"news_article_url": self._CLICKED},
            )

        assert fetches == [self._CLICKED, self._COPY]
        assert [r.tool_name for r in results] == ["news_search", "url_fetch"]

    def test_clicked_url_fetched_when_newsapi_misses_and_brave_runs(
        self, dispatcher: MCPToolDispatcher
    ):
        fetches: list[str] = []

        async def fake_call(session, name, arguments):
            if name == "news_search":
                return json.dumps({
                    "query": arguments["query"], "result_text": "", "result_count": 0, "is_miss": True,
                }), False
            if name == "web_search":
                return json.dumps({
                    "query": arguments["query"],
                    "result_text": "• Title — example.com\n  Snippet.\n  [https://example.com/b]",
                    "result_count": 1,
                }), False
            fetches.append(arguments["url"])
            return _fetch_url_ok(arguments["url"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["news_search"], instruction = "Tell me more",
                context       = {"news_article_url": self._CLICKED},
            )

        assert fetches == [self._CLICKED]
        assert [r.tool_name for r in results] == [
            "news_search", "news_search:brave_fallback", "url_fetch",
        ]

    def test_clicked_url_html_entities_unescaped_before_fetch(self, dispatcher: MCPToolDispatcher):
        fetches: list[str] = []

        async def fake_call(session, name, arguments):
            if name == "news_search":
                return self._news_hit(arguments, "https://example.com/other")
            fetches.append(arguments["url"])
            return _fetch_url_ok(arguments["url"])

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            dispatcher.dispatch(
                tools_to_call = ["news_search"], instruction = "Tell me more",
                context       = {"news_article_url": "https://example.com/a?x=1&amp;y=2"},
            )

        assert fetches == ["https://example.com/a?x=1&y=2"]


class TestPinAndWebSearchKeyGate:
    """§14.20: the News Feed pin's fetch and web_search itself follow the
    same search-key rule as url_fetch."""

    _CLICKED = "https://www.theverge.com/news/1030714/example-story"
    _COPY = "https://example.org/copy-of-story"

    def _news_hit(self, arguments):
        return json.dumps({
            "query": arguments["query"],
            "result_text": f"• Headline — Example — 2026-11-10\n  Short.\n  [{self._COPY}]",
            "result_count": 1, "is_miss": False,
        }), False

    def _run_pin(self, dispatcher, names: list[str]):
        async def fake_call(session, name, arguments):
            names.append(name)
            if name == "news_search":
                return self._news_hit(arguments)
            if name == "ollama_web_fetch":
                return _fetch_url_ok(arguments["url"], "Ollama copy of the clicked story. " * 10)
            assert name == "fetch_url"
            if arguments["url"] == self._CLICKED:
                return "Error executing tool fetch_url: ERROR: http_client_error — 403", True
            return _fetch_url_ok(arguments["url"], "Search result copy.")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            return dispatcher.dispatch(
                tools_to_call = ["news_search"], instruction = "Tell me more",
                context       = {"news_article_url": self._CLICKED},
            )

    def test_pin_with_key_falls_back_to_search_results_not_ollama(self, dispatcher: MCPToolDispatcher):
        names: list[str] = []
        results = self._run_pin(dispatcher, names)

        assert names == ["news_search", "fetch_url", "fetch_url"]
        assert [r.tool_name for r in results] == ["news_search", "url_fetch"]
        assert "Search result copy." in results[1].result

    def test_pin_without_key_uses_ollama(self, dispatcher: MCPToolDispatcher, monkeypatch):
        monkeypatch.delenv("BRAVE_API_KEY", raising=False)
        names: list[str] = []
        results = self._run_pin(dispatcher, names)

        assert names == ["news_search", "fetch_url", "ollama_web_fetch"]
        assert [r.tool_name for r in results] == ["news_search", "url_fetch:ollama_fallback"]
        assert "Ollama copy" in results[1].result

    def test_web_search_without_key_skips_brave_call(self, dispatcher: MCPToolDispatcher, monkeypatch):
        monkeypatch.delenv("BRAVE_API_KEY", raising=False)
        monkeypatch.delenv("WEB_SEARCH_PROVIDER", raising=False)

        async def fake_call(session, name, arguments):
            assert name == "ollama_web_search"
            return json.dumps({
                "query": arguments["query"], "result_text": "• Ollama hit\n  body\n", "result_count": 1,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"], instruction = "latest oMLX release", context = {},
            )

        assert [c.args[1] for c in mock_call.call_args_list] == ["ollama_web_search"]
        assert results[0].tool_name == "web_search:ollama_fallback"
        assert results[0].success is True

    def test_web_search_without_key_names_missing_key_when_ollama_fails(
        self, dispatcher: MCPToolDispatcher, monkeypatch,
    ):
        monkeypatch.delenv("BRAVE_API_KEY", raising=False)
        monkeypatch.delenv("WEB_SEARCH_PROVIDER", raising=False)

        async def fake_call(session, name, arguments):
            assert name == "ollama_web_search"
            return "Error executing tool ollama_web_search: ERROR: OLLAMA_API_KEY not configured", True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"], instruction = "latest oMLX release", context = {},
            )

        r = results[0]
        assert r.success is False
        assert r.tool_name == "web_search:ollama_fallback"
        assert r.result.startswith("ERROR: BRAVE_API_KEY not configured")
        assert "OLLAMA_API_KEY not configured" in r.result


class TestChart:
    """
    Coverage for MCPToolDispatcher._run_chart and its extraction pipeline
    (_extract_chart_arguments / _run_chart_extraction_attempt) — promotes
    diag_shadow_chart_toolcall_v4_full.py's measured infer->repair->
    validate(->retry once)->dispatch pipeline to production.

    dispatcher._runtime.infer is used synchronously (same pattern the
    research loop's gate/reformulate calls already use) to produce the
    few-shot {"tool_call": ...} envelope; _call_mcp_tool is monkeypatched
    for the generate_chart dispatch itself, same as every other tool here.
    """

    _VALID_ENVELOPE = json.dumps({
        "tool_call": {
            "name": "generate_chart",
            "arguments": {
                "chart_type": "bar",
                "title":      "Fruit Inventory",
                "labels":     ["apples", "oranges"],
                "datasets":   [{"label": "Count", "data": [5, 3]}],
            },
        }
    })

    def test_successful_chart_dispatch(self, dispatcher: MCPToolDispatcher):
        dispatcher._runtime.infer.return_value = self._VALID_ENVELOPE

        async def fake_call(session, name, arguments):
            assert name == "generate_chart"
            assert arguments["chart_type"] == "bar"
            return json.dumps({
                "summary":      "Generated bar chart: Fruit Inventory",
                "png_path":     "charts/abc123.png",
                "chart_config": arguments,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["chart"],
                instruction   = "chart this: apples 5, oranges 3",
                context       = {},
            )

        assert dispatcher._runtime.infer.call_count == 1
        assert len(results) == 1
        r = results[0]
        assert r.tool_name == "chart"
        assert r.success is True
        assert r.result == "Generated bar chart: Fruit Inventory"
        assert r.artifact == {
            "png_path":     "charts/abc123.png",
            "chart_config": {
                "chart_type": "bar",
                "title":      "Fruit Inventory",
                "labels":     ["apples", "oranges"],
                "datasets":   [{"label": "Count", "data": [5, 3]}],
            },
        }

    def test_retry_recovers_from_malformed_first_attempt(self, dispatcher: MCPToolDispatcher):
        """First infer() call returns plain prose (no JSON at all — the
        classic "prose instead of null envelope" failure mode); the retry
        at _CHART_RETRY_TEMPERATURE returns a valid envelope, and that
        retry's result is final."""
        responses = iter(["Sure, here's a summary of your data.", self._VALID_ENVELOPE])
        temperatures_seen: list[float] = []

        def infer_side_effect(**kw):
            temperatures_seen.append(kw["temperature"])
            return next(responses)

        dispatcher._runtime.infer.side_effect = infer_side_effect

        async def fake_call(session, name, arguments):
            return json.dumps({
                "summary":      "Generated bar chart: Fruit Inventory",
                "png_path":     "charts/abc123.png",
                "chart_config": arguments,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["chart"],
                instruction   = "chart this: apples 5, oranges 3",
                context       = {},
            )

        assert dispatcher._runtime.infer.call_count == 2
        assert temperatures_seen == [0.0, _CHART_RETRY_TEMPERATURE]
        assert len(results) == 1
        assert results[0].success is True

    def test_full_failure_after_retry_appends_no_result(self, dispatcher: MCPToolDispatcher):
        """Both the first attempt and the retry come back malformed — per
        the accepted-failure design (claude/chart-mcp-tool-scoping.md), no
        ToolResult is appended at all, and generate_chart is never called."""
        dispatcher._runtime.infer.return_value = "Sure, here's a summary of your data."

        with patch.object(MCPToolDispatcher, "_call_mcp_tool") as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["chart"],
                instruction   = "chart this: apples 5, oranges 3",
                context       = {},
            )

        assert dispatcher._runtime.infer.call_count == 2
        mock_call.assert_not_called()
        assert results == []


class TestUnknownTool:
    """
    As of Phase 4 (ToolDispatcher deletion, 2026-07-03), an unrecognized
    tool name no longer delegates anywhere — it produces an inline error
    ToolResult, the one surviving piece of the legacy ToolDispatcher's
    "else" branch. Planner never actually routes tools_to_call to anything
    but file_op/url_fetch/web_search (see planner.py's P3/P3b), so this is
    an unreachable-in-practice defensive path.
    """

    def test_unknown_tool_returns_inline_error_result(self, dispatcher: MCPToolDispatcher):
        with patch.object(MCPToolDispatcher, "_call_mcp_tool") as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["totally_unknown_tool"],
                instruction   = "do a thing",
                context       = {},
            )

        mock_call.assert_not_called()
        assert len(results) == 1
        assert results[0].tool_name == "totally_unknown_tool"
        assert results[0].result == "ERROR: unknown tool 'totally_unknown_tool'"
        assert results[0].success is False


class TestSessionReuse:
    """
    MCP follow-up (2026-07-03): a live trace showed _call_mcp_tool opening a
    brand-new SSE session (full connect/handshake/teardown) for every single
    tool invocation, even when one dispatch() call makes several — most
    visibly a multi-query web_search. dispatch() now opens exactly one
    ClientSession per dispatch() call (via _open_session) and reuses it for
    every _call_mcp_tool() invocation made during that call.

    These two tests use their own _open_session patch (overriding the
    `dispatcher` fixture's default mock for the scope of the `with` block)
    so they can assert directly on how many times a session gets opened,
    rather than just on the fixture's fixed sentinel.
    """

    def test_one_session_per_dispatch_for_multi_query_web_search(
        self, dispatcher: MCPToolDispatcher
    ):
        open_call_count = 0

        async def fake_open_session(stack):
            nonlocal open_call_count
            open_call_count += 1
            return _FAKE_SESSION

        async def fake_call(session, name, arguments):
            assert session is _FAKE_SESSION
            return json.dumps({
                "query": arguments["query"], "result_text": f"result for {arguments['query']}",
                "result_count": 1,
            }), False

        with patch.object(MCPToolDispatcher, "_open_session", side_effect=fake_open_session), \
             patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"],
                instruction   = "ignored",
                context       = {"web_search_queries": ["q1", "q2", "q3"]},
            )

        assert open_call_count == 1
        assert len(results) == 3
        assert all(r.success is True for r in results)

    def test_one_session_per_dispatch_across_multiple_tools(
        self, dispatcher: MCPToolDispatcher
    ):
        """Same one-session guarantee when a dispatch mixes different tools,
        not just repeated queries for a single tool."""
        open_call_count = 0

        async def fake_open_session(stack):
            nonlocal open_call_count
            open_call_count += 1
            return _FAKE_SESSION

        async def fake_call(session, name, arguments):
            assert session is _FAKE_SESSION
            if name == "read_file":
                return "file content", False
            if name == "fetch_url":
                return json.dumps({
                    "url": arguments["url"], "title": "T", "author": "",
                    "date_published": "", "cleaned_text": "x", "word_count": 1,
                    "fetch_duration_ms": 1.0,
                }), False
            return json.dumps({"query": arguments["query"], "result_text": "x", "result_count": 1}), False

        with patch.object(MCPToolDispatcher, "_open_session", side_effect=fake_open_session), \
             patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["file_op", "url_fetch", "web_search"],
                instruction   = "read notes.md and fetch https://example.com",
                context       = {"file_op_action": "read", "file_op_path": "notes.md"},
            )

        assert open_call_count == 1
        assert len(results) == 3
        assert all(r.success is True for r in results)

    def test_connection_down_degrades_every_tool_call_not_just_first(
        self, dispatcher: MCPToolDispatcher
    ):
        """
        If the session can't be established at all, every tool in the
        dispatch — not just the first — must degrade the same way each tool
        already does individually (success=False, no raise), and
        _call_mcp_tool must never be reached.
        """
        async def fake_open_session_fails(stack):
            raise ConnectionRefusedError("Connection refused")

        with patch.object(MCPToolDispatcher, "_open_session", side_effect=fake_open_session_fails), \
             patch.object(MCPToolDispatcher, "_call_mcp_tool") as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["file_op", "url_fetch", "web_search"],
                instruction   = "read notes.md and fetch https://example.com",
                context       = {"file_op_action": "read", "file_op_path": "notes.md"},
            )

        mock_call.assert_not_called()
        assert len(results) == 3
        assert all(r.success is False for r in results)
        assert all("unreachable" in r.result for r in results)
        assert [r.tool_name for r in results] == ["file_op", "url_fetch", "web_search"]


class TestResearchLoop:
    """
    Coverage for MCPToolDispatcher._run_research_loop and its helpers
    (_derive_initial_query, _evaluate_pricing_gate, _reformulate_query,
    _extract_first_url). This code shipped (2026-07-16) with only the
    763-passed full-suite regression check as evidence — that confirmed
    nothing ELSE broke, not that the loop itself behaves correctly. These
    tests are that missing direct coverage.

    dispatcher._runtime is a MagicMock(spec=["infer"]) (see the `dispatcher`
    fixture) — its .infer.side_effect is set per-test to a function keyed
    off the `system` kwarg, since _evaluate_pricing_gate and
    _reformulate_query share the same mock but use different system
    prompts (_RESEARCH_GATE_SYSTEM_PROMPT vs
    _RESEARCH_REFORMULATE_SYSTEM_PROMPT) to select which one is "talking".

    _evaluate_pricing_gate/_reformulate_query are exercised both indirectly
    (via dispatch(tools_to_call=["research"], ...)) and, for the two
    fail-closed cases, directly via asyncio.run() — no pytest-asyncio
    plugin is installed in this project, so async helpers are awaited the
    same way dispatch() itself does internally (asyncio.run), not via an
    async test function.
    """

    # ------------------------------------------------------------------
    # Gate outcomes
    # ------------------------------------------------------------------

    def test_gate_passes_immediately_stops_after_one_iteration(
        self, dispatcher: MCPToolDispatcher
    ):
        """Gate says "yes" on the very first search result: one ToolResult,
        no url_fetch, no reformulate call."""
        async def fake_call(session, name, arguments):
            assert name == "web_search"
            return json.dumps({
                "query": arguments["query"],
                "result_text": "The Basic plan costs $10/month.",
                "result_count": 1,
            }), False

        def infer_side_effect(**kw):
            assert kw["system"] == _RESEARCH_GATE_SYSTEM_PROMPT, (
                "reformulate must not be called when the gate passes immediately"
            )
            return "yes"

        dispatcher._runtime.infer.side_effect = infer_side_effect

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["research"],
                instruction   = "what does the Basic plan cost",
                context       = {},
            )

        assert mock_call.call_count == 1
        assert mock_call.call_args.args[1] == "web_search"
        assert len(results) == 1
        assert results[0].tool_name == "web_search"
        assert results[0].success is True
        assert dispatcher._runtime.infer.call_count == 1

    def test_gate_fails_on_snippet_then_passes_after_fetch(
        self, dispatcher: MCPToolDispatcher
    ):
        """Search snippet is inconclusive but names a URL; fetching that URL
        and re-running the gate on the full page text passes. Both
        ToolResults are returned, no synthetic failure result."""
        gate_calls: list[str] = []

        def infer_side_effect(**kw):
            if kw["system"] == _RESEARCH_GATE_SYSTEM_PROMPT:
                gate_calls.append(kw["prompt"])
                # First gate call = search snippet (no price stated) -> "no".
                # Second gate call = fetched page text (has a price) -> "yes".
                return "yes" if len(gate_calls) == 2 else "no"
            raise AssertionError("reformulate must not be called once the gate passes")

        dispatcher._runtime.infer.side_effect = infer_side_effect

        async def fake_call(session, name, arguments):
            if name == "web_search":
                return json.dumps({
                    "query": arguments["query"],
                    "result_text": "See https://vendor.example/pricing for plan details.",
                    "result_count": 1,
                }), False
            if name == "fetch_url":
                assert arguments == {"url": "https://vendor.example/pricing"}
                return json.dumps({
                    "url": "https://vendor.example/pricing", "title": "Pricing", "author": "",
                    "date_published": "", "cleaned_text": "The Basic plan is $10 per month.",
                    "word_count": 6, "fetch_duration_ms": 2.0,
                }), False
            raise AssertionError(f"unexpected tool name {name!r}")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["research"],
                instruction   = "what does the vendor plan cost",
                context       = {},
            )

        called_tools = [c.args[1] for c in mock_call.call_args_list]
        assert called_tools == ["web_search", "fetch_url"]
        assert len(gate_calls) == 2

        assert len(results) == 2
        assert results[0].tool_name == "web_search" and results[0].success is True
        assert results[1].tool_name == "url_fetch" and results[1].success is True
        assert not any(r.tool_name == "research" for r in results)

    # ------------------------------------------------------------------
    # workflow_id (episode-browsing-ui-plan.md Phase 2) — every ToolResult
    # produced by one _run_research_loop() call shares a single correlation
    # key, read by controller_agent.py to build metadata["workflow_steps"].
    # ------------------------------------------------------------------

    def test_all_results_in_one_loop_share_the_same_workflow_id(
        self, dispatcher: MCPToolDispatcher
    ):
        gate_calls: list[str] = []

        def infer_side_effect(**kw):
            if kw["system"] == _RESEARCH_GATE_SYSTEM_PROMPT:
                gate_calls.append(kw["prompt"])
                return "yes" if len(gate_calls) == 2 else "no"
            raise AssertionError("reformulate must not be called once the gate passes")

        dispatcher._runtime.infer.side_effect = infer_side_effect

        async def fake_call(session, name, arguments):
            if name == "web_search":
                return json.dumps({
                    "query": arguments["query"],
                    "result_text": "See https://vendor.example/pricing for plan details.",
                    "result_count": 1,
                }), False
            if name == "fetch_url":
                return json.dumps({
                    "url": "https://vendor.example/pricing", "title": "Pricing", "author": "",
                    "date_published": "", "cleaned_text": "The Basic plan is $10 per month.",
                    "word_count": 6, "fetch_duration_ms": 2.0,
                }), False
            raise AssertionError(f"unexpected tool name {name!r}")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["research"],
                instruction   = "what does the vendor plan cost",
                context       = {},
            )

        assert len(results) == 2
        assert results[0].workflow_id is not None
        assert results[0].workflow_id == results[1].workflow_id

    def test_iteration_cap_synthetic_failure_carries_same_workflow_id(
        self, dispatcher: MCPToolDispatcher
    ):
        def infer_side_effect(**kw):
            if kw["system"] == _RESEARCH_GATE_SYSTEM_PROMPT:
                return "no"
            return "reformulated query"

        dispatcher._runtime.infer.side_effect = infer_side_effect

        async def fake_call(session, name, arguments):
            assert name == "web_search"
            return json.dumps({
                "query": arguments["query"], "result_text": "no price here", "result_count": 1,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["research"],
                instruction   = "what does it cost",
                context       = {},
            )

        assert results[-1].tool_name == "research" and results[-1].success is False
        workflow_ids = {r.workflow_id for r in results}
        assert len(workflow_ids) == 1
        assert None not in workflow_ids

    def test_two_separate_dispatches_get_different_workflow_ids(
        self, dispatcher: MCPToolDispatcher
    ):
        def infer_side_effect(**kw):
            return "yes"

        dispatcher._runtime.infer.side_effect = infer_side_effect

        async def fake_call(session, name, arguments):
            return json.dumps({
                "query": arguments["query"], "result_text": "$10/month.", "result_count": 1,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results_a = dispatcher.dispatch(
                tools_to_call=["research"], instruction="cost of plan a", context={},
            )
            results_b = dispatcher.dispatch(
                tools_to_call=["research"], instruction="cost of plan b", context={},
            )

        assert results_a[0].workflow_id != results_b[0].workflow_id

    def test_web_search_tool_call_never_carries_a_workflow_id(
        self, dispatcher: MCPToolDispatcher
    ):
        """workflow_id is a research-loop-only correlation key — a plain
        "web_search" tool call (not routed through the loop) must not have
        one, so controller_agent.py's workflow_id extraction never
        mistakes an ordinary search for a workflow."""
        async def fake_call(session, name, arguments):
            return json.dumps({
                "query": arguments["query"], "result_text": "some text", "result_count": 1,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["web_search"],
                instruction   = "tell me about zebras",
                context       = {},
            )

        assert results[0].workflow_id is None

    # ------------------------------------------------------------------
    # Loop termination: iteration cap and repeat-guard
    # ------------------------------------------------------------------

    def test_iteration_cap_appends_synthetic_research_failure(
        self, dispatcher: MCPToolDispatcher
    ):
        """Gate always says "no" and reformulate keeps returning a fresh
        query — the loop must stop at _MAX_RESEARCH_ITERATIONS web_search
        calls and append a trailing tool_name="research" success=False
        ToolResult (the piece controller_agent.py's Step 3b depends on)."""
        reformulate_count = 0

        def infer_side_effect(**kw):
            nonlocal reformulate_count
            if kw["system"] == _RESEARCH_GATE_SYSTEM_PROMPT:
                return "no"
            if kw["system"] == _RESEARCH_REFORMULATE_SYSTEM_PROMPT:
                reformulate_count += 1
                return f"reformulated query {reformulate_count}"
            raise AssertionError(f"unexpected system prompt {kw['system']!r}")

        dispatcher._runtime.infer.side_effect = infer_side_effect

        async def fake_call(session, name, arguments):
            assert name == "web_search"
            return json.dumps({
                "query": arguments["query"],
                "result_text": "No pricing information available here.",
                "result_count": 1,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["research"],
                instruction   = "vendor plan cost",
                context       = {},
            )

        assert mock_call.call_count == _MAX_RESEARCH_ITERATIONS
        assert len(results) == _MAX_RESEARCH_ITERATIONS + 1
        assert all(
            r.tool_name == "web_search" and r.success is True
            for r in results[:_MAX_RESEARCH_ITERATIONS]
        )

        synthetic = results[-1]
        assert synthetic.tool_name == "research"
        assert synthetic.success is False
        assert synthetic.result.startswith("ERROR:")

    def test_repeat_guard_stops_before_iteration_cap(
        self, dispatcher: MCPToolDispatcher
    ):
        """Reformulate degenerates to a query already tried — the loop must
        stop immediately rather than spend another round-trip, and the
        synthetic trailing failure result is still appended."""
        def infer_side_effect(**kw):
            if kw["system"] == _RESEARCH_GATE_SYSTEM_PROMPT:
                return "no"
            if kw["system"] == _RESEARCH_REFORMULATE_SYSTEM_PROMPT:
                # Same as the derived initial query for instruction below ->
                # guaranteed repeat after the first iteration.
                return "vendor plan cost"
            raise AssertionError(f"unexpected system prompt {kw['system']!r}")

        dispatcher._runtime.infer.side_effect = infer_side_effect

        async def fake_call(session, name, arguments):
            assert name == "web_search"
            return json.dumps({
                "query": arguments["query"],
                "result_text": "No pricing information available here.",
                "result_count": 1,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["research"],
                instruction   = "vendor plan cost",
                context       = {},
            )

        assert mock_call.call_count == 1
        assert mock_call.call_count < _MAX_RESEARCH_ITERATIONS

        assert len(results) == 2
        assert results[0].tool_name == "web_search" and results[0].success is True
        synthetic = results[-1]
        assert synthetic.tool_name == "research"
        assert synthetic.success is False
        assert synthetic.result.startswith("ERROR:")

    # ------------------------------------------------------------------
    # Connectivity failure: no synthetic result appended
    # ------------------------------------------------------------------

    def test_connectivity_failure_stops_immediately_without_synthetic_result(
        self, dispatcher: MCPToolDispatcher
    ):
        """A search/fetch call itself failing (provider/connectivity error)
        already looks like a plain web_search failure to Step 3b's existing
        `r.tool_name == "web_search" and not r.success` clause — the loop
        must stop after this first iteration and must NOT also append the
        synthetic tool_name="research" result (that's reserved for the
        "every call succeeded but no pricing was found" case)."""
        async def fake_call(session, name, arguments):
            raise ConnectionRefusedError("Connection refused")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["research"],
                instruction   = "vendor plan cost",
                context       = {},
            )

        assert mock_call.call_count == 1
        assert len(results) == 1
        assert results[0].tool_name == "web_search"
        assert results[0].success is False
        assert "unreachable" in results[0].result
        assert not any(r.tool_name == "research" for r in results)
        dispatcher._runtime.infer.assert_not_called()

    # ------------------------------------------------------------------
    # Fail-closed behavior of the gate/reformulate helpers themselves
    # ------------------------------------------------------------------

    def test_evaluate_pricing_gate_fails_closed_on_infer_error(
        self, dispatcher: MCPToolDispatcher
    ):
        """A raising runtime.infer() must not propagate out of
        _evaluate_pricing_gate — it's treated as "no" (fail-closed), per
        the method's own docstring."""
        dispatcher._runtime.infer.side_effect = RuntimeError("model unavailable")

        result = asyncio.run(
            dispatcher._evaluate_pricing_gate(
                "what does the Basic plan cost", "The Basic plan costs $10/month."
            )
        )
        assert result is False

    # ------------------------------------------------------------------
    # Relevance-aware gate (2026-07-20 fix) — _evaluate_pricing_gate now
    # takes `instruction` alongside `text` so it can judge whether the text
    # answers THIS question, not just whether pricing-shaped content is
    # present anywhere. See diagnostics/reports/
    # research_loop_qa_assessment_2026-07-20.md for the false-positive
    # pattern this closes (e.g. gate-passing on a different product/tier's
    # price, or on content that never actually states the requested fact).
    # ------------------------------------------------------------------

    def test_evaluate_pricing_gate_prompt_includes_original_question(
        self, dispatcher: MCPToolDispatcher
    ):
        """Structural check that the original question is actually threaded
        into the classifier prompt alongside the candidate text — the crux
        of this fix, since the classifier can only be relevance-aware if it
        can see what was asked."""
        captured: dict = {}

        def infer_side_effect(**kw):
            captured.update(kw)
            return "yes"

        dispatcher._runtime.infer.side_effect = infer_side_effect

        asyncio.run(
            dispatcher._evaluate_pricing_gate(
                "What does GitHub Copilot Individual cost per month?",
                "1 AI credit = $0.01 USD. No monthly plan price stated.",
            )
        )

        assert "What does GitHub Copilot Individual cost per month?" in captured["prompt"]
        assert "1 AI credit = $0.01 USD" in captured["prompt"]

    def test_loop_exhausts_on_wrong_tier_content_instead_of_false_positive(
        self, dispatcher: MCPToolDispatcher
    ):
        """The false-positive case from the QA pass: every search result
        found a real price, but for the WRONG tier/product relative to what
        was asked (here: "Enterprise" asked, only "Starter"/"Pro" prices
        found). A relevance-aware gate must say "no" throughout, and the
        loop should exhaust honestly rather than gate-pass on a
        wrong-but-confident-looking answer."""
        call_n = 0

        def infer_side_effect(**kw):
            nonlocal call_n
            if kw["system"] == _RESEARCH_GATE_SYSTEM_PROMPT:
                assert "exact enterprise contract price" in kw["prompt"]
                return "no"  # wrong tier every time — never the Enterprise price asked for
            if kw["system"] == _RESEARCH_REFORMULATE_SYSTEM_PROMPT:
                call_n += 1
                return f"reformulated query {call_n}"
            raise AssertionError(f"unexpected system prompt {kw['system']!r}")

        dispatcher._runtime.infer.side_effect = infer_side_effect

        async def fake_call(session, name, arguments):
            assert name == "web_search"
            return json.dumps({
                "query": arguments["query"],
                "result_text": "Starter plan: $25/user/month. Pro Suite: $100/user/month.",
                "result_count": 1,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["research"],
                instruction   = "What is the exact enterprise contract price for Salesforce?",
                context       = {},
            )

        assert mock_call.call_count == _MAX_RESEARCH_ITERATIONS
        synthetic = results[-1]
        assert synthetic.tool_name == "research"
        assert synthetic.success is False
        assert "exhausted" in synthetic.result

    def test_loop_gate_passes_when_text_answers_the_specific_tier_asked(
        self, dispatcher: MCPToolDispatcher
    ):
        """Same shape as the wrong-tier case above, but the search result
        this time names the SPECIFIC tier asked about — confirms the
        signature change didn't break the ordinary passing path."""
        def infer_side_effect(**kw):
            assert kw["system"] == _RESEARCH_GATE_SYSTEM_PROMPT
            assert "Enterprise" in kw["prompt"]
            return "yes"

        dispatcher._runtime.infer.side_effect = infer_side_effect

        async def fake_call(session, name, arguments):
            assert name == "web_search"
            return json.dumps({
                "query": arguments["query"],
                "result_text": "Enterprise plan: $175/user/month.",
                "result_count": 1,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["research"],
                instruction   = "What does the Enterprise plan cost?",
                context       = {},
            )

        assert mock_call.call_count == 1
        assert len(results) == 1
        assert results[0].success is True

    def test_reformulate_failure_falls_through_to_repeat_guard(
        self, dispatcher: MCPToolDispatcher
    ):
        """_reformulate_query's own except-clause falls back to `tried[-1]`
        on a raising infer() call — that guaranteed repeat should trip the
        repeat-guard and stop the loop cleanly, not propagate the
        exception out of dispatch()."""
        def infer_side_effect(**kw):
            if kw["system"] == _RESEARCH_GATE_SYSTEM_PROMPT:
                return "no"
            if kw["system"] == _RESEARCH_REFORMULATE_SYSTEM_PROMPT:
                raise RuntimeError("model unavailable")
            raise AssertionError(f"unexpected system prompt {kw['system']!r}")

        dispatcher._runtime.infer.side_effect = infer_side_effect

        async def fake_call(session, name, arguments):
            assert name == "web_search"
            return json.dumps({
                "query": arguments["query"],
                "result_text": "No pricing information available here.",
                "result_count": 1,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call) as mock_call:
            results = dispatcher.dispatch(
                tools_to_call = ["research"],
                instruction   = "vendor plan cost",
                context       = {},
            )

        assert mock_call.call_count == 1
        assert mock_call.call_count < _MAX_RESEARCH_ITERATIONS
        assert len(results) == 2
        synthetic = results[-1]
        assert synthetic.tool_name == "research"
        assert synthetic.success is False

    # ------------------------------------------------------------------
    # Classifier timeout override (2026-07-17)
    # ------------------------------------------------------------------
    #
    # Live testing showed a gate-check call (max_tokens=10) stall for the
    # full 60s default timeout on a cloud-model-side hang — confirmed not a
    # local issue since Ollama daemon health-check polling stayed healthy
    # throughout. _evaluate_pricing_gate/_reformulate_query now pass
    # timeout=_RESEARCH_CLASSIFIER_TIMEOUT (15.0) instead of relying on the
    # runtime's default, so a stuck classifier call fails fast and lets the
    # loop reformulate/exhaust rather than burning a full minute per stall.

    def test_evaluate_pricing_gate_passes_research_classifier_timeout(
        self, dispatcher: MCPToolDispatcher
    ):
        dispatcher._runtime.infer.return_value = "no"

        asyncio.run(
            dispatcher._evaluate_pricing_gate("some question", "some search result text")
        )

        assert dispatcher._runtime.infer.call_args.kwargs["timeout"] == _RESEARCH_CLASSIFIER_TIMEOUT

    def test_reformulate_query_passes_research_classifier_timeout(
        self, dispatcher: MCPToolDispatcher
    ):
        dispatcher._runtime.infer.return_value = "a reformulated query"

        asyncio.run(dispatcher._reformulate_query("original instruction", ["tried one"]))

        assert dispatcher._runtime.infer.call_args.kwargs["timeout"] == _RESEARCH_CLASSIFIER_TIMEOUT

    # ------------------------------------------------------------------
    # dispatch() routing
    # ------------------------------------------------------------------

    def test_dispatch_routes_research_tool_to_the_loop(
        self, dispatcher: MCPToolDispatcher
    ):
        """tools_to_call=["research"] must reach _run_research_loop, not the
        "unknown tool" inline-error branch — mirrors how the file already
        proves the file_op/url_fetch/web_search branches route correctly."""
        captured: dict = {}

        async def fake_loop(session, connect_error, instruction, context):
            captured["instruction"] = instruction
            captured["context"] = context
            return [ToolResult(
                tool_name  = "web_search",
                parameters = "",
                result     = "stubbed research result",
                success    = True,
            )]

        with patch.object(MCPToolDispatcher, "_run_research_loop", side_effect=fake_loop):
            results = dispatcher.dispatch(
                tools_to_call = ["research"],
                instruction   = "what does the vendor plan cost",
                context       = {"web_search_queries": ["vendor plan pricing"]},
            )

        assert captured["instruction"] == "what does the vendor plan cost"
        assert captured["context"] == {"web_search_queries": ["vendor plan pricing"]}
        assert len(results) == 1
        assert results[0].result == "stubbed research result"

    # ------------------------------------------------------------------
    # _derive_initial_query
    # ------------------------------------------------------------------

    def test_derive_initial_query_uses_explicit_queries_first_element(
        self, dispatcher: MCPToolDispatcher
    ):
        result = dispatcher._derive_initial_query(
            "this instruction text is ignored",
            {"web_search_queries": ["explicit query one", "explicit query two"]},
        )
        assert result == "explicit query one"

    def test_derive_initial_query_falls_back_to_filler_stripped_instruction(
        self, dispatcher: MCPToolDispatcher
    ):
        """Same resolution _run_web_search uses (test_query_derived_from_
        instruction_strips_filler in TestWebSearch) — "research" and
        "web_search" must behave identically on turn one."""
        result = dispatcher._derive_initial_query(
            "what is the latest oMLX release", {}
        )
        assert result == "latest oMLX release"

    # ------------------------------------------------------------------
    # _extract_first_url — 2026-07-16 regression
    # ------------------------------------------------------------------
    #
    # Live research loop run confirmed _URL_RE captured the trailing "]"
    # from mcp_server/web_search.py's result formatting
    # (f"• {title}\n  {body}\n  [{url}]") — every URL is wrapped in
    # literal [...] — producing ".../apple]" and a 404 on url_fetch.
    # _URL_RE now excludes ]/) from the match itself, and
    # _extract_first_url additionally rstrips trailing sentence
    # punctuation (".,;:") as a second, cheap layer of defense.

    def test_extract_first_url_strips_trailing_bracket(
        self, dispatcher: MCPToolDispatcher
    ):
        text = "• Apple iPhone pricing\n  Compare plans and pricing.\n  [https://www.t-mobile.com/cell-phones/brand/apple]"
        url = dispatcher._extract_first_url(text, exclude=set())
        assert url == "https://www.t-mobile.com/cell-phones/brand/apple"

    def test_extract_first_url_strips_trailing_paren(
        self, dispatcher: MCPToolDispatcher
    ):
        text = "See the pricing page (https://vendor.example/pricing) for details."
        url = dispatcher._extract_first_url(text, exclude=set())
        assert url == "https://vendor.example/pricing"

    def test_extract_first_url_strips_trailing_sentence_punctuation(
        self, dispatcher: MCPToolDispatcher
    ):
        """Not bracket-wrapped — a URL sitting at the end of a sentence,
        e.g. from a differently-formatted future source. Covered by
        _extract_first_url's rstrip(".,;:"), not by _URL_RE itself."""
        text = "Full pricing details are available at https://vendor.example/pricing."
        url = dispatcher._extract_first_url(text, exclude=set())
        assert url == "https://vendor.example/pricing"

    def test_extract_first_url_unwrapped_url_unaffected(
        self, dispatcher: MCPToolDispatcher
    ):
        """A normal, unwrapped URL with no trailing punctuation must come
        back exactly as it appears — the fix must not over-trim."""
        text = "Direct link: https://vendor.example/pricing/plans/v2"
        url = dispatcher._extract_first_url(text, exclude=set())
        assert url == "https://vendor.example/pricing/plans/v2"
