"""
Search text from a chat request (PLAN_tool_fetch_targeting.md, Phase A).

Every keyword-routed search tool used to clean the user's sentence its own
way, or not at all: on 2026-12-18 "Find me the Skillworld Hacker News
article." reached Hacker News as "me the Skillworld" (the filler list knew
"find" but not the "me the" after it), and news_search sent "What top
stories is TechCrunch running right now?" to NewsAPI word for word. Both
searches need every word to match, so the leftovers either matched nothing
or matched junk.

strip_request_framing() removes what is the *request* rather than the
*subject*: a leading slash command, politeness and "I want you to"
preambles, a request verb with the pronoun and article after it ("find me
the", "get me a", "look up the", "tell me more about"), time filler
("right now", "today") and edge punctuation. Tool-specific framing
("on Hacker News", "news about", "the … repo") stays with each tool, which
runs its own patterns and then this.

quoted_title() returns a quoted title of three or more words when the
request has one ("Tell me more about this story: "…""); that title is the
best possible search text, so callers use it as is.

Pure functions, no I/O.
"""

from __future__ import annotations

import re

_SLASH_COMMAND_RE = re.compile(r"^\s*/[a-z][\w-]*\b\s*", re.IGNORECASE)

# "yes, please, can you go ahead and …" — any mix, repeated.
_PREAMBLE_RE = re.compile(
    r"^(?:(?:yes|yeah|ok|okay|sure|hey|hi|so|now|then|and|also|please|pls|"
    r"(?:can|could|would|will) you(?: please)?|"
    r"i\s+(?:want|need|would like|'d like)(?:\s+(?:you|u))?(?:\s+to)?|"
    r"i'd like(?:\s+(?:you|u))?(?:\s+to)?|"
    r"go ahead and|help me|let's|lets)[,.!]?(?:\s+|$))+",
    re.IGNORECASE,
)

# A request verb, then an optional "me/us", then an optional article or
# determiner. "tell me (more) about" and "what's/what is/what are" too.
# Not bare "open"/"read": "Open models…" and "Read the Docs" are subjects.
_REQUEST_VERB_RE = re.compile(
    r"^(?:find|get|show|give|fetch|grab|bring up|pull up|look up|look for|look into|"
    r"search(?: for)?|check(?: out)?|read me|read about|tell me(?: more)?(?: about)?|"
    r"what(?:'s|\s+is|\s+are)|who(?:'s|\s+is|\s+are)|is there|are there)"
    r"(?:\s+(?:me|us))?"
    r"(?:\s+(?:the|a|an|some|any|this|that|these|those|all(?: the)?))?"
    r"(?:\s+|$)",
    re.IGNORECASE,
)

_LEADING_ARTICLE_RE = re.compile(r"^(?:the|a|an)\s+", re.IGNORECASE)

# Time filler at either end: "… right now?", "today's …". Not "live":
# "Live Aid", "Live Nation" are subjects; news framing handles "live
# headlines" itself.
_TIME_WORDS = (
    r"(?:right now|just now|now|today|tonight|currently|at the moment|"
    r"this (?:morning|afternoon|evening|week)|these days|lately)"
)
_LEADING_TIME_RE = re.compile(rf"^{_TIME_WORDS}(?:\s+|$)", re.IGNORECASE)
_TRAILING_TIME_RE = re.compile(rf"(?:^|\s+){_TIME_WORDS}\s*$", re.IGNORECASE)

_EDGE_CHARS = " \t\n,.;:!?-—–\"'“”‘’`()[]"

_QUOTED_RE = re.compile(r"[\"“]([^\"“”]{3,200})[\"”]")


def quoted_title(text: str) -> str | None:
    """The first quoted run of 3+ words, without its quotes and edge
    punctuation, or None."""
    for match in _QUOTED_RE.finditer(text):
        inner = match.group(1).strip(_EDGE_CHARS)
        if len(inner.split()) >= 3:
            return inner
    return None


def strip_request_framing(text: str) -> str:
    """
    The subject of a search request, with the request wording around it
    removed (see the module docstring). Returns "" when nothing but framing
    was there ("what's new right now?").

      "Find me the Skillworld"                          -> "Skillworld"
      "I want you to get top headlines in the US"       -> "top headlines in the US"
      "can you look up the FastAPI docs"                -> "FastAPI docs"
      "tell me more about rust today?"                  -> "rust"
    """
    out = _SLASH_COMMAND_RE.sub("", text or "").strip(_EDGE_CHARS)
    # Each step can expose the next ("please, can you find me the …"), so
    # loop until nothing changes; bounded, every pass shortens the text.
    for _ in range(6):
        before = out
        out = _PREAMBLE_RE.sub("", out).strip(_EDGE_CHARS)
        out = _REQUEST_VERB_RE.sub("", out).strip(_EDGE_CHARS)
        out = _LEADING_TIME_RE.sub("", out).strip(_EDGE_CHARS)
        out = _TRAILING_TIME_RE.sub("", out).strip(_EDGE_CHARS)
        out = _LEADING_ARTICLE_RE.sub("", out).strip(_EDGE_CHARS)
        if out == before:
            break
    return re.sub(r"\s+", " ", out).strip()


# ── Relevance check (Phase B of PLAN_tool_fetch_targeting.md) ───────────────
#
# A search that returns *something* used to count as a success, so on
# 2026-12-18 a "Small world Health" post was handed to the model as "the
# Skillworld Hacker News article". These helpers say whether a result
# block mentions what was searched for. Lenient on purpose: one key word at
# the start of any word in the block (title, snippet or URL) is enough,
# since the gate is there to catch results about something else entirely,
# not to rank.

_STOPWORDS: frozenset[str] = frozenset({
    "a", "an", "the", "and", "or", "but", "of", "in", "on", "at", "to", "for", "from",
    "by", "with", "about", "into", "over", "after", "before", "as", "is", "are", "was",
    "were", "be", "been", "it", "its", "this", "that", "these", "those", "what", "whats",
    "which", "who", "how", "why", "when", "where", "me", "my", "our", "your", "you", "we",
    "i", "do", "does", "did", "has", "have", "had", "new", "latest", "top", "news",
    "story", "stories", "post", "posts", "article", "articles", "thread", "threads",
    "repo", "repos", "repository", "project", "vs", "via", "than", "then", "there",
    "any", "some", "all", "more", "most", "just", "not", "no", "can", "will", "would",
    "should", "could", "get", "got", "show", "find", "look", "up", "out", "today", "now",
})

_TERM_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9'’+#.-]*[A-Za-z0-9+#]|[A-Za-z0-9]")
_WORD_RE = re.compile(r"[a-z0-9]+")


def _norm(term: str) -> str:
    return re.sub(r"[^a-z0-9]", "", term.lower())


def subject_terms(query: str) -> list[str]:
    """The words of a search query that say what it's about: stopwords
    and GitHub-style qualifiers ("language:python") dropped; a lowercase
    word of 1–2 letters dropped, an uppercase one ("AI", "EU") kept."""
    terms: list[str] = []
    for raw in _TERM_RE.findall(query or ""):
        if ":" in raw:
            continue
        token = raw.strip("'’.-")
        norm = _norm(token)
        if not norm or norm in _STOPWORDS:
            continue
        if len(norm) <= 2 and not token.isupper():
            continue
        terms.append(token)
    # ":"-qualified tokens can't reach _TERM_RE's output whole; drop their parts.
    qualifier_parts = {
        _norm(part) for q in re.findall(r"\S+:\S+", query or "") for part in re.split(r"[:]", q)
    }
    return [t for t in terms if _norm(t) not in qualifier_parts]


def key_terms(query: str) -> list[str]:
    """The distinctive subject terms: capitalised, all-caps, mixed-case or
    containing a digit ("Skillworld", "CVE-2026-1234", "iPhone"). [] when
    the query has none ("open-weight models")."""
    return [
        t for t in subject_terms(query)
        if t[0].isupper() or any(ch.isdigit() for ch in t) or any(ch.isupper() for ch in t[1:])
    ]


def _term_matches(term: str, words: list[str], pairs: list[str]) -> bool:
    norm = _norm(term)
    if len(norm) > 4 and norm.endswith("s"):
        norm = norm[:-1]
    if not norm:
        return False
    return any(w.startswith(norm) for w in words) or any(p.startswith(norm) for p in pairs)


def mentions_subject(text: str, query: str) -> bool:
    """
    Whether `text` (one result block) is about `query`: one of its key
    terms — or, with none, one of its subject terms — starts a word of the
    text, or two adjacent words run together ("skill world" for
    "Skillworld"). True when the query has no terms to check.
    """
    terms = key_terms(query) or subject_terms(query)
    if not terms:
        return True
    words = _WORD_RE.findall((text or "").lower())
    pairs = [a + b for a, b in zip(words, words[1:])]
    return any(_term_matches(t, words, pairs) for t in terms)


def narrower_query(query: str) -> str | None:
    """The key terms alone, as a retry query, when that differs from the
    query ("Skillworld launch party" -> "Skillworld"); else None."""
    keys = key_terms(query)
    if not keys:
        return None
    narrower = " ".join(keys)
    return narrower if _norm(narrower) != _norm(query) else None


def result_blocks(result_text: str) -> list[str]:
    """A formatted result list split into its "• …" blocks (see
    mcp_server/search_format.format_results). Text before the first block
    (a note) is not a block."""
    return [b for b in (result_text or "").split("\n\n") if b.lstrip().startswith("•")]
