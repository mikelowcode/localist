<script lang="ts">
  /**
   * ReminderBanner — a timed reminder for today, shown once its time comes
   * (PLAN_calendar.md §6, Decision 2: in-app only, while the app is open).
   *
   * stores/calendar.ts's reminder watcher fills dueReminders; Done ticks the
   * entry (which also expires its memory), Dismiss hides it for the rest of
   * the day.
   */
  import { dueReminders, dismissReminder, markReminderDone, formatTime, type CalendarEntry } from '$lib/stores/calendar';

  let busy: number | null = null;
  let error: string | null = null;

  async function done(entry: CalendarEntry): Promise<void> {
    busy = entry.id;
    error = null;
    try {
      await markReminderDone(entry);
    } catch (err) {
      error = err instanceof Error ? err.message : String(err);
    } finally {
      busy = null;
    }
  }
</script>

{#if $dueReminders.length > 0}
  <div class="reminder-stack" role="status" aria-live="polite">
    {#each $dueReminders as entry (entry.id)}
      <div class="reminder">
        <span class="reminder-icon" aria-hidden="true">⏰</span>
        <span class="reminder-text">
          <span class="reminder-time">{entry.time ? formatTime(entry.time) : 'Today'}</span>
          <span class="reminder-title">{entry.title}</span>
        </span>
        <button type="button" class="reminder-btn primary" disabled={busy === entry.id} on:click={() => done(entry)}>Done</button>
        <button type="button" class="reminder-btn" disabled={busy === entry.id} on:click={() => dismissReminder(entry)}>Dismiss</button>
      </div>
    {/each}
    {#if error}<p class="reminder-error">{error}</p>{/if}
  </div>
{/if}

<style>
  .reminder-stack {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
    padding: var(--sp-2) var(--sp-4);
    border-bottom: 1px solid var(--border-soft);
    background: var(--accent-dim);
  }

  .reminder {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    font-size: 13px;
    color: var(--text-primary);
  }

  .reminder-icon { flex-shrink: 0; }

  .reminder-text {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .reminder-time { color: var(--text-secondary); margin-right: var(--sp-2); font-variant-numeric: tabular-nums; }
  .reminder-title { font-weight: 600; }

  .reminder-btn {
    flex-shrink: 0;
    padding: 3px 10px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--bg-panel);
    color: var(--text-secondary);
    font-size: 12px;
    cursor: pointer;
  }
  .reminder-btn:hover:not(:disabled) { color: var(--text-primary); background: var(--bg-hover); }
  .reminder-btn:disabled { opacity: 0.5; cursor: default; }
  .reminder-btn.primary { color: var(--text-accent); border-color: var(--accent-mid); }

  .reminder-error { margin: 0; color: var(--error); font-size: 12px; }
</style>
