"""
Default persona on first launch (persona_seed.py, §3.7g): a wiki with no
persona.md gets the bundled template once; an existing persona is never
touched; a deleted one is not brought back; failures never stop startup.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from localist.persona_seed import (
    PERSONA_FILENAME, SEED_MARKER_FILENAME, seed_default_persona,
)

_REAL_TEMPLATES = Path(__file__).resolve().parents[2] / "templates"


@pytest.fixture
def wiki(tmp_path):
    d = tmp_path / "wiki"
    d.mkdir()
    return d


def test_writes_the_default_into_an_empty_wiki(wiki, caplog):
    with caplog.at_level(logging.INFO, logger="localist.persona_seed"):
        assert seed_default_persona(wiki, _REAL_TEMPLATES) == "written"
    assert (wiki / PERSONA_FILENAME).read_bytes() == (_REAL_TEMPLATES / PERSONA_FILENAME).read_bytes()
    assert (wiki / SEED_MARKER_FILENAME).exists()
    assert "Default persona: wrote persona.md" in caplog.text


def test_leaves_an_existing_persona_byte_identical(wiki):
    own = "---\ntype: RESEARCH_NOTE\ntitle: Persona\n---\nMy own persona.\n"
    (wiki / PERSONA_FILENAME).write_text(own, encoding="utf-8")
    assert seed_default_persona(wiki, _REAL_TEMPLATES) == "exists"
    assert (wiki / PERSONA_FILENAME).read_text(encoding="utf-8") == own
    assert not (wiki / SEED_MARKER_FILENAME).exists()


def test_a_deleted_default_is_not_written_again(wiki):
    assert seed_default_persona(wiki, _REAL_TEMPLATES) == "written"
    (wiki / PERSONA_FILENAME).unlink()
    assert seed_default_persona(wiki, _REAL_TEMPLATES) == "already_seeded"
    assert not (wiki / PERSONA_FILENAME).exists()


def test_second_launch_changes_nothing(wiki):
    seed_default_persona(wiki, _REAL_TEMPLATES)
    (wiki / PERSONA_FILENAME).write_text("edited", encoding="utf-8")
    assert seed_default_persona(wiki, _REAL_TEMPLATES) == "exists"
    assert (wiki / PERSONA_FILENAME).read_text(encoding="utf-8") == "edited"


def test_missing_template_warns_and_writes_nothing(wiki, tmp_path, caplog):
    with caplog.at_level(logging.WARNING, logger="localist.persona_seed"):
        assert seed_default_persona(wiki, tmp_path / "no-templates") == "no_template"
    assert list(wiki.iterdir()) == []
    assert "template not found" in caplog.text


def test_unwritable_wiki_warns_and_leaves_no_partial_file(wiki, monkeypatch, caplog):
    import localist.persona_seed as mod

    def boom(src, dst):
        Path(dst).write_text("half", encoding="utf-8")
        raise OSError("read-only file system")

    monkeypatch.setattr(mod.shutil, "copyfile", boom)
    with caplog.at_level(logging.WARNING, logger="localist.persona_seed"):
        assert seed_default_persona(wiki, _REAL_TEMPLATES) == "failed"
    assert list(wiki.iterdir()) == []
    assert "read-only file system" in caplog.text


def test_missing_wiki_folder_never_raises(tmp_path):
    assert seed_default_persona(tmp_path / "absent", _REAL_TEMPLATES) == "failed"


def test_marker_is_skipped_by_every_wiki_listing(wiki):
    """No .md suffix: the Files sidebar / list_files, the index and the graph
    all count .md files only."""
    from localist.folder_listing import list_folder

    seed_default_persona(wiki, _REAL_TEMPLATES)
    names = [p.name for p in list_folder("wiki", wiki)]
    assert names == [PERSONA_FILENAME]


def test_seeded_persona_is_indexed_and_loaded(wiki):
    """End to end on a real MemoryManager: seed, index (as startup does), and
    _load_persona() finds it on the first turn."""
    from unittest.mock import MagicMock

    from localist.controller_agent import ControllerAgent
    from localist.memory_manager import MemoryManager

    seed_default_persona(wiki, _REAL_TEMPLATES)
    mm = MemoryManager(db_path=wiki.parent / "mem.db")
    assert mm.index_directory(wiki, doc_type="wiki", embed=False) == 1
    runtime = MagicMock()
    runtime.is_local = True
    persona = ControllerAgent(runtime=runtime, agents=[], memory_manager=mm)._load_persona()
    assert persona is not None
    assert persona.startswith("# Who You Are\nYou are Localist,")


def test_startup_seeds_before_indexing_the_wiki():
    """lifespan() never runs in the suite, so check its order in the source:
    the seed must come after the wiki mkdir and before the wiki is indexed,
    or the first turn would run without the persona."""
    import inspect

    from localist import main

    src = inspect.getsource(main.lifespan)
    mkdir = src.index("_dir.mkdir(parents=True, exist_ok=True)")
    seed = src.index("seed_default_persona(wiki_dir, templates_dir)")
    index = src.index('wiki_dir, doc_type="wiki"')
    assert mkdir < seed < index
