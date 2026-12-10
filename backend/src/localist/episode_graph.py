"""
episode_graph.py — link memories (episodes) to wiki pages in the graph.

Each active episode gets a graph node, "episode://<id>", and at most one
edge to the wiki page its subject names (link_text "episodic_association").
Memory recall's "Mode 4" follows that edge to pull in other memories linked
to the same page (§8.11).

Two callers share link_episode_to_wiki() so they can never disagree:

- ControllerAgent._write_episode_graph_node(), when a memory is written or
  approved (the incremental hook);
- build_graph(), through relink_episodes(), on every rebuild. A rebuild
  clears all edges, so before 2026-12-09 every episode edge was lost at the
  next startup or wiki write. Re-linking rather than preserving the old
  edges heals on its own: new, renamed and deleted pages are picked up at
  the next rebuild, and no edge outlives its page. No inference is used.

Matching (resolve_episode_target()) tries two tiers, first match wins:

1. resolve_graph_target() on the subject: the same name matcher Planner
   P3c uses for "what links to X". It suits short page names but a memory
   subject is a sentence, so it rarely fires.
2. Reversed word overlap (Phase 2, 2026-12-09), episodes only: a page
   whose name's words mostly appear in the memory (subject and full text,
   since subjects are cut to 80 characters). P3c is unchanged.

Pending (write-approval-gated) memories are never linked: an unreviewed
model guess gets no graph representation until a person approves it.
"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .planner import _GRAPH_STOPWORDS, resolve_graph_target

if TYPE_CHECKING:
    from .memory_manager import MemoryManager

EPISODE_LINK_TEXT = "episodic_association"

# Reversed-overlap tier: share of a page name's meaningful words that must
# appear in the memory. Measured 2026-12-09 on 23 memories × 9 pages: 2/3
# made one sensible link (#66 → localist-software-stack), 1.0 made none.
REVERSED_OVERLAP_MIN: float = 2 / 3

# Page names with a single meaningful word are left to tier 1: one shared
# word ("persona", "ollama") says too little about a whole sentence.
REVERSED_OVERLAP_MIN_STEM_WORDS: int = 2

_WORD_RE = re.compile(r"[a-z0-9]+")


def _words(text: str) -> set[str]:
    return set(_WORD_RE.findall(text.lower())) - _GRAPH_STOPWORDS


def resolve_episode_target(
    subject:         str,
    content:         str,
    candidate_stems: list[str],
) -> str | None:
    """
    Return the one wiki page stem a memory belongs to, or None.

    Tier 1 is resolve_graph_target(subject). Tier 2 scores each page name
    of 2+ meaningful words by the share of those words found anywhere in
    subject + content; at least REVERSED_OVERLAP_MIN qualifies, and the
    single highest score wins. A tie for the highest score returns None,
    like resolve_graph_target(): ambiguity is never broken.
    """
    stem = resolve_graph_target(subject, candidate_stems)
    if stem is not None:
        return stem

    memory_words = _words(f"{subject} {content}")
    if not memory_words:
        return None
    scored: list[tuple[float, str]] = []
    for candidate in candidate_stems:
        stem_words = set(candidate.split("-")) - _GRAPH_STOPWORDS
        if len(stem_words) < REVERSED_OVERLAP_MIN_STEM_WORDS:
            continue
        ratio = len(stem_words & memory_words) / len(stem_words)
        if ratio >= REVERSED_OVERLAP_MIN:
            scored.append((ratio, candidate))
    if not scored:
        return None
    top = max(ratio for ratio, _ in scored)
    best = [candidate for ratio, candidate in scored if ratio == top]
    return best[0] if len(best) == 1 else None


def link_episode_to_wiki(
    mm:              "MemoryManager",
    episode_id:      int,
    subject:         str,
    candidate_stems: list[str] | None = None,
    content:         str | None = None,
) -> str | None:
    """
    Upsert the episode's graph node, resolve the memory to one wiki page
    (resolve_episode_target()) and upsert the edge. Returns the linked page
    stem, or None if the memory names no page (or several: ambiguity is
    never broken).

    candidate_stems lets a caller linking many episodes read the page
    stems once; None reads them from the graph. content None reads the
    memory's full text from the database. Exceptions propagate: the
    caller decides whether a failure is silent.
    """
    node_id = mm.upsert_graph_node_for_episode(episode_id, title=subject)
    if candidate_stems is None:
        candidate_stems = mm.list_graph_node_stems()
    if content is None:
        content = mm.get_episode_content(episode_id)
    if not isinstance(content, str):
        content = ""
    stem = resolve_episode_target(subject, content, candidate_stems)
    if stem is None:
        return None
    wiki_node = mm.resolve_node_by_stem(stem)
    if wiki_node is None:
        return None
    mm.upsert_graph_edge(
        source_node_id  = node_id,
        source_doc_path = f"episode://{episode_id}",
        target_path     = stem,
        target_node_id  = wiki_node["id"],
        target_resolved = True,
        link_text       = EPISODE_LINK_TEXT,
    )
    return stem


def relink_episodes(mm: "MemoryManager") -> dict[str, int]:
    """
    Bring episode nodes and edges in line with the memory table. Called by
    build_graph() after the wiki edges are rebuilt (so all edges are
    already cleared and the page nodes are current).

    1. Prune: drop nodes for memories that are no longer active or no
       longer exist.
    2. Re-link: run link_episode_to_wiki() for every active memory, which
       also creates any missing node.

    Returns episode_nodes (active memories now with a node), episode_edges
    (of those, linked to a page) and episode_pruned.
    """
    pruned = mm.prune_inactive_episode_nodes()
    episodes = mm.list_active_episode_texts()
    stems = mm.list_graph_node_stems()
    edges = 0
    for episode_id, subject, content in episodes:
        if link_episode_to_wiki(mm, episode_id, subject, stems, content) is not None:
            edges += 1
    return {
        "episode_nodes":  len(episodes),
        "episode_edges":  edges,
        "episode_pruned": len(pruned),
    }
