"""
Per-model threshold calibration: semantic gates, RAG floor, episodic recall floor and profile-fact threshold.

Merged 2026-12-18 (test consolidation, Phase C) from: test_threshold_calibration.py, test_rag_floor_calibration.py, test_episodic_recall_floor_calibration.py, test_profile_fact_threshold_calibration.py.

── test_threshold_calibration.py ──
Unit tests for threshold_calibration.py (PLAN_semantic_gating_calibration.md
§2) — live, in-app semantic-gating threshold calibration.

Two layers, matching the module's own structure:
  - _youden_calibrate() tested directly against hand-constructed score
    lists — no embeddings involved, so the selection math itself (Youden's
    J, the degenerate floor) is pinned down exactly.
  - calibrate_thresholds() tested end-to-end with a stub embed_fn (mirrors
    routing/test_planner.py's _unit_vector() pattern), verifying the fixture
    battery is actually wired up correctly and that embed_fn failures/
    non-unit-length vectors are handled the way the module promises.

── test_rag_floor_calibration.py ──
Per-model document RAG cutoff — hand-validated, calibrated, default
(diagnostics/reports/rag_cutoff_assessment_2026-10-20.md).

Covers resolve_rag_floor() precedence, calibrate_rag_floor() through a
temporary MemoryManager on the RAG_* battery, CalibrationResult's persisted
key, schema v21 storage and migration, the Planner's Priority 4 Path B /
Priority 3b and the controller's Slot 4 filter using the resolved cutoff, and
the calibration response. No live embedding model.

── test_episodic_recall_floor_calibration.py ──
Per-model episodic recall floor calibration — option B
(docs/architecture/16-runtime-backend-layer.md §16.28).

Covers the pure floor selection, CalibrationResult's persisted key, schema
v19 storage, the validated → calibrated → default precedence, and the
controller passing a calibrated floor. No live embedding model — the live
check (calibration reproduces the hand-validated floors) is recorded in
§16.28.

── test_profile_fact_threshold_calibration.py ──
Per-model profile-fact threshold — hand-validated, calibrated, default
(docs/architecture/03-unified-prompt-contract.md §3.6; measured in
diagnostics/reports/profile_fact_threshold_assessment_2026-10-20.md).

Covers calibrate_profile_threshold() on the PROFILE_* battery,
CalibrationResult's persisted key, schema v20 storage and migration, the
validated → calibrated → default precedence, the controller passing the
resolved threshold to _score_profile_facts() (on every route, P6 included),
and the calibration response's in-use value. No live embedding model.
"""

from __future__ import annotations

import math
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock, patch
from unittest.mock import patch

import pytest

from localist.memory_manager import MemoryManager, EpisodicMemoryReader
from localist.memory_manager import _EMBEDDING_DIM, EpisodicMemoryReader, MemoryManager
from localist.planner import Planner, RoutingPlan, resolve_rag_floor
from localist.planner import _SEARCH_INTENT_TEMPLATES, _EPISODIC_RELEVANCE_TEMPLATES, _GATE_NAMES
from localist.planner import resolve_episodic_recall_floor
from localist.planner import resolve_profile_fact_threshold
from localist.threshold_calibration import CalibrationResult, GateCalibration, _recall_floor_from_scores, calibrate_recall_floor
from localist.threshold_calibration import CalibrationResult, GateCalibration, calibrate_profile_threshold
from localist.threshold_calibration import CalibrationResult, GateCalibration, calibrate_rag_floor
from localist.threshold_calibration import calibrate_thresholds, calibrate_lexical_thresholds, _youden_calibrate, _MIN_ACCEPTABLE_J, GateCalibration, CalibrationResult
from localist.threshold_calibration_fixtures import LR_CAT_C, RI_CAT_T, EP_POSITIVES, EP_POSITIVES_LIVE
from localist.threshold_calibration_fixtures import PROFILE_LINES, PROFILE_NEGATIVES, PROFILE_POSITIVES
from localist.threshold_calibration_fixtures import RAG_DOCS, RAG_NEGATIVES, RAG_POSITIVES
from localist.threshold_calibration_fixtures import RECALL_EPISODES, RECALL_POSITIVES


# ===========================================================================
# From test_threshold_calibration.py
# ===========================================================================

def _unit_vector(dim: int = 4) -> list[float]:
    """Same helper as routing/test_planner.py's _unit_vector()."""
    v = 1.0 / math.sqrt(dim)
    return [v] * dim


def _orthogonal_vector(dim: int = 4) -> list[float]:
    """A vector orthogonal to _unit_vector(dim) — cosine similarity 0."""
    v = [0.0] * dim
    half = dim // 2
    for i in range(half):
        v[i] = 1.0 / math.sqrt(half)
    for i in range(half, dim):
        v[i] = -1.0 / math.sqrt(dim - half)
    return v


class TestYoudenCalibrate:
    """Direct tests of the selection math — no embeddings involved."""

    def test_clean_separation_picks_a_threshold_between_the_pools(self):
        positives = [0.90, 0.85, 0.80]
        negatives = [0.30, 0.20, 0.10]
        grid = [x / 100 for x in range(10, 96, 5)]

        gate = _youden_calibrate(positives, negatives, grid)

        assert gate.degenerate is False
        assert gate.threshold is not None
        assert 0.30 < gate.threshold <= 0.80
        assert gate.tpr_at_threshold == 1.0
        assert gate.fpr_at_threshold == 0.0
        assert gate.min_positive_score == 0.80
        assert gate.max_negative_score == 0.30
        assert gate.positive_count == 3
        assert gate.negative_count == 3

    def test_picks_the_exact_expected_threshold_on_a_known_distribution(self):
        # Constructed so exactly one grid point maximizes TPR-FPR: at 0.55,
        # TPR=1.0 (both positives >= 0.55) and FPR=0.0 (both negatives <
        # 0.55) -- J=1.0, strictly better than every other grid point.
        positives = [0.60, 0.55]
        negatives = [0.50, 0.40]
        grid = [0.40, 0.45, 0.50, 0.55, 0.60]

        gate = _youden_calibrate(positives, negatives, grid)

        assert gate.threshold == 0.55
        assert gate.degenerate is False

    def test_fully_overlapping_pools_are_degenerate(self):
        positives = [0.5, 0.5, 0.5]
        negatives = [0.5, 0.5, 0.5]
        grid = [0.3, 0.4, 0.5, 0.6, 0.7]

        gate = _youden_calibrate(positives, negatives, grid)

        assert gate.degenerate is True
        assert gate.threshold is None
        assert gate.reason is not None
        assert "below floor" in gate.reason

    def test_degenerate_floor_is_the_documented_constant(self):
        # J just under the floor -> degenerate; just at/over -> not.
        # 3 positives, 10 negatives: threshold that keeps all 3 positives
        # (TPR=1.0) and lets through enough negatives to land J below/above
        # _MIN_ACCEPTABLE_J (0.5).
        positives = [0.9, 0.9, 0.9]
        # 6/10 negatives clear 0.5 -> FPR=0.6 -> J = 1.0 - 0.6 = 0.4 < 0.5
        negatives_below = [0.9] * 6 + [0.1] * 4
        gate_below = _youden_calibrate(positives, negatives_below, [0.5])
        assert gate_below.degenerate is True

        # 4/10 negatives clear 0.5 -> FPR=0.4 -> J = 1.0 - 0.4 = 0.6 >= 0.5
        negatives_above = [0.9] * 4 + [0.1] * 6
        gate_above = _youden_calibrate(positives, negatives_above, [0.5])
        assert gate_above.degenerate is False
        assert gate_above.tpr_at_threshold - gate_above.fpr_at_threshold >= _MIN_ACCEPTABLE_J

    def test_empty_positive_pool_is_degenerate_with_explanatory_reason(self):
        gate = _youden_calibrate([], [0.5, 0.6], [0.5])
        assert gate.degenerate is True
        assert gate.threshold is None
        assert "empty positive or negative pool" in gate.reason
        assert gate.min_positive_score is None
        assert gate.max_negative_score == 0.6

    def test_empty_negative_pool_is_degenerate_with_explanatory_reason(self):
        gate = _youden_calibrate([0.5, 0.6], [], [0.5])
        assert gate.degenerate is True
        assert gate.threshold is None
        assert gate.max_negative_score is None


class TestCalibrateThresholdsIntegration:
    """
    End-to-end tests of calibrate_thresholds() against the real fixture
    battery (threshold_calibration_fixtures.py) and the real
    _SEARCH_INTENT_TEMPLATES / _EPISODIC_RELEVANCE_TEMPLATES from planner.py
    — only embed_fn itself is a stub.
    """

    def test_identical_vector_everywhere_is_fully_degenerate(self):
        # A stub with zero discriminative power (every phrase embeds
        # identically) must never produce a threshold anybody could act on.
        fixed_vec = _unit_vector(8)
        result = calibrate_thresholds(lambda text: fixed_vec)

        # The search gates are keyword-scored for every model (2026-10-20),
        # so calibration measures only these two.
        assert set(result.gates.keys()) == {"research_intent", "episodic_relevance"}
        assert result.all_degenerate is True
        assert result.thresholds == {}

    def test_all_gates_calibrate_cleanly_with_a_membership_oracle_stub(self):
        # A stub that can't rely on keyword heuristics (the battery's
        # adversarial negatives are deliberately keyword-colliding with
        # their positives -- see planner.py's D-verb-swap/D-modal-swap
        # comments) but instead "knows" which exact utterances are the
        # battery's real positives, and embeds every template phrase
        # identically to them -- everything else gets an orthogonal
        # vector. This isn't asserting semantic correctness; it's asserting
        # the plumbing (fixtures -> scores -> per-gate Youden's J) actually
        # wires all four gates together end to end when real signal exists.
        positive_phrases = (
            {utt for _cat, utt in LR_CAT_C}
            | set(RI_CAT_T)
            | set(EP_POSITIVES) | set(EP_POSITIVES_LIVE)
        )
        template_phrases = {p for phrases in _SEARCH_INTENT_TEMPLATES.values() for p in phrases}
        template_phrases |= set(_EPISODIC_RELEVANCE_TEMPLATES)
        near_set = positive_phrases | template_phrases

        near_vec = _unit_vector(8)
        far_vec = _orthogonal_vector(8)

        # Calibration lowercases battery phrases before embedding (as
        # production lowercases the request); templates are embedded as written.
        near_lower = {p.lower() for p in near_set}

        def embed_fn(text: str) -> list[float]:
            return near_vec if text in near_set or text in near_lower else far_vec

        result = calibrate_thresholds(embed_fn)

        assert result.all_degenerate is False
        for name in ("research_intent", "episodic_relevance"):
            assert result.gates[name].degenerate is False, result.gates[name]
        assert {"research_intent", "episodic_relevance"} <= set(result.thresholds)

    def test_embed_fn_failure_is_skipped_not_raised(self):
        calls = {"count": 0}

        def flaky_embed(text: str) -> list[float]:
            calls["count"] += 1
            if "Xbox" in text:
                raise TimeoutError("simulated backend timeout")
            return _unit_vector(8)

        # Must not raise -- a wider range of user-picked models means more
        # chances of a mid-battery failure, and the whole point of the
        # per-gate degenerate fallback is that this never crashes the
        # caller (auto-calibration on model switch, or /memory/reembed).
        result = calibrate_thresholds(flaky_embed)

        assert calls["count"] > 0
        assert isinstance(result, CalibrationResult)
        # Every gate degenerate here too (uniform vector -> zero signal),
        # but the point is it returned at all instead of propagating the
        # TimeoutError.
        assert result.all_degenerate is True

    def test_embed_fn_returning_empty_vector_is_skipped(self):
        def embed_fn(text: str) -> list[float]:
            return [] if "Xbox" in text else _unit_vector(8)

        result = calibrate_thresholds(embed_fn)
        assert isinstance(result, CalibrationResult)
        # No crash; the empty-vector phrase is just excluded from scoring.

    def test_non_unit_length_vectors_score_identically_to_unit_vectors(self):
        # calibrate_thresholds() reuses planner._cosine_similarity, which
        # normalizes internally -- a scaled (non-unit-length) embed_fn
        # output must produce the same scores/verdicts as its unit-length
        # equivalent. This is the "don't assume unit-normalized embeddings"
        # guarantee from PLAN_semantic_gating_calibration.md §2.
        near_vec = _unit_vector(8)
        far_vec = _orthogonal_vector(8)
        scaled_near = [x * 37.0 for x in near_vec]     # arbitrary non-unit scale
        scaled_far  = [x * 0.02 for x in far_vec]       # a different arbitrary scale
        lookup_signal_words = ("look up", "find", "search", "track down", "check")

        def unit_embed(text: str) -> list[float]:
            return near_vec if any(w in text.lower() for w in lookup_signal_words) else far_vec

        def scaled_embed(text: str) -> list[float]:
            return scaled_near if any(w in text.lower() for w in lookup_signal_words) else scaled_far

        result_unit = calibrate_thresholds(unit_embed)
        result_scaled = calibrate_thresholds(scaled_embed)

        for name in ("research_intent", "episodic_relevance"):
            assert result_unit.gates[name].degenerate == result_scaled.gates[name].degenerate
            assert result_unit.gates[name].threshold == result_scaled.gates[name].threshold

    def test_thresholds_property_excludes_degenerate_gates(self):
        fixed_vec = _unit_vector(8)
        result = calibrate_thresholds(lambda text: fixed_vec)
        assert all(name not in result.thresholds for name in result.gates)


class TestCalibrateLexicalThresholds:
    """
    calibrate_lexical_thresholds() (PLAN_semantic_gating_calibration.md
    §9) — the one-time, offline BM25 calibration backing planner.py's
    _LEXICAL_FALLBACK_THRESHOLDS constant. No embed_fn involved at all;
    scores the real fixture battery against each gate's own trigger-phrase
    templates via bm25.score_documents().
    """

    def test_all_four_gates_calibrate_cleanly_against_the_real_battery(self):
        # This is the actual, real (non-stubbed) calibration run whose
        # output was hand-transcribed into planner.py's
        # _LEXICAL_FALLBACK_THRESHOLDS — a regression guard: if the fixture
        # battery or bm25.py's scoring ever changes such that one of these
        # four gates stops calibrating cleanly, that constant is silently
        # stale and needs re-deriving via
        # diagnostics/calibrate_lexical_fallback_thresholds.py.
        result = calibrate_lexical_thresholds()

        assert set(result.gates) == set(_GATE_NAMES)
        assert result.all_degenerate is False
        for name in _GATE_NAMES:
            assert result.gates[name].degenerate is False, result.gates[name]
            assert result.gates[name].threshold is not None
        assert set(result.thresholds) == set(_GATE_NAMES)

    def test_matches_planners_checked_in_constant(self):
        # planner._LEXICAL_FALLBACK_THRESHOLDS was hand-transcribed from
        # this exact function's output (diagnostics/calibrate_lexical_
        # fallback_thresholds.py) — this is the tripwire that catches drift
        # if the fixtures/scoring change but the constant isn't re-derived.
        from localist.planner import _KEYWORD_COVERAGE_THRESHOLDS, _LEXICAL_FALLBACK_THRESHOLDS

        result = calibrate_lexical_thresholds()
        assert result.thresholds == {**_LEXICAL_FALLBACK_THRESHOLDS, **_KEYWORD_COVERAGE_THRESHOLDS}

    def test_scores_are_bm25_scale_not_cosine_scale(self):
        # A sanity guard against ever accidentally wiring cosine-scale
        # grids/assumptions into this path -- BM25 scores are unbounded,
        # so real thresholds here should NOT sit in the [0, 1] cosine
        # range (see bm25.py's module docstring).
        # BM25 gates are unbounded; the keyword-coverage search gates are 0-1
        # by construction (planner._keyword_coverage()).
        from localist.planner import _KEYWORD_SCORED_GATES

        result = calibrate_lexical_thresholds()
        for name, threshold in result.thresholds.items():
            if name in _KEYWORD_SCORED_GATES:
                assert 0.0 < threshold <= 1.0, f"{name} threshold {threshold} outside coverage scale"
            else:
                assert threshold > 1.0, f"{name} threshold {threshold} looks cosine-scale, not BM25-scale"


# ===========================================================================
# From test_rag_floor_calibration.py
# ===========================================================================

def _clean_rag(t: float) -> GateCalibration:
    return GateCalibration(threshold=t, degenerate=False, reason=None, min_positive_score=0.6,
                           max_negative_score=0.3, tpr_at_threshold=1.0, fpr_at_threshold=0.0,
                           positive_count=24, negative_count=20)


class TestRagFloorPrecedence:
    @pytest.mark.parametrize("model, calibrated, floor", [
        ("nomic-embed-text:latest", {"rag_source_floor": 0.30}, 0.55),   # hand-validated wins
        ("embeddinggemma-2:latest", {"rag_source_floor": 0.72}, 0.72),   # calibrated
        ("unlisted-model",          {"profile_fact_threshold": 0.5}, 0.55),
        ("unlisted-model",          None, 0.55),
        (None,                      None, 0.55),
    ])
    def test_hand_then_calibrated_then_default(self, model, calibrated, floor):
        assert resolve_rag_floor(model, calibrated) == floor


def _topic(key: str) -> str:
    return key.removesuffix("-raw")


def _rag_perfect_embedder():
    """One axis per topic: a topic's documents and its questions share it;
    negatives point along a spare axis. 768-dimensional, since
    index_document() stores only vectors of _EMBEDDING_DIM."""
    topics = sorted({_topic(k) for k in RAG_DOCS})
    dim = _EMBEDDING_DIM

    def axis(i, w=1.0):
        return [w if j == i else 0.0 for j in range(dim)]

    by_text = {content[:500]: axis(topics.index(_topic(k))) for k, (_t, content) in RAG_DOCS.items()}
    for query, answers in RAG_POSITIVES:
        by_text[query] = axis(topics.index(_topic(answers[0])))
    return lambda text: by_text.get(text, axis(dim - 1))


class TestCalibrateRagFloor:
    def test_perfect_embedder_calibrates_cleanly(self):
        g = calibrate_rag_floor(_rag_perfect_embedder())
        assert g.degenerate is False
        assert g.tpr_at_threshold == 1.0 and g.fpr_at_threshold == 0.0
        assert g.positive_count == len(RAG_POSITIVES) and g.negative_count == len(RAG_NEGATIVES)

    def test_inseparable_embedder_is_degenerate(self):
        g = calibrate_rag_floor(lambda text: [1.0] + [0.0] * (_EMBEDDING_DIM - 1))
        assert g.degenerate is True and g.threshold is None

    def test_failing_embedder_is_degenerate_not_raised(self):
        def embed(text):
            raise RuntimeError("embedder down")
        g = calibrate_rag_floor(embed)
        assert g.degenerate is True

    def test_calibrate_thresholds_runs_it(self):
        from localist import threshold_calibration as tc
        with patch.object(tc, "calibrate_rag_floor", return_value=_clean_rag(0.72)) as cal:
            result = tc.calibrate_thresholds(lambda text: [1.0, 0.0])
        cal.assert_called_once()
        assert result.thresholds["rag_source_floor"] == 0.72


class TestRagFloorStorage:
    def test_round_trip(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "t.db")
        mm.set_calibrated_thresholds("m", {"rag_source_floor": 0.72, "profile_fact_threshold": 0.7})
        assert mm.get_calibrated_thresholds("m") == {"rag_source_floor": 0.72, "profile_fact_threshold": 0.7}

    def test_degenerate_floor_is_not_persisted(self):
        bad = GateCalibration(threshold=None, degenerate=True, reason="x", min_positive_score=None,
                              max_negative_score=None, tpr_at_threshold=None, fpr_at_threshold=None,
                              positive_count=0, negative_count=0)
        assert "rag_source_floor" not in CalibrationResult(rag_floor=bad).thresholds

    def test_v20_db_migrates_to_v21_and_keeps_rows(self, tmp_path):
        path = tmp_path / "v20.db"
        MemoryManager(db_path=path).set_calibrated_thresholds(
            "m", {"profile_fact_threshold": 0.7}, calibration_version=2,
        )
        conn = sqlite3.connect(str(path))
        conn.executescript("""
            CREATE TABLE t20 (model TEXT PRIMARY KEY, explicit_search_action REAL, lookup_request REAL,
                              research_intent REAL, episodic_relevance REAL, calibrated_at REAL NOT NULL,
                              episodic_recall_floor REAL, profile_fact_threshold REAL,
                              calibration_version INTEGER);
            INSERT INTO t20 SELECT model, explicit_search_action, lookup_request, research_intent,
                                   episodic_relevance, calibrated_at, episodic_recall_floor,
                                   profile_fact_threshold, calibration_version
                            FROM embedding_model_thresholds;
            DROP TABLE embedding_model_thresholds;
            ALTER TABLE t20 RENAME TO embedding_model_thresholds;
            UPDATE schema_version SET version = 20;
        """)
        conn.commit()
        conn.close()

        mm = MemoryManager(db_path=path)

        from localist.memory_manager import _SCHEMA_VERSION
        conn = sqlite3.connect(str(path))
        assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == _SCHEMA_VERSION == 21
        conn.close()
        assert mm.get_calibrated_thresholds("m") == {"profile_fact_threshold": 0.7}
        assert mm.get_calibration_version("m") == 2   # stale vs CALIBRATION_VERSION 3
        mm.set_calibrated_thresholds("m", {"rag_source_floor": 0.4})
        assert mm.get_calibrated_thresholds("m") == {"rag_source_floor": 0.4}


def _doc(score: float, name: str = "page.md"):
    d = MagicMock()
    d.path, d.name, d.doc_type = Path(f"/backend/wiki/{name}"), name, "wiki"
    d.content, d.relevance_score, d.scored_by_embedding = f"{name} body", score, True
    return d


class TestPlannerUsesTheFloor:
    def _planner(self, model, calibrated, top_score):
        mm = MagicMock()
        mm.query_corpus.return_value = [_doc(top_score)]
        rt = MagicMock(); rt.infer.return_value = "no"
        return Planner(runtime=rt, memory_manager=mm, embedding_model_name=model,
                       calibrated_thresholds=calibrated)

    def test_p4_routes_only_above_the_models_floor(self):
        high = self._planner("embeddinggemma-2:latest", {"rag_source_floor": 0.72}, 0.65)
        assert high._priority4_corpus("summarize the outline", "summarize the outline") is None
        nomic = self._planner("nomic-embed-text:latest", None, 0.65)
        plan = nomic._priority4_corpus("summarize the outline", "summarize the outline")
        assert plan is not None and plan.fetch_rag is True

    def test_p3b_treats_a_below_floor_hit_as_a_miss(self):
        from localist.planner import _FACTUAL_QUERY_KEYWORDS
        kw = sorted(_FACTUAL_QUERY_KEYWORDS)[0]
        p = self._planner("embeddinggemma-2:latest", {"rag_source_floor": 0.72}, 0.65)
        plan = p._priority3b_factual(f"{kw} the release date", f"{kw} the release date")
        assert plan is not None and "web_search" in plan.tools_to_call


class TestControllerFiltersByTheFloor:
    def test_rag_sources_below_the_floor_are_dropped(self, tmp_path):
        from localist.controller_agent import ControllerAgent
        from tests.support import make_conv_agent, make_runtime

        conv = make_conv_agent()
        ctrl = ControllerAgent(
            runtime=make_runtime(), agents=[conv], memory_manager=MemoryManager(db_path=tmp_path / "c.db"),
            embedding_model_name="embeddinggemma-2:latest", calibrated_thresholds={"rag_source_floor": 0.72},
        )
        hi, lo = _doc(0.80, "kept.md"), _doc(0.65, "dropped.md")
        hi.content, lo.content = "KEPT-MARKER", "DROPPED-MARKER"
        plan = RoutingPlan(agent="conversational_agent", fetch_episodic=False, fetch_rag=True, priority=4)
        with patch.object(ctrl._planner, "route", return_value=plan), \
             patch.object(MemoryManager, "query_corpus", return_value=[hi, lo]), \
             patch.object(EpisodicMemoryReader, "by_recency", return_value=[]), \
             patch.object(EpisodicMemoryReader, "by_similarity", return_value=[]):
            ctrl.handle_task({"instruction": "summarize the outline"})
        prompt = conv._received[0].context["_prebuilt_prompt"]
        assert "KEPT-MARKER" in prompt and "DROPPED-MARKER" not in prompt


class TestCalibrationResponse:
    @pytest.mark.parametrize("model, calibrated, in_use", [
        ("nomic-embed-text:latest", 0.57, 0.55),
        ("embeddinggemma-2:latest", 0.72, 0.72),
    ])
    def test_in_use_follows_precedence(self, model, calibrated, in_use):
        from localist import main
        resp = main._calibration_result_to_response(model, CalibrationResult(rag_floor=_clean_rag(calibrated)))
        assert resp.rag_floor.threshold == calibrated
        assert resp.rag_floor_in_use == in_use


# ===========================================================================
# From test_episodic_recall_floor_calibration.py
# ===========================================================================

def _clean_recall(floor: float) -> GateCalibration:
    return GateCalibration(
        threshold=floor, degenerate=False, reason=None, min_positive_score=0.4,
        max_negative_score=0.3, tpr_at_threshold=0.9, fpr_at_threshold=0.0,
        positive_count=31, negative_count=15,
    )


class TestFloorSelection:
    def test_picks_the_floor_separating_right_episodes_from_off_topic(self):
        positives = [(0.62, 1), (0.58, 1), (0.55, 2), (0.51, 1)]
        negatives = [0.40, 0.44, 0.47]
        g = _recall_floor_from_scores(positives, negatives)
        # 0.48–0.51 all give recall 100% / FP 0%; the highest wins (fewest wrong extras).
        assert g.threshold == 0.51
        assert (g.tpr_at_threshold, g.fpr_at_threshold, g.degenerate) == (1.0, 0.0, False)

    def test_right_episode_outside_top_five_never_counts(self):
        g = _recall_floor_from_scores([(0.9, 6), (0.6, 1)], [0.2])
        assert g.tpr_at_threshold == 0.5

    def test_overlapping_scores_are_degenerate(self):
        positives = [(0.50, 1), (0.52, 1), (0.54, 1), (0.56, 1)]
        negatives = [0.55, 0.57, 0.53, 0.51]
        g = _recall_floor_from_scores(positives, negatives)
        assert g.degenerate is True and g.threshold is None

    def test_empty_pool_is_degenerate(self):
        assert _recall_floor_from_scores([], [0.3]).degenerate is True

    def test_live_style_battery_with_a_perfect_embedder_calibrates_cleanly(self):
        # One-hot vector per episode; a positive query maps to its right
        # episode's vector, negatives to a direction no episode uses.
        keys = list(RECALL_EPISODES)
        dim = len(keys) + 1
        by_text = {}
        for i, (key, (_t, content)) in enumerate(RECALL_EPISODES.items()):
            from localist.threshold_calibration import recall_document_text
            by_text[recall_document_text(content)] = [1.0 if j == i else 0.0 for j in range(dim)]
        for query, right in RECALL_POSITIVES:
            i = keys.index(right)
            by_text[query] = [0.8 if j == i else 0.0 for j in range(dim - 1)] + [0.6]

        def embed(text):
            return by_text.get(text, [0.0] * (dim - 1) + [1.0])

        g = calibrate_recall_floor(embed)
        assert g.degenerate is False
        assert g.tpr_at_threshold == 1.0 and g.fpr_at_threshold == 0.0


class TestRecallFloorCalibrationResult:
    def test_clean_floor_is_persisted_alongside_gates(self):
        r = CalibrationResult(gates={"lookup_request": _clean_recall(0.6)}, recall_floor=_clean_recall(0.41))
        assert r.thresholds == {"lookup_request": 0.6, "episodic_recall_floor": 0.41}

    def test_degenerate_floor_is_left_out(self):
        bad = GateCalibration(
            threshold=None, degenerate=True, reason="x", min_positive_score=None,
            max_negative_score=None, tpr_at_threshold=None, fpr_at_threshold=None,
            positive_count=0, negative_count=0,
        )
        assert "episodic_recall_floor" not in CalibrationResult(recall_floor=bad).thresholds


class TestRecallFloorStorage:
    def test_round_trip(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "t.db")
        mm.set_calibrated_thresholds("m", {"lookup_request": 0.6, "episodic_recall_floor": 0.41})
        assert mm.get_calibrated_thresholds("m") == {"lookup_request": 0.6, "episodic_recall_floor": 0.41}

    def test_recalibration_clears_a_floor_that_went_degenerate(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "t.db")
        mm.set_calibrated_thresholds("m", {"episodic_recall_floor": 0.41})
        mm.set_calibrated_thresholds("m", {"lookup_request": 0.6})
        assert mm.get_calibrated_thresholds("m") == {"lookup_request": 0.6}

    def test_v18_db_gains_the_column_and_keeps_existing_rows(self, tmp_path):
        path = tmp_path / "v18.db"
        MemoryManager(db_path=path).set_calibrated_thresholds("m", {"lookup_request": 0.6})
        conn = sqlite3.connect(str(path))
        conn.executescript("""
            CREATE TABLE t18 (model TEXT PRIMARY KEY, explicit_search_action REAL, lookup_request REAL,
                              research_intent REAL, episodic_relevance REAL, calibrated_at REAL NOT NULL);
            INSERT INTO t18 SELECT model, explicit_search_action, lookup_request, research_intent,
                                   episodic_relevance, calibrated_at FROM embedding_model_thresholds;
            DROP TABLE embedding_model_thresholds;
            ALTER TABLE t18 RENAME TO embedding_model_thresholds;
            UPDATE schema_version SET version = 18;
        """)
        conn.commit()
        conn.close()

        mm = MemoryManager(db_path=path)

        assert mm.get_calibrated_thresholds("m") == {"lookup_request": 0.6}
        mm.set_calibrated_thresholds("m", {"episodic_recall_floor": 0.4})
        assert mm.get_calibrated_thresholds("m") == {"episodic_recall_floor": 0.4}


class TestRecallFloorPrecedence:
    @pytest.mark.parametrize("model, calibrated, floor", [
        ("nomic-embed-text:latest", {"episodic_recall_floor": 0.30}, 0.55),   # validated wins
        ("unlisted-model",          {"episodic_recall_floor": 0.41}, 0.41),   # calibrated
        ("unlisted-model",          {"lookup_request": 0.6},          0.45),   # no floor calibrated
        ("unlisted-model",          None,                             0.45),
        (None,                      None,                             0.45),
    ])
    def test_validated_then_calibrated_then_default(self, model, calibrated, floor):
        assert resolve_episodic_recall_floor(model, calibrated) == floor


class TestControllerUsesCalibratedFloor:
    def test_unlisted_model_recall_uses_its_calibrated_floor(self, tmp_path):
        from localist.controller_agent import ControllerAgent
        from localist.planner import RoutingPlan
        from tests.support import make_conv_agent, make_runtime

        mm   = MemoryManager(db_path=tmp_path / "c.db")
        conv = make_conv_agent()
        ctrl = ControllerAgent(
            runtime=make_runtime(infer_return="no"), agents=[conv], memory_manager=mm,
            embedding_model_name="unlisted-model",
            calibrated_thresholds={"episodic_recall_floor": 0.41},
        )
        plan = RoutingPlan(agent="conversational_agent", fetch_episodic=False, fetch_rag=False, priority=6)
        with patch.object(ctrl._planner, "route", return_value=plan), \
             patch.object(EpisodicMemoryReader, "by_recency", return_value=[]), \
             patch.object(EpisodicMemoryReader, "by_similarity", return_value=[]) as by_similarity:
            ctrl.handle_task({"instruction": "what console do I play on"})

        assert by_similarity.call_args.kwargs["min_score"] == 0.41


class TestCalibrationResponseReportsTheFloorInUse:
    @pytest.mark.parametrize("model, calibrated, in_use", [
        ("nomic-embed-text:latest", 0.30, 0.55),   # hand-validated beats calibration
        ("unlisted-model",          0.41, 0.41),
    ])
    def test_in_use_follows_precedence(self, model, calibrated, in_use):
        from localist import main
        resp = main._calibration_result_to_response(model, CalibrationResult(recall_floor=_clean_recall(calibrated)))
        assert resp.recall_floor.threshold == calibrated
        assert resp.recall_floor_in_use == in_use


# ===========================================================================
# From test_profile_fact_threshold_calibration.py
# ===========================================================================

def _clean_profile(threshold: float) -> GateCalibration:
    return GateCalibration(
        threshold=threshold, degenerate=False, reason=None, min_positive_score=0.5,
        max_negative_score=0.4, tpr_at_threshold=0.9, fpr_at_threshold=0.0,
        positive_count=30, negative_count=16,
    )


_DEGENERATE = GateCalibration(
    threshold=None, degenerate=True, reason="x", min_positive_score=None,
    max_negative_score=None, tpr_at_threshold=None, fpr_at_threshold=None,
    positive_count=0, negative_count=0,
)


def _profile_perfect_embedder():
    """One-hot vector per profile line; a positive query points at its first
    relevant line, negatives at a direction no line uses."""
    keys = list(PROFILE_LINES)
    dim = len(keys) + 1
    by_text = {line: [1.0 if j == i else 0.0 for j in range(dim)]
               for i, (_section, line) in enumerate(PROFILE_LINES.values())}
    for query, relevant in PROFILE_POSITIVES:
        i = keys.index(relevant[0])
        by_text[query] = [0.8 if j == i else 0.0 for j in range(dim - 1)] + [0.6]
    return lambda text: by_text.get(text, [0.0] * (dim - 1) + [1.0])


class TestFixture:
    def test_every_relevant_key_is_a_profile_line(self):
        assert all(k in PROFILE_LINES for _q, rel in PROFILE_POSITIVES for k in rel)

    def test_battery_has_positives_and_negatives(self):
        assert len(PROFILE_POSITIVES) >= 20 and len(PROFILE_NEGATIVES) >= 10


class TestCalibrateProfileThreshold:
    def test_perfect_embedder_calibrates_cleanly(self):
        g = calibrate_profile_threshold(_profile_perfect_embedder())
        assert g.degenerate is False
        assert g.tpr_at_threshold == 1.0 and g.fpr_at_threshold == 0.0
        assert g.positive_count == len(PROFILE_POSITIVES)
        assert g.negative_count == len(PROFILE_NEGATIVES)

    def test_embedder_that_cannot_separate_is_degenerate(self):
        g = calibrate_profile_threshold(lambda text: [1.0, 0.0])
        assert g.degenerate is True and g.threshold is None

    def test_embed_failures_thin_the_pool_without_raising(self):
        def embed(text):
            raise RuntimeError("down")
        g = calibrate_profile_threshold(embed)
        assert g.degenerate is True


class TestProfileFactCalibrationResult:
    def test_clean_threshold_is_persisted_alongside_gates_and_floor(self):
        r = CalibrationResult(
            gates={"lookup_request": _clean_profile(0.6)},
            recall_floor=_clean_profile(0.41),
            profile_threshold=_clean_profile(0.72),
        )
        assert r.thresholds == {
            "lookup_request": 0.6, "episodic_recall_floor": 0.41, "profile_fact_threshold": 0.72,
        }

    def test_degenerate_threshold_is_left_out(self):
        assert "profile_fact_threshold" not in CalibrationResult(profile_threshold=_DEGENERATE).thresholds

    def test_calibrate_thresholds_runs_it(self):
        from localist import threshold_calibration as tc
        with patch.object(tc, "calibrate_profile_threshold", return_value=_clean_profile(0.6)) as cal:
            result = tc.calibrate_thresholds(lambda text: [1.0, 0.0])
        cal.assert_called_once()
        assert result.profile_threshold.threshold == 0.6


class TestProfileFactStorage:
    def test_round_trip(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "t.db")
        mm.set_calibrated_thresholds("m", {"episodic_recall_floor": 0.41, "profile_fact_threshold": 0.72})
        assert mm.get_calibrated_thresholds("m") == {
            "episodic_recall_floor": 0.41, "profile_fact_threshold": 0.72,
        }

    def test_recalibration_clears_a_threshold_that_went_degenerate(self, tmp_path):
        mm = MemoryManager(db_path=tmp_path / "t.db")
        mm.set_calibrated_thresholds("m", {"profile_fact_threshold": 0.72})
        mm.set_calibrated_thresholds("m", {"lookup_request": 0.6})
        assert mm.get_calibrated_thresholds("m") == {"lookup_request": 0.6}

    def test_v19_db_migrates_to_v20_and_keeps_existing_rows(self, tmp_path):
        path = tmp_path / "v19.db"
        MemoryManager(db_path=path).set_calibrated_thresholds(
            "m", {"lookup_request": 0.6, "episodic_recall_floor": 0.41},
        )
        conn = sqlite3.connect(str(path))
        conn.executescript("""
            CREATE TABLE t19 (model TEXT PRIMARY KEY, explicit_search_action REAL, lookup_request REAL,
                              research_intent REAL, episodic_relevance REAL, calibrated_at REAL NOT NULL,
                              episodic_recall_floor REAL);
            INSERT INTO t19 SELECT model, explicit_search_action, lookup_request, research_intent,
                                   episodic_relevance, calibrated_at, episodic_recall_floor
                            FROM embedding_model_thresholds;
            DROP TABLE embedding_model_thresholds;
            ALTER TABLE t19 RENAME TO embedding_model_thresholds;
            UPDATE schema_version SET version = 19;
        """)
        conn.commit()
        conn.close()

        mm = MemoryManager(db_path=path)

        conn = sqlite3.connect(str(path))
        version = conn.execute("SELECT version FROM schema_version").fetchone()[0]
        conn.close()
        from localist.memory_manager import _SCHEMA_VERSION
        assert version == _SCHEMA_VERSION   # migrates through v20 to the latest
        assert mm.get_calibrated_thresholds("m") == {"lookup_request": 0.6, "episodic_recall_floor": 0.41}
        assert mm.get_calibration_version("m") is None   # stale: recalibrates when next active
        mm.set_calibrated_thresholds("m", {"profile_fact_threshold": 0.72})
        assert mm.get_calibrated_thresholds("m") == {"profile_fact_threshold": 0.72}


class TestProfileFactPrecedence:
    @pytest.mark.parametrize("model, calibrated, threshold", [
        ("nomic-embed-text:latest",  {"profile_fact_threshold": 0.30}, 0.52),   # validated wins
        ("embeddinggemma-300m-4bit", {"profile_fact_threshold": 0.40}, 0.45),
        ("embeddinggemma:latest",    {"profile_fact_threshold": 0.40}, 0.45),
        ("unlisted-model",           {"profile_fact_threshold": 0.72}, 0.72),   # calibrated
        ("unlisted-model",           {"episodic_recall_floor": 0.41},  0.45),   # none calibrated
        ("unlisted-model",           None,                             0.45),
        (None,                       None,                             0.45),
    ])
    def test_validated_then_calibrated_then_default(self, model, calibrated, threshold):
        assert resolve_profile_fact_threshold(model, calibrated) == threshold


class TestControllerUsesResolvedThreshold:
    def _controller(self, tmp_path, model, calibrated):
        from localist.controller_agent import ControllerAgent
        from tests.support import make_conv_agent, make_runtime

        return ControllerAgent(
            runtime=make_runtime(infer_return="no"), agents=[make_conv_agent()],
            memory_manager=MemoryManager(db_path=tmp_path / "c.db"),
            embedding_model_name=model, calibrated_thresholds=calibrated,
        )

    def _run(self, ctrl, priority: int):
        from localist.planner import RoutingPlan
        ctrl._profile_lines = ["Lives in Portland"]
        ctrl._profile_embeddings = [[1.0, 0.0]]
        plan = RoutingPlan(agent="conversational_agent", fetch_episodic=False, fetch_rag=False, priority=priority)
        with patch.object(ctrl._planner, "route", return_value=plan), \
             patch.object(EpisodicMemoryReader, "by_recency", return_value=[]), \
             patch.object(EpisodicMemoryReader, "by_similarity", return_value=[]), \
             patch.object(ctrl, "_embed", return_value=[1.0, 0.0]), \
             patch.object(ctrl, "_score_profile_facts", wraps=ctrl._score_profile_facts) as score:
            ctrl.handle_task({"instruction": "where do I live"})
        return score

    def test_unlisted_model_uses_its_calibrated_threshold(self, tmp_path):
        ctrl = self._controller(tmp_path, "unlisted-model", {"profile_fact_threshold": 0.72})
        score = self._run(ctrl, priority=4)
        assert score.call_args.kwargs["threshold"] == 0.72

    def test_hand_validated_model_ignores_calibration(self, tmp_path):
        ctrl = self._controller(tmp_path, "nomic-embed-text:latest", {"profile_fact_threshold": 0.30})
        score = self._run(ctrl, priority=4)
        assert score.call_args.kwargs["threshold"] == 0.52

    def test_direct_answer_turns_still_score_profile_facts(self, tmp_path):
        # P6 keeps getting profile facts, bound by the threshold (user
        # decision 2026-10-20; §3.6 updated to match).
        ctrl = self._controller(tmp_path, "unlisted-model", {"profile_fact_threshold": 0.72})
        score = self._run(ctrl, priority=6)
        score.assert_called_once()
        assert score.call_args.kwargs["threshold"] == 0.72


class TestScoreProfileFactsHonoursThreshold:
    def test_line_below_threshold_is_dropped(self, tmp_path):
        from localist.controller_agent import ControllerAgent
        from tests.support import make_conv_agent, make_runtime

        ctrl = ControllerAgent(runtime=make_runtime(), agents=[make_conv_agent()],
                               memory_manager=MemoryManager(db_path=tmp_path / "s.db"))
        ctrl._profile_lines = ["close", "far"]
        ctrl._profile_embeddings = [[0.6, 0.8], [0.48, 0.877]]   # cosines vs [1, 0]: 0.60, ≈0.48
        facts = ctrl._score_profile_facts([1.0, 0.0], threshold=0.52)
        assert [f.content for f in facts] == ["close"]


class TestCalibrationResponseReportsTheThresholdInUse:
    @pytest.mark.parametrize("model, calibrated, in_use", [
        ("nomic-embed-text:latest", 0.30, 0.52),   # hand-validated beats calibration
        ("unlisted-model",          0.72, 0.72),
    ])
    def test_in_use_follows_precedence(self, model, calibrated, in_use):
        from localist import main
        resp = main._calibration_result_to_response(
            model, CalibrationResult(profile_threshold=_clean_profile(calibrated)),
        )
        assert resp.profile_threshold.threshold == calibrated
        assert resp.profile_threshold_in_use == in_use

    def test_degenerate_falls_back_to_default(self):
        from localist import main
        resp = main._calibration_result_to_response(
            "unlisted-model", CalibrationResult(profile_threshold=_DEGENERATE),
        )
        assert resp.profile_threshold.degenerate is True
        assert resp.profile_threshold_in_use == 0.45
