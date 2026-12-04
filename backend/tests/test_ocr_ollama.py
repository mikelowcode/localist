"""
OllamaVisionOCRProvider (mcp_server/ocr_ollama.py) — the cross-platform
image-OCR fallback route, step 7 of the OSS release build order.

requests.post is patched directly (patch.object(ocr_ollama.requests,
"post", ...)), same convention as test_ollama_runtime_client.py's
TestTimeoutOverride — no real network call, no real Ollama server needed.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from localist.mcp_server import ocr_ollama
from localist.mcp_server.ocr_provider import OCRProvider


def _fake_response(status_code: int = 200, content: str = "", text: str = "") -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    response.text = text or content
    response.json.return_value = {"message": {"content": content}, "done": True}
    return response


@pytest.fixture()
def upload_root(tmp_path: Path, monkeypatch):
    from localist.mcp_server import ocr
    monkeypatch.setattr(ocr, "_upload_root", tmp_path)
    return tmp_path


@pytest.fixture(autouse=True)
def vision_model_env(monkeypatch):
    monkeypatch.setenv("LOCALIST_OLLAMA_VISION_MODEL", "llava")
    monkeypatch.delenv("LOCALIST_OLLAMA_URL", raising=False)


class TestOcrOllamaProtocolConformance:
    def test_satisfies_ocr_provider(self):
        assert isinstance(ocr_ollama.OllamaVisionOCRProvider(), OCRProvider)


class TestOcrOllamaSuccess:
    def test_returns_transcribed_text_and_sends_expected_payload(self, upload_root):
        (upload_root / "photo.png").write_bytes(b"fake-png-bytes")
        response = _fake_response(content="Hello, world!")

        with patch.object(ocr_ollama.requests, "post", return_value=response) as mock_post:
            result = ocr_ollama.OllamaVisionOCRProvider().extract_text("photo.png", "image/png")

        assert result == "Hello, world!"
        assert mock_post.call_args.args[0] == "http://localhost:11434/api/chat"
        sent = json.loads(mock_post.call_args.kwargs["data"])
        assert sent["model"] == "llava"
        assert sent["stream"] is False
        assert sent["messages"][0]["role"] == "user"
        assert isinstance(sent["messages"][0]["images"], list)
        assert len(sent["messages"][0]["images"]) == 1

    def test_respects_custom_ollama_url(self, upload_root, monkeypatch):
        monkeypatch.setenv("LOCALIST_OLLAMA_URL", "http://localhost:12345")
        (upload_root / "photo.png").write_bytes(b"fake-png-bytes")
        response = _fake_response(content="text")

        with patch.object(ocr_ollama.requests, "post", return_value=response) as mock_post:
            ocr_ollama.OllamaVisionOCRProvider().extract_text("photo.png", "image/png")

        assert mock_post.call_args.args[0] == "http://localhost:12345/api/chat"


class TestOcrOllamaNoTextFound:
    def test_sentinel_response_raises(self, upload_root):
        (upload_root / "photo.png").write_bytes(b"fake-png-bytes")
        response = _fake_response(content="NO_TEXT_FOUND")

        with patch.object(ocr_ollama.requests, "post", return_value=response):
            with pytest.raises(ValueError, match="no readable text detected"):
                ocr_ollama.OllamaVisionOCRProvider().extract_text("photo.png", "image/png")

    def test_sentinel_response_case_insensitive(self, upload_root):
        (upload_root / "photo.png").write_bytes(b"fake-png-bytes")
        response = _fake_response(content="no_text_found.")

        with patch.object(ocr_ollama.requests, "post", return_value=response):
            with pytest.raises(ValueError, match="no readable text detected"):
                ocr_ollama.OllamaVisionOCRProvider().extract_text("photo.png", "image/png")

    def test_near_empty_response_raises(self, upload_root):
        (upload_root / "photo.png").write_bytes(b"fake-png-bytes")
        response = _fake_response(content="  ")

        with patch.object(ocr_ollama.requests, "post", return_value=response):
            with pytest.raises(ValueError, match="no readable text detected"):
                ocr_ollama.OllamaVisionOCRProvider().extract_text("photo.png", "image/png")


class TestOcrOllamaConfigAndInput:
    def test_missing_vision_model_env_raises_before_network_call(self, upload_root, monkeypatch):
        monkeypatch.delenv("LOCALIST_OLLAMA_VISION_MODEL", raising=False)
        (upload_root / "photo.png").write_bytes(b"fake-png-bytes")

        with patch.object(ocr_ollama.requests, "post") as mock_post:
            with pytest.raises(ValueError, match="LOCALIST_OLLAMA_VISION_MODEL"):
                ocr_ollama.OllamaVisionOCRProvider().extract_text("photo.png", "image/png")

        mock_post.assert_not_called()

    def test_pdf_mime_type_raises_before_network_call(self, upload_root):
        (upload_root / "doc.pdf").write_bytes(b"%PDF-fake")

        with patch.object(ocr_ollama.requests, "post") as mock_post:
            with pytest.raises(ValueError, match="requires macOS on Apple Silicon"):
                ocr_ollama.OllamaVisionOCRProvider().extract_text("doc.pdf", "application/pdf")

        mock_post.assert_not_called()

    def test_missing_file_raises(self, upload_root):
        with pytest.raises(ValueError, match="file not found"):
            ocr_ollama.OllamaVisionOCRProvider().extract_text("ghost.png", "image/png")

    def test_path_traversal_blocked(self, upload_root):
        with pytest.raises(ValueError, match="path traversal"):
            ocr_ollama.OllamaVisionOCRProvider().extract_text("../../etc/passwd", "image/png")


class TestOcrOllamaTransportErrors:
    def test_connection_error_raises_value_error(self, upload_root):
        (upload_root / "photo.png").write_bytes(b"fake-png-bytes")

        with patch.object(
            ocr_ollama.requests, "post",
            side_effect=ocr_ollama.requests.ConnectionError("refused"),
        ):
            with pytest.raises(ValueError, match="cannot reach Ollama"):
                ocr_ollama.OllamaVisionOCRProvider().extract_text("photo.png", "image/png")

    def test_timeout_raises_value_error(self, upload_root):
        (upload_root / "photo.png").write_bytes(b"fake-png-bytes")

        with patch.object(
            ocr_ollama.requests, "post",
            side_effect=ocr_ollama.requests.Timeout(),
        ):
            with pytest.raises(ValueError, match="did not respond within"):
                ocr_ollama.OllamaVisionOCRProvider().extract_text("photo.png", "image/png")

    def test_non_200_raises_value_error_with_body(self, upload_root):
        (upload_root / "photo.png").write_bytes(b"fake-png-bytes")
        response = _fake_response(status_code=500, text="model not found")

        with patch.object(ocr_ollama.requests, "post", return_value=response):
            with pytest.raises(ValueError, match="model not found"):
                ocr_ollama.OllamaVisionOCRProvider().extract_text("photo.png", "image/png")


# ---------------------------------------------------------------------------
# describe_image (§22.16) — read_image's model description
# ---------------------------------------------------------------------------

def _png_bytes(size=(40, 20)) -> bytes:
    import io
    from PIL import Image
    Image.init()
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, format="PNG")
    return buf.getvalue()


class TestDescribeImage:
    def test_sends_prompt_model_and_short_keep_alive(self, upload_root):
        (upload_root / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\nnot-really")
        with patch.object(ocr_ollama, "_prepare_image", return_value=b"prepared"), \
             patch.object(ocr_ollama.requests, "post",
                          return_value=_fake_response(content="A white square.")) as mock_post:
            out = ocr_ollama.describe_image("photo.png", "gemma4:12b-mlx", "http://localhost:12345/")
        assert out == "A white square."
        assert mock_post.call_args.args[0] == "http://localhost:12345/api/chat"
        assert mock_post.call_args.kwargs["timeout"] == ocr_ollama._DESCRIBE_TIMEOUT
        sent = json.loads(mock_post.call_args.kwargs["data"])
        assert sent["model"] == "gemma4:12b-mlx"
        assert sent["think"] is False
        assert sent["keep_alive"] == "1m"
        assert sent["messages"][0]["content"] == ocr_ollama._DESCRIBE_PROMPT
        assert sent["messages"][0]["images"] == ["cHJlcGFyZWQ="]  # base64 of b"prepared"

    def test_url_defaults_to_env_then_localhost(self, upload_root, monkeypatch):
        (upload_root / "photo.png").write_bytes(b"x")
        with patch.object(ocr_ollama, "_prepare_image", return_value=b"p"), \
             patch.object(ocr_ollama.requests, "post",
                          return_value=_fake_response(content="desc")) as mock_post:
            ocr_ollama.describe_image("photo.png", "m")
            assert mock_post.call_args.args[0] == "http://localhost:11434/api/chat"
            monkeypatch.setenv("LOCALIST_OLLAMA_URL", "http://localhost:23456")
            ocr_ollama.describe_image("photo.png", "m")
            assert mock_post.call_args.args[0] == "http://localhost:23456/api/chat"

    def test_http_error_includes_ollama_message(self, upload_root):
        (upload_root / "photo.png").write_bytes(b"x")
        response = _fake_response(status_code=404)
        response.json.return_value = {"error": "model 'm' not found"}
        with patch.object(ocr_ollama, "_prepare_image", return_value=b"p"), \
             patch.object(ocr_ollama.requests, "post", return_value=response):
            with pytest.raises(ValueError, match="HTTP 404 for m: model 'm' not found"):
                ocr_ollama.describe_image("photo.png", "m")

    def test_connection_error_and_timeout(self, upload_root):
        import requests
        (upload_root / "photo.png").write_bytes(b"x")
        with patch.object(ocr_ollama, "_prepare_image", return_value=b"p"):
            with patch.object(ocr_ollama.requests, "post", side_effect=requests.ConnectionError("down")):
                with pytest.raises(ValueError, match="cannot reach Ollama"):
                    ocr_ollama.describe_image("photo.png", "m")
            with patch.object(ocr_ollama.requests, "post", side_effect=requests.Timeout()):
                with pytest.raises(ValueError, match="did not answer within 120s"):
                    ocr_ollama.describe_image("photo.png", "m")

    def test_empty_description_raises(self, upload_root):
        (upload_root / "photo.png").write_bytes(b"x")
        with patch.object(ocr_ollama, "_prepare_image", return_value=b"p"), \
             patch.object(ocr_ollama.requests, "post", return_value=_fake_response(content=" ")):
            with pytest.raises(ValueError, match="empty description"):
                ocr_ollama.describe_image("photo.png", "m")

    def test_no_model_missing_file_and_traversal(self, upload_root):
        with pytest.raises(ValueError, match="no image description model"):
            ocr_ollama.describe_image("photo.png", "")
        with pytest.raises(ValueError, match="file not found"):
            ocr_ollama.describe_image("ghost.png", "m")
        with pytest.raises(ValueError, match="path traversal"):
            ocr_ollama.describe_image("../../etc/passwd", "m")


class TestPrepareImage:
    def test_without_quartz_png_and_jpeg_pass_through(self, tmp_path: Path):
        png = tmp_path / "a.png"; png.write_bytes(b"\x89PNG\r\n\x1a\nrest")
        jpg = tmp_path / "a.jpg"; jpg.write_bytes(b"\xff\xd8\xffrest")
        heic = tmp_path / "a.heic"; heic.write_bytes(b"\x00\x00\x00\x18ftypheic")
        with patch.dict("sys.modules", {"Quartz": None}):
            assert ocr_ollama._prepare_image(png) == png.read_bytes()
            assert ocr_ollama._prepare_image(jpg) == jpg.read_bytes()
            with pytest.raises(ValueError, match="needs converting"):
                ocr_ollama._prepare_image(heic)

    @pytest.mark.skipif(
        __import__("importlib").util.find_spec("Quartz") is None, reason="needs pyobjc Quartz (macOS)"
    )
    def test_with_quartz_png_stays_png_and_large_images_shrink(self, tmp_path: Path):
        from PIL import Image
        import io
        small = tmp_path / "small.png"; small.write_bytes(_png_bytes((40, 20)))
        out = ocr_ollama._prepare_image(small)
        assert out[:8] == b"\x89PNG\r\n\x1a\n"
        assert Image.open(io.BytesIO(out)).size == (40, 20)  # never enlarged

        big = tmp_path / "big.jpg"
        buf = io.BytesIO(); Image.new("RGB", (3000, 1500), "white").save(buf, format="JPEG")
        big.write_bytes(buf.getvalue())
        out = ocr_ollama._prepare_image(big)
        assert out[:3] == b"\xff\xd8\xff"
        assert Image.open(io.BytesIO(out)).size == (1024, 512)

    @pytest.mark.skipif(
        __import__("importlib").util.find_spec("Quartz") is None, reason="needs pyobjc Quartz (macOS)"
    )
    def test_with_quartz_undecodable_raises(self, tmp_path: Path):
        bad = tmp_path / "bad.jpg"; bad.write_bytes(b"not an image")
        with pytest.raises(ValueError, match="could not be decoded"):
            ocr_ollama._prepare_image(bad)
