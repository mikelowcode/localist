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
        # 2026-12-20: searched "Summarize the comments on Tell : Opus 5.5 …".
        ("Summarize the comments on Tell HN: Opus 5.5 refuses biology-adjacent code",
         "Tell HN: Opus 5.5 refuses biology-adjacent code"),
        ("Summarize the comments on Block Anthropic traffic from your websites",
         "Block Anthropic traffic from your websites"),
        ("summarize the top comments about SQLite on hacker news", "SQLite"),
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


# ── Discussion links and stories with comments (Phase E of
#    PLAN_followups_and_history.md, the 2026-12-19 DMG test) ────────────────

def _hn_story(title: str, url: str, item: int, comments: int, extra: str = "") -> str:
    return (
        f"• {title} — Hacker News\n  \n  [{url}]\n  1 points · {comments} comments\n"
        f"  Discussion: https://news.ycombinator.com/item?id={item}{extra}"
    )


def _hn_result(*blocks: str) -> str:
    return json.dumps({"query": "q", "result_count": len(blocks), "is_miss": False,
                       "result_text": "\n\n".join(blocks)})


_GRANTS = _hn_story(
    "Anthropic offers $100M in grants to help test biology 'conjectures'",
    "https://techxplore.com/news/2026-12-anthropic-million-grants-hundreds-biology.html", 50949586, 0,
)
_NYT = _hn_story(
    "Anthropic Releases a Trove of Hypotheses in Biology, Generated by A.I",
    "https://www.nytimes.com/2026/12/17/science/anthropic-conjectures-biology-ai.html", 50943890, 3,
)
_OFF = _hn_story(
    "Did Anthropic's A.I. Really Make a Scientific Discovery on Its Own?", "https://e.com/d", 49870911, 4,
)


class TestHackerNewsDiscussion:

    def _run(self, dispatcher, instruction, responder):
        calls: list[dict] = []

        async def fake_call(session, name, arguments):
            calls.append(dict(arguments))
            return responder(arguments), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call=["hacker_news_search"], instruction=instruction, context={},
            )
        return results[0], calls

    def test_no_comments_finds_the_discussed_submission(self, dispatcher):
        """12:2x: the 0-comment techxplore story was presented as "the Hacker
        News discussion"; item 50943890 (3 comments) is what people discussed."""
        def responder(args):
            if args.get("story_id") == "50943890":
                return _hn_result(_NYT + "\n  Top comments:\n  • alice: Interesting set of conjectures.")
            if args["query"] == "Anthropic biology":
                return _hn_result(_OFF, _NYT)
            return _hn_result(_GRANTS)

        result, calls = self._run(dispatcher, "Find the Hacker News discussion about Anthropic's biology grants.", responder)
        assert [c["query"] for c in calls[:2]] == ["Anthropic's biology grants", "Anthropic biology"]
        assert calls[2] == {"query": "Anthropic Releases a Trove of Hypotheses in Biology, Generated by A.I",
                            "story_id": "50943890"}
        assert result.success
        text = result.result
        assert text.startswith('(Each story\'s "Discussion:" link is its Hacker News comment thread')
        assert ("(The closest match, \"Anthropic offers $100M in grants to help test biology 'conjectures'\", "
                "has no comments on Hacker News.") in text
        assert "item?id=50943890" in text
        assert "item?id=50949586" not in text and "techxplore" not in text   # title only, no link
        assert "alice: Interesting set of conjectures." in text
        assert "Scientific Discovery" not in text        # off-subject title, not a stand-in
        assert "discussion_retry='Anthropic biology'" in result.parameters

    def test_stories_with_comments_come_first_without_retry(self, dispatcher):
        result, calls = self._run(
            dispatcher, "What are the comments on the Anthropic biology story on Hacker News?",
            lambda args: _hn_result(_GRANTS, _NYT),
        )
        assert len(calls) == 1
        assert result.result.index("item?id=50943890") < result.result.index("item?id=50949586")

    def test_nothing_better_keeps_the_original(self, dispatcher):
        result, calls = self._run(
            dispatcher, "Find the Hacker News discussion about Anthropic's biology grants.",
            lambda args: _hn_result(_GRANTS),
        )
        assert [c["query"] for c in calls] == ["Anthropic's biology grants", "Anthropic biology", "Anthropic grants"]
        assert "item?id=50949586" in result.result
        assert "has no comments on Hacker News. The discussion" not in result.result

    def test_plain_search_unchanged(self, dispatcher):
        result, calls = self._run(
            dispatcher, "Find the Hacker News post about Anthropic's biology grants.",
            lambda args: _hn_result(_GRANTS),
        )
        assert len(calls) == 1
        assert not result.result.startswith("(Each story")

    @pytest.mark.parametrize("query, expected", [
        ("Anthropic's biology grants", ["Anthropic biology", "Anthropic grants"]),
        ("Skillworld", []),
        ("Rust Python", []),                       # names only: nothing to drop
    ])
    def test_narrower_queries_never_drop_a_name(self, query, expected):
        from localist.mcp_tool_dispatcher import _hn_discussion_queries
        assert _hn_discussion_queries(query) == expected
