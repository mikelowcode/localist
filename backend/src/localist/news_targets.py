"""
What kind of news request this is (PLAN_tool_fetch_targeting.md, Phase F).

On 2026-12-18 "I want you to get live top headlines in the US right now."
went to NewsAPI's /v2/everything as a keyword search and came back with a
college-basketball preview, a Show HN post and a self-publishing feature.
"What top stories is TechCrunch running right now?" found nothing there
and the Brave fallback searched the whole sentence. NewsAPI has endpoints
for both: /v2/top-headlines for the current top stories, and /v2/everything
with domains= for one outlet's own stories.

news_request_shape() says which applies, from the instruction and the
search text _derive_news_query already produced:

  - a named outlet (OUTLETS) → that outlet's domain, plus whatever topic is
    left ("What is CNBC reporting about Nvidia?" → cnbc.com + "Nvidia");
    its front page is the fallback when NewsAPI has nothing;
  - top-headlines wording with no topic left but a US/country word or a
    category ("top tech headlines") → top-headlines, country "us";
  - the key phrase "daily news brief" → the pooled brief (brief=True);
  - anything else → a plain search, unchanged.

Pure, no I/O.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .query_text import strip_request_framing

# name aliases -> (display name, domain, front page). An alias with a capital
# letter is matched case-sensitively: "The Verge", "The Hill", "The Atlantic",
# "Guardian", "Wired" are also ordinary words ("on the verge of").
_OUTLET_ROWS: tuple[tuple[tuple[str, ...], str, str, str], ...] = (
    (("techcrunch",), "TechCrunch", "techcrunch.com", "https://techcrunch.com/"),
    (("cnbc",), "CNBC", "cnbc.com", "https://www.cnbc.com/"),
    (("The Verge", "theverge"), "The Verge", "theverge.com", "https://www.theverge.com/"),
    (("ars technica",), "Ars Technica", "arstechnica.com", "https://arstechnica.com/"),
    (("bbc", "bbc news"), "BBC News", "bbc.co.uk,bbc.com", "https://www.bbc.com/news"),
    (("cnn",), "CNN", "cnn.com", "https://www.cnn.com/"),
    (("reuters",), "Reuters", "reuters.com", "https://www.reuters.com/"),
    (("associated press", "ap news"), "AP News", "apnews.com", "https://apnews.com/"),
    (("new york times", "ny times", "nyt", "nytimes"), "The New York Times", "nytimes.com", "https://www.nytimes.com/"),
    (("washington post", "wapo"), "The Washington Post", "washingtonpost.com", "https://www.washingtonpost.com/"),
    (("wall street journal", "wsj"), "The Wall Street Journal", "wsj.com", "https://www.wsj.com/"),
    (("bloomberg",), "Bloomberg", "bloomberg.com", "https://www.bloomberg.com/"),
    (("The Guardian", "Guardian"), "The Guardian", "theguardian.com", "https://www.theguardian.com/"),
    (("fox news",), "Fox News", "foxnews.com", "https://www.foxnews.com/"),
    (("nbc news",), "NBC News", "nbcnews.com", "https://www.nbcnews.com/"),
    (("cbs news",), "CBS News", "cbsnews.com", "https://www.cbsnews.com/"),
    (("abc news",), "ABC News", "abcnews.go.com", "https://abcnews.go.com/"),
    (("npr",), "NPR", "npr.org", "https://www.npr.org/"),
    (("politico",), "Politico", "politico.com", "https://www.politico.com/"),
    (("engadget",), "Engadget", "engadget.com", "https://www.engadget.com/"),
    (("business insider",), "Business Insider", "businessinsider.com", "https://www.businessinsider.com/"),
    (("forbes",), "Forbes", "forbes.com", "https://www.forbes.com/"),
    (("financial times",), "Financial Times", "ft.com", "https://www.ft.com/"),
    (("The Economist",), "The Economist", "economist.com", "https://www.economist.com/"),
    (("al jazeera",), "Al Jazeera", "aljazeera.com", "https://www.aljazeera.com/"),
    (("usa today",), "USA Today", "usatoday.com", "https://www.usatoday.com/"),
    (("new york post", "ny post", "nypost"), "New York Post", "nypost.com", "https://nypost.com/"),
    (("los angeles times", "la times"), "Los Angeles Times", "latimes.com", "https://www.latimes.com/"),
    (("techradar",), "TechRadar", "techradar.com", "https://www.techradar.com/"),
    (("9to5mac",), "9to5Mac", "9to5mac.com", "https://9to5mac.com/"),
    (("macrumors",), "MacRumors", "macrumors.com", "https://www.macrumors.com/"),
    (("venturebeat",), "VentureBeat", "venturebeat.com", "https://venturebeat.com/"),
    (("zdnet",), "ZDNET", "zdnet.com", "https://www.zdnet.com/"),
    (("gizmodo",), "Gizmodo", "gizmodo.com", "https://gizmodo.com/"),
    (("The Atlantic",), "The Atlantic", "theatlantic.com", "https://www.theatlantic.com/"),
    (("newsweek",), "Newsweek", "newsweek.com", "https://www.newsweek.com/"),
    (("espn",), "ESPN", "espn.com", "https://www.espn.com/"),
    (("cbs sports",), "CBS Sports", "cbssports.com", "https://www.cbssports.com/"),
    (("yahoo news",), "Yahoo News", "yahoo.com", "https://news.yahoo.com/"),
    (("The Hill",), "The Hill", "thehill.com", "https://thehill.com/"),
    # Ordinary words as well as outlet names: only matched capitalised.
    (("Wired",), "Wired", "wired.com", "https://www.wired.com/"),
    (("Axios",), "Axios", "axios.com", "https://www.axios.com/"),
    (("Vox",), "Vox", "vox.com", "https://www.vox.com/"),
    (("Variety",), "Variety", "variety.com", "https://variety.com/"),
    (("Time magazine", "TIME"), "TIME", "time.com", "https://time.com/"),
)


# "today", "today's", "today’s" and "todays" as one word (Phase H of
# PLAN_tool_fetch_targeting.md, 2026-12-19). Filler that stripped only
# "today" left the "s" behind, which counted as a topic, so "What are
# today's top headlines?" never reached top-headlines. Shared with planner.py
# (_TOP_STORIES_RE) and the news query derivation in mcp_tool_dispatcher.py.
TODAY_WORD = r"today(?:['’]?s)?"

_CURLY_APOSTROPHE_RE = re.compile(r"[’‘ʼ]")


def normalize_apostrophes(text: str) -> str:
    """`text` with curly apostrophes made straight. iOS and macOS type
    "today’s" and "what’s"; the news patterns are written with "'"."""
    return _CURLY_APOSTROPHE_RE.sub("'", text or "")


@dataclass(frozen=True)
class Outlet:
    name:       str
    domains:    str
    front_page: str


def _alias_pattern(alias: str) -> re.Pattern[str]:
    flags = 0 if any(ch.isupper() for ch in alias) else re.IGNORECASE
    return re.compile(rf"(?<![\w.-]){re.escape(alias)}(?![\w-])(?:'s|’s)?", flags)


# Longest alias first, so "ny post" wins over a shorter overlap.
_ALIASES: tuple[tuple[re.Pattern[str], Outlet], ...] = tuple(
    sorted(
        (
            (_alias_pattern(alias), Outlet(name, domains, front))
            for aliases, name, domains, front in _OUTLET_ROWS
            for alias in aliases
        ),
        key=lambda pair: -len(pair[0].pattern),
    )
)


def find_outlet(text: str) -> tuple[Outlet, re.Pattern[str]] | None:
    """The first outlet named in `text`, with the pattern that matched."""
    for pattern, outlet in _ALIASES:
        if pattern.search(text or ""):
            return outlet, pattern
    return None


_TOP_WORDING_RE = re.compile(
    r"\b(?:headlines?|top (?:\w+ )?(?:news|stories|story)|front page|"
    r"(?:biggest|big|main|major|breaking) (?:\w+ )?(?:news|stories)|what'?s in the news|"
    rf"(?:latest|{TODAY_WORD}|current) (?:\w+ )?news|news (?:today|right now|this morning|tonight))\b",
    re.IGNORECASE,
)
_US_WORDS_RE = re.compile(
    r"(?<![\w.])(?:US|U\.S\.?|USA|U\.S\.A\.?|America|American|United States|nation(?:al|wide)?|"
    r"domestic)(?![\w])",
)
_CATEGORY_WORDS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:tech|technology)\b", re.IGNORECASE), "technology"),
    (re.compile(r"\b(?:business|finance|financial|markets?|economy|economic)\b", re.IGNORECASE), "business"),
    (re.compile(r"\b(?:sports?)\b", re.IGNORECASE), "sports"),
    (re.compile(r"\b(?:science)\b", re.IGNORECASE), "science"),
    (re.compile(r"\b(?:health|medical)\b", re.IGNORECASE), "health"),
    (re.compile(r"\b(?:entertainment|showbiz|celebrity)\b", re.IGNORECASE), "entertainment"),
)
_LEFTOVER_FILLER_RE = re.compile(
    rf"\b(?:the|in|of|from|for|on|and|any|some|me|{TODAY_WORD}|now|right|current|currently|latest|"
    r"top|news|headlines?|stories|story|live|breaking|biggest|big|main|major|get|show|give|"
    r"what's|whats|what|are|is|running|reporting|covering|publishing|leading|with|"
    r"front|page|homepage|site|tell|it|they|there)\b",
    re.IGNORECASE,
)


# The one phrase that asks for the day's brief (Phase A of
# PLAN_news_brief_and_followups.md, 2026-12-20). One fixed phrase on purpose,
# the user's call: it is easy to teach and to offer as a button, where a list
# of every way to ask for "the news" never ends. Before this, NewsAPI was
# searched for "daily brief".
_DAILY_BRIEF_RE = re.compile(r"\bdaily\s+news\s+brief\b", re.IGNORECASE)
# What may stand around the phrase and still ask for the brief itself.
_BRIEF_REQUEST_FILLER_RE = re.compile(
    rf"\b(?:can|could|would|will|you|i'd|i|like|want|need|to|see|read|have|please|hi|hey|hello|"
    rf"ok|okay|thanks|my|me|a|the|your|for|of|is|in|what's|what|{TODAY_WORD}|this|morning|now|"
    r"get|fetch|give|show|run|open|pull|up|start|do|bring|"
    r"refresh|reload|update|updated|latest|newest|fresh|new|again)\b",
    re.IGNORECASE,
)
_BRIEF_REFRESH_RE = re.compile(
    r"\b(?:refresh|reload|update|updated|latest|newest|fresh|new|again)\b", re.IGNORECASE,
)


def is_daily_brief_request(instruction: str) -> bool:
    """
    True when `instruction` asks for the daily news brief and nothing else.

      "Daily news brief", "Can you get my daily news brief?" -> True
      "daily news brief on Nvidia"                           -> False (a topic)
      "How do I change my daily news brief topics?"          -> False (about the feature)
    """
    text = normalize_apostrophes(instruction)
    if not _DAILY_BRIEF_RE.search(text):
        return False
    rest = _BRIEF_REQUEST_FILLER_RE.sub(" ", _DAILY_BRIEF_RE.sub(" ", text))
    return not re.search(r"\w", rest)


def wants_fresh_brief(instruction: str) -> bool:
    """"Refresh my daily news brief": skip the 30-minute cache."""
    return bool(_BRIEF_REFRESH_RE.search(instruction))


@dataclass(frozen=True)
class NewsShape:
    query:          str               # NewsAPI q ("" = none)
    domains:        str | None = None
    outlet:         Outlet | None = None
    top_headlines:  bool = False
    country:        str | None = None
    category:       str | None = None
    brief:          bool = False      # "daily news brief" (is_daily_brief_request)

    @property
    def fallback_query(self) -> str:
        """What the Brave tier searches when NewsAPI has nothing."""
        if self.outlet is not None:
            return f"{self.outlet.name} {self.query}".strip()
        if self.top_headlines:
            parts = ["top", self.category or "", "news headlines today",
                     "US" if self.country == "us" else ""]
            return " ".join(p for p in parts if p)
        return self.query


def _leftover(text: str) -> str:
    """`text` without filler, US and category words: the topic, if any."""
    text = _US_WORDS_RE.sub(" ", text)
    for pattern, _ in _CATEGORY_WORDS:
        text = pattern.sub(" ", text)
    text = _LEFTOVER_FILLER_RE.sub(" ", text)
    return re.sub(r"[\s,.;:!?\"'“”-]+", " ", text).strip()


def news_request_shape(instruction: str, query: str) -> NewsShape:
    """
    How to run a typed news request (see the module docstring). `query` is
    _derive_news_query's search text for the same instruction.

      "What top stories is TechCrunch running right now?" -> domains techcrunch.com, q ""
      "What is CNBC reporting about Nvidia?"              -> domains cnbc.com, q "Nvidia"
      "I want you to get live top headlines in the US"    -> top-headlines us
      "top tech headlines"                                -> top-headlines us, technology
      "daily news brief"                                  -> top-headlines us, brief
      "latest news on the Fed rate decision"              -> plain "Fed rate decision"
    """
    instruction = normalize_apostrophes(instruction)
    query = normalize_apostrophes(query)
    if is_daily_brief_request(instruction):
        # The dispatcher runs the pooled brief (news_digest). The rest of
        # this shape, top US headlines, is what it falls back to.
        return NewsShape(query="", top_headlines=True, country="us", brief=True)
    found = find_outlet(instruction)
    if found is not None:
        outlet, pattern = found
        # The topic as written, outlet name removed; "" when only filler
        # is left (then: the outlet's latest stories).
        topic = strip_request_framing(re.sub(r"\s+", " ", pattern.sub(" ", query)))
        return NewsShape(
            query   = topic if _leftover(topic) else "",
            domains = outlet.domains,
            outlet  = outlet,
        )

    if _TOP_WORDING_RE.search(instruction):
        if not _leftover(query) and not _leftover(strip_request_framing(instruction)):
            category = next(
                (name for pattern, name in _CATEGORY_WORDS if pattern.search(instruction)), None,
            )
            return NewsShape(query="", top_headlines=True, country="us", category=category)
    return NewsShape(query=query)
