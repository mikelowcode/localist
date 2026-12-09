---
type: SYSTEM
title: Web search isn't working in Localist
description: What to check when Localist won't search the web, answers questions about current events from memory, or a search fails. Usually a missing LangSearch key, a Brave key without SEARCH_PROVIDER=brave, or the tool server.
asks:
  - "web search doesn't work"
  - "Localist won't search the internet"
  - "answers are out of date"
  - "my Brave key does nothing"
tags: [localist, troubleshooting, web-search, langsearch, brave, api-keys]
created: 2026-12-09
updated: 2026-12-09
---

When a web search fails, Localist answers from your documents or the model's own knowledge
instead, so the first sign is often an out-of-date answer and no web sources under the reply.

## 1. Is a search key saved?

Open **Settings → Advanced → API Keys**. Web search needs **LANGSEARCH_API_KEY** to show
"(configured)". Without it, nothing is searched.

## 2. Using Brave?

A Brave key alone isn't used: web search uses LangSearch unless `SEARCH_PROVIDER=brave` is in
`~/Library/Application Support/Localist/.env`. Add that line with Localist quit, then reopen it.
See [[setup-api-keys]].

## 3. Was the question routed to search?

Replies that searched show the route "P3 · Web search". Questions about your own documents go to
them first. To force a search, ask directly ("search the web for …"), or use `/research` for a
question that needs several searches.

## 4. Look at the logs

`mcp.log` in `~/Library/Logs/Localist/` records searches that LangSearch or Brave rejected, with
the reason: a bad key or a rate limit, for example. `backend.log` records the search tool failing,
including a missing key. If the tool server isn't answering at all, quit and reopen Localist.

## A fallback

If you add an ollama.com API key as `OLLAMA_API_KEY=` in the same `.env` file, Ollama's web search
is tried when a search comes back empty.

Related: [[setup-api-keys]], [[troubleshoot-reporting-problems]].
