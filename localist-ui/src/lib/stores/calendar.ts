/**
 * calendar.ts — the sidebar calendar (PLAN_calendar.md, Phase 4)
 *
 * Talks to the backend's /calendar API (Phase 1):
 *   GET    /api/calendar?month=YYYY-MM      — a month's entries + marked_days
 *   GET    /api/calendar/upcoming?days=N    — not-done entries from today
 *   POST   /api/calendar                    — add an entry (the non-AI way in)
 *   PATCH  /api/calendar/{id}               — change it, or tick it done
 *   DELETE /api/calendar/{id}               — delete it (also the chat card's Undo)
 * Every entry is also an expiring episodic memory on the backend (Phase 2);
 * nothing here has to do anything about that.
 *
 * Also here:
 *   - panel settings kept in localStorage: shown/hidden (Settings), week
 *     start (Settings), collapsed (the panel's own chevron)
 *   - the reminder watcher: while the app is open, a timed reminder for
 *     today shows a banner (ReminderBanner.svelte) once its time comes
 *     (Decision 2: in-app only in v1)
 *
 * Dates are local "YYYY-MM-DD" strings throughout; never toISOString(),
 * which is UTC and shifts the day near midnight.
 */

import { writable, get, type Writable } from 'svelte/store';
import { browser } from '$app/environment';
import { apiUrl } from '$lib/api';

// Weekly and monthly from PLAN_calendar.md Part 2 (no daily, Decision R1).
export type Repeat = 'none' | 'weekly' | 'monthly' | 'yearly';

export interface CalendarEntry {
  id:         number;
  title:      string;
  date:       string;
  time:       string | null;
  kind:       'reminder' | 'date';
  repeat:     Repeat;
  notes:      string | null;
  done:       boolean;
  source:     'manual' | 'chat';
  task_id:    string | null;
  episode_id: number | null;
  created_at: number;
  updated_at: number;
  // The day this occurrence falls on (a repeating entry on a later day).
  // From the month/upcoming lists, `done` is this occurrence's own state.
  occurs_on?: string | null;
}

// metadata.calendar on a chat reply routed to the calendar (backend
// calendar_chat.CalendarReply.metadata, Phase 3).
export interface CalendarChatMeta {
  action:     'saved' | 'listed' | 'need_date' | 'need_title' | 'unsupported_repeat';
  changed:    boolean;
  entry:      CalendarEntry | null;
  entries:    CalendarEntry[];
  range:      [string, string] | null;
  used_model: boolean;
}

export interface CalendarMonth {
  month:       string;
  today:       string;
  entries:     CalendarEntry[];
  marked_days: string[];
}

export interface NewCalendarEntry {
  title:   string;
  date:    string;
  time?:   string | null;
  kind?:   'reminder' | 'date';
  repeat?: Repeat;
  notes?:  string | null;
}

// ── Date helpers ─────────────────────────────────────────────────────

export function isoDate(d: Date): string {
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${d.getFullYear()}-${m}-${day}`;
}

export function monthKey(d: Date): string {
  return isoDate(d).slice(0, 7);
}

export function parseIsoDate(value: string): Date {
  const [y, m, d] = value.split('-').map(Number);
  return new Date(y, m - 1, d);
}

export function addMonths(month: string, delta: number): string {
  const [y, m] = month.split('-').map(Number);
  return monthKey(new Date(y, m - 1 + delta, 1));
}

/** "3:00 PM" for "15:00". */
export function formatTime(hhmm: string): string {
  const [h, m] = hhmm.split(':').map(Number);
  return new Date(2000, 0, 1, h, m).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
}

/** 1st, 2nd, 3rd, 4th, 11th, 12th, 13th, 21st… */
export function ordinal(n: number): string {
  const teen = n % 100 >= 11 && n % 100 <= 13;
  const suffix = teen ? 'th' : ({ 1: 'st', 2: 'nd', 3: 'rd' } as Record<number, string>)[n % 10] ?? 'th';
  return `${n}${suffix}`;
}

/** "every Monday", "monthly on the 23rd", "every year on March 4": the same
 *  wording as the backend's memory text (calendar_store.repeat_phrase). */
export function repeatPhrase(firstIso: string, repeat: Repeat): string {
  const first = parseIsoDate(firstIso);
  if (repeat === 'weekly') return `every ${first.toLocaleDateString([], { weekday: 'long' })}`;
  if (repeat === 'monthly') return `monthly on the ${ordinal(first.getDate())}`;
  if (repeat === 'yearly') return `every year on ${first.toLocaleDateString([], { month: 'long', day: 'numeric' })}`;
  return '';
}

/** The short tag in lists: "every week", "every month", "every year". */
export function repeatTag(repeat: Repeat): string {
  return { none: '', weekly: 'every week', monthly: 'every month', yearly: 'every year' }[repeat];
}

/** "Fri, Dec 25" (+ " · 3:00 PM"). */
export function formatEntryWhen(entry: CalendarEntry): string {
  const on = parseIsoDate(entry.occurs_on ?? entry.date);
  let text = on.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' });
  if (entry.time) text += ` · ${formatTime(entry.time)}`;
  return text;
}

// ── Persisted panel settings ─────────────────────────────────────────

export type WeekStart = 'sunday' | 'monday';

function persisted<T>(key: string, initial: T, parse: (raw: string) => T | null): Writable<T> {
  let start = initial;
  if (browser) {
    const raw = localStorage.getItem(key);
    const parsed = raw === null ? null : parse(raw);
    if (parsed !== null) start = parsed;
  }
  const store = writable<T>(start);
  store.subscribe((value) => {
    if (browser) localStorage.setItem(key, String(value));
  });
  return store;
}

const parseBool = (raw: string) => (raw === 'true' ? true : raw === 'false' ? false : null);

export const calendarVisible = persisted<boolean>('localist-calendar-visible', true, parseBool);
export const calendarCollapsed = persisted<boolean>('localist-calendar-collapsed', false, parseBool);
export const weekStart = persisted<WeekStart>('localist-calendar-week-start', 'sunday',
  (raw) => (raw === 'monday' || raw === 'sunday' ? raw : null));

// ── Data ─────────────────────────────────────────────────────────────

export const viewMonth: Writable<string> = writable(monthKey(new Date()));
export const monthData: Writable<CalendarMonth | null> = writable(null);
export const todayEntries: Writable<CalendarEntry[]> = writable([]);
export const calendarLoading: Writable<boolean> = writable(false);
export const calendarError: Writable<string | null> = writable(null);

async function errorText(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body?.detail === 'string') return body.detail;
    if (Array.isArray(body?.detail) && body.detail[0]?.msg) return body.detail[0].msg;
  } catch {
    /* not JSON */
  }
  return `HTTP ${res.status}`;
}

export async function loadMonth(month: string = get(viewMonth)): Promise<void> {
  calendarLoading.set(true);
  calendarError.set(null);
  try {
    const res = await fetch(apiUrl(`/api/calendar?month=${month}`));
    if (!res.ok) throw new Error(await errorText(res));
    const data: CalendarMonth = await res.json();
    // A slower answer for a month the user has already left is dropped.
    if (data.month === get(viewMonth)) monthData.set(data);
  } catch (err) {
    calendarError.set(err instanceof Error ? err.message : String(err));
  } finally {
    calendarLoading.set(false);
  }
}

export async function loadToday(): Promise<void> {
  try {
    const res = await fetch(apiUrl('/api/calendar/upcoming?days=0'));
    if (!res.ok) throw new Error(await errorText(res));
    todayEntries.set((await res.json()).entries ?? []);
  } catch {
    /* the month view shows the error; the today line just stays as it was */
  }
}

export async function refreshCalendar(): Promise<void> {
  await Promise.all([loadMonth(), loadToday()]);
}

export function showMonth(month: string): void {
  viewMonth.set(month);
  void loadMonth(month);
}

export function goToToday(): void {
  showMonth(monthKey(new Date()));
}

export async function addEntry(entry: NewCalendarEntry): Promise<CalendarEntry> {
  const res = await fetch(apiUrl('/api/calendar'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(entry),
  });
  if (!res.ok) throw new Error(await errorText(res));
  const saved: CalendarEntry = await res.json();
  await refreshCalendar();
  return saved;
}

export async function updateEntry(
  id: number, changes: Partial<NewCalendarEntry> & { done?: boolean; occurs_on?: string },
): Promise<CalendarEntry> {
  const res = await fetch(apiUrl(`/api/calendar/${id}`), {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(changes),
  });
  if (!res.ok) throw new Error(await errorText(res));
  const updated: CalendarEntry = await res.json();
  await refreshCalendar();
  return updated;
}

/** 'deleted', or 'missing' when it was already gone (a second Undo). */
export async function deleteEntry(id: number): Promise<'deleted' | 'missing'> {
  const res = await fetch(apiUrl(`/api/calendar/${id}`), { method: 'DELETE' });
  if (res.status === 404) {
    await refreshCalendar();
    return 'missing';
  }
  if (!res.ok) throw new Error(await errorText(res));
  await refreshCalendar();
  return 'deleted';
}

// ── Reminders coming due (in-app only, while open) ───────────────────

export const dueReminders: Writable<CalendarEntry[]> = writable([]);

const DISMISSED_KEY = 'localist-calendar-dismissed';
const WATCH_MS = 30_000;
const REFRESH_MS = 5 * 60_000;

function dueKey(entry: CalendarEntry, day: string): string {
  return `${entry.id}@${day}`;
}

function readDismissed(day: string): Set<string> {
  if (!browser) return new Set();
  try {
    const keys: string[] = JSON.parse(localStorage.getItem(DISMISSED_KEY) ?? '[]');
    // Only today's keys are worth keeping.
    return new Set(keys.filter((k) => k.endsWith(`@${day}`)));
  } catch {
    return new Set();
  }
}

function writeDismissed(keys: Set<string>): void {
  if (browser) localStorage.setItem(DISMISSED_KEY, JSON.stringify([...keys]));
}

function checkDue(): void {
  const now = new Date();
  const day = isoDate(now);
  const hhmm = `${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')}`;
  const dismissed = readDismissed(day);
  dueReminders.set(
    get(todayEntries).filter((e) =>
      !e.done && e.time !== null && e.time <= hhmm
      && (e.occurs_on ?? e.date) === day
      && !dismissed.has(dueKey(e, day))),
  );
}

export function dismissReminder(entry: CalendarEntry): void {
  const day = isoDate(new Date());
  const keys = readDismissed(day);
  keys.add(dueKey(entry, day));
  writeDismissed(keys);
  checkDue();
}

export async function markReminderDone(entry: CalendarEntry): Promise<void> {
  // Done is per occurrence for a repeating entry (PLAN_calendar.md Part 2).
  await updateEntry(entry.id, { done: true, occurs_on: entry.occurs_on ?? entry.date });
  checkDue();
}

let watchTimer: ReturnType<typeof setInterval> | null = null;
let refreshTimer: ReturnType<typeof setInterval> | null = null;
let unsubscribeToday: (() => void) | null = null;
let watchedDay = '';

/** Start watching for reminders coming due; safe to call more than once. */
export function startReminderWatch(): void {
  if (!browser || watchTimer !== null) return;
  watchedDay = isoDate(new Date());
  unsubscribeToday = todayEntries.subscribe(() => checkDue());
  watchTimer = setInterval(() => {
    const day = isoDate(new Date());
    if (day !== watchedDay) {
      // Past midnight: today's list (and "today" in the grid) moved on.
      watchedDay = day;
      void refreshCalendar();
    }
    checkDue();
  }, WATCH_MS);
  refreshTimer = setInterval(() => void loadToday(), REFRESH_MS);
}

export function stopReminderWatch(): void {
  if (watchTimer !== null) clearInterval(watchTimer);
  if (refreshTimer !== null) clearInterval(refreshTimer);
  unsubscribeToday?.();
  watchTimer = refreshTimer = null;
  unsubscribeToday = null;
}
