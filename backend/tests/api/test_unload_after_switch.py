"""
Unloading the previous backend's models after a live switch (main.py
_unload_previous_engine and the clients' unload_models(), §16.41). No real
engine: requests is patched, or the runtime is a stub.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from localist import main, ollama_runtime_client, omlx_runtime_client
from localist.controller_agent import ControllerAgent
from localist.memory_manager import MemoryManager
from localist.ollama_hybrid import HybridOllamaRuntimeClient
from localist.ollama_runtime_client import OllamaRuntimeClient
from localist.omlx_runtime_client import OMLXRuntimeClient


class FakeHTTP:
    """requests.get/post for one module: GETs answer from `replies` by URL
    ending, POSTs are recorded."""

    def __init__(self, replies):
        self.replies, self.posts = replies, []

    def get(self, url, **kw):
        body = next(v for k, v in self.replies.items() if url.endswith(k))
        if isinstance(body, Exception):
            raise body
        return SimpleNamespace(json=lambda: body, raise_for_status=lambda: None)

    def post(self, url, json=None, **kw):
        self.posts.append((url, json))
        if json and json.get("keep_alive") == 0:   # Ollama drops the model
            ps = self.replies["/api/ps"]
            ps["models"] = [m for m in ps["models"] if m["name"].removesuffix(":latest") != json["model"]]
        return SimpleNamespace(raise_for_status=lambda: None)

    def install(self, monkeypatch, module):
        monkeypatch.setattr(module.requests, "get", self.get)
        monkeypatch.setattr(module.requests, "post", self.post)
        return self


class TestClients:
    def test_ollama_unloads_only_loaded_models(self, monkeypatch, caplog):
        http = FakeHTTP({"/api/ps": {"models": [
            {"name": "gemma4:12b-mlx", "model": "gemma4:12b-mlx"},
            {"name": "embeddinggemma:latest", "model": "embeddinggemma:latest"},
            {"name": "someone-elses:7b", "model": "someone-elses:7b"},
        ]}}).install(monkeypatch, ollama_runtime_client)
        client = OllamaRuntimeClient(chat_model="gemma4:12b-mlx", base_url="http://o")
        assert client.unload_models(["gemma4:12b-mlx", "embeddinggemma", "idle:1b"]) == [
            "gemma4:12b-mlx", "embeddinggemma"]
        assert http.posts == [
            ("http://o/api/generate", {"model": "gemma4:12b-mlx", "keep_alive": 0}),
            ("http://o/api/generate", {"model": "embeddinggemma", "keep_alive": 0}),
        ]
        assert "unload failed" not in caplog.text   # errors are only logged

    def test_ollama_returns_once_the_model_is_gone(self, monkeypatch, caplog):
        """Ollama answers the unload first and drops the model a moment later."""
        polls = [["m:1b"], ["m:1b"], ["m:1b"], []]
        monkeypatch.setattr(ollama_runtime_client.requests, "get", lambda url, **kw: SimpleNamespace(
            json=lambda n=polls.pop(0): {"models": [{"name": x, "model": x} for x in n]},
            raise_for_status=lambda: None))
        monkeypatch.setattr(ollama_runtime_client.requests, "post",
                            lambda url, **kw: SimpleNamespace(raise_for_status=lambda: None))
        assert OllamaRuntimeClient(chat_model="m:1b").unload_models(["m:1b"]) == ["m:1b"]
        assert polls == [] and "unload failed" not in caplog.text

    def test_omlx_unloads_only_loaded_models(self, monkeypatch):
        http = FakeHTTP({"/v1/models/status": {"models": [
            {"id": "gemma", "loaded": True}, {"id": "embed", "loaded": False},
            {"id": "other-app", "loaded": True},
        ]}}).install(monkeypatch, omlx_runtime_client)
        assert OMLXRuntimeClient(chat_model="gemma", base_url="http://x").unload_models(["gemma", "embed"]) == ["gemma"]
        assert http.posts == [("http://x/v1/models/gemma/unload", None)]

    @pytest.mark.parametrize("module, client, path", [
        (ollama_runtime_client, OllamaRuntimeClient(chat_model="m"), "/api/ps"),
        (omlx_runtime_client, OMLXRuntimeClient(chat_model="m"), "/v1/models/status"),
    ])
    def test_unreachable_never_raises(self, monkeypatch, module, client, path):
        http = FakeHTTP({path: ConnectionError("down")}).install(monkeypatch, module)
        assert client.unload_models(["m"]) == [] and http.posts == []

    @pytest.mark.parametrize("status, busy", [
        ({"active_requests": 1, "waiting_requests": 0}, True),
        ({"active_requests": 0, "waiting_requests": 2}, True),
        ({"active_requests": 0, "waiting_requests": 0}, False),
        (ConnectionError("down"), False),
    ])
    def test_omlx_is_busy(self, monkeypatch, status, busy):
        monkeypatch.setattr(omlx_runtime_client, "_inflight_count", 0)
        FakeHTTP({"/api/status": status}).install(monkeypatch, omlx_runtime_client)
        assert OMLXRuntimeClient(chat_model="m").is_busy() is busy

    def test_cloud_models_are_not_local(self):
        assert OllamaRuntimeClient(chat_model="gemma4:31b-cloud").local_chat_models == []
        hybrid = HybridOllamaRuntimeClient.build(local_model="gemma4:12b-mlx", cloud_model="gemma4:31b-cloud")
        assert hybrid.local_chat_models == ["gemma4:12b-mlx"]


class TestModelsToUnload:
    def _models(self, monkeypatch, backend, runtime, *, embedding_from, describer="gemma4:e4b-mlx"):
        settings = main.Settings(
            _env_file=None, embedding_model_ollama="embeddinggemma", embedding_model_omlx="embed-omlx")
        monkeypatch.setattr(main, "_image_describe_model", lambda s: describer)
        monkeypatch.setattr(main._state, "active_embedding_backend", embedding_from)
        return main._models_to_unload(settings, backend, runtime)

    def test_ollama_chat_describer_and_embedding(self, monkeypatch):
        rt = OllamaRuntimeClient(chat_model="gemma4:12b-mlx")
        assert self._models(monkeypatch, "ollama", rt, embedding_from="omlx") == [
            "gemma4:12b-mlx", "embeddinggemma", "gemma4:e4b-mlx"]

    def test_embedding_model_still_in_use_is_kept(self, monkeypatch):
        rt = OllamaRuntimeClient(chat_model="gemma4:12b-mlx")
        assert "embeddinggemma" not in self._models(monkeypatch, "ollama", rt, embedding_from="ollama")

    def test_cloud_models_are_skipped(self, monkeypatch):
        rt = OllamaRuntimeClient(chat_model="gemma4:31b-cloud")
        assert self._models(monkeypatch, "ollama", rt, embedding_from="ollama",
                            describer="gemma4:31b-cloud") == []

    def test_omlx_never_reads_ollamas_describer(self, monkeypatch):
        rt = OMLXRuntimeClient(chat_model="gemma")
        assert self._models(monkeypatch, "omlx", rt, embedding_from="ollama") == ["gemma", "embed-omlx"]


class StubRuntime:
    def __init__(self, busy=()):
        self.busy, self.unloaded, self.local_chat_models = list(busy), [], ["gemma"]

    def is_busy(self):
        return self.busy.pop(0) if self.busy else False

    def unload_models(self, models):
        self.unloaded.append(models)
        return models


@pytest.fixture()
def switched(monkeypatch):
    """oMLX has just been replaced by Ollama; short waits."""
    settings = main.Settings(_env_file=None, runtime_backend="ollama")
    monkeypatch.setattr(main._state, "settings", settings)
    monkeypatch.setattr(main, "_runtime_switch_lock", asyncio.Lock())
    monkeypatch.setattr(main, "_models_to_unload", lambda s, b, r: list(r.local_chat_models))
    monkeypatch.setattr(main, "_UNLOAD_POLL_SECONDS", 0.01)
    monkeypatch.setattr(main, "_UNLOAD_QUIET_SECONDS", 0.05)
    return settings


def _unload(runtime, controller=None):
    asyncio.run(main._unload_previous_engine("omlx", runtime, controller or SimpleNamespace(active_turns=0)))


class TestUnloadPreviousEngine:
    def test_idle_engine_is_unloaded_at_once(self, switched, monkeypatch):
        monkeypatch.setattr(main, "_UNLOAD_QUIET_SECONDS", 60.0)
        runtime = StubRuntime()
        _unload(runtime)
        assert runtime.unloaded == [["gemma"]]

    def test_waits_for_a_running_request(self, switched):
        runtime = StubRuntime(busy=[True, True, False, True])
        _unload(runtime)
        assert runtime.busy == [] and runtime.unloaded == [["gemma"]]

    def test_waits_for_a_turn_between_model_calls(self, switched):
        runtime, controller = StubRuntime(), SimpleNamespace(active_turns=1)

        async def scenario():
            task = asyncio.create_task(main._unload_previous_engine("omlx", runtime, controller))
            await asyncio.sleep(0.1)
            assert runtime.unloaded == []
            controller.active_turns = 0
            await task
        asyncio.run(scenario())
        assert runtime.unloaded == [["gemma"]]

    def test_switching_back_cancels(self, switched):
        runtime = StubRuntime(busy=[True] * 5)
        switched.runtime_backend = "omlx"
        _unload(runtime)
        assert runtime.unloaded == []

    def test_gives_up_on_an_engine_that_stays_busy(self, switched, monkeypatch):
        monkeypatch.setattr(main, "_UNLOAD_GIVE_UP_AFTER", 0.05)
        runtime = StubRuntime(busy=[True] * 1000)
        _unload(runtime)
        assert runtime.unloaded == []

    def test_busy_again_right_before_the_unload_keeps_waiting(self, switched):
        runtime = StubRuntime(busy=[False, True, False])   # the 2nd check is the one under the lock
        _unload(runtime)
        assert runtime.busy == [] and runtime.unloaded == [["gemma"]]

    @pytest.mark.parametrize("warm_up_after", [True, False])
    def test_postponed_warm_up_runs_after_the_unload(self, switched, monkeypatch, warm_up_after):
        events, runtime = [], StubRuntime(busy=[True])
        runtime.unload_models = lambda models: events.append("unload") or models
        monkeypatch.setattr(main, "_warm_up_controller", lambda *a: events.append("warm up"))
        asyncio.run(main._unload_previous_engine(
            "omlx", runtime, SimpleNamespace(active_turns=0), warm_up_after=warm_up_after))
        assert events == ["unload"] + ["warm up"] * warm_up_after

    def test_which_backends_run_local_models(self):
        assert main._runs_local_models(OMLXRuntimeClient(chat_model="m"))
        assert main._runs_local_models(OllamaRuntimeClient(chat_model="m"))
        assert not main._runs_local_models(MagicMock())   # e.g. OpenRouter


class TestSwitchEndpoint:
    """The new model loads (warm-up) only after the old one is unloaded."""

    def _switch(self, tmp_path, monkeypatch, app_state, target, *, busy=False):
        events = []
        old_runtime = OMLXRuntimeClient(chat_model="gemma")
        monkeypatch.setattr(OMLXRuntimeClient, "is_busy", lambda self: busy)
        monkeypatch.setattr(OMLXRuntimeClient, "unload_models",
                            lambda self, models: events.append(("unload", models)) or models)
        new = MagicMock()
        new.health_check.return_value = {
            "reachable": True, "base_url": "http://f", "models": ["m"], "chat_model_found": True,
            "embed_model_found": False, "error": None, "chat_model": "m"}
        monkeypatch.setattr(main, "_PROJECT_ROOT", tmp_path)
        monkeypatch.setattr(main, "create_runtime", lambda backend, **kw: new)
        monkeypatch.setattr(main, "_run_cache_warmup", lambda *a: events.append(("warm up",)))
        monkeypatch.setattr(main, "_schedule_unload", lambda b, r, c, warm_up_after: events.append(
            ("scheduled", b, r is old_runtime, warm_up_after)))
        app_state.set(
            settings=main.Settings(_env_file=None, runtime_backend="omlx"),
            memory_manager=MemoryManager(db_path=tmp_path / "m.db"), templates_dir=tmp_path,
            runtime=old_runtime, wiki_agent=MagicMock(), controller=SimpleNamespace(active_turns=0),
        )
        resp = TestClient(main.app).post("/settings/runtime-backend", json={"backend": target})
        assert resp.status_code == 200
        return events

    def test_idle_unloads_before_the_warm_up(self, tmp_path, monkeypatch, app_state):
        assert self._switch(tmp_path, monkeypatch, app_state, "ollama") == [
            ("unload", ["gemma"]), ("warm up",), ("scheduled", "omlx", True, False)]

    def test_busy_postpones_both(self, tmp_path, monkeypatch, app_state):
        assert self._switch(tmp_path, monkeypatch, app_state, "ollama", busy=True) == [
            ("scheduled", "omlx", True, True)]

    def test_same_backend_unloads_nothing(self, tmp_path, monkeypatch, app_state):
        assert self._switch(tmp_path, monkeypatch, app_state, "omlx") == [("warm up",)]


def test_controller_counts_active_turns():
    agent = MagicMock()
    agent.name = "conversational_agent"
    ctrl = ControllerAgent(runtime=MagicMock(), agents=[agent], memory_manager=None)
    seen = []

    def run(subtask):
        seen.append(ctrl.active_turns)
        raise RuntimeError("boom")
    agent.run.side_effect = run
    ctrl.handle_task({"instruction": "hello there"})
    assert seen and seen[0] >= 1
    assert ctrl.active_turns == 0
