"""
MemoryManager tables behind the feeds: GitHub watch, Hacker News, news brief and pinned GitHub repos.

Merged 2026-12-18 (test consolidation, Phase C) from: test_memory_manager_github_watch.py, test_memory_manager_hacker_news.py, test_memory_manager_news_brief.py, test_memory_manager_pinned_github_repos.py.

── test_memory_manager_github_watch.py ──
Tests for MemoryManager's GitHub Watch Feed methods (memory_manager.py) —
github_watch_cache, schema v11.

Follows the existing news_brief_cache test convention
(test_memory_manager_news_brief.py): a real MemoryManager against a
tmp_path SQLite file, no mocking of the DB layer itself.

── test_memory_manager_hacker_news.py ──
Tests for MemoryManager's Hacker News Live Feed methods (memory_manager.py) —
hacker_news_cache, schema v12.

Follows the existing github_watch_cache test convention
(test_memory_manager_github_watch.py): a real MemoryManager against a
tmp_path SQLite file, no mocking of the DB layer itself.

── test_memory_manager_news_brief.py ──
Tests for MemoryManager's Daily News Brief methods (memory_manager.py,
docs/daily-news-brief-plan.md §4) — news_preferences and news_brief_cache,
schema v10.

Follows the existing chat_history_settings test convention: a real
MemoryManager against a tmp_path SQLite file, no mocking of the DB layer
itself.

── test_memory_manager_pinned_github_repos.py ──
Tests for MemoryManager's pinned GitHub repos methods (memory_manager.py) —
pinned_github_repos, schema v15.

Follows the existing github_watch_cache test convention
(test_memory_manager_github_watch.py): a real MemoryManager against a
tmp_path SQLite file, no mocking of the DB layer itself.
"""

import sqlite3

import pytest

from localist.memory_manager import MemoryManager
from localist.memory_manager import MemoryManager, _SCHEMA_VERSION


# ===========================================================================
# From test_memory_manager_github_watch.py
# ===========================================================================

class TestGithubWatchCache:
    def test_get_returns_none_when_unset(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "gh.db")
        assert mm.get_github_watch_cache() is None

    def test_set_then_get_roundtrips(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "gh.db")
        content = [{
            "key": "anthropics/claude-code", "label": "anthropics/claude-code",
            "repo_url": "https://github.com/anthropics/claude-code",
            "latest_release": {"tag_name": "v1.0.0"}, "error": None,
        }]
        mm.set_github_watch_cache(content)

        cache = mm.get_github_watch_cache()
        assert cache["content"] == content
        assert cache["generated_at"] > 0

    def test_set_overwrites_previous_cache(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "gh.db")
        mm.set_github_watch_cache([{"key": "o/old"}])
        mm.set_github_watch_cache([{"key": "o/new"}])

        cache = mm.get_github_watch_cache()
        assert cache["content"] == [{"key": "o/new"}]


class TestGithubWatchSchemaMigration:
    def test_v10_database_migrates_and_creates_table(self, tmp_path):
        path = tmp_path / "test.db"
        conn = sqlite3.connect(str(path))
        conn.executescript("""
            CREATE TABLE schema_version (version INTEGER NOT NULL);
            INSERT INTO schema_version (version) VALUES (10);
            -- Minimal chat_turns stub (with its v9 'embedding' column already
            -- present) so _init_db's unconditional self-heal check finds
            -- the table it expects on any real v10 database.
            CREATE TABLE chat_turns (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id   TEXT NOT NULL,
                role      TEXT NOT NULL,
                content   TEXT NOT NULL,
                embedding BLOB
            );
        """)
        conn.commit()
        conn.close()

        # Open with MemoryManager -> triggers _migrate(from_version=10) -> v11.
        MemoryManager(db_path=path)

        conn = sqlite3.connect(str(path))
        version = conn.execute("SELECT version FROM schema_version").fetchone()[0]
        tables  = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
        conn.close()

        assert version == _SCHEMA_VERSION
        assert "github_watch_cache" in tables

    def test_fresh_db_has_github_watch_cache_table(self, tmp_path):
        path = tmp_path / "test.db"
        MemoryManager(db_path=path)

        conn = sqlite3.connect(str(path))
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
        conn.close()

        assert "github_watch_cache" in tables


# ===========================================================================
# From test_memory_manager_hacker_news.py
# ===========================================================================

class TestHackerNewsCache:
    def test_get_returns_none_when_unset(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "hn.db")
        assert mm.get_hacker_news_cache() is None

    def test_set_then_get_roundtrips(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "hn.db")
        content = [{
            "key": "111", "title": "Some story",
            "url": "https://example.com/a", "hn_url": "https://news.ycombinator.com/item?id=111",
            "score": 42, "by": "alice", "error": None,
        }]
        mm.set_hacker_news_cache(content)

        cache = mm.get_hacker_news_cache()
        assert cache["content"] == content
        assert cache["generated_at"] > 0

    def test_set_overwrites_previous_cache(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "hn.db")
        mm.set_hacker_news_cache([{"key": "1"}])
        mm.set_hacker_news_cache([{"key": "2"}])

        cache = mm.get_hacker_news_cache()
        assert cache["content"] == [{"key": "2"}]


class TestHackerNewsSchemaMigration:
    def test_v11_database_migrates_and_creates_table(self, tmp_path):
        path = tmp_path / "test.db"
        conn = sqlite3.connect(str(path))
        conn.executescript("""
            CREATE TABLE schema_version (version INTEGER NOT NULL);
            INSERT INTO schema_version (version) VALUES (11);
            -- Minimal chat_turns stub (with its v9 'embedding' column already
            -- present) so _init_db's unconditional self-heal check finds
            -- the table it expects on any real v11 database.
            CREATE TABLE chat_turns (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id   TEXT NOT NULL,
                role      TEXT NOT NULL,
                content   TEXT NOT NULL,
                embedding BLOB
            );
        """)
        conn.commit()
        conn.close()

        # Open with MemoryManager -> triggers _migrate(from_version=11) -> v12.
        MemoryManager(db_path=path)

        conn = sqlite3.connect(str(path))
        version = conn.execute("SELECT version FROM schema_version").fetchone()[0]
        tables  = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
        conn.close()

        assert version == _SCHEMA_VERSION
        assert "hacker_news_cache" in tables

    def test_fresh_db_has_hacker_news_cache_table(self, tmp_path):
        path = tmp_path / "test.db"
        MemoryManager(db_path=path)

        conn = sqlite3.connect(str(path))
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
        conn.close()

        assert "hacker_news_cache" in tables


# ===========================================================================
# From test_memory_manager_news_brief.py
# ===========================================================================

class TestNewsPreferences:
    def test_get_returns_none_when_unset(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "news.db")
        assert mm.get_news_preferences() is None

    def test_set_then_get_roundtrips(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "news.db")
        mm.set_news_preferences("us", "Seattle", ["finance", "technology", "sports"])

        prefs = mm.get_news_preferences()
        assert prefs == {
            "home_country": "us",
            "local_query":  "Seattle",
            "topics":       ["finance", "technology", "sports"],
        }

    def test_set_upserts_not_duplicates(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "news.db")
        mm.set_news_preferences("us", "Seattle", ["finance", "technology", "sports"])
        mm.set_news_preferences("gb", None, ["science", "health", "crypto"])

        prefs = mm.get_news_preferences()
        assert prefs["home_country"] == "gb"
        assert prefs["local_query"] is None
        assert prefs["topics"] == ["science", "health", "crypto"]

    def test_set_rejects_wrong_topic_count(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "news.db")
        try:
            mm.set_news_preferences("us", None, ["finance", "technology"])
            assert False, "expected ValueError"
        except ValueError as exc:
            assert "exactly 3" in str(exc)

    def test_set_rejects_too_many_topics(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "news.db")
        try:
            mm.set_news_preferences("us", None, ["a", "b", "c", "d"])
            assert False, "expected ValueError"
        except ValueError as exc:
            assert "exactly 3" in str(exc)


class TestNewsBriefCache:
    def test_get_returns_none_when_unset(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "news.db")
        assert mm.get_news_brief_cache() is None

    def test_set_then_get_roundtrips(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "news.db")
        content = [{"key": "world", "label": "World", "articles": [], "error": None}]
        mm.set_news_brief_cache("2026-07-22", content, "conv-123")

        cache = mm.get_news_brief_cache()
        assert cache["brief_date"] == "2026-07-22"
        assert cache["content"] == content
        assert cache["conversation_id"] == "conv-123"
        assert cache["generated_at"] > 0

    def test_set_overwrites_previous_cache(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "news.db")
        mm.set_news_brief_cache("2026-07-21", [{"key": "world"}], "conv-old")
        mm.set_news_brief_cache("2026-07-22", [{"key": "national"}], "conv-new")

        cache = mm.get_news_brief_cache()
        assert cache["brief_date"] == "2026-07-22"
        assert cache["conversation_id"] == "conv-new"
        assert cache["content"] == [{"key": "national"}]


# ===========================================================================
# From test_memory_manager_pinned_github_repos.py
# ===========================================================================

class TestPinnedGithubRepos:
    def test_get_returns_empty_list_when_unset(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "gh.db")
        assert mm.get_pinned_github_repos() == []

    def test_set_then_get_roundtrips(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "gh.db")
        mm.set_pinned_github_repos(["ollama/ollama", "ml-explore/mlx"])

        assert mm.get_pinned_github_repos() == ["ollama/ollama", "ml-explore/mlx"]

    def test_set_overwrites_not_appends(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "gh.db")
        mm.set_pinned_github_repos(["ollama/ollama"])
        mm.set_pinned_github_repos(["ml-explore/mlx"])

        assert mm.get_pinned_github_repos() == ["ml-explore/mlx"]

    def test_set_raises_over_max_count(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "gh.db")
        too_many = [f"owner/repo{i}" for i in range(21)]

        with pytest.raises(ValueError):
            mm.set_pinned_github_repos(too_many)


class TestPinnedGithubReposSchemaMigration:
    def test_v14_database_migrates_and_creates_table(self, tmp_path):
        path = tmp_path / "test.db"
        conn = sqlite3.connect(str(path))
        conn.executescript("""
            CREATE TABLE schema_version (version INTEGER NOT NULL);
            INSERT INTO schema_version (version) VALUES (14);
            -- Minimal chat_turns stub (with its v9 'embedding' column already
            -- present) so _init_db's unconditional self-heal check finds
            -- the table it expects on any real v14 database.
            CREATE TABLE chat_turns (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id   TEXT NOT NULL,
                role      TEXT NOT NULL,
                content   TEXT NOT NULL,
                embedding BLOB
            );
        """)
        conn.commit()
        conn.close()

        # Open with MemoryManager -> triggers _migrate(from_version=14) -> v15.
        MemoryManager(db_path=path)

        conn = sqlite3.connect(str(path))
        version = conn.execute("SELECT version FROM schema_version").fetchone()[0]
        tables  = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
        conn.close()

        assert version == _SCHEMA_VERSION
        assert "pinned_github_repos" in tables

    def test_fresh_db_has_pinned_github_repos_table(self, tmp_path):
        path = tmp_path / "test.db"
        MemoryManager(db_path=path)

        conn = sqlite3.connect(str(path))
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
        conn.close()

        assert "pinned_github_repos" in tables
