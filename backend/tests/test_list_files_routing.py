"""
list_files routing (2026-12-08, PLAN_list_files_in_chat.md Phase 2):
Priority 2b, the "/files" slash command, LOCALIST_LIST_FILES_ENABLED, and the
controller passing the chosen folders to the dispatcher. MCP is mocked.

The two 2026-12-07 phrasings that got made-up answers are pinned verbatim.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from localist.controller_agent import ControllerAgent
from localist.memory_manager import EpisodicMemoryReader, MemoryManager
from localist.planner import Planner, RoutingPlan, list_files_kinds_for
from localist.prompt_builder import ToolResult
from tests.test_controller_phase4 import make_conv_agent, make_runtime as make_ctrl_runtime


def make_runtime():
    rt = MagicMock()
    rt.infer.return_value = "no"
    rt.embed.return_value = [0.0] * 768
    return rt


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("LOCALIST_LIST_FILES_ENABLED", raising=False)
    monkeypatch.setenv("SEARCH_PROVIDER", "brave")
    monkeypatch.setenv("BRAVE_API_KEY", "test-placeholder")


def route(instruction: str) -> RoutingPlan:
    return Planner(runtime=make_runtime()).route(instruction, context={})


# ── Priority 2b: what routes to list_files ──────────────────────────────────

class TestListFilesRoutes:

    @pytest.mark.parametrize("instruction, kinds", [
        # The two real 2026-12-07 requests, verbatim.
        ("Give me list of the files in currently in my wiki.", ["wiki"]),
        ("List all the file names in my wiki.", ["wiki"]),
        # Other phrasings.
        ("list the files in my wiki", ["wiki"]),
        ("Can you list my wiki pages?", ["wiki"]),
        ("What files are in my wiki?", ["wiki"]),
        ("which pages are in the wiki", ["wiki"]),
        ("How many pages are in my wiki?", ["wiki"]),
        ("show me my wiki", ["wiki"]),
        ("what’s in my raw folder", ["raw"]),
        ("What is in my raw folder?", ["raw"]),
        ("list the raw files", ["raw"]),
        ("show me the generated files", ["generated"]),
        ("list my saved files", ["generated"]),
        ("what documents are in my vault", ["wiki", "raw"]),
        ("list my wiki and raw files", ["wiki", "raw"]),
        ("list my files", []),
        ("What do I have in my documents?", []),
        ("show me all my files", []),
    ])
    def test_routes_to_list_files(self, instruction, kinds):
        plan = route(instruction)
        assert plan.tools_to_call == ["list_files"]
        assert plan.list_files_kinds == kinds
        assert plan.priority == 2
        assert plan.tool_signal_source == "keyword"
        assert plan.agent == "conversational_agent"
        assert plan.fetch_rag is False
        assert plan.fetch_episodic is False

    @pytest.mark.parametrize("instruction", [
        # Questions about what the files say, link to or cover.
        "what does my wiki say about the build order",
        "summarize my wiki page on the software stack",
        "what pages link to localist build order",
        "what mentions the design philosophy",
        "which files in my wiki are about Apple silicon",
        "which wiki pages cover the runtime tooling",
        "what's in my wiki about OCR",
        # Wikipedia, not the wiki.
        "list what wikipedia says about the transistor",
        "what does wikipedia say about lists",
        # Reading or writing one file stays file_op.
        "read the file notes.md in my wiki",
        # A list that isn't the user's folders.
        "list the planets in the solar system",
        "how many files can a folder hold",
        "what is a wiki",
        "show me the latest news",
        # A URL.
        "list the files at https://example.com/wiki",
    ])
    def test_does_not_route_to_list_files(self, instruction):
        assert "list_files" not in route(instruction).tools_to_call

    def test_ingest_still_wins(self):
        plan = route("ingest this and add to wiki, then list the files in my wiki")
        assert "list_files" not in plan.tools_to_call
        assert plan.priority == 1

    def test_memory_command_still_wins(self):
        plan = route("remember that I want you to list the files in my wiki every morning")
        assert "list_files" not in plan.tools_to_call
        assert plan.priority == 2
        assert plan.write_episode is True

    def test_diff_command_still_wins(self):
        plan = route("update the wiki page that lists my files")
        assert "list_files" not in plan.tools_to_call

    @pytest.mark.parametrize("value", ["false", "0", "no", "off", "OFF"])
    def test_kill_switch(self, monkeypatch, value):
        monkeypatch.setenv("LOCALIST_LIST_FILES_ENABLED", value)
        assert "list_files" not in route("List all the file names in my wiki.").tools_to_call

    def test_kill_switch_default_on(self, monkeypatch):
        monkeypatch.setenv("LOCALIST_LIST_FILES_ENABLED", "true")
        assert route("List all the file names in my wiki.").tools_to_call == ["list_files"]


class TestKindsFor:
    @pytest.mark.parametrize("text, kinds", [
        ("my wiki", ["wiki"]),
        ("the raw folder", ["raw"]),
        ("generated files", ["generated"]),
        ("saved files", ["generated"]),
        ("the vault", ["wiki", "raw"]),
        ("generated and wiki", ["wiki", "generated"]),
        ("all my files in the wiki", []),     # "my files" = all three
        ("wikipedia", None),
        ("nothing named", None),
    ])
    def test_kinds(self, text, kinds):
        assert list_files_kinds_for(text) == kinds


# ── "/files" ────────────────────────────────────────────────────────────────

class TestSlashFiles:
    @pytest.mark.parametrize("instruction, kinds", [
        ("/files", []),
        ("/FILES", []),
        ("/files wiki", ["wiki"]),
        ("/files raw", ["raw"]),
        ("/files generated", ["generated"]),
        ("/files saved", ["generated"]),
        ("/files raw wiki", ["wiki", "raw"]),
        ("/files vault", ["wiki", "raw"]),
        ("/files please", []),
    ])
    def test_slash_files(self, instruction, kinds):
        plan = route(instruction)
        assert plan.tools_to_call == ["list_files"]
        assert plan.list_files_kinds == kinds
        assert plan.priority == 0
        assert plan.tool_signal_source == "slash_command"

    def test_slash_files_ignores_kill_switch(self, monkeypatch):
        monkeypatch.setenv("LOCALIST_LIST_FILES_ENABLED", "false")
        assert route("/files wiki").tools_to_call == ["list_files"]

    def test_only_a_leading_command(self):
        assert route("what does /files do").tools_to_call != ["list_files"]

    def test_other_slash_commands_carry_no_kinds(self):
        assert route("/wikipedia the transistor").list_files_kinds == []


# ── Controller: the plan's folders reach the dispatcher and the prompt ──────

def _run(tmp_path, plan: RoutingPlan, initial_context: dict | None = None):
    seen: dict = {}

    def fake_dispatch(tools_to_call, instruction, context):
        seen["tools"] = list(tools_to_call)
        seen["kinds"] = context.get("list_files_kinds")
        return [ToolResult(tool_name="list_files", parameters="kinds=['wiki']",
                           result="wiki — 1 page (folder: wiki):\n- LISTED-PAGE-MARKER.md")]

    dispatcher = MagicMock()
    dispatcher.dispatch.side_effect = fake_dispatch
    conv = make_conv_agent()
    ctrl = ControllerAgent(
        runtime=make_ctrl_runtime(), agents=[conv],
        memory_manager=MemoryManager(db_path=tmp_path / "lf.db"),
    )
    patches = [
        patch.object(ctrl._planner, "route", return_value=plan),
        patch.object(EpisodicMemoryReader, "by_recency", return_value=[]),
        patch.object(EpisodicMemoryReader, "by_similarity", return_value=[]),
        patch("localist.controller_agent.MCPToolDispatcher", return_value=dispatcher),
    ]
    for p in patches:
        p.start()
    try:
        task = {"instruction": "List all the file names in my wiki."}
        if initial_context is not None:
            task["context"] = initial_context
        ctrl.handle_task(task)
    finally:
        for p in reversed(patches):
            p.stop()
    return seen, conv._received[0].context["_prebuilt_prompt"]


def _plan(kinds):
    return RoutingPlan(
        agent="conversational_agent", fetch_episodic=False, fetch_rag=False,
        tools_to_call=["list_files"], compound=True, priority=2,
        tool_signal_source="keyword", list_files_kinds=kinds,
    )


class TestControllerPassesKinds:
    def test_kinds_reach_dispatcher_and_listing_reaches_prompt(self, tmp_path):
        seen, prompt = _run(tmp_path, _plan(["wiki"]))
        assert seen == {"tools": ["list_files"], "kinds": ["wiki"]}
        assert "LISTED-PAGE-MARKER.md" in prompt

    def test_empty_kinds_overwrite_a_stale_choice(self, tmp_path):
        seen, _ = _run(tmp_path, _plan([]), initial_context={"list_files_kinds": ["raw"]})
        assert seen["kinds"] == []
