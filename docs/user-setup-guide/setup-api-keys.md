---
type: SYSTEM
title: Where to put API keys in Localist (web search, news, GitHub, OpenRouter)
description: How to add API keys to Localist. Web search needs a LangSearch key, news needs NewsAPI, the GitHub Watch Feed needs a GitHub token, OpenRouter needs its key. All go in Settings → Advanced → API Keys.
asks:
  - "where do I paste my API key"
  - "how do I add a LangSearch or Brave key"
  - "GitHub token or NewsAPI key setup"
  - "OpenRouter key"
tags: [localist, setup, api-keys, web-search, langsearch, brave, newsapi, github-token, openrouter]
created: 2026-12-09
updated: 2026-12-11
---

All keys go in **Settings → Advanced → API Keys**. Each field has a link to the page where you
create the key. Paste it and click **Save**. Saved keys show as "(configured)" and are never shown
again; leave a field blank to keep its current key. Keys are stored in the app's own `.env` file on
your Mac and never written to the logs.

| Field | What it's for |
|---|---|
| LANGSEARCH_API_KEY | Web search. The only key web search needs. |
| BRAVE_API_KEY | Web search through Brave instead of LangSearch (see below), and fresher stories in the chat's daily news brief. |
| NEWSAPI_API_KEY | The Daily News Brief and news questions. |
| GITHUB_TOKEN | The GitHub Watch Feed, higher GitHub rate limits, and knowing which repos are yours when you say "my repo" in chat. Use a **classic** token with **no scopes** selected: Localist only reads public data. |
| OPENROUTER_API_KEY | Choosing OpenRouter as the Runtime Backend. Checked with OpenRouter before it's saved. |

Hacker News and Wikipedia need no key.

## Using Brave instead of LangSearch

Web search uses one provider, LangSearch by default. A Brave key on its own isn't used for web search. To use
Brave, quit Localist, add the line `SEARCH_PROVIDER=brave` to
`~/Library/Application Support/Localist/.env`, and open Localist again.

## Ollama web search (optional)

If you add `OLLAMA_API_KEY=` with a key from your ollama.com account to that same `.env` file,
Ollama's web search is used as a fallback when a search comes back empty. It isn't in Settings.

Related: [[troubleshoot-web-search]], [[setup-choose-backend]], [[setup-where-files-live]].
