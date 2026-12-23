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

Phase A of PLAN_followup_suggestions.md (v0.2.1, 2026-12-20): one rule per
kind of reply, so web searches, Wikipedia, single articles, single Hacker
News stories and GitHub releases and READMEs get buttons too; "Daily news
brief" only after a broad news reply, last; no two buttons for one story.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Iterable

from .mcp_server.news_pick import Story, is_section_page, same_story
from .query_text import key_terms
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


_FETCHED_URL_RE = re.compile(r"url='([^']+)'")
_HN_PREFIX_RE = re.compile(r"^(?:Show|Ask|Tell|Launch)\s+HN:\s*", re.IGNORECASE)
# The last " - Outlet" / " | Site" part; a hyphen inside a word
# ("Privacy-First Web Analytics") is part of it.
_OUTLET_SUFFIX_RE = re.compile(r"\s+[-–—|]\s+(?:(?!\s[-–—|]\s)[^|]){2,40}$")
_COMMENTS_ASK_RE = re.compile(r"\b(?:comments?|discussion|thread)\b", re.IGNORECASE)
# Tool and request words that are capitalised but name nothing.
_NOT_A_SUBJECT: frozenset[str] = frozenset({
    "wikipedia", "hacker", "news", "hn", "github", "search", "web", "google", "find", "tell", "show",
    "summarize", "what", "who", "when", "where", "why", "how", "i", "please", "readme",
})
_MIN_STORIES_FOR_BRIEF = 3


def _plain_title(title: str) -> str:
    """A headline without its outlet suffix (" - Los Angeles Times") or a
    Hacker News prefix ("Show HN: "), for a search."""
    return _OUTLET_SUFFIX_RE.sub("", _HN_PREFIX_RE.sub("", title)).strip()


def request_subject(instruction: str) -> str:
    """The names in the user's own request ("What does Wikipedia have on
    Tracebit?" -> "Tracebit"), at most 4, in order. Only names: headlines
    are capitalised throughout, so they aren't read this way."""
    text = instruction.strip()
    text = text[:1].lower() + text[1:]
    names = [t for t in key_terms(text) if t.lower() not in _NOT_A_SUBJECT][:4]
    if names:   # "Tracebit's official website" -> "Tracebit"
        names[-1] = re.sub(r"['’]s$", "", names[-1])
    return " ".join(names)


def _mentioned(title: str, answer: str) -> bool:
    """Whether the reply talks about the story: 3 of its title's words, or
    all of a short title's, appear in the answer."""
    terms = _title_words(_plain_title(title))
    found = sum(1 for t in terms if re.search(rf"\b{re.escape(t)}", answer, re.IGNORECASE))
    return bool(terms) and found >= min(3, len(terms))


def _title_words(title: str) -> list[str]:
    return [w for w in re.findall(r"[A-Za-z0-9][\w'’.-]*", title) if len(w) > 3 and w.lower() not in _STOP_WORDS]


_STOP_WORDS: frozenset[str] = frozenset(
    "this that with from after over into says said about what will have been their there they amid ahead more than".split()
)


def _same_story(a: dict[str, str], b: dict[str, str]) -> bool:
    # Without the outlet suffix, which isn't part of the story's words.
    story = lambda r: Story(_plain_title(r["title"]), r["url"], r.get("source", ""))
    return same_story(story(a), story(b))


def build_suggestions(
    *,
    instruction:  str,
    answer:       str,
    tools:        Iterable[str],
    refs:         list[dict[str, str]],
    daily_brief:  bool,
    earlier_ref:  dict[str, str] | None,
    fetch_failed: bool,
    preview:      Callable[[str], Any],
    github_repo:  str | None = None,
    steps:        list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    """
    Up to MAX_SUGGESTIONS {"label", "instruction"} for one reply, best first.

    refs         : this turn's tool results (result_refs.extract_refs).
    earlier_ref  : the earlier story this turn was about, if any.
    fetch_failed : that story's page couldn't be read.
    preview      : instruction -> the plan it would get (tools_to_call,
                   earlier_ref), or None.
    github_repo  : the repo a GitHub tool confirmed this turn; an exact
                   lookup ("repo:owner/name") leaves no refs.
    steps        : this turn's tool steps (tool_name, parameters, success),
                   for the pages it already read.
    """
    tools = set(tools)
    chosen: list[dict[str, str]] = []
    seen: set[str] = {instruction.strip().lower()}
    shown_stories: list[dict[str, str]] = []

    def add(text: str, tool: str, ref: dict[str, str] | None = None, label: str | None = None) -> bool:
        if len(chosen) >= room or text.lower() in seen:
            return False
        if ref is not None and any(_same_story(ref, other) for other in shown_stories):
            return False
        plan = preview(text)
        if plan is None or tool not in plan.tools_to_call:
            return False
        if ref is not None and (plan.earlier_ref or {}).get("url") != ref["url"]:
            return False
        seen.add(text.lower())
        if ref is not None:
            shown_stories.append(ref)
        chosen.append({"label": _label(label or text), "instruction": text})
        return True

    def web_search(subject: str, label_prefix: str = "Search the web") -> bool:
        subject = _clip(subject, _TITLE_CHARS)
        return bool(subject) and add(f"Do a web search for {subject}", "web_search", label=f"{label_prefix}: {subject}")

    fetched = {
        m.group(1).rstrip("/")
        for s in steps or [] if str(s.get("tool_name", "")).startswith("url_fetch") and s.get("success")
        for m in [_FETCHED_URL_RE.search(str(s.get("parameters", "")))] if m
    }
    not_read = lambda r: r["url"].rstrip("/") not in fetched
    # A request that names an item by its title ("Tell me more about this
    # Hacker News story: "…"") is about that item, not the rest of the search.
    named = [r for r in refs if len(r["title"].split()) >= 3 and r["title"].lower() in instruction.lower()]
    if named:
        refs = named
    # Stories the reply talks about first, then the rest in result order.
    refs = sorted(refs, key=lambda r: not _mentioned(r["title"], answer))
    hacker_news = [r for r in refs if is_hacker_news_ref(r)]
    articles = [
        r for r in refs
        if r not in hacker_news and not github_repo_from_url(r["url"]) and "wikipedia.org/" not in r["url"]
        and _readable(r["url"]) and not is_section_page(r["url"])
    ]
    news = "news_search" in tools
    story_refs = [r for r in articles if str(r.get("tool", "")).startswith("news_search")]
    # Every news result, readable or not: whether the reply was a list or
    # one article doesn't depend on which pages Localist can open.
    news_results = [r for r in refs if str(r.get("tool", "")).startswith("news_search") and r not in hacker_news]
    # Distinct stories: three outlets' copies of one story are one article.
    distinct: list[dict[str, str]] = []
    for r in [r for r in refs if r not in hacker_news]:
        if not any(_same_story(r, d) for d in distinct):
            distinct.append(r)
    single_article = bool(earlier_ref) or len(distinct) == 1
    broad_news = (
        news and not daily_brief and not single_article
        and len([d for d in distinct if d in news_results]) >= _MIN_STORIES_FOR_BRIEF
    )
    room = MAX_SUGGESTIONS - (1 if broad_news else 0)
    subject = request_subject(instruction)

    # The page couldn't be read: look for the story elsewhere.
    if fetch_failed and earlier_ref and earlier_ref.get("title"):
        web_search(_plain_title(earlier_ref["title"]))

    for text, tool in offered_searches(answer):
        add(text, tool)

    discussed = [
        r for r in hacker_news
        if (r.get("comments") or "0") != "0"
        and not (_COMMENTS_ASK_RE.search(instruction) and len(hacker_news) == 1)
    ]
    if daily_brief:
        # The brief spans subjects: one story and one discussion first.
        for group, verb, tool in ((story_refs, "Tell me more about", "url_fetch"),
                                  (discussed, "Summarize the comments on", "hacker_news_search"),
                                  (story_refs, "Tell me more about", "url_fetch")):
            for ref in group:
                if add(f"{verb} {ref['title']}", tool, ref):
                    break
    elif news and not single_article:
        # A list of stories: the ones the reply hasn't read yet.
        sources: set[str] = set()
        for ref in [r for r in articles if not_read(r)][:6]:
            if ref.get("source") not in sources and add(f"Tell me more about {ref['title']}", "url_fetch", ref):
                sources.add(ref.get("source", ""))
            if len(sources) >= 2:
                break
    elif (news or "url_fetch" in tools) and single_article and (articles or earlier_ref) and not hacker_news:
        # One article: other coverage of it.
        story = earlier_ref or articles[0]
        if story.get("title") and not fetch_failed:
            web_search(_plain_title(story["title"]), "Other coverage")

    if hacker_news and not daily_brief:
        for ref in discussed[:2]:
            add(f"Summarize the comments on {ref['title']}", "hacker_news_search", ref)
        if len(hacker_news) == 1:
            web_search(_plain_title(hacker_news[0]["title"]))

    if "web_search" in tools and not news:
        sources = set()
        for ref in [r for r in articles if not_read(r)]:
            if ref.get("source") not in sources and add(f"Tell me more about {ref['title']}", "url_fetch", ref):
                sources.add(ref.get("source", ""))
            if len(sources) >= 1:
                break
        if subject:
            add(f"Find news about {subject}", "news_search")

    if "wikipedia_search" in tools:
        article = next((r for r in refs if "wikipedia.org/" in r["url"]), None)
        title = article["title"] if article else ""
        relevant = bool(title) and (not subject or any(w.lower() in title.lower() for w in subject.split()))
        topic = title if relevant else subject
        if topic:
            if not relevant:
                web_search(topic)
            add(f"Find news about {topic}", "news_search")
            if relevant:
                web_search(topic)

    repo = github_repo or next((r for r in map(lambda ref: github_repo_from_url(ref["url"]), refs) if r), None)
    if repo:
        if "github_read" in tools:
            add(f"What's the latest release of {repo}?", "github_release")
        else:
            add(f"Summarize the README of {repo}", "github_read")
            if "github_release" not in tools:
                add(f"What's the latest release of {repo}?", "github_release")

    if broad_news:
        room += 1
        add(DAILY_BRIEF, "news_search")
    return chosen


# ── Phase B: follow-ups the model suggests, checked by code ──────────────────
# PLAN_followup_suggestions.md (2026-12-20). After the reply is shown, one
# short call to the model that answered proposes what the user is likely to
# send next. Measured on the user's first v0.2.0 session (10 replies,
# diagnostics/diag_followup_call_cost.py): median 0.4 s on gemma4:31b-cloud,
# 1.7 s on gemma4:12b-mlx (5.7 s with the model loading), 300–1,100 tokens in,
# 20–50 out. Every line is checked here before it becomes a button.

FOLLOWUPS_ENV = "LOCALIST_FOLLOWUPS"
FOLLOWUP_MODES = ("smart", "simple", "off")
FOLLOWUP_ANSWER_CHARS = 6000            # about 1,500 tokens
FOLLOWUP_MAX_TITLES = 10
FOLLOWUP_MAX_TOKENS = 120
FOLLOWUP_MAX_CHARS = 90

FOLLOWUP_SYSTEM = (
    "You suggest what the user is most likely to type next in a chat with Localist, an assistant that "
    "can search the web, the news, Hacker News, GitHub and Wikipedia, read web pages, and answer from "
    "the conversation.\n"
    "Write exactly 3 follow-ups the user would plausibly send next, one per line, in the user's own "
    "voice, at most 12 words each. Make them specific to the names, stories or items in the answer.\n"
    "When one needs a tool, start it with one of: \"Do a web search for\", \"Find news about\", "
    "\"Search Hacker News for\", \"Search Wikipedia for\", \"Tell me more about\" followed by an exact "
    "title from the results.\n"
    "No numbering, quotes or explanations. Nothing the assistant can't do: no reminders, email, images, "
    "purchases or files."
)

# Tools a follow-up button may run: searching and reading, nothing that
# writes (memory, files, the wiki) or changes settings.
_FOLLOWUP_TOOLS: frozenset[str] = frozenset({
    "web_search", "news_search", "hacker_news_search", "wikipedia_search", "url_fetch",
    "github_search", "github_read", "github_release",
})
_LINE_PREFIX_RE = re.compile(r"^\s*(?:[-*•]|\d{1,2}[.)])\s*")
_CANT_DO_RE = re.compile(
    r"\b(?:remind|reminder|e-?mail|text me|call me|buy|order|purchase|book a|images?|pictures?|photos?|"
    r"download|save (?:it|this|that)|files?|calendar|schedule|alarm|remaining|remember|forget|ingest)\b",
    re.IGNORECASE,
)
# "Search for X", "Look up X": wording that runs no tool, said the way that does.
_PLAIN_SEARCH_RE = re.compile(
    r"^(?:search(?: the web| online)? for|look up|google|look for)\s+(?P<x>.+)$", re.IGNORECASE,
)
# Wording that promises a lookup: such a line must reach a tool, or it goes.
# A lookup aimed at something only the conversation identifies ("Search
# Hacker News for the other discussion ChrisArchitect mentioned", 2026-12-20
# replay): the search would get those words, not the thing.
_VAGUE_TARGET_RE = re.compile(
    r"\b(?:mentioned|the other|above|earlier|previous(?:ly)?|aforementioned)\b"
    r"|\b(?:item|id|story)\s*#?\d{4,}",   # "fetch the Hacker News thread for item 50975131" (12B)
    re.IGNORECASE,
)

_CLAIMS_LOOKUP_RE = re.compile(
    r"^(?:do a web search|search|find|look|fetch|open|get|show|read|pull up|(?:can|could) you (?:find|search|look|get|pull|show|fetch))\b",
    re.IGNORECASE,
)
_OWNER_REPO_RE = re.compile(r"\b[\w.-]+/[\w.-]+\b")


def followups_mode() -> str:
    """LOCALIST_FOLLOWUPS, read on every call: smart (default), simple
    (code only) or off (no buttons)."""
    import os
    mode = os.environ.get(FOLLOWUPS_ENV, "smart").strip().lower()
    return mode if mode in FOLLOWUP_MODES else "smart"


def followup_prompt(question: str, answer: str, titles: list[str]) -> str:
    """The suggestion call's user message: the exchange and the results shown."""
    parts = [f"Question: {question.strip()}", f"Answer: {answer.strip()[:FOLLOWUP_ANSWER_CHARS]}"]
    if titles:
        parts.append("Results shown:\n" + "\n".join(f"- {t}" for t in titles[:FOLLOWUP_MAX_TITLES]))
    return "\n\n".join(parts)


def _clean_line(line: str) -> str:
    line = _LINE_PREFIX_RE.sub("", line).strip().strip('"“”\'`*').strip()
    # The edge strip can leave one quote of a pair ('Do a web search for
    # "Second Google engineer…'): an unbalanced quote goes.
    if line.count('"') % 2:
        line = line.replace('"', "")
    if line.count("“") != line.count("”"):
        line = line.replace("“", "").replace("”", "")
    line = re.sub(r"\s+", " ", line)
    line = line[:1].upper() + line[1:]
    return line.rstrip(".;:,!").strip()


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2}


def _too_alike(a: str, b: str) -> bool:
    wa, wb = _words(a), _words(b)
    return bool(wa and wb) and len(wa & wb) / min(len(wa), len(wb)) >= 0.75


def check_model_lines(
    text:        str,
    *,
    instruction: str,
    preview:     Callable[[str], Any],
) -> list[dict[str, str]]:
    """
    The model's suggestion lines that may become buttons, in its order.

    A line is kept only when it:
      - is short (FOLLOWUP_MAX_CHARS), has no link, and asks nothing Localist
        can't do (_CANT_DO_RE: reminders, email, images, files, memory…);
      - a tool line aimed at something only "mentioned" earlier (_VAGUE_TARGET_RE);
      - after "Search for X"/"Look up X" becomes "Do a web search for X",
        either routes (Planner.preview_route) only to a search or reading
        tool and names something (a name, an earlier result, owner/repo), or
        routes nowhere and doesn't promise a lookup (a plain question the
        model can answer from the conversation);
      - isn't the question again or nearly the same as a line already kept.
    """
    kept: list[dict[str, str]] = []
    for raw in (text or "").splitlines():
        line = _clean_line(raw)
        if not line or len(line) > FOLLOWUP_MAX_CHARS or "http" in line.lower() or "www." in line.lower():
            continue
        if _CANT_DO_RE.search(line):
            continue
        plain = _PLAIN_SEARCH_RE.match(line)
        if plain and not re.match(r"(?i)search (?:hacker news|wikipedia|github)\b", line):
            line = f"Do a web search for {plain.group('x').strip()}"
        if _too_alike(line, instruction) or any(_too_alike(line, k["instruction"]) for k in kept):
            continue
        plan = preview(line)
        tools = set(plan.tools_to_call) if plan is not None else set()
        if plan is not None and (
            getattr(plan, "setup_help", False) or getattr(plan, "write_episode", False)
            or plan.priority in (1, 2) or (tools and not tools <= _FOLLOWUP_TOOLS)
        ):
            continue
        if tools:
            if not (request_subject(line) or plan.earlier_ref or _OWNER_REPO_RE.search(line)):
                continue
            if _VAGUE_TARGET_RE.search(line):
                continue
        elif _CLAIMS_LOOKUP_RE.match(line):
            continue
        if not line.endswith("?") and re.match(r"(?i)^(?:what|who|why|how|when|where|which|is|are|does|did|can|could)\b", line):
            line += "?"
        kept.append({"label": _label(line), "instruction": line})
    return kept[:MAX_SUGGESTIONS]


def drop_web_searches(
    suggestions: list[dict[str, str]],
    preview:     Callable[[str], Any],
) -> list[dict[str, str]]:
    """The buttons whose instruction wouldn't run a web search. Used when no
    search key is set (mcp_tool_dispatcher.web_search_available()), so a
    fresh install isn't offered "Do a web search for …" that can only fail.
    Decided by the route each button would take, not its wording, so
    "Search Hacker News for …" and "Search GitHub for …" (no key needed)
    stay."""
    kept = []
    for s in suggestions:
        plan = preview(s["instruction"])
        if plan is None or "web_search" not in plan.tools_to_call:
            kept.append(s)
    return kept


def merge_suggestions(
    model: list[dict[str, str]],
    code:  list[dict[str, str]],
) -> list[dict[str, str]]:
    """The model's buttons first, then the code's; "Daily news brief", when
    the code offered it (a broad news reply), stays last. The code's best
    button always keeps a place: it names an exact item ("Summarize the
    README of astral-sh/uv"), which three model lines would otherwise
    crowd out (live run, 2026-12-20)."""
    brief = [s for s in code if s["instruction"] == DAILY_BRIEF]
    rest = [s for s in code if s["instruction"] != DAILY_BRIEF]
    room = MAX_SUGGESTIONS - len(brief)
    model = model[: room - 1] if rest else model
    merged: list[dict[str, str]] = []
    for s in model + rest:
        if len(merged) >= room:
            break
        if not any(_too_alike(s["instruction"], m["instruction"]) for m in merged):
            merged.append(s)
    return merged + brief
