"""
Tests for chat attachments kept with their message (§11.10):
chat_attachments.py, the attachment fields of POST /chat/files, the
attachment_ids → user-turn metadata link on POST /task and /task/stream,
and GET /chat/attachments/{id}.

The upload root points at tmp_path. OCR is replaced by a stub (the read
itself is covered by test_chat_files_ocr.py), the memory manager by a
MagicMock, and Quartz by a patched reencode_image, so nothing here needs a
live service or macOS.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from localist import chat_attachments, main, session_files
from localist.mcp_server import ocr

_JPEG = b"\xff\xd8\xff\xe0fake-jpeg-bytes"
_PNG = b"\x89PNG\r\n\x1a\nfake-png-bytes"
_PDF = b"%PDF-1.7\nfake-pdf-bytes"
_HEIC = b"\x00\x00\x00\x18ftypheicfake-heic-bytes"


@pytest.fixture()
def upload_root(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(ocr, "_upload_root", tmp_path)
    return tmp_path


@pytest.fixture()
def client(upload_root: Path, monkeypatch):
    async def fake_ocr(filename, raw, mime_type):
        return f"Text read from {filename}"

    monkeypatch.setattr(main, "_extract_text_via_ocr", fake_ocr)
    prev_runtime = main._state.runtime
    main._state.runtime = MagicMock(name="fake_runtime")
    session_files.clear()
    yield TestClient(main.app)
    main._state.runtime = prev_runtime
    session_files.clear()


@pytest.fixture()
def memory_manager():
    prev = main._state.memory_manager
    main._state.memory_manager = MagicMock(name="fake_memory_manager")
    yield main._state.memory_manager
    main._state.memory_manager = prev


@pytest.fixture()
def no_quartz():
    with patch.object(chat_attachments, "reencode_image", side_effect=ImportError("no Quartz")):
        yield


def _upload(client: TestClient, name: str, data: bytes, mime: str = "application/octet-stream"):
    return client.post("/chat/files", files={"file": (name, data, mime)})


def _user_turn_metadata(mm: MagicMock):
    user_calls = [c for c in mm.add_chat_turn.call_args_list if c.kwargs["role"] == "user"]
    assert len(user_calls) == 1
    return user_calls[0].kwargs["metadata"]


# ---------------------------------------------------------------------------
# Upload
# ---------------------------------------------------------------------------

class TestUpload:
    def test_image_upload_returns_id_and_keeps_a_copy(self, client, upload_root, no_quartz):
        resp = _upload(client, "cat.jpg", _JPEG, "image/jpeg")
        assert resp.status_code == 200
        body = resp.json()
        assert chat_attachments.is_valid_id(body["attachment_id"])
        assert body["kind"] == "image"
        assert body["mime_type"] == "image/jpeg"
        assert body["size_bytes"] == len(_JPEG)

        folder = upload_root / "attachments"
        assert (folder / f"{body['attachment_id']}.jpg").read_bytes() == _JPEG
        info = json.loads((folder / f"{body['attachment_id']}.json").read_text())
        assert info["filename"] == "cat.jpg"
        # The existing by-name copy (wiki ingest path) is unchanged.
        assert body["path"] == str(upload_root / "cat.jpg")
        assert (upload_root / "cat.jpg").read_bytes() == _JPEG

    def test_pdf_upload_returns_pdf_kind(self, client, upload_root):
        body = _upload(client, "report.pdf", _PDF, "application/pdf").json()
        assert body["kind"] == "pdf"
        assert body["mime_type"] == "application/pdf"
        assert (upload_root / "attachments" / f"{body['attachment_id']}.pdf").read_bytes() == _PDF

    def test_text_upload_gets_no_id(self, client, upload_root):
        body = _upload(client, "notes.txt", b"plain notes", "text/plain").json()
        assert "attachment_id" not in body
        assert not (upload_root / "attachments").exists() or not any((upload_root / "attachments").iterdir())

    def test_same_name_twice_gets_two_ids_and_two_files(self, client, upload_root, no_quartz):
        first = _upload(client, "photo.png", _PNG, "image/png").json()
        session_files.clear()  # the session cache refuses a duplicate name
        second = _upload(client, "photo.png", _PNG + b"-second", "image/png").json()
        assert first["attachment_id"] != second["attachment_id"]
        folder = upload_root / "attachments"
        assert (folder / f"{first['attachment_id']}.png").read_bytes() == _PNG
        assert (folder / f"{second['attachment_id']}.png").read_bytes() == _PNG + b"-second"

    def test_detach_leaves_the_kept_copy(self, client, upload_root, no_quartz):
        body = _upload(client, "cat.jpg", _JPEG, "image/jpeg").json()
        assert client.delete("/chat/files/cat.jpg").status_code == 200
        assert not (upload_root / "cat.jpg").exists()
        assert (upload_root / "attachments" / f"{body['attachment_id']}.jpg").exists()

    def test_failed_copy_still_uploads_without_id(self, client, upload_root):
        with patch.object(chat_attachments, "save_attachment", return_value=None):
            resp = _upload(client, "cat.jpg", _JPEG, "image/jpeg")
        assert resp.status_code == 200
        assert "attachment_id" not in resp.json()


class TestHeicPreview:
    def test_preview_written_and_served_when_quartz_available(self, client, upload_root):
        with patch.object(chat_attachments, "reencode_image", return_value=_JPEG) as reencode:
            body = _upload(client, "IMG_0001.heic", _HEIC, "image/heic").json()
        reencode.assert_called_once()
        assert reencode.call_args.kwargs["as_png"] is False
        aid = body["attachment_id"]
        assert body["mime_type"] == "image/heic"
        assert (upload_root / "attachments" / f"{aid}.preview.jpg").read_bytes() == _JPEG

        resp = client.get(f"/chat/attachments/{aid}")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/jpeg"
        assert resp.content == _JPEG
        assert "IMG_0001.jpg" in resp.headers["content-disposition"]

    def test_no_preview_without_quartz_serves_heic(self, client, upload_root, no_quartz):
        aid = _upload(client, "IMG_0002.heic", _HEIC, "image/heic").json()["attachment_id"]
        assert not (upload_root / "attachments" / f"{aid}.preview.jpg").exists()
        resp = client.get(f"/chat/attachments/{aid}")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/heic"
        assert resp.content == _HEIC

    def test_preview_decode_failure_keeps_upload(self, client, upload_root):
        with patch.object(chat_attachments, "reencode_image", side_effect=ValueError("could not be decoded")):
            resp = _upload(client, "broken.heic", _HEIC, "image/heic")
        assert resp.status_code == 200
        aid = resp.json()["attachment_id"]
        assert (upload_root / "attachments" / f"{aid}.heic").exists()
        assert not (upload_root / "attachments" / f"{aid}.preview.jpg").exists()

    def test_other_images_get_no_preview(self, client, upload_root):
        with patch.object(chat_attachments, "reencode_image") as reencode:
            _upload(client, "cat.jpg", _JPEG, "image/jpeg")
        reencode.assert_not_called()


# ---------------------------------------------------------------------------
# Linking ids to the user turn
# ---------------------------------------------------------------------------

class TestEntriesForTurn:
    def test_known_ids_become_entries_in_order(self, upload_root, no_quartz):
        a = chat_attachments.save_attachment(_JPEG, "a.jpg")["attachment_id"]
        b = chat_attachments.save_attachment(_PDF, "b.pdf")["attachment_id"]
        entries = chat_attachments.entries_for_turn([b, a])
        assert entries == [
            {"id": b, "filename": "b.pdf", "mime_type": "application/pdf", "kind": "pdf", "size_bytes": len(_PDF)},
            {"id": a, "filename": "a.jpg", "mime_type": "image/jpeg", "kind": "image", "size_bytes": len(_JPEG)},
        ]

    def test_unknown_malformed_and_repeated_ids_dropped(self, upload_root, no_quartz):
        a = chat_attachments.save_attachment(_JPEG, "a.jpg")["attachment_id"]
        entries = chat_attachments.entries_for_turn(
            [a, "0" * 32, "not-an-id", "../../etc/passwd", a.upper(), a]
        )
        assert [e["id"] for e in entries] == [a]

    def test_id_whose_file_is_gone_is_dropped(self, upload_root, no_quartz):
        a = chat_attachments.save_attachment(_JPEG, "a.jpg")["attachment_id"]
        (upload_root / "attachments" / f"{a}.jpg").unlink()
        assert chat_attachments.entries_for_turn([a]) == []

    def test_tampered_info_extension_is_refused(self, upload_root, no_quartz):
        a = chat_attachments.save_attachment(_JPEG, "a.jpg")["attachment_id"]
        info_path = upload_root / "attachments" / f"{a}.json"
        info = json.loads(info_path.read_text())
        info["ext"] = "/../../secret.txt"
        info_path.write_text(json.dumps(info))
        assert chat_attachments.entries_for_turn([a]) == []
        assert chat_attachments.file_for_serving(a) is None


class TestTaskLinksAttachments:
    @pytest.fixture()
    def controller(self):
        prev = main._state.controller
        fake = MagicMock(name="fake_controller")
        fake.handle_task.return_value = {
            "task_id": "t1", "status": "complete", "answer": "ok", "sources": [], "metadata": {},
        }
        fake.route_task.side_effect = RuntimeError("stop after the user turn")
        main._state.controller = fake
        yield fake
        main._state.controller = prev

    def test_blocking_task_saves_attachments_on_user_turn(self, client, memory_manager, controller, no_quartz):
        aid = _upload(client, "cat.jpg", _JPEG, "image/jpeg").json()["attachment_id"]
        resp = client.post("/task", json={
            "task_id": "t1", "instruction": "what is this?", "conversation_id": "c1",
            "attachment_ids": [aid, "f" * 32],
        })
        assert resp.status_code == 200
        assert _user_turn_metadata(memory_manager) == {"attachments": [{
            "id": aid, "filename": "cat.jpg", "mime_type": "image/jpeg",
            "kind": "image", "size_bytes": len(_JPEG),
        }]}
        # The ids never reach the controller.
        task_dict = controller.handle_task.call_args.args[0]
        assert "attachment_ids" not in task_dict["context"]
        assert aid not in json.dumps(task_dict)

    def test_streaming_task_saves_attachments_on_user_turn(self, client, memory_manager, controller):
        aid = _upload(client, "report.pdf", _PDF, "application/pdf").json()["attachment_id"]
        resp = client.post("/task/stream", json={
            "task_id": "t2", "instruction": "summarise", "conversation_id": "c1",
            "attachment_ids": [aid],
        })
        assert resp.status_code == 200
        meta = _user_turn_metadata(memory_manager)
        assert [e["id"] for e in meta["attachments"]] == [aid]
        assert meta["attachments"][0]["kind"] == "pdf"
        context = controller.route_task.call_args.args[1]
        assert aid not in json.dumps(context)

    def test_no_ids_leaves_metadata_empty(self, client, memory_manager, controller):
        client.post("/task", json={"task_id": "t3", "instruction": "hi", "conversation_id": "c1"})
        assert _user_turn_metadata(memory_manager) is None

    def test_only_unknown_ids_leaves_metadata_empty(self, client, memory_manager, controller):
        resp = client.post("/task", json={
            "task_id": "t4", "instruction": "hi", "conversation_id": "c1",
            "attachment_ids": ["../x", "a" * 32],
        })
        assert resp.status_code == 200
        assert _user_turn_metadata(memory_manager) is None

    def test_lookup_error_never_breaks_the_task(self, client, memory_manager, controller):
        with patch.object(chat_attachments, "entries_for_turn", side_effect=OSError("disk gone")):
            resp = client.post("/task", json={
                "task_id": "t5", "instruction": "hi", "conversation_id": "c1",
                "attachment_ids": ["a" * 32],
            })
        assert resp.status_code == 200
        assert _user_turn_metadata(memory_manager) is None


# ---------------------------------------------------------------------------
# Serving
# ---------------------------------------------------------------------------

class TestServe:
    def test_serves_image_inline_with_its_type(self, client, no_quartz):
        aid = _upload(client, "cat.png", _PNG, "image/png").json()["attachment_id"]
        resp = client.get(f"/chat/attachments/{aid}")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/png"
        assert resp.headers["content-disposition"].startswith("inline")
        assert resp.content == _PNG

    def test_serves_pdf_inline(self, client):
        aid = _upload(client, "report.pdf", _PDF, "application/pdf").json()["attachment_id"]
        resp = client.get(f"/chat/attachments/{aid}")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "application/pdf"
        assert resp.headers["content-disposition"].startswith("inline")

    def test_unknown_id_is_404(self, client):
        assert client.get(f"/chat/attachments/{'0' * 32}").status_code == 404

    @pytest.mark.parametrize("bad", ["not-an-id", "A" * 32, "0" * 31, "0" * 33, "..%2F..%2Fsecret", "%2E%2E"])
    def test_malformed_ids_are_404(self, client, bad):
        assert client.get(f"/chat/attachments/{bad}").status_code == 404

    def test_traversal_path_never_reaches_a_file(self, client, upload_root):
        (upload_root / "secret.txt").write_text("private")
        resp = client.get("/chat/attachments/../secret.txt")
        assert resp.status_code == 404
        assert "private" not in resp.text


# ---------------------------------------------------------------------------
# Cleanup (Phase 2)
# ---------------------------------------------------------------------------

import os
import sqlite3

from localist.memory_manager import MemoryManager


def _files_of(upload_root: Path, attachment_id: str) -> list[str]:
    folder = upload_root / "attachments"
    return sorted(p.name for p in folder.glob(f"{attachment_id}*")) if folder.exists() else []


def _keep(raw: bytes, name: str) -> str:
    return chat_attachments.save_attachment(raw, name)["attachment_id"]


def _add_user_turn(mm: MemoryManager, conversation_id: str, attachment_ids: list[str], task_id: str = "t"):
    entries = chat_attachments.entries_for_turn(attachment_ids)
    mm.add_chat_turn(
        task_id=task_id, role="user", content="look at this",
        conversation_id=conversation_id, metadata={"attachments": entries},
    )


@pytest.fixture()
def mm(tmp_path: Path) -> MemoryManager:
    return MemoryManager(db_path=tmp_path / "attachments.db")


class TestDeleteConversation:
    def test_removes_its_attachments_and_leaves_others(self, upload_root, mm, no_quartz):
        mine_img, mine_pdf, other = _keep(_JPEG, "a.jpg"), _keep(_PDF, "b.pdf"), _keep(_PNG, "c.png")
        _add_user_turn(mm, "c1", [mine_img, mine_pdf])
        mm.add_chat_turn(task_id="t", role="assistant", content="ok", conversation_id="c1")
        _add_user_turn(mm, "c2", [other])

        assert mm.delete_conversation("c1") == 2
        assert _files_of(upload_root, mine_img) == []
        assert _files_of(upload_root, mine_pdf) == []
        assert _files_of(upload_root, other) == [f"{other}.json", f"{other}.png"]

    def test_removes_heic_preview_too(self, upload_root, mm):
        with patch.object(chat_attachments, "reencode_image", return_value=_JPEG):
            heic = _keep(_HEIC, "IMG.heic")
        assert len(_files_of(upload_root, heic)) == 3
        _add_user_turn(mm, "c1", [heic])
        mm.delete_conversation("c1")
        assert _files_of(upload_root, heic) == []

    def test_unknown_conversation_touches_nothing(self, upload_root, mm, no_quartz):
        a = _keep(_JPEG, "a.jpg")
        assert mm.delete_conversation("nope") == 0
        assert len(_files_of(upload_root, a)) == 2

    def test_file_removal_failure_never_breaks_the_delete(self, upload_root, mm, no_quartz):
        a = _keep(_JPEG, "a.jpg")
        _add_user_turn(mm, "c1", [a])
        with patch.object(Path, "unlink", side_effect=PermissionError("locked")):
            assert mm.delete_conversation("c1") == 1
        conn = sqlite3.connect(mm._db_path)
        assert conn.execute("SELECT COUNT(*) FROM chat_turns WHERE conversation_id = 'c1'").fetchone()[0] == 0
        conn.close()

    def test_folder_error_never_breaks_the_delete(self, upload_root, mm, no_quartz):
        a = _keep(_JPEG, "a.jpg")
        _add_user_turn(mm, "c1", [a])
        with patch.object(chat_attachments, "get_upload_root", side_effect=OSError("gone")):
            assert mm.delete_conversation("c1") == 1

    def test_delete_endpoint_removes_files(self, client, upload_root, mm):
        prev = main._state.memory_manager
        main._state.memory_manager = mm
        try:
            with patch.object(chat_attachments, "reencode_image", side_effect=ImportError):
                aid = _upload(client, "cat.jpg", _JPEG, "image/jpeg").json()["attachment_id"]
            _add_user_turn(mm, "c1", [aid])
            assert client.delete("/chat/history/conversations/c1").status_code == 200
        finally:
            main._state.memory_manager = prev
        assert _files_of(upload_root, aid) == []


class TestRetentionSweep:
    def _age_turns(self, mm: MemoryManager, conversation_id: str, days: float):
        conn = sqlite3.connect(mm._db_path)
        conn.execute(
            "UPDATE chat_turns SET created_at = created_at - ? WHERE conversation_id = ?",
            (days * 86400, conversation_id),
        )
        conn.commit()
        conn.close()

    def test_removes_attachments_of_expired_turns_only(self, upload_root, mm, no_quartz):
        old, new = _keep(_JPEG, "old.jpg"), _keep(_PDF, "new.pdf")
        _add_user_turn(mm, "old", [old])
        _add_user_turn(mm, "new", [new])
        self._age_turns(mm, "old", 10)
        mm.set_retention_preset("7d")

        result = mm.sweep_expired_memory()
        assert result["chat_turns_deleted"] == 1
        assert _files_of(upload_root, old) == []
        assert len(_files_of(upload_root, new)) == 2

    def test_forever_keeps_everything(self, upload_root, mm, no_quartz):
        old = _keep(_JPEG, "old.jpg")
        _add_user_turn(mm, "old", [old])
        self._age_turns(mm, "old", 400)
        mm.set_retention_preset("forever")
        assert mm.sweep_expired_memory()["chat_turns_deleted"] == 0
        assert len(_files_of(upload_root, old)) == 2


class TestOrphanSweep:
    def _backdate(self, upload_root: Path, attachment_id: str, hours: float):
        when = os.path.getmtime(next((upload_root / "attachments").glob(f"{attachment_id}*"))) - hours * 3600
        for path in (upload_root / "attachments").glob(f"{attachment_id}*"):
            os.utime(path, (when, when))

    def test_respects_the_24_hour_limit(self, upload_root, mm, no_quartz):
        fresh, stale, sent = _keep(_JPEG, "fresh.jpg"), _keep(_JPEG, "stale.jpg"), _keep(_PDF, "sent.pdf")
        self._backdate(upload_root, stale, 25)
        self._backdate(upload_root, sent, 1000)
        _add_user_turn(mm, "c1", [sent])

        removed = chat_attachments.sweep_orphans(mm.referenced_attachment_ids())
        assert removed == 1
        assert _files_of(upload_root, stale) == []
        assert len(_files_of(upload_root, fresh)) == 2
        assert len(_files_of(upload_root, sent)) == 2

    def test_just_under_24_hours_is_kept(self, upload_root, no_quartz):
        a = _keep(_JPEG, "a.jpg")
        self._backdate(upload_root, a, 23.9)
        assert chat_attachments.sweep_orphans(set()) == 0
        assert len(_files_of(upload_root, a)) == 2

    def test_leaves_unrelated_files_alone(self, upload_root, no_quartz):
        folder = chat_attachments.attachments_dir()
        stray = folder / "notes.txt"
        stray.write_text("x")
        os.utime(stray, (0, 0))
        assert chat_attachments.sweep_orphans(set()) == 0
        assert stray.exists()

    def test_missing_folder_is_a_no_op(self, upload_root):
        assert chat_attachments.sweep_orphans(set()) == 0
        assert not (upload_root / "attachments").exists()

    def test_referenced_ids_ignore_malformed_metadata(self, mm, upload_root, no_quartz):
        a = _keep(_JPEG, "a.jpg")
        _add_user_turn(mm, "c1", [a])
        mm.add_chat_turn(task_id="t", role="user", content="x", conversation_id="c2",
                         metadata={"attachments": [{"id": "../evil"}, "junk", {"no": "id"}]})
        mm.add_chat_turn(task_id="t", role="user", content="y", conversation_id="c3",
                         metadata={"attachments": "not a list"})
        assert mm.referenced_attachment_ids() == {a}


class TestDetach:
    @pytest.fixture()
    def real_mm(self, mm):
        prev = main._state.memory_manager
        main._state.memory_manager = mm
        yield mm
        main._state.memory_manager = prev

    def test_detaching_unsent_attachment_removes_its_copy(self, client, upload_root, real_mm, no_quartz):
        aid = _upload(client, "cat.jpg", _JPEG, "image/jpeg").json()["attachment_id"]
        resp = client.delete(f"/chat/files/cat.jpg?attachment_id={aid}")
        assert resp.status_code == 200
        assert _files_of(upload_root, aid) == []
        assert not (upload_root / "cat.jpg").exists()

    def test_detaching_sent_attachment_keeps_its_copy(self, client, upload_root, real_mm, no_quartz):
        aid = _upload(client, "cat.jpg", _JPEG, "image/jpeg").json()["attachment_id"]
        _add_user_turn(real_mm, "c1", [aid])
        client.delete(f"/chat/files/cat.jpg?attachment_id={aid}")
        assert len(_files_of(upload_root, aid)) == 2

    def test_detach_with_malformed_id_still_detaches(self, client, upload_root, real_mm, no_quartz):
        aid = _upload(client, "cat.jpg", _JPEG, "image/jpeg").json()["attachment_id"]
        resp = client.delete("/chat/files/cat.jpg?attachment_id=..%2F..%2Fx")
        assert resp.status_code == 200
        assert len(_files_of(upload_root, aid)) == 2


class TestStaleUploadSweep:
    def _age(self, path: Path, hours: float):
        when = path.stat().st_mtime - hours * 3600
        os.utime(path, (when, when))

    def test_removes_old_by_name_copies_only(self, upload_root, no_quartz):
        old = upload_root / "old-photo.jpg"; old.write_bytes(_JPEG); self._age(old, 25)
        new = upload_root / "new-photo.jpg"; new.write_bytes(_JPEG); self._age(new, 23.9)
        hidden = upload_root / ".DS_Store"; hidden.write_bytes(b"x"); self._age(hidden, 1000)
        kept = _keep(_JPEG, "kept.jpg")
        for p in (upload_root / "attachments").iterdir():
            self._age(p, 1000)

        assert chat_attachments.sweep_stale_uploads() == 1
        assert not old.exists()
        assert new.exists()
        assert hidden.exists()
        # attachments/ is the other sweep's business, never this one's.
        assert len(_files_of(upload_root, kept)) == 2

    def test_removal_failure_never_raises(self, upload_root):
        old = upload_root / "old.pdf"; old.write_bytes(_PDF); self._age(old, 25)
        with patch.object(Path, "unlink", side_effect=PermissionError("locked")):
            assert chat_attachments.sweep_stale_uploads() == 0
        assert old.exists()

    def test_scan_failure_never_raises(self, upload_root):
        with patch.object(chat_attachments, "get_upload_root", side_effect=OSError("gone")):
            assert chat_attachments.sweep_stale_uploads() == 0
