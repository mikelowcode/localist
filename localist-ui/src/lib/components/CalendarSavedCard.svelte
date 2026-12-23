<script lang="ts">
  /**
   * CalendarSavedCard — under a chat reply that saved a calendar entry
   * (PLAN_calendar.md §4, Decision 3: save straight away, with Undo).
   *
   * Undo deletes the entry through the same DELETE /calendar/{id} the
   * sidebar uses, which also retracts its memory. A reloaded conversation
   * shows Undo again; pressing it for an entry already gone says so.
   */
  import { deleteEntry, formatEntryWhen, repeatPhrase, type CalendarEntry } from '$lib/stores/calendar';

  export let entry: CalendarEntry;

  // "Every Monday · from Mon, Dec 28 · 9:00 AM" for a series (Part 2, R4).
  $: when = entry.repeat === 'none'
    ? formatEntryWhen(entry)
    : `${capitalise(repeatPhrase(entry.date, entry.repeat))} · from ${formatEntryWhen(entry)}`;

  function capitalise(text: string): string {
    return text.charAt(0).toUpperCase() + text.slice(1);
  }

  let state: 'saved' | 'busy' | 'removed' | 'missing' = 'saved';
  let error: string | null = null;

  async function undo(): Promise<void> {
    state = 'busy';
    error = null;
    try {
      state = (await deleteEntry(entry.id)) === 'deleted' ? 'removed' : 'missing';
    } catch (err) {
      error = err instanceof Error ? err.message : String(err);
      state = 'saved';
    }
  }
</script>

<div class="cal-card" class:gone={state === 'removed' || state === 'missing'}>
  <span class="cal-card-icon" aria-hidden="true">📅</span>
  <span class="cal-card-text">
    <span class="cal-card-title">{entry.title}</span>
    <span class="cal-card-when">
      {when}
    </span>
  </span>
  {#if state === 'removed'}
    <span class="cal-card-note">Removed from your calendar</span>
  {:else if state === 'missing'}
    <span class="cal-card-note">Already removed</span>
  {:else}
    <button type="button" class="cal-card-btn" disabled={state === 'busy'} on:click={undo}>
      {state === 'busy' ? 'Undoing…' : 'Undo'}
    </button>
  {/if}
</div>
{#if error}<p class="cal-card-error">Couldn't undo: {error}</p>{/if}

<style>
  .cal-card {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    margin-top: var(--sp-2);
    padding: var(--sp-2) var(--sp-3);
    border: 1px solid var(--accent-mid);
    border-radius: var(--radius);
    background: var(--accent-dim);
    font-size: 13px;
    max-width: 420px;
  }
  .cal-card.gone { opacity: 0.6; border-color: var(--border); background: none; }
  .cal-card.gone .cal-card-title { text-decoration: line-through; }

  .cal-card-icon { flex-shrink: 0; }

  .cal-card-text {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
  }
  .cal-card-title { font-weight: 600; color: var(--text-primary); overflow-wrap: anywhere; }
  .cal-card-when { color: var(--text-secondary); font-size: 12px; }

  .cal-card-note { flex-shrink: 0; color: var(--text-tertiary); font-size: 12px; }

  .cal-card-btn {
    flex-shrink: 0;
    padding: 3px 10px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--bg-panel);
    color: var(--text-secondary);
    font-size: 12px;
    cursor: pointer;
  }
  .cal-card-btn:hover:not(:disabled) { color: var(--text-primary); background: var(--bg-hover); }
  .cal-card-btn:disabled { opacity: 0.5; cursor: default; }

  .cal-card-error { margin: var(--sp-1) 0 0; color: var(--error); font-size: 12px; }
</style>
