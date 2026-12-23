# §27 — Calendar and Reminders

**Status: Authoritative** | **Last updated:** 2026-12-23

A small month calendar in the sidebar, plus two ways to save dates and reminders: by hand in the
calendar (no model), or by asking in chat ("remind me to call the dentist on Friday at 3pm").
Every entry is also an episodic memory, which for a one-off entry expires at the end of its day
(a repeating entry's never does), so ordinary chat can recall upcoming plans. Built by PLAN_calendar.md (Phases 1–4 and 6, 2026-12-23); ships in v0.2.1.
Phase 5 (macOS notifications) was optional and not built. **Part 2** (Phases R1–R5, the same day)
added weekly and monthly repeats and made done per occurrence, which fixed a bug in yearly entries
(§27.9).

Decisions behind it (user, 2026-12-23):

| # | Decision |
|---|---|
| 1 | Entries live in Localist's own database. No Apple Calendar sync. |
| 2 | Alerts are in-app only, while the app is open. |
| 3 | Chat saves straight away, with an Undo button, and no confirm step. |
| 4 | Repeats: none or yearly. *(Part 2: weekly and monthly added, §27.9.)* |
| 5 | The week starts on Sunday, with a Settings switch to Monday. |
| 7 | A reminder's memory expires at the end of its day (23:59:59 local). |
| 8 | Every entry, from any source, becomes a memory. Yearly entries never expire *(Part 2: nor do weekly and monthly ones)*. |
| 9 | A new `expired` episode status, with no Reactivate. |
| R1 | No daily repeats: "every day" is answered with a plain refusal and nothing is saved. |
| R2 | "Every week" / "every month" with no day named starts today, and the reply says so. |
| R3 | No end date; deleting the entry ends the series. |
| R4 | The yearly done fix ships with weekly and monthly, not on its own. |

## 27.1 Data (schema v22, v23)

`calendar_entries` and `calendar_done`, created by `MemoryManager._ensure_calendar_schema()`, which
the fresh-install path, the v21→v22 and v22→v23 migrations and the self-heal block all call:

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK | |
| `title` | TEXT NOT NULL | 1–200 characters |
| `date` | TEXT NOT NULL | `YYYY-MM-DD`, local wall-clock date, no time-zone conversion |
| `time` | TEXT NULL | `HH:MM` 24-hour; NULL = all day |
| `kind` | TEXT | CHECK `reminder` \| `date` (an important date, like a birthday) |
| `repeat` | TEXT | CHECK `none` \| `weekly` \| `monthly` \| `yearly` (v23; v22 had none/yearly) |
| `notes` | TEXT NULL | |
| `done` | INTEGER | 0/1, one-off entries only; always 0 on a repeating entry (see `calendar_done`) |
| `source` | TEXT | CHECK `manual` (sidebar/API) \| `chat` |
| `task_id` | TEXT NULL | the chat turn that saved it |
| `episode_id` | INTEGER NULL | the linked memory (§27.4); NULL if the memory write was refused |
| `created_at`, `updated_at` | REAL | |

Index `idx_calendar_date` on `date`. The same helper adds `episodes.expires_at REAL` (§2.2).

`calendar_done(entry_id, occurs_on, done_at)`, primary key `(entry_id, occurs_on)` (v23): one row
per ticked occurrence of a repeating entry. It has no foreign key on purpose, because the v23
rebuild drops `calendar_entries` and a cascade would empty it; `delete_entry()` removes an entry's
rows itself. See §27.9 for the v23 migration.

`calendar_store.CalendarStore(db_path, memory_writer=None)` holds the CRUD (`save_entry`,
`update_entry`, `delete_entry`, `get_entry`) and the reads:

- `entries_in_range(start, end)` expands repeating entries into the range. Each occurrence
  carries `occurs_on` and its own `done`:
  - weekly: every 7 days from `date`;
  - monthly: the same day of the month, or the month's last day for the 29th–31st
    (Jan 31 → Feb 28 → Mar 31);
  - yearly: the same day each year, with 29 February on 28 February in other years.
  No occurrence comes before `date`. Module helpers `occurrences_between()`, `is_occurrence()` and
  `last_occurrence_on_or_before()` hold these rules.
- `get_occurrence(id, occurs_on)` returns one occurrence with its done state.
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
| `PATCH /calendar/{id}` | change fields or tick `done` (only the fields sent; `done: null` is ignored). A repeating entry's `done` needs `occurs_on`, a day it falls on (422 otherwise), and the answer is that occurrence. On a one-off entry, `occurs_on` must be its date if given. |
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

**Repeats** (Part 2, R3): `parse_repeat(text, today)` returns
`Repeat(repeat, first, time, title_text)`, or None.

- **Weekly:** "every/each Monday", "on Mondays", "weekly on Monday", "every week", "once a week".
- **Monthly:** "every/each month", "once a month", "on the 5th of every month", "every month on
  the 1st".
- **First date:** a named weekday or day starts on its next occurrence (today if today is that
  day). With none named, the series starts today (Decision R2), or on a date the text also gives
  ("every week starting Jan 5"; "starting/beginning/from" goes with the date). A monthly 31st
  anchors on a month that has a 31st, so it stays the 31st.
- **Adjectives stay one-off.** Bare "weekly", "monthly" and "daily" count only where they say how
  often: at the end, before punctuation, or before on/at/from/starting/to/about/reminder…. So
  "the monthly budget review on Friday" is a single reminder.
- **Not kept** (`first` is None): `daily` ("every day/morning/night/weekday", "daily", "once a
  day") and `interval` ("every other Friday", "every 2 weeks", biweekly, fortnightly, "twice a
  month", "the first Monday of every month", "every Monday and Thursday").
- Yearly wording ("every year", birthdays) is still read by the chat route, not here.

## 27.4 Every entry is an expiring memory

`CalendarStore` writes the memory itself whenever it holds a `memory_writer` (the API and the chat
route always pass one):

- `episode_type="reminder"`, `subject="calendar:<entry id>"`. The subject is unique, so two
  reminders never supersede each other, and editing an entry supersedes only its own old memory.
- `content` is a readable sentence: "Reminder: Call the dentist on Friday, January 8, 2027 at
  3:00 PM." or "Important date: Sam's birthday, every year on March 4."
- `source="explicit"`, written `active`. Saving is direct consent, so the write-approval gate
  (§2.11) doesn't apply. The content-safety scan (§2.10) still does.
- `expires_at` = 23:59:59 local on the entry's day; NULL for any repeating entry. A series reads
  "Reminder: Write a LinkedIn post, every Monday at 9:00 AM." or "…, monthly on the 23rd."
  (`repeat_phrase()`, `ordinal()`).

Kept in step, one way only (calendar → memory):

| Calendar change | Memory |
|---|---|
| title, date, time, kind or repeat changed (not done) | a new memory supersedes the old one |
| one-off entry ticked done | `expire_by_id()`: `active → expired` now |
| one-off entry unticked | a new active memory |
| one occurrence of a repeating entry ticked or unticked | nothing (the series is still true) |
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
  "don't forget") goes to the calendar only with a date that is today or later, or a weekly or
  monthly repeat, and no past-tense wording. "Remember that my dentist appointment is Jan 5" goes
  to the calendar; "we decided on Jan 5" stays a memory.
- "set a weekly/monthly/recurring reminder…" counts as a strong save phrase.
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
give `kind=date` and `repeat=yearly`; "save the date" gives `kind=date`. `parse_repeat()` runs
first. A weekly or monthly repeat sets the date, time and `repeat`, and its words come out of the
title, so "remind me every Monday to write a LinkedIn post" gives "Write a LinkedIn post", weekly
from the next Monday.

**Repeats it can't keep** (Decision R1) save nothing and call no model. The reply is `NO_DAILY`
("Daily repeats aren't supported yet…") or `NO_INTERVAL` ("…not on a pattern like that yet"),
with action `unsupported_repeat`.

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
passed. A weekly or monthly save reads "…, every Monday at 9:00 AM, starting Monday, December 28,
2026." or "…, monthly on the 23rd, starting today." A list is a heading plus one bullet per
occurrence ("**Fri, Dec 25** · 9:00 AM: Water the plants"), tagged "(every week)", "(every
month)" or "(every year)", and "(done)" per occurrence. Metadata carries `agent: "calendar"`, `route: "calendar_save" | "calendar_list"`, the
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
  - Clicking a day opens its list (tick done, delete; repeating entries tagged "every week",
    "every month" or "every year") and an Add form: title, time, Reminder or Important date, and
    a Repeats menu ("Doesn't repeat", "Weekly · Mon", "Monthly · 23rd", "Yearly · Dec 23", named
    from the open day).
  - Ticking, in the day list or the banner, sends `occurs_on`, so only that day is done.
- **Reminder banner** (`ReminderBanner.svelte`, above the page): a timed reminder for today shows
  once its time passes, with Done and Dismiss. Dismiss is remembered for the day in localStorage.
  The watcher checks every 30 s, refreshes every 5 min, and again at midnight. It runs even with
  the sidebar calendar hidden, and only while the app is open.
- **Chat card** (`CalendarSavedCard.svelte`) under a reply that saved an entry, with Undo
  (`DELETE /calendar/{id}`). It shows "Removed from your calendar", or "Already removed" on a 404
  (for example, after a reload). A series reads "Every Monday · from Mon, Dec 28 · 9:00 AM". The
  sidebar refreshes when `metadata.calendar.changed` is true.
- **Route labels:** "P2 · Calendar" and "P0 · /calendar".
- **Settings → General → Calendar:** "Show calendar in sidebar" and "Week starts on"
  Sunday/Monday. Both, and the panel's collapsed state, are kept in localStorage.
- **Memory → Episodes:** the Reminder type chip, an Expired filter, and an "expires <date>" or
  "expired" note (§20.13).

## 27.7 Tests

| File | Covers |
|---|---|
| `tests/memory/test_calendar_store.py` | schema (v22, v23 rebuild and migration), CRUD, ranges and weekly/monthly/yearly expansion, per-occurrence done, memory text, entry↔memory sync |
| `tests/api/test_calendar_api.py` | endpoints, 404/422, memory written through the API, `occurs_on`, weekly/monthly |
| `tests/routing/test_calendar_dates.py` | about 60 date and time phrasings, plus `parse_repeat()` (weekly, monthly, daily, other patterns, adjectives) |
| `tests/routing/test_calendar_routing.py` | gates, title cleaning, model fallback, `handle()`, repeats from chat, planner and controller |
| `tests/memory/test_memory_manager.py::TestEpisodeExpiry` | the expiry filter on every read, `expired` listing, sweep |

Verified 2026-12-23: 3,931 backend tests passed after Phase 3, and 4,107 after Part 2's R3 (no
backend change in R4); `svelte-check` is clean. Replaying the stored user turns changed no route
(194 after Phase 3; 195 after R3, compared with the last commit in a git worktree). Of 67 memory
phrasings, only the 4 dated ones move to the calendar, both times.

## 27.8 Not built (follow-ups)

- macOS notifications (Phase 5, optional).
- Apple Calendar sync, `.ics` import/export.
- Editing or cancelling from chat ("move the dentist to Monday").
- A date given in a later message isn't joined to an earlier "remind me…".
- Daily repeats, every-other-week and "first Monday" patterns, and end dates (Decisions R1, R3).
- A full-page calendar view, and today's reminders in the daily news brief.
- The follow-up checker (§7.42) still refuses suggested buttons that mention reminders or the
  calendar. That's deliberate: a button shouldn't save to the calendar on the model's suggestion.

## 27.9 Part 2: weekly and monthly repeats, done per occurrence (2026-12-23)

The user asked how "a monthly reminder to pay your Claude Code subscription" or "a weekly reminder
to write a LinkedIn post" would be handled. Run through the code, chat saved one day with titles
like "Every to write a LinkedIn post", or asked for a date. At the same time a bug turned up:
`done` was one flag per entry, so ticking this year's birthday marked every future year done and
dropped it from `upcoming()`. It also expired a memory that was meant never to expire.

- **R1 (schema v23):**
  - `calendar_done`, and per-occurrence ticks with `occurs_on`; occurrence ticks leave the memory
    alone.
  - `_widen_calendar_repeat()` rebuilds a v22 `calendar_entries` with the wider CHECK (SQLite
    can't alter a CHECK). It keeps rows, ids and the AUTOINCREMENT counter, so an old id, and the
    memory subject `calendar:<id>`, is never reused.
  - `_move_repeating_done()` moves a ticked repeating entry's tick to its latest day up to today,
    clears the flag, and brings back the memory the tick had expired.
  - Moving an entry's date or repeat clears its ticks. A ticked one-off entry that becomes yearly
    keeps that one day ticked.
- **R2:** weekly and monthly in the store and API, and series memories that never expire.
- **R3:** `parse_repeat()`, `NO_DAILY` / `NO_INTERVAL`, and repeat tags in replies and lists.
- **R4:** the Repeats menu, list tags and the card's wording.

**Live** (real DB, 2026-12-23):
- The dev backend's `--reload` applied v22→v23 the moment `memory_manager.py` was saved, before the
  planned backup. Checked straight after: the user's 2 entries, their ids, the counter and the
  memories were intact, and `integrity_check` was ok.
- A yearly entry ticked for 2026 stayed open in 2027 with its memory active.
- A weekly Monday and a monthly-23rd entry marked the right January days, and ticking one week
  dropped only that week.
- From chat (no model call): "…on the 5th of every month" → monthly from Jan 5, "every Monday…" →
  weekly, "every day at 8am" → `NO_DAILY`, nothing saved.
- Every test row was removed afterwards.
