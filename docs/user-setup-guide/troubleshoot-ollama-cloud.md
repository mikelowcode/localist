---
type: SYSTEM
title: An Ollama Cloud model keeps failing in Localist (-cloud models, sign-in, hybrid inference)
description: What to check when an Ollama Cloud model (a name ending in -cloud) fails or isn't available in Localist. Sign in to Ollama, make sure Ollama lists the model, check your plan's usage limits, or let hybrid inference fall back to a local model.
asks:
  - "cloud model fails"
  - "gemma4:31b-cloud error"
  - "Ollama Cloud sign in"
  - "hit my Ollama usage limit"
tags: [localist, troubleshooting, ollama-cloud, cloud-models, sign-in, hybrid-inference]
created: 2026-12-09
updated: 2026-12-09
---

Ollama Cloud models (names ending in `-cloud`, such as `gemma4:31b-cloud`) run on Ollama's servers
but reach Localist through the Ollama app on your Mac. Localist never handles your Ollama
password; the Ollama app does.

## 1. Is Ollama signed in?

Cloud models need an ollama.com account. Sign in from the Ollama app, or in Terminal with
`ollama signin`. Without it, every request to a cloud model fails.

## 2. Does Ollama list the model?

Localist can only use models Ollama lists. If the banner says the chat model "isn't available", add
it in Terminal with `ollama pull <name>-cloud`, then pick it in **Settings → General → Chat
Model**.

## 3. Have you hit a usage limit?

Ollama Cloud use counts against your Ollama plan. Once you're over its limit, requests fail until
it resets. Check your usage on ollama.com. With Hybrid Inference, a long conversation sends up to
about 60,000 tokens of history per reply, which uses your allowance faster.

## 4. Is Ollama itself running?

Cloud models still need the Ollama app open. See [[troubleshoot-runtime-unreachable]].

## A safety net

With **Settings → General → Hybrid Inference — Ollama** on, a reply whose cloud model fails is
retried on your local model and marked as answered locally. Or switch to a local model, or to
OpenRouter.

`backend.log` in `~/Library/Logs/Localist/` records the error Ollama returned.

Related: [[setup-choose-backend]], [[troubleshoot-slow-or-memory]].
