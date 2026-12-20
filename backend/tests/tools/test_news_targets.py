"""
Targeted news requests (PLAN_tool_fetch_targeting.md, Phase F, 2026-12-18):
top headlines → NewsAPI /v2/top-headlines; a named outlet → /v2/everything
with domains=, its front page on a miss; Brave gets a sensible query.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock, patch

import pytest

from localist.mcp_server import news_search as news_mod
from localist.mcp_tool_dispatcher import MCPToolDispatcher
from localist.news_targets import find_outlet, is_daily_brief_request, news_request_shape

_FAKE_SESSION = object()


def _shape(instruction):
    return news_request_shape(instruction, MCPToolDispatcher._derive_news_query(instruction, {}))


class TestShape:

    @pytest.mark.parametrize("instruction, category", [
        ("I want you to get live top headlines in the US right now.", None),   # 2026-12-18
        ("get me the top headlines", None),
        ("What's the latest news?", None),
        ("top tech headlines", "technology"),
        ("what's the latest tech news", "technology"),
        ("Tell me the biggest business stories right now", "business"),
        ("any sports headlines today?", "sports"),
        # Phase H (2026-12-19 DMG test): "today's" left an "s" behind that
        # counted as a topic, so these went to a plain /everything search.
        ("What are today’s Live US top headlines?", None),
        ("What are today's Live US top headlines?", None),
        ("What are todays top tech headlines?", "technology"),
        ("What are today's top headlines?", None),
        ("todays top headlines", None),
        ("today's top business news", "business"),
        ("What’s the latest news?", None),
    ])
    def test_top_headlines(self, instruction, category):
        shape = _shape(instruction)
        assert shape.top_headlines is True
        assert shape.country == "us"
        assert shape.category == category
        assert shape.query == ""

    @pytest.mark.parametrize("instruction, domains, query", [
        ("What top stories is TechCrunch running right now?", "techcrunch.com", ""),   # 2026-12-18
        ("What is CNBC reporting about Nvidia?", "cnbc.com", "Nvidia"),
        ("top stories on the BBC", "bbc.co.uk,bbc.com", ""),
        ("What's on the front page of the New York Times?", "nytimes.com", ""),
        ("What is Wired running?", "wired.com", ""),
        ("What are today’s top stories on CNBC?", "cnbc.com", ""),
        # Phase I (2026-12-19 DMG test): "have/got … on" is outlet wording too.
        ("What does CNBC have on Nvidia?", "cnbc.com", "Nvidia"),
        ("Does Reuters have anything new about the Fed?", "reuters.com", "Fed"),
        ("What has the Washington Post got on the election?", "washingtonpost.com", "election"),
        ("What does The Verge have on the Switch 2?", "theverge.com", "Switch 2"),
        ("any Reuters news on the Fed rate decision", "reuters.com", "Fed rate decision"),
    ])
    def test_outlet(self, instruction, domains, query):
        shape = _shape(instruction)
        assert shape.domains == domains
        assert shape.query == query
        assert shape.top_headlines is False

    @pytest.mark.parametrize("instruction, query", [
        ("latest news on the Fed rate decision", "Fed rate decision"),
        ("what are the headlines on the Fed today", "Fed"),
        ("top headlines in the UK", "UK"),            # top-headlines only covers the US
        ("news about wired earbuds", "wired earbuds"),  # lowercase "wired" isn't the outlet
        ("Chipotle news", "Chipotle"),
        ("today's news on the Fed", "Fed"),                # a topic keeps it plain
        ("what are today’s headlines about Tesla", "Tesla"),
    ])
    def test_plain(self, instruction, query):
        shape = _shape(instruction)
        assert (shape.top_headlines, shape.domains, shape.query) == (False, None, query)

    # PLAN_news_brief_and_followups.md, Phase A: one key phrase asks for the brief.
    @pytest.mark.parametrize("instruction", [
        "daily news brief",
        "Daily News Brief",
        "Daily news brief.",
        "Give me my daily news brief, please",
        "Can you fetch my daily news brief?",
        "I'd like the daily news brief",
        "What’s in today’s daily news brief?",
    ])
    def test_daily_news_brief(self, instruction):
        shape = _shape(instruction)
        assert shape.brief is True
        assert (shape.top_headlines, shape.country, shape.query) == (True, "us", "")

    @pytest.mark.parametrize("instruction", [
        "daily news brief on Nvidia",                    # a topic
        "How do I change my daily news brief topics?",   # about the feature
        "What are today's top headlines?",
        "daily news",
        "brief me on the news",
    ])
    def test_not_the_daily_news_brief(self, instruction):
        assert is_daily_brief_request(instruction) is False
        assert _shape(instruction).brief is False

    def test_daily_news_brief_with_a_topic_searches_the_topic(self):
        assert _shape("daily news brief on Nvidia").query == "Nvidia"

    def test_fallback_queries(self):
        assert _shape("What top stories is TechCrunch running right now?").fallback_query == "TechCrunch"
        assert _shape("What is CNBC reporting about Nvidia?").fallback_query == "CNBC Nvidia"
        assert _shape("top tech headlines").fallback_query == "top technology news headlines today US"

    def test_outlet_names_are_whole_words(self):
        assert find_outlet("the NPR app") is not None
        assert find_outlet("unprecedented") is None
        assert find_outlet("the cnn-style layout") is None
        assert find_outlet("a guardianship case") is None


# ── Dispatcher ───────────────────────────────────────────────────────────────

@pytest.fixture()
def dispatcher(tmp_path, monkeypatch):
    monkeypatch.setenv("SEARCH_PROVIDER", "brave")
    monkeypatch.setenv("BRAVE_API_KEY", "test-placeholder")
    d = MCPToolDispatcher(runtime=MagicMock(spec=["infer"]), project_root=tmp_path)
    with patch.object(MCPToolDispatcher, "_open_session", return_value=_FAKE_SESSION):
        yield d


def _miss(arguments):
    return json.dumps({"query": arguments.get("query", ""), "result_text": "", "result_count": 0, "is_miss": True}), False


def _run(dispatcher, instruction, handler):
    calls: list[tuple[str, dict]] = []

    async def fake_call(session, name, arguments):
        calls.append((name, dict(arguments)))
        return handler(name, arguments)

    with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
        results = dispatcher.dispatch(tools_to_call=["news_search"], instruction=instruction, context={})
    return results, calls


class TestDispatcher:

    def test_top_headlines_args(self, dispatcher):
        _, calls = _run(dispatcher, "I want you to get live top headlines in the US right now.",
                        lambda n, a: _miss(a) if n == "news_search" else _miss(a))
        assert calls[0] == ("news_search", {"query": "", "top_headlines": True, "country": "us"})

    def test_daily_news_brief_ignores_earlier_stories(self, dispatcher, monkeypatch):
        monkeypatch.setattr(
            dispatcher, "_earlier_story_ref",
            lambda *a: {"title": "Old story", "url": "https://example.com/old"},
        )
        _, calls = _run(dispatcher, "Daily news brief", lambda n, a: _miss(a))
        assert calls[0][0] == "news_digest"
        assert all("Old story" not in str(args) for _, args in calls)

    def test_top_headlines_results_not_relevance_checked(self, dispatcher):
        def handler(name, args):
            if name == "news_search":
                return json.dumps({"query": "", "result_count": 1, "is_miss": False,
                    "result_text": "• Iran attacks tankers — Reuters — 2026-12-18\n  x\n  [https://reuters.com/a]"}), False
            return json.dumps({"error": "skip"}), True
        results, _ = _run(dispatcher, "get me the top headlines", handler)
        assert results[0].success is True

    def test_outlet_args(self, dispatcher):
        _, calls = _run(dispatcher, "What top stories is TechCrunch running right now?", lambda n, a: _miss(a))
        assert calls[0] == ("news_search", {"query": "", "domains": "techcrunch.com"})

    def test_outlet_miss_searches_web_with_outlet_name(self, dispatcher):
        def handler(name, args):
            if name == "news_search":
                return _miss(args)
            if name == "web_search":
                return json.dumps({"query": args["query"], "result_count": 1, "is_miss": False,
                    "result_text": "• TechCrunch | Startup News — techcrunch.com\n  Mistral takes aim\n  [https://techcrunch.com/]"}), False
            return "Error executing tool fetch_url: ERROR: skip", True
        results, calls = _run(dispatcher, "What top stories is TechCrunch running right now?", handler)
        web = [c for c in calls if c[0] == "web_search"]
        assert web[0][1]["query"] == "TechCrunch"
        assert any(r.tool_name == "news_search:brave_fallback" and r.success for r in results)
        assert all(r.tool_name != "news_search:outlet_page" for r in results)

    def test_front_page_is_last_resort_and_needs_real_text(self, dispatcher):
        def handler(name, args, words):
            if name == "news_search":
                return _miss(args)
            if name == "web_search":
                return json.dumps({"query": args["query"], "result_text": "", "result_count": 0, "is_miss": True}), False
            if name == "fetch_url" and args["url"] == "https://techcrunch.com/":
                return json.dumps({
                    "url": args["url"], "title": "TechCrunch", "cleaned_text": "Story. " * words,
                    "word_count": words, "status_code": 200,
                }), False
            return "Error executing tool fetch_url: ERROR: skip", True

        results, _ = _run(dispatcher, "What top stories is TechCrunch running right now?",
                          lambda n, a: handler(n, a, 200))
        page = results[-1]
        assert page.tool_name == "news_search:outlet_page"
        assert page.result.startswith("TechCrunch's front page right now (https://techcrunch.com/):")

        results, _ = _run(dispatcher, "What top stories is TechCrunch running right now?",
                          lambda n, a: handler(n, a, 25))
        assert all(r.tool_name != "news_search:outlet_page" for r in results)

    def test_outlet_and_page_miss_brave_gets_outlet_query(self, dispatcher):
        def handler(name, args):
            if name == "news_search":
                return _miss(args)
            if name == "fetch_url":
                return "Error executing tool fetch_url: ERROR: fetch failed — 403", True
            return json.dumps({"query": args["query"], "result_count": 1, "is_miss": False,
                               "result_text": "• CNBC Nvidia story — CNBC\n  x\n  [https://cnbc.com/n]"}), False
        _, calls = _run(dispatcher, "What is CNBC reporting about Nvidia?", handler)
        web = [c for c in calls if c[0] == "web_search"]
        assert web and web[0][1]["query"] == "CNBC Nvidia"

    def test_live_feed_click_stays_plain(self, dispatcher):
        calls: list = []

        async def fake_call(session, name, arguments):
            calls.append((name, dict(arguments)))
            return _miss(arguments)

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            dispatcher.dispatch(
                tools_to_call=["news_search"],
                instruction='Tell me more about this news story: "Dow surges 1,000 points - CNBC"',
                context={"web_search_queries": ["Dow surges 1,000 points - CNBC"]},
            )
        assert calls[0] == ("news_search", {"query": "Dow surges 1,000 points - CNBC"})


# ── MCP tool request parameters ──────────────────────────────────────────────

class TestNewsApiParams:

    def _call(self, monkeypatch, **kwargs):
        monkeypatch.setenv("NEWSAPI_API_KEY", "test-placeholder")
        seen: dict = {}

        class FakeResp:
            def json(self):
                return {"status": "ok", "totalResults": 0, "articles": []}

        class FakeClient:
            def __init__(self, *a, **k): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def get(self, url, headers=None, params=None):
                seen["url"], seen["params"] = url, dict(params)
                return FakeResp()

        monkeypatch.setattr(news_mod.httpx, "AsyncClient", FakeClient)
        asyncio.run(news_mod.news_search(**kwargs))
        return seen

    def test_top_headlines(self, monkeypatch):
        seen = self._call(monkeypatch, query="", top_headlines=True, country="us", category="technology")
        assert seen["url"] == "https://newsapi.org/v2/top-headlines"
        assert seen["params"] == {"country": "us", "pageSize": 20, "category": "technology"}

    def test_domains_without_query(self, monkeypatch):
        seen = self._call(monkeypatch, query="", domains="techcrunch.com")
        assert seen["url"] == "https://newsapi.org/v2/everything"
        assert seen["params"] == {"language": "en", "sortBy": "publishedAt", "pageSize": 5, "domains": "techcrunch.com"}

    def test_plain_unchanged(self, monkeypatch):
        seen = self._call(monkeypatch, query="Fed")
        assert seen["params"] == {"language": "en", "sortBy": "publishedAt", "pageSize": 5, "q": "Fed"}


# ── Planner (P3-news secondary signals) ──────────────────────────────────────

class TestPlannerRouting:

    def _route(self, instruction):
        from localist.planner import Planner
        rt = MagicMock()
        rt.infer.return_value = "no"
        rt.embed.return_value = [0.0] * 768
        return Planner(runtime=rt).route(instruction, context={}).tools_to_call

    @pytest.mark.parametrize("instruction", [
        "What is CNBC reporting about Nvidia?",
        "What's on the front page of the New York Times?",
        "Tell me the biggest business stories right now",
        "What does the Washington Post say about the Fed?",
        "What is Wired running?",
        "What are today’s top stories?",
        "todays biggest stories",
        "What does CNBC have on Nvidia?",                       # 2026-12-19, went to P6
        "Daily news brief",
        "Can you fetch my daily news brief?",
        "Does Reuters have anything new about the Fed?",
        "Has Bloomberg got anything on Tesla?",
    ])
    def test_routes_to_news(self, instruction):
        assert self._route(instruction) == ["news_search"]

    @pytest.mark.parametrize("instruction", [
        "We are on the verge of a breakthrough, what story should I tell?",
        "My guardian said the stories were true",
        "Write me a short story about a dragon",
        "Is Bloomberg a good terminal?",
        "the economist said inflation would fall",
        "Do I have anything on Reuters in my wiki?",   # outlet after "have … on"
        "Does CNN have a podcast?",                    # no "on/about"
        "What does Apple have on its roadmap?",        # not an outlet
    ])
    def test_ordinary_words_do_not(self, instruction):
        assert "news_search" not in self._route(instruction)
