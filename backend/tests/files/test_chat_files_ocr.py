"""
Tests for POST /chat/files (main.py) — the ephemeral chat-attachment
upload endpoint. Covers both branches: the original UTF-8-decode text path
(previously untested directly anywhere in this suite — test_session_files.py
only covers the underlying cache module, never the endpoint itself) and the
new image/PDF OCR-routing path added in
docs/architecture/22-local-ocr-service.md (Phase 1-4).

MCPToolDispatcher.dispatch() is monkeypatched per-test rather than
exercising a real MCP round trip or real Vision/PyMuPDF — those are
covered by test_mcp_server.py (ocr.extract_text unit tests) and
tools/test_dispatch_core.py (ocr_extract routing), plus live verification
against the real running stack during development (see
docs/architecture/22-local-ocr-service.md).

Follows test_chat_pin_wiki_page.py's fixture convention: the real FastAPI
lifespan is never triggered, and _state.runtime is set up per-test.
"""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from localist import main
from localist import session_files
from localist.image_model import IMAGE_MODEL_ENV
from localist.mcp_server import main as mcp_main
from localist.mcp_server import ocr, ocr_omlx
from localist.mcp_tool_dispatcher import MCPToolDispatcher
from localist.omlx_runtime_client import OMLXRuntimeClient
from localist.prompt_builder import ToolResult


@pytest.fixture()
def client(tmp_path: Path, monkeypatch, app_state):
    monkeypatch.setattr(ocr, "_upload_root", tmp_path)
    app_state.set(runtime=MagicMock(name="fake_runtime"))
    session_files.clear()
    yield TestClient(main.app)
    session_files.clear()


def _ok_dispatch(result_text: str, tool: str):
    def fake_dispatch(self, tools_to_call, instruction, context=None):
        assert tools_to_call == [tool]
        return [ToolResult(tool_name=tool, parameters="", result=result_text, success=True)]
    return fake_dispatch


def _failing_dispatch(error_text: str):
    def fake_dispatch(self, tools_to_call, instruction, context=None):
        return [ToolResult(tool_name="ocr_extract", parameters="", result=error_text, success=False)]
    return fake_dispatch


class TestTextFileUploadPath:
    """The original, pre-OCR text-upload path — unaffected by this feature,
    backfilled here since no prior test hit the endpoint directly."""

    def test_text_file_uploads_successfully(self, client):
        resp = client.post("/chat/files", files={"file": ("notes.md", b"# Hello\nsome notes", "text/markdown")})
        assert resp.status_code == 200
        body = resp.json()
        assert body["filename"] == "notes.md"
        assert body["token_estimate"] > 0

        files = session_files.get_files()
        assert len(files) == 1
        assert files[0].filename == "notes.md"
        assert files[0].content == "# Hello\nsome notes"
        assert files[0].source == "upload"

    def test_binary_non_utf8_file_returns_422(self, client):
        resp = client.post("/chat/files", files={"file": ("script.py", b"\xff\xfe\x00binary", "text/x-python")})
        assert resp.status_code == 422
        assert "could not be read as UTF-8" in resp.json()["detail"]
        assert session_files.get_files() == []

    def test_disallowed_extension_returns_400(self, client):
        resp = client.post("/chat/files", files={"file": ("archive.zip", b"not really a zip", "application/zip")})
        assert resp.status_code == 400
        assert "not supported" in resp.json()["detail"]


class TestOcrUploadPath:
    """Image/PDF uploads — routed through read_image (images) or
    ocr_extract (PDFs) instead of the UTF-8-decode branch. See main.py's
    _OCR_MIME_BY_EXTENSION."""

    def test_png_upload_success_lands_in_session_files(self, client):
        with patch.object(MCPToolDispatcher, "dispatch", _ok_dispatch("Extracted screenshot text", "read_image")):
            resp = client.post("/chat/files", files={"file": ("screenshot.png", b"\x89PNG fake bytes", "image/png")})

        assert resp.status_code == 200
        body = resp.json()
        assert body["filename"] == "screenshot.png"
        assert body["token_estimate"] > 0

        files = session_files.get_files()
        assert len(files) == 1
        assert files[0].filename == "screenshot.png"
        assert files[0].content == "Extracted screenshot text"
        assert files[0].source == "upload"

    def test_pdf_upload_success_lands_in_session_files(self, client):
        with patch.object(MCPToolDispatcher, "dispatch", _ok_dispatch("Extracted PDF text", "ocr_extract")):
            resp = client.post("/chat/files", files={"file": ("report.pdf", b"%PDF-fake", "application/pdf")})

        assert resp.status_code == 200
        files = session_files.get_files()
        assert files[0].filename == "report.pdf"
        assert files[0].content == "Extracted PDF text"

    def test_heic_upload_routes_through_read_image(self, client):
        calls = []

        def fake_dispatch(self, tools_to_call, instruction, context=None):
            calls.append(tools_to_call)
            return [ToolResult(tool_name="ocr_extract", parameters="", result="Extracted HEIC text", success=True)]

        with patch.object(MCPToolDispatcher, "dispatch", fake_dispatch):
            resp = client.post("/chat/files", files={"file": ("photo.heic", b"heic fake bytes", "image/heic")})

        assert resp.status_code == 200
        # Confirm it actually took the image branch (mime_type threaded
        # through correctly), not a lucky UTF-8 decode of the fake bytes.
        assert calls == [["read_image"]]

    def test_ocr_failure_returns_422_with_tool_detail(self, client):
        with patch.object(MCPToolDispatcher, "dispatch", _failing_dispatch("ERROR: no readable text detected")):
            resp = client.post("/chat/files", files={"file": ("blank.png", b"\x89PNG fake bytes", "image/png")})

        assert resp.status_code == 422
        assert "no readable text detected" in resp.json()["detail"]
        assert session_files.get_files() == []

    def test_context_carries_correct_mime_type_per_extension(self, client):
        seen_context = {}

        def fake_dispatch(self, tools_to_call, instruction, context=None):
            seen_context.update(context or {})
            return [ToolResult(tool_name="ocr_extract", parameters="", result="text", success=True)]

        with patch.object(MCPToolDispatcher, "dispatch", fake_dispatch):
            client.post("/chat/files", files={"file": ("photo.jpg", b"fake jpg", "image/jpeg")})

        assert seen_context["ocr_mime_type"] == "image/jpeg"
        assert seen_context["ocr_file_path"]  # non-empty temp filename

    def test_temp_file_is_written_and_cleaned_up(self, client, tmp_path: Path):
        seen_paths = []

        def fake_dispatch(self, tools_to_call, instruction, context=None):
            tmp_name = context["ocr_file_path"]
            resolved = tmp_path / tmp_name
            seen_paths.append(resolved)
            assert resolved.exists(), "temp file must exist while the OCR call is in flight"
            return [ToolResult(tool_name="ocr_extract", parameters="", result="text", success=True)]

        with patch.object(MCPToolDispatcher, "dispatch", fake_dispatch):
            resp = client.post("/chat/files", files={"file": ("screenshot.png", b"\x89PNG fake bytes", "image/png")})

        assert resp.status_code == 200
        assert seen_paths and not seen_paths[0].exists(), "temp file must be deleted after the call"

    def test_temp_file_cleaned_up_even_on_ocr_failure(self, client, tmp_path: Path):
        seen_paths = []

        def fake_dispatch(self, tools_to_call, instruction, context=None):
            resolved = tmp_path / context["ocr_file_path"]
            seen_paths.append(resolved)
            return [ToolResult(tool_name="ocr_extract", parameters="", result="ERROR: failed", success=False)]

        with patch.object(MCPToolDispatcher, "dispatch", fake_dispatch):
            client.post("/chat/files", files={"file": ("blank.png", b"\x89PNG fake bytes", "image/png")})

        assert seen_paths and not seen_paths[0].exists()


class TestImageDescribeModel:
    """Image uploads carry the image model the settings pick (§22.16);
    PDFs never do. With no settings loaded, no description is asked for."""

    def _upload(self, client, name, mime, monkeypatch, describe="gemma4:12b-mlx", settings=True):
        seen = {}

        def fake_dispatch(self, tools_to_call, instruction, context=None):
            seen["tools"] = tools_to_call
            seen.update(context or {})
            return [ToolResult(tool_name=tools_to_call[0], parameters="", result="text", success=True)]

        fake_settings = MagicMock(ollama_url="http://localhost:12345") if settings else None
        monkeypatch.setattr(main._state, "settings", fake_settings)
        with patch.object(MCPToolDispatcher, "dispatch", fake_dispatch), \
             patch.object(main, "_image_describe_model", return_value=describe) as mock_pick:
            resp = client.post("/chat/files", files={"file": (name, b"fake bytes", mime)})
        assert resp.status_code == 200
        return seen, mock_pick

    def test_image_upload_passes_model_and_url(self, client, monkeypatch):
        seen, _ = self._upload(client, "photo.jpg", "image/jpeg", monkeypatch)
        assert seen["tools"] == ["read_image"]
        assert seen["image_describe_model"] == "gemma4:12b-mlx"
        assert seen["ollama_url"] == "http://localhost:12345"

    def test_pdf_upload_never_picks_a_model(self, client, monkeypatch):
        seen, mock_pick = self._upload(client, "doc.pdf", "application/pdf", monkeypatch)
        assert seen["tools"] == ["ocr_extract"]
        assert "image_describe_model" not in seen
        mock_pick.assert_not_called()

    def test_no_settings_means_no_description(self, client, monkeypatch):
        seen, mock_pick = self._upload(client, "photo.png", "image/png", monkeypatch, settings=False)
        assert seen["tools"] == ["read_image"]
        assert "image_describe_model" not in seen
        mock_pick.assert_not_called()

    def test_image_describe_model_prefers_hybrid_then_pinned_model(self, monkeypatch):
        settings = MagicMock(
            ollama_url="http://x", ollama_hybrid_local_model="gemma4:12b-mlx",
            chat_model_ollama="other:7b",
        )
        with patch.object(main, "resolve_image_model", return_value="m") as mock_resolve:
            assert main._image_describe_model(settings) == "m"
        mock_resolve.assert_called_once_with(
            "http://x", preferred=["gemma4:12b-mlx", "other:7b"],
        )


class TestOmlxDescribesImages:
    """With oMLX active, its own chat model describes uploads and Ollama is
    never contacted, whatever is saved in Settings (§22.19)."""

    @pytest.fixture()
    def omlx(self, monkeypatch, tmp_path):
        """oMLX active; the read_image tool runs for real, with every HTTP
        request recorded and Apple Vision finding only a label."""
        import requests
        state = {"model_type": "vlm", "urls": [], "posted": None}

        def reply(body):
            return MagicMock(status_code=200, json=lambda: body, raise_for_status=lambda: None)

        def fake_get(url, **kw):
            state["urls"].append(url)
            return reply({"data": [{"id": "gemma-omlx", "model_type": state["model_type"]}]})

        def fake_post(url, **kw):
            state["urls"].append(url)
            state["posted"] = kw["json"]
            return reply({"choices": [{"message": {"content": "A hillside with smoke."}}]})

        def dispatch(self, tools_to_call, instruction, context=None):
            text = mcp_main._read_image(
                context["ocr_file_path"], context["ocr_mime_type"],
                context.get("image_describe_model", ""), context.get("ollama_url", ""),
                context.get("omlx_url", ""),
            )
            return [ToolResult(tool_name=tools_to_call[0], parameters="", result=text, success=True)]

        monkeypatch.setattr(requests, "get", fake_get)
        monkeypatch.setattr(requests, "post", fake_post)
        monkeypatch.setattr(MCPToolDispatcher, "dispatch", dispatch)
        monkeypatch.setattr(ocr, "_vision_available", lambda: True)
        monkeypatch.setattr(ocr, "analyze_image", lambda p, m: ocr.ImageAnalysis(labels=[("hill", 0.9)]))
        monkeypatch.setattr(ocr_omlx, "_prepare_image", lambda p: b"\xff\xd8\xffjpeg")
        monkeypatch.setattr(main._state, "settings", MagicMock(ollama_url="http://localhost:11434"))
        return state

    def _upload(self, app_state):
        app_state.set(runtime=OMLXRuntimeClient(chat_model="gemma-omlx", base_url="http://localhost:8000"))
        resp = TestClient(main.app).post("/chat/files", files={"file": ("a.jpg", b"x", "image/jpeg")})
        assert resp.status_code == 200
        return resp.json(), session_files.get_files()[0].content

    @pytest.mark.parametrize("saved", ["", "gemma4:12b-mlx", "gemma4:31b-cloud"])
    def test_omlx_describes_whatever_is_saved(self, client, app_state, omlx, monkeypatch, saved):
        monkeypatch.setenv(IMAGE_MODEL_ENV, saved)
        body, content = self._upload(app_state)
        assert body["described_by"] == "gemma-omlx"
        assert "A hillside with smoke." in content and "hill (90%)" in content
        assert omlx["urls"] == ["http://localhost:8000/v1/models", "http://localhost:8000/v1/chat/completions"]

    def test_off_asks_nobody(self, client, app_state, omlx, monkeypatch):
        monkeypatch.setenv(IMAGE_MODEL_ENV, "off")
        body, content = self._upload(app_state)
        assert body["described_by"] is None and "hill (90%)" in content
        assert omlx["urls"] == []

    @pytest.mark.parametrize("model_type", ["llm", None])
    def test_text_only_model_gets_apple_analysis_only(self, client, app_state, omlx, monkeypatch, model_type):
        monkeypatch.setenv(IMAGE_MODEL_ENV, "gemma4:12b-mlx")
        omlx["model_type"] = model_type
        body, content = self._upload(app_state)
        assert body["described_by"] is None and "hill (90%)" in content
        assert omlx["urls"] == ["http://localhost:8000/v1/models"]


class TestImageDescriptionInfo:
    """Image uploads report which model described them, or why none did,
    for the chat pill's tooltip (§22.16, §7.35)."""

    def _post(self, client, name, mime, result):
        with patch.object(MCPToolDispatcher, "dispatch", _ok_dispatch(result, "read_image" if mime.startswith("image/") else "ocr_extract")):
            resp = client.post("/chat/files", files={"file": (name, b"fake bytes", mime)})
        assert resp.status_code == 200
        return resp.json()

    def test_described(self, client):
        body = self._post(client, "a.jpg", "image/jpeg",
                          "Description (by gemma4:12b-mlx):\nA zebra.\n\nText in the image: none found")
        assert body["described_by"] == "gemma4:12b-mlx"
        assert body["description_error"] is None

    def test_description_failed(self, client):
        body = self._post(client, "a.png", "image/png",
                          "Description: not available (cannot reach Ollama at http://localhost:11434)\n\nText in the image:\nHi there")
        assert body["described_by"] is None
        assert body["description_error"] == "cannot reach Ollama at http://localhost:11434"

    def test_no_description_asked(self, client):
        body = self._post(client, "a.png", "image/png", "Text in the image:\nHi there")
        assert body["described_by"] is None and body["description_error"] is None

    def test_pdf_has_no_description_fields(self, client):
        body = self._post(client, "a.pdf", "application/pdf", "Description (by x):\nlooks like one")
        assert "described_by" not in body and "description_error" not in body
