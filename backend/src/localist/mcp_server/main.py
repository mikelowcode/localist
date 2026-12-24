"""
Localist MCP Server
====================
Standalone MCP (Model Context Protocol) service on port 8003.

Exposes file_op capabilities as three MCP tools — read_file, write_file,
append_file — plus fetch_url (Phase 2: ports the retired standalone Fetcher
microservice's /extract path in-process), web_search (Phase 3: ports the
LangSearch integration in-process, no runtime.infer() hallucination
fallback), news_search (NewsAPI.org /v2/everything — first-tier provider
for news-shaped queries; MCPToolDispatcher falls back to web_search on a
miss, see news-query-routing plan §4), news_digest (the pooled daily news
brief: Brave News, NewsAPI and Hacker News; see mcp_server/news_digest.py),
generate_chart (renders a
bar/line/pie chart from structured data server-side via matplotlib), and
github_search/github_read/github_release (public-repo GitHub REST reads —
search, file/README/directory content, and release notes, read-only, no
archive/CLI capability; see mcp_server/github.py), and hacker_news_search
(on-demand Hacker News story search via Algolia's HN Search API — the
chat-callable counterpart to backend/hacker_news.py's Live Feed panel
data source; see mcp_server/hacker_news.py), wikipedia_search/
wikipedia_read (Wikipedia's free public Action API — search with the best
match's intro, and a full article read with its cited reference URLs; no
key; see mcp_server/wikipedia.py), ollama_web_search
(Ollama Cloud's web search API — a second provider underneath the
Planner-facing web_search tool; the dispatcher decides fallback/primary
orchestration between it and Brave/LangSearch, see
mcp_server/ollama_web_search.py), and ollama_web_fetch (Ollama Cloud's web
fetch API — a fallback-only tier underneath the Planner-facing url_fetch
tool when the in-process fetch_url extraction fails; no primary mode, no
Planner visibility, see ollama-web-search-mcp-tool-scoping.md §5 and
mcp_server/ollama_web_fetch.py), and ocr_extract (local text extraction from
uploaded images — including HEIC — and PDFs via Apple's Vision framework
and pypdfium2, entirely independent of whichever chat inference backend is
active; never planner-routed, called directly by backend/main.py's
POST /chat/files at upload time — see mcp_server/ocr.py and
docs/architecture/22-local-ocr-service.md), and read_image (whole-image
analysis for chat uploads: Apple Vision labels, QR/barcodes, a face count
and the image's text; also never planner-routed — §22.16) — over SSE transport, using
the official `mcp` Python SDK's FastMCP. See backend/mcp_tool_dispatcher.py
for the dispatch seam.

Endpoints
---------
  GET  /health   — {"status": "ok"}
  GET  /sse       — MCP SSE stream (mounted from FastMCP)
  POST /messages/ — MCP message endpoint (mounted from FastMCP)

Configuration
-------------
  LOCALIST_MCP_PROJECT_ROOT   Sandbox root for file_op tools. Defaults to
                               backend/ (parent of this package) — see
                               mcp_server/file_ops.py.
  LOCALIST_LOG_LEVEL           Root log level (default INFO).
  SEARCH_PROVIDER               Which web_search provider is active:
                               "langsearch" (default) or "brave". See
                               mcp_server/web_search.py.
  LANGSEARCH_API_KEY           Required for web_search when
                               SEARCH_PROVIDER=langsearch — see
                               mcp_server/web_search.py. Loaded from
                               backend/.env below, same as backend/main.py —
                               this is a separate process, so it does not
                               inherit backend/main.py's own load_dotenv().
  BRAVE_API_KEY                Required for web_search when
                               SEARCH_PROVIDER=brave — see
                               mcp_server/web_search.py.
  NEWSAPI_API_KEY               Required for news_search — see
                               mcp_server/news_search.py. Free Developer
                               tier only (100 req/day, dev/test use only);
                               a paid tier is required if this code is
                               ever deployed off a single local machine.
  GITHUB_TOKEN                 Optional for github_search / github_read /
                               github_release — see mcp_server/github.py.
                               All three are public-repo GitHub REST reads;
                               the token is used opportunistically if
                               present. Rate limits differ by endpoint:
                               github_read/github_release (core REST
                               bucket) get 60 req/hr unauthenticated vs
                               5000 req/hr authenticated; github_search
                               (Search API's separate, stricter bucket)
                               gets 10 req/min unauthenticated vs 30
                               req/min authenticated.
                               Also read by backend/github_watch.py in the
                               main backend process, where it is required
                               (not optional) — GET /user/subscriptions
                               needs an authenticated identity. A classic
                               PAT with no scopes selected is sufficient
                               for all of this (public data only) — a
                               fine-grained PAT cannot call
                               GET /user/subscriptions at all (no
                               corresponding account permission exists).
  (no key needed for hacker_news_search — Algolia's HN Search API is
   public and unauthenticated; see mcp_server/hacker_news.py.)
  WIKIPEDIA_LANG                Wikipedia language edition for
                               wikipedia_search / wikipedia_read (default
                               "en"). No key needed — the free public
                               Action API, identified by a User-Agent
                               naming the public repo; see
                               mcp_server/wikipedia.py.
  LOCALIST_MCP_UPLOAD_ROOT      Sandbox root for ocr_extract's temp uploaded
                               images/PDFs. Leave blank to default to
                               backend/ (parent of this package), same
                               convention as LOCALIST_MCP_PROJECT_ROOT — see
                               mcp_server/ocr.py.
  LOCALIST_OCR_MAX_PDF_PAGES     Page cap for ocr_extract's rasterize+OCR
                               fallback path (scanned PDFs only — a real
                               text layer is read directly regardless of
                               page count). Default 20 if unset/invalid.
  (no key needed for ocr_extract's Apple Silicon path — Vision framework is
   local and requires no account/network.)
  LOCALIST_OLLAMA_VISION_MODEL   Vision-capable Ollama chat model
                               (e.g. "llava", "qwen2.5vl") for ocr_extract's
                               image OCR path on non-Apple-Silicon platforms
                               (mcp_server/ocr_ollama.py). No default — image
                               OCR fails with a clear config error if unset
                               on such a platform. PDFs are unaffected and
                               still require Apple Silicon regardless of
                               this setting.
  LOCALIST_OLLAMA_URL           Local Ollama daemon base URL for the above.
                               Default http://localhost:11434 — same
                               variable name/meaning as backend/main.py's
                               own Settings.ollama_url, read independently
                               here since this is a separate process.
  OLLAMA_API_KEY                Required for ollama_web_search and
                               ollama_web_fetch — see
                               mcp_server/ollama_web_search.py and
                               mcp_server/ollama_web_fetch.py. Loaded the
                               same way as the other provider keys above
                               (backend/.env via load_dotenv() below). This
                               is a distinct credential from Ollama Cloud
                               chat/embed (ollama_runtime_client.py), which
                               authenticates via the local Ollama daemon's
                               own signed-in session and never sends an
                               API key over HTTP. Provisioned from an
                               ollama.com account (2026-07-31) and
                               confirmed working live against
                               /api/web_search; /api/web_fetch uses the
                               same key but has not itself been
                               live-verified yet.

Start
-----
    uvicorn mcp_server.main:app --host 127.0.0.1 --port 8003

Or from backend/ with venv activated:
    python -m uvicorn mcp_server.main:app --host 127.0.0.1 --port 8003 --reload
"""

from __future__ import annotations

from pathlib import Path

from ..paths import get_backend_root, resolve_data_dirs

from dotenv import dotenv_values, load_dotenv
load_dotenv(get_backend_root() / ".env")

import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from mcp.server.fastmcp import FastMCP

from . import (
    chart as _chart,
    file_ops,
    folder_list as _folder_list,
    github as _github,
    hacker_news as _hacker_news,
    news_digest as _news_digest,
    news_search as _news_search,
    ocr as _ocr,
    ocr_ollama as _ocr_ollama,
    ocr_omlx as _ocr_omlx,
    ollama_web_fetch as _ollama_web_fetch,
    ollama_web_search as _ollama_web_search,
    url_fetch as _url_fetch,
    web_search as _web_search,
    wikipedia as _wikipedia,
)

# ── Logging ──────────────────────────────────────────────────────────────────

logging.basicConfig(
    level  = os.environ.get("LOCALIST_LOG_LEVEL", "INFO").upper(),
    format = "%(asctime)s  %(levelname)-8s  %(name)-20s  %(message)s",
    datefmt = "%H:%M:%S",
)
# No-op basicConfig when the packaged launcher already installed its file
# handler (§7.30) — apply the configured level in that case.
from ..log_file import apply_configured_level  # noqa: E402
apply_configured_level(os.environ.get("LOCALIST_LOG_LEVEL", "INFO").upper())
logger = logging.getLogger("localist-mcp")


# Keys settable from the Settings tab — must match the values of
# _API_KEY_ENV_NAMES in backend main.py (test_main_api_keys_endpoints.py
# checks this).
_RELOADABLE_KEY_NAMES: tuple[str, ...] = (
    "LANGSEARCH_API_KEY",
    "BRAVE_API_KEY",
    "NEWSAPI_API_KEY",
    "GITHUB_TOKEN",
)


# ── MCP tools ────────────────────────────────────────────────────────────────

mcp = FastMCP(name="localist-mcp")


@mcp.tool()
def read_file(path: str) -> str:
    """Read a UTF-8 text file. path is resolved relative to project_root and sandboxed."""
    return file_ops.read_file(path)


@mcp.tool()
def write_file(path: str, content: str) -> str:
    """Write content to a UTF-8 text file. path is resolved relative to project_root and sandboxed."""
    return file_ops.write_file(path, content)


@mcp.tool()
def append_file(path: str, content: str, turn_id: str | None = None) -> str:
    """Append content to a UTF-8 text file. path is resolved relative to project_root and sandboxed."""
    return file_ops.append_file(path, content, turn_id)


@mcp.tool()
def list_files(kinds: list[str] | None = None) -> dict:
    """List the files in the user's own folders: kinds is any of "wiki", "raw", "generated" (omitted = all three). Returns each folder's file names, page titles and last-changed dates, never contents. Folders are fixed by the app's settings; no path can be given."""
    return _folder_list.list_files(kinds)


@mcp.tool()
async def fetch_url(url: str, timeout: float = 10.0) -> dict:
    """Fetch a URL and extract clean article text (title, author, date, cleaned_text, word_count)."""
    return await _url_fetch.fetch_url(url, timeout)


@mcp.tool()
async def web_search(query: str) -> dict:
    """Run one web search query via the configured search provider (SEARCH_PROVIDER=langsearch|brave)."""
    return await _web_search.web_search(query)


@mcp.tool()
async def news_search(
    query: str,
    url: str | None = None,
    domains: str | None = None,
    top_headlines: bool = False,
    country: str | None = None,
    category: str | None = None,
) -> dict:
    """Run one news search via NewsAPI.org. Default: /v2/everything, newest first. Pass url to pin the result to one already-known article; domains (e.g. "techcrunch.com") to limit it to one outlet; top_headlines=True (with country, default "us", and optional category) for the current top stories."""
    return await _news_search.news_search(query, url, domains, top_headlines, country, category)


@mcp.tool()
async def news_digest(
    country: str = "us",
    local_query: str = "",
    topics: list[str] | None = None,
    refresh: bool = False,
) -> dict:
    """Build the daily news brief: about 15 stories pooled from Brave News, NewsAPI and Hacker News in fixed sections (home country, World, the local area, up to 3 topics, Hacker News). Cached for 30 minutes; refresh=True skips the cache."""
    return await _news_digest.news_digest(country, local_query, topics, refresh)


@mcp.tool()
async def ollama_web_search(query: str) -> dict:
    """Run one web search query via Ollama Cloud's web search API (https://ollama.com/api/web_search)."""
    return await _ollama_web_search.ollama_web_search(query)


@mcp.tool()
async def ollama_web_fetch(url: str) -> dict:
    """Fetch a URL via Ollama Cloud's web fetch API (https://ollama.com/api/web_fetch), normalized to fetch_url's own response shape."""
    return await _ollama_web_fetch.ollama_web_fetch(url)


@mcp.tool()
def generate_chart(chart_type: str, labels: list[str], datasets: list[dict], title: str = "") -> dict:
    """Render a bar/line/pie chart from structured data and save it as a PNG. Returns summary, png_path, and chart_config."""
    return _chart.generate_chart(chart_type, labels, datasets, title)


@mcp.tool()
async def github_search(query: str, kind: str = "repositories") -> dict:
    """Search public GitHub repositories or code (kind='repositories'|'code') via the GitHub Search API."""
    return await _github.github_search(query, kind)


@mcp.tool()
async def github_read(owner: str, repo: str, path: str | None = None) -> dict:
    """Read a public repo's README (path omitted), a file's contents, or a directory listing (path set)."""
    return await _github.github_read(owner, repo, path)


@mcp.tool()
async def github_release(owner: str, repo: str, tag: str | None = None) -> dict:
    """Fetch one release's notes — the latest release (tag omitted) or a specific tagged release."""
    return await _github.github_release(owner, repo, tag)


@mcp.tool()
async def hacker_news_search(query: str, url: str | None = None, story_id: str | None = None) -> dict:
    """Search Hacker News stories via Algolia's HN Search API. Pass story_id to read one known story directly (falls back to the search if that fails), or url to pin the search result to one already-known story."""
    return await _hacker_news.hacker_news_search(query, url, story_id)


@mcp.tool()
async def wikipedia_search(query: str) -> dict:
    """Search Wikipedia (free public API, WIKIPEDIA_LANG, default en). Returns the top matches plus the best match's intro, flagged when it is a disambiguation page."""
    return await _wikipedia.wikipedia_search(query)


@mcp.tool()
async def wikipedia_read(title: str) -> dict:
    """Read one Wikipedia article by title (redirects followed): intro, section headings, capped plain-text body, and up to 10 cited reference URLs."""
    return await _wikipedia.wikipedia_read(title)


@mcp.tool()
def ocr_extract(path: str, mime_type: str, max_pdf_pages: int | None = None) -> str:
    """Extract text from an uploaded image (incl. HEIC) or PDF, entirely locally. Apple Silicon: Vision framework + pypdfium2. Other platforms: images only, via a configured Ollama vision model (LOCALIST_OLLAMA_VISION_MODEL) — PDFs still require Apple Silicon. path is resolved relative to upload_root and sandboxed."""
    if mime_type.startswith("image/") and _use_ollama_for_image_ocr():
        return _ocr_ollama.OllamaVisionOCRProvider().extract_text(path, mime_type, max_pdf_pages)
    return _ocr.extract_text(path, mime_type, max_pdf_pages)  # incl. PDFs off Apple Silicon: unchanged rejection


@mcp.tool()
async def read_image(
    path: str, mime_type: str, describe_model: str = "", ollama_url: str = "", omlx_url: str = "",
) -> str:
    """Read an uploaded image (incl. HEIC) and return a plain-text summary for a chat model: a short description by a vision model (when describe_model is given: served by oMLX when omlx_url is set, and then Ollama is never called, else by Ollama), what it shows (Apple Vision labels), QR/barcode contents, a face count, and its text. If the description fails, the Apple Vision results are still returned with a note. Images with no text are fine; an image where nothing at all is found is an error. path is resolved relative to upload_root and sandboxed."""
    # Async + worker thread: a local model can take a minute or two to
    # describe an image, and FastMCP runs plain (sync) tools on its event
    # loop, which would stall every other tool call meanwhile.
    return await asyncio.to_thread(_read_image, path, mime_type, describe_model, ollama_url, omlx_url)


def _read_image(path: str, mime_type: str, describe_model: str, ollama_url: str, omlx_url: str) -> str:
    if not mime_type.startswith("image/"):
        raise ValueError(f"ERROR: unsupported mime_type '{mime_type}' for read_image — use ocr_extract for PDFs")
    resolved = _ocr._sandbox_resolve(path)
    if not resolved.exists():
        raise ValueError(f"ERROR: file not found — {resolved}")

    analysis: _ocr.ImageAnalysis | None = None
    analysis_error = ""
    try:
        analysis = _analyze_for_read_image(path, mime_type, bool(describe_model), allow_ollama=not omlx_url)
    except ValueError as exc:
        if not describe_model:
            raise
        analysis_error = str(exc).removeprefix("ERROR: ")

    description = ""
    description_error = ""
    if describe_model:
        try:
            if omlx_url:
                description = _ocr_omlx.describe_image(path, describe_model, omlx_url)
            else:
                description = _ocr_ollama.describe_image(path, describe_model, ollama_url)
        except ValueError as exc:
            description_error = str(exc).removeprefix("ERROR: ")
            logger.warning("read_image: description by %s failed: %s", describe_model, description_error)

    if not description and (analysis is None or analysis.is_empty()):
        reasons = [r for r in (
            f"the description failed ({description_error})" if description_error else "",
            f"Apple Vision analysis failed ({analysis_error})" if analysis_error else "",
        ) if r]
        raise ValueError(
            f"ERROR: nothing recognisable found in '{resolved.name}' — "
            + ("; ".join(reasons) if reasons else "no text, labels, codes or faces.")
        )

    return _ocr.format_image_analysis(
        analysis,
        description       = description,
        description_model = describe_model,
        description_error = description_error,
        analysis_error    = analysis_error,
    )


def _analyze_for_read_image(
    path: str, mime_type: str, describing: bool, *, allow_ollama: bool = True,
) -> _ocr.ImageAnalysis:
    """
    The on-device half of read_image. Apple Silicon with Vision: the full
    analysis. Otherwise text only, via the Ollama transcription route when
    LOCALIST_OLLAMA_VISION_MODEL is set — a textless image is then just an
    empty result, not an error. With neither, an empty result if a model
    description is coming anyway, else the same actionable error
    ocr_extract gives. allow_ollama=False (oMLX is the active backend) skips
    the Ollama route, so its model is never loaded next to oMLX's.
    """
    if not allow_ollama:
        if _ocr._vision_available() or not describing:
            return _ocr.analyze_image(path, mime_type)
        return _ocr.ImageAnalysis()
    if not _use_ollama_for_image_ocr() and (_ocr._vision_available() or not describing):
        return _ocr.analyze_image(path, mime_type)
    if os.environ.get("LOCALIST_OLLAMA_VISION_MODEL") or not describing:
        try:
            text = _ocr_ollama.OllamaVisionOCRProvider().extract_text(path, mime_type, None)
        except ValueError as exc:
            if "no readable text detected" not in str(exc):
                raise
            text = ""
        return _ocr.ImageAnalysis(text=text)
    return _ocr.ImageAnalysis()


def _use_ollama_for_image_ocr() -> bool:
    """
    Image OCR provider selection (§22.12, §22.14). Off Apple Silicon: always
    Ollama — there is no Vision framework. On Apple Silicon: Vision, unless
    its pyobjc bindings aren't installed AND an Ollama vision model is
    configured — without one, falling back would only swap ocr.py's
    actionable "install [ocr]" error for Ollama's less specific
    "LOCALIST_OLLAMA_VISION_MODEL is not set".
    """
    if not _ocr._is_apple_silicon():
        return True
    return not _ocr._vision_available() and bool(os.environ.get("LOCALIST_OLLAMA_VISION_MODEL"))


# ── App ──────────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(
        "Localist MCP Server starting on port 8003 — project_root=%s upload_root=%s",
        file_ops.get_project_root(), _ocr.get_upload_root(),
    )
    # list_files resolves these itself; logged (relative to the data folder,
    # no home paths) so a mismatch with the backend shows up in mcp.log.
    logger.info(
        "list_files folders — %s",
        "  ".join(
            f"{kind}={_folder_list.display_folder(folder)}"
            for kind, folder in resolve_data_dirs().items()
        ),
    )
    yield
    logger.info("Localist MCP Server shutting down.")


app = FastAPI(
    title       = "Localist MCP Server",
    description = "MCP tool server for Localist — file_op tools (read_file/write_file/append_file), list_files, fetch_url, web_search, news_search, generate_chart, github_search/github_read/github_release, hacker_news_search, ollama_web_search, ollama_web_fetch, ocr_extract, and read_image.",
    version     = "1.0.0",
    lifespan    = lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins     = ["http://localhost:5173", "http://127.0.0.1:5173",
                         "http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials = True,
    allow_methods     = ["*"],
    allow_headers     = ["*"],
)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/internal/reload-keys")
async def reload_keys():
    """
    Re-read the Settings tab's API keys from .env into this process, so a key
    saved in Settings reaches the tools without a restart (each tool reads its
    key from os.environ at call time). Called by the main backend's PUT
    /settings/api-keys.

    Takes no input and returns only key names, never values, so it needs no
    auth beyond this server's localhost binding: at worst a caller makes this
    process re-read a file it already trusts. A name missing from .env is left
    alone, since it may have come from the shell environment instead (same
    precedence as the load_dotenv() call at startup, which only fills gaps).
    """
    values = dotenv_values(get_backend_root() / ".env")
    reloaded = [name for name in _RELOADABLE_KEY_NAMES if name in values]
    for name in reloaded:
        os.environ[name] = values[name] or ""
    return {"reloaded": reloaded}


# Mount the MCP SSE app at root — exposes GET /sse and POST /messages/.
# Registered after /health and /internal/reload-keys so the explicit routes take
# precedence over the mount.
app.mount("/", mcp.sse_app())


# ── Dev entrypoint ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "mcp_server.main:app",
        host      = "127.0.0.1",
        port      = 8003,
        reload    = True,
        log_level = "info",
    )
