"""
Settings → Advanced → Persona (§7.45, §3.7g): GET /settings/persona,
POST /settings/persona/reveal and POST /settings/persona/restore. Also the
persona_seed helpers behind them (persona_status, restore_default_persona).
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from localist import main
from localist.memory_manager import MemoryManager
from localist.persona_seed import (
    PERSONA_FILENAME, SEED_MARKER_FILENAME, persona_status, restore_default_persona,
)

_TEMPLATES = Path(__file__).resolve().parents[2] / "templates"
_OWN = "---\ntype: RESEARCH_NOTE\ntitle: Persona\n---\nMy own persona.\n"


@pytest.fixture
def wiki(tmp_path):
    d = tmp_path / "data" / "wiki"
    d.mkdir(parents=True)
    return d


@pytest.fixture
def client(app_state, wiki, tmp_path):
    controller = MagicMock()
    mm = MemoryManager(db_path=tmp_path / "mem.db")
    app_state.set(wiki_dir=wiki, templates_dir=_TEMPLATES, memory_manager=mm, controller=controller)
    return TestClient(main.app), controller, mm


# -- helpers -----------------------------------------------------------------

class TestPersonaStatus:
    def test_no_persona(self, wiki):
        assert persona_status(wiki, _TEMPLATES) == {
            "exists": False, "is_default": False, "template_available": True,
        }

    def test_unedited_default(self, wiki):
        (wiki / PERSONA_FILENAME).write_bytes((_TEMPLATES / PERSONA_FILENAME).read_bytes())
        assert persona_status(wiki, _TEMPLATES)["is_default"] is True

    def test_own_persona(self, wiki):
        (wiki / PERSONA_FILENAME).write_text(_OWN, encoding="utf-8")
        status = persona_status(wiki, _TEMPLATES)
        assert status["exists"] is True and status["is_default"] is False

    def test_missing_template(self, wiki, tmp_path):
        assert persona_status(wiki, tmp_path / "none")["template_available"] is False


class TestRestoreDefaultPersona:
    def test_backs_up_outside_the_wiki_then_writes_the_default(self, wiki):
        (wiki / PERSONA_FILENAME).write_text(_OWN, encoding="utf-8")
        backup = restore_default_persona(wiki, _TEMPLATES)
        assert backup is not None
        assert backup.parent == wiki.parent / "backups"
        assert backup.name.startswith("persona-backup-") and backup.suffix == ".md"
        assert backup.read_text(encoding="utf-8") == _OWN
        assert (wiki / PERSONA_FILENAME).read_bytes() == (_TEMPLATES / PERSONA_FILENAME).read_bytes()
        assert (wiki / SEED_MARKER_FILENAME).exists()
        assert sorted(p.name for p in wiki.iterdir()) == [SEED_MARKER_FILENAME, PERSONA_FILENAME]

    def test_no_persona_writes_it_with_no_backup(self, wiki):
        assert restore_default_persona(wiki, _TEMPLATES) is None
        assert (wiki / PERSONA_FILENAME).exists()
        assert not (wiki.parent / "backups").exists()

    def test_two_restores_in_one_second_keep_both_backups(self, wiki):
        (wiki / PERSONA_FILENAME).write_text(_OWN, encoding="utf-8")
        with patch("localist.persona_seed.datetime") as dt:
            dt.datetime.now.return_value.strftime.return_value = "2026-12-23-120000"
            dt.date.today.return_value.isoformat.return_value = "2026-12-23"
            first = restore_default_persona(wiki, _TEMPLATES)
            second = restore_default_persona(wiki, _TEMPLATES)
        assert first != second and first.exists() and second.exists()

    def test_missing_template_changes_nothing(self, wiki, tmp_path):
        (wiki / PERSONA_FILENAME).write_text(_OWN, encoding="utf-8")
        with pytest.raises(FileNotFoundError):
            restore_default_persona(wiki, tmp_path / "none")
        assert (wiki / PERSONA_FILENAME).read_text(encoding="utf-8") == _OWN

    def test_failed_write_puts_the_users_persona_back(self, wiki, monkeypatch):
        (wiki / PERSONA_FILENAME).write_text(_OWN, encoding="utf-8")
        real_replace = Path.replace

        def fail_on_tmp(self, target):
            if self.name.endswith(".tmp"):
                raise OSError("disk full")
            return real_replace(self, target)

        monkeypatch.setattr(Path, "replace", fail_on_tmp)
        with pytest.raises(OSError):
            restore_default_persona(wiki, _TEMPLATES)
        assert (wiki / PERSONA_FILENAME).read_text(encoding="utf-8") == _OWN
        assert not (wiki / f".{PERSONA_FILENAME}.tmp").exists()


# -- endpoints ---------------------------------------------------------------

class TestPersonaEndpoints:
    def test_get_status(self, client, wiki):
        test_client, _, _ = client
        body = test_client.get("/settings/persona").json()
        assert body["exists"] is False and body["template_available"] is True
        assert body["path"].endswith("wiki/persona.md")
        assert body["backup"] is None

    def test_restore_reindexes_and_clears_the_persona_cache(self, client, wiki):
        test_client, controller, mm = client
        (wiki / PERSONA_FILENAME).write_text(_OWN, encoding="utf-8")
        mm.index_directory(wiki, doc_type="wiki", embed=False)

        resp = test_client.post("/settings/persona/restore")

        assert resp.status_code == 200
        body = resp.json()
        assert body["exists"] is True and body["is_default"] is True
        assert "backups/persona-backup-" in body["backup"]
        controller.invalidate_persona_cache.assert_called_once()
        docs = [d for d in mm.get_all_documents(doc_type="wiki") if str(d.path).endswith(PERSONA_FILENAME)]
        assert len(docs) == 1 and "# Who You Are" in docs[0].content

    def test_restore_without_a_template_is_404(self, client, app_state, tmp_path):
        test_client, _, _ = client
        app_state.set(templates_dir=tmp_path / "none")
        resp = test_client.post("/settings/persona/restore")
        assert resp.status_code == 404

    def test_reveal_selects_the_file_in_finder(self, client, wiki, monkeypatch):
        test_client, _, _ = client
        (wiki / PERSONA_FILENAME).write_text(_OWN, encoding="utf-8")
        monkeypatch.setattr(main.sys, "platform", "darwin")
        proc = MagicMock()
        proc.wait = AsyncMock(return_value=0)
        with patch.object(main.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc)) as spawn:
            resp = test_client.post("/settings/persona/reveal")
        assert resp.status_code == 200
        assert spawn.call_args.args == ("open", "-R", str(wiki / PERSONA_FILENAME))

    def test_reveal_opens_the_wiki_folder_when_there_is_no_persona(self, client, wiki, monkeypatch):
        test_client, _, _ = client
        monkeypatch.setattr(main.sys, "platform", "darwin")
        proc = MagicMock()
        proc.wait = AsyncMock(return_value=0)
        with patch.object(main.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc)) as spawn:
            test_client.post("/settings/persona/reveal")
        assert spawn.call_args.args == ("open", str(wiki))

    def test_reveal_not_supported_off_macos(self, client, monkeypatch):
        test_client, _, _ = client
        monkeypatch.setattr(main.sys, "platform", "linux")
        assert test_client.post("/settings/persona/reveal").status_code == 501
