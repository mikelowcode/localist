---
type: SYSTEM
title: Localist can't reach Ollama or oMLX, or the chat model isn't available
description: What to do when Localist says "Can't reach Ollama", "Can't reach oMLX", or that the chat model isn't available or no chat model is loaded. Start the model server, download or pick the chat model, or switch backends.
asks:
  - "nothing works after installing"
  - "Localist can't reach the model"
  - "the chat just shows an error"
  - "Ollama or oMLX not found"
  - "no chat model is loaded"
tags: [localist, troubleshooting, ollama, omlx, runtime-backend, chat-model, connection]
created: 2026-12-09
updated: 2026-12-09
---

A banner above the chat says what's wrong, and the status chip at the top turns yellow or red. The
banner clears on its own within about 15 seconds of the problem being fixed, or click **Check
again**. Type `/help` in the chat for the setup guide; it works without a model.

## "Can't reach Ollama at http://localhost:11434" (or oMLX at http://localhost:8000)

The model server isn't running. Open the Ollama app, or start the oMLX server. If you meant to use
a different backend (a fresh install starts on oMLX), change it in **Settings → General → Runtime
Backend**.

## "… is running, but no chat model is loaded" / "the chat model … isn't available"

The server is up, but it doesn't have the model Localist is set to use. The banner lists the
models it does have.

- Ollama: download the model (in Terminal: `ollama pull <model name>`), or pick an available one
  in **Settings → General → Chat Model**.
- oMLX: load a chat model in oMLX, then pick it under **Chat Model**.

## "Can't reach the Localist backend."

Localist's own server isn't answering. Quit and reopen Localist. If it keeps happening, look at
`backend.log` and `app.log` (see [[troubleshoot-reporting-problems]]).

## Don't change Backend Connection

**Settings → Advanced → Backend Connection** is the address of Localist's own server, not of
Ollama or oMLX. Leave it alone unless you know the server runs elsewhere.

## Still stuck

Hover over the status chip at the top of the chat to see the backend's state.
`backend.log` in `~/Library/Logs/Localist/` records each failed check with the reason.

Related: [[setup-choose-backend]], [[troubleshoot-ollama-cloud]], [[setup-where-files-live]].
