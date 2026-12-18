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

from localist.controller_agent import _answer_log_metadata, _conversation_result_refs
from localist.mcp_tool_dispatcher import MCPToolDispatcher
from localist.result_refs import (
    extract_refs,
    find_repo_ref,
    find_story_ref,
    github_repo_from_url,
    refers_back,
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
        assert len(extract_refs([_tr("news_search", many)])) == 12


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
