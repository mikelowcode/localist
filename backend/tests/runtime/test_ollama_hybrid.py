"""
Ollama hybrid inference (§16.37): the hybrid client, its Settings endpoints and its wiring into a conversation.

Merged 2026-12-18 (test consolidation, Phase C) from: test_ollama_hybrid.py, test_ollama_hybrid_settings.py, test_ollama_hybrid_wiring.py.

── test_ollama_hybrid.py ──
Ollama hybrid inference, Phase 1 (2026-11-14, §16.37): HybridOllamaRuntimeClient
and ConversationTierTracker in isolation. Not wired into the app yet.

  H-1  Construction: local must be non-cloud, cloud must be "-cloud"; cap range.
  H-2  Tracker: under cap → local; over → cloud and latched for the rest of
       the conversation; a new conversation starts local; cap is live.
  H-3  Calls follow use_tier(); default is local; is_local and
       context_profile follow the tier; tiers don't leak across contexts.
  H-4  embed() and keep-alive reset always go to the local client.
  H-5  Cloud failure before the first token: small prompt → retried on local
       (last_fell_back); large prompt → CloudTierUnavailableError. Local
       failures and mid-stream failures are not retried.
  H-6  health_check() adds cloud_model / cloud_model_found.

All inference is mocked; no live Ollama needed.

── test_ollama_hybrid_settings.py ──
Ollama hybrid inference, Phase 3 (2026-11-14, §16.37): GET/PUT
/settings/ollama-hybrid and the hybrid fields on GET /health.

  S-1  GET returns the saved settings, cap presets/range, and whether the
       hybrid client is live.
  S-2  PUT turning hybrid on (Ollama active) validates, persists to .env and
       rebuilds the controller onto a HybridOllamaRuntimeClient; turning it
       off rebuilds back to the plain client.
  S-3  A cap-only change updates the live client in place (no rebuild,
       cloud latches kept).
  S-4  Validation: model kinds, both models to turn on, served by Ollama,
       Ollama reachable, cap range — nothing is persisted on a rejection.
  S-5  Another backend active: saved, not applied live, no rebuild.
  S-6  GET /health reports hybrid / cloud model / cap.

Ollama, the controller build and .env location are all stubbed.

── test_ollama_hybrid_wiring.py ──
Ollama hybrid inference, Phase 2 (2026-11-14, §16.37): the hybrid client wired
into runtime_factory, ControllerAgent and the keep-alive setting.

  W-1  runtime_factory builds a HybridOllamaRuntimeClient when enabled with
       valid models; an invalid hybrid config falls back to the plain client.
  W-2  A turn runs on the tier its conversation size picks: under the cap
       local, over it cloud (swapped once, then latched); a new conversation
       starts local; attached session files count toward the size. The
       turn's metadata carries "hybrid" (also on the early answer_ready
       payload the stream sends).
  W-3  A cloud conversation gets the cloud history budget; when cloud fails
       before its first token the answer is rebuilt with local-sized history
       and answered locally (fell_back), and the next turn tries cloud again.
  W-4  route_task() follows the conversation's existing latch.
  W-5  Non-hybrid runtimes add no "hybrid" metadata.
  W-6  "Keep model loaded" applies live to the hybrid client.

Inference and embeddings are faked; SQLite is a tmp_path DB.
"""

from __future__ import annotations

import asyncio
import threading
from unittest.mock import MagicMock
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from localist import main
from localist import session_files
from localist.base_runtime_client import BaseRuntimeClient
from localist.context_profile import CLOUD_PROFILE, profile_for
from localist.controller_agent import AgentResult, ControllerAgent, TaskStatus
from localist.memory_manager import MemoryManager
from localist.ollama_hybrid import DEFAULT_HYBRID_TOKEN_CAP, MAX_HYBRID_TOKEN_CAP, MIN_HYBRID_TOKEN_CAP, TIER_CLOUD, TIER_LOCAL, CloudTierUnavailableError, ConversationTierTracker, HybridOllamaRuntimeClient, validate_token_cap
from localist.ollama_hybrid import HybridOllamaRuntimeClient
from localist.ollama_hybrid import TIER_CLOUD, TIER_LOCAL, HybridOllamaRuntimeClient
from localist.ollama_runtime_client import OllamaRuntimeClient
from localist.planner import RoutingPlan
from localist.runtime_factory import create_runtime


# ===========================================================================
# From test_ollama_hybrid.py
# ===========================================================================

LOCAL = "gemma4:12b-mlx"
CLOUD = "gemma4:31b-cloud"


def _fake_stream(name: str, fail: str | None = None):
    """infer_stream stand-in: yields "<name>:a", "<name>:b". fail="before"
    raises on the first next(); fail="after" raises after one chunk."""
    calls: list[dict] = []

    def infer_stream(**kwargs):
        calls.append(kwargs)
        if fail == "before":
            raise RuntimeError(f"{name} down")
        yield f"{name}:a"
        if fail == "after":
            raise RuntimeError(f"{name} dropped")
        yield f"{name}:b"

    infer_stream.calls = calls
    return infer_stream


@pytest.fixture
def hybrid():
    h = HybridOllamaRuntimeClient.build(LOCAL, CLOUD, embedding_model="nomic-embed-text:latest")
    h._local.infer_stream = _fake_stream("local")
    h._cloud.infer_stream = _fake_stream("cloud")
    return h


# H-1 -----------------------------------------------------------------------

def test_rejects_cloud_model_as_local():
    with pytest.raises(ValueError, match="must not be a cloud model"):
        HybridOllamaRuntimeClient.build(CLOUD, CLOUD)


def test_rejects_non_cloud_model_as_cloud():
    with pytest.raises(ValueError, match="must be a '-cloud' model"):
        HybridOllamaRuntimeClient.build(LOCAL, LOCAL)


@pytest.mark.parametrize("bad", [MIN_HYBRID_TOKEN_CAP - 1, MAX_HYBRID_TOKEN_CAP + 1, "lots", None])
def test_cap_out_of_range_rejected(bad):
    with pytest.raises(ValueError):
        validate_token_cap(bad)


def test_default_cap_is_4000(hybrid):
    assert DEFAULT_HYBRID_TOKEN_CAP == 4_000
    assert hybrid.tracker.cap == 4_000


def test_conforms_to_base_runtime_protocol(hybrid):
    assert isinstance(hybrid, BaseRuntimeClient)


# H-2 -----------------------------------------------------------------------

def test_under_cap_stays_local(hybrid):
    d = hybrid.decide_tier("c1", 4_000)
    assert (d.tier, d.model, d.swapped) == (TIER_LOCAL, LOCAL, False)


def test_over_cap_moves_to_cloud_and_latches(hybrid):
    d = hybrid.decide_tier("c1", 4_001)
    assert (d.tier, d.model, d.swapped) == (TIER_CLOUD, CLOUD, True)
    # Later turns stay on cloud and don't report a new swap, even if the
    # measured size dropped (e.g. a session file was removed).
    d2 = hybrid.decide_tier("c1", 100)
    assert (d2.tier, d2.swapped) == (TIER_CLOUD, False)


def test_new_conversation_starts_local(hybrid):
    hybrid.decide_tier("c1", 9_000)
    assert hybrid.decide_tier("c2", 50).tier == TIER_LOCAL


def test_no_conversation_id_is_always_local(hybrid):
    assert hybrid.decide_tier(None, 50_000).tier == TIER_LOCAL
    assert hybrid.decide_tier("", 50_000).tier == TIER_LOCAL


def test_cap_change_applies_next_decision_and_keeps_latches(hybrid):
    hybrid.decide_tier("c1", 5_000)          # latched at cap 4,000
    hybrid.tracker.cap = 8_000
    assert hybrid.decide_tier("c2", 5_000).tier == TIER_LOCAL
    assert hybrid.decide_tier("c1", 5_000).tier == TIER_CLOUD


def test_tracker_is_bounded_and_forgotten_conversations_are_remeasured(monkeypatch):
    from localist import ollama_hybrid
    monkeypatch.setattr(ollama_hybrid, "_MAX_TRACKED_CONVERSATIONS", 2)
    t = ConversationTierTracker(1_000)
    for cid in ("a", "b", "c"):
        t.decide(cid, 2_000)
    assert t.tier_of("a") == TIER_LOCAL       # evicted
    assert t.decide("a", 2_000) == (TIER_CLOUD, True)
    assert t.decide("a", 10) == (TIER_CLOUD, False)


# H-3 -----------------------------------------------------------------------

def test_default_tier_is_local(hybrid):
    assert hybrid.infer("hi") == "local:alocal:b"
    assert hybrid.is_local is True
    assert hybrid.active_model == LOCAL


def test_use_tier_routes_calls_and_restores(hybrid):
    with hybrid.use_tier(TIER_CLOUD):
        assert list(hybrid.infer_stream("hi")) == ["cloud:a", "cloud:b"]
        assert hybrid.is_local is False
        assert hybrid.active_model == CLOUD
        assert profile_for(hybrid) is CLOUD_PROFILE
    assert hybrid.active_tier == TIER_LOCAL
    assert profile_for(hybrid) is not CLOUD_PROFILE


def test_use_tier_rejects_unknown(hybrid):
    with pytest.raises(ValueError):
        with hybrid.use_tier("orbit"):
            pass


def test_tier_follows_asyncio_to_thread_but_not_other_contexts(hybrid):
    seen: dict[str, str] = {}

    async def run():
        with hybrid.use_tier(TIER_CLOUD):
            seen["to_thread"] = await asyncio.to_thread(hybrid.infer, "x")

    asyncio.run(run())
    t = threading.Thread(target=lambda: seen.__setitem__("plain", hybrid.infer("x")))
    t.start(); t.join()
    assert seen == {"to_thread": "cloud:acloud:b", "plain": "local:alocal:b"}


def test_infer_passes_arguments_through(hybrid):
    with hybrid.use_tier(TIER_CLOUD):
        hybrid.infer("p", system="s", max_tokens=7, temperature=0.5, label="L", timeout=3.0)
    assert hybrid._cloud.infer_stream.calls[-1] == dict(
        prompt="p", system="s", max_tokens=7, temperature=0.5, label="L", timeout=3.0,
    )


# H-4 -----------------------------------------------------------------------

def test_embed_always_uses_local_client(hybrid, monkeypatch):
    monkeypatch.setattr(hybrid._local, "embed", lambda text: [1.0])
    monkeypatch.setattr(hybrid._cloud, "embed", lambda text: pytest.fail("cloud embed"))
    with hybrid.use_tier(TIER_CLOUD):
        assert hybrid.embed("q") == [1.0]


def test_keep_alive_applies_to_both_and_reset_targets_local(hybrid, monkeypatch):
    hybrid.keep_alive = "1m"
    assert hybrid._local.keep_alive == hybrid._cloud.keep_alive == "1m"
    assert hybrid.keep_alive == "1m"
    monkeypatch.setattr(hybrid._local, "reset_keep_alive_to_default", lambda: True)
    monkeypatch.setattr(hybrid._cloud, "reset_keep_alive_to_default", lambda: pytest.fail("cloud"))
    assert hybrid.reset_keep_alive_to_default() is True


def test_last_completion_reports_the_client_that_served(hybrid, monkeypatch):
    monkeypatch.setattr(type(hybrid._cloud), "last_completion",
                        property(lambda self: {"model": self._chat_model}))
    assert hybrid.last_completion is None
    with hybrid.use_tier(TIER_CLOUD):
        hybrid.infer("x")
    assert hybrid.last_completion == {"model": CLOUD}


# H-5 -----------------------------------------------------------------------

def test_cloud_failure_small_prompt_retries_on_local(hybrid):
    hybrid._cloud.infer_stream = _fake_stream("cloud", fail="before")
    with hybrid.use_tier(TIER_CLOUD):
        assert hybrid.infer("short prompt", label="episodic") == "local:alocal:b"
        assert hybrid.last_fell_back is True
    assert hybrid._local.infer_stream.calls[-1]["label"] == "episodic"
    # The next call tries cloud again and clears the flag.
    hybrid._cloud.infer_stream = _fake_stream("cloud")
    with hybrid.use_tier(TIER_CLOUD):
        assert hybrid.infer("x") == "cloud:acloud:b"
        assert hybrid.last_fell_back is False


def test_cloud_failure_large_prompt_raises_for_controller_rebuild(hybrid):
    hybrid._cloud.infer_stream = _fake_stream("cloud", fail="before")
    big = "w" * 4 * (hybrid.tracker.cap + 1)
    with hybrid.use_tier(TIER_CLOUD):
        with pytest.raises(CloudTierUnavailableError) as info:
            hybrid.infer(big)
    assert isinstance(info.value, RuntimeError)
    assert hybrid._local.infer_stream.calls == []


def test_local_failure_is_not_retried(hybrid):
    hybrid._local.infer_stream = _fake_stream("local", fail="before")
    with pytest.raises(RuntimeError, match="local down"):
        hybrid.infer("x")
    assert hybrid._cloud.infer_stream.calls == []


def test_cloud_failure_mid_stream_is_not_retried(hybrid):
    hybrid._cloud.infer_stream = _fake_stream("cloud", fail="after")
    got = []
    with hybrid.use_tier(TIER_CLOUD):
        with pytest.raises(RuntimeError, match="cloud dropped"):
            for chunk in hybrid.infer_stream("x"):
                got.append(chunk)
    assert got == ["cloud:a"]
    assert hybrid._local.infer_stream.calls == []


# H-6 -----------------------------------------------------------------------

def test_health_check_adds_cloud_fields(hybrid, monkeypatch):
    monkeypatch.setattr(hybrid._local, "health_check", lambda: {
        "reachable": True, "models": [LOCAL, CLOUD], "chat_model": LOCAL,
        "chat_model_found": True,
    })
    h = hybrid.health_check()
    assert h["chat_model"] == LOCAL and h["chat_model_found"] is True
    assert h["hybrid"] is True
    assert (h["cloud_model"], h["cloud_model_found"], h["token_cap"]) == (CLOUD, True, 4_000)


def test_health_check_reports_missing_cloud_model(hybrid, monkeypatch):
    monkeypatch.setattr(hybrid._local, "health_check", lambda: {
        "reachable": True, "models": [LOCAL], "chat_model": LOCAL, "chat_model_found": True,
    })
    assert hybrid.health_check()["cloud_model_found"] is False


# H-7 -----------------------------------------------------------------------

def test_list_chat_models_splits_and_drops_embedding_models(monkeypatch):
    from localist import ollama_hybrid
    monkeypatch.setattr(OllamaRuntimeClient, "health_check", lambda self: {
        "reachable": True, "models": [LOCAL, CLOUD, "nomic-embed-text:latest", "mystery:1b"],
    })
    caps = {LOCAL: ["completion"], CLOUD: ["completion", "tools"], "nomic-embed-text:latest": ["embedding"]}
    monkeypatch.setattr(ollama_hybrid, "_capabilities", lambda base, m: caps.get(m))
    out = ollama_hybrid.list_chat_models("http://localhost:11434")
    assert out["local"] == [LOCAL, "mystery:1b"]       # unreadable capabilities: kept
    assert out["cloud"] == [CLOUD]
    assert out["reachable"] is True


# ===========================================================================
# From test_ollama_hybrid_settings.py
# ===========================================================================

SERVED = [LOCAL, CLOUD, "nomic-embed-text:latest"]


@pytest.fixture()
def api(tmp_path, monkeypatch, app_state):
    monkeypatch.setattr(main, "_PROJECT_ROOT", tmp_path)
    app_state.set(
        settings=main.Settings(runtime_backend="ollama", chat_model_ollama=LOCAL),
        runtime=OllamaRuntimeClient(chat_model=LOCAL),
        controller=MagicMock(),
        memory_manager=MagicMock(),
    )

    served = {"reachable": True, "models": list(SERVED), "local": [LOCAL], "cloud": [CLOUD], "error": None}
    monkeypatch.setattr(main, "_ollama_chat_models", lambda settings: served)

    builds: list[object] = []

    def fake_create_and_check(settings, backend):
        rt = create_runtime(backend, chat_model=main._resolve_chat_model(settings, backend),
                            **main._ollama_hybrid_kwargs(settings))
        builds.append(rt)
        return rt, {"reachable": True, "base_url": "http://localhost:11434"}

    monkeypatch.setattr(main, "_create_and_check_backend", fake_create_and_check)
    monkeypatch.setattr(main, "_build_controller",
                        lambda *a, **k: (MagicMock(), MagicMock(), MagicMock()))
    return TestClient(main.app), tmp_path, served, builds


def _env(tmp_path) -> str:
    p = tmp_path / ".env"
    return p.read_text() if p.exists() else ""


# S-1 -----------------------------------------------------------------------

def test_get_defaults(api):
    client, *_ = api
    body = client.get("/settings/ollama-hybrid").json()
    assert body["enabled"] is False
    assert body["token_cap"] == 4_000
    assert body["cap_presets"] == [2_000, 4_000, 8_000, 16_000]
    assert (body["cap_min"], body["cap_max"]) == (1_000, 100_000)
    assert body["active"] is False
    assert (body["local_models"], body["cloud_models"], body["models_error"]) == ([LOCAL], [CLOUD], None)


def test_get_reports_unreachable_ollama(api):
    client, _, served, _ = api
    served.update(reachable=False, models=[], local=[], cloud=[])
    body = client.get("/settings/ollama-hybrid").json()
    assert body["local_models"] == [] and "isn't reachable" in body["models_error"]


# S-2 -----------------------------------------------------------------------

def test_enable_persists_and_rebuilds_onto_hybrid(api):
    client, tmp_path, _, builds = api
    r = client.put("/settings/ollama-hybrid", json={
        "enabled": True, "local_model": LOCAL, "cloud_model": CLOUD, "token_cap": 4_000,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["enabled"], body["active"], body["applied_live"]) == (True, True, True)
    assert isinstance(main._state.runtime, HybridOllamaRuntimeClient)
    assert main._state.runtime.cloud_model == CLOUD
    env = _env(tmp_path)
    for line in ("LOCALIST_OLLAMA_HYBRID_ENABLED=true",
                 f"LOCALIST_OLLAMA_HYBRID_LOCAL_MODEL={LOCAL}",
                 f"LOCALIST_OLLAMA_HYBRID_CLOUD_MODEL={CLOUD}",
                 "LOCALIST_OLLAMA_HYBRID_TOKEN_CAP=4000"):
        assert line in env
    assert len(builds) == 1


def test_disable_rebuilds_back_to_plain_client(api):
    client, tmp_path, _, builds = api
    client.put("/settings/ollama-hybrid", json={"enabled": True, "local_model": LOCAL, "cloud_model": CLOUD})
    r = client.put("/settings/ollama-hybrid", json={"enabled": False})
    assert r.status_code == 200
    assert r.json()["active"] is False
    assert type(main._state.runtime) is OllamaRuntimeClient
    assert "LOCALIST_OLLAMA_HYBRID_ENABLED=false" in _env(tmp_path)
    assert len(builds) == 2


# S-3 -----------------------------------------------------------------------

def test_cap_change_applies_in_place_and_keeps_latches(api):
    client, tmp_path, _, builds = api
    client.put("/settings/ollama-hybrid", json={"enabled": True, "local_model": LOCAL, "cloud_model": CLOUD})
    rt = main._state.runtime
    rt.decide_tier("c1", 5_000)                   # latched at 4,000
    r = client.put("/settings/ollama-hybrid", json={"token_cap": 8_000})
    assert r.status_code == 200 and r.json()["applied_live"] is True
    assert main._state.runtime is rt and len(builds) == 1
    assert rt.tracker.cap == 8_000
    assert rt.decide_tier("c1", 5_000).tier == "cloud"
    assert "LOCALIST_OLLAMA_HYBRID_TOKEN_CAP=8000" in _env(tmp_path)


# S-4 -----------------------------------------------------------------------

@pytest.mark.parametrize("payload,status,fragment", [
    ({"local_model": CLOUD}, 400, "is a cloud model"),
    ({"cloud_model": LOCAL}, 400, "not an Ollama Cloud"),
    ({"enabled": True}, 400, "both a local and a cloud model"),
    ({"enabled": True, "local_model": LOCAL}, 400, "both a local and a cloud model"),
    ({"enabled": True, "local_model": "gemma4:27b", "cloud_model": CLOUD}, 400, "Not served by Ollama: gemma4:27b"),
    ({"enabled": True, "local_model": "nomic-embed-text:latest", "cloud_model": CLOUD}, 400, "Not a chat model: nomic-embed-text:latest"),
    ({"token_cap": 999}, 400, "between 1,000 and 100,000"),
    ({"token_cap": 100_001}, 400, "between 1,000 and 100,000"),
])
def test_rejections_persist_nothing(api, payload, status, fragment):
    client, tmp_path, _, builds = api
    r = client.put("/settings/ollama-hybrid", json=payload)
    assert r.status_code == status
    assert fragment in r.json()["detail"]
    assert _env(tmp_path) == "" and builds == []
    assert main._state.settings.ollama_hybrid_enabled is False


def test_unreachable_ollama_blocks_enabling(api):
    client, tmp_path, served, builds = api
    served["reachable"] = False
    r = client.put("/settings/ollama-hybrid", json={"enabled": True, "local_model": LOCAL, "cloud_model": CLOUD})
    assert r.status_code == 502
    assert _env(tmp_path) == "" and builds == []


def test_models_can_be_saved_while_off(api):
    client, tmp_path, _, builds = api
    r = client.put("/settings/ollama-hybrid", json={"local_model": LOCAL, "cloud_model": CLOUD})
    assert r.status_code == 200
    assert r.json()["active"] is False and builds == []
    assert f"LOCALIST_OLLAMA_HYBRID_CLOUD_MODEL={CLOUD}" in _env(tmp_path)


# S-5 -----------------------------------------------------------------------

def test_other_backend_active_saves_without_applying(api):
    client, tmp_path, _, builds = api
    main._state.settings.runtime_backend = "openrouter"
    r = client.put("/settings/ollama-hybrid", json={"enabled": True, "local_model": LOCAL, "cloud_model": CLOUD})
    assert r.status_code == 200
    assert (r.json()["applied_live"], r.json()["active"]) == (False, False)
    assert builds == []
    assert "LOCALIST_OLLAMA_HYBRID_ENABLED=true" in _env(tmp_path)


# S-6 -----------------------------------------------------------------------

def test_health_reports_hybrid(api, monkeypatch):
    client, *_ = api
    h = HybridOllamaRuntimeClient.build(LOCAL, CLOUD, token_cap=8_000)
    monkeypatch.setattr(h._local, "health_check", lambda: {
        "reachable": True, "models": list(SERVED), "chat_model": LOCAL,
        "chat_model_found": True, "base_url": "http://localhost:11434",
    })
    main._state.runtime = h
    body = client.get("/health").json()
    assert body["hybrid"] is True
    assert (body["chat_model"], body["hybrid_cloud_model"]) == (LOCAL, CLOUD)
    assert body["hybrid_cloud_model_found"] is True
    assert body["hybrid_token_cap"] == 8_000


def test_health_plain_ollama_is_not_hybrid(api, monkeypatch):
    client, *_ = api
    monkeypatch.setattr(main._state.runtime, "health_check", lambda: {
        "reachable": True, "models": list(SERVED), "chat_model": LOCAL,
        "chat_model_found": True, "base_url": "http://localhost:11434",
    })
    body = client.get("/health").json()
    assert body["hybrid"] is False and body["hybrid_token_cap"] is None


# ===========================================================================
# From test_ollama_hybrid_wiring.py
# ===========================================================================

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def _clear_session_files():
    session_files.clear()
    yield
    session_files.clear()


def _stream(name: str, state: dict):
    def infer_stream(**kwargs):
        if state.get(f"{name}_down"):
            raise RuntimeError(f"{name} unavailable")
        yield f"{name} answer"
    return infer_stream


@pytest.fixture()
def wired_hybrid():
    h = HybridOllamaRuntimeClient.build(LOCAL, CLOUD, token_cap=4_000)
    h.state = {}
    h._local.infer_stream = _stream("local", h.state)
    h._cloud.infer_stream = _stream("cloud", h.state)
    h._local.embed = lambda text: [0.0] * 8
    return h


def _agent(runtime):
    """Conversational agent that answers through the runtime with the
    prebuilt prompt, recording the tier and prompt of every call."""
    calls: list[dict] = []
    agent = MagicMock()
    agent.name = "conversational_agent"
    agent.can_handle.return_value = True

    def run(subtask):
        turns = subtask.context.get("_prebuilt_working_memory_turns")
        calls.append({
            "tier":   runtime.active_tier,
            "prompt": subtask.context["_prebuilt_prompt"],
            # History goes as chat messages (PLAN_history_cache_reuse.md,
            # Phase B): what the model reads is the prompt plus the turns.
            "chars":  len(subtask.context["_prebuilt_prompt"])
                      + sum(len(t.content) for t in turns or ()),
            "turns":  turns,
        })
        kwargs = {}
        if turns is not None:
            kwargs["working_memory_turns"] = turns
        answer = "".join(runtime.infer_stream(
            prompt = subtask.context["_prebuilt_prompt"],
            system = subtask.context["_prebuilt_system"],
            **kwargs,
        ))
        return AgentResult(
            subtask_id = subtask.subtask_id,
            agent_name = "conversational_agent",
            status     = TaskStatus.COMPLETE,
            output     = {"answer": answer, "sources": [], "grounded": False},
        )

    agent.run.side_effect = run
    agent.calls = calls
    return agent


_PLAN = RoutingPlan(
    agent="conversational_agent", fetch_episodic=False, fetch_rag=False,
    priority=6, tools_to_call=[],
)


def _turn(ctrl, conversation_id: str, instruction: str = "Tell me more.", **callbacks):
    with patch("localist.controller_agent.MCPToolDispatcher"):
        return ctrl.handle_task_with_plan(
            {"instruction": instruction, "context": {"conversation_id": conversation_id}},
            _PLAN, **callbacks,
        )


def _grow(mm: MemoryManager, conversation_id: str, tokens: int) -> None:
    """Log earlier turns totalling ~`tokens` tokens (len//4)."""
    chunk = "word " * 400                        # 2,000 chars = 500 tokens
    for i in range(max(1, tokens // 500)):
        mm.add("user" if i % 2 == 0 else "assistant", chunk, task_id=conversation_id)


# W-1 -----------------------------------------------------------------------

@pytest.mark.usefixtures("_clear_session_files")
def test_factory_builds_hybrid_when_enabled():
    rt = create_runtime(
        "ollama", chat_model=CLOUD, ollama_hybrid_enabled=True,
        ollama_hybrid_local_model=LOCAL, ollama_hybrid_cloud_model=CLOUD,
        ollama_hybrid_token_cap=8_000, ollama_keep_alive="1m",
    )
    assert isinstance(rt, HybridOllamaRuntimeClient)
    assert (rt.local_model, rt.cloud_model, rt.tracker.cap, rt.keep_alive) == (LOCAL, CLOUD, 8_000, "1m")


@pytest.mark.usefixtures("_clear_session_files")
def test_factory_defaults_cap_when_unset():
    rt = create_runtime(
        "ollama", ollama_hybrid_enabled=True,
        ollama_hybrid_local_model=LOCAL, ollama_hybrid_cloud_model=CLOUD,
    )
    assert rt.tracker.cap == 4_000


@pytest.mark.usefixtures("_clear_session_files")
@pytest.mark.parametrize("local,cloud", [("", CLOUD), (LOCAL, ""), (CLOUD, CLOUD), (LOCAL, LOCAL)])
def test_factory_falls_back_to_plain_client_on_invalid_hybrid(local, cloud):
    rt = create_runtime(
        "ollama", chat_model=LOCAL, ollama_hybrid_enabled=True,
        ollama_hybrid_local_model=local, ollama_hybrid_cloud_model=cloud,
    )
    assert type(rt) is OllamaRuntimeClient
    assert rt._chat_model == LOCAL


@pytest.mark.usefixtures("_clear_session_files")
def test_factory_plain_client_when_disabled():
    rt = create_runtime(
        "ollama", chat_model=LOCAL, ollama_hybrid_enabled=False,
        ollama_hybrid_local_model=LOCAL, ollama_hybrid_cloud_model=CLOUD,
    )
    assert type(rt) is OllamaRuntimeClient


# W-2 -----------------------------------------------------------------------

@pytest.mark.usefixtures("_clear_session_files")
def test_short_conversation_answers_local(mm, wired_hybrid):
    agent = _agent(wired_hybrid)
    ctrl = ControllerAgent(runtime=wired_hybrid, agents=[agent], memory_manager=mm)
    result = _turn(ctrl, "c1")
    assert result["answer"] == "local answer"
    assert agent.calls[0]["tier"] == TIER_LOCAL
    h = result["metadata"]["hybrid"]
    assert (h["tier"], h["model"], h["swapped"], h["fell_back"], h["cap"]) == (
        TIER_LOCAL, LOCAL, False, False, 4_000,
    )


@pytest.mark.usefixtures("_clear_session_files")
def test_long_conversation_moves_to_cloud_once_then_stays(mm, wired_hybrid):
    _grow(mm, "c1", 4_500)
    agent = _agent(wired_hybrid)
    ctrl = ControllerAgent(runtime=wired_hybrid, agents=[agent], memory_manager=mm)

    first = _turn(ctrl, "c1")
    assert first["answer"] == "cloud answer"
    assert first["metadata"]["hybrid"]["swapped"] is True
    assert first["metadata"]["hybrid"]["size"] > 4_000

    second = _turn(ctrl, "c1")
    assert (second["metadata"]["hybrid"]["tier"], second["metadata"]["hybrid"]["swapped"]) == (TIER_CLOUD, False)

    other = _turn(ctrl, "c2")
    assert other["metadata"]["hybrid"]["tier"] == TIER_LOCAL
    assert wired_hybrid.active_tier == TIER_LOCAL          # nothing leaks out of a turn


@pytest.mark.usefixtures("_clear_session_files")
def test_session_files_count_toward_size(mm, wired_hybrid):
    # Two files (each file is capped at 4,000 tokens), ~4,500 tokens together.
    for name in ("a.md", "b.md"):
        assert session_files.add_file(name, "fact " * 1_800) is None
    ctrl = ControllerAgent(runtime=wired_hybrid, agents=[_agent(wired_hybrid)], memory_manager=mm)
    assert _turn(ctrl, "c1")["metadata"]["hybrid"]["tier"] == TIER_CLOUD


@pytest.mark.usefixtures("_clear_session_files")
def test_answer_ready_payload_carries_hybrid_metadata(mm, wired_hybrid):
    _grow(mm, "c1", 4_500)
    seen: list[dict] = []
    ctrl = ControllerAgent(runtime=wired_hybrid, agents=[_agent(wired_hybrid)], memory_manager=mm)
    _turn(ctrl, "c1", on_answer_ready=seen.append)
    assert seen and seen[0]["metadata"]["hybrid"]["swapped"] is True


@pytest.mark.usefixtures("_clear_session_files")
def test_blocking_handle_task_also_decides_tier(mm, wired_hybrid):
    _grow(mm, "c1", 4_500)
    agent = _agent(wired_hybrid)
    ctrl = ControllerAgent(runtime=wired_hybrid, agents=[agent], memory_manager=mm)
    with patch.object(ctrl._planner, "route", return_value=_PLAN), \
         patch("localist.controller_agent.MCPToolDispatcher"):
        result = ctrl.handle_task({"instruction": "More?", "context": {"conversation_id": "c1"}})
    assert agent.calls[0]["tier"] == TIER_CLOUD
    assert result["metadata"]["hybrid"]["tier"] == TIER_CLOUD


# W-3 -----------------------------------------------------------------------

@pytest.mark.usefixtures("_clear_session_files")
def test_cloud_tier_gets_full_history(mm, wired_hybrid):
    _grow(mm, "c1", 4_500)
    agent = _agent(wired_hybrid)
    ctrl = ControllerAgent(runtime=wired_hybrid, agents=[agent], memory_manager=mm)
    _turn(ctrl, "c1")
    # Cloud budget (60K) keeps all ~4.5K tokens of history, sent as
    # chat messages rather than [WORKING MEMORY] text.
    assert agent.calls[0]["chars"] // 4 > 4_000
    assert agent.calls[0]["turns"]
    assert "[WORKING MEMORY]" not in agent.calls[0]["prompt"]


@pytest.mark.usefixtures("_clear_session_files")
def test_cloud_failure_rebuilds_with_local_history_and_retries_cloud_next_turn(mm, wired_hybrid):
    _grow(mm, "c1", 4_500)
    agent = _agent(wired_hybrid)
    statuses: list[str] = []
    ctrl = ControllerAgent(runtime=wired_hybrid, agents=[agent], memory_manager=mm)

    wired_hybrid.state["cloud_down"] = True
    result = _turn(ctrl, "c1", on_status=statuses.append)

    assert result["status"] == "complete"
    assert result["answer"] == "local answer"
    assert [c["tier"] for c in agent.calls] == [TIER_CLOUD, TIER_LOCAL]
    # Rebuilt with the local history budget: the token cap since §16.38
    # (was the 300-token floor), so shorter than cloud's but not halved.
    # The cloud attempt's turns are replaced, not inherited.
    assert agent.calls[1]["chars"] < agent.calls[0]["chars"]
    assert agent.calls[1]["chars"] // 4 < wired_hybrid.tracker.cap + 1_500
    assert len(agent.calls[1]["turns"]) < len(agent.calls[0]["turns"])
    h = result["metadata"]["hybrid"]
    assert (h["tier"], h["model"], h["fell_back"]) == (TIER_LOCAL, LOCAL, True)
    assert any("Cloud model unavailable" in s for s in statuses)

    wired_hybrid.state["cloud_down"] = False
    again = _turn(ctrl, "c1")
    assert again["answer"] == "cloud answer"
    assert (again["metadata"]["hybrid"]["tier"], again["metadata"]["hybrid"]["fell_back"]) == (TIER_CLOUD, False)


def test_hybrid_passes_history_turns_to_the_serving_tier():
    """PLAN_history_cache_reuse.md, Phase B."""
    from localist.prompt_builder import Turn
    h = HybridOllamaRuntimeClient.build(LOCAL, CLOUD, token_cap=4_000)
    seen: dict[str, dict] = {}

    def recorder(name):
        def infer_stream(**kwargs):
            seen[name] = kwargs
            yield f"{name} answer"
        return infer_stream

    h._local.infer_stream = recorder("local")
    turns = [Turn("user", "q1"), Turn("agent", "a1")]
    assert h.infer("now?", system="sys", working_memory_turns=turns) == "local answer"
    assert seen["local"]["working_memory_turns"] is turns

    h.infer("side call", system="sys")
    assert "working_memory_turns" not in seen["local"]


def test_cloud_failure_size_counts_history_turns():
    """A cloud failure on a prompt whose history turns push it past the cap
    must ask for a rebuild, not retry the cloud-budget request locally."""
    from localist.ollama_hybrid import CloudTierUnavailableError, TIER_CLOUD as _CLOUD
    from localist.prompt_builder import Turn
    h = HybridOllamaRuntimeClient.build(LOCAL, CLOUD, token_cap=4_000)
    h._cloud.infer_stream = _stream("cloud", {"cloud_down": True})
    h._local.infer_stream = _stream("local", {})
    big = [Turn("user", "q" * 20_000), Turn("agent", "a" * 20_000)]   # ~10K tokens
    with h.use_tier(_CLOUD):
        with pytest.raises(CloudTierUnavailableError):
            h.infer("now?", system="sys", working_memory_turns=big)
        assert h.infer("now?", system="sys") == "local answer"


# W-4 -----------------------------------------------------------------------

@pytest.mark.usefixtures("_clear_session_files")
def test_route_task_follows_existing_latch(mm, wired_hybrid):
    ctrl = ControllerAgent(runtime=wired_hybrid, agents=[_agent(wired_hybrid)], memory_manager=mm)
    tiers: list[str] = []
    with patch.object(ctrl._planner, "route", side_effect=lambda **kw: tiers.append(wired_hybrid.active_tier) or _PLAN):
        ctrl.route_task("hi", {"conversation_id": "c1"})
        wired_hybrid.decide_tier("c1", 9_000)
        ctrl.route_task("hi", {"conversation_id": "c1"})
    assert tiers == [TIER_LOCAL, TIER_CLOUD]
    # Reading the latch doesn't consume the turn's "swapped" signal.
    assert wired_hybrid.decide_tier("c1", 9_000).swapped is False


# W-5 -----------------------------------------------------------------------

@pytest.mark.usefixtures("_clear_session_files")
def test_non_hybrid_runtime_has_no_hybrid_metadata(mm):
    rt = MagicMock()
    rt.infer.return_value = "no"
    rt.embed.return_value = [0.0] * 8
    agent = MagicMock()
    agent.name = "conversational_agent"
    agent.run.side_effect = lambda st: AgentResult(
        subtask_id=st.subtask_id, agent_name="conversational_agent",
        status=TaskStatus.COMPLETE, output={"answer": "fine", "sources": [], "grounded": False},
    )
    ctrl = ControllerAgent(runtime=rt, agents=[agent], memory_manager=mm)
    assert "hybrid" not in _turn(ctrl, "c1")["metadata"]


# W-6 -----------------------------------------------------------------------

@pytest.mark.usefixtures("_clear_session_files")
def test_keep_alive_setting_applies_to_hybrid(wired_hybrid, monkeypatch):
    from localist import main
    monkeypatch.setattr(main._state, "runtime", wired_hybrid)
    assert main._apply_keep_alive_live("1m") is True
    assert wired_hybrid._local.keep_alive == "1m"


# §16.38 (PLAN_followups_and_history.md Phase A): the local tier's history
# budget is the token cap, not the 300-token floor ---------------------------

def test_local_tier_history_budget_is_token_cap():
    from localist.context_profile import CLOUD_PROFILE, profile_for
    h = HybridOllamaRuntimeClient.build(LOCAL, CLOUD, token_cap=4_000)
    with h.use_tier(TIER_LOCAL):
        assert profile_for(h).working_memory_tokens == 4_000
    with h.use_tier(TIER_CLOUD):
        assert profile_for(h) is CLOUD_PROFILE


def test_local_tier_history_budget_follows_cap_change():
    from localist.context_profile import profile_for
    h = HybridOllamaRuntimeClient.build(LOCAL, CLOUD, token_cap=4_000)
    h.tracker.cap = 6_000
    with h.use_tier(TIER_LOCAL):
        assert profile_for(h).working_memory_tokens == 6_000


def test_hybrid_reports_local_context_length():
    h = HybridOllamaRuntimeClient.build(LOCAL, CLOUD)
    h._local.max_model_len = 262_144
    assert h.max_model_len == 262_144
