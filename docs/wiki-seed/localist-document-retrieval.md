---
type: SYSTEM
title: How Localist searches your documents (document search, RAG, BM25), and where embeddings run
description: How Localist searches your documents (how document search works) and uses embeddings. Pages are ranked by keyword scoring (BM25) and, with an optional embedding model that always runs on your Mac, by vector similarity. Up to 3 documents go into the prompt.
tags: [localist, rag, document-search, embeddings, bm25, retrieval]
created: 2026-12-09
updated: 2026-12-09
---

## What is searched

Every page in your wiki folder, and every `.md` or `.txt` file in your raw folder. PDFs and images
in raw are searchable only after you ingest them into a wiki page. Localist's built-in docs are
searched too. Your persona and user profile are never returned as sources.

## How

1. BM25 keyword scoring ranks every document.
2. With an embedding model, the top candidates are re-ranked by how similar your question is to the
   opening of each document (its first 500 characters).
3. Documents with identical content count once.
4. A document ranked by embeddings is used only if it clears the relevance cutoff for your
   embedding model. The cutoff is calibrated automatically when a model becomes active.
5. Up to 3 documents go into the prompt, trimmed to about 3,200 characters in total.

## Embeddings

Embeddings are optional and always computed on your Mac, by an Ollama or oMLX embedding model (for
example EmbeddingGemma). Each backend keeps its own, chosen in Settings → General → Embedding &
Memory. Without one, search is keyword-only. After you switch models, **Re-embed Memory** fills in
what the new model is missing. Vectors from models you've used before are kept.

## When documents are used

On P4 · Vault routes (see [[localist-planner-routing]]), and as a fallback when a web search fails.
The documents used show as source chips under the reply. The index is updated at startup and
whenever a page is written. Files deleted outside the app drop out at the next start.

Related: [[localist-wiki-ingestion]], [[localist-graph-retrieval]], [[localist-prompt-contract]].
