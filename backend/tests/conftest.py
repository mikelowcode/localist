"""
Shared pytest fixtures for the backend test suite.

Env isolation for SEARCH_PROVIDER / BRAVE_API_KEY / LANGSEARCH_API_KEY /
LOCALIST_RESEARCH_LOOP_ENABLED / OLLAMA_API_KEY / WEB_SEARCH_PROVIDER
-----------------------------------------------------------------------
mcp_server/main.py calls load_dotenv() at import time (needed so the real
localist-mcp service picks up config from backend/.env when launched
normally). Whenever any test — in this file or transitively via another
test module's import — imports mcp_server.main within the same pytest
process, that load_dotenv() call populates os.environ with whatever is
actually in backend/.env, including real values for these vars.
Those values then leak into every other test in the session (import
happens once, at collection time, and os.environ is process-global), and
can silently override provider dispatch or even trigger genuine live
calls to the real search-provider APIs when a real key is present.

This is a generic leak vector, not one specific to these vars — any
LOCALIST_*/provider-ish flag read via os.environ.get() will leak the same
way the moment it's set in backend/.env, as confirmed 2026-07-16 when
LOCALIST_RESEARCH_LOOP_ENABLED=true (set for live testing) started
failing routing/test_planner.py::TestPriority3SemanticGating::
test_literal_keyword_still_fires_with_embed_fn. The fixture below is kept
scoped to the vars actually known to cause problems rather than
broadening it to strip all LOCALIST_* flags speculatively — add to the
tuple as each new leak is confirmed, the same way this one was.

OLLAMA_API_KEY / WEB_SEARCH_PROVIDER added 2026-07-31, proactively rather
than after a confirmed in-process leak (no test currently exercises
ollama_web_search/ollama_web_fetch through the real in-process FastMCP
session the way test_mcp_server.py does for web_search/fetch_url — see
docs/architecture/14-localist-mcp-tool-layer.md §14.16). The identical
leak *did* already happen once for OLLAMA_API_KEY, just through a
subprocess-based fixture this autouse fixture doesn't cover (see the
"does not protect subprocess-based fixtures" note below) —
tools/test_mcp_integration.py's test_web_search_missing_key_triggers_
corpus_fallback made a live, authenticated call to the real Ollama Cloud
API before that fixture was fixed by hand. Closing this gap here too
before any in-process test for either new tool gets a chance to hit it
the same way.

The fixture below strips all of them before every test runs, so each
test's starting environment is deterministic regardless of import order
and regardless of what's actually stored in backend/.env. Tests that
need a specific value set it explicitly with monkeypatch.setenv
(see tests/tools/test_mcp_server.py) — that happens after this fixture's
deletion within the same test, so explicit test-level values always win.

This does not protect subprocess-based fixtures (e.g.
tools/test_mcp_integration.py's localist_mcp_server*) — those spawn a
separate process that loads backend/.env fresh via its own
load_dotenv() call and must pin any vars they need to control explicitly
in the child's env dict.
"""

import pytest


@pytest.fixture(autouse=True)
def _clean_search_provider_env(monkeypatch):
    for var in (
        "SEARCH_PROVIDER", "BRAVE_API_KEY", "LANGSEARCH_API_KEY",
        "LOCALIST_RESEARCH_LOOP_ENABLED", "OLLAMA_API_KEY",
        "WEB_SEARCH_PROVIDER",
        # 2026-10-20: a confirmed leak — backend/.env's per-backend embedding
        # pin (written by the dev backend's one-time legacy-key migration)
        # reached test_main_embedding_model_switch's Settings. The _OMLX
        # sibling leaks the same way. LOCALIST_WIKI_DIR / LOCALIST_RAW_DIR
        # are cleared too, proactively: backend/.env now points them at the
        # packaged app's real folders, and no test should ever index those.
        "LOCALIST_EMBEDDING_MODEL_OLLAMA", "LOCALIST_EMBEDDING_MODEL_OMLX",
        "LOCALIST_WIKI_DIR", "LOCALIST_RAW_DIR",
        # 2026-11-10: a real OpenRouter key in backend/.env leaked into
        # test_main_api_keys_endpoints. Cleared so no test can see it, let
        # alone spend it — OpenRouterRuntimeClient/_make_openrouter read it
        # from os.environ.
        "OPENROUTER_API_KEY", "LOCALIST_CHAT_MODEL_OPENROUTER",
        # 2026-11-14: turning on Ollama hybrid inference in the dev backend
        # (§16.37) wrote these to backend/.env, and 11 tests then built their
        # Settings with hybrid already on.
        "LOCALIST_OLLAMA_HYBRID_ENABLED", "LOCALIST_OLLAMA_HYBRID_LOCAL_MODEL",
        "LOCALIST_OLLAMA_HYBRID_CLOUD_MODEL", "LOCALIST_OLLAMA_HYBRID_TOKEN_CAP",
        # 2026-12-09: built-in docs (builtin_docs.py) — a dev .env turning
        # them off or pointing them elsewhere would change what tests index.
        "LOCALIST_BUILTIN_DOCS_ENABLED", "LOCALIST_BUILTIN_DOCS_ROOT",
    ):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def _followups_without_the_model(monkeypatch):
    """Follow-up buttons from code only (LOCALIST_FOLLOWUPS=simple): the
    model's suggestion call (PLAN_followup_suggestions.md Phase B) would add
    one inference to every turn and change the call counts many tests check.
    Tests of that call set "smart" themselves."""
    monkeypatch.setenv("LOCALIST_FOLLOWUPS", "simple")


@pytest.fixture(autouse=True)
def _settings_ignore_dev_env_file(monkeypatch):
    """
    main.Settings reads backend/.env directly (env_file=".env", resolved
    against the working directory) on top of the environment, so deleting
    variables above doesn't stop a value saved by the dev backend from
    reaching a test's Settings. Confirmed 2026-11-14: Ollama hybrid
    settings saved through the dev backend failed 11 tests. No test should
    depend on the developer's .env, so Settings ignores it under pytest.
    """
    from localist import main
    monkeypatch.setitem(main.Settings.model_config, "env_file", None)


# ---------------------------------------------------------------------------
# Shared fixtures (helpers that are not fixtures live in tests/support.py)
# ---------------------------------------------------------------------------

class AppState:
    """
    Sets fields on ``main._state`` for one test; every field touched is put
    back when the test ends (through monkeypatch, so nothing leaks into
    other test modules even if the test fails half-way).
    """

    def __init__(self, monkeypatch):
        from localist import main
        self._mp = monkeypatch
        self._state = main._state

    def set(self, **fields):
        for name, value in fields.items():
            self._mp.setattr(self._state, name, value)

    def keep(self, *names):
        """Restore these fields after the test without changing them now
        (for fields the endpoint under test writes)."""
        for name in names:
            self._mp.setattr(self._state, name, getattr(self._state, name))


@pytest.fixture()
def app_state(monkeypatch) -> AppState:
    return AppState(monkeypatch)


@pytest.fixture()
def mm(tmp_path):
    """A MemoryManager on a fresh temp-file database (no embedding source)."""
    from localist.memory_manager import MemoryManager
    return MemoryManager(db_path=tmp_path / "shared_mm.db")
