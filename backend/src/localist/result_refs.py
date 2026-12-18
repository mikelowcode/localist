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

Pure functions, no I/O.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from .query_text import mentions_subject, result_blocks

MAX_REFS_PER_TURN: int = 12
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


def extract_refs(tool_results: Iterable[Any]) -> list[dict[str, str]]:
    """
    References from one turn's tool results (ToolResult-like objects with
    tool_name, result, success): every "• title — source … [url]" block of
    a search list, and the "Title:/Source:" header of a fetched page. At
    most MAX_REFS_PER_TURN, de-duplicated by URL, in result order.
    """
    refs: list[dict[str, str]] = []
    seen: set[str] = set()

    def add(title: str, url: str, source: str, tool: str) -> None:
        if not url or url in seen or len(refs) >= MAX_REFS_PER_TURN:
            return
        seen.add(url)
        refs.append({
            "title":  title[:MAX_TITLE_CHARS],
            "url":    url,
            "source": source[:60],
            "tool":   tool,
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
                add(title, url_match.group(1), source, tool)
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
    refs: list[dict[str, str]], query: str, *, hacker_news: bool = False,
) -> dict[str, str] | None:
    """
    The newest earlier result whose *title* mentions `query`'s subject
    (query_text.mentions_subject). With hacker_news=True, Hacker News items
    win over other matches. GitHub repo listings (github_search) are never
    stories. None when nothing matches or `query` is empty.
    """
    if not query.strip():
        return None
    matches = [
        r for r in refs
        if not str(r.get("tool", "")).startswith("github")
        and mentions_subject(r.get("title", ""), query)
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
