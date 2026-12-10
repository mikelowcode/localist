"""
Tests for episode_graph.resolve_episode_target() — the matcher that links a
memory (episode) to one wiki page (§8.11, PLAN_graph_episode_edges Phase 2).

Tier 1 is resolve_graph_target() on the subject (P3c's name matcher, which
these tests don't re-cover). Tier 2, episodes only, is the reversed word
overlap: most of a page name's words appear in the memory's subject or
full text.
"""
from __future__ import annotations

from localist.episode_graph import resolve_episode_target

_STEMS = [
    "persona",
    "localist-software-stack",
    "localist-build-order",
    "how-localist-works",
    "ollama-cloud",
]


class TestTier1StillFirst:

    def test_subject_naming_a_page_uses_tier_1(self):
        assert resolve_episode_target("persona", "", _STEMS) == "persona"


class TestReversedOverlap:

    def test_two_of_three_page_words_link(self):
        # Measured case: #66 → localist-software-stack on the old pages.
        subject = "The user utilizes Ollama as a runtime in their software stack"
        assert resolve_episode_target(subject, "", ["persona", "localist-software-stack",
                                                    "localist-build-order"]) \
            == "localist-software-stack"

    def test_full_text_is_read_when_the_subject_is_cut_off(self):
        # Subjects are stored cut to 80 characters ("…uses Ollama Cl").
        subject = "The user utilizes Ollama as a runtime in their software stack and uses Ollama Cl"
        content = (subject[:-2] + "Cloud for larger models.")
        assert resolve_episode_target(subject, "", ["ollama-cloud", "persona"]) is None
        assert resolve_episode_target(subject, content, ["ollama-cloud", "persona"]) \
            == "ollama-cloud"

    def test_one_of_three_words_is_not_enough(self):
        assert resolve_episode_target("The user likes software", "",
                                      ["localist-software-stack"]) is None

    def test_one_word_page_names_are_left_to_tier_1(self):
        # "persona" is in the content but not the subject, so tier 1 misses
        # it, and tier 2 skips one-word page names.
        assert resolve_episode_target("Prefers short replies", "Mentions the Persona tab.",
                                      ["persona"]) is None

    def test_a_full_match_beats_a_partial_one(self):
        memory = "Asked how Localist works and about its build"
        # how-localist-works scores 3/3; localist-build-order scores 2/3.
        stems = ["how-localist-works", "localist-build-order"]
        assert resolve_episode_target("Asked a question", memory, stems) == "how-localist-works"

    def test_a_tie_links_nothing(self):
        memory = "Discussed the Localist software stack and the build order"
        stems = ["localist-software-stack", "localist-build-order"]
        assert resolve_episode_target("Discussed things", memory, stems) is None

    def test_punctuation_and_case_are_ignored(self):
        assert resolve_episode_target("Note", "Uses OLLAMA (Cloud), mostly.",
                                      ["ollama-cloud"]) == "ollama-cloud"

    def test_stopwords_do_not_count(self):
        # "the" and "of" are stopwords: "the-state-of-ollama" needs "state" + "ollama".
        assert resolve_episode_target("Note", "The ollama daemon", ["the-state-of-ollama"]) is None
        assert resolve_episode_target("Note", "The state of ollama", ["the-state-of-ollama"]) \
            == "the-state-of-ollama"

    def test_empty_memory_links_nothing(self):
        assert resolve_episode_target("", "", _STEMS) is None
