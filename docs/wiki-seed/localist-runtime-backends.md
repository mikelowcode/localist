---
type: SYSTEM
title: Which AI models Localist can use (Ollama, oMLX, OpenRouter)
description: Localist runs its chat model on Ollama (local or Ollama Cloud models), oMLX, or OpenRouter. You choose in Settings → General → Runtime Backend and can switch at any time without restarting. Ollama also offers hybrid local-to-cloud inference.
tags: [localist, runtime-backend, ollama, omlx, openrouter, hybrid-inference, models]
created: 2026-12-09
updated: 2026-12-24
---

## The three backends

- **Ollama** (`http://localhost:11434`): local models such as Gemma 4, and Ollama Cloud models
  (names ending in `-cloud`, for example `gemma4:31b-cloud`) through the same Ollama app. It can
  also provide embeddings and image descriptions.
- **oMLX** (`http://localhost:8000`): a local model server built for Apple Silicon. It can load an
  embedding model alongside the chat model, and a chat model that can see images also describes the
  photos you attach.
- **OpenRouter**: hosted chat models, including free ones (Nemotron 3 Ultra is chosen by default).
  It needs an API key in Settings → Advanced → API Keys. It is chat only: embeddings still run on
  your Mac through local Ollama, or fall back to keyword search while Ollama isn't running. Free
  models have daily request limits.

## Switching

Choosing a backend in Settings checks it's reachable, then switches live and saves the choice.
Each backend remembers its own chat model (Settings → General → Chat Model) and its own embedding
model. **A fresh install starts on oMLX**, so switch first if you use Ollama or OpenRouter.

## Hybrid inference (Ollama only)

Settings → General → **Hybrid Inference — Ollama** answers on a local model until a conversation
grows past a token cap (4,000 by default), then moves that conversation to an Ollama Cloud model.
New chats start local again. If the cloud model fails, Localist retries locally. Each reply shows
⌂ (local) or ☁ (cloud) with the model name.

## Keep model loaded (Ollama)

Under Settings → General → Chat Model, **Keep model loaded** sets how long Ollama keeps the chat
model in memory after your last message, from 1 minute to always. It's off by default, which leaves
Ollama's own default of 5 minutes.

Related: [[localist-document-retrieval]], [[localist-privacy-and-data]], [[localist-overview]].
