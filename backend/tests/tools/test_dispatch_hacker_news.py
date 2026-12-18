"""
MCPToolDispatcher hacker_news_search: query derivation, pinned stories and
the relevance gate.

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
)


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
