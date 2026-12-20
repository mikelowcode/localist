"""
Follow-up buttons (suggestions.py; PLAN_news_brief_and_followups.md Phase C).

Every button is checked against the real router: what it sends must reach
the tool it names, about the story it names.
"""

from __future__ import annotations

import copy

import pytest

from localist.mcp_tool_dispatcher import MCPToolDispatcher
from localist.planner import Planner
from localist.suggestions import build_suggestions, offered_searches
from tests.support import make_runtime


def ref(title, url, source, tool="news_search", **extra):
    return {"title": title, "url": url, "source": source, "tool": tool, **extra}


NETANYAHU = ref("Thousands protest Netanyahu budget vote in Tel Aviv",
                "https://apnews.com/article/netanyahu-budget-vote-protest-4f2a", "AP News")
STORM = ref("Atmospheric river soaks Northern California", "https://kqed.org/news/2026/12/20/atmospheric-river-soaks-northern-california", "KQED")
WAPO = ref("Senate leaders reach spending deal", "https://www.washingtonpost.com/politics/2026/12/20/senate-spending-deal", "Washington Post")
HN = ref("TrueSkill 2: a better ranking system", "https://news.ycombinator.com/item?id=4242",
         "Hacker News", "hacker_news_search", comments="116")
HN_QUIET = ref("A tiny static site generator", "https://news.ycombinator.com/item?id=4343",
               "Hacker News", "hacker_news_search", comments="0")
REPO = ref("ggml-org/llama.cpp", "https://github.com/ggml-org/llama.cpp", "GitHub", "github_search")
REPO2 = ref("ollama/ollama", "https://github.com/ollama/ollama", "GitHub", "github_search")


@pytest.fixture
def planner():
    return Planner(runtime=make_runtime())


def context_for(refs, answer=""):
    routed = [{k: v for k, v in r.items() if k != "comments"} for r in refs]
    return {
        "route_last_results": routed, "route_last_answer": answer,
        "route_list_results": routed if len(routed) >= 2 else [],
        "route_list_answer": answer, "route_earlier_results": routed,
    }


def suggest(planner, *, refs=(), answer="", tools=("news_search",), instruction="Top US stories",
            daily_brief=False, earlier_ref=None, fetch_failed=False):
    refs = list(refs)
    context = context_for(refs, answer)
    out = build_suggestions(
        instruction=instruction, answer=answer, tools=tools, refs=refs, daily_brief=daily_brief,
        earlier_ref=earlier_ref, fetch_failed=fetch_failed,
        preview=lambda text: planner.preview_route(text, dict(context)),
    )
    return [s["instruction"] for s in out]


class TestOfferedSearches:

    def test_the_1013_reply(self):
        answer = ('If you would like more detail, you can ask me to search for "Netanyahu protests" '
                  'or "Gadi Eisenkot election details."')
        assert offered_searches(answer) == [
            ("Do a web search for Netanyahu protests", "web_search"),
            ("Do a web search for Gadi Eisenkot election details", "web_search"),
        ]

    def test_command_inside_the_quotes(self):
        assert offered_searches('You can say "search Hacker News for TrueSkill" next.') == [
            ("Search Hacker News for TrueSkill", "hacker_news_search")]
        assert offered_searches('Ask me to “search for TrueSkill ranking.”') == [
            ("Do a web search for TrueSkill ranking", "web_search")]

    @pytest.mark.parametrize("answer", [
        'Ask me to "provide the remaining 3 items".',
        'The senator called it "a disgrace" on Friday.',
        'Ask me to "search for <topic>".',
        "",
    ])
    def test_nothing_to_offer(self, answer):
        assert offered_searches(answer) == []

    def test_quote_in_another_sentence_is_not_an_offer(self):
        assert offered_searches('He said "no deal". Ask me to search for "budget vote".') == [
            ("Do a web search for budget vote", "web_search")]


class TestBuildSuggestions:

    def test_news_reply(self, planner):
        assert suggest(planner, refs=[NETANYAHU, STORM]) == [
            f"Tell me more about {NETANYAHU['title']}",
            f"Tell me more about {STORM['title']}",
            "Daily news brief",
        ]

    def test_brief_offers_a_story_and_a_discussion_not_itself(self, planner):
        assert suggest(planner, refs=[NETANYAHU, STORM, HN], daily_brief=True) == [
            f"Tell me more about {NETANYAHU['title']}",
            f"Summarize the comments on {HN['title']}",
        ]

    def test_offered_searches_come_first(self, planner):
        answer = 'You can ask me to search for "Netanyahu protests" or "Gadi Eisenkot election details."'
        assert suggest(planner, refs=[NETANYAHU, STORM], answer=answer) == [
            "Do a web search for Netanyahu protests",
            "Do a web search for Gadi Eisenkot election details",
            "Daily news brief",
        ]

    def test_unreadable_outlet_skipped(self, planner):
        assert f"Tell me more about {WAPO['title']}" not in suggest(planner, refs=[WAPO, NETANYAHU, STORM])

    def test_failed_article_offers_a_search(self, planner):
        assert suggest(planner, tools=("url_fetch",), earlier_ref=WAPO, fetch_failed=True) == [
            f"Do a web search for {WAPO['title']}"]

    def test_quiet_thread_has_no_comments_button(self, planner):
        got = suggest(planner, refs=[HN, HN_QUIET], tools=("hacker_news_search",))
        assert got == [f"Summarize the comments on {HN['title']}"]

    def test_repo_readme(self, planner):
        assert suggest(planner, refs=[REPO, REPO2], tools=("github_search",)) == [
            "Summarize the README of ggml-org/llama.cpp"]
        assert suggest(planner, refs=[REPO, REPO2], tools=("github_search", "github_read")) == []

    def test_home_pages_are_not_stories(self, planner):
        nbc = ref("NBC News - Breaking Headlines and Video Reports", "https://www.nbcnews.com/", "NBC News")
        cbs = ref("CBS News | Breaking News, Top Stories", "https://www.cbsnews.com/us/", "CBS News")
        assert suggest(planner, refs=[nbc, cbs, STORM]) == [f"Tell me more about {STORM['title']}", "Daily news brief"]

    def test_confirmed_repo_offers_its_readme(self, planner):
        """2026-12-20 replay: "Look up its repo on GitHub" was an exact
        repo: lookup, which leaves no refs."""
        context = context_for([])
        out = build_suggestions(
            instruction="Look up its repo on GitHub", answer="", tools=["github_search"], refs=[], daily_brief=False,
            earlier_ref=None, fetch_failed=False, github_repo="sergiotapia/magnetissimo",
            preview=lambda t: planner.preview_route(t, dict(context)))
        assert [s["instruction"] for s in out] == ["Summarize the README of sergiotapia/magnetissimo"]

    def test_no_tools_no_buttons(self, planner):
        assert suggest(planner, tools=(), answer="Paris is the capital of France.") == []

    def test_never_repeats_the_question(self, planner):
        text = f"Tell me more about {NETANYAHU['title']}"
        assert text not in suggest(planner, refs=[NETANYAHU, STORM], instruction=text)

    @pytest.mark.parametrize("title", [
        "23-year-old California Highway Patrol officer killed in East Bay hit-and-run",
        "Read the latest file format news",
    ])
    def test_headline_with_routing_words_keeps_its_button(self, planner, title):
        story = ref(title, "https://example.com/news/2026/12/20/story-123", "Example")
        assert suggest(planner, refs=[story, STORM])[0] == f"Tell me more about {title}"

    @pytest.mark.parametrize("title", [
        "Tell HN: Opus 5.5 refuses to work on any biology code",
        "Show HN: a GitHub repo browser for Wikipedia news",
    ])
    def test_hacker_news_title_with_routing_words_keeps_its_button(self, planner, title):
        story = {**HN, "title": title}
        assert suggest(planner, refs=[NETANYAHU, story], daily_brief=True)[1] == f"Summarize the comments on {title}"

    def test_dropped_when_it_would_route_elsewhere(self, planner):
        context = context_for([NETANYAHU, STORM])
        out = build_suggestions(
            instruction="news", answer="", tools=["news_search"], refs=[NETANYAHU, STORM], daily_brief=True,
            earlier_ref=None, fetch_failed=False,
            preview=lambda t: planner.preview_route("Daily news brief", dict(context)))
        assert out == []

    def test_long_title_label_is_clipped(self, planner):
        long = ref("Thousands protest Netanyahu budget vote in Tel Aviv as coalition partners threaten "
                   "to leave the government over conscription", "https://apnews.com/article/netanyahu-budget-vote-coalition-9b1c", "AP News")
        context = context_for([long, STORM])
        out = build_suggestions(
            instruction="news", answer="", tools=["news_search"], refs=[long, STORM], daily_brief=False,
            earlier_ref=None, fetch_failed=False,
            preview=lambda t: planner.preview_route(t, dict(context)))
        assert len(out[0]["label"]) <= 61 and out[0]["label"].endswith("…")
        assert "conscription" in out[0]["instruction"] or len(out[0]["instruction"]) > 61


class TestButtonsReachTheirTool:
    """The preview agrees with the real router, and leaves no trace."""

    CASES = [
        (f"Tell me more about {NETANYAHU['title']}", "url_fetch"),
        (f"Summarize the comments on {HN['title']}", "hacker_news_search"),
        ("Summarize the README of ggml-org/llama.cpp", "github_read"),
        ("Do a web search for Netanyahu protests", "web_search"),
        ("Search Hacker News for TrueSkill", "hacker_news_search"),
        ("Daily news brief", "news_search"),
    ]

    @pytest.mark.parametrize("text,tool", CASES)
    def test_same_as_route(self, planner, text, tool):
        context = context_for([NETANYAHU, STORM, HN, REPO])
        preview = planner.preview_route(text, dict(context))
        real = planner.route(text, dict(context))
        assert tool in preview.tools_to_call
        assert real.tools_to_call == preview.tools_to_call
        assert real.earlier_ref == preview.earlier_ref

    def test_records_nothing(self, planner):
        before = copy.copy({k: v for k, v in vars(planner).items() if not k.startswith("_runtime")})
        planner.preview_route("Do a web search for Netanyahu protests", {})
        after = {k: v for k, v in vars(planner).items() if not k.startswith("_runtime")}
        assert before == after

    def test_web_search_button_searches_only_the_topic(self):
        dispatcher = MCPToolDispatcher(runtime=make_runtime())
        assert dispatcher._derive_initial_query("Do a web search for Netanyahu protests", {}) == "Netanyahu protests"


@pytest.mark.parametrize("text,check", [
    ("Daily news brief", lambda p: p.tools_to_call == ["news_search"]),
    ("What's on the Hacker News front page?", lambda p: p.tools_to_call == ["hacker_news_search"]),
    ("List my wiki files", lambda p: p.priority == 2),
    ("/help", lambda p: p.setup_help),
])
def test_new_chat_starters_route(planner, text, check):
    """ChatPanel's starter buttons (localist-ui/src/lib/data/starters.ts)."""
    plan = planner.preview_route(text, {})
    assert plan is not None and check(plan), plan
