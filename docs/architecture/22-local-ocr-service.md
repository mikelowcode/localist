## 22. Local OCR Service (Apple Vision + pypdfium2)

> **2026-12-04 (v0.1.9):** chat image uploads now go to `read_image`, which
> adds what the image shows (Apple Vision labels, QR/barcodes, a face count)
> and a short description by an Ollama vision model to the text. Images with
> no text are no longer rejected. PDFs and WikiAgent ingest are unchanged. See
> §22.16; §22.10's limitation no longer applies to chat uploads.

### 22.1 Overview

Chat uploads accept images (incl. HEIC) and PDFs, extracted to plain text at
upload time by a dedicated local OCR tool — entirely independent of whichever
chat inference backend (oMLX/Ollama) is active. **This is text
extraction only** — a photo, screenshot, or scan with visible text works; a
photo with no text in it (a portrait, a movie poster with only stylized
logo art, a landscape) does not describe or caption, it correctly finds
nothing and rejects. See §22.10.

This closes §11.6's
Open Item 4 and the matching note in §3 (Slot SF), but *not* the way either
originally proposed: both assumed oMLX's native multimodal support (Gemma
4B's built-in OCR) would be routed into directly. That approach was scoped in
full at §21 and explicitly rejected in favor of this one — see §22.8 for why.

The core design decision: OCR happens once, at upload time, and the result is
plain text. By the time it reaches `session_files.py`, an OCR'd image is
indistinguishable from a `.md` upload — same cache, same token budget, same
`[SESSION FILES]` prompt slot (§3, §11.5). Nothing downstream of the upload
endpoint (`PromptBuilder`, `ConversationalAgent`, `BaseRuntimeClient`, any
runtime client) has any awareness that OCR happened at all. This is what
makes the feature "truly engine-agnostic": there is no dependency on which
chat backend is active, no per-turn re-sending of image bytes, and no new
multimodal wire format to maintain across three runtime clients.

### 22.2 `ocr_extract` MCP Tool (`mcp_server/ocr.py`)

A 14th tool on `localist-mcp` (§14), registered in `mcp_server/main.py`
alongside `file_op`/`fetch_url`/etc. `extract_text(path, mime_type,
max_pdf_pages=None) -> str`, sandboxed the same way `file_ops.py` sandboxes
`generated_files/` — a separate `chat_uploads/` subdirectory of the same
configurable root (`LOCALIST_MCP_UPLOAD_ROOT`, defaults to `backend/`),
because this holds ephemeral user-uploaded input, not agent-authored output.
Raises `ValueError` on any failure (unsupported platform, missing file,
unsupported mime type, page-cap exceeded, near-empty extraction result) —
same raise-on-failure contract as `file_ops.py`, converted to `isError=True`
by the MCP protocol layer.

**Images** (`image/*`, including `image/heic`): Apple's Vision framework via
PyObjC (`VNImageRequestHandler` + `VNRecognizeTextRequest`, accurate
recognition level, language correction on). Neural Engine-accelerated, no
model download, no extra process — not an inference engine in the Localist
sense at all. HEIC support requires no format-specific code: `Vision
.VNImageRequestHandler.alloc().initWithData_options_()` decodes via ImageIO
internally, which already handles HEIC/HEIF system-wide on macOS (the same
codec Photos/Preview use) alongside PNG/JPEG/WEBP — using that initializer on
raw bytes is the entire HEIC story.

**PDFs** (`application/pdf`): text-layer extraction first via `pypdfium2`
(`pdfium.PdfDocument()` + `page.get_textpage().get_text_range()`) — fast,
exact for digitally-created PDFs, and skips OCR entirely when the average
extracted-chars-per-page clears `_MIN_CHARS_PER_TEXT_LAYER_PAGE` (20). Below
that threshold (scanned-PDF signal), each page is rasterized
(`page.render(scale=200/72).to_pil()`) and OCR'd through the same Vision
path, joined with `--- page N ---` markers — pages
Vision finds nothing on are dropped entirely rather than emitting a bare
marker with no content under it (§22.9). `max_pdf_pages` (default from
`LOCALIST_OCR_MAX_PDF_PAGES`, 20) bounds only the rasterize+OCR fallback
path — a real text layer is read directly regardless of page count.

Platform-gated the same way `EmbeddingEngine` is gated in `main.py`
(`platform.system() == "Darwin" and platform.machine() in ("arm64",
"aarch64")`) — on an unsupported platform, `extract_text()` raises rather
than silently degrading.

### 22.3 Upload Routing (`backend/main.py`)

`POST /chat/files` (`attach_chat_file`) branches on extension before the
pre-existing UTF-8-decode attempt: `_OCR_MIME_BY_EXTENSION` (`.png`/`.jpg`/
`.jpeg`/`.webp`/`.heic`/`.pdf`) routes to `_extract_text_via_ocr()`; every
other extension keeps the original text path unchanged. An explicit dict
rather than `mimetypes.guess_type()` — `.heic` isn't reliably registered in
the stdlib mimetypes database across platforms.

`_extract_text_via_ocr()` writes the upload to a temp file under
`mcp_server.ocr.get_upload_root()` — imported directly from `mcp_server.ocr`
(not re-derived) so `main.py` and the separate `localist-mcp` process always
agree on the same directory; both are launched from `backend/` as cwd by
`start_localist.sh`, so a plain relative filename resolves identically for
both. It then constructs `MCPToolDispatcher(runtime=_require_runtime())` and
calls `await asyncio.to_thread(dispatcher.dispatch, ["ocr_extract"], "",
{...})` — `dispatch()` is a synchronous entry point that internally calls
`asyncio.run()`, so it must be thread-offloaded from an `async def` FastAPI
endpoint, the same convention every other blocking call in `main.py` already
follows. The temp file is deleted in a `finally` block regardless of outcome.
On OCR failure, raises the same `HTTPException(422, ...)` shape the
UTF-8-decode-failure branch already used, so the frontend needed no new error
handling.

**`MCPToolDispatcher` routing** (`mcp_tool_dispatcher.py`): `ocr_extract` is
never planner-routed — Planner's `tools_to_call` never names it (unlike every
other tool in this dispatcher, it exists solely for `main.py`'s direct call
above). `_run_ocr_extract()` reads `context["ocr_file_path"]`/
`context["ocr_mime_type"]` directly (no instruction-parsing — always
context-driven), modeled on `_run_file_op()`'s existing convention of
resolving real arguments from `context` when present. No new dispatcher API
was needed; `dispatch()`'s existing `(tools_to_call, instruction, context)`
signature already supported this shape.

### 22.4 `session_files.py` Integration

`ALLOWED_EXTENSIONS` widened with the same six OCR extensions. No other
change — the module has zero OCR/image awareness by design; an OCR'd upload
is just a string by the time `add_file()` sees it, subject to the same
4,000-token per-file / 20,000-token total budget as any text upload (§11.2).

### 22.5 Frontend (`ChatPanel.svelte`)

`ALLOWED_EXTENSIONS`/the file input's `accept` attribute widened via a new
`OCR_EXTENSIONS` subset constant. No runtime-backend-aware gating — unlike
the rejected §21 approach, OCR works identically regardless of which chat
backend is active, so the attach affordance is never disabled based on
runtime state. `AttachedFile` gained an `extracting?: boolean` field:
`handleFileSelect()` pushes an immediate placeholder pill for OCR-routed
uploads (OCR has real wall-clock latency, unlike a text file's near-instant
UTF-8 decode), then replaces it with the real `{filename, token_estimate}`
result, or removes it cleanly on failure. The pill template branches on
`f.extracting` to show a pulsing dot (reusing the existing global
`.dot`/`.dot-pulse` classes, already used for the assistant "planning…"
status) and "Extracting text…" instead of the normal icon/tokens/remove
layout. Since §22.16 the pill says "Reading image…" for images and keeps
"Extracting text…" for PDFs.

### 22.6 Configuration

New in `backend/.env.example`, alongside the existing MCP-server block:

- `LOCALIST_MCP_UPLOAD_ROOT` — sandbox root for `ocr_extract`'s temp
  uploads, same convention as `LOCALIST_MCP_PROJECT_ROOT`. Blank defaults to
  `backend/`, with uploads further sandboxed under `chat_uploads/`.
- `LOCALIST_OCR_MAX_PDF_PAGES` — page cap for the rasterize+OCR fallback
  path only. Default 20.

Added with §22.16: `LOCALIST_IMAGE_DESCRIPTION_MODEL` — which Ollama vision
model describes chat-upload images (blank = automatic, a local model; `off`;
or a model name). Set from Settings → General → Image Understanding.

New in `backend/pyproject.toml`'s `[ocr]` extra: `pyobjc-framework-Vision`,
`pyobjc-framework-Quartz`, `pypdfium2` (originally `PyMuPDF` — replaced
2026-09-12, see §22.13).

### 22.7 Test Coverage

- `tests/tools/test_mcp_server.py` — `TestOcrExtractImages`/`TestOcrExtractPdf`/
  `TestOcrGetMaxPdfPages` (direct unit tests of `ocr.extract_text()`) plus
  two `ocr_extract` cases in the existing in-process MCP-wiring class.
  `_ocr_image_bytes` (the actual PyObjC/Vision call) is mocked throughout —
  Vision can't run in CI the way `EmbeddingEngine.embed` is already mocked in
  this suite; PDF fixtures are minimal hand-assembled PDF byte strings (no
  PDF-authoring library needed) rather than mocking `pypdfium2`'s API
  surface — see §22.13 for why this changed from real-PyMuPDF-built
  fixtures.
- `tests/tools/test_dispatch_core.py` — `TestOcrExtractRouting`: success,
  tool-level error, two distinct MCP-unreachable code paths
  (`_call_mcp_tool` raising vs. `_open_session` raising), missing-context
  rejection.
- `tests/prompt/test_session_files.py` — `TestOcrExtensionsAllowed`: widened
  allowlist accepted, normal budget rules still apply.
- New `tests/files/test_chat_files_ocr.py` — full `POST /chat/files` coverage,
  including backfilling the plain text-upload path (had no direct test
  anywhere before this feature) and temp-file lifecycle (written before the
  OCR call, deleted after, including on failure).

Full suite: 1406 → 1443 passed, 0 failed. Live-verified against the real
running stack (real Apple Vision OCR, real PyMuPDF at the time — see §22.13
for its later replacement — real MCP round trip, no mocks) via direct
`curl` upload during development — see §22.9's note on environment
constraints during that pass.

### 22.8 Rejected Alternative: oMLX-Native Multimodal Routing (§21)

§21 scoped wiring chat images through `OMLXRuntimeClient.infer_with_file()`
— the one existing multimodal call in the codebase, currently used only by
`WikiAgent`'s document-ingest path (§14, `wiki_agent.py:1272`). That approach
was fully scoped (oMLX-only, `PromptBuilder`-integrated, separate image
byte-cache) but never built. Reasons this local-OCR design was chosen
instead, in order of weight:

1. **Backend independence.** `infer_with_file()` only exists on
   `OMLXRuntimeClient`. Wiring chat images through it would mean the attach
   affordance had to be disabled whenever Ollama was the active
   runtime (§16) — a real UX regression compared to every other chat
   capability, none of which care which backend is active.
2. **No new multimodal contract.** Routing images through the model would
   have required widening `PromptBuilder.build()`'s return shape and
   `BaseRuntimeClient`'s string-only `infer()`/`infer_stream()` signatures —
   real surface area across three runtime clients for a feature whose actual
   requirement (OCR text extraction) doesn't need model-level multimodal
   reasoning at all.
3. **No per-turn resend cost.** §21 flagged, as an unresolved open item,
   that re-sending base64 image bytes on every subsequent turn (matching how
   text session files behave) would be a real payload/latency cost working
   against `PromptBuilder`'s KV-cache-reuse design principle (§3). Once OCR
   output is plain text, this problem doesn't exist — it's cached and
   re-injected exactly like any text file, cheaply.

§21 is kept in place (not moved to `archive/`) as a documented record of the
alternative considered and why it lost, per its own updated status line.

**Explicitly not addressed by this build** (kept out of scope on purpose):
`WikiAgent`'s existing `infer_with_file()` PDF/image ingest path still
depends on oMLX specifically and still degrades to a plain-text prompt with
no real PDF/image handling on Ollama. The new `ocr_extract` tool
could close that gap too — same tool, second caller — but that's a separate,
not-yet-scoped follow-up, not bundled into this feature.

**Update, 2026-08-03:** closed — see §24.

### 22.9 Bugs Caught During Build

Two real bugs were caught by testing, not by inspection — both are locked in
by permanent regression tests (§22.7):

1. **Falsy-zero page cap.** `extract_text(..., max_pdf_pages=0)` was
   originally resolved via `max_pdf_pages or get_max_pdf_pages()` — since
   `0` is falsy in Python, an explicit "reject everything" cap was silently
   replaced by the default. Fixed with an explicit `is not None` check.
   Caught via live verification (a real Apple Vision + PyMuPDF smoke test
   run during Phase 1 development, not a unit test written after the fact).
2. **Empty-page marker passing the near-empty check.** When every page of a
   scanned PDF produced no OCR text, `_extract_pdf()` still joined
   `"--- page 1 ---\n"` — non-trivial-looking text with zero real content —
   which cleared `extract_text()`'s final near-empty-result rejection
   undetected. Fixed by only emitting a page marker for pages that actually
   produced text; a fully-blank scan now correctly raises "no readable text
   detected." Caught while writing `test_near_empty_ocr_result_raises`
   (§22.7).

Frontend UI verification (the "Extracting text…" pill, widened file picker)
was confirmed visually by Michael directly against the running dev server —
no browser-automation tool was available in the build environment, and the
app was already running live under an active session at the time, so it was
deliberately not driven or restarted programmatically.

### 22.10 Known Limitation: Text Extraction Only, No General Image Understanding

> **Superseded for chat uploads, 2026-12-04 (§22.16).** `read_image` now
> describes and labels images, so a textless photo like the poster below is
> read instead of rejected. `ocr_extract`, and so PDFs and WikiAgent's raw
> image ingest, still extract text only. The scoping pass this section asked
> for is §22.16; it describes at upload time rather than routing images to the
> chat model, which keeps §22.8's backend independence.

This service does OCR — literal text recognition — not image captioning or
description. Live-reported by Michael (2026-08-01): uploading a photo/poster
with no visible text (a movie poster, `Runaways 2021.jpg`) fails with:

```
'Runaways 2021.jpg' could not be read — ERROR: no readable text detected in
'<temp-filename>.jpg' — extraction produced no usable content.
```

This is working as designed, not a bug. `_ocr_image_bytes()` (§22.2) uses
Vision's `VNRecognizeTextRequest` specifically — a text-recognition request
type that returns recognized text observations and nothing else. It has no
concept of "describe what's in this image"; a photo with genuinely no
legible text in it produces zero text observations, correctly triggering
`extract_text()`'s near-empty-result rejection (`_MIN_EXTRACTED_CHARS`, same
check that catches a blank scan). The tool cannot distinguish "this image
has no text" from "OCR failed" — both look identical from `VNRecognizeText
Request`'s output, so both get the same rejection message today.

**Not in scope for this service.** General image understanding (captioning,
object/scene description, "what's in this photo") is a fundamentally
different capability — it needs a real vision-language model, not a
text-recognition API. That's exactly the capability the rejected §21
alternative would have used (oMLX's Gemma 4B multimodal support), but §21
was rejected specifically for OCR-shaped uploads (§22.8) — a photo without
text isn't an OCR use case, and routing it through Gemma 4B would reopen the
backend-independence/multimodal-contract tradeoffs §22.8 rejected. If
image captioning becomes a real want, it needs its own scoping pass, not a
quiet extension of `ocr_extract`.

### 22.11 `OCRProvider` Protocol (OSS release, step 6)

`extract_text(path, mime_type, max_pdf_pages=None) -> str` (§22.2) was
already the single interface every caller used — `mcp_server/main.py`'s
`ocr_extract` tool, `wiki_agent.py`'s raw ingest, `main.py`'s chat-upload
route — but it wasn't formally typed as a swappable interface. New
`mcp_server/ocr_provider.py` defines `OCRProvider` as a
`@runtime_checkable typing.Protocol`, mirroring `base_runtime_client.py`'s
`BaseRuntimeClient` (same rationale: structural typing, no forced
inheritance, trivial to mock/isinstance-check). `ocr.py` gained one small
additive class, `VisionOCRProvider`, that implements the Protocol by
delegating to the existing module-level `extract_text()` — no change to
`_ocr_image_bytes`, `_extract_pdf`, sandboxing, or any call site; every
caller still uses the free function directly today.

This exists to give a future second implementation (e.g. an Ollama
vision-model route for non-Apple-Silicon platforms, scoped separately and
not yet built) a real interface to implement against. **§22.10's boundary
is unaffected and applies to any `OCRProvider` implementation, not just
this one** — the Protocol's docstring says so explicitly: text extraction
only, never general image understanding, regardless of which model or
platform is doing the extracting.

### 22.12 Ollama Vision-Model OCR Route (OSS release, step 7)

The second `OCRProvider` implementation §22.11 was written for:
`mcp_server/ocr_ollama.py`'s `OllamaVisionOCRProvider`, giving
non-Apple-Silicon platforms real image OCR for the first time — previously
every image/PDF upload there was "cleanly rejected with an explanatory
error" (README), since Apple's Vision framework has no equivalent
elsewhere.

**Images only.** PDFs are unaffected and still require Apple Silicon,
unconditionally — a deliberate scope decision, not an oversight. At the time
this step was built, real PDF parity would have meant un-gating PyMuPDF
(then bundled Apple-Silicon-only alongside Vision in the `[ocr]` extra) for
every platform — PyMuPDF was AGPL-3.0, so broadening where that dependency
ran, ahead of its replacement, was a real license-footprint decision left
for its own scoping pass rather than a side effect of adding image support.
`ocr.py`'s PDF path and `pyproject.toml`'s `[ocr]` extra were both untouched
by this step. **That license constraint no longer applies** — PyMuPDF was
replaced by the permissively-licensed `pypdfium2` (§22.13), so cross-platform
PDF support is no longer license-blocked, just still unbuilt (a real,
separate scoping pass — un-gating an Apple-Silicon-only pyproject.toml extra
across platforms is more than a license question).

**Provider selection** happens in `mcp_server/main.py`'s `ocr_extract` tool
wrapper, not inside `ocr.py` (which stays exactly as `ocr.py` was before
this step — its own platform gate is reused verbatim for the PDF case):

```python
if _ocr._is_apple_silicon():
    return _ocr.extract_text(path, mime_type, max_pdf_pages)
if mime_type.startswith("image/"):
    return _ocr_ollama.OllamaVisionOCRProvider().extract_text(path, mime_type, max_pdf_pages)
return _ocr.extract_text(path, mime_type, max_pdf_pages)  # PDFs: unchanged rejection
```

Automatic, not user-facing — matches every other platform/opt-in gate in
this codebase (`EmbeddingEngine`, `chart.py`'s lazy matplotlib import).

**Request shape**: the sandboxed image's bytes are base64-encoded and sent
as a single non-streaming `POST {base_url}/api/chat` call (Ollama's native
API, same endpoint/transport conventions as `ollama_runtime_client.py`) —
one user message with `images: [b64]` and a prompt instructing verbatim
text transcription only, no commentary or description.

**Why a sentinel value, not just a length check.** Vision's
`VNRecognizeTextRequest` is a real text-recognition API — a textless image
produces literally zero output, which `extract_text()`'s existing
near-empty-length check (`_MIN_EXTRACTED_CHARS`) catches cleanly. A
general-purpose vision-language model has no equivalent "found nothing"
signal — asked to describe a textless image, it answers in prose ("I don't
see any text in this image"), which is not short and would sail past a
length-only check, silently returning commentary as if it were extracted
content. The prompt instead asks for an exact sentinel string
(`NO_TEXT_FOUND`) on no legible text; the response is checked against that
sentinel (case-insensitive) in addition to the same length threshold, both
raising the identical `"ERROR: no readable text detected in '<name>' —
..."` message `ocr.py` already uses — behavior is consistent across
providers even though the underlying failure signal is different.

**Config**: `LOCALIST_OLLAMA_VISION_MODEL` (no default — a vision-capable
model the user has pulled locally, e.g. `llava`/`qwen2.5vl`; missing on a
non-Apple-Silicon platform raises a clear config error, no network call
attempted) and `LOCALIST_OLLAMA_URL` (default `http://localhost:11434` —
same variable name/meaning as `main.py`'s `Settings.ollama_url`, read
independently here since `localist-mcp` is a separate process that doesn't
share the main backend's `Settings` instance). Both documented in
`backend/.env.example` and `mcp_server/main.py`'s module docstring.

Errors (missing config, unreachable Ollama, timeout, non-200, unexpected
response shape) all raise `ValueError` — `OCRProvider`'s contract, not
`BaseRuntimeClient`'s `RuntimeError` — converted to `isError=True` by the
MCP protocol layer, same as every other failure mode in this service.

### 22.13 PyMuPDF → pypdfium2 (OSS release, MIT-license blocker resolved)

PyMuPDF (AGPL-3.0-or-later / Artifex commercial) was the one copyleft
dependency standing between this repo and a clean MIT release — flagged in
`THIRD_PARTY_LICENSES.md` since the 2026-08-30 license audit, used for both
roles in `_extract_pdf`: text-layer extraction and per-page rasterization
for the scanned-PDF OCR fallback. Replaced 2026-09-12 with `pypdfium2`
(Apache-2.0 OR BSD-3-Clause, wraps Google's PDFium) — a single dependency
covers both roles PyMuPDF played, so no split across a separate
text-extraction library (`pypdf`/`pdfminer.six`, the original candidate) and
a separate rasterizer was needed, and no Poppler/GPL system-binary exposure
either, since PDFium ships as prebuilt binaries under pypdfium2's own
permissive license.

API mapping, same shape as before (see §22.2):
- `fitz.open(path)` → `pdfium.PdfDocument(path)`
- `page.get_text()` → `page.get_textpage().get_text_range()`
- `page.get_pixmap(dpi=200).tobytes("png")` → `page.render(scale=200/72)
  .to_pil()` (saved to PNG bytes via `io.BytesIO`)

Verified as a true drop-in, not just a substitution that happens to import:
the full backend test suite (1599 tests) was run and passed with `pymupdf`
completely uninstalled from the venv. `tests/tools/test_mcp_server.py`'s PDF test
fixtures (`_write_text_layer_pdf`/`_write_blank_pdf`), previously built with
real PyMuPDF calls (`fitz.open()` + `new_page()` + `insert_text()`), were
rewritten as minimal hand-assembled PDF byte strings — pypdfium2 is a
reader/renderer, not a document-authoring API, so building fixtures no
longer has a convenient real-library path the way PyMuPDF's fixture-writing
side offered.

No other behavior changed: `_MIN_CHARS_PER_TEXT_LAYER_PAGE`,
`_MIN_EXTRACTED_CHARS`, the page-cap semantics, and the empty-page-marker
fix (§22.9) are all untouched — this was a library swap under an unchanged
function contract, not a redesign. `THIRD_PARTY_LICENSES.md` updated to
reflect zero remaining copyleft dependencies in the backend.

### 22.14 OCR bundled into the packaged app; Vision-missing fallback (2026-10-17)

**Problem.** Every image upload in the packaged desktop app failed with
`pyobjc-framework-Vision is not installed — see backend/requirements.txt.`
The release workflow froze both sidecars from an extras-free venv
(`pip install -e ".[dev,packaging]"`). The packaging README gave license
footprint as the reason, which was true while `[ocr]` carried PyMuPDF (AGPL).
That reason disappeared in §22.13, but the build was never updated. On Apple
Silicon, `ocr_extract` always chose Vision, so the §22.12 Ollama route never
ran there either. The error text also pointed at a `requirements.txt` that no
longer exists (`pyproject.toml` is the source of truth).

**Second, pre-existing bug found while verifying the fix.** The scanned-PDF
fallback (`bitmap.to_pil()`, §22.13) needs Pillow, which `[ocr]` never
declared. It only worked in dev because `[chart]`'s matplotlib pulls Pillow in.
A bare `[ocr]` install failed every image-only PDF with `No module named 'PIL'`.

**Fix.**
- `pyproject.toml` `[ocr]` adds `pillow>=10.0` (MIT-CMU, already in
  `THIRD_PARTY_LICENSES.md`), with the same Apple-Silicon markers as the
  rest of the extra.
- **Packaging.**
  - The packaging venv and the release workflow now install
    `.[dev,packaging,ocr]`.
  - `localist-mcp.spec` adds `hiddenimports=['PIL.Image']`, because
    pypdfium2's lazy PIL import isn't seen by static analysis.
  - `localist-backend.spec` excludes the Vision/pyobjc, pypdfium2 and PIL
    modules. That process only imports `ocr.py`'s `get_upload_root` and
    `OCR_MIME_BY_EXTENSION`; OCR itself always runs in localist-mcp.
  - A new workflow step, "Check OCR bundling", fails the build if
    localist-mcp is missing any OCR module or localist-backend contains one.
  - Size: localist-mcp went from 58M to 82M; localist-backend is unchanged at
    54M.
  - **Superseded 2026-12-04 (§22.15):** both services now ship as one program,
    `localist-sidecar.spec`. The backend-build exclusion and the "backend
    contains an OCR module" check are gone; a smoke test now checks that the
    backend *process* never loads the OCR libraries.
- **Fallback.** New `ocr._vision_available()` (an `importlib.util.find_spec`
  check that doesn't import anything) and `_use_ollama_for_image_ocr()` in
  `mcp_server/main.py`. On Apple Silicon, image OCR falls back to the §22.12
  Ollama route only when Vision is missing *and* `LOCALIST_OLLAMA_VISION_MODEL`
  is set. Without a configured model, the fallback would only replace an
  actionable error with a vaguer one. Off Apple Silicon, behavior is unchanged.
- **Error text.** The Vision and pypdfium2 import errors now name
  `pip install -e ".[ocr]"`, and the Vision error also names the Ollama option.
- `packaging/run_mcp_server.py` honors `LOCALIST_MCP_PORT` (default 8003), so
  a frozen build can be smoke-tested next to an installed, running Localist.

**Verification.** A frozen localist-mcp built locally, run on port 8013 with a
sandboxed upload root, passed `ocr_extract` over MCP SSE for:
- a PNG (Vision)
- a text-layer PDF (pypdfium2 text path)
- an image-only PDF (pypdfium2 rasterize + Pillow + Vision)

The image-only PDF failed before the Pillow fix and passed after it. New tests:
`TestOcrExtractVisionMissingFallback` in `tests/tools/test_mcp_server.py`. Full
suite: 1628 passed.

### 22.15 One sidecar for both services; a smaller desktop app (2026-12-04)

**Problem.** The packaged app took 189 MB on disk, and almost none of it was
Localist's own code: about 0.67 MB (compressed) across both sidecars. The rest
was the bundled Python runtime and libraries, with three kinds of waste:

- **Two copies of everything shared.** localist-backend and localist-mcp were
  separate PyInstaller builds, each with its own Python, pydantic_core, mcp,
  fastapi, OpenSSL and so on: about 59 MB counted twice.
- **Symlinks turned into copies.** Tauri's `bundle.resources` copy follows
  symlinks. A link to a file became a full second copy, so the 6.4 MB Python
  binary was stored three times in each sidecar and Pillow's `.dylibs` twice
  in localist-mcp. A link to a folder was dropped, so `Python.framework` lost
  `Versions/Current` and `Resources`.
- **Libraries nothing runs.** PyInstaller's static analysis reached
  `cryptography` (11.5 MB per sidecar), `pygments`, `setuptools` and pytest
  through optional or build-only imports. `cryptography` came in only through
  requests'/urllib3's optional pyOpenSSL path (try/except) and PyJWT, which
  only mcp's OAuth client extension uses. `rich` is only mcp's optional log
  handler, with a built-in fallback.

**Fix**, in three steps (commits 2686e2b, 2fb927e, 1db22f9, all in v0.1.9):

1. **Restore symlinks.** `scripts/relink_sidecar_symlinks.sh <app>` recreates
   every symlink from `backend/packaging/dist/` inside the built `.app`. It
   replaces a copy only when it's byte-identical to the link's target, and
   stops on anything else. The release workflow runs it after `tauri build`
   and before the ad-hoc re-sign, so the signature covers the final bundle.
   `scripts/report_app_size.sh` prints the size breakdown and the bytes still
   stored more than once.
2. **Leave out unused libraries.** The spec's `UNUSED_EXCLUDES` lists
   `cryptography`, `jwt`, `rich`, `pygments`, `setuptools`, `pkg_resources`,
   `_distutils_hack`, `pytest` and `_pytest`. That also drops what only those
   packages pulled in: Pillow's font module (`_imagingft`, freetype, harfbuzz),
   which OCR never uses, and stdlib modules (`site`, `pydoc`, `curses`) that no
   bundled module imports. Python's own `ssl` (`libcrypto.3.dylib`) is separate
   and stays. A new workflow step, "Check excluded modules", fails the build if
   any of them come back, checking both the bundle folder and the PYZ archive.
3. **One sidecar program.** `localist-sidecar.spec` replaces
   `localist-backend.spec` and `localist-mcp.spec` with one build of
   `packaging/run_sidecar.py`, which runs either service:
   `localist-sidecar backend` (8001) or `localist-sidecar mcp` (8003).
   - `run_backend.py` and `run_mcp_server.py` do their work inside `main()`,
     so each process imports only its own service.
   - The Tauri shell bundles the one folder and starts it twice, with the
     service as the argument (`spawn_sidecar` in `src-tauri/src/lib.rs`). Log
     labels and files (`backend.log`, `mcp.log`, §7.30) are unchanged.
   - Activity Monitor now shows both processes as `localist-sidecar`.

**What this changes from §22.14.** The OCR libraries are now in the bundle
both processes share. §22.14's rule that the *backend build* excludes them no
longer applies, because there is no separate backend build. What matters is
that the *backend process* never loads them, and it doesn't: every import of
Vision, pypdfium2 and Pillow in `backend/src/localist/` is deferred.
`scripts/smoke_test_sidecar.sh` now enforces this. It starts both services in
a throwaway folder, waits for `/health` on both, and fails if `lsof` shows any
OCR library loaded in the backend process. CI runs it on `dist/` and again
inside the relinked `.app`. "Check OCR bundling" now checks that the single
bundle contains the OCR modules.

**Testing pitfall found along the way.** The backend's settings also read
`.env` from the current directory (`SettingsConfigDict(env_file=".env")` in
`main.py`). A frozen sidecar started from `backend/` therefore picks up the dev
`backend/.env`, whose `LOCALIST_MEMORY_DB`/`LOCALIST_WIKI_DIR`/
`LOCALIST_RAW_DIR` point at the real data, even with `LOCALIST_BACKEND_ROOT`
set. One test chat reached the real database this way. The packaged app
starts from `/`, so it isn't affected. The smoke-test script and
`backend/packaging/README.md` now run frozen builds from an empty folder.

**Result.** Measured with `report_app_size.sh` on fresh builds:

| Step | App size |
|---|---|
| Before | 189 MB |
| Symlinks restored | 154 MB |
| Unused libraries left out | 114 MB |
| One sidecar | 77 MB, no duplicate files |

These were local builds. The release build on CI measures **81.9 MB** (sidecar
70.5 MB), the same before and after §22.16: CI installs the newest library
versions on every run (pyobjc 13.1, where this Mac's packaging venv had 12.2),
and they come to about 6 MB more. The README's v0.1.9 bullet says "about
82 MB".

**Verification.** Done on the frozen sidecar, isolated in a scratch folder:

- `ocr_extract` on a PNG and on an image-only PDF (the Pillow path).
- `fetch_url`, `read_file`/`write_file`, `hacker_news_search` and
  `wikipedia_search`.
- Chat round trips, including one routed through `hacker_news_search` to the
  mcp service.
- The backend process loaded 0 OCR libraries. The mcp process loaded 11 after
  an OCR call, which shows the check can see them.
- Launching the built app started both services with the right arguments,
  and quitting stopped both and freed the ports.
- `codesign --verify --deep --strict` passes after the re-sign.
- Full suite: 2443 passed.

**Next (not started).** Rewriting localist-mcp in Rust would remove Pillow,
lxml, pypdfium2 and pyobjc from the Python bundle. Apple Vision and PDFKit
would be called directly, and both ship with macOS. The estimate is about
40–50 MB, so whether it's worth the effort is an open decision.

### 22.16 Image understanding for chat uploads: `read_image` (2026-12-04)

**Problem.** §22.10: an image upload was OCR only. A photo with no text was
rejected, and one with text gave the chat model the words but nothing about
what the picture showed. User-requested for v0.1.9, with both parts: more of
Apple Vision's on-device analysis, and a description by a vision model.

**Design.** Same shape as the rest of §22: the image is read once, at upload
time, into plain text that goes into `[SESSION FILES]` like any upload. So it
works with every chat backend (oMLX, Ollama, OpenRouter), and nothing
downstream changes. The cost is that the chat model sees only the summary:
it can't answer about a detail the description left out. Sending the image
with every message was considered and not chosen: much more work, and only
for backends whose models accept images (§22.8's reasons still apply).

**New localist-mcp tool `read_image(path, mime_type, describe_model="",
ollama_url="")`** (`mcp_server/main.py`; images only, PDFs are refused with a
pointer to `ocr_extract`):

1. **Apple Vision analysis** (`ocr.analyze_image`): one
   `VNImageRequestHandler`, four requests, each run on its own
   `performRequests` call so one failing doesn't lose the others (it raises
   only if all four fail):
   - text (`VNRecognizeTextRequest`, as `ocr_extract`);
   - labels (`VNClassifyImageRequest`; confidence ≥ 0.5, top 8 — the
     taxonomy is hierarchical, so a zebra gives "animal, mammal, ungulates,
     zebra");
   - QR/barcode payloads (`VNDetectBarcodesRequest`, de-duplicated);
   - a face count (`VNDetectFaceRectanglesRequest`).

   The first classification on a Mac took 57 s (one-time model setup by
   macOS); after that each analysis takes well under a second.
2. **Description** (`ocr_ollama.describe_image`), when `describe_model` is
   given: the image is re-encoded with ImageIO (pyobjc Quartz, already in the
   bundle with Vision) to JPEG, or PNG for a PNG, longest side ≤ 1,024 px, EXIF
   orientation applied — Ollama can't read HEIC. Sent to `/api/chat` with a
   fixed "describe this for someone who can't see it, factually" prompt,
   `think: false`, `keep_alive: "1m"`, 120 s timeout. The backend passes the
   model and Ollama URL because localist-mcp doesn't read `.env`.
3. **Output** (`ocr.format_image_analysis`): "Description (by model):",
   then labels, QR codes and barcodes, faces, and "Text in the image:" (or
   "none found"). If the description fails, a one-line "Description: not
   available (reason)" takes its place and Apple's results still come back. If
   Apple Vision fails, the description alone is enough. It's an error only
   when both come back empty.
4. **Off Apple Silicon, or without the Vision bindings:** the description
   plus, when `LOCALIST_OLLAMA_VISION_MODEL` is set, §22.12's Ollama
   transcription for the text.

`read_image` is an `async` tool that does its work in a worker thread
(`asyncio.to_thread`). FastMCP runs plain `def` tools on its event loop, so a
local model's minute-long description would otherwise stall every other
localist-mcp tool call. Measured: a `read_file` sent mid-description
answered in 0.5 s.

**Which model** (`backend/src/localist/image_model.py`),
`LOCALIST_IMAGE_DESCRIPTION_MODEL`, read fresh per upload:

- **unset (automatic, the default):** a local model, so photos stay on the
  Mac — the hybrid local model, then the pinned Ollama chat model, then the
  first other local model Ollama serves. Never a cloud model. None found
  (or Ollama not running) → Apple Vision only.
- **`off`:** Apple Vision only.
- **a model name:** that model; a `-cloud` model sends the image to Ollama
  Cloud.

A model qualifies only if `/api/show` reports both `vision` and
`completion`: an image-embedding model (`embeddinggemma-2` on the dev Mac)
reports `vision` but can't write. A new key rather than reusing
`LOCALIST_OLLAMA_VISION_MODEL`, which names §22.12's transcription fallback
and is read by localist-mcp, where `off` would be taken as a model name.

**Backend.** `POST /chat/files` sends images to `read_image` (PDFs still to
`ocr_extract`) with `image_describe_model` and `ollama_url` in the dispatch
context (`MCPToolDispatcher._run_ocr_extract` serves both tools). With no
settings loaded, no description is asked for. `GET/PUT /settings/image-model`
returns the saved choice, what automatic picks now, the vision models split
local/cloud, an Ollama error if any, and whether Apple Vision is available.
PUT accepts `""`, `off`, or a served vision model (400 otherwise, 502 if
Ollama can't be reached to check).

**UI.** Settings → General → Image Understanding (§7.35): one picker
(Automatic — shows the model it picked; Off; On this Mac; Ollama Cloud), a
warning when a cloud model is in use, and a note when no local model can read
images. The chat pill says "Reading image…" for images (§22.5), with a seconds counter;
sending is blocked until the read finishes, then the pill shows "Ready" (§7.35).

**Measured** on the dev Mac (M-series, Ollama local + cloud):

| Image | Model | Time | Result |
|---|---|---|---|
| Zebra photo (HEIC) | `gemma4:12b-mlx` (automatic) | 7.8 s | Accurate paragraph + 4 labels at 98% |
| Generated QR code | `gemma4:31b-cloud` | 0.7 s | Description + decoded URL |
| One line of text | off | 0.1 s | The text |

A chat turn on `gemma4:31b-cloud` answered which way the zebra faced from the
summary alone.

**Packaged build.** Nothing new to bundle: ImageIO comes from pyobjc Quartz,
already present for Vision. Verified on a frozen `localist-sidecar` from an
empty folder: smoke test passes (backend process loads 0 OCR libraries);
HEIC, PNG and JPEG uploads described and analyzed with automatic (local) and
cloud models; a chat turn summarized all four images, including the decoded
QR link. The first local build failed every Vision import with "dynamic
module does not define module export function (PyInit__coregraphics)": a
stale file in PyInstaller's binary cache from a newer pyobjc, whose
`_CoreGraphics.so` is the same path as `_coregraphics.so` on macOS's
case-insensitive disk. `pyinstaller --clean` fixed it, and the build docs now
use it. CI isn't affected (empty cache). The ImportError text is now included
in the "Vision unavailable" message, which said "not installed" and hid this.

**Not changed.** `ocr_extract` (PDFs, WikiAgent raw image ingest); the
session-file token budget (a described image is about 100–200 tokens).
Commits 119ff61 (Apple analysis), b6f87af (description), 0f7983a (upload
wiring + Settings).

**Kept with the message (2026-12-07).** In v0.1.9 an uploaded image or PDF is also
kept under its own id and shown in the message it was sent with (§11.10, §7.36). The ImageIO
code in `_prepare_image()` moved to `mcp_server/image_codec.reencode_image()`, shared with the HEIC
JPEG copy made at upload; `read_image`'s behaviour is unchanged.

### 22.17 Built-in docs in the sidecar (2026-12-09)

`localist-sidecar.spec` `datas` also copies `docs/wiki-seed` and `docs/user-setup-guide` into
`<bundle>/builtin_docs/` (about 40 KB), which `paths.get_builtin_docs_root()` reads when frozen. See
§26.2. Build with `backend/.venv-packaging` as usual: a build from the dev `.venv` measured 271 MB
(it pulls in pandas, pyarrow and scipy).

### 22.18 The default persona ships in `templates/` (2026-12-23)

`backend/templates/persona.md` rides along in the existing `('../templates', 'templates')` entry of
`localist-sidecar.spec`; nothing new is bundled. On startup it is copied into a wiki that has no
persona, once (§3.7g).

### 22.19 With oMLX active, oMLX describes images (2026-12-24)

**Problem.** §22.16's description always came from Ollama. With oMLX as the chat backend that loaded a
second 12B model: Ollama held about 7.5 GB for a minute after each upload on a 24 GB Mac, and oMLX's
memory guard refused the chat prompts sent in that minute (HTTP 400, "prefill memory guard").

**Rule.** One engine in memory at a time. `main._image_describer_context()` picks the describer per
upload from the live `_state.runtime`:

- **oMLX:** its active chat model, if `/v1/models` gives it `model_type: "vlm"`
  (`OMLXRuntimeClient.vision_chat_model()`); otherwise Apple Vision only. Ollama is never called, local
  or cloud, whatever `LOCALIST_IMAGE_DESCRIPTION_MODEL` names; only `off` still counts.
- **Ollama, OpenRouter:** unchanged (§22.16).

`read_image` takes `omlx_url`. When set, `mcp_server/ocr_omlx.describe_image()` sends the image as an
`image_url` block to `/v1/chat/completions`, with `ocr_ollama`'s prompt and image preparation, and the
§22.12 Ollama transcription fallback is skipped too. `infer_with_file()` isn't used: its `file` block
goes through MarkItDown, which returns text. Failures become §22.16's one-line note; a memory refusal
reads "not enough free memory for <model> to read the image".

**Measured** (`gemma-4-12B-it-MLX-4bit`, three photos, an Ollama model saved in Settings): 7–11 s per
upload including Apple Vision, no model loaded in Ollama at any point, no memory refusals.

**Settings.** The Image Understanding card shows oMLX's chat model or Off while oMLX is active (§7.35).
