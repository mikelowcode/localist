"""Slot 5c — the "tools already ran" note (PLAN_tool_fetch_targeting.md,
Phase E, 2026-12-18)."""

from __future__ import annotations

from datetime import datetime

from localist.prompt_builder import PromptBuilder, ToolResult

_OK = ToolResult(tool_name="github_search", parameters="query='repo:o/r'", result="• o/r — GitHub", success=True)
_FAIL = ToolResult(tool_name="github_read", parameters="repo=''", result="ERROR: github_read — nothing was read", success=False)


def _prompt(**kw) -> str:
    _, prompt = PromptBuilder().build(instruction="summarize o/r", current_datetime=datetime(2026, 12, 18), **kw)
    return prompt


def test_present_after_tool_results():
    prompt = _prompt(tool_results=[_OK])
    assert "[TOOL NOTE]" in prompt
    assert prompt.index("[TOOL RESULTS]") < prompt.index("[TOOL NOTE]") < prompt.index("[INSTRUCTION]")
    assert "Never say you will search, fetch, look up or check something." in prompt


def test_present_with_only_failures():
    prompt = _prompt(tool_failures=[_FAIL])
    assert prompt.index("[TOOL FAILED]") < prompt.index("[TOOL NOTE]")


def test_absent_without_tools():
    assert "[TOOL NOTE]" not in _prompt()
