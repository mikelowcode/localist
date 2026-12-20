"""
Localist MCP Server — news_digest: the pooled daily news brief
=================================================================
PLAN_news_brief_and_followups.md, Phase B (2026-12-20). "Daily news brief"
in chat used to be one NewsAPI call. This pools several sources in parallel
and picks about 16 stories in fixed sections:

  US (or the saved home country)   Brave News + NewsAPI top headlines
  World                            Brave News; NewsAPI world outlets if it fails
  The saved state                  Brave News + NewsAPI; the title must name it
    (another country: the saved area)
  The 3 saved topics               NewsAPI categories, or Brave for topics it
    (Business and Technology         has no category for
    when none are saved)
  Hacker News                      the current front page, via Algolia

NewsAPI's free plan is about a day behind, so Brave comes first where both
have the subject, and every story shows its age. The settings are the Live
Feed brief's own (news_brief.NEWS_TOPIC_POOL), so the two agree. One failed
source never fails the brief; it is named in the result. No inference.

Cached in memory for 30 minutes, only when every source answered. Keys are
read on every call, like the other tools here: NEWSAPI_API_KEY,
BRAVE_API_KEY (both optional; Hacker News needs none).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import re
import time
from typing import Any

import httpx

from ..news_brief import NEWS_TOPIC_LABELS, NEWS_TOPIC_POOL, not_a_state_message, us_state
from . import news_pick
from .news_pick import Story

logger = logging.getLogger(__name__)

_NEWSAPI_BASE: str = "https://newsapi.org/v2/"
_BRAVE_NEWS_ENDPOINT: str = "https://api.search.brave.com/res/v1/news/search"
_HN_FRONT_PAGE: str = "https://hn.algolia.com/api/v1/search"
_WORLD_SOURCES: str = "bbc-news,reuters,associated-press,al-jazeera-english"
_DEFAULT_TOPICS: tuple[str, ...] = ("finance", "technology")
_TOPIC_QUERIES: dict[str, str] = {
    "video_games": "video games news", "politics": "politics news", "crypto": "cryptocurrency news",
}
_CACHE_SECONDS: int = 30 * 60
_TIMEOUT: float = 8
# Slot 5 holds 6,000 characters; the rest is the tool header and this
# module's own note. Summaries are shortened until the brief fits, so the
# last section is never cut off.
_MAX_CHARS: int = 5500
_SUMMARY_STEPS: tuple[int, ...] = (160, 120, 80, 40, 0)

_NOTE: str = (
    "Stories for the user's daily news brief, already chosen. Cover every section below in this "
    "order under its own heading, with one short bullet per story: what happened, then the outlet "
    "and the age as listed, in brackets. Don't write links; the app shows them. Don't call a story "
    "\"breaking\" or \"right now\"."
)

_cache: dict[tuple, tuple[float, dict[str, Any]]] = {}


class SourceError(Exception):
    """A source that couldn't be used; the message is shown to the user."""


def _key(name: str, label: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise SourceError(f"{label} has no API key saved")
    return value


async def _newsapi(client: httpx.AsyncClient, endpoint: str, **params: Any) -> list[Story]:
    key = _key("NEWSAPI_API_KEY", "NewsAPI")
    try:
        data = (await client.get(_NEWSAPI_BASE + endpoint, headers={"X-Api-Key": key}, params=params)).json()
    except Exception as exc:
        raise SourceError(f"NewsAPI failed ({type(exc).__name__})") from exc
    if data.get("status") != "ok":
        raise SourceError(f"NewsAPI failed ({data.get('code') or 'error'})")
    stories = (
        news_pick.make_story(
            a.get("title"), a.get("url"), a.get("description"), a.get("publishedAt"),
            (a.get("source") or {}).get("name") or "",
            suffix_is_outlet=endpoint == "top-headlines" and "sources" not in params,
        )
        for a in data.get("articles") or []
    )
    return [s for s in stories if s is not None]


async def _brave(
    client: httpx.AsyncClient, retry_lock: asyncio.Lock, query: str, country: str | None = None,
) -> list[Story]:
    headers = {
        "X-Subscription-Token": _key("BRAVE_API_KEY", "Brave News"), "Accept": "application/json",
    }
    params: dict[str, Any] = {"q": query, "count": 15, "freshness": "pd"}
    if country:
        params["country"] = country
    try:
        resp = await client.get(_BRAVE_NEWS_ENDPOINT, headers=headers, params=params)
        if resp.status_code == 429:
            # Some Brave plans allow one request a second: retry in turn.
            async with retry_lock:
                await asyncio.sleep(1.1)
                resp = await client.get(_BRAVE_NEWS_ENDPOINT, headers=headers, params=params)
        resp.raise_for_status()
        results = resp.json().get("results") or []
    except httpx.HTTPStatusError as exc:
        raise SourceError(f"Brave News failed (HTTP {exc.response.status_code})") from exc
    except Exception as exc:
        raise SourceError(f"Brave News failed ({type(exc).__name__})") from exc
    stories = (
        news_pick.make_story(r.get("title"), r.get("url"), r.get("description"), r.get("page_age"))
        for r in results
    )
    return [s for s in stories if s is not None]


async def _hacker_news(client: httpx.AsyncClient) -> list[Story]:
    try:
        resp = await client.get(_HN_FRONT_PAGE, params={"tags": "front_page", "hitsPerPage": 20})
        resp.raise_for_status()
        hits = resp.json().get("hits") or []
    except Exception as exc:
        raise SourceError(f"Hacker News failed ({type(exc).__name__})") from exc
    hits.sort(key=lambda h: h.get("points") or 0, reverse=True)
    out: list[Story] = []
    for h in hits:
        title = news_pick.clean_text(h.get("title"))
        if not title:
            continue
        out.append(Story(
            title     = title,
            url       = h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID')}",
            source    = "Hacker News",
            summary   = f"{h.get('points') or 0} points, {h.get('num_comments') or 0} comments",
            published = news_pick.parse_time(h.get("created_at")),
        ))
    return out


def _names_place(story: Story, place: str) -> bool:
    """The state (or area) is in the title, as a name. "Virginia" doesn't
    count in "West Virginia"."""
    if not place:
        return False
    name = place[0].upper() + place[1:]
    return bool(re.search(
        rf"(?<!West )(?<!WEST )\b(?:{re.escape(name)}|{re.escape(name.upper())})\b", story.title,
    ))


async def _gather(
    country: str, local_query: str, topics: list[str], now: dt.datetime,
) -> tuple[list[tuple[str, list[Story]]], list[str]]:
    """The chosen stories by section, and the sources that failed."""
    lock = asyncio.Lock()
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        jobs: dict[str, Any] = {
            "home_brave": _brave(client, lock, "US news" if country == "us" else "top news", country),
            "home_newsapi": _newsapi(client, "top-headlines", country=country, pageSize=20),
            "world": _brave(client, lock, "world news"),
            "hn": _hacker_news(client),
        }
        if local_query:
            kind = "state" if country == "us" else "local"
            jobs["local_brave"] = _brave(client, lock, f"{local_query} {kind} news", country)
            jobs["local_newsapi"] = _newsapi(
                client, "everything", qInTitle=local_query, sortBy="publishedAt", language="en", pageSize=20,
            )
        for topic in topics:
            if topic in _TOPIC_QUERIES:
                jobs[f"topic_{topic}"] = _brave(client, lock, _TOPIC_QUERIES[topic])
            else:
                jobs[f"topic_{topic}"] = _newsapi(
                    client, "top-headlines", country="us", pageSize=10, **NEWS_TOPIC_POOL[topic]["params"],
                )
        answers = await asyncio.gather(*jobs.values(), return_exceptions=True)
        found: dict[str, list[Story]] = {}
        errors: dict[str, str] = {}
        for name, answer in zip(jobs, answers):
            if isinstance(answer, BaseException):
                errors[name] = str(answer) if isinstance(answer, SourceError) else "a news source failed"
                logger.warning("news_digest: %s failed — %s", name, answer)
                answer = []
            found[name] = answer

        # NewsAPI stands in where Brave is the only source.
        backups: dict[str, Any] = {}
        if not found["world"]:
            backups["world"] = _newsapi(client, "top-headlines", sources=_WORLD_SOURCES, pageSize=20)
        for topic in topics:
            if topic in _TOPIC_QUERIES and not found[f"topic_{topic}"]:
                backups[f"topic_{topic}"] = _newsapi(
                    client, "everything", sortBy="publishedAt", language="en", pageSize=20,
                    **NEWS_TOPIC_POOL[topic]["params"],
                )
        for name, answer in zip(backups, await asyncio.gather(*backups.values(), return_exceptions=True)):
            if isinstance(answer, BaseException):
                errors.setdefault(name, str(answer) if isinstance(answer, SourceError) else "a news source failed")
            else:
                found[name] = answer

    taken: list[Story] = []
    sections: list[tuple[str, list[Story]]] = []

    def add(label: str, stories: list[Story], count: int, **options: Any) -> None:
        chosen = news_pick.pick(stories, count, now=now, taken=taken, **options)
        taken.extend(chosen)
        sections.append((label, chosen))

    add("US" if country == "us" else f"Top stories ({country.upper()})",
        news_pick.interleave(found["home_brave"], found["home_newsapi"]), 3, prefer_general_news=True)
    add("World", found["world"], 3, prefer_general_news=True)
    if local_query:
        local = [
            s for s in found["local_brave"] + found["local_newsapi"]   # Brave has the local papers
            if _names_place(s, local_query)
        ]
        if country == "us":
            add(f"State ({local_query})", local, 3)
        else:
            add(f"Local ({local_query})", local, 2, max_age_hours=72)
    for topic in topics:
        add("Business" if topic == "finance" else NEWS_TOPIC_LABELS[topic], found[f"topic_{topic}"], 2)
    add("Hacker News", found["hn"], 2, max_age_hours=None, any_page=True)
    return sections, list(dict.fromkeys(errors.values()))


def _render(
    sections: list[tuple[str, list[Story]]], failed: list[str], notes: list[str], now: dt.datetime,
) -> str:
    def build(budget: int) -> str:
        blocks = [_NOTE]
        if failed:
            blocks.append("Tell the user these sources couldn't be used: " + "; ".join(failed) + ".")
        blocks += [f"Tell the user, after the stories: {note}." for note in notes]
        for label, stories in sections:
            blocks.append(f"## {label}" if stories else f"## {label}\nNo recent stories found; say so.")
            for s in (news_pick.shorten(s, budget) for s in stories):
                lines = [f"• {s.title} — {s.source} — {news_pick.age_text(s.published, now)}"]
                if s.summary:
                    lines.append(f"  {s.summary}")
                blocks.append("\n".join([*lines, f"  [{s.url}]"]))
        return "\n\n".join(blocks)

    text = ""
    for budget in _SUMMARY_STEPS:
        text = build(budget)
        if len(text) <= _MAX_CHARS:
            break
    return text


async def news_digest(
    country:     str = "us",
    local_query: str = "",
    topics:      list[str] | None = None,
    refresh:     bool = False,
) -> dict[str, Any]:
    """
    The daily news brief. `topics` are news_brief.NEWS_TOPIC_POOL keys;
    unknown ones are ignored, and none means Business and Technology.
    Returns {result_text, story_count, sections: {label: count}, failed,
    cached, is_miss}; is_miss when not one story was found. Never raises for
    a source failure.
    """
    country = (country or "us").strip().lower()
    local_query = (local_query or "").strip()
    notes: list[str] = []
    if country == "us" and local_query:
        state = us_state(local_query)
        if state is None:
            notes.append(not_a_state_message(local_query))
        local_query = state or ""
    wanted = [t for t in dict.fromkeys(topics or []) if t in NEWS_TOPIC_POOL] or list(_DEFAULT_TOPICS)
    cache_key = (country, local_query.lower(), tuple(wanted))
    now = dt.datetime.now(dt.timezone.utc)

    hit = _cache.get(cache_key)
    cached = hit is not None and not refresh and time.monotonic() - hit[0] < _CACHE_SECONDS
    if cached:
        sections, failed = hit[1]["sections"], []
    else:
        sections, failed = await _gather(country, local_query, wanted, now)
        if not failed and all(stories for _, stories in sections[:2]):
            _cache.clear()
            _cache[cache_key] = (time.monotonic(), {"sections": sections})

    count = sum(len(stories) for _, stories in sections)
    text = _render(sections, failed, notes, now) if count else ""
    logger.info(
        "news_digest: stories=%d sections=%s failed=%s cached=%s result_chars=%d.",
        count, {label: len(s) for label, s in sections}, failed, cached, len(text),
    )
    return {
        "result_text": text,
        "story_count": count,
        "sections":    {label: len(stories) for label, stories in sections},
        "failed":      failed,
        "cached":      cached,
        "is_miss":     count == 0,
    }
