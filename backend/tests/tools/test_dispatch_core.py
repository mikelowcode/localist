"""
MCPToolDispatcher core: file_op, read_image / OCR routing, chart, unknown tools, session reuse.

Covers:
  - file_op success path: MCP tool call succeeds, ToolResult.success=True
  - file_op error path (tool-level isError): ToolResult.success is explicitly
    set to False.
  - file_op connection failure (MCP server unreachable): graceful
    ToolResult(success=False), never raises.
  - An unrecognized tool name returns an inline error ToolResult
    (success=False) without calling the MCP server at all.
  - One MCP session reused across the tool calls of a dispatch.

Split out of test_mcp_tool_dispatcher.py on 2026-12-18 (test consolidation, Phase D).
"""

from __future__ import annotations

import json
from unittest.mock import patch

from localist.mcp_tool_dispatcher import MCPToolDispatcher, _CHART_RETRY_TEMPERATURE

# dispatcher and the autouse _search_key_saved are fixtures: importing them
# registers them for this file only.
from tests.tools.dispatch_support import (  # noqa: F401
    _search_key_saved,
    dispatcher,
    _FAKE_SESSION,
)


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

    def test_omlx_url_replaces_the_ollama_url(self, dispatcher: MCPToolDispatcher):
        _, seen = self._dispatch(dispatcher, {
            "ocr_file_path": "img.png", "ocr_mime_type": "image/png",
            "image_describe_model": "gemma-4-12B", "omlx_url": "http://localhost:8000",
            "ollama_url": "http://localhost:12345",
        })
        assert seen["arguments"] == {
            "path": "img.png", "mime_type": "image/png",
            "describe_model": "gemma-4-12B", "omlx_url": "http://localhost:8000",
        }

    def test_omlx_url_is_sent_without_a_describe_model(self, dispatcher: MCPToolDispatcher):
        _, seen = self._dispatch(dispatcher, {
            "ocr_file_path": "img.png", "ocr_mime_type": "image/png",
            "image_describe_model": "", "omlx_url": "http://localhost:8000",
        })
        assert seen["arguments"] == {
            "path": "img.png", "mime_type": "image/png", "omlx_url": "http://localhost:8000",
        }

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
