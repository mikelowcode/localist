"""
Image description model — which Ollama vision model describes chat-upload
images (read_image's describe_model, §22.16). Settings → General → Image
Understanding.

One setting, LOCALIST_IMAGE_DESCRIPTION_MODEL, read fresh from os.environ
like the Wikipedia flags. It applies when Ollama or OpenRouter is the active
backend; with oMLX active only "off" counts, and otherwise oMLX's own chat
model describes images (main._image_describer_context, §22.19):

  unset / ""  Automatic: a local model that can see images, so photos stay
              on the Mac. The hybrid local model is tried first, then the
              pinned Ollama chat model, then any other local vision model
              Ollama serves. None found → no description (Apple Vision only).
  "off"       No description; Apple Vision's on-device analysis only.
  a model     That model, local or "-cloud". A cloud model sends the image
              to Ollama Cloud — the Settings card says so.

A dedicated key rather than LOCALIST_OLLAMA_VISION_MODEL: that one names the
text-transcription fallback for Macs without Vision (§22.12) and is read by
localist-mcp, where "off" would be taken as a model name.
"""

from __future__ import annotations

import os

from .ollama_hybrid import _capabilities
from .ollama_runtime_client import OllamaRuntimeClient, _is_cloud_model

IMAGE_MODEL_ENV = "LOCALIST_IMAGE_DESCRIPTION_MODEL"
IMAGE_MODEL_OFF = "off"


def image_model_setting() -> str:
    """The saved choice: "" (automatic), "off", or a model name."""
    value = os.environ.get(IMAGE_MODEL_ENV, "").strip()
    return IMAGE_MODEL_OFF if value.lower() == IMAGE_MODEL_OFF else value


def list_vision_models(base_url: str) -> dict:
    """
    Models Ollama serves that report both the "vision" and "completion"
    capabilities, split into local and cloud. Unlike list_chat_models, a model whose capabilities
    can't be read is left out — offering a model that can't see images would
    only produce failed descriptions. Never raises. Blocking.

    Returns {"reachable", "local", "cloud", "error"}.
    """
    tags = OllamaRuntimeClient(chat_model="", base_url=base_url).health_check()
    result: dict = {
        "reachable": bool(tags.get("reachable")),
        "local":     [],
        "cloud":     [],
        "error":     tags.get("error"),
    }
    for model in tags.get("models", []):
        caps = _capabilities(base_url, model) or []
        # "completion" too: an embedding model can report "vision" (e.g. an
        # image-embedding Gemma) but can't write a description.
        if "vision" in caps and "completion" in caps:
            result["cloud" if _is_cloud_model(model) else "local"].append(model)
    return result


def resolve_image_model(
    base_url:     str,
    preferred:    list[str | None] | None = None,
    local_models: list[str] | None = None,
) -> str:
    """
    The model to describe an upload with right now: "" for none. For the
    automatic setting, `preferred` names local models to try first, in order
    (the hybrid local model, the pinned Ollama chat model); cloud names and
    blanks in it are skipped. local_models, when the caller already has
    list_vision_models' local list, saves reading Ollama again. Blocking —
    reads Ollama for the automatic setting only.
    """
    setting = image_model_setting()
    if setting == IMAGE_MODEL_OFF:
        return ""
    if setting:
        return setting
    local = local_models if local_models is not None else list_vision_models(base_url)["local"]
    for name in preferred or []:
        if name and not _is_cloud_model(name) and name in local:
            return name
    return local[0] if local else ""
