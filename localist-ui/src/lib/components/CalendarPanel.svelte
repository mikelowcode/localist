<script lang="ts">
  /**
   * CalendarPanel — the month calendar in the sidebar, between Settings and
   * the Tips panel (PLAN_calendar.md, Phase 4).
   *
   * Days with a saved reminder or important date show their number in
   * bold blue (faded if everything that day is ticked done); only today
   * is boxed. Clicking a day opens
   * a small panel under the grid: that day's entries (tick done, delete)
   * and an Add form. Everything here goes through the /calendar API with
   * no model involved; saving from chat refreshes it through
   * refreshCalendar() (stores/tasks.ts).
   */
  import { onMount, tick } from 'svelte';
  import { backendReady } from '$lib/stores/server';
  import {
    viewMonth, monthData, todayEntries, calendarError, calendarCollapsed, weekStart,
    refreshCalendar, showMonth, goToToday, addMonths, addEntry, updateEntry, deleteEntry,
    isoDate, parseIsoDate, formatTime, ordinal, repeatTag,
    type CalendarEntry, type Repeat,
  } from '$lib/stores/calendar';

  // ── Grid ───────────────────────────────────────────────────────────
  const DAY_LETTERS_SUN = ['S', 'M', 'T', 'W', 'T', 'F', 'S'];
  const DAY_NAMES_SUN = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];

  interface Cell { day: number; iso: string; }

  $: [year, month] = $viewMonth.split('-').map(Number);
  $: monthLabel = new Date(year, month - 1, 1).toLocaleDateString([], { month: 'long', year: 'numeric' });
  $: startIdx = $weekStart === 'monday' ? 1 : 0;
  $: letters = [...DAY_LETTERS_SUN.slice(startIdx), ...DAY_LETTERS_SUN.slice(0, startIdx)];
  $: names = [...DAY_NAMES_SUN.slice(startIdx), ...DAY_NAMES_SUN.slice(0, startIdx)];
  $: cells = buildCells(year, month, startIdx);

  function buildCells(y: number, m: number, start: number): (Cell | null)[] {
    const first = new Date(y, m - 1, 1);
    const blanks = (first.getDay() - start + 7) % 7;
    const days = new Date(y, m, 0).getDate();
    const out: (Cell | null)[] = Array(blanks).fill(null);
    for (let d = 1; d <= days; d++) out.push({ day: d, iso: isoDate(new Date(y, m - 1, d)) });
    while (out.length % 7 !== 0) out.push(null);
    return out;
  }

  // Today follows the clock, not the backend's answer, so midnight moves it.
  let todayIso = isoDate(new Date());
  $: entries = $monthData && $monthData.month === $viewMonth ? $monthData.entries : [];
  $: byDay = groupByDay(entries);

  function groupByDay(list: CalendarEntry[]): Map<string, CalendarEntry[]> {
    const map = new Map<string, CalendarEntry[]>();
    for (const e of list) {
      const day = e.occurs_on ?? e.date;
      map.set(day, [...(map.get(day) ?? []), e]);
    }
    return map;
  }

  function dayLabel(cell: Cell, count: number): string {
    const date = parseIsoDate(cell.iso).toLocaleDateString([], { weekday: 'long', month: 'long', day: 'numeric' });
    if (count === 0) return date;
    return `${date}, ${count} ${count === 1 ? 'entry' : 'entries'}`;
  }

  // ── Today line ─────────────────────────────────────────────────────
  $: todayOpen = $todayEntries.filter((e) => !e.done);

  // ── Selected day ───────────────────────────────────────────────────
  let selected: string | null = null;
  $: selectedEntries = selected ? byDay.get(selected) ?? [] : [];
  // The Repeats menu names the day the series falls on (PLAN_calendar.md
  // Part 2, R4), kept short for a 180 px sidebar: "Weekly · Mon",
  // "Monthly · 23rd", "Yearly · Dec 23".
  $: selectedDate = selected ? parseIsoDate(selected) : null;
  $: repeatWeekday = selectedDate ? selectedDate.toLocaleDateString([], { weekday: 'short' }) : '';
  $: repeatDay = selectedDate ? ordinal(selectedDate.getDate()) : '';
  $: repeatYearDay = selectedDate ? selectedDate.toLocaleDateString([], { month: 'short', day: 'numeric' }) : '';
  $: selectedLabel = selected
    ? parseIsoDate(selected).toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' })
    : '';

  function selectDay(iso: string): void {
    if (selected === iso) {
      closeDay();
      return;
    }
    selected = iso;
    adding = false;
    actionError = null;
  }

  function closeDay(): void {
    selected = null;
    adding = false;
    actionError = null;
  }

  function showToday(): void {
    goToToday();
    selected = todayIso;
    adding = false;
  }

  function prevMonth(): void { closeDay(); showMonth(addMonths($viewMonth, -1)); }
  function nextMonth(): void { closeDay(); showMonth(addMonths($viewMonth, 1)); }

  // ── Actions ────────────────────────────────────────────────────────
  let busyId: number | null = null;
  let actionError: string | null = null;

  async function toggleDone(entry: CalendarEntry): Promise<void> {
    busyId = entry.id;
    actionError = null;
    try {
      // Ticks this occurrence only: next year's birthday (or next week's
      // reminder) stays open.
      await updateEntry(entry.id, { done: !entry.done, occurs_on: entry.occurs_on ?? entry.date });
    } catch (err) {
      actionError = err instanceof Error ? err.message : String(err);
    } finally {
      busyId = null;
    }
  }

  async function remove(entry: CalendarEntry): Promise<void> {
    busyId = entry.id;
    actionError = null;
    try {
      await deleteEntry(entry.id);
    } catch (err) {
      actionError = err instanceof Error ? err.message : String(err);
    } finally {
      busyId = null;
    }
  }

  // ── Add form ───────────────────────────────────────────────────────
  let adding = false;
  let saving = false;
  let newTitle = '';
  let newTime = '';
  let newKind: 'reminder' | 'date' = 'reminder';
  let newRepeat: Repeat = 'none';
  let titleInput: HTMLInputElement | undefined;

  async function openAdd(): Promise<void> {
    adding = true;
    newTitle = '';
    newTime = '';
    newKind = 'reminder';
    newRepeat = 'none';
    actionError = null;
    await tick();
    titleInput?.focus();
  }

  async function saveNew(): Promise<void> {
    if (!selected || !newTitle.trim() || saving) return;
    saving = true;
    actionError = null;
    try {
      await addEntry({
        title:  newTitle.trim(),
        date:   selected,
        time:   newTime || null,
        kind:   newKind,
        repeat: newRepeat,
      });
      adding = false;
    } catch (err) {
      actionError = err instanceof Error ? err.message : String(err);
    } finally {
      saving = false;
    }
  }

  function onKeydown(e: KeyboardEvent): void {
    if (e.key === 'Escape') {
      if (adding) adding = false;
      else closeDay();
    }
  }

  onMount(() => {
    void backendReady().then(refreshCalendar);
    const timer = setInterval(() => { todayIso = isoDate(new Date()); }, 60_000);
    return () => clearInterval(timer);
  });
</script>

<!-- svelte-ignore a11y-no-noninteractive-element-interactions -->
<section class="calendar" aria-label="Calendar" on:keydown={onKeydown}>
  <div class="cal-header">
    <button
      type="button"
      class="cal-icon-btn"
      aria-expanded={!$calendarCollapsed}
      aria-label={$calendarCollapsed ? 'Show calendar' : 'Hide calendar'}
      title={$calendarCollapsed ? 'Show calendar' : 'Hide calendar'}
      on:click={() => calendarCollapsed.update((c) => !c)}
    >{$calendarCollapsed ? '›' : '⌄'}</button>
    <button type="button" class="cal-title" on:click={showToday} title="Go to today">{monthLabel}</button>
    {#if !$calendarCollapsed}
      <button type="button" class="cal-icon-btn" aria-label="Previous month" title="Previous month" on:click={prevMonth}>‹</button>
      <button type="button" class="cal-icon-btn" aria-label="Next month" title="Next month" on:click={nextMonth}>›</button>
    {/if}
  </div>

  {#if !$calendarCollapsed}
    <div class="cal-grid" role="grid" aria-label={monthLabel}>
      <div class="cal-row" role="row">
        {#each letters as letter, i}
          <span class="cal-weekday" role="columnheader" title={names[i]} aria-label={names[i]}>{letter}</span>
        {/each}
      </div>
      {#each Array(cells.length / 7) as _, row}
        <div class="cal-row" role="row">
          {#each cells.slice(row * 7, row * 7 + 7) as cell}
            {#if cell}
              {@const dayEntries = byDay.get(cell.iso) ?? []}
              {@const allDone = dayEntries.length > 0 && dayEntries.every((e) => e.done)}
              <button
                type="button"
                role="gridcell"
                class="cal-day"
                class:marked={dayEntries.length > 0 && !allDone}
                class:marked-done={allDone}
                class:today={cell.iso === todayIso}
                class:past={cell.iso < todayIso}
                class:selected={cell.iso === selected}
                aria-label={dayLabel(cell, dayEntries.length)}
                aria-selected={cell.iso === selected}
                on:click={() => selectDay(cell.iso)}
              >{cell.day}</button>
            {:else}
              <span class="cal-blank" role="gridcell" aria-hidden="true" />
            {/if}
          {/each}
        </div>
      {/each}
    </div>

    {#if todayOpen.length > 0 && selected !== todayIso}
      <button type="button" class="cal-today-line" on:click={showToday}>
        Today: {todayOpen.length} {todayOpen.length === 1 ? 'reminder' : 'reminders'}
      </button>
    {/if}

    {#if $calendarError && !selected}
      <p class="cal-error">Calendar unavailable: {$calendarError}</p>
    {/if}

    {#if selected}
      <div class="cal-day-panel">
        <div class="cal-day-head">
          <span class="cal-day-title">{selectedLabel}</span>
          <button type="button" class="cal-icon-btn" aria-label="Close day" title="Close" on:click={closeDay}>×</button>
        </div>

        {#if selectedEntries.length === 0 && !adding}
          <p class="cal-empty">Nothing saved.</p>
        {/if}

        {#if selectedEntries.length > 0}
          <ul class="cal-entries">
            {#each selectedEntries as entry (entry.id)}
              <li class="cal-entry" class:done={entry.done}>
                <input
                  type="checkbox"
                  checked={entry.done}
                  disabled={busyId === entry.id}
                  aria-label={entry.done ? `Mark "${entry.title}" not done` : `Mark "${entry.title}" done`}
                  on:change={() => toggleDone(entry)}
                />
                <span class="cal-entry-text">
                  {#if entry.time}<span class="cal-entry-time">{formatTime(entry.time)}</span>{/if}
                  <span class="cal-entry-title">{entry.title}</span>
                  {#if entry.repeat !== 'none'}
                    <span class="cal-entry-tag">{repeatTag(entry.repeat)}</span>
                  {:else if entry.kind === 'date'}
                    <span class="cal-entry-tag">date</span>
                  {/if}
                </span>
                <button
                  type="button"
                  class="cal-icon-btn cal-entry-delete"
                  disabled={busyId === entry.id}
                  aria-label={`Delete "${entry.title}"`}
                  title="Delete"
                  on:click={() => remove(entry)}
                >×</button>
              </li>
            {/each}
          </ul>
        {/if}

        {#if adding}
          <form class="cal-add" on:submit|preventDefault={saveNew}>
            <input
              bind:this={titleInput}
              bind:value={newTitle}
              class="cal-input"
              type="text"
              maxlength="200"
              placeholder="What to remember"
              aria-label="Title"
            />
            <div class="cal-add-row">
              <input bind:value={newTime} class="cal-input cal-time" type="time" aria-label="Time (optional)" />
              <select bind:value={newKind} class="cal-input cal-kind" aria-label="Kind">
                <option value="reminder">Reminder</option>
                <option value="date">Important date</option>
              </select>
            </div>
            <select bind:value={newRepeat} class="cal-input" aria-label="Repeats">
              <option value="none">Doesn't repeat</option>
              <option value="weekly">Weekly · {repeatWeekday}</option>
              <option value="monthly">Monthly · {repeatDay}</option>
              <option value="yearly">Yearly · {repeatYearDay}</option>
            </select>
            <div class="cal-add-row">
              <button type="submit" class="cal-btn cal-btn-primary" disabled={!newTitle.trim() || saving}>
                {saving ? 'Saving…' : 'Save'}
              </button>
              <button type="button" class="cal-btn" on:click={() => (adding = false)}>Cancel</button>
            </div>
          </form>
        {:else}
          <button type="button" class="cal-btn cal-add-btn" on:click={openAdd}>+ Add</button>
        {/if}

        {#if actionError}
          <p class="cal-error">{actionError}</p>
        {/if}
      </div>
    {/if}
  {/if}
</section>

<style>
  .calendar {
    flex-shrink: 0;
    padding: var(--sp-2) var(--sp-3);
    border-top: 1px solid var(--border-soft);
    font-size: 11px;
  }

  .cal-header {
    display: flex;
    align-items: center;
    gap: 2px;
  }

  .cal-title {
    flex: 1;
    min-width: 0;
    text-align: left;
    background: none;
    border: none;
    padding: 2px 4px;
    border-radius: var(--radius-sm);
    color: var(--text-secondary);
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .cal-title:hover { color: var(--text-primary); background: var(--bg-hover); }

  .cal-icon-btn {
    flex-shrink: 0;
    width: 20px;
    height: 20px;
    display: flex;
    align-items: center;
    justify-content: center;
    border-radius: var(--radius-sm);
    background: none;
    border: none;
    color: var(--text-tertiary);
    font-size: 14px;
    line-height: 1;
    cursor: pointer;
  }
  .cal-icon-btn:hover:not(:disabled) { color: var(--text-primary); background: var(--bg-hover); }
  .cal-icon-btn:disabled { opacity: 0.4; cursor: default; }

  .cal-grid {
    display: flex;
    flex-direction: column;
    gap: 2px;
    margin-top: 4px;
  }

  .cal-row {
    display: grid;
    grid-template-columns: repeat(7, minmax(0, 1fr));
    gap: 2px;
  }

  .cal-weekday {
    text-align: center;
    font-size: 9.5px;
    color: var(--text-tertiary);
    padding-bottom: 1px;
  }

  .cal-day,
  .cal-blank {
    height: 20px;
  }

  .cal-day {
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 0;
    border: 1px solid transparent;
    border-radius: var(--radius-sm);
    background: none;
    color: var(--text-secondary);
    font-size: 10.5px;
    font-variant-numeric: tabular-nums;
    cursor: pointer;
    transition: background var(--dur-fast) var(--ease), color var(--dur-fast) var(--ease);
  }
  .cal-day:hover { background: var(--bg-hover); color: var(--text-primary); }
  .cal-day.past { color: var(--text-tertiary); }

  /* A saved reminder or date: the number in bold blue, no box (only today
     is boxed). All done that day: the same blue, faded. */
  .cal-day.marked,
  .cal-day.marked:hover {
    color: var(--accent);
    font-weight: 700;
  }
  .cal-day.marked-done,
  .cal-day.marked-done:hover {
    color: var(--accent);
    font-weight: 600;
    opacity: 0.55;
  }

  .cal-day.today { border-color: var(--accent); }
  .cal-day.today:not(.marked):not(.marked-done) { color: var(--text-primary); }
  /* The open day: a soft fill, so today stays the only boxed day. */
  .cal-day.selected { background: var(--bg-active); }

  .cal-today-line {
    display: block;
    margin-top: 6px;
    padding: 2px 4px;
    background: none;
    border: none;
    border-radius: var(--radius-sm);
    color: var(--text-accent);
    font-size: 11px;
    cursor: pointer;
  }
  .cal-today-line:hover { background: var(--bg-hover); }

  .cal-day-panel {
    margin-top: 6px;
    padding: 6px;
    border: 1px solid var(--border);
    border-radius: var(--radius);
    background: var(--bg-raised);
    display: flex;
    flex-direction: column;
    gap: 6px;
  }

  .cal-day-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }
  .cal-day-title { font-weight: 600; color: var(--text-primary); font-size: 11.5px; }

  .cal-empty { color: var(--text-tertiary); margin: 0; }

  .cal-entries {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 4px;
    max-height: 140px;
    overflow-y: auto;
  }

  .cal-entry {
    display: flex;
    align-items: flex-start;
    gap: 4px;
  }
  .cal-entry input[type='checkbox'] { margin: 2px 0 0; flex-shrink: 0; accent-color: var(--accent); }
  .cal-entry-text {
    flex: 1;
    min-width: 0;
    color: var(--text-primary);
    overflow-wrap: anywhere;
    line-height: 1.35;
  }
  .cal-entry.done .cal-entry-title { text-decoration: line-through; color: var(--text-tertiary); }
  .cal-entry-time { color: var(--text-secondary); margin-right: 4px; font-variant-numeric: tabular-nums; }
  .cal-entry-tag {
    margin-left: 4px;
    font-size: 9.5px;
    color: var(--text-tertiary);
    white-space: nowrap;
  }
  .cal-entry-delete { width: 16px; height: 16px; font-size: 13px; }

  .cal-add {
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .cal-add-row {
    display: flex;
    gap: 4px;
  }

  .cal-input {
    width: 100%;
    min-width: 0;
    padding: 3px 5px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--bg-panel);
    color: var(--text-primary);
    font: inherit;
    font-size: 11px;
  }
  .cal-input:focus { outline: none; border-color: var(--border-focus); }
  .cal-time { flex: 0 0 76px; }
  .cal-kind { flex: 1; }

  .cal-btn {
    padding: 3px 8px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: none;
    color: var(--text-secondary);
    font-size: 11px;
    cursor: pointer;
  }
  .cal-btn:hover:not(:disabled) { color: var(--text-primary); background: var(--bg-hover); }
  .cal-btn:disabled { opacity: 0.5; cursor: default; }
  .cal-btn-primary {
    background: var(--accent-dim);
    border-color: var(--accent-mid);
    color: var(--text-accent);
  }
  .cal-add-btn { align-self: flex-start; }

  .cal-error {
    margin: 4px 0 0;
    color: var(--error);
    font-size: 10.5px;
    overflow-wrap: anywhere;
  }
</style>
