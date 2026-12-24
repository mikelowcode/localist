---
type: SYSTEM
title: Which runtime backend to choose when setting up Localist (Ollama, oMLX or OpenRouter)
description: Choosing where Localist's AI model runs when you set it up. Ollama for local models and Ollama Cloud models, oMLX for local models on Apple Silicon, or OpenRouter for hosted models with an API key. Set in Settings → General → Runtime Backend.
asks:
  - "how do I get started with Localist"
  - "I just installed Localist, what now"
  - "how do I connect Ollama"
  - "how do I use OpenRouter"
  - "which model should I use"
  - "set up oMLX"
tags: [localist, setup, runtime-backend, ollama, omlx, openrouter, chat-model]
created: 2026-12-09
updated: 2026-12-24
---

Localist doesn't include an AI model. It uses one of three backends, chosen in **Settings →
General → Runtime Backend**. You can switch at any time without restarting.

## Ollama (most people start here)

Install Ollama from ollama.com, open it, and download a chat model (for example Gemma 4). Choose
**Ollama**, then pick the model under **Chat Model**. Everything runs on your Mac. Ollama can also
run Ollama Cloud models (names ending in `-cloud`) after you sign in to Ollama, and it can provide
embeddings and image descriptions. Localist expects it at `http://localhost:11434`.

## oMLX

A local model server built for Apple Silicon. Install oMLX, start its server, and load a chat model.
Choose **oMLX**, then pick the model under **Chat Model**. Localist expects it at
`http://localhost:8000`. A chat model that can see images (such as Gemma 4) also describes the photos
you attach. **A fresh install starts on oMLX**, so if you use something else, switch
first.

## OpenRouter

Hosted models, including free ones; nothing to install. Create a key on openrouter.ai and paste it
into **Settings → Advanced → API Keys** (OPENROUTER_API_KEY). Then choose **OpenRouter**; a free
model is selected for you. Free models have daily request limits, and providers of free models may
use your prompts for training. It's chat only: for embeddings, keep Ollama running.

## Which one?

Want privacy and no accounts: Ollama or oMLX with a local model. A Mac with little memory: a
smaller local model, Ollama Cloud, or OpenRouter. Switching checks the backend is reachable first,
and each backend remembers its own chat model.

Related: [[setup-embeddings]], [[troubleshoot-runtime-unreachable]], [[troubleshoot-slow-or-memory]].
