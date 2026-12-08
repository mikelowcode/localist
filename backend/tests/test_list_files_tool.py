"""
list_files (2026-12-08, PLAN_list_files_in_chat.md Phase 1).

On 2026-12-07 "list the files in my wiki" got a made-up answer: no route or
tool could list a folder. Phase 1 adds the pieces below the router:

  - paths.resolve_data_dirs()   — one answer for where wiki/raw/generated
                                  are, shared by the backend and localist-mcp;
  - folder_listing              — the Files sidebar's filters, now shared;
  - mcp_server/folder_list      — the list_files tool on localist-mcp;
  - MCPToolDispatcher           — _run_list_files + _format_file_listing.

All folders are tmp_path fixtures; nothing touches real data.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from mcp.shared.memory import create_connected_server_and_client_session

from localist import main
from localist.folder_listing import is_listed, list_folder, page_title
from localist.mcp_server import folder_list
from localist.mcp_server.main import mcp as mcp_app
from localist.mcp_tool_dispatcher import (
    _LIST_FILES_MAX_CHARS,
    _LIST_FILES_MAX_ENTRIES,
    MCPToolDispatcher,
    _format_file_listing,
)
from localist.paths import resolve_configured_path, resolve_data_dirs

_ENV = ("LOCALIST_WIKI_DIR", "LOCALIST_RAW_DIR", "LOCALIST_GENERATED_DIR")


@pytest.fixture
def no_dir_env(monkeypatch):
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)


def _dirs(root: Path) -> dict[str, Path]:
    d = {"wiki": root / "wiki", "raw": root / "raw", "generated": root / "generated_files"}
    for p in d.values():
        p.mkdir(parents=True)
    return d


# ── paths.resolve_data_dirs ─────────────────────────────────────────────────

class TestResolveDataDirs:
    def test_unset_uses_default_folders_under_root(self, tmp_path, no_dir_env):
        assert resolve_data_dirs(root=tmp_path) == {
            "wiki": tmp_path / "wiki",
            "raw": tmp_path / "raw",
            "generated": tmp_path / "generated_files",
        }

    def test_reads_env_when_no_values_given(self, tmp_path, monkeypatch, no_dir_env):
        elsewhere = tmp_path / "elsewhere" / "my-wiki"
        monkeypatch.setenv("LOCALIST_WIKI_DIR", str(elsewhere))
        monkeypatch.setenv("LOCALIST_RAW_DIR", "inbox")
        monkeypatch.setenv("LOCALIST_GENERATED_DIR", "")
        dirs = resolve_data_dirs(root=tmp_path)
        assert dirs["wiki"] == elsewhere                       # absolute: unchanged
        assert dirs["raw"] == tmp_path / "inbox"               # relative: joined onto root
        assert dirs["generated"] == tmp_path / "generated_files"  # empty: default

    def test_explicit_values_win_over_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("LOCALIST_WIKI_DIR", str(tmp_path / "from-env"))
        dirs = resolve_data_dirs({"wiki": None, "raw": None, "generated": None}, tmp_path)
        assert dirs["wiki"] == tmp_path / "wiki"

    def test_backend_and_mcp_share_one_resolver(self):
        # main.py's other path settings still use the old private name.
        assert main._resolve_configured_path is resolve_configured_path


# ── folder_listing ──────────────────────────────────────────────────────────

class TestListFolder:
    def test_wiki_skips_meta_files_subfolders_and_other_types(self, tmp_path):
        wiki = tmp_path / "wiki"
        (wiki / "users").mkdir(parents=True)
        for name in ("b-page.md", "a-page.md", "index.md", "logs.md", "MEMORY.md",
                     "notes.txt", "UPPER.MD"):
            (wiki / name).write_text("x")
        (wiki / "users" / "someone.md").write_text("x")
        assert [p.name for p in list_folder("wiki", wiki)] == ["a-page.md", "b-page.md"]

    def test_raw_keeps_text_and_ocr_types_any_case(self, tmp_path):
        raw = tmp_path / "raw"
        raw.mkdir()
        for name in ("a.md", "b.TXT", "c.pdf", "d.HEIC", "e.png", "f.docx", "g.zip"):
            (raw / name).write_text("x")
        assert [p.name for p in list_folder("raw", raw)] == ["a.md", "b.TXT", "c.pdf", "d.HEIC", "e.png"]

    def test_generated_skips_dotfiles_only(self, tmp_path):
        gen = tmp_path / "generated_files"
        gen.mkdir()
        for name in (".DS_Store", ".gitkeep", "report.md", "data.csv"):
            (gen / name).write_text("x")
        assert [p.name for p in list_folder("generated", gen)] == ["data.csv", "report.md"]

    def test_missing_folder_is_empty(self, tmp_path):
        assert list_folder("wiki", tmp_path / "nope") == []

    def test_unknown_kind_raises(self, tmp_path):
        with pytest.raises(ValueError):
            list_folder("episodes", tmp_path)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            is_listed("episodes", tmp_path / "x.md")  # type: ignore[arg-type]


class TestPageTitle:
    def test_front_matter_title(self, tmp_path):
        p = tmp_path / "a.md"
        p.write_text("---\ntype: NOTE\ntitle: AFM Ecosystem\n---\n# Other heading\n")
        assert page_title(p) == "AFM Ecosystem"

    def test_first_heading_after_front_matter_without_title(self, tmp_path):
        p = tmp_path / "a.md"
        p.write_text("---\ntype: NOTE\n---\n\nIntro\n## Sub\n# Real Title\n")
        assert page_title(p) == "Real Title"

    def test_first_heading_without_front_matter(self, tmp_path):
        p = tmp_path / "a.txt"
        p.write_text("# Plain Title\nbody\n")
        assert page_title(p) == "Plain Title"

    def test_broken_front_matter_falls_back_to_heading(self, tmp_path):
        p = tmp_path / "a.md"
        p.write_text("---\ntitle: [unclosed\n---\n# Heading\n")
        assert page_title(p) == "Heading"

    def test_no_title_and_non_text_files(self, tmp_path):
        (tmp_path / "a.md").write_text("just text\n")
        (tmp_path / "b.pdf").write_bytes(b"%PDF-1.4 # not a heading")
        assert page_title(tmp_path / "a.md") is None
        assert page_title(tmp_path / "b.pdf") is None


# ── GET /files/* still answer the same (now via folder_listing) ─────────────

@pytest.fixture
def files_client(tmp_path):
    prev = (main._state.wiki_dir, main._state.raw_dir, main._state.generated_dir)
    dirs = _dirs(tmp_path)
    main._state.wiki_dir, main._state.raw_dir, main._state.generated_dir = (
        dirs["wiki"], dirs["raw"], dirs["generated"],
    )
    yield TestClient(main.app), dirs
    main._state.wiki_dir, main._state.raw_dir, main._state.generated_dir = prev


class TestFilesEndpointsUnchanged:
    def test_raw_endpoint_filter(self, files_client):
        client, dirs = files_client
        for name in ("a.md", "b.pdf", "c.docx"):
            (dirs["raw"] / name).write_text("x")
        files = client.get("/files/raw").json()["files"]
        assert [f["filename"] for f in files] == ["a.md", "b.pdf"]
        assert {f["type"] for f in files} == {"raw"}

    def test_generated_endpoint_filter(self, files_client):
        client, dirs = files_client
        for name in (".DS_Store", "out.txt"):
            (dirs["generated"] / name).write_text("x")
        files = client.get("/files/generated").json()["files"]
        assert [f["filename"] for f in files] == ["out.txt"]

    def test_wiki_endpoint_filter(self, files_client):
        client, dirs = files_client
        for name in ("page.md", "index.md"):
            (dirs["wiki"] / name).write_text("x")
        assert [f["filename"] for f in client.get("/files/wiki").json()["files"]] == ["page.md"]


# ── mcp_server/folder_list.list_files ───────────────────────────────────────

class TestListFilesTool:
    def test_all_three_by_default_with_titles_and_dates(self, tmp_path):
        dirs = _dirs(tmp_path)
        (dirs["wiki"] / "page.md").write_text("---\ntitle: My Page\n---\n")
        (dirs["raw"] / "scan.pdf").write_bytes(b"%PDF")
        data = folder_list.list_files(dirs=dirs, root=tmp_path)
        by_kind = {f["kind"]: f for f in data["folders"]}
        assert list(by_kind) == ["wiki", "raw", "generated"]
        assert by_kind["wiki"]["folder"] == "wiki"
        assert by_kind["generated"]["folder"] == "generated_files"
        assert by_kind["wiki"]["files"][0]["title"] == "My Page"
        assert by_kind["raw"]["files"][0] == {
            "filename": "scan.pdf", "title": None,
            "modified": by_kind["raw"]["files"][0]["modified"],
        }
        assert len(by_kind["raw"]["files"][0]["modified"]) == 10  # YYYY-MM-DD
        assert by_kind["generated"]["total"] == 0

    def test_never_returns_contents(self, tmp_path):
        dirs = _dirs(tmp_path)
        (dirs["wiki"] / "page.md").write_text("# T\nsecret body text\n")
        assert "secret body text" not in json.dumps(folder_list.list_files(dirs=dirs, root=tmp_path))

    def test_kinds_select_and_dedupe(self, tmp_path):
        dirs = _dirs(tmp_path)
        data = folder_list.list_files(["RAW", "raw", "wiki"], dirs=dirs, root=tmp_path)
        assert [f["kind"] for f in data["folders"]] == ["raw", "wiki"]

    def test_unknown_kind_is_refused(self, tmp_path):
        with pytest.raises(ValueError, match="unknown folder"):
            folder_list.list_files(["../../etc"], dirs=_dirs(tmp_path), root=tmp_path)

    def test_missing_folder_reported_not_raised(self, tmp_path):
        dirs = {"wiki": tmp_path / "gone", "raw": tmp_path / "gone2", "generated": tmp_path / "gone3"}
        data = folder_list.list_files(["wiki"], dirs=dirs, root=tmp_path)
        assert data["folders"][0]["exists"] is False
        assert data["folders"][0]["total"] == 0

    def test_per_folder_cap_keeps_true_total(self, tmp_path):
        dirs = _dirs(tmp_path)
        n = folder_list.MAX_FILES_PER_FOLDER + 5
        for i in range(n):
            (dirs["generated"] / f"f{i:04d}.txt").write_text("x")
        folder = folder_list.list_files(["generated"], dirs=dirs, root=tmp_path)["folders"][0]
        assert folder["total"] == n
        assert folder["truncated"] is True
        assert len(folder["files"]) == folder_list.MAX_FILES_PER_FOLDER

    def test_folder_outside_data_root_shows_only_its_name(self, tmp_path):
        outside = tmp_path / "somewhere" / "deep" / "notes"
        assert folder_list.display_folder(outside, tmp_path / "root") == "notes"
        assert folder_list.display_folder(tmp_path / "root" / "wiki", tmp_path / "root") == "wiki"


class TestListFilesOverMCP:
    def test_registered_and_resolves_folders_from_env(self, tmp_path, monkeypatch, no_dir_env):
        monkeypatch.setenv("LOCALIST_BACKEND_ROOT", str(tmp_path))
        dirs = _dirs(tmp_path)
        (dirs["wiki"] / "hello.md").write_text("# Hello\n")

        async def call():
            async with create_connected_server_and_client_session(mcp_app) as session:
                result = await session.call_tool("list_files", {"kinds": ["wiki"]})
                return "\n".join(b.text for b in result.content if hasattr(b, "text")), result.isError

        text, is_error = asyncio.run(call())
        assert is_error is False
        folder = json.loads(text)["folders"][0]
        assert folder["folder"] == "wiki"
        assert [f["filename"] for f in folder["files"]] == ["hello.md"]

    def test_bad_kind_is_a_tool_error(self, tmp_path, monkeypatch, no_dir_env):
        monkeypatch.setenv("LOCALIST_BACKEND_ROOT", str(tmp_path))

        async def call():
            async with create_connected_server_and_client_session(mcp_app) as session:
                result = await session.call_tool("list_files", {"kinds": ["episodes"]})
                return result.isError

        assert asyncio.run(call()) is True


# ── _format_file_listing ────────────────────────────────────────────────────

def _folder(kind, total, files=None, exists=True, where=None):
    return {"kind": kind, "folder": where or kind, "exists": exists, "total": total,
            "truncated": False, "files": files or []}


def _entries(n, prefix="f"):
    return [{"filename": f"{prefix}{i:03d}.md", "title": f"Title {i}", "modified": "2026-12-01"}
            for i in range(n)]


class TestFormatFileListing:
    def test_normal_and_empty_folders(self):
        text = _format_file_listing({"folders": [
            _folder("wiki", 1, [{"filename": "a.md", "title": "A", "modified": "2026-12-01"}]),
            _folder("raw", 0),
            _folder("generated", 1, [{"filename": "x.txt", "title": None, "modified": "2026-11-30"}],
                    where="generated_files"),
        ]})
        assert text.splitlines() == [
            "wiki — 1 page (folder: wiki):",
            '- a.md — "A" — changed 2026-12-01',
            "raw — no files (folder: raw)",
            "generated — 1 file (folder: generated_files):",
            "- x.txt — changed 2026-11-30",
        ]

    def test_missing_folder_said_in_words(self):
        text = _format_file_listing({"folders": [_folder("wiki", 0, exists=False)]})
        assert text == "wiki — the folder doesn't exist yet, so no pages (folder: wiki)"

    def test_cut_off_keeps_every_folder_header_and_says_how_many_more(self):
        text = _format_file_listing({"folders": [
            _folder("wiki", 150, _entries(150, "w")),
            _folder("raw", 3, _entries(3, "r")),
        ]})
        lines = text.splitlines()
        assert sum(1 for l in lines if l.startswith("- ") and "more (see" not in l) == _LIST_FILES_MAX_ENTRIES
        assert f"- …and {150 - _LIST_FILES_MAX_ENTRIES} more (see the Files sidebar)" in lines
        assert "raw — 3 files (folder: raw):" in lines
        assert "- …and 3 more (see the Files sidebar)" in lines

    def test_tool_cap_counted_from_total(self):
        text = _format_file_listing({"folders": [_folder("generated", 500, _entries(10))]})
        assert text.splitlines()[-1] == "- …and 490 more (see the Files sidebar)"

    def test_long_names_stay_within_char_budget_and_whole_lines(self):
        files = [{"filename": "n" * 300 + f"{i}.md", "title": "t" * 300, "modified": "2026-12-01"}
                 for i in range(80)]
        text = _format_file_listing({"folders": [_folder("wiki", 80, files)]})
        assert len(text) <= _LIST_FILES_MAX_CHARS + 100  # + the final "…and N more" line
        assert all(len(l) < 200 for l in text.splitlines())
        assert text.splitlines()[-1].startswith("- …and ")


# ── MCPToolDispatcher._run_list_files ───────────────────────────────────────

_FAKE_SESSION = MagicMock(name="fake ClientSession")


@pytest.fixture
def dispatcher(tmp_path):
    d = MCPToolDispatcher(runtime=MagicMock(), project_root=tmp_path)
    with patch.object(MCPToolDispatcher, "_open_session", return_value=_FAKE_SESSION):
        yield d


class TestDispatcherListFiles:
    def test_passes_kinds_from_context_and_formats(self, dispatcher):
        seen = {}

        async def fake_call(self, session, name, args):
            seen["name"], seen["args"] = name, args
            return json.dumps({"folders": [_folder("raw", 0)]}), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", fake_call):
            results = dispatcher.dispatch(
                tools_to_call=["list_files"], instruction="what's in my raw folder",
                context={"list_files_kinds": ["raw"]},
            )
        assert seen == {"name": "list_files", "args": {"kinds": ["raw"]}}
        assert results[0].tool_name == "list_files"
        assert results[0].success is True
        assert results[0].parameters == "kinds=['raw']"
        assert results[0].result == "raw — no files (folder: raw)"

    def test_no_kinds_means_all_three(self, dispatcher):
        seen = {}

        async def fake_call(self, session, name, args):
            seen["args"] = args
            return json.dumps({"folders": []}), False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", fake_call):
            results = dispatcher.dispatch(tools_to_call=["list_files"], instruction="list my files", context={})
        assert seen["args"] == {}
        assert results[0].parameters == "kinds=all"

    def test_tool_error_is_a_failed_result(self, dispatcher):
        async def fake_call(self, session, name, args):
            return "ERROR: unknown folder 'x'", True

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", fake_call):
            results = dispatcher.dispatch(tools_to_call=["list_files"], instruction="x", context={})
        assert results[0].success is False
        assert "unknown folder" in results[0].result

    def test_unreachable_mcp_is_a_failed_result(self, dispatcher):
        async def fake_call(self, session, name, args):
            raise ConnectionError("refused")

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", fake_call):
            results = dispatcher.dispatch(tools_to_call=["list_files"], instruction="x", context={})
        assert results[0].success is False
        assert results[0].result.startswith("ERROR: localist-mcp unreachable")

    def test_bad_json_is_a_failed_result(self, dispatcher):
        async def fake_call(self, session, name, args):
            return "not json", False

        with patch.object(MCPToolDispatcher, "_call_mcp_tool", fake_call):
            results = dispatcher.dispatch(tools_to_call=["list_files"], instruction="x", context={})
        assert results[0].success is False
        assert "failed to parse list_files" in results[0].result
