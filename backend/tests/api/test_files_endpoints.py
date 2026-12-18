"""
/files endpoints: uploads to raw/, generated files and wiki files.

Merged 2026-12-18 (test consolidation, Phase C) from: test_files_upload_endpoint.py, test_files_generated_endpoint.py, test_files_wiki_endpoint.py.

── test_files_upload_endpoint.py ──
Tests for POST /files/upload and GET /files/raw (main.py) — the wiki
raw-file upload/listing endpoints, widened alongside the local OCR service
(docs/architecture/22-local-ocr-service.md) to accept OCR-eligible
(image/PDF) files in addition to .md/.txt. No test previously existed for
either endpoint at all; this also backfills basic .md/.txt coverage.

Follows test_files_wiki_endpoint.py's fixture convention: the real FastAPI
lifespan is never triggered, and _state.raw_dir is set up per-test.

── test_files_generated_endpoint.py ──
Tests for POST /files/generated (main.py) — the direct-write counterpart to
the model-driven file_op write_file MCP tool, added so a user-triggered
"Save as" on a chat turn can land a file in generated_files/ without going
through the agent/MCP round trip.

Follows test_files_upload_endpoint.py's fixture convention: the real FastAPI
lifespan is never triggered, and _state.generated_dir is set up per-test —
plus file_ops' own module-global sandbox root is synced to it, mirroring
what main.py's startup path does via _set_generated_file_root().

── test_files_wiki_endpoint.py ──
Tests for GET /files/wiki (main.py) — the wiki-page listing endpoint reused
by both the Files sidebar and Feature A's wiki-pin picker.

Covers OKF alignment (§18): index.md/logs.md/MEMORY.md must never appear in
the response — they're structural/generated files, never a page a user
would pin as a diff target. Follows test_wiki_apply_diff_endpoint.py's
fixture convention: the real FastAPI lifespan is never triggered, and
_state.wiki_dir is set up per-test.
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from localist import main
from localist.mcp_server import file_ops


# ===========================================================================
# From test_files_upload_endpoint.py
# ===========================================================================

@pytest.fixture()
def upload_client(tmp_path, app_state):
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    app_state.set(raw_dir=raw_dir, memory_manager=None)
    return TestClient(main.app), raw_dir


class TestFilesUploadEndpoint:

    def test_uploads_md_file(self, upload_client):
        test_client, raw_dir = upload_client
        resp = test_client.post(
            "/files/upload",
            files={"file": ("note.md", b"# A note\n", "text/markdown")},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["filename"] == "note.md"
        assert body["type"] == "raw"
        assert (raw_dir / "note.md").read_bytes() == b"# A note\n"

    def test_uploads_ocr_eligible_png_bytes_unchanged(self, upload_client):
        test_client, raw_dir = upload_client
        png_bytes = b"\x89PNG\r\n\x1a\n\xff\xd8\xff\x00not-a-real-png-but-bytes"
        resp = test_client.post(
            "/files/upload",
            files={"file": ("scan.png", png_bytes, "image/png")},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["filename"] == "scan.png"
        assert body["type"] == "raw"
        # Saved as-is — no OCR at upload time (WikiAgent extracts lazily).
        assert (raw_dir / "scan.png").read_bytes() == png_bytes

    def test_uploads_ocr_eligible_pdf(self, upload_client):
        test_client, raw_dir = upload_client
        pdf_bytes = b"%PDF-1.4\xff\xfe not a real pdf but bytes"
        resp = test_client.post(
            "/files/upload",
            files={"file": ("doc.pdf", pdf_bytes, "application/pdf")},
        )
        assert resp.status_code == 200
        assert (raw_dir / "doc.pdf").read_bytes() == pdf_bytes

    def test_rejects_unsupported_extension(self, upload_client):
        test_client, raw_dir = upload_client
        resp = test_client.post(
            "/files/upload",
            files={"file": ("archive.zip", b"PK\x03\x04", "application/zip")},
        )
        assert resp.status_code == 422
        assert "Unsupported file type" in resp.json()["detail"]
        assert not (raw_dir / "archive.zip").exists()

    def test_overwrites_existing_file_with_same_name(self, upload_client):
        test_client, raw_dir = upload_client
        (raw_dir / "note.txt").write_text("old", encoding="utf-8")
        resp = test_client.post(
            "/files/upload",
            files={"file": ("note.txt", b"new", "text/plain")},
        )
        assert resp.status_code == 200
        assert (raw_dir / "note.txt").read_text(encoding="utf-8") == "new"


class TestFilesRawEndpoint:

    def test_lists_md_txt_and_ocr_eligible_files(self, upload_client):
        test_client, raw_dir = upload_client
        (raw_dir / "a.md").write_text("A", encoding="utf-8")
        (raw_dir / "b.txt").write_text("B", encoding="utf-8")
        (raw_dir / "c.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (raw_dir / "d.pdf").write_bytes(b"%PDF-1.4")
        (raw_dir / "e.heic").write_bytes(b"\x00\x00\x00 ftypheic")

        resp = test_client.get("/files/raw")

        assert resp.status_code == 200
        names = {f["filename"] for f in resp.json()["files"]}
        assert names == {"a.md", "b.txt", "c.png", "d.pdf", "e.heic"}

    def test_excludes_unsupported_extensions(self, upload_client):
        test_client, raw_dir = upload_client
        (raw_dir / "keep.md").write_text("keep", encoding="utf-8")
        (raw_dir / "skip.py").write_text("print(1)", encoding="utf-8")

        resp = test_client.get("/files/raw")

        assert resp.status_code == 200
        names = {f["filename"] for f in resp.json()["files"]}
        assert names == {"keep.md"}

    def test_empty_raw_dir_returns_empty_list(self, upload_client):
        test_client, _ = upload_client
        resp = test_client.get("/files/raw")
        assert resp.status_code == 200
        assert resp.json()["files"] == []


# ===========================================================================
# From test_files_generated_endpoint.py
# ===========================================================================

@pytest.fixture()
def generated_client(tmp_path, monkeypatch, app_state):
    generated_dir = tmp_path / "generated_files"
    generated_dir.mkdir()
    app_state.set(generated_dir=generated_dir)
    monkeypatch.setattr(file_ops, "_project_root", file_ops._project_root)
    file_ops.set_project_root(generated_dir)
    return TestClient(main.app), generated_dir


class TestFilesGeneratedEndpoint:

    def test_saves_txt_file(self, generated_client):
        test_client, generated_dir = generated_client
        resp = test_client.post(
            "/files/generated",
            json={"filename": "meeting-notes", "extension": "txt", "content": "hello"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["filename"] == "meeting-notes.txt"
        assert body["type"] == "generated"
        assert (generated_dir / "meeting-notes.txt").read_text(encoding="utf-8") == "hello"

    def test_saves_md_file(self, generated_client):
        test_client, generated_dir = generated_client
        resp = test_client.post(
            "/files/generated",
            json={"filename": "summary", "extension": "md", "content": "# Summary\n"},
        )
        assert resp.status_code == 200
        assert resp.json()["filename"] == "summary.md"
        assert (generated_dir / "summary.md").read_text(encoding="utf-8") == "# Summary\n"

    def test_auto_versions_on_name_collision(self, generated_client):
        test_client, generated_dir = generated_client
        (generated_dir / "note.txt").write_text("old", encoding="utf-8")

        resp = test_client.post(
            "/files/generated",
            json={"filename": "note", "extension": "txt", "content": "new"},
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["filename"] == "note_2.txt"
        assert (generated_dir / "note.txt").read_text(encoding="utf-8") == "old"
        assert (generated_dir / "note_2.txt").read_text(encoding="utf-8") == "new"

    def test_sanitizes_path_traversal_attempt(self, generated_client):
        test_client, generated_dir = generated_client
        resp = test_client.post(
            "/files/generated",
            json={"filename": "../../etc/passwd", "extension": "txt", "content": "x"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert "/" not in body["filename"]
        assert Path(body["path"]).parent == generated_dir.resolve()

    def test_rejects_empty_content(self, generated_client):
        test_client, _ = generated_client
        resp = test_client.post(
            "/files/generated",
            json={"filename": "empty", "extension": "txt", "content": "   "},
        )
        assert resp.status_code == 400
        assert "content" in resp.json()["detail"]

    def test_rejects_filename_with_no_valid_characters(self, generated_client):
        test_client, _ = generated_client
        resp = test_client.post(
            "/files/generated",
            json={"filename": "!!!???", "extension": "txt", "content": "hello"},
        )
        assert resp.status_code == 400
        assert "filename" in resp.json()["detail"]

    def test_rejects_unsupported_extension(self, generated_client):
        test_client, _ = generated_client
        resp = test_client.post(
            "/files/generated",
            json={"filename": "note", "extension": "pdf", "content": "hello"},
        )
        assert resp.status_code == 422


# ===========================================================================
# From test_files_wiki_endpoint.py
# ===========================================================================

@pytest.fixture()
def wiki_client(tmp_path, app_state):
    wiki_dir = tmp_path / "wiki"
    wiki_dir.mkdir()
    app_state.set(wiki_dir=wiki_dir)
    return TestClient(main.app), wiki_dir


class TestFilesWikiEndpoint:

    def test_excludes_meta_wiki_filenames(self, wiki_client):
        test_client, wiki_dir = wiki_client
        (wiki_dir / "real-page.md").write_text("# Real Page\n", encoding="utf-8")
        (wiki_dir / "index.md").write_text("# Wiki Index\n", encoding="utf-8")
        (wiki_dir / "logs.md").write_text("# Wiki Changelog\n", encoding="utf-8")
        (wiki_dir / "MEMORY.md").write_text("# Memory\n", encoding="utf-8")

        resp = test_client.get("/files/wiki")

        assert resp.status_code == 200
        names = [f["name"] for f in resp.json()["files"]]
        assert names == ["real-page"]

    def test_empty_wiki_dir_returns_empty_list(self, wiki_client):
        test_client, _ = wiki_client
        resp = test_client.get("/files/wiki")
        assert resp.status_code == 200
        assert resp.json()["files"] == []
