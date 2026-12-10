# PLAN: Clickable /help links in chat

Status: APPROVED 2026-12-10. Decisions: 1a (the command is the link), 2a (a click sends a chat
turn), Phase 2 and Phase 3 included, ships in v0.1.10 (move the tag and rebuild the draft DMG).
Phase 1 DONE 2026-12-10 (uncommitted). Phase 2 DONE 2026-12-10 (uncommitted). Phase 3 DONE 2026-12-10 (uncommitted). Phase 4 DONE 2026-12-10 (uncommitted). ALL PHASES DONE.
Open: a real click test in the rebuilt draft DMG.

## Goal

Every `/help <page>` command shown in chat becomes a link. Clicking it opens that page the same way
typing the command does, so a new user never has to copy and paste a command.

## What today's chat shows (v0.1.10 draft DMG, 2026-12-10)

- Turn 1730 (`/help`): 15 pages, each listed as `- <title>: `/help <slug>``. That's 15 commands
  to copy and paste.
- Turn 1732 (`/help setup-choose-backend`): the page body ends with three `Related:` commands plus
  two more under "Other pages that may help." These come from `[[page]]` links, which
  `setup_help._render_links` rewrites.
- Turn 1728 (a model answer about tool choice): its sources were correct (📘 Request Flow and
  related pages), but the reply ends with a raw `[[localist-planner-routing]]`. That's an
  architecture page, so no `/help` command opens it, and the user sees bare wiki-link syntax.
- The 📘 source chips (`type: 'builtin'`) can't be clicked, and their names come from the file stem
  ("Setup Choose Backend"), not the page title.

## How it works today

- The backend `/help` reply is plain markdown text. Commands are inline code
  (`setup_help._command`, `_render_links`).
- The frontend `MarkdownRenderer.svelte` is hand-rolled. It escapes the text, then the inline pass
  turns `` `x` `` into `<code>x</code>` (line ~110), and it removes `[text](url)` links on purpose:
  "no external links in agent output." The result is injected with `{@html}`.
- `ChatPanel.submitInstruction(text, {})` is the one path a typed message takes. Planner P0 sends
  `/help …` to `answer_help`, which needs no model, so it works even when no backend is reachable.

## Proposed design

**The frontend does the linking. The backend's reply text doesn't change.**

1. **Renderer.** In the inline pass, an inline code span whose text is exactly `/help <args>` (the
   args limited to letters, digits, spaces, `-` and `?`) renders as
   `<button type="button" class="help-link" data-cmd="/help <args>">/help <args></button>`, styled
   like a link. The command stays visible, which teaches users the slash command. This also covers
   `/help` commands the model writes in its own answers. It only applies when the caller passes an
   `onCommand` prop. Without one (ResearchView, the turn editor's preview), the span stays plain
   `<code>`.
2. **Click handling.** One delegated `on:click` on the `.md-render` container reads
   `data-cmd` and calls `onCommand(cmd)`. The handler is passed through `EditableTurnContent` →
   `ChatPanel`, which calls `submitInstruction(cmd, {})`. That's exactly the same as typing it: a
   real user turn, kept in history, and it works with no model.
3. **Guards.** Clicks are ignored (and the link looks disabled) while `submitting`, `finalizing`,
   or while the turn is still streaming. Links never run anything except `/help`. The allowlist
   holds this one command only, so model text can't trigger other slash commands.

Why a chat turn and not a pop-up viewer: a chat turn reuses the existing route, needs no backend
change, works with no model, and keeps the page in the conversation so the user can scroll back to
it. A modal or side panel would be a new surface to build and maintain (see decision 2).

## Phases

### Phase 1: Clickable `/help` commands (frontend only)
- `MarkdownRenderer.svelte`: the `onCommand` prop, the `/help` code-span → button rule, the delegated
  click handler, and `.help-link` styles (link color, underline on hover, pointer cursor, disabled
  state).
- `EditableTurnContent.svelte`: pass `onCommand` through, only when the turn isn't being edited.
- `ChatPanel.svelte`: `runCommand(cmd)` with the guards above, then `submitInstruction`.
- Check: `npm run check`. Then in dev: `/help` → click every link in the list, a page's Related
  links, the "did you mean" list, and the no-model fallback reply (stop Ollama).
- **Done 2026-12-10.** `npm run check`: 0 errors, 0 warnings. Server-rendered the real component
  through Vite on today's `/help` reply (turn 1730): 17 links (15 pages, plus `/help` and the
  example question in the intro), 0 with no handler (ResearchView), 0 while streaming;
  `/help <question>` and `/files` stay plain code; an attribute-injection string isn't linked.
  All 22 `/help` spans in today's replies match the pattern. No real click test yet: there's no
  browser automation on this machine, so the click check moves to the DMG check after Phase 4.

### Phase 2 (optional, decision 3): Architecture pages and `[[links]]` in model answers
- A new slash command `/docs <page>` (planner P0, no model): shows a `docs/wiki-seed` page as is,
  the same way `/help` shows a setup page. Plain `/docs` lists the architecture pages.
- In assistant text, the renderer turns `[[<slug>]]` into a link: `/help <slug>` for setup pages
  and `/docs <slug>` for architecture pages. An unknown slug shows as plain text with the brackets
  removed. Turn 1728 would then end with a working "Planner routing" link.
- `setup_help._render_links`: architecture pages currently show as a bare name. They'd become
  `/docs <slug>` instead.
- Backend tests: `/docs` routing, listing, unknown page, front matter removed from the output.
- **Done 2026-12-10.**
  - `setup_help.py`: `SetupPage.doc_type`/`.command`, `load_app_pages`, `docs_query`,
    `is_doc_command`, `answer_command`, `answer_docs`. `[[links]]` now resolve across both sets.
    Planner P0 uses `is_doc_command`. The controller uses `answer_command` (route `"docs"` for
    `/docs`).
  - `/docs <setup-page-name>` shows that setup page.
  - The architecture pages have no `asks:` examples, so BM25 alone sent short topics to the wrong
    page ("planner" → request-flow). `/docs` now adds MATCH_FLOOR for each query word in a page's
    file name ("localist", "and" and "the" excluded). 19/20 probe topics now open the right page
    first, and the 20th has it second. `/help` ranking is unchanged.
  - Frontend: `/docs` is linked too. `[[setup-*]]`/`[[troubleshoot-*]]` → `/help`,
    `[[localist-*]]` → `/docs`, and any other `[[page]]` → its plain name, both in and outside
    code spans. Turn 1728's `[[localist-planner-routing]]` now renders as a
    `/docs localist-planner-routing` link (checked by server-rendering through Vite).
  - Docs: planner-routing and user-interface pages list `/docs` and say commands are clickable;
    added a `slash-docs` tip.
  - Tests: 21 new in test_setup_help.py; full suite 2,846 passed, 0 failed; `npm run check`
    clean.

### Phase 3 (optional, decision 4): Clickable 📘 source chips
- Make `builtin` chips buttons that run `/help <slug>` (setup guide) or `/docs <slug>`
  (wiki-seed). The `builtin:<set>/<file>` key already says which.
- Give the chips the page title instead of the file stem (in `builtin_docs.py`, where the source
  name is built).
- **Done 2026-12-10.**
  - Full titles run up to 104 characters, too long for a chip. So chips show a short label from
    `builtin_docs.CHIP_LABELS` (32 entries, at most 28 characters each), and the full title goes in
    the tooltip (a new `title` field on builtin sources, read once from front matter).
  - The labels live in code, not front matter, because indexing embeds each page's first 500
    characters, front matter included; a new field would shift every page's retrieval.
    `TestChipLabels` fails when a page has no label or a label has no page. **Phase 4: add a
    CONTRIBUTING upkeep note.**
  - ChatPanel: a builtin chip is a button that sends `/help <page>` (user-setup-guide) or
    `/docs <page>` (wiki-seed), with the same guards as the links. Older turns' chips work too
    (the command comes from the path); they just keep their old names.
  - The request-flow page says 📘 chips can be clicked.
  - Full suite 2,850 passed, 0 failed; `npm run check` clean.

### Phase 4: Docs and release
- The setup guide's `README.md` and the `/help` intro text: say the commands can be clicked.
- Spec §26 (Built-in docs) and §7 (UI) get a short subsection. Update their rows in
  `LOCALIST-Architecture.md`. Add a CHANGELOG bullet tagged with the target version.
- Add a sessions-log entry.
- **Done 2026-12-10.** Intros, both READMEs, CONTRIBUTING + CLAUDE.md (CHIP_LABELS rule),
  release-history, CHANGELOG (2 bullets, tagged (v0.1.10)), §26.10, §7.39, index rows, sessions-log
  §111. Gap found and fixed: route `docs` had no reply label → **P0 · /docs**. Suite 2,850 passed.

## Decisions for you

1. **Link text.** (a) Keep the visible command `/help setup-choose-backend` as the link
   (recommended: it teaches the command and needs no backend change), or (b) show only the page
   title as the link and hide the command.
2. **What a click does.** (a) Sends `/help <page>` as a chat turn (recommended), or (b) opens the
   page in a pop-up or side panel without adding to the chat.
3. **Phase 2 (`/docs` + `[[links]]` in model answers).** Include it, or keep this change to setup
   pages only? (Recommended: include it. Turn 1728's bare `[[localist-planner-routing]]` is the
   same problem.)
4. **Phase 3 (clickable 📘 chips).** Include it, or leave it for later?
5. **Release.** Fold this into v0.1.10 (move the tag again and rebuild the draft DMG), or ship it in
   v0.1.11?
