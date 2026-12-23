"""
The sidebar calendar's store: reminders and important dates in the
calendar_entries table (schema v22, PLAN_calendar.md, Phase 1, 2026-12-23).

Every way in (the sidebar through the /calendar API, and the chat route in
Phase 3) goes through save_entry() / update_entry() / delete_entry().

Each entry is also an episodic memory (Phase 2, PLAN_calendar.md §5), when
the store is given an EpisodicMemoryWriter: type "reminder", subject
"calendar:<entry id>", a readable sentence as content, and expires_at at the
end of the entry's day (repeating entries never expire). The calendar is the
source of truth and changes flow one way, calendar to memory:

    save                      -> insert a memory, keep its id in episode_id
    change title/date/time/   -> insert again; the same subject supersedes
      kind/repeat (not done)     the old memory
    tick done                 -> expire the memory now (one-off entries)
    untick done               -> insert a fresh memory (one-off entries)
    delete                    -> retract the memory

Done is kept per occurrence for repeating entries (schema v23,
PLAN_calendar.md Part 2, Phase R1): ticking this year's birthday records
(entry, day) in calendar_done and leaves next year open; the series' memory,
which never expires, is left alone. calendar_entries.done is used for one-off
entries only and stays 0 on repeating ones. Before v23 a single done flag
covered every year of a yearly entry, so ticking one birthday hid all later
ones and expired a memory that was meant never to expire.

A memory the content-safety scan rejects leaves episode_id NULL; the entry
is still saved. Retracting the memory in the Episodes tab leaves the entry.

Dates are local wall-clock dates ("YYYY-MM-DD") and times "HH:MM" (24-hour),
with no time zone conversion: a reminder for 3 PM on 9 January is shown and
due at 3 PM on 9 January wherever the Mac is.

Repeating entries are stored once, on their first date, and expanded by
entries_in_range() from then on (PLAN_calendar.md Part 2, Phase R2):

    weekly    every 7 days, the same weekday
    monthly   the same day of the month; a 29th-31st falls on the last day
              of a shorter month (Jan 31 -> Feb 28 -> Mar 31)
    yearly    the same day each year; 29 February falls on 28 February in
              other years

A repeating entry's memory never expires: the series stays true until the
entry is deleted.
"""

from __future__ import annotations

import calendar
import logging
import re
import sqlite3
import threading
import time as _time
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from datetime import time as dtime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .calendar_dates import format_when

if TYPE_CHECKING:
    from .memory_manager import EpisodicMemoryWriter

logger = logging.getLogger(__name__)

__all__ = [
    "CalendarEntry", "CalendarOccurrence", "CalendarStore",
    "VALID_KINDS", "VALID_REPEATS", "VALID_SOURCES", "TITLE_MAX", "NOTES_MAX",
    "MEMORY_EPISODE_TYPE", "memory_subject", "memory_content", "memory_expires_at",
    "today", "occurrences_between", "is_occurrence", "last_occurrence_on_or_before",
    "repeat_phrase", "ordinal",
]

VALID_KINDS:   frozenset[str] = frozenset({"reminder", "date"})
VALID_REPEATS: frozenset[str] = frozenset({"none", "weekly", "monthly", "yearly"})
VALID_SOURCES: frozenset[str] = frozenset({"manual", "chat"})
TITLE_MAX = 200
NOTES_MAX = 2000

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_EDITABLE = ("title", "date", "time", "kind", "repeat", "notes", "done")
# The fields the memory's sentence (or its expiry) is built from. Notes stay
# out of the memory.
_REMEMBERED = ("title", "date", "time", "kind", "repeat")
MEMORY_EPISODE_TYPE = "reminder"


def today() -> date:
    """The local date. A function so tests (and the API) can patch it."""
    return date.today()


@dataclass(frozen=True)
class CalendarEntry:
    id:         int
    title:      str
    date:       str
    time:       str | None
    kind:       str
    repeat:     str
    notes:      str | None
    done:       bool
    source:     str
    task_id:    str | None
    episode_id: int | None
    created_at: float
    updated_at: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CalendarOccurrence:
    """One entry on one day. `occurs_on` differs from `entry.date` only for a
    repeating entry shown on a later day. `done` is this occurrence's own
    state: the row's flag for a one-off entry, calendar_done for a repeating
    one."""
    entry:     CalendarEntry
    occurs_on: str
    done:      bool = False

    def to_dict(self) -> dict[str, Any]:
        return {**self.entry.to_dict(), "occurs_on": self.occurs_on, "done": self.done}


class CalendarStore:
    """Reads and writes calendar_entries. Opens its own connection per call,
    like EpisodicMemoryWriter; the table itself is created by MemoryManager
    (_ensure_calendar_schema). With `memory_writer`, each entry is also kept
    as an episodic memory (see the module docstring); without one, only the
    calendar is written."""

    def __init__(
        self,
        db_path:       Path | str,
        memory_writer: "EpisodicMemoryWriter | None" = None,
    ) -> None:
        self._db_path = Path(db_path)
        self._lock = threading.Lock()
        self._memory = memory_writer

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    # -- writes --------------------------------------------------------------

    def save_entry(
        self,
        title:   str,
        date:    str | date,
        time:    str | None = None,
        kind:    str = "reminder",
        repeat:  str = "none",
        notes:   str | None = None,
        source:  str = "manual",
        task_id: str | None = None,
    ) -> CalendarEntry:
        """Add an entry and return it. Raises ValueError on bad input."""
        fields = _clean({
            "title": title, "date": date, "time": time, "kind": kind,
            "repeat": repeat, "notes": notes,
        })
        if source not in VALID_SOURCES:
            raise ValueError(f"source must be one of {sorted(VALID_SOURCES)}, got {source!r}")
        now = _time.time()
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    INSERT INTO calendar_entries
                        (title, date, time, kind, repeat, notes, done, source,
                         task_id, episode_id, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, NULL, ?, ?)
                    """,
                    (fields["title"], fields["date"], fields["time"], fields["kind"],
                     fields["repeat"], fields["notes"], source, task_id, now, now),
                )
                conn.commit()
                entry_id = cur.lastrowid
            finally:
                conn.close()
        entry = self.get_entry(entry_id)
        assert entry is not None
        return self._remember(entry)

    def update_entry(
        self, entry_id: int, occurs_on: str | date | None = None, **changes: Any,
    ) -> CalendarEntry | None:
        """Change some of title/date/time/kind/repeat/notes/done. Returns the
        updated entry, or None if there is no such entry. Raises ValueError
        on bad input or an unknown field. `time=None` clears the time.

        `done` on a repeating entry ticks one occurrence, so it needs
        `occurs_on`, a day the entry falls on (ValueError otherwise); the
        entry's memory is left alone. On a one-off entry `occurs_on` may be
        given but must be the entry's date. Moving a repeating entry's date
        or repeat clears its ticked occurrences, which no longer line up."""
        unknown = set(changes) - set(_EDITABLE)
        if unknown:
            raise ValueError(f"cannot change {sorted(unknown)}; editable: {list(_EDITABLE)}")
        if not changes:
            return self.get_entry(entry_id)
        before = self.get_entry(entry_id)
        if before is None:
            return None
        done = changes.pop("done", None)
        fields = _clean(changes, partial=True)
        repeat_after = fields.get("repeat", before.repeat)
        date_after = date.fromisoformat(fields.get("date", before.date))
        tick_on: date | None = None
        if done is not None and repeat_after != "none":
            if occurs_on is None:
                raise ValueError(
                    "occurs_on is required to tick a repeating entry: done is kept "
                    "per occurrence"
                )
            tick_on = date.fromisoformat(_clean_date(occurs_on))
            if not is_occurrence(date_after, repeat_after, tick_on):
                raise ValueError(
                    f"{tick_on.isoformat()} is not a day this entry falls on"
                )
        elif done is not None:
            if occurs_on is not None and _clean_date(occurs_on) != date_after.isoformat():
                raise ValueError(
                    f"occurs_on must be the entry's date ({date_after.isoformat()}) "
                    "for an entry that doesn't repeat"
                )
            fields["done"] = 1 if bool(done) else 0
        moved = repeat_after != before.repeat or date_after.isoformat() != before.date
        if repeat_after != "none" and before.done and "done" not in fields:
            # A ticked one-off entry that now repeats: keep the tick on that
            # one day, in calendar_done, and open the rest of the series.
            fields["done"] = 0
        fields["updated_at"] = _time.time()
        assignments = ", ".join(f"{name} = ?" for name in fields)
        with self._lock:
            conn = self._connect()
            try:
                count = conn.execute(
                    f"UPDATE calendar_entries SET {assignments} WHERE id = ?",
                    (*fields.values(), entry_id),
                ).rowcount
                if count and moved:
                    conn.execute("DELETE FROM calendar_done WHERE entry_id = ?", (entry_id,))
                if (count and repeat_after != "none" and before.done
                        and before.repeat == "none" and date_after.isoformat() == before.date):
                    conn.execute(
                        "INSERT OR IGNORE INTO calendar_done (entry_id, occurs_on, done_at) "
                        "VALUES (?, ?, ?)",
                        (entry_id, before.date, _time.time()),
                    )
                if count and tick_on is not None:
                    if done:
                        conn.execute(
                            "INSERT OR IGNORE INTO calendar_done (entry_id, occurs_on, done_at) "
                            "VALUES (?, ?, ?)",
                            (entry_id, tick_on.isoformat(), _time.time()),
                        )
                    else:
                        conn.execute(
                            "DELETE FROM calendar_done WHERE entry_id = ? AND occurs_on = ?",
                            (entry_id, tick_on.isoformat()),
                        )
                conn.commit()
            finally:
                conn.close()
        after = self.get_entry(entry_id) if count else None
        if after is None:
            return None
        return self._sync_memory(before, after)

    def delete_entry(self, entry_id: int) -> CalendarEntry | None:
        """Delete an entry. Returns what was deleted (Phase 2 retracts its
        memory from it), or None if there was no such entry."""
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT * FROM calendar_entries WHERE id = ?", (entry_id,)
                ).fetchone()
                if row is None:
                    return None
                conn.execute("DELETE FROM calendar_entries WHERE id = ?", (entry_id,))
                conn.execute("DELETE FROM calendar_done WHERE entry_id = ?", (entry_id,))
                conn.commit()
            finally:
                conn.close()
        deleted = _entry(row)
        if self._memory is not None and deleted.episode_id is not None:
            self._call_memory("retract_by_id", deleted.episode_id)
        return deleted

    # -- the linked memory ---------------------------------------------------

    def _sync_memory(self, before: CalendarEntry, after: CalendarEntry) -> CalendarEntry:
        """Bring the entry's memory in line after an update."""
        if self._memory is None:
            return after
        # Only one-off entries use the row's done flag (a repeating entry's
        # ticks are per occurrence and leave its memory alone).
        if after.done and not before.done and after.repeat == "none":
            if after.episode_id is not None:
                self._call_memory("expire_by_id", after.episode_id)
            return after
        if before.done and not after.done:
            return self._remember(after)
        if not after.done and any(
            getattr(before, name) != getattr(after, name) for name in _REMEMBERED
        ):
            return self._remember(after)
        return after

    def _remember(self, entry: CalendarEntry) -> CalendarEntry:
        """Write `entry`'s memory (superseding any earlier one with the same
        subject) and store its id in episode_id. If the write is refused or
        fails, the old memory (if any) is retracted rather than left saying
        something out of date, and episode_id becomes NULL."""
        if self._memory is None:
            return entry
        episode_id = self._call_memory(
            "insert",
            episode_type    = MEMORY_EPISODE_TYPE,
            subject         = memory_subject(entry.id),
            content         = memory_content(entry),
            source          = "explicit",
            confidence      = 1.0,
            task_id         = entry.task_id,
            project_context = "general",
            expires_at      = memory_expires_at(entry),
        )
        if episode_id is None:
            logger.warning(
                "CalendarStore: no memory written for calendar entry %d "
                "(refused by content safety, or the write failed).", entry.id,
            )
            if entry.episode_id is not None:
                self._call_memory("retract_by_id", entry.episode_id)
        if episode_id == entry.episode_id:
            return entry
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "UPDATE calendar_entries SET episode_id = ? WHERE id = ?",
                    (episode_id, entry.id),
                )
                conn.commit()
            finally:
                conn.close()
        refreshed = self.get_entry(entry.id)
        return refreshed if refreshed is not None else entry

    def _call_memory(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """Call the memory writer; a failure there is logged, never raised,
        so the calendar write it follows still counts."""
        try:
            return getattr(self._memory, method)(*args, **kwargs)
        except Exception as exc:
            logger.warning("CalendarStore: memory %s failed (%s).", method, exc)
            return None

    # -- reads ---------------------------------------------------------------

    def get_entry(self, entry_id: int) -> CalendarEntry | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM calendar_entries WHERE id = ?", (entry_id,)
            ).fetchone()
        finally:
            conn.close()
        return _entry(row) if row is not None else None

    def entries_in_range(
        self, start: date, end: date, include_done: bool = True,
    ) -> list[CalendarOccurrence]:
        """Every occurrence from `start` to `end`, both included, in date
        order (all-day entries before timed ones on the same day). Repeating
        entries appear on each of their days from their own date on, each
        with its own done state."""
        if end < start:
            return []
        done_clause = "" if include_done else " AND done = 0"
        conn = self._connect()
        try:
            one_off = conn.execute(
                f"SELECT * FROM calendar_entries WHERE repeat = 'none' "
                f"AND date BETWEEN ? AND ?{done_clause}",
                (start.isoformat(), end.isoformat()),
            ).fetchall()
            repeating = conn.execute(
                "SELECT * FROM calendar_entries WHERE repeat != 'none' AND date <= ?",
                (end.isoformat(),),
            ).fetchall()
            ticked: set[tuple[int, str]] = set()
            if repeating:
                ticked = {
                    (r["entry_id"], r["occurs_on"]) for r in conn.execute(
                        "SELECT entry_id, occurs_on FROM calendar_done "
                        "WHERE occurs_on BETWEEN ? AND ?",
                        (start.isoformat(), end.isoformat()),
                    ).fetchall()
                }
        finally:
            conn.close()

        occurrences = [
            CalendarOccurrence(_entry(r), r["date"], bool(r["done"])) for r in one_off
        ]
        for row in repeating:
            entry = _entry(row)
            for on in occurrences_between(date.fromisoformat(entry.date), entry.repeat, start, end):
                done = (entry.id, on.isoformat()) in ticked
                if done and not include_done:
                    continue
                occurrences.append(CalendarOccurrence(entry, on.isoformat(), done))
        occurrences.sort(key=lambda o: (o.occurs_on, o.entry.time or "", o.entry.id))
        return occurrences

    def get_occurrence(self, entry_id: int, occurs_on: str | date | None = None) -> CalendarOccurrence | None:
        """The entry on one of its days, with that day's done state; its
        own date when `occurs_on` is None. None if there's no such entry or
        it doesn't fall on that day."""
        entry = self.get_entry(entry_id)
        if entry is None:
            return None
        on = date.fromisoformat(_clean_date(occurs_on)) if occurs_on is not None \
            else date.fromisoformat(entry.date)
        if not is_occurrence(date.fromisoformat(entry.date), entry.repeat, on):
            return None
        if entry.repeat == "none":
            return CalendarOccurrence(entry, on.isoformat(), entry.done)
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT 1 FROM calendar_done WHERE entry_id = ? AND occurs_on = ?",
                (entry_id, on.isoformat()),
            ).fetchone()
        finally:
            conn.close()
        return CalendarOccurrence(entry, on.isoformat(), row is not None)

    def month(self, year: int, month: int) -> list[CalendarOccurrence]:
        last = calendar.monthrange(year, month)[1]
        return self.entries_in_range(date(year, month, 1), date(year, month, last))

    def upcoming(self, start: date, days: int) -> list[CalendarOccurrence]:
        """Not-done occurrences from `start` through the next `days` days."""
        return self.entries_in_range(
            start, start + timedelta(days=max(0, days)), include_done=False,
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def memory_subject(entry_id: int) -> str:
    """The memory's subject: stable and unique per entry, so editing an entry
    supersedes its own memory and no two reminders replace each other."""
    return f"calendar:{entry_id}"


def memory_content(entry: CalendarEntry) -> str:
    """The sentence stored as the memory, e.g. "Reminder: Call the dentist
    on Friday, January 8, 2027 at 3:00 PM." or "Important date: Sam's
    birthday, every year on March 4."."""
    label = "Important date" if entry.kind == "date" else "Reminder"
    on = date.fromisoformat(entry.date)
    at = _parse_hhmm(entry.time)
    if entry.repeat != "none":
        when = repeat_phrase(on, entry.repeat)
        if at is not None:
            when += " at " + format_when(on, at).split(" at ", 1)[1]
        return f"{label}: {entry.title}, {when}."
    return f"{label}: {entry.title} on {format_when(on, at)}."


def repeat_phrase(first: date, repeat: str) -> str:
    """"every Monday", "monthly on the 23rd", "every year on March 4"."""
    if repeat == "weekly":
        return f"every {calendar.day_name[first.weekday()]}"
    if repeat == "monthly":
        return f"monthly on the {ordinal(first.day)}"
    if repeat == "yearly":
        return f"every year on {calendar.month_name[first.month]} {first.day}"
    raise ValueError(f"not a repeat: {repeat!r}")


def ordinal(n: int) -> str:
    """1st, 2nd, 3rd, 4th, 11th, 12th, 13th, 21st, 22nd, 23rd, 31st."""
    suffix = "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def memory_expires_at(entry: CalendarEntry) -> float | None:
    """End of the entry's day, local time (Decision 7), as epoch seconds.
    None for repeating entries, which stay true (Decision 8; weekly and
    monthly, Part 2)."""
    if entry.repeat != "none":
        return None
    on = date.fromisoformat(entry.date)
    return datetime.combine(on, dtime(23, 59, 59)).timestamp()


def _parse_hhmm(value: str | None) -> dtime | None:
    if not value:
        return None
    hour, minute = value.split(":")
    return dtime(int(hour), int(minute))


def _entry(row: sqlite3.Row) -> CalendarEntry:
    return CalendarEntry(
        id=row["id"], title=row["title"], date=row["date"], time=row["time"],
        kind=row["kind"], repeat=row["repeat"], notes=row["notes"],
        done=bool(row["done"]), source=row["source"], task_id=row["task_id"],
        episode_id=row["episode_id"], created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _in_year(first: date, year: int) -> date:
    day = min(first.day, calendar.monthrange(year, first.month)[1])
    return date(year, first.month, day)


def _in_month(first: date, year: int, month: int) -> date:
    """`first`'s day of the month in year/month, or that month's last day."""
    day = min(first.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _month_index(d: date) -> int:
    return d.year * 12 + d.month - 1


def occurrences_between(first: date, repeat: str, start: date, end: date) -> list[date]:
    """The days from `start` to `end` (both included) an entry starting on
    `first` falls on, never before `first`."""
    if end < start or end < first:
        return []
    if repeat == "none":
        return [first] if start <= first <= end else []
    if repeat == "weekly":
        begin = max(start, first)
        on = begin + timedelta(days=(first.weekday() - begin.weekday()) % 7)
        days: list[date] = []
        while on <= end:
            days.append(on)
            on += timedelta(days=7)
        return days
    if repeat == "monthly":
        months = range(_month_index(max(start, first)), _month_index(end) + 1)
        found = (_in_month(first, i // 12, i % 12 + 1) for i in months)
        return [d for d in found if start <= d <= end and d >= first]
    if repeat == "yearly":
        found = (_in_year(first, year) for year in range(max(start.year, first.year), end.year + 1))
        return [d for d in found if start <= d <= end and d >= first]
    raise ValueError(f"unknown repeat {repeat!r}")


def is_occurrence(first: date, repeat: str, on: date) -> bool:
    """Whether an entry starting on `first` falls on `on`."""
    return on in occurrences_between(first, repeat, on, on)


def last_occurrence_on_or_before(first: date, repeat: str, day: date) -> date:
    """The entry's latest day on or before `day`; its first date when that
    is still to come."""
    if repeat == "none" or day <= first:
        return first
    if repeat == "weekly":
        return first + timedelta(days=(day - first).days // 7 * 7)
    if repeat == "monthly":
        this_month = _in_month(first, day.year, day.month)
        if this_month <= day:
            return this_month
        prev = _month_index(day) - 1
        return _in_month(first, prev // 12, prev % 12 + 1)
    if repeat == "yearly":
        this_year = _in_year(first, day.year)
        return this_year if this_year <= day else _in_year(first, day.year - 1)
    raise ValueError(f"unknown repeat {repeat!r}")


def _clean(fields: dict[str, Any], partial: bool = False) -> dict[str, Any]:
    """Check and normalise entry fields. Raises ValueError."""
    out: dict[str, Any] = {}
    if "title" in fields or not partial:
        title = (fields.get("title") or "").strip()
        title = re.sub(r"\s+", " ", title)
        if not title:
            raise ValueError("title must not be empty")
        if len(title) > TITLE_MAX:
            raise ValueError(f"title must be at most {TITLE_MAX} characters")
        out["title"] = title
    if "date" in fields or not partial:
        out["date"] = _clean_date(fields.get("date"))
    if "time" in fields or not partial:
        out["time"] = _clean_time(fields.get("time"))
    if "kind" in fields or not partial:
        kind = fields.get("kind") or "reminder"
        if kind not in VALID_KINDS:
            raise ValueError(f"kind must be one of {sorted(VALID_KINDS)}, got {kind!r}")
        out["kind"] = kind
    if "repeat" in fields or not partial:
        repeat = fields.get("repeat") or "none"
        if repeat not in VALID_REPEATS:
            raise ValueError(f"repeat must be one of {sorted(VALID_REPEATS)}, got {repeat!r}")
        out["repeat"] = repeat
    if "notes" in fields or not partial:
        notes = (fields.get("notes") or "").strip() or None
        if notes is not None and len(notes) > NOTES_MAX:
            raise ValueError(f"notes must be at most {NOTES_MAX} characters")
        out["notes"] = notes
    return out


def _clean_date(value: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        raise ValueError(f"date must be YYYY-MM-DD, got {value!r}")
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        raise ValueError(f"date is not a real date: {value!r}") from None


def _clean_time(value: Any) -> str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if hasattr(value, "hour") and hasattr(value, "minute"):
        return f"{value.hour:02d}:{value.minute:02d}"
    if not isinstance(value, str) or not _TIME_RE.match(value.strip()):
        raise ValueError(f"time must be HH:MM (24-hour), got {value!r}")
    return value.strip()
