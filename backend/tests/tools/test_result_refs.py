"""
Earlier results as references (PLAN_tool_fetch_targeting.md, Phase C,
2026-12-18). The chain from that day: the headlines turn listed "Show HN:
Skillworld…" linking github.com/Hitendra1632/skillworld; "Find me the
Skillworld Hacker News article" and "Look up the skillworld repo on Github"
should both have used it.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from localist.controller_agent import (
    ControllerAgent,
    _answer_log_metadata,
    _conversation_result_refs,
    _logged_answer_text,
    _pin_earlier_ref,
    _route_result_refs,
)
from localist.memory_manager import EpisodicMemoryReader, MemoryManager
from localist.prompt_builder import ToolResult
from localist.planner import RoutingPlan
from tests.support import make_conv_agent, make_runtime
from localist.mcp_server.search_format import SearchResult, format_results, strip_tracking_params
from localist.mcp_tool_dispatcher import MCPToolDispatcher
from localist.result_refs import (
    extract_refs,
    find_repo_ref,
    find_story_ref,
    find_title_ref,
    github_repo_from_url,
    looks_like_reference,
    ordinal_index,
    points_back,
    refers_back,
    resolve_reference,
)

_FAKE_SESSION = object()

_HEADLINES = (
    "• All-in-one CBS Sports Classic preview — CBS Sports — 2026-12-17\n"
    "  A blue blood showdown.\n"
    "  [https://www.cbssports.com/college-basketball/news/cbs-sports-classic-preview/]\n\n"
    "• Show HN: Skillworld – 2,727 agent skills scored, 290 kept, re-ranked daily — Hacker News — 2026-12-17\n"
    "  \n"
    "  [https://github.com/Hitendra1632/skillworld]\n\n"
    "• Chipotle moves away from nonstick grills after PFAS backlash — The Washington Post — 2026-12-17\n"
    "  Chipotle announced this week…\n"
    "  [https://www.washingtonpost.com/health/2026/12/17/chipotle-nonstick-grills/]"
)
_SKILLWORLD_LISTING = (
    "• Hitendra1632/skillworld — GitHub\n  World's best skills.\n  [https://github.com/Hitendra1632/skillworld]\n\n"
    "• Mohansanjiv/skillworld — GitHub\n  \n  [https://github.com/Mohansanjiv/skillworld]"
)


def _tr(tool, text, success=True):
    return SimpleNamespace(tool_name=tool, result=text, success=success)


REFS = extract_refs([_tr("news_search", _HEADLINES)])


class TestExtractRefs:

    def test_search_blocks(self):
        assert [r["title"] for r in REFS] == [
            "All-in-one CBS Sports Classic preview",
            "Show HN: Skillworld – 2,727 agent skills scored, 290 kept, re-ranked daily",
            "Chipotle moves away from nonstick grills after PFAS backlash",
        ]
        assert REFS[1]["url"] == "https://github.com/Hitendra1632/skillworld"
        assert REFS[1]["source"] == "Hacker News"
        assert REFS[1]["tool"] == "news_search"

    def test_fetched_page_header(self):
        refs = extract_refs([_tr("url_fetch", "Title: A page\nSource: https://e.com/a\nWords: 10\n\nbody")])
        assert refs == [{"title": "A page", "url": "https://e.com/a", "source": "", "tool": "url_fetch"}]

    def test_failed_results_and_duplicates_skipped(self):
        refs = extract_refs([_tr("news_search", _HEADLINES), _tr("x", _HEADLINES), _tr("y", _HEADLINES, False)])
        assert len(refs) == 3

    def test_capped(self):
        many = "\n\n".join(f"• T{i} — S\n  x\n  [https://e.com/{i}]" for i in range(30))
        assert len(extract_refs([_tr("news_search", many)])) == 20


class TestRefersBack:

    @pytest.mark.parametrize("text", [
        "Find me the Skillworld Hacker News article.",
        "Look up the skillworld repo on Github.",
        "tell me more about that Chipotle story",
        "summarize this repo",
        "what are people saying in the HN thread",
    ])
    def test_yes(self, text):
        assert refers_back(text)

    @pytest.mark.parametrize("text", [
        "news about Tesla",
        "find repos for PDF parsing",
        "what's on hacker news",
        "latest stories about Chipotle",
        "find the latest story about Tesla",
        "what's the top story on hacker news",
    ])
    def test_no(self, text):
        assert not refers_back(text)


class TestFind:

    def test_story_by_subject(self):
        assert find_story_ref(REFS, "Chipotle")["url"].startswith("https://www.washingtonpost.com/")

    def test_hacker_news_preferred(self):
        refs = [
            {"title": "Skillworld raises a seed round", "url": "https://e.com/a", "source": "TechCrunch", "tool": "news_search"},
            *REFS,
        ]
        assert find_story_ref(refs, "Skillworld", hacker_news=True)["url"] == "https://github.com/Hitendra1632/skillworld"
        assert find_story_ref(refs, "Skillworld")["url"] == "https://e.com/a"

    def test_no_match(self):
        assert find_story_ref(REFS, "Zorblaxquent") is None

    def test_a_quoted_headline_must_be_the_same_story(self):
        # 2026-12-20: one shared word pinned the previous, unrelated story.
        refs = [{"title": "Free Lord Of The Rings Game Arrives On PlayStation Plus Next Week",
                 "url": "https://screenrant.com/lotr-game", "tool": "news_search"}]
        headline = "Novel Way to Slow AI Hacks: Distract Bots With Games"
        assert find_story_ref(refs, headline) is not None            # the loose test matches
        assert find_story_ref(refs, headline, quoted=True) is None
        same = refs + [{"title": f"{headline} - United States", "url": "https://e.com/ai-hacks",
                        "tool": "web_search"}]
        assert find_story_ref(same, headline, quoted=True)["url"] == "https://e.com/ai-hacks"
        assert find_story_ref(REFS, "") is None

    def test_repo_listings_are_not_stories(self):
        refs = extract_refs([_tr("github_search", _SKILLWORLD_LISTING)])
        assert find_story_ref(refs, "skillworld") is None

    def test_repo_from_story_link(self):
        assert find_repo_ref(REFS, "skillworld") == "Hitendra1632/skillworld"

    def test_listing_alone_is_ambiguous(self):
        refs = extract_refs([_tr("github_search", _SKILLWORLD_LISTING)])
        assert find_repo_ref(refs, "skillworld") is None

    def test_story_link_breaks_the_tie(self):
        refs = extract_refs([_tr("github_search", _SKILLWORLD_LISTING)]) + REFS
        assert find_repo_ref(refs, "skillworld") == "Hitendra1632/skillworld"

    @pytest.mark.parametrize("url, repo", [
        ("https://github.com/o/r", "o/r"),
        ("https://github.com/o/r/blob/main/x.py", "o/r"),
        ("https://github.com/o/r.git", "o/r"),
        ("https://github.com/topics/ai", None),
        ("https://example.com/o/r", None),
    ])
    def test_github_repo_from_url(self, url, repo):
        assert github_repo_from_url(url) == repo


# ── Dispatcher ───────────────────────────────────────────────────────────────

@pytest.fixture()
def dispatcher(tmp_path):
    d = MCPToolDispatcher(runtime=MagicMock(spec=["infer"]), project_root=tmp_path)
    with patch.object(MCPToolDispatcher, "_open_session", return_value=_FAKE_SESSION):
        yield d


def _run(dispatcher, tools, instruction, context, handler):
    calls: list[tuple[str, dict]] = []

    async def fake_call(session, name, arguments):
        calls.append((name, dict(arguments)))
        return handler(name, arguments)

    with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
        results = dispatcher.dispatch(tools_to_call=tools, instruction=instruction, context=context)
    return results, calls


def _hn_ok(title, url):
    return json.dumps({
        "query": title, "result_count": 1, "is_miss": False,
        "result_text": f"• {title} — Hacker News\n  \n  [{url}]\n  1 points · 0 comments",
    }), False


class TestHackerNewsFromEarlier:

    def test_uses_title_and_link(self, dispatcher):
        title = REFS[1]["title"]
        results, calls = _run(
            dispatcher, ["hacker_news_search"], "Find me the Skillworld Hacker News article.",
            {"earlier_results": REFS}, lambda n, a: _hn_ok(title, REFS[1]["url"]),
        )
        assert calls[0][1] == {"query": title, "url": "https://github.com/Hitendra1632/skillworld"}
        assert results[0].success is True
        assert "from_earlier_result=True" in results[0].parameters
        assert results[0].result.startswith("(This is the item listed earlier in this conversation:")

    def test_falls_back_to_normal_search(self, dispatcher):
        def handler(name, args):
            if "url" in args:
                return json.dumps({"query": "q", "result_text": "", "result_count": 0, "is_miss": True}), False
            return _hn_ok("Show HN: Skillworld", "https://github.com/Hitendra1632/skillworld")
        results, calls = _run(
            dispatcher, ["hacker_news_search"], "Find me the Skillworld Hacker News article.",
            {"earlier_results": REFS}, handler,
        )
        assert [c[1]["query"] for c in calls] == [REFS[1]["title"], "Skillworld"]
        assert results[0].success is True

    def test_no_reference_no_lookup(self, dispatcher):
        _, calls = _run(
            dispatcher, ["hacker_news_search"], "what is hacker news saying about Skillworld",
            {"earlier_results": REFS}, lambda n, a: _hn_ok("Show HN: Skillworld", "https://x.com"),
        )
        assert calls[0][1] == {"query": "Skillworld"}


class TestNewsFromEarlier:

    def test_pins_the_article(self, dispatcher):
        def handler(name, args):
            if name == "news_search":
                return json.dumps({
                    "query": args["query"], "result_count": 1, "is_miss": False,
                    "result_text": f"• {REFS[2]['title']} — The Washington Post\n  x\n  [{REFS[2]['url']}]",
                }), False
            return json.dumps({"error": "not needed"}), True
        _, calls = _run(dispatcher, ["news_search"], "tell me more about that Chipotle story", {"earlier_results": REFS}, handler)
        assert calls[0] == ("news_search", {"query": REFS[2]["title"], "url": REFS[2]["url"]})

    def test_general_news_request_not_pinned(self, dispatcher):
        _, calls = _run(
            dispatcher, ["news_search"], "news about Chipotle", {"earlier_results": REFS},
            lambda n, a: (json.dumps({"query": "q", "result_text": "", "result_count": 0, "is_miss": True}), False),
        )
        assert calls[0] == ("news_search", {"query": "Chipotle"})


class TestGithubFromEarlier:

    def _hit(self, name, args):
        full = args["query"].removeprefix("repo:") if args["query"].startswith("repo:") else "Mohansanjiv/skillworld"
        return json.dumps({
            "query": args["query"], "result_count": 1, "is_miss": False,
            "result_text": f"• {full} — GitHub\n  skillworld\n  [https://github.com/{full}]",
        }), False

    def test_the_repo_uses_linked_repo(self, dispatcher):
        # The 2026-12-18 turn that listed five repos named skillworld.
        results, calls = _run(dispatcher, ["github_search"], "Look up the skillworld repo on Github.", {"earlier_results": REFS}, self._hit)
        assert calls[0][1]["query"] == "repo:Hitendra1632/skillworld"
        assert "earlier result in this conversation linked to" in results[0].result.splitlines()[0]

    def test_bare_search_puts_linked_repo_first(self, dispatcher):
        results, calls = _run(dispatcher, ["github_search"], "search github for skillworld", {"earlier_results": REFS}, self._hit)
        assert [c[1]["query"] for c in calls] == ["skillworld", "repo:Hitendra1632/skillworld"]
        assert results[0].result.split("\n", 1)[1].startswith("• Hitendra1632/skillworld")

    def test_then_read_reads_it(self, dispatcher):
        def handler(name, args):
            if name == "github_read":
                return json.dumps({"owner": args["owner"], "repo": args["repo"], "path": None,
                                   "kind": "file", "content": "# skillworld", "truncated": False}), False
            return self._hit(name, args)
        results, calls = _run(
            dispatcher, ["github_search", "github_read"], "summarize the skillworld repo",
            {"earlier_results": REFS}, handler,
        )
        assert calls[-1] == ("github_read", {"owner": "Hitendra1632", "repo": "skillworld"})


# ── Controller ───────────────────────────────────────────────────────────────

class TestControllerRefs:

    def test_metadata_carries_refs(self):
        assert _answer_log_metadata({"result_refs": REFS}) == {"result_refs": REFS}
        assert _answer_log_metadata({"result_refs": []}) is None
        assert _answer_log_metadata({"github_confirmed_repo": "o/r", "result_refs": REFS[:1]}) == {
            "github_repo": "o/r", "result_refs": REFS[:1],
        }

    def test_reads_recent_turns_newest_first(self):
        older = {"title": "Old", "url": "https://e.com/old", "source": "", "tool": "news_search"}
        newer = {"title": "New", "url": "https://e.com/new", "source": "", "tool": "news_search"}
        entries = [
            {"role": "user", "content": "q1", "metadata": {}},
            {"role": "agent", "content": "a1", "metadata": {"result_refs": [older]}},
            {"role": "user", "content": "q2", "metadata": {}},
            {"role": "agent", "content": "a2", "metadata": {"result_refs": [newer, older]}},
        ]
        memory = MagicMock()
        memory.get_context_window.return_value = entries
        assert [r["url"] for r in _conversation_result_refs(memory, "conv")] == [
            "https://e.com/new", "https://e.com/old",
        ]

    def test_only_last_six_answers(self):
        entries = []
        for i in range(8):
            entries.append({"role": "agent", "content": "a", "metadata": {"result_refs": [
                {"title": f"T{i}", "url": f"https://e.com/{i}", "source": "", "tool": "news_search"},
            ]}})
        memory = MagicMock()
        memory.get_context_window.return_value = entries
        assert len(_conversation_result_refs(memory, "conv")) == 6

    def test_read_failure_is_empty(self):
        memory = MagicMock()
        memory.get_context_window.side_effect = RuntimeError("boom")
        assert _conversation_result_refs(memory, "conv") == []


class TestTrackingParams:
    """Phase D of PLAN_followups_and_history.md: the Show HN link was
    github.com/sergiotapia/magnetissimo?utm=hn, quoted as-is in the reply."""

    @pytest.mark.parametrize("url, expected", [
        ("https://github.com/sergiotapia/magnetissimo?utm=hn", "https://github.com/sergiotapia/magnetissimo"),
        ("https://example.com/a?utm_source=feed&id=7&utm_medium=x", "https://example.com/a?id=7"),
        ("https://example.com/a?fbclid=abc#top", "https://example.com/a#top"),
        ("https://example.com/a?id=7", "https://example.com/a?id=7"),
        ("https://example.com/a", "https://example.com/a"),
        ("https://news.ycombinator.com/item?id=50943890", "https://news.ycombinator.com/item?id=50943890"),
    ])
    def test_strip(self, url: str, expected: str):
        assert strip_tracking_params(url) == expected

    def test_refs_store_the_clean_link(self):
        result = SimpleNamespace(
            tool_name="hacker_news_search", success=True,
            result="• Show HN: Magnetissimo — Hacker News\n  x\n  [https://github.com/sergiotapia/magnetissimo?utm=hn]",
        )
        assert extract_refs([result])[0]["url"] == "https://github.com/sergiotapia/magnetissimo"

    def test_search_results_show_the_clean_link(self):
        text = format_results(
            [SearchResult(title="t", url="https://github.com/o/r?utm=hn", summary="s")],
            per_result_budget=100,
        )
        assert text.endswith("[https://github.com/o/r]")


# ── Follow-ups that point at an earlier result (Phase C of
#    PLAN_followups_and_history.md) ─────────────────────────────────────────

_LAST = [
    {"title": "Amazon taps Zipline for drone delivery", "url": "https://e.com/1", "source": "", "tool": "news_search"},
    {"title": "Google announces Gemini Helium", "url": "https://e.com/2", "source": "", "tool": "news_search"},
    {"title": "Micron shares slide", "url": "https://e.com/3", "source": "", "tool": "news_search"},
]


# The 2026-12-19 12:0x answer's shape: bullets in result order.
_LAST_ANSWER = (
    "Today's top business headlines:\n\n"
    "*   **Amazon and Zipline Partnership:** Amazon taps Zipline for its first drone delivery deal.\n"
    "*   **Google Gemini Helium:** Google announced Gemini Helium as a new lightweight model.\n"
    "*   **Market Updates:** Micron shares slide despite record results.\n"
)
# The 13:10 live answer's shape: grouped by theme, not in result order.
_THEMED_ANSWER = (
    "**Market Performance**\n"
    "*   **Stock Rally:** The Dow and Nasdaq closed higher for a third day.\n"
    "*   **Anthropic (ANT) Surge:** Anthropic's market capitalization crossed $2 trillion.\n"
    "**Corporate News**\n"
    "*   **Cash App Settlement:** Block Inc. (the operator of Cash App) has agreed to a $964 million "
    "settlement with federal prosecutors to resolve allegations of failing to prevent money laundering.\n"
)
_THEMED_REFS = [
    {"title": "Stock market today: Dow, S&P 500, Nasdaq rally for third day after Micron earnings - Yahoo",
     "url": "https://e.com/y", "source": "", "tool": "news_search"},
    {"title": "Stock Market Today: S&P 500 up 1%, Dow and Nasdaq climb as stocks rally for third day - MarketWatch",
     "url": "https://e.com/m", "source": "", "tool": "news_search"},
    {"title": "The company behind Cash App settles with DOJ for almost $1B over money laundering charges - NBC News",
     "url": "https://e.com/c", "source": "", "tool": "news_search"},
]


class TestOrdinals:

    @pytest.mark.parametrize("text, index", [
        ("Tell me more about the second one.", 2),
        ("the 2nd story", 2),
        ("what about number 3?", 3),
        ("open #1", 1),
        ("the last one", -1),
        ("summarize item 2", 2),
        ("the third headline please", 3),
    ])
    def test_ordinal(self, text, index):
        assert ordinal_index(text) == index

    @pytest.mark.parametrize("text", [
        "the first time I used it", "get a second opinion", "the number of stars", "top 3 stories",
        "second-hand laptops",
    ])
    def test_not_ordinal(self, text):
        assert ordinal_index(text) is None

    def test_counts_the_answers_list(self):
        assert resolve_reference("the second one", _LAST, _LAST, _LAST_ANSWER)["url"] == "https://e.com/2"
        assert resolve_reference("the last one", _LAST, _LAST, _LAST_ANSWER)["url"] == "https://e.com/3"
        assert resolve_reference("the fourth one", _LAST, _LAST, _LAST_ANSWER) is None

    def test_themed_answer_item_without_a_clear_result_defers(self):
        """ "The second one" of a themed answer is the Anthropic bullet, which
        no single result is about: None, so the model answers from history
        (live 2026-12-19 it fetched the MarketWatch story instead)."""
        assert resolve_reference("Tell me more about the second one.", _THEMED_REFS, _THEMED_REFS, _THEMED_ANSWER) is None
        assert resolve_reference("the third one", _THEMED_REFS, _THEMED_REFS, _THEMED_ANSWER)["url"] == "https://e.com/c"

    def test_answer_without_a_list_defers(self):
        assert resolve_reference("the second one", _LAST, _LAST, "Here is one story about Amazon.") is None

    def test_picks_in_order_shown(self):
        assert resolve_reference("the second one", _LAST, _LAST)["url"] == "https://e.com/2"
        assert resolve_reference("the last one", _LAST, _LAST)["url"] == "https://e.com/3"
        assert resolve_reference("the fifth one", _LAST, _LAST) is None
        assert resolve_reference("the second one", [], _LAST) is None


class TestResolveReference:

    def test_title_match_needs_every_name(self):
        assert find_title_ref(_LAST, "Google's Gemini Helium")["url"] == "https://e.com/2"
        assert find_title_ref(_LAST, "Google's Gemini Ultra") is None

    def test_more_about_prefers_latest_then_earlier(self):
        older = [{"title": "Rust 2.0 released", "url": "https://e.com/r", "source": "", "tool": "news_search"}]
        assert resolve_reference("tell me more about Rust 2.0", _LAST, _LAST + older)["url"] == "https://e.com/r"
        assert resolve_reference("tell me more about rust", _LAST, _LAST) is None

    def test_unnamed_pointer_needs_a_single_latest_result(self):
        one = _LAST[:1]
        assert resolve_reference("Summarize the top comments on that story.", one, one)["url"] == "https://e.com/1"
        assert resolve_reference("tell me more about that", one, one)["url"] == "https://e.com/1"
        assert resolve_reference("Summarize the top comments on that story.", _LAST, _LAST) is None

    def test_named_pointer_matches_title(self):
        assert resolve_reference("what did people say about that Micron story", _LAST, _LAST)["url"] == "https://e.com/3"

    @pytest.mark.parametrize("text, expected", [
        ("Tell me more about the second one.", True),
        ("Summarize the top comments on that story.", True),
        ("I want to know more about Google's Gemini Helium.", True),
        ("What's the weather like?", False),
        ("Write a haiku about autumn", False),
    ])
    def test_looks_like_reference(self, text, expected):
        assert looks_like_reference(text) is expected


class TestControllerEarlierRoute:

    def _ctrl(self, memory):
        return ControllerAgent(runtime=make_runtime(), agents=[make_conv_agent()], memory_manager=memory)

    def _seen(self, ctrl, instruction, context):
        seen: dict = {}

        def fake_route(instruction, context):
            seen.update(context)
            return RoutingPlan(agent="conversational_agent", fetch_episodic=False, fetch_rag=False)

        with patch.object(ctrl._planner, "route", side_effect=fake_route):
            ctrl.route_task(instruction, context)
        return seen

    def test_refs_reach_planner_then_are_removed(self, tmp_path):
        memory = MemoryManager(db_path=tmp_path / "refs.db")
        memory.add("user", "What are today's top business headlines?", metadata={}, task_id="c1")
        memory.add("agent", _LAST_ANSWER, metadata={"result_refs": _LAST}, task_id="c1")
        context = {"conversation_id": "c1"}
        seen = self._seen(self._ctrl(memory), "Tell me more about the second one.", context)
        assert [r["url"] for r in seen["route_last_results"]] == ["https://e.com/1", "https://e.com/2", "https://e.com/3"]
        assert seen["route_earlier_results"]
        assert seen["route_last_answer"] == seen["route_list_answer"] == _LAST_ANSWER
        assert not [k for k in context if k.startswith("route_")]

    def test_log_not_read_for_other_questions(self):
        memory = MagicMock()
        self._seen(self._ctrl(memory), "What's the weather like?", {"conversation_id": "c1"})
        memory.get_context_window.assert_not_called()

    def test_last_results_are_the_newest_turn_with_refs(self):
        memory = MagicMock()
        memory.get_context_window.return_value = [
            {"role": "agent", "content": "a1", "metadata": {"result_refs": _LAST}},
            {"role": "user", "content": "q", "metadata": {}},
            {"role": "agent", "content": "a2 (no tool)", "metadata": {}},
        ]
        found = _route_result_refs(memory, "c1")
        assert [r["url"] for r in found["last_results"]] == ["https://e.com/1", "https://e.com/2", "https://e.com/3"]
        assert found["list_results"] == found["last_results"]
        assert len(found["earlier_results"]) == 3
        assert found["last_answer"] == found["list_answer"] == "a1"

    def test_ordinals_count_the_newest_list_not_a_later_single_fetch(self):
        """Live 2026-12-19: after "Tell me more about the first one" fetched
        that article, "And the last one?" picked from the one-result fetch."""
        fetched = [{"title": "Amazon taps Zipline", "url": "https://e.com/1", "source": "", "tool": "url_fetch"}]
        memory = MagicMock()
        memory.get_context_window.return_value = [
            {"role": "agent", "content": _LAST_ANSWER, "metadata": {"result_refs": _LAST}},
            {"role": "user", "content": "Tell me more about the first one.", "metadata": {}},
            {"role": "agent", "content": "* Amazon taps Zipline for drone delivery", "metadata": {"result_refs": fetched}},
        ]
        found = _route_result_refs(memory, "c1")
        assert found["last_results"] == fetched
        assert found["list_results"] == _LAST and found["list_answer"] == _LAST_ANSWER
        ref = resolve_reference(
            "And the last one?", found["last_results"], found["earlier_results"], found["last_answer"],
            list_refs=found["list_results"], list_answer=found["list_answer"],
        )
        assert ref["url"] == "https://e.com/3"

    def test_section_ordinal_looks_past_a_later_list(self):
        """2026-12-20 replay: after the brief, a top-headlines reply came
        between it and "the first Hacker News story"."""
        brief_refs = [
            {"title": "Iran blockade strains Navy", "url": "https://e.com/navy", "source": "NBC", "tool": "news_search:daily_brief"},
            {"title": "Block Anthropic traffic from your websites", "url": "https://news.ycombinator.com/item?id=77",
             "source": "Hacker News", "tool": "news_search:daily_brief"},
        ]
        brief = "## US\n\n• Iran blockade strains Navy\n\n## Hacker News\n\n• Block Anthropic traffic from your websites"
        memory = MagicMock()
        memory.get_context_window.return_value = [
            {"role": "agent", "content": brief, "metadata": {"result_refs": brief_refs}},
            {"role": "user", "content": "What are the top US stories today?", "metadata": {}},
            {"role": "agent", "content": _LAST_ANSWER, "metadata": {"result_refs": _LAST}},
        ]
        text = "Summarize the comments on the first Hacker News story"
        found = _route_result_refs(memory, "c1", text)
        assert found["list_answer"] == brief
        ref = resolve_reference(
            text, found["last_results"], found["earlier_results"], found["last_answer"],
            list_refs=found["list_results"], list_answer=found["list_answer"],
        )
        assert ref["url"] == "https://news.ycombinator.com/item?id=77"
        # Without a section, ordinals still count the newest list.
        assert _route_result_refs(memory, "c1", "the second one")["list_results"] == _LAST

    def test_no_refs_is_empty(self):
        memory = MagicMock()
        memory.get_context_window.return_value = [{"role": "agent", "content": "a", "metadata": {}}]
        assert _route_result_refs(memory, "c1") == {}

    def test_logged_answer_text(self):
        assert _logged_answer_text("{'answer': 'line one\\n* item', 'sources': []}") == "line one\n* item"
        assert _logged_answer_text("plain text") == "plain text"
        assert _logged_answer_text("{not a dict literal") == "{not a dict literal"
        assert _logged_answer_text("{'answer': __import__('os')}") == "{'answer': __import__('os')}"


class TestPinEarlierRef:

    def test_hacker_news_pin(self):
        ctx: dict = {}
        ref = {"title": "Ask HN: x", "url": "https://news.ycombinator.com/item?id=50943890", "tool": "hacker_news_search"}
        keys = _pin_earlier_ref(ctx, ref, ["hacker_news_search"])
        assert ctx == {
            "hn_story_url": ref["url"], "web_search_queries": ["Ask HN: x"], "hn_story_id": "50943890",
        }
        assert sorted(keys) == sorted(ctx)

    def test_url_fetch_and_repo_pins(self):
        ctx: dict = {}
        _pin_earlier_ref(ctx, {"title": "t", "url": "https://e.com/2"}, ["url_fetch"])
        assert ctx == {"fetch_url": "https://e.com/2"}
        ctx = {}
        _pin_earlier_ref(ctx, {"title": "astral-sh/ruff", "url": "https://github.com/astral-sh/ruff"},
                         ["github_search", "github_read"])
        assert ctx == {"github_earlier_repo": "astral-sh/ruff"}

    def test_caller_keys_are_left_alone(self):
        ctx = {"fetch_url": "https://caller.example/x"}
        assert _pin_earlier_ref(ctx, {"title": "t", "url": "https://e.com/2"}, ["url_fetch"]) == []
        assert ctx == {"fetch_url": "https://caller.example/x"}

    def test_dispatch_reads_the_pinned_repo(self, tmp_path):
        seen: list = []

        async def fake_call(session, name, arguments):
            seen.append((name, arguments))
            if name == "github_read":
                return json.dumps({"owner": "astral-sh", "repo": "ruff", "path": "README.md",
                                   "kind": "file", "content": "ruff", "truncated": False}), False
            return json.dumps({"query": "q", "result_count": 1, "is_miss": False,
                               "result_text": "• astral-sh/ruff — GitHub\n  d\n  [https://github.com/astral-sh/ruff]"}), False

        d = MCPToolDispatcher(runtime=MagicMock(spec=["infer"]), project_root=tmp_path)
        with patch.object(MCPToolDispatcher, "_open_session", return_value=_FAKE_SESSION), \
             patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = d.dispatch(["github_search", "github_read"], "Summarize the second repo",
                                 {"github_earlier_repo": "astral-sh/ruff"})
        assert seen[0] == ("github_search", {"query": "repo:astral-sh/ruff", "kind": "repositories"})
        assert seen[1] == ("github_read", {"owner": "astral-sh", "repo": "ruff"})
        assert results[0].result.startswith("(Using astral-sh/ruff, the repo an earlier result")


class TestControllerPinsEarlierRef:
    """End to end through ControllerAgent: the first turn logs headline refs;
    "Tell me more about the second one." routes (real Planner) to url_fetch
    of the second article, and the pin is gone after dispatch."""

    def test_second_one_fetches_second_article(self, tmp_path):
        seen: list = []

        def fake_dispatch(tools_to_call, instruction, context):
            seen.append((list(tools_to_call), context.get("fetch_url")))
            if "news_search" in tools_to_call:
                text = "\n\n".join(f"• {r['title']} — x\n  s\n  [{r['url']}]" for r in _LAST)
                return [ToolResult(tool_name="news_search", parameters="", result=text)]
            return [ToolResult(tool_name=tools_to_call[0], parameters="", result="Title: t\nSource: x\n\nbody")]

        dispatcher = MagicMock()
        dispatcher.dispatch.side_effect = fake_dispatch
        ctrl = ControllerAgent(
            runtime=make_runtime(), agents=[make_conv_agent(answer=_LAST_ANSWER)],
            memory_manager=MemoryManager(db_path=tmp_path / "pin.db"),
        )
        patches = [
            patch.object(EpisodicMemoryReader, "by_recency", return_value=[]),
            patch.object(EpisodicMemoryReader, "by_similarity", return_value=[]),
            patch("localist.controller_agent.MCPToolDispatcher", return_value=dispatcher),
        ]
        for p in patches:
            p.start()
        try:
            ctx1 = {"conversation_id": "c1"}
            ctrl.handle_task({"instruction": "What are today's top business headlines?", "context": ctx1})
            ctx2 = {"conversation_id": "c1"}
            ctrl.handle_task({"instruction": "Tell me more about the second one.", "context": ctx2})
        finally:
            for p in reversed(patches):
                p.stop()
        assert seen[0][0] == ["news_search"]
        assert seen[1] == (["url_fetch"], "https://e.com/2")
        assert "fetch_url" not in ctx2



class TestPointsBack:
    """points_back() decides the prompt's [FOLLOW-UP] note (PLAN_history_cache_reuse.md,
    Phase F): only requests that point back without naming a new subject."""

    @pytest.mark.parametrize("text", [
        "Tell me more about the second one.",
        "Tell me more about that story",
        "tell me more about it",
        "Tell me more about those two",
        "number 3",
    ])
    def test_points_back(self, text):
        assert points_back(text)

    @pytest.mark.parametrize("text", [
        "I want to know more about Google's Gemini Helium.",
        "Tell me more about Nvidia",
        "What's the weather?",
        "",
    ])
    def test_names_a_subject(self, text):
        assert not points_back(text)
