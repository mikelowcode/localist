"""
Remembered repo (PLAN_remember_stated_repo.md, Phases 1–2, 2026-12-11).

Once the user names a repo in a conversation ("My repository is
octo-org/sample-repo"), a later GitHub request in the same conversation that
names none ("Read me the release notes.") uses it. The controller finds the
newest owner/repo in this conversation's user turns and passes it as
context["github_conversation_repo"]; the dispatcher uses it only when the
request refers to the user's own repo, points back at it, names no project,
or names that repo. Phase 2: a repo a GitHub tool confirmed (a fetched
release or an exact repo: hit) is logged in that turn's answer metadata and
counts too, newest of the two kinds winning.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from localist.controller_agent import ControllerAgent
from localist.mcp_tool_dispatcher import (
    MCPToolDispatcher,
    _derive_github_query,
    _github_uses_remembered_repo,
    find_conversation_github_repo,
)
from localist.memory_manager import EpisodicMemoryReader, MemoryManager
from localist.planner import RoutingPlan
from localist.prompt_builder import ToolResult
from tests.support import make_conv_agent, make_runtime as make_ctrl_runtime

REMEMBERED = "octo-org/sample-repo"
_FAKE_SESSION = object()


# ── Which requests mean the remembered repo ─────────────────────────────────

class TestUsesRememberedRepo:

    @pytest.mark.parametrize("tool, instruction", [
        # 1. the user's own repo (the 2026-12-11 chat turn)
        ("github_release", "No, the .dmg file is just the packaged Mac app available on my public-beta repo. Compare the release notes"),
        ("github_release", "what's the latest release of our main repo"),
        ("github_search", "search my repo"),
        # 2. points back
        ("github_release", "what changed in the latest release of it"),
        ("github_search", "look it up on github"),
        ("github_search", "what's in the repo?"),
        # 3. names nothing (release only)
        ("github_release", "Read me the release notes."),
        ("github_release", "What's the latest release?"),
        ("github_release", "fetch the 0.1.9 release notes"),
        # 4. names the remembered repo
        ("github_release", "release notes for Sample-Repo"),
        ("github_search", "Search Github for sample-repo."),
        ("github_search", "search github for octo-org"),
        # 2 again, with repo-stats words (Phase J, the 2026-12-19 DMG test)
        ("github_search", "How many stars does the repo have?"),
        ("github_search", "what's the star count of it?"),
        ("github_search", "how many forks does that repo have"),
    ])
    def test_uses(self, tool: str, instruction: str):
        assert _github_uses_remembered_repo(instruction, REMEMBERED, tool) is True

    @pytest.mark.parametrize("tool, instruction", [
        ("github_release", "release notes for oMLX"),
        ("github_release", "Summarize the release notes for the latest release of ollama"),
        ("github_search", "Search Github for Ollama."),
        ("github_search", "search github for a pdf parser for my project"),
        ("github_search", "search github"),
        ("github_search", "How many stars does fastapi have?"),
    ])
    def test_does_not_use(self, tool: str, instruction: str):
        assert _github_uses_remembered_repo(instruction, REMEMBERED, tool) is False


class TestFindConversationRepo:

    def test_newest_user_mention_wins(self):
        entries = [
            {"role": "user", "content": "My repository is octo-org/first"},
            {"role": "agent", "content": "Noted."},
            {"role": "user", "content": "no, I meant github.com/octo-org/second"},
            {"role": "user", "content": "Read me the release notes."},
        ]
        assert find_conversation_github_repo(entries) == "octo-org/second"

    def test_model_answers_do_not_count(self):
        entries = [
            {"role": "user", "content": "what's a good HTTP client?"},
            {"role": "agent", "content": "Try psf/requests or encode/httpx."},
        ]
        assert find_conversation_github_repo(entries) is None

    def test_empty(self):
        assert find_conversation_github_repo([]) is None


# ── Dispatcher: the remembered repo in github_release / github_search ───────

@pytest.fixture()
def dispatcher(tmp_path):
    d = MCPToolDispatcher(runtime=MagicMock(spec=["infer"]), project_root=tmp_path)
    with patch.object(MCPToolDispatcher, "_open_session", return_value=_FAKE_SESSION):
        yield d


def _release_ok(owner: str, repo: str) -> str:
    return json.dumps({
        "owner": owner, "repo": repo, "tag_name": "v1", "name": "v1",
        "body": "RELEASE-BODY", "published_at": "x", "html_url": "y",
    })


def _search_ok(full_name: str) -> str:
    return json.dumps({
        "query": "q", "result_count": 1, "is_miss": False,
        "result_text": f"• {full_name} — GitHub\n  desc\n  [https://github.com/{full_name}]",
    })


def _record(seen: list):
    async def fake_call(session, name, arguments):
        seen.append((name, arguments))
        if name == "github_search":
            return _search_ok("someone-else/omlx"), False
        return _release_ok(arguments["owner"], arguments["repo"]), False
    return fake_call


class TestDispatcherRememberedRepo:

    def _run(self, dispatcher, tool, instruction, context):
        seen: list = []
        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=_record(seen)):
            results = dispatcher.dispatch(tools_to_call=[tool], instruction=instruction, context=context)
        return seen, results

    def test_release_uses_remembered_with_no_search(self, dispatcher):
        seen, results = self._run(
            dispatcher, "github_release", "Read me the release notes.",
            {"github_conversation_repo": REMEMBERED},
        )
        assert seen == [("github_release", {"owner": "octo-org", "repo": "sample-repo"})]
        assert len(results) == 1 and results[0].success
        assert results[0].result.startswith(
            "(Using octo-org/sample-repo, the repo named earlier in this conversation.)"
        )
        assert "RELEASE-BODY" in results[0].result

    def test_own_repo_request_uses_remembered_instead_of_asking(self, dispatcher):
        seen, results = self._run(
            dispatcher, "github_release",
            "No, the .dmg file is just the packaged Mac app available on my public-beta repo. Compare the release notes",
            {"github_conversation_repo": REMEMBERED},
        )
        assert [name for name, _ in seen] == ["github_release"]
        assert results[0].success

    def test_own_repo_request_with_nothing_remembered_still_asks(self, dispatcher):
        seen, results = self._run(
            dispatcher, "github_release",
            "Compare the release notes of my public-beta repo",
            {"github_conversation_repo": ""},
        )
        assert seen == []
        assert "refers to the user's own repo" in results[0].result

    def test_release_for_other_project_searches_as_before(self, dispatcher):
        seen, results = self._run(
            dispatcher, "github_release", "release notes for oMLX",
            {"github_conversation_repo": REMEMBERED},
        )
        assert [name for name, _ in seen] == ["github_search", "github_release"]
        assert seen[0][1]["query"] == "oMLX"
        assert "Using octo-org" not in results[-1].result

    def test_typed_repo_beats_remembered(self, dispatcher):
        seen, _ = self._run(
            dispatcher, "github_release", "release notes for cli/cli",
            {"github_conversation_repo": REMEMBERED},
        )
        assert seen == [("github_release", {"owner": "cli", "repo": "cli"})]

    def test_feed_pin_beats_remembered(self, dispatcher):
        seen, results = self._run(
            dispatcher, "github_release", "Summarize the release notes for the latest release",
            {"github_conversation_repo": REMEMBERED, "github_repo": "pinned-org/pinned", "github_tag": "v2"},
        )
        assert seen == [("github_release", {"owner": "pinned-org", "repo": "pinned", "tag": "v2"})]
        assert "Using " not in results[0].result

    def test_search_naming_remembered_repo_is_exact_lookup(self, dispatcher):
        seen, results = self._run(
            dispatcher, "github_search", "Search Github for sample-repo.",
            {"github_conversation_repo": REMEMBERED},
        )
        assert seen == [("github_search", {"query": "repo:octo-org/sample-repo", "kind": "repositories"})]
        assert results[0].result.startswith("(Using octo-org/sample-repo")

    def test_search_for_other_topic_untouched(self, dispatcher):
        seen, _ = self._run(
            dispatcher, "github_search", "Search Github for Ollama.",
            {"github_conversation_repo": REMEMBERED},
        )
        assert seen == [("github_search", {"query": "Ollama", "kind": "repositories"})]


class TestRepoStatsFollowUp:
    """Phase J of PLAN_tool_fetch_targeting.md (2026-12-19 DMG test): after
    reading allenai/molmoweb's README, "How many stars does the repo have?"
    searched GitHub for the whole sentence, missed, and the reply offered
    the user's own repos (from memory) instead."""

    def _run(self, dispatcher, instruction, context, response):
        seen: list = []

        async def fake_call(session, name, arguments):
            seen.append((name, arguments))
            return response, False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call=["github_search"], instruction=instruction, context=context,
            )
        return seen, results[0]

    def test_follow_up_uses_remembered_repo(self, dispatcher):
        seen, result = self._run(
            dispatcher, "How many stars does the repo have?",
            {"github_conversation_repo": "allenai/molmoweb"}, _search_ok("allenai/molmoweb"),
        )
        assert seen == [("github_search", {"query": "repo:allenai/molmoweb", "kind": "repositories"})]
        assert result.success
        assert result.result.startswith("(Using allenai/molmoweb, the repo named earlier")

    def test_follow_up_with_nothing_remembered_asks_without_searching(self, dispatcher):
        seen, result = self._run(
            dispatcher, "How many stars does the repo have?",
            {"github_conversation_repo": ""}, _search_ok("someone/repo"),
        )
        assert seen == []
        assert not result.success
        assert "no repo was named earlier in this conversation" in result.result
        assert "Don't suggest repos from memory" in result.result

    def test_miss_offers_only_the_remembered_repo(self, dispatcher):
        miss = json.dumps({"query": "q", "result_count": 0, "is_miss": True, "result_text": ""})
        seen, result = self._run(
            dispatcher, "Search Github for MolmoWeb2.",
            {"github_conversation_repo": "ollama/ollama"}, miss,
        )
        assert [args["query"] for _, args in seen] == ["MolmoWeb2"]
        assert not result.success
        assert result.result.startswith("ERROR: github_search found no repositories for 'MolmoWeb2'")
        assert result.result.endswith(
            "If they meant ollama/ollama (named earlier in this conversation), offer that "
            "repo; don't suggest any other."
        )

    def test_miss_with_nothing_remembered_suggests_nothing(self, dispatcher):
        miss = json.dumps({"query": "q", "result_count": 0, "is_miss": True, "result_text": ""})
        _, result = self._run(dispatcher, "Search Github for MolmoWeb2.", {}, miss)
        assert "named earlier" not in result.result
        assert "don't suggest repos from memory or earlier answers as guesses" in result.result


# ── Controller: the conversation's repo reaches the dispatcher ──────────────

def _plan(tools: list[str]) -> RoutingPlan:
    return RoutingPlan(
        agent="conversational_agent", fetch_episodic=False, fetch_rag=False,
        tools_to_call=tools, compound=bool(tools), priority=3 if tools else 6,
        tool_signal_source="keyword" if tools else None,
    )


def _run_turns(
    tmp_path, turns: list[tuple[str, list[str], str]],
    confirms: dict[str, str] | None = None, memory: MemoryManager | None = None,
) -> list[dict]:
    """Run (instruction, tools, conversation_id) turns through one controller;
    return what each dispatch saw for github_conversation_repo. `confirms`
    maps an instruction to the repo its fake GitHub tool "confirms" (written
    to context["github_confirmed_repo"], as the real dispatcher does)."""
    seen: list[dict] = []

    def fake_dispatch(tools_to_call, instruction, context):
        seen.append({
            "instruction": instruction,
            "has_key": "github_conversation_repo" in context,
            "repo": context.get("github_conversation_repo"),
            "stale_confirmed": context.get("github_confirmed_repo"),
        })
        if confirms and instruction in confirms:
            context["github_confirmed_repo"] = confirms[instruction]
        return [ToolResult(tool_name=tools_to_call[0], parameters="", result="ok result text")]

    dispatcher = MagicMock()
    dispatcher.dispatch.side_effect = fake_dispatch
    ctrl = ControllerAgent(
        runtime=make_ctrl_runtime(), agents=[make_conv_agent()],
        memory_manager=memory or MemoryManager(db_path=tmp_path / "rr.db"),
    )
    plans = [_plan(tools) for _, tools, _ in turns]
    patches = [
        patch.object(ctrl._planner, "route", side_effect=plans),
        patch.object(EpisodicMemoryReader, "by_recency", return_value=[]),
        patch.object(EpisodicMemoryReader, "by_similarity", return_value=[]),
        patch("localist.controller_agent.MCPToolDispatcher", return_value=dispatcher),
    ]
    for p in patches:
        p.start()
    try:
        for instruction, _, conversation_id in turns:
            ctrl.handle_task({"instruction": instruction, "context": {"conversation_id": conversation_id}})
    finally:
        for p in reversed(patches):
            p.stop()
    return seen


class TestControllerPassesConversationRepo:

    def test_repo_named_earlier_reaches_the_github_turn(self, tmp_path):
        seen = _run_turns(tmp_path, [
            ("My repository is octo-org/sample-repo", [], "conv-a"),
            ("Read me the release notes.", ["github_release"], "conv-a"),
        ])
        assert seen == [{
            "instruction": "Read me the release notes.", "has_key": True,
            "repo": REMEMBERED, "stale_confirmed": None,
        }]

    def test_other_conversation_does_not_see_it(self, tmp_path):
        seen = _run_turns(tmp_path, [
            ("My repository is octo-org/sample-repo", [], "conv-a"),
            ("Read me the release notes.", ["github_release"], "conv-b"),
        ])
        assert seen[0]["repo"] == ""

    def test_non_github_tool_turn_gets_no_key(self, tmp_path):
        seen = _run_turns(tmp_path, [
            ("My repository is octo-org/sample-repo", [], "conv-a"),
            ("look up the weather in Paris", ["web_search"], "conv-a"),
        ])
        assert seen[0]["has_key"] is False


# ── Phase 2: repos a GitHub tool confirmed ──────────────────────────────────

class TestFindConfirmedRepo:

    def test_confirmed_repo_in_answer_metadata_counts(self):
        entries = [
            {"role": "user", "content": "Search GitHub for Ollama."},
            {"role": "agent", "content": "ollama/ollama is…", "metadata": {"github_repo": "ollama/ollama"}},
            {"role": "user", "content": "read me its release notes"},
        ]
        assert find_conversation_github_repo(entries) == "ollama/ollama"

    def test_newer_typed_repo_beats_older_confirmed(self):
        entries = [
            {"role": "agent", "content": "x", "metadata": {"github_repo": "ollama/ollama"}},
            {"role": "user", "content": "now look at octo-org/sample-repo"},
        ]
        assert find_conversation_github_repo(entries) == REMEMBERED

    def test_newer_confirmed_beats_older_typed(self):
        entries = [
            {"role": "user", "content": "My repository is octo-org/sample-repo"},
            {"role": "agent", "content": "x", "metadata": {"github_repo": "ollama/ollama"}},
        ]
        assert find_conversation_github_repo(entries) == "ollama/ollama"

    def test_repo_named_in_answer_text_does_not_count(self):
        entries = [{"role": "agent", "content": "see ollama/ollama", "metadata": {"agent": "conv"}}]
        assert find_conversation_github_repo(entries) is None


class TestDispatcherConfirmsRepo:

    def _run(self, dispatcher, tool, instruction, context, fake_call):
        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            dispatcher.dispatch(tools_to_call=[tool], instruction=instruction, context=context)
        return context

    def test_release_resolved_by_search_confirms(self, dispatcher):
        ctx = self._run(dispatcher, "github_release", "release notes for oMLX", {}, _record([]))
        assert ctx["github_confirmed_repo"] == "someone-else/omlx"

    def test_typed_release_confirms(self, dispatcher):
        ctx = self._run(dispatcher, "github_release", "release notes for cli/cli", {"task_id": "t"}, _record([]))
        assert ctx["github_confirmed_repo"] == "cli/cli"

    def test_exact_repo_search_confirms(self, dispatcher):
        ctx = self._run(dispatcher, "github_search", "Search GitHub for ollama/ollama", {}, _record([]))
        assert ctx["github_confirmed_repo"] == "ollama/ollama"

    def test_bare_name_search_does_not_confirm_a_different_top_hit(self, dispatcher):
        # _record's top hit is someone-else/omlx, which isn't named "Ollama".
        ctx = self._run(dispatcher, "github_search", "Search GitHub for Ollama.", {}, _record([]))
        assert "github_confirmed_repo" not in ctx

    @pytest.mark.parametrize("instruction, top_hit", [
        ("Search GitHub for Ollama.", "ollama/ollama"),
        ("search github for open webui", "open-webui/open-webui"),
    ])
    def test_bare_name_search_confirms_exact_name_top_hit(self, dispatcher, instruction, top_hit):
        """Live check, 2026-12-11: "Search GitHub for Ollama." then "Now read
        me the release notes." fetched an older confirmed repo (oMLX)."""
        async def fake_call(session, name, arguments):
            return _search_ok(top_hit), False
        ctx = self._run(dispatcher, "github_search", instruction, {}, fake_call)
        assert ctx["github_confirmed_repo"] == top_hit

    def test_code_search_never_confirms(self, dispatcher):
        async def fake_call(session, name, arguments):
            return _search_ok("ollama/ollama"), False
        ctx = self._run(
            dispatcher, "github_search", "ollama", {"github_search_kind": "code"}, fake_call,
        )
        assert "github_confirmed_repo" not in ctx

    def test_failed_release_does_not_confirm(self, dispatcher):
        async def fake_call(session, name, arguments):
            return "Error executing tool github_release: ERROR: github_release — cli/cli has no releases", True
        ctx = self._run(dispatcher, "github_release", "release notes for cli/cli", {}, fake_call)
        assert "github_confirmed_repo" not in ctx


class TestControllerLogsConfirmedRepo:

    def test_confirmed_repo_carries_to_next_turn(self, tmp_path):
        seen = _run_turns(
            tmp_path,
            [
                ("Search GitHub for ollama/ollama", ["github_search"], "conv-a"),
                ("read me its release notes", ["github_release"], "conv-a"),
            ],
            confirms={"Search GitHub for ollama/ollama": "ollama/ollama"},
        )
        assert seen[1]["repo"] == "ollama/ollama"
        # popped before each dispatch, so the previous turn's value never leaks in
        assert seen[1]["stale_confirmed"] is None

    def test_stored_in_answer_metadata_not_text(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "meta.db")
        _run_turns(
            tmp_path, [("release notes for oMLX", ["github_release"], "conv-m")],
            confirms={"release notes for oMLX": "jundot/omlx"}, memory=mm,
        )
        agent_entries = [e for e in mm.get_context_window(task_id="conv-m", limit=None) if e["role"] == "agent"]
        assert agent_entries[-1]["metadata"]["github_repo"] == "jundot/omlx"
        assert "jundot/omlx" not in agent_entries[-1]["content"]

    def test_turn_without_confirmation_logs_nothing(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "none.db")
        _run_turns(tmp_path, [("Search GitHub for Ollama.", ["github_search"], "conv-n")], memory=mm)
        agent_entries = [e for e in mm.get_context_window(task_id="conv-n", limit=None) if e["role"] == "agent"]
        assert "github_repo" not in agent_entries[-1]["metadata"]


# ── Phase 3: watched and pinned repos as a name book ────────────────────────

from localist import github_watch  # noqa: E402
from localist.mcp_tool_dispatcher import (  # noqa: E402
    _github_known_repo_for_name,
    _github_owned_known_repos,
)

KNOWN = ["ollama/ollama", "jundot/omlx", "octo-org/localist", "octo-org/notes-app"]


class TestKnownRepoHelpers:

    @pytest.mark.parametrize("query, expected", [
        ("Localist", "octo-org/localist"),
        ("oMLX", "jundot/omlx"),
        ("notes app", "octo-org/notes-app"),
        ("something else", None),
    ])
    def test_name_match(self, query, expected):
        assert _github_known_repo_for_name(query, KNOWN) == expected

    def test_two_repos_with_the_name_is_no_match(self):
        assert _github_known_repo_for_name("localist", KNOWN + ["other/Localist"]) is None

    def test_owned(self):
        assert _github_owned_known_repos(KNOWN, "Octo-Org") == ["octo-org/localist", "octo-org/notes-app"]
        assert _github_owned_known_repos(KNOWN, None) == []


class TestDispatcherKnownRepos:

    def _run(self, dispatcher, tool, instruction, context, fake_call):
        seen: list = []

        async def wrapped(session, name, arguments):
            seen.append((name, arguments))
            return await fake_call(session, name, arguments)

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=wrapped):
            results = dispatcher.dispatch(tools_to_call=[tool], instruction=instruction, context=context)
        return seen, results

    async def _release(self, session, name, arguments):
        return _release_ok(arguments["owner"], arguments["repo"]), False

    def test_release_bare_name_uses_known_repo_without_search(self, dispatcher):
        ctx = {"github_known_repos": KNOWN}
        seen, results = self._run(dispatcher, "github_release", "release notes for oMLX", ctx, self._release)
        assert seen == [("github_release", {"owner": "jundot", "repo": "omlx"})]
        assert results[0].result.startswith("(Using jundot/omlx, a repo the user watches or pins on GitHub.)")
        assert ctx["github_confirmed_repo"] == "jundot/omlx"

    def test_release_own_repo_single_owned(self, dispatcher):
        ctx = {"github_known_repos": ["ollama/ollama", "octo-org/localist"], "github_login": "octo-org"}
        seen, results = self._run(
            dispatcher, "github_release", "Compare the release notes of my public-beta repo", ctx, self._release,
        )
        assert seen == [("github_release", {"owner": "octo-org", "repo": "localist"})]
        assert "the user's own repo" in results[0].result.splitlines()[0]

    def test_release_own_repo_several_owned_asks_which(self, dispatcher):
        ctx = {"github_known_repos": KNOWN, "github_login": "octo-org"}
        seen, results = self._run(
            dispatcher, "github_release", "Compare the release notes of my public-beta repo", ctx, self._release,
        )
        assert seen == []
        assert "octo-org/localist, octo-org/notes-app" in results[0].result
        assert "Ask which one" in results[0].result

    def test_release_own_repo_no_login_still_asks_for_owner_repo(self, dispatcher):
        ctx = {"github_known_repos": KNOWN}
        seen, results = self._run(
            dispatcher, "github_release", "Compare the release notes of my public-beta repo", ctx, self._release,
        )
        assert seen == []
        assert "Ask the user for the exact owner/repo name" in results[0].result

    def test_remembered_beats_owned(self, dispatcher):
        ctx = {"github_known_repos": KNOWN, "github_login": "octo-org",
               "github_conversation_repo": REMEMBERED}
        seen, _ = self._run(
            dispatcher, "github_release", "Compare the release notes of my public-beta repo", ctx, self._release,
        )
        assert seen == [("github_release", {"owner": "octo-org", "repo": "sample-repo"})]

    def test_search_puts_known_repo_first_and_keeps_others(self, dispatcher):
        async def fake_call(session, name, arguments):
            if arguments["query"] == "repo:octo-org/localist":
                return _search_ok("octo-org/localist"), False
            return json.dumps({
                "query": arguments["query"], "result_count": 3, "is_miss": False,
                "result_text": "\n\n".join(
                    f"• {n} — GitHub\n  desc\n  [https://github.com/{n}]"
                    for n in ("clips/metameric", "octo-org/localist", "someone/localist")
                ),
            }), False

        ctx = {"github_known_repos": KNOWN}
        seen, results = self._run(dispatcher, "github_search", "Search Github for Localist.", ctx, fake_call)
        assert [a["query"] for _, a in seen] == ["Localist", "repo:octo-org/localist"]
        text = results[0].result
        assert text.startswith("(Using octo-org/localist, a repo the user watches or pins on GitHub.)")
        order = [line for line in text.splitlines() if line.startswith("• ")]
        assert order == ["• octo-org/localist — GitHub", "• clips/metameric — GitHub", "• someone/localist — GitHub"]
        assert ctx["github_confirmed_repo"] == "octo-org/localist"

    def test_search_known_repo_already_top_is_one_call(self, dispatcher):
        async def fake_call(session, name, arguments):
            return _search_ok("ollama/ollama"), False
        seen, results = self._run(
            dispatcher, "github_search", "Search Github for Ollama.", {"github_known_repos": KNOWN}, fake_call,
        )
        assert len(seen) == 1
        assert not results[0].result.startswith("(Using")

    def test_search_known_lookup_failure_leaves_result(self, dispatcher):
        async def fake_call(session, name, arguments):
            if arguments["query"].startswith("repo:"):
                return "Error executing tool github_search: ERROR: github_search failed — 422", True
            return json.dumps({
                "query": "q", "result_count": 1, "is_miss": False,
                "result_text": "• clips/metameric — GitHub\n  A Localist-style metadata tool\n"
                               "  [https://github.com/clips/metameric]",
            }), False
        _, results = self._run(
            dispatcher, "github_search", "Search Github for Localist.", {"github_known_repos": KNOWN}, fake_call,
        )
        assert results[0].result.startswith("• clips/metameric")

    def test_search_my_repo_single_owned_is_exact_lookup(self, dispatcher):
        async def fake_call(session, name, arguments):
            return _search_ok("octo-org/localist"), False
        seen, results = self._run(
            dispatcher, "github_search", "search my repo",
            {"github_known_repos": ["ollama/ollama", "octo-org/localist"], "github_login": "octo-org"}, fake_call,
        )
        assert seen[0][1]["query"] == "repo:octo-org/localist"
        assert "the user's own repo" in results[0].result.splitlines()[0]

    def test_search_my_repo_several_owned_asks(self, dispatcher):
        async def fake_call(session, name, arguments):
            raise AssertionError("no call expected")
        seen, results = self._run(
            dispatcher, "github_search", "search my repo",
            {"github_known_repos": KNOWN, "github_login": "octo-org"}, fake_call,
        )
        assert seen == [] and "Ask which one" in results[0].result


class TestControllerKnownReposAndLogin:

    def _mm(self, tmp_path) -> MemoryManager:
        mm = MemoryManager(db_path=tmp_path / "known.db")
        mm.set_github_watch_cache([
            {"key": "ollama/ollama", "label": "ollama/ollama"},
            {"key": "_watch_feed_error", "label": "GitHub Watch Feed"},
            {"key": "Octo-Org/Localist", "label": "Octo-Org/Localist"},
        ])
        mm.set_pinned_github_repos(["octo-org/localist", "jundot/omlx"])
        return mm

    def _capture(self, tmp_path, mm, instruction, monkeypatch, prior=None):
        calls: list = []
        monkeypatch.setattr(github_watch, "github_login", lambda token=None: calls.append(1) or "octo-org")
        seen: list[dict] = []

        def fake_dispatch(tools_to_call, instruction, context):
            seen.append({k: context.get(k) for k in ("github_known_repos", "github_login")})
            return [ToolResult(tool_name=tools_to_call[0], parameters="", result="ok result text")]

        dispatcher = MagicMock()
        dispatcher.dispatch.side_effect = fake_dispatch
        ctrl = ControllerAgent(runtime=make_ctrl_runtime(), agents=[make_conv_agent()], memory_manager=mm)
        turns = (prior or []) + [(instruction, ["github_release"])]
        patches = [
            patch.object(ctrl._planner, "route", side_effect=[_plan(t) for _, t in turns]),
            patch.object(EpisodicMemoryReader, "by_recency", return_value=[]),
            patch.object(EpisodicMemoryReader, "by_similarity", return_value=[]),
            patch("localist.controller_agent.MCPToolDispatcher", return_value=dispatcher),
        ]
        for p in patches:
            p.start()
        try:
            for text, _ in turns:
                ctrl.handle_task({"instruction": text, "context": {"conversation_id": "conv-k"}})
        finally:
            for p in reversed(patches):
                p.stop()
        return seen[-1], len(calls)

    def test_known_repos_from_watch_cache_and_pins(self, tmp_path, monkeypatch):
        seen, _ = self._capture(tmp_path, self._mm(tmp_path), "release notes for oMLX", monkeypatch)
        assert seen["github_known_repos"] == ["ollama/ollama", "Octo-Org/Localist", "jundot/omlx"]

    def test_login_looked_up_only_for_my_repo_with_nothing_remembered(self, tmp_path, monkeypatch):
        seen, calls = self._capture(tmp_path, self._mm(tmp_path), "release notes for oMLX", monkeypatch)
        assert calls == 0 and seen["github_login"] is None
        seen, calls = self._capture(
            tmp_path, self._mm(tmp_path), "release notes of my main repo", monkeypatch,
        )
        assert calls == 1 and seen["github_login"] == "octo-org"

    def test_no_login_lookup_when_a_repo_is_remembered(self, tmp_path, monkeypatch):
        seen, calls = self._capture(
            tmp_path, self._mm(tmp_path), "release notes of my main repo", monkeypatch,
            prior=[("My repository is octo-org/sample-repo", [])],
        )
        assert calls == 0


class TestGithubLogin:

    def setup_method(self):
        github_watch._LOGIN_CACHE.clear()

    def test_no_token_no_call(self, monkeypatch):
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        with patch.object(github_watch.httpx, "get") as get:
            assert github_watch.github_login() is None
        get.assert_not_called()

    def test_cached_per_token(self):
        resp = MagicMock()
        resp.json.return_value = {"login": "octo-org"}
        with patch.object(github_watch.httpx, "get", return_value=resp) as get:
            assert github_watch.github_login("placeholder-token-a") == "octo-org"
            assert github_watch.github_login("placeholder-token-a") == "octo-org"
            assert get.call_count == 1
            github_watch.github_login("placeholder-token-b")
            assert get.call_count == 2

    def test_failure_not_retried_within_window(self):
        with patch.object(github_watch.httpx, "get", side_effect=RuntimeError("down")) as get:
            assert github_watch.github_login("placeholder-token-c") is None
            assert github_watch.github_login("placeholder-token-c") is None
            assert get.call_count == 1


# ── Controller: the routing hint for "How many stars does it have?" ─────────

class TestControllerRouteHint:
    """Phase K: ControllerAgent._route puts the conversation's repo in
    context["github_route_repo"] for a stats question that points back,
    reads the log only for such a question, and removes the key after
    routing."""

    def _ctrl(self, memory):
        return ControllerAgent(
            runtime=make_ctrl_runtime(), agents=[make_conv_agent()], memory_manager=memory,
        )

    def _seen_context(self, ctrl, instruction, context):
        seen: dict = {}

        def fake_route(instruction, context):
            seen.update(context)
            return _plan([])

        with patch.object(ctrl._planner, "route", side_effect=fake_route):
            ctrl.route_task(instruction, context)
        return seen

    def test_remembered_repo_reaches_planner_then_is_removed(self, tmp_path):
        memory = MemoryManager(db_path=tmp_path / "hint.db")
        memory.add("user", "Find allenai/molmoweb on Github and sumarize the README file.",
                   metadata={}, task_id="c1")
        ctrl = self._ctrl(memory)
        context = {"conversation_id": "c1"}
        seen = self._seen_context(ctrl, "How many stars does it have?", context)
        assert seen["github_route_repo"] == "allenai/molmoweb"
        assert "github_route_repo" not in context

    def test_other_conversation_gets_no_hint(self, tmp_path):
        memory = MemoryManager(db_path=tmp_path / "hint.db")
        memory.add("user", "Find allenai/molmoweb on Github", metadata={}, task_id="c1")
        seen = self._seen_context(self._ctrl(memory), "How many stars does it have?", {"conversation_id": "c2"})
        assert "github_route_repo" not in seen

    def test_log_not_read_for_other_questions(self):
        memory = MagicMock()
        seen = self._seen_context(self._ctrl(memory), "What's the weather like?", {"conversation_id": "c1"})
        memory.get_context_window.assert_not_called()
        assert "github_route_repo" not in seen


# ── Newest reference wins; README with no repo named (Phase D of
#    PLAN_followups_and_history.md, the 2026-12-19 DMG test) ────────────────

# The 12:26–12:27 turns, as logged: the Show HN result linked Magnetissimo
# (with ?utm=hn) and, further down, asciimoo/hister; the answer named only
# Magnetissimo.
_MAGNETISSIMO_ANSWER = (
    "{'answer': 'The Show HN post about a self-hosted search engine is **Magnetissimo**, a "
    "self-hosted torrent search engine written in Elixir.\\n\\n**Reasoning**\\nFrom the "
    "`hacker_news_search` tool results:\\n*   **Project:** Magnetissimo\\n*   **Source:** "
    "[https://github.com/sergiotapia/magnetissimo?utm=hn]', 'sources': [], 'grounded': False}"
)
_MAGNETISSIMO_REFS = [
    {"title": "Show HN: Magnetissimo – Self-hosted torrent search engine written in Elixir",
     "url": "https://github.com/sergiotapia/magnetissimo?utm=hn", "source": "Hacker News",
     "tool": "hacker_news_search"},
    {"title": "MeiliSearch: Self hosted search engine with a RESTful API",
     "url": "https://docs.meilisearch.com/", "source": "Hacker News", "tool": "hacker_news_search"},
    {"title": "Hister: A private, self-hosted search engine for the browser history and files",
     "url": "https://github.com/asciimoo/hister", "source": "Hacker News", "tool": "hacker_news_search"},
]
_UV_TURNS = [
    {"role": "user", "content": "What's the latest release of astral-sh/uv?"},
    {"role": "agent", "content": "{'answer': 'The latest release of `astral-sh/uv` is 0.14.0.'}",
     "metadata": {"github_repo": "astral-sh/uv"}},
]
_SHOW_HN_TURNS = [
    {"role": "user", "content": "Find the Show HN post about a self-hosted search engine."},
    {"role": "agent", "content": _MAGNETISSIMO_ANSWER, "metadata": {"result_refs": _MAGNETISSIMO_REFS}},
]


class TestNewestReferenceWins:

    def test_show_hn_link_beats_older_confirmed_repo(self):
        """12:27: "Look up its repo on GitHub" searched repo:astral-sh/uv."""
        entries = _UV_TURNS + _SHOW_HN_TURNS + [{"role": "user", "content": "Look up its repo on GitHub"}]
        assert find_conversation_github_repo(entries) == "sergiotapia/magnetissimo"

    def test_one_linked_repo_counts_without_being_named(self):
        entries = _UV_TURNS + [
            {"role": "user", "content": "find the skillworld HN post"},
            {"role": "agent", "content": "Here it is.", "metadata": {"result_refs": [
                {"title": "Show HN: Skillworld", "url": "https://github.com/Hitendra1632/skillworld",
                 "source": "Hacker News", "tool": "hacker_news_search"},
            ]}},
        ]
        assert find_conversation_github_repo(entries) == "Hitendra1632/skillworld"

    @pytest.mark.parametrize("answer", [
        "Two projects: Magnetissimo and Hister.",
        "Here are some self-hosted search engines.",
    ])
    def test_several_linked_and_not_one_named_is_ambiguous(self, answer: str):
        """Ambiguous newest reference: None, not the older astral-sh/uv."""
        entries = _UV_TURNS + [
            {"role": "user", "content": "self-hosted search engines on HN?"},
            {"role": "agent", "content": answer, "metadata": {"result_refs": _MAGNETISSIMO_REFS}},
        ]
        assert find_conversation_github_repo(entries) is None

    def test_github_search_listing_does_not_count(self):
        entries = _UV_TURNS + [
            {"role": "user", "content": "search github for readme summarizers"},
            {"role": "agent", "content": "Found pranavv444/ai-summarizer.", "metadata": {"result_refs": [
                {"title": "pranavv444/ai-summarizer", "url": "https://github.com/pranavv444/ai-summarizer",
                 "source": "GitHub", "tool": "github_search"},
            ]}},
        ]
        assert find_conversation_github_repo(entries) == "astral-sh/uv"

    def test_turn_without_repo_links_is_skipped(self):
        entries = _UV_TURNS + [
            {"role": "user", "content": "news about rust"},
            {"role": "agent", "content": "Rust news.", "metadata": {"result_refs": [
                {"title": "Rust 2.0", "url": "https://example.com/rust", "source": "x", "tool": "news_search"},
            ]}},
        ]
        assert find_conversation_github_repo(entries) == "astral-sh/uv"

    def test_newer_typed_repo_still_wins(self):
        entries = _SHOW_HN_TURNS + [{"role": "user", "content": "actually, look at astral-sh/ruff"}]
        assert find_conversation_github_repo(entries) == "astral-sh/ruff"


class TestReadmeWithNoRepoNamed:

    @pytest.mark.parametrize("instruction", [
        "Summarize the README.",          # 12:24, verbatim
        "Summarize the README",           # 12:27, verbatim
        "give me a summary of the readme.md",
        "show me the file setup.py",
        "what's in the docs",
    ])
    def test_read_request_uses_remembered(self, instruction: str):
        assert _github_uses_remembered_repo(instruction, "astral-sh/uv", "github_search") is True

    @pytest.mark.parametrize("instruction", [
        "Summarize the ollama README",
        "show me setup.py in the fastapi repo",
    ])
    def test_read_request_naming_a_project_does_not(self, instruction: str):
        assert _github_uses_remembered_repo(instruction, "astral-sh/uv", "github_search") is False

    def test_derived_query_is_empty_not_the_sentence(self):
        assert _derive_github_query("Summarize the README.") == ""

    def _run(self, dispatcher, instruction, context):
        seen: list = []

        async def fake_call(session, name, arguments):
            seen.append((name, arguments))
            if name == "github_read":
                return json.dumps({
                    "owner": arguments["owner"], "repo": arguments["repo"], "path": "README.md",
                    "kind": "file", "content": "uv is fast", "truncated": False,
                }), False
            return _search_ok("astral-sh/uv"), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call=["github_search", "github_read"], instruction=instruction, context=context,
            )
        return seen, results

    def test_12_24_chain_reads_the_remembered_readme(self, dispatcher):
        seen, results = self._run(
            dispatcher, "Summarize the README.", {"github_conversation_repo": "astral-sh/uv"},
        )
        assert seen == [
            ("github_search", {"query": "repo:astral-sh/uv", "kind": "repositories"}),
            ("github_read", {"owner": "astral-sh", "repo": "uv"}),
        ]
        assert results[1].success and "uv is fast" in results[1].result

    def test_12_27_chain_reads_the_show_hn_repo(self, dispatcher):
        entries = _UV_TURNS + _SHOW_HN_TURNS
        remembered = find_conversation_github_repo(entries)
        seen, results = self._run(
            dispatcher, "Summarize the README", {"github_conversation_repo": remembered},
        )
        assert seen[0] == ("github_search", {"query": "repo:sergiotapia/magnetissimo", "kind": "repositories"})
        assert seen[1] == ("github_read", {"owner": "sergiotapia", "repo": "magnetissimo"})

    def test_nothing_remembered_asks_without_searching(self, dispatcher):
        seen, results = self._run(dispatcher, "Summarize the README.", {"github_conversation_repo": ""})
        assert seen == []
        assert not results[0].success
        assert "no repo was named earlier in this conversation" in results[0].result
        assert "README" in results[0].result
        assert not results[1].success   # github_read: nothing confirmed to read

    def test_bare_search_github_asks_what_to_look_for(self, dispatcher):
        seen, results = self._run(dispatcher, "search github", {})
        assert seen == []
        assert "doesn't say what to look for" in results[0].result
