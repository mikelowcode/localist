---
type: SYSTEM
title: What stays on your Mac and what leaves it when you use Localist
description: Localist's privacy model. Your data stays on your Mac. Only searches, fetched links and requests to online services go out, plus your conversation when you choose a cloud chat model.
tags: [localist, privacy, data, local-first, cloud-models]
created: 2026-12-09
updated: 2026-12-24
---

## Always on your Mac

Your chats, memories, user profile, wiki and raw documents, attachments, settings and API keys, and
the database that holds them. Embeddings are always computed on your Mac by local Ollama or oMLX,
even when chat runs on OpenRouter. With no embedding model, search is keyword-only and entirely
local.

## What tools send, and when

A tool goes online only when a route calls for it, and sends only what that call needs.

- **Web search** (Brave or LangSearch) and **page fetching:** the search query or the link. If
  you've saved an Ollama API key, Ollama's web search and fetch are used as a fallback.
- **News** (NewsAPI) and the **Daily News Brief:** the search terms, your country, state (or region) and
  topics. In chat, the brief also sends these to Brave News if you've saved a Brave key.
- **GitHub, Hacker News and Wikipedia:** read-only public data, requested by the query or title.
  With a GitHub token saved, Localist also asks GitHub once for your username, to know which
  repos are yours when you say "my repo".

## The chat model

With a local Ollama or oMLX model, nothing you ask leaves your Mac. Your conversation, including
the memories, document excerpts and search results added to the prompt, goes out only with a cloud
model: an Ollama Cloud model (its name ends in `-cloud`, including the cloud half of Hybrid
Inference) or OpenRouter. Providers of free OpenRouter models may use prompts for training.

## Images

Images are analysed on your Mac by Apple Vision. With oMLX as your backend, descriptions are always
written on your Mac too. With Ollama or OpenRouter they use a local model unless you pick a `-cloud`
model under Image Understanding.

## Deleting

Deleting a conversation deletes its messages and attachments. Data Retention can expire chat
history after 7, 30 or 90 days, and memories on a separate schedule. By default nothing expires,
except that a calendar reminder's memory expires at the end of its day. Calendar entries are
stored in the same database on your Mac.

Related: [[localist-desktop-app]], [[localist-runtime-backends]], [[localist-design-philosophy]].
