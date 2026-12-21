---
type: SYSTEM
title: A tour of the Localist app and its Settings page
description: What's where in the Localist app, and what's in the Settings page (General and Advanced tabs). Also Chat with the Live Feed, the Memory, Episodes and Files tabs, and Compose Mode.
tags: [localist, user-interface, settings, compose-mode, sidebar]
created: 2026-12-09
updated: 2026-12-20
---

## Sidebar

- **Chat:** your conversations. Start a new one, or delete old ones.
- **Memory:** what Localist has remembered about you. Delete memories here, and approve or reject
  them when write-approval is on.
- **Episodes:** search past conversations by meaning, and see which tools each turn used.
- **Files:** your Wiki, Raw and Generated folders. Upload, view, ingest and delete files.
- **Settings.**

## Chat view

Replies stream in, with math rendering, a route label (such as "P4 · Vault" or "P3 · Web search")
and source chips. Edit any reply in place and **Save as** a `.md` or `.txt` file. **Compose Mode**
gathers pieces of several replies into one document in a side panel and saves it as one file. You
can attach files to a message. The **Live Feed** panel sits on the right.

**Follow-up buttons.** Under the latest reply, up to 3 buttons suggest what to ask next, such as
"Tell me more about <story>", "Summarize the comments on <story>", "Summarize the README of
owner/repo", "Find news about <topic>" or "Do a web search for <headline>". After a reply, the
model that answered suggests what you might ask next, and Localist keeps only suggestions it can
carry out: a search or a page to read that names something, or a plain question. The buttons can
change a moment after the reply appears. "Daily news brief" is offered only after a broad news
reply. In Settings → General → **Suggested follow-ups**, choose **Simple** for buttons without the
extra model call (plain answers then get none), or **Off** for none under replies. Click one to send it at once. With the chat box empty, the box
shows the first suggestion: press **Tab** to put it in the box without sending, or **Esc** to skip
it. A new chat starts with buttons too, "Daily news brief" first. The buttons are chosen by
Localist from the results it found, not written by the model, and each is checked to reach the tool
it names.

## Settings → General

Runtime Backend, Chat Model (including Keep model loaded), Hybrid Inference — Ollama, Image
Understanding, Assistant Name, Embedding & Memory (with Re-embed Memory), Data Retention,
Streaming responses, Episodic write-approval, Theme, Font Size.

## Settings → Advanced

API Keys (LangSearch, Brave Search, NewsAPI, GitHub, OpenRouter), Wikipedia, Pinned GitHub Repos,
Daily News Brief, Backend Connection, Logs (Show logs), Version.

## Slash commands

`/research`, `/wikipedia`, `/files`, `/chart` (source version only), `/help` (the setup
guide) and `/docs` (how Localist works). `/help` and `/docs` work even with no model running.
Every `/help` and `/docs` command in a reply is a link, and so is a link to a built-in page: click
it to open that page. See [[localist-planner-routing]].

Related: [[localist-feeds]], [[localist-episodic-memory]], [[localist-desktop-app]].
