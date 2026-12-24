"""
Localist MCP Server — image descriptions by oMLX
=================================================
describe_image() asks the oMLX server's own chat model for the short
description read_image puts first (§22.16, §22.19). Used whenever oMLX is the
active chat backend, so describing a photo never loads a second model in
Ollama: two 12B models don't fit in a 24 GB Mac's memory, and oMLX's memory
guard then refuses chat prompts.

The image goes in an OpenAI `image_url` content block (a base64 data URI) on
/v1/chat/completions. Not a `file` block, which oMLX converts to text with
MarkItDown (OMLXRuntimeClient.infer_with_file).

The prompt and image preparation are ocr_ollama's, so descriptions are asked
for the same way with either engine.
"""

from __future__ import annotations

import base64

import requests

from .ocr_ollama import (
    _DESCRIBE_PROMPT, _DESCRIBE_TIMEOUT, _MIN_EXTRACTED_CHARS, _prepare_image, _sandbox_resolve,
)

_CHAT_PATH: str = "/v1/chat/completions"

# A description runs to about 130 tokens; this only stops a runaway reply.
_MAX_TOKENS: int = 512
_TEMPERATURE: float = 0.2

# error.code / error.omlx_code when oMLX's memory guard refuses a prompt.
_MEMORY_ERROR_PREFIX: str = "prefill_memory"


def describe_image(path: str, model: str, omlx_url: str) -> str:
    """
    A short description of an uploaded image (sandboxed under upload_root) by
    `model`, which must be an oMLX model that can see images. Raises
    ValueError on any failure; read_image turns that into a note and keeps
    the Apple Vision results.
    """
    if not model:
        raise ValueError("ERROR: no image description model was given")
    resolved = _sandbox_resolve(path)
    if not resolved.exists():
        raise ValueError(f"ERROR: file not found — {resolved}")

    image = _prepare_image(resolved)
    mime = "image/png" if image[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
    data_uri = f"data:{mime};base64,{base64.b64encode(image).decode('ascii')}"
    base_url = omlx_url.rstrip("/")

    try:
        response = requests.post(
            base_url + _CHAT_PATH,
            json = {
                "model": model,
                "messages": [{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": _DESCRIBE_PROMPT},
                        {"type": "image_url", "image_url": {"url": data_uri}},
                    ],
                }],
                "stream":      False,
                "max_tokens":  _MAX_TOKENS,
                "temperature": _TEMPERATURE,
            },
            timeout = _DESCRIBE_TIMEOUT,
        )
    except requests.ConnectionError as exc:
        raise ValueError(f"cannot reach oMLX at {base_url}") from exc
    except requests.Timeout as exc:
        raise ValueError(f"{model} did not answer within {_DESCRIBE_TIMEOUT:.0f}s") from exc

    if response.status_code != 200:
        raise ValueError(_error_reason(response, model))

    try:
        text = (response.json()["choices"][0]["message"]["content"] or "").strip()
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise ValueError(f"unexpected response from oMLX for {model}") from exc
    if len(text) < _MIN_EXTRACTED_CHARS:
        raise ValueError(f"{model} returned an empty description")
    return text


def _error_reason(response: requests.Response, model: str) -> str:
    """One line on why oMLX refused, plain words for a memory refusal."""
    try:
        error = response.json().get("error") or {}
    except (ValueError, AttributeError):
        error = {}
    if not isinstance(error, dict):
        error = {"message": str(error)}
    code = str(error.get("omlx_code") or error.get("code") or "")
    if code.startswith(_MEMORY_ERROR_PREFIX):
        return f"not enough free memory for {model} to read the image"
    # One line: _image_description_info reads the note from the first line.
    detail = " ".join(str(error.get("message") or "").split())
    return f"oMLX returned HTTP {response.status_code} for {model}" + (f": {detail[:200]}" if detail else "")
