"""
Localist MCP Server — Ollama vision-model OCR route
========================================================
Cross-platform image text-extraction, implementing OCRProvider
(ocr_provider.py) via a local Ollama vision-capable chat model — the
fallback ocr_extract (mcp_server/main.py) reaches for on any platform
where Apple's Vision framework (ocr.py) isn't available.

Images only. PDFs are not handled here — extending PDF support would mean
un-gating pypdfium2 (currently bundled Apple-Silicon-only alongside Vision
in the [ocr] extra) for every platform. pypdfium2 is permissively licensed
(Apache-2.0 OR BSD-3-Clause, unlike the AGPL-3.0 PyMuPDF it replaced —
see THIRD_PARTY_LICENSES.md), so cross-platform PDF support is no longer
license-blocked, just left for a future step, not a side effect of this
one. See docs/architecture/22-local-ocr-service.md §22.12.

Text extraction only, same boundary as ocr.py (see §22.10): the prompt
below instructs verbatim transcription only, never description or
captioning. This matters more here than for Vision's VNRecognizeTextRequest
— a real OCR API that returns literally nothing for a textless image — a
vision-language model will otherwise answer in prose ("I don't see any
text..."), which would silently misrepresent that prose as extracted
content. The prompt asks for an exact sentinel string on no legible text,
checked in addition to the same near-empty-length threshold ocr.py uses.

This process does not inherit backend/main.py's own load_dotenv() call
(see mcp_server/main.py's module docstring) — LOCALIST_OLLAMA_VISION_MODEL
and LOCALIST_OLLAMA_URL are read fresh on every call via os.environ, same
convention as ollama_web_search.py.

Sandboxing duplicates ocr.py's/file_ops.py's _sandbox_resolve() (same
checks, same error text) rather than importing a private helper across
modules — this codebase's established convention (see ocr.py's own
docstring). get_upload_root()/set_upload_root() are the one piece of
shared, non-duplicated infrastructure — both OCR providers must resolve
against the same upload_root.

describe_image() (§22.16) is the one deliberate exception to the
"transcription only" boundary above: read_image asks a vision model for a
short factual description of an uploaded image, labelled as such in its
output so it is never mistaken for extracted text. The model and Ollama URL
are passed in by the caller (the backend resolves them from its settings),
not read from this process's environment.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import requests

from .ocr import get_upload_root

_DEFAULT_BASE_URL: str = "http://localhost:11434"
_CHAT_PATH: str = "/api/chat"
_REQUEST_TIMEOUT: float = 60.0

_NO_TEXT_SENTINEL: str = "NO_TEXT_FOUND"

_TRANSCRIBE_PROMPT: str = (
    "Transcribe all readable text in this image exactly as it appears, "
    "verbatim. Output only the transcribed text — no description of the "
    "image, no commentary, no added formatting or markup. "
    f"If there is no legible text anywhere in the image, respond with "
    f"exactly this and nothing else: {_NO_TEXT_SENTINEL}"
)

# Below this many extracted characters, treat the result as a failed
# extraction — same threshold and rationale as ocr.py's _MIN_EXTRACTED_CHARS.
_MIN_EXTRACTED_CHARS: int = 3

# ── describe_image ───────────────────────────────────────────────────────────

_DESCRIBE_PROMPT: str = (
    "Describe this image for someone who cannot see it, in a short paragraph: "
    "what it shows, the setting, notable details, and any visible text. "
    "Be factual; do not guess at things you cannot see."
)

# A local model may have to load first (gemma4:12b-mlx: ~8 s warm-ish, much
# longer from a cold disk), so allow more than the transcription route.
_DESCRIBE_TIMEOUT: float = 120.0

# Unload the model a minute after the description — an image upload is a
# one-off, so a big vision model shouldn't sit in RAM afterwards.
_DESCRIBE_KEEP_ALIVE: str = "1m"

# Longest side sent to the model. Vision models downscale internally anyway
# (Gemma 4 works at well under this); sending a 12-megapixel photo only
# costs upload time and memory.
_MAX_IMAGE_SIDE: int = 1024


def _sandbox_resolve(rel_path: str) -> Path:
    """
    Resolve rel_path against upload_root and enforce sandboxing.

    Same checks and error text convention as ocr.py's/file_ops.py's
    _sandbox_resolve.
    """
    upload_root = get_upload_root()
    try:
        resolved = (upload_root / rel_path).resolve()
    except Exception as exc:
        raise ValueError(f"ERROR: invalid path — {exc}") from exc

    if not str(resolved).startswith(str(upload_root)):
        raise ValueError(
            "ERROR: path traversal outside upload_root is not permitted"
        )
    return resolved


class OllamaVisionOCRProvider:
    """
    Cross-platform OCRProvider implementation via a local Ollama
    vision-capable chat model. See module docstring for scope (images
    only) and the sentinel-based no-text contract.
    """

    def extract_text(
        self,
        path:          str,
        mime_type:     str,
        max_pdf_pages: int | None = None,
    ) -> str:
        if not mime_type.startswith("image/"):
            raise ValueError(
                f"ERROR: OllamaVisionOCRProvider only supports image/* "
                f"uploads (got '{mime_type}') — PDF extraction requires "
                f"macOS on Apple Silicon."
            )

        model = os.environ.get("LOCALIST_OLLAMA_VISION_MODEL", "")
        if not model:
            raise ValueError(
                "ERROR: LOCALIST_OLLAMA_VISION_MODEL is not set — required "
                "for image OCR on this platform (no Apple Vision framework "
                "available). Set it to a vision-capable Ollama model you've "
                "pulled locally, e.g. 'llava' or 'qwen2.5vl'."
            )

        resolved = _sandbox_resolve(path)
        if not resolved.exists():
            raise ValueError(f"ERROR: file not found — {resolved}")

        base_url = os.environ.get("LOCALIST_OLLAMA_URL", _DEFAULT_BASE_URL).rstrip("/")
        endpoint = base_url + _CHAT_PATH
        image_b64 = base64.b64encode(resolved.read_bytes()).decode("ascii")

        payload = {
            "model": model,
            "messages": [
                {
                    "role":    "user",
                    "content": _TRANSCRIBE_PROMPT,
                    "images":  [image_b64],
                },
            ],
            "stream": False,
        }

        try:
            response = requests.post(
                endpoint,
                headers = {"Content-Type": "application/json"},
                data    = json.dumps(payload),
                timeout = _REQUEST_TIMEOUT,
            )
        except requests.ConnectionError as exc:
            raise ValueError(
                f"ERROR: cannot reach Ollama at {endpoint} for image OCR — "
                f"is the service running? Detail: {exc}"
            ) from exc
        except requests.Timeout:
            raise ValueError(
                f"ERROR: Ollama did not respond within {_REQUEST_TIMEOUT}s "
                f"(endpoint: {endpoint}) — image OCR request timed out."
            )

        if response.status_code != 200:
            raise ValueError(
                f"ERROR: Ollama returned HTTP {response.status_code} from "
                f"{endpoint} for image OCR: {response.text[:400]}"
            )

        try:
            text = response.json()["message"]["content"].strip()
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(
                f"ERROR: unexpected response shape from Ollama at "
                f"{endpoint} for image OCR: {exc}"
            ) from exc

        if text.strip(".").strip().upper() == _NO_TEXT_SENTINEL or len(text) < _MIN_EXTRACTED_CHARS:
            raise ValueError(
                f"ERROR: no readable text detected in '{resolved.name}' — "
                f"extraction produced no usable content."
            )

        return text


def describe_image(path: str, model: str, ollama_url: str = "") -> str:
    """
    Ask an Ollama vision model for a short description of an uploaded image
    (sandboxed under upload_root). Returns the description text.

    The image is converted to JPEG (PNG stays PNG, to keep transparency and
    sharp screenshot text) with its longest side at most _MAX_IMAGE_SIDE —
    Ollama can't read HEIC, and a full-size photo is wasted upload. Thinking
    is off (a description doesn't need it and it multiplies latency) and the
    model is unloaded a minute later.

    Raises ValueError on any failure; read_image turns that into a note and
    keeps the Apple Vision results.
    """
    if not model:
        raise ValueError("ERROR: no image description model was given")
    resolved = _sandbox_resolve(path)
    if not resolved.exists():
        raise ValueError(f"ERROR: file not found — {resolved}")

    image = _prepare_image(resolved)
    base_url = (ollama_url or os.environ.get("LOCALIST_OLLAMA_URL", _DEFAULT_BASE_URL)).rstrip("/")
    endpoint = base_url + _CHAT_PATH
    payload = {
        "model": model,
        "messages": [
            {
                "role":    "user",
                "content": _DESCRIBE_PROMPT,
                "images":  [base64.b64encode(image).decode("ascii")],
            },
        ],
        "stream":     False,
        "think":      False,
        "keep_alive": _DESCRIBE_KEEP_ALIVE,
    }

    try:
        response = requests.post(
            endpoint,
            headers = {"Content-Type": "application/json"},
            data    = json.dumps(payload),
            timeout = _DESCRIBE_TIMEOUT,
        )
    except requests.ConnectionError as exc:
        raise ValueError(f"cannot reach Ollama at {base_url}") from exc
    except requests.Timeout:
        raise ValueError(f"{model} did not answer within {_DESCRIBE_TIMEOUT:.0f}s")

    if response.status_code != 200:
        try:
            detail = response.json().get("error", "")
        except ValueError:
            detail = ""
        raise ValueError(
            f"Ollama returned HTTP {response.status_code} for {model}"
            + (f": {detail[:200]}" if detail else "")
        )

    try:
        text = response.json()["message"]["content"].strip()
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"unexpected response from Ollama for {model}") from exc
    if len(text) < _MIN_EXTRACTED_CHARS:
        raise ValueError(f"{model} returned an empty description")
    return text


def _prepare_image(resolved: Path) -> bytes:
    """
    Decode any image macOS can read (incl. HEIC/WEBP) and re-encode it as
    JPEG — or PNG for a PNG source — with the longest side capped at
    _MAX_IMAGE_SIDE and EXIF orientation applied, via ImageIO (pyobjc
    Quartz, already bundled with Vision). Without Quartz (not macOS, or no
    [ocr] extra) the file is sent as-is if Ollama can read it.
    """
    data = resolved.read_bytes()
    is_png = data[:8] == b"\x89PNG\r\n\x1a\n"
    try:
        import Quartz
        from Foundation import NSData, NSMutableData
    except ImportError:
        if is_png or data[:3] == b"\xff\xd8\xff":
            return data
        raise ValueError(
            f"'{resolved.name}' needs converting to JPEG or PNG for the "
            "description model, which needs macOS"
        )

    source = Quartz.CGImageSourceCreateWithData(NSData.dataWithBytes_length_(data, len(data)), None)
    if source is None or Quartz.CGImageSourceGetCount(source) < 1:
        raise ValueError(f"'{resolved.name}' could not be decoded as an image")
    image = Quartz.CGImageSourceCreateThumbnailAtIndex(source, 0, {
        Quartz.kCGImageSourceCreateThumbnailFromImageAlways: True,
        Quartz.kCGImageSourceCreateThumbnailWithTransform:   True,
        Quartz.kCGImageSourceThumbnailMaxPixelSize:          _MAX_IMAGE_SIDE,
    })
    if image is None:
        raise ValueError(f"'{resolved.name}' could not be decoded as an image")

    out = NSMutableData.data()
    dest = Quartz.CGImageDestinationCreateWithData(
        out, "public.png" if is_png else "public.jpeg", 1, None
    )
    Quartz.CGImageDestinationAddImage(
        dest, image, None if is_png else {Quartz.kCGImageDestinationLossyCompressionQuality: 0.85}
    )
    if not Quartz.CGImageDestinationFinalize(dest):
        raise ValueError(f"'{resolved.name}' could not be re-encoded for the description model")
    return bytes(out)
