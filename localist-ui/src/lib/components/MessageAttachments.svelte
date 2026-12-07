<script lang="ts">
  // Images and PDFs sent with a message (backend §11.10): image thumbnails
  // and PDF cards, each opening a full-size overlay. Used in the chat's
  // user bubbles (ChatPanel.svelte) and the Episodes detail pane.
  import { type MessageAttachment, attachmentUrl, formatBytes } from '$lib/utils/attachments';

  export let attachments: MessageAttachment[] = [];

  let open: MessageAttachment | null = null;
  // Ids whose file failed to load (e.g. removed from disk): shown as a card.
  let missing: Record<string, boolean> = {};

  function close() {
    open = null;
  }

  // Attach the overlay to <body>. Left in place, it is trapped inside the
  // message: each chat turn keeps a transform from its .fade-in animation
  // (app.css), and a transformed ancestor becomes the containing block of a
  // position: fixed child, so the "full-size" view was boxed into the bubble.
  function portal(node: HTMLElement) {
    document.body.appendChild(node);
    return {
      destroy() {
        node.remove();
      }
    };
  }

  function onKeydown(e: KeyboardEvent) {
    if (open && e.key === 'Escape') {
      e.preventDefault();
      close();
    }
  }
</script>

<svelte:window on:keydown={onKeydown} />

{#if attachments.length > 0}
  <div class="msg-attachments">
    {#each attachments as a (a.id)}
      {#if a.kind === 'image' && !missing[a.id]}
        <button class="thumb" type="button" title={a.filename} on:click={() => (open = a)}>
          <img
            src={attachmentUrl(a.id)}
            alt={a.filename}
            loading="lazy"
            on:error={() => (missing = { ...missing, [a.id]: true })}
          />
        </button>
      {:else}
        <button
          class="file-card"
          type="button"
          title={missing[a.id] ? `${a.filename} — no longer available` : a.filename}
          disabled={missing[a.id]}
          on:click={() => (open = a)}
        >
          <svg class="file-card-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            {#if a.kind === 'pdf'}
              <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
              <polyline points="14 2 14 8 20 8"/>
              <line x1="16" y1="13" x2="8" y2="13"/>
              <line x1="16" y1="17" x2="8" y2="17"/>
            {:else}
              <rect x="3" y="3" width="18" height="18" rx="2" ry="2"/>
              <circle cx="8.5" cy="8.5" r="1.5"/>
              <polyline points="21 15 16 10 5 21"/>
            {/if}
          </svg>
          <span class="file-card-text">
            <span class="file-card-name">{a.filename}</span>
            <span class="file-card-size">
              {missing[a.id] ? 'No longer available' : `${a.kind === 'pdf' ? 'PDF' : 'Image'} · ${formatBytes(a.size_bytes)}`}
            </span>
          </span>
        </button>
      {/if}
    {/each}
  </div>
{/if}

{#if open}
  <div class="overlay" role="dialog" aria-modal="true" aria-label={open.filename} use:portal>
    <button class="overlay-backdrop" type="button" aria-label="Close" on:click={close}></button>
    <div class="overlay-content" class:overlay-pdf={open.kind === 'pdf'}>
      <div class="overlay-bar">
        <span class="overlay-name" title={open.filename}>{open.filename}</span>
        <button class="overlay-close" type="button" aria-label="Close" title="Close (Esc)" on:click={close}>
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true">
            <line x1="18" y1="6" x2="6" y2="18"/>
            <line x1="6" y1="6" x2="18" y2="18"/>
          </svg>
        </button>
      </div>
      {#if open.kind === 'pdf'}
        <iframe class="overlay-frame" src={attachmentUrl(open.id)} title={open.filename}></iframe>
      {:else}
        <img class="overlay-image" src={attachmentUrl(open.id)} alt={open.filename} />
      {/if}
    </div>
  </div>
{/if}

<style>
  .msg-attachments {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-2);
    margin-bottom: var(--sp-2);
  }

  .thumb {
    padding: 0;
    border: 1px solid var(--border);
    border-radius: var(--radius);
    background: var(--bg-raised);
    overflow: hidden;
    cursor: zoom-in;
    line-height: 0;
  }
  .thumb:focus-visible,
  .file-card:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }
  .thumb img {
    display: block;
    height: 160px;
    width: auto;
    max-width: 260px;
    min-width: 60px;
    object-fit: cover;
  }

  .file-card {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    max-width: 260px;
    padding: var(--sp-2) var(--sp-3);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    background: var(--bg-panel);
    color: var(--text-primary);
    font: inherit;
    text-align: left;
    cursor: pointer;
  }
  .file-card:hover:not(:disabled) {
    background: var(--bg-raised);
  }
  .file-card:disabled {
    cursor: default;
    opacity: 0.7;
  }
  .file-card-icon {
    flex-shrink: 0;
    color: var(--text-secondary);
  }
  .file-card-text {
    display: flex;
    flex-direction: column;
    min-width: 0;
  }
  .file-card-name {
    font-size: 12.5px;
    line-height: 1.35;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .file-card-size {
    font-size: 11px;
    line-height: 1.35;
    color: var(--text-secondary);
  }

  .overlay {
    position: fixed;
    inset: 0;
    z-index: 1000;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: var(--sp-6, 24px);
  }
  .overlay-backdrop {
    position: absolute;
    inset: 0;
    border: none;
    padding: 0;
    background: rgba(0, 0, 0, 0.72);
    cursor: zoom-out;
  }
  .overlay-content {
    position: relative;
    display: flex;
    flex-direction: column;
    max-width: 100%;
    max-height: 100%;
    border-radius: var(--radius-lg);
    overflow: hidden;
    background: var(--bg-panel);
    border: 1px solid var(--border);
    box-shadow: 0 12px 48px rgba(0, 0, 0, 0.45);
  }
  .overlay-pdf {
    width: min(900px, 100%);
    height: 100%;
  }
  .overlay-bar {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    padding: var(--sp-2) var(--sp-2) var(--sp-2) var(--sp-3);
    border-bottom: 1px solid var(--border);
  }
  .overlay-name {
    flex: 1;
    min-width: 0;
    font-size: 12.5px;
    color: var(--text-secondary);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .overlay-close {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 26px;
    height: 26px;
    border: none;
    border-radius: var(--radius-sm);
    background: transparent;
    color: var(--text-secondary);
    cursor: pointer;
  }
  .overlay-close:hover {
    background: var(--bg-hover);
    color: var(--text-primary);
  }
  .overlay-image {
    display: block;
    max-width: 100%;
    max-height: calc(100vh - 120px);
    object-fit: contain;
    background: var(--bg-raised);
  }
  .overlay-frame {
    flex: 1;
    width: 100%;
    border: none;
    background: #fff;
  }
</style>
