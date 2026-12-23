<script lang="ts">
  import '../app.css';
  import { onMount, onDestroy } from 'svelte';
  import { browser } from '$app/environment';
  import Sidebar from '$lib/components/Sidebar.svelte';
  import StatusBar from '$lib/components/StatusBar.svelte';
  import PreviewsPanel from '$lib/components/PreviewsPanel.svelte';
  import ComposeDocumentPanel from '$lib/components/ComposeDocumentPanel.svelte';
  import ReminderBanner from '$lib/components/ReminderBanner.svelte';
  import { startHealthPolling, stopHealthPolling, backendReady } from '$lib/stores/server';
  import { theme } from '$lib/stores/theme';
  import { fontSize } from '$lib/stores/fontSize';
  import { sidebarWidth, sidebarCollapsed } from '$lib/stores/sidebar';
  import { previewsPanelCollapsed } from '$lib/stores/previewsPanel';
  import { composeDocument, composePanelWidth } from '$lib/stores/composeDocument';
  import { loadAssistantName } from '$lib/stores/assistantName';
  import { loadToday, startReminderWatch, stopReminderWatch } from '$lib/stores/calendar';

  // #app-shell is the CSS grid container that sizes the sidebar/previews/
  // compose-document columns; it lives in app.html outside this component's
  // own DOM subtree, so it's reached directly rather than through a Svelte
  // binding. The 4th (compose document) track is 0px whenever no compose
  // session is active — unlike the previews track, it has no "collapsed but
  // discoverable" strip state, since it's contextual to an in-progress
  // document rather than an always-present utility panel.
  $: if (browser) {
    const shell = document.getElementById('app-shell');
    if (shell) {
      shell.style.gridTemplateColumns =
        `${$sidebarCollapsed ? 0 : $sidebarWidth}px 1fr ` +
        `${$previewsPanelCollapsed ? 'var(--previews-w-collapsed)' : 'var(--previews-w)'} ` +
        `${$composeDocument.active ? `${$composePanelWidth}px` : '0px'}`;
    }
  }

  onMount(() => {
    // Apply saved theme and font size
    if (browser) {
      document.documentElement.setAttribute('data-theme', $theme);
      document.documentElement.setAttribute('data-font-size', $fontSize);
    }
    startHealthPolling();
    // Fetches once — wait for the backend sidecar, or the sidebar keeps the
    // default name until a reload (§7).
    void backendReady().then(loadAssistantName);
    // Timed reminders show a banner once due, even with the sidebar
    // calendar hidden (PLAN_calendar.md §6).
    void backendReady().then(() => {
      void loadToday();
      startReminderWatch();
    });
  });

  onDestroy(() => {
    stopHealthPolling();
    stopReminderWatch();
  });
</script>

<Sidebar />

<div class="main-column">
  <StatusBar />
  <ReminderBanner />
  <main class="page-area">
    <slot />
  </main>
</div>

<PreviewsPanel />
<ComposeDocumentPanel />

<style>
  .main-column {
    grid-column: 2;
    grid-row: 1 / -1;
    display: flex;
    flex-direction: column;
    overflow: hidden;
    min-width: 0;
    min-height: 0;
  }

  .page-area {
    flex: 1;
    overflow: hidden;
    display: flex;
    flex-direction: column;
    min-height: 0;
  }
</style>
