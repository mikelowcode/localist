"""
MCPToolDispatcher web tools: url_fetch (and its Ollama / search fallbacks),
web_search (provider branching), search-result enrichment, and the pin / search-key gate.

Covers:
  - url_fetch: URL found (instruction regex or context override) success
    path, no-URL-found degraded path, tool-level error normalized via
    _normalize_mcp_error_text(), and connection-failure graceful degradation.
  - web_search: query resolution (explicit web_search_queries vs. derived
    from instruction), the 3-query cap, missing-API-key -> success=False
    (the ControllerAgent-level proof that this fires Step 3b's corpus
    fallback lives in tools/test_mcp_integration.py), and connection-failure
    graceful degradation.

Split out of test_mcp_tool_dispatcher.py on 2026-12-18 (test consolidation, Phase D).
"""

from __future__ import annotations

import asyncio
import json
import os
from unittest.mock import patch

import pytest

from localist.mcp_tool_dispatcher import (
    MCPToolDispatcher,
    _ENRICH_EXCERPT_CHARS,
    _ENRICH_MAX_ATTEMPTS,
    _format_fetch_result_text,
    _web_search_query_from,
)

# dispatcher and the autouse _search_key_saved are fixtures: importing them
# registers them for this file only.
from tests.tools.dispatch_support import (  # noqa: F401
    _search_key_saved,
    dispatcher,
    _FAKE_SESSION,
    _fetch_url_ok,
)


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

    @pytest.mark.parametrize("instruction, expected", [
        # 2026-12-20: the whole "more details on …" sentence was searched.
        ("Search for more details on the cyber security company Tracebit.",
         "cyber security company Tracebit"),
        ("look up more information about Canberra", "Canberra"),
        ("Do a web search for Canberra landmarks", "Canberra landmarks"),
        ("search for more", "more"),
        ("What is the capital of France?", "capital of France?"),
    ])
    def test_query_drops_more_details_lead(self, instruction, expected):
        assert _web_search_query_from(instruction) == expected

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
        in tools/test_mcp_integration.py's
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
