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
from localist.suggestions import _plain_title, build_suggestions, offered_searches, request_subject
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
FRANCE = ref("France deploys 70,000 police nationwide ahead of cost-of-living protests",
             "https://www.aljazeera.com/news/2026/12/19/france-deploys-police-nationwide-ahead-of-protests", "Al Jazeera")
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
            daily_brief=False, earlier_ref=None, fetch_failed=False, steps=None, github_repo=None):
    refs = list(refs)
    context = context_for(refs, answer)
    out = build_suggestions(
        instruction=instruction, answer=answer, tools=tools, refs=refs, daily_brief=daily_brief,
        earlier_ref=earlier_ref, fetch_failed=fetch_failed, steps=steps, github_repo=github_repo,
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
        assert suggest(planner, refs=[NETANYAHU, STORM, FRANCE]) == [
            f"Tell me more about {NETANYAHU['title']}",
            f"Tell me more about {STORM['title']}",
            "Daily news brief",
        ]

    def test_two_stories_are_not_broad_news(self, planner):
        assert "Daily news brief" not in suggest(planner, refs=[NETANYAHU, STORM])

    def test_brief_offers_a_story_and_a_discussion_not_itself(self, planner):
        assert suggest(planner, refs=[NETANYAHU, STORM, HN], daily_brief=True) == [
            f"Tell me more about {NETANYAHU['title']}",
            f"Summarize the comments on {HN['title']}",
            f"Tell me more about {STORM['title']}",
        ]

    def test_offered_searches_come_first(self, planner):
        answer = 'You can ask me to search for "Netanyahu protests" or "Gadi Eisenkot election details."'
        assert suggest(planner, refs=[NETANYAHU, STORM, FRANCE], answer=answer) == [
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
            "Summarize the README of ggml-org/llama.cpp", "What's the latest release of ggml-org/llama.cpp?"]
        assert suggest(planner, refs=[REPO, REPO2], tools=("github_search", "github_read")) == [
            "What's the latest release of ggml-org/llama.cpp?"]

    def test_home_pages_are_not_stories(self, planner):
        nbc = ref("NBC News - Breaking Headlines and Video Reports", "https://www.nbcnews.com/", "NBC News")
        cbs = ref("CBS News | Breaking News, Top Stories", "https://www.cbsnews.com/us/", "CBS News")
        got = suggest(planner, refs=[nbc, cbs, STORM])
        assert got == [f"Tell me more about {STORM['title']}", "Daily news brief"]

    def test_confirmed_repo_offers_its_readme(self, planner):
        """2026-12-20 replay: "Look up its repo on GitHub" was an exact
        repo: lookup, which leaves no refs."""
        context = context_for([])
        out = build_suggestions(
            instruction="Look up its repo on GitHub", answer="", tools=["github_search"], refs=[], daily_brief=False,
            earlier_ref=None, fetch_failed=False, github_repo="sergiotapia/magnetissimo",
            preview=lambda t: planner.preview_route(t, dict(context)))
        assert [s["instruction"] for s in out] == [
            "Summarize the README of sergiotapia/magnetissimo", "What's the latest release of sergiotapia/magnetissimo?"]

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


class TestEveryKindOfReply:
    """Phase A of PLAN_followup_suggestions.md: the kinds of reply that had no
    buttons in the first v0.2.0 session (2026-12-20), modelled on it."""

    def test_single_article_offers_other_coverage_not_the_brief(self, planner):
        newser = ref("Novel Way to Slow AI Hacks: Distract Bots With Games",
                     "https://www.newser.com/story/401690/novel-way-to-slow-ai-hacks-distract-bots-with-games.html", "Newser")
        got = suggest(planner, refs=[newser], instruction=f'Tell me more about this news story: "{newser["title"]}"',
                      steps=[{"tool_name": "url_fetch", "success": True, "parameters": f"url='{newser['url']}'"}])
        assert got == [f"Do a web search for {newser['title']}"]

    def test_same_story_from_two_outlets_is_one_button(self, planner):
        ap = ref("AI safety fears prompt second public Google engineer resignation | AP News",
                 "https://apnews.com/article/google-engineer-resigns-fd1a6e10", "apnews.com")
        lat = ref("Second Google engineer resigns publicly amid AI concerns - Los Angeles Times",
                  "https://www.latimes.com/world-nation/story/2026-12-19/second-google-engineer-resigns-publicly-amid-ai-concerns",
                  "latimes.com")
        got = suggest(planner, refs=[ap, lat, STORM])
        assert sum("Google engineer" in g for g in got) == 1

    def test_one_story_from_three_outlets_is_a_single_article(self, planner):
        """The Live Feed's "Tell me more about this news story" found three
        copies of it: other coverage, not the brief."""
        copies = [ref("Second Google engineer resigns publicly amid AI concerns - Los Angeles Times",
                      "https://www.latimes.com/world-nation/story/2026-12-19/second-google-engineer-resigns", "latimes.com"),
                  ref("AI safety fears prompt second public Google engineer resignation | AP News",
                      "https://apnews.com/article/google-engineer-resigns-fd1a6e10", "apnews.com"),
                  ref("Second Google engineer resigns publicly amid AI concerns",
                      "https://www.sfgate.com/business/article/second-google-engineer-resigns-22588612.php", "sfgate.com")]
        got = suggest(planner, refs=copies, instruction='Tell me more about this news story: "Second Google engineer resigns"')
        assert "Daily news brief" not in got
        assert got == ["Do a web search for Second Google engineer resigns publicly amid AI concerns"]

    def test_stories_already_read_are_skipped(self, planner):
        got = suggest(planner, refs=[NETANYAHU, STORM, FRANCE],
                      steps=[{"tool_name": "url_fetch", "success": True, "parameters": f"url='{NETANYAHU['url']}'"}])
        assert got[:2] == [f"Tell me more about {STORM['title']}", f"Tell me more about {FRANCE['title']}"]

    def test_list_of_mostly_unreadable_outlets(self, planner):
        wapo2 = ref("After years of booming business, America's breweries are tapped out",
                    "https://www.washingtonpost.com/nation/2026/12/19/breweries-tapped-out", "The Washington Post")
        axios = ref('"AI Chernobyl": Inside the safety brain drain', "https://www.axios.com/2026/12/19/ai-chernobyl", "Axios")
        assert suggest(planner, refs=[WAPO, axios, FRANCE, wapo2]) == [
            f"Tell me more about {FRANCE['title']}", "Daily news brief"]

    def test_home_pages_only_still_offer_the_brief(self, planner):
        pages = [ref("NBC News - Breaking Headlines", "https://www.nbcnews.com/", "nbcnews.com"),
                 ref("CBS News | Breaking News", "https://www.cbsnews.com/", "cbsnews.com"),
                 ref("World | Latest News | BBC News", "https://www.bbc.com/news/world", "bbc.com")]
        assert suggest(planner, refs=pages, instruction="What's happening in the news today?") == ["Daily news brief"]

    def test_web_search(self, planner):
        about = ref("About us | Tracebit", "https://tracebit.com/about", "tracebit.com", "web_search")
        home = ref("Tracebit | Detect, delay, disrupt AI attackers", "https://tracebit.com/", "tracebit.com", "web_search")
        profile = ref("Tracebit - 2026 Company Profile, Team, Funding & Competitors - Tracxn",
                      "https://tracxn.com/d/companies/tracebit/__y_bIiS86WSx", "tracxn.com", "web_search")
        got = suggest(planner, refs=[about, home, profile], tools=("web_search",),
                      instruction="Search for more details on the security company Tracebit.",
                      steps=[{"tool_name": "url_fetch", "success": True, "parameters": f"url='{about['url']}'"}])
        assert got == [f"Tell me more about {profile['title']}", "Find news about Tracebit"]

    def test_wikipedia_article(self, planner):
        article = ref("TrueSkill", "https://en.wikipedia.org/wiki/TrueSkill", "Wikipedia", "wikipedia_search")
        other = ref("Eidetic memory", "https://en.wikipedia.org/wiki/Eidetic_memory", "Wikipedia", "wikipedia_search")
        got = suggest(planner, refs=[article, other], tools=("wikipedia_search",),
                      instruction="Search Wikipedia for details on TrueSkill.")
        assert got == ["Find news about TrueSkill", "Do a web search for TrueSkill"]

    def test_wikipedia_miss_searches_the_web(self, planner):
        wrong = ref("Kung Fu Hustle", "https://en.wikipedia.org/wiki/Kung_Fu_Hustle", "Wikipedia", "wikipedia_search")
        got = suggest(planner, refs=[wrong], tools=("wikipedia_search",), instruction="What does Wikipedia have on Tracebit?")
        assert got == ["Do a web search for Tracebit", "Find news about Tracebit"]

    def test_single_hacker_news_story(self, planner):
        story = ref("Show HN: A web browser for going down rabbit holes", "https://news.ycombinator.com/item?id=50975131",
                    "Hacker News", "hacker_news_search", comments="180")
        got = suggest(planner, refs=[story], tools=("hacker_news_search",),
                      instruction=f'Tell me more about this Hacker News story: "{story["title"]}"')
        assert got == [f"Summarize the comments on {story['title']}",
                       "Do a web search for A web browser for going down rabbit holes"]

    def test_named_story_only(self, planner):
        story = ref("Show HN: A web browser for going down rabbit holes", "https://news.ycombinator.com/item?id=50975131",
                    "Hacker News", "hacker_news_search", comments="180")
        other = ref("Show HN: I made a simple starter web app in Node.js", "https://news.ycombinator.com/item?id=1",
                    "Hacker News", "hacker_news_search", comments="12")
        got = suggest(planner, refs=[story, other], tools=("hacker_news_search",),
                      instruction=f'Tell me more about this Hacker News story: "{story["title"]}"')
        assert got == [f"Summarize the comments on {story['title']}",
                       "Do a web search for A web browser for going down rabbit holes"]

    def test_stories_the_reply_talks_about_come_first(self, planner):
        answer = "* **Weather:** an atmospheric river soaks Northern California through Thursday."
        assert suggest(planner, refs=[NETANYAHU, FRANCE, STORM], answer=answer)[0] == f"Tell me more about {STORM['title']}"

    def test_after_the_comments_no_comments_button(self, planner):
        story = {**HN, "comments": "529"}
        got = suggest(planner, refs=[story], tools=("hacker_news_search",),
                      instruction=f"Summarize the comments on {story['title']}")
        assert got == ["Do a web search for TrueSkill 2: a better ranking system"]

    def test_release_offers_the_readme(self, planner):
        assert suggest(planner, tools=("github_release",), github_repo="astral-sh/uv",
                       instruction="What's the latest release of astral-sh/uv?") == ["Summarize the README of astral-sh/uv"]

    @pytest.mark.parametrize("instruction,subject", [
        ("What does Wikipedia have on Tracebit?", "Tracebit"),
        ("Search for more details on the cyber security company Tracebit.", "Tracebit"),
        ("I want to know more about Google's Gemini Helium.", "Google's Gemini Helium"),
        ("Do a web search for Tracebit's official website", "Tracebit"),
        ("what is a good pasta recipe", ""),
    ])
    def test_request_subject(self, instruction, subject):
        assert request_subject(instruction) == subject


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


# ── Phase B: the model's suggestions, checked by code ────────────────────────

from unittest.mock import MagicMock

from localist.controller_agent import ControllerAgent
from localist.suggestions import FOLLOWUP_SYSTEM, check_model_lines, followup_prompt, followups_mode, merge_suggestions
from tests.support import make_conv_agent


def lines(planner, text, refs=(), instruction="Tell me more about that story"):
    context = context_for(list(refs))
    return [s["instruction"] for s in check_model_lines(
        text, instruction=instruction, preview=lambda t: planner.preview_route(t, dict(context)))]


@pytest.mark.parametrize("title, plain", [
    ("Second Google engineer resigns publicly amid AI concerns - AP News",
     "Second Google engineer resigns publicly amid AI concerns"),
    ("Tracebit Platform | Privacy-First Web Analytics", "Tracebit Platform"),   # 2026-12-20 replay
    ("Show HN: A web browser for going down rabbit holes", "A web browser for going down rabbit holes"),
    ("Self-driving cars - a review - The Verge", "Self-driving cars - a review"),
    ("Anthropic Releases a Trove of Hypotheses in Biology, Generated by A.I",
     "Anthropic Releases a Trove of Hypotheses in Biology, Generated by A.I"),
])
def test_plain_title_drops_the_site_suffix(title, plain):
    assert _plain_title(title) == plain


class TestCheckModelLines:
    """Lines as gemma4:31b-cloud and gemma4:12b-mlx wrote them in the
    2026-12-20 measurement (diagnostics/diag_followup_call_cost.py)."""

    def test_tool_lines_and_questions_are_kept(self, planner):
        text = ("Do a web search for Tales of the Shire gameplay reviews\n"
                "Search Hacker News for Tracebit.\n"
                "Who is Sam Cox?")
        assert lines(planner, text) == [
            "Do a web search for Tales of the Shire gameplay reviews",
            "Search Hacker News for Tracebit",
            "Who is Sam Cox?",
        ]

    def test_an_unbalanced_quote_is_removed(self, planner):
        # 2026-12-20 replay: the edge strip left the opening quote.
        assert lines(planner, 'Do a web search for "Second Google engineer resigns amid AI concerns"') == [
            "Do a web search for Second Google engineer resigns amid AI concerns"]

    def test_a_lookup_of_something_only_mentioned_is_dropped(self, planner):
        assert lines(planner, "Search Hacker News for the other discussion ChrisArchitect mentioned\n"
                              "fetch the Hacker News thread for item 50975131\n"
                              "search Hacker News for Tracebit") == ["Search Hacker News for Tracebit"]

    def test_plain_search_wording_is_made_to_run_a_search(self, planner):
        assert lines(planner, "Search for Tracebit's official website") == [
            "Do a web search for Tracebit's official website"]

    def test_lookups_with_no_tool_or_no_name_are_dropped(self, planner):
        text = ("Can you find the original research paper on this?\n"
                "Can you find the project's GitHub repository?\n"
                "Search for Tracebit on a news site")
        assert lines(planner, text) == ["Do a web search for Tracebit on a news site"]

    @pytest.mark.parametrize("line", [
        "Remind me to read this tomorrow",
        "Email this summary to my team",
        "Show me pictures of the Canvas Browser",
        "Remember that I like Tracebit",
        "Read the file notes.md",
        "List my wiki files",
        "Ingest this article into the wiki",
        "Visit https://canvasbrowser.io for details",
        "Tell me more about the history and design of every infinite-canvas browser ever built so far",
    ])
    def test_what_localist_cant_or_shouldnt_do(self, planner, line):
        assert lines(planner, line) == []

    def test_numbering_quotes_and_near_repeats(self, planner):
        text = ('1. "Tell me more about the Florida State student shooting"\n'
                "2. Do a web search for the Florida State student shooting\n"
                "3. Find news about the Florida State student shooting\n"
                "- Tell me more about the Florida State shooting")
        story = ref("4 charged in deadly campsite shooting of Florida State student",
                    "https://www.nbcnews.com/news/us-news/charges-deadly-campsite-shooting-florida-state-student-rcna615564",
                    "NBC News")
        got = lines(planner, text, refs=[story, STORM])
        # Three ways to ask about one story become two buttons.
        assert got == ["Tell me more about the Florida State student shooting",
                       "Do a web search for the Florida State student shooting"]

    def test_the_question_itself_is_not_offered(self, planner):
        assert lines(planner, "Who is Sam Cox?", instruction="Who is Sam Cox") == []

    def test_question_mark_added(self, planner):
        assert lines(planner, "What did the study find about Pong") == ["What did the study find about Pong?"]


class TestMerge:

    def b(self, *texts):
        return [{"label": t, "instruction": t} for t in texts]

    def test_model_first_code_fills_brief_last(self):
        merged = merge_suggestions(self.b("Who is Sam Cox?"), self.b("Find news about Tracebit", "Daily news brief"))
        assert [m["instruction"] for m in merged] == ["Who is Sam Cox?", "Find news about Tracebit", "Daily news brief"]

    def test_three_model_lines_leave_room_for_the_brief(self):
        merged = merge_suggestions(self.b("A one?", "B two?", "C three?"), self.b("Daily news brief"))
        assert [m["instruction"] for m in merged] == ["A one?", "B two?", "Daily news brief"]

    def test_the_codes_best_button_keeps_a_place(self):
        merged = merge_suggestions(self.b("A one?", "B two?", "C three?"), self.b("Summarize the README of astral-sh/uv"))
        assert [m["instruction"] for m in merged] == ["A one?", "B two?", "Summarize the README of astral-sh/uv"]
        merged = merge_suggestions(self.b("A one?", "B two?"), self.b("Summarize the README of o/r", "Daily news brief"))
        assert [m["instruction"] for m in merged] == ["A one?", "Summarize the README of o/r", "Daily news brief"]

    def test_no_near_repeats(self):
        merged = merge_suggestions(self.b("Do a web search for Tracebit"), self.b("Do a web search for Tracebit", "Find news about Tracebit"))
        assert [m["instruction"] for m in merged] == ["Do a web search for Tracebit", "Find news about Tracebit"]


class TestMode:

    @pytest.mark.parametrize("value,mode", [("smart", "smart"), ("SIMPLE", "simple"), ("off", "off"), ("bogus", "smart")])
    def test_values(self, monkeypatch, value, mode):
        monkeypatch.setenv("LOCALIST_FOLLOWUPS", value)
        assert followups_mode() == mode

    def test_default_is_smart(self, monkeypatch):
        monkeypatch.delenv("LOCALIST_FOLLOWUPS", raising=False)
        assert followups_mode() == "smart"

    def test_prompt_carries_question_answer_and_titles(self):
        prompt = followup_prompt("Who founded Tracebit?", "Sam Cox. " * 2000, ["About us | Tracebit"])
        assert prompt.startswith("Question: Who founded Tracebit?") and "- About us | Tracebit" in prompt
        assert len(prompt) < 6200

    def test_settings_endpoint_saves_env_and_applies_now(self, tmp_path, monkeypatch):
        from fastapi.testclient import TestClient
        from localist import main
        monkeypatch.setattr(main, "_PROJECT_ROOT", tmp_path)
        (tmp_path / ".env").write_text("OTHER=1\n")
        client = TestClient(main.app)
        assert client.get("/settings/followups").json() == {"mode": "simple"}   # conftest's setting
        assert client.put("/settings/followups", json={"mode": "off"}).json() == {"mode": "off"}
        assert followups_mode() == "off"
        assert (tmp_path / ".env").read_text().splitlines() == ["OTHER=1", "LOCALIST_FOLLOWUPS=off"]

    def test_settings_endpoint_rejects_unknown_mode(self, tmp_path, monkeypatch):
        from fastapi.testclient import TestClient
        from localist import main
        monkeypatch.setattr(main, "_PROJECT_ROOT", tmp_path)
        assert TestClient(main.app).put("/settings/followups", json={"mode": "always"}).status_code == 422
        assert not (tmp_path / ".env").exists()
        assert followups_mode() == "simple"


class TestControllerFollowups:

    def controller(self, follow_up_text):
        rt = MagicMock()
        rt.embed.return_value = [0.0] * 768
        rt.infer.side_effect = lambda **kw: follow_up_text if kw.get("label") == "followups" else ""
        return ControllerAgent(runtime=rt, agents=[make_conv_agent("Paris is the capital of France.")]), rt

    def test_smart_mode_adds_the_models_buttons(self, monkeypatch):
        monkeypatch.setenv("LOCALIST_FOLLOWUPS", "smart")
        monkeypatch.setenv("LANGSEARCH_API_KEY", "placeholder")   # web search available
        ctrl, rt = self.controller("What is the population of Paris?\nDo a web search for Paris museums")
        sent: list = []
        result = ctrl.handle_task_with_plan(
            {"instruction": "What is the capital of France?", "context": {}},
            ctrl._planner.route("What is the capital of France?", {}),
            on_answer_ready=lambda r: None, on_suggestions=sent.append,
        )
        calls = [c for c in rt.infer.call_args_list if c.kwargs.get("label") == "followups"]
        assert len(calls) == 1 and calls[0].kwargs["system"] == FOLLOWUP_SYSTEM
        want = ["What is the population of Paris?", "Do a web search for Paris museums"]
        assert [s["instruction"] for s in result["metadata"]["suggestions"]] == want
        assert [s["instruction"] for s in sent[0]] == want

    def test_simple_mode_makes_no_call(self, monkeypatch):
        ctrl, rt = self.controller("What is the population of Paris?")
        ctrl.handle_task({"instruction": "What is the capital of France?", "context": {}})
        assert not [c for c in rt.infer.call_args_list if c.kwargs.get("label") == "followups"]

    def test_failed_call_keeps_the_code_buttons(self, monkeypatch):
        monkeypatch.setenv("LOCALIST_FOLLOWUPS", "smart")
        rt = MagicMock()
        rt.embed.return_value = [0.0] * 768
        def infer(**kw):
            if kw.get("label") == "followups":
                raise RuntimeError("model went away")
            return ""
        rt.infer.side_effect = infer
        ctrl = ControllerAgent(runtime=rt, agents=[make_conv_agent("Paris is the capital of France.")])
        result = ctrl.handle_task({"instruction": "What is the capital of France?", "context": {}})
        assert result["status"] == "complete"
        assert "suggestions" not in result["metadata"]

    def test_off_mode_has_no_buttons(self, monkeypatch):
        monkeypatch.setenv("LOCALIST_FOLLOWUPS", "off")
        ctrl, rt = self.controller("What is the population of Paris?")
        result = ctrl.handle_task({"instruction": "Daily news brief", "context": {}})
        assert "suggestions" not in result["metadata"]


class TestNoSearchKey:
    """No search key (a fresh install): web-search buttons could only fail,
    so they're left out; buttons that need no key stay (2026-12-23, found by
    diagnostics/diag_fresh_install_smoke.py)."""

    def test_available_with_the_active_providers_key(self, monkeypatch):
        from localist.mcp_tool_dispatcher import web_search_available
        assert web_search_available() is False          # conftest clears every key
        monkeypatch.setenv("LANGSEARCH_API_KEY", "placeholder")
        assert web_search_available() is True

    def test_another_providers_key_alone_is_not_enough(self, monkeypatch):
        from localist.mcp_tool_dispatcher import web_search_available
        monkeypatch.setenv("BRAVE_API_KEY", "placeholder")    # SEARCH_PROVIDER defaults to langsearch
        assert web_search_available() is False

    def test_ollama_key_is_the_fallback(self, monkeypatch):
        from localist.mcp_tool_dispatcher import web_search_available
        monkeypatch.setenv("OLLAMA_API_KEY", "placeholder")
        assert web_search_available() is True
        monkeypatch.setenv("WEB_SEARCH_PROVIDER", "ollama")
        assert web_search_available() is True
        monkeypatch.delenv("OLLAMA_API_KEY")
        monkeypatch.setenv("LANGSEARCH_API_KEY", "placeholder")
        assert web_search_available() is False           # ollama mode needs the Ollama key

    def test_drop_web_searches_goes_by_route(self):
        from types import SimpleNamespace
        from localist.suggestions import drop_web_searches
        routes = {
            "Do a web search for Apple": ["web_search"],
            "Search Hacker News for Apple": ["hacker_news"],
            "What is the population of Paris?": [],
        }
        preview = lambda text: SimpleNamespace(tools_to_call=routes[text])
        buttons = [{"label": t, "instruction": t} for t in routes]
        kept = [b["instruction"] for b in drop_web_searches(buttons, preview)]
        assert kept == ["Search Hacker News for Apple", "What is the population of Paris?"]

    def test_controller_leaves_out_the_models_web_search_button(self, monkeypatch):
        monkeypatch.setenv("LOCALIST_FOLLOWUPS", "smart")
        ctrl, _ = TestControllerFollowups().controller(
            "What is the population of Paris?\nDo a web search for Paris museums")
        sent: list = []
        result = ctrl.handle_task_with_plan(
            {"instruction": "What is the capital of France?", "context": {}},
            ctrl._planner.route("What is the capital of France?", {}),
            on_answer_ready=lambda r: None, on_suggestions=sent.append,
        )
        got = [s["instruction"] for s in result["metadata"]["suggestions"]]
        assert "Do a web search for Paris museums" not in got
        assert "What is the population of Paris?" in got
        assert not any("web search" in s["instruction"].lower() for s in sent[0])

    def test_controller_leaves_out_the_codes_web_search_button(self, monkeypatch):
        """The code offers "Do a web search for X" when a reply says "ask me to
        search for \"X\"" (offered_searches)."""
        ctrl, _ = TestControllerFollowups().controller("")
        conv = make_conv_agent('I do not know. You can ask me to search for "Paris museums".')
        ctrl = ControllerAgent(runtime=ctrl._runtime, agents=[conv])
        result = ctrl.handle_task({"instruction": "What museums are in Paris?", "context": {}})
        got = [s["instruction"] for s in (result["metadata"].get("suggestions") or [])]
        assert not any(g.startswith("Do a web search") for g in got)

        monkeypatch.setenv("LANGSEARCH_API_KEY", "placeholder")
        result = ctrl.handle_task({"instruction": "What museums are in Paris?", "context": {}})
        got = [s["instruction"] for s in (result["metadata"].get("suggestions") or [])]
        assert "Do a web search for Paris museums" in got
