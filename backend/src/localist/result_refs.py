"""
Earlier results as references (PLAN_tool_fetch_targeting.md, Phase C).

On 2026-12-18 the first turn's headlines already listed "Show HN: Skillworld
– 2,727 agent skills scored…" with its link, yet "Find me the Skillworld
Hacker News article" two minutes later searched from scratch (and found
junk), and "Look up the skillworld repo on Github" listed five repos named
skillworld instead of the one that story linked to.

extract_refs() pulls (title, url, source, tool) out of a turn's tool
results; controller_agent stores them in that turn's answer-entry metadata
("result_refs", never shown to a model) and passes the recent ones back as
context["earlier_results"], newest first. The dispatcher then resolves a
request that points back at one of them:

  refers_back()       — "the/that/this … article/story/post/repo …"
  find_story_ref()    — the newest earlier result whose title mentions the
                        request's subject (Hacker News items preferred
                        when the request is for Hacker News)
  find_repo_ref()     — the one GitHub repo, linked by an earlier result,
                        whose name is the request's subject

Follow-ups with no tool word (PLAN_followups_and_history.md, Phase C,
2026-12-19): "Tell me more about the second one", "Summarize the top
comments on that story", "I want to know more about Google's Gemini
Helium". looks_like_reference() says whether a request might point back;
resolve_reference() picks the item (an ordinal of the latest results, a
title match, or the only result of the latest turn), and the Planner routes
to the tool that fits it.

Pure functions, no I/O.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from .mcp_server.news_pick import Story, same_story
from .mcp_server.search_format import strip_tracking_params
from .query_text import key_terms, mentions_subject, result_blocks, strip_request_framing, subject_terms

# The daily news brief lists up to 16 stories.
MAX_REFS_PER_TURN: int = 20
MAX_TITLE_CHARS: int = 200

_URL_LINE_RE = re.compile(r"^\s*\[(https?://[^\]\s]+)\]\s*$", re.MULTILINE)
_FETCH_TITLE_RE = re.compile(r"^Title:\s*(.+)$", re.MULTILINE)
_FETCH_SOURCE_RE = re.compile(r"^Source:\s*(https?://\S+)", re.MULTILINE)
_HN_ITEM_RE = re.compile(r"news\.ycombinator\.com/item\?id=(\d+)")
_HN_TITLE_RE = re.compile(r"^(?:Show|Ask|Launch|Tell)\s+HN\b", re.IGNORECASE)
_GITHUB_REPO_URL_RE = re.compile(
    r"^https?://(?:www\.)?github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/([A-Za-z0-9._-]+?)(?:\.git)?(?:[/?#].*)?$",
)
_GITHUB_NON_REPO_OWNERS = frozenset({
    "orgs", "users", "topics", "collections", "sponsors", "marketplace", "settings",
    "features", "about", "search", "trending", "explore", "login", "apps",
})

# A definite reference to one item: "the Skillworld Hacker News article",
# "that Chipotle story", "this repo".
_REFERS_BACK_RE = re.compile(
    r"\b(?:the|that|this)\s+(?:[\w.'’&+-]+\s+){0,6}?"
    r"(?:article|story|post|thread|piece|link|headline|item|submission|"
    r"repo|repository|project)\b(?!s)",
    re.IGNORECASE,
)


def _header_title_source(block: str) -> tuple[str, str]:
    header = block.lstrip().removeprefix("•").strip().split("\n", 1)[0]
    parts = header.split(" — ")
    title = parts[0].strip()
    source = parts[1].strip() if len(parts) > 1 else ""
    return title, source


# "453 points, 116 comments" in a Hacker News result (a follow-up button
# offers the comments only when there are some).
_COMMENT_COUNT_RE = re.compile(r"\b(\d+) comments?\b")


def extract_refs(tool_results: Iterable[Any]) -> list[dict[str, str]]:
    """
    References from one turn's tool results (ToolResult-like objects with
    tool_name, result, success): every "• title — source … [url]" block of
    a search list, and the "Title:/Source:" header of a fetched page. At
    most MAX_REFS_PER_TURN, de-duplicated by URL, in result order.
    """
    refs: list[dict[str, str]] = []
    seen: set[str] = set()

    def add(title: str, url: str, source: str, tool: str, comments: str = "") -> None:
        url = strip_tracking_params(url)
        if not url or url in seen or len(refs) >= MAX_REFS_PER_TURN:
            return
        seen.add(url)
        refs.append({
            "title":  title[:MAX_TITLE_CHARS],
            "url":    url,
            "source": source[:60],
            "tool":   tool,
            **({"comments": comments} if comments else {}),
        })

    for r in tool_results:
        if not getattr(r, "success", False):
            continue
        tool = str(getattr(r, "tool_name", "") or "")
        text = str(getattr(r, "result", "") or "")
        for block in result_blocks(text):
            url_match = _URL_LINE_RE.search(block)
            if url_match:
                title, source = _header_title_source(block)
                count = (
                    _COMMENT_COUNT_RE.search(block)
                    if tool.startswith("hacker_news") or source == "Hacker News" else None
                )
                add(title, url_match.group(1), source, tool, count.group(1) if count else "")
        fetched_title = _FETCH_TITLE_RE.search(text)
        fetched_url = _FETCH_SOURCE_RE.search(text)
        if fetched_title and fetched_url:
            add(fetched_title.group(1).strip(), fetched_url.group(1), "", tool)
    return refs


_FRESH_RE = re.compile(r"\b(?:latest|newest|recent|new|top|today's|breaking)\b", re.IGNORECASE)


def refers_back(instruction: str) -> bool:
    """Whether the request points at one particular item ("the … article",
    "that story", "this repo"), as opposed to asking for news or repos in
    general ("news about Tesla", "find repos for PDF parsing") or for
    something fresh ("the latest story on Tesla")."""
    return any(
        not _FRESH_RE.search(match.group(0))
        for match in _REFERS_BACK_RE.finditer(instruction or "")
    )


def hn_story_id(url: str) -> str | None:
    match = _HN_ITEM_RE.search(url or "")
    return match.group(1) if match else None


def is_hacker_news_ref(ref: dict[str, str]) -> bool:
    return (
        str(ref.get("tool", "")).startswith("hacker_news")
        or ref.get("source", "").lower() == "hacker news"
        or bool(_HN_TITLE_RE.match(ref.get("title", "")))
        or hn_story_id(ref.get("url", "")) is not None
    )


def github_repo_from_url(url: str) -> str | None:
    """"owner/repo" for a github.com repo URL (any deeper path), else None."""
    match = _GITHUB_REPO_URL_RE.match(url or "")
    if not match or match.group(1).lower() in _GITHUB_NON_REPO_OWNERS:
        return None
    return f"{match.group(1)}/{match.group(2)}"


def find_story_ref(
    refs: list[dict[str, str]], query: str, *, hacker_news: bool = False, quoted: bool = False,
) -> dict[str, str] | None:
    """
    The newest earlier result whose *title* mentions `query`'s subject
    (query_text.mentions_subject). With hacker_news=True, Hacker News items
    win over other matches. GitHub repo listings (github_search) are never
    stories. None when nothing matches or `query` is empty.

    quoted=True: `query` is a whole headline the user quoted, so a title
    must be the same story (news_pick.same_story: 3 title words and half
    the shorter title), not merely share one word. 2026-12-20: "Tell me
    more about this news story: "Novel Way to Slow AI Hacks…"" was pinned
    to the previous story, a Lord of the Rings game, on a single word.
    """
    if not query.strip():
        return None
    matches = [
        r for r in refs
        if not str(r.get("tool", "")).startswith("github")
        and (same_story(Story(r.get("title", ""), r.get("url", ""), ""), Story(query, "", ""))
             if quoted else mentions_subject(r.get("title", ""), query))
    ]
    if hacker_news:
        hn = [r for r in matches if is_hacker_news_ref(r)]
        if hn:
            return hn[0]
    return matches[0] if matches else None


def find_repo_ref(refs: list[dict[str, str]], name: str) -> str | None:
    """
    The one GitHub repo linked by an earlier result whose repo name is
    `name` (case-insensitive; spaces as hyphens). Several distinct repos
    with that name: the one a story or article linked to (not a GitHub
    search listing) wins if there is exactly one; otherwise None.
    """
    wanted = re.sub(r"\s+", "-", (name or "").strip().lower())
    if not wanted:
        return None
    linked: dict[str, bool] = {}   # repo -> came from a non-search result
    for ref in refs:
        repo = github_repo_from_url(ref.get("url", ""))
        if repo is None or repo.partition("/")[2].lower() != wanted:
            continue
        from_story = not str(ref.get("tool", "")).startswith("github_search")
        linked[repo] = linked.get(repo, False) or from_story
    if len(linked) == 1:
        return next(iter(linked))
    from_stories = [repo for repo, story in linked.items() if story]
    return from_stories[0] if len(from_stories) == 1 else None


# ── Follow-ups that point at an earlier result (Phase C of
#    PLAN_followups_and_history.md) ─────────────────────────────────────────

_ORDINAL_WORDS: dict[str, int] = {
    "first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4,
    "fifth": 5, "5th": 5, "sixth": 6, "6th": 6, "seventh": 7, "7th": 7, "eighth": 8, "8th": 8,
    "ninth": 9, "9th": 9, "tenth": 10, "10th": 10, "last": -1,
}
_ITEM_NOUN = (
    r"(?:one|story|article|post|item|headline|link|result|repo|repository|project|thread|"
    r"piece|entry|submission)"
)
# "the second one", "the 2nd story", "the last headline". The noun is
# required: "the first time", "a second opinion" aren't references.
_ORDINAL_RE = re.compile(
    r"\b(?P<ord>" + "|".join(_ORDINAL_WORDS) + r")\s+" + _ITEM_NOUN + r"\b(?!s)",
    re.IGNORECASE,
)
# "the first Hacker News story", "the second business headline": an ordinal
# within one section of the daily news brief (2026-12-20). Fixed section
# names only, so "the first Chipotle story" isn't one. The pattern is what
# the section's heading in the answer is matched with.
_SECTIONS: tuple[tuple[str, str], ...] = (
    (r"hacker\s*news|hn", r"hacker\s*news"),
    (r"us|u\.s\.|national", r"\bus\b|u\.s\.|top stories"),
    (r"world|international", r"world|international"),
    (r"local|state", r"local|\bstate\b"),
    (r"business|finance|financial", r"business|finance"),
    (r"tech|technology", r"tech"),
    (r"science", r"science"), (r"health", r"health"), (r"sports?", r"sport"),
    (r"entertainment", r"entertainment"), (r"politics|political", r"politic"),
    (r"video\s+games?|gaming|games?", r"gam(?:es?|ing)"), (r"crypto", r"crypto"),
)
_SECTION_ORDINAL_RE = re.compile(
    r"\b(?P<ord>" + "|".join(_ORDINAL_WORDS) + r")\s+(?P<section>"
    + "|".join(words for words, _ in _SECTIONS) + r")(?:\s+news)?\s+" + _ITEM_NOUN + r"\b(?!s)",
    re.IGNORECASE,
)
_HEADING_RE = re.compile(r"^\s*(?:#{1,6}\s+(?P<h>.+?)|\*\*(?P<b>[^*]+)\*\*:?)\s*$")
# "number 3", "no. 3", "#3", "item 2", "story 4".
_NUMBERED_RE = re.compile(
    r"(?:(?<!\w)#\s*|\bnumber\s+|\bno\.\s*|\b(?:item|story|result|headline|article|link)\s+)"
    r"(?P<n>10|[1-9])\b",
    re.IGNORECASE,
)
# "tell me more about X", "I want to know more about X", "more on X".
_MORE_ABOUT_RE = re.compile(
    r"\b(?:tell\s+me\s+(?:more\s+|a\s+bit\s+more\s+)?about|"
    r"(?:know|learn|hear|read|say)\s+(?:a\s+(?:bit|little)\s+)?more\s+(?:about|on)|"
    r"more\s+(?:details?\s+)?(?:about|on)|expand\s+on|go\s+deeper\s+(?:on|into)|"
    r"what(?:'s|\s+is)\s+the\s+(?:deal|story)\s+with)\s+(?P<x>.+)$",
    re.IGNORECASE,
)
_COMMENTS_RE = re.compile(
    r"\b(?:comments?|commenters?|discussion|replies|what\s+(?:did\s+)?people\s+(?:say|said|think))\b",
    re.IGNORECASE,
)
# Words that point or ask rather than name the item.
_REFERENCE_FILLER: frozenset[str] = frozenset({
    "one", "ones", "item", "items", "headline", "headlines", "link", "links", "result",
    "results", "piece", "entry", "submission", "thing", "comment", "comments", "commenters",
    "discussion", "replies", "people", "say", "said", "think", "summarize", "summarise",
    "summary", "tell", "know", "learn", "hear", "read", "open", "fetch", "details", "detail",
    "bit", "little", "deeper", "expand", "deal", "please", "first", "second", "third",
    "last", "next", "previous", "earlier", "above", "mentioned", "listed", "again",
})


def ordinal_index(instruction: str) -> int | None:
    """1-based position a request picks from a list ("the second one" → 2,
    "number 3" → 3), -1 for "the last one", None when it names none."""
    text = instruction or ""
    match = _ORDINAL_RE.search(text)
    if match:
        return _ORDINAL_WORDS[match.group("ord").lower()]
    match = _NUMBERED_RE.search(text)
    return int(match.group("n")) if match else None


def section_ordinal(instruction: str) -> tuple[int, str] | None:
    """"the first Hacker News story" → (1, heading pattern); None when the
    request doesn't pick from a named section."""
    match = _SECTION_ORDINAL_RE.search(instruction or "")
    if not match:
        return None
    heading = next(
        heading for words, heading in _SECTIONS
        if re.fullmatch(words, match.group("section"), re.IGNORECASE)
    )
    return _ORDINAL_WORDS[match.group("ord").lower()], heading


def _section_answer(answer: str, heading: str) -> str | None:
    """The part of an answer under the first heading that matches."""
    part: list[str] | None = None
    for line in (answer or "").splitlines():
        found = _HEADING_RE.match(line)
        if found:
            if part is not None:
                break
            if re.search(heading, found.group("h") or found.group("b"), re.IGNORECASE):
                part = []
        elif part is not None:
            part.append(line)
    return None if part is None else "\n".join(part)


def answer_has_section(answer: str, heading: str) -> bool:
    """Whether the answer has a heading matching `heading` (a section_ordinal
    pattern)."""
    return _section_answer(answer, heading) is not None


def looks_like_reference(instruction: str) -> bool:
    """Whether a request might point at an earlier result: an ordinal, a
    definite "that/the … story/article/repo", "tell me more about X" or a
    question about the comments. Cheap; decides whether the controller
    reads the conversation's earlier results before routing."""
    text = instruction or ""
    return bool(
        ordinal_index(text) is not None
        or section_ordinal(text) is not None
        or refers_back(text)
        or _MORE_ABOUT_RE.search(text)
        or _COMMENTS_RE.search(text)
    )


_EXACT_FOLLOW_UP_RE = re.compile(
    r"^\s*(?:tell me more about|summarize the comments on)\s+(.+?)\s*$", re.IGNORECASE | re.DOTALL,
)


def exact_title_ref(refs: list[dict[str, str]], instruction: str) -> dict[str, str] | None:
    """The earlier result whose whole title follows "Tell me more about" or
    "Summarize the comments on": what a follow-up button sends
    (suggestions.py). The title may hold any routing word ("Tell HN: …",
    "… California Highway Patrol …"), so this is checked before keywords."""
    match = _EXACT_FOLLOW_UP_RE.match(instruction or "")
    if match is None:
        return None
    named = " ".join(match.group(1).split()).lower()
    if len(named.split()) < 3:
        return None
    return next((r for r in refs if " ".join(r.get("title", "").split()).lower() == named), None)


_POINTER_WORDS: frozenset[str] = frozenset({
    "it", "that", "this", "them", "those", "these", "they", "the", "both", "two", "three",
})


def points_back(instruction: str) -> bool:
    """Whether a request points back without naming its subject: an
    ordinal ("the second one"), a definite "that story" or "tell me more
    about it/that/those". Narrower than looks_like_reference(): "I want to
    know more about Google's Gemini Helium" names a new subject, so it
    doesn't count. Decides the prompt's [FOLLOW-UP] note (§3.7f)."""
    text = instruction or ""
    if ordinal_index(text) is not None or section_ordinal(text) is not None or refers_back(text):
        return True
    match = _MORE_ABOUT_RE.search(text)
    if not match:
        return False
    words = re.findall(r"[\w'’]+", match.group("x").lower())
    return bool(words) and all(w in _POINTER_WORDS or w in _REFERENCE_FILLER for w in words)


def _naming_terms(text: str) -> list[str]:
    """The words of `text` that could name an item: key terms (names)
    when there are any, else subject terms; request wording and reference
    words dropped. The first word is lowercased first, so a sentence's
    opening verb ("Summarize") isn't taken for a name."""
    cleaned = strip_request_framing(text or "").strip(" ?.!,")
    if cleaned:
        cleaned = cleaned[0].lower() + cleaned[1:]
    keep = lambda terms: [t for t in terms if t.lower().strip("'’") not in _REFERENCE_FILLER]
    return keep(key_terms(cleaned)) or keep(subject_terms(cleaned))


def find_title_ref(refs: list[dict[str, str]], text: str) -> dict[str, str] | None:
    """The first ref (callers pass the latest results first) whose title
    matches every naming term of `text` ("Google's Gemini Helium" →
    "Google drops AI version numbers, announces Gemini Helium …"). None
    when `text` names nothing or nothing matches."""
    terms = _naming_terms(text)
    if not terms:
        return None
    for ref in refs:
        title = ref.get("title", "")
        if all(mentions_subject(title, term) for term in terms):
            return ref
    return None


# Top-level list items of an answer: "* …", "- …", "• …", "1. …" with at
# most three spaces of indent (nested source/detail bullets are deeper).
_ANSWER_ITEM_RE = re.compile(r"^ {0,3}(?:[*\-•]|\d{1,2}[.)])\s+(.+)$", re.MULTILINE)
_TITLE_SOURCE_SUFFIX_RE = re.compile(r"\s+[-–—|]\s+[^-–—|]{1,40}$")
# Share of a title's words an answer item must mention to count as that
# result. On the 2026-12-19 answers, bullets scored 0.4–0.8 against their own
# article (the Cash App bullet 0.42 against NBC's long title); theme bullets
# ("Anthropic (ANT) Surge", drawn from live-coverage pages) scored at most
# 0.15 against any result.
_ITEM_MATCH_SHARE: float = 0.4


def answer_items(answer: str) -> list[str]:
    """The answer's top-level list items, in order."""
    return [m.group(1).strip() for m in _ANSWER_ITEM_RE.finditer(answer or "")]


def _item_ref(item: str, refs: list[dict[str, str]]) -> dict[str, str] | None:
    """The one result an answer item is about: the best share of the
    title's words the item mentions, at least _ITEM_MATCH_SHARE, and better
    than every other result's."""
    scored: list[tuple[float, int]] = []
    for i, ref in enumerate(refs):
        title = _TITLE_SOURCE_SUFFIX_RE.sub("", ref.get("title", ""))
        terms = [t for t in subject_terms(title) if len(t) > 2 or t.isupper()]
        if not terms:
            continue
        share = sum(mentions_subject(item, t) for t in terms) / len(terms)
        scored.append((share, i))
    scored.sort(reverse=True)
    if not scored or scored[0][0] < _ITEM_MATCH_SHARE:
        return None
    if len(scored) > 1 and scored[1][0] >= scored[0][0]:
        return None
    return refs[scored[0][1]]


def _ordinal_ref(index: int, refs: list[dict[str, str]], answer: str | None) -> dict[str, str] | None:
    """The result at an ordinal position as the user saw it. With the
    answer text, the position is the answer's own list: on 2026-12-19 the
    results came back in one order and the answer grouped them by theme,
    so "the second one" was the Cash App bullet, not the second result.
    That item must match one result clearly (_item_ref); otherwise None,
    and the reply is left to the model, which has the answer in its
    history. Without the answer text (None), the results' own order."""
    if answer is None:
        items: list = refs
    else:
        items = answer_items(answer)
    if not items:
        return None
    if index == -1:
        picked = items[-1]
    elif index <= len(items):
        picked = items[index - 1]
    else:
        return None
    return picked if answer is None else _item_ref(picked, refs)


def resolve_reference(
    instruction: str,
    last_refs:   list[dict[str, str]],
    earlier_refs: list[dict[str, str]],
    last_answer: str | None = None,
    *,
    list_refs:   list[dict[str, str]] | None = None,
    list_answer: str | None = None,
) -> dict[str, str] | None:
    """
    The earlier result a follow-up points at, or None.

      - an ordinal picks from the newest answer that listed several results
        (`list_refs`/`list_answer`; the latest ones when not given), counted
        in the answer's list as shown and matched to a result (see
        _ordinal_ref), or in result order when the answer text isn't given:
        "the second one", "number 3", "the last one"; with a section named
        ("the first Hacker News story"), in that section of the answer;
      - "tell me more about X" picks the result whose title matches X, the
        latest turn's first;
      - "that story", "the comments": a named item ("that Chipotle story")
        by title; with no name, the latest turn's result when it had
        exactly one.
    """
    text = instruction or ""
    in_section = section_ordinal(text)
    if in_section is not None:
        refs, answer = (list_refs, list_answer) if list_refs else (last_refs, last_answer)
        part = _section_answer(answer or "", in_section[1])
        if refs and part is not None:
            return _ordinal_ref(in_section[0], refs, part)
        # No such section: "the first Hacker News story" after a plain list
        # of Hacker News stories counts that list.
        if refs and in_section[1] == _SECTIONS[0][1] and all(is_hacker_news_ref(r) for r in refs):
            return _ordinal_ref(in_section[0], refs, answer)
        return None
    index = ordinal_index(text)
    if index is not None:
        refs, answer = (list_refs, list_answer) if list_refs else (last_refs, last_answer)
        return _ordinal_ref(index, refs, answer) if refs else None
    more = _MORE_ABOUT_RE.search(text)
    if more:
        subject = more.group("x")
        if not _naming_terms(subject):   # "about that", "about this story"
            return last_refs[0] if len(last_refs) == 1 else None
        return find_title_ref(last_refs, subject) or find_title_ref(earlier_refs, subject)
    if refers_back(text) or _COMMENTS_RE.search(text):
        if _naming_terms(text):
            return find_title_ref(last_refs, text) or find_title_ref(earlier_refs, text)
        return last_refs[0] if len(last_refs) == 1 else None
    return None

