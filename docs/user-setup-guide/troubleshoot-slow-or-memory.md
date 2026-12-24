---
type: SYSTEM
title: Localist is slow or uses a lot of memory (model size, Keep model loaded, hybrid inference)
description: What to change when Localist replies slowly or your Mac runs short of memory. Use a smaller chat model, set how long Ollama keeps the model loaded, or let long chats move to an Ollama Cloud model with hybrid inference.
asks:
  - "Localist is slow"
  - "my Mac runs out of memory"
  - "replies take too long"
  - "make it faster"
  - "your Mac is short of free memory"
tags: [localist, troubleshooting, performance, memory, keep-alive, hybrid-inference, model-size]
created: 2026-12-09
updated: 2026-12-24
---

Almost all of Localist's time and memory goes to the AI model, which runs in Ollama or oMLX, not in
Localist itself.

## "Your Mac is short of free memory"

oMLX checks free memory before it answers, and stops when there isn't enough, to keep your Mac
stable. Localist then shows this message in place of a reply. Your message was fine. Wait a minute
and send it again, close apps you aren't using (including Ollama, if it has a model loaded), or start
a new conversation: a long one needs more memory. If it keeps happening, use a smaller model.

## Use a smaller model

A smaller chat model (for example a 4B or 12B model instead of a 27B or 31B one) is faster and uses
far less memory. Download it in Ollama or load it in oMLX, then pick it in **Settings → General →
Chat Model**. Or use a cloud model (an Ollama Cloud model or OpenRouter), which uses no memory on
your Mac.

## Choose how long the model stays loaded (Ollama)

**Settings → General → Chat Model → Keep model loaded** sets how long Ollama keeps the model in
memory after your last message: 1 minute to Always. A short time frees memory sooner, but the next
reply is slower while the model loads again. **Off** leaves Ollama's own default of 5 minutes.

Switching backend also frees memory: once the old one has finished any reply in progress, Localist
unloads the models it had been using there. Models other apps loaded aren't touched.

## Let long chats move to the cloud (Ollama)

Long conversations get slower on a local model. **Settings → General → Hybrid Inference — Ollama**
answers on a local model until a conversation passes **Move to cloud after** (4,000 tokens by
default), then moves that conversation to an Ollama Cloud model. New chats start local again. It
needs an Ollama account (see [[troubleshoot-ollama-cloud]]).

## Other things that take time

- The first reply after starting loads the model.
- Image descriptions take a few seconds. With oMLX, your chat model writes them. With Ollama or
  OpenRouter, an Ollama vision model does, and it stays in memory for a minute afterwards.
  **Settings → General → Image Understanding → Off** skips them.
- Web searches, `/research` and ingesting files add time of their own.

Related: [[setup-choose-backend]], [[troubleshoot-ocr-images]].
