<script lang="ts">
  import { isTauri } from '@tauri-apps/api/core';
  import { APP_VERSION } from '$lib/version';
  import { onMount, tick } from 'svelte';
  import { health, checkHealth, backendReady } from '$lib/stores/server';
  import { apiUrl } from '$lib/api';
  import {
    modelConfig,
    RUNTIME_BACKENDS,
    RUNTIME_BACKEND_LABELS,
    isHostedBackend,
    type RuntimeBackend
  } from '$lib/stores/model';
  import {
    runtimeBackendSwitchLoading,
    runtimeBackendSwitchError,
    runtimeBackendSwitchWarning,
    switchRuntimeBackend,
    fetchBackendModels,
    pinChatModel,
    type ChatModelSource,
    type ModelDetail
  } from '$lib/stores/runtimeBackendSwitch';
  import {
    embeddingModelSwitchLoading,
    embeddingModelSwitchError,
    setEmbeddingModel
  } from '$lib/stores/embeddingModelSwitch';
  import { confirmDialog } from '$lib/confirmDialog';
  import BackendWaitingNote from '$lib/components/BackendWaitingNote.svelte';
  import { theme } from '$lib/stores/theme';
  import { fontSize, FONT_SIZES } from '$lib/stores/fontSize';
  import { calendarVisible, weekStart } from '$lib/stores/calendar';
  import { browser } from '$app/environment';
  import { page } from '$app/stores';
  import {
    retentionSettings,
    retentionSettingsLoading,
    retentionSettingsError,
    loadRetentionSettings,
    setRetentionPreset,
    setEpisodeRetentionPreset,
    type EvictionPreset
  } from '$lib/stores/retentionSettings';
  import {
    reembedLoading,
    reembedError,
    reembedCorpus,
    type CalibrationResponse,
    type GateCalibrationResponse,
    type ReembedCorpusResponse,
    type ReembedStoreCounts
  } from '$lib/stores/reembedCorpus';
  import {
    newsPreferences,
    newsPreferencesLoading,
    newsPreferencesError,
    loadNewsPreferences,
    setNewsPreferences
  } from '$lib/stores/newsPreferences';
  import {
    assistantName,
    assistantNameLoading,
    assistantNameError,
    loadAssistantName,
    setAssistantName
  } from '$lib/stores/assistantName';
  import {
    githubWatchPins,
    githubWatchPinsLoading,
    githubWatchPinsError,
    loadGithubWatchPins,
    setGithubWatchPins
  } from '$lib/stores/githubWatchPins';
  import {
    apiKeysStatus,
    apiKeysLoading,
    apiKeysError,
    loadApiKeysStatus,
    setApiKeys,
    type ApiKeysUpdate
  } from '$lib/stores/apiKeys';
  import { openGithubWatch, fetchGithubWatchPreview } from '$lib/stores/githubWatch';
  import { openExternal } from '$lib/openExternal';

  // General | Advanced tabs (§7.34). General holds everyday choices and on/off
  // preferences; Advanced holds keys, integrations, the server URL and logs.
  // The last tab picked is remembered per browser; a link to a card's anchor
  // (e.g. the model banner's /settings#openrouter-key-input) opens whichever
  // tab holds that card.
  type SettingsTab = 'general' | 'advanced';
  const SETTINGS_TABS: { value: SettingsTab; label: string }[] = [
    { value: 'general', label: 'General' },
    { value: 'advanced', label: 'Advanced' }
  ];
  const SETTINGS_TAB_KEY = 'localist-settings-tab';
  const ADVANCED_ANCHORS = new Set([
    'langsearch-key-input',
    'brave-key-input',
    'newsapi-key-input',
    'github-token-input',
    'openrouter-key-input',
    'pinned-repo-input',
    'news-home-country',
    'news-local-query',
    'backend-url'
  ]);

  function tabForHash(hash: string): SettingsTab | null {
    const id = hash.replace(/^#/, '');
    if (!id) return null;
    return ADVANCED_ANCHORS.has(id) ? 'advanced' : 'general';
  }

  function initialSettingsTab(): SettingsTab {
    if (!browser) return 'general';
    const fromHash = tabForHash(window.location.hash);
    if (fromHash) return fromHash;
    try {
      return localStorage.getItem(SETTINGS_TAB_KEY) === 'advanced' ? 'advanced' : 'general';
    } catch {
      return 'general';
    }
  }

  let settingsTab: SettingsTab = initialSettingsTab();

  function setSettingsTab(t: SettingsTab) {
    settingsTab = t;
    try {
      localStorage.setItem(SETTINGS_TAB_KEY, t);
    } catch {
      /* storage unavailable — the tab just isn't remembered */
    }
  }

  // Anchor links followed while Settings is already open (or right after it
  // opens): switch to the tab that holds the target, then scroll to it once
  // it has rendered.
  async function revealAnchor(hash: string) {
    const t = tabForHash(hash);
    if (!t) return;
    settingsTab = t;
    await tick();
    document.getElementById(hash.slice(1))?.scrollIntoView({ block: 'center' });
  }
  $: if (browser) void revealAnchor($page.url.hash);

  const GITHUB_NEW_TOKEN_URL = 'https://github.com/settings/tokens/new?description=Localist';
  const OPENROUTER_KEYS_URL = 'https://openrouter.ai/settings/keys';
  const LANGSEARCH_KEYS_URL = 'https://langsearch.com/api-keys';
  const BRAVE_KEYS_URL = 'https://api-dashboard.search.brave.com/app/keys';
  const NEWSAPI_REGISTER_URL = 'https://newsapi.org/register';

  const EVICTION_PRESETS: { value: EvictionPreset; label: string }[] = [
    { value: '7d',      label: '7 days' },
    { value: '30d',     label: '30 days' },
    { value: '90d',     label: '90 days' },
    { value: 'forever', label: 'Forever' }
  ];

  // Every loader below fetches once. Waiting for backendReady() keeps an
  // early fetch (Settings opened while the packaged app's backend sidecar is
  // still starting) from failing silently and leaving every card on its
  // defaults until the page is reopened.
  onMount(() => {
    void backendReady().then(() => {
      loadRetentionSettings();
      loadMemoryStats();
      loadLogsStatus();
      loadPersonaStatus();
      void loadNewsPreferences().then(() => {
        homeCountryInput = $newsPreferences.home_country;
        localQueryInput  = $newsPreferences.local_query ?? '';
        selectedTopics   = $newsPreferences.topics;
      });
      void loadAssistantName().then(() => {
        assistantNameInput = $assistantName.assistant_name;
      });
      void loadGithubWatchPins().then(() => {
        pinnedRepos = $githubWatchPins.repos;
      });
      void loadApiKeysStatus();
    });
  });

  // Primitive, so it only invalidates when it actually flips — reactive
  // blocks keyed on it don't re-run on every 15s health poll. Same signal
  // backendReady() waits on: never set by the startup grace running out.
  $: backendUp = $health.ever_ok;

  // Ollama "Keep model loaded" (§16.36) and prompt-cache status (§3.7e),
  // both shown in the Chat Model card. On a failed write the select snaps
  // back to the server's last-known value (no optimistic update).
  const KEEP_ALIVE_LABELS: Record<string, string> = {
    off: "Off (use Ollama's own default: 5 idle minutes unless OLLAMA_KEEP_ALIVE is set)",
    '1m': '1 minute',
    '5m': '5 minutes',
    '15m': '15 minutes',
    '30m': '30 minutes',
    '1h': '1 hour',
    '4h': '4 hours',
    always: 'Always'
  };
  let keepAlive = 'off';
  let keepAliveChoices: string[] = Object.keys(KEEP_ALIVE_LABELS);
  let keepAliveSaving = false;
  let keepAliveError: string | null = null;

  async function loadKeepAlive() {
    try {
      const res = await fetch(apiUrl('/api/settings/ollama-keep-alive'));
      if (!res.ok) return;
      const data = await res.json();
      keepAlive = data.keep_alive;
      keepAliveChoices = data.choices ?? keepAliveChoices;
    } catch {
      // Keep the default; the control still reports a real failure on save.
    }
  }

  async function onKeepAliveChange(e: Event) {
    const select = e.currentTarget as HTMLSelectElement;
    const previous = keepAlive;
    keepAliveSaving = true;
    keepAliveError = null;
    try {
      const res = await fetch(apiUrl('/api/settings/ollama-keep-alive'), {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ keep_alive: select.value })
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail ?? `HTTP ${res.status}`);
      keepAlive = data.keep_alive;
    } catch (err) {
      keepAliveError = err instanceof Error ? err.message : String(err);
      keepAlive = previous;
      select.value = previous;
    } finally {
      keepAliveSaving = false;
    }
  }

  // Wikipedia (§14.21.8): two backend switches, read fresh on every request,
  // so a change applies from the next message. The card stays hidden until
  // the backend answers.
  type WikipediaSettings = { enabled: boolean; enrich: boolean };
  let wikipedia: WikipediaSettings | null = null;
  let wikipediaSaving = false;
  let wikipediaError: string | null = null;
  let wikipediaSaved: string | null = null;

  async function loadWikipedia() {
    try {
      const res = await fetch(apiUrl('/api/settings/wikipedia'));
      if (!res.ok) return;
      wikipedia = await res.json();
    } catch {
      // Card stays hidden until the backend answers.
    }
  }

  async function saveWikipedia(patch: Partial<WikipediaSettings>) {
    if (!wikipedia) return;
    const previous = wikipedia;
    wikipedia = { ...wikipedia, ...patch };   // optimistic, reverted on failure
    wikipediaSaving = true;
    wikipediaError = null;
    wikipediaSaved = null;
    try {
      const res = await fetch(apiUrl('/api/settings/wikipedia'), {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch)
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${res.status}`);
      wikipedia = data;
      wikipediaSaved = 'Saved — applies from your next message.';
    } catch (err) {
      wikipediaError = err instanceof Error ? err.message : String(err);
      wikipedia = previous;
    } finally {
      wikipediaSaving = false;
    }
  }

  // Suggested follow-ups (§7.42): LOCALIST_FOLLOWUPS, read on every reply.
  // Saves at once; the card stays hidden until the backend answers.
  type FollowupsMode = 'smart' | 'simple' | 'off';
  const FOLLOWUP_MODES: { value: FollowupsMode; label: string }[] = [
    { value: 'smart', label: 'Smart' },
    { value: 'simple', label: 'Simple' },
    { value: 'off', label: 'Off' }
  ];
  let followupsMode: FollowupsMode | null = null;
  let followupsSaving = false;
  let followupsError: string | null = null;
  let followupsSaved: string | null = null;

  async function loadFollowups() {
    try {
      const res = await fetch(apiUrl('/api/settings/followups'));
      if (!res.ok) return;
      followupsMode = (await res.json()).mode;
    } catch {
      // Card stays hidden until the backend answers.
    }
  }

  async function saveFollowups(mode: FollowupsMode) {
    if (followupsMode === null || mode === followupsMode) return;
    const previous = followupsMode;
    followupsMode = mode;   // optimistic, reverted on failure
    followupsSaving = true;
    followupsError = null;
    followupsSaved = null;
    try {
      const res = await fetch(apiUrl('/api/settings/followups'), {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode })
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${res.status}`);
      followupsMode = data.mode;
      followupsSaved = 'Saved — applies from your next message.';
    } catch (err) {
      followupsError = err instanceof Error ? err.message : String(err);
      followupsMode = previous;
    } finally {
      followupsSaving = false;
    }
  }

  // Image understanding (§22.16): which Ollama vision model describes
  // images attached to a chat. "" = automatic (a model on this Mac), "off" =
  // Apple's on-device analysis only, or a model name. Saves at once; the
  // next upload uses it. The card stays hidden until the backend answers.
  type ImageModelSettings = {
    engine: 'omlx' | 'ollama'; // oMLX active: its own chat model describes (§22.19)
    model: string;
    resolved: string;
    local_models: string[];
    cloud_models: string[];
    models_error: string | null;
    apple_vision: boolean;
  };
  let imageModel: ImageModelSettings | null = null;
  let imageModelSaving = false;
  let imageModelError: string | null = null;
  let imageModelSaved: string | null = null;

  async function loadImageModel() {
    try {
      const res = await fetch(apiUrl('/api/settings/image-model'));
      if (!res.ok) return;
      imageModel = await res.json();
    } catch {
      // Card stays hidden until the backend answers.
    }
  }

  async function saveImageModel(model: string) {
    if (!imageModel) return;
    const previous = imageModel;
    imageModel = { ...imageModel, model };   // optimistic, reverted on failure
    imageModelSaving = true;
    imageModelError = null;
    imageModelSaved = null;
    try {
      const res = await fetch(apiUrl('/api/settings/image-model'), {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ model })
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${res.status}`);
      imageModel = data;
      imageModelSaved = 'Saved — applies to the next image you attach.';
    } catch (err) {
      imageModelError = err instanceof Error ? err.message : String(err);
      imageModel = previous;
    } finally {
      imageModelSaving = false;
    }
  }

  $: imageByOmlx = imageModel?.engine === 'omlx';
  $: imageModelIsCloud =
    !imageByOmlx &&
    !!imageModel?.resolved &&
    (imageModel.cloud_models.includes(imageModel.resolved) || imageModel.resolved.endsWith('-cloud'));
  $: imageModelMissing =
    !!imageModel &&
    !imageByOmlx &&
    imageModel.model !== '' &&
    imageModel.model !== 'off' &&
    !imageModel.local_models.includes(imageModel.model) &&
    !imageModel.cloud_models.includes(imageModel.model);

  // Ollama hybrid inference (§16.37): local model until a conversation
  // passes the token cap, then the cloud model. Every change saves at once
  // (PUT /settings/ollama-hybrid); on a failed save the controls snap back
  // to the last saved values.
  type HybridSettings = {
    enabled: boolean;
    local_model: string;
    cloud_model: string;
    token_cap: number;
    cap_presets: number[];
    cap_min: number;
    cap_max: number;
    active: boolean;
    local_models: string[];
    cloud_models: string[];
    models_error: string | null;
  };
  let hybrid: HybridSettings | null = null;
  let hybridSaving = false;
  let hybridError: string | null = null;
  let hybridCapCustom = false;
  let hybridCapInput = '';

  function syncHybridCapControls(h: HybridSettings) {
    hybridCapCustom = !h.cap_presets.includes(h.token_cap);
    hybridCapInput = String(h.token_cap);
  }

  async function loadHybrid() {
    try {
      const res = await fetch(apiUrl('/api/settings/ollama-hybrid'));
      if (!res.ok) return;
      hybrid = await res.json();
      if (hybrid) syncHybridCapControls(hybrid);
    } catch {
      // Card stays hidden until the backend answers.
    }
  }

  async function saveHybrid(patch: Partial<Pick<HybridSettings, 'enabled' | 'local_model' | 'cloud_model' | 'token_cap'>>) {
    const saved = hybrid;
    if (!saved) return;
    hybridSaving = true;
    hybridError = null;
    try {
      const res = await fetch(apiUrl('/api/settings/ollama-hybrid'), {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch)
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail ?? `HTTP ${res.status}`);
      // PUT doesn't re-list models; keep the lists from the last GET.
      const next: HybridSettings = {
        ...data,
        local_models: saved.local_models,
        cloud_models: saved.cloud_models,
        models_error: saved.models_error
      };
      hybrid = next;
      syncHybridCapControls(next);
      void checkHealth();   // the appbar chip reads hybrid status from /health
    } catch (err) {
      hybridError = err instanceof Error ? err.message : String(err);
      hybrid = { ...saved };   // re-render: controls snap back to saved values
      syncHybridCapControls(saved);
    } finally {
      hybridSaving = false;
    }
  }

  function onHybridToggle(e: Event) {
    if (!hybrid) return;
    const on = (e.currentTarget as HTMLInputElement).checked;
    if (!on) return void saveHybrid({ enabled: false });
    // First time on: preselect sensible models — the current chat model
    // when it fits, else the first of each kind.
    const local =
      hybrid.local_model ||
      (hybrid.local_models.includes($health.chat_model) ? $health.chat_model : hybrid.local_models[0] ?? '');
    const cloud =
      hybrid.cloud_model ||
      (hybrid.cloud_models.includes($health.chat_model) ? $health.chat_model : hybrid.cloud_models[0] ?? '');
    void saveHybrid({ enabled: true, local_model: local, cloud_model: cloud });
  }

  function onHybridCapSelect(e: Event) {
    const value = (e.currentTarget as HTMLSelectElement).value;
    if (value === 'custom') {
      hybridCapCustom = true;
      return;
    }
    hybridCapCustom = false;
    void saveHybrid({ token_cap: Number(value) });
  }

  function saveHybridCustomCap() {
    const n = Number(hybridCapInput.replace(/[, ]/g, ''));
    if (!Number.isInteger(n)) {
      hybridError = 'Enter a whole number of tokens.';
      return;
    }
    void saveHybrid({ token_cap: n });
  }

  type PrefixCacheStatus = {
    available: boolean;
    backend?: string | null;
    granularity?: 'block' | 'token' | 'unknown' | null;
    prefix_tokens?: number | null;
    block_size?: number | null;
    full_blocks?: number | null;
    cached_tokens?: number | null;
    measured?: boolean;
  };
  let prefixCache: PrefixCacheStatus = { available: false };

  async function loadPrefixCache() {
    try {
      const res = await fetch(apiUrl('/api/settings/prefix-cache'));
      if (res.ok) prefixCache = await res.json();
    } catch {
      prefixCache = { available: false };
    }
  }

  // The warm-up that measures this runs on every backend switch / model
  // pin, so re-read when either changes. Primitives, so the 15s health
  // poll doesn't re-trigger it (same pattern as backendUp).
  $: activeBackendForCache = $modelConfig.backend;
  $: activeChatModelForCache = $health.chat_model;
  $: if (backendUp) {
    void activeBackendForCache;
    void activeChatModelForCache;
    void loadPrefixCache();
    void loadKeepAlive();
    void loadHybrid();
    void loadWikipedia();
    void loadFollowups();
    void loadImageModel();
  }

  const fmt = (n: number | null | undefined) => (n ?? 0).toLocaleString();

  // Log files (§7.30) — the packaged app writes backend.log / mcp.log /
  // app.log to ~/Library/Logs/Localist; "Show logs" asks the backend to
  // open that folder in Finder (works in the desktop app and the web UI).
  type LogFileInfo = { name: string; size: number; modified: string };
  let logsDir = '~/Library/Logs/Localist';
  let logsEnabled = false;
  let logFiles: LogFileInfo[] = [];
  let logsError: string | null = null;
  let logsOpening = false;

  async function loadLogsStatus() {
    try {
      const res = await fetch(apiUrl('/api/settings/logs'));
      if (!res.ok) return;
      const data = await res.json();
      logsDir = data.dir;
      logsEnabled = Boolean(data.enabled);
      logFiles = data.files ?? [];
    } catch {
      // Keep the defaults — the button still reports a real failure.
    }
  }

  async function handleShowLogs() {
    logsError = null;
    logsOpening = true;
    try {
      const res = await fetch(apiUrl('/api/settings/logs/open'), { method: 'POST' });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        logsError = data.detail ?? `Couldn't open the log folder (HTTP ${res.status}).`;
      }
      await loadLogsStatus();
    } catch {
      logsError = "Couldn't reach the backend.";
    } finally {
      logsOpening = false;
    }
  }

  // Persona (§7.45, §3.7g) — wiki/persona.md, the assistant's standing
  // instructions. A default is written on first launch; "Restore default"
  // backs the current one up to backups/ before replacing it.
  type PersonaStatus = {
    exists: boolean;
    is_default: boolean;
    template_available: boolean;
    path: string;
    backup?: string | null;
  };
  let persona: PersonaStatus | null = null;
  let personaBusy = false;
  let personaResult: string | null = null;
  let personaError: string | null = null;

  async function loadPersonaStatus() {
    try {
      const res = await fetch(apiUrl('/api/settings/persona'));
      if (res.ok) persona = await res.json();
    } catch {
      // Card shows its "can't reach" state.
    }
  }

  async function handleRevealPersona() {
    personaError = null;
    personaBusy = true;
    try {
      const res = await fetch(apiUrl('/api/settings/persona/reveal'), { method: 'POST' });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        personaError = data.detail ?? `Couldn't open Finder (HTTP ${res.status}).`;
      }
    } catch {
      personaError = "Couldn't reach the backend.";
    } finally {
      personaBusy = false;
    }
  }

  async function handleRestorePersona() {
    const proceed = await confirmDialog(
      persona?.exists
        ? 'Replace persona.md with the default? Your current one is moved to the backups ' +
            'folder first, so nothing is lost. Takes effect on your next message.'
        : 'Write the default persona.md? Takes effect on your next message.'
    );
    if (!proceed) return;
    personaError = null;
    personaResult = null;
    personaBusy = true;
    try {
      const res = await fetch(apiUrl('/api/settings/persona/restore'), { method: 'POST' });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        personaError = data.detail ?? `Couldn't restore the default (HTTP ${res.status}).`;
      } else {
        persona = data;
        personaResult = data.backup
          ? `Default restored. Your previous persona is in ${data.backup}.`
          : 'Default persona written.';
      }
    } catch {
      personaError = "Couldn't reach the backend.";
    } finally {
      personaBusy = false;
    }
  }

  function formatBytes(n: number): string {
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
    return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  }

  $: currentLogFiles = logFiles.filter((f) => /^(backend|mcp|app)\.log$/.test(f.name));

  // Corpus/chat-history staleness — fetched once on mount and again after a
  // re-embed completes, so the badges reflect the server's current
  // MemoryManager state without adding a dedicated poll. Episodes carry no
  // stale flag (auto-corrected at startup), so there's no badge for them.
  let corpusStale = false;
  let chatTurnsStale = false;
  let reembedResult: string | null = null;
  let reembedWarning: string | null = null;

  async function loadMemoryStats() {
    try {
      const res = await fetch(apiUrl('/api/memory/stats'));
      if (!res.ok) return;
      const data = await res.json();
      corpusStale = Boolean(data.corpus_stale);
      chatTurnsStale = Boolean(data.chat_turns_stale);
    } catch {
      // Leave last-known state — a transient fetch failure here isn't
      // worth surfacing on its own card.
    }
  }

  // Live semantic-gating threshold calibration (PLAN_semantic_gating_
  // calibration.md §2/§6) — short labels for the four gate names, matching
  // the example message format the plan specifies.
  const GATE_ABBREV: Record<string, string> = {
    explicit_search_action: 'ESA',
    lookup_request:         'LR',
    research_intent:        'RI',
    episodic_relevance:     'episodic'
  };

  function formatCalibrationSummary(calibration: CalibrationResponse | null): string {
    if (!calibration) return '';
    // A hand-validated gate overrides whatever calibration measured for it.
    const validated = Object.keys(calibration.gates)
      .filter((name) => calibration.gate_tiers?.[name] === 'validated')
      .map((name) => GATE_ABBREV[name] ?? name);
    const clean = Object.entries(calibration.gates)
      .filter(([name, g]) => !g.degenerate && g.threshold !== null && calibration.gate_tiers?.[name] !== 'validated')
      .map(([name, g]) => `${GATE_ABBREV[name] ?? name}=${g.threshold!.toFixed(2)}`);
    const recall =
      formatMeasuredThreshold('Memory recall floor', calibration.recall_floor_in_use, calibration.recall_floor) +
      formatMeasuredThreshold('Profile threshold', calibration.profile_threshold_in_use, calibration.profile_threshold) +
      formatMeasuredThreshold('Document cutoff', calibration.rag_floor_in_use, calibration.rag_floor);
    const handPicked = validated.length ? ` Hand-validated: ${validated.join(', ')}.` : '';
    if (clean.length) {
      return ` Recalibrated semantic gating for ${calibration.model} (${clean.join(', ')}).${handPicked}${recall}`;
    }
    if (validated.length) {
      return ` Semantic gating for ${calibration.model} uses hand-validated thresholds (${validated.join(', ')}).${recall}`;
    }
    return ` No gate calibrated cleanly for ${calibration.model} — semantic gating stays disabled for it.${recall}`;
  }

  // A per-model threshold that isn't a gate — the episodic recall floor
  // (§16.28, min score for recalling a memory) or the profile-fact threshold
  // (§3.6, min score for a profile line). Says so when a hand-validated
  // value overrides the calibrated one.
  function formatMeasuredThreshold(
    label: string,
    inUse: number | null | undefined,
    cal: GateCalibrationResponse | null | undefined
  ): string {
    if (inUse == null) return '';
    const calibrated = cal && !cal.degenerate && cal.threshold !== null ? cal.threshold : null;
    if (calibrated !== null && Math.abs(calibrated - inUse) < 1e-9) {
      return ` ${label} ${inUse.toFixed(2)}.`;
    }
    if (calibrated !== null) {
      return ` ${label} ${inUse.toFixed(2)} (hand-validated; calibration measured ${calibrated.toFixed(2)}).`;
    }
    return ` ${label} ${inUse.toFixed(2)} (calibration inconclusive).`;
  }

  function formatReembedResult(result: ReembedCorpusResponse): { summary: string; warning: string | null } {
    const stores: [string, ReembedStoreCounts][] = [
      ['Documents', {
        reembedded: result.reembedded, total: result.total,
        already_current: result.already_current, failed_ids: result.failed_ids ?? []
      }]
    ];
    if (result.chat_turns) stores.push(['Chat history', result.chat_turns]);
    if (result.episodes) stores.push(['Episodes', result.episodes]);

    // Only items without a vector for the active model are embedded (§16.26),
    // so "3 new, 38 already current" rather than "3/3".
    const describe = (s: ReembedStoreCounts) => {
      if (s.already_current === undefined) return `${s.reembedded}/${s.total}`;
      if (s.total === 0) return 'up to date';
      return `${s.reembedded} of ${s.total} embedded` +
        (s.already_current ? `, ${s.already_current} already current` : '');
    };
    const summary = stores.map(([label, s]) => `${label}: ${describe(s)}`).join(' · ') + '.';

    const failures = stores.filter(([, s]) => s.failed_ids.length > 0);
    if (!failures.length) return { summary, warning: null };
    const failedCount = failures.reduce((n, [, s]) => n + s.failed_ids.length, 0);
    const detail = failures.map(([label, s]) => `${label.toLowerCase()}: ${s.failed_ids.length}`).join(', ');
    return {
      summary,
      warning: `${failedCount} item(s) couldn't be embedded (${detail}). Check that the embedding ` +
        'model is loaded, then run Re-embed Memory again — only the remaining items are redone.'
    };
  }

  async function handleReembedCorpus() {
    const proceed = await confirmDialog(
      'Embed any memory that has no vector for the active embedding model yet? This covers ' +
      'wiki/raw documents, chat history and episodes. Items already embedded with this model ' +
      'are kept, so it can take a while only the first time a model is used on a large corpus. ' +
      'This also re-runs semantic-gating threshold calibration for the active model.'
    );
    if (!proceed) return;

    reembedResult = null;
    reembedWarning = null;
    const result = await reembedCorpus();
    if (result) {
      const { summary, warning } = formatReembedResult(result);
      reembedResult = summary + formatCalibrationSummary(result.calibration);
      reembedWarning = warning;
      await loadMemoryStats();
      await checkHealth();
    }
  }

  // Local form state — mirrors store, saved on blur/change
  let backendUrl = '';

  // Initialize from store
  $: if (browser) {
    backendUrl = localStorage.getItem('localist-backend-url') ?? 'http://127.0.0.1:8000';
  }

  function saveBackendUrl() {
    if (browser) localStorage.setItem('localist-backend-url', backendUrl);
  }

  // The backend whose models the Chat Model dropdown below is scoped to.
  // Deliberately independent of $modelConfig.backend (the real active
  // backend, synced from health polling) — clicking a segmented-control
  // button previews that backend's models immediately, even before (or
  // without) confirming an actual switch to it.
  let selectedUiBackend: RuntimeBackend = $modelConfig.backend as RuntimeBackend;
  let availableModels: string[] = [];
  let previewChatModel = '';
  let chatModelSource: ChatModelSource = 'default';
  let modelsFetchToken = 0;
  // OpenRouter's catalog is hundreds of models: details (name, free) label
  // the options, and the list starts narrowed to free models.
  let modelDetails: ModelDetail[] = [];
  let modelsError: string | null = null;
  let freeModelsOnly = true;

  async function refreshModelsForSelected() {
    const token = ++modelsFetchToken;
    const result = await fetchBackendModels(
      selectedUiBackend,
      isHostedBackend(selectedUiBackend) && freeModelsOnly
    );
    if (token !== modelsFetchToken) return;
    availableModels  = result.models;
    modelDetails     = result.details;
    modelsError      = result.error;
    previewChatModel = result.chatModel;
    chatModelSource  = result.chatModelSource;
  }

  $: detailsById = new Map(modelDetails.map((d) => [d.id, d]));
  function modelOptionLabel(id: string): string {
    const d = detailsById.get(id);
    if (!d) return id;
    return `${d.name}${d.free && !d.name.toLowerCase().includes('(free)') ? ' (free)' : ''} — ${id}`;
  }
  $: selectedIsHosted = isHostedBackend(selectedUiBackend);
  // A free model (OpenRouter ":free") is what the daily request limit and
  // the training note apply to.
  $: chatModelIsFree = chatModel.endsWith(':free') || detailsById.get(chatModel)?.free === true;
  $: freeRequestsLeft =
    selectedUiBackend === $modelConfig.backend
      ? $health.runtime_key_info?.free_requests_remaining ?? null
      : null;

  // The model the dropdown shows as selected. For the active backend this
  // is GET /health's chat_model, refreshed on every poll, so a poll-time
  // recovery (§16.22) shows up without reopening Settings. A previewed
  // backend has no health of its own, so it uses what the models endpoint
  // says it would run.
  $: chatModel =
    selectedUiBackend === $modelConfig.backend && $health.chat_model
      ? $health.chat_model
      : previewChatModel;
  $: chatModelMissing = !!chatModel && availableModels.length > 0 && !availableModels.includes(chatModel);

  // Keyed on the free-only filter too, so toggling it reloads the list.
  $: modelsQueryKey = `${selectedUiBackend}|${freeModelsOnly}`;
  $: if (modelsQueryKey && backendUp) refreshModelsForSelected();

  // selectedUiBackend starts from $modelConfig.backend, which before the
  // first health response is only the browser's last-remembered backend —
  // wrong if the backend was switched outside this UI (curl, or a restart
  // reverting to .env). Re-sync once to the real active backend when health
  // first lands, unless the user has already picked one.
  let selectedUiBackendSynced = false;
  $: if ($health.ever_ok && !selectedUiBackendSynced) {
    selectedUiBackendSynced = true;
    selectedUiBackend = $modelConfig.backend as RuntimeBackend;
  }

  async function selectRuntimeBackend(backend: RuntimeBackend) {
    selectedUiBackendSynced = true;
    selectedUiBackend = backend;
    if (backend === $modelConfig.backend) return; // already active — nothing to switch

    // A hosted backend can't be reached without its key: say so here rather
    // than letting the switch fail. Selecting it still previews its models.
    if (isHostedBackend(backend) && !$apiKeysStatus.openrouter_api_key_set) {
      runtimeBackendSwitchError.set(
        `Add an OpenRouter API key under API Keys (below) before switching to ${RUNTIME_BACKEND_LABELS[backend]}.`
      );
      return;
    }
    runtimeBackendSwitchError.set(null);

    const hostedNote = isHostedBackend(backend)
      ? ` Your messages will be sent over the internet to ${RUNTIME_BACKEND_LABELS[backend]} and the ` +
        `model's provider. Providers of free models may use prompts for training. Memory and ` +
        `document search stay on this Mac (embeddings run through local Ollama).`
      : '';
    const proceed = await confirmDialog(
      `Switch the active runtime backend to ${RUNTIME_BACKEND_LABELS[backend]}?${hostedNote} ` +
      `In-flight requests will keep running on the current backend unaffected, ` +
      `but this switch itself can take several seconds. Models Localist had loaded in the current ` +
      `backend are then unloaded to free memory.`
    );
    if (!proceed) return;

    void switchRuntimeBackend(backend);
  }

  // No optimistic update: after the pin, re-read what the backend actually
  // resolves (a global override still wins over the pin), and on failure put
  // the <select> back on the model still in use.
  async function onChatModelSelectChange(e: Event) {
    const select = e.target as HTMLSelectElement;
    if (!select.value) return;
    const ok = await pinChatModel(selectedUiBackend, select.value);
    if (ok && selectedUiBackend === $modelConfig.backend) await checkHealth();
    await refreshModelsForSelected();
    await tick(); // let chatModel/chatModelMissing recompute
    select.value = chatModelMissing ? '' : chatModel;
  }

  // After a switch that kept the previous embedder (§16.25), name the
  // backend the embeddings still come from.
  $: embeddingViaOtherBackend =
    $health.active_embedding_backend && $health.active_embedding_backend !== $health.backend
      && $health.active_embedding_backend !== $health.embedding_host
      ? ` via ${RUNTIME_BACKEND_LABELS[$health.active_embedding_backend as RuntimeBackend] ?? $health.active_embedding_backend}`
      : '';

  // Embedding model — for whichever backend is actually live
  // ($modelConfig.backend), never the Chat Model card's preview-only
  // selectedUiBackend: POST /settings/embedding-model sets the active
  // backend's own embedding pin (§16.25; oMLX supported since §16.27).
  // Both backends list chat and embedding models in one catalog, so ids
  // containing "embed" are offered first, the rest after.
  let embeddingCandidates: string[] = [];
  let otherModels: string[] = [];
  let embeddingModelsFetchToken = 0;
  let embeddingModelResult: string | null = null;

  // The backend embeddings come from: the active backend itself, or local
  // Ollama while a chat-only (hosted) backend is active (backend §16.32).
  $: embeddingHost = ($health.embedding_host || $modelConfig.backend) as RuntimeBackend;
  $: embeddingHostLabel = RUNTIME_BACKEND_LABELS[embeddingHost] ?? embeddingHost;
  $: embeddingHostIsSeparate = embeddingHost !== $modelConfig.backend;

  async function refreshEmbeddingModels() {
    const backend = embeddingHost;
    const token = ++embeddingModelsFetchToken;
    const { models } = await fetchBackendModels(backend);
    if (token !== embeddingModelsFetchToken) return;
    embeddingCandidates = models.filter((m) => m.toLowerCase().includes('embed'));
    otherModels = models.filter((m) => !m.toLowerCase().includes('embed'));
  }

  $: activeBackendLabel =
    RUNTIME_BACKEND_LABELS[$modelConfig.backend as RuntimeBackend] ?? $modelConfig.backend;
  // Embeddings kept from the other backend after a switch (§16.25): this
  // backend has no usable embedding model of its own yet.
  $: embeddingsFromOtherBackend =
    $health.active_embedding_backend && $health.active_embedding_backend !== embeddingHost
      ? (RUNTIME_BACKEND_LABELS[$health.active_embedding_backend as RuntimeBackend] ?? $health.active_embedding_backend)
      : null;

  $: if (embeddingHost && backendUp) refreshEmbeddingModels();

  async function handleEmbeddingModelPick(value: string) {
    embeddingModelResult = null;
    const body = await setEmbeddingModel(value);
    if (body) {
      embeddingModelResult = (value
        ? `Embedding model set to ${value}.`
        : 'Embedding model cleared — back to keyword-only.')
        + formatCalibrationSummary(body.calibration);
      await checkHealth();
      await loadMemoryStats();
    }
  }

  // Trust-badge tiers (PLAN_semantic_gating_calibration.md §6) — refreshed
  // on every health poll, not just transiently after a switch/reembed, so
  // the badge is correct on page load too. A model can be "validated" for
  // one gate and "disabled" for another (per-gate resolution, never a
  // single all-or-nothing verdict) — the badge shows the WORST tier across
  // all four gates, with a tooltip listing the per-gate breakdown. The two
  // search gates are "keyword": keyword-coverage scored for every model by
  // design (2026-10-20), so they rank with hand-validated and never pull the
  // badge down.
  const GATE_TIER_RANK: Record<string, number> = {
    disabled: 0, 'lexical-fallback': 1, 'auto-calibrated': 2, validated: 3, keyword: 3, tuned: 4
  };
  const GATE_TIER_LABEL: Record<string, string> = {
    tuned: 'hand-validated',
    validated: 'hand-validated',
    'auto-calibrated': 'auto-calibrated',
    'lexical-fallback': 'keyword fallback',
    keyword: 'keyword-scored',
    disabled: 'gating disabled'
  };
  const GATE_TIER_BADGE_CLASS: Record<string, string> = {
    tuned: 'badge-success',
    validated: 'badge-success',
    'auto-calibrated': 'badge-warning',
    'lexical-fallback': 'badge-accent',
    keyword: 'badge-success',
    disabled: 'badge-muted'
  };

  $: gateTierEntries = Object.entries($health.gate_tiers ?? {});
  $: worstGateTier = gateTierEntries.length
    ? gateTierEntries.reduce(
        (worst, [, tier]) => (GATE_TIER_RANK[tier] < GATE_TIER_RANK[worst] ? tier : worst),
        'tuned'
      )
    : null;
  $: gateTierTooltip = gateTierEntries
    .map(([gate, tier]) => `${GATE_ABBREV[gate] ?? gate}: ${GATE_TIER_LABEL[tier] ?? tier}`)
    .join('\n');

  function onEmbeddingModelSelectChange(e: Event) {
    const value = (e.target as HTMLSelectElement).value;
    void handleEmbeddingModelPick(value);
  }

  let checking = false;
  async function runHealthCheck() {
    checking = true;
    await checkHealth();
    checking = false;
  }

  // Streaming / episodic write-approval — UI-only preferences for now; no
  // backend endpoint exposes either as a live-switchable setting yet (see
  // CLAUDE_CODE_PROMPT.md's request to flag missing backend data). Persisted
  // so the toggle state survives a reload, same pattern as backendUrl above.
  let streaming = true;
  let episodicApproval = false;

  $: if (browser) {
    streaming = localStorage.getItem('localist-streaming') !== '0';
    episodicApproval = localStorage.getItem('localist-episodic-approval') === '1';
  }

  function toggleStreaming() {
    streaming = !streaming;
    if (browser) localStorage.setItem('localist-streaming', streaming ? '1' : '0');
  }

  function toggleEpisodicApproval() {
    episodicApproval = !episodicApproval;
    if (browser) localStorage.setItem('localist-episodic-approval', episodicApproval ? '1' : '0');
  }

  // Daily News Brief preferences (docs/daily-news-brief-plan.md §5) — local
  // form state mirrors the store, synced whenever it reloads, saved
  // explicitly via the Save button below (not on every keystroke/toggle,
  // since exactly-3-topics is only checkable once the user is done picking).
  let homeCountryInput = 'us';
  let localQueryInput  = '';
  let selectedTopics: string[] = [];
  // US local news is statewide (2026-12-20): a state picker, not free text.
  // A town saved before that shows a prompt to choose a state.
  $: newsHomeIsUS = homeCountryInput.trim().toLowerCase() === 'us';
  $: oldLocalArea =
    newsHomeIsUS &&
    localQueryInput !== '' &&
    ($newsPreferences.us_states ?? []).length > 0 &&
    !$newsPreferences.us_states.includes(localQueryInput);
  let newsSaveResult: string | null = null;

  function toggleTopic(key: string) {
    newsSaveResult = null;
    if (selectedTopics.includes(key)) {
      selectedTopics = selectedTopics.filter((t) => t !== key);
    } else if (selectedTopics.length < 3) {
      selectedTopics = [...selectedTopics, key];
    }
  }

  // The backend requires exactly 3 topics on every PUT (main.py enforces
  // this — it's not a frontend-only convention), and Local area/Home
  // country are saved in that same request. So an incomplete topic
  // selection silently blocks a city-only edit too — the Save button below
  // is disabled on this condition so that's no longer discoverable only
  // after a failed click.
  $: topicsIncomplete = selectedTopics.length !== 3;

  async function handleSaveNewsPreferences() {
    newsSaveResult = null;
    if (topicsIncomplete) {
      newsPreferencesError.set('Select exactly 3 special-interest topics.');
      return;
    }
    const ok = await setNewsPreferences(
      homeCountryInput.trim().toLowerCase(),
      localQueryInput.trim() || null,
      selectedTopics
    );
    if (ok) {
      const place = $newsPreferences.local_query;
      newsSaveResult = place ? `Saved. Local news covers ${place}.` : 'Saved. No local news.';
    }
  }

  // Pinned GitHub repos — release-only tracking independent of GitHub's
  // Watch/subscriptions relationship (no PR/issue email noise). Local list
  // mirrors the store, synced whenever it reloads, saved explicitly via the
  // Save button (whole-list replace, same as News Preferences' topics).
  const PINNED_REPO_RE = /^[\w.-]+\/[\w.-]+$/;
  let pinnedRepos: string[] = [];
  let pinnedRepoInput = '';
  let pinnedRepoAddError: string | null = null;
  let pinnedReposSaveResult: string | null = null;

  function addPinnedRepo() {
    pinnedReposSaveResult = null;
    const trimmed = pinnedRepoInput.trim();
    if (!trimmed) return;
    if (!PINNED_REPO_RE.test(trimmed)) {
      pinnedRepoAddError = 'Expected the form "owner/repo", e.g. ollama/ollama.';
      return;
    }
    if (pinnedRepos.some((r) => r.toLowerCase() === trimmed.toLowerCase())) {
      pinnedRepoAddError = 'Already pinned.';
      return;
    }
    if (pinnedRepos.length >= 20) {
      pinnedRepoAddError = 'Up to 20 pinned repos.';
      return;
    }
    pinnedRepos = [...pinnedRepos, trimmed];
    pinnedRepoInput = '';
    pinnedRepoAddError = null;
  }

  function removePinnedRepo(repo: string) {
    pinnedRepos = pinnedRepos.filter((r) => r !== repo);
    pinnedReposSaveResult = null;
  }

  $: pinnedReposUnchanged =
    JSON.stringify(pinnedRepos) === JSON.stringify($githubWatchPins.repos);

  async function handleSavePinnedRepos() {
    pinnedReposSaveResult = null;
    const ok = await setGithubWatchPins(pinnedRepos);
    if (ok) {
      pinnedReposSaveResult =
        pinnedRepos.length > 0
          ? `Saved — ${pinnedRepos.length} repo${pinnedRepos.length === 1 ? '' : 's'} pinned.`
          : 'Saved — no repos pinned.';
    }
  }

  // Assistant name — form state mirrors the store, saved explicitly via the
  // Save button (not on every keystroke), same convention as News Preferences.
  let assistantNameInput = 'Localist';
  let assistantNameSaveResult: string | null = null;

  $: assistantNameUnchanged =
    assistantNameInput.trim() === '' ||
    assistantNameInput.trim() === $assistantName.assistant_name;

  async function handleSaveAssistantName() {
    assistantNameSaveResult = null;
    const trimmed = assistantNameInput.trim();
    if (!trimmed) {
      assistantNameError.set('Assistant name must not be empty.');
      return;
    }
    const ok = await setAssistantName(trimmed);
    if (ok) {
      assistantNameSaveResult = `Saved — now called "${$assistantName.assistant_name}".`;
    }
  }

  // Optional API keys — inputs start blank regardless of whether a key is
  // already configured (the backend never echoes a saved value back), and
  // an empty field is left out of the PUT payload so saving the other
  // fields can't accidentally clear one you didn't touch.
  let langsearchKeyInput = '';
  let braveKeyInput = '';
  let newsapiKeyInput = '';
  let githubTokenInput = '';
  let openrouterKeyInput = '';
  let apiKeysSaveResult: string | null = null;

  async function handleSaveApiKeys() {
    apiKeysSaveResult = null;
    const update: ApiKeysUpdate = {};
    if (langsearchKeyInput.trim()) update.langsearch_api_key = langsearchKeyInput.trim();
    if (braveKeyInput.trim()) update.brave_api_key = braveKeyInput.trim();
    if (newsapiKeyInput.trim()) update.newsapi_api_key = newsapiKeyInput.trim();
    if (githubTokenInput.trim()) update.github_token = githubTokenInput.trim();
    if (openrouterKeyInput.trim()) update.openrouter_api_key = openrouterKeyInput.trim();
    if (Object.keys(update).length === 0) return;

    const warning = await setApiKeys(update);
    if (warning !== null) {
      langsearchKeyInput = '';
      braveKeyInput = '';
      newsapiKeyInput = '';
      githubTokenInput = '';
      openrouterKeyInput = '';
      apiKeysSaveResult = warning || 'Saved.';
      if (update.github_token) void refreshGithubFeed();
      if (update.openrouter_api_key) {
        // The key reaches a live OpenRouter client at once; refresh what
        // depends on it, and drop a "no key" switch error.
        runtimeBackendSwitchError.set(null);
        if (isHostedBackend(selectedUiBackend)) void refreshModelsForSelected();
        if (isHostedBackend($modelConfig.backend)) void checkHealth();
      }
    }
  }

  // The Live Feed shows its cached result until the next refresh, so without
  // this a new token would leave the old token's error on screen. Not awaited
  // by the save: this makes one GitHub call per repo, and any failure shows up
  // in the feed itself.
  async function refreshGithubFeed() {
    if (await openGithubWatch()) await fetchGithubWatchPreview();
  }

  function handleCreateGithubToken(event: MouseEvent) {
    event.preventDefault();
    openExternal(GITHUB_NEW_TOKEN_URL);
  }

  // Key-page links open in the system browser (desktop app) rather than
  // inside the webview — same as the GitHub/OpenRouter links.
  function openKeyPage(event: MouseEvent, url: string) {
    event.preventDefault();
    openExternal(url);
  }

  function handleCreateOpenrouterKey(event: MouseEvent) {
    event.preventDefault();
    openExternal(OPENROUTER_KEYS_URL);
  }
</script>

<svelte:head>
  <title>Settings — Localist</title>
</svelte:head>

<div class="settings-page">
  <div class="settings-inner">

    <BackendWaitingNote subject="settings" />

    <div class="segmented settings-tabs" role="tablist" aria-label="Settings sections">
      {#each SETTINGS_TABS as t}
        <button
          type="button"
          role="tab"
          class="seg-btn"
          class:active={settingsTab === t.value}
          aria-selected={settingsTab === t.value}
          on:click={() => setSettingsTab(t.value)}
        >{t.label}</button>
      {/each}
    </div>

    {#if settingsTab === 'general'}
      <!-- Runtime backend -->
      <section class="settings-card">
        <div class="card-title">Runtime Backend</div>
        <div class="segmented">
          {#each RUNTIME_BACKENDS as b}
            <button
              type="button"
              class="seg-btn"
              class:active={$modelConfig.backend === b}
              class:previewing={selectedUiBackend === b && selectedUiBackend !== $modelConfig.backend}
              disabled={$runtimeBackendSwitchLoading}
              on:click={() => selectRuntimeBackend(b)}
            >{RUNTIME_BACKEND_LABELS[b]}</button>
          {/each}
          {#if $runtimeBackendSwitchLoading}
            <span class="spinner" aria-hidden="true" />
          {/if}
        </div>
        <p class="card-hint">
          Switches the engine that runs chat, without a restart. Localist checks the new backend
          works before switching and remembers your choice. It takes a few seconds; a reply already in
          progress finishes on the old backend.
        </p>
        {#if $runtimeBackendSwitchWarning}
          <p class="card-hint" style="color:var(--warning)">{$runtimeBackendSwitchWarning}</p>
        {/if}
        {#if $runtimeBackendSwitchError}
          <p class="card-hint" style="color:var(--error)">{$runtimeBackendSwitchError}</p>
        {/if}
      </section>

      <!-- Chat model -->
      <section class="settings-card">
        <div class="card-title">Chat Model — {RUNTIME_BACKEND_LABELS[selectedUiBackend]}</div>
        <div class="field-group">
          {#if selectedIsHosted}
            <label class="checkbox-row">
              <input type="checkbox" bind:checked={freeModelsOnly} />
              Free models only
            </label>
          {/if}
          <select
            id="chat-model"
            aria-label={`Chat model for ${RUNTIME_BACKEND_LABELS[selectedUiBackend]}`}
            class="settings-input"
            disabled={$runtimeBackendSwitchLoading || availableModels.length === 0}
            on:change={onChatModelSelectChange}
          >
            {#if chatModelMissing}
              <option value="" disabled selected>
                {chatModel} ({selectedIsHosted ? 'not in this list' : 'not found on this backend'})
              </option>
            {:else}
              <option value="" disabled selected={!chatModel}>
                {availableModels.length ? 'Select a model…' : 'No models reported by this backend'}
              </option>
            {/if}
            {#each availableModels as m}
              <option value={m} selected={m === chatModel}>{modelOptionLabel(m)}</option>
            {/each}
          </select>
          {#if selectedIsHosted && modelsError}
            <p class="field-hint" style="color:var(--warning)">
              {modelsError}
              {#if !$apiKeysStatus.openrouter_api_key_set}Add a key under API Keys below.{/if}
            </p>
          {/if}
          {#if selectedIsHosted}
            <p class="field-hint">
              Chat goes over the internet to OpenRouter and the model's provider; memory and document
              search stay on this Mac. Only models that support tools are listed.
              {#if chatModelIsFree}
                Free models allow 50 requests a day (1,000 after a one-time $10 credit purchase on
                OpenRouter); a chat turn uses about 2–3.
                {#if freeRequestsLeft !== null}<strong>{freeRequestsLeft} left today.</strong>{/if}
              {/if}
            </p>
            <p class="field-hint" style="color:var(--warning)">
              Providers of free models may use your prompts for training. Pick a paid model if that
              matters for what you ask.
            </p>
          {/if}
          {#if chatModelSource === 'override'}
            <p class="field-hint" style="color:var(--warning)">
              A chat model set in your <code>.env</code> file (<code>LOCALIST_CHAT_MODEL</code>) overrides this
              choice on every backend. Remove that line and restart to choose a model per backend.
            </p>
          {/if}
          {#if selectedUiBackend === 'ollama'}
            <label class="field-label" for="ollama-keep-alive">Keep model loaded</label>
            <select
              id="ollama-keep-alive"
              class="settings-input"
              value={keepAlive}
              disabled={keepAliveSaving}
              on:change={onKeepAliveChange}
            >
              {#each keepAliveChoices as c}
                <option value={c}>{KEEP_ALIVE_LABELS[c] ?? c}</option>
              {/each}
            </select>
            <p class="field-hint">
              When Ollama unloads an idle model it frees that memory, but the next message waits for a
              reload and loses Ollama's prompt cache. Keeping it loaded makes that message faster, but
              the model keeps using its full memory while idle.
            </p>
            {#if keepAliveError}
              <p class="field-hint" style="color:var(--warning)">Couldn't save: {keepAliveError}</p>
            {/if}
          {/if}
          {#if selectedUiBackend === $modelConfig.backend && prefixCache.available}
            {#if prefixCache.granularity === 'block' && prefixCache.full_blocks === 0}
              <p class="field-hint" style="color:var(--warning)">
                Prompt cache: the assistant's instructions are {fmt(prefixCache.prefix_tokens)} tokens, too
                short for this model to cache, so every reply reads them again. A <code>persona.md</code> longer
                than {fmt(prefixCache.block_size)} tokens would make replies faster.
              </p>
            {:else if prefixCache.granularity === 'block'}
              <p class="field-hint">
                Prompt cache: {fmt(prefixCache.cached_tokens)} of the assistant's
                {fmt(prefixCache.prefix_tokens)} instruction tokens are reused on every reply, which makes
                replies faster.
              </p>
            {:else if prefixCache.granularity === 'token'}
              <p class="field-hint">
                Prompt cache: the assistant's instructions (~{fmt(prefixCache.prefix_tokens)} tokens) are
                reused on every reply, which makes replies faster.
              </p>
            {/if}
          {/if}
          {#if selectedUiBackend === $modelConfig.backend}
            <p class="field-hint">Applies immediately — {RUNTIME_BACKEND_LABELS[selectedUiBackend]} is the active backend.</p>
          {:else}
            <p class="field-hint">Saved for {RUNTIME_BACKEND_LABELS[selectedUiBackend]} — takes effect the next time you switch to it.</p>
          {/if}
        </div>
      </section>

      <!-- Ollama hybrid inference (§16.37) -->
      {#if selectedUiBackend === 'ollama' && hybrid}
        <section class="settings-card">
          <div class="card-title">Hybrid Inference — Ollama</div>
          <p class="card-desc">
            Answer on a local model, and move a conversation to an Ollama Cloud model once it grows past
            a token limit. Each new chat starts local again. Embeddings always stay on this Mac.
          </p>
          <div class="field-group">
            <label class="checkbox-row">
              <input
                type="checkbox"
                checked={hybrid.enabled}
                disabled={hybridSaving}
                on:change={onHybridToggle}
              />
              Move long conversations to Ollama Cloud
            </label>

            <label class="field-label" for="hybrid-local-model">Local model</label>
            <select
              id="hybrid-local-model"
              class="settings-input"
              value={hybrid.local_model}
              disabled={hybridSaving || hybrid.local_models.length === 0}
              on:change={(e) => saveHybrid({ local_model: e.currentTarget.value })}
            >
              <option value="" disabled>
                {hybrid.local_models.length ? 'Select a local model…' : 'No local chat models in Ollama'}
              </option>
              {#if hybrid.local_model && !hybrid.local_models.includes(hybrid.local_model)}
                <option value={hybrid.local_model}>{hybrid.local_model} (not found)</option>
              {/if}
              {#each hybrid.local_models as m}
                <option value={m}>{m}</option>
              {/each}
            </select>

            <label class="field-label" for="hybrid-cloud-model">Cloud model</label>
            <select
              id="hybrid-cloud-model"
              class="settings-input"
              value={hybrid.cloud_model}
              disabled={hybridSaving || hybrid.cloud_models.length === 0}
              on:change={(e) => saveHybrid({ cloud_model: e.currentTarget.value })}
            >
              <option value="" disabled>
                {hybrid.cloud_models.length ? 'Select a cloud model…' : 'No cloud models in Ollama'}
              </option>
              {#if hybrid.cloud_model && !hybrid.cloud_models.includes(hybrid.cloud_model)}
                <option value={hybrid.cloud_model}>{hybrid.cloud_model} (not found)</option>
              {/if}
              {#each hybrid.cloud_models as m}
                <option value={m}>{m}</option>
              {/each}
            </select>

            <label class="field-label" for="hybrid-cap">Move to cloud after</label>
            <select
              id="hybrid-cap"
              class="settings-input"
              value={hybridCapCustom ? 'custom' : String(hybrid.token_cap)}
              disabled={hybridSaving}
              on:change={onHybridCapSelect}
            >
              {#each hybrid.cap_presets as c}
                <option value={String(c)}>{fmt(c)} tokens</option>
              {/each}
              <option value="custom">Custom…</option>
            </select>
            {#if hybridCapCustom}
              <div class="field-row">
                <input
                  class="settings-input"
                  type="number"
                  min={hybrid.cap_min}
                  max={hybrid.cap_max}
                  step="500"
                  aria-label="Custom token limit"
                  bind:value={hybridCapInput}
                  disabled={hybridSaving}
                  on:keydown={(e) => e.key === 'Enter' && saveHybridCustomCap()}
                />
                <button
                  type="button"
                  class="btn-secondary"
                  disabled={hybridSaving || hybridCapInput === String(hybrid.token_cap)}
                  on:click={saveHybridCustomCap}
                >
                  Save
                </button>
              </div>
              <p class="field-hint">Between {fmt(hybrid.cap_min)} and {fmt(hybrid.cap_max)} tokens.</p>
            {/if}

            <p class="field-hint">
              A conversation's size counts every message, answer and tool result in it, plus attached
              files. Once it moves to cloud it stays there until you start a new chat. Cloud replies can
              carry up to about 60,000 tokens of history each, which counts toward your Ollama Cloud
              usage. If the cloud model fails, that reply comes from the local model instead.
            </p>
            {#if hybrid.models_error}
              <p class="field-hint" style="color:var(--warning)">{hybrid.models_error}</p>
            {/if}
            {#if hybridError}
              <p class="field-hint" style="color:var(--warning)">Couldn't save: {hybridError}</p>
            {/if}
            {#if hybrid.enabled}
              {#if $modelConfig.backend !== 'ollama'}
                <p class="field-hint">Saved — takes effect when Ollama is the active backend.</p>
              {:else if hybrid.active}
                <p class="field-hint">
                  On — new chats use <code>{hybrid.local_model}</code> and move to
                  <code>{hybrid.cloud_model}</code> past {fmt(hybrid.token_cap)} tokens. The Chat Model
                  choice above isn't used while this is on.
                </p>
              {:else}
                <p class="field-hint" style="color:var(--warning)">
                  Saved, but not running — check that Ollama serves both models.
                </p>
              {/if}
            {/if}
          </div>
        </section>
      {/if}

      <!-- Image understanding (§22.16) -->
      {#if imageModel}
        <section class="settings-card">
          <div class="card-title">Image Understanding</div>
          <p class="card-desc">
            When you attach an image to a chat, Localist reads it once. Apple's on-device analysis
            finds what's in it, any text, QR codes and faces, and a vision model writes a short
            description. The chat model answers from that summary, so it works with every backend.
          </p>
          <div class="field-group">
            <label class="field-label" for="image-model">Describe images with</label>
            <select
              id="image-model"
              class="settings-input"
              value={imageByOmlx && imageModel.model !== 'off' ? '' : imageModel.model}
              disabled={imageModelSaving}
              on:change={(e) => saveImageModel(e.currentTarget.value)}
            >
              <option value="">
                {#if imageByOmlx}
                  Your oMLX chat model{imageModel.resolved ? ` (${imageModel.resolved})` : ''}
                {:else}
                  Automatic — a model on this Mac{imageModel.model === '' && imageModel.resolved
                    ? ` (${imageModel.resolved})`
                    : ''}
                {/if}
              </option>
              <option value="off">Off — Apple's analysis only</option>
              {#if imageModelMissing}
                <option value={imageModel.model}>{imageModel.model} (not found)</option>
              {/if}
              {#if imageModel.local_models.length}
                <optgroup label="On this Mac">
                  {#each imageModel.local_models as m}
                    <option value={m}>{m}</option>
                  {/each}
                </optgroup>
              {/if}
              {#if imageModel.cloud_models.length}
                <optgroup label="Ollama Cloud — sends the image to Ollama">
                  {#each imageModel.cloud_models as m}
                    <option value={m}>{m}</option>
                  {/each}
                </optgroup>
              {/if}
            </select>

            {#if imageModel.model === 'off'}
              <p class="field-hint">Images get Apple's on-device analysis only, with no description.</p>
            {:else if imageByOmlx && imageModel.resolved}
              <p class="field-hint">
                Images stay on this Mac. While oMLX is your backend, the chat model it already has
                loaded describes them, and Ollama isn't used, so two models never compete for memory.
              </p>
            {:else if imageByOmlx && !imageModel.models_error}
              <p class="field-hint">
                Your oMLX chat model can't read images, so attached images get Apple's analysis only.
                Choose a model that can see images (such as Gemma 4) under Chat Model to add
                descriptions.
              </p>
            {:else if imageModelIsCloud}
              <p class="field-hint" style="color:var(--warning)">
                Images you attach are sent to Ollama Cloud to be described. Choose a model on this Mac
                to keep them here.
              </p>
            {:else if imageModel.resolved}
              <p class="field-hint">
                Images stay on this Mac. A local model takes a few seconds per image, and longer the
                first time it loads; it's unloaded a minute later.
              </p>
            {:else if imageModel.model === '' && !imageModel.models_error}
              <p class="field-hint">
                No model in Ollama on this Mac can read images, so attached images get Apple's
                analysis only. Pull a vision model in Ollama to add descriptions.
              </p>
            {/if}
            {#if imageModelMissing}
              <p class="field-hint" style="color:var(--warning)">
                Ollama doesn't serve {imageModel.model} — images will get Apple's analysis only until
                it's back or you choose another model.
              </p>
            {/if}
            {#if !imageModel.apple_vision}
              <p class="field-hint">
                Apple's on-device analysis needs a Mac with Apple silicon, so only the description is
                available here.
              </p>
            {/if}
            {#if imageModel.models_error && imageModel.model !== 'off'}
              <p class="field-hint" style="color:var(--warning)">{imageModel.models_error}</p>
            {/if}
            {#if imageModelError}
              <p class="field-hint" style="color:var(--warning)">Couldn't save: {imageModelError}</p>
            {:else if imageModelSaved}
              <p class="card-hint">{imageModelSaved}</p>
            {/if}
          </div>
        </section>
      {/if}

      <!-- Assistant name -->
      <section class="settings-card">
        <div class="card-title">Assistant Name</div>
        <p class="card-desc">
          What the assistant calls itself in chat. Takes effect on your next message.
        </p>

        <label class="news-field-label" for="assistant-name-input">Name</label>
        <input
          id="assistant-name-input"
          class="news-text-input"
          type="text"
          maxlength="60"
          bind:value={assistantNameInput}
          placeholder="Localist"
        />

        <button
          type="button"
          class="seg-btn news-save-btn"
          disabled={$assistantNameLoading || assistantNameUnchanged}
          on:click={handleSaveAssistantName}
        >Save</button>

        {#if assistantNameSaveResult}
          <p class="card-hint">{assistantNameSaveResult}</p>
        {/if}
        {#if $assistantNameError}
          <p class="card-hint" style="color:var(--error)">{$assistantNameError}</p>
        {/if}
      </section>

      <!-- Embedding & Memory: embedding model for the active backend (§16.25, §16.27)
           + memory re-embed (§16.26), one card since v0.1.8 -->
      <section class="settings-card">
        <div class="card-title">
          Embedding &amp; Memory — {embeddingHostLabel}
          {#if worstGateTier}
            <span
              class="badge {GATE_TIER_BADGE_CLASS[worstGateTier]}"
              title={gateTierTooltip}
            >
              {GATE_TIER_LABEL[worstGateTier]}
            </span>
          {/if}
        </div>
        <div class="field-group">
          <select
            id="embedding-model"
            aria-label={`Embedding model for ${embeddingHostLabel}`}
            class="settings-input"
            disabled={$embeddingModelSwitchLoading}
            on:change={onEmbeddingModelSelectChange}
          >
            <option value="" selected={!$health.embedding_model}>
              None — keyword-only fallback
            </option>
            {#if embeddingCandidates.length}
              <optgroup label="Embedding models">
                {#each embeddingCandidates as m}
                  <option value={m} selected={m === $health.embedding_model}>{m}</option>
                {/each}
              </optgroup>
            {/if}
            {#if otherModels.length}
              <optgroup label="Other models">
                {#each otherModels as m}
                  <option value={m} selected={m === $health.embedding_model}>{m}</option>
                {/each}
              </optgroup>
            {/if}
          </select>
          {#if embeddingHostIsSeparate}
            <p class="field-hint">
              {activeBackendLabel} only does chat, so embeddings run on this Mac through
              {embeddingHostLabel}. If {embeddingHostLabel} isn't running, memory and document search
              fall back to keyword matching until it starts.
            </p>
          {/if}
          {#if embeddingsFromOtherBackend}
            <p class="field-hint" style="color:var(--warning)">
              Embeddings still come from {embeddingsFromOtherBackend}
              ({$health.active_embedding_model_name}) — pick a model here to use {embeddingHostLabel}'s own.
            </p>
          {/if}
          <p class="field-hint">
            Embeddings let Localist search your documents, chat history and memories by meaning. Choose
            None to search by keywords only. Each backend remembers its own choice. Going back to a model
            you've used before is instant; a new model searches documents and chat history by keyword
            until you re-embed. The badge shows how reliably this model decides when to search memory —
            hover for details.
          </p>
        </div>
        {#if $embeddingModelSwitchLoading}
          <span class="spinner" aria-hidden="true" />
        {/if}
        {#if embeddingModelResult}
          <p class="card-hint">{embeddingModelResult}</p>
        {/if}
        {#if $embeddingModelSwitchError}
          <p class="card-hint" style="color:var(--error)">{$embeddingModelSwitchError}</p>
        {/if}

        <div class="card-subtitle">Re-embed Memory</div>
        <p class="card-hint">
          Embeds anything this model hasn't embedded yet and re-checks how reliable it is. Running it
          again redoes only the items that failed.
        </p>
        {#if corpusStale || chatTurnsStale}
          <div class="stale-badges">
            {#if corpusStale}
              <span class="badge badge-warning">
                Document embeddings out of date — re-ranking is running keyword-only.
              </span>
            {/if}
            {#if chatTurnsStale}
              <span class="badge badge-warning">
                Chat history embeddings out of date — history search is running keyword-only.
              </span>
            {/if}
          </div>
        {/if}
        <div class="field-row">
          <button
            type="button"
            class="btn-secondary"
            disabled={$reembedLoading}
            on:click={handleReembedCorpus}
          >
            {#if $reembedLoading}
              <span class="spinner" aria-hidden="true" />
              Re-embedding…
            {:else}
              Re-embed Memory Now
            {/if}
          </button>
        </div>
        {#if reembedResult}
          <p class="card-hint">{reembedResult}</p>
        {/if}
        {#if reembedWarning}
          <p class="card-hint" style="color:var(--warning)">{reembedWarning}</p>
        {/if}
        {#if $reembedError}
          <p class="card-hint" style="color:var(--error)">{$reembedError}</p>
        {/if}
      </section>

      <!-- Data retention (chat history + episodes — independent as of §20.12) -->
      <section class="settings-card">
        <div class="card-title">Data Retention</div>

        <p class="card-desc">Chat History — how long conversations are kept before they're permanently deleted.</p>
        <div class="segmented">
          {#each EVICTION_PRESETS as p}
            <button
              type="button"
              class="seg-btn"
              class:active={$retentionSettings.eviction_preset === p.value}
              disabled={$retentionSettingsLoading}
              on:click={() => setRetentionPreset(p.value)}
            >{p.label}</button>
          {/each}
        </div>

        <p class="card-desc" style="margin-top: var(--sp-4)">
          Episodic Memory — how long learned facts and preferences are kept before they're retired.
          You can bring them back with Reactivate on the Episodes tab. Forever is the default: a fact
          doesn't stop being true just because you haven't mentioned it.
        </p>
        <div class="segmented">
          {#each EVICTION_PRESETS as p}
            <button
              type="button"
              class="seg-btn"
              class:active={$retentionSettings.episode_eviction_preset === p.value}
              disabled={$retentionSettingsLoading}
              on:click={() => setEpisodeRetentionPreset(p.value)}
            >{p.label}</button>
          {/each}
        </div>

        {#if $retentionSettingsError}
          <p class="card-hint" style="color:var(--error)">{$retentionSettingsError}</p>
        {/if}
      </section>

      <!-- Suggested follow-ups (§7.42) -->
      {#if followupsMode}
        <section class="settings-card">
          <div class="card-title">Suggested follow-ups</div>
          <p class="card-desc">
            The buttons under each reply. Smart asks the model for likely next questions and checks each
            one before it's shown; it adds about half a second on a cloud model and one to two seconds on a
            local one, after the reply has appeared. Simple uses only built-in rules, so plain answers get
            none. Off shows no buttons under replies; a new chat's starter buttons stay.
          </p>
          <div class="segmented">
            {#each FOLLOWUP_MODES as m}
              <button
                type="button"
                class="seg-btn"
                class:active={followupsMode === m.value}
                disabled={followupsSaving}
                on:click={() => saveFollowups(m.value)}
              >{m.label}</button>
            {/each}
          </div>
          {#if followupsError}
            <p class="field-hint" style="color:var(--warning)">Couldn't save: {followupsError}</p>
          {:else if followupsSaved}
            <p class="card-hint">{followupsSaved}</p>
          {/if}
        </section>
      {/if}

      <!-- Streaming / episodic approval toggles -->
      <section class="settings-card row">
        <div class="card-title">Streaming responses</div>
        <button
          type="button"
          class="switch"
          class:on={streaming}
          aria-label="Toggle streaming responses"
          on:click={toggleStreaming}
        ><span class="switch-knob" /></button>
      </section>

      <section class="settings-card row">
        <div class="card-title">Episodic write-approval</div>
        <button
          type="button"
          class="switch"
          class:on={episodicApproval}
          aria-label="Toggle episodic write-approval"
          on:click={toggleEpisodicApproval}
        ><span class="switch-knob" /></button>
      </section>

      <!-- Appearance -->
      <section class="settings-card row">
        <div class="card-title">Theme — currently <strong>{$theme}</strong></div>
        <button
          type="button"
          class="switch"
          class:on={$theme === 'light'}
          aria-label="Toggle light/dark theme"
          on:click={theme.toggle}
        ><span class="switch-knob" /></button>
      </section>

      <!-- Font size -->
      <section class="settings-card">
        <div class="card-title">Font Size</div>
        <p class="card-desc">Scales text throughout the app. A few fixed-size labels won't change.</p>
        <div class="segmented">
          {#each FONT_SIZES as f}
            <button
              type="button"
              class="seg-btn"
              class:active={$fontSize === f.value}
              on:click={() => fontSize.set(f.value)}
            >{f.label}</button>
          {/each}
        </div>
      </section>

      <!-- Calendar (PLAN_calendar.md §3) — kept in this browser's storage, like the theme -->
      <section class="settings-card">
        <div class="card-title">Calendar</div>
        <p class="card-desc">
          The month calendar in the sidebar. Reminders and dates you save there, or by
          asking in chat, are kept either way; a timed reminder still shows a banner when
          it's due.
        </p>
        <div class="calendar-setting">
          <span>Show calendar in sidebar</span>
          <button
            type="button"
            class="switch"
            class:on={$calendarVisible}
            aria-label="Show calendar in sidebar"
            aria-pressed={$calendarVisible}
            on:click={() => calendarVisible.update((v) => !v)}
          ><span class="switch-knob" /></button>
        </div>
        <div class="calendar-setting">
          <span>Week starts on</span>
          <div class="segmented">
            <button
              type="button"
              class="seg-btn"
              class:active={$weekStart === 'sunday'}
              on:click={() => weekStart.set('sunday')}
            >Sunday</button>
            <button
              type="button"
              class="seg-btn"
              class:active={$weekStart === 'monday'}
              on:click={() => weekStart.set('monday')}
            >Monday</button>
          </div>
        </div>
      </section>
    {:else}
      <!-- Optional API keys (BRAVE/LANGSEARCH/NEWSAPI/GITHUB — .env-backed, used by localist-mcp;
           OPENROUTER — read by the backend only) -->
      <section class="settings-card">
        <div class="card-title">API Keys</div>
        <p class="card-desc">
          Keys for web search, news, GitHub and OpenRouter. Only LangSearch is needed for web search;
          the rest are optional. Saved keys are never shown again — leave a field blank to keep its
          current key.
        </p>

        <label class="news-field-label" for="langsearch-key-input">
          LANGSEARCH_API_KEY {#if $apiKeysStatus.langsearch_api_key_set}<span class="card-hint">(configured)</span>{/if}
        </label>
        <input
          id="langsearch-key-input"
          class="news-text-input"
          type="password"
          autocomplete="off"
          bind:value={langsearchKeyInput}
          placeholder={$apiKeysStatus.langsearch_api_key_set ? '••••••••' : 'Not set'}
        />
        <p class="card-hint">
          Needed for web search.
          <a
            href={LANGSEARCH_KEYS_URL}
            target="_blank"
            rel="noopener noreferrer"
            on:click={(e) => openKeyPage(e, LANGSEARCH_KEYS_URL)}
          >Create a key on LangSearch</a>
        </p>

        <label class="news-field-label" for="brave-key-input" style="margin-top: var(--sp-3)">
          BRAVE_API_KEY {#if $apiKeysStatus.brave_api_key_set}<span class="card-hint">(configured)</span>{/if}
        </label>
        <input
          id="brave-key-input"
          class="news-text-input"
          type="password"
          autocomplete="off"
          bind:value={braveKeyInput}
          placeholder={$apiKeysStatus.brave_api_key_set ? '••••••••' : 'Not set'}
        />
        <p class="card-hint">
          Used instead of LangSearch only when <code>SEARCH_PROVIDER=brave</code> is set in Localist's
          <code>.env</code> file; a Brave key on its own isn't used.
          <a
            href={BRAVE_KEYS_URL}
            target="_blank"
            rel="noopener noreferrer"
            on:click={(e) => openKeyPage(e, BRAVE_KEYS_URL)}
          >Create a key on Brave Search</a>
        </p>

        <label class="news-field-label" for="newsapi-key-input" style="margin-top: var(--sp-3)">
          NEWSAPI_API_KEY {#if $apiKeysStatus.newsapi_api_key_set}<span class="card-hint">(configured)</span>{/if}
        </label>
        <input
          id="newsapi-key-input"
          class="news-text-input"
          type="password"
          autocomplete="off"
          bind:value={newsapiKeyInput}
          placeholder={$apiKeysStatus.newsapi_api_key_set ? '••••••••' : 'Not set'}
        />
        <p class="card-hint">
          Powers the Daily News Brief.
          <a
            href={NEWSAPI_REGISTER_URL}
            target="_blank"
            rel="noopener noreferrer"
            on:click={(e) => openKeyPage(e, NEWSAPI_REGISTER_URL)}
          >Get a key from NewsAPI</a>
        </p>

        <label class="news-field-label" for="github-token-input" style="margin-top: var(--sp-3)">
          GITHUB_TOKEN {#if $apiKeysStatus.github_token_set}<span class="card-hint">(configured)</span>{/if}
        </label>
        <input
          id="github-token-input"
          class="news-text-input"
          type="password"
          autocomplete="off"
          bind:value={githubTokenInput}
          placeholder={$apiKeysStatus.github_token_set ? '••••••••' : 'Not set'}
        />
        <p class="card-hint">
          Powers the GitHub Watch Feed and raises GitHub rate limits in chat. Use a classic token with
          no scopes selected: Localist only reads public data.
          <a
            href={GITHUB_NEW_TOKEN_URL}
            target="_blank"
            rel="noopener noreferrer"
            on:click={handleCreateGithubToken}
          >Create a token on GitHub</a>
        </p>

        <label class="news-field-label" for="openrouter-key-input" style="margin-top: var(--sp-3)">
          OPENROUTER_API_KEY {#if $apiKeysStatus.openrouter_api_key_set}<span class="card-hint">(configured)</span>{/if}
        </label>
        <input
          id="openrouter-key-input"
          class="news-text-input"
          type="password"
          autocomplete="off"
          bind:value={openrouterKeyInput}
          placeholder={$apiKeysStatus.openrouter_api_key_set ? '••••••••' : 'Not set'}
        />
        <p class="card-hint">
          Lets you choose OpenRouter as the Runtime Backend, including its free models. Checked with
          OpenRouter before it's saved.
          <a
            href={OPENROUTER_KEYS_URL}
            target="_blank"
            rel="noopener noreferrer"
            on:click={handleCreateOpenrouterKey}
          >Create a key on OpenRouter</a>
        </p>

        <button
          type="button"
          class="seg-btn news-save-btn"
          style="margin-top: var(--sp-3)"
          disabled={$apiKeysLoading || (!langsearchKeyInput.trim() && !braveKeyInput.trim() && !newsapiKeyInput.trim() && !githubTokenInput.trim() && !openrouterKeyInput.trim())}
          on:click={handleSaveApiKeys}
        >{$apiKeysLoading ? 'Saving…' : 'Save'}</button>

        {#if apiKeysSaveResult}
          <p class="card-hint">{apiKeysSaveResult}</p>
        {/if}
        {#if $apiKeysError}
          <p class="card-hint" style="color:var(--error)">{$apiKeysError}</p>
        {/if}
      </section>

      <!-- Wikipedia (§14.21.8) -->
      {#if wikipedia}
        <section class="settings-card">
          <div class="card-title">Wikipedia</div>
          <p class="card-desc">
            Free, with no account or key. Answers that use it credit Wikipedia.
          </p>
          <div class="field-group">
            <label class="checkbox-row">
              <input
                type="checkbox"
                checked={wikipedia.enabled}
                disabled={wikipediaSaving}
                on:change={(e) => saveWikipedia({ enabled: e.currentTarget.checked })}
              />
              Use Wikipedia
            </label>
            <p class="field-hint">
              Look things up on Wikipedia when you mention it or type <code>/wikipedia</code>, and use it
              for background in <code>/research</code>. <code>/wikipedia</code> works even when this is off.
            </p>

            <label class="checkbox-row" class:muted={!wikipedia.enabled}>
              <input
                type="checkbox"
                checked={wikipedia.enrich}
                disabled={wikipediaSaving || !wikipedia.enabled}
                on:change={(e) => saveWikipedia({ enrich: e.currentTarget.checked })}
              />
              Background summary on web searches
            </label>
            <p class="field-hint">
              Add a short Wikipedia summary to ordinary web searches when one article clearly matches.
              It can occasionally pick the wrong article, so it's off by default.
              {#if !wikipedia.enabled}Turn on Use Wikipedia to change this.{/if}
            </p>
          </div>
          {#if wikipediaError}
            <p class="field-hint" style="color:var(--warning)">Couldn't save: {wikipediaError}</p>
          {:else if wikipediaSaved}
            <p class="card-hint">{wikipediaSaved}</p>
          {/if}
        </section>
      {/if}

      <!-- Pinned GitHub Repos -->
      <section class="settings-card">
        <div class="card-title">Pinned GitHub Repos</div>
        <p class="card-desc">
          Follow a repo's releases without watching it on GitHub, so you don't get its issue and PR
          emails. Pinned repos show in the Live Feed's GitHub block.
        </p>

        <label class="news-field-label" for="pinned-repo-input">Add a repo (owner/repo)</label>
        <div class="pinned-repo-add-row">
          <input
            id="pinned-repo-input"
            class="news-text-input"
            type="text"
            autocomplete="off"
            bind:value={pinnedRepoInput}
            placeholder="e.g. ollama/ollama"
            on:input={() => (pinnedRepoAddError = null)}
            on:keydown={(e) => e.key === 'Enter' && addPinnedRepo()}
          />
          <button type="button" class="seg-btn" on:click={addPinnedRepo}>Add</button>
        </div>
        {#if pinnedRepoAddError}
          <p class="card-hint" style="color:var(--error)">{pinnedRepoAddError}</p>
        {/if}

        {#if pinnedRepos.length > 0}
          <div class="news-topic-grid">
            {#each pinnedRepos as repo (repo)}
              <span class="pinned-repo-chip">
                {repo}
                <button
                  type="button"
                  class="pinned-repo-remove"
                  aria-label={`Remove ${repo}`}
                  on:click={() => removePinnedRepo(repo)}
                >&times;</button>
              </span>
            {/each}
          </div>
        {/if}

        <button
          type="button"
          class="seg-btn news-save-btn"
          disabled={$githubWatchPinsLoading || pinnedReposUnchanged}
          on:click={handleSavePinnedRepos}
        >Save</button>

        {#if pinnedReposSaveResult}
          <p class="card-hint">{pinnedReposSaveResult}</p>
        {/if}
        {#if $githubWatchPinsError}
          <p class="card-hint" style="color:var(--error)">{$githubWatchPinsError}</p>
        {/if}
      </section>

      <!-- Daily News Brief -->
      <section class="settings-card">
        <div class="card-title">Daily News Brief</div>
        <p class="card-desc">
          Used by the Live Feed and by "Daily news brief" in chat. Top stories follow your home
          country, and local news covers your whole state. Pick exactly 3 topics.
        </p>

        <label class="news-field-label" for="news-home-country">Home country (2-letter code)</label>
        <input
          id="news-home-country"
          class="news-text-input"
          type="text"
          maxlength="2"
          bind:value={homeCountryInput}
          placeholder="us"
        />

        {#if newsHomeIsUS}
          <label class="news-field-label" for="news-local-query">State</label>
          <select id="news-local-query" class="news-text-input" bind:value={localQueryInput}>
            <option value="">No state news</option>
            {#if oldLocalArea}
              <option value={localQueryInput} disabled>Choose a state</option>
            {/if}
            {#each $newsPreferences.us_states ?? [] as state}
              <option value={state}>{state}</option>
            {/each}
          </select>
          {#if oldLocalArea}
            <p class="card-hint">
              Local news is now statewide. Choose your state to replace "{localQueryInput}".
            </p>
          {/if}
        {:else}
          <label class="news-field-label" for="news-local-query">Region or city</label>
          <input
            id="news-local-query"
            class="news-text-input"
            type="text"
            autocomplete="off"
            bind:value={localQueryInput}
            placeholder="e.g. Ontario"
          />
        {/if}

        <div class="news-field-label">
          Special-interest topics ({selectedTopics.length}/3 selected)
        </div>
        <div class="news-topic-grid">
          {#each Object.entries($newsPreferences.topic_pool) as [key, label]}
            <button
              type="button"
              class="news-topic-chip"
              class:active={selectedTopics.includes(key)}
              disabled={!selectedTopics.includes(key) && selectedTopics.length >= 3}
              on:click={() => toggleTopic(key)}
            >{label}</button>
          {/each}
        </div>
        {#if topicsIncomplete}
          <p class="card-hint" style="color:var(--text-tertiary)">
            Pick exactly 3 topics to enable Save. Save also stores your state and home country.
          </p>
        {/if}

        <button
          type="button"
          class="seg-btn news-save-btn"
          disabled={$newsPreferencesLoading || topicsIncomplete}
          title={topicsIncomplete ? 'Select exactly 3 topics to save' : undefined}
          on:click={handleSaveNewsPreferences}
        >Save</button>

        {#if newsSaveResult}
          <p class="card-hint">{newsSaveResult}</p>
        {/if}
        {#if $newsPreferencesError}
          <p class="card-hint" style="color:var(--error)">{$newsPreferencesError}</p>
        {/if}
      </section>

      <!-- Backend connection -->
      <section class="settings-card">
        <div class="card-title">Backend Connection</div>
        <p class="card-desc">The address of the Localist server this app talks to. Change it only if the server runs somewhere else.</p>

        <div class="field-group">
          <label class="field-label" for="backend-url">Server URL</label>
          <div class="field-row">
            <input
              id="backend-url"
              type="text"
              class="settings-input"
              bind:value={backendUrl}
              on:blur={saveBackendUrl}
              placeholder="http://127.0.0.1:8000"
              spellcheck="false"
            />
            <button
              class="btn-secondary"
              on:click={runHealthCheck}
              disabled={checking}
              aria-label="Test connection"
            >
              {#if checking}
                <span class="spinner" aria-hidden="true" />
                Checking…
              {:else}
                Test connection
              {/if}
            </button>
          </div>

          <div class="health-readout">
            <div class="health-row">
              <span class="health-label">Status</span>
              <span
                class="badge"
                class:badge-success={$health.healthy}
                class:badge-error={!$health.reachable && !$health.checking}
                class:badge-warning={$health.reachable && !$health.healthy}
                class:badge-muted={$health.checking}
              >
                {#if $health.checking}checking…
                {:else if $health.healthy}online
                {:else if $health.reachable}degraded
                {:else}offline{/if}
              </span>
            </div>
            <div class="health-row">
              <span class="health-label">Embeddings</span>
              <span
                class="badge"
                class:badge-success={$health.embed_model_found}
                class:badge-warning={!$health.embed_model_found}
                title={$health.embed_model_found
                  ? `Cosine-similarity retrieval active (${$health.active_embedding_model_name ?? $health.embedding_model}${embeddingViaOtherBackend}).`
                  : 'Running in keyword-only fallback — check backend logs for the load error.'}
              >
                {$health.embed_model_found ? 'ready' : 'keyword-only fallback'}
              </span>
            </div>
            {#if $health.base_url}
              <div class="health-row">
                <span class="health-label">Resolved URL</span>
                <span class="health-value text-mono">{$health.base_url}</span>
              </div>
            {/if}
            {#if $health.models.length > 0}
              <div class="health-row">
                <span class="health-label">Available models</span>
                <div class="model-chips">
                  {#each $health.models as m}
                    <span class="badge badge-muted">{m}</span>
                  {/each}
                </div>
              </div>
            {/if}
            {#if $health.error}
              <div class="health-row error-row">
                <span class="health-label">Error</span>
                <span class="health-value text-mono" style="color:var(--error)">{$health.error}</span>
              </div>
            {/if}
          </div>
        </div>
      </section>

      <!-- Persona (§7.45) -->
      <section class="settings-card">
        <div class="card-title">Persona</div>
        <p class="card-desc">
          The assistant's standing instructions: how it ranks sources, its honesty rules and how
          it answers. It's a Markdown file in your wiki; edit it in any text editor, and changes
          apply after a restart.
        </p>
        {#if persona}
          <div class="card-value text-mono">{persona.path}</div>
          <p class="card-hint">
            {#if !persona.exists}
              No persona: the assistant has only its one-line description.
            {:else if persona.is_default}
              Using the default persona.
            {:else}
              Using your own persona.
            {/if}
          </p>
        {/if}
        <div class="persona-buttons">
          <button
            type="button"
            class="seg-btn news-save-btn"
            disabled={!backendUp || personaBusy}
            on:click={handleRevealPersona}
          >Show in Finder</button>
          <button
            type="button"
            class="seg-btn news-save-btn"
            disabled={!backendUp || personaBusy || !persona?.template_available || persona?.is_default}
            on:click={handleRestorePersona}
          >Restore default</button>
        </div>
        {#if personaResult}
          <p class="card-hint">{personaResult}</p>
        {/if}
        {#if personaError}
          <p class="card-hint" style="color:var(--error)">{personaError}</p>
        {/if}
      </section>

      <!-- Logs -->
      <section class="settings-card">
        <div class="card-title">Logs</div>
        <p class="card-desc">
          The desktop app keeps a log of what the backend and tools did, for
          troubleshooting. Logs stay on this Mac and include your questions
          and the pages fetched, never API keys.
        </p>
        <div class="card-value text-mono">{logsDir}</div>
        {#if currentLogFiles.length > 0}
          <p class="card-hint">
            {currentLogFiles.map((f) => `${f.name} (${formatBytes(f.size)})`).join(' · ')}
          </p>
        {:else if !logsEnabled}
          <p class="card-hint">
            Running from source: logs go to the terminal, not to files.
          </p>
        {/if}
        <button
          type="button"
          class="seg-btn news-save-btn"
          disabled={!backendUp || logsOpening}
          on:click={handleShowLogs}
        >Show logs</button>
        {#if logsError}
          <p class="card-hint" style="color:var(--error)">{logsError}</p>
        {/if}
      </section>
    {/if}

    <!-- Version -->
    <section class="settings-card row">
      <div class="card-title">Version</div>
      <div class="card-value text-mono">{APP_VERSION} · {isTauri() ? 'desktop' : 'web'}</div>
    </section>

  </div>
</div>

<style>
  .persona-buttons {
    display: flex;
    gap: var(--sp-2);
    flex-wrap: wrap;
  }

  .settings-page {
    flex: 1;
    overflow-y: auto;
    padding: var(--sp-8);
  }

  .settings-inner {
    max-width: 560px;
    display: flex;
    flex-direction: column;
    gap: var(--sp-4);
  }

  /* Card */
  .settings-card {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    background: var(--bg-panel);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: var(--sp-4) var(--sp-5);
  }

  .settings-card.row {
    flex-direction: row;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-4);
  }

  .calendar-setting {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-4);
    font-size: 12.5px;
    color: var(--text-secondary);
  }

  .card-title {
    font-size: 12.5px;
    font-weight: 500;
    color: var(--text-primary);
  }

  .settings-tabs {
    align-self: flex-start;
  }

  .card-subtitle {
    font-size: 12px;
    font-weight: 500;
    color: var(--text-secondary);
    margin-top: var(--sp-2);
    padding-top: var(--sp-3);
    border-top: 1px solid var(--border);
  }

  .card-title .badge {
    margin-left: var(--sp-2);
    vertical-align: middle;
  }

  .stale-badges {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-2);
  }

  .card-desc {
    font-size: var(--text-xs);
    color: var(--text-tertiary);
    margin-top: calc(var(--sp-3) * -1);
  }

  .card-value {
    font-size: 12.5px;
    color: var(--text-secondary);
  }

  .card-hint {
    font-size: var(--text-xs);
    color: var(--text-tertiary);
    line-height: 1.6;
  }
  .field-hint code {
    font-size: 10.5px;
  }

  /* Fields */
  .field-group {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
  }

  .field-label {
    font-size: var(--text-sm);
    font-weight: 500;
    color: var(--text-secondary);
  }

  .field-hint {
    font-size: var(--text-xs);
    color: var(--text-tertiary);
    line-height: 1.5;
  }

  /* Same look as EpisodeFilterPane's filter checkboxes. */
  .checkbox-row {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    font-size: var(--text-sm);
    color: var(--text-secondary);
    cursor: pointer;
  }

  /* A row that depends on another setting that's currently off. */
  .checkbox-row.muted {
    color: var(--text-tertiary);
    cursor: default;
  }

  .field-row {
    display: flex;
    gap: var(--sp-2);
  }

  .settings-input {
    flex: 1;
    padding: var(--sp-2) var(--sp-3);
    font-size: var(--text-sm);
    font-family: var(--font-mono);
    min-width: 0;
  }

  /* Buttons */
  .btn-secondary {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-2);
    padding: var(--sp-2) var(--sp-4);
    background: var(--bg-raised);
    border: 1px solid var(--border);
    color: var(--text-secondary);
    font-size: var(--text-sm);
    border-radius: var(--radius);
    white-space: nowrap;
    transition: background var(--dur-fast) var(--ease), color var(--dur-fast) var(--ease);
  }

  .btn-secondary:hover:not(:disabled) {
    background: var(--bg-hover);
    color: var(--text-primary);
  }

  /* Spinner */
  .spinner {
    display: inline-block;
    width: 11px; height: 11px;
    border: 2px solid var(--border);
    border-top-color: var(--accent);
    border-radius: 50%;
    animation: spin 0.7s linear infinite;
  }
  @keyframes spin { to { transform: rotate(360deg); } }

  /* Health readout */
  .health-readout {
    background: var(--bg-raised);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: var(--sp-4);
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
  }

  .health-row {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: var(--sp-4);
    font-size: var(--text-xs);
  }

  .health-label {
    color: var(--text-tertiary);
    font-family: var(--font-mono);
    flex-shrink: 0;
  }

  .health-value {
    color: var(--text-secondary);
    text-align: right;
    word-break: break-all;
  }

  .error-row .health-value { color: var(--error); }

  .model-chips {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-1);
    justify-content: flex-end;
  }

  .news-field-label {
    font-size: 12px;
    color: var(--text-secondary);
    margin-top: var(--sp-3);
  }

  .news-text-input {
    background: var(--bg-raised);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    color: var(--text-primary);
    font-size: var(--text-sm);
    padding: var(--sp-2) var(--sp-3);
    margin-top: var(--sp-1);
  }

  .news-topic-grid {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-2);
    margin-top: var(--sp-2);
  }

  .news-topic-chip {
    padding: var(--sp-1) var(--sp-3);
    border-radius: var(--radius-lg);
    border: 1px solid var(--border);
    background: var(--bg-raised);
    color: var(--text-secondary);
    font-size: 12px;
    cursor: pointer;
    transition: background var(--dur-fast) var(--ease), color var(--dur-fast) var(--ease);
  }
  .news-topic-chip:hover:not(:disabled) { background: var(--bg-hover); }
  .news-topic-chip.active {
    background: var(--accent);
    color: #fff;
    border-color: var(--accent);
  }
  .news-topic-chip:disabled:not(.active) { cursor: not-allowed; opacity: 0.5; }

  .news-save-btn {
    margin-top: var(--sp-3);
    align-self: flex-start;
  }

  .pinned-repo-add-row {
    display: flex;
    gap: var(--sp-2);
    align-items: center;
  }
  .pinned-repo-add-row .news-text-input { flex: 1; }

  .pinned-repo-chip {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1);
    padding: var(--sp-1) var(--sp-2) var(--sp-1) var(--sp-3);
    border-radius: var(--radius-lg);
    border: 1px solid var(--border);
    background: var(--bg-raised);
    color: var(--text-secondary);
    font-size: 12px;
    font-family: var(--font-mono);
  }

  .pinned-repo-remove {
    background: none;
    border: none;
    color: var(--text-tertiary);
    cursor: pointer;
    font-size: 14px;
    line-height: 1;
    padding: 0 var(--sp-1);
  }
  .pinned-repo-remove:hover { color: var(--error); }
</style>
