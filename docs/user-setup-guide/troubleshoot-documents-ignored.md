---
type: SYSTEM
title: "Troubleshooting: my files are missing from Localist's answers (no source chips)"
description: A checklist for when a reply ignores a file you added and shows no source chips. The file may not be searchable yet, the wording may not match, or embeddings may be off. Pinning the page always works.
asks:
  - "Localist ignores my files"
  - "it doesn't use my notes"
  - "no sources under the answer"
  - "why can't it find my document"
tags: [localist, troubleshooting, documents, rag, embeddings, wiki, raw, pin]
created: 2026-12-09
updated: 2026-12-09
---

When Localist answers from your documents, the reply shows the route "P4 · Vault" and source chips
naming the files used. If those are missing, work through this list.

## 1. Is the file searchable?

- Wiki pages and `.md`/`.txt` files in Raw are searched.
- **PDFs and images in Raw are not**, until you ingest them into a wiki page (Files → open the file
  → **Ingest to wiki**). See [[setup-adding-documents]].
- A file copied in with Finder is picked up the next time Localist starts.
- Your user profile (`wiki/users/`) and persona are never used as sources, by design.

## 2. Is an embedding model set?

Without one, search is by keyword only, and a question worded differently from the document can
miss it. Set one in **Settings → General → Embedding & Memory**, then click **Re-embed Memory**. A
badge such as "Document embeddings out of date" means the re-embed hasn't run. See
[[setup-embeddings]].

## 3. Does the question match the document's opening?

Search compares your question with the start of each document: its title, description and first
paragraph. Use the words the document uses, or name it. Give your own pages a clear title and first
line.

## 4. Was it treated as a web question?

Questions that sound like news or current events go to web search first ("P3 · Web search"). Say
which document you mean, for example "according to my notes on …".

## 5. Pin it

**Pin a wiki page** in the chat puts the whole page into the prompt, so it's used however you
phrase the question.

At most 3 documents are used per answer, and long ones are trimmed.

Related: [[setup-embeddings]], [[setup-adding-documents]].
