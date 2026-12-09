---
type: SYSTEM
title: How Localist works (what it is and how its parts work together)
description: Localist is a private AI assistant for Macs with Apple Silicon. Its app talks to a local backend that routes every message with fixed rules, then answers with a chat model you choose, using your memories, documents and tools.
tags: [localist, overview, architecture, how-localist-works]
created: 2026-12-09
updated: 2026-12-09
---

Localist is a local-first AI assistant for Macs with Apple Silicon. Your chats, memories and
documents are stored on your Mac in a SQLite database. Something leaves the Mac only when a tool
goes online (web search, page fetch, news) or when you choose a cloud chat model.

## The parts

- **The app** (Localist.app, built with Tauri and SvelteKit): Chat, Memory, Episodes, Files,
  Settings and the Live Feed panel. Run from source, the same UI opens in a browser on port 5173.
- **The backend** (FastAPI, port 8001): takes each message, routes it, builds the prompt and calls
  the chat model.
- **localist-mcp** (port 8003): the tool server for web search, page reading, file tools, GitHub,
  Hacker News, Wikipedia, image reading and OCR.
- **A runtime backend** that runs the chat model: Ollama (port 11434, for local models and Ollama
  Cloud models), oMLX (port 8000) or OpenRouter (hosted).

## How a message is handled

1. The Planner picks a route with fixed rules, priorities P0 to P6, without calling a model.
2. Any tools the route needs run first.
3. The prompt is assembled from fixed slots: persona, attached files, relevant memories, document
   excerpts, tool results and recent turns.
4. The chat model answers. The route label (for example "P4 · Vault") and the sources appear under
   the reply.
5. Localist may then save a new memory from the exchange.

## What it keeps

Episodic memories (short facts about you), your wiki and raw documents, chat history, and a
concept graph that links wiki pages. The assistant's name is "Localist" by default and can be
changed in Settings.

Related: [[localist-request-flow]], [[localist-planner-routing]], [[localist-runtime-backends]],
[[localist-privacy-and-data]], [[localist-design-philosophy]].
