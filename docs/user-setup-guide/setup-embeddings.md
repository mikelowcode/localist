---
type: SYSTEM
title: How to set up embeddings in Localist (embedding model, Re-embed Memory)
description: How to turn on embeddings so Localist searches documents, chat history and memories by meaning. Download an embedding model such as EmbeddingGemma in Ollama, pick it in Settings → General → Embedding & Memory, then Re-embed Memory.
asks:
  - "how do I turn on embeddings"
  - "which embedding model should I use"
  - "what does Re-embed Memory do"
  - "search by meaning"
tags: [localist, setup, embeddings, embedding-model, embeddinggemma, re-embed]
created: 2026-12-09
updated: 2026-12-09
---

Embeddings are optional. Without them, Localist searches your documents, chat history and
memories by keyword, which works but misses questions phrased differently from the text. With an
embedding model it also searches by meaning. Embeddings always run on your Mac.

## Set it up

1. **Get an embedding model.** In Ollama, download one such as `embeddinggemma` (in Terminal:
   `ollama pull embeddinggemma`). On oMLX, load an embedding model alongside the chat model.
2. **Pick it** in **Settings → General → Embedding & Memory**. Embedding models are listed first.
   **None — keyword-only fallback** turns embeddings off.
3. **Click Re-embed Memory** in the same card. It embeds everything the new model hasn't embedded
   yet. Until then, documents and chat history are searched by keyword; a badge such as "Document
   embeddings out of date" says so.

Localist calibrates the new model's relevance cutoffs automatically when it becomes active. The
badge on the card shows how reliably the model decides when to search memory; hover for details.

## Good to know

- Each backend remembers its own embedding model. Going back to a model you've used before is
  instant, because its vectors are kept.
- On OpenRouter, embeddings come from local Ollama. If Ollama isn't running, Localist shows
  "Memory search is limited" and uses keyword search until it starts.
- Running Re-embed Memory again redoes only what failed.

Related: [[troubleshoot-documents-ignored]], [[setup-choose-backend]], [[setup-adding-documents]].
