"""
Choosing and cleaning news stories (PLAN_news_brief_and_followups.md, Phase B).

Shared by the daily news brief (news_digest.py) and top headlines
(news_search.py). On 2026-12-20 a page of 5 top headlines held a swimming
record and a wallpaper download, so stories are now picked from a larger
pool: section pages and repeats are dropped, filler is used only when a
section has nothing else, and no outlet fills the list. Pure, no I/O, no
inference.
"""

from __future__ import annotations

import datetime as dt
import html
import re
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from ..news_targets import _OUTLET_ROWS
from .search_format import derive_source_from_url, strip_tracking_params


@dataclass(frozen=True)
class Story:
    title:     str
    url:       str
    source:    str
    summary:   str = ""
    published: dt.datetime | None = None   # UTC


# Outlet names by domain. Yahoo republishes other outlets' stories.
_OUTLET_NAMES: dict[str, str] = {
    domain: name
    for _, name, domains, _ in _OUTLET_ROWS
    for domain in domains.split(",")
    if domain != "yahoo.com"
}
_OUTLET_NAMES.update({
    "pbs.org": "PBS", "latimes.com": "Los Angeles Times", "euronews.com": "Euronews",
    "abc.net.au": "ABC News (Australia)", "dw.com": "DW", "france24.com": "France 24",
})
# Entertainment, sport and phone sites are outlets too, but not where the US
# and World sections should look first.
_NOT_GENERAL_NEWS: frozenset[str] = frozenset({
    "variety.com", "espn.com", "cbssports.com", "macrumors.com", "9to5mac.com",
    "techradar.com", "engadget.com", "gizmodo.com", "zdnet.com", "venturebeat.com",
})

# A live blog's page has almost no text to read later ("tell me more" got 7
# words), so it ranks with filler.
_LIVE_BLOG_RE = re.compile(r"/live(?:blog)?s?/|\blive(?: updates)?:", re.IGNORECASE)

# Filler: lists, shopping, schedules, opinion, job ads. Used only when a
# section would otherwise be empty.
_FILLER_RE = re.compile(
    r"\b(?:best|top \d+|\d+ (?:great|best|things|ways|movies|shows|smart|reasons|options)|wallpapers?|"
    r"schedule|episode|giveaway|deals?|% off|quiz|crossword|wordle|horoscope|how to|recap|preview|"
    r"hiring|jobs|freebies|in review|essay|opinion|column|newsletter|podcast)\b",
    re.IGNORECASE,
)
_JUNK_TITLE_RE = re.compile(r"^(?:\[removed\]|subscribe to read|just a moment.*|access denied)$", re.IGNORECASE)
_JUNK_SUMMARY_RE = re.compile(
    r"your browser|entering your email|click(?:ing)? the subscribe|enable javascript|cookies|all newsletters", re.IGNORECASE,
)
_TAG_RE = re.compile(r"<[^>]+>")
_EMOJI_RE = re.compile(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")
_SUFFIX_RE = re.compile(r"^(.{15,}?)\s+[-–—|]\s+([^|]{2,40})$")


def clean_text(text: str | None) -> str:
    """Plain one-line text. " — " becomes " - ": the result format uses the
    long dash between title, outlet and age."""
    text = html.unescape(_TAG_RE.sub(" ", text or ""))
    text = _EMOJI_RE.sub("", text).replace("\ufeff", "").replace(" — ", " - ")
    return re.sub(r"\s+", " ", text).strip()


def outlet_name(url: str, fallback: str = "") -> str:
    host = derive_source_from_url(url).lower()
    for domain, name in _OUTLET_NAMES.items():
        if host == domain or host.endswith("." + domain):
            return name
    return fallback or host


def parse_time(value: str | None) -> dt.datetime | None:
    """An ISO time as UTC; None when missing or unreadable."""
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=dt.timezone.utc) if parsed.tzinfo is None else parsed.astimezone(dt.timezone.utc)


def age_hours(published: dt.datetime | None, now: dt.datetime) -> float | None:
    return None if published is None else max(0.0, (now - published).total_seconds() / 3600)


def age_text(published: dt.datetime | None, now: dt.datetime) -> str:
    hours = age_hours(published, now)
    if hours is None:
        return "time unknown"
    if hours < 1:
        return "under an hour ago"
    if hours < 36:
        n = round(hours)
        return f"{n} hour{'' if n == 1 else 's'} ago"
    return f"{round(hours / 24)} days ago"


def make_story(
    title: str | None, url: str | None, summary: str | None = "",
    published: str | None = None, source: str = "", *, suffix_is_outlet: bool = False,
) -> Story | None:
    """A cleaned story, or None when it has no usable title or link.
    suffix_is_outlet: NewsAPI's top headlines end in " - Outlet"."""
    title, url = clean_text(title), strip_tracking_params(html.unescape((url or "").strip()))
    if not title or not url.startswith(("http://", "https://")) or _JUNK_TITLE_RE.match(title):
        return None
    if (urlsplit(url).hostname or "") == "news.google.com":   # a redirect page, can't be read later
        return None
    name = outlet_name(url, clean_text(source))
    head, _, tail = title.partition(" | ")
    if tail and len(head) >= 25:
        title = head.strip()
    match = _SUFFIX_RE.match(title)
    if match:
        suffix = re.sub(r"\W", "", match.group(2)).lower()
        known = re.sub(r"\W", "", name + derive_source_from_url(url)).lower()
        if suffix_is_outlet or (suffix and suffix in known):
            title = match.group(1).strip()
    summary = clean_text(summary)
    if _JUNK_SUMMARY_RE.search(summary) or summary.lower() == title.lower():
        summary = ""
    return Story(title, url, name, summary, parse_time(published))


def is_section_page(url: str) -> bool:
    """A home or section page ("/", "/world/", "/nfl") rather than a story:
    story links end in a number, an id or a few hyphenated words."""
    parts = [p for p in urlsplit(url).path.split("/") if p]
    if not parts:
        return True
    last = parts[-1]
    return not re.search(r"\d", last) and len(re.split(r"[-_]", last)) < 3


_STOP: frozenset[str] = frozenset(
    "the and for with from that this after over into says said about what how why who will "
    "are was were has have had its his her their new more than amid ahead".split()
)


def _title_terms(title: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", title.lower().replace("’s", "").replace("'s", ""))
    return {w.rstrip("s") for w in words if len(w) > 2 and w not in _STOP}


def same_story(a: Story, b: Story) -> bool:
    """The same link, or at least 3 title words and half of the shorter
    title in common ("Romania accuses Russia of attacking three cargo ships"
    / "Romania accuses Russia of attacks on ships, as F-16 …")."""
    if a.url.rstrip("/") == b.url.rstrip("/"):
        return True
    ta, tb = _title_terms(a.title), _title_terms(b.title)
    shared = len(ta & tb)
    return shared >= 3 and shared / min(len(ta), len(tb)) >= 0.5


def pick(
    stories:     list[Story],
    count:       int,
    *,
    now:         dt.datetime,
    taken:       list[Story] | None = None,
    per_outlet:  int = 2,
    max_age_hours: float | None = 48,
    prefer_general_news: bool = False,
    any_page:    bool = False,
) -> list[Story]:
    """
    Up to `count` stories from `stories`, best first. `taken` holds stories
    already used elsewhere in the same list: they are not repeated, and they
    count toward the per-outlet limit. Filler is returned only when there is
    nothing else. prefer_general_news puts known news outlets first.
    any_page keeps links that look like a home or section page (Hacker News
    links to repos and its own text posts).
    """
    taken = taken or []

    def usable(s: Story) -> bool:
        hours = age_hours(s.published, now)
        return (any_page or not is_section_page(s.url)) and (
            max_age_hours is None or hours is None or hours <= max_age_hours
        )

    pool = [s for s in stories if usable(s)]
    news = [s for s in pool if not _FILLER_RE.search(s.title) and not _LIVE_BLOG_RE.search(f"{s.title} {s.url}")]
    pool = news or pool
    if prefer_general_news:
        def general(s: Story) -> bool:
            host = derive_source_from_url(s.url).lower()
            return any(
                host == d or host.endswith("." + d)
                for d in _OUTLET_NAMES if d not in _NOT_GENERAL_NEWS
            )
        pool = sorted(pool, key=lambda s: not general(s))

    picked: list[Story] = []
    for story in pool:
        if len(picked) >= count:
            break
        used = taken + picked
        if sum(u.source == story.source for u in used) >= per_outlet:
            continue
        if any(same_story(story, u) for u in used):
            continue
        picked.append(story)
    return picked


def interleave(*lists: list[Story]) -> list[Story]:
    """a1, b1, a2, b2, …: so one source doesn't decide the whole section."""
    out: list[Story] = []
    for i in range(max((len(x) for x in lists), default=0)):
        out.extend(x[i] for x in lists if i < len(x))
    return out


def shorten(story: Story, budget: int) -> Story:
    if len(story.summary) <= budget:
        return story
    cut = story.summary[:budget].rsplit(" ", 1)[0].rstrip(" ,.;:-") if budget > 0 else ""
    return replace(story, summary=cut + "…" if cut else "")
