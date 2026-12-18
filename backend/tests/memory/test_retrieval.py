"""
Keyword retrieval (BM25) and retrieval-cache invalidation.

Merged 2026-12-18 (test consolidation, Phase C) from: test_bm25.py, test_retrieval_cache_invalidation.py.

── test_bm25.py ──
Tests for bm25.py — the hand-rolled Okapi BM25 scorer that replaces Jaccard
keyword-overlap scoring as stage 1 of MemoryManager.query_corpus().

── test_retrieval_cache_invalidation.py ──
The retrieval cache must be invalidated, durably, whenever document_index
changes. remove_document() and index_document() used to run
_invalidate_cache() after their commit and then close the connection, so the
invalidation was rolled back and a cached query_corpus() result kept being
served after the index changed.
"""

from __future__ import annotations

import sqlite3

from localist import bm25
from localist.memory_manager import MemoryManager


# ===========================================================================
# From test_bm25.py
# ===========================================================================

class TestTokenize:

    def test_lowercases_and_splits_on_non_alnum(self):
        assert bm25.tokenize("Hello, World! v0.5.0") == ["hello", "world", "v0", "5", "0"]

    def test_preserves_repeats_unlike_a_set(self):
        # This is the whole reason bm25 doesn't reuse document_index.token_set
        # (a deduplicated set) — BM25 needs term *frequency*.
        tokens = bm25.tokenize("the cat sat on the mat with the hat")
        assert tokens.count("the") == 3

    def test_empty_string_returns_empty_list(self):
        assert bm25.tokenize("") == []


class TestScoreDocuments:

    def test_empty_query_scores_everything_zero(self):
        docs = [("a", "some content"), ("b", "other content")]
        scores = bm25.score_documents("", docs)
        assert scores == {"a": 0.0, "b": 0.0}

    def test_non_matching_document_scores_zero(self):
        docs = [("a", "apple pie recipe"), ("b", "completely unrelated text")]
        scores = bm25.score_documents("apple pie", docs)
        assert scores["b"] == 0.0
        assert scores["a"] > 0.0

    def test_no_documents_returns_empty_dict(self):
        assert bm25.score_documents("anything", []) == {}

    def test_every_document_scored_and_keyed_correctly(self):
        docs = [("first", "sqlite memory backend"), ("second", "oMLX runtime version")]
        scores = bm25.score_documents("sqlite backend", docs)
        assert set(scores.keys()) == {"first", "second"}

    def test_rare_term_outranks_common_term_repeated_many_times(self):
        # The actual point of the BM25 upgrade over plain Jaccard overlap:
        # a document containing a rare term (high IDF, since almost no
        # other document contains it) should outrank a document that only
        # repeats a common term (low IDF, since most documents contain it)
        # many times — raw term-frequency alone should not win.
        docs = [
            ("common_repeated", ("common " * 20).strip()),
            ("rare_once", "rare fact about localist framework"),
            ("filler1", "common stuff here"),
            ("filler2", "common stuff there"),
            ("filler3", "common stuff everywhere"),
            ("filler4", "common stuff again"),
        ]
        scores = bm25.score_documents("rare common", docs)
        assert scores["rare_once"] > scores["common_repeated"]

    def test_higher_term_frequency_scores_higher_all_else_equal(self):
        docs = [
            ("low_tf", "sqlite is used once here for storage"),
            ("high_tf", "sqlite sqlite sqlite is used for storage"),
        ]
        scores = bm25.score_documents("sqlite", docs)
        assert scores["high_tf"] > scores["low_tf"]

    def test_shorter_document_scores_higher_than_longer_for_same_term_count(self):
        # Document-length normalization (the `b` parameter): a document that
        # pads out its length with unrelated tokens should score lower for
        # the same single occurrence of the query term.
        docs = [
            ("short", "sqlite committed"),
            ("long", "sqlite committed " + ("padding word here to increase length " * 10)),
        ]
        scores = bm25.score_documents("sqlite committed", docs)
        assert scores["short"] > scores["long"]

    def test_custom_k1_b_accepted(self):
        docs = [("a", "sqlite memory backend")]
        scores = bm25.score_documents("sqlite", docs, k1=1.2, b=0.5)
        assert scores["a"] > 0.0


# ===========================================================================
# From test_retrieval_cache_invalidation.py
# ===========================================================================

def _valid_cache_entries(db_path) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute("SELECT COUNT(*) FROM retrieval_cache WHERE valid = 1").fetchone()[0]
    finally:
        conn.close()


def _mm_with_cached_query(tmp_path):
    db = tmp_path / "cache.db"
    mm = MemoryManager(db_path=db)   # no embed_fn: keyword retrieval, still cached
    page = tmp_path / "zylophone.md"
    mm.index_document(path=page, doc_type="wiki", content="Zylophone tuning guide for brass reeds.")
    assert [d.path.name for d in mm.query_corpus("zylophone tuning", max_results=3)] == ["zylophone.md"]
    assert _valid_cache_entries(db) >= 1
    return mm, db, page


class TestCacheInvalidatedOnIndexChange:
    def test_remove_document_invalidates_the_cache(self, tmp_path):
        mm, db, page = _mm_with_cached_query(tmp_path)
        mm.remove_document(page)
        assert _valid_cache_entries(db) == 0

    def test_index_document_invalidates_the_cache(self, tmp_path):
        mm, db, _page = _mm_with_cached_query(tmp_path)
        mm.index_document(path=tmp_path / "other.md", doc_type="wiki", content="Unrelated notes.")
        assert _valid_cache_entries(db) == 0

    def test_new_document_appears_in_a_previously_cached_query(self, tmp_path):
        mm, _db, _page = _mm_with_cached_query(tmp_path)
        mm.index_document(
            path=tmp_path / "zylophone-advanced.md", doc_type="wiki",
            content="Advanced zylophone tuning: zylophone tuning for concert zylophone players.",
        )
        names = {d.path.name for d in mm.query_corpus("zylophone tuning", max_results=3)}
        assert "zylophone-advanced.md" in names
