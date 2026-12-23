---
type: SYSTEM
title: Where Localist keeps your data, settings and log files on your Mac
description: The folders Localist uses. Your database, wiki, raw files, generated files, chat attachments and .env settings are in ~/Library/Application Support/Localist; the log files backend.log, mcp.log and app.log are in ~/Library/Logs/Localist.
asks:
  - "where are my files stored"
  - "where are the logs"
  - "where is the .env file"
  - "where is the database"
tags: [localist, setup, data-location, files, logs, env, application-support]
created: 2026-12-09
updated: 2026-12-23
---

## Your data

Everything is in `~/Library/Application Support/Localist/`:

- `localist_memory.db`: chats, memories, settings and the search index.
- `wiki/`: your wiki pages. Your user profile is any `.md` file in `wiki/users/`, and
  `wiki/persona.md` is the assistant's persona (a default is written on first launch; edit it
  freely).
- `raw/`: files you've uploaded or added.
- `generated_files/`: files Localist saved for you ("save this as notes.md").
- `chat_uploads/`: files attached to chat messages.
- `.env`: your settings and API keys, as plain text.

`~/Library` is hidden in Finder: choose **Go → Go to Folder…** and paste the path.

## Log files

In `~/Library/Logs/Localist/`:

- `backend.log`: the main Localist server (routing, models, memory).
- `mcp.log`: the tool server (web search, page fetching, news, GitHub, text recognition).
- `app.log`: the Mac app itself, including startup.

Each log is capped in size. **Settings → Advanced → Logs → Show logs** opens the folder. The logs
include your questions and the pages fetched, but never your API keys.

## Not stored here

AI models live wherever Ollama or oMLX keep them, not in Localist's folders. Localist's built-in
help pages ship inside the app.

Related: [[setup-backup-and-reset]], [[troubleshoot-reporting-problems]], [[setup-api-keys]].
