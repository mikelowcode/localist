"""
The calendar in chat (PLAN_calendar.md, Phase 3, 2026-12-23).

Two requests, both decided by wording (planner Priority 2-calendar, ahead of
the memory command at P2), and both answered by code, with no model:

  save   "remind me to call the dentist on Friday at 3pm", "save the date:
         Sam's birthday is March 4", "add the team lunch to my calendar for
         tomorrow", "remember that my dentist appointment is Jan 5"
  list   "what's on my calendar this week?", "any reminders tomorrow?",
         "/calendar", "/calendar month"

Saving reads the date with calendar_dates.parse_when(). Only when that finds
nothing ("remind me about the conference the week after Thanksgiving") is the
model asked, once, for {title, date, time}; code checks its answer (a real
date, no more than a day back, no more than five years ahead) and asks the
user for a date rather than guessing when the check fails. The entry is
saved through CalendarStore.save_entry(), which also writes its expiring
memory (Phase 2), so the turn skips the extractor's own memory hooks.

Wording gates:
  - A strong save phrase ("remind me to/about", "set a reminder", "add/put …
    on my calendar", "save the date", "don't let me forget") is enough on
    its own. "remind me what/who/how/when/…" is a recall question and is left
    alone, as is "how do I set a reminder".
  - A memory phrase that P2 would take ("remember that", a bare "remember",
    "keep in mind", "make a note", "don't forget") counts only together with
    a date that is today or later and no past-tense wording ("we decided on
    Jan 5" stays a memory).
  - A list needs "my calendar/schedule/agenda/reminders" with a question or
    list verb, or "what/any (upcoming) reminders".

Repeats (PLAN_calendar.md Part 2, Phase R3): calendar_dates.parse_repeat()
reads "every Monday", "weekly", "on the 5th of every month", "monthly"…;
the series starts on the named weekday or day, or today when none is named
(Decision R2). Daily repeats and patterns like "every other week" are
answered with NO_DAILY / NO_INTERVAL and nothing is saved (Decision R1); the
model isn't asked. A weekly or monthly repeat counts as a date for the
memory-phrase gate ("remember that I pay rent on the 1st of every month").
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, time, timedelta
from typing import Any, Callable

from .calendar_dates import format_when, parse_repeat, parse_when, strip_spans
from .calendar_store import (
    CalendarEntry, CalendarOccurrence, CalendarStore, TITLE_MAX, repeat_phrase,
)

logger = logging.getLogger(__name__)

__all__ = [
    "CalendarIntent", "CalendarDraft", "CalendarReply",
    "detect", "list_range", "draft_from_text", "draft_from_model", "handle",
    "SLASH_COMMAND",
]

SLASH_COMMAND = "/calendar"

# ---------------------------------------------------------------------------
# Wording
# ---------------------------------------------------------------------------

_APOS = "['’]"
_RECALL_AFTER_REMIND = (
    r"(?:what|who|whom|whose|how|when|where|why|which|whether|if|of|again\s+what"
    r"|about\s+(?:what|who|how|when|where|why|which))\b"
)
_STRONG_SAVE_RE = re.compile(
    rf"\bremind\s+me\b(?!\s+{_RECALL_AFTER_REMIND})"
    r"|\b(?:set|create|add|make|save|schedule)\s+(?:me\s+)?(?:a\s+|an\s+|up\s+a\s+)?"
    r"(?:(?:weekly|monthly|yearly|annual|daily|recurring|repeating|regular)\s+)?reminder\b"
    r"|\badd\b[^.?!]{0,100}?\b(?:to|on|in)\s+(?:my|the)\s+calendar\b"
    r"|\bput\b[^.?!]{0,100}?\b(?:on|in)\s+(?:my|the)\s+calendar\b"
    r"|\bmark\b[^.?!]{0,60}?\bon\s+(?:my|the)\s+calendar\b"
    r"|\bsave\s+the\s+date\b"
    rf"|\bdon{_APOS}?t\s+let\s+me\s+forget\b|\bdo\s+not\s+let\s+me\s+forget\b",
    re.IGNORECASE,
)
# "how do I set a reminder", "can I add things to my calendar?"
_HOW_TO_RE = re.compile(
    r"^\s*(?:how|why|where|does|is|are|can\s+i|could\s+i|is\s+it\s+possible)\b", re.IGNORECASE,
)
_PAST_TENSE_RE = re.compile(
    r"\b(?:decided|did|was|were|went|happened|met|started|finished|ended|ago|last|since|had)\b",
    re.IGNORECASE,
)
_LIST_RE = re.compile(
    rf"\b(?:what{_APOS}?s|what\s+is|what\s+do\s+i\s+have|what\s+have\s+i\s+got|anything|is\s+there"
    r"|do\s+i\s+have|show|list|check|read|tell\s+me|what\s+are|what{_APOS}?re)\b"
    r"[^.?!]{0,50}?\b(?:my)\s+(?:calendar|schedule|agenda|reminders)\b"
    r"|\b(?:what|which|any)\s+(?:upcoming\s+)?reminders\b"
    r"|\bmy\s+upcoming\s+(?:reminders|dates|events)\b",
    re.IGNORECASE,
)

# Pieces cut from a save request to leave the title.
_LEAD_FILLER_RE = re.compile(
    r"^(?:(?:hey|hi|ok(?:ay)?|so|please|pls|localist)\b[\s,!:]*)+", re.IGNORECASE,
)
_LEAD_ASK_RE = re.compile(
    r"^(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|i\s+(?:want|need)\s+you\s+to\s+|i{_a}d\s+like\s+you\s+to\s+)"
    .replace("{_a}", _APOS),
    re.IGNORECASE,
)
_SAVE_PHRASE_RES: tuple[re.Pattern[str], ...] = tuple(re.compile(p, re.IGNORECASE) for p in (
    r"^remind\s+me\b\s*(?:(?:to|about|of|that)\b)?\s*",
    r"^(?:set|create|add|make|save|schedule)\s+(?:me\s+)?(?:a\s+|an\s+|up\s+a\s+)?"
    r"(?:(?:weekly|monthly|yearly|annual|daily|recurring|repeating|regular)\s+)?"
    r"reminder\s*(?:to|for|about|that|:)?\s*",
    r"^save\s+the\s+date\s*[:,\-–—]?\s*(?:for\s+)?",
    rf"^(?:don{_APOS}?t|do\s+not)\s+let\s+me\s+forget\s+(?:to|about|that)?\s*",
    rf"^(?:don{_APOS}?t|do\s+not|never)\s+forget\s+(?:to|about|that)?\s*",
    r"^(?:please\s+)?remember\s+(?:that\s+)?",
    r"^keep\s+in\s+mind\s+(?:that\s+)?",
    r"^make\s+a\s+note\s+(?:that\s+)?",
))
_CALENDAR_TAIL_RE = re.compile(
    r"\s*\b(?:to|on|in)\s+(?:my|the)\s+calendar\b", re.IGNORECASE,
)
_ADD_PUT_RE = re.compile(r"^(?:add|put|mark)\s+", re.IGNORECASE)
_REPEAT_RE = re.compile(r"\s*\b(?:every\s+year|each\s+year|yearly|annually)\b", re.IGNORECASE)
_TRAILING_RE = re.compile(r"[\s,;:]*(?:please|thanks|thank\s+you|for\s+me)?[\s.!?,;:]*$", re.IGNORECASE)
_DANGLING_RE = re.compile(r"\s+\b(?:to|for|about|on|at|by|that|is|are)\s*$", re.IGNORECASE)
_YEARLY_WORDS_RE = re.compile(r"\b(?:birthday|anniversary|bday)\b", re.IGNORECASE)
_DATE_KIND_RE = re.compile(r"\bsave\s+the\s+date\b|\b(?:birthday|anniversary|bday)\b", re.IGNORECASE)


@dataclass(frozen=True)
class CalendarIntent:
    action: str          # "save" | "list"
    range:  str | None   # list only: "today" | "tomorrow" | "week" | "next_week" | "month" | "day" | "default"


def detect(lowered: str, today: date, memory_signal: bool = False) -> CalendarIntent | None:
    """The calendar request in `lowered` (lowercased instruction), or None.
    `memory_signal`: the planner's P2 memory command matched this text."""
    text = lowered.strip()
    if text == SLASH_COMMAND or text.startswith(SLASH_COMMAND + " "):
        return CalendarIntent("list", _range_word(text[len(SLASH_COMMAND):], today))

    if _STRONG_SAVE_RE.search(text) and not _HOW_TO_RE.search(text):
        return CalendarIntent("save", None)

    if memory_signal and not _PAST_TENSE_RE.search(text):
        when = parse_when(text, today)
        if when is not None and when.date >= today:
            return CalendarIntent("save", None)
        repeat = parse_repeat(text, today)
        if repeat is not None and repeat.first is not None:
            return CalendarIntent("save", None)

    if _LIST_RE.search(text):
        return CalendarIntent("list", _range_word(text, today))
    return None


# ---------------------------------------------------------------------------
# List ranges
# ---------------------------------------------------------------------------

def _range_word(text: str, today: date) -> str:
    t = text.lower()
    if re.search(r"\bnext\s+week\b", t):
        return "next_week"
    if re.search(r"\b(?:this\s+)?week\b", t):
        return "week"
    if re.search(r"\b(?:this\s+|the\s+)?month\b", t):
        return "month"
    if re.search(r"\btoday\b|\btonight\b", t):
        return "today"
    if re.search(r"\btomorrow\b|\btmrw\b", t):
        return "tomorrow"
    if parse_when(t, today) is not None:
        return "day"
    return "default"


def list_range(text: str, today: date) -> tuple[date, date, str]:
    """(start, end, description) for a list request; both ends included."""
    word = _range_word(text, today)
    if word == "today":
        return today, today, "today"
    if word == "tomorrow":
        d = today + timedelta(days=1)
        return d, d, "tomorrow"
    if word == "week":
        saturday = today + timedelta(days=(5 - today.weekday()) % 7)
        return today, saturday, "this week"
    if word == "next_week":
        sunday = today + timedelta(days=(6 - today.weekday()) % 7 or 7)
        return sunday, sunday + timedelta(days=6), "next week"
    if word == "month":
        nxt = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
        return today, nxt - timedelta(days=1), "the rest of this month"
    if word == "day":
        when = parse_when(text, today)
        assert when is not None
        return when.date, when.date, format_when(when.date)
    return today, today + timedelta(days=6), "the next 7 days"


# ---------------------------------------------------------------------------
# Save drafts
# ---------------------------------------------------------------------------

@dataclass
class CalendarDraft:
    title:  str
    date:   date | None
    time:   time | None = None
    kind:   str = "reminder"
    repeat: str = "none"
    # "daily" / "interval": a repeat the calendar doesn't keep (Part 2, R1);
    # nothing is saved.
    unsupported: str | None = None


def draft_from_text(instruction: str, today: date) -> CalendarDraft:
    """Title, date and time read from the words. `date` is None when no date
    phrase was found; `title` may be "" when nothing is left."""
    kind = "date" if _DATE_KIND_RE.search(instruction) else "reminder"
    repeated = parse_repeat(instruction, today)
    if repeated is not None and repeated.first is None:
        return CalendarDraft(title="", date=None, kind=kind, unsupported=repeated.repeat)
    if repeated is not None:
        return CalendarDraft(
            title  = clean_title(repeated.title_text),
            date   = repeated.first,
            time   = repeated.time,
            kind   = kind,
            repeat = repeated.repeat,
        )
    when = parse_when(instruction, today)
    rest = strip_spans(instruction, when.spans) if when else instruction
    repeat = "yearly" if (_REPEAT_RE.search(instruction) or _YEARLY_WORDS_RE.search(instruction)) else "none"
    return CalendarDraft(
        title  = clean_title(rest),
        date   = when.date if when else None,
        time   = when.time if when else None,
        kind   = kind,
        repeat = repeat,
    )


def clean_title(text: str) -> str:
    """Cut the request wording from `text`, leaving what to remember."""
    t = re.sub(r"\s+", " ", text).strip()
    for _ in range(3):      # "Hey, please, can you…": fillers and asks, in any order
        before = t
        t = _LEAD_FILLER_RE.sub("", t).strip()
        t = _LEAD_ASK_RE.sub("", t).strip()
        if t == before:
            break
    # One save phrase only, so "remind me to remember the milk" keeps
    # "remember".
    for pattern in _SAVE_PHRASE_RES:
        stripped = pattern.sub("", t, count=1).strip()
        if stripped != t:
            t = stripped
            break
    if _CALENDAR_TAIL_RE.search(t):
        t = _CALENDAR_TAIL_RE.sub("", t).strip()
        t = _ADD_PUT_RE.sub("", t).strip()
        t = re.sub(r"^(?:the|a|an)\s+(?=\S+\s)", "", t, flags=re.IGNORECASE)
    t = _REPEAT_RE.sub("", t)
    for _ in range(3):
        t = _TRAILING_RE.sub("", t)
        t = _DANGLING_RE.sub("", t).strip()
    t = t.strip(" \"'“”‘’,.;:-–—")
    if t[:1].islower():
        t = t[0].upper() + t[1:]
    return t[:TITLE_MAX].rstrip()


_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")

_MODEL_SYSTEM = (
    "You read a request to save a calendar reminder and reply with JSON only, "
    "no other text."
)


def draft_from_model(
    instruction: str, today: date, infer: Callable[..., str],
) -> CalendarDraft | None:
    """Ask the model for {title, date, time} once. None if the call fails or
    the answer doesn't pass the checks."""
    prompt = (
        f"Today is {format_when(today)} ({today.isoformat()}).\n"
        f"Request: {instruction}\n\n"
        "The date must be today or later: if the words could mean a day that "
        "has already passed this year, use the next one.\n"
        'Reply with {"title": "<what to remember, a few words>", '
        '"date": "YYYY-MM-DD" or null if the request names no date, '
        '"time": "HH:MM" (24-hour) or null}.'
    )
    try:
        raw = infer(system=_MODEL_SYSTEM, prompt=prompt, max_tokens=120, temperature=0.0)
    except Exception as exc:
        logger.warning("calendar_chat: date fallback call failed (%s).", exc)
        return None
    data = _first_json_object(raw or "")
    if data is None:
        logger.info("calendar_chat: date fallback returned no JSON: %r", (raw or "")[:200])
        return None
    on = _checked_date(data.get("date"), today, rolls_forward=not _YEAR_RE.search(instruction))
    if on is None:
        logger.info("calendar_chat: date fallback date rejected: %r", data.get("date"))
        return None
    at = _checked_time(data.get("time"))
    title = clean_title(str(data.get("title") or ""))
    return CalendarDraft(title=title, date=on, time=at)


def _first_json_object(raw: str) -> dict[str, Any] | None:
    match = re.search(r"\{.*?\}", raw, re.DOTALL)
    if not match:
        return None
    try:
        value = json.loads(match.group(0))
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _checked_date(value: Any, today: date, rolls_forward: bool = True) -> date | None:
    """The model's date, if it is a real date from yesterday to five years
    on. A past date is moved to the same day next year when the request
    named no year (`rolls_forward`): the same rule parse_when() uses for
    "March 4". Found live 2026-12-23: for "the week after Thanksgiving" the
    model answered 2026-12-02, three weeks back, even when told to give a
    future date."""
    if not isinstance(value, str):
        return None
    try:
        on = date.fromisoformat(value.strip())
    except ValueError:
        return None
    if on < today - timedelta(days=1) and rolls_forward and on > today - timedelta(days=366):
        on = _same_day_next_year(on)
    if on < today - timedelta(days=1) or on > today + timedelta(days=5 * 366):
        return None
    return on


def _same_day_next_year(d: date) -> date:
    try:
        return d.replace(year=d.year + 1)
    except ValueError:          # 29 February
        return d.replace(year=d.year + 1, day=28)


def _checked_time(value: Any) -> time | None:
    if not isinstance(value, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value.strip()):
        return None
    hour, minute = value.strip().split(":")
    return time(int(hour), int(minute))


# ---------------------------------------------------------------------------
# Replies
# ---------------------------------------------------------------------------

@dataclass
class CalendarReply:
    answer:   str
    action:   str                        # "saved" | "listed" | "need_date" | "need_title" | "unsupported_repeat"
    changed:  bool = False
    entry:    CalendarEntry | None = None
    entries:  list[CalendarOccurrence] = field(default_factory=list)
    range:    tuple[date, date] | None = None
    used_model: bool = False

    def metadata(self) -> dict[str, Any]:
        return {
            "action":     self.action,
            "changed":    self.changed,
            "entry":      self.entry.to_dict() if self.entry else None,
            "entries":    [o.to_dict() for o in self.entries],
            "range":      [d.isoformat() for d in self.range] if self.range else None,
            "used_model": self.used_model,
        }


NEED_DATE = (
    "I couldn't tell which date you meant, so nothing was saved. Try it with a date, "
    "like \"remind me to call the dentist on Friday at 3pm\", or add it from the "
    "calendar in the sidebar."
)
NO_DAILY = (
    "Daily repeats aren't supported yet, so nothing was saved. A reminder can repeat "
    "every week, every month or every year. For a few days, ask for each one, or add "
    "them in the sidebar calendar."
)
NO_INTERVAL = (
    "I can repeat a reminder every week, every month or every year, but not on a "
    "pattern like that yet, so nothing was saved. Try \"every Monday\" or \"on the "
    "5th of every month\"."
)
NEED_TITLE = (
    "What should the reminder say? Nothing was saved. Try something like "
    "\"remind me to renew my passport on March 4\"."
)


def handle(
    instruction: str,
    intent:      CalendarIntent,
    store:       CalendarStore,
    today:       date,
    task_id:     str | None = None,
    infer:       Callable[..., str] | None = None,
) -> CalendarReply:
    """Answer a calendar request: save an entry or list a range."""
    if intent.action == "list":
        return _list(instruction, store, today)
    return _save(instruction, store, today, task_id, infer)


def _save(
    instruction: str, store: CalendarStore, today: date,
    task_id: str | None, infer: Callable[..., str] | None,
) -> CalendarReply:
    draft = draft_from_text(instruction, today)
    if draft.unsupported is not None:
        answer = NO_DAILY if draft.unsupported == "daily" else NO_INTERVAL
        return CalendarReply(answer, "unsupported_repeat")
    used_model = False
    if draft.date is None and infer is not None:
        modelled = draft_from_model(instruction, today, infer)
        used_model = True
        if modelled is not None:
            draft.date, draft.time = modelled.date, modelled.time
            if modelled.title:
                draft.title = modelled.title
    if draft.date is None:
        return CalendarReply(NEED_DATE, "need_date", used_model=used_model)
    if not draft.title:
        return CalendarReply(NEED_TITLE, "need_title", used_model=used_model)

    entry = store.save_entry(
        title   = draft.title,
        date    = draft.date,
        time    = draft.time,
        kind    = draft.kind,
        repeat  = draft.repeat,
        source  = "chat",
        task_id = task_id,
    )
    return CalendarReply(
        answer     = _saved_text(entry, today),
        action     = "saved",
        changed    = True,
        entry      = entry,
        used_model = used_model,
    )


def _saved_text(entry: CalendarEntry, today: date) -> str:
    on = date.fromisoformat(entry.date)
    at = _hhmm(entry.time)
    if entry.repeat in ("weekly", "monthly"):
        when = repeat_phrase(on, entry.repeat)
        if at is not None:
            when += " at " + format_when(on, at).split(" at ", 1)[1]
        starting = "today" if on == today else format_when(on)
        return f"Saved to your calendar: **{entry.title}**, {when}, starting {starting}."
    text = f"Saved to your calendar: **{entry.title}**, {format_when(on, at)}"
    if entry.repeat == "yearly":
        text += ", repeating every year"
    text += "."
    if on < today:
        text += " That date has already passed, so check it's the one you meant."
    return text


def _list(instruction: str, store: CalendarStore, today: date) -> CalendarReply:
    start, end, description = list_range(instruction, today)
    occurrences = store.entries_in_range(start, end)
    span = _span_text(start, end)
    if not occurrences:
        answer = f"Nothing on your calendar for {description} ({span})."
    else:
        lines = [f"Your calendar for {description} ({span}):", ""]
        for o in occurrences:
            on = date.fromisoformat(o.occurs_on)
            line = f"- **{on.strftime('%a, %b')} {on.day}**"
            at = _hhmm(o.entry.time)
            if at is not None:
                line += f" · {format_when(on, at).split(' at ', 1)[1]}"
            line += f": {o.entry.title}"
            tag = _REPEAT_TAGS.get(o.entry.repeat)
            if tag:
                line += f" ({tag})"
            if o.done:
                line += " (done)"
            lines.append(line)
        answer = "\n".join(lines)
    return CalendarReply(answer, "listed", entries=occurrences, range=(start, end))


_REPEAT_TAGS = {"weekly": "every week", "monthly": "every month", "yearly": "every year"}


def _span_text(start: date, end: date) -> str:
    if start == end:
        return format_when(start)
    return f"{format_when(start)} to {format_when(end)}"


def _hhmm(value: str | None) -> time | None:
    if not value:
        return None
    hour, minute = value.split(":")
    return time(int(hour), int(minute))
