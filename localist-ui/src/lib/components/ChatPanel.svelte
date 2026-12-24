<script lang="ts">
  import { onDestroy, onMount, tick } from 'svelte';
  import { get } from 'svelte/store';
  import { apiUrl } from '$lib/api';
  import { tasksStore, submitTask, markDiffApplied, type Suggestion } from '$lib/stores/tasks';
  import { STARTERS } from '$lib/data/starters';
  import { chatHistoryStore, type Turn } from '$lib/stores/chatHistory';
  import { currentConversationId, isFirstTurnOfConversation } from '$lib/stores/conversation';
  import { loadWikiFiles, wikiFiles, wikiLoading, wikiError } from '$lib/stores/files';
  import { assistantName } from '$lib/stores/assistantName';
  import { composeDocument, toggleComposeMode, addTurnToDocument } from '$lib/stores/composeDocument';
  import EditableTurnContent from '$lib/components/EditableTurnContent.svelte';
  import ChartRenderer from '$lib/components/ChartRenderer.svelte';
  import DiffBlock from '$lib/components/DiffBlock.svelte';
  import CalendarSavedCard from '$lib/components/CalendarSavedCard.svelte';
  import ModelStatusBanner from '$lib/components/ModelStatusBanner.svelte';
  import MessageAttachments from '$lib/components/MessageAttachments.svelte';
  import { type MessageAttachment, attachmentUrl, attachmentsOf } from '$lib/utils/attachments';
  import { OCR_EXTENSIONS, extOf } from '$lib/utils/ocr';

  let instruction = '';
  let messagesEl: HTMLElement;
  let inputEl: HTMLTextAreaElement;
  let submitting = false;

  // Attached session files — display-only; source of truth is the backend cache.
  interface AttachedFile {
    filename: string;
    tokenEstimate: number;
    source?: 'upload' | 'wiki_pin';
    // True while an image/PDF upload's OCR extraction (mcp_server/ocr.py,
    // routed via POST /chat/files) is still in flight — unlike a text
    // upload's near-instant UTF-8 decode, this has real wall-clock latency.
    extracting?: boolean;
    // When reading started (Date.now()), for the pill's seconds counter.
    startedAt?: number;
    // Set for a few seconds after reading finishes, so the pill shows a
    // clear "Ready" before settling into the normal pill.
    ready?: boolean;
    // Image uploads only (§22.16): the model that described the image, or
    // why there's no description. Both unset = Apple Vision only.
    describedBy?: string | null;
    descriptionError?: string | null;
    // Absolute path to the stable server-side copy POST /chat/files persists
    // (see main.py's attach_chat_file) — present for uploads, absent for
    // wiki_pin attachments. Lets ingestAttachedFile() reuse the same
    // raw_path-based WikiAgent pipeline files.ts's ingestFile() uses.
    path?: string;
    // Images/PDFs only (backend §11.10): the copy kept under its own id, so
    // the message it is sent with can show it. `sent` is set once it has
    // gone out with a message; it is then shown there and not sent again.
    attachment?: MessageAttachment;
    sent?: boolean;
  }
  let attachedFiles: AttachedFile[] = [];
  let fileInputEl: HTMLInputElement;
  let attachError: string | null = null;

  // While an image/PDF is still being read, sending is blocked: a message
  // sent now would reach the model before the attachment does, and it would
  // answer as if nothing were attached. Not queued — the user sends it once
  // the pill says Ready. `now` ticks once a second only while something is
  // being read, for the pill's counter.
  const READY_FLASH_MS = 4000;
  const SLOW_READ_HINT_S = 10;
  $: readingFiles = attachedFiles.filter(f => f.extracting);
  $: reading = readingFiles.length > 0;
  let now = Date.now();
  let readingTimer: ReturnType<typeof setInterval> | null = null;
  $: if (reading && !readingTimer) {
    now = Date.now();
    readingTimer = setInterval(() => (now = Date.now()), 1000);
  } else if (!reading && readingTimer) {
    clearInterval(readingTimer);
    readingTimer = null;
  }
  onDestroy(() => {
    if (readingTimer) clearInterval(readingTimer);
  });
  $: readingSeconds = (f: AttachedFile) => Math.max(0, Math.floor((now - (f.startedAt ?? now)) / 1000));
  $: readingHint = reading
    ? `Reading ${readingFiles.map(f => f.filename).join(', ')} — you can send when ${readingFiles.length > 1 ? 'they are' : 'it is'} ready.`
    : '';

  const isImageFile = (filename: string) => OCR_EXTENSIONS.has(extOf(filename)) && extOf(filename) !== '.pdf';

  function pillTitle(f: AttachedFile): string {
    if (f.describedBy) return `${f.filename} — described by ${f.describedBy}, plus Apple Vision`;
    if (f.descriptionError) return `${f.filename} — no description (${f.descriptionError}); Apple Vision only`;
    if (isImageFile(f.filename) && f.source !== 'wiki_pin') return `${f.filename} — read with Apple Vision (no description model)`;
    return f.filename;
  }

  // Wiki page pin picker — lists $wikiFiles (already loaded for the Sidebar).
  let showWikiPicker = false;

  async function toggleWikiPicker() {
    showWikiPicker = !showWikiPicker;
    if (showWikiPicker) await loadWikiFiles();
  }

  async function pinWikiPage(stem: string) {
    attachError = null;
    try {
      const res = await fetch(apiUrl('/api/chat/pin-wiki-page'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ stem }),
      });
      const body = await res.json();
      if (!res.ok) {
        attachError = body.detail ?? `Pin failed (HTTP ${res.status}).`;
        return;
      }
      attachedFiles = [
        ...attachedFiles,
        { filename: body.filename, tokenEstimate: body.token_estimate, source: body.source },
      ];
      showWikiPicker = false;
    } catch (err) {
      attachError = 'Could not reach the server. Is the backend running?';
    }
  }

  const ALLOWED_EXTENSIONS = new Set([
    '.md', '.txt', '.py', '.ts', '.js', '.svelte', '.json',
    '.yaml', '.yml', '.toml', '.sh', '.env', '.csv', '.xml',
    '.html', '.css', '.rs', '.go', '.rb', '.java', '.c', '.cpp',
    '.h', '.hpp', '.sql',
    ...OCR_EXTENSIONS,
  ]);

  async function handleFileSelect(e: Event) {
    const input = e.target as HTMLInputElement;
    const file = input.files?.[0];
    input.value = '';   // reset so the same file can be re-selected after removal
    if (!file) return;

    attachError = null;

    // Client-side extension check (defence in depth — server enforces the real gate)
    const ext = extOf(file.name);
    if (!ALLOWED_EXTENSIONS.has(ext)) {
      attachError = `File type '${ext}' is not supported.`;
      return;
    }

    // OCR (image/PDF) uploads have real wall-clock latency, unlike a text
    // file's near-instant UTF-8 decode — show a "Reading image…" (or, for a
    // PDF, "Extracting text…") pill
    // immediately rather than leaving the attach button as the only
    // feedback until the response comes back.
    const isOcrUpload = OCR_EXTENSIONS.has(ext);
    if (isOcrUpload) {
      attachedFiles = [...attachedFiles, { filename: file.name, tokenEstimate: 0, extracting: true, startedAt: Date.now() }];
    }

    const form = new FormData();
    form.append('file', file);

    try {
      const res = await fetch(apiUrl('/api/chat/files'), { method: 'POST', body: form });
      const body = await res.json();
      if (!res.ok) {
        if (isOcrUpload) {
          attachedFiles = attachedFiles.filter(f => !(f.filename === file.name && f.extracting));
        }
        attachError = body.detail ?? `Upload failed (HTTP ${res.status}).`;
        return;
      }
      if (isOcrUpload) {
        attachedFiles = attachedFiles.map(f =>
          f.filename === file.name && f.extracting
            ? {
                filename: body.filename,
                tokenEstimate: body.token_estimate,
                path: body.path,
                ready: true,
                describedBy: body.described_by ?? null,
                descriptionError: body.description_error ?? null,
                attachment: attachmentFrom(body)
              }
            : f
        );
        const readyName = body.filename;
        setTimeout(() => {
          attachedFiles = attachedFiles.map(f => (f.filename === readyName && f.ready ? { ...f, ready: false } : f));
        }, READY_FLASH_MS);
      } else {
        attachedFiles = [...attachedFiles, { filename: body.filename, tokenEstimate: body.token_estimate, path: body.path }];
      }
    } catch (err) {
      if (isOcrUpload) {
        attachedFiles = attachedFiles.filter(f => !(f.filename === file.name && f.extracting));
      }
      attachError = 'Could not reach the server. Is the backend running?';
    }
  }

  // The kept copy's details from POST /chat/files, or undefined when the
  // upload has none (text files, or the copy couldn't be written).
  function attachmentFrom(body: Record<string, unknown>): MessageAttachment | undefined {
    if (typeof body.attachment_id !== 'string') return undefined;
    if (body.kind !== 'image' && body.kind !== 'pdf') return undefined;
    return {
      id:         body.attachment_id,
      filename:   String(body.filename ?? ''),
      mime_type:  String(body.mime_type ?? ''),
      kind:       body.kind,
      size_bytes: Number(body.size_bytes ?? 0),
    };
  }

  // Ingests an attached file into the wiki via the same raw_path-based
  // WikiAgent pipeline the Files panel's ingest button uses (files.ts's
  // ingestFile()) — submitted as a normal chat turn so the result appears
  // in the current conversation rather than navigating away from it.
  async function ingestAttachedFile(f: AttachedFile) {
    if (!f.path || submitting || $tasksStore.finalizing) return;
    // Detach only after the task completes — WikiAgent reads the stable
    // upload copy server-side while the task is in flight, and detaching
    // deletes that same copy (see main.py's detach_chat_file).
    await submitInstruction(
      `Ingest the file "${f.filename}" into the wiki and produce a research note.`,
      { raw_path: f.path, auto_apply: true }
    );
    await removeAttachedFile(f.filename);
  }

  async function removeAttachedFile(filename: string) {
    // An image/PDF not yet sent: also delete its kept copy. Once sent it
    // belongs to the message (the backend refuses to delete it anyway).
    const f = attachedFiles.find(x => x.filename === filename);
    const unsentId = f?.attachment && !f.sent ? f.attachment.id : null;
    const query = unsentId ? `?attachment_id=${encodeURIComponent(unsentId)}` : '';
    try {
      await fetch(apiUrl(`/api/chat/files/${encodeURIComponent(filename)}${query}`), { method: 'DELETE' });
    } catch {
      // Best-effort — backend cache may already be clear on restart
    }
    attachedFiles = attachedFiles.filter(f => f.filename !== filename);
    attachError = null;
  }

  $: activeTask = $tasksStore.active_task_id
    ? $tasksStore.tasks[$tasksStore.active_task_id]
    : null;

  // Reactively update the last assistant turn from the streaming store.
  // Uses get() to read the store without subscribing, avoiding an infinite loop.
  $: if (activeTask) {
    const current = get(chatHistoryStore);
    const idx = current.findLastIndex(
      (t) => t.role === 'assistant' && t.task_id === activeTask!.task_id
    );
    if (idx >= 0) {
      chatHistoryStore.update((turns) => {
        const next = [...turns];
        next[idx] = {
          ...next[idx],
          content:        activeTask!.answer,
          status:         activeTask!.status,
          sources:        activeTask!.sources,
          metadata:       activeTask!.metadata,
          status_message: activeTask!.status_message
        };
        return next;
      });
      scrollToBottom();
    }
  }

  // Pick up tasks injected by ingestFile() before navigation.
  // Uses get() to read the store without subscribing, avoiding an infinite loop.
  $: {
    const state = $tasksStore;
    if (state.active_task_id) {
      const task = state.tasks[state.active_task_id];
      if (
        task &&
        task.source === 'ingest' &&
        task.status === 'complete' &&
        !get(chatHistoryStore).some((t) => t.task_id === task.task_id)
      ) {
        chatHistoryStore.update((turns) => [
          ...turns,
          {
            role:      'user',
            content:   task.instruction,
            timestamp: task.started_at,
          },
          {
            role:           'assistant',
            content:        task.answer,
            task_id:        task.task_id,
            timestamp:      task.started_at + 1,  // +1ms ensures unique key
            status:         task.status,
            sources:        task.sources,
            metadata:       task.metadata,
            status_message: task.status_message,
          },
        ]);
        scrollToBottom();
      }
    }
  }

  async function scrollToBottom() {
    await tick();
    if (messagesEl) {
      messagesEl.scrollTop = messagesEl.scrollHeight;
    }
  }

  // Pushes a user turn + a placeholder assistant turn, then submits the
  // task with the given context. Shared by handleSubmit() (context: {}) and
  // ingestAttachedFile() (context: { raw_path, auto_apply: true }) — the
  // same raw_path-based route files.ts's ingestFile() uses from the Files
  // panel, so a chat-attached file goes through the identical, working
  // WikiAgent ingestion pipeline.
  async function submitInstruction(text: string, context: Record<string, unknown>) {
    submitting = true;
    await tick();
    autoResizeTextarea();

    const task_id = crypto.randomUUID();
    const now = Date.now();

    const conversationId = get(currentConversationId);
    let conversationTitle: string | undefined;
    if (get(isFirstTurnOfConversation)) {
      conversationTitle = text.length > 60 ? text.slice(0, 60) + '…' : text;
      isFirstTurnOfConversation.set(false);
    }

    // Images/PDFs attached since the last message go out with this one
    // (§11.10). The model still sees every attachment's text, as before.
    const toSend = attachedFiles.flatMap(f => (f.attachment && !f.sent ? [f.attachment] : []));
    if (toSend.length > 0) {
      const sentIds = new Set(toSend.map(a => a.id));
      attachedFiles = attachedFiles.map(f =>
        f.attachment && sentIds.has(f.attachment.id) ? { ...f, sent: true } : f
      );
    }

    chatHistoryStore.update((turns) => [
      ...turns,
      {
        role: 'user',
        content: text,
        task_id,
        timestamp: now,
        ...(toSend.length > 0 ? { metadata: { attachments: toSend } } : {})
      }
    ]);
    await scrollToBottom();

    chatHistoryStore.update((turns) => [
      ...turns,
      {
        role: 'assistant',
        content: '',
        task_id,
        timestamp: now + 1,
        status: 'planning',
        status_message: 'Planning…',
        sources: []
      }
    ]);
    await scrollToBottom();

    await submitTask(text, context, task_id, conversationId, conversationTitle, toSend.map(a => a.id));

    submitting = false;
  }

  // A clicked /help link in a reply (MarkdownRenderer): sent exactly as if
  // typed, so it becomes a normal turn and works with no model running.
  // Whatever is in the input box is left alone.
  async function runCommand(cmd: string) {
    if (submitting || $tasksStore.finalizing || reading) return;
    await submitInstruction(cmd, {});
  }

  // The command that opens a built-in page from its source key
  // ("builtin:<set>/<page>.md"): /help for the setup guide, /docs for the
  // architecture pages. null for anything else.
  function builtinCommand(path: string): string | null {
    const m = /^builtin:(user-setup-guide|wiki-seed)\/([a-z0-9][a-z0-9-]*)\.md$/.exec(path);
    if (!m) return null;
    return `${m[1] === 'user-setup-guide' ? '/help' : '/docs'} ${m[2]}`;
  }

  async function handleSubmit() {
    const text = instruction.trim();
    if (!text || submitting || $tasksStore.finalizing || reading) return;

    instruction = '';
    await submitInstruction(text, {});
    inputEl?.focus();
  }

  // A clicked follow-up or starter button. The button goes away once sent,
  // so focus returns to the input box.
  async function sendSuggestion(s: Suggestion) {
    await runCommand(s.instruction);
    inputEl?.focus();
  }

  // The latest reply's follow-ups, or the starters in an empty chat (§7.40).
  // Older replies show none: their "second one" is no longer the latest.
  $: lastTurn = $chatHistoryStore[$chatHistoryStore.length - 1];
  $: suggestions = !lastTurn
    ? STARTERS
    : lastTurn.role === 'assistant' && lastTurn.status === 'complete'
      ? (lastTurn.metadata?.suggestions ?? [])
      : [];

  // A reply's buttons render after its text: scroll once more so they
  // aren't left below the fold. Once per reply, so applying a diff or
  // opening the provenance details doesn't jump the view.
  // The key includes the buttons: the model's replace the first ones a
  // moment later (§7.42), and may take more room.
  let scrolledForTask: string | undefined;
  $: suggestionsKey = `${lastTurn?.task_id}:${suggestions.map((s) => s.instruction).join('|')}`;
  $: if (lastTurn?.status === 'complete' && suggestions.length > 0 && suggestionsKey !== scrolledForTask) {
    scrolledForTask = suggestionsKey;
    scrollToBottom();
  }

  // Tab fills the first suggestion into an empty box without sending it.
  // Escape turns that off until the suggestion changes, so Tab can still
  // move focus for keyboard users.
  let tabDismissedFor: string | null = null;
  $: firstSuggestion = suggestions[0] ?? null;
  $: tabSuggestion =
    firstSuggestion && instruction === '' && firstSuggestion.instruction !== tabDismissedFor
      ? firstSuggestion
      : null;

  async function handleKeydown(e: KeyboardEvent) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSubmit();
    } else if (tabSuggestion && e.key === 'Tab' && !e.shiftKey && !e.altKey && !e.ctrlKey && !e.metaKey) {
      e.preventDefault();
      instruction = tabSuggestion.instruction;
      await tick();
      autoResizeTextarea();
    } else if (tabSuggestion && e.key === 'Escape') {
      tabDismissedFor = tabSuggestion.instruction;
    }
  }

  function autoResizeTextarea() {
    if (!inputEl) return;
    inputEl.style.height = 'auto';
    inputEl.style.height = Math.min(inputEl.scrollHeight, 180) + 'px';
  }

  function formatTime(ts: number): string {
    return new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  }

  // Priority 3 in planner.py is a generic tool-signal priority (web_search,
  // file_op, or url_fetch) — not web-search-specific. Pick the label from
  // whichever tool actually fired instead of hardcoding "Web search".
  // file_op_deferred counts as a file_op match even though tools_fired is
  // empty for it (the write happens after generation completes — see
  // controller_agent.py's _execute_plan Step 7b — so it never lands in
  // plan.tools_to_call). Falls back to a generic label when none/multiple match.
  function p3Provenance(p: {
    tools_fired?:      string[];
    file_op_deferred?: boolean;
  }): { label: string; cls: string } {
    const fired       = p.tools_fired ?? [];
    // §14.21: an instruction naming Wikipedia routes to wikipedia_search
    // alone (planner.py _priority3_wikipedia).
    if (fired.includes('wikipedia_search')) return { label: 'P3 · Wikipedia', cls: 'prov-web' };
    const hasWebSearch = fired.includes('web_search');
    const hasFileOp    = fired.includes('file_op') || !!p.file_op_deferred;
    const hasUrlFetch  = fired.includes('url_fetch');
    const matchCount   = [hasWebSearch, hasFileOp, hasUrlFetch].filter(Boolean).length;

    if (matchCount === 1) {
      if (hasWebSearch) return { label: 'P3 · Web search',     cls: 'prov-web' };
      if (hasFileOp)    return { label: 'P3 · File operation', cls: 'prov-tool' };
      if (hasUrlFetch)  return { label: 'P3 · Page fetch',     cls: 'prov-tool' };
    }
    return { label: 'P3 · Tool', cls: 'prov-tool' };
  }

  // Priority 0 is a leading slash command (planner.py
  // _priority0_slash_command) — label it by the tool it forced. Before
  // this, P0 turns fell through to the "P6 · Inference" default.
  function p0Provenance(p: { tools_fired?: string[] }): { label: string; cls: string } {
    const fired = p.tools_fired ?? [];
    if (fired.includes('wikipedia_search')) return { label: 'P0 · /wikipedia', cls: 'prov-web' };
    if (fired.includes('research'))         return { label: 'P0 · /research',  cls: 'prov-web' };
    if (fired.includes('chart'))            return { label: 'P0 · /chart',     cls: 'prov-tool' };
    if (fired.includes('list_files'))       return { label: 'P0 · /files',     cls: 'prov-tool' };
    return { label: 'P0 · Command', cls: 'prov-tool' };
  }

  // Collapsed-by-default provenance disclosure — one pill per assistant
  // turn showing just the priority route; expanding it reveals the tool/
  // source/grounded detail that used to render inline unconditionally.
  let expandedProv: Record<string, boolean> = {};

  function provKey(turn: Turn): string {
    return turn.task_id ?? String(turn.timestamp);
  }

  function toggleProv(key: string): void {
    expandedProv = { ...expandedProv, [key]: !expandedProv[key] };
  }

  function priorityInfo(p: {
    priority?:         number;
    route?:            string;
    tools_fired?:      string[];
    file_op_deferred?: boolean;
  }): { label: string; cls: string } {
    // Setup-guide replies and questions about Localist (backend
    // setup_help.py / planner Priority 0b, 2026-12-09).
    if (p.route === 'setup_help')          return { label: 'P0 · /help',             cls: 'prov-tool' };
    if (p.route === 'docs')                return { label: 'P0 · /docs',             cls: 'prov-tool' };
    if (p.route === 'setup_help_no_model') return { label: 'Setup guide · no model', cls: 'prov-tool' };
    if (p.route === 'out_of_memory')       return { label: 'Not enough memory',      cls: 'prov-tool' };
    if (p.route === 'localist_docs')       return { label: 'P4 · Localist docs',     cls: 'prov-rag' };
    // Calendar replies (PLAN_calendar.md §4): "/calendar" is Priority 0,
    // everything else the calendar gate saved or listed sits before P2.
    if (p.route === 'calendar_save' || p.route === 'calendar_list') {
      return p.priority === 0
        ? { label: 'P0 · /calendar', cls: 'prov-tool' }
        : { label: 'P2 · Calendar',  cls: 'prov-memory' };
    }
    switch (p.priority) {
      case 0:  return p0Provenance(p);
      case 1:  return { label: 'P1 · Direct',        cls: 'prov-direct' };
      // Priority 2b (planner.py _priority2b_list_files, 2026-12-08) shares
      // the number 2 with memory commands; tools_fired tells them apart.
      case 2:  return (p.tools_fired ?? []).includes('list_files')
                 ? { label: 'P2 · Files',         cls: 'prov-tool' }
                 : { label: 'P2 · Memory write',  cls: 'prov-memory' };
      case 3:  return p3Provenance(p);
      case 4:  return { label: 'P4 · Vault',          cls: 'prov-rag' };
      case 5:  return { label: 'P5 · Episodic',       cls: 'prov-episodic' };
      default: return { label: 'P6 · Inference',      cls: 'prov-default' };
    }
  }

  // ── Review-then-apply wiki diffs ──────────────────────────────
  // Rendering, Apply/Discard, and per-diff UI state now live in
  // DiffBlock.svelte (extracted so the Episode Browsing UI's detail pane
  // can reuse the same logic — see that component's docstring). This
  // handler is ChatPanel's own post-apply sync: it fires after DiffBlock's
  // internal applyDiff() call succeeds, and updates the two chat-side
  // stores DiffBlock doesn't know about.
  function handleDiffApplied(taskId: string, pageName: string) {
    // Source of truth for rendering (works even if the task isn't tracked
    // in tasksStore any more — e.g. a reloaded historical conversation).
    chatHistoryStore.update((turns) =>
      turns.map((t) => {
        if (t.task_id !== taskId || !t.metadata?.pending_diffs) return t;
        return {
          ...t,
          metadata: {
            ...t.metadata,
            pending_diffs: t.metadata.pending_diffs.map((d) =>
              d.page_name === pageName ? { ...d, status: 'applied' as const } : d
            )
          }
        };
      })
    );
    // Also patch tasksStore's copy so a later reactive re-sync (see the
    // activeTask block above) doesn't stomp this back to "pending".
    markDiffApplied(taskId, pageName);
  }

  onMount(() => {
    inputEl?.focus();
  });
</script>

<div class="chat-panel">
  <ModelStatusBanner />

  <!-- Messages -->
  <div class="messages" bind:this={messagesEl}>
    {#if $chatHistoryStore.length === 0}
      <div class="empty-state">
        <div class="empty-icon" aria-hidden="true">
          <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.25" stroke-linecap="round" stroke-linejoin="round">
            <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>
          </svg>
        </div>
        <p class="empty-title">Start a conversation</p>
        <p class="empty-sub">Ask {$assistantName.assistant_name} a question or give an instruction to get started.</p>
        <div class="suggestions suggestions-starters" role="group" aria-label="Suggested questions">
          {#each STARTERS as s (s.instruction)}
            <button
              type="button"
              class="suggestion-btn"
              disabled={submitting || $tasksStore.finalizing || reading}
              on:click={() => sendSuggestion(s)}
            >{s.label}</button>
          {/each}
        </div>
      </div>
    {:else}
      {#each $chatHistoryStore as turn (turn.timestamp)}
        <div class="turn turn-{turn.role} fade-in">
          <div class="turn-meta">
            <span class="turn-role">{turn.role === 'user' ? 'You' : $assistantName.assistant_name}</span>
            <span class="turn-time">{formatTime(turn.timestamp)}</span>
          </div>

          <div class="bubble bubble-{turn.role}" class:brief-reply={turn.metadata?.route === 'daily_brief'}>
            {#if turn.role === 'assistant'}
              {#if turn.status === 'planning' || turn.status === 'streaming'}
                <span class="status-line">
                  <span class="dot dot-success dot-pulse" style="margin-right:6px" />
                  {turn.status_message ?? 'Working…'}
                </span>
              {/if}

              {#if turn.content}
                <EditableTurnContent
                  content={turn.content}
                  streaming={turn.status === 'streaming'}
                  editable={turn.status === 'complete'}
                  composeActive={turn.status === 'complete' && $composeDocument.active}
                  alreadyAdded={$composeDocument.addedTaskIds.includes(provKey(turn))}
                  onAddToDocument={() => addTurnToDocument(provKey(turn), turn.content)}
                  onCommand={turn.role === 'assistant' && turn.status === 'complete' ? runCommand : null}
                  commandsDisabled={submitting || $tasksStore.finalizing || reading}
                />
              {:else if turn.status === 'planning'}
                <span class="placeholder-pulse">···</span>
              {/if}

              <!-- Ollama hybrid inference (§16.37): say so on the reply that
                   moved this conversation to cloud, and when cloud failed
                   and the local model answered instead. -->
              {#if turn.status === 'complete' && turn.metadata?.hybrid}
                {@const h = turn.metadata.hybrid}
                {#if h.fell_back}
                  <p class="hybrid-notice hybrid-notice-warn">
                    Ollama Cloud was unavailable, so <code>{h.model}</code> answered this one. The next
                    message tries the cloud model again.
                  </p>
                {:else if h.swapped}
                  <p class="hybrid-notice">
                    ☁ Moved to Ollama Cloud (<code>{h.model}</code>): this conversation passed
                    {h.cap.toLocaleString()} tokens. It stays on cloud until you start a new chat.
                  </p>
                {/if}
              {/if}

              {#if turn.status === 'complete' && turn.metadata}
                {@const p = turn.metadata}
                {@const key = provKey(turn)}
                {@const info = priorityInfo(p)}
                <button class="prov-toggle" on:click={() => toggleProv(key)}>
                  <span class="prov-chip {info.cls}">{info.label}</span>
                  <span aria-hidden="true">{expandedProv[key] ? '⌃' : '⌄'}</span>
                </button>
                {#if expandedProv[key]}
                  <div class="prov-detail">
                    {#if p.tools_fired && p.tools_fired.length > 0}
                      {#each p.tools_fired as tool}
                        <span class="prov-chip prov-tool">⚙ {tool}</span>
                      {/each}
                    {/if}
                    {#if p.file_op_deferred && !(p.tools_fired && p.tools_fired.includes('file_op'))}
                      <span class="prov-chip prov-tool">⚙ file_op</span>
                    {/if}
                    <!-- Shown when recall actually put a relevant memory in the
                         prompt (episodic_recalled), not when the Planner's
                         memory check fired. Replies stored before that field
                         existed keep their original fetch_episodic chip. -->
                    {#if p.episodic_recalled !== undefined ? p.episodic_recalled > 0 : p.fetch_episodic}
                      <span
                        class="prov-chip prov-episodic-mem"
                        title={p.episodic_recalled !== undefined
                          ? `${p.episodic_recalled} relevant ${p.episodic_recalled === 1 ? 'memory' : 'memories'} used`
                          : undefined}
                      >◎ episodic</span>
                    {/if}
                    {#if p.grounded}
                      <span class="prov-chip prov-grounded">◈ grounded</span>
                    {/if}
                    {#if p.hybrid}
                      <span
                        class="prov-chip {p.hybrid.tier === 'cloud' ? 'prov-cloud' : 'prov-default'}"
                        title="Conversation size {p.hybrid.size.toLocaleString()} tokens; moves to cloud past {p.hybrid.cap.toLocaleString()}"
                      >{p.hybrid.tier === 'cloud' ? '☁' : '⌂'} {p.hybrid.model}</span>
                    {/if}
                    {#if turn.sources && turn.sources.length > 0}
                      {#each turn.sources as src}
                        {#if src.type === 'web'}
                          <a
                            class="badge badge-muted source-badge source-badge-link"
                            href={src.path}
                            target="_blank"
                            rel="noopener noreferrer"
                            title={src.path}
                          >🌐 {src.name}</a>
                        {:else if src.type === 'builtin'}
                          {@const cmd = builtinCommand(src.path)}
                          {#if cmd}
                            <button
                              type="button"
                              class="badge badge-muted source-badge source-badge-link source-badge-button"
                              title="{src.title ?? 'Built-in Localist docs'} (click to open)"
                              disabled={submitting || $tasksStore.finalizing || reading}
                              on:click={() => runCommand(cmd)}
                            >📘 {src.name}</button>
                          {:else}
                            <span class="badge badge-muted source-badge" title="Built-in Localist docs">
                              📘 {src.name}
                            </span>
                          {/if}
                        {:else}
                          <span class="badge badge-muted source-badge" title={src.path}>
                            {src.type === 'wiki' ? '📄' : '📁'} {src.name}
                          </span>
                        {/if}
                      {/each}
                    {/if}
                  </div>
                {/if}
              {/if}

              {#if turn.status === 'complete' && turn.metadata?.chart}
                <ChartRenderer config={turn.metadata.chart.chart_config} />
              {/if}

              {#if turn.status === 'complete' && turn.metadata?.calendar?.action === 'saved' && turn.metadata.calendar.entry}
                <CalendarSavedCard entry={turn.metadata.calendar.entry} />
              {/if}

              {#if turn.status === 'complete' && turn.metadata?.pending_diffs && turn.task_id}
                <DiffBlock
                  taskId={turn.task_id}
                  diffs={turn.metadata.pending_diffs}
                  onApplied={(pageName) => handleDiffApplied(turn.task_id ?? '', pageName)}
                />
              {/if}

              {#if turn.status === 'failed'}
                <span class="error-line">
                  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                    <circle cx="12" cy="12" r="10"/>
                    <line x1="15" y1="9" x2="9" y2="15"/>
                    <line x1="9" y1="9" x2="15" y2="15"/>
                  </svg>
                  Task failed.
                </span>
              {/if}
            {:else}
              {#if attachmentsOf(turn.metadata).length > 0}
                <MessageAttachments attachments={attachmentsOf(turn.metadata)} />
              {/if}
              {turn.content}
            {/if}
          </div>
          {#if turn === lastTurn && suggestions.length > 0}
            <div class="suggestions" role="group" aria-label="Suggested follow-ups">
              {#each suggestions as s (s.instruction)}
                <button
                  type="button"
                  class="suggestion-btn"
                  title={s.instruction}
                  disabled={submitting || $tasksStore.finalizing || reading}
                  on:click={() => sendSuggestion(s)}
                >{s.label}</button>
              {/each}
            </div>
          {/if}
        </div>
      {/each}
    {/if}
  </div>

  <!-- Input bar -->
  <div class="input-bar">
    <div class="input-wrap">
      <button
        class="attach-btn"
        on:click={() => fileInputEl.click()}
        disabled={submitting}
        aria-label="Attach a file"
        title="Attach file"
        type="button"
      >
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <line x1="12" y1="5" x2="12" y2="19"/>
          <line x1="5" y1="12" x2="19" y2="12"/>
        </svg>
      </button>
      <div class="pin-btn-wrap">
        <button
          class="attach-btn pin-btn"
          on:click={toggleWikiPicker}
          disabled={submitting}
          aria-label="Pin a wiki page"
          title="Pin a wiki page"
          type="button"
        >
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/>
          </svg>
        </button>
        {#if showWikiPicker}
          <div
            class="wiki-picker-backdrop"
            role="button"
            tabindex="-1"
            aria-label="Close wiki page picker"
            on:click={() => (showWikiPicker = false)}
            on:keydown={(e) => e.key === 'Escape' && (showWikiPicker = false)}
          ></div>
          <div class="wiki-picker">
            {#if $wikiLoading}
              <p class="wiki-picker-status">Loading…</p>
            {:else if $wikiError}
              <p class="wiki-picker-status wiki-picker-error">{$wikiError}</p>
            {:else if $wikiFiles.length === 0}
              <p class="wiki-picker-status">No wiki pages found.</p>
            {:else}
              {#each $wikiFiles as page (page.name)}
                <button class="wiki-picker-item" type="button" on:click={() => pinWikiPage(page.name)}>
                  {page.name}
                </button>
              {/each}
            {/if}
          </div>
        {/if}
      </div>
      <button
        class="attach-btn"
        class:attach-btn-active={$composeDocument.active}
        on:click={toggleComposeMode}
        aria-label={$composeDocument.active ? 'Close compose mode' : 'Open compose mode'}
        title={$composeDocument.active ? 'Close compose mode' : 'Compose a document across turns'}
        type="button"
      >
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
          <polyline points="14 2 14 8 20 8"/>
          <line x1="16" y1="13" x2="8" y2="13"/>
          <line x1="16" y1="17" x2="8" y2="17"/>
          <line x1="10" y1="9" x2="8" y2="9"/>
        </svg>
      </button>
      <textarea
        bind:this={inputEl}
        bind:value={instruction}
        on:keydown={handleKeydown}
        on:input={autoResizeTextarea}
        placeholder={tabSuggestion
          ? tabSuggestion.label
          : `Ask ${$assistantName.assistant_name} a question or give an instruction…`}
        rows="1"
        class="chat-input"
        aria-label="Message input"
      />
      <button
        class="send-btn"
        on:click={handleSubmit}
        disabled={!instruction.trim() || $tasksStore.finalizing || reading}
        aria-label="Send message"
        title={reading
          ? readingHint
          : $tasksStore.finalizing
            ? 'Saving previous turn — send available shortly'
            : 'Send (Enter)'}
      >
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <line x1="22" y1="2" x2="11" y2="13"/>
          <polygon points="22 2 15 22 11 13 2 9 22 2"/>
        </svg>
      </button>
    </div>
    {#if attachedFiles.length > 0 || attachError}
      <div class="attached-files">
        {#each attachedFiles as f (f.filename)}
          <span
            class="file-pill"
            class:file-pill-extracting={f.extracting}
            class:file-pill-ready={f.ready}
            title={f.extracting ? undefined : pillTitle(f)}
          >
            {#if f.extracting}
              <span class="dot dot-success dot-pulse" aria-hidden="true" />
              <span class="file-pill-name" title={f.filename}>{f.filename}</span>
              <span class="file-pill-status">
                {extOf(f.filename) === '.pdf' ? 'Extracting text…' : 'Reading image…'}
                {readingSeconds(f)} s
              </span>
            {:else}
              {#if f.ready}
                <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <polyline points="20 6 9 17 4 12"/>
                </svg>
              {:else if f.source === 'wiki_pin'}
                <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/>
                </svg>
              {:else if f.attachment?.kind === 'image'}
                <img class="file-pill-thumb" src={attachmentUrl(f.attachment.id)} alt="" aria-hidden="true" />
              {:else if isImageFile(f.filename)}
                <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <rect x="3" y="3" width="18" height="18" rx="2" ry="2"/>
                  <circle cx="8.5" cy="8.5" r="1.5"/>
                  <polyline points="21 15 16 10 5 21"/>
                </svg>
              {:else}
                <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <line x1="12" y1="5" x2="12" y2="19"/>
                  <line x1="5" y1="12" x2="19" y2="12"/>
                </svg>
              {/if}
              <span class="file-pill-name">{f.filename}</span>
              {#if f.ready}
                <span class="file-pill-status file-pill-status-ready">Ready</span>
              {:else}
                <span class="file-pill-tokens">~{f.tokenEstimate.toLocaleString()}t</span>
              {/if}
              {#if f.path}
                <button
                  class="file-pill-ingest"
                  on:click={() => ingestAttachedFile(f)}
                  disabled={submitting || $tasksStore.finalizing}
                  aria-label="Ingest {f.filename} into wiki"
                  title="Ingest into wiki"
                >
                  <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                    <path d="M12 20V10M12 4v2M6 12l6-6 6 6"/>
                  </svg>
                </button>
              {/if}
              <button
                class="file-pill-remove"
                on:click={() => removeAttachedFile(f.filename)}
                aria-label="Remove {f.filename}"
                title="Remove"
              >
                <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" aria-hidden="true">
                  <line x1="18" y1="6" x2="6" y2="18"/>
                  <line x1="6" y1="6" x2="18" y2="18"/>
                </svg>
              </button>
            {/if}
          </span>
        {/each}
        {#if attachError}
          <span class="attach-error">{attachError}</span>
        {/if}
      </div>
    {/if}
    {#if reading}
      <p class="input-hint input-hint-reading" role="status">
        {readingHint}
        {#if readingFiles.some(f => readingSeconds(f) >= SLOW_READ_HINT_S)}
          The first image can take up to a minute while the model loads.
        {/if}
      </p>
    {:else}
      <p class="input-hint">
        {#if tabSuggestion}
          <kbd>Tab</kbd> to use the suggestion · <kbd>Esc</kbd> to skip it
        {:else}
          <kbd>Enter</kbd> to send · <kbd>Shift+Enter</kbd> for new line
        {/if}
      </p>
    {/if}
    <input
      bind:this={fileInputEl}
      type="file"
      accept={[...ALLOWED_EXTENSIONS].join(',')}
      style="display:none"
      on:change={handleFileSelect}
      aria-hidden="true"
      tabindex="-1"
    />
  </div>
</div>

<style>
  /* Daily news brief: its section headings (US, World, Business, …) in blue. */
  .brief-reply :global(.md-render h2) {
    color: var(--text-accent);
  }

  .chat-panel {
    display: flex;
    flex-direction: column;
    flex: 1;
    min-height: 0;
    overflow: hidden;
  }

  /* ── Messages ─────────────────────────────── */
  .messages {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    padding: var(--sp-6) var(--sp-8);
    display: flex;
    flex-direction: column;
    gap: var(--sp-6);
    scroll-behavior: smooth;
  }

  /* Empty state */
  .empty-state {
    flex: 1;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: var(--sp-3);
    text-align: center;
    padding: var(--sp-16) var(--sp-8);
    color: var(--text-tertiary);
  }
  .empty-icon {
    opacity: 0.3;
    margin-bottom: var(--sp-2);
  }
  .empty-title {
    font-size: var(--text-md);
    font-weight: 500;
    color: var(--text-secondary);
  }
  .empty-sub {
    font-size: var(--text-sm);
    max-width: 340px;
    line-height: 1.6;
    color: var(--text-tertiary);
  }

  /* Follow-up buttons under the latest reply, and a new chat's starters */
  .suggestions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-2);
    margin-top: var(--sp-1);
  }
  .suggestions-starters {
    justify-content: center;
    margin-top: var(--sp-3);
  }
  .suggestion-btn {
    max-width: 100%;
    padding: 5px 12px;
    border: 1px solid var(--border);
    border-radius: 999px;
    background: transparent;
    color: var(--text-secondary);
    font-family: inherit;
    font-size: var(--text-sm);
    line-height: 1.4;
    text-align: left;
    cursor: pointer;
    transition: background var(--dur-fast) var(--ease), color var(--dur-fast) var(--ease);
  }
  .suggestion-btn:hover:not(:disabled) { background: var(--bg-hover); color: var(--text-primary); }
  .suggestion-btn:disabled { opacity: 0.5; cursor: default; }

  /* Turn */
  .turn {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
    max-width: 780px;
  }

  .turn-user {
    align-self: flex-end;
    align-items: flex-end;
  }

  .turn-assistant {
    align-self: flex-start;
    align-items: flex-start;
  }

  .turn-meta {
    display: flex;
    align-items: baseline;
    gap: var(--sp-2);
    padding: 0 var(--sp-2);
  }

  .turn-role {
    font-size: var(--text-xs);
    font-weight: 600;
    font-family: var(--font-mono);
    letter-spacing: 0.05em;
    color: var(--text-tertiary);
    text-transform: uppercase;
  }

  .turn-time {
    font-size: var(--text-xs);
    color: var(--text-muted);
    font-family: var(--font-mono);
    opacity: 0;
    transition: opacity var(--dur-base) var(--ease);
  }

  .turn:hover .turn-time { opacity: 1; }

  /* Bubbles */
  .bubble {
    padding: var(--sp-3) var(--sp-4);
    border-radius: var(--radius-lg);
    font-size: 13.5px;
    line-height: 1.6;
    max-width: 680px;
    word-break: break-word;
  }

  .bubble-user {
    background: var(--accent-dim);
    border: 1px solid var(--accent-mid);
    color: var(--text-primary);
    border-bottom-right-radius: var(--radius-sm);
  }

  .bubble-assistant {
    background: var(--bg-panel);
    border: 1px solid var(--border);
    color: var(--text-primary);
    border-bottom-left-radius: var(--radius-sm);
    min-width: 120px;
  }

  .status-line {
    display: flex;
    align-items: center;
    font-size: var(--text-xs);
    font-family: var(--font-mono);
    color: var(--text-tertiary);
    margin-bottom: var(--sp-2);
  }

  .placeholder-pulse {
    color: var(--text-tertiary);
    font-family: var(--font-mono);
    letter-spacing: 0.15em;
    animation: pulse 1.5s ease-in-out infinite;
  }

  .error-line {
    display: flex;
    align-items: center;
    gap: var(--sp-1);
    font-size: var(--text-xs);
    color: var(--error);
    font-family: var(--font-mono);
    margin-top: var(--sp-2);
  }

  .prov-toggle {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    margin-top: var(--sp-2);
    padding: 0;
    background: none;
    border: none;
    cursor: pointer;
    color: var(--text-tertiary);
    font-family: var(--font-mono);
    font-size: 10.5px;
    transition: color var(--dur-fast) var(--ease);
  }
  .prov-toggle:hover { color: var(--text-secondary); }
  .prov-toggle .prov-chip { pointer-events: none; }

  .prov-detail {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-1);
    margin-top: var(--sp-2);
  }

  .source-badge {
    font-size: 11px;
    cursor: default;
  }

  .source-badge-link {
    text-decoration: none;
    color: inherit;
    cursor: pointer;
  }
  .source-badge-link:hover {
    background: var(--bg-hover);
  }
  /* A built-in doc chip: a <button>, so reset the browser's button look. */
  .source-badge-button {
    border: none;
    line-height: inherit;
  }
  .source-badge-button:disabled {
    cursor: default;
    opacity: 0.6;
  }
  .source-badge-button:disabled:hover {
    background: var(--bg-active);
  }

  /* Wiki diff review block styles now live in DiffBlock.svelte. */

  /* ── Input bar ────────────────────────────── */
  .input-bar {
    flex-shrink: 0;
    padding: var(--sp-4) var(--sp-8) var(--sp-5);
    border-top: 1px solid var(--border);
    background: var(--bg);
  }

  .input-wrap {
    display: flex;
    align-items: flex-end;
    gap: var(--sp-2);
    background: var(--bg-raised);
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    padding: var(--sp-3) var(--sp-3) var(--sp-3) var(--sp-4);
    transition: border-color var(--dur-fast) var(--ease);
  }

  .input-wrap:focus-within {
    border-color: var(--accent);
    box-shadow: 0 0 0 3px var(--border-focus);
  }

  .chat-input {
    flex: 1;
    background: none;
    border: none;
    outline: none;
    resize: none;
    color: var(--text-primary);
    font-size: 13px;
    line-height: 1.6;
    padding: 0;
    min-height: 22px;
    max-height: 180px;
    overflow-y: auto;
  }

  .chat-input:disabled { opacity: 0.5; }
  .chat-input::placeholder { color: var(--text-tertiary); }
  /* A long suggestion stays on the box's one line. */
  .chat-input:placeholder-shown { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

  .send-btn {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 32px;
    height: 32px;
    border-radius: var(--radius);
    background: var(--accent);
    color: #fff;
    flex-shrink: 0;
    transition:
      background var(--dur-fast) var(--ease),
      transform var(--dur-fast) var(--ease),
      opacity var(--dur-fast) var(--ease);
  }

  .send-btn:hover:not(:disabled) { background: #6fa3ff; }

  .send-btn:disabled {
    background: var(--bg-active);
    color: var(--text-muted);
    opacity: 1;
  }

  .input-hint {
    margin-top: var(--sp-2);
    font-size: var(--text-xs);
    color: var(--text-muted);
    text-align: right;
  }

  .input-hint-reading {
    color: var(--text-secondary);
  }

  .input-hint kbd {
    font-family: var(--font-mono);
    font-size: 10px;
    background: var(--bg-active);
    padding: 1px 5px;
    border-radius: 3px;
    border: 1px solid var(--border);
    color: var(--text-tertiary);
  }

  .prov-chip {
    font-size: 10px;
    font-family: var(--font-mono);
    padding: 2px 7px;
    border-radius: 999px;
    letter-spacing: 0.03em;
    font-weight: 500;
    border: 1px solid transparent;
  }

  .prov-direct   { background: var(--bg-active); color: var(--text-tertiary); border-color: var(--border); }
  .prov-memory   { background: #1a2a1a;           color: #7ecf7e; border-color: #2d4a2d; }
  .prov-web      { background: #1a1a2e;           color: #7ea8cf; border-color: #2d3a5a; }
  .prov-rag      { background: #2a1a2e;           color: #b07ecf; border-color: #4a2d5a; }
  .prov-episodic { background: #2a2218;           color: #cfb07e; border-color: #5a4a2d; }
  .prov-default  { background: var(--bg-active); color: var(--text-tertiary); border-color: var(--border); }
  .prov-tool     { background: #1e1e1e;           color: #cf9a7e; border-color: #4a3020; }
  .prov-episodic-mem { background: #2a2218;       color: #cfb07e; border-color: #5a4a2d; }
  .prov-grounded { background: #1a2a1a;           color: #7ecf7e; border-color: #2d4a2d; }
  .prov-cloud    { background: #1a1a2e;           color: #7ea8cf; border-color: #2d3a5a; }

  .hybrid-notice {
    margin: var(--sp-2) 0 0;
    font-size: var(--text-xs);
    line-height: 1.5;
    color: var(--text-tertiary);
  }
  .hybrid-notice-warn { color: var(--warning); }
  .hybrid-notice code { font-size: 10.5px; }

  .attach-btn {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 28px;
    height: 28px;
    border-radius: var(--radius);
    color: var(--text-tertiary);
    flex-shrink: 0;
    transition: color var(--dur-fast) var(--ease);
  }
  .attach-btn:hover:not(:disabled) { color: var(--text-secondary); }
  .attach-btn:disabled { opacity: 0.4; }

  .attach-btn-active { color: var(--accent); }
  .attach-btn-active:hover:not(:disabled) { color: var(--accent); }

  .pin-btn-wrap { position: relative; flex-shrink: 0; }

  .wiki-picker-backdrop {
    position: fixed;
    inset: 0;
    z-index: 20;
  }

  .wiki-picker {
    position: absolute;
    bottom: calc(100% + 6px);
    left: 0;
    z-index: 21;
    min-width: 220px;
    max-width: 320px;
    max-height: 240px;
    overflow-y: auto;
    background: var(--bg-raised);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    box-shadow: var(--shadow-md, 0 4px 12px rgba(0, 0, 0, 0.25));
    padding: var(--sp-1) 0;
  }

  .wiki-picker-item {
    display: block;
    width: 100%;
    text-align: left;
    padding: var(--sp-1) var(--sp-2);
    font-size: 12px;
    font-family: var(--font-mono);
    color: var(--text-secondary);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .wiki-picker-item:hover { background: var(--bg-active); color: var(--text-primary); }

  .wiki-picker-status {
    padding: var(--sp-1) var(--sp-2);
    font-size: 12px;
    color: var(--text-muted);
  }
  .wiki-picker-error { color: var(--error); }

  .attached-files {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--sp-1);
    padding: var(--sp-2) 0 0;
  }

  .file-pill {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    background: var(--bg-raised);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 2px var(--sp-2);
    font-size: 11px;
    font-family: var(--font-mono);
    color: var(--text-secondary);
    max-width: 280px;
  }

  .file-pill-thumb {
    width: 16px;
    height: 16px;
    border-radius: 3px;
    object-fit: cover;
    flex-shrink: 0;
  }

  .file-pill-name {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    max-width: 180px;
  }

  .file-pill-tokens {
    color: var(--text-muted);
    flex-shrink: 0;
  }

  .file-pill-extracting {
    opacity: 0.85;
  }

  .file-pill-ready {
    border-color: var(--success);
    color: var(--success);
    background: var(--success-dim);
  }

  .file-pill-status-ready {
    font-style: normal;
    color: var(--success);
  }

  .file-pill-status {
    color: var(--text-tertiary);
    font-style: italic;
    flex-shrink: 0;
  }

  .file-pill-remove,
  .file-pill-ingest {
    display: flex;
    align-items: center;
    color: var(--text-muted);
    flex-shrink: 0;
    padding: 0;
    transition: color var(--dur-fast) var(--ease);
  }
  .file-pill-remove:hover { color: var(--error); }
  .file-pill-ingest:hover:not(:disabled) { color: var(--accent); }
  .file-pill-ingest:disabled { opacity: 0.4; cursor: default; }

  .attach-error {
    font-size: 11px;
    color: var(--error);
    font-family: var(--font-mono);
    padding: 0 var(--sp-1);
  }
</style>
