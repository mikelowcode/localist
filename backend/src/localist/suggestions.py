"""
Follow-up buttons under a reply (PLAN_news_brief_and_followups.md, Phase C,
2026-12-20).

The model already ends replies with "you can ask me to search for
"Netanyahu protests"", but its wording isn't safe to send as is: "Netanyahu
protests" alone runs no tool, and "provide the remaining 3 items" asks for
something Localist can't do. So buttons are built here, from what the tools
returned and from a quoted search the reply offers, and each is kept only
when the planner would send it to the tool it names (Planner.preview_route).
No inference.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Iterable

from .mcp_server.news_pick import is_section_page
from .result_refs import github_repo_from_url, is_hacker_news_ref

MAX_SUGGESTIONS: int = 3
DAILY_BRIEF: str = "Daily news brief"

_LABEL_CHARS: int = 60
_TITLE_CHARS: int = 120

# Outlets whose articles Localist can't open (timeouts, 403s, paywalls): a
# "Tell me more" button for one would only fail.
_UNREADABLE_HOSTS: tuple[str, ...] = (
    "washingtonpost.com", "axios.com", "wsj.com", "ft.com", "nytimes.com", "bloomberg.com",
    "economist.com", "reuters.com",
)

_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_QUOTED_RE = re.compile(r"[“\"]([^“”\"]{3,100})[”\"]")
_OFFERS_SEARCH_RE = re.compile(r"\bsearch(?:\s+the\s+web|\s+online)?\s+for\s+[“\"]", re.IGNORECASE)
_SEARCH_COMMAND_RE = re.compile(
    r"^(?:do\s+a\s+web\s+search|search(?:\s+(?P<site>hacker\s+news|wikipedia)|\s+the\s+web|\s+online)?)"
    r"\s+for\s+(?P<topic>.+)$",
    re.IGNORECASE,
)
_PLACEHOLDER_RE = re.compile(r"[<>\[\]{}]|^(?:the\s+)?(?:topic|name|title)$", re.IGNORECASE)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0].rstrip(" ,.;:-–—")


def _label(text: str) -> str:
    clipped = _clip(text, _LABEL_CHARS)
    return clipped if clipped == text else clipped + "…"


def _readable(url: str) -> bool:
    host = re.sub(r"^https?://(?:www\.)?", "", url).split("/", 1)[0].lower()
    return not any(host == h or host.endswith("." + h) for h in _UNREADABLE_HOSTS)


def offered_searches(answer: str) -> list[tuple[str, str]]:
    """(instruction, tool) for each quoted search the reply offers.

      'ask me to search for "Netanyahu protests" or "Eisenkot election"' -> two web searches
      'you can ask me to "search for TrueSkill\\'s ranking system."'      -> one
      'ask me to "provide the remaining 3 items"'                        -> none
    """
    found: list[tuple[str, str]] = []
    for sentence in _SENTENCE_RE.split(answer or ""):
        offers = bool(_OFFERS_SEARCH_RE.search(sentence))
        for quoted in _QUOTED_RE.findall(sentence):
            command = _SEARCH_COMMAND_RE.match(quoted.strip())
            if command is None and not offers:
                continue
            topic = (command.group("topic") if command else quoted).strip(" .,;:!?'’")
            site = re.sub(r"\s+", " ", (command.group("site") or "").lower()) if command else ""
            if len(topic) < 3 or _PLACEHOLDER_RE.search(topic):
                continue
            if site == "hacker news":
                found.append((f"Search Hacker News for {topic}", "hacker_news_search"))
            elif site == "wikipedia":
                found.append((f"Search Wikipedia for {topic}", "wikipedia_search"))
            else:
                found.append((f"Do a web search for {topic}", "web_search"))
    return found


def build_suggestions(
    *,
    instruction: str,
    answer:      str,
    tools:       Iterable[str],
    refs:        list[dict[str, str]],
    daily_brief: bool,
    earlier_ref: dict[str, str] | None,
    fetch_failed: bool,
    preview:     Callable[[str], Any],
    github_repo: str | None = None,
) -> list[dict[str, str]]:
    """
    Up to MAX_SUGGESTIONS {"label", "instruction"} for one reply, best first.

    refs         : this turn's tool results (result_refs.extract_refs).
    earlier_ref  : the earlier story this turn was about, if any.
    fetch_failed : that story's page couldn't be read.
    github_repo  : the repo a GitHub tool confirmed this turn; an exact
                   lookup ("repo:owner/name") leaves no refs.
    preview      : instruction -> the plan it would get (tools_to_call,
                   earlier_ref), or None.
    """
    tools = set(tools)
    chosen: list[dict[str, str]] = []
    seen: set[str] = {instruction.strip().lower()}

    def add(text: str, tool: str, ref: dict[str, str] | None = None, label: str | None = None) -> bool:
        if text.lower() in seen:
            return False
        plan = preview(text)
        if plan is None or tool not in plan.tools_to_call:
            return False
        if ref is not None and (plan.earlier_ref or {}).get("url") != ref["url"]:
            return False
        seen.add(text.lower())
        chosen.append({"label": _label(label or text), "instruction": text})
        return True

    news = "news_search" in tools
    offer_brief = news and not daily_brief
    room = MAX_SUGGESTIONS - (1 if offer_brief else 0)

    # The page couldn't be read: look for the story elsewhere.
    if fetch_failed and earlier_ref and earlier_ref.get("title"):
        add(f"Do a web search for {_clip(earlier_ref['title'], _TITLE_CHARS)}", "web_search",
            label=f"Search the web: {earlier_ref['title']}")

    for text, tool in offered_searches(answer):
        add(text, tool)

    # One result means the reply was already about that story.
    if len(refs) >= 2:
        hacker_news = [r for r in refs if is_hacker_news_ref(r)]
        stories = [
            r for r in refs
            if news and r not in hacker_news and _readable(r["url"]) and not github_repo_from_url(r["url"])
            # A site's home or section page ("NBC News - Breaking Headlines")
            # isn't a story to tell more about.
            and not is_section_page(r["url"])
        ]
        discussed = [r for r in hacker_news if (r.get("comments") or "0") != "0"]
        # The brief spans subjects: one story and one discussion before a
        # second story. The second comes from another outlet.
        story_budget, comment_budget = (1, 1) if discussed else (2, 0)
        if not stories:
            comment_budget = 2
        used_sources: set[str] = set()
        for group, budget, verb, tool in (
            (stories, story_budget, "Tell me more about", "url_fetch"),
            (discussed, comment_budget, "Summarize the comments on", "hacker_news_search"),
        ):
            for ref in group:
                if budget <= 0 or len(chosen) >= room:
                    break
                if tool == "url_fetch" and ref.get("source") in used_sources:
                    continue
                if add(f"{verb} {ref['title']}", tool, ref):
                    used_sources.add(ref.get("source", ""))
                    budget -= 1

    if tools & {"github_search", "hacker_news_search"} and "github_read" not in tools:
        repo = github_repo or next((r for r in map(lambda ref: github_repo_from_url(ref["url"]), refs) if r), None)
        if repo and len(chosen) < room:
            add(f"Summarize the README of {repo}", "github_read")

    chosen = chosen[:room]
    if offer_brief:
        add(DAILY_BRIEF, "news_search")
    return chosen
