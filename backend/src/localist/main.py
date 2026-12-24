"""
Localist — FastAPI Backend
======================
The HTTP boundary between the Svelte UI and the agent core.

Layer placement
---------------
  Svelte UI  →  FastAPI (this module)  →  ControllerAgent  →  Sub-agents / Runtime
                                       →  MemoryManager    →  SQLite (local file)

Architectural contract
----------------------
- This is the ONLY module that imports FastAPI, Pydantic, or anything HTTP-related.
- All agent logic lives in controller_agent.py, wiki_agent.py, conversational_agent.py.
- All model inference flows through the active RuntimeClient.
- This module constructs the runtime, MemoryManager, agents, and controller
  once at startup and holds them as app-level state.  No singleton is
  constructed per-request.
- Long-running synchronous calls (controller.handle_task, runtime.infer) are
  dispatched to a thread pool via asyncio.to_thread so they never block the
  event loop.

Endpoints
---------
  POST /task
      Submit a task.  Accepts a TaskRequest body, calls handle_task(),
      returns a TaskResponse.  The response always includes task_id and
      status so the caller can correlate.

  POST /task/stream
      Submit a task whose synthesis answer is streamed back token-by-token
      as Server-Sent Events (SSE).  Planning and sub-agent dispatch still
      run synchronously in the background; only the final synthesis call
      streams.  The event stream closes with a [DONE] sentinel.

  GET /health
      Calls runtime.health_check() and returns its dict.  Returns HTTP 200
      even when the runtime is unreachable so the UI can display a degraded
      state rather than a hard error page.  A separate "healthy" boolean in
      the body signals true service health to automated monitors.

  GET /agents
      Returns the list of registered agent names.  Useful for the UI to
      show which capabilities are active without parsing log files.

  GET /memory/stats
      Returns MemoryManager statistics: document counts, DB size, embedding
      coverage, cache state.  Always HTTP 200 — degraded values are shown
      when the MemoryManager is not initialised.

  POST /memory/reembed
      Manually re-embed the wiki/raw corpus with the active embedding model
      and clear MemoryManager's corpus_stale flag (docs/architecture/
      16-runtime-backend-layer.md §16.4). Idempotent; safe to call whether
      or not the corpus is currently stale.

  GET /files/raw
      List all .md/.txt and OCR-eligible (image/PDF, see mcp_server/ocr.py's
      OCR_MIME_BY_EXTENSION) files in the raw/ directory.

  GET /files/wiki
      List all .md files in the wiki/ directory.

  GET /files/content?path=<absolute_path>
      Return the plain-text content of a file.  Only paths inside raw_dir
      or wiki_dir are permitted — anything else returns HTTP 403.  Not
      meant for OCR-eligible raw files (image/PDF) — reads as UTF-8 text
      and fails with HTTP 500 on binary content; use /files/download for
      those instead.

  POST /files/upload
      Accept a multipart .md/.txt or OCR-eligible (image/PDF) file upload
      and save it to raw/ unchanged (no OCR at upload time — WikiAgent
      extracts text from OCR-eligible raw files lazily at ingest time).
      Immediately indexes .md/.txt files in MemoryManager; OCR-eligible
      files are skipped until ingested into a wiki page.

Running locally
---------------
  uvicorn main:app --reload --host 127.0.0.1 --port 8001

Environment / configuration
----------------------------
All tuneable values are in the ``Settings`` class (pydantic-settings).  They
can be overridden via environment variables or a .env file:

  LOCALIST_RUNTIME_BACKEND             Runtime backend: "omlx" | "ollama" | "openrouter" (default "omlx")
  LOCALIST_CHAT_MODEL                  Chat model ID override (wins over any per-backend pin below)
  LOCALIST_CHAT_MODEL_OMLX             Per-backend chat model pin for "omlx"
  LOCALIST_CHAT_MODEL_OLLAMA           Per-backend chat model pin for "ollama"
  LOCALIST_CHAT_MODEL_OPENROUTER       Per-backend chat model pin for "openrouter"
                                       (default nvidia/nemotron-3-ultra-550b-a55b:free)
  OPENROUTER_API_KEY                   OpenRouter API key (openrouter only; set in Settings)
  LOCALIST_OMLX_URL                    oMLX server base URL (omlx only, default http://localhost:8000)
  LOCALIST_OLLAMA_URL                  Ollama server base URL (ollama only, default http://localhost:11434)
  LOCALIST_LOG_LEVEL                   Root log level (default INFO)
  LOCALIST_WIKI_DIR                    Absolute path to the wiki directory
  LOCALIST_RAW_DIR                     Absolute path to the raw files directory
  LOCALIST_GENERATED_DIR               Absolute path to the generated files directory
  LOCALIST_SCHEMA_PATH                 Absolute path to SCHEMA.md
  LOCALIST_TEMPLATES_DIR               Absolute path to the templates directory
  LOCALIST_AUTO_APPLY                  Whether WikiAgent writes to disk immediately (bool)
  LOCALIST_STREAM_TIMEOUT              Streaming timeout in seconds (float)
  LOCALIST_REQUEST_TIMEOUT             Non-streaming timeout in seconds (float)
  LOCALIST_MEMORY_DB                   Absolute path to the SQLite memory DB file.
                                       Defaults to <project_root>/localist_memory.db
  LOCALIST_EMBEDDING_MODEL_OMLX        Per-backend embedding model IDs. Empty (default)
  LOCALIST_EMBEDDING_MODEL_OLLAMA      = not configured for that backend; with no
                                       embedding model at all, MemoryManager runs in
                                       keyword-only (BM25) retrieval mode.
  LOCALIST_EMBEDDING_MODEL             Legacy single embedding model ID, used by any
                                       backend without its own pin. Migrated into the
                                       pin of the backend that serves it at startup
                                       (_migrate_legacy_embedding_model()).
"""

from __future__ import annotations

from pathlib import Path

from .paths import (
    get_backend_root,
    get_builtin_docs_root,
    get_resource_root,
    resolve_configured_path,
    resolve_data_dirs,
)
from .folder_listing import list_folder

from dotenv import load_dotenv
load_dotenv(get_backend_root() / ".env")

import asyncio
import datetime
import json
import logging
import mimetypes
import os
import platform
import re
import sys
import tempfile
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Any, AsyncIterator, Literal

import httpx
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, StrictBool
from pydantic_settings import BaseSettings, SettingsConfigDict

# ---------------------------------------------------------------------------
# Project imports (agent core + runtime)
# ---------------------------------------------------------------------------

from .base_runtime_client import BaseRuntimeClient
from .build_graph import build_graph
from .builtin_docs import sync_builtin_docs
from .persona_seed import (
    PERSONA_FILENAME, persona_status, restore_default_persona, seed_default_persona,
)
from .context_profile import check_local_ram_headroom, profile_for
from .controller_agent import ControllerAgent, TaskStatus, _MEMORY_MD_PATH
from .conversational_agent import ConversationalAgent
from . import calendar_store
from . import github_watch
from . import hacker_news
from . import log_file
from . import chat_attachments
from .mcp_server.ocr import get_upload_root as _ocr_upload_root
from .mcp_server.ocr import OCR_MIME_BY_EXTENSION as _OCR_MIME_BY_EXTENSION
from .mcp_server.file_ops import write_file as _write_generated_file
from .mcp_server.file_ops import set_project_root as _set_generated_file_root
from .mcp_tool_dispatcher import MCPToolDispatcher, _MCP_SERVER_URL
from .memory_manager import MemoryManager, EpisodicMemoryWriter, EpisodicMemoryReader
from . import news_brief
from .prompt_builder import PromptBuilder
from .planner import (
    resolve_episodic_recall_floor,
    resolve_gate_tiers,
    resolve_profile_fact_threshold,
    resolve_rag_floor,
)
from .ollama_hybrid import (
    HYBRID_TOKEN_CAP_PRESETS, MAX_HYBRID_TOKEN_CAP, MIN_HYBRID_TOKEN_CAP,
    HybridOllamaRuntimeClient, list_chat_models, validate_token_cap,
)
from .ollama_runtime_client import _is_cloud_model
from .image_model import (
    IMAGE_MODEL_ENV, IMAGE_MODEL_OFF, image_model_setting, list_vision_models, resolve_image_model,
)
from .omlx_runtime_client import OMLXRuntimeClient
from .ollama_runtime_client import (
    DEFAULT_KEEP_ALIVE, KEEP_ALIVE_CHOICES, OllamaRuntimeClient, normalize_keep_alive,
)
from .openrouter_runtime_client import validate_api_key as validate_openrouter_key
from .runtime_factory import available_backends, create_runtime, embedding_host_for
from .threshold_calibration import CALIBRATION_VERSION, calibrate_thresholds, CalibrationResult
from . import session_files
from .suggestions import FOLLOWUPS_ENV, followups_mode
from . import wiki_maintenance_log
from .warmup import run_cache_warmup as _run_cache_warmup
from .wiki_agent import WikiAgent, read_text_file, sweep_expired_snapshots
from .wiki_doc import META_WIKI_FILENAMES

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

class Settings(BaseSettings):
    """
    All configuration for the Localist Framework backend.
    Override any field via environment variable or .env file.
    """
    model_config = SettingsConfigDict(env_prefix="LOCALIST_", env_file=".env", extra="ignore")

    # Runtime backend selection
    runtime_backend: str = "omlx"

    # Model ID — chat only. Embeddings are handled separately (see
    # embedding_model below); when embedding_model is unset or not found by
    # the active runtime backend, MemoryManager runs keyword-only (BM25).
    chat_model:       str | None = None

    # Per-backend chat-model pins (LOCALIST_CHAT_MODEL_OMLX / _OLLAMA /
    # _OPENROUTER).
    # Used by _resolve_chat_model() when chat_model above is unset; lets a
    # live runtime-backend switch remember which model to use per backend
    # instead of carrying one backend's model id into another's client.
    chat_model_omlx:    str | None = None
    chat_model_ollama:  str | None = None
    chat_model_openrouter: str | None = None

    # Per-backend embedding-model pins (LOCALIST_EMBEDDING_MODEL_OMLX /
    # _OLLAMA), resolved by _resolve_embedding_model(). Empty string = not
    # configured for that backend.
    embedding_model_omlx:    str = ""
    embedding_model_ollama:  str = ""

    # Legacy single embedding model ID (LOCALIST_EMBEDDING_MODEL), from
    # before per-backend pins. Only a fallback for a backend with no pin of
    # its own; migrated into a pin at startup when the active backend
    # serves it, and retired by any explicit per-backend choice.
    embedding_model:  str = ""

    # oMLX network (omlx backend only)
    omlx_url:         str = "http://localhost:8000"

    # Ollama network (ollama backend only)
    ollama_url:       str = "http://localhost:11434"

    # "Keep model loaded" (LOCALIST_OLLAMA_KEEP_ALIVE, §16.36): one of
    # ollama_runtime_client.KEEP_ALIVE_CHOICES. "off" sends no keep_alive, so
    # Ollama unloads after its own 5-minute idle default.
    ollama_keep_alive: str = "off"

    # Hybrid inference (LOCALIST_OLLAMA_HYBRID_*, §16.37), Ollama only: answer
    # on the local model until a conversation passes token_cap tokens, then
    # on the cloud model for the rest of that conversation. Off by default;
    # both models must be set for it to take effect (runtime_factory).
    ollama_hybrid_enabled:     bool = False
    ollama_hybrid_local_model: str  = ""
    ollama_hybrid_cloud_model: str  = ""
    ollama_hybrid_token_cap:   int  = 4_000

    # Local Ollama history ceiling (LOCALIST_LOCAL_HISTORY_TOKENS, §16.38):
    # how many tokens of chat history a local Ollama model is sent per turn.
    # Local Ollama reported no context size, so history fell to
    # context_profile's 300-token floor and follow-ups lost the previous
    # answer. Measured 2026-12-19 on gemma4:12b-mlx: about +1 s to the first
    # token per 1,000 tokens of history (no prompt-cache reuse). A .env line
    # only. With hybrid on, the local tier uses the token cap instead.
    local_history_tokens: int = 4_000

    # Shared network timeouts
    stream_timeout:   float = 60.0
    request_timeout:  float = 30.0

    # Paths — resolved at startup; defaults are relative to project root
    wiki_dir:        str | None = None
    raw_dir:         str | None = None
    generated_dir:   str | None = None
    schema_path:     str | None = None
    templates_dir:   str | None = None

    # MemoryManager
    memory_db:                str | None = None   # None → <project_root>/localist_memory.db

    # Agent behaviour
    auto_apply:      bool = False

    # Episodic memory — write-approval gate for model_extracted (implicit)
    # episodes. When True, those writes are staged as "pending" instead of
    # going live immediately, and must be approved via
    # POST /memory/episodes/{id}/approve (or rejected via .../reject).
    # Explicit (user-said "remember that...") episodes are never gated.
    episodic_write_approval: bool = False

    # Logging
    log_level:       str = "INFO"


# ---------------------------------------------------------------------------
# App-level state (constructed once at startup)
# ---------------------------------------------------------------------------

class AppState:
    """Holds singletons that live for the lifetime of the process."""

    def __init__(self) -> None:
        self.runtime:           BaseRuntimeClient | None = None
        self.controller:        ControllerAgent   | None = None
        self.wiki_agent:        WikiAgent         | None = None
        self.memory_manager:    MemoryManager     | None = None
        self.settings:          Settings          | None = None
        # Name of the embedding model actually backing embed_fn, resolved by
        # _derive_active_embedding_model_name() alongside _configure_embedding_
        # source() — see planner.py's per-gate threshold resolution
        # (resolve_gate_tiers()). None means keyword-only mode (no embedding
        # source at all).
        self.active_embedding_model_name: str | None = None
        # Which runtime backend's embed() backs MemoryManager.embed_fn. Can
        # differ from settings.runtime_backend: a switch to a backend with
        # no usable embedding pin keeps the previous embedder (§16.25).
        # None in keyword-only mode.
        self.active_embedding_backend: str | None = None
        # The embed-only client for the embedding host, when the chat backend
        # can't embed (runtime_factory.embedding_host_for(), §16.32) — e.g. a
        # local Ollama client serving embeddings while a hosted API chats.
        # None when the chat runtime is its own embedding host. Kept so
        # GET /health can report the host's reachability (the "Ollama isn't
        # running" banner) and recover embeddings once it comes up.
        self.embedder_runtime:  BaseRuntimeClient | None = None
        # Resolved at startup by lifespan()
        self.wiki_dir:          Path | None = None
        self.raw_dir:           Path | None = None
        self.generated_dir:     Path | None = None
        self.schema_path:       Path | None = None
        self.templates_dir:     Path | None = None


_state = AppState()


# ---------------------------------------------------------------------------
# Embedding source selection (pulled out of lifespan() for testability)
# ---------------------------------------------------------------------------

def _configure_embedding_source(
    settings: Settings,
    runtime:  BaseRuntimeClient,
    health:   dict,
    backend:  str | None = None,
) -> Any:
    """
    Decide which embedding source lifespan() should use, in two-tier
    precedence order:

      1. The embedding host's own embed() — used when the host's resolved
         embedding model (_resolve_embedding_model()) is set AND
         health["embed_model_found"] (from the host's health check, already
         run in lifespan()) is truthy. Platform-agnostic.
      2. Neither — MemoryManager falls back to keyword-only (BM25)
         retrieval.

    `runtime`/`health`/`backend` describe the embedding host
    (embedding_host_for(), §16.32): the chat runtime itself by default, or
    an embed-only local client when the chat backend can't embed.

    Returns
    -------
    Callable | None
        embed_fn, or None for keyword-only mode.

    This is a standalone function (not inlined in lifespan()) purely so the
    branch selection can be unit-tested without running the full startup
    sequence (real runtime construction, directory indexing, graph build,
    etc.) — lifespan() itself is not exercised by the test suite.
    """
    host = backend or settings.runtime_backend
    model = _resolve_embedding_model(settings, host)
    if model and health.get("embed_model_found"):
        logger.info(
            "Runtime-backend embeddings ready — backend=%s model=%s.",
            host.upper(), model,
        )
        return runtime.embed

    logger.info(
        "No embedding model configured or found — MemoryManager will run "
        "in keyword-only mode."
    )
    return None


def _ollama_hybrid_kwargs(settings: Settings) -> dict[str, Any]:
    """Hybrid-inference settings for create_runtime() (§16.37); the Ollama
    factory reads them, every other backend ignores them."""
    return {
        "ollama_hybrid_enabled":     settings.ollama_hybrid_enabled,
        "ollama_hybrid_local_model": settings.ollama_hybrid_local_model,
        "ollama_hybrid_cloud_model": settings.ollama_hybrid_cloud_model,
        "ollama_hybrid_token_cap":   settings.ollama_hybrid_token_cap,
        "local_history_tokens":      settings.local_history_tokens,
    }


def _create_and_check_embedder(
    settings: Settings, host: str, embedding_model: str | None = None,
) -> tuple[BaseRuntimeClient, dict]:
    """
    Build an embed-only client for embedding host `host` and health-check
    it. Blocking — run via asyncio.to_thread outside lifespan(). Used when
    the chat backend can't embed (§16.32): the client never chats, so it
    gets no chat model; `embedding_model` overrides the host's resolved pin
    (POST /settings/embedding-model validating a candidate).
    """
    client = create_runtime(
        backend         = host,
        chat_model      = "",
        embedding_model = (
            embedding_model if embedding_model is not None
            else _resolve_embedding_model(settings, host)
        ),
        omlx_url        = settings.omlx_url,
        ollama_url      = settings.ollama_url,
        request_timeout = settings.request_timeout,
        stream_timeout  = settings.stream_timeout,
    )
    return client, client.health_check()


def _resolve_embedding_host(
    settings: Settings, backend: str, chat_runtime: BaseRuntimeClient, chat_health: dict,
) -> tuple[str, BaseRuntimeClient, dict, BaseRuntimeClient | None]:
    """
    Where `backend`'s embeddings come from (§16.32). Blocking. Returns
    (host, host_runtime, host_health, embedder_runtime):

      - `backend` can embed -> (backend, chat_runtime, chat_health, None):
        the chat runtime is its own embedding host, exactly as before;
      - it can't -> (fallback, embed-only client, its health, that client):
        a separate local client serves embeddings, and is returned a second
        time as the embedder_runtime to keep in _state.
    """
    normalized = backend.strip().lower()
    host = embedding_host_for(normalized)
    if host == normalized:
        return host, chat_runtime, chat_health, None
    embedder, embedder_health = _create_and_check_embedder(settings, host)
    return host, embedder, embedder_health, embedder


def _embedding_host_warning(
    settings: Settings, host: str, host_health: dict | None,
) -> str | None:
    """
    The banner text for a chat-only backend whose local embedding host isn't
    serving (§16.32), or None. Only meaningful when the embedding host
    differs from the chat backend — callers pass host_health=None otherwise.
    """
    if host_health is None:
        return None
    label = "Ollama" if host == "ollama" else host
    if not host_health.get("reachable"):
        return (
            f"{label} isn't running. Embeddings run locally through {label}, so memory and "
            f"document search are using keyword matching only until it starts."
        )
    model = _resolve_embedding_model(settings, host)
    if not model:
        return (
            f"No embedding model is set for {label}, so memory and document search are "
            f"using keyword matching only."
        )
    if not host_health.get("embed_model_found"):
        return (
            f"{label} is running, but the embedding model {model!r} isn't installed, so "
            f"memory and document search are using keyword matching only."
        )
    return None


def _derive_active_embedding_model_name(
    settings: Settings,
    embed_fn: Any,
    backend:  str | None = None,
) -> str | None:
    """
    Name the embedding model actually backing `embed_fn`, mirroring
    _configure_embedding_source()'s two-tier precedence:

      1. Runtime-backend embed (embed_fn is not None) -> `backend`'s resolved
         embedding model (default: the active backend).
      2. Keyword-only (embed_fn is None) -> None.

    Consumed by Planner's per-gate threshold resolution (resolve_gate_tiers())
    so a mismatched or absent embedding model disables semantic gating
    instead of silently producing thresholds with no validated meaning.
    """
    if embed_fn is not None:
        return _resolve_embedding_model(settings, backend or settings.runtime_backend)
    return None


def _derive_calibrated_thresholds(
    memory_manager:        MemoryManager | None,
    embedding_model_name:  str | None,
) -> dict[str, float] | None:
    """
    Look up this model's persisted live-calibration result (schema v17,
    PLAN_semantic_gating_calibration.md), for Planner's third-tier threshold
    resolution — mirrors _derive_active_embedding_model_name() above.

    None when there's no memory_manager (ephemeral/no-persistence session),
    no active embedding model (keyword-only), or the model has simply never
    been calibrated — Planner treats all three identically (that tier
    contributes nothing, fall through to the next).
    """
    if memory_manager is None or embedding_model_name is None:
        return None
    return memory_manager.get_calibrated_thresholds(embedding_model_name)


# ---------------------------------------------------------------------------
# Controller construction (extracted so lifespan() and a live runtime-backend
# switch share one code path — see _build_controller() below).
# ---------------------------------------------------------------------------

def _memory_md_path() -> Path:
    """MEMORY.md in the configured wiki folder (LOCALIST_WIKI_DIR, resolved at
    startup into _state.wiki_dir), else the default <backend root>/wiki —
    the same location ControllerAgent writes to (its wiki_dir)."""
    return _state.wiki_dir / "MEMORY.md" if _state.wiki_dir is not None else _MEMORY_MD_PATH


def _build_controller(
    settings:              Settings,
    runtime:               BaseRuntimeClient,
    memory_manager:        MemoryManager,
    embed_fn:              Any,
    project_root:          Path,
    templates_dir:         Path,
    embedding_model_name:  str | None = None,
    *, warm_up: bool = True,
) -> tuple[WikiAgent, ConversationalAgent, ControllerAgent]:
    """
    Construct WikiAgent, ConversationalAgent, and ControllerAgent for a given
    runtime, and warm its persona cache. Used both at startup (lifespan())
    and by a live runtime-backend switch, since ControllerAgent captures its
    runtime by value (via its own Synthesizer/_RulePlanner) — there is no way
    to rebind an existing ControllerAgent to a new runtime, only to build a
    fresh one.
    """
    wiki_agent = WikiAgent(
        runtime        = runtime,
        project_root   = project_root,
        memory_manager = memory_manager,
    )
    conversational_agent = ConversationalAgent(
        runtime        = runtime,
        memory_manager = memory_manager,
        project_root   = project_root,
    )
    calibrated_thresholds = _derive_calibrated_thresholds(memory_manager, embedding_model_name)
    controller = ControllerAgent(
        runtime                 = runtime,
        agents                  = [wiki_agent, conversational_agent],
        memory_manager          = memory_manager,
        embed_fn                = embed_fn,
        embedding_model_name    = embedding_model_name,
        calibrated_thresholds   = calibrated_thresholds,
        episodic_write_approval = settings.episodic_write_approval,
        wiki_dir                = _state.wiki_dir,
    )
    # A backend can opt out (OpenRouter: each warm-up would spend one of the
    # free tier's daily requests, §16.34).
    # The warm-up returns how much of the shared system-message prefix the
    # engine can cache (§3.7e); kept on the controller so it follows the
    # controller's lifecycle and GET /settings/prefix-cache reads the
    # status for the backend actually serving requests.
    # warm_up=False leaves it to the caller: it loads the model, which a
    # backend switch puts off until the old one is unloaded (§16.41).
    controller.prefix_cache_status = None
    if warm_up:
        _warm_up_controller(controller, runtime, templates_dir)
    return wiki_agent, conversational_agent, controller


def _warm_up_controller(controller: Any, runtime: Any, templates_dir: Path) -> None:
    """Load the model and prime its prompt cache. Blocking."""
    if getattr(runtime, "wants_cache_warmup", True):
        controller.prefix_cache_status = _run_cache_warmup(controller, runtime, templates_dir)


# ---------------------------------------------------------------------------
# Live runtime-backend switching support
# ---------------------------------------------------------------------------

_PROJECT_ROOT = get_backend_root()

# Serializes any sequence that reads-then-swaps _state.runtime/wiki_agent/
# controller, so two concurrent switch/pin requests can't interleave their
# health-check → rebuild → swap steps. An asyncio.Lock, not threading.Lock —
# held across `await asyncio.to_thread(...)` below, and a plain threading.Lock
# there would block the whole event loop on a second requester's acquire
# instead of just queuing it behind the first (docs/architecture/
# 16-runtime-backend-layer.md §16.5).
_runtime_switch_lock = asyncio.Lock()

_CHAT_MODEL_SETTINGS_FIELD: dict[str, str] = {
    "omlx":       "chat_model_omlx",
    "ollama":     "chat_model_ollama",
    "openrouter": "chat_model_openrouter",
}

_CHAT_MODEL_ENV_KEY: dict[str, str] = {
    "omlx":       "LOCALIST_CHAT_MODEL_OMLX",
    "ollama":     "LOCALIST_CHAT_MODEL_OLLAMA",
    "openrouter": "LOCALIST_CHAT_MODEL_OPENROUTER",
}


def _resolve_chat_model(settings: Settings, backend: str) -> str | None:
    """
    Resolve the chat model to use for `backend`, one source of truth shared
    by lifespan() and the runtime-backend endpoints.

    Precedence: settings.chat_model (global override) > the per-backend pin
    for `backend` > None (falls through to runtime_factory.py's own
    hardcoded per-backend default).
    """
    if settings.chat_model:
        return settings.chat_model
    field = _CHAT_MODEL_SETTINGS_FIELD.get(backend.strip().lower())
    return getattr(settings, field) if field else None


def _chat_model_source(settings: Settings, backend: str) -> str:
    """
    Which step of _resolve_chat_model()'s precedence decides `backend`'s chat
    model: "override" (global LOCALIST_CHAT_MODEL), "pin" (the per-backend
    pin) or "default" (runtime_factory.py's hardcoded fallback). Lets the
    Settings UI explain why a per-backend pick didn't take while the global
    override is set.
    """
    if settings.chat_model:
        return "override"
    field = _CHAT_MODEL_SETTINGS_FIELD.get(backend.strip().lower())
    return "pin" if field and getattr(settings, field) else "default"


_EMBEDDING_MODEL_SETTINGS_FIELD: dict[str, str] = {
    "omlx":    "embedding_model_omlx",
    "ollama":  "embedding_model_ollama",
}

_EMBEDDING_MODEL_ENV_KEY: dict[str, str] = {
    "omlx":    "LOCALIST_EMBEDDING_MODEL_OMLX",
    "ollama":  "LOCALIST_EMBEDDING_MODEL_OLLAMA",
}


def _resolve_embedding_model(settings: Settings, backend: str) -> str:
    """
    Resolve the embedding model ID for `backend` ("" = none). Precedence is
    the reverse of the chat model's: the per-backend pin wins, and the
    legacy global settings.embedding_model is only a fallback for a backend
    with no pin — a global that beat the pin would carry one backend's
    embedding model ID into the other, the problem pins exist to fix.
    """
    field = _EMBEDDING_MODEL_SETTINGS_FIELD.get(backend.strip().lower())
    pin = getattr(settings, field) if field else ""
    return pin or settings.embedding_model


def _retire_legacy_embedding_model(settings: Settings) -> None:
    """
    Clear the legacy global embedding model, in-process and in .env (written
    empty rather than removed — _write_env_var() only replaces lines).
    Raises OSError if .env can't be written; the in-process clear stands.
    """
    if not settings.embedding_model:
        return
    settings.embedding_model = ""
    _write_env_var(_PROJECT_ROOT, "LOCALIST_EMBEDDING_MODEL", "")


def _migrate_legacy_embedding_model(settings: Settings, backend: str, health: dict) -> None:
    """
    One-time move of the legacy LOCALIST_EMBEDDING_MODEL into `backend`'s
    pin, run by lifespan() after the startup health check. Only when that
    backend has no pin of its own and actually serves the model
    (health["embed_model_found"], from a client built with the resolved —
    here, legacy — model): the value was evidently configured for this
    backend. Otherwise nothing changes, and the legacy value keeps working
    as a fallback until a startup on the backend that serves it.
    Persisted to .env (unlike §16.22's in-process-only chat-model demotion)
    so the pin survives switching backends and restarting on the other one.
    """
    normalized = backend.strip().lower()
    field = _EMBEDDING_MODEL_SETTINGS_FIELD.get(normalized)
    legacy = settings.embedding_model
    if not field or not legacy or getattr(settings, field) or not health.get("embed_model_found"):
        return

    setattr(settings, field, legacy)
    try:
        _write_env_var(_PROJECT_ROOT, _EMBEDDING_MODEL_ENV_KEY[normalized], legacy)
        _retire_legacy_embedding_model(settings)
    except OSError as exc:
        logger.warning(
            "%s: using LOCALIST_EMBEDDING_MODEL=%r as this backend's embedding model, but "
            "writing .env failed (%s) — the migration will be retried on next restart.",
            backend.upper(), legacy, exc,
        )
        return
    logger.info(
        "%s: migrated LOCALIST_EMBEDDING_MODEL=%r to %s in .env.",
        backend.upper(), legacy, _EMBEDDING_MODEL_ENV_KEY[normalized],
    )


# Substrings (lowercased) marking a listed model as not chat-capable — oMLX
# lists utility entries (e.g. "MarkItDown") alongside chat models, and both
# backends list embedding models in the same catalog as chat models.
_NON_CHAT_MODEL_MARKERS: tuple[str, ...] = ("embed", "rerank", "markitdown")


def _pick_default_chat_model(models: list[str]) -> str | None:
    """
    Pick a chat model from a backend's reported model list, for first-run
    use when no chat model is configured for that backend. Skips entries
    matching _NON_CHAT_MODEL_MARKERS, and prefers local models over Ollama
    Cloud ones ("-cloud" / ":cloud" tags), which need an `ollama signin`
    a first-time user may not have done. Returns None if nothing qualifies.
    """
    candidates = [
        m for m in models
        if not any(marker in m.lower() for marker in _NON_CHAT_MODEL_MARKERS)
    ]
    local = [m for m in candidates if not m.lower().endswith(("-cloud", ":cloud"))]
    if local:
        return local[0]
    return candidates[0] if candidates else None


def _plan_chat_model_recovery(
    settings: Settings, backend: str, models: list[str],
) -> tuple[str, str] | None:
    """
    Decide how to recover when `backend` is reachable but its resolved chat
    model isn't in `models`. Pure — no side effects. Returns one of:

      ("demote-override", pin) — the global LOCALIST_CHAT_MODEL isn't served
          here, but this backend's own pin is: the override is stale for this
          backend (e.g. an Ollama Cloud id carried over in a copied .env) and
          is shadowing a valid pin.
      ("autopick", model) — nothing configured for this backend (no override,
          no pin): pick one via _pick_default_chat_model().
      None — not recoverable without the user: an explicit choice is missing
          from the backend, or it serves no usable chat model at all.
    """
    pin = getattr(settings, _CHAT_MODEL_SETTINGS_FIELD[backend.strip().lower()])
    if settings.chat_model:
        return ("demote-override", pin) if pin and pin in models else None
    if pin:
        return None
    picked = _pick_default_chat_model(models)
    return ("autopick", picked) if picked else None


def _demote_global_chat_model_override(settings: Settings) -> None:
    """
    In-process only: copy settings.chat_model onto every per-backend pin that
    is still unset (so each other backend keeps resolving to exactly what the
    override gave it), then clear the override. Deliberately does NOT touch
    .env — the user's file stays as written, and the same demotion simply
    re-runs (with its warning) on the next startup until they remove it.
    """
    for field in _CHAT_MODEL_SETTINGS_FIELD.values():
        if not getattr(settings, field):
            setattr(settings, field, settings.chat_model)
    settings.chat_model = None


def _recover_missing_chat_model(
    settings: Settings, backend: str, runtime: BaseRuntimeClient, health: dict,
    *, warn_if_unrecoverable: bool = True,
) -> tuple[BaseRuntimeClient, dict]:
    """
    Safety net for a reachable backend whose resolved chat model isn't found
    — otherwise chat silently never reaches a model (§16.20). Applies
    _plan_chat_model_recovery()'s plan:

      demote-override — _demote_global_chat_model_override(), in-process only.
      autopick — persist the picked model as this backend's pin (Settings
          field + .env, so the choice is stable across restarts).

    and returns a rebuilt, re-checked runtime. An explicitly configured model
    is never replaced by an auto-pick. Unrecoverable cases return
    (runtime, health) unchanged, logging a warning naming what the backend
    does serve unless warn_if_unrecoverable is False (GET /health passes
    False — it runs this on every 15s poll, and the chat view's banner
    already reports the problem).

    Blocking (runs a health check) — call via asyncio.to_thread from async code.
    """
    if not health.get("reachable") or health.get("chat_model_found"):
        return runtime, health

    models = health.get("models", [])
    plan = _plan_chat_model_recovery(settings, backend, models)
    if plan is None:
        if warn_if_unrecoverable:
            logger.warning(
                "%s: chat model %r not found and not auto-recoverable — available: %s",
                backend.upper(), _resolve_chat_model(settings, backend), models,
            )
        return runtime, health

    action, model = plan
    normalized = backend.strip().lower()
    if action == "demote-override":
        logger.warning(
            "%s: LOCALIST_CHAT_MODEL=%r isn't served by this backend — ignoring it this "
            "session in favor of %s=%r. Remove LOCALIST_CHAT_MODEL from .env to silence this.",
            backend.upper(), settings.chat_model, _CHAT_MODEL_ENV_KEY[normalized], model,
        )
        _demote_global_chat_model_override(settings)
    else:
        setattr(settings, _CHAT_MODEL_SETTINGS_FIELD[normalized], model)
        try:
            _write_env_var(_PROJECT_ROOT, _CHAT_MODEL_ENV_KEY[normalized], model)
        except OSError as exc:
            logger.warning(
                "%s: auto-selected chat model %r in-process, but writing .env failed (%s) — "
                "it will be re-selected on next restart.",
                backend.upper(), model, exc,
            )
        logger.info(
            "%s: no chat model configured — auto-selected %r from %s",
            backend.upper(), model, models,
        )
    return _create_and_check_backend(settings, backend)


def _write_env_var(project_root: Path, key: str, value: str) -> None:
    """
    Set `key=value` in project_root/.env, preserving every other line
    (comments, blank lines, unrelated keys) byte-for-byte. Replaces the
    existing `key=...` line if present, otherwise appends a new one.
    Written atomically via a temp file + os.replace() so a crash or
    concurrent read never observes a half-written .env.
    """
    env_path = project_root / ".env"
    lines: list[str] = []
    if env_path.exists():
        lines = env_path.read_text().splitlines(keepends=True)

    new_line = f"{key}={value}\n"
    for i, line in enumerate(lines):
        stripped = line.lstrip()
        if not stripped.startswith("#") and stripped.split("=", 1)[0].strip() == key:
            lines[i] = new_line
            break
    else:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(new_line)

    fd, tmp_path = tempfile.mkstemp(dir=str(project_root), prefix=".env.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.writelines(lines)
        os.replace(tmp_path, env_path)
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


# ---------------------------------------------------------------------------
# Lifespan — startup / shutdown
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """
    Construct the runtime, MemoryManager, agents, and controller once at
    startup.  Runs in the main thread before the first request is accepted.
    """
    settings = Settings()
    _state.settings = settings

    # Configure logging
    logging.basicConfig(
        level   = getattr(logging, settings.log_level.upper(), logging.INFO),
        format  = "%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
        datefmt = "%H:%M:%S",
    )
    # basicConfig is a no-op when the packaged launcher already installed
    # its file handler (§7.30) — apply the configured level in that case.
    log_file.apply_configured_level(getattr(logging, settings.log_level.upper(), logging.INFO))
    # The MCP SDK's SSE transport logs every raw JSON-RPC message (full tool
    # schemas, full results) at DEBUG — useless noise even under
    # LOCALIST_LOG_LEVEL=DEBUG. Keep warnings/errors from it, drop the rest.
    logging.getLogger("mcp.client.sse").setLevel(logging.INFO)
    # httpcore logs per-socket connection-pool trace events
    # (connect_tcp.started, send_request_headers.complete, ...) at DEBUG —
    # noise, not signal. "httpcore" covers its http11/http2/connection/proxy/
    # socks children since none of them set their own level. httpx itself
    # only logs one INFO line per request, which stays — that's signal.
    logging.getLogger("httpcore").setLevel(logging.INFO)
    logger.info("Localist backend starting up.")

    project_root = _PROJECT_ROOT

    # -- Runtime -------------------------------------------------------------

    runtime = create_runtime(
        backend         = settings.runtime_backend,
        chat_model      = _resolve_chat_model(settings, settings.runtime_backend),
        embedding_model = _resolve_embedding_model(settings, settings.runtime_backend),
        omlx_url        = settings.omlx_url,
        ollama_url      = settings.ollama_url,
        ollama_keep_alive = settings.ollama_keep_alive,
        **_ollama_hybrid_kwargs(settings),
        request_timeout = settings.request_timeout,
        stream_timeout  = settings.stream_timeout,
    )
    health = runtime.health_check()
    runtime, health = _recover_missing_chat_model(
        settings, settings.runtime_backend, runtime, health,
    )
    _migrate_legacy_embedding_model(settings, settings.runtime_backend, health)
    _state.runtime = runtime

    if health["reachable"]:
        logger.info(
            "%s runtime reachable at %s — chat_found=%s  embed_found=%s",
            settings.runtime_backend.upper(),
            health["base_url"],
            health["chat_model_found"],
            health["embed_model_found"],
        )
    else:
        logger.warning(
            "%s runtime NOT reachable at startup (%s). "
            "Requests will fail until the service is running.",
            settings.runtime_backend.upper(),
            health.get("base_url"),
        )

    if getattr(runtime, "is_local", True):
        local_profile = profile_for(runtime)
        logger.info(
            "LOCAL_PROFILE working_memory_tokens=%d (max_model_len=%s)",
            local_profile.working_memory_tokens,
            getattr(runtime, "max_model_len", "unknown"),
        )
        ram = check_local_ram_headroom()
        if ram["warning"]:
            logger.warning(
                "LOCAL_PROFILE RAM headroom check: %s — this machine's current "
                "load matches the swap-under-load condition measured 2026-07-19 "
                "(see diagnostics/reports/local_working_memory_ram_findings.md); "
                "expect swap activity under the working-memory ceiling.",
                ram["message"],
            )
        else:
            logger.info("LOCAL_PROFILE RAM headroom check: %s", ram["message"])

    # -- Resolve path defaults -----------------------------------------------
    # Each LOCALIST_* path override is documented as an absolute path, but
    # nothing enforced that — a relative value (e.g. dev's .env historically
    # setting LOCALIST_MEMORY_DB=localist_memory.db, a bare filename) stayed
    # relative to Path.cwd() wherever this process happened to be launched
    # from. That's silently wrong-but-harmless from a shell (creates/opens
    # an empty stray db next to wherever you cd'd), and fatal when launched
    # via LaunchServices (open/Finder/Dock, cwd defaults to "/" — no write
    # access, so sqlite3.connect() raises during MemoryManager.__init__ and
    # the process exits before it can log anything). _resolve_configured_path
    # makes "absolute" actually true: pass an absolute override through
    # unchanged, join a relative one onto root instead of leaving it
    # cwd-dependent, same as an unset value already resolved.

    # wiki/raw/generated go through paths.resolve_data_dirs(), the same
    # function localist-mcp's list_files tool uses, so both processes find
    # the same folders.
    _data_dirs = resolve_data_dirs(
        {"wiki": settings.wiki_dir, "raw": settings.raw_dir, "generated": settings.generated_dir},
        project_root,
    )
    wiki_dir      = _data_dirs["wiki"]
    raw_dir       = _data_dirs["raw"]
    generated_dir = _data_dirs["generated"]
    memory_db     = _resolve_configured_path(settings.memory_db,     project_root, "localist_memory.db")
    # Created if missing — in the source tree these are already guaranteed
    # to exist via git-tracked .gitkeep files, but a frozen build's fresh
    # ~/Library/Application Support/Localist has nothing playing that role;
    # WikiAgent's raw-ingest path validates wiki_dir.exists() (not just
    # best-effort skip like the seeding step below), so this must run
    # before that first request, not just before MemoryManager seeding.
    for _dir in (wiki_dir, raw_dir, generated_dir):
        _dir.mkdir(parents=True, exist_ok=True)
    # schema_path/templates_dir are read-only, ship-with-the-app resources
    # (not user data) — resource_root, not project_root, so a frozen build
    # finds them inside its own bundle rather than an empty data directory.
    resource_root = get_resource_root()
    schema_path   = _resolve_configured_path(settings.schema_path,   resource_root, "SCHEMA.md")
    templates_dir = _resolve_configured_path(settings.templates_dir, resource_root, "templates")
    # A wiki with no persona.md gets the bundled default once, before it is
    # indexed below, so the first reply already uses it (§3.7g).
    seed_default_persona(wiki_dir, templates_dir)

    # -- Embedding source selection -------------------------------------------
    # See _configure_embedding_source() for the two-tier precedence rules
    # (runtime-backend embed / keyword-only).

    # A chat-only backend gets a separate local embedding host (§16.32).
    embed_host, embed_runtime, embed_health, embedder_runtime = _resolve_embedding_host(
        settings, settings.runtime_backend, runtime, health,
    )
    _state.embedder_runtime = embedder_runtime
    embed_fn = _configure_embedding_source(settings, embed_runtime, embed_health, embed_host)
    if embedder_runtime is not None:
        host_warning = _embedding_host_warning(settings, embed_host, embed_health)
        if host_warning:
            logger.warning("Embedding host: %s", host_warning)
    _state.active_embedding_model_name = _derive_active_embedding_model_name(
        settings, embed_fn, embed_host,
    )
    _state.active_embedding_backend = embed_host if embed_fn is not None else None

    memory_manager = MemoryManager(
        db_path               = memory_db,
        embed_fn              = embed_fn,
        embedding_model_name  = _state.active_embedding_model_name,
    )
    _state.memory_manager = memory_manager

    # Seed the document index from disk on startup.  index_directory() is
    # idempotent — unchanged files are skipped via content-hash comparison.
    # This ensures the index is always current even after pages were written
    # while the server was down.
    if wiki_dir.exists():
        n_wiki = memory_manager.index_directory(
            wiki_dir, doc_type="wiki", embed=bool(embed_fn), exclude=META_WIKI_FILENAMES,
        )
        logger.info("MemoryManager: indexed %d wiki pages from %s.", n_wiki, wiki_dir)
    else:
        logger.warning("MemoryManager: wiki_dir does not exist yet (%s) — skipping seed.", wiki_dir)

    if raw_dir.exists():
        n_raw = memory_manager.index_directory(raw_dir, doc_type="raw", embed=bool(embed_fn))
        logger.info("MemoryManager: indexed %d raw files from %s.", n_raw, raw_dir)
        # Raw files deleted outside the app (Finder, git) keep their index rows
        # otherwise; reconcile_wiki() covers the wiki side below.
        try:
            pruned = memory_manager.prune_missing_documents("raw")
            if pruned:
                logger.info("MemoryManager: removed %d raw row(s) for deleted files (%s).",
                            len(pruned), ", ".join(pruned))
        except Exception as exc:
            logger.warning("Raw pruning failed at startup (non-fatal): %s", exc)
    else:
        logger.info("MemoryManager: raw_dir does not exist yet (%s) — skipping seed.", raw_dir)

    # Built-in docs (pages about Localist itself, shipped with the app; never
    # copied into the user's wiki) — builtin_docs.py.
    try:
        builtin_summary = sync_builtin_docs(memory_manager, embed=bool(embed_fn))
        logger.info(
            "Built-in docs indexed from %s — %s",
            get_builtin_docs_root(),
            "  ".join(
                f"{doc_type}={info['pages']}"
                + (f" (removed {len(info['removed'])})" if info["removed"] else "")
                for doc_type, info in sorted(builtin_summary.items())
            ),
        )
    except Exception as exc:
        logger.warning("Built-in docs indexing failed at startup (non-fatal): %s", exc)

    stats = memory_manager.stats()
    logger.info(
        "MemoryManager ready — wiki=%d  raw=%d  builtin=%d  db_size=%.1f KB  embeddings=%.0f%%",
        stats["wiki_docs"], stats["raw_docs"], stats["builtin_docs"],
        stats["db_size_kb"], stats["embeddings_pct"],
    )

    if wiki_dir.exists():
        try:
            graph_summary = build_graph(wiki_dir, memory_manager)
            logger.info(
                "Graph rebuilt at startup — nodes=%d edges=%d resolved=%d unresolved=%d "
                "pruned=%d episode_nodes=%d episode_edges=%d episode_pruned=%d",
                graph_summary["nodes"], graph_summary["edges"],
                graph_summary["resolved"], graph_summary["unresolved"],
                graph_summary.get("pruned", 0),
                graph_summary.get("episode_nodes", 0),
                graph_summary.get("episode_edges", 0),
                graph_summary.get("episode_pruned", 0),
            )
        except Exception as exc:
            logger.warning("Graph build failed at startup (non-fatal): %s", exc)
    else:
        logger.info("Graph build skipped — wiki_dir does not exist yet (%s).", wiki_dir)

    if wiki_dir.exists():
        try:
            reconcile_summary = memory_manager.reconcile_wiki(wiki_dir)
            logger.info(
                "Wiki reconciled at startup — reindexed=%d orphans_removed=%d%s housekeeping_removed=%d",
                reconcile_summary["reindexed"],
                reconcile_summary["orphans_removed"],
                f" ({', '.join(reconcile_summary['orphan_names'])})"
                    if reconcile_summary["orphan_names"] else "",
                len(reconcile_summary.get("housekeeping_removed", [])),
            )
        except Exception as exc:
            logger.warning("Wiki reconciliation failed at startup (non-fatal): %s", exc)
    else:
        logger.info("Wiki reconciliation skipped — wiki_dir does not exist yet (%s).", wiki_dir)

    if wiki_dir.exists():
        try:
            pruned = sweep_expired_snapshots(wiki_dir)
            for p in pruned:
                wiki_maintenance_log.log_snapshot_pruned(p.name, str(p))
            logger.info("Wiki snapshot TTL sweep at startup — pruned=%d", len(pruned))
        except Exception as exc:
            logger.warning("Wiki snapshot TTL sweep failed at startup (non-fatal): %s", exc)
    else:
        logger.info("Wiki snapshot TTL sweep skipped — wiki_dir does not exist yet (%s).", wiki_dir)

    try:
        sweep_result = await asyncio.to_thread(memory_manager.sweep_expired_memory)
        logger.info(
            "Retention sweep at startup — chat_turns_deleted=%d episodes_retracted=%d "
            "episodes_expired=%d",
            sweep_result["chat_turns_deleted"], sweep_result["episodes_retracted"],
            sweep_result["episodes_expired"],
        )
        if sweep_result["episodes_retracted"] > 0 or sweep_result["episodes_expired"] > 0:
            writer = EpisodicMemoryWriter(
                db_path=memory_manager._db_path, memory_md_path=_memory_md_path(),
            )
            await asyncio.to_thread(writer.regenerate_memory_md)
    except Exception as exc:
        logger.warning("Retention sweep failed at startup (non-fatal): %s", exc)

    # Chat attachments no message refers to and older than 24 h — attached
    # but never sent, or left behind by a failed removal — plus the by-name
    # upload copies older than 24 h, which outlive a restart (§11.10).
    try:
        referenced = await asyncio.to_thread(memory_manager.referenced_attachment_ids)
        orphans = await asyncio.to_thread(chat_attachments.sweep_orphans, referenced)
        stale = await asyncio.to_thread(chat_attachments.sweep_stale_uploads)
        logger.info(
            "Chat attachment sweep at startup — removed=%d stale_upload_copies=%d", orphans, stale,
        )
    except Exception as exc:
        logger.warning("Chat attachment sweep failed at startup (non-fatal): %s", exc)

    # -- Store resolved paths in state so endpoints can inject them ----------

    _state.wiki_dir      = wiki_dir
    _state.raw_dir       = raw_dir
    _state.generated_dir = generated_dir
    _state.schema_path   = schema_path
    _state.templates_dir = templates_dir

    # file_ops resolves its own sandbox root independently (from
    # LOCALIST_MCP_PROJECT_ROOT, for the standalone localist-mcp process) —
    # sync its in-process copy to generated_dir so POST /files/generated
    # below always writes into the exact directory GET /files/generated,
    # /files/download, and DELETE /files already read from, even if the two
    # env vars are configured to point elsewhere.
    _set_generated_file_root(generated_dir)

    # -- Calibration for the active embedding model ----------------------------
    # The model active at startup "becomes active" too: one never calibrated,
    # or calibrated by an older CALIBRATION_VERSION (e.g. before the profile-
    # fact threshold existed), is calibrated now, before the controller is
    # built, so it resolves fresh thresholds. Non-fatal.
    await asyncio.to_thread(
        _calibrate_if_needed_at_startup, memory_manager, _state.active_embedding_model_name, embed_fn,
    )

    # -- Agents + Controller --------------------------------------------------

    logger.info(
        "Episodic write-approval gate: %s",
        "ON" if settings.episodic_write_approval else "OFF",
    )

    wiki_agent, conversational_agent, controller = _build_controller(
        settings, runtime, memory_manager, embed_fn, project_root, templates_dir,
        _state.active_embedding_model_name,
    )
    _state.wiki_agent = wiki_agent
    _state.controller = controller

    logger.info(
        "ControllerAgent ready — agents: %s",
        [wiki_agent.name, conversational_agent.name],
    )

    yield  # — application runs —

    logger.info("Localist backend shutting down.")


# ---------------------------------------------------------------------------
# FastAPI application
# ---------------------------------------------------------------------------

app = FastAPI(
    title       = "Localist — Local-First Agentic Assistant",
    description = "Multi-agent research system — WikiAgent + corpus-aware ConversationalAgent (RAG).",
    version     = "0.4.0",
    lifespan    = lifespan,
)

logger = logging.getLogger(__name__)

app.add_middleware(
    CORSMiddleware,
    allow_origins     = ["http://localhost:5173", "http://127.0.0.1:5173",
                         "http://localhost:3000", "http://127.0.0.1:3000",
                         # Tauri v2's default production webview origin —
                         # the native .app shell (see localist-ui/src-tauri/).
                         "tauri://localhost"],
    allow_credentials = True,
    allow_methods     = ["*"],
    allow_headers     = ["*"],
)


# ---------------------------------------------------------------------------
# Request / Response schemas (Pydantic)
# ---------------------------------------------------------------------------

class TaskRequest(BaseModel):
    """
    Payload accepted by POST /task and POST /task/stream.

    ``instruction`` is the only required field.  ``context`` is passed
    through verbatim to the controller and then on to each agent:

        {
            "query":      "What do we know about attention mechanisms?",
            "raw_path":   "/abs/path/to/paper.md",
            "auto_apply": false
        }
    """
    task_id:            str              = Field(default_factory=lambda: str(uuid.uuid4()))
    instruction:        str              = Field(..., min_length=1)
    context:            dict[str, Any]   = Field(default_factory=dict)
    metadata:           dict[str, Any]   = Field(default_factory=dict)
    conversation_id:    str              = Field(..., min_length=1)
    conversation_title: str | None       = Field(default=None)
    # Images/PDFs sent with this message (§11.10): ids from POST /chat/files.
    # Recorded on the user turn only; never passed to the planner or agents.
    attachment_ids:     list[str]        = Field(default_factory=list, max_length=50)


class TaskResponse(BaseModel):
    """Serialised ControllerResult returned by POST /task."""
    task_id:  str
    status:   str
    answer:   str
    sources:  list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any]       = Field(default_factory=dict)
    error:    str | None           = None


class HealthResponse(BaseModel):
    """Response body for GET /health."""
    healthy:           bool
    reachable:         bool
    backend:           str
    base_url:          str
    models:            list[str]  = Field(default_factory=list)
    # The chat model id the active runtime is actually configured with (after
    # _resolve_chat_model() and runtime_factory.py's per-backend fallback) —
    # lets the chat view name the missing model when chat_model_found is False.
    chat_model:        str        = ""
    chat_model_found:  bool       = False
    embed_model_found: bool       = False
    embedding_model:   str        = ""
    error:             str | None = None
    # active_embedding_model_name / gate_tiers (PLAN_semantic_gating_
    # calibration.md §6): the RESOLVED model name Planner actually uses for
    # per-gate threshold resolution (_state.active_embedding_model_name),
    # not the raw `embedding_model` setting above — see
    # _derive_active_embedding_model_name(). gate_tiers gives the Settings
    # UI a per-gate trust badge ("validated"/"auto-calibrated"/
    # "lexical-fallback"/"disabled") on every page load/poll, not just
    # transiently after a switch or reembed response — computed via
    # resolve_gate_tiers(), the same function Planner.__init__ uses, so the
    # two can never disagree.
    active_embedding_model_name: str | None = None
    # Which backend's embed() is in use (_state.active_embedding_backend) —
    # differs from `backend` after a switch that kept the previous embedder.
    active_embedding_backend: str | None = None
    gate_tiers: dict[str, str] = Field(default_factory=dict)
    # The backend that serves embeddings for the active chat backend
    # (runtime_factory.embedding_host_for(), §16.32): the chat backend itself,
    # or local Ollama for a chat-only backend.
    embedding_host:    str        = ""
    # Set when a chat-only backend's local embedding host isn't serving
    # (not running, no model set, model not installed) and nothing else is
    # embedding either — drives the chat view's embedding banner.
    embedding_warning: str | None = None
    # Hosted backends only (OpenRouter, §16.34): the key's free-tier status
    # and free requests left today (OpenRouterRuntimeClient.health_check()'s
    # key_info), and the most recent failed request ({kind, message, at}),
    # cleared by the next success. None for oMLX/Ollama.
    runtime_key_info:   dict[str, Any] | None = None
    runtime_last_error: dict[str, Any] | None = None
    # Ollama hybrid inference (§16.37): True when the active runtime is the
    # hybrid client. chat_model above is then its local model; the chat
    # view's status chip reads each reply's metadata.hybrid.tier for which
    # one answered.
    hybrid:                   bool       = False
    hybrid_cloud_model:       str        = ""
    hybrid_cloud_model_found: bool       = False
    hybrid_token_cap:         int | None = None


class AgentsResponse(BaseModel):
    """Response body for GET /agents."""
    agents: list[str]


class RuntimeBackendSwitchRequest(BaseModel):
    """
    Payload accepted by POST /settings/runtime-backend.

    chat_model is optional — if provided, it also becomes that backend's
    persisted pin (see _resolve_chat_model()), not a one-shot override.
    """
    backend:    str
    chat_model: str | None = None


class RuntimeBackendSwitchResponse(BaseModel):
    """Response body for POST /settings/runtime-backend."""
    backend:          str
    chat_model:       str | None = None
    persisted:        bool
    reachable:        bool
    base_url:         str
    models:           list[str]  = Field(default_factory=list)
    chat_model_found: bool       = False
    error:            str | None = None
    warning:          str | None = None
    # Embedding source after the switch (§16.25): the model and backend
    # backing MemoryManager.embed_fn (None = keyword-only), a warning when
    # the target's pin couldn't be used and the previous embedder was kept,
    # and a first-time calibration result if the new model needed one.
    embedding_model:   str | None = None
    embedding_backend: str | None = None
    embedding_warning: str | None = None
    calibration:       "CalibrationResponse | None" = None


class RuntimeBackendModelsResponse(BaseModel):
    """Response body for GET /settings/runtime-backend/{backend}/models."""
    reachable:        bool
    base_url:         str
    models:           list[str]  = Field(default_factory=list)
    # The chat model this backend runs (or would run, if inactive) — same
    # value GET /health reports as chat_model for the active backend — and
    # which precedence step chose it (_chat_model_source()).
    chat_model:        str       = ""
    chat_model_source: str       = "default"
    chat_model_found: bool       = False
    error:            str | None = None
    # Backends with a large catalog (OpenRouter) also describe each model:
    # {id, name, free, context_length}. Empty for oMLX/Ollama.
    model_details:    list[dict[str, Any]] = Field(default_factory=list)


class ChatModelPinRequest(BaseModel):
    """Payload accepted by POST /settings/runtime-backend/{backend}/chat-model."""
    chat_model: str = Field(..., min_length=1)


class ChatModelPinResponse(BaseModel):
    """Response body for POST /settings/runtime-backend/{backend}/chat-model."""
    backend:      str
    chat_model:   str
    persisted:    bool
    applied_live: bool


class EmbeddingModelRequest(BaseModel):
    """
    Payload accepted by POST /settings/embedding-model. An empty model
    clears the runtime-backend embedding tier (falls back to keyword-only).
    """
    model: str = ""


class GateCalibrationResponse(BaseModel):
    """One gate's outcome within CalibrationResponse — mirrors
    threshold_calibration.GateCalibration, trimmed to what a caller/UI
    actually needs (drops tpr/fpr internals)."""
    threshold:           float | None
    degenerate:          bool
    reason:              str | None
    positive_count:      int
    negative_count:      int


class CalibrationResponse(BaseModel):
    """
    Live semantic-gating threshold calibration result
    (PLAN_semantic_gating_calibration.md §2/§6) — attached to
    EmbeddingModelResponse (first-time, on switch) and ReembedCorpusResponse
    (every explicit re-trigger). `gates` always has all four canonical gate
    names as keys; a gate with `degenerate=True` (or simply absent from a
    prior persisted row) has `threshold=None` and was NOT persisted/used —
    see MemoryManager.get_calibrated_thresholds().
    """
    model: str
    gates: dict[str, GateCalibrationResponse]
    # Episodic recall floor (§16.28) — not a gate, so not in `gates`.
    # recall_floor is this calibration's outcome; recall_floor_in_use is
    # what ControllerAgent will use: a hand-validated floor
    # (planner._EPISODIC_RECALL_FLOORS) beats a calibrated one, and a
    # degenerate calibration falls back to 0.45.
    recall_floor:        GateCalibrationResponse | None = None
    recall_floor_in_use: float | None = None
    # Profile-fact threshold (03-unified-prompt-contract §3.6), same shape:
    # this calibration's outcome, and what ControllerAgent will use (a
    # hand-validated planner._PROFILE_FACT_THRESHOLDS entry wins; a
    # degenerate calibration falls back to 0.45).
    profile_threshold:        GateCalibrationResponse | None = None
    profile_threshold_in_use: float | None = None
    # Document RAG cutoff (rag_cutoff_assessment_2026-10-20.md), same shape:
    # this calibration's outcome, and what Planner/ControllerAgent use (a
    # hand-validated planner._RAG_SOURCE_FLOORS entry wins; degenerate -> 0.55).
    rag_floor:        GateCalibrationResponse | None = None
    rag_floor_in_use: float | None = None
    # Per-gate trust tier now in use for this model (resolve_gate_tiers():
    # validated / auto-calibrated / lexical-fallback / disabled) — `gates`
    # is what calibration measured, which a hand-validated gate overrides.
    gate_tiers: dict[str, str] | None = None


def _gate_calibration_response(gate: Any) -> GateCalibrationResponse:
    return GateCalibrationResponse(
        threshold      = gate.threshold,
        degenerate     = gate.degenerate,
        reason         = gate.reason,
        positive_count = gate.positive_count,
        negative_count = gate.negative_count,
    )


def _calibration_result_to_response(model: str, result: CalibrationResult) -> CalibrationResponse:
    return CalibrationResponse(
        model = model,
        gates = {name: _gate_calibration_response(gate) for name, gate in result.gates.items()},
        recall_floor = (
            _gate_calibration_response(result.recall_floor) if result.recall_floor is not None else None
        ),
        recall_floor_in_use = resolve_episodic_recall_floor(model, result.thresholds),
        profile_threshold = (
            _gate_calibration_response(result.profile_threshold)
            if result.profile_threshold is not None else None
        ),
        profile_threshold_in_use = resolve_profile_fact_threshold(model, result.thresholds),
        rag_floor = (
            _gate_calibration_response(result.rag_floor) if result.rag_floor is not None else None
        ),
        rag_floor_in_use = resolve_rag_floor(model, result.thresholds),
        gate_tiers = resolve_gate_tiers(model, result.thresholds),
    )


def _calibrate_and_persist(memory_manager: MemoryManager, embedding_model_name: str, embed_fn: Any) -> CalibrationResult:
    """
    Run calibrate_thresholds() against `embed_fn` and persist whatever
    cleanly calibrated (CalibrationResult.thresholds) to MemoryManager's
    embedding_model_thresholds table, replacing any prior row for this
    model — see set_calibrated_thresholds() for why this always writes the
    full row rather than only the newly-calibrated gates. Blocking (embeds
    the full ~60-utterance battery); callers run this via asyncio.to_thread.
    """
    result = calibrate_thresholds(embed_fn)
    memory_manager.set_calibrated_thresholds(
        embedding_model_name, result.thresholds, calibration_version=CALIBRATION_VERSION,
    )
    clean_gates = sorted(name for name in result.gates if name in result.thresholds)
    logger.info(
        "Calibration for %r: %d/%d gates cleanly calibrated (%s); recall floor %s, "
        "profile threshold %s, document cutoff %s.",
        embedding_model_name, len(clean_gates), len(result.gates), ", ".join(clean_gates) or "none",
        result.thresholds.get("episodic_recall_floor", "inconclusive"),
        result.thresholds.get("profile_fact_threshold", "inconclusive"),
        result.thresholds.get("rag_source_floor", "inconclusive"),
    )
    return result


def _needs_calibration(memory_manager: MemoryManager, embedding_model_name: str | None) -> bool:
    """
    True when `embedding_model_name` has either no persisted calibration row
    or a stale one — the trigger for automatic, zero-extra-clicks calibration
    whenever a model becomes active: at startup, on POST
    /settings/embedding-model, and on a runtime-backend switch
    (PLAN_semantic_gating_calibration.md §5). False for None (keyword-only —
    nothing to calibrate).

    Stale means the row's calibration_version is missing or older than
    threshold_calibration.CALIBRATION_VERSION: it predates something
    calibration now measures (a v19-era row has no profile_fact_threshold),
    so the model would otherwise run on the 0.45 default indefinitely.

    Models with hand-validated values calibrate too. Hand-validated values
    still win wherever they exist (resolve_gate_tiers(),
    resolve_episodic_recall_floor(), resolve_profile_fact_threshold()), so
    calibration only fills in what a model has no hand-validated value for —
    a model added to one table but not another can never fall through to a
    0.45 default it was never measured against.

    Deliberately does NOT re-trigger for a current-version row, even if
    everything came back degenerate that time — a row that exists still
    counts as "already attempted", distinct from "never attempted" or
    "attempted by an older calibration". Re-attempting a fully-degenerate
    model is what the manual Re-embed Memory re-trigger is for.
    """
    if embedding_model_name is None:
        return False
    if memory_manager.get_calibrated_thresholds(embedding_model_name) is None:
        return True
    version = memory_manager.get_calibration_version(embedding_model_name)
    return version is None or version < CALIBRATION_VERSION


def _calibrate_if_needed_at_startup(
    memory_manager: MemoryManager, embedding_model_name: str | None, embed_fn: Any,
) -> CalibrationResult | None:
    """
    Startup's half of "calibrate when a model becomes active": calibrate and
    persist the model active at startup when _needs_calibration() says so
    (never calibrated, or calibrated by an older CALIBRATION_VERSION), before
    lifespan() builds the controller. Returns the result, or None when
    nothing ran. Never raises — a failure is logged and startup continues on
    whatever thresholds are already stored. Blocking; run via
    asyncio.to_thread.
    """
    if embed_fn is None or not _needs_calibration(memory_manager, embedding_model_name):
        return None
    logger.info(
        "Startup: %r has no current calibration — calibrating.",
        embedding_model_name,
    )
    try:
        return _calibrate_and_persist(memory_manager, embedding_model_name, embed_fn)
    except Exception as exc:
        logger.warning("Startup calibration failed (non-fatal): %s", exc)
        return None


class EmbeddingModelResponse(BaseModel):
    """Response body for POST /settings/embedding-model."""
    backend:     str
    model:       str
    persisted:   bool
    active:      bool
    reachable:   bool
    error:       str | None = None
    calibration: CalibrationResponse | None = None


class MemoryStatsResponse(BaseModel):
    """Response body for GET /memory/stats."""
    db_path:          str
    db_size_kb:       float
    wiki_docs:        int
    raw_docs:         int
    conv_log_rows:    int
    cache_valid:      int
    cache_invalid:    int
    embeddings_pct:   float
    corpus_stale:     bool   # True when the wiki/raw corpus needs POST /memory/reembed
    chat_turns_stale: bool   # True when chat_turns needs POST /memory/reembed-chat-turns
    available:        bool   # False when MemoryManager is not initialised


class ReembedStoreCounts(BaseModel):
    """
    Per-store result for one store re-embedded by POST /memory/reembed.
    Re-embedding only fills rows with no vector for the active model
    (§16.26): `total` is how many needed one, `reembedded` how many got one,
    `already_current` how many already had one. `failed_ids` lists every
    row still without one after retries; non-empty means the store may
    still be stale, and the call can be re-run.
    """
    reembedded:      int
    total:           int
    already_current: int = 0
    failed_ids:      list[int] = []


class ReembedCorpusResponse(BaseModel):
    """
    Response body for POST /memory/reembed — the manual, explicitly-
    triggered re-embed of every embedded store (docs/architecture/
    16-runtime-backend-layer.md §16.4's confirmed embedding-provenance
    follow-up).

    The top-level `reembedded`/`total` are the wiki/raw corpus counts (kept
    at the top level so existing callers reading them are unaffected);
    `chat_turns` and `episodes` carry the other two stores' counts. They
    default to None only so the model stays constructible without them;
    the endpoint always fills both.

    `calibration` is populated whenever an embedding source is active —
    POST /memory/reembed always re-runs calibration as its second phase
    (PLAN_semantic_gating_calibration.md §5), regardless of whether this
    model was calibrated before; None only if there was no embed_fn to
    calibrate with (defensive — the endpoint itself already 409s in that
    case before reaching this response).
    """
    reembedded:      int
    total:           int
    already_current: int = 0
    model:           str | None
    failed_ids:      list[int] = []
    chat_turns:      ReembedStoreCounts | None = None
    episodes:    ReembedStoreCounts | None = None
    calibration: CalibrationResponse | None = None


class ReembedChatTurnsResponse(BaseModel):
    """
    Response body for POST /memory/reembed-chat-turns — the chat_turns
    counterpart to ReembedCorpusResponse/POST /memory/reembed. chat_turns
    can grow arbitrarily large under the "forever" eviction preset, so a
    detected embedding-model mismatch never re-embeds it automatically.
    """
    reembedded:      int
    total:           int
    already_current: int = 0
    model:           str | None
    failed_ids:      list[int] = []


class EpisodeItem(BaseModel):
    """A single episode record returned by GET /memory/episodes."""
    id:              int
    episode_type:    str
    subject:         str
    content:         str
    confidence:      float
    source:          str
    task_id:         str | None = None
    project_context: str | None = None
    status:          str
    created_at:      float
    last_accessed:   float | None = None
    # Schema v22 (PLAN_calendar.md §5): when a reminder's memory stops being
    # live. None = never expires.
    expires_at:      float | None = None

class EpisodesResponse(BaseModel):
    """Response body for GET /memory/episodes."""
    episodes: list[EpisodeItem]
    total:    int
    offset:   int
    limit:    int


class RelatedEpisodesResponse(BaseModel):
    """Response body for GET /memory/episodes/related."""
    episodes: list[EpisodeItem]


class EpisodeApprovalResponse(BaseModel):
    """
    Response body for POST /memory/episodes/{id}/approve and .../reject.

    updated=False (rather than a 404/409) means the id doesn't exist or
    wasn't in "pending" status (already resolved, or never staged) —
    kept idempotent and simple for a single-user local app.
    """
    episode_id: int
    status:     Literal["active", "retracted"]
    updated:    bool


class FileEntry(BaseModel):
    """Metadata for a single file in raw/, wiki/, or generated_files/."""
    name:     str    # stem without extension
    filename: str    # filename with extension, e.g. "my-doc.md"
    path:     str    # absolute path — passed as context.raw_path on ingest
    size:     int    # bytes
    modified: str    # ISO-8601 UTC timestamp
    type:     Literal["raw", "wiki", "generated"]


class FilesResponse(BaseModel):
    """Response body for GET /files/raw and GET /files/wiki."""
    files: list[FileEntry]


class FileContentResponse(BaseModel):
    """Response body for GET /files/content."""
    path:    str
    content: str


class FileDeleteResponse(BaseModel):
    """Response body for DELETE /files."""
    path:    str
    deleted: bool


class SaveGeneratedFileRequest(BaseModel):
    """Request body for POST /files/generated — e.g. a chat turn's "Save as"."""
    filename:  str
    extension: Literal["txt", "md"]
    content:   str


class NewsPreferencesResponse(BaseModel):
    """Response body for GET/PUT /news/preferences."""
    home_country: str
    local_query:  str | None = None
    topics:       list[str]      = Field(default_factory=list)
    topic_pool:   dict[str, str] = Field(default_factory=dict)  # key -> display label
    us_states:    list[str]      = Field(default_factory=list)  # the state picker's choices


class NewsPreferencesRequest(BaseModel):
    """Payload accepted by PUT /news/preferences."""
    home_country: str = Field(min_length=2, max_length=2)
    local_query:  str | None = None
    topics:       list[str]


class NewsBriefSection(BaseModel):
    """One section (World/National/Local, or one topic) of a Daily News Brief."""
    key:      str
    label:    str
    articles: list[dict[str, Any]] = Field(default_factory=list)
    error:    str | None = None


class NewsBriefPreviewResponse(BaseModel):
    """
    Response body for GET /news/brief/preview.

    Read-only — never triggers a NewsAPI call. `available=False` means no
    brief has been generated yet today (either never generated, or the
    cached one is from a previous day).
    """
    available:  bool
    brief_date: str | None = None
    sections:   list[NewsBriefSection] = Field(default_factory=list)


class NewsBriefOpenResponse(BaseModel):
    """Response body for POST /news/brief/open — always a fresh generation."""
    success: bool = True


class GithubWatchRepo(BaseModel):
    """
    One entry in the GitHub Watch Feed — either a repo the user has
    actually clicked "Watch" on in GitHub (source="watched") or a repo
    they've pinned for release-only tracking, independent of GitHub's
    Watch/subscriptions relationship (source="pinned").
    """
    key:             str
    label:           str
    repo_url:        str
    latest_release:  dict[str, Any] | None = None
    error:           str | None = None
    source:          Literal["watched", "pinned"] = "watched"


class GithubWatchPreviewResponse(BaseModel):
    """
    Response body for GET /github/watch/preview.

    Read-only — never calls GitHub. `available=False` means the watch feed
    has never been generated yet (unlike the news brief, there's no
    same-day staleness check — watched-repo releases aren't day-keyed).
    """
    available:    bool
    generated_at: float | None = None
    repos:        list[GithubWatchRepo] = Field(default_factory=list)


class GithubWatchOpenResponse(BaseModel):
    """Response body for POST /github/watch/refresh — always a fresh fetch."""
    success: bool = True


class PinnedGithubReposResponse(BaseModel):
    """Response body for GET/PUT /github/watch/pinned-repos."""
    repos: list[str] = Field(default_factory=list)


class PinnedGithubReposRequest(BaseModel):
    """
    Payload accepted by PUT /github/watch/pinned-repos — full-list
    replace, same semantics as PUT /news/preferences's topics field.
    """
    repos: list[str]


class HackerNewsStory(BaseModel):
    """One story's entry in the Hacker News Live Feed."""
    key:    str
    title:  str
    url:    str
    hn_url: str
    score:  int | None = None
    by:     str | None = None
    error:  str | None = None


class HackerNewsPreviewResponse(BaseModel):
    """
    Response body for GET /hacker-news/top/preview.

    Read-only — never calls Hacker News. `available=False` means the top-
    stories feed has never been generated yet (no same-day staleness check,
    same as GithubWatchPreviewResponse — top stories aren't day-keyed).
    """
    available:    bool
    generated_at: float | None = None
    stories:      list[HackerNewsStory] = Field(default_factory=list)


class HackerNewsOpenResponse(BaseModel):
    """Response body for POST /hacker-news/top/refresh — always a fresh fetch."""
    success: bool = True


class RetentionSettingsResponse(BaseModel):
    """
    Response body for GET/PUT /settings/retention.

    Two independent presets as of §20.12 (docs/architecture/
    16-runtime-backend-layer.md) — eviction_preset governs chat_turns only;
    episode_eviction_preset governs episodes only and always has a concrete
    value ("forever" by default, never null) since episodic memory doesn't
    inherit chat-history's TTL.
    """
    eviction_preset:         str | None = None
    episode_eviction_preset: str        = "forever"


class RetentionSettingsRequest(BaseModel):
    """
    Payload accepted by PUT /settings/retention. Both fields optional and
    independent — only the ones provided are updated; omitting one leaves
    its current stored value untouched rather than resetting it.
    """
    eviction_preset:         Literal["7d", "30d", "90d", "forever"] | None = None
    episode_eviction_preset: Literal["7d", "30d", "90d", "forever"] | None = None


class AssistantNameResponse(BaseModel):
    """Response body for GET/PUT /settings/assistant-name."""
    assistant_name: str


class AssistantNameRequest(BaseModel):
    """Payload accepted by PUT /settings/assistant-name."""
    assistant_name: str


class OllamaKeepAliveResponse(BaseModel):
    """Response body for GET/PUT /settings/ollama-keep-alive (§16.36)."""
    keep_alive: str          # one of `choices`; "off" = Ollama's own default (OLLAMA_KEEP_ALIVE, else 5m)
    choices:    list[str]
    applied_live: bool = False   # True when the active backend is Ollama and took the change now


class OllamaKeepAliveRequest(BaseModel):
    """Payload accepted by PUT /settings/ollama-keep-alive."""
    keep_alive: str


class WikipediaSettingsResponse(BaseModel):
    """Response body for GET/PUT /settings/wikipedia (§14.21.8)."""
    enabled: bool   # LOCALIST_WIKIPEDIA_ENABLED — master switch (default on)
    enrich:  bool   # LOCALIST_WIKIPEDIA_ENRICH — background summary on web searches (default off)


class WikipediaSettingsRequest(BaseModel):
    """Payload accepted by PUT /settings/wikipedia. Omitted fields are left as they are."""
    enabled: StrictBool | None = None   # strict: "yes"/1 are rejected, not coerced
    enrich:  StrictBool | None = None


class FollowupsSettings(BaseModel):
    """Body of GET/PUT /settings/followups (§7.42): LOCALIST_FOLLOWUPS."""
    mode: Literal["smart", "simple", "off"]


class ImageModelResponse(BaseModel):
    """Response body for GET/PUT /settings/image-model (§22.16, §22.19, §7)."""
    # Which engine describes images now: "omlx" while oMLX is the active
    # backend (its own chat model; the model lists are then empty), else
    # "ollama".
    engine:       Literal["omlx", "ollama"] = "ollama"
    # The saved choice: "" = automatic (a local vision model), "off", or a
    # model name.
    model:        str
    # The model an upload would be described with right now ("" = none,
    # Apple Vision only) — what "automatic" currently picks.
    resolved:     str
    # Vision-capable models Ollama serves, for the picker.
    local_models: list[str] = Field(default_factory=list)
    cloud_models: list[str] = Field(default_factory=list)
    models_error: str | None = None
    # Whether Apple Vision's on-device analysis is available on this Mac.
    apple_vision: bool


class ImageModelRequest(BaseModel):
    """Payload accepted by PUT /settings/image-model: "" (automatic),
    "off", or a vision model Ollama serves."""
    model: str


class OllamaHybridResponse(BaseModel):
    """Response body for GET/PUT /settings/ollama-hybrid (§16.37)."""
    enabled:      bool
    local_model:  str
    cloud_model:  str
    token_cap:    int
    cap_presets:  list[int]
    cap_min:      int
    cap_max:      int
    # True when the running chat runtime is the hybrid client — false while
    # another backend is active, or if the saved settings didn't build one.
    active:       bool
    applied_live: bool = False   # PUT only: the change took effect now
    # Chat models Ollama serves, for the two pickers (GET only; embedding-
    # only models left out). models_error is set when Ollama can't be read.
    local_models: list[str] = Field(default_factory=list)
    cloud_models: list[str] = Field(default_factory=list)
    models_error: str | None = None


class OllamaHybridRequest(BaseModel):
    """Payload accepted by PUT /settings/ollama-hybrid. Unset fields keep
    their saved value."""
    enabled:     bool | None = None
    local_model: str  | None = None
    cloud_model: str  | None = None
    token_cap:   int  | None = None


class PrefixCacheStatusResponse(BaseModel):
    """
    Response body for GET /settings/prefix-cache (§3.7e): how much of the
    shared system message (identity + persona) the active engine can reuse
    from its prompt cache, as measured by the last warm-up. available=False
    when no warm-up has run for the active controller (skipped, failed, or a
    backend that opts out, like OpenRouter).
    """
    available:     bool
    backend:       str | None = None
    granularity:   str | None = None   # "block" | "token" | "unknown"
    prefix_tokens: int | None = None
    block_size:    int | None = None
    full_blocks:   int | None = None
    cached_tokens: int | None = None
    measured:      bool = False        # True = engine-tokenized; False = estimate
    persona_ceiling_tokens: int | None = None


class ApiKeysStatusResponse(BaseModel):
    """Response body for GET/PUT /settings/api-keys — whether each key is
    configured, never the value itself. These are secrets and must never be
    echoed back to a client once set."""
    langsearch_api_key_set: bool
    brave_api_key_set:      bool
    newsapi_api_key_set:    bool
    github_token_set:       bool
    openrouter_api_key_set: bool = False


class ApiKeysUpdateRequest(BaseModel):
    """Payload accepted by PUT /settings/api-keys. A field left unset is
    untouched; an empty string clears that key."""
    langsearch_api_key: str | None = None
    brave_api_key:      str | None = None
    newsapi_api_key:    str | None = None
    github_token:       str | None = None
    openrouter_api_key: str | None = None


class ApiKeysUpdateResponse(ApiKeysStatusResponse):
    """Response body for PUT /settings/api-keys."""
    warning: str | None = None


class ChatTurnItem(BaseModel):
    """A single chat_turns record returned by GET /chat/history."""
    id:                 int
    task_id:            str
    role:               str
    content:            str
    sources:            list[dict[str, Any]] = Field(default_factory=list)
    status_message:     str | None = None
    metadata:           dict[str, Any]       = Field(default_factory=dict)
    conversation_id:    str
    conversation_title: str | None = None
    created_at:         float
    score:              float | None = None  # only set in mode="semantic" results


class ChatHistoryResponse(BaseModel):
    """Response body for GET /chat/history."""
    turns:  list[ChatTurnItem]
    total:  int
    offset: int
    limit:  int


class ConversationSummary(BaseModel):
    """One row per distinct conversation, for the sidebar list."""
    conversation_id:    str
    conversation_title: str | None = None
    last_created_at:    float
    first_created_at:   float


class ConversationListResponse(BaseModel):
    """Response body for GET /chat/history/conversations."""
    conversations: list[ConversationSummary]


class ConversationDeleteResponse(BaseModel):
    """Response body for DELETE /chat/history/conversations/{conversation_id}."""
    conversation_id: str
    turns_deleted:   int


class ApplyDiffRequest(BaseModel):
    """
    Payload accepted by POST /wiki/apply-diff.

    task_id identifies the chat turn whose persisted metadata.pending_diffs
    entry should be marked "applied" on success (see
    MemoryManager.mark_diff_applied()) — the round-tripped page_name/diff
    are what actually gets written; task_id only updates the durable
    review-then-apply UI state.
    """
    task_id:   str = Field(..., min_length=1)
    page_name: str = Field(..., min_length=1)
    diff:      str = Field(..., min_length=1)


class ApplyDiffResponse(BaseModel):
    """Response body for POST /wiki/apply-diff (success only — failures raise HTTPException)."""
    success:   bool = True
    page_name: str


class PinWikiPageRequest(BaseModel):
    """Payload accepted by POST /chat/pin-wiki-page."""
    stem: str = Field(..., min_length=1)


# ---------------------------------------------------------------------------
# Dependency helpers
# ---------------------------------------------------------------------------

def _require_controller() -> ControllerAgent:
    if _state.controller is None:
        raise HTTPException(status_code=503, detail="Controller not initialised.")
    return _state.controller


def _require_runtime() -> BaseRuntimeClient:
    if _state.runtime is None:
        raise HTTPException(status_code=503, detail="Runtime not initialised.")
    return _state.runtime


def _require_wiki_agent() -> WikiAgent:
    if _state.wiki_agent is None:
        raise HTTPException(status_code=503, detail="WikiAgent not initialised.")
    return _state.wiki_agent


def _require_memory_manager() -> MemoryManager:
    if _state.memory_manager is None:
        raise HTTPException(status_code=503, detail="MemoryManager not initialised.")
    return _state.memory_manager


# Moved to paths.py (2026-12-08) so localist-mcp resolves the wiki/raw/
# generated folders by the same rules; kept under this name for the other
# path settings below.
_resolve_configured_path = resolve_configured_path


def _enrich_context(context: dict[str, Any]) -> dict[str, Any]:
    """
    Merge app-level path defaults into the caller-supplied context dict.
    Caller-supplied values always win — this only fills gaps.
    """
    defaults: dict[str, Any] = {}

    if _state.wiki_dir:
        defaults["wiki_dir"] = str(_state.wiki_dir)
    if _state.raw_dir:
        defaults["raw_dir"] = str(_state.raw_dir)
    if _state.schema_path:
        defaults["schema_path"] = str(_state.schema_path)
    if _state.templates_dir:
        defaults["templates_dir"] = str(_state.templates_dir)
    if _state.settings:
        defaults["auto_apply"] = _state.settings.auto_apply

    return {**defaults, **context}


def _persist_chat_turn(
    role:               str,
    content:            str,
    task_id:            str,
    conversation_id:    str,
    sources:            list[dict[str, Any]] | None = None,
    status_message:     str | None = None,
    metadata:           dict[str, Any] | None = None,
    conversation_title: str | None = None,
) -> None:
    """
    Best-effort write of one chat turn to the chat_turns table.

    No-ops silently when no memory_manager is configured. Never raises —
    a chat_turns write failure must not break the actual task response,
    since the source of truth for an in-flight answer is the SSE stream /
    TaskResponse, not this table.

    Parameters
    ----------
    conversation_id :
        Groups turns by conversation. Required.
    conversation_title :
        Optional human-readable title for the conversation.
    """
    if _state.memory_manager is None:
        return
    try:
        _state.memory_manager.add_chat_turn(
            task_id            = task_id,
            role               = role,
            content            = content,
            conversation_id    = conversation_id,
            sources            = sources,
            status_message     = status_message,
            metadata           = metadata,
            conversation_title = conversation_title,
        )
    except Exception:
        logger.warning("Failed to persist chat turn (role=%s, task_id=%s).", role, task_id, exc_info=True)


def _user_turn_metadata(attachment_ids: list[str]) -> dict[str, Any] | None:
    """
    The user turn's metadata: {"attachments": [...]} for the images/PDFs sent
    with the message (chat_attachments.entries_for_turn drops unknown ids),
    or None when there are none. Never raises.
    """
    if not attachment_ids:
        return None
    try:
        entries = chat_attachments.entries_for_turn(attachment_ids)
    except Exception:
        logger.warning("Could not look up the message's attachments.", exc_info=True)
        return None
    return {"attachments": entries} if entries else None


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.post(
    "/task",
    response_model       = TaskResponse,
    summary              = "Submit a task (blocking)",
    response_description = "The completed task result.",
)
async def post_task(request: TaskRequest) -> TaskResponse:
    """
    Submit an instruction to the Localist multi-agent system.

    The call blocks until the full pipeline (plan → dispatch → synthesize)
    completes.  Use POST /task/stream to receive tokens incrementally.
    """
    controller = _require_controller()

    task_dict = {
        "task_id":     request.task_id,
        "instruction": request.instruction,
        "context":     {**_enrich_context(request.context), "conversation_id": request.conversation_id},
        "metadata":    request.metadata,
    }

    _persist_chat_turn(
        "user", request.instruction, request.task_id, request.conversation_id,
        metadata           = _user_turn_metadata(request.attachment_ids),
        conversation_title = request.conversation_title,
    )

    try:
        result: dict[str, Any] = await asyncio.to_thread(
            controller.handle_task, task_dict
        )
    except Exception as exc:
        logger.exception("Unhandled error in POST /task for task %s.", request.task_id)
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    _persist_chat_turn(
        "assistant", result.get("answer", ""), request.task_id, request.conversation_id,
        sources  = result.get("sources"),
        metadata = result.get("metadata"),
    )

    return TaskResponse(**result)


@app.post(
    "/task/stream",
    summary = "Submit a task and stream the synthesis answer (SSE)",
)
async def post_task_stream(request: TaskRequest) -> StreamingResponse:
    """
    Submit a task and receive the synthesis answer as a Server-Sent Events stream.

    Event format:

        data: {"type": "status",        "message": "Planning..."}
        data: {"type": "token",         "token": "The"}
        data: {"type": "sources",       "sources": [...]}
        data: {"type": "done",          "task_id": "...", "status": "complete"}
        data: {"type": "task_complete", "task_id": "..."}
        data: [DONE]

    'done' fires as soon as the visible answer is ready (may precede
    background memory writes by up to ~20-30s). 'task_complete' fires only
    after the full pipeline — including post-answer episodic/working-state
    hooks — has finished, and always precedes [DONE]. Clients that submit
    a new task while a prior one's background writes are still running can
    cause overlapping calls against a single-instance local model backend,
    so the client should gate the next submission on 'task_complete', not
    'done'.
    """
    controller = _require_controller()
    runtime    = _require_runtime()

    task_dict = {
        "task_id":     request.task_id,
        "instruction": request.instruction,
        "context":     {**_enrich_context(request.context), "conversation_id": request.conversation_id},
        "metadata":    request.metadata,
    }

    return StreamingResponse(
        _stream_task(
            controller, runtime, task_dict, request.task_id,
            request.conversation_id, request.conversation_title,
            attachment_ids = request.attachment_ids,
        ),
        media_type = "text/event-stream",
        headers    = {
            "Cache-Control":    "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


async def _recover_embedder_on_poll(embedder: BaseRuntimeClient, host_health: dict) -> None:
    """
    GET /health's hook for a chat-only backend whose local embedding host
    came up after Localist did (§16.32): once that host serves its pinned
    model and nothing is embedding yet (keyword-only), switch embeddings on
    and rebuild the controller — the embedding counterpart of
    _recover_chat_model_on_poll(). Takes _runtime_switch_lock only when there
    is something to do.
    """
    settings = _state.settings
    if settings is None or _state.active_embedding_backend is not None:
        return
    host = embedding_host_for(settings.runtime_backend)
    model = _resolve_embedding_model(settings, host)
    if not (model and host_health.get("reachable") and host_health.get("embed_model_found")):
        return

    async with _runtime_switch_lock:
        # A switch or embedding change may have landed while this waited.
        if _state.embedder_runtime is not embedder or _state.active_embedding_backend is not None:
            return
        memory_manager = _require_memory_manager()
        logger.info("Embedding host %s is now serving %r — enabling embeddings.", host.upper(), model)
        await _apply_embedding_source(memory_manager, embedder.embed, model, host)
        wiki_agent, _conversational_agent, controller = await asyncio.to_thread(
            _build_controller,
            settings, _require_runtime(), memory_manager, memory_manager.embed_fn,
            _PROJECT_ROOT, _state.templates_dir, _state.active_embedding_model_name,
        )
        _state.wiki_agent = wiki_agent
        _state.controller = controller


async def _recover_chat_model_on_poll(runtime: BaseRuntimeClient, health: dict) -> dict:
    """
    GET /health's hook into _recover_missing_chat_model(): covers a backend
    that only became reachable after startup (e.g. a new user who opened
    Localist before oMLX/Ollama), which lifespan()'s one-shot recovery
    missed. Returns the health dict to report — the rebuilt runtime's if a
    recovery was applied, otherwise `health` unchanged.

    Only takes _runtime_switch_lock when _plan_chat_model_recovery() says
    there is something to do, so the steady-state poll (healthy, or broken
    in a way only the user can fix) never contends with a real switch.
    """
    settings = _state.settings
    if (
        settings is None
        or not health.get("reachable")
        or health.get("chat_model_found")
        or _plan_chat_model_recovery(settings, settings.runtime_backend, health.get("models", [])) is None
    ):
        return health

    async with _runtime_switch_lock:
        # A switch or pin may have landed while this poll waited on the lock;
        # the next poll will see that runtime instead.
        if _state.runtime is not runtime:
            return health

        candidate_runtime, new_health = await asyncio.to_thread(
            _recover_missing_chat_model,
            settings, settings.runtime_backend, runtime, health,
            warn_if_unrecoverable=False,
        )
        if candidate_runtime is runtime:
            return health

        memory_manager = _require_memory_manager()
        # Same embedding-source rule as switch_runtime_backend(): a chat-model
        # change never re-derives embed_fn (§16.5).
        embed_fn = memory_manager.embed_fn
        embedding_model_name = _state.active_embedding_model_name

        wiki_agent, _conversational_agent, controller = await asyncio.to_thread(
            _build_controller,
            settings, candidate_runtime, memory_manager, embed_fn,
            _PROJECT_ROOT, _state.templates_dir, embedding_model_name,
        )

        _state.runtime    = candidate_runtime
        _state.wiki_agent = wiki_agent
        _state.controller = controller

    return new_health


@app.get(
    "/health",
    response_model = HealthResponse,
    summary        = "Runtime service health check",
)
async def get_health() -> HealthResponse:
    """
    Check whether the active runtime backend is reachable and the configured
    models are available.  Always returns HTTP 200.
    """
    runtime = _require_runtime()
    raw: dict[str, Any] = await asyncio.to_thread(runtime.health_check)
    raw = await _recover_chat_model_on_poll(runtime, raw)

    # Mirrors the embed_fn precedence lifespan() establishes at startup: the
    # runtime backend's own embed() is the only embedding source — active
    # when an embedding model is configured and the health check confirms
    # it's actually present, else MemoryManager runs keyword-only. When the
    # embedder was kept from another backend across a switch (§16.25), the
    # active client's own check says nothing about it; report it as in use.
    settings = _state.settings
    chat_backend = settings.runtime_backend if settings is not None else ""
    embedding_host = embedding_host_for(chat_backend) if chat_backend else ""

    # A chat-only backend's embeddings come from a separate local host
    # (§16.32): check that host too, recover once it's serving, and warn
    # while it isn't. Its embedder stands in for the chat runtime below.
    embedder = _state.embedder_runtime
    host_health: dict | None = None
    if embedder is not None:
        host_health = await asyncio.to_thread(embedder.health_check)
        await _recover_embedder_on_poll(embedder, host_health)
    embed_check = host_health if host_health is not None else raw

    embedding_model = (
        _resolve_embedding_model(settings, embedding_host) if settings is not None else ""
    )
    embedding_backend = _state.active_embedding_backend
    if embedding_backend is None:
        embed_available = False
    elif embedding_backend != embedding_host:
        embed_available = True
    else:
        embed_available = bool(embedding_model and embed_check.get("embed_model_found"))

    # Only warn when the local host is what's (supposed to be) embedding: an
    # embedder kept from another backend across a switch is still working.
    embedding_warning = (
        _embedding_host_warning(settings, embedding_host, host_health)
        if settings is not None and embedding_backend in (None, embedding_host) else None
    )

    active_embedding_model_name = _state.active_embedding_model_name
    calibrated_thresholds = _derive_calibrated_thresholds(_state.memory_manager, active_embedding_model_name)
    gate_tiers = resolve_gate_tiers(active_embedding_model_name, calibrated_thresholds)

    return HealthResponse(
        healthy           = bool(raw.get("reachable") and raw.get("chat_model_found")),
        reachable         = bool(raw.get("reachable", False)),
        backend           = settings.runtime_backend if settings is not None else "",
        base_url          = str(raw.get("base_url", "")),
        models            = raw.get("models", []),
        chat_model        = str(raw.get("chat_model") or ""),
        chat_model_found  = bool(raw.get("chat_model_found", False)),
        embed_model_found = embed_available,
        embedding_model   = embedding_model,
        error             = raw.get("error"),
        active_embedding_model_name = active_embedding_model_name,
        active_embedding_backend    = embedding_backend,
        gate_tiers                  = gate_tiers,
        embedding_host              = embedding_host,
        embedding_warning           = embedding_warning,
        runtime_key_info            = raw.get("key_info"),
        runtime_last_error          = raw.get("last_error"),
        hybrid                      = bool(raw.get("hybrid", False)),
        hybrid_cloud_model          = str(raw.get("cloud_model") or ""),
        hybrid_cloud_model_found    = bool(raw.get("cloud_model_found", False)),
        hybrid_token_cap            = raw.get("token_cap"),
    )


@app.get(
    "/agents",
    response_model = AgentsResponse,
    summary        = "List registered agents",
)
async def get_agents() -> AgentsResponse:
    """Return the names of all agents currently registered with the controller."""
    controller = _require_controller()
    return AgentsResponse(agents=list(controller._agents.keys()))


def _validate_backend_name(backend: str) -> str:
    """Normalize and reject an unknown backend name before anything is touched."""
    normalized = backend.strip().lower()
    if normalized not in available_backends():
        raise HTTPException(
            status_code = 422,
            detail      = (
                f"Unknown runtime backend: {backend!r}. "
                f"Supported backends: {', '.join(available_backends())}."
            ),
        )
    return normalized


def _require_settings() -> Settings:
    if _state.settings is None:
        raise HTTPException(status_code=503, detail="Settings not initialised.")
    return _state.settings


def _plan_embedding_for_switch(
    settings: Settings, backend: str, candidate_runtime: BaseRuntimeClient, health: dict,
) -> tuple[Any, str | None, str | None]:
    """
    Decide the embedding source for a switch to `backend`. Pure — no side
    effects. Returns (embed_fn, model_name, warning):

      - the target's resolved embedding model is served there ->
        (candidate_runtime.embed, model, None): the embedder follows the
        backend, so each backend uses its own pin;
      - otherwise -> (None, None, warning-or-None): keep the current
        embedder. §16.5's original rule, kept for this case so a switch to a
        backend with no usable embedding model never silently drops a
        working one. The warning is set only when a pin exists but isn't
        served.
    """
    model = _resolve_embedding_model(settings, backend)
    if model and health.get("embed_model_found"):
        return candidate_runtime.embed, model, None
    if not model:
        return None, None, None
    current = _state.active_embedding_model_name
    kept = (
        f"keeping {current!r} from {_state.active_embedding_backend}" if current
        else "staying keyword-only"
    )
    return None, None, (
        f"{backend} doesn't serve embedding model {model!r} — {kept}. "
        f"Pick an embedding model for {backend} in Settings."
    )


async def _apply_embedding_source(
    memory_manager: MemoryManager, embed_fn: Any, model_name: str | None, backend: str,
) -> "CalibrationResponse | None":
    """
    Commit a new embedding source: MemoryManager (whose provenance check
    re-embeds episodes in place and flags corpus/chat_turns stale on a model
    change), _state's active model/backend, and — for a model with no
    current calibration (_needs_calibration()) — calibration
    (PLAN_semantic_gating_calibration.md §5). Call under
    _runtime_switch_lock, before _build_controller, so the new Planner
    resolves the freshly-persisted thresholds.
    """
    await asyncio.to_thread(memory_manager.set_embedding_source, embed_fn, model_name)
    _state.active_embedding_model_name = model_name
    _state.active_embedding_backend    = backend if embed_fn is not None else None

    if embed_fn is None or not _needs_calibration(memory_manager, model_name):
        return None
    logger.info(
        "%r has no current calibration — calibrating before rebuilding "
        "the controller.", model_name,
    )
    result = await asyncio.to_thread(_calibrate_and_persist, memory_manager, model_name, embed_fn)
    return _calibration_result_to_response(model_name, result)


def _create_and_check_backend(settings: Settings, backend: str) -> tuple[BaseRuntimeClient, dict]:
    """Build a runtime client for `backend` and health-check it. Blocking — run via asyncio.to_thread."""
    chat_model = _resolve_chat_model(settings, backend)
    candidate_runtime = create_runtime(
        backend         = backend,
        chat_model      = chat_model,
        embedding_model = _resolve_embedding_model(settings, backend),
        omlx_url        = settings.omlx_url,
        ollama_url      = settings.ollama_url,
        ollama_keep_alive = settings.ollama_keep_alive,
        **_ollama_hybrid_kwargs(settings),
        request_timeout = settings.request_timeout,
        stream_timeout  = settings.stream_timeout,
    )
    return candidate_runtime, candidate_runtime.health_check()


def _create_and_check_embedding_candidate(
    settings: Settings, backend: str, embedding_model: str,
) -> tuple[BaseRuntimeClient, dict]:
    """
    Build a runtime client for `backend` with `embedding_model` set (instead
    of its resolved embedding model) and health-check it. Blocking — run via
    asyncio.to_thread. Mirrors _create_and_check_backend() above, but
    overrides embedding_model instead of backend — used by
    POST /settings/embedding-model to validate a candidate embedding model
    against the currently active backend before committing anything.
    """
    chat_model = _resolve_chat_model(settings, backend)
    candidate_runtime = create_runtime(
        backend         = backend,
        chat_model      = chat_model,
        embedding_model = embedding_model,
        omlx_url        = settings.omlx_url,
        ollama_url      = settings.ollama_url,
        ollama_keep_alive = settings.ollama_keep_alive,
        **_ollama_hybrid_kwargs(settings),
        request_timeout = settings.request_timeout,
        stream_timeout  = settings.stream_timeout,
    )
    return candidate_runtime, candidate_runtime.health_check()


# One engine in memory at a time (§16.41): after a switch, the previous
# backend's models are unloaded once it has finished what it was doing.
_UNLOAD_POLL_SECONDS:  float = 0.5
_UNLOAD_QUIET_SECONDS: float = 3.0    # quiet this long after being busy: a turn makes several calls
_UNLOAD_GIVE_UP_AFTER: float = 900.0  # then the engine's own idle timer has to do it

_unload_tasks: set[asyncio.Task[None]] = set()   # asyncio keeps only weak references


def _runs_local_models(runtime: Any) -> bool:
    """Whether a runtime client's backend loads models on this Mac."""
    return isinstance(runtime, (OMLXRuntimeClient, OllamaRuntimeClient, HybridOllamaRuntimeClient))


def _is_busy(runtime: Any, controller: Any) -> bool:
    """Whether a backend is still answering: a turn in progress, or a request
    oMLX is working on. Blocking."""
    return bool(getattr(controller, "active_turns", 0)) or getattr(runtime, "is_busy", lambda: False)()


def _unload_if_idle(settings: Settings, backend: str, runtime: Any, controller: Any) -> bool:
    """Unload a backend's models unless it is busy; False if it is. Blocking."""
    if _is_busy(runtime, controller):
        return False
    unloaded = runtime.unload_models(_models_to_unload(settings, backend, runtime))
    logger.info("Backend switch: %s unloaded %s.", backend, unloaded or "nothing (none loaded)")
    return True


def _schedule_unload(backend: str, runtime: Any, controller: Any, *, warm_up_after: bool) -> None:
    """Start _unload_previous_engine() in the background."""
    task = asyncio.create_task(
        _unload_previous_engine(backend, runtime, controller, warm_up_after=warm_up_after))
    _unload_tasks.add(task)
    task.add_done_callback(_unload_tasks.discard)


def _models_to_unload(settings: Settings, backend: str, runtime: Any) -> list[str]:
    """The models Localist itself uses on `backend`, which is no longer the
    active one: chat, embedding (unless embeddings still come from it,
    §16.25/§16.32) and, on Ollama, the image describer. Blocking."""
    models = list(runtime.local_chat_models)
    if _state.active_embedding_backend != backend:
        models.append(_resolve_embedding_model(settings, backend))
    if backend == "ollama":
        models.append(_image_describe_model(settings))
    return [m for m in dict.fromkeys(models) if m and not (backend == "ollama" and _is_cloud_model(m))]


async def _unload_previous_engine(
    backend: str, runtime: Any, controller: Any, *, warm_up_after: bool = False,
) -> None:
    """
    Unload the previous backend's models after a switch. Waits while it is
    still answering (oMLX would cut the reply off), and does nothing if the
    user has switched back. warm_up_after: the switch skipped the new
    controller's warm-up because of that wait, so run it now. Never raises.
    """
    settings = _require_settings()
    start    = time.monotonic()
    quiet_from: float | None = start - _UNLOAD_QUIET_SECONDS   # idle at the switch: no wait
    try:
        while settings.runtime_backend != backend:
            now = time.monotonic()
            if await asyncio.to_thread(_is_busy, runtime, controller):
                quiet_from = None
            elif quiet_from is None:
                quiet_from = now
            if quiet_from is not None and now - quiet_from >= _UNLOAD_QUIET_SECONDS:
                async with _runtime_switch_lock:   # no switch back while unloading
                    if settings.runtime_backend == backend:
                        return
                    if await asyncio.to_thread(_unload_if_idle, settings, backend, runtime, controller):
                        if warm_up_after:
                            await asyncio.to_thread(
                                _warm_up_controller, _state.controller, _state.runtime, _state.templates_dir)
                        return
                quiet_from = None   # busy again: keep waiting
            if now - start > _UNLOAD_GIVE_UP_AFTER:
                logger.warning("Unload after switch: %s is still busy — leaving its models loaded.", backend)
                return
            await asyncio.sleep(_UNLOAD_POLL_SECONDS)
    except Exception:
        logger.warning("Unload after switch failed for %s.", backend, exc_info=True)


@app.post(
    "/settings/runtime-backend",
    response_model = RuntimeBackendSwitchResponse,
    summary        = "Live-switch the active runtime backend",
)
async def switch_runtime_backend(request: RuntimeBackendSwitchRequest) -> RuntimeBackendSwitchResponse:
    """
    Live-switch the active runtime backend. The target backend must answer
    health_check() successfully before anything is mutated — an unreachable
    target leaves the current backend running untouched.

    An optional chat_model on the request pins that backend's chat model as
    a side effect (persisted Settings field + .env), independent of whether
    the switch itself succeeds.
    """
    backend  = _validate_backend_name(request.backend)
    settings = _require_settings()

    if request.chat_model:
        setattr(settings, _CHAT_MODEL_SETTINGS_FIELD[backend], request.chat_model)
        _write_env_var(_PROJECT_ROOT, _CHAT_MODEL_ENV_KEY[backend], request.chat_model)

    async with _runtime_switch_lock:
        candidate_runtime, health = await asyncio.to_thread(
            _create_and_check_backend, settings, backend,
        )

        if not health.get("reachable"):
            raise HTTPException(
                status_code = 502,
                detail      = (
                    f"Runtime backend {backend!r} is not reachable at "
                    f"{health.get('base_url')!r}"
                    + (f" ({health['error']})" if health.get("error") else "")
                    + " — current backend left untouched."
                ),
            )

        candidate_runtime, health = await asyncio.to_thread(
            _recover_missing_chat_model,
            settings, backend, candidate_runtime, health,
        )
        chat_model = _resolve_chat_model(settings, backend)

        memory_manager = _require_memory_manager()
        # The embedder follows the target's embedding host — the target
        # itself, or the local fallback for a chat-only target (§16.32) —
        # when that host serves its own embedding pin; otherwise the current
        # one is kept, never silently dropped (§16.25, revising §16.5's
        # never-re-derive rule).
        embed_host, embed_runtime, embed_health, embedder_runtime = await asyncio.to_thread(
            _resolve_embedding_host, settings, backend, candidate_runtime, health,
        )
        new_embed_fn, new_embedding_model, embedding_warning = _plan_embedding_for_switch(
            settings, embed_host, embed_runtime, embed_health,
        )
        if embedder_runtime is not None:
            # A local host that's down, unpinned, or missing its model is
            # named plainly ("Ollama isn't running"), rather than as "doesn't
            # serve" or not at all.
            embedding_warning = (
                _embedding_host_warning(settings, embed_host, embed_health) or embedding_warning
            )
        calibration: CalibrationResponse | None = None
        if new_embed_fn is not None:
            calibration = await _apply_embedding_source(
                memory_manager, new_embed_fn, new_embedding_model, embed_host,
            )
        elif embedding_warning:
            logger.warning("switch_runtime_backend: %s", embedding_warning)
        # Read fresh from _state, not captured once — same "always resolve
        # from _state at request time" rule as _state.runtime.
        embed_fn = memory_manager.embed_fn
        embedding_model_name = _state.active_embedding_model_name

        # The controller's warm-up loads the new model, so the old one goes
        # first. If the old backend is mid-reply, both wait (§16.41).
        previous  = (settings.runtime_backend, _state.runtime, _state.controller)
        switching = previous[0] != backend and _runs_local_models(previous[1])
        warm_now  = not switching or await asyncio.to_thread(
            _unload_if_idle, settings, *previous,
        )

        wiki_agent, _conversational_agent, controller = await asyncio.to_thread(
            _build_controller,
            settings, candidate_runtime, memory_manager, embed_fn,
            _PROJECT_ROOT, _state.templates_dir, embedding_model_name,
            warm_up = warm_now,
        )

        _state.runtime    = candidate_runtime
        _state.wiki_agent = wiki_agent
        _state.controller = controller
        _state.embedder_runtime = embedder_runtime
        settings.runtime_backend = backend
        if switching:
            # Also after an unload above: a message sent during the switch
            # may have loaded the old model again.
            _schedule_unload(*previous, warm_up_after=not warm_now)

        persisted: bool = True
        warning:   str | None = None
        try:
            _write_env_var(_PROJECT_ROOT, "LOCALIST_RUNTIME_BACKEND", backend)
        except OSError as exc:
            persisted = False
            warning = (
                f"Runtime switched to {backend!r} in-process, but writing .env failed "
                f"({exc}) — it will revert to the previous backend on next restart."
            )

    return RuntimeBackendSwitchResponse(
        backend          = backend,
        chat_model       = chat_model,
        persisted        = persisted,
        reachable        = bool(health.get("reachable", False)),
        base_url         = str(health.get("base_url", "")),
        models           = health.get("models", []),
        chat_model_found = bool(health.get("chat_model_found", False)),
        embedding_model   = embedding_model_name,
        embedding_backend = _state.active_embedding_backend,
        embedding_warning = embedding_warning,
        calibration       = calibration,
        error            = health.get("error"),
        warning          = warning,
    )


@app.get(
    "/settings/runtime-backend/{backend}/models",
    response_model = RuntimeBackendModelsResponse,
    summary        = "List models available on a runtime backend without switching to it",
)
async def get_runtime_backend_models(
    backend: str, free_only: bool = False,
) -> RuntimeBackendModelsResponse:
    """
    Build a throwaway client for `backend`, health-check it, and return its
    reported models. Never touches _state — not even a read — so this is
    safe to call for the currently-inactive backend(s) as a "what's
    available there" lookup.

    A backend with a catalog of its own (OpenRouter's list_models(), §16.34)
    returns that instead of the health check's model list, with details per
    model; `free_only` narrows it to free models. Ignored elsewhere.
    """
    normalized = _validate_backend_name(backend)
    settings   = _require_settings()

    candidate_runtime, health = await asyncio.to_thread(
        _create_and_check_backend, settings, normalized,
    )

    models: list[str] = health.get("models", [])
    details: list[dict[str, Any]] = []
    error = health.get("error")
    # Looked up on the class, so only a client that really defines a catalog
    # matches (never a test double that answers every attribute).
    list_models = (
        getattr(candidate_runtime, "list_models")
        if callable(getattr(type(candidate_runtime), "list_models", None)) else None
    )
    if list_models is not None and health.get("reachable"):
        try:
            details = await asyncio.to_thread(list_models, free_only)
            models = [m["id"] for m in details]
        except RuntimeError as exc:
            error = str(exc)

    return RuntimeBackendModelsResponse(
        reachable         = bool(health.get("reachable", False)),
        base_url          = str(health.get("base_url", "")),
        models            = models,
        chat_model        = str(health.get("chat_model") or ""),
        chat_model_source = _chat_model_source(settings, normalized),
        chat_model_found  = bool(health.get("chat_model_found", False)),
        error             = error,
        model_details     = details,
    )


async def _rebuild_active_controller(
    settings: Settings, backend: str, unreachable_detail: str,
) -> dict:
    """
    Rebuild the runtime client and controller for the active `backend` from
    the current settings and swap them in, under _runtime_switch_lock.
    Raises HTTP 502 (unreachable_detail, formatted with {base_url}) without
    swapping when the backend isn't reachable. Returns the health dict.
    Used by the chat-model pin and Ollama hybrid settings endpoints.
    """
    async with _runtime_switch_lock:
        candidate_runtime, health = await asyncio.to_thread(
            _create_and_check_backend, settings, backend,
        )

        if not health.get("reachable"):
            raise HTTPException(
                status_code = 502,
                detail      = unreachable_detail.format(base_url=health.get("base_url")),
            )

        memory_manager = _require_memory_manager()
        # Deliberately NOT re-derived from candidate_runtime — a chat-backend switch changes
        # inference only, never the embedding source. Re-coupling this would risk silently
        # dropping a working embedder when switching to a backend that doesn't wire embeddings
        # (oMLX today, per §16.4's open gap), even though nothing about embeddings was supposed
        # to change. See docs/architecture/16-runtime-backend-layer.md §16.5.
        embed_fn = memory_manager.embed_fn
        # Read fresh from _state, not captured once — the embedding source
        # itself isn't re-derived here either (see comment above), but this
        # follows the same "always resolve from _state at request time" rule
        # as _state.runtime, in case that ever changes.
        embedding_model_name = _state.active_embedding_model_name

        wiki_agent, _conversational_agent, controller = await asyncio.to_thread(
            _build_controller,
            settings, candidate_runtime, memory_manager, embed_fn,
            _PROJECT_ROOT, _state.templates_dir, embedding_model_name,
        )

        _state.runtime    = candidate_runtime
        _state.wiki_agent = wiki_agent
        _state.controller = controller
    return health


@app.post(
    "/settings/runtime-backend/{backend}/chat-model",
    response_model = ChatModelPinResponse,
    summary        = "Pin a chat model for a specific runtime backend",
)
async def set_runtime_backend_chat_model(
    backend: str, request: ChatModelPinRequest,
) -> ChatModelPinResponse:
    """
    Persist a chat-model pin for `backend`. Always writes the Settings field
    and .env, regardless of which backend is currently active. If `backend`
    is the active backend, also live-rebuilds the controller against it so
    the pin takes effect immediately rather than only on the next switch.
    """
    normalized = _validate_backend_name(backend)
    settings   = _require_settings()

    setattr(settings, _CHAT_MODEL_SETTINGS_FIELD[normalized], request.chat_model)
    _write_env_var(_PROJECT_ROOT, _CHAT_MODEL_ENV_KEY[normalized], request.chat_model)

    applied_live = False
    if normalized == settings.runtime_backend.strip().lower():
        await _rebuild_active_controller(
            settings, normalized,
            f"Chat model pin saved for {normalized!r}, but it is not reachable "
            "at {base_url!r} — live rebuild skipped.",
        )
        applied_live = True

    return ChatModelPinResponse(
        backend      = normalized,
        chat_model   = request.chat_model,
        persisted    = True,
        applied_live = applied_live,
    )


@app.post(
    "/settings/embedding-model",
    response_model = EmbeddingModelResponse,
    summary        = "Set (or clear) the active runtime backend's embedding model",
)
async def set_embedding_model(request: EmbeddingModelRequest) -> EmbeddingModelResponse:
    """
    Configure MemoryManager's embedding source to use the active runtime
    backend's embed() with `model` — tier 1 of _configure_embedding_source()'s
    two-tier precedence (docs/architecture/16-runtime-backend-layer.md
    §16.4). An empty model clears the runtime-backend embedding tier,
    falling back to keyword-only — mirrors what an unset
    LOCALIST_EMBEDDING_MODEL does at startup.

    Works for either backend: both runtime clients take a configured
    embedding model and report embed_model_found from their model list
    (oMLX was refused with a 409 until §16.27, a leftover from when
    runtime_factory._make_omlx() dropped the embedding model).

    Health-checks the candidate model against the currently active backend
    before committing anything — an unreachable backend or a model it
    doesn't report leaves the existing embedding source untouched.
    Rebuilds the controller under the same lock a runtime-backend switch
    uses, so _state.runtime/.wiki_agent/.controller/MemoryManager.embed_fn
    all move together and GET /health's embed_model_found reflects the
    change immediately — even though the chat backend/model themselves are
    unchanged by this endpoint.
    """
    settings       = _require_settings()
    memory_manager = _require_memory_manager()
    chat_backend   = settings.runtime_backend.strip().lower()
    # The embedding host's pin is what's being set: the chat backend itself,
    # or the local fallback when the chat backend can't embed (§16.32). In
    # the latter case the candidate is an embed-only client and the chat
    # runtime is left as it is.
    backend        = embedding_host_for(chat_backend)
    separate_host  = backend != chat_backend
    model          = request.model.strip()

    async with _runtime_switch_lock:
        if separate_host:
            candidate_runtime, health = await asyncio.to_thread(
                _create_and_check_embedder, settings, backend, model,
            )
        else:
            candidate_runtime, health = await asyncio.to_thread(
                _create_and_check_embedding_candidate, settings, backend, model,
            )

        if not health.get("reachable"):
            raise HTTPException(
                status_code = 502,
                detail      = (
                    f"Backend {backend!r} is not reachable at "
                    f"{health.get('base_url')!r} — embedding model not changed."
                ),
            )
        if model and not health.get("embed_model_found"):
            raise HTTPException(
                status_code = 422,
                detail      = (
                    f"Model {model!r} not found on {backend!r} (available: "
                    f"{', '.join(health.get('models', [])) or 'none reported'}) — "
                    f"embedding model not changed."
                ),
            )

        # An explicit choice sets this backend's own pin (empty = none, not
        # "fall back to the legacy global") and retires the legacy global,
        # so it can't carry this model ID into the other backend (§16.25).
        setattr(settings, _EMBEDDING_MODEL_SETTINGS_FIELD[backend], model)
        legacy_retired = bool(settings.embedding_model)
        settings.embedding_model = ""
        # Tier 1 (runtime-backend embed) engaged only when a model is given;
        # clearing it drops straight to keyword-only — no second embedding
        # tier left to fall back to.
        embed_fn = candidate_runtime.embed if model else None

        embedding_model_name = _derive_active_embedding_model_name(settings, embed_fn, backend)
        calibration = await _apply_embedding_source(
            memory_manager, embed_fn, embedding_model_name, backend,
        )

        chat_runtime = _require_runtime() if separate_host else candidate_runtime
        wiki_agent, _conversational_agent, controller = await asyncio.to_thread(
            _build_controller,
            settings, chat_runtime, memory_manager, embed_fn,
            _PROJECT_ROOT, _state.templates_dir, embedding_model_name,
        )

        _state.runtime    = chat_runtime
        _state.wiki_agent = wiki_agent
        _state.controller = controller
        if separate_host:
            _state.embedder_runtime = candidate_runtime

        persisted: bool = True
        error: str | None = None
        try:
            _write_env_var(_PROJECT_ROOT, _EMBEDDING_MODEL_ENV_KEY[backend], model)
            if legacy_retired:
                _write_env_var(_PROJECT_ROOT, "LOCALIST_EMBEDDING_MODEL", "")
        except OSError as exc:
            persisted = False
            error = (
                f"Embedding model switched in-process, but writing .env failed "
                f"({exc}) — it will revert to the previous value on next restart."
            )

    return EmbeddingModelResponse(
        backend     = backend,
        model       = model,
        persisted   = persisted,
        active      = bool(embed_fn),
        reachable   = True,
        error       = error,
        calibration = calibration,
    )


@app.get(
    "/memory/stats",
    response_model = MemoryStatsResponse,
    summary        = "MemoryManager statistics",
)
async def get_memory_stats() -> MemoryStatsResponse:
    """
    Return MemoryManager statistics.

    Always HTTP 200.  When the MemoryManager is not initialised (e.g. startup
    failure), all numeric fields are 0 and ``available`` is False.
    """
    mm = _state.memory_manager
    if mm is None:
        return MemoryStatsResponse(
            db_path        = "",
            db_size_kb     = 0.0,
            wiki_docs      = 0,
            raw_docs       = 0,
            conv_log_rows  = 0,
            cache_valid    = 0,
            cache_invalid  = 0,
            embeddings_pct = 0.0,
            corpus_stale   = False,
            chat_turns_stale = False,
            available      = False,
        )

    raw: dict[str, Any] = await asyncio.to_thread(mm.stats)
    return MemoryStatsResponse(
        db_path        = raw["db_path"],
        db_size_kb     = raw["db_size_kb"],
        wiki_docs      = raw["wiki_docs"],
        raw_docs       = raw["raw_docs"],
        conv_log_rows  = raw["conv_log_rows"],
        cache_valid    = raw["cache_valid"],
        cache_invalid  = raw["cache_invalid"],
        embeddings_pct = raw["embeddings_pct"],
        corpus_stale   = mm._corpus_stale,
        chat_turns_stale = mm._chat_turns_stale,
        available      = True,
    )


@app.post(
    "/memory/reembed",
    response_model = ReembedCorpusResponse,
    summary        = "Manually re-embed every embedded store with the active embedding model",
)
async def reembed_corpus() -> ReembedCorpusResponse:
    """
    Explicit, manually-triggered re-embed of all three embedded stores —
    the wiki/raw corpus, chat_turns, and episodes, in that order
    (docs/architecture/16-runtime-backend-layer.md §16.4). Wiki/raw corpora
    and chat history can be arbitrarily large, so a detected embedding-model
    mismatch never re-embeds them automatically; call this after switching
    embedding models to clear MemoryManager's corpus_stale and
    chat_turns_stale flags and restore embedding-based retrieval for both.
    Episodes are already auto-corrected at startup, but are re-run here too
    so a partially failed startup re-embed doesn't wait for the next boot.

    Previously this re-embedded only the corpus, while the Settings UI's
    one re-embed button was its only caller — chat_turns stayed on the old
    model's vectors (stale, keyword-only) after every embedding switch,
    since nothing in the UI called POST /memory/reembed-chat-turns. That
    endpoint stays for direct callers.

    Idempotent — safe to call whether or not any store is currently
    flagged stale (a "just refresh it" operation).

    Second phase (PLAN_semantic_gating_calibration.md §5): after the corpus
    re-embed completes, ALWAYS re-runs semantic-gating threshold calibration
    for the active model too — the user's own framing for this endpoint is
    "fix things after switching embedding models," and unlike POST
    /settings/embedding-model's first-time-only auto-calibration, this is
    the explicit, cheaply-re-runnable path for a model that calibrated
    degenerate before, or after the calibration battery/methodology itself
    improves. Rebuilds the controller afterward, same as a live
    embedding-model switch, so the new thresholds take effect immediately
    rather than waiting for the next restart.
    """
    mm = _state.memory_manager
    if mm is None:
        raise HTTPException(status_code=503, detail="MemoryManager not initialised.")
    if mm.embed_fn is None:
        raise HTTPException(
            status_code = 409,
            detail      = "No embedding source configured — nothing to re-embed with.",
        )

    result     = await asyncio.to_thread(mm.reembed_corpus)
    chat_turns = await asyncio.to_thread(mm.reembed_chat_turns)
    episodes   = await asyncio.to_thread(mm.reembed_episodes)

    calibration: CalibrationResponse | None = None
    embedding_model_name = _state.active_embedding_model_name
    if embedding_model_name is not None:
        async with _runtime_switch_lock:
            calibration_result = await asyncio.to_thread(
                _calibrate_and_persist, mm, embedding_model_name, mm.embed_fn,
            )
            calibration = _calibration_result_to_response(embedding_model_name, calibration_result)

            settings = _require_settings()
            runtime  = _require_runtime()
            wiki_agent, _conversational_agent, controller = await asyncio.to_thread(
                _build_controller,
                settings, runtime, mm, mm.embed_fn,
                _PROJECT_ROOT, _state.templates_dir, embedding_model_name,
            )
            _state.wiki_agent = wiki_agent
            _state.controller = controller

    return ReembedCorpusResponse(
        calibration = calibration,
        chat_turns  = ReembedStoreCounts(
            reembedded=chat_turns["reembedded"], total=chat_turns["total"],
            already_current=chat_turns["already_current"],
            failed_ids=chat_turns["failed_ids"],
        ),
        episodes    = ReembedStoreCounts(
            reembedded=episodes["reembedded"], total=episodes["total"],
            already_current=episodes["already_current"],
            failed_ids=episodes["failed_ids"],
        ),
        **result,
    )


@app.post(
    "/memory/reembed-chat-turns",
    response_model = ReembedChatTurnsResponse,
    summary        = "Manually re-embed chat_turns with the active embedding model",
)
async def reembed_chat_turns() -> ReembedChatTurnsResponse:
    """
    Explicit, manually-triggered chat_turns re-embed — the chat_turns
    counterpart to POST /memory/reembed. chat_turns can grow arbitrarily
    large (the "forever" eviction preset), so unlike episodes a detected
    embedding-model mismatch never triggers this automatically; call it
    after switching embedding models to clear MemoryManager's
    chat_turns_stale flag and restore embedding-based search in
    GET /chat/history?mode=semantic.

    Idempotent — safe to call whether or not chat_turns is currently
    flagged stale (a "just refresh it" operation).
    """
    mm = _state.memory_manager
    if mm is None:
        raise HTTPException(status_code=503, detail="MemoryManager not initialised.")
    if mm.embed_fn is None:
        raise HTTPException(
            status_code = 409,
            detail      = "No embedding source configured — nothing to re-embed with.",
        )

    result = await asyncio.to_thread(mm.reembed_chat_turns)
    return ReembedChatTurnsResponse(**result)


@app.get(
    "/memory/episodes",
    response_model = EpisodesResponse,
    summary        = "List stored episodes",
)
async def get_memory_episodes(
    status:          str      = "active",
    project_context: str | None = None,
    episode_type:    str | None = None,
    task_id:         str | None = None,
    limit:           int      = 50,
    offset:          int      = 0,
) -> EpisodesResponse:
    """
    Return a paginated list of episodes from the episodic memory store.

    Query parameters
    ----------------
    status          : "active" (default) | "pending" | "superseded" |
                      "retracted" | "expired" | "all". "pending" surfaces episodes
                      staged by the episodic_write_approval gate awaiting
                      POST /memory/episodes/{id}/approve or .../reject.
                      "expired" is reminder memories past their expires_at
                      (PLAN_calendar.md §5), including active rows the
                      startup sweep hasn't marked yet.
    project_context : filter by project context string
    episode_type    : filter by episode type
    task_id         : filter by originating task_id — the Episode Browsing
                      UI's per-turn "related memory" overlay uses this.
    limit           : max results (default 50, max 200)
    offset          : pagination offset (default 0)
    """
    mm = _state.memory_manager
    if mm is None:
        return EpisodesResponse(episodes=[], total=0, offset=offset, limit=limit)

    rows: list[dict] = await asyncio.to_thread(
        mm.list_episodes,
        status          = status,
        project_context = project_context,
        episode_type    = episode_type,
        task_id         = task_id,
        limit           = limit,
        offset          = offset,
    )
    # Total is the full matching-row count (mm.count_episodes()), not
    # len(rows) — the latter is silently capped by `limit` and would make
    # e.g. ?status=pending&limit=1 (used for a pending-count badge) always
    # report 0 or 1 regardless of how many pending episodes actually exist.
    total: int = await asyncio.to_thread(
        mm.count_episodes,
        status          = status,
        project_context = project_context,
        episode_type    = episode_type,
        task_id         = task_id,
    )

    return EpisodesResponse(
        episodes = [EpisodeItem(**row) for row in rows],
        total    = total,
        offset   = offset,
        limit    = limit,
    )


@app.get(
    "/memory/episodes/related",
    response_model = RelatedEpisodesResponse,
    summary        = "Find episodes semantically related to a chat turn",
)
async def get_related_episodes(
    content: str,
    task_id: str | None = None,
    limit:   int = 5,
) -> RelatedEpisodesResponse:
    """
    Mode 3 (semantic similarity, §2.6) lookup backing the Episode Browsing
    UI's "Related Memory" panel (EpisodeAnnotations.svelte). Replaces the
    old task_id exact-match query — episodes are sparse by design (§2.1),
    so most selected turns have zero same-task_id episodes and the old
    query read as "no related memory" for the common case.

    `content` is the selected chat turn's own content, scored against every
    active episode via EpisodicMemoryReader.by_similarity() — real cosine
    similarity where an embedding exists, keyword/Jaccard fallback
    otherwise, exactly as Mode 3 already behaves elsewhere. `task_id`, when
    supplied, excludes episodes written from that exact turn: they were
    extracted from this very content, so are trivially "related" and were
    already what the old query surfaced — the case this fixes is
    everything else.

    min_score=0.45 mirrors the same Mode 3 threshold controller_agent.py
    uses for episodic recall during a live turn (_execute_plan's Step 5).
    """
    mm = _state.memory_manager
    if mm is None:
        return RelatedEpisodesResponse(episodes=[])

    reader = EpisodicMemoryReader(db_path=mm._db_path, embed_fn=mm.embed_fn)
    records = await asyncio.to_thread(
        reader.by_similarity,
        content,
        top_n           = limit,
        min_score       = 0.45,
        exclude_task_id = task_id,
    )

    return RelatedEpisodesResponse(
        episodes = [EpisodeItem(**asdict(record)) for record in records],
    )


@app.post(
    "/memory/episodes/{episode_id}/approve",
    response_model = EpisodeApprovalResponse,
    summary        = "Approve a pending episode (write-approval gate)",
)
async def approve_memory_episode(episode_id: int) -> EpisodeApprovalResponse:
    """
    Transition a pending episode to active — the "yes" path of the
    episodic_write_approval gate. Once active, the episode is eligible for
    by_recency()/by_similarity() and appears in MEMORY.md immediately.
    Also retriggers the Phase B graph hook (memory-graph-inference-plan
    §8.9), which the implicit-extraction post-response hook deliberately
    skipped while the episode was pending — see
    ControllerAgent._write_episode_graph_node()'s docstring for why a
    pending episode gets no graph node until this point.

    Idempotent: approving an id that's already active/retracted, or that
    doesn't exist, returns updated=False rather than an error.
    """
    mm = _state.memory_manager
    if mm is None:
        raise HTTPException(status_code=503, detail="MemoryManager not initialised.")

    writer = EpisodicMemoryWriter(
        db_path=getattr(mm, "_db_path", None), memory_md_path=_memory_md_path(),
    )
    count = await asyncio.to_thread(writer.approve, episode_id)
    if count > 0:
        subject = await asyncio.to_thread(writer.get_episode_subject, episode_id)
        controller = _state.controller
        if controller is not None and subject is not None:
            # Reaches into ControllerAgent's private hook — same precedent
            # as GET /agents reading controller._agents directly elsewhere
            # in this file. Best-effort and self-contained: the hook
            # catches and logs its own exceptions, so a broken graph write
            # can never fail this endpoint or leave the approval half-done.
            await asyncio.to_thread(
                controller._write_episode_graph_node, episode_id, subject,
            )
    return EpisodeApprovalResponse(
        episode_id = episode_id,
        status     = "active",
        updated    = count > 0,
    )


@app.post(
    "/memory/episodes/{episode_id}/reject",
    response_model = EpisodeApprovalResponse,
    summary        = "Reject a pending episode (write-approval gate)",
)
async def reject_memory_episode(episode_id: int) -> EpisodeApprovalResponse:
    """
    Transition a pending episode to retracted — the "no" path of the
    episodic_write_approval gate. A rejected episode never becomes live
    memory.

    Idempotent: rejecting an id that's already active/retracted, or that
    doesn't exist, returns updated=False rather than an error.
    """
    mm = _state.memory_manager
    if mm is None:
        raise HTTPException(status_code=503, detail="MemoryManager not initialised.")

    writer = EpisodicMemoryWriter(
        db_path=getattr(mm, "_db_path", None), memory_md_path=_memory_md_path(),
    )
    count = await asyncio.to_thread(writer.reject, episode_id)
    return EpisodeApprovalResponse(
        episode_id = episode_id,
        status     = "retracted",
        updated    = count > 0,
    )


@app.post(
    "/memory/episodes/{episode_id}/reactivate",
    response_model = EpisodeApprovalResponse,
    summary        = "Reactivate a retracted episode",
)
async def reactivate_memory_episode(episode_id: int) -> EpisodeApprovalResponse:
    """
    Transition a retracted episode back to active — the reversal path for
    retract()/retract_by_id()/reject() and the global-retention TTL sweep
    (MemoryManager.sweep_expired_memory()), all of which land a row at
    status='retracted'. If a different episode is currently active for the
    same (subject, episode_type), that row is superseded first — see
    EpisodicMemoryWriter.reactivate()'s docstring for why this differs from
    approve(), which does not resolve that edge case. Also retriggers the
    Phase B graph hook, same as approve() — safe to call unconditionally
    since it's an upsert.

    Idempotent: reactivating an id that's already active/pending, or that
    doesn't exist, returns updated=False rather than an error.
    """
    mm = _state.memory_manager
    if mm is None:
        raise HTTPException(status_code=503, detail="MemoryManager not initialised.")

    writer = EpisodicMemoryWriter(
        db_path=getattr(mm, "_db_path", None), memory_md_path=_memory_md_path(),
    )
    count = await asyncio.to_thread(writer.reactivate, episode_id)
    if count > 0:
        subject = await asyncio.to_thread(writer.get_episode_subject, episode_id)
        controller = _state.controller
        if controller is not None and subject is not None:
            await asyncio.to_thread(
                controller._write_episode_graph_node, episode_id, subject,
            )
    return EpisodeApprovalResponse(
        episode_id = episode_id,
        status     = "active",
        updated    = count > 0,
    )


# ---------------------------------------------------------------------------
# File management endpoints
# ---------------------------------------------------------------------------

def _file_entry(p: "Path", type: Literal["raw", "wiki", "generated"]) -> FileEntry:
    """Build a FileEntry from a Path."""
    stat = p.stat()
    return FileEntry(
        name     = p.stem,
        filename = p.name,
        path     = str(p.resolve()),
        size     = stat.st_size,
        modified = datetime.datetime.fromtimestamp(
            stat.st_mtime, tz=datetime.timezone.utc
        ).isoformat(),
        type     = type,
    )


_FILENAME_SANITIZE_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _sanitize_filename_stem(raw: str) -> str:
    """
    Turn arbitrary user input (e.g. a "Save as" filename field) into a safe
    generated_files/ filename stem: whitespace and anything else collapses
    to '-', repeats collapse, leading/trailing '-' are stripped, and the
    result is capped at 150 chars. No spaces survive, which keeps
    POST /files/generated's parse of file_ops.write_file()'s return string
    (" ... to <name>") unambiguous even when the name was auto-versioned.
    """
    collapsed = _FILENAME_SANITIZE_RE.sub("-", raw.strip())
    collapsed = re.sub(r"-{2,}", "-", collapsed).strip("-")
    return collapsed[:150]


@app.get(
    "/files/raw",
    response_model = FilesResponse,
    summary        = "List raw files",
)
async def get_files_raw() -> FilesResponse:
    """
    Return metadata for every .md/.txt or OCR-eligible (image/PDF) file in
    the raw/ directory.
    """
    if _state.raw_dir is None:
        raise HTTPException(status_code=503, detail="raw_dir not configured.")
    raw_dir = _state.raw_dir
    if not raw_dir.exists():
        return FilesResponse(files=[])
    files = [_file_entry(p, "raw") for p in list_folder("raw", raw_dir)]
    return FilesResponse(files=files)


@app.get(
    "/files/wiki",
    response_model = FilesResponse,
    summary        = "List wiki pages",
)
async def get_files_wiki() -> FilesResponse:
    """
    Return metadata for every .md content page in the wiki/ directory.

    Excludes META_WIKI_FILENAMES (index.md, logs.md, MEMORY.md) — these are
    structural/generated files, never a page a user would pin as a diff
    target.
    """
    if _state.wiki_dir is None:
        raise HTTPException(status_code=503, detail="wiki_dir not configured.")
    wiki_dir = _state.wiki_dir
    if not wiki_dir.exists():
        return FilesResponse(files=[])
    files = [_file_entry(p, "wiki") for p in list_folder("wiki", wiki_dir)]
    return FilesResponse(files=files)


@app.get(
    "/files/generated",
    response_model = FilesResponse,
    summary        = "List generated files",
)
async def get_files_generated() -> FilesResponse:
    """Return metadata for every file in the generated_files/ directory."""
    if _state.generated_dir is None:
        raise HTTPException(status_code=503, detail="generated_dir not configured.")
    generated_dir = _state.generated_dir
    if not generated_dir.exists():
        return FilesResponse(files=[])
    files = [_file_entry(p, "generated") for p in list_folder("generated", generated_dir)]
    return FilesResponse(files=files)


@app.get(
    "/files/content",
    response_model = FileContentResponse,
    summary        = "Read file content",
)
async def get_file_content(path: str) -> FileContentResponse:
    """
    Return the plain-text content of a file by absolute path.

    Only paths inside raw_dir or wiki_dir are permitted — anything else
    returns HTTP 403.
    """
    if _state.raw_dir is None or _state.wiki_dir is None:
        raise HTTPException(status_code=503, detail="Directories not configured.")

    target = Path(path).resolve()
    allowed_roots = [
        _state.raw_dir.resolve(),
        _state.wiki_dir.resolve(),
    ]
    if _state.generated_dir is not None:
        allowed_roots.append(_state.generated_dir.resolve())
    if not any(str(target).startswith(str(root)) for root in allowed_roots):
        raise HTTPException(
            status_code=403,
            detail="Access denied: path is outside permitted directories.",
        )
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail=f"File not found: {path}")

    try:
        content = await asyncio.to_thread(target.read_text, "utf-8")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Could not read file: {exc}") from exc

    return FileContentResponse(path=str(target), content=content)


@app.get(
    "/files/download",
    summary = "Download a file",
)
async def get_file_download(path: str) -> FileResponse:
    """
    Stream a file back with a Content-Disposition: attachment header so the
    browser saves it (Safari's Downloads queue) instead of navigating to it.

    Same allowed-roots gate as /files/content, but path containment is
    checked with is_relative_to() rather than a raw string prefix — a
    prefix check would let /data/wiki_evil slip through for an allowed
    root of /data/wiki.
    """
    if _state.raw_dir is None or _state.wiki_dir is None:
        raise HTTPException(status_code=503, detail="Directories not configured.")

    target = Path(path).resolve()
    allowed_roots = [
        _state.raw_dir.resolve(),
        _state.wiki_dir.resolve(),
    ]
    if _state.generated_dir is not None:
        allowed_roots.append(_state.generated_dir.resolve())
    if not any(target.is_relative_to(root) for root in allowed_roots):
        raise HTTPException(
            status_code=403,
            detail="Access denied: path is outside permitted directories.",
        )
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail=f"File not found: {path}")

    media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return FileResponse(
        path=target,
        filename=target.name,
        media_type=media_type,
    )


@app.delete(
    "/files",
    response_model = FileDeleteResponse,
    summary        = "Delete a file",
)
async def delete_file(path: str) -> FileDeleteResponse:
    """
    Delete a file from raw/, wiki/, or generated_files/ by absolute path.

    Same allowed-roots gate as /files/content and /files/download. Also
    purges any document_index row for the path — a no-op for generated
    files (never indexed), but necessary for raw/wiki so a deleted file
    doesn't linger in RAG retrieval.
    """
    if _state.raw_dir is None or _state.wiki_dir is None:
        raise HTTPException(status_code=503, detail="Directories not configured.")

    target = Path(path).resolve()
    allowed_roots = [
        _state.raw_dir.resolve(),
        _state.wiki_dir.resolve(),
    ]
    if _state.generated_dir is not None:
        allowed_roots.append(_state.generated_dir.resolve())
    if not any(target.is_relative_to(root) for root in allowed_roots):
        raise HTTPException(
            status_code=403,
            detail="Access denied: path is outside permitted directories.",
        )
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail=f"File not found: {path}")

    try:
        await asyncio.to_thread(target.unlink)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Could not delete file: {exc}") from exc

    if _state.memory_manager is not None:
        try:
            await asyncio.to_thread(_state.memory_manager.remove_document, target)
        except Exception as exc:
            logger.warning("remove_document failed for deleted file %s: %s", target, exc)

    return FileDeleteResponse(path=str(target), deleted=True)


@app.post(
    "/files/upload",
    response_model = FileEntry,
    summary        = "Upload a raw file",
)
async def post_file_upload(file: UploadFile = File(...)) -> FileEntry:
    """
    Accept a multipart file upload and save it to raw/.

    .md and .txt files are accepted as-is, plus the same OCR-eligible
    extensions .chat/files accepts (images incl. HEIC, PDF) — the raw
    bytes are saved unchanged here; WikiAgent extracts text from them via
    ocr_extract lazily at ingest time (§22 follow-up), not at upload time,
    so the original file remains the canonical raw source on disk exactly
    like .md/.txt already are. If a file with the same name already
    exists it is overwritten. Returns the FileEntry for the saved file.
    """
    if _state.raw_dir is None:
        raise HTTPException(status_code=503, detail="raw_dir not configured.")

    filename = file.filename or "upload.md"
    suffix   = Path(filename).suffix.lower()
    if suffix not in {".md", ".txt", *_OCR_MIME_BY_EXTENSION}:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported file type, got: {suffix}",
        )

    raw_dir = _state.raw_dir
    raw_dir.mkdir(parents=True, exist_ok=True)
    dest = raw_dir / filename

    try:
        contents = await file.read()
        await asyncio.to_thread(dest.write_bytes, contents)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Upload failed: {exc}") from exc
    finally:
        await file.close()

    # Index the newly uploaded file immediately so ConversationalAgent can find it
    # without waiting for the next server restart seed pass.
    if _state.memory_manager is not None:
        try:
            await asyncio.to_thread(
                _state.memory_manager.index_document,
                dest,
                "raw",
                None,
                False,
            )
        except Exception as exc:
            logger.warning(
                "MemoryManager.index_document failed for upload %s: %s", filename, exc
            )

    return _file_entry(dest, "raw")


@app.post(
    "/files/generated",
    response_model = FileEntry,
    summary        = "Save content as a new generated file",
)
async def post_file_generated(body: SaveGeneratedFileRequest) -> FileEntry:
    """
    Write user-supplied content (e.g. a "Save as" on an edited chat turn)
    into generated_files/ as a new file — the direct-write counterpart to
    the model-driven file_op write_file MCP tool, for actions the user
    triggers themselves rather than the agent.

    Reuses file_ops.write_file()'s sandboxing and never-overwrite/auto-
    versioning behavior (name_2.ext ... name_10.ext) via the in-process
    root synced to _state.generated_dir at startup, so the saved file
    immediately shows up through the existing GET /files/generated,
    /files/download, and DELETE /files endpoints.
    """
    if _state.generated_dir is None:
        raise HTTPException(status_code=503, detail="generated_dir not configured.")

    stem = _sanitize_filename_stem(body.filename)
    if not stem:
        raise HTTPException(
            status_code=400,
            detail="filename must contain at least one letter, digit, '-', or '_'.",
        )
    if not body.content.strip():
        raise HTTPException(status_code=400, detail="content must not be empty.")

    target_name = f"{stem}.{body.extension}"
    try:
        result = await asyncio.to_thread(_write_generated_file, target_name, body.content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # write_file() returns "OK: wrote N characters to <actual_name>" — the
    # actual name may differ from target_name if it was auto-versioned
    # because target_name already existed.
    actual_name = result.rsplit(" ", 1)[-1]
    return _file_entry(_state.generated_dir / actual_name, "generated")


# ---------------------------------------------------------------------------
# Review-then-apply wiki diffs
# ---------------------------------------------------------------------------

@app.post(
    "/wiki/apply-diff",
    response_model = ApplyDiffResponse,
    summary        = "Apply a previously-proposed wiki diff",
)
async def post_wiki_apply_diff(body: ApplyDiffRequest) -> ApplyDiffResponse:
    """
    Write a diff WikiAgent previously proposed (surfaced to the chat UI via
    a turn's metadata.pending_diffs) directly to disk — no fresh model
    call, no re-routing through the Planner.

    Content-based matching in apply_unified_diff() is the staleness check:
    if the target page changed on disk since the diff was proposed, the
    match legitimately fails and this raises 409 rather than corrupting
    the page. A missing target page raises 404.

    On success, best-effort marks the originating chat turn's persisted
    pending_diffs entry as "applied" (MemoryManager.mark_diff_applied())
    so a page reload reflects the write; failure to do so is logged but
    does not fail the request — the disk write already succeeded.
    """
    wiki_agent = _require_wiki_agent()
    if _state.wiki_dir is None:
        raise HTTPException(status_code=503, detail="wiki_dir not configured.")

    result = await asyncio.to_thread(
        wiki_agent.apply_pending_diff, body.page_name, body.diff, _state.wiki_dir,
    )

    if result.status != TaskStatus.COMPLETE:
        status_code = 404 if result.output.get("error_kind") == "not_found" else 409
        raise HTTPException(status_code=status_code, detail=result.error)

    if _state.memory_manager is not None:
        try:
            await asyncio.to_thread(
                _state.memory_manager.mark_diff_applied, body.task_id, body.page_name,
            )
        except Exception as exc:
            logger.warning(
                "mark_diff_applied failed for task_id=%s page_name=%s: %s",
                body.task_id, body.page_name, exc,
            )

    return ApplyDiffResponse(success=True, page_name=body.page_name)


# ---------------------------------------------------------------------------
# Chat file attachments (session-scoped, ephemeral, no wiki ingestion)
# ---------------------------------------------------------------------------

async def _extract_text_via_ocr(filename: str, raw: bytes, mime_type: str) -> str:
    """
    Write raw bytes to a temp file under the ocr_extract sandbox root
    (mcp_server.ocr.get_upload_root() — imported directly so this process
    and localist-mcp always agree on the same directory, rather than
    duplicating LOCALIST_MCP_UPLOAD_ROOT resolution here) and read it via
    MCPToolDispatcher, cleaning the temp file up afterward regardless of
    outcome. PDFs go to ocr_extract (text only). Images go to read_image
    (§22.16): Apple Vision's labels, codes, faces and text, plus a short
    description by the active backend's describer (_image_describer_context).
    Raises HTTPException(422) on any failure — unsupported platform,
    unreadable file, or nothing found — same status code the
    UTF-8-decode-failure branch below already uses for binary files.
    """
    upload_root = _ocr_upload_root()
    tmp_name = f"{uuid.uuid4().hex}{os.path.splitext(filename)[1].lower()}"
    tmp_path = upload_root / tmp_name
    tmp_path.write_bytes(raw)

    context: dict = {"ocr_file_path": tmp_name, "ocr_mime_type": mime_type}
    tool = "ocr_extract"
    if mime_type.startswith("image/"):
        tool = "read_image"
        context.update(await asyncio.to_thread(
            _image_describer_context, _state.settings, _state.runtime,
        ))

    try:
        dispatcher = MCPToolDispatcher(runtime=_require_runtime())
        results = await asyncio.to_thread(dispatcher.dispatch, [tool], "", context)
    finally:
        tmp_path.unlink(missing_ok=True)

    result = results[0]
    if not result.success:
        raise HTTPException(
            status_code=422,
            detail=f"'{filename}' could not be read — {result.result}",
        )
    return result.result


def _image_description_info(summary: str) -> dict:
    """
    What read_image's output says about the description (§22.16), for the
    chat pill's tooltip: {"described_by": model or None,
    "description_error": reason or None}. Both None means no description
    was asked for (off, or no model available). Read from the first line,
    which format_image_analysis() always writes in one of these two forms.
    """
    first = summary.split("\n", 1)[0]
    ok = re.match(r"Description \(by (.+)\):$", first)
    if ok:
        return {"described_by": ok.group(1), "description_error": None}
    failed = re.match(r"Description: not available \((.*)\)$", first)
    if failed:
        return {"described_by": None, "description_error": failed.group(1)}
    return {"described_by": None, "description_error": None}


def _image_describer_context(settings: Settings | None, runtime: Any) -> dict[str, str]:
    """
    Who describes an uploaded image, as read_image's dispatch context
    (§22.19). One engine in memory at a time: when the active runtime is
    oMLX, its own chat model does it, or nobody does if that model can't see
    images or descriptions are off. Never Ollama then, whatever Ollama model
    is saved. With any other backend, an Ollama model as before. `runtime` is
    the live one, so a backend switch counts from the next upload. Blocking —
    run via asyncio.to_thread.
    """
    if isinstance(runtime, OMLXRuntimeClient):
        off = image_model_setting() == IMAGE_MODEL_OFF
        return {
            "omlx_url":             runtime.base_url,
            "image_describe_model": "" if off else runtime.vision_chat_model(),
        }
    if settings is None:
        return {}
    return {
        "ollama_url":           settings.ollama_url,
        "image_describe_model": _image_describe_model(settings),
    }


def _image_describe_model(settings: Settings) -> str:
    """
    The Ollama vision model that describes an uploaded image, or "" for Apple
    Vision only (image_model.resolve_image_model). The automatic setting
    prefers the hybrid local model, then the pinned Ollama chat model.
    Blocking — run via asyncio.to_thread.
    """
    return resolve_image_model(
        settings.ollama_url,
        preferred=[settings.ollama_hybrid_local_model, settings.chat_model_ollama],
    )


@app.post("/chat/files")
async def attach_chat_file(file: UploadFile = File(...)):
    """
    Upload a file into the ephemeral session file cache.

    Text files are decoded as UTF-8 directly. PDFs are routed through the
    local ocr_extract MCP tool, and images (incl. HEIC) through read_image
    (Apple Vision analysis plus a vision model's description, §22.16) —
    read once at upload time, independent of whichever chat runtime backend
    is active, then cached exactly like a text upload (same session_files
    budget, no separate image cache). See
    docs/architecture/22-local-ocr-service.md.

    Also persists a stable copy of the raw bytes under chat_uploads/ (same
    sandbox root as ocr_extract's own temp files, distinct from that
    per-request temp file — this one outlives the request) so the response's
    `path` can be used directly as context.raw_path for a follow-up
    WikiAgent ingest (see ChatPanel.svelte's ingestAttachedFile) — the same
    raw_path-based route files.ts's ingestFile() already uses from the Files
    panel. Removed by DELETE /chat/files/{filename} (detach_chat_file), same
    as the session_files cache entry it accompanies.

    Images and PDFs are also kept under their own id in
    chat_uploads/attachments/ (chat_attachments.save_attachment, §11.10), so
    they can be shown in the message they are sent with: two uploads with the
    same name get separate copies, and detaching doesn't touch them.

    Returns 200 + {filename, token_estimate, path} on success, plus
    {described_by, description_error} for images (_image_description_info),
    plus {attachment_id, mime_type, kind, size_bytes} for images and PDFs.
    Returns 400 + {detail} on rejection (type, size, or budget).
    Returns 422 on encoding failure (binary/non-UTF-8 text file) or OCR
    failure (unsupported/unreadable image or PDF, or nothing found in an
    image).
    """
    raw = await file.read()
    ext = os.path.splitext(file.filename or "")[1].lower()

    if ext in _OCR_MIME_BY_EXTENSION:
        content = await _extract_text_via_ocr(file.filename, raw, _OCR_MIME_BY_EXTENSION[ext])
    else:
        try:
            content = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(
                status_code=422,
                detail=f"'{file.filename}' could not be read as UTF-8 text. Binary files are not supported.",
            )

    error = session_files.add_file(file.filename, content)
    if error:
        raise HTTPException(status_code=400, detail=error)

    stable_name = os.path.basename(file.filename or f"upload-{uuid.uuid4().hex}")
    stable_path = _ocr_upload_root() / stable_name
    stable_path.write_bytes(raw)

    response = {
        "filename":       file.filename,
        "token_estimate": len(content) // 4,
        "path":           str(stable_path),
    }
    if ext in _OCR_MIME_BY_EXTENSION and _OCR_MIME_BY_EXTENSION[ext].startswith("image/"):
        response.update(_image_description_info(content))
    kept = await asyncio.to_thread(chat_attachments.save_attachment, raw, stable_name)
    if kept is not None:
        response.update(kept)
    return response


@app.delete("/chat/files/{filename}")
async def detach_chat_file(filename: str, attachment_id: str | None = None):
    """
    Remove a file from the ephemeral session file cache by filename.

    Also unlinks the stable chat_uploads/ copy attach_chat_file persists for
    upload attachments (a no-op for wiki_pin attachments, which never get
    one). Best-effort — a missing file on disk doesn't fail the request.

    attachment_id (optional, §11.10): the id the upload returned, for an
    attachment detached before it was sent. Its kept copy is removed too —
    unless a message already refers to it, in which case it belongs to that
    message and stays.

    Returns 200 + {removed: true} if found and removed.
    Returns 404 if the filename was not in the cache.
    """
    removed = session_files.remove_file(filename)
    if not removed:
        raise HTTPException(status_code=404, detail=f"'{filename}' not found in session files.")
    stable_name = os.path.basename(filename)
    (_ocr_upload_root() / stable_name).unlink(missing_ok=True)
    if attachment_id and chat_attachments.is_valid_id(attachment_id):
        await asyncio.to_thread(_remove_unsent_attachment, attachment_id)
    return {"removed": True}


def _remove_unsent_attachment(attachment_id: str) -> None:
    """
    Remove a detached attachment's kept copy unless a message refers to it.
    With no memory manager the reference can't be checked, so it stays (the
    startup sweep removes it later if it is unsent). Never raises.
    """
    mm = _state.memory_manager
    if mm is None:
        return
    try:
        if attachment_id in mm.referenced_attachment_ids():
            return
    except Exception:
        logger.warning("Could not check whether attachment %s was sent.", attachment_id, exc_info=True)
        return
    chat_attachments.remove_attachments([attachment_id])


@app.get("/chat/attachments/{attachment_id}")
async def get_chat_attachment(attachment_id: str):
    """
    Serve an image or PDF kept with a chat message (§11.10), shown inline.

    attachment_id must be 32 lowercase hex characters; the file is looked up
    only inside chat_uploads/attachments/. A HEIC photo is served as its JPEG
    preview when one was made at upload.

    Returns 200 + the file, or 404 for a malformed or unknown id.
    """
    found = await asyncio.to_thread(chat_attachments.file_for_serving, attachment_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Attachment not found.")
    path, media_type, filename = found
    return FileResponse(
        path,
        media_type               = media_type,
        filename                 = filename,
        content_disposition_type = "inline",
        headers                  = {"Cache-Control": "private, max-age=31536000, immutable"},
    )


@app.post("/chat/pin-wiki-page")
async def pin_wiki_page(body: PinWikiPageRequest):
    """
    Pin an existing wiki page into the ephemeral session file cache by stem.

    Reads the page straight off disk (wiki_dir/{stem}.md) rather than via
    the graph index, since the graph is only rebuilt on an explicit trigger
    and can lag behind real files. Returns 200 + {filename, token_estimate,
    source} on success. Returns 404 if no such page exists on disk.
    Returns 400 + {detail} on rejection (size or budget), same as
    POST /chat/files.
    """
    if _state.wiki_dir is None:
        raise HTTPException(status_code=503, detail="wiki_dir not configured.")

    filename = f"{body.stem}.md"
    if filename in META_WIKI_FILENAMES:
        raise HTTPException(
            status_code=400,
            detail=f"'{filename}' is a structural wiki file, not a pinnable page.",
        )

    page_path = _state.wiki_dir / filename
    if not page_path.is_file():
        raise HTTPException(status_code=404, detail=f"Wiki page '{body.stem}' not found.")

    content = await asyncio.to_thread(read_text_file, page_path)
    error = session_files.add_file(filename, content, source="wiki_pin")
    if error:
        raise HTTPException(status_code=400, detail=error)

    return {
        "filename":       filename,
        "token_estimate": len(content) // 4,
        "source":         "wiki_pin",
    }


# ---------------------------------------------------------------------------
# Retention settings  (Settings tab — global TTL for chat_turns + episodes)
# ---------------------------------------------------------------------------

@app.get(
    "/settings/retention",
    response_model = RetentionSettingsResponse,
    summary        = "Read the chat_turns and episode retention presets",
)
async def get_retention_settings() -> RetentionSettingsResponse:
    """
    Return the current chat_turns and episode retention presets —
    independent of each other as of §20.12.

    ``eviction_preset`` is None when the user has never set one (chat_turns
    default: keep everything). ``episode_eviction_preset`` is always a
    concrete value, defaulting to "forever".
    """
    mm = _require_memory_manager()
    chat_preset    = await asyncio.to_thread(mm.get_retention_preset)
    episode_preset = await asyncio.to_thread(mm.get_episode_retention_preset)
    return RetentionSettingsResponse(
        eviction_preset         = chat_preset,
        episode_eviction_preset = episode_preset,
    )


@app.put(
    "/settings/retention",
    response_model = RetentionSettingsResponse,
    summary        = "Set the chat_turns and/or episode retention preset",
)
async def put_retention_settings(
    request: RetentionSettingsRequest,
) -> RetentionSettingsResponse:
    """
    Set the chat_turns and/or episode retention preset independently
    (§20.12) — chat_turns is hard-deleted, episodes are soft-retracted via
    status='retracted', once the TTL sweep runs. The sweep itself only runs
    at backend startup (MemoryManager.sweep_expired_memory(), called from
    lifespan()) — this endpoint only persists the preference(s) and returns
    the values re-read from the database to confirm the write(s) landed.

    Only the field(s) present on the request are updated; omitting one
    leaves its current stored value untouched.
    """
    mm = _require_memory_manager()
    if request.eviction_preset is not None:
        await asyncio.to_thread(mm.set_retention_preset, request.eviction_preset)
    if request.episode_eviction_preset is not None:
        await asyncio.to_thread(mm.set_episode_retention_preset, request.episode_eviction_preset)

    chat_preset    = await asyncio.to_thread(mm.get_retention_preset)
    episode_preset = await asyncio.to_thread(mm.get_episode_retention_preset)
    return RetentionSettingsResponse(
        eviction_preset         = chat_preset,
        episode_eviction_preset = episode_preset,
    )


# ---------------------------------------------------------------------------
# Assistant name  (Settings tab — user-configurable spoken identity)
# ---------------------------------------------------------------------------

@app.get(
    "/settings/assistant-name",
    response_model = AssistantNameResponse,
    summary        = "Read the configured assistant name",
)
async def get_assistant_name_setting() -> AssistantNameResponse:
    """
    Return the current assistant name, defaulting to "Localist" when the
    user has never set one.
    """
    mm = _require_memory_manager()
    name = await asyncio.to_thread(mm.get_assistant_name)
    return AssistantNameResponse(assistant_name=name)


@app.put(
    "/settings/assistant-name",
    response_model = AssistantNameResponse,
    summary        = "Set the assistant name",
)
async def put_assistant_name_setting(
    request: AssistantNameRequest,
) -> AssistantNameResponse:
    """
    Set the assistant name.

    Persists to MemoryManager.assistant_settings, then invalidates
    ControllerAgent's persona cache so the very next request re-fetches the
    persona doc with the new name substituted in, rather than serving a
    persona that still says the old one until the process restarts.
    PromptBuilder's identity slot (Slot 1a) needs no separate invalidation —
    it reads the name fresh on every build() call, never caches it.
    """
    mm = _require_memory_manager()
    try:
        await asyncio.to_thread(mm.set_assistant_name, request.assistant_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if _state.controller is not None:
        _state.controller.invalidate_persona_cache()
    name = await asyncio.to_thread(mm.get_assistant_name)
    return AssistantNameResponse(assistant_name=name)


# ---------------------------------------------------------------------------
# Ollama "Keep model loaded"  (Settings → Chat Model, §16.36)
# ---------------------------------------------------------------------------

def _apply_keep_alive_live(choice: str) -> bool:
    """Set keep_alive on the active runtime if it's an Ollama client (it reads
    the attribute on every request). Returns True when applied."""
    runtime = _state.runtime
    if isinstance(runtime, (OllamaRuntimeClient, HybridOllamaRuntimeClient)):
        runtime.keep_alive = choice
        return True
    return False


@app.get(
    "/settings/ollama-keep-alive",
    response_model = OllamaKeepAliveResponse,
    summary        = "Read the Ollama keep-model-loaded setting",
)
async def get_ollama_keep_alive() -> OllamaKeepAliveResponse:
    settings = _require_settings()
    try:
        choice = normalize_keep_alive(settings.ollama_keep_alive)
    except ValueError:
        choice = DEFAULT_KEEP_ALIVE   # same fallback the runtime factory uses
    return OllamaKeepAliveResponse(keep_alive=choice, choices=list(KEEP_ALIVE_CHOICES))


@app.put(
    "/settings/ollama-keep-alive",
    response_model = OllamaKeepAliveResponse,
    summary        = "Set how long Ollama keeps the chat model loaded",
)
async def put_ollama_keep_alive(request: OllamaKeepAliveRequest) -> OllamaKeepAliveResponse:
    """
    Persist the choice (Settings field + .env) and apply it to the active
    runtime when that's Ollama, so the next request carries it. Any other
    backend picks it up the next time an Ollama client is built (switch).
    """
    settings = _require_settings()
    try:
        choice = normalize_keep_alive(request.keep_alive)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    try:
        previous = normalize_keep_alive(settings.ollama_keep_alive)
    except ValueError:
        previous = DEFAULT_KEEP_ALIVE
    settings.ollama_keep_alive = choice
    _write_env_var(_PROJECT_ROOT, "LOCALIST_OLLAMA_KEEP_ALIVE", choice)
    applied = _apply_keep_alive_live(choice)
    # "off" sends no keep_alive, and Ollama keeps a loaded model's last-set
    # duration when a request omits it — so a switch to "off" resets the
    # loaded model's timer once, or it would stay on e.g. 4h until unloaded.
    if applied and choice == "off" and previous != "off":
        await asyncio.to_thread(_state.runtime.reset_keep_alive_to_default)
    return OllamaKeepAliveResponse(
        keep_alive=choice, choices=list(KEEP_ALIVE_CHOICES), applied_live=applied,
    )


# ---------------------------------------------------------------------------
# Wikipedia  (Settings → Wikipedia, §14.21.8)
# ---------------------------------------------------------------------------
#
# Both flags are read from os.environ on every request, in this process
# (planner.Planner._wikipedia_enabled, mcp_tool_dispatcher's
# _wikipedia_globally_enabled / _wikipedia_enrich_enabled) — localist-mcp
# never reads them. So a PUT applies from the next message: write .env for
# the next start, and os.environ for now. No reload or restart.

_WIKIPEDIA_ENV = {
    "enabled": "LOCALIST_WIKIPEDIA_ENABLED",
    "enrich":  "LOCALIST_WIKIPEDIA_ENRICH",
}
_ENV_FALSE = ("false", "0", "no", "off")
_ENV_TRUE  = ("true", "1", "yes", "on")


def _wikipedia_flag(field: str) -> bool:
    """Read one flag the way its consumers do: "enabled" is on unless
    explicitly false; "enrich" is off unless explicitly true."""
    raw = os.environ.get(_WIKIPEDIA_ENV[field], "").strip().lower()
    if field == "enabled":
        return raw not in _ENV_FALSE
    return raw in _ENV_TRUE


def _wikipedia_settings_response() -> WikipediaSettingsResponse:
    return WikipediaSettingsResponse(
        enabled = _wikipedia_flag("enabled"),
        enrich  = _wikipedia_flag("enrich"),
    )


@app.get(
    "/settings/wikipedia",
    response_model = WikipediaSettingsResponse,
    summary        = "Read the Wikipedia settings",
)
async def get_wikipedia_settings() -> WikipediaSettingsResponse:
    return _wikipedia_settings_response()


@app.put(
    "/settings/wikipedia",
    response_model = WikipediaSettingsResponse,
    summary        = "Turn Wikipedia, and its background summary on web searches, on or off",
)
async def put_wikipedia_settings(request: WikipediaSettingsRequest) -> WikipediaSettingsResponse:
    """
    Persist each supplied flag to .env (the app's own .env in the packaged
    app — _PROJECT_ROOT is Application Support there) and set it in
    os.environ, so the next message follows it. `enrich` is stored as asked
    even while `enabled` is off; the dispatcher only acts on it when both
    are on, and keeping it means switching Wikipedia back on restores it.
    """
    for field in ("enabled", "enrich"):
        value = getattr(request, field)
        if value is None:
            continue
        text = "true" if value else "false"
        _write_env_var(_PROJECT_ROOT, _WIKIPEDIA_ENV[field], text)
        os.environ[_WIKIPEDIA_ENV[field]] = text
        logger.info("Settings: %s=%s (Wikipedia).", _WIKIPEDIA_ENV[field], text)
    return _wikipedia_settings_response()


# ---------------------------------------------------------------------------
# Suggested follow-ups  (Settings → General → Suggested follow-ups, §7.42)
# ---------------------------------------------------------------------------
# suggestions.followups_mode() reads LOCALIST_FOLLOWUPS on every reply, so
# a PUT applies from the next message, as with Wikipedia above.

@app.get(
    "/settings/followups",
    response_model = FollowupsSettings,
    summary        = "Read how follow-up buttons are chosen",
)
async def get_followups_settings() -> FollowupsSettings:
    return FollowupsSettings(mode=followups_mode())


@app.put(
    "/settings/followups",
    response_model = FollowupsSettings,
    summary        = "Choose smart (model-suggested), simple (code only) or no follow-up buttons",
)
async def put_followups_settings(request: FollowupsSettings) -> FollowupsSettings:
    _write_env_var(_PROJECT_ROOT, FOLLOWUPS_ENV, request.mode)
    os.environ[FOLLOWUPS_ENV] = request.mode
    logger.info("Settings: %s=%s (follow-up buttons).", FOLLOWUPS_ENV, request.mode)
    return FollowupsSettings(mode=followups_mode())


# ---------------------------------------------------------------------------
# Image understanding  (Settings → General → Image Understanding, §22.16)
# ---------------------------------------------------------------------------

def _apple_vision_available() -> bool:
    """Apple Vision's analysis can run (localist-mcp does it; this only
    checks the bindings are installed, without importing them here)."""
    from .mcp_server import ocr as _ocr
    return _ocr._is_apple_silicon() and _ocr._vision_available()


def _image_model_response(settings: Settings, runtime: Any) -> ImageModelResponse:
    """Blocking (reads oMLX or Ollama) — run via asyncio.to_thread."""
    setting = image_model_setting()
    if isinstance(runtime, OMLXRuntimeClient):
        # §22.19: Ollama isn't read at all while oMLX is active.
        sees = False if setting == IMAGE_MODEL_OFF else runtime.can_see_images()
        return ImageModelResponse(
            engine       = "omlx",
            model        = setting,
            resolved     = runtime.chat_model if sees else "",
            models_error = f"oMLX isn't reachable at {runtime.base_url} — start it to describe images."
                           if sees is None else None,
            apple_vision = _apple_vision_available(),
        )
    found = list_vision_models(settings.ollama_url)
    resolved = resolve_image_model(
        settings.ollama_url,
        preferred    = [settings.ollama_hybrid_local_model, settings.chat_model_ollama],
        local_models = found["local"],
    )
    return ImageModelResponse(
        model        = setting,
        resolved     = resolved,
        local_models = found["local"],
        cloud_models = found["cloud"],
        models_error = None if found["reachable"] else
            f"Ollama isn't reachable at {settings.ollama_url} — start it to describe images.",
        apple_vision = _apple_vision_available(),
    )


@app.get(
    "/settings/image-model",
    response_model = ImageModelResponse,
    summary        = "Read which model describes uploaded images",
)
async def get_image_model() -> ImageModelResponse:
    return await asyncio.to_thread(_image_model_response, _require_settings(), _state.runtime)


@app.put(
    "/settings/image-model",
    response_model = ImageModelResponse,
    summary        = "Choose which model describes uploaded images",
)
async def put_image_model(request: ImageModelRequest) -> ImageModelResponse:
    """
    Persist "" (automatic), "off", or a vision model Ollama serves to .env
    and os.environ; the next upload uses it. A named model must be served
    and report the vision capability.
    """
    settings = _require_settings()
    model = request.model.strip()
    if model.lower() == IMAGE_MODEL_OFF:
        model = IMAGE_MODEL_OFF
    elif model:
        found = await asyncio.to_thread(list_vision_models, settings.ollama_url)
        if not found["reachable"]:
            raise HTTPException(
                status_code = 502,
                detail      = f"Ollama isn't reachable at {settings.ollama_url!r} — can't check the model.",
            )
        if model not in found["local"] + found["cloud"]:
            raise HTTPException(
                status_code = 400,
                detail      = f"{model!r} isn't a vision model Ollama serves — pick one that can read images.",
            )
    _write_env_var(_PROJECT_ROOT, IMAGE_MODEL_ENV, model)
    os.environ[IMAGE_MODEL_ENV] = model
    logger.info("Settings: %s=%s (image understanding).", IMAGE_MODEL_ENV, model or "(automatic)")
    return await asyncio.to_thread(_image_model_response, settings, _state.runtime)


# ---------------------------------------------------------------------------
# Ollama hybrid inference  (Settings → Chat Model, §16.37)
# ---------------------------------------------------------------------------

_HYBRID_ENV = {
    "enabled":     "LOCALIST_OLLAMA_HYBRID_ENABLED",
    "local_model": "LOCALIST_OLLAMA_HYBRID_LOCAL_MODEL",
    "cloud_model": "LOCALIST_OLLAMA_HYBRID_CLOUD_MODEL",
    "token_cap":   "LOCALIST_OLLAMA_HYBRID_TOKEN_CAP",
}


def _ollama_hybrid_response(settings: Settings, applied_live: bool = False) -> OllamaHybridResponse:
    try:
        cap = validate_token_cap(settings.ollama_hybrid_token_cap)
    except ValueError:
        cap = 4_000          # same fallback the runtime factory ends up with
    return OllamaHybridResponse(
        enabled      = settings.ollama_hybrid_enabled,
        local_model  = settings.ollama_hybrid_local_model,
        cloud_model  = settings.ollama_hybrid_cloud_model,
        token_cap    = cap,
        cap_presets  = list(HYBRID_TOKEN_CAP_PRESETS),
        cap_min      = MIN_HYBRID_TOKEN_CAP,
        cap_max      = MAX_HYBRID_TOKEN_CAP,
        active       = isinstance(_state.runtime, HybridOllamaRuntimeClient),
        applied_live = applied_live,
    )


def _ollama_chat_models(settings: Settings) -> dict:
    """The configured Ollama's chat models, split local/cloud
    (ollama_hybrid.list_chat_models). Blocking — run via asyncio.to_thread."""
    return list_chat_models(settings.ollama_url)


@app.get(
    "/settings/ollama-hybrid",
    response_model = OllamaHybridResponse,
    summary        = "Read the Ollama hybrid inference settings",
)
async def get_ollama_hybrid() -> OllamaHybridResponse:
    settings = _require_settings()
    response = _ollama_hybrid_response(settings)
    found = await asyncio.to_thread(_ollama_chat_models, settings)
    response.local_models = found["local"]
    response.cloud_models = found["cloud"]
    if not found["reachable"]:
        response.models_error = f"Ollama isn't reachable at {settings.ollama_url} — start it to pick models."
    return response


@app.put(
    "/settings/ollama-hybrid",
    response_model = OllamaHybridResponse,
    summary        = "Set Ollama hybrid inference (local model, cloud model, token cap)",
)
async def put_ollama_hybrid(request: OllamaHybridRequest) -> OllamaHybridResponse:
    """
    Validate, persist (Settings fields + .env) and apply. While Ollama is the
    active backend: a cap-only change updates the live hybrid client in
    place (conversations already on cloud stay there); turning hybrid on or
    off, or changing either model, rebuilds the controller like a chat-model
    pin does. Any other backend picks the settings up on the next switch to
    Ollama.
    """
    settings = _require_settings()

    enabled = settings.ollama_hybrid_enabled if request.enabled is None else request.enabled
    local   = (settings.ollama_hybrid_local_model if request.local_model is None else request.local_model).strip()
    cloud   = (settings.ollama_hybrid_cloud_model if request.cloud_model is None else request.cloud_model).strip()
    try:
        cap = validate_token_cap(
            settings.ollama_hybrid_token_cap if request.token_cap is None else request.token_cap
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    # Models may be saved while hybrid is off, but must make sense if set,
    # and must all be valid and served before it can be turned on.
    if local and _is_cloud_model(local):
        raise HTTPException(status_code=400, detail=f"{local!r} is a cloud model — pick a local model.")
    if cloud and not _is_cloud_model(cloud):
        raise HTTPException(status_code=400, detail=f"{cloud!r} is not an Ollama Cloud (\"-cloud\") model.")
    if enabled:
        if not local or not cloud:
            raise HTTPException(status_code=400, detail="Choose both a local and a cloud model to turn on hybrid inference.")
        found = await asyncio.to_thread(_ollama_chat_models, settings)
        if not found.get("reachable"):
            raise HTTPException(
                status_code = 502,
                detail      = f"Ollama isn't reachable at {settings.ollama_url!r} — can't check the models.",
            )
        missing = [m for m in (local, cloud) if m not in found.get("models", [])]
        if missing:
            raise HTTPException(
                status_code = 400,
                detail      = f"Not served by Ollama: {', '.join(missing)}. Pull it first (ollama pull …).",
            )
        not_chat = [m for m in (local, cloud) if m not in found["local"] + found["cloud"]]
        if not_chat:
            raise HTTPException(
                status_code = 400,
                detail      = f"Not a chat model: {', '.join(not_chat)}.",
            )

    previous = (
        settings.ollama_hybrid_enabled, settings.ollama_hybrid_local_model,
        settings.ollama_hybrid_cloud_model,
    )
    for field, value in (("enabled", enabled), ("local_model", local),
                         ("cloud_model", cloud), ("token_cap", cap)):
        setattr(settings, f"ollama_hybrid_{field}", value)
        _write_env_var(
            _PROJECT_ROOT, _HYBRID_ENV[field],
            ("true" if value else "false") if isinstance(value, bool) else str(value),
        )

    applied_live = False
    if settings.runtime_backend.strip().lower() == "ollama":
        runtime = _state.runtime
        # Rebuild only when the hybrid client itself changes: turned on or
        # off, a model swapped while on, or on but not live (e.g. it was
        # saved while another backend was active, or failed to build).
        prev_enabled, prev_local, prev_cloud = previous
        if enabled != prev_enabled or (
            enabled and ((local, cloud) != (prev_local, prev_cloud)
                         or not isinstance(runtime, HybridOllamaRuntimeClient))
        ):
            await _rebuild_active_controller(
                settings, "ollama",
                "Hybrid settings saved, but Ollama isn't reachable at {base_url!r} "
                "— live rebuild skipped.",
            )
            applied_live = True
        elif isinstance(runtime, HybridOllamaRuntimeClient):
            runtime.tracker.cap = cap
            applied_live = True
        else:
            applied_live = True     # hybrid off and staying off: nothing to apply

    return _ollama_hybrid_response(settings, applied_live)


# ---------------------------------------------------------------------------
# Prompt-cache prefix status  (Settings → Chat Model, §3.7e)
# ---------------------------------------------------------------------------

@app.get(
    "/settings/prefix-cache",
    response_model = PrefixCacheStatusResponse,
    summary        = "How much of the shared system message the engine can cache",
)
async def get_prefix_cache_status() -> PrefixCacheStatusResponse:
    controller = _state.controller
    status = getattr(controller, "prefix_cache_status", None) if controller is not None else None
    if not status:
        return PrefixCacheStatusResponse(available=False)
    settings = _require_settings()
    return PrefixCacheStatusResponse(
        available              = True,
        backend                = settings.runtime_backend.strip().lower(),
        persona_ceiling_tokens = PromptBuilder._CEIL_PERSONA,
        **{k: status.get(k) for k in (
            "granularity", "prefix_tokens", "block_size", "full_blocks",
            "cached_tokens", "measured",
        )},
    )


# ---------------------------------------------------------------------------
# Optional API keys  (Settings tab — BRAVE/LANGSEARCH/NEWSAPI/GITHUB/OPENROUTER, .env-backed)
# ---------------------------------------------------------------------------

_API_KEY_ENV_NAMES: dict[str, str] = {
    "langsearch_api_key": "LANGSEARCH_API_KEY",
    "brave_api_key":      "BRAVE_API_KEY",
    "newsapi_api_key":    "NEWSAPI_API_KEY",
    "github_token":       "GITHUB_TOKEN",
    "openrouter_api_key": "OPENROUTER_API_KEY",
}

# Keys read only by this process, never by localist-mcp: not in its reload
# list (mcp_server/main.py's _RELOADABLE_KEY_NAMES), so the secret isn't
# copied into a process that has no use for it.
_BACKEND_ONLY_API_KEYS: frozenset[str] = frozenset({"OPENROUTER_API_KEY"})


def _api_keys_status() -> ApiKeysStatusResponse:
    return ApiKeysStatusResponse(
        langsearch_api_key_set = bool(os.environ.get("LANGSEARCH_API_KEY")),
        brave_api_key_set      = bool(os.environ.get("BRAVE_API_KEY")),
        newsapi_api_key_set    = bool(os.environ.get("NEWSAPI_API_KEY")),
        github_token_set       = bool(os.environ.get("GITHUB_TOKEN")),
        openrouter_api_key_set = bool(os.environ.get("OPENROUTER_API_KEY")),
    )


def _normalize_api_key(env_key: str, value: str) -> str:
    """
    Trim a pasted key and refuse anything that can't be a real key: whitespace
    or control characters could add extra lines to .env, since _write_env_var
    writes values as-is. An empty value is valid (it clears the key), but a
    whitespace-only one is refused rather than silently clearing it. The error
    names the key, never its value.
    """
    cleaned = value.strip()
    invalid = (
        (value and not cleaned)
        or not cleaned.isascii()
        or any(c.isspace() or not c.isprintable() for c in cleaned)
    )
    if invalid:
        raise HTTPException(
            status_code=400,
            detail=f"{env_key} contains spaces or invalid characters. Check what you pasted.",
        )
    return cleaned


async def _reload_mcp_keys() -> bool:
    """
    Ask localist-mcp to re-read the API keys from .env, so a saved key reaches
    its tools without a restart. Never raises: False means it couldn't be
    reached or failed, and the key takes effect on its next start instead.
    """
    url = f"{_MCP_SERVER_URL.removesuffix('/sse')}/internal/reload-keys"
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            resp = await client.post(url)
            resp.raise_for_status()
    except Exception as exc:
        logger.warning("API keys: couldn't reload keys in localist-mcp (%s).", exc)
        return False
    return True


def _mcp_restart_hint() -> str:
    """How to restart localist-mcp, for whichever way Localist is running."""
    if getattr(sys, "frozen", False):
        return "Quit and reopen Localist for the new key(s) to take effect in chat."
    return "Restart localist-mcp (./start_localist.sh) for the new key(s) to take effect."


# ---------------------------------------------------------------------------
# Log files — Settings "Show logs" (§7.30)
# ---------------------------------------------------------------------------

class LogFileInfo(BaseModel):
    name:     str
    size:     int
    modified: str


class LogsStatusResponse(BaseModel):
    enabled: bool            = Field(description="True when this backend writes a log file (packaged app only).")
    dir:     str             = Field(description="Log folder, with the home folder shown as ~.")
    files:   list[LogFileInfo]


def _logs_dir() -> Path:
    return log_file.active_log_dir() or log_file.default_log_dir()


def _display_path(p: Path) -> str:
    home = str(Path.home())
    s = str(p)
    return "~" + s[len(home):] if s == home or s.startswith(home + os.sep) else s


@app.get(
    "/settings/logs",
    response_model = LogsStatusResponse,
    summary        = "Where log files are written, and which exist",
)
async def get_logs_status() -> LogsStatusResponse:
    """
    The packaged app writes backend.log / mcp.log / app.log to
    ~/Library/Logs/Localist (§7.30). Running from source writes no log
    file (enabled=False), but files left by the desktop app are still
    listed.
    """
    d = _logs_dir()
    return LogsStatusResponse(
        enabled = log_file.active_log_dir() is not None,
        dir     = _display_path(d),
        files   = [LogFileInfo(**f) for f in log_file.list_log_files(d)],
    )


@app.post(
    "/settings/logs/open",
    summary = "Open the log folder in Finder",
)
async def open_logs_folder() -> dict[str, Any]:
    if sys.platform != "darwin":
        raise HTTPException(status_code=501, detail="Opening the log folder is only supported on macOS.")
    d = _logs_dir()
    if not d.is_dir():
        raise HTTPException(status_code=404, detail="No log files yet.")
    proc = await asyncio.create_subprocess_exec(
        "open", str(d),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    if await proc.wait() != 0:
        raise HTTPException(status_code=500, detail="Couldn't open the log folder.")
    return {"opened": True, "dir": _display_path(d)}


# ---------------------------------------------------------------------------
# Persona  (Settings → Advanced → Persona, §7.45 / §3.7g)
# ---------------------------------------------------------------------------

def _persona_dirs() -> tuple[Path, Path]:
    """(wiki folder, templates folder) as startup resolved them."""
    wiki = _state.wiki_dir if _state.wiki_dir is not None else get_backend_root() / "wiki"
    templates = _state.templates_dir if _state.templates_dir is not None else get_resource_root() / "templates"
    return wiki, templates


class PersonaStatusResponse(BaseModel):
    exists:             bool
    is_default:         bool
    template_available: bool
    path:               str
    backup:             str | None = None


def _persona_status_response(backup: Path | None = None) -> PersonaStatusResponse:
    wiki, templates = _persona_dirs()
    return PersonaStatusResponse(
        **persona_status(wiki, templates),
        path   = _display_path(wiki / PERSONA_FILENAME),
        backup = _display_path(backup) if backup is not None else None,
    )


@app.get(
    "/settings/persona",
    response_model = PersonaStatusResponse,
    summary        = "Whether a persona.md is in use, and whether it's the unedited default",
)
async def get_persona_status() -> PersonaStatusResponse:
    return _persona_status_response()


@app.post(
    "/settings/persona/reveal",
    summary = "Show persona.md in Finder (or the wiki folder, when there is none)",
)
async def reveal_persona() -> dict[str, Any]:
    if sys.platform != "darwin":
        raise HTTPException(status_code=501, detail="Showing files in Finder is only supported on macOS.")
    wiki, _ = _persona_dirs()
    target = wiki / PERSONA_FILENAME
    args = ["open", "-R", str(target)] if target.is_file() else ["open", str(wiki)]
    if not wiki.is_dir():
        raise HTTPException(status_code=404, detail="The wiki folder doesn't exist yet.")
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    if await proc.wait() != 0:
        raise HTTPException(status_code=500, detail="Couldn't open Finder.")
    return {"opened": True}


@app.post(
    "/settings/persona/restore",
    response_model = PersonaStatusResponse,
    summary        = "Replace persona.md with the default (the current one is backed up first)",
)
async def restore_persona() -> PersonaStatusResponse:
    """The current persona.md, if any, moves to backups/ next to the wiki
    (never into the wiki, where it would be indexed as a page); the default
    is written in its place, re-indexed, and the persona cache is cleared so
    the next message uses it."""
    wiki, templates = _persona_dirs()
    try:
        backup = await asyncio.to_thread(restore_default_persona, wiki, templates)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="The default persona isn't included in this build.")
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Couldn't write persona.md ({exc.strerror or exc}).")
    if _state.memory_manager is not None:
        try:
            await asyncio.to_thread(
                _state.memory_manager.index_document, wiki / PERSONA_FILENAME, "wiki",
            )
        except Exception as exc:   # the file is written; the next startup re-indexes it
            logger.warning("Persona restore: re-index failed (%s).", exc)
    if _state.controller is not None:
        _state.controller.invalidate_persona_cache()
    return _persona_status_response(backup)


@app.get(
    "/settings/api-keys",
    response_model = ApiKeysStatusResponse,
    summary        = "Check which optional API keys are configured",
)
async def get_api_keys_status() -> ApiKeysStatusResponse:
    """
    Reports only whether each key is set (non-empty) — never the value
    itself. These keys (web_search / news_search / github_*) are consumed by
    the separate localist-mcp process; GITHUB_TOKEN is also read by this
    process, for the GitHub Watch Feed.
    """
    return _api_keys_status()


@app.put(
    "/settings/api-keys",
    response_model = ApiKeysUpdateResponse,
    summary        = "Set optional API keys (BRAVE/LANGSEARCH/NEWSAPI/GITHUB/OPENROUTER)",
)
async def put_api_keys(request: ApiKeysUpdateRequest) -> ApiKeysUpdateResponse:
    """
    Write each provided key to backend/.env (a field left unset is
    untouched; an empty string clears that key) and mirror it into this
    process's os.environ.

    Every key is checked before any is written, so a refused request changes
    nothing: a malformed key, or a GITHUB_TOKEN that GitHub itself rejects,
    is a 400 and the currently saved keys stay in place. A GITHUB_TOKEN that
    can't be verified (GitHub unreachable or rate limited) is saved anyway,
    with a warning, since an outage shouldn't block a save.

    Most of these keys are read by the separate localist-mcp process
    (mcp_server/web_search.py, mcp_server/news_search.py,
    mcp_server/github.py), which is told to re-read them after a write, so a
    new key takes effect without a restart. If that fails, the response says
    how to restart it. GITHUB_TOKEN is also read by this process, for the
    GitHub Watch Feed, and the os.environ mirror covers that.
    OPENROUTER_API_KEY is read only by this process (the openrouter runtime
    backend, §16.34): it is checked against OpenRouter like GITHUB_TOKEN,
    and handed to the live client when OpenRouter is active.
    """
    updates = {
        field: _normalize_api_key(_API_KEY_ENV_NAMES[field], value)
        for field, value in request.model_dump(exclude_unset=True).items()
        if value is not None
    }

    token_check: dict[str, Any] | None = None
    if updates.get("github_token"):
        token_check = await github_watch.validate_token(updates["github_token"])
        if token_check["status"] == "rejected":
            raise HTTPException(status_code=400, detail=token_check["message"])

    # Same contract for the OpenRouter key (§16.34): rejected → 400, nothing
    # saved; unreachable → saved with a warning.
    openrouter_check: dict[str, Any] | None = None
    if updates.get("openrouter_api_key"):
        openrouter_check = await asyncio.to_thread(
            validate_openrouter_key, updates["openrouter_api_key"],
        )
        if openrouter_check["status"] == "rejected":
            raise HTTPException(status_code=400, detail=openrouter_check["message"])

    failures: list[str] = []
    wrote_any = False          # any key localist-mcp reads
    for field, value in updates.items():
        env_key = _API_KEY_ENV_NAMES[field]
        try:
            _write_env_var(_PROJECT_ROOT, env_key, value)
        except OSError as exc:
            failures.append(f"Failed writing {env_key} to .env ({exc}).")
            continue
        os.environ[env_key] = value
        wrote_any = wrote_any or env_key not in _BACKEND_ONLY_API_KEYS

    notes: list[str] = list(failures)
    if token_check is not None and os.environ.get("GITHUB_TOKEN") == updates["github_token"]:
        if token_check["status"] == "valid":
            expires_on = token_check["expires_on"]
            notes.append(
                f"Connected to GitHub. This token expires {expires_on}." if expires_on
                else "Connected to GitHub."
            )
        else:
            notes.append(f"{token_check['message']} The token was saved anyway.")
    if "openrouter_api_key" in updates and os.environ.get("OPENROUTER_API_KEY") == updates["openrouter_api_key"]:
        # The OpenRouter key is read by this process, not localist-mcp: hand
        # it to the live client when OpenRouter is the active backend, so it
        # takes effect on the next request (a later switch builds its client
        # from os.environ).
        set_key = getattr(_state.runtime, "set_api_key", None)
        if callable(set_key):
            set_key(updates["openrouter_api_key"])
        if openrouter_check is not None and openrouter_check["status"] != "valid":
            notes.append(f"{openrouter_check['message']} The key was saved anyway.")
    if wrote_any and not await _reload_mcp_keys():
        notes.append(_mcp_restart_hint())
    warning = " ".join(notes) or None

    return ApiKeysUpdateResponse(**_api_keys_status().model_dump(), warning=warning)


# ---------------------------------------------------------------------------
# Daily News Brief  (docs/daily-news-brief-plan.md)
# ---------------------------------------------------------------------------

def _today_str() -> str:
    """Local calendar date, 'YYYY-MM-DD' — same local-time convention the
    [CURRENT DATETIME] prompt slot uses (prompt_builder.py), not UTC."""
    return datetime.datetime.now().astimezone().date().isoformat()


@app.get(
    "/news/preferences",
    response_model = NewsPreferencesResponse,
    summary        = "Read Daily News Brief preferences",
)
async def get_news_preferences() -> NewsPreferencesResponse:
    """Return current preferences, or defaults if the user has never set any."""
    mm = _require_memory_manager()
    prefs = await asyncio.to_thread(mm.get_news_preferences)
    if prefs is None:
        prefs = {"home_country": "us", "local_query": None, "topics": []}
    return NewsPreferencesResponse(
        home_country = prefs["home_country"],
        local_query  = prefs["local_query"],
        topics       = prefs["topics"],
        topic_pool   = news_brief.NEWS_TOPIC_LABELS,
        us_states    = list(news_brief.US_STATES),
    )


@app.put(
    "/news/preferences",
    response_model = NewsPreferencesResponse,
    summary        = "Set Daily News Brief preferences",
)
async def put_news_preferences(request: NewsPreferencesRequest) -> NewsPreferencesResponse:
    """
    Set home_country/local_query/topics. Does not touch an already-cached
    brief — changes take effect on the next generation (§4/§5).
    """
    mm = _require_memory_manager()

    if len(request.topics) != 3:
        raise HTTPException(
            status_code=422, detail="topics must have exactly 3 entries."
        )
    invalid = [t for t in request.topics if t not in news_brief.NEWS_TOPIC_POOL]
    if invalid:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown topic key(s): {invalid}. "
                   f"Valid: {sorted(news_brief.NEWS_TOPIC_POOL)}",
        )

    await asyncio.to_thread(
        mm.set_news_preferences,
        request.home_country.lower(), request.local_query, request.topics,
    )
    prefs = await asyncio.to_thread(mm.get_news_preferences)
    return NewsPreferencesResponse(
        home_country = prefs["home_country"],
        local_query  = prefs["local_query"],
        topics       = prefs["topics"],
        topic_pool   = news_brief.NEWS_TOPIC_LABELS,
        us_states    = list(news_brief.US_STATES),
    )


@app.get(
    "/news/brief/preview",
    response_model = NewsBriefPreviewResponse,
    summary        = "Read today's cached Daily News Brief, if any",
)
async def get_news_brief_preview() -> NewsBriefPreviewResponse:
    """
    Read-only, for the header button's hover popover. Never calls NewsAPI —
    only ever reads news_brief_cache (docs/daily-news-brief-plan.md §6).
    """
    mm = _require_memory_manager()
    cache = await asyncio.to_thread(mm.get_news_brief_cache)
    if cache is None or cache["brief_date"] != _today_str():
        return NewsBriefPreviewResponse(available=False)
    return NewsBriefPreviewResponse(
        available  = True,
        brief_date = cache["brief_date"],
        sections   = [NewsBriefSection(**s) for s in cache["content"]],
    )


@app.post(
    "/news/brief/open",
    response_model = NewsBriefOpenResponse,
    summary        = "Refresh today's Daily News Brief for the Live Feed panel",
)
async def post_news_brief_open() -> NewsBriefOpenResponse:
    """
    The Previews panel's "Daily News Brief Refresh" link handler.

    Always fetches a fresh brief and writes it to news_brief_cache (so
    GET /news/brief/preview reflects it) — deliberately not idempotent
    within a day, same rationale as before: pressing a link literally
    labeled "Refresh" should never silently reuse stale content.

    Does NOT touch chat_turns or conversation_log. An earlier revision
    also opened the brief as a synthetic chat_turns conversation and
    seeded conversation_log (Slot 6 working memory) with the full
    markdown, so the Chat Conversation UI displayed it and a same-session
    follow-up question had context. Removed 2026-07-24: once the
    per-article "Ask about this" button (§7.16) shipped, dumping the
    *entire* unscoped brief into a chat turn on every refresh became
    redundant noise — a user who wants to discuss a specific story now
    clicks that story instead.
    """
    mm = _require_memory_manager()
    today = _today_str()

    prefs = await asyncio.to_thread(mm.get_news_preferences)
    if prefs is None:
        prefs = {"home_country": "us", "local_query": None, "topics": []}

    sections = await news_brief.build_brief(
        prefs["home_country"], prefs["local_query"], prefs["topics"],
    )
    await asyncio.to_thread(mm.set_news_brief_cache, today, sections, None)

    return NewsBriefOpenResponse()


@app.get(
    "/github/watch/preview",
    response_model = GithubWatchPreviewResponse,
    summary        = "Read the cached GitHub Watch Feed, if any",
)
async def get_github_watch_preview() -> GithubWatchPreviewResponse:
    """
    Read-only, for the Previews panel's GitHub section. Never calls
    GitHub — only ever reads github_watch_cache.
    """
    mm = _require_memory_manager()
    cache = await asyncio.to_thread(mm.get_github_watch_cache)
    if cache is None:
        return GithubWatchPreviewResponse(available=False)
    return GithubWatchPreviewResponse(
        available    = True,
        generated_at = cache["generated_at"],
        repos        = [GithubWatchRepo(**r) for r in cache["content"]],
    )


@app.post(
    "/github/watch/refresh",
    response_model = GithubWatchOpenResponse,
    summary        = "Refresh the GitHub Watch Feed for the Previews panel",
)
async def post_github_watch_refresh() -> GithubWatchOpenResponse:
    """
    The Previews panel's GitHub section refresh handler.

    Always fetches a fresh feed and writes it to github_watch_cache (so
    GET /github/watch/preview reflects it) — same "a refresh always hits
    the network" rationale as POST /news/brief/open. github_watch.build_watch_feed()
    never raises (a missing GITHUB_TOKEN or a failed repo listing degrades
    to a single error entry — see its docstring), so there's no try/except
    needed here, same as news_brief.build_brief().
    """
    mm = _require_memory_manager()
    pinned = await asyncio.to_thread(mm.get_pinned_github_repos)
    repos = await github_watch.build_watch_feed(pinned_full_names=pinned)
    await asyncio.to_thread(mm.set_github_watch_cache, repos)

    return GithubWatchOpenResponse()


_PINNED_REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$")
_PINNED_REPOS_MAX = 20


@app.get(
    "/github/watch/pinned-repos",
    response_model = PinnedGithubReposResponse,
    summary        = "Read the user's pinned GitHub repos",
)
async def get_pinned_github_repos() -> PinnedGithubReposResponse:
    """
    Local-only, no GitHub call — pinned repos are release-tracked
    independent of GitHub's Watch/subscriptions relationship (no email
    noise), merged into the feed by POST /github/watch/refresh.
    """
    mm = _require_memory_manager()
    repos = await asyncio.to_thread(mm.get_pinned_github_repos)
    return PinnedGithubReposResponse(repos=repos)


@app.put(
    "/github/watch/pinned-repos",
    response_model = PinnedGithubReposResponse,
    summary        = "Set the user's pinned GitHub repos",
)
async def put_pinned_github_repos(
    request: PinnedGithubReposRequest,
) -> PinnedGithubReposResponse:
    """
    Full-list replace. Does not touch an already-cached watch feed —
    changes take effect on the next POST /github/watch/refresh, same
    "changes take effect on the next generation" posture as
    PUT /news/preferences.
    """
    mm = _require_memory_manager()

    if len(request.repos) > _PINNED_REPOS_MAX:
        raise HTTPException(
            status_code=422,
            detail=f"repos must have at most {_PINNED_REPOS_MAX} entries, "
                   f"got {len(request.repos)}.",
        )
    invalid = [r for r in request.repos if not _PINNED_REPO_RE.match(r)]
    if invalid:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid repo slug(s), expected 'owner/repo': {invalid}",
        )
    lowered = [r.lower() for r in request.repos]
    if len(lowered) != len(set(lowered)):
        raise HTTPException(
            status_code=422, detail="repos must not contain duplicates."
        )

    await asyncio.to_thread(mm.set_pinned_github_repos, request.repos)
    repos = await asyncio.to_thread(mm.get_pinned_github_repos)
    return PinnedGithubReposResponse(repos=repos)


# ---------------------------------------------------------------------------
# Calendar (PLAN_calendar.md, Phase 1, 2026-12-23)
#
# The sidebar calendar's reminders and important dates. These endpoints are
# the non-AI way in: the sidebar calls them directly, with no planner and no
# model. Dates are local YYYY-MM-DD, times HH:MM (24-hour). Shape checks are
# here; CalendarStore re-checks everything and its ValueErrors become 422s.
# ---------------------------------------------------------------------------

_CALENDAR_MONTH_RE = r"^\d{4}-(0[1-9]|1[0-2])$"


class CalendarEntryCreateRequest(BaseModel):
    """Body for POST /calendar."""
    title:  str                              = Field(min_length=1, max_length=calendar_store.TITLE_MAX)
    date:   str                              = Field(description="YYYY-MM-DD, local date")
    time:   str | None                       = Field(default=None, description="HH:MM, 24-hour; omit for all day")
    kind:   Literal["reminder", "date"]      = "reminder"
    repeat: Literal["none", "weekly", "monthly", "yearly"] = "none"
    notes:  str | None                       = Field(default=None, max_length=calendar_store.NOTES_MAX)


class CalendarEntryUpdateRequest(BaseModel):
    """Body for PATCH /calendar/{id}. Only the fields sent change; "time":
    null clears the time (all day)."""
    title:  str | None                       = Field(default=None, min_length=1, max_length=calendar_store.TITLE_MAX)
    date:   str | None                       = None
    time:   str | None                       = None
    kind:   Literal["reminder", "date"] | None = None
    repeat: Literal["none", "weekly", "monthly", "yearly"] | None = None
    notes:  str | None                       = Field(default=None, max_length=calendar_store.NOTES_MAX)
    done:   StrictBool | None                = None
    occurs_on: str | None                    = Field(
        default=None,
        description="YYYY-MM-DD: the occurrence `done` ticks. Required with "
                    "`done` on a repeating entry (done is kept per occurrence, "
                    "PLAN_calendar.md Part 2); on a one-off entry it must be "
                    "the entry's date if given.",
    )


class CalendarEntryResponse(BaseModel):
    id:         int
    title:      str
    date:       str
    time:       str | None
    kind:       str
    repeat:     str
    notes:      str | None
    done:       bool
    source:     str
    task_id:    str | None
    episode_id: int | None
    created_at: float
    updated_at: float
    occurs_on:  str | None = Field(
        default=None,
        description="The day this occurrence falls on; differs from date only "
                    "for a repeating entry shown on a later day. With it, "
                    "`done` is that occurrence's own state.",
    )


class CalendarMonthResponse(BaseModel):
    month:       str
    today:       str
    entries:     list[CalendarEntryResponse]
    marked_days: list[str] = Field(description="Days in the month with at least one entry, for shading.")


class CalendarUpcomingResponse(BaseModel):
    start:   str
    end:     str
    entries: list[CalendarEntryResponse]


class CalendarDeleteResponse(BaseModel):
    deleted: bool
    id:      int


def _calendar_store() -> calendar_store.CalendarStore:
    """A store that also keeps each entry as an expiring episodic memory
    (PLAN_calendar.md §5), embedded with the active embedding source like
    any other memory write."""
    mm = _require_memory_manager()
    writer = EpisodicMemoryWriter(
        db_path        = mm._db_path,
        embed_fn       = mm.embed_fn,
        memory_md_path = _memory_md_path(),
    )
    return calendar_store.CalendarStore(mm._db_path, memory_writer=writer)


@app.get(
    "/calendar",
    response_model = CalendarMonthResponse,
    summary        = "Calendar entries for one month",
)
async def get_calendar_month(
    month: str | None = Query(default=None, pattern=_CALENDAR_MONTH_RE, description="YYYY-MM; default this month"),
) -> CalendarMonthResponse:
    store = _calendar_store()
    today = calendar_store.today()
    year, mon = (int(month[:4]), int(month[5:])) if month else (today.year, today.month)
    occurrences = await asyncio.to_thread(store.month, year, mon)
    return CalendarMonthResponse(
        month       = f"{year:04d}-{mon:02d}",
        today       = today.isoformat(),
        entries     = [CalendarEntryResponse(**o.to_dict()) for o in occurrences],
        marked_days = sorted({o.occurs_on for o in occurrences}),
    )


@app.get(
    "/calendar/upcoming",
    response_model = CalendarUpcomingResponse,
    summary        = "Not-done calendar entries from today on",
)
async def get_calendar_upcoming(
    days: int = Query(default=7, ge=0, le=366),
) -> CalendarUpcomingResponse:
    store = _calendar_store()
    start = calendar_store.today()
    occurrences = await asyncio.to_thread(store.upcoming, start, days)
    return CalendarUpcomingResponse(
        start   = start.isoformat(),
        end     = (start + datetime.timedelta(days=days)).isoformat(),
        entries = [CalendarEntryResponse(**o.to_dict()) for o in occurrences],
    )


@app.post(
    "/calendar",
    response_model = CalendarEntryResponse,
    status_code    = 201,
    summary        = "Add a calendar entry",
)
async def post_calendar_entry(request: CalendarEntryCreateRequest) -> CalendarEntryResponse:
    store = _calendar_store()
    try:
        entry = await asyncio.to_thread(
            store.save_entry,
            title=request.title, date=request.date, time=request.time,
            kind=request.kind, repeat=request.repeat, notes=request.notes,
            source="manual",
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return CalendarEntryResponse(**entry.to_dict())


@app.patch(
    "/calendar/{entry_id}",
    response_model = CalendarEntryResponse,
    summary        = "Change a calendar entry",
)
async def patch_calendar_entry(
    entry_id: int, request: CalendarEntryUpdateRequest,
) -> CalendarEntryResponse:
    store = _calendar_store()
    changes = request.model_dump(exclude_unset=True)
    if changes.get("done", True) is None:
        changes.pop("done")
    occurs_on = changes.pop("occurs_on", None)
    try:
        entry = await asyncio.to_thread(
            store.update_entry, entry_id, occurs_on=occurs_on, **changes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    if entry is None:
        raise HTTPException(status_code=404, detail=f"No calendar entry {entry_id}.")
    # A ticked occurrence answers with that occurrence's done state; the
    # row's own flag stays 0 on a repeating entry.
    if occurs_on is not None:
        occurrence = await asyncio.to_thread(store.get_occurrence, entry_id, occurs_on)
        if occurrence is not None:
            return CalendarEntryResponse(**occurrence.to_dict())
    return CalendarEntryResponse(**entry.to_dict())


@app.delete(
    "/calendar/{entry_id}",
    response_model = CalendarDeleteResponse,
    summary        = "Delete a calendar entry",
)
async def delete_calendar_entry(entry_id: int) -> CalendarDeleteResponse:
    store = _calendar_store()
    deleted = await asyncio.to_thread(store.delete_entry, entry_id)
    if deleted is None:
        raise HTTPException(status_code=404, detail=f"No calendar entry {entry_id}.")
    return CalendarDeleteResponse(deleted=True, id=entry_id)


@app.get(
    "/hacker-news/top/preview",
    response_model = HackerNewsPreviewResponse,
    summary        = "Read the cached Hacker News top-stories feed, if any",
)
async def get_hacker_news_preview() -> HackerNewsPreviewResponse:
    """
    Read-only, for the Previews panel's Hacker News section. Never calls
    Hacker News — only ever reads hacker_news_cache.
    """
    mm = _require_memory_manager()
    cache = await asyncio.to_thread(mm.get_hacker_news_cache)
    if cache is None:
        return HackerNewsPreviewResponse(available=False)
    return HackerNewsPreviewResponse(
        available    = True,
        generated_at = cache["generated_at"],
        stories      = [HackerNewsStory(**s) for s in cache["content"]],
    )


@app.post(
    "/hacker-news/top/refresh",
    response_model = HackerNewsOpenResponse,
    summary        = "Refresh the Hacker News top-stories feed for the Previews panel",
)
async def post_hacker_news_refresh() -> HackerNewsOpenResponse:
    """
    The Previews panel's Hacker News section refresh handler.

    Always fetches a fresh feed and writes it to hacker_news_cache (so
    GET /hacker-news/top/preview reflects it) — same "a refresh always
    hits the network" rationale as POST /github/watch/refresh.
    hacker_news.build_top_stories() never raises (a failed top-story
    listing degrades to a single error entry — see its docstring), so no
    try/except is needed here, same as github_watch.build_watch_feed().
    """
    mm = _require_memory_manager()
    stories = await hacker_news.build_top_stories()
    await asyncio.to_thread(mm.set_hacker_news_cache, stories)

    return HackerNewsOpenResponse()


@app.get(
    "/chat/history",
    response_model = ChatHistoryResponse,
    summary        = "List chat_turns, optionally full-text filtered",
)
async def get_chat_history(
    q:               str | None = None,
    limit:           int         = 50,
    offset:          int         = 0,
    conversation_id: str | None = None,
    mode:            Literal["keyword", "semantic"] = "keyword",
    min_score:       float       = 0.3,
    date_from:       float | None = None,
    date_to:         float | None = None,
    has_tool_result: bool         = False,
) -> ChatHistoryResponse:
    """
    Return a paginated list of chat_turns, newest first.

    Query parameters
    ----------------
    q               : optional search string. mode="keyword" matches via
                      chat_turns_fts; mode="semantic" scores via cosine
                      similarity over the stored embedding column.
    limit           : max results (default 50, max 200)
    offset          : pagination offset (default 0)
    conversation_id : optional conversation_id filter — when provided, restricts
                      results to one conversation; when omitted, searches/lists
                      across all conversations.
    mode            : "keyword" (default) or "semantic". Silently falls back to
                      keyword search when no embed_fn is configured or
                      chat_turns is flagged stale — see MemoryManager.get_chat_turns().
    min_score       : mode="semantic" only — minimum cosine score to include
                      a result (default 0.3).
    date_from       : optional inclusive lower bound on created_at (unix seconds).
    date_to         : optional inclusive upper bound on created_at (unix seconds).
    has_tool_result : when true, restricts to turns carrying a chart, pending_diffs,
                      or workflow_id in metadata — see MemoryManager.get_chat_turns().

    Read-only — no eviction/deletion happens here.
    """
    mm = _require_memory_manager()
    limit = min(limit, 200)

    rows, total = await asyncio.to_thread(
        mm.get_chat_turns, query=q, limit=limit, offset=offset,
        conversation_id=conversation_id, mode=mode, min_score=min_score,
        date_from=date_from, date_to=date_to, has_tool_result=has_tool_result,
    )

    return ChatHistoryResponse(
        turns  = [ChatTurnItem(**row) for row in rows],
        total  = total,
        offset = offset,
        limit  = limit,
    )


@app.get(
    "/chat/history/conversations",
    response_model = ConversationListResponse,
    summary        = "List distinct conversations, newest first",
)
async def get_conversations() -> ConversationListResponse:
    """
    Return one summary row per distinct conversation_id, ordered by
    last_created_at descending — used to populate the Chat tab's
    conversation sub-list in the sidebar.

    Read-only.
    """
    mm = _require_memory_manager()
    rows = await asyncio.to_thread(mm.get_conversations)
    return ConversationListResponse(
        conversations = [ConversationSummary(**row) for row in rows]
    )


@app.delete(
    "/chat/history/conversations/{conversation_id}",
    response_model = ConversationDeleteResponse,
    summary        = "Delete a conversation and all its turns",
)
async def delete_conversation(conversation_id: str) -> ConversationDeleteResponse:
    """
    Permanently delete every chat_turns row for conversation_id (and its FTS
    entries, via the chat_turns_ad trigger). Used by the sidebar's per-row
    delete button.
    """
    mm = _require_memory_manager()
    turns_deleted = await asyncio.to_thread(mm.delete_conversation, conversation_id)
    if turns_deleted == 0:
        raise HTTPException(status_code=404, detail=f"Conversation not found: {conversation_id}")

    return ConversationDeleteResponse(conversation_id=conversation_id, turns_deleted=turns_deleted)


# ---------------------------------------------------------------------------
# SSE streaming helper
# ---------------------------------------------------------------------------

async def _stream_task(
    controller:         ControllerAgent,
    runtime:            BaseRuntimeClient,
    task_dict:          dict[str, Any],
    task_id:            str,
    conversation_id:    str,
    conversation_title: str | None = None,
    attachment_ids:     list[str] | None = None,
) -> AsyncIterator[str]:
    """
    Async generator that drives the streaming endpoint.

    Pipeline
    --------
    1.  Emit a "Planning..." status event.
    2.  Run the full handle_task() pipeline in a thread pool.
    3.  Emit a "Streaming answer…" status event.
    4.  Replay the completed answer word-by-word as token events.
    5.  Emit sources, done, and the [DONE] sentinel.
    """

    def _sse(payload: dict[str, Any]) -> str:
        return f"data: {json.dumps(payload)}\n\n"

    yield _sse({"type": "status", "message": "Planning task…", "task_id": task_id})

    _persist_chat_turn(
        "user", task_dict["instruction"], task_id, conversation_id,
        metadata           = _user_turn_metadata(attachment_ids or []),
        conversation_title = conversation_title,
    )

    # Route in a separate thread — some priority branches call embed_fn / infer().
    try:
        plan = await asyncio.to_thread(
            controller.route_task,
            task_dict["instruction"],
            task_dict.get("context", {}),
        )
    except Exception as exc:
        logger.exception("Error during routing for task %s.", task_id)
        yield _sse({"type": "error", "message": str(exc), "task_id": task_id})
        yield "data: [DONE]\n\n"
        return

    yield _sse({
        "type":    "status",
        "message": f"Routed to {plan.agent}",
        "task_id": task_id,
    })

    # Execute the precomputed plan with real per-token streaming.
    #
    # Bridge design: asyncio.Queue + loop.call_soon_threadsafe
    # --------------------------------------------------------
    # ConversationalAgent.run() calls on_token(chunk) from a worker thread
    # (via asyncio.to_thread).  call_soon_threadsafe schedules a put_nowait
    # on the asyncio.Queue from that thread so we can await items on the
    # event loop side without crossing the thread boundary per-get.  This
    # avoids the overhead of wrapping every queue.get() in asyncio.to_thread.
    # For agents that never call on_token (e.g. WikiAgent), the queue stays
    # empty and the drain loop terminates immediately once the producer task
    # is done — no stall.

    event_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    loop = asyncio.get_event_loop()

    def on_token(chunk: str) -> None:
        loop.call_soon_threadsafe(event_queue.put_nowait, {"_kind": "token", "chunk": chunk})

    def on_status(message: str) -> None:
        loop.call_soon_threadsafe(event_queue.put_nowait, {"_kind": "status", "message": message})

    def on_answer_ready(result_dict: dict[str, Any]) -> None:
        loop.call_soon_threadsafe(
            event_queue.put_nowait, {"_kind": "answer_ready", "result": result_dict}
        )

    # The answer guard caught a non-answer (junk, empty, "Let me search…"
    # stub) after its tokens were already streamed, and is about to retry:
    # tell the client to clear what it has shown so the retry's tokens don't
    # land after the junk.
    def on_answer_reset() -> None:
        loop.call_soon_threadsafe(event_queue.put_nowait, {"_kind": "answer_reset"})

    # Follow-up buttons the model suggested (PLAN_followup_suggestions.md
    # Phase B): they arrive after 'done', while the memory hooks run.
    def on_suggestions(suggestions: list[dict[str, str]]) -> None:
        loop.call_soon_threadsafe(
            event_queue.put_nowait, {"_kind": "suggestions", "suggestions": suggestions}
        )

    def _drain_item(item: dict[str, Any]) -> str:
        if item["_kind"] == "status":
            return _sse({"type": "status", "message": item["message"], "task_id": task_id})
        if item["_kind"] == "answer_reset":
            return _sse({"type": "answer_reset", "task_id": task_id})
        return _sse({"type": "token", "token": item["chunk"]})

    producer_task: asyncio.Task[dict[str, Any]] = asyncio.create_task(
        asyncio.to_thread(
            controller.handle_task_with_plan,
            task_dict,
            plan,
            on_token=on_token,
            on_status=on_status,
            on_answer_ready=on_answer_ready,
            on_answer_reset=on_answer_reset,
            on_suggestions=on_suggestions,
        )
    )

    # Tracks whether sources+done were already emitted via on_answer_ready.
    # When True, the post-hook [DONE] sentinel closes the stream without
    # re-emitting those events; failure events are only logged, not sent.
    answer_ready_emitted = False

    # Drain events while producer runs
    while not producer_task.done():
        try:
            item = await asyncio.wait_for(event_queue.get(), timeout=0.05)
            if item["_kind"] == "answer_ready":
                # Answer is complete — emit sources+done immediately so the
                # client unblocks before memory hooks finish.
                answer_ready_emitted = True
                rd = item["result"]
                yield _sse({"type": "sources", "sources": rd.get("sources", [])})
                yield _sse({
                    "type":     "done",
                    "task_id":  task_id,
                    "status":   rd.get("status", "complete"),
                    "metadata": rd.get("metadata", {}),
                    "answer":   rd.get("answer", ""),
                })
                _persist_chat_turn(
                    "assistant", rd.get("answer", ""), task_id, conversation_id,
                    sources  = rd.get("sources"),
                    metadata = rd.get("metadata"),
                )
            elif item["_kind"] == "suggestions":
                # Sent even after 'done', and saved onto the reply so a
                # reopened conversation shows them.
                yield _sse({"type": "suggestions", "task_id": task_id, "suggestions": item["suggestions"]})
                if answer_ready_emitted and _state.memory_manager is not None:
                    try:
                        _state.memory_manager.set_chat_turn_suggestions(task_id, item["suggestions"])
                    except Exception:
                        logger.warning("Failed to save follow-up suggestions for task %s.", task_id, exc_info=True)
            elif not answer_ready_emitted:
                # Relay token/status events only before 'done' is sent; silently
                # drop post-done hook status events (e.g. "Updating working memory…")
                # to avoid flickering the task status back to 'planning'.
                yield _drain_item(item)
        except asyncio.TimeoutError:
            pass

    # Collect result / surface exception
    try:
        result: dict[str, Any] = await producer_task
    except Exception as exc:
        if answer_ready_emitted:
            # Error occurred in post-answer hooks — answer already sent, so do
            # not attempt to emit an error event over an already-closed stream.
            logger.exception(
                "Error in post-answer hooks for task %s (answer already sent).", task_id
            )
        else:
            logger.exception("Error during planning/dispatch for task %s.", task_id)
            yield _sse({"type": "error", "message": str(exc), "task_id": task_id})
        # The pipeline (including post-answer hooks) has stopped running one
        # way or another — signal task_complete so the client can re-enable
        # input rather than waiting indefinitely.
        yield _sse({"type": "task_complete", "task_id": task_id})
        yield "data: [DONE]\n\n"
        return

    # Drain any events queued between the last poll and task completion.
    # Skip answer_ready (already handled) and post-done hook events.
    while not event_queue.empty():
        item = event_queue.get_nowait()
        if item["_kind"] == "suggestions":
            yield _sse({"type": "suggestions", "task_id": task_id, "suggestions": item["suggestions"]})
            if answer_ready_emitted and _state.memory_manager is not None:
                try:
                    _state.memory_manager.set_chat_turn_suggestions(task_id, item["suggestions"])
                except Exception:
                    logger.warning("Failed to save follow-up suggestions for task %s.", task_id, exc_info=True)
        elif item["_kind"] not in ("answer_ready",) and not answer_ready_emitted:
            yield _drain_item(item)

    if answer_ready_emitted:
        # sources+done were already sent early; the pipeline (including
        # post-answer episodic/working-state hooks) has now actually
        # finished, since we're past `await producer_task`. Signal that
        # distinctly so the client can tell "answer visible" apart from
        # "fully done" and re-enable input only now.
        yield _sse({"type": "task_complete", "task_id": task_id})
        yield "data: [DONE]\n\n"
        return

    if result.get("status") == "failed":
        yield _sse({
            "type":    "error",
            "message": result.get("error", "Task failed during planning or dispatch."),
            "task_id": task_id,
        })
        yield _sse({"type": "task_complete", "task_id": task_id})
        yield "data: [DONE]\n\n"
        return

    _persist_chat_turn(
        "assistant", result.get("answer", ""), task_id, conversation_id,
        sources  = result.get("sources"),
        metadata = result.get("metadata"),
    )

    yield _sse({"type": "sources",  "sources": result.get("sources", [])})
    yield _sse({
        "type":     "done",
        "task_id":  task_id,
        "status":   result.get("status", "complete"),
        "metadata": result.get("metadata", {}),
        "answer":   result.get("answer", ""),
    })
    # No on_answer_ready path was taken (e.g. non-conversational agent) —
    # 'done' above already reflects the fully-resolved pipeline, but emit
    # task_complete too so the client's completion signal is uniform across
    # both paths.
    yield _sse({"type": "task_complete", "task_id": task_id})
    yield "data: [DONE]\n\n"


# ---------------------------------------------------------------------------
# Global exception handler
# ---------------------------------------------------------------------------

@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled exception on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code = 500,
        content     = {
            "detail": str(exc),
            "path":   str(request.url.path),
        },
    )


# ---------------------------------------------------------------------------
# Dev entrypoint
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app",
        host      = "127.0.0.1",
        port      = 8001,
        reload    = True,
        log_level = "info",
    )