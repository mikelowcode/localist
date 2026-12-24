"""
Image description model selection (image_model.py) and the
/settings/image-model endpoints (main.py) — §22.16. Ollama is never
contacted: list_vision_models' two reads (health_check, _capabilities) are
patched.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from localist import image_model, main
from localist.omlx_runtime_client import OMLXRuntimeClient

CAPS = {
    "gemma4:12b-mlx":     ["completion", "vision"],
    "gemma4:e4b-mlx":     ["completion", "vision"],
    "gemma4:31b-cloud":   ["completion", "vision"],
    "qwen3:8b":           ["completion"],
    "nomic-embed-text":   ["embedding"],
    "img-embed:latest":   ["embedding", "vision"],  # sees images, can't write
    "mystery:1b":         None,  # capabilities unreadable
}


@pytest.fixture()
def ollama(monkeypatch):
    """Ollama serving CAPS' models; returns a dict whose 'reachable' and
    'models' the test may change."""
    state = {"reachable": True, "models": list(CAPS)}

    def health_check(self):
        return {"reachable": state["reachable"], "models": state["models"] if state["reachable"] else [],
                "error": None if state["reachable"] else "connection refused"}

    monkeypatch.setattr(image_model.OllamaRuntimeClient, "health_check", health_check)
    monkeypatch.setattr(image_model, "_capabilities", lambda url, m: CAPS.get(m))
    return state


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    # setenv first so monkeypatch restores the variable's absence afterwards
    # — the PUT endpoint writes os.environ directly.
    monkeypatch.setenv(image_model.IMAGE_MODEL_ENV, "")
    monkeypatch.delenv(image_model.IMAGE_MODEL_ENV)


class TestListVisionModels:
    def test_only_vision_models_split_local_and_cloud(self, ollama):
        found = image_model.list_vision_models("http://x")
        assert found["reachable"] is True
        assert found["local"] == ["gemma4:12b-mlx", "gemma4:e4b-mlx"]
        assert found["cloud"] == ["gemma4:31b-cloud"]

    def test_unreachable(self, ollama):
        ollama["reachable"] = False
        found = image_model.list_vision_models("http://x")
        assert found == {"reachable": False, "local": [], "cloud": [], "error": "connection refused"}


class TestResolveImageModel:
    def test_automatic_prefers_the_first_preferred_local_vision_model(self, ollama):
        assert image_model.resolve_image_model(
            "http://x", preferred=["gemma4:e4b-mlx", "gemma4:12b-mlx"]) == "gemma4:e4b-mlx"

    def test_automatic_skips_cloud_blank_and_non_vision_preferences(self, ollama):
        assert image_model.resolve_image_model(
            "http://x", preferred=["gemma4:31b-cloud", "", None, "qwen3:8b"]) == "gemma4:12b-mlx"

    def test_automatic_never_picks_a_cloud_model(self, ollama):
        ollama["models"] = ["gemma4:31b-cloud", "qwen3:8b"]
        assert image_model.resolve_image_model("http://x") == ""

    def test_automatic_with_ollama_down_is_none(self, ollama):
        ollama["reachable"] = False
        assert image_model.resolve_image_model("http://x") == ""

    def test_off(self, ollama, monkeypatch):
        monkeypatch.setenv(image_model.IMAGE_MODEL_ENV, "OFF")
        assert image_model.image_model_setting() == "off"
        assert image_model.resolve_image_model("http://x", preferred=["gemma4:12b-mlx"]) == ""

    def test_named_model_used_without_reading_ollama(self, monkeypatch):
        monkeypatch.setenv(image_model.IMAGE_MODEL_ENV, " gemma4:31b-cloud ")
        with patch.object(image_model, "list_vision_models", side_effect=AssertionError("no read")):
            assert image_model.resolve_image_model("http://x") == "gemma4:31b-cloud"

    def test_local_models_given_skips_reading_ollama(self):
        with patch.object(image_model, "list_vision_models", side_effect=AssertionError("no read")):
            assert image_model.resolve_image_model("http://x", local_models=["a:1b"]) == "a:1b"


@pytest.fixture()
def client(tmp_path: Path, monkeypatch, ollama):
    monkeypatch.setattr(main, "_PROJECT_ROOT", tmp_path)
    settings = MagicMock(
        ollama_url="http://localhost:11434",
        ollama_hybrid_local_model="gemma4:e4b-mlx", chat_model_ollama=None,
    )
    monkeypatch.setattr(main._state, "settings", settings)
    monkeypatch.setattr(main, "_apple_vision_available", lambda: True)
    return TestClient(main.app)


class TestImageModelEndpoints:
    def test_get_automatic(self, client):
        body = client.get("/settings/image-model").json()
        assert body == {
            "engine": "ollama", "model": "", "resolved": "gemma4:e4b-mlx",
            "local_models": ["gemma4:12b-mlx", "gemma4:e4b-mlx"],
            "cloud_models": ["gemma4:31b-cloud"],
            "models_error": None, "apple_vision": True,
        }

    def test_get_with_ollama_down(self, client, ollama):
        ollama["reachable"] = False
        body = client.get("/settings/image-model").json()
        assert body["resolved"] == ""
        assert "isn't reachable" in body["models_error"]

    def test_put_cloud_model_persists(self, client, tmp_path: Path):
        resp = client.put("/settings/image-model", json={"model": "gemma4:31b-cloud"})
        assert resp.status_code == 200
        assert resp.json()["model"] == resp.json()["resolved"] == "gemma4:31b-cloud"
        assert "LOCALIST_IMAGE_DESCRIPTION_MODEL=gemma4:31b-cloud" in (tmp_path / ".env").read_text()

    def test_put_off_normalised(self, client, tmp_path: Path):
        body = client.put("/settings/image-model", json={"model": " Off "}).json()
        assert body["model"] == "off" and body["resolved"] == ""
        assert "LOCALIST_IMAGE_DESCRIPTION_MODEL=off" in (tmp_path / ".env").read_text()

    def test_put_automatic_clears(self, client, monkeypatch):
        monkeypatch.setenv(image_model.IMAGE_MODEL_ENV, "off")
        body = client.put("/settings/image-model", json={"model": ""}).json()
        assert body["model"] == "" and body["resolved"] == "gemma4:e4b-mlx"

    def test_put_non_vision_model_rejected(self, client, tmp_path: Path):
        resp = client.put("/settings/image-model", json={"model": "qwen3:8b"})
        assert resp.status_code == 400
        assert "isn't a vision model" in resp.json()["detail"]
        assert not (tmp_path / ".env").exists()

    def test_put_named_model_with_ollama_down_is_502(self, client, ollama):
        ollama["reachable"] = False
        resp = client.put("/settings/image-model", json={"model": "gemma4:12b-mlx"})
        assert resp.status_code == 502


class TestImageModelEndpointsWithOmlx:
    """While oMLX is active the card shows oMLX's own chat model, and Ollama
    isn't read (§22.19)."""

    @pytest.fixture()
    def omlx(self, client, app_state, monkeypatch):
        app_state.set(runtime=OMLXRuntimeClient(chat_model="gemma-omlx", base_url="http://localhost:8000"))
        monkeypatch.setattr(main, "list_vision_models", MagicMock(side_effect=AssertionError("Ollama read")))

        def sees(value):
            monkeypatch.setattr(OMLXRuntimeClient, "can_see_images", lambda self: value)
        sees(True)
        return sees

    @pytest.mark.parametrize("saved", ["", "gemma4:31b-cloud"])
    def test_shows_the_omlx_chat_model(self, client, omlx, monkeypatch, saved):
        monkeypatch.setenv(image_model.IMAGE_MODEL_ENV, saved)
        assert client.get("/settings/image-model").json() == {
            "engine": "omlx", "model": saved, "resolved": "gemma-omlx",
            "local_models": [], "cloud_models": [], "models_error": None, "apple_vision": True,
        }

    def test_text_only_model_and_unreachable_differ(self, client, omlx):
        omlx(False)
        body = client.get("/settings/image-model").json()
        assert body["resolved"] == "" and body["models_error"] is None
        omlx(None)
        body = client.get("/settings/image-model").json()
        assert body["resolved"] == "" and "oMLX isn't reachable" in body["models_error"]

    def test_off_and_back_on(self, client, omlx):
        body = client.put("/settings/image-model", json={"model": "off"}).json()
        assert (body["engine"], body["model"], body["resolved"]) == ("omlx", "off", "")
        body = client.put("/settings/image-model", json={"model": ""}).json()
        assert (body["model"], body["resolved"]) == ("", "gemma-omlx")
