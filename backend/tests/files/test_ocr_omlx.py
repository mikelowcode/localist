"""
ocr_omlx.describe_image (§22.19): image descriptions by oMLX's chat model.
requests.post is patched; no oMLX server is needed.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from localist.mcp_server import ocr, ocr_ollama, ocr_omlx

URL = "http://localhost:8000"


@pytest.fixture(autouse=True)
def upload_root(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(ocr, "_upload_root", tmp_path)
    (tmp_path / "photo.jpg").write_bytes(b"\xff\xd8\xffraw")
    return tmp_path


def _reply(body, status=200):
    return MagicMock(status_code=status, json=MagicMock(return_value=body))


def _describe(prepared=b"\xff\xd8\xffp", **post):
    with patch.object(ocr_omlx, "_prepare_image", return_value=prepared), \
         patch.object(ocr_omlx.requests, "post", **post) as mock_post:
        return ocr_omlx.describe_image("photo.jpg", "gemma", URL + "/"), mock_post


def _content(text):
    return _reply({"choices": [{"message": {"content": text}}]})


@pytest.mark.parametrize("prepared, prefix", [
    (b"\xff\xd8\xffp", "data:image/jpeg;base64,"),
    (b"\x89PNG\r\n\x1a\np", "data:image/png;base64,"),
])
def test_sends_an_image_block_with_the_shared_prompt(prepared, prefix):
    out, mock_post = _describe(prepared, return_value=_content(" A hillside. "))
    assert out == "A hillside."
    assert mock_post.call_args.args[0] == URL + "/v1/chat/completions"
    sent = mock_post.call_args.kwargs["json"]
    text, image = sent["messages"][0]["content"]
    assert sent["model"] == "gemma" and sent["stream"] is False
    assert text == {"type": "text", "text": ocr_ollama._DESCRIBE_PROMPT}
    assert image["type"] == "image_url" and image["image_url"]["url"].startswith(prefix)


@pytest.mark.parametrize("post, reason", [
    ({"side_effect": requests.ConnectionError("down")}, "cannot reach oMLX at http://localhost:8000$"),
    ({"side_effect": requests.Timeout()}, "did not answer within 120s"),
    ({"return_value": _content(None)}, "empty description"),
    ({"return_value": _reply({"choices": []})}, "unexpected response from oMLX"),
    ({"return_value": _reply({"error": {"message": "no\nsuch model"}}, 404)}, "HTTP 404 for gemma: no such model"),
    ({"return_value": _reply({"error": {"message": "Prefill would need…", "omlx_code": "prefill_memory_exceeded"}}, 400)},
     "^not enough free memory for gemma to read the image$"),
])
def test_failures_give_a_one_line_reason(post, reason):
    with pytest.raises(ValueError, match=reason) as exc:
        _describe(**post)
    assert "\n" not in str(exc.value)


def test_missing_file_traversal_and_no_model():
    for path, model, reason in (
        ("ghost.jpg", "m", "file not found"),
        ("../../etc/passwd", "m", "path traversal"),
        ("photo.jpg", "", "no image description model"),
    ):
        with pytest.raises(ValueError, match=reason):
            ocr_omlx.describe_image(path, model, URL)
