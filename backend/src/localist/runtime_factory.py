"""
Localist — RuntimeFactory
======================
A single entry point that constructs the correct runtime client based on
a backend identifier string.

Layer placement
---------------
  main.py (lifespan startup)  →  runtime_factory.py  →  concrete clients
                                                         (OMLXRuntimeClient,
                                                          OllamaRuntimeClient, …)

Architectural contract
----------------------
- Called once at application startup inside main.py's lifespan function.
- Returns a BaseRuntimeClient-conforming object.
- The Controller, Planner, Synthesizer, and all sub-agents receive this
  object typed as BaseRuntimeClient — they never see the concrete class.
- Adding a new backend requires only: (a) writing a new concrete client
  that satisfies BaseRuntimeClient, (b) adding an entry to _REGISTRY below.
  Nothing else in the stack changes.

Usage in main.py
----------------
The lifespan function constructs the active runtime via:

    from .runtime_factory import create_runtime

    runtime = create_runtime(
        backend  = settings.runtime_backend,   # "omlx" | "ollama" | "openrouter"
        settings = settings,
    )

Settings integration
--------------------
Add one field to the Settings class in main.py:

    runtime_backend: str = "omlx"   # override with LOCALIST_RUNTIME_BACKEND

All other settings fields (chat_model, embedding_model, …) remain as-is.
The factory reads only the fields relevant to the chosen backend, so
unused fields are silently ignored.
"""

from __future__ import annotations

import logging
from typing import Any

from .base_runtime_client import BaseRuntimeClient

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Backend registry
# ---------------------------------------------------------------------------
# Maps the backend string (from LOCALIST_RUNTIME_BACKEND / Settings) to a
# zero-argument factory callable that returns a configured client.
#
# Concrete client imports are deferred inside the factory functions so that
# importing runtime_factory.py never triggers a heavy import chain for a
# backend that isn't being used.  This keeps startup fast and keeps optional
# dependencies (e.g. oMLX's SDK) from failing the import if not installed.

def _make_omlx(kwargs: dict[str, Any]) -> BaseRuntimeClient:
    """
    Construct an OMLXRuntimeClient from flattened settings kwargs.

    embedding_model is threaded through like the other two backends —
    OMLXRuntimeClient itself already supports a configured embedding_model
    (its constructor and embed() work correctly); this factory function
    just passes the kwarg on. Defaults to "" ("not yet configured"),
    matching OMLXRuntimeClient.DEFAULT_EMBEDDING_MODEL.
    """
    from .omlx_runtime_client import OMLXRuntimeClient
    return OMLXRuntimeClient(
        chat_model      = kwargs.get("chat_model") or "gemma-4-e4b-it-4bit",
        embedding_model = kwargs.get("embedding_model", ""),
        base_url        = kwargs.get("omlx_url",        "http://127.0.0.1:8000"),
        request_timeout = kwargs.get("request_timeout", 30.0),
        stream_timeout  = kwargs.get("stream_timeout",  60.0),
    )


def _make_ollama(kwargs: dict[str, Any]) -> BaseRuntimeClient:
    """Construct an OllamaRuntimeClient from flattened settings kwargs."""
    from .ollama_runtime_client import (
        DEFAULT_KEEP_ALIVE, OllamaRuntimeClient, normalize_keep_alive,
    )
    # A bad hand-edited LOCALIST_OLLAMA_KEEP_ALIVE must not stop the backend
    # from starting — fall back to "off" (Ollama's own default) and say so.
    try:
        keep_alive = normalize_keep_alive(kwargs.get("ollama_keep_alive"))
    except ValueError as exc:
        logger.warning("RuntimeFactory: %s — using %r.", exc, DEFAULT_KEEP_ALIVE)
        keep_alive = DEFAULT_KEEP_ALIVE

    # Hybrid inference (§16.37): local model until a conversation passes the
    # token cap, then the cloud model. An incomplete or invalid hybrid
    # config must not stop the backend from starting either — fall back to
    # the plain single-model client below and say why.
    if kwargs.get("ollama_hybrid_enabled"):
        from .ollama_hybrid import DEFAULT_HYBRID_TOKEN_CAP, HybridOllamaRuntimeClient
        try:
            return HybridOllamaRuntimeClient.build(
                local_model     = kwargs.get("ollama_hybrid_local_model") or "",
                cloud_model     = kwargs.get("ollama_hybrid_cloud_model") or "",
                token_cap       = kwargs.get("ollama_hybrid_token_cap") or DEFAULT_HYBRID_TOKEN_CAP,
                embedding_model = kwargs.get("embedding_model", ""),
                base_url        = kwargs.get("ollama_url",      "http://localhost:11434"),
                request_timeout = kwargs.get("request_timeout", 30.0),
                stream_timeout  = kwargs.get("stream_timeout",  60.0),
                keep_alive      = keep_alive,
            )
        except ValueError as exc:
            logger.warning(
                "RuntimeFactory: hybrid inference is on but its settings are "
                "invalid (%s) — using the single chat model instead.", exc,
            )

    return OllamaRuntimeClient(
        chat_model      = kwargs.get("chat_model") or "",
        embedding_model = kwargs.get("embedding_model", ""),
        base_url        = kwargs.get("ollama_url",      "http://localhost:11434"),
        request_timeout = kwargs.get("request_timeout", 30.0),
        stream_timeout  = kwargs.get("stream_timeout",  60.0),
        keep_alive      = keep_alive,
        local_history_tokens = kwargs.get("local_history_tokens"),
    )


def _make_openrouter(kwargs: dict[str, Any]) -> BaseRuntimeClient:
    """
    Construct an OpenRouterRuntimeClient (§16.33) — a hosted, chat-only
    backend. The API key is the OPENROUTER_API_KEY secret, read from the
    process environment at construction time (set from .env at startup, or by
    PUT /settings/api-keys) unless passed explicitly as openrouter_api_key.
    embedding_model is ignored: this backend's embeddings come from local
    Ollama (embedding_host_for() below).
    """
    import os
    from .openrouter_runtime_client import DEFAULT_CHAT_MODEL, OpenRouterRuntimeClient
    api_key = kwargs.get("openrouter_api_key")
    return OpenRouterRuntimeClient(
        chat_model      = kwargs.get("chat_model") or DEFAULT_CHAT_MODEL,
        api_key         = api_key if api_key is not None else os.environ.get("OPENROUTER_API_KEY", ""),
        request_timeout = kwargs.get("request_timeout", 30.0),
        stream_timeout  = kwargs.get("stream_timeout",  60.0),
    )


# Registry maps backend name → factory function.
# All entries must return a BaseRuntimeClient-conforming object.
_REGISTRY: dict[str, Any] = {
    "omlx":       _make_omlx,
    "ollama":     _make_ollama,
    "openrouter": _make_openrouter,
}


# ---------------------------------------------------------------------------
# Embedding host (docs/architecture/16-runtime-backend-layer.md §16.32)
# ---------------------------------------------------------------------------
# Backends whose own client can serve embeddings. Any registered backend NOT
# listed here is chat-only (a hosted chat API): its embeddings come from the
# local fallback host below, never from the remote service, so "embeddings
# always run locally" holds whichever chat backend is active.
_EMBEDDING_CAPABLE: frozenset[str] = frozenset({"omlx", "ollama"})

# Where a chat-only backend's embeddings come from: the local Ollama daemon,
# through an embed-only client built with Ollama's own embedding pin.
LOCAL_EMBEDDING_FALLBACK = "ollama"


def embedding_host_for(backend: str) -> str:
    """
    The backend whose embed() serves embeddings while `backend` is the chat
    backend: `backend` itself when it can embed, otherwise
    LOCAL_EMBEDDING_FALLBACK.
    """
    key = backend.strip().lower()
    return key if key in _EMBEDDING_CAPABLE else LOCAL_EMBEDDING_FALLBACK


# ---------------------------------------------------------------------------
# Public factory function
# ---------------------------------------------------------------------------

def create_runtime(
    backend:  str,
    **kwargs: Any,
) -> BaseRuntimeClient:
    """
    Construct and return the runtime client for the given backend.

    Parameters
    ----------
    backend:
        Backend identifier string.  Case-insensitive.
        Supported values: "omlx", "ollama", "openrouter".
        New backends are added by inserting an entry into _REGISTRY.

    **kwargs:
        Configuration forwarded to the concrete client constructor.
        The factory function for each backend extracts only the keys it
        needs; unrecognised keys are silently ignored.

        Common keys (used by both backends):
            chat_model (str)       — model ID for chat completions
            embedding_model (str)  — model ID for embeddings; honored by
                                      both backends ("omlx", "ollama")
            request_timeout (float)
            stream_timeout (float)

        oMLX-specific keys:
            omlx_url (str) — base URL of the oMLX server

        Ollama-specific keys:
            ollama_url (str)        — base URL of the Ollama daemon
            ollama_keep_alive (str) — "Keep model loaded" choice, one of
                                      ollama_runtime_client.KEEP_ALIVE_CHOICES
                                      ("off" = Ollama's own default)
            ollama_hybrid_enabled (bool)    — hybrid inference on (§16.37);
                                              builds a HybridOllamaRuntimeClient
            ollama_hybrid_local_model (str) — local (non "-cloud") model
            ollama_hybrid_cloud_model (str) — "-cloud" model
            ollama_hybrid_token_cap (int)   — conversation size that moves
                                              a conversation to cloud
            local_history_tokens (int)      — history ceiling for a local
                                              Ollama model (§16.38)

    Returns
    -------
    BaseRuntimeClient
        A configured, ready-to-use runtime client.

    Raises
    ------
    ValueError
        If the backend string is not in the registry.

    Example
    -------
    # In main.py lifespan:
    runtime = create_runtime(
        backend         = settings.runtime_backend,
        chat_model      = settings.chat_model,
        embedding_model = settings.embedding_model,
        omlx_url        = settings.omlx_url,
        request_timeout = settings.request_timeout,
        stream_timeout  = settings.stream_timeout,
    )
    """
    key = backend.strip().lower()

    if key not in _REGISTRY:
        supported = ", ".join(f'"{k}"' for k in sorted(_REGISTRY))
        raise ValueError(
            f"Unknown runtime backend: {backend!r}. "
            f"Supported backends: {supported}. "
            f"To add a new backend, insert an entry into _REGISTRY in runtime_factory.py."
        )

    logger.info("RuntimeFactory: constructing '%s' runtime client.", key)
    client = _REGISTRY[key](kwargs)

    # Sanity-check at construction time — catches misconfigured concrete
    # classes before the first request hits.
    assert isinstance(client, BaseRuntimeClient), (
        f"_REGISTRY['{key}'] returned an object that does not satisfy "
        f"BaseRuntimeClient.  Check the factory function for '{key}'."
    )

    logger.info("RuntimeFactory: '%s' client ready — %r", key, client)
    return client


# ---------------------------------------------------------------------------
# Registry introspection (used by GET /agents equivalent for runtimes)
# ---------------------------------------------------------------------------

def available_backends() -> list[str]:
    """Return the list of registered backend names in sorted order."""
    return sorted(_REGISTRY.keys())
