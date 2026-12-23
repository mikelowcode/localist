---
type: SYSTEM
title: A tour of the Localist app and its Settings page
description: What's where in the Localist app, and what's in the Settings page (General and Advanced tabs). Also Chat with the Live Feed, the Memory, Episodes and Files tabs, and Compose Mode.
tags: [localist, user-interface, settings, compose-mode, sidebar]
created: 2026-12-09
updated: 2026-12-23
---

## Sidebar

- **Chat:** your conversations. Start a new one, or delete old ones.
- **Memory:** what Localist has remembered about you. Delete memories here, and approve or reject
  them when write-approval is on.
- **Episodes:** search past conversations by meaning, and see which tools each turn used.
- **Files:** your Wiki, Raw and Generated folders. Upload, view, ingest and delete files.
- **Settings.**
- **Calendar:** the month, with days that have a reminder or important date in bold blue. Click a
  day to add, tick off or delete entries. See [[localist-calendar]].

## Chat view

Replies stream in, with math rendering, a route label (such as "P4 · Vault" or "P3 · Web search")
and source chips. Edit any reply in place and **Save as** a `.md` or `.txt` file. **Compose Mode**
gathers pieces of several replies into one document in a side panel and saves it as one file. You
can attach files to a message. The **Live Feed** panel sits on the right.

**Follow-up buttons.** Under the latest reply, 2 or 3 buttons suggest what to ask next. Some come
from the results Localist found, some from the model, and each is checked to do what it says. Click
one to send it, or with the chat box empty press **Tab** to put the first in the box (**Esc**
skips it). A new chat starts with buttons too, "Daily news brief" first. Settings → General →
**Suggested follow-ups** chooses Smart, Simple or Off. See [[localist-follow-up-suggestions]].

## Settings → General

Runtime Backend, Chat Model (including Keep model loaded), Hybrid Inference — Ollama, Image
Understanding, Assistant Name, Embedding & Memory (with Re-embed Memory), Data Retention,
Suggested follow-ups, Streaming responses, Episodic write-approval, Theme, Font Size, Calendar
(show it in the sidebar; week starts on Sunday or Monday).

## Settings → Advanced

API Keys (LangSearch, Brave Search, NewsAPI, GitHub, OpenRouter), Wikipedia, Pinned GitHub Repos,
Daily News Brief, Backend Connection, Persona (Show in Finder, Restore default), Logs (Show logs),
Version. Restore default moves your current `persona.md` to the `backups` folder first.

## Slash commands

`/research`, `/wikipedia`, `/files`, `/calendar`, `/chart` (source version only), `/help` (the setup
guide) and `/docs` (how Localist works). `/help` and `/docs` work even with no model running.
Every `/help` and `/docs` command in a reply is a link, and so is a link to a built-in page: click
it to open that page. See [[localist-planner-routing]].

Related: [[localist-feeds]], [[localist-episodic-memory]], [[localist-desktop-app]].
