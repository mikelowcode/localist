"""
Shared setup for the MCPToolDispatcher tests (tests/tools/test_dispatch_*.py).

_call_mcp_tool is monkeypatched per-test rather than opening a real SSE
socket — the real network round-trip is covered by mcp_server's own
in-process tests (test_mcp_server.py) and by live verification.

_open_session (SSE connect + ClientSession.initialize(), the per-dispatch
session-reuse seam) is mocked at the `dispatcher` fixture level for every
test except TestSessionReuse (test_dispatch_core.py), which asserts
directly on its call count/behavior.

Each test_dispatch_*.py file imports `dispatcher` and the autouse
`_search_key_saved` from here, so the autouse fixture applies to exactly
those files and not to the rest of tests/tools/.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from localist.mcp_tool_dispatcher import MCPToolDispatcher


# Sentinel session object handed back by the mocked _open_session below.
# Never actually used to send protocol messages — _call_mcp_tool itself is
# mocked per-test, so this just needs to be a non-None value.
_FAKE_SESSION = object()


@pytest.fixture(autouse=True)
def _search_key_saved(monkeypatch):
    """§14.20: url_fetch/web_search fallbacks branch on whether the active
    SEARCH_PROVIDER has a key (_search_key_available, read from os.environ).
    Pin the "key saved" case so results don't depend on whether an earlier
    test's import loaded the real backend/.env. No-key tests delenv it."""
    monkeypatch.setenv("SEARCH_PROVIDER", "brave")
    monkeypatch.setenv("BRAVE_API_KEY", "test-placeholder")


@pytest.fixture()
def dispatcher(tmp_path) -> MCPToolDispatcher:
    rt = MagicMock(spec=["infer"])
    rt.infer.return_value = "• Fallback result."
    d = MCPToolDispatcher(runtime=rt, project_root=tmp_path)
    with patch.object(MCPToolDispatcher, "_open_session", return_value=_FAKE_SESSION):
        yield d


def _fetch_url_ok(url: str, cleaned_text: str = "Full article body text.") -> tuple[str, bool]:
    return json.dumps({
        "url": url, "title": "T", "author": "", "date_published": "",
        "cleaned_text": cleaned_text, "word_count": len(cleaned_text.split()),
        "fetch_duration_ms": 1.0,
    }), False
