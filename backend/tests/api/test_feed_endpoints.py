"""
Feed endpoints: news, Hacker News and GitHub watch.

Merged 2026-12-18 (test consolidation, Phase C) from: test_main_news_endpoints.py, test_main_hacker_news_endpoints.py, test_main_github_watch_endpoints.py.

── test_main_news_endpoints.py ──
Tests for the Daily News Brief endpoints in main.py
(docs/daily-news-brief-plan.md §5/§6):

  GET  /news/preferences
  PUT  /news/preferences
  GET  /news/brief/preview
  POST /news/brief/open

Follows the same TestClient + real-temp-file-MemoryManager pattern as
test_main_memory_reembed.py. news_brief.build_brief() is mocked
(AsyncMock) at every call site that would otherwise reach real NewsAPI —
this is a pure wiring/persistence test, not a NewsAPI integration test
(that's news_brief.py's own test_news_brief.py, plus live verification).

── test_main_hacker_news_endpoints.py ──
Tests for the Hacker News Live Feed endpoints in main.py:

  GET  /hacker-news/top/preview
  POST /hacker-news/top/refresh

Follows the same TestClient + real-temp-file-MemoryManager pattern as
test_main_github_watch_endpoints.py. hacker_news.build_top_stories() is
mocked (AsyncMock) at every call site that would otherwise reach real
Hacker News — this is a pure wiring/persistence test, not a Hacker News
integration test (that's hacker_news.py's own test_hacker_news.py, plus
live verification).

── test_main_github_watch_endpoints.py ──
Tests for the GitHub Watch Feed endpoints in main.py:

  GET  /github/watch/preview
  POST /github/watch/refresh
  GET  /github/watch/pinned-repos
  PUT  /github/watch/pinned-repos

Follows the same TestClient + real-temp-file-MemoryManager pattern as
test_main_news_endpoints.py. github_watch.build_watch_feed() is mocked
(AsyncMock) at every call site that would otherwise reach real GitHub —
this is a pure wiring/persistence test, not a GitHub integration test
(that's github_watch.py's own test_github_watch.py, plus live verification).
"""

from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from localist import main
from localist.memory_manager import MemoryManager


# ===========================================================================
# From test_main_news_endpoints.py
# ===========================================================================

_FAKE_SECTIONS = [
    {
        "key": "top_stories", "label": "Top Stories", "error": None,
        "articles": [{
            "title": "Big Story", "description": "desc", "source": "Reuters",
            "published_at": "2026-07-22T00:00:00Z", "url": "https://example.com/a",
        }],
    },
    {"key": "local", "label": "Local", "error": None, "articles": []},
]


@pytest.fixture()
def client(mm, app_state):
    app_state.set(memory_manager=mm)
    return TestClient(main.app), mm


class TestGetPreferences:
    def test_returns_defaults_when_unset(self, client):
        test_client, _ = client
        resp = test_client.get("/news/preferences")

        assert resp.status_code == 200
        body = resp.json()
        assert body["home_country"] == "us"
        assert body["local_query"] is None
        assert body["topics"] == []
        assert "finance" in body["topic_pool"]
        assert "California" in body["us_states"]

    def test_returns_stored_preferences(self, client):
        test_client, mm = client
        mm.set_news_preferences("gb", "London", ["finance", "technology", "sports"])

        resp = test_client.get("/news/preferences")

        body = resp.json()
        assert body["home_country"] == "gb"
        assert body["local_query"] == "London"
        assert body["topics"] == ["finance", "technology", "sports"]


class TestPutPreferences:
    def test_valid_request_roundtrips(self, client):
        test_client, _ = client
        resp = test_client.put("/news/preferences", json={
            "home_country": "us", "local_query": "Seattle",
            "topics": ["finance", "technology", "sports"],
        })

        assert resp.status_code == 200
        body = resp.json()
        assert body["home_country"] == "us"
        assert body["local_query"] == "Seattle"
        assert body["topics"] == ["finance", "technology", "sports"]

    def test_wrong_topic_count_rejected(self, client):
        test_client, _ = client
        resp = test_client.put("/news/preferences", json={
            "home_country": "us", "local_query": None,
            "topics": ["finance", "technology"],
        })
        assert resp.status_code == 422

    def test_unknown_topic_key_rejected(self, client):
        test_client, _ = client
        resp = test_client.put("/news/preferences", json={
            "home_country": "us", "local_query": None,
            "topics": ["finance", "technology", "not-a-real-topic"],
        })
        assert resp.status_code == 422

    def test_home_country_lowercased(self, client):
        test_client, _ = client
        resp = test_client.put("/news/preferences", json={
            "home_country": "US", "local_query": None,
            "topics": ["finance", "technology", "sports"],
        })
        assert resp.json()["home_country"] == "us"


class TestBriefPreview:
    def test_unavailable_when_no_cache(self, client):
        test_client, _ = client
        with patch.object(main.news_brief, "build_brief", new=AsyncMock()) as mock_build:
            resp = test_client.get("/news/brief/preview")

        assert resp.status_code == 200
        assert resp.json()["available"] is False
        mock_build.assert_not_called()

    def test_unavailable_when_cache_is_from_a_previous_day(self, client):
        test_client, mm = client
        mm.set_news_brief_cache("2000-01-01", _FAKE_SECTIONS, "conv-old")

        with patch.object(main.news_brief, "build_brief", new=AsyncMock()) as mock_build:
            resp = test_client.get("/news/brief/preview")

        assert resp.json()["available"] is False
        mock_build.assert_not_called()

    def test_available_when_cache_matches_today(self, client):
        test_client, mm = client
        today = main._today_str()
        mm.set_news_brief_cache(today, _FAKE_SECTIONS, "conv-today")

        with patch.object(main.news_brief, "build_brief", new=AsyncMock()) as mock_build:
            resp = test_client.get("/news/brief/preview")

        body = resp.json()
        assert body["available"] is True
        assert body["brief_date"] == today
        assert body["sections"][0]["key"] == "top_stories"
        mock_build.assert_not_called()


class TestBriefOpen:
    """
    POST /news/brief/open only refreshes news_brief_cache for the Live Feed
    panel. It used to also open a synthetic chat_turns conversation and
    seed conversation_log with the full brief markdown — removed
    2026-07-24 once the per-article "Ask about this" button made dumping
    the whole, unscoped brief into a chat turn on every refresh redundant
    noise. These tests are the regression guard: a refresh must leave both
    chat_turns and conversation_log untouched.
    """

    def test_generates_and_caches_without_touching_chat(self, client):
        test_client, mm = client
        mm.set_news_preferences("us", None, ["finance", "technology", "sports"])

        with patch.object(
            main.news_brief, "build_brief", new=AsyncMock(return_value=_FAKE_SECTIONS)
        ) as mock_build:
            resp = test_client.post("/news/brief/open")

        assert resp.status_code == 200
        assert resp.json() == {"success": True}
        mock_build.assert_awaited_once_with("us", None, ["finance", "technology", "sports"])

        cache = mm.get_news_brief_cache()
        assert cache["brief_date"] == main._today_str()
        assert cache["content"] == _FAKE_SECTIONS

        _, total = mm.get_chat_turns(limit=10)
        assert total == 0

    def test_repeat_call_same_day_always_regenerates(self, client):
        """
        A previous revision reopened a same-day cached conversation instead
        of regenerating. That meant pressing a link literally labeled
        "Daily News Brief Refresh" could silently show stale articles
        instead of doing what the label says — confirmed live, 2026-07-22.
        Every call must still hit NewsAPI again.
        """
        test_client, mm = client
        mm.set_news_preferences("us", None, ["finance", "technology", "sports"])

        with patch.object(
            main.news_brief, "build_brief", new=AsyncMock(return_value=_FAKE_SECTIONS)
        ):
            test_client.post("/news/brief/open")

        with patch.object(
            main.news_brief, "build_brief", new=AsyncMock(return_value=_FAKE_SECTIONS)
        ) as mock_build:
            test_client.post("/news/brief/open")

        mock_build.assert_awaited_once()

    def test_stale_cache_also_regenerates(self, client):
        test_client, mm = client
        mm.set_news_brief_cache("2000-01-01", _FAKE_SECTIONS, None)

        with patch.object(
            main.news_brief, "build_brief", new=AsyncMock(return_value=_FAKE_SECTIONS)
        ) as mock_build:
            resp = test_client.post("/news/brief/open")

        assert resp.status_code == 200
        mock_build.assert_awaited_once()
        assert mm.get_news_brief_cache()["brief_date"] == main._today_str()

    def test_does_not_seed_conversation_log(self, client):
        test_client, mm = client
        mm.set_news_preferences("us", None, ["finance", "technology", "sports"])

        with patch.object(
            main.news_brief, "build_brief", new=AsyncMock(return_value=_FAKE_SECTIONS)
        ):
            test_client.post("/news/brief/open")

        assert mm.get_context_window(task_id="global") == []


# ===========================================================================
# From test_main_hacker_news_endpoints.py
# ===========================================================================

_FAKE_STORIES = [
    {
        "key": "111", "title": "Some story",
        "url": "https://example.com/a", "hn_url": "https://news.ycombinator.com/item?id=111",
        "score": 42, "by": "alice", "error": None,
    },
]


class TestTopPreview:
    def test_unavailable_when_no_cache(self, client):
        test_client, _ = client
        with patch.object(main.hacker_news, "build_top_stories", new=AsyncMock()) as mock_build:
            resp = test_client.get("/hacker-news/top/preview")

        assert resp.status_code == 200
        assert resp.json()["available"] is False
        mock_build.assert_not_called()

    def test_available_when_cache_present(self, client):
        test_client, mm = client
        mm.set_hacker_news_cache(_FAKE_STORIES)

        with patch.object(main.hacker_news, "build_top_stories", new=AsyncMock()) as mock_build:
            resp = test_client.get("/hacker-news/top/preview")

        body = resp.json()
        assert body["available"] is True
        assert body["stories"][0]["key"] == "111"
        assert body["generated_at"] > 0
        mock_build.assert_not_called()


class TestTopRefresh:
    def test_generates_and_caches(self, client):
        test_client, mm = client

        with patch.object(
            main.hacker_news, "build_top_stories", new=AsyncMock(return_value=_FAKE_STORIES)
        ) as mock_build:
            resp = test_client.post("/hacker-news/top/refresh")

        assert resp.status_code == 200
        assert resp.json() == {"success": True}
        mock_build.assert_awaited_once()

        cache = mm.get_hacker_news_cache()
        assert cache["content"] == _FAKE_STORIES

    def test_repeat_call_always_regenerates(self, client):
        test_client, mm = client

        with patch.object(
            main.hacker_news, "build_top_stories", new=AsyncMock(return_value=_FAKE_STORIES)
        ):
            test_client.post("/hacker-news/top/refresh")

        with patch.object(
            main.hacker_news, "build_top_stories", new=AsyncMock(return_value=_FAKE_STORIES)
        ) as mock_build:
            test_client.post("/hacker-news/top/refresh")

        mock_build.assert_awaited_once()


# ===========================================================================
# From test_main_github_watch_endpoints.py
# ===========================================================================

_FAKE_REPOS = [
    {
        "key": "anthropics/claude-code", "label": "anthropics/claude-code",
        "repo_url": "https://github.com/anthropics/claude-code",
        "latest_release": {"tag_name": "v1.0.0"}, "error": None,
    },
]


class TestWatchPreview:
    def test_unavailable_when_no_cache(self, client):
        test_client, _ = client
        with patch.object(main.github_watch, "build_watch_feed", new=AsyncMock()) as mock_build:
            resp = test_client.get("/github/watch/preview")

        assert resp.status_code == 200
        assert resp.json()["available"] is False
        mock_build.assert_not_called()

    def test_available_when_cache_present(self, client):
        test_client, mm = client
        mm.set_github_watch_cache(_FAKE_REPOS)

        with patch.object(main.github_watch, "build_watch_feed", new=AsyncMock()) as mock_build:
            resp = test_client.get("/github/watch/preview")

        body = resp.json()
        assert body["available"] is True
        assert body["repos"][0]["key"] == "anthropics/claude-code"
        assert body["generated_at"] > 0
        mock_build.assert_not_called()


class TestWatchRefresh:
    def test_generates_and_caches(self, client):
        test_client, mm = client

        with patch.object(
            main.github_watch, "build_watch_feed", new=AsyncMock(return_value=_FAKE_REPOS)
        ) as mock_build:
            resp = test_client.post("/github/watch/refresh")

        assert resp.status_code == 200
        assert resp.json() == {"success": True}
        mock_build.assert_awaited_once()

        cache = mm.get_github_watch_cache()
        assert cache["content"] == _FAKE_REPOS

    def test_repeat_call_always_regenerates(self, client):
        test_client, mm = client

        with patch.object(
            main.github_watch, "build_watch_feed", new=AsyncMock(return_value=_FAKE_REPOS)
        ):
            test_client.post("/github/watch/refresh")

        with patch.object(
            main.github_watch, "build_watch_feed", new=AsyncMock(return_value=_FAKE_REPOS)
        ) as mock_build:
            test_client.post("/github/watch/refresh")

        mock_build.assert_awaited_once()

    def test_passes_stored_pinned_repos_to_build_watch_feed(self, client):
        test_client, mm = client
        mm.set_pinned_github_repos(["ollama/ollama", "ml-explore/mlx"])

        with patch.object(
            main.github_watch, "build_watch_feed", new=AsyncMock(return_value=_FAKE_REPOS)
        ) as mock_build:
            test_client.post("/github/watch/refresh")

        mock_build.assert_awaited_once_with(
            pinned_full_names=["ollama/ollama", "ml-explore/mlx"]
        )


class TestPinnedRepos:
    def test_get_returns_empty_list_by_default(self, client):
        test_client, _ = client
        resp = test_client.get("/github/watch/pinned-repos")

        assert resp.status_code == 200
        assert resp.json() == {"repos": []}

    def test_put_happy_path_persists_and_echoes(self, client):
        test_client, mm = client
        resp = test_client.put(
            "/github/watch/pinned-repos",
            json={"repos": ["ollama/ollama", "ml-explore/mlx"]},
        )

        assert resp.status_code == 200
        assert resp.json() == {"repos": ["ollama/ollama", "ml-explore/mlx"]}
        assert mm.get_pinned_github_repos() == ["ollama/ollama", "ml-explore/mlx"]

    def test_get_reflects_previously_put_list(self, client):
        test_client, _ = client
        test_client.put("/github/watch/pinned-repos", json={"repos": ["ollama/ollama"]})

        resp = test_client.get("/github/watch/pinned-repos")
        assert resp.json() == {"repos": ["ollama/ollama"]}

    def test_put_rejects_malformed_slug(self, client):
        test_client, _ = client
        resp = test_client.put(
            "/github/watch/pinned-repos", json={"repos": ["not-a-slug"]}
        )
        assert resp.status_code == 422

    def test_put_rejects_slug_with_extra_slash(self, client):
        test_client, _ = client
        resp = test_client.put(
            "/github/watch/pinned-repos", json={"repos": ["o/r/extra"]}
        )
        assert resp.status_code == 422

    def test_put_rejects_over_max_count(self, client):
        test_client, _ = client
        too_many = [f"owner/repo{i}" for i in range(21)]
        resp = test_client.put("/github/watch/pinned-repos", json={"repos": too_many})
        assert resp.status_code == 422

    def test_put_rejects_case_insensitive_duplicates(self, client):
        test_client, _ = client
        resp = test_client.put(
            "/github/watch/pinned-repos",
            json={"repos": ["Ollama/Ollama", "ollama/ollama"]},
        )
        assert resp.status_code == 422

    def test_put_does_not_trigger_a_refresh(self, client):
        test_client, _ = client
        with patch.object(
            main.github_watch, "build_watch_feed", new=AsyncMock()
        ) as mock_build:
            test_client.put("/github/watch/pinned-repos", json={"repos": ["ollama/ollama"]})

        mock_build.assert_not_called()
