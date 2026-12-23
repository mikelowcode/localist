# §27 — Calendar and Reminders

**Status: Authoritative** | **Last updated:** 2026-12-23

A small month calendar in the sidebar, plus two ways to save dates and reminders: by hand in the
calendar (no model), or by asking in chat ("remind me to call the dentist on Friday at 3pm").
Every entry is also an episodic memory that expires at the end of its day, so ordinary chat can
recall upcoming plans. Built by PLAN_calendar.md (Phases 1–4 and 6, 2026-12-23); ships in v0.2.1.
Phase 5 (macOS notifications) was optional and not built.

Decisions behind it (user, 2026-12-23):

| # | Decision |
|---|---|
| 1 | Entries live in Localist's own database. No Apple Calendar sync. |
| 2 | Alerts are in-app only, while the app is open. |
| 3 | Chat saves straight away, with an Undo button, and no confirm step. |
| 4 | Repeats: none or yearly. |
| 5 | The week starts on Sunday, with a Settings switch to Monday. |
| 7 | A reminder's memory expires at the end of its day (23:59:59 local). |
| 8 | Every entry, from any source, becomes a memory. Yearly entries never expire. |
| 9 | A new `expired` episode status, with no Reactivate. |

## 27.1 Data (schema v22)

`calendar_entries`, created by `MemoryManager._ensure_calendar_schema()`, which the fresh-install
path, the v21→v22 migration and the self-heal block all call:

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `title` | TEXT NOT NULL | 1–200 characters |
| `date` | TEXT NOT NULL | `YYYY-MM-DD`, local wall-clock date, no time-zone conversion |
| `time` | TEXT NULL | `HH:MM` 24-hour; NULL = all day |
| `kind` | TEXT | CHECK `reminder` \| `date` (an important date, like a birthday) |
| `repeat` | TEXT | CHECK `none` \| `yearly` |
| `notes` | TEXT NULL | |
| `done` | INTEGER | 0/1 |
| `source` | TEXT | CHECK `manual` (sidebar/API) \| `chat` |
| `task_id` | TEXT NULL | the chat turn that saved it |
| `episode_id` | INTEGER NULL | the linked memory (§27.4); NULL if the memory write was refused |
| `created_at`, `updated_at` | REAL | |

Index `idx_calendar_date` on `date`. The same helper adds `episodes.expires_at REAL` (§2.2).

`calendar_store.CalendarStore(db_path, memory_writer=None)` holds the CRUD (`save_entry`,
`update_entry`, `delete_entry`, `get_entry`) and the reads:

- `entries_in_range(start, end)` expands yearly entries into the range. Each occurrence carries
  `occurs_on`. A 29 February entry falls on 28 February in other years.
- `month("YYYY-MM")` returns the entries plus `marked_days`; `upcoming(days)` returns not-done
  entries from today.
- `today()` is a module function so tests can pin the date.

## 27.2 API (the non-AI way in)

In `main.py`:

| Endpoint | Does |
|---|---|
| `GET /calendar?month=YYYY-MM` | entries in that month, `marked_days`, `today` |
| `GET /calendar/upcoming?days=0..366` | not-done entries from today (`days=0` = today only) |
| `POST /calendar` | add an entry (201) |
| `PATCH /calendar/{id}` | change fields or tick `done` (only the fields sent; `done: null` is ignored) |
| `DELETE /calendar/{id}` | delete; 404 if already gone |

Bad input (an impossible date, a bad time, an empty title) is a 422 and a missing entry a 404.
The sidebar uses only these endpoints, so it never touches the planner or a model.

## 27.3 Reading dates: `calendar_dates.py`

A hand-written parser with no new dependency. `parse_when(text, today)` returns
`When(date, time, spans)`, or None.

- **Relative:** today, tomorrow, tonight, in N days/weeks/months, next week.
- **Weekdays:** "Friday", "this Friday", "next Friday". "Next X" means X in the following
  Sunday–Saturday week.
- **Written:** "Jan 5", "January 5th", "5 January", "the 12th of March". A bare "the 12th" means
  the next month that has a 12th from today.
- **Numeric:** "1/5", "1/5/2027" (month first) and ISO "2027-01-05".
- **Times:** "3pm", "3:30 pm", "15:00", noon, midnight, a bare "at N" (7–11 morning, 12 noon, 1–6 afternoon), morning
  09:00, afternoon 15:00, evening 18:00, tonight 20:00.
- **No year given and already past this year:** rolls to next year.

`format_when()` gives "Friday, January 8, 2027 at 3:00 PM"; `strip_spans()` removes the date words
from the sentence. About 60 phrasings are pinned in `tests/routing/test_calendar_dates.py`.

## 27.4 Every entry is an expiring memory

`CalendarStore` writes the memory itself whenever it holds a `memory_writer` (the API and the chat
route always pass one):

- `episode_type="reminder"`, `subject="calendar:<entry id>"`. The subject is unique, so two
  reminders never supersede each other, and editing an entry supersedes only its own old memory.
- `content` is a readable sentence: "Reminder: Call the dentist on Friday, January 8, 2027 at
  3:00 PM." or "Important date: Sam's birthday, every year on March 4."
- `source="explicit"`, written `active`. Saving is direct consent, so the write-approval gate
  (§2.11) doesn't apply. The content-safety scan (§2.10) still does.
- `expires_at` = 23:59:59 local on the entry's day; NULL for yearly entries.

Kept in step, one way only (calendar → memory):

| Calendar change | Memory |
|---|---|
| title, date, time, kind or repeat changed (not done) | a new memory supersedes the old one |
| ticked done | `expire_by_id()`: `active → expired` now |
| unticked | a new active memory |
| deleted (sidebar, or Undo in chat) | `retract_by_id()` |
| memory refused on insert | the old memory is retracted and `episode_id` set NULL; the entry is still saved |

Retracting the memory in the Episodes tab leaves the calendar entry alone. Memory calls never raise
into the calendar: the calendar is the source of truth, and the memory is a copy for recall.

**Expiry doesn't wait for a restart.** Every active-only read adds the `_NOT_EXPIRED_SQL` filter
(§2.5), so a reminder leaves recall, `MEMORY.md` and the graph at the moment it expires.
`sweep_expired_memory()` then marks such rows `expired` at the next startup (`episodes_expired` in
its result) and regenerates `MEMORY.md` when it changed anything.

**What it gives the user.** "What am I doing on Friday?" in a new conversation (P5/P6) recalls the
reminder through ordinary episodic retrieval. This was checked live on gemma4:31b-cloud on
2026-12-23.

## 27.5 Chat route

**Gate** (`calendar_chat.detect()`, called from `planner._priority2_calendar()`, which runs just
before the P2 memory command, behind `LOCALIST_CALENDAR_ENABLED`, on by default):

- **Save, strong phrase:** "remind me (to/about/of/that)", "set/create/add a reminder", "add/put/mark
  … on my calendar", "save the date", "don't let me forget". "Remind me what/who/how/when…" is a
  recall question and isn't taken. Neither are "how do I set a reminder?" and other
  how-to questions.
- **Save, memory phrase plus a date:** a phrase P2 would take ("remember that…", "make a note",
  "don't forget") goes to the calendar only with a date that is today or later and no past-tense
  wording. "Remember that my dentist appointment is Jan 5" goes to the calendar; "we decided on
  Jan 5" stays a memory.
- **List:** "my calendar/schedule/agenda/reminders" with a question or list verb, or
  "what/any (upcoming) reminders".
- **`/calendar`** at Priority 0 (§4.2), with an optional `today`, `tomorrow`, `week`, `next week`
  or `month` word.

Ranges: today, tomorrow, "this week" (to Saturday), "next week" (Sunday–Saturday), "the rest of
this month", a named day, otherwise the next 7 days. The backend always uses a Sunday week; the
Settings week-start switch only changes the sidebar grid.

**Plan fields:** `RoutingPlan.calendar_action` (`save` | `list`) and `calendar_range`.
`ControllerAgent._execute_plan()` returns `_calendar_result()` straight away. That return skips the
implicit memory extractor, so a saved reminder gets exactly one memory.

**Save.** `draft_from_text()` reads the date (§27.3) and cleans the title. It strips fillers
("can you", "please"), one save phrase, the date words, the calendar tail of "add … to my
calendar" and a leading article, then capitalises the first letter. So "remind me to call the
dentist on Friday at 3pm" gives "Call the dentist", Friday, 15:00. "Birthday" and "anniversary"
give `kind=date` and `repeat=yearly`; "save the date" gives `kind=date`.

**Model fallback**, only when the parser finds no date ("the week after Thanksgiving"). It makes
one JSON call to the active runtime (`self._runtime.infer`, resolved at request time) with today's
date and asks for `{title, date, time}`. Code checks the answer:

- It must be a real date, no more than a day back and no more than 5 years ahead.
- A past date moves to the same day next year when the request named no year. This was found
  live: the model answered three weeks in the past even when told not to.

If the check fails, the reply asks for a date and nothing is saved (`NEED_DATE`). An empty title
gives `NEED_TITLE`.

**Reply, built in code.** For example: "Saved to your calendar: **Call the dentist**, Friday,
January 8, 2027 at 3:00 PM." It adds ", repeating every year" or a note when the date has already
passed. A list is a heading plus one bullet per entry ("**Fri, Dec 25** · 9:00 AM: Water the
plants"). Metadata carries `agent: "calendar"`, `route: "calendar_save" | "calendar_list"`, the
priority, and `calendar` = `CalendarReply.metadata()`:
`{action, changed, entry, entries, range, used_model}`. A save takes about 0.1 s when the date was
read without the model.

**Persona.** The app doesn't ship a persona. A user's `persona.md` that lists the assistant's
abilities should mention the calendar, or the model may claim it can't see one (found live
2026-12-23).

## 27.6 UI (§7.44)

- **Sidebar** (`CalendarPanel.svelte`, `stores/calendar.ts`), between Settings and Tips:
  - The month grid has a collapse chevron, ‹ › arrows, and the month name to jump back to today.
  - Days with entries show their number in bold blue, faded when all of that day's entries are
    done. Only today is boxed, the open day has a soft fill, and past days are dimmed.
  - A "Today: N reminders" line appears under the grid.
  - Clicking a day opens its list (tick done, delete) and an Add form: title, time, Reminder or
    Important date, Repeats every year.
- **Reminder banner** (`ReminderBanner.svelte`, above the page): a timed reminder for today shows
  once its time passes, with Done and Dismiss. Dismiss is remembered for the day in localStorage.
  The watcher checks every 30 s, refreshes every 5 min, and again at midnight. It runs even with
  the sidebar calendar hidden, and only while the app is open.
- **Chat card** (`CalendarSavedCard.svelte`) under a reply that saved an entry, with Undo
  (`DELETE /calendar/{id}`). It shows "Removed from your calendar", or "Already removed" on a 404
  (for example, after a reload). The sidebar refreshes when `metadata.calendar.changed` is true.
- **Route labels:** "P2 · Calendar" and "P0 · /calendar".
- **Settings → General → Calendar:** "Show calendar in sidebar" and "Week starts on"
  Sunday/Monday. Both, and the panel's collapsed state, are kept in localStorage.
- **Memory → Episodes:** the Reminder type chip, an Expired filter, and an "expires <date>" or
  "expired" note (§20.13).

## 27.7 Tests

| File | Covers |
|---|---|
| `tests/memory/test_calendar_store.py` | schema, CRUD, ranges and yearly expansion, memory text, entry↔memory sync |
| `tests/api/test_calendar_api.py` | endpoints, 404/422, memory written through the API |
| `tests/routing/test_calendar_dates.py` | about 60 date and time phrasings |
| `tests/routing/test_calendar_routing.py` | gates, title cleaning, model fallback, `handle()`, planner and controller |
| `tests/memory/test_memory_manager.py::TestEpisodeExpiry` | the expiry filter on every read, `expired` listing, sweep |

Verified 2026-12-23: 3,931 backend tests passed after Phase 3 (no backend change since), and
`svelte-check` is clean. Replaying 194 stored user turns changed no route. Of 67 memory phrasings,
only the 4 dated ones move to the calendar.

## 27.8 Not built (follow-ups)

- macOS notifications (Phase 5, optional).
- Apple Calendar sync, `.ics` import/export.
- Editing or cancelling from chat ("move the dentist to Monday").
- A date given in a later message isn't joined to an earlier "remind me…".
- Weekly and monthly repeats, a full-page calendar view, today's reminders in the daily news brief.
- The follow-up checker (§7.42) still refuses suggested buttons that mention reminders or the
  calendar. That's deliberate: a button shouldn't save to the calendar on the model's suggestion.
