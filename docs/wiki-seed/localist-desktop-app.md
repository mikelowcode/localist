---
type: SYSTEM
title: The Localist Mac app, and where it keeps your data and logs
description: How the Localist Mac app is put together. A Tauri app starts one bundled program for the backend and the tool server. Your data is in ~/Library/Application Support/Localist and the logs are in ~/Library/Logs/Localist.
tags: [localist, desktop-app, mac-app, data-location, logs, tauri]
created: 2026-12-09
updated: 2026-12-09
---

## What you need

A Mac with Apple Silicon (M1 or later), plus Ollama, oMLX or an OpenRouter account to run the chat
model.

## What runs

Localist.app (Tauri and SvelteKit) starts one bundled program twice: once as the backend (port
8001) and once as localist-mcp, the tool server (port 8003). Both stop when the app quits. The
download is about 82 MB.

## Where things live

- `~/Library/Application Support/Localist/`: the database (`localist_memory.db`), `wiki/`,
  `raw/`, `generated_files/`, chat attachments (`chat_uploads/`), and the app's own `.env` file
  with your settings and API keys.
- `~/Library/Logs/Localist/`: `backend.log`, `mcp.log` and `app.log`, each capped in size. Settings
  → Advanced → Logs → **Show logs** opens the folder. The logs include your questions and the pages
  fetched, but never API keys.

## First launch

The app isn't signed with an Apple developer certificate, so macOS blocks it the first time. Allow
it under System Settings → Privacy & Security → **Open Anyway**. A fresh install starts on the oMLX
backend; change it in Settings → General → Runtime Backend.

## Running from source

`./start_localist.sh` runs the same backend and tool server, with the UI in a browser at
`http://localhost:5173`. Data stays in the repo's `backend/` folder, and charts work there.

The built-in docs, including this page, ship inside the app and are replaced with each release.

Related: [[localist-overview]], [[localist-privacy-and-data]], [[localist-user-interface]].
