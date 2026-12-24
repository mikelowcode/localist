"""
Localist — OllamaRuntimeClient
===========================
Concrete implementation of BaseRuntimeClient for a local Ollama server.

Layer placement
---------------
  ControllerAgent / Sub-agents  →  OllamaRuntimeClient  →  Ollama HTTP API
                                                            (local only)

Architectural contract
----------------------
- Implements BaseRuntimeClient (base_runtime_client.py).
- No FastAPI imports.  No agent logic.  Pure transport + normalisation.
- Normalises Ollama's response shapes to the same types that
  OMLXRuntimeClient returns, so the Controller and agents are completely
  unaware of which backend is active.
- All network/decode errors are caught and re-raised as RuntimeError —
  the same contract as OMLXRuntimeClient.

Ollama integration notes
--------------------------
Ollama exposes its own native HTTP API (not OpenAI-compatible), so the
transport code here is structurally different from oMLX in two places:

  - Model listing: GET /api/tags returns {"models": [{"model": "...", ...}]}
    — a "models" list keyed by "model" (plus a duplicate "name" field) —
    not the OpenAI-style {"data": [{"id": "..."}]} shape.
  - Streaming: POST /api/chat with "stream": true returns NDJSON (one raw
    JSON object per line), not an SSE "data: {...}" envelope.  Each line
    carries the next content delta at message.content, and the final line
    is marked "done": true.  This is NOT the same wire format as oMLX's
    SSE stream, so _iter_sse_chunks is not reusable here — this module
    implements its own line-delimited JSON parser (_iter_ndjson_chunks).

embed() calls Ollama's native POST /api/embed endpoint, which is also
structurally different from oMLX:

  - Response shape: {"embeddings": [[...]], ...} — a plural "embeddings"
    key holding a list of vectors (batch-shaped), not the OpenAI-style
    {"data": [{"embedding": [...]}]} shape oMLX uses. This client
    only ever sends a single string as "input", so it extracts index 0
    of that list.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import time
from typing import Generator, Iterator

import requests

from .openai_compat import build_messages
from .base_runtime_client import RuntimeUnavailableError
from .completion_record import CompletionRecorder, make_record

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Confirmed base URL — GET /api/tags returns HTTP 200 at this address.
# Override via the base_url constructor argument.
_DEFAULT_BASE_URL = "http://localhost:11434"

_CHAT_PATH  = "/api/chat"
_TAGS_PATH  = "/api/tags"
_SHOW_PATH  = "/api/show"
_EMBED_PATH = "/api/embed"
_PS_PATH       = "/api/ps"
_GENERATE_PATH = "/api/generate"
_UNLOAD_WAIT_SECONDS = 10.0

# No default chat model — Ollama serves many models of wildly different size
# (multi-GB local pulls vs. lightweight cloud models), so silently falling
# back to one is never safe. Empty string means "not configured"; the
# constructor raises ValueError rather than assuming a model.
DEFAULT_CHAT_MODEL = ""

# "Keep model loaded" setting (LOCALIST_OLLAMA_KEEP_ALIVE, Settings → Chat
# Model, §16.36). Maps the stored choice to the value sent as the request's
# top-level "keep_alive" field. "off" sends nothing, so Ollama applies its own
# default — OLLAMA_KEEP_ALIVE if the user set one, else unload after 5 idle
# minutes — exactly the behavior from before this setting existed. "5m" pins
# 5 minutes explicitly, overriding any OLLAMA_KEEP_ALIVE. An unload also discards Ollama's prompt cache, so the
# first message after one pays a reload plus a full prefill (measured: 3.0s
# vs 1.7s on Gemma 4 12B, diagnostics/diag_kv_levers_phase1.py part b).
# Keeping the model loaded holds its RAM (~9 GB for that model) while idle.
KEEP_ALIVE_CHOICES: dict[str, str | int | None] = {
    "off":    None,
    "1m":     "1m",
    "5m":     "5m",
    "15m":    "15m",
    "30m":    "30m",
    "1h":     "1h",
    "4h":     "4h",
    "always": -1,
}
DEFAULT_KEEP_ALIVE = "off"

# Tokens of chat history a local model is sent per turn (§16.38,
# PLAN_followups_and_history.md Phase A). Local Ollama used to report no
# context size, so context_profile fell to its 300-token floor and a
# follow-up lost the previous answer. 2026-12-19 on gemma4:12b-mlx: about
# +1 s to first token per 1,000 tokens of history, the whole prompt
# re-evaluated every call (diagnostics/diag_local_history_budget.py).
DEFAULT_LOCAL_HISTORY_TOKENS = 4_000

# Ollama's built-in idle timeout when OLLAMA_KEEP_ALIVE is unset. Used only to
# reset a loaded model's timer when the setting goes back to "off": a request
# that omits keep_alive keeps whatever duration was last set (confirmed live
# 2026-11-12 — 30m, then an omitted request, still 30m), so without a reset a
# switch to "off" wouldn't take effect until the model next unloaded. The
# reset sends the user's own Ollama default when one is configured (see
# resolve_ollama_default_keep_alive) and falls back to this otherwise.
OLLAMA_DEFAULT_KEEP_ALIVE = "5m"

_OLLAMA_KEEP_ALIVE_ENV = "OLLAMA_KEEP_ALIVE"
_INT_SECONDS_RE = re.compile(r"^-?\d+$")


def _launchctl_getenv(name: str) -> str:
    """macOS: read a variable set with `launchctl setenv` (how Ollama.app
    picks up OLLAMA_* settings). Empty string when unset, off macOS, or on
    any failure."""
    if sys.platform != "darwin":
        return ""
    try:
        out = subprocess.run(
            ["launchctl", "getenv", name],
            capture_output=True, text=True, timeout=2, check=False,
        )
        return out.stdout.strip()
    except Exception:
        return ""


def resolve_ollama_default_keep_alive() -> str | int:
    """
    The idle timeout Ollama applies to a request that omits keep_alive:
    OLLAMA_KEEP_ALIVE from this process's environment, then from
    `launchctl getenv` (macOS), else Ollama's built-in 5 minutes. A bare
    integer (Ollama reads it as seconds) is returned as an int, because the
    API's keep_alive field only parses strings that carry a unit.

    Assumes the Ollama server was started with the same environment — true
    for Ollama.app plus `launchctl setenv`, the documented macOS route. An
    `ollama serve` started by hand with a different value isn't visible here.
    """
    raw = os.environ.get(_OLLAMA_KEEP_ALIVE_ENV, "").strip() or _launchctl_getenv(_OLLAMA_KEEP_ALIVE_ENV)
    if not raw:
        return OLLAMA_DEFAULT_KEEP_ALIVE
    return int(raw) if _INT_SECONDS_RE.match(raw) else raw


def normalize_keep_alive(choice: str | None) -> str:
    """
    Validate a keep-alive choice. Empty/None means "off". Raises ValueError
    for anything not in KEEP_ALIVE_CHOICES.
    """
    key = (choice or DEFAULT_KEEP_ALIVE).strip().lower()
    if key not in KEEP_ALIVE_CHOICES:
        raise ValueError(
            f"Unknown keep-alive choice {choice!r}; expected one of: "
            + ", ".join(KEEP_ALIVE_CHOICES)
        )
    return key

# Ollama Cloud models are proxied through the *same* local daemon
# (base_url stays http://localhost:11434 either way — confirmed live,
# see docs/architecture/16-runtime-backend-layer.md §16.4's
# "gemma4:31b-cloud, proxied through ollama.com — never resident locally"
# verification) — so base_url can never distinguish local from cloud here.
# The model tag itself is the only signal: cloud-hosted models carry a
# "-cloud" suffix on their tag (e.g. "gemma4:31b-cloud"), local pulls don't.
_CLOUD_TAG_SUFFIX = "-cloud"


def _is_cloud_model(model: str) -> bool:
    """True if `model`'s tag (the part after ':') ends in "-cloud"."""
    tag = model.split(":", 1)[1] if ":" in model else model
    return tag.endswith(_CLOUD_TAG_SUFFIX)


# ---------------------------------------------------------------------------
# NDJSON streaming helper
# ---------------------------------------------------------------------------

def _iter_ndjson_chunks(
    response: requests.Response,
    meta:     dict | None = None,
) -> Iterator[str]:
    """
    Yield text delta strings from an Ollama NDJSON chat stream.

    Each line from the stream is a standalone JSON object (not an SSE
    envelope), e.g.:
        {"model": "...", "message": {"role": "assistant", "content": "hi"}, "done": false}

    The stream ends on the line where "done" is true (which may also carry
    a trailing empty/absent content) — the loop stops there rather than
    waiting for connection close.

    Malformed (non-JSON) lines are silently skipped, as are well-formed
    lines that carry neither "message" content nor "error" nor "done"
    (e.g. a pure metadata line) — those are legitimate NDJSON shapes, not
    errors.

    meta:
        Optional out-param (2026-08-04). When given, the terminal "done"
        line's diagnostic fields — done_reason, eval_count,
        prompt_eval_count, total_duration — are written into it in place,
        keyed by those exact names, each defaulting to None if Ollama
        omitted it. Previously discarded entirely: only `content` and
        `done` were ever read off that line, so a zero-content completion
        left no trace of *why* (was a token actually generated and empty,
        or was generation never attempted?). See §4.6.2's 2026-07-30
        recurrence note in docs/architecture/04-planner-routing-model.md —
        this exists to make the next occurrence diagnosable from the log
        instead of reconstructed after the fact. None (default) preserves
        the old behavior exactly; callers that don't pass it see no
        change.

    2026-07-17: two failure modes were previously silent. Ollama sends
    {"error": "..."} instead of a normal content chunk mid-stream on a
    rate limit, context-length overflow, moderation block, or a
    mid-generation crash — that line has no "message" key, so content
    resolved to "" and was skipped via `if content:` same as any other
    empty delta, and if the connection then closed without ever sending
    "done": true, the generator just finished with zero chunks yielded and
    no exception, indistinguishable from a genuine empty completion.
    Confirmed live (repeated output_chars=0 completions, task still marked
    COMPLETE, during 2026-07-16 research-loop testing) before this fix.
    Both are now surfaced as RuntimeError instead of resolving silently.

    Raises
    ------
    RuntimeError
        If a line carries a truthy "error" field, or if the stream
        (response.iter_lines()) is exhausted without ever seeing a line
        where "done" is true.
    """
    for raw_line in response.iter_lines(decode_unicode=True):
        if not raw_line:
            continue

        try:
            data = json.loads(raw_line)
        except json.JSONDecodeError:
            logger.debug("NDJSON: skipping non-JSON line: %s", raw_line[:120])
            continue

        error = data.get("error")
        if error:
            raise RuntimeError(f"Ollama returned an error mid-stream: {error}")

        content = data.get("message", {}).get("content", "")
        if content:
            yield content

        if data.get("done"):
            if meta is not None:
                meta.update({
                    "done_reason":        data.get("done_reason"),
                    "eval_count":         data.get("eval_count"),
                    "prompt_eval_count":  data.get("prompt_eval_count"),
                    "total_duration":     data.get("total_duration"),
                })
            return

    raise RuntimeError(
        "Ollama NDJSON stream ended without a \"done\": true line — "
        "incomplete or truncated response."
    )


# ---------------------------------------------------------------------------
# OllamaRuntimeClient
# ---------------------------------------------------------------------------

def _valid_history_tokens(value: object) -> int:
    """A usable history ceiling: a positive int, else the default. A bad
    hand-edited LOCALIST_LOCAL_HISTORY_TOKENS must not stop startup."""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    if value is not None:
        logger.warning(
            "OllamaRuntimeClient: local history ceiling %r is not a positive whole "
            "number — using %d.", value, DEFAULT_LOCAL_HISTORY_TOKENS,
        )
    return DEFAULT_LOCAL_HISTORY_TOKENS


class OllamaRuntimeClient:
    """
    Concrete BaseRuntimeClient for a local Ollama inference backend.

    Satisfies the BaseRuntimeClient Protocol:
        def infer(self, prompt, system, max_tokens, temperature) -> str
        def embed(self, text) -> list[float]
        def infer_stream(self, prompt, system, max_tokens, temperature)
               -> Generator[str, None, None]

    Parameters
    ----------
    chat_model:
        Ollama model name for chat completions. There is no default:
        silently falling back to some specific local model would risk
        pulling in a multi-gigabyte model the caller never asked for. An
        empty value still constructs, so health_check() can report
        chat_model_found=False and main.py's first-run auto-pick (§16.20)
        can choose a served model; infer()/infer_stream() raise until one
        is set.
    embedding_model:
        Ollama model name for embedding generation. Empty string (default)
        means no embedding model is configured — embed() raises
        NotImplementedError until one is set.
    base_url:
        Base URL of the Ollama HTTP server.  Defaults to _DEFAULT_BASE_URL.
    request_timeout:
        Seconds before a non-streaming request is considered hung.
    stream_timeout:
        Seconds before the first byte of a streaming response must arrive.

    """

    # Takes conversation history as separate chat messages
    # (`working_memory_turns`), so the prompt cache can reuse it from turn
    # to turn (PLAN_history_cache_reuse.md, Phase B). Checked on the class
    # by ControllerAgent, so a MagicMock runtime never qualifies.
    accepts_working_memory_turns = True

    def __init__(
        self,
        chat_model:      str   = DEFAULT_CHAT_MODEL,
        embedding_model: str   = "",
        base_url:        str   = _DEFAULT_BASE_URL,
        request_timeout: float = 30.0,
        stream_timeout:  float = 60.0,
        keep_alive:      str   = DEFAULT_KEEP_ALIVE,
        local_history_tokens: int | None = None,
    ) -> None:
        self._chat_model      = chat_model
        # Public: PUT /settings/ollama-keep-alive updates the live client in
        # place (read on every request, never captured), so a change applies
        # to the next request without a controller rebuild.
        self.keep_alive       = normalize_keep_alive(keep_alive)
        self._embedding_model = embedding_model
        self._base_url        = base_url.rstrip("/")
        self._request_timeout = request_timeout
        self._stream_timeout  = stream_timeout

        self.is_local = not _is_cloud_model(chat_model)
        # Local Ollama reuses a cached prompt prefix token by token (no block
        # granularity), so the whole shared system message is reusable;
        # read by warmup.prefix_cache_status() (§3.7e). Cloud models: not
        # known from here.
        self.prefix_cache_granularity = "token" if self.is_local else "unknown"

        # History ceiling and real context size for a local model (§16.38),
        # read by context_profile.profile_for(). Cloud models: None (the
        # cloud profile applies). max_model_len is filled by health_check()
        # from /api/show; None until then or if Ollama doesn't report it.
        self.local_history_tokens: int | None = (
            _valid_history_tokens(local_history_tokens) if self.is_local else None
        )
        self.max_model_len: int | None = None

        # Per-thread record of how the last completion ended (§16.35).
        self._completions = CompletionRecorder()

        self._chat_endpoint  = self._base_url + _CHAT_PATH
        self._tags_endpoint  = self._base_url + _TAGS_PATH
        self._show_endpoint  = self._base_url + _SHOW_PATH
        self._embed_endpoint = self._base_url + _EMBED_PATH

        logger.info(
            "OllamaRuntimeClient initialised — chat: %s  embed: %s  base: %s  "
            "is_local: %s  keep_alive: %s",
            self._chat_model,
            self._embedding_model,
            self._base_url,
            self.is_local,
            self.keep_alive,
        )

    # -----------------------------------------------------------------------
    # BaseRuntimeClient interface
    # -----------------------------------------------------------------------

    @property
    def last_completion(self) -> dict | None:
        """How this thread's last completion ended (completion_record.py)."""
        return self._completions.get()

    def infer(
        self,
        prompt:      str,
        system:      str   = "",
        max_tokens:  int   = 1024,
        temperature: float = 0.2,
        label:       str   = "",
        timeout:     float | None = None,
        working_memory_turns: list | None = None,
    ) -> str:
        """
        Request a blocking chat completion from Ollama via NDJSON accumulation.

        Internally calls infer_stream() and joins all chunks — this ensures
        the streaming and non-streaming paths use exactly the same transport
        code and model parameters, preventing subtle behavioural divergence.

        Parameters
        ----------
        label:
            Optional caller identifier forwarded to infer_stream() for
            diagnostic correlation. Purely diagnostic — has no effect on
            the request itself.
        timeout:
            Optional per-call override, in seconds, forwarded to
            infer_stream(). None (default) uses self._stream_timeout.

        Returns
        -------
        str
            The fully accumulated model response.

        Raises
        ------
        RuntimeError
            When no chat model is configured, or on any network error,
            non-200 status, NDJSON decode failure, a mid-stream
            {"error": ...} line from Ollama, or a stream that closes without
            ever sending "done": true (see _iter_ndjson_chunks).
        """
        chunks = list(self.infer_stream(
            prompt      = prompt,
            system      = system,
            max_tokens  = max_tokens,
            temperature = temperature,
            label       = label,
            timeout     = timeout,
            working_memory_turns = working_memory_turns,
        ))
        result = "".join(chunks)
        logger.debug("infer() ← %d chars received.", len(result))
        return result

    def embed(self, text: str) -> list[float]:
        """
        Request a dense embedding vector from Ollama via POST /api/embed.

        Raises NotImplementedError when no embedding model is configured —
        this Ollama client is currently chat-only. Set embedding_model at
        construction time when an embedding model becomes available.

        Parameters
        ----------
        text:
            The input string to embed.

        Returns
        -------
        list[float]
            The embedding vector for the input.

        Raises
        ------
        NotImplementedError
            When embedding_model is empty (no model loaded).
        RuntimeError
            On any network error, non-200 status, or unexpected response shape.
        """
        if not self._embedding_model:
            raise NotImplementedError(
                "No embedding model configured for OllamaRuntimeClient. "
                "Set embedding_model to a valid model ID when one is available. "
                "Ensure ResearchAgent is called with use_embeddings=False (the default) "
                "until then."
            )

        payload = {
            "model": self._embedding_model,
            "input": text,
        }

        logger.debug("embed() → %s  input_chars=%d", self._embed_endpoint, len(text))

        try:
            response = requests.post(
                self._embed_endpoint,
                headers={"Content-Type": "application/json"},
                data=json.dumps(payload),
                timeout=self._request_timeout,
            )
        except requests.ConnectionError as exc:
            raise RuntimeError(
                f"Cannot reach Ollama at {self._embed_endpoint}. "
                f"Is the service running?  Detail: {exc}"
            ) from exc
        except requests.Timeout:
            raise RuntimeError(
                f"Ollama embed request timed out after {self._request_timeout}s."
            )

        if response.status_code != 200:
            raise RuntimeError(
                f"Ollama embed returned HTTP {response.status_code}: "
                f"{response.text[:400]}"
            )

        try:
            data: dict = response.json()
            # Ollama's native embed response shape:
            # {"embeddings": [[...]], ...} — plural key, list of vectors.
            vector: list[float] = data["embeddings"][0]
        except (KeyError, IndexError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                f"Unexpected Ollama embed response shape: {exc}\n"
                f"Raw: {response.text[:400]}"
            ) from exc

        logger.debug("embed() ← vector dim=%d", len(vector))
        return vector

    def infer_stream(
        self,
        prompt:      str,
        system:      str   = "",
        max_tokens:  int   = 1024,
        temperature: float = 0.2,
        label:       str   = "",
        timeout:     float | None = None,
        working_memory_turns: list | None = None,
    ) -> Generator[str, None, None]:
        """
        Request a streaming chat completion from Ollama.

        Yields individual text chunks from the NDJSON stream as they arrive.
        The FastAPI streaming endpoint consumes this generator and relays
        chunks to the Svelte UI via Server-Sent Events.

        Parameters
        ----------
        label:
            Optional caller identifier for diagnostic correlation. Has no
            effect on the request itself.
        timeout:
            Optional per-call override for the request timeout, in
            seconds. None (default) uses self._stream_timeout, exactly as
            before this parameter was added (2026-07-17). Pass a smaller
            value for cheap, small-max_tokens calls (classifiers, gate
            checks) that should fail fast rather than share the full
            main-dispatch budget — see mcp_tool_dispatcher.py's
            _RESEARCH_CLASSIFIER_TIMEOUT for the motivating incident.
        working_memory_turns:
            Optional conversation history, oldest first, sent as one chat
            message per turn between the system message and `prompt`
            (openai_compat.build_messages). Past messages don't change from
            turn to turn, so Ollama reuses their cached prompt; only the
            newest exchange and `prompt` are read again. None (every side
            call) sends [system, user] exactly as before.

        Yields
        ------
        str
            One text chunk per iteration.

        Raises
        ------
        RuntimeError
            When no chat model is configured, or on any network error,
            non-200 status, NDJSON decode failure, a mid-stream
            {"error": ...} line from Ollama, or a stream that closes without
            ever sending "done": true (see _iter_ndjson_chunks).
        """
        if not self._chat_model:
            raise RuntimeError(
                "No Ollama chat model is configured — no default is assumed. Pick one "
                "in Settings → Chat Model, or set LOCALIST_CHAT_MODEL_OLLAMA to a model "
                "name listed by GET /api/tags."
            )

        self._completions.clear()
        messages = build_messages(prompt, system, working_memory_turns)

        payload = {
            "model":    self._chat_model,
            "messages": messages,
            "stream":   True,
            # Reasoning-capable models (confirmed live: gemma4:e4b-mlx) emit
            # a separate "thinking" field this client has never read, and
            # that field draws from the same num_predict budget as
            # "content" — a verbose reasoning trace can consume the entire
            # budget before any content token is ever generated, producing
            # a well-formed "done": true stream with zero content
            # (done_reason="length", eval_count==num_predict). Confirmed
            # 100% reproducible (24/24) in diagnostics/
            # diag_ollama_zero_content_repro.py's Finding A — see §4.6.2 of
            # docs/architecture/04-planner-routing-model.md. think=False
            # confirmed live to eliminate the thinking field entirely and
            # return real content immediately; confirmed harmless (HTTP 200
            # no-op) against gemma4:31b-cloud, which never used thinking.
            "think": False,
            "options": {
                "num_predict": max_tokens,
                "temperature": temperature,
                # No "num_ctx" here (deliberately). diagnostics/reports/
                # ollama_cloud_num_ctx_findings.md confirmed it has zero
                # observed effect on Ollama, local or cloud, across a 25x
                # sweep of values — the real enforced ceiling is always
                # each model's hardcoded native context length. Sending a
                # dead parameter here would misleadingly suggest this
                # client controls the context window; it doesn't.
            },
        }
        keep_alive_value = KEEP_ALIVE_CHOICES.get(self.keep_alive)
        if keep_alive_value is not None:
            payload["keep_alive"] = keep_alive_value

        effective_timeout = timeout if timeout is not None else self._stream_timeout

        logger.debug(
            "infer_stream() → %s  max_tokens=%d  temp=%.2f  prompt_chars=%d  "
            "label=%s  timeout=%.1fs",
            self._chat_endpoint, max_tokens, temperature, len(prompt), label,
            effective_timeout,
        )

        try:
            response = requests.post(
                self._chat_endpoint,
                headers={"Content-Type": "application/json"},
                data=json.dumps(payload),
                stream=True,
                timeout=effective_timeout,
            )
        except requests.ConnectionError as exc:
            raise RuntimeUnavailableError(
                f"Cannot reach Ollama at {self._chat_endpoint}. "
                f"Is the service running?  Detail: {exc}",
                reason="unreachable", backend="Ollama", base_url=self._base_url,
            ) from exc
        except requests.Timeout:
            raise RuntimeError(
                f"Ollama did not respond within {effective_timeout}s "
                f"(endpoint: {self._chat_endpoint})."
            )

        if response.status_code == 404:
            raise RuntimeUnavailableError(
                f"Ollama returned HTTP 404 from {self._chat_endpoint} "
                f"(model {self._chat_model!r} not pulled?): {response.text[:400]}",
                reason="model_missing", backend="Ollama", base_url=self._base_url,
            )
        if response.status_code != 200:
            raise RuntimeError(
                f"Ollama returned HTTP {response.status_code} "
                f"from {self._chat_endpoint}: {response.text[:400]}"
            )

        stream_meta:  dict = {}
        total_chars = 0
        try:
            for chunk in _iter_ndjson_chunks(response, meta=stream_meta):
                total_chars += len(chunk)
                yield chunk
        except Exception as exc:
            raise RuntimeError(
                f"Error reading Ollama NDJSON stream: {exc}"
            ) from exc

        self._completions.set(make_record(
            backend           = "ollama",
            model             = self._chat_model,
            finish_reason     = stream_meta.get("done_reason"),
            prompt_tokens     = stream_meta.get("prompt_eval_count"),
            completion_tokens = stream_meta.get("eval_count"),
        ))

        if total_chars == 0:
            # Passive instrumentation added 2026-08-04 — see §4.6.2's
            # 2026-07-30 recurrence note. Escalated from the old bare
            # debug-level "infer() ← 0 chars received." to a warning
            # carrying everything needed to diagnose the next occurrence
            # without reconstructing it after the fact: whether Ollama
            # actually generated tokens (eval_count) and why it stopped
            # (done_reason), alongside the call's own params and the full
            # prompt. Does not change behavior — ControllerAgent's
            # retry-then-fallback guard still owns recovery.
            logger.warning(
                "OllamaRuntimeClient: zero-content completion — model=%s "
                "done_reason=%s eval_count=%s prompt_eval_count=%s "
                "total_duration_ns=%s max_tokens=%d temperature=%.2f "
                "prompt_chars=%d label=%s\nfull prompt:\n%s",
                self._chat_model,
                stream_meta.get("done_reason"),
                stream_meta.get("eval_count"),
                stream_meta.get("prompt_eval_count"),
                stream_meta.get("total_duration"),
                max_tokens, temperature, len(prompt), label, prompt,
            )

    # -----------------------------------------------------------------------
    # Diagnostics
    # -----------------------------------------------------------------------

    @property
    def local_chat_models(self) -> list[str]:
        """Chat models this client may have loaded on this Mac (none for a
        cloud model)."""
        return [self._chat_model] if self.is_local and self._chat_model else []

    def unload_models(self, models: list[str]) -> list[str]:
        """
        Free the memory of those `models` that are loaded (GET /api/ps), and
        return them. A prompt-less request with keep_alive 0 unloads a model;
        Ollama lets a running reply finish first. Blocking. Never raises.
        """
        unloaded: list[str] = []
        try:
            resp = requests.get(self._base_url + _PS_PATH, timeout=self._request_timeout)
            resp.raise_for_status()
            loaded = {n for m in resp.json().get("models", []) for n in (m.get("name"), m.get("model"))}
            for model in models:
                if model in loaded or f"{model}:latest" in loaded:
                    requests.post(
                        self._base_url + _GENERATE_PATH,
                        json    = {"model": model, "keep_alive": 0},
                        timeout = self._request_timeout,
                    ).raise_for_status()
                    unloaded.append(model)
            # Ollama answers before the model is gone: wait for it (a running
            # reply finishes first), so its memory is free when this returns.
            give_up = time.monotonic() + _UNLOAD_WAIT_SECONDS
            while unloaded and time.monotonic() < give_up:
                resp = requests.get(self._base_url + _PS_PATH, timeout=self._request_timeout)
                still = {m.get("name") for m in resp.json().get("models", [])}
                if not still & {n for m in unloaded for n in (m, f"{m}:latest")}:
                    break
                time.sleep(0.2)
        except Exception as exc:
            logger.warning("Ollama unload failed (%s) — it unloads the model on its own idle timer.", exc)
        return unloaded

    def reset_keep_alive_to_default(self) -> bool:
        """
        Put the loaded chat model back on Ollama's own default idle timer —
        the user's OLLAMA_KEEP_ALIVE if set, else 5 minutes (see
        resolve_ollama_default_keep_alive). Called once when the "Keep
        model loaded" setting changes to "off" — every later request omits
        keep_alive, which keeps this reset value.

        Only acts when the chat model is currently loaded (GET /api/ps), so
        it never loads a model just to set its timer; the prompt-less
        POST /api/generate it sends only updates keep_alive (Ollama answers
        done_reason="load" and generates nothing). Local models only.
        Returns True when a reset was sent. Never raises.
        """
        if not self.is_local or not self._chat_model:
            return False
        try:
            loaded = requests.get(self._base_url + _PS_PATH, timeout=self._request_timeout).json()
            names = {m.get("name") for m in loaded.get("models", [])} | {
                m.get("model") for m in loaded.get("models", [])}
            if self._chat_model not in names:
                return False
            default = resolve_ollama_default_keep_alive()
            resp = requests.post(
                self._base_url + _GENERATE_PATH,
                json    = {"model": self._chat_model, "keep_alive": default},
                timeout = self._request_timeout,
            )
            resp.raise_for_status()
            logger.info("Ollama keep-alive reset to %s for %s.", default, self._chat_model)
            return True
        except Exception as exc:
            logger.warning("Ollama keep-alive reset failed (%s) — the model keeps its previous "
                           "idle timer until it next unloads.", exc)
            return False

    def health_check(self) -> dict:
        """
        Verify that the Ollama service is reachable and the configured
        chat model is listed by GET /api/tags.

        Returns a dict with keys:
            reachable (bool), models (list[str]), chat_model_found (bool),
            embed_model_found (bool | None), base_url (str),
            chat_model (str) — the configured chat model id checked above

        embed_model_found is None when no embedding model is configured
        (not applicable), False when configured but not found, True when
        found.

        Does not raise — all failures are captured in the returned dict.
        """
        result: dict = {
            "reachable":         False,
            "models":            [],
            "chat_model_found":  False,
            # None = not applicable (no embedding model configured)
            "embed_model_found": None if not self._embedding_model else False,
            "base_url":          self._base_url,
            "chat_model":        self._chat_model,
        }

        try:
            resp = requests.get(
                self._tags_endpoint,
                timeout=self._request_timeout,
            )
            resp.raise_for_status()
            data   = resp.json()
            models = [m["model"] for m in data.get("models", [])]
            result.update({
                "reachable":        True,
                "models":           models,
                "chat_model_found": self._chat_model in models,
                "embed_model_found": (
                    self._embedding_model in models
                    if self._embedding_model else None
                ),
            })
        except Exception as exc:
            result["error"] = str(exc)
            logger.warning("OllamaRuntimeClient health_check() failed: %s", exc)

        if self.is_local and result["chat_model_found"]:
            self.max_model_len = self._read_context_length()
            result["max_model_len"] = self.max_model_len

        return result

    def _read_context_length(self) -> int | None:
        """The chat model's context length from POST /api/show
        (model_info "<family>.context_length"), or None. Never raises: a
        model or Ollama version that doesn't report it keeps the history
        ceiling alone in charge (context_profile.profile_for)."""
        try:
            resp = requests.post(
                self._show_endpoint,
                json    = {"model": self._chat_model},
                timeout = self._request_timeout,
            )
            resp.raise_for_status()
            info = resp.json().get("model_info") or {}
            for key, value in info.items():
                if key.endswith(".context_length") and isinstance(value, int) and value > 0:
                    return value
        except Exception as exc:
            logger.debug("OllamaRuntimeClient: /api/show context length unavailable (%s).", exc)
        return None

    # -----------------------------------------------------------------------
    # Dunder helpers
    # -----------------------------------------------------------------------

    def __repr__(self) -> str:
        return (
            f"OllamaRuntimeClient("
            f"chat_model={self._chat_model!r}, "
            f"embedding_model={self._embedding_model!r}, "
            f"base_url={self._base_url!r})"
        )


# ---------------------------------------------------------------------------
# Protocol conformance check (import-time, debug aid)
# ---------------------------------------------------------------------------

def _assert_protocol_conformance() -> None:
    """Verify OllamaRuntimeClient satisfies BaseRuntimeClient at import time."""
    from .base_runtime_client import BaseRuntimeClient
    # chat_model has no default (see class docstring) — pass a placeholder
    # purely to satisfy the constructor for this conformance check.
    assert isinstance(OllamaRuntimeClient(chat_model="placeholder"), BaseRuntimeClient), (
        "OllamaRuntimeClient does not satisfy the BaseRuntimeClient Protocol."
    )
    logger.debug("OllamaRuntimeClient protocol conformance check passed.")
