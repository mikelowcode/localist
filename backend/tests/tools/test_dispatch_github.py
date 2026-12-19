"""
MCPToolDispatcher GitHub tools: github_search, github_read and
github_release — query derivation, typed owner/repo, reading a README from
chat, relevance, and misses that reach the model.

Split out of test_mcp_tool_dispatcher.py on 2026-12-18 (test consolidation, Phase D).
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from localist.mcp_tool_dispatcher import MCPToolDispatcher, _derive_github_query, _extract_github_owner_repo

# dispatcher and the autouse _search_key_saved are fixtures: importing them
# registers them for this file only.
from tests.tools.dispatch_support import (  # noqa: F401
    _search_key_saved,
    dispatcher,
)


class TestGithubSearch:
    """
    github_search: single query, no fallback tier (see
    _run_github_search's docstring) — a miss or tool-level error both just
    produce one success=False ToolResult, unlike news_search's two-tier
    fallback chain.
    """

    def test_success_returns_single_result(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert name == "github_search"
            assert arguments["kind"] == "repositories"
            return json.dumps({
                "query": arguments["query"], "result_text": "• tiangolo/fastapi — GitHub\n  ...",
                "result_count": 1, "is_miss": False,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "look up the FastAPI github repo",
                context       = {},
            )

        assert len(results) == 1
        assert results[0].tool_name == "github_search"
        assert results[0].success is True

    def test_context_kind_overrides_default(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert arguments["kind"] == "code"
            return json.dumps({
                "query": arguments["query"], "result_text": "x", "result_count": 1, "is_miss": False,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "search github for pdf parsers",
                context       = {"github_search_kind": "code"},
            )
        assert results[0].success is True

    def test_miss_returns_success_false(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return json.dumps({
                "query": arguments["query"], "result_text": "", "result_count": 0, "is_miss": True,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "look up some obscure github repo",
                context       = {},
            )
        assert len(results) == 1
        assert results[0].success is False
        # Phase C: a miss names the query and starts with "ERROR:" so
        # controller_agent routes it to [TOOL FAILED] instead of dropping it.
        assert results[0].result.startswith("ERROR: github_search found no repositories for 'obscure'")
        assert "owner/repo" in results[0].result

    def test_tool_level_error_normalized_via_shared_helper(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return "Error executing tool github_search: ERROR: github_search failed — boom", True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "search github for something",
                context       = {},
            )
        assert results[0].success is False
        assert results[0].result == "ERROR: github_search failed — boom"

    def test_connection_failure_returns_graceful_error(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            raise ConnectionRefusedError("Connection refused")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "search github for something",
                context       = {},
            )
        assert len(results) == 1
        assert results[0].success is False
        assert "unreachable" in results[0].result


class TestGithubRead:
    """
    github_read with a caller-pinned context["github_repo"] (the Feed
    panel's pin). Chat-routed reads (search, then read) are in
    TestGithubReadFromChat.
    """

    def test_success_passes_owner_repo_and_path(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert name == "github_read"
            assert arguments == {"owner": "anthropics", "repo": "claude-code", "path": "README.md"}
            return json.dumps({
                "owner": "anthropics", "repo": "claude-code", "path": "README.md",
                "kind": "file", "content": "hello", "truncated": False,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_read"],
                instruction   = "read the readme",
                context       = {"github_repo": "anthropics/claude-code", "github_path": "README.md"},
            )

        assert len(results) == 1
        assert results[0].tool_name == "github_read"
        assert results[0].success is True
        assert results[0].result == (
            "Contents of README.md in anthropics/claude-code "
            "[https://github.com/anthropics/claude-code]:\nhello"
        )

    def test_omitted_path_reads_readme(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert arguments == {"owner": "o", "repo": "r"}
            return json.dumps({
                "owner": "o", "repo": "r", "path": None, "kind": "file",
                "content": "readme", "truncated": False,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_read"],
                instruction   = "read this repo",
                context       = {"github_repo": "o/r"},
            )
        assert results[0].success is True

    def test_missing_github_repo_returns_error_without_calling_mcp(self, dispatcher: MCPToolDispatcher):
        fake_call = MagicMock()
        with patch.object(MCPToolDispatcher, "_call_mcp_tool", fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_read"],
                instruction   = "read the readme",
                context       = {},
            )
        assert results[0].success is False
        assert results[0].result.startswith("ERROR: github_read — nothing was read")
        assert "ask which owner/repo" in results[0].result
        fake_call.assert_not_called()

    def test_tool_level_error_normalized_via_shared_helper(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return "Error executing tool github_read: ERROR: github_read — o/r/missing.py not found", True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_read"],
                instruction   = "read this file",
                context       = {"github_repo": "o/r", "github_path": "missing.py"},
            )
        assert results[0].success is False
        assert results[0].result == "ERROR: github_read — o/r/missing.py not found"

    def test_connection_failure_returns_graceful_error(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            raise ConnectionRefusedError("Connection refused")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_read"],
                instruction   = "read this repo",
                context       = {"github_repo": "o/r"},
            )
        assert results[0].success is False
        assert "unreachable" in results[0].result


def _readme_ok(owner: str, repo: str, content: str = "# Project\nIt does things.", path=None, kind="file", truncated=False) -> str:
    return json.dumps({
        "owner": owner, "repo": repo, "path": path, "kind": kind,
        "content": content, "truncated": truncated,
    })


def _github_search_many(*full_names: str) -> str:
    return json.dumps({
        "query": "q", "result_count": len(full_names), "is_miss": False,
        "result_text": "\n\n".join(
            f"• {n} — GitHub\n  desc\n  [https://github.com/{n}]" for n in full_names
        ),
    })


class TestGithubSearchRelevance:
    """Phase B: a bare-name repo search whose hits all miss the name is a
    miss (after one narrower retry); a mix is left alone."""

    def _run(self, dispatcher, instruction, responses):
        queries: list[str] = []

        async def fake_call(session, name, arguments):
            queries.append(arguments["query"])
            return responses[min(len(queries), len(responses)) - 1], False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"], instruction = instruction, context = {},
            )
        return results[0], queries

    def test_all_off_topic_is_a_miss(self, dispatcher):
        result, queries = self._run(dispatcher, "Search Github for Skillworld.", [
            _github_search_many("acme/smallworld-health", "b/world-map"),
        ])
        assert queries == ["Skillworld"]
        assert result.success is False
        assert result.result.startswith("ERROR: github_search found no repositories for 'Skillworld'")
        assert "about something else" in result.result

    def test_mix_is_left_alone(self, dispatcher):
        result, _ = self._run(dispatcher, "Search Github for Skillworld.", [
            _github_search_many("Hitendra1632/skillworld", "acme/smallworld-health"),
        ])
        assert result.success is True
        assert "acme/smallworld-health" in result.result

    def test_narrower_retry(self, dispatcher):
        result, queries = self._run(dispatcher, "search github for Skillworld launch tracker", [
            _github_search_many("a/launch-party"),
            _github_search_many("Hitendra1632/skillworld"),
        ])
        assert queries == ["Skillworld launch tracker", "Skillworld"]
        assert result.success is True
        assert "retry_of='Skillworld launch tracker'" in result.parameters


class TestGithubQueryPreamble:
    """Phase A: request preambles are removed from GitHub search text."""

    @pytest.mark.parametrize("instruction, expected", [
        ("I want you to find the skillworld repo on Github", "skillworld"),
        ("Please look up the skillworld repo on GitHub", "skillworld"),
        ("Can you search GitHub for a markdown linter right now?", "markdown linter"),
        ("please summarize the ollama repo", "ollama"),
        ("search github for open webui", "open webui"),
        ("search github for language:python stars:>100 web scraper", "language:python stars:>100 web scraper"),
    ])
    def test_derived(self, instruction, expected):
        from localist.mcp_tool_dispatcher import _derive_github_query
        assert _derive_github_query(instruction) == expected


class TestGithubReadFromChat:
    """
    Phase D of PLAN_tool_fetch_targeting.md (2026-12-18): Planner schedules
    github_search then github_read for "summarize / README / what's in"
    requests. github_read reads the repo the search confirmed, or a typed
    one, and reads nothing when the search found no exact match.
    """

    def _run(self, dispatcher, instruction, search_text, context=None, read_text=None):
        calls: list[tuple[str, dict]] = []

        async def fake_call(session, name, arguments):
            calls.append((name, dict(arguments)))
            if name == "github_search":
                return search_text, False
            assert name == "github_read"
            return read_text or _readme_ok(arguments["owner"], arguments["repo"], path=arguments.get("path")), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search", "github_read"],
                instruction   = instruction,
                context       = context if context is not None else {},
            )
        return results, calls

    def test_typed_repo_summary_reads_its_readme(self, dispatcher):
        # The 2026-12-18 turn that got only a line of repo metadata.
        results, calls = self._run(
            dispatcher, "I want a sumary on the Hitendra1632/skillworld repo.",
            _github_search_hit("Hitendra1632/skillworld"),
        )
        assert calls[0] == ("github_search", {"query": "repo:Hitendra1632/skillworld", "kind": "repositories"})
        assert calls[1] == ("github_read", {"owner": "Hitendra1632", "repo": "skillworld"})
        assert results[1].success is True
        assert results[1].result.startswith(
            "README of Hitendra1632/skillworld [https://github.com/Hitendra1632/skillworld]:\n"
        )

    def test_readme_token_reads_readme_not_a_path(self, dispatcher):
        _, calls = self._run(
            dispatcher, "Yes fetch the Hitendra1632/skillworld README.md on Github and summarize.",
            _github_search_hit("Hitendra1632/skillworld"),
        )
        assert calls[1] == ("github_read", {"owner": "Hitendra1632", "repo": "skillworld"})

    def test_bare_name_exact_match_reads_top_hit(self, dispatcher):
        _, calls = self._run(
            dispatcher, "summarize the ollama repo",
            _github_search_many("ollama/ollama", "someone/ollama-ui"),
        )
        assert calls[1] == ("github_read", {"owner": "ollama", "repo": "ollama"})

    def test_bare_name_without_exact_match_reads_nothing(self, dispatcher):
        results, calls = self._run(
            dispatcher, "summarize the pdf parsing repo",
            _github_search_many("a/pdf-tools", "b/parse-pdf"),
        )
        assert [c[0] for c in calls] == ["github_search"]
        assert results[1].success is False
        assert results[1].result.startswith("ERROR: github_read — nothing was read")

    def test_remembered_repo_is_read(self, dispatcher):
        _, calls = self._run(
            dispatcher, "what is this repo about?",
            _github_search_hit("octo-org/sample-repo"),
            context={"github_conversation_repo": "octo-org/sample-repo"},
        )
        assert calls[0][1]["query"] == "repo:octo-org/sample-repo"
        assert calls[1] == ("github_read", {"owner": "octo-org", "repo": "sample-repo"})

    def test_named_file_is_read(self, dispatcher):
        results, calls = self._run(
            dispatcher, "show me the file src/app/main.py in octo-org/sample-repo",
            _github_search_hit("octo-org/sample-repo"),
        )
        assert calls[1] == ("github_read", {"owner": "octo-org", "repo": "sample-repo", "path": "src/app/main.py"})
        assert results[1].result.startswith("Contents of src/app/main.py in octo-org/sample-repo")

    def test_truncated_readme_is_labelled(self, dispatcher):
        results, _ = self._run(
            dispatcher, "summarize octo-org/sample-repo",
            _github_search_hit("octo-org/sample-repo"),
            read_text=_readme_ok("octo-org", "sample-repo", "x" * 10, truncated=True),
        )
        assert "(cut short — only the beginning is shown)" in results[1].result

    def test_read_confirms_repo_for_the_conversation(self, dispatcher):
        ctx: dict = {"github_repo": "octo-org/sample-repo"}
        self._run(dispatcher, "read the readme", _github_search_hit("x/y"), context=ctx)
        assert ctx["github_confirmed_repo"] == "octo-org/sample-repo"


class TestDeriveGithubReadPath:

    @pytest.mark.parametrize("instruction, repo_token, expected", [
        ("show me the file setup.py in o/r", "o/r", "setup.py"),
        ("what's in src/localist/ of o/r", "o/r", "src/localist/"),
        ("read docs/setup.md", None, "docs/setup.md"),
        ("summarize the o/r README.md", "o/r", None),
        ("summarize the o/r readme", "o/r", None),
        ("what does Node.js do in o/r", "o/r", None),
        ("what's new in v1.2.3 of o/r", "o/r", None),
        ("summarize https://github.com/o/r", None, None),
        ("show me package.json from o/r", "o/r", "package.json"),
        ("what's in Cargo.toml?", None, "Cargo.toml"),
    ])
    def test_paths(self, instruction, repo_token, expected):
        from localist.mcp_tool_dispatcher import _derive_github_read_path
        assert _derive_github_read_path(instruction, repo_token) == expected


def _github_search_hit(full_name: str) -> str:
    return json.dumps({
        "query": full_name, "result_count": 1, "is_miss": False,
        "result_text": f"• {full_name} — GitHub\n  desc\n  [https://github.com/{full_name}]",
    })


class TestGithubRelease:
    """
    github_release: reached via context["github_repo"] directly (same
    pin convention as github_read), or — the new capability this class
    mostly covers — by chaining a github_search call to resolve a bare
    project name to owner/repo first, mirroring _enrich_top_result's
    "search, then fetch a specific record off the top hit" shape.
    """

    def test_explicit_repo_skips_search(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert name == "github_release"
            assert arguments == {"owner": "anthropics", "repo": "claude-code", "tag": "0.5.3"}
            return json.dumps({
                "owner": "anthropics", "repo": "claude-code", "tag_name": "v0.5.3",
                "name": "v0.5.3", "body": "notes", "published_at": "2026-07-22",
                "html_url": "https://github.com/anthropics/claude-code/releases/tag/v0.5.3",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "fetch the 0.5.3 release notes",
                context       = {"github_repo": "anthropics/claude-code"},
            )

        assert len(results) == 1
        assert results[0].tool_name == "github_release"
        assert results[0].success is True
        assert results[0].workflow_id is None
        assert "notes" in results[0].result
        assert "[https://github.com/anthropics/claude-code/releases/tag/v0.5.3]" in results[0].result

    def test_no_explicit_repo_resolves_via_search_then_release(self, dispatcher: MCPToolDispatcher):
        seen_calls: list[tuple[str, dict]] = []

        async def fake_call(session, name, arguments):
            seen_calls.append((name, arguments))
            if name == "github_search":
                assert arguments["query"] == "oMLX"
                return _github_search_hit("anthropics/oMLX"), False
            assert name == "github_release"
            assert arguments == {"owner": "anthropics", "repo": "oMLX", "tag": "0.5.3"}
            return json.dumps({
                "owner": "anthropics", "repo": "oMLX", "tag_name": "v0.5.3", "name": "v0.5.3",
                "body": "Release notes body.", "published_at": "2026-07-22",
                "html_url": "https://github.com/anthropics/oMLX/releases/tag/v0.5.3",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "fetch the oMLX 0.5.3 release notes and summarize them",
                context       = {},
            )

        assert [name for name, _ in seen_calls] == ["github_search", "github_release"]
        assert len(results) == 2
        assert results[0].tool_name == "github_search"
        assert results[1].tool_name == "github_release"
        assert results[1].success is True
        assert "Release notes body." in results[1].result
        # Both stamped with the same workflow_id — the multi-step-chain
        # marker _enrich_top_result()/_run_research_loop() already use.
        assert results[0].workflow_id is not None
        assert results[0].workflow_id == results[1].workflow_id

    def test_url_embedded_in_description_does_not_confuse_repo_resolution(
        self, dispatcher: MCPToolDispatcher
    ):
        """
        Regression test for a real bug caught live (2026-07-29): searching
        "httpie" surfaced a top hit whose own description embedded
        "https://twitter.com/httpie" *before* its bracketed
        "[https://github.com/httpie/http-prompt]" repo-URL line.
        _extract_owner_repo_from_search_result() must anchor to the
        bracketed line specifically, not "the first URL anywhere in the
        text" — otherwise it resolves the wrong owner/repo (or, as
        happened live, fails outright when the stray URL has only one
        path segment).
        """
        search_hit_with_embedded_url = (
            "• httpie/http-prompt — GitHub\n"
            "  An interactive HTTP client. https://twitter.com/httpie\n"
            "  [https://github.com/httpie/http-prompt]\n"
            "  ⭐ 9000"
        )

        async def fake_call(session, name, arguments):
            if name == "github_search":
                return json.dumps({
                    "query": arguments["query"], "result_count": 1, "is_miss": False,
                    "result_text": search_hit_with_embedded_url,
                }), False
            assert name == "github_release"
            assert arguments["owner"] == "httpie"
            assert arguments["repo"] == "http-prompt"
            return json.dumps({
                "owner": "httpie", "repo": "http-prompt", "tag_name": "v1.0", "name": "v1.0",
                "body": "notes", "published_at": "x", "html_url": "y",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "check the changelog for httpie",
                context       = {},
            )

        assert results[-1].tool_name == "github_release"
        assert results[-1].success is True

    def test_no_tag_in_instruction_omits_tag_argument(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            if name == "github_search":
                return _github_search_hit("anthropics/oMLX"), False
            assert name == "github_release"
            assert "tag" not in arguments
            return json.dumps({
                "owner": "anthropics", "repo": "oMLX", "tag_name": "v2.0", "name": "v2.0",
                "body": "latest notes", "published_at": "x", "html_url": "y",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "what's the latest release for oMLX",
                context       = {},
            )
        assert results[-1].success is True

    def test_context_github_tag_overrides_derived_tag(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert name == "github_release"
            assert arguments["tag"] == "v9.9.9"
            return json.dumps({
                "owner": "o", "repo": "r", "tag_name": "v9.9.9", "name": "v9.9.9",
                "body": "notes", "published_at": "x", "html_url": "y",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "fetch the 0.5.3 release notes",
                context       = {"github_repo": "o/r", "github_tag": "v9.9.9"},
            )
        assert results[0].success is True

    def test_search_miss_returns_error_without_calling_release(self, dispatcher: MCPToolDispatcher):
        release_call = MagicMock()

        async def fake_call(session, name, arguments):
            if name == "github_search":
                return json.dumps({
                    "query": arguments["query"], "result_count": 0, "is_miss": True, "result_text": "",
                }), False
            release_call()
            return "", False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "fetch the zzqqxxvv 1.0.0 release notes",
                context       = {},
            )

        assert len(results) == 1
        assert results[0].tool_name == "github_release"
        assert results[0].success is False
        release_call.assert_not_called()

    def test_unparseable_search_result_returns_error(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            assert name == "github_search"
            return json.dumps({
                "query": arguments["query"], "result_count": 1, "is_miss": False,
                "result_text": "• something with no bracketed url at all",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "fetch the oMLX 0.5.3 release notes",
                context       = {},
            )

        assert len(results) == 2
        assert results[1].tool_name == "github_release"
        assert results[1].success is False
        assert "could not resolve owner/repo" in results[1].result

    def test_tool_level_error_normalized_via_shared_helper(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return "Error executing tool github_release: ERROR: github_release — o/r has no releases", True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "fetch the release notes",
                context       = {"github_repo": "o/r"},
            )
        assert results[0].success is False
        assert results[0].result == "ERROR: github_release — o/r has no releases"

    def test_connection_failure_returns_graceful_error(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            raise ConnectionRefusedError("Connection refused")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "fetch the release notes",
                context       = {"github_repo": "o/r"},
            )
        assert results[0].success is False
        assert "unreachable" in results[0].result


class TestGithubOwnerRepoExtraction:
    """
    _extract_github_owner_repo (github query fixes, Phase A, 2026-12-11):
    a typed owner/repo is used directly instead of searching the whole
    sentence. The first two cases are the shapes of real 2026-12-11 chat
    turns that found nothing because the full sentence was searched.
    """

    @pytest.mark.parametrize("instruction, expected", [
        ("Search Github for octo-org/sample-repo and read me the release notes.", ("octo-org", "sample-repo")),
        ("My repository is octo-org/sample-repo", ("octo-org", "sample-repo")),
        ("what's new in vercel/next.js", ("vercel", "next.js")),
        ("check (ollama/ollama) please", ("ollama", "ollama")),
        ("look at `cli/cli`.", ("cli", "cli")),
        ("the repo is octo-org/sample-repo.", ("octo-org", "sample-repo")),
        ("github.com/ollama/ollama/releases has it", ("ollama", "ollama")),
        ("clone https://github.com/ollama/ollama.git", ("ollama", "ollama")),
        ("www.github.com/octo-org/sample-repo", ("octo-org", "sample-repo")),
        ("play gabrielecirulli/2048", ("gabrielecirulli", "2048")),
        ("compare a_b/c and octo-org/sample-repo", ("octo-org", "sample-repo")),
    ])
    def test_matches(self, instruction: str, expected: tuple[str, str]):
        found = _extract_github_owner_repo(instruction)
        assert found is not None
        assert found[:2] == expected

    @pytest.mark.parametrize("instruction", [
        "open src/main.py",
        "what changed in backend/pyproject.toml",
        "the meeting is 12/11",
        "24/7 support",
        "use and/or here",
        "TCP/IP basics",
        "look in a/b/c",
        "read docs/setup",
        "see https://example.com/owner/repo",
        "No, the .dmg file is just the packaged Mac app available on my public-beta repo.",
        "compare v0.1.9/v0.1.10",
        "-bad/repo",
        "search github for ollama",
        "edit .github/workflows",
    ])
    def test_non_matches(self, instruction: str):
        assert _extract_github_owner_repo(instruction) is None


def _github_search_ok(query: str, full_name: str = "octo-org/sample-repo") -> str:
    return json.dumps({
        "query": query, "result_count": 1, "is_miss": False,
        "result_text": f"• {full_name} — GitHub\n  desc\n  [https://github.com/{full_name}]",
    })


class TestGithubTypedOwnerRepo:
    """Phase A dispatch behavior: a typed owner/repo becomes an exact
    lookup (github_search) or skips the resolving search (github_release)."""

    def test_search_uses_repo_qualifier(self, dispatcher: MCPToolDispatcher):
        seen: list[dict] = []

        async def fake_call(session, name, arguments):
            seen.append(arguments)
            return _github_search_ok(arguments["query"]), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "Search Github for octo-org/sample-repo and tell me about it.",
                context       = {},
            )
        assert seen == [{"query": "repo:octo-org/sample-repo", "kind": "repositories"}]
        assert results[0].success is True

    def test_search_without_owner_repo_uses_cleaned_query(self, dispatcher: MCPToolDispatcher):
        seen: list[str] = []

        async def fake_call(session, name, arguments):
            seen.append(arguments["query"])
            return _github_search_ok(arguments["query"]), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "look up the FastAPI github repo",
                context       = {},
            )
        # Phase B: the "github repo" wording and filler are removed.
        assert seen == ["FastAPI"]

    def test_explicit_query_in_context_wins(self, dispatcher: MCPToolDispatcher):
        seen: list[str] = []

        async def fake_call(session, name, arguments):
            seen.append(arguments["query"])
            return _github_search_ok(arguments["query"]), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "search github for octo-org/sample-repo",
                context       = {"web_search_queries": ["topic:mcp language:python"]},
            )
        assert seen == ["topic:mcp language:python"]

    def test_code_search_not_rewritten(self, dispatcher: MCPToolDispatcher):
        seen: list[str] = []

        async def fake_call(session, name, arguments):
            seen.append(arguments["query"])
            return _github_search_ok(arguments["query"]), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "octo-org/sample-repo",
                context       = {"github_search_kind": "code"},
            )
        assert seen == ["octo-org/sample-repo"]

    def test_unknown_repo_422_becomes_plain_error(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return (
                "Error executing tool github_search: ERROR: github_search failed — "
                "Client error '422 Unprocessable Entity' for url 'https://api.github.com/search/repositories'"
            ), True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "My repository is octo-org/no-such-repo",
                context       = {},
            )
        assert results[0].success is False
        assert results[0].result.startswith("ERROR:")
        assert "no public GitHub repository named octo-org/no-such-repo" in results[0].result

    def test_other_search_errors_untouched(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return "Error executing tool github_search: ERROR: github_search failed — boom", True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "search github for octo-org/sample-repo",
                context       = {},
            )
        assert results[0].result == "ERROR: github_search failed — boom"

    def test_release_skips_search(self, dispatcher: MCPToolDispatcher):
        seen: list[tuple[str, dict]] = []

        async def fake_call(session, name, arguments):
            seen.append((name, arguments))
            return json.dumps({
                "owner": "octo-org", "repo": "sample-repo", "tag_name": "v1.0", "name": "v1.0",
                "body": "notes", "published_at": "x", "html_url": "y",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "Search Github for octo-org/sample-repo and read me the release notes.",
                context       = {},
            )
        assert seen == [("github_release", {"owner": "octo-org", "repo": "sample-repo"})]
        assert len(results) == 1
        assert results[0].success is True
        assert results[0].workflow_id is None

    def test_release_tag_not_taken_from_repo_name(self, dispatcher: MCPToolDispatcher):
        seen: list[dict] = []

        async def fake_call(session, name, arguments):
            seen.append(arguments)
            return json.dumps({
                "owner": "octo-org", "repo": "sdk-2.0", "tag_name": "1.4.0", "name": "1.4.0",
                "body": "notes", "published_at": "x", "html_url": "y",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "octo-org/sdk-2.0 release notes for 1.4.0",
                context       = {},
            )
        assert seen == [{"owner": "octo-org", "repo": "sdk-2.0", "tag": "1.4.0"}]

    def test_context_pin_beats_typed_repo(self, dispatcher: MCPToolDispatcher):
        seen: list[dict] = []

        async def fake_call(session, name, arguments):
            seen.append(arguments)
            return json.dumps({
                "owner": "pinned-org", "repo": "pinned", "tag_name": "v2", "name": "v2",
                "body": "notes", "published_at": "x", "html_url": "y",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "release notes for octo-org/sample-repo",
                context       = {"github_repo": "pinned-org/pinned", "github_tag": "v2"},
            )
        assert seen == [{"owner": "pinned-org", "repo": "pinned", "tag": "v2"}]


class TestGithubQueryDerivation:
    """
    _derive_github_query / github_release's query (github query fixes,
    Phase B, 2026-12-11): the "GitHub" wording, follow-on requests and
    filler are removed so GitHub's every-word-must-match repo search gets
    just the topic. The first two cases are 2026-12-11 chat turns that
    found nothing (or the wrong repo) when sent verbatim.
    """

    @pytest.mark.parametrize("instruction, expected", [
        ("Search Github for Localist.", "Localist"),
        ("Search Github for Ollama.", "Ollama"),
        ("search github for mcp servers please", "mcp servers"),
        ("look up the FastAPI github repo", "FastAPI"),
        ("find the repo for http-prompt", "http-prompt"),
        ("show me the github repository called ripgrep", "ripgrep"),
        ("Search Github for Localist and read me the release notes.", "Localist"),
        ("Search github for Localist. Then summarize it", "Localist"),
        ("Search GitHub for Localist, and tell me what it does", "Localist"),
        ("search github for github actions examples", "github actions examples"),
        ("Can you search GitHub for a rust web framework?", "rust web framework"),
        ("Is there a markdown linter on GitHub?", "markdown linter"),
        ("what's the most popular rust web framework on github?", "most popular rust web framework"),
        ("search github for topic:mcp language:python stars:>100", "topic:mcp language:python stars:>100"),
        # Nothing left: "" (Phase D of PLAN_followups_and_history.md); the
        # caller asks instead of searching the sentence.
        ("search github", ""),
        # Phase J (2026-12-19): repo-stats wording isn't the search text.
        ("How many stars does fastapi have?", "fastapi"),
        ("Search for star count of allenai/molmoweb", "allenai/molmoweb"),
        ("what's the license of pallets/flask", "pallets/flask"),
        ("how many forks does open webui have", "open webui"),
        ("number of contributors to the ollama repo", "ollama"),
        ("find a github repo for star charts", "star charts"),   # "star" as a topic stays
    ])
    def test_search_query(self, instruction: str, expected: str):
        assert _derive_github_query(instruction) == expected

    @pytest.mark.parametrize("instruction, expected", [
        ("Search Github for Localist and read me the release notes.", "Localist"),
        ("Search GitHub for the latest release of Ollama.", "Ollama"),
        ("release notes for octo-tool and summarize them", "octo-tool"),
        ("compare the release notes and show me what changed in ollama", "ollama"),
        # Unchanged from before Phase B:
        ("fetch the oMLX 0.5.3 release notes and summarize them", "oMLX"),
        ("check the changelog for httpie", "httpie"),
        ("what's the latest release for oMLX", "oMLX"),
        ("Summarize the release notes for the latest release of ollama", "ollama"),
    ])
    def test_release_query(self, dispatcher: MCPToolDispatcher, instruction: str, expected: str):
        assert dispatcher._derive_github_release_query(instruction) == expected

    def test_release_dispatch_searches_cleaned_name(self, dispatcher: MCPToolDispatcher):
        seen: list[tuple[str, dict]] = []

        async def fake_call(session, name, arguments):
            seen.append((name, arguments))
            if name == "github_search":
                return _github_search_ok(arguments["query"], "octo-org/localist"), False
            return json.dumps({
                "owner": "octo-org", "repo": "localist", "tag_name": "v1", "name": "v1",
                "body": "notes", "published_at": "x", "html_url": "y",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "Search Github for Localist and read me the release notes.",
                context       = {},
            )
        assert seen[0] == ("github_search", {"query": "Localist", "kind": "repositories"})
        assert seen[1] == ("github_release", {"owner": "octo-org", "repo": "localist"})
        assert results[-1].success is True


class TestGithubMissReachesModel:
    """Phase C (github query fixes, 2026-12-11): a GitHub search with no
    hits used to come back as result="", which never reached the model, so
    it made up an explanation for the empty answer."""

    def _miss(self):
        async def fake_call(session, name, arguments):
            return json.dumps({
                "query": arguments["query"], "result_text": "", "result_count": 0, "is_miss": True,
            }), False
        return fake_call

    def test_code_search_miss_wording(self, dispatcher: MCPToolDispatcher):
        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=self._miss()):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "search github for frobnicate",
                context       = {"github_search_kind": "code"},
            )
        assert results[0].result.startswith("ERROR: github_search found no code results for")

    def test_miss_renders_in_tool_failed_slot(self, dispatcher: MCPToolDispatcher):
        from datetime import datetime

        from localist.prompt_builder import PromptBuilder

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=self._miss()):
            results = dispatcher.dispatch(
                tools_to_call = ["github_search"],
                instruction   = "Search Github for Localist.",
                context       = {},
            )
        # The same filter controller_agent applies when building the prompt.
        failures = [r for r in results if r.result.startswith("ERROR:")]
        assert failures == results
        system, user = PromptBuilder().build(
            instruction      = "Search Github for Localist.",
            tool_failures    = failures,
            current_datetime = datetime.now().astimezone(),
        )
        block = system + user
        assert "[TOOL FAILED]" in block
        assert "found no repositories for 'Localist'" in block
        assert "[truncated]" not in block

    def test_release_search_miss_says_no_repo_matched(self, dispatcher: MCPToolDispatcher):
        seen: list[str] = []

        async def fake_call(session, name, arguments):
            seen.append(name)
            return json.dumps({
                "query": arguments["query"], "result_text": "", "result_count": 0, "is_miss": True,
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "release notes for frobnicate",
                context       = {},
            )
        assert seen == ["github_search"]
        assert len(results) == 1
        assert results[0].tool_name == "github_release"
        assert results[0].success is False
        assert results[0].result.startswith("ERROR: github_release — no GitHub repo matched 'frobnicate'")

    @pytest.mark.parametrize("instruction", [
        "No, the .dmg file is just the packaged Mac app available on my public-beta repo. Compare the release notes",
        "what's the latest release of our main repo",
    ])
    def test_release_for_own_repo_asks_instead_of_searching(
        self, dispatcher: MCPToolDispatcher, instruction: str
    ):
        """Phase E live finding (2026-12-11): "my public-beta repo" was
        searched and resolved to a stranger's repo."""
        async def fake_call(session, name, arguments):
            raise AssertionError(f"no MCP call expected, got {name}")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = instruction,
                context       = {},
            )
        assert len(results) == 1
        assert results[0].success is False
        assert results[0].result.startswith("ERROR: github_release — the request refers to the user's own repo")
        assert "owner/repo" in results[0].result

    def test_release_named_repo_containing_my_still_searches(self, dispatcher: MCPToolDispatcher):
        seen: list[str] = []

        async def fake_call(session, name, arguments):
            seen.append(name)
            if name == "github_search":
                return _github_search_ok(arguments["query"], "octo-org/mypy"), False
            return json.dumps({
                "owner": "octo-org", "repo": "mypy", "tag_name": "v1", "name": "v1",
                "body": "notes", "published_at": "x", "html_url": "y",
            }), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "release notes for mypy",
                context       = {},
            )
        assert seen == ["github_search", "github_release"]

    def test_release_search_network_error_passes_through(self, dispatcher: MCPToolDispatcher):
        async def fake_call(session, name, arguments):
            return "Error executing tool github_search: ERROR: github_search failed — boom", True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", side_effect=fake_call):
            results = dispatcher.dispatch(
                tools_to_call = ["github_release"],
                instruction   = "release notes for frobnicate",
                context       = {},
            )
        assert results[0].result == "ERROR: github_search failed — boom"
