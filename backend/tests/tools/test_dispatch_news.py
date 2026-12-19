"""
MCPToolDispatcher news_search: query derivation, relevance, Brave fallback
and fetching a pinned Live Feed article.

Split out of test_mcp_tool_dispatcher.py on 2026-12-18 (test consolidation, Phase D).
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from localist.mcp_tool_dispatcher import MCPToolDispatcher

# dispatcher and the autouse _search_key_saved are fixtures: importing them
# registers them for this file only.
from tests.tools.dispatch_support import (  # noqa: F401
    _search_key_saved,
    dispatcher,
    _fetch_url_ok,
)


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
    tools/test_mcp_integration.py.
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
        ("What is CNBC reporting about Nvidia?", "Nvidia"),     # Phase I: cnbc.com is the domain filter
        ("What does CNBC have on Nvidia?", "Nvidia"),
        ("What is Semafor reporting about Nvidia?", "Semafor Nvidia"),   # not in OUTLETS: name stays
        ("Find news about the Skillworld launch", "Skillworld launch"),
        ('Tell me more about this news story: "Chipotle moves away from nonstick grills"',
         "Chipotle moves away from nonstick grills"),
        # Phase H (2026-12-19): "today's" with either apostrophe, or "todays",
        # is framing, not the topic. "live" stays: it can be a name.
        ("today's news on the Fed", "Fed"),
        ("what are today’s headlines about Tesla", "Tesla"),
        ("todays headlines about Tesla", "Tesla"),
        ("What are today’s Live US top headlines?", "Live US"),
        ("Live Nation news", "Live Nation"),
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
