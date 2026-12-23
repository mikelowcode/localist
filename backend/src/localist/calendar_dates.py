"""
Reads a date and time out of everyday wording, with no model and no date
library (PLAN_calendar.md, Phase 1, 2026-12-23).

    parse_when("remind me to call the dentist on Friday at 3pm", today)
    -> When(date=<that Friday>, time=15:00, spans=((29, 38), (39, 46)))

`spans` are the character ranges the date and time words took up (with a
leading "on"/"by"/"at"…), so the chat route can cut them out to leave the
title. Only the first date phrase in the text counts.

What it reads:
  - today, tonight, tomorrow, the day after tomorrow, yesterday
  - in N days/weeks/months (digits or one…twelve, "a"/"an")
  - next week (7 days on)
  - weekdays: "Friday", "this Friday" (today if today is Friday, else the
    next one), "next Friday" (the one in the following Sunday–Saturday week)
  - "January 5", "Jan 5th", "Jan. 5, 2027", "5 January", "5th of January"
  - "the 12th" (this month, or next month if already past)
  - 1/5, 1/5/27, 1/5/2027 (month first), 2027-01-05
  - times: "at 3pm", "3:30 pm", "15:00", "noon", "midnight",
    "at 7" (7–11 → morning, 12 → noon, 1–6 → afternoon),
    "in the morning" 9:00, "afternoon" 15:00, "evening" 18:00, "tonight" 20:00

A date with no year that has already passed this year means next year.
Weekday abbreviations ("sat", "sun", "wed") are left out on purpose:
they're ordinary words too.

parse_repeat() reads weekly and monthly wording (PLAN_calendar.md Part 2,
Phase R3), and recognises the repeats the calendar doesn't keep (daily,
every other week…) so the chat route can say so instead of saving one day:

    weekly    "every Monday", "each Monday", "on Mondays", "weekly on
              Monday", "every week", "once a week", "weekly"
    monthly   "every month", "each month", "once a month", "monthly",
              "on the 5th of every month", "every month on the 5th"
    daily     "every day", "each morning", "every weekday", "daily",
              "nightly" -> repeat "daily" (not kept)
    interval  "every other week", "every 2 months", "biweekly",
              "fortnightly", "twice a month" -> repeat "interval" (not kept)

Bare "weekly"/"monthly"/"daily" count only where they say how often ("remind
me monthly to pay rent", "a weekly reminder", "…, weekly."), not as an
adjective ("the monthly budget review"). With no weekday or day named, the
series starts today (Decision R2), or on a date the text also gives
("every week starting Jan 5").
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, time, timedelta

__all__ = [
    "When", "parse_when", "parse_time", "format_when", "strip_spans",
    "Repeat", "parse_repeat",
]


@dataclass(frozen=True)
class When:
    date:  date
    time:  time | None
    spans: tuple[tuple[int, int], ...]


# ---------------------------------------------------------------------------
# Word tables
# ---------------------------------------------------------------------------

_MONTHS: dict[str, int] = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sept": 9, "sep": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}
_WEEKDAYS: dict[str, int] = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}
_NUMBER_WORDS: dict[str, int] = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12,
}

_MONTH_ALT = "|".join(sorted(_MONTHS, key=len, reverse=True))
_WEEKDAY_ALT = "|".join(_WEEKDAYS)
_NUM_ALT = r"\d{1,3}|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True))

# An optional lead-in word that belongs with the date ("on Friday",
# "by Jan 5"). Captured in the span so the title doesn't keep it.
_LEAD = r"(?:(?:on|by|for)\s+)?(?:the\s+)?"
_ORD = r"(?:st|nd|rd|th)?"
_YEAR = r"(?:,?\s*(?P<year>\d{4}))?"

_DATE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("iso", re.compile(rf"\b{_LEAD}(?P<y>\d{{4}})-(?P<m>\d{{1,2}})-(?P<d>\d{{1,2}})\b", re.I)),
    ("numeric", re.compile(
        rf"\b{_LEAD}(?P<m>\d{{1,2}})/(?P<d>\d{{1,2}})(?:/(?P<y>\d{{2}}|\d{{4}}))?\b(?!/)", re.I)),
    ("month_day", re.compile(
        rf"\b{_LEAD}(?P<mon>{_MONTH_ALT})\.?\s+(?:the\s+)?(?P<d>\d{{1,2}}){_ORD}\b{_YEAR}", re.I)),
    ("day_month", re.compile(
        rf"\b{_LEAD}(?P<d>\d{{1,2}}){_ORD}\s+(?:of\s+)?(?P<mon>{_MONTH_ALT})\b\.?{_YEAR}", re.I)),
    ("relative_day", re.compile(
        rf"\b{_LEAD}(?P<rel>the\s+day\s+after\s+tomorrow|day\s+after\s+tomorrow"
        r"|today|tonight|tomorrow|tmrw|yesterday)\b", re.I)),
    ("in_n", re.compile(
        rf"\bin\s+(?P<n>{_NUM_ALT})\s+(?P<unit>days?|weeks?|months?)\b", re.I)),
    ("next_week", re.compile(r"\b(?:for\s+)?next\s+week\b", re.I)),
    ("weekday", re.compile(
        rf"\b{_LEAD}(?:(?P<mod>this|next|coming)\s+)?(?P<wd>{_WEEKDAY_ALT})\b", re.I)),
    ("ordinal_day", re.compile(
        rf"\b(?:on\s+)?the\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)\b(?!\s+(?:of\s+)?(?:{_MONTH_ALT})\b)", re.I)),
)

_TIME_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ampm", re.compile(
        r"\b(?:at\s+|by\s+)?(?P<h>\d{1,2})(?::(?P<min>\d{2}))?\s*(?P<ap>a\.?m\.?|p\.?m\.?)(?![a-z])",
        re.I)),
    ("clock", re.compile(r"\b(?:at\s+|by\s+)?(?P<h>\d{1,2}):(?P<min>\d{2})\b(?!/)", re.I)),
    ("named", re.compile(r"\b(?:at\s+)?(?P<name>noon|midday|midnight)\b", re.I)),
    ("bare_at", re.compile(r"\bat\s+(?P<h>\d{1,2})\b(?![:/\d])(?!\s*(?:%|percent))", re.I)),
    ("part", re.compile(
        r"\b(?:(?:in\s+the|this)\s+)?(?P<part>morning|afternoon|evening)\b", re.I)),
)

_PART_TIMES: dict[str, time] = {
    "morning": time(9, 0), "afternoon": time(15, 0), "evening": time(18, 0),
}
_TONIGHT_TIME = time(20, 0)


# Repeats (Part 2, Phase R3). "Used as a repeat": end of the text or
# clause, or followed by a word that goes with how often, not a noun.
_HOW_OFTEN_AFTER = (
    r"(?=\s*(?:$|[,.;:!?)]|(?:on|at|from|starting|beginning|to|about|that|for|"
    r"until|reminder|reminders|please)\b))"
)
_WD_PLURAL = "|".join(f"{w}s" for w in _WEEKDAYS)
_INTERVAL_RE = re.compile(
    r"\bevery\s+(?:other|second|third|fourth|2nd|3rd|4th|\d+|two|three|four|five|six)\s+"
    rf"(?:days?|weeks?|months?|years?|{_WEEKDAY_ALT})\b"
    r"|\bbi-?weekly\b|\bbi-?monthly\b|\bfortnightly\b"
    r"|\b(?:twice|two\s+times|three\s+times)\s+(?:a|per|each|every)\s+(?:week|month)\b"
    # "the first Monday of every month"
    rf"|\b(?:first|second|third|fourth|last|1st|2nd|3rd|4th)\s+(?:{_WEEKDAY_ALT})\s+"
    r"(?:of\s+)?(?:every|each|the|a)\s+month\b"
    # "every Monday and Thursday", "on Mondays and Fridays"
    rf"|\b(?:every|each|on)\s+(?:{_WEEKDAY_ALT})s?\s*(?:,|and|&|or)\s*(?:{_WEEKDAY_ALT})",
    re.I,
)
# "starting/beginning/from Jan 5": the lead-in goes with the date.
_START_LEAD_RE = re.compile(r"(?:\b(?:starting|beginning|from|as\s+of)\s+(?:on\s+)?)$", re.I)
_DAILY_RE = re.compile(
    r"\b(?:every|each)\s+(?:single\s+)?(?:day|morning|afternoon|evening|night|weekday|weeknight)\b"
    r"|\bonce\s+a\s+day\b"
    rf"|\b(?:daily|nightly){_HOW_OFTEN_AFTER}",
    re.I,
)
_EVERY_WEEKDAY_RE = re.compile(
    rf"\b(?:on\s+)?(?:every|each)\s+(?P<wd>{_WEEKDAY_ALT})s?\b"
    rf"|\b(?:on\s+)?(?P<wdp>{_WD_PLURAL})\b",
    re.I,
)
_WEEKLY_RE = re.compile(
    r"\b(?:every|each|once\s+a|once\s+per|per)\s+week\b"
    rf"|\bweekly{_HOW_OFTEN_AFTER}",
    re.I,
)
_WEEKDAY_ON_RE = re.compile(rf"\b(?:on\s+)?(?P<wd>{_WEEKDAY_ALT})\b", re.I)
_MONTHLY_RE = re.compile(
    r"\b(?:every|each|once\s+a|once\s+per|per)\s+month\b"
    rf"|\bmonthly{_HOW_OFTEN_AFTER}",
    re.I,
)
_DAY_OF_MONTH_RE = re.compile(
    r"\b(?:on\s+)?the\s+(?P<d>\d{1,2})(?:st|nd|rd|th)\b(?:\s+(?:day\s+)?of\b)?"
    rf"(?!\s+(?:{_MONTH_ALT})\b)",
    re.I,
)


@dataclass(frozen=True)
class Repeat:
    """A repeat read from the text. `repeat` is "weekly" or "monthly" (kept),
    or "daily" / "interval" (not kept: `first` is None). `title_text` is the
    text with the repeat, date and time words removed."""
    repeat:     str
    first:      date | None
    time:       time | None
    title_text: str


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def parse_when(text: str, today: date) -> When | None:
    """The first date phrase in `text` (and a time, if one is given),
    relative to `today`. None when no date phrase is found; a time alone
    ("at 3pm") is not a date and returns None."""
    found = _first_date(text, today)
    if found is None:
        return None
    the_date, span, is_tonight = found

    parsed_time = parse_time(text, exclude=span)
    spans = [span]
    the_time: time | None = None
    if parsed_time is not None:
        the_time, time_span = parsed_time
        spans.append(time_span)
    elif is_tonight:
        the_time = _TONIGHT_TIME
    return When(date=the_date, time=the_time, spans=tuple(sorted(spans)))


def parse_repeat(text: str, today: date) -> Repeat | None:
    """A weekly or monthly repeat in `text`, with its first date, time and
    what's left for the title; a Repeat with repeat "daily" or "interval"
    for repeats the calendar doesn't keep; None when there's no repeat
    wording (yearly is read by the chat route as before)."""
    for kind, pattern in (("interval", _INTERVAL_RE), ("daily", _DAILY_RE)):
        if pattern.search(text):
            return Repeat(kind, None, None, text)

    weekday_m = _EVERY_WEEKDAY_RE.search(text)
    weekly_m = _WEEKLY_RE.search(text)
    monthly_m = _MONTHLY_RE.search(text)
    if weekday_m is None and weekly_m is None and monthly_m is None:
        return None

    spans: list[tuple[int, int]] = []
    weekday: int | None = None
    day_of_month: int | None = None
    if monthly_m is not None and weekday_m is None:
        repeat = "monthly"
        spans.append(monthly_m.span())
        day_m = _DAY_OF_MONTH_RE.search(text)
        if day_m is not None and 1 <= int(day_m.group("d")) <= 31:
            day_of_month = int(day_m.group("d"))
            spans.append(day_m.span())
    else:
        repeat = "weekly"
        if weekday_m is not None:
            spans.append(weekday_m.span())
            weekday = _WEEKDAYS[(weekday_m.group("wd") or weekday_m.group("wdp")[:-1]).lower()]
        if weekly_m is not None:
            spans.append(weekly_m.span())
            if weekday is None:
                rest = strip_spans(text, tuple(spans))
                on_m = _WEEKDAY_ON_RE.search(rest)
                if on_m is not None:
                    weekday = _WEEKDAYS[on_m.group("wd").lower()]
                    text, spans = rest, [_with_lead(rest, on_m.span())]

    rest = strip_spans(text, tuple(spans))
    when = parse_when(rest, today)
    start = today
    the_time: time | None = None
    if when is not None:
        start, the_time = when.date, when.time
        date_spans = list(when.spans)
        date_spans[0] = _with_lead(rest, date_spans[0])
        rest = strip_spans(rest, tuple(date_spans))
    else:
        timed = parse_time(rest)
        if timed is not None:
            the_time = timed[0]
            rest = strip_spans(rest, (timed[1],))

    if repeat == "weekly":
        first = start if weekday is None else start + timedelta(days=(weekday - start.weekday()) % 7)
    elif day_of_month is None:
        first = start
    else:
        first = _next_day_of_month(start, day_of_month)
    return Repeat(repeat, first, the_time, rest)


def _with_lead(text: str, span: tuple[int, int]) -> tuple[int, int]:
    """`span` widened to take in a "starting"/"beginning"/"from" before it."""
    lead = _START_LEAD_RE.search(text[:span[0]])
    return (lead.start(), span[1]) if lead is not None else span


def _next_day_of_month(start: date, day: int) -> date:
    """The first date on or after `start` whose day of the month is `day`
    (a month without that day is skipped, so the 31st stays the 31st)."""
    year, month = start.year, start.month
    for _ in range(13):
        candidate = _safe_date(year, month, day)
        if candidate is not None and candidate >= start:
            return candidate
        month += 1
        if month > 12:
            year, month = year + 1, 1
    raise ValueError(f"no day {day} in the next year")


def parse_time(
    text: str, exclude: tuple[int, int] | None = None,
) -> tuple[time, tuple[int, int]] | None:
    """The first time phrase in `text` outside the `exclude` span (the date
    already found), with its span. None when there is none."""
    best: tuple[int, time, tuple[int, int]] | None = None
    for kind, pattern in _TIME_PATTERNS:
        for m in pattern.finditer(text):
            if exclude and _overlaps(m.span(), exclude):
                continue
            value = _time_from_match(kind, m)
            if value is None:
                continue
            if best is None or m.start() < best[0]:
                best = (m.start(), value, m.span())
            break
    if best is None:
        return None
    return best[1], best[2]


def format_when(d: date, t: time | None = None) -> str:
    """"Friday, January 9, 2027" or "Friday, January 9, 2027 at 3:00 PM"."""
    text = f"{calendar.day_name[d.weekday()]}, {calendar.month_name[d.month]} {d.day}, {d.year}"
    if t is not None:
        hour = t.hour % 12 or 12
        text += f" at {hour}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"
    return text


def strip_spans(text: str, spans: tuple[tuple[int, int], ...]) -> str:
    """`text` with the given spans removed and the spacing tidied."""
    out, last = [], 0
    for start, end in sorted(spans):
        out.append(text[last:start])
        last = max(last, end)
    out.append(text[last:])
    joined = re.sub(r"\s+([,;:])", r"\1", "".join(out))
    joined = re.sub(r"([,;:])(?:\s*[,;:])+", r"\1", joined)
    return re.sub(r"\s{2,}", " ", joined).strip(" ,.;:-")


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------

def _first_date(text: str, today: date) -> tuple[date, tuple[int, int], bool] | None:
    best: tuple[int, date, tuple[int, int], bool] | None = None
    for kind, pattern in _DATE_PATTERNS:
        for m in pattern.finditer(text):
            if best is not None and m.start() >= best[0]:
                break
            value = _date_from_match(kind, m, today)
            if value is None:
                continue
            is_tonight = kind == "relative_day" and m.group("rel").lower() == "tonight"
            best = (m.start(), value, m.span(), is_tonight)
            break
    if best is None:
        return None
    return best[1], best[2], best[3]


def _date_from_match(kind: str, m: re.Match[str], today: date) -> date | None:
    if kind == "iso":
        return _safe_date(int(m["y"]), int(m["m"]), int(m["d"]))

    if kind == "numeric":
        month, day = int(m["m"]), int(m["d"])
        if m["y"]:
            year = int(m["y"])
            if year < 100:
                year += 2000
            return _safe_date(year, month, day)
        return _upcoming(today, month, day)

    if kind in ("month_day", "day_month"):
        month, day = _MONTHS[m["mon"].lower()], int(m["d"])
        if m["year"]:
            return _safe_date(int(m["year"]), month, day)
        return _upcoming(today, month, day)

    if kind == "relative_day":
        rel = re.sub(r"\s+", " ", m["rel"].lower())
        if rel in ("today", "tonight"):
            return today
        if rel in ("tomorrow", "tmrw"):
            return today + timedelta(days=1)
        if rel == "yesterday":
            return today - timedelta(days=1)
        return today + timedelta(days=2)    # (the) day after tomorrow

    if kind == "in_n":
        raw = m["n"].lower()
        n = int(raw) if raw.isdigit() else _NUMBER_WORDS[raw]
        unit = m["unit"].lower()
        if unit.startswith("day"):
            return today + timedelta(days=n)
        if unit.startswith("week"):
            return today + timedelta(weeks=n)
        return _add_months(today, n)

    if kind == "next_week":
        return today + timedelta(days=7)

    if kind == "weekday":
        target = _WEEKDAYS[m["wd"].lower()]
        ahead = (target - today.weekday()) % 7
        result = today + timedelta(days=ahead)
        if (m["mod"] or "").lower() == "next":
            # "next Friday" = the Friday of the following Sunday–Saturday
            # week. If the plain "Friday" already falls in that week, it is
            # the answer; if it falls in this week, go one week further.
            this_week_end = today + timedelta(days=(5 - today.weekday()) % 7)   # Saturday
            if result <= this_week_end:
                result += timedelta(days=7)
        return result

    if kind == "ordinal_day":
        day = int(m["d"])
        candidate = _safe_date(today.year, today.month, day)
        if candidate is not None and candidate >= today:
            return candidate
        first_of_month = today.replace(day=1)
        for ahead in range(1, 13):      # the next month that has that day
            nxt = _add_months(first_of_month, ahead)
            candidate = _safe_date(nxt.year, nxt.month, day)
            if candidate is not None:
                return candidate
        return None

    return None


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _upcoming(today: date, month: int, day: int) -> date | None:
    """This year's month/day, or next year's if it has already passed."""
    this_year = _safe_date(today.year, month, day)
    if this_year is not None and this_year >= today:
        return this_year
    next_year = _safe_date(today.year + 1, month, day)
    if next_year is not None:
        return next_year
    # Feb 29 with no leap year next: the next leap year.
    if month == 2 and day == 29:
        year = today.year + 1
        while not calendar.isleap(year):
            year += 1
        return date(year, 2, 29)
    return None


def _add_months(d: date, n: int) -> date:
    month_index = d.month - 1 + n
    year, month = d.year + month_index // 12, month_index % 12 + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


# ---------------------------------------------------------------------------
# Times
# ---------------------------------------------------------------------------

def _time_from_match(kind: str, m: re.Match[str]) -> time | None:
    if kind == "ampm":
        hour, minute = int(m["h"]), int(m["min"] or 0)
        if not 1 <= hour <= 12 or minute > 59:
            return None
        pm = m["ap"].lower().startswith("p")
        return time((hour % 12) + (12 if pm else 0), minute)

    if kind == "clock":
        hour, minute = int(m["h"]), int(m["min"])
        if hour > 23 or minute > 59:
            return None
        return time(hour, minute)

    if kind == "named":
        return time(0, 0) if m["name"].lower() == "midnight" else time(12, 0)

    if kind == "bare_at":
        hour = int(m["h"])
        if 7 <= hour <= 11:
            return time(hour, 0)
        if hour == 12:
            return time(12, 0)
        if 1 <= hour <= 6:
            return time(hour + 12, 0)
        return None

    if kind == "part":
        return _PART_TIMES[m["part"].lower()]

    return None


def _overlaps(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]
