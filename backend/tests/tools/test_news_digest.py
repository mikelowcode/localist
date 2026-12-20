"""
The pooled daily news brief (PLAN_news_brief_and_followups.md, Phase B,
2026-12-20): choosing stories (mcp_server/news_pick.py), pooling sources
(mcp_server/news_digest.py), the dispatcher's use of it, and the saved Live
Feed settings and story links the controller adds.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
from unittest.mock import MagicMock, patch

import pytest

from localist.controller_agent import ControllerAgent
from localist.mcp_server import news_digest as digest_mod
from localist.mcp_server import news_pick, news_search
from localist.mcp_server.news_pick import Story, make_story, pick
from localist.mcp_tool_dispatcher import MCPToolDispatcher
from localist.prompt_builder import PromptBuilder, ToolResult
from localist.result_refs import extract_refs, resolve_reference, section_ordinal

from tests.tools.dispatch_support import _search_key_saved, dispatcher  # noqa: F401

NOW = dt.datetime(2026, 12, 20, 19, 0, tzinfo=dt.timezone.utc)


def _story(title, url=None, source="Reuters", hours=5):
    slug = "-".join(title.lower().split())
    return Story(title, url or f"https://reuters.com/{slug}-123", source, "", NOW - dt.timedelta(hours=hours))


# ── Choosing stories ─────────────────────────────────────────────────────────

class TestPick:

    @pytest.mark.parametrize("title, url, expected", [
        ("France deploys 70,000 police nationwide - Al Jazeera", "https://www.aljazeera.com/a-1",
         "France deploys 70,000 police nationwide"),
        ("US strike on alleged drug boat kills four | Military News | Al Jazeera", "https://www.aljazeera.com/a-1",
         "US strike on alleged drug boat kills four"),
        ("LA Mayor Raman names 3 more top advisors – NBC Los Angeles", "https://www.nbclosangeles.com/a-1",
         "LA Mayor Raman names 3 more top advisors"),
        ("Trump claims <strong>Epstein</strong> bill — and more", "https://e.com/a-1",
         "Trump claims Epstein bill - and more"),
    ])
    def test_titles_are_cleaned(self, title, url, expected):
        assert make_story(title, url).title == expected

    def test_an_ordinary_dash_is_kept(self):
        assert make_story("Iran talks resume - but doubts remain", "https://e.com/a-1").title.endswith("doubts remain")

    @pytest.mark.parametrize("title, url", [
        ("[Removed]", "https://removed.com/a-1"),
        ("Subscribe to read", "https://www.ft.com/content/1"),
        ("", "https://e.com/a-1"),
        ("A headline", ""),
        ("Best TV Episodes of 2026", "https://news.google.com/rss/articles/CBM1"),
    ])
    def test_unusable_stories_are_dropped(self, title, url):
        assert make_story(title, url) is None

    def test_boilerplate_summary_is_dropped(self):
        s = make_story("High Wind Warning issued", "https://e.com/a-1", "Your browser is out of date")
        assert s.summary == ""

    @pytest.mark.parametrize("url, section", [
        ("https://www.npr.org/sections/world/", True),
        ("https://www.si.com/nfl", True),
        ("https://www.nbcnews.com/", True),
        ("https://www.bbc.com/news/articles/c1234xyz", False),
        ("https://apnews.com/article/israel-government-protest", False),
    ])
    def test_section_pages(self, url, section):
        assert news_pick.is_section_page(url) is section

    def test_repeated_stories_are_merged(self):
        a = _story("Romania accuses Russia of attacking three cargo ships in Nato waters")
        b = _story("Romania accuses Russia of attacks on ships, as F-16 shoots down drone", source="CBS News")
        c = _story("Romania votes in local elections", source="BBC News")
        assert pick([a, b, c], 3, now=NOW) == [a, c]
        assert pick([b, c], 3, now=NOW, taken=[a]) == [c]

    def test_outlet_limit_counts_other_sections(self):
        stories = [_story("Alpha wins vote"), _story("Bravo storm grows"), _story("Charlie deal signed")]
        assert len(pick(stories, 3, now=NOW)) == 2
        assert pick(stories[1:], 3, now=NOW, taken=[stories[0]]) == [stories[1]]

    def test_filler_only_when_nothing_else(self):
        filler = _story("Christmas Countdown 19 – Wallpapers from Astartes II")
        news = _story("Fed holds interest rates")
        assert pick([filler, news], 3, now=NOW) == [news]
        assert pick([filler], 3, now=NOW) == [filler]

    def test_live_blogs_rank_with_filler(self):
        live = _story("Iran war live: talks resume", "https://www.aljazeera.com/news/liveblog/2026/12/20/iran")
        assert pick([live, _story("Fed holds interest rates")], 3, now=NOW) == [_story("Fed holds interest rates")]

    def test_old_stories_are_dropped(self):
        assert pick([_story("Old news today", hours=60)], 3, now=NOW) == []

    def test_general_outlets_first(self):
        games = _story("Moto Razr pictured", "https://www.gsmarena.com/moto-1", "GSMArena")
        bbc = _story("Storm hits coast", "https://www.bbc.com/news/articles/c1", "BBC News")
        assert pick([games, bbc], 2, now=NOW, prefer_general_news=True) == [bbc, games]

    @pytest.mark.parametrize("hours, text", [
        (0.2, "under an hour ago"), (1, "1 hour ago"), (25, "25 hours ago"), (50, "2 days ago"),
    ])
    def test_age(self, hours, text):
        assert news_pick.age_text(NOW - dt.timedelta(hours=hours), NOW) == text


# ── Pooling the sources ──────────────────────────────────────────────────────

_WORDS = ("storm", "senate", "harbor", "strike", "budget", "museum", "rail", "satellite", "vaccine", "orchard",
          "glacier", "tariff", "bridge", "verdict", "wildfire")


def _ago(hours):
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)).isoformat()


class _Web:
    """Fake Brave, NewsAPI and Hacker News. `down` names the ones that fail."""

    def __init__(self, down=(), long_summaries=False):
        self.down, self.calls = set(down), []
        self.summary = "word " * (80 if long_summaries else 5)

    def _stories(self, tag, hours):
        return [(f"{tag} {w} {tag}{i}x news{i}", f"https://{tag}{i // 2}.com/{w}-{i}", hours) for i, w in enumerate(_WORDS)]

    async def get(self, url, headers=None, params=None):
        import httpx
        self.calls.append((url, dict(params or {})))
        request = httpx.Request("GET", url)
        if "brave" in url:
            if "brave" in self.down:
                return httpx.Response(500, request=request)
            q = params["q"]
            tag = q.split()[0].lower()
            rows = self._stories(tag, 6)
            if "state news" in q or "local news" in q:
                rows = [("California bans engineered stone", "https://kqed.org/news/stone-1", 5),
                        ("Walk time at theme parks", "https://wdiv.com/walk-2", 5)]
            return httpx.Response(200, request=request, json={"results": [
                {"title": t, "url": u, "description": self.summary, "page_age": _ago(h)} for t, u, h in rows]})
        if "newsapi" in url:
            if "newsapi" in self.down:
                return httpx.Response(429, request=request, json={"status": "error", "code": "rateLimited"})
            tag = params.get("category") or ("sources" if "sources" in params else params.get("q") or params.get("qInTitle") or "home")
            tag = "".join(c for c in tag if c.isalpha())
            return httpx.Response(200, request=request, json={"status": "ok", "articles": [
                {"title": f"{t} - Outlet", "url": u, "description": self.summary, "publishedAt": _ago(h),
                 "source": {"name": u.split("/")[2]}} for t, u, h in self._stories(tag, 26)]})
        if "hn" in self.down:
            return httpx.Response(503, request=request)
        return httpx.Response(200, request=request, json={"hits": [
            {"title": "Small post", "url": "https://x.org/small-post-here", "points": 5, "num_comments": 1,
             "objectID": "1", "created_at": _ago(3)},
            {"title": "Block traffic from your sites", "url": "https://github.com/owner/repo", "points": 900,
             "num_comments": 400, "objectID": "2", "created_at": _ago(3)},
            {"title": "Ask HN: predictions?", "url": None, "points": 800, "num_comments": 300,
             "objectID": "3", "created_at": _ago(70)},
        ]})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


@pytest.fixture(autouse=True)
def _keys_and_empty_cache(monkeypatch):
    monkeypatch.setenv("NEWSAPI_API_KEY", "test-placeholder")
    monkeypatch.setenv("BRAVE_API_KEY", "test-placeholder")
    digest_mod._cache.clear()


def _digest(web, **kwargs):
    with patch.object(digest_mod.httpx, "AsyncClient", lambda **k: web):
        return asyncio.run(digest_mod.news_digest(**kwargs))


SAVED = {"country": "us", "local_query": "California", "topics": ["finance", "technology", "video_games"]}


class TestDigest:

    def test_sections_follow_the_saved_settings(self):
        r = _digest(_Web(), **SAVED)
        assert r["sections"] == {
            "US": 3, "World": 3, "State (California)": 3, "Business": 2, "Technology": 2,
            "Video Games": 2, "Hacker News": 2,
        }
        assert r["failed"] == []

    def test_business_and_technology_without_saved_topics(self):
        r = _digest(_Web())
        assert list(r["sections"]) == ["US", "World", "Business", "Technology", "Hacker News"]

    def test_unknown_topics_are_ignored(self):
        assert "Business" in _digest(_Web(), topics=["nonsense"])["sections"]

    def test_state_must_be_in_the_title(self):
        text = _digest(_Web(), **SAVED)["result_text"]
        assert "California bans engineered stone" in text
        assert "Walk time" not in text

    def test_a_saved_town_is_not_searched(self):
        web = _Web()
        r = _digest(web, **{**SAVED, "local_query": "Oceanside"})
        assert not any("Oceanside" in str(params) for _, params in web.calls)
        assert not any(label.startswith(("State", "Local")) for label in r["sections"])
        assert '"Oceanside" isn\'t a state; choose one in Settings' in r["result_text"]

    def test_other_countries_keep_a_free_text_area(self):
        assert "Local (Ontario)" in _digest(_Web(), country="ca", local_query="Ontario")["sections"]

    @pytest.mark.parametrize("title, state, expected", [
        ("New York passes budget", "New York", True),
        ("New Jersey passes budget", "New York", False),
        ("West Virginia mine closes", "Virginia", False),
        ("West Virginia mine closes", "West Virginia", True),
        ("Arkansas flood warning", "Kansas", False),
    ])
    def test_state_names(self, title, state, expected):
        assert digest_mod._names_place(_story(title), state) is expected

    def test_hacker_news_keeps_repo_links_and_text_posts(self):
        text = _digest(_Web())["result_text"]
        assert "• Block traffic from your sites — Hacker News — 3 hours ago\n  900 points, 400 comments" in text
        assert "https://news.ycombinator.com/item?id=3" in text
        assert "Small post" not in text

    def test_world_falls_back_to_newsapi(self):
        r = _digest(_Web(down=["brave"]))
        assert r["sections"]["World"] == 3 and r["sections"]["US"] == 3
        assert r["failed"] == ["Brave News failed (HTTP 500)"]
        assert "couldn't be used: Brave News failed (HTTP 500)." in r["result_text"]

    def test_newsapi_down_keeps_the_rest(self):
        r = _digest(_Web(down=["newsapi"]))
        assert r["sections"]["US"] == 3 and r["sections"]["World"] == 3
        assert r["sections"]["Business"] == 0
        assert "## Business\nNo recent stories found" in r["result_text"]
        assert r["failed"] == ["NewsAPI failed (rateLimited)"]

    def test_everything_down_is_a_miss(self):
        r = _digest(_Web(down=["brave", "newsapi", "hn"]))
        assert r["is_miss"] is True and r["result_text"] == ""

    def test_missing_key_is_named(self, monkeypatch):
        monkeypatch.delenv("BRAVE_API_KEY")
        assert _digest(_Web())["failed"] == ["Brave News has no API key saved"]

    def test_cache(self):
        web = _Web()
        _digest(web, **SAVED)
        n = len(web.calls)
        assert _digest(web, **SAVED)["cached"] is True
        assert len(web.calls) == n
        assert _digest(web, **SAVED, refresh=True)["cached"] is False
        assert len(web.calls) == 2 * n

    def test_changed_settings_and_failures_are_not_served_from_cache(self):
        web = _Web()
        _digest(web, **SAVED)
        assert _digest(web, country="us")["cached"] is False
        digest_mod._cache.clear()
        _digest(_Web(down=["newsapi"]), **SAVED)
        assert _digest(web, **SAVED)["cached"] is False

    def test_fits_the_prompt_with_every_section(self):
        text = _digest(_Web(long_summaries=True), **SAVED)["result_text"]
        slot = PromptBuilder()._slot5_tools([ToolResult(
            tool_name="news_search:daily_brief", parameters=str(SAVED), result=text, success=True)])
        assert "[truncated]" not in slot
        assert "## Hacker News" in slot

    def test_every_story_can_be_followed_up(self):
        r = _digest(_Web(), **SAVED)
        refs = extract_refs([ToolResult("news_search:daily_brief", "", r["result_text"], True)])
        assert len(refs) == r["story_count"]
        assert refs[-1]["source"] == "Hacker News"


# ── Dispatcher ───────────────────────────────────────────────────────────────

def _dispatch(dispatcher, instruction, handler, context=None):
    calls, context = [], {} if context is None else context

    async def fake_call(session, name, arguments):
        calls.append((name, dict(arguments)))
        return handler(name)

    with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
        return dispatcher.dispatch(["news_search"], instruction, context), calls, context


_HEADLINES = json.dumps({"query": "", "result_count": 1, "is_miss": False,
                         "result_text": "• Storm — BBC News — 1 hour ago\n  x\n  [https://bbc.com/a-1]"})


class TestDispatch:

    PREFS = {"home_country": "us", "local_query": "California", "topics": ["finance"]}

    def _ok(self, name):
        assert name == "news_digest"
        return json.dumps({"result_text": "## US\n\n• A — B — 1 hour ago\n  [https://b.com/a-1]", "is_miss": False}), False

    def test_saved_settings_are_sent_and_nothing_else_runs(self, dispatcher):
        results, calls, context = _dispatch(
            dispatcher, "Daily news brief", self._ok, {"news_preferences": self.PREFS})
        assert calls == [("news_digest", {"country": "us", "local_query": "California", "topics": ["finance"]})]
        assert [(r.tool_name, r.success) for r in results] == [("news_search:daily_brief", True)]
        assert context["daily_brief"] is True

    def test_refresh_skips_the_cache(self, dispatcher):
        _, calls, _ = _dispatch(dispatcher, "Refresh my daily news brief", self._ok)
        assert calls[0][1]["refresh"] is True

    def test_failed_brief_falls_back_to_top_headlines(self, dispatcher):
        def handler(name):
            if name == "news_digest":
                return json.dumps({"result_text": "", "is_miss": True, "failed": ["NewsAPI failed (error)"]}), False
            return _HEADLINES, False
        results, calls, context = _dispatch(dispatcher, "Daily news brief", handler)
        assert [c[0] for c in calls] == ["news_digest", "news_search"]
        assert [(r.tool_name, r.success) for r in results] == [
            ("news_search:daily_brief", False), ("news_search", True)]
        assert "NewsAPI failed (error)" in results[0].result
        assert "daily_brief" not in context

    def test_top_headlines_fetch_no_article(self, dispatcher):
        _, calls, _ = _dispatch(dispatcher, "What are the top US stories today?", lambda n: (_HEADLINES, False))
        assert [c[0] for c in calls] == ["news_search"]


def test_top_headlines_picks_up_to_eight(monkeypatch):
    import httpx
    articles = [{"title": f"{w} story{i} item{i}q - Outlet{i}", "url": f"https://o{i}.com/{w}-{i}",
                 "description": "d", "publishedAt": _ago(25), "source": {"name": f"Outlet{i}"}}
                for i, w in enumerate(_WORDS)]
    resp = httpx.Response(200, request=httpx.Request("GET", "https://n"),
                          json={"status": "ok", "totalResults": 15, "articles": articles})
    with patch("httpx.AsyncClient.get", return_value=resp):
        r = asyncio.run(news_search.news_search("", top_headlines=True))
    assert r["result_count"] == 8
    assert "— 25 hours ago" in r["result_text"]


# ── Controller ───────────────────────────────────────────────────────────────

class TestController:

    def _controller(self, mm):
        c = ControllerAgent.__new__(ControllerAgent)
        c._memory_manager = mm
        return c

    def test_news_preferences(self):
        mm = MagicMock()
        mm.get_news_preferences.return_value = {"home_country": "us"}
        assert self._controller(mm)._news_preferences() == {"home_country": "us"}
        mm.get_news_preferences.return_value = None
        assert self._controller(mm)._news_preferences() == {}
        mm.get_news_preferences.side_effect = RuntimeError
        assert self._controller(mm)._news_preferences() == {}
        assert self._controller(None)._news_preferences() == {}


# ── "The first Hacker News story" ────────────────────────────────────────────

_BRIEF_REFS = [
    {"title": "Blockade strains the Navy", "url": "https://nbcnews.com/a-1", "source": "NBC News", "tool": "news_search:daily_brief"},
    {"title": "Trump would like to fire Lisa Cook", "url": "https://wapo.com/b-1", "source": "The Washington Post", "tool": "news_search:daily_brief"},
    {"title": "Safety leaders exit AI companies", "url": "https://axios.com/c-1", "source": "Axios", "tool": "news_search:daily_brief"},
    {"title": "Block Anthropic traffic from your websites", "url": "https://github.com/owner/robotic", "source": "Hacker News", "tool": "news_search:daily_brief"},
]
_BRIEF_ANSWER = """## US

• The blockade strains the Navy [NBC News, 30 hours ago]

**Business**

• Trump would like to fire Lisa Cook [The Washington Post]
• Safety leaders exit AI companies [Axios]

## Hacker News

• New way to block Anthropic traffic from websites [Hacker News, 7 hours ago]
"""


class TestSectionOrdinals:

    @pytest.mark.parametrize("instruction, expected", [
        ("Summarize the comments on the first Hacker News story", 3),
        ("Tell me more about the second business story", 2),
        ("open the last business headline", 2),
        ("the first US story", 0),
        ("tell me more about the second one", 1),       # no section: the whole list
    ])
    def test_counts_in_the_named_section(self, instruction, expected):
        assert resolve_reference(instruction, _BRIEF_REFS, [], _BRIEF_ANSWER) == _BRIEF_REFS[expected]

    @pytest.mark.parametrize("instruction", ["the third Hacker News story", "the first sports story"])
    def test_nothing_there(self, instruction):
        assert resolve_reference(instruction, _BRIEF_REFS, [], _BRIEF_ANSWER) is None

    def test_plain_hacker_news_list(self):
        refs = [dict(_BRIEF_REFS[3], title=t, url=f"https://e.com/{i}") for i, t in enumerate(("Rust released", "Zig released"))]
        answer = "* Rust released\n* Zig released"
        assert resolve_reference("the second hacker news post", refs, [], answer) == refs[1]

    @pytest.mark.parametrize("instruction", [
        "the first Chipotle story", "first world war history", "the last business trip", "top Hacker News stories",
    ])
    def test_other_wording_is_not_one(self, instruction):
        assert section_ordinal(instruction) is None

    def test_routes_to_hacker_news_pinned(self):
        from localist.planner import Planner
        rt = MagicMock()
        rt.infer.return_value = "no"
        rt.embed.return_value = [0.0] * 768
        plan = Planner(runtime=rt).route("Summarize the comments on the first Hacker News story", {
            "route_last_results": _BRIEF_REFS, "route_last_answer": _BRIEF_ANSWER})
        assert plan.tools_to_call == ["hacker_news_search"]
        assert plan.earlier_ref["title"] == "Block Anthropic traffic from your websites"
