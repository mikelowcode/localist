"""
Built-in docs (PLAN_self_docs_wiki.md, Phase 2): pages about Localist that
ship with the app, indexed under "builtin:<set>/<file>" keys
(localist/builtin_docs.py).

Real temp-file MemoryManager throughout; the embedding function is a
MagicMock so its call count shows what was (re)embedded.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from localist import main, paths
from localist.builtin_docs import (
    BUILTIN_DOC_SETS,
    BUILTIN_DOC_TYPES,
    CHIP_LABELS,
    builtin_chip_label,
    builtin_docs_enabled,
    builtin_key,
    discover_builtin_docs,
    is_builtin_path,
    sync_builtin_docs,
)
from localist.controller_agent import ControllerAgent, _source_entry
from localist.memory_manager import MemoryManager, _EMBEDDING_DIM

REPO_ROOT = Path(__file__).resolve().parents[2]


def _embed_fn() -> MagicMock:
    return MagicMock(side_effect=lambda text: [0.1] * _EMBEDDING_DIM)


def _page(title: str, body: str) -> str:
    return f"---\ntype: concept\ntitle: {title}\n---\n\n{body}\n"


@pytest.fixture()
def docs_root(tmp_path) -> Path:
    root = tmp_path / "builtin"
    seed = root / "wiki-seed"
    guide = root / "user-setup-guide"
    seed.mkdir(parents=True)
    guide.mkdir(parents=True)
    (seed / "README.md").write_text("contributor notes, not a page")
    (seed / "localist-overview.md").write_text(
        _page("Localist overview", "Localist is a local-first assistant with a deterministic planner.")
    )
    (seed / "localist-planner-routing.md").write_text(
        _page("Planner routing", "Priority 4 retrieves from the corpus before answering.")
    )
    (seed / ".hidden.md").write_text("hidden")
    (seed / "notes.txt").write_text("not markdown")
    (seed / "subdir").mkdir()
    (seed / "subdir" / "nested.md").write_text("nested pages are not read")
    (guide / "troubleshoot-runtime-unreachable.md").write_text(
        _page("Localist can't reach Ollama", "Check that Ollama is running on port 11434.")
    )
    return root


@pytest.fixture()
def mm(tmp_path) -> MemoryManager:
    return MemoryManager(
        db_path=tmp_path / "builtin.db", embed_fn=_embed_fn(),
        embedding_model_name="test-embed:latest",
    )


def _rows(mm: MemoryManager) -> dict[str, tuple[str, str]]:
    """path -> (doc_type, name) for every index row."""
    conn = mm._connect()
    try:
        return {
            r["path"]: (r["doc_type"], r["name"])
            for r in conn.execute("SELECT path, doc_type, name FROM document_index")
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Where the docs live
# ---------------------------------------------------------------------------

class TestBuiltinDocsRoot:
    def test_env_override_wins(self, monkeypatch, tmp_path):
        monkeypatch.setenv("LOCALIST_BUILTIN_DOCS_ROOT", str(tmp_path))
        assert paths.get_builtin_docs_root() == tmp_path.resolve()

    def test_source_tree_uses_repo_docs_folder(self):
        assert paths.get_builtin_docs_root() == REPO_ROOT / "docs"

    def test_frozen_uses_bundle_folder(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
        assert paths.get_builtin_docs_root() == tmp_path / "builtin_docs"

    def test_repo_has_both_folders(self):
        for folder in BUILTIN_DOC_SETS.values():
            assert (REPO_ROOT / "docs" / folder / "README.md").is_file()

    def test_spec_bundles_both_folders_where_the_frozen_root_looks(self):
        spec = (REPO_ROOT / "backend" / "packaging" / "localist-sidecar.spec").read_text()
        for folder in BUILTIN_DOC_SETS.values():
            assert f"('../../docs/{folder}', 'builtin_docs/{folder}')" in spec


# ---------------------------------------------------------------------------
# Discovery and keys
# ---------------------------------------------------------------------------

class TestDiscovery:
    def test_top_level_markdown_only_readme_and_hidden_skipped(self, docs_root):
        found = discover_builtin_docs(docs_root)
        assert [p.name for p in found["app_docs"]] == [
            "localist-overview.md", "localist-planner-routing.md",
        ]
        assert [p.name for p in found["setup_guide"]] == ["troubleshoot-runtime-unreachable.md"]

    def test_missing_folder_is_empty(self, tmp_path):
        assert discover_builtin_docs(tmp_path / "nope") == {t: [] for t in BUILTIN_DOC_TYPES}

    def test_key_survives_path_round_trip(self):
        key = builtin_key("wiki-seed", "localist-overview.md")
        assert key == "builtin:wiki-seed/localist-overview.md"
        assert str(Path(key)) == key
        assert is_builtin_path(key) and is_builtin_path(Path(key))
        assert not is_builtin_path("/data/wiki/builtin.md")

    @pytest.mark.parametrize("value,expected", [
        (None, True), ("true", True), ("1", True),
        ("false", False), ("0", False), ("no", False), ("off", False), (" FALSE ", False),
    ])
    def test_enabled_flag(self, monkeypatch, value, expected):
        if value is None:
            monkeypatch.delenv("LOCALIST_BUILTIN_DOCS_ENABLED", raising=False)
        else:
            monkeypatch.setenv("LOCALIST_BUILTIN_DOCS_ENABLED", value)
        assert builtin_docs_enabled() is expected


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------

class TestSync:
    def test_indexes_pages_under_builtin_keys(self, mm, docs_root):
        summary = sync_builtin_docs(mm, root=docs_root)

        assert summary == {
            "app_docs":    {"pages": 2, "removed": []},
            "setup_guide": {"pages": 1, "removed": []},
        }
        assert _rows(mm) == {
            "builtin:wiki-seed/localist-overview.md":        ("app_docs", "localist-overview"),
            "builtin:wiki-seed/localist-planner-routing.md": ("app_docs", "localist-planner-routing"),
            "builtin:user-setup-guide/troubleshoot-runtime-unreachable.md":
                ("setup_guide", "troubleshoot-runtime-unreachable"),
        }
        assert mm._embed_fn.call_count == 3

    def test_second_sync_embeds_nothing(self, mm, docs_root):
        sync_builtin_docs(mm, root=docs_root)
        mm._embed_fn.reset_mock()

        sync_builtin_docs(mm, root=docs_root)

        assert mm._embed_fn.call_count == 0
        assert len(_rows(mm)) == 3

    def test_changed_page_is_updated_and_reembedded(self, mm, docs_root):
        sync_builtin_docs(mm, root=docs_root)
        mm._embed_fn.reset_mock()
        page = docs_root / "wiki-seed" / "localist-overview.md"
        page.write_text(_page("Localist overview", "Rewritten for a new release."))

        sync_builtin_docs(mm, root=docs_root)

        assert mm._embed_fn.call_count == 1
        doc = next(d for d in mm.get_all_documents("app_docs") if d.name == "localist-overview")
        assert "Rewritten for a new release." in doc.content

    def test_page_dropped_from_a_release_is_removed(self, mm, docs_root):
        sync_builtin_docs(mm, root=docs_root)
        (docs_root / "wiki-seed" / "localist-planner-routing.md").unlink()

        summary = sync_builtin_docs(mm, root=docs_root)

        assert summary["app_docs"] == {
            "pages": 1, "removed": ["builtin:wiki-seed/localist-planner-routing.md"],
        }
        assert "builtin:wiki-seed/localist-planner-routing.md" not in _rows(mm)

    def test_same_pages_from_another_root_share_rows(self, mm, docs_root, tmp_path):
        """The source tree and the packaged app share one DB: no duplicate rows."""
        sync_builtin_docs(mm, root=docs_root)
        mm._embed_fn.reset_mock()
        bundle = tmp_path / "bundle" / "builtin_docs"
        bundle.parent.mkdir()
        import shutil
        shutil.copytree(docs_root, bundle)

        sync_builtin_docs(mm, root=bundle)

        assert len(_rows(mm)) == 3
        assert mm._embed_fn.call_count == 0

    def test_disabled_removes_every_builtin_row_and_nothing_else(self, mm, docs_root, tmp_path):
        user_page = tmp_path / "wiki" / "my-notes.md"
        user_page.parent.mkdir()
        user_page.write_text("my own notes")
        mm.index_document(user_page, doc_type="wiki")
        sync_builtin_docs(mm, root=docs_root)

        summary = sync_builtin_docs(mm, root=docs_root, enabled=False)

        assert summary["app_docs"]["pages"] == 0
        assert len(summary["app_docs"]["removed"]) == 2
        assert len(summary["setup_guide"]["removed"]) == 1
        assert list(_rows(mm).values()) == [("wiki", "my-notes")]

    def test_env_flag_off_is_honoured(self, mm, docs_root, monkeypatch):
        sync_builtin_docs(mm, root=docs_root)
        monkeypatch.setenv("LOCALIST_BUILTIN_DOCS_ENABLED", "false")

        sync_builtin_docs(mm, root=docs_root)

        assert _rows(mm) == {}

    def test_missing_root_does_not_raise_and_clears_stale_rows(self, mm, docs_root, tmp_path):
        sync_builtin_docs(mm, root=docs_root)

        summary = sync_builtin_docs(mm, root=tmp_path / "missing")

        assert summary["app_docs"] == {"pages": 0, "removed": [
            "builtin:wiki-seed/localist-overview.md",
            "builtin:wiki-seed/localist-planner-routing.md",
        ]}
        assert _rows(mm) == {}

    def test_repo_folders_index_cleanly(self, mm):
        """The real docs/ folders: READMEs are never indexed."""
        sync_builtin_docs(mm, root=REPO_ROOT / "docs")
        assert all(not p.endswith("README.md") for p in _rows(mm))


# ---------------------------------------------------------------------------
# MemoryManager behaviour the built-in rows depend on
# ---------------------------------------------------------------------------

class TestMemoryManager:
    def test_key_requires_content(self, mm):
        with pytest.raises(ValueError):
            mm.index_document("ignored", doc_type="app_docs", key="builtin:wiki-seed/x.md")

    def test_unchanged_file_is_not_reembedded(self, mm, tmp_path):
        """Hash check runs before the embedding call, for ordinary files too."""
        page = tmp_path / "wiki" / "page.md"
        page.parent.mkdir()
        page.write_text("same content")
        mm.index_document(page, doc_type="wiki")
        mm._embed_fn.reset_mock()

        mm.index_document(page, doc_type="wiki")

        assert mm._embed_fn.call_count == 0

    def test_query_corpus_returns_builtin_pages_with_their_key(self, mm, docs_root):
        sync_builtin_docs(mm, root=docs_root)
        results = mm.query_corpus("Ollama port 11434 running", max_results=3, use_embeddings=False)
        top = results[0]
        assert top.doc_type == "setup_guide"
        assert str(top.path) == "builtin:user-setup-guide/troubleshoot-runtime-unreachable.md"

    def test_user_file_features_do_not_see_builtin_rows(self, mm, docs_root, tmp_path):
        wiki = tmp_path / "wiki"
        wiki.mkdir()
        (wiki / "mine.md").write_text("my page")
        mm.index_document(wiki / "mine.md", doc_type="wiki")
        sync_builtin_docs(mm, root=docs_root)

        assert [d.name for d in mm.get_all_documents(doc_type="wiki")] == ["mine"]
        summary = mm.reconcile_wiki(wiki)
        assert summary["orphans_removed"] == 0
        assert mm.prune_missing_documents("raw") == []
        assert len(mm.get_all_documents("app_docs")) == 2
        assert len(mm.get_all_documents("setup_guide")) == 1

    def test_stats_count_builtin_and_cap_embedding_pct(self, mm, docs_root, tmp_path):
        (tmp_path / "w.md").write_text("wiki page")
        mm.index_document(tmp_path / "w.md", doc_type="wiki")
        sync_builtin_docs(mm, root=docs_root)

        stats = mm.stats()

        assert (stats["wiki_docs"], stats["raw_docs"], stats["builtin_docs"]) == (1, 0, 3)
        assert stats["embeddings_pct"] == 100.0

    def test_remove_documents_by_type_keeps_listed_paths(self, mm, docs_root):
        sync_builtin_docs(mm, root=docs_root)
        keep = {"builtin:wiki-seed/localist-overview.md"}

        removed = mm.remove_documents_by_type("app_docs", keep=keep)

        assert removed == ["builtin:wiki-seed/localist-planner-routing.md"]
        assert set(_rows(mm)) == keep | {
            "builtin:user-setup-guide/troubleshoot-runtime-unreachable.md",
        }


# ---------------------------------------------------------------------------
# Reply sources, the delete endpoint, persona loading
# ---------------------------------------------------------------------------

class TestSourcesAndEndpoints:
    def test_source_entry_types(self):
        # A short chip label, and the full title for the tooltip (2026-12-10).
        entry = _source_entry("builtin:wiki-seed/localist-planner-routing.md")
        assert entry["path"] == "builtin:wiki-seed/localist-planner-routing.md"
        assert entry["type"] == "builtin"
        assert entry["name"] == "Planner routing"
        assert entry["title"].startswith("How the Localist Planner decides")
        # A page with no label or file: a readable name, and no title.
        assert _source_entry("builtin:wiki-seed/localist-gone.md") == {
            "path": "builtin:wiki-seed/localist-gone.md", "type": "builtin", "name": "Localist gone",
        }
        assert _source_entry("/data/wiki/my-page.md")["type"] == "wiki"
        assert _source_entry("/data/raw/Notes.md")["type"] == "raw"
        assert _source_entry("session://report.pdf") == {
            "path": "report.pdf", "type": "session", "name": "report.pdf",
        }

    def test_delete_endpoint_refuses_builtin_key(self, mm, docs_root, tmp_path):
        sync_builtin_docs(mm, root=docs_root)
        saved = (main._state.memory_manager, main._state.raw_dir,
                 main._state.wiki_dir, main._state.generated_dir)
        main._state.memory_manager = mm
        main._state.raw_dir = tmp_path / "raw"
        main._state.wiki_dir = tmp_path / "wiki"
        main._state.generated_dir = None
        try:
            resp = TestClient(main.app).delete(
                "/files", params={"path": "builtin:wiki-seed/localist-overview.md"},
            )
        finally:
            (main._state.memory_manager, main._state.raw_dir,
             main._state.wiki_dir, main._state.generated_dir) = saved

        assert resp.status_code == 403
        assert "builtin:wiki-seed/localist-overview.md" in _rows(mm)


def _persona_doc(path: str, content: str = "You are {{ASSISTANT_NAME}}."):
    doc = MagicMock()
    doc.path = Path(path)
    doc.content = content
    return doc


class TestPersonaNotCrowdedOut:
    def _controller(self, mm) -> ControllerAgent:
        runtime = MagicMock()
        return ControllerAgent(runtime=runtime, agents=[], memory_manager=mm)

    def test_persona_query_is_wiki_only(self):
        mm = MagicMock()
        mm.get_assistant_name.return_value = "Localist"
        mm.query_corpus.return_value = [_persona_doc("/data/wiki/persona.md")]

        self._controller(mm)._load_persona()

        assert mm.query_corpus.call_args.kwargs["doc_type"] == "wiki"

    def test_falls_back_to_direct_lookup_when_outranked(self):
        mm = MagicMock()
        mm.get_assistant_name.return_value = "Localist"
        mm.query_corpus.return_value = [
            _persona_doc("/data/wiki/assistant-notes.md", "not the persona"),
        ]
        mm.get_all_documents.return_value = [
            _persona_doc("/data/wiki/assistant-notes.md", "not the persona"),
            _persona_doc("/data/wiki/persona.md", "You are {{ASSISTANT_NAME}}, the persona."),
        ]

        ctrl = self._controller(mm)
        ctrl._load_persona()

        assert ctrl._persona_cache == "You are Localist, the persona."
        mm.get_all_documents.assert_called_with(doc_type="wiki")

    def test_real_index_persona_survives_many_builtin_pages(self, mm, tmp_path):
        wiki = tmp_path / "wiki"
        wiki.mkdir()
        (wiki / "persona.md").write_text("You are {{ASSISTANT_NAME}}, a research assistant.")
        mm.index_document(wiki / "persona.md", doc_type="wiki")
        root = tmp_path / "builtin"
        (root / "wiki-seed").mkdir(parents=True)
        # Distinct content: query_corpus() collapses identical pages to one.
        for i in range(10):
            (root / "wiki-seed" / f"assistant-{i}.md").write_text(
                f"page {i}: " + "assistant persona identity research " * 5
            )
        sync_builtin_docs(mm, root=root)
        # Precondition: the old unfiltered top-3 query really loses persona.md.
        unfiltered = mm.query_corpus("assistant persona identity research", max_results=3)
        assert not any(str(d.path).endswith("persona.md") for d in unfiltered)

        ctrl = self._controller(mm)
        ctrl._load_persona()

        assert ctrl._persona_cache == "You are Localist, a research assistant."


class TestBundledPagesParse:
    """Every shipped page's front matter must be valid YAML with a title and
    a description: a stray ": " in a value once made a page unparseable, and
    retrieval then dropped it (Phase 8 of PLAN_self_docs_wiki.md)."""

    @pytest.mark.parametrize(
        "page",
        sorted(p for folder in ("wiki-seed", "user-setup-guide")
               for p in (REPO_ROOT / "docs" / folder).glob("*.md")
               if p.name != "README.md"),
        ids=lambda p: p.name,
    )
    def test_front_matter_is_valid(self, page):
        from localist.wiki_doc import parse_wiki_doc
        meta = parse_wiki_doc(page.read_text(encoding="utf-8")).frontmatter
        assert isinstance(meta, dict)
        assert meta.get("title") and meta.get("description")


class TestChipLabels:
    """Every built-in page has a short chip label (CHIP_LABELS), and no label
    is left over from a page that's gone (2026-12-10, Phase 3)."""

    def _names(self):
        return {
            p.stem for pages in discover_builtin_docs(REPO_ROOT / "docs").values() for p in pages
        }

    def test_every_page_has_a_label(self):
        missing = self._names() - set(CHIP_LABELS)
        assert not missing, f"add these pages to builtin_docs.CHIP_LABELS: {sorted(missing)}"

    def test_no_label_for_a_missing_page(self):
        assert not set(CHIP_LABELS) - self._names()

    def test_labels_are_short_and_unique(self):
        labels = list(CHIP_LABELS.values())
        assert len(set(labels)) == len(labels)
        assert all(0 < len(label) <= 28 for label in labels)

    def test_label_lookup_by_key(self):
        assert builtin_chip_label("builtin:user-setup-guide/setup-api-keys.md") == "API keys"
