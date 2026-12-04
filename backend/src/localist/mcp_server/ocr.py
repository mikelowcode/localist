"""
Localist MCP Server — ocr_extract tool implementation
========================================================
Extracts text from images and PDFs entirely locally, independent of
whichever chat inference backend (oMLX/Ollama) is active — see
docs/architecture/22-local-ocr-service.md.

Images (including HEIC — see _ocr_image_bytes) are OCR'd via Apple's Vision
framework (VNRecognizeTextRequest): Neural Engine-accelerated, no model
download, no extra process, not an inference engine in the Localist sense
at all. PDFs try a direct text-layer extraction first (pypdfium2) and only
fall back to per-page rasterize-then-OCR when no real text layer exists
(scanned PDFs) — API surface for both live-verified against this venv
(Vision: VNImageRequestHandler.initWithData_options_ +
VNRecognizeTextRequest.initWithCompletionHandler_; pypdfium2:
PdfDocument()/page.get_textpage().get_text_range()/page.render().to_pil()).

pypdfium2 (Apache-2.0 OR BSD-3-Clause, wraps Google's PDFium) replaced
PyMuPDF here 2026-09-12 — PyMuPDF's AGPL-3.0-or-commercial license was
flagged in THIRD_PARTY_LICENSES.md as blocking the MIT OSS release; a
single pypdfium2 dependency covers both roles PyMuPDF played (text-layer
read + rasterization), so no split across two libraries was needed.

macOS/Apple Silicon only, gated the same way EmbeddingEngine is gated in
main.py's is_apple_silicon check. Like file_ops.py, every function here
raises on failure rather than swallowing errors into a result string — the
MCP protocol layer converts a raised exception into isError=True for the
client (see file_ops.py's module docstring for the underlying mechanism).

This module implements the OCRProvider protocol (see ocr_provider.py) as
VisionOCRProvider, defined at the bottom of this file. The free functions
above remain the primary — currently the only — entry point every caller
uses directly (mcp_server/main.py's ocr_extract tool, wiki_agent.py's raw
ingest, main.py's chat-upload route); VisionOCRProvider exists so this
module can be selected polymorphically once a second OCRProvider
implementation exists, without changing any of the logic below.
"""

from __future__ import annotations

import importlib.util
import io
import os
import platform
from dataclasses import dataclass, field
from pathlib import Path

from ..paths import get_backend_root

_IMAGE_MIME_PREFIX: str = "image/"
_PDF_MIME: str = "application/pdf"

# Below this average chars/page, a PDF's embedded text layer is treated as
# absent (scanned PDF) rather than real — falls back to rasterize+OCR.
_MIN_CHARS_PER_TEXT_LAYER_PAGE: int = 20

# Below this many total extracted characters, treat the result as a failed
# extraction (blank scan, non-text photo) rather than forwarding near-
# nothing into a chat prompt.
_MIN_EXTRACTED_CHARS: int = 3

_DEFAULT_MAX_PDF_PAGES: int = 20

# read_image (analyze_image) — Apple Vision's image classifier returns
# hundreds of labels per image, most near zero; keep only confident ones.
# Its taxonomy is hierarchical, so a zebra photo yields "animal", "mammal",
# "ungulates" and "zebra" together — 8 leaves room for that plus scene labels.
_LABEL_MIN_CONFIDENCE: float = 0.5
_MAX_LABELS: int = 8

# Extensions routed through ocr_extract instead of a plain UTF-8-decode/text
# path — shared by main.py's /chat/files and /files/upload routing and by
# WikiAgent's raw_path ingest routing, so all three callers agree on exactly
# which extensions are OCR-eligible. Kept as an explicit map rather than
# mimetypes.guess_type() — .heic in particular isn't reliably registered in
# the stdlib mimetypes database across platforms. Must stay in sync with this
# module's own supported mime types (image/*, application/pdf) and
# ChatPanel.svelte's/Sidebar.svelte's OCR extension lists.
OCR_MIME_BY_EXTENSION: dict[str, str] = {
    ".png":  "image/png",
    ".jpg":  "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".pdf":  "application/pdf",
}

_upload_root: Path | None = None


def get_upload_root() -> Path:
    """
    Resolve the sandbox root for uploaded images/PDFs awaiting OCR.

    Configurable via the LOCALIST_MCP_UPLOAD_ROOT environment variable.
    Defaults to the backend/ directory (parent of this package), matching
    file_ops.get_project_root()'s convention. OCR uploads are sandboxed
    under a fixed "chat_uploads" subdirectory of that root — distinct from
    file_op's "generated_files" since this holds ephemeral user-uploaded
    input, not agent-authored output — created on first resolution if it
    doesn't yet exist.
    """
    global _upload_root
    if _upload_root is None:
        env_root = os.environ.get("LOCALIST_MCP_UPLOAD_ROOT")
        base = Path(env_root).resolve() if env_root else get_backend_root()
        _upload_root = base / "chat_uploads"
        _upload_root.mkdir(parents=True, exist_ok=True)
    return _upload_root


def set_upload_root(path: Path | str) -> None:
    """Override the sandbox root. Used at startup and by tests."""
    global _upload_root
    _upload_root = Path(path).resolve()


def get_max_pdf_pages() -> int:
    """
    Default PDF page cap for the rasterize+OCR fallback path, read fresh on
    every call (same "read fresh, never cache" convention as
    mcp_tool_dispatcher.py's WEB_SEARCH_PROVIDER checks). Overridable via
    LOCALIST_OCR_MAX_PDF_PAGES; falls back to _DEFAULT_MAX_PDF_PAGES on an
    unset or non-integer value. A real text-layer PDF is read directly
    regardless of page count — this cap only bounds the OCR fallback path.
    """
    raw = os.environ.get("LOCALIST_OCR_MAX_PDF_PAGES", "")
    try:
        return int(raw) if raw else _DEFAULT_MAX_PDF_PAGES
    except ValueError:
        return _DEFAULT_MAX_PDF_PAGES


def _sandbox_resolve(rel_path: str) -> Path:
    """
    Resolve rel_path against upload_root and enforce sandboxing.

    Same checks and error text convention as file_ops._sandbox_resolve.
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


def _is_apple_silicon() -> bool:
    return platform.system() == "Darwin" and platform.machine() in ("arm64", "aarch64")


def _vision_available() -> bool:
    """
    Whether the pyobjc Vision bindings ([ocr] extra) are importable — checked
    without importing them. Lets ocr_extract (mcp_server/main.py) fall back to
    the Ollama vision route on Apple Silicon when they're missing (e.g. a
    base-only install), instead of failing every image upload.
    """
    return importlib.util.find_spec("Vision") is not None


def extract_text(path: str, mime_type: str, max_pdf_pages: int | None = None) -> str:
    """
    Extract text from an uploaded image or PDF, sandboxed under upload_root.

    Raises ValueError on: unsupported platform, unsupported mime_type,
    missing file, PDF page count over max_pdf_pages (rasterize+OCR path
    only), or a near-empty extraction result.
    """
    if not _is_apple_silicon():
        raise ValueError(
            "ERROR: OCR requires macOS on Apple Silicon (Vision framework) — "
            f"this platform is {platform.system()}/{platform.machine()}."
        )

    resolved = _sandbox_resolve(path)
    if not resolved.exists():
        raise ValueError(f"ERROR: file not found — {resolved}")

    if mime_type.startswith(_IMAGE_MIME_PREFIX):
        text = _ocr_image_bytes(resolved.read_bytes())
    elif mime_type == _PDF_MIME:
        pages_cap = max_pdf_pages if max_pdf_pages is not None else get_max_pdf_pages()
        text = _extract_pdf(resolved, pages_cap)
    else:
        raise ValueError(f"ERROR: unsupported mime_type '{mime_type}' for OCR")

    if len(text.strip()) < _MIN_EXTRACTED_CHARS:
        raise ValueError(
            f"ERROR: no readable text detected in '{resolved.name}' — "
            f"extraction produced no usable content."
        )
    return text


def _vision_handler(data: bytes):
    """Import Vision and build a VNImageRequestHandler for raw image bytes."""
    try:
        import Vision
        from Foundation import NSData
    except ImportError as exc:
        raise ValueError(
            "ERROR: Apple Vision OCR is unavailable — pyobjc-framework-Vision "
            "is not installed. Install the backend's [ocr] extra "
            "(pip install -e \".[ocr]\"), or set LOCALIST_OLLAMA_VISION_MODEL "
            f"to OCR images with an Ollama vision model instead. ({exc})"
        ) from exc

    ns_data = NSData.dataWithBytes_length_(data, len(data))
    return Vision, Vision.VNImageRequestHandler.alloc().initWithData_options_(ns_data, None)


def _ocr_image_bytes(data: bytes) -> str:
    """
    Run Apple Vision's VNRecognizeTextRequest against raw image bytes.

    VNImageRequestHandler(imageData:) decodes via ImageIO internally, which
    already handles HEIC/HEIF (same codec Photos/Preview use) alongside
    PNG/JPEG/WEBP system-wide on macOS — no format-specific branching
    needed here, HEIC support falls out of using this initializer rather
    than assuming a specific pixel format.
    """
    Vision, handler = _vision_handler(data)

    results: list[str] = []
    errors: list[object] = []

    def _completion(request, error):
        if error is not None:
            errors.append(error)
            return
        for observation in request.results():
            candidates = observation.topCandidates_(1)
            if candidates:
                results.append(candidates[0].string())

    request = Vision.VNRecognizeTextRequest.alloc().initWithCompletionHandler_(_completion)
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setUsesLanguageCorrection_(True)

    ok, err = handler.performRequests_error_([request], None)
    if not ok or errors:
        detail = errors[0] if errors else err
        raise ValueError(f"ERROR: Vision OCR failed — {detail}")

    return "\n".join(results)


def _extract_pdf(resolved: Path, max_pdf_pages: int) -> str:
    """
    Text-layer extraction first (fast, exact for digitally-created PDFs);
    falls back to per-page rasterize+OCR only when the text layer is
    absent/sparse (scanned PDF signal — see _MIN_CHARS_PER_TEXT_LAYER_PAGE).
    """
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise ValueError(
            "ERROR: PDF OCR is unavailable — pypdfium2 is not installed. "
            "Install the backend's [ocr] extra (pip install -e \".[ocr]\")."
        ) from exc

    doc = pdfium.PdfDocument(resolved)
    try:
        page_count = len(doc)
        text_layer = "\n".join(
            page.get_textpage().get_text_range() for page in doc
        )
        if len(text_layer.strip()) >= _MIN_CHARS_PER_TEXT_LAYER_PAGE * page_count:
            return text_layer

        if page_count > max_pdf_pages:
            raise ValueError(
                f"ERROR: '{resolved.name}' has {page_count} pages, "
                f"exceeding the {max_pdf_pages}-page OCR limit "
                f"(no usable text layer to read directly instead)."
            )

        ocr_parts: list[str] = []
        for page_index, page in enumerate(doc):
            bitmap = page.render(scale=200 / 72)
            png_buf = io.BytesIO()
            bitmap.to_pil().save(png_buf, format="PNG")
            page_text = _ocr_image_bytes(png_buf.getvalue()).strip()
            # Skip pages Vision found nothing on entirely, rather than
            # emitting a bare "--- page N ---" marker with no content under
            # it — a PDF where every page comes back empty must still trip
            # extract_text()'s final near-empty check, not be padded past it
            # by marker text alone.
            if page_text:
                ocr_parts.append(f"--- page {page_index + 1} ---\n{page_text}")
        return "\n\n".join(ocr_parts)
    finally:
        doc.close()


# ── read_image: whole-image analysis (§22.16) ────────────────────────────────

@dataclass
class ImageAnalysis:
    """What Apple Vision found in one image. Every field may be empty."""

    text:   str = ""
    labels: list[tuple[str, float]] = field(default_factory=list)  # (label, confidence)
    codes:  list[tuple[str, str]] = field(default_factory=list)    # (symbology, payload)
    faces:  int = 0

    def is_empty(self) -> bool:
        return (
            len(self.text.strip()) < _MIN_EXTRACTED_CHARS
            and not self.labels and not self.codes and not self.faces
        )


def analyze_image(path: str, mime_type: str) -> ImageAnalysis:
    """
    Analyze an uploaded image, sandboxed under upload_root: its text (as
    extract_text), what it shows (classifier labels), QR/barcode contents and
    how many faces it has. Unlike extract_text, an image with no text is not
    an error — only an image where nothing at all was found is left to the
    caller to reject (ImageAnalysis.is_empty), since a model description
    (read_image, Phase B) can still cover it.

    Raises ValueError on: unsupported platform, a non-image mime_type, a
    missing file, missing Vision bindings, or every Vision request failing.
    """
    if not _is_apple_silicon():
        raise ValueError(
            "ERROR: image analysis requires macOS on Apple Silicon (Vision "
            f"framework) — this platform is {platform.system()}/{platform.machine()}."
        )
    if not mime_type.startswith(_IMAGE_MIME_PREFIX):
        raise ValueError(f"ERROR: unsupported mime_type '{mime_type}' for image analysis")

    resolved = _sandbox_resolve(path)
    if not resolved.exists():
        raise ValueError(f"ERROR: file not found — {resolved}")
    return _analyze_image_bytes(resolved.read_bytes())


def _analyze_image_bytes(data: bytes) -> ImageAnalysis:
    """
    Run four Vision requests against one image: text, classification,
    barcodes and face rectangles. Each runs on its own performRequests call
    (the handler decodes the image once and reuses it), so one failing
    request — e.g. the classifier on a Mac still doing its one-time model
    setup — doesn't lose the others' results. Raises only if all four fail.

    The first classification on a Mac can take about a minute while macOS
    prepares the model; later calls take well under a second.
    """
    Vision, handler = _vision_handler(data)

    text_req = Vision.VNRecognizeTextRequest.alloc().init()
    text_req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    text_req.setUsesLanguageCorrection_(True)
    classify_req = Vision.VNClassifyImageRequest.alloc().init()
    barcode_req = Vision.VNDetectBarcodesRequest.alloc().init()
    face_req = Vision.VNDetectFaceRectanglesRequest.alloc().init()

    errors: list[str] = []

    def _run(request) -> list:
        ok, err = handler.performRequests_error_([request], None)
        if not ok:
            errors.append(str(err))
            return []
        return list(request.results() or [])

    analysis = ImageAnalysis()

    lines = []
    for obs in _run(text_req):
        candidates = obs.topCandidates_(1)
        if candidates:
            lines.append(str(candidates[0].string()))
    analysis.text = "\n".join(lines)

    confident = [
        (str(obs.identifier()).replace("_", " "), float(obs.confidence()))
        for obs in _run(classify_req)
        if float(obs.confidence()) >= _LABEL_MIN_CONFIDENCE
    ]
    confident.sort(key=lambda lc: lc[1], reverse=True)
    analysis.labels = confident[:_MAX_LABELS]

    seen: set[tuple[str, str]] = set()
    for obs in _run(barcode_req):
        payload = obs.payloadStringValue()
        if not payload:
            continue
        code = (_symbology_name(str(obs.symbology())), str(payload))
        if code not in seen:
            seen.add(code)
            analysis.codes.append(code)

    analysis.faces = len(_run(face_req))

    if len(errors) == 4:
        raise ValueError(f"ERROR: Vision image analysis failed — {errors[0]}")
    return analysis


def _symbology_name(symbology: str) -> str:
    """'VNBarcodeSymbologyQR' -> 'QR'; 'VNBarcodeSymbologyEAN13' -> 'EAN13'."""
    return symbology.removeprefix("VNBarcodeSymbology") or symbology


def format_image_analysis(
    analysis:          ImageAnalysis | None,
    *,
    description:       str = "",
    description_model: str = "",
    description_error: str = "",
    analysis_error:    str = "",
) -> str:
    """
    Render read_image's results as the plain-text block a chat model reads
    in its session files: the model's description first (or why there is
    none), then Apple Vision's findings. Sections with nothing in them are
    left out, except the text section, which says so — "no text" is itself
    useful to the model. analysis is None when Apple Vision failed.
    """
    parts: list[str] = []
    if description:
        parts.append(f"Description (by {description_model}):\n{description}")
    elif description_error:
        parts.append(f"Description: not available ({description_error})")

    if analysis is None:
        if analysis_error:
            parts.append(f"Apple Vision analysis: not available ({analysis_error})")
        return "\n\n".join(parts)

    if analysis.labels:
        labels = ", ".join(f"{name} ({round(conf * 100)}%)" for name, conf in analysis.labels)
        parts.append(f"What the image shows (Apple Vision labels): {labels}")
    if analysis.codes:
        codes = "\n".join(f"- {sym}: {payload}" for sym, payload in analysis.codes)
        parts.append(f"QR codes and barcodes:\n{codes}")
    if analysis.faces:
        parts.append(f"Faces detected: {analysis.faces}")
    text = analysis.text.strip()
    if len(text) >= _MIN_EXTRACTED_CHARS:
        parts.append(f"Text in the image:\n{text}")
    else:
        parts.append("Text in the image: none found")
    return "\n\n".join(parts)

class VisionOCRProvider:
    """Apple Vision/pypdfium2 implementation of OCRProvider (see ocr_provider.py)."""

    def extract_text(
        self,
        path:          str,
        mime_type:     str,
        max_pdf_pages: int | None = None,
    ) -> str:
        return extract_text(path, mime_type, max_pdf_pages)
