---
type: SYSTEM
title: How to add your own documents so Localist can answer from them (upload, raw, wiki, ingest)
description: How to give Localist your own documents. Upload files in the Files tab into the Raw folder; text files are searchable at once, and PDFs and images become searchable when you ingest them into a wiki page.
asks:
  - "how do I upload a file"
  - "how do I add PDFs or notes"
  - "how do I ingest a document into the wiki"
  - "import my documents"
tags: [localist, setup, documents, upload, raw, wiki, ingest]
created: 2026-12-09
updated: 2026-12-09
---

Localist keeps your documents in two folders: **Raw** (files as you added them) and **Wiki**
(structured pages written by Localist). Both are searched when you ask about them.

## Add a file

In the sidebar, open **Files** and click **Upload file**. It goes into Raw. You can upload `.md`,
`.txt`, `.pdf`, `.png`, `.jpg`, `.jpeg`, `.webp` and `.heic` files.

- **`.md` and `.txt` files** are searchable straight away.
- **PDFs and images** aren't searchable until you ingest them.

You can also copy `.md` or `.txt` files into `~/Library/Application Support/Localist/raw/` in
Finder; they're picked up the next time Localist starts.

## Ingest into the wiki

Open a file in the Files tab and click **Ingest to wiki**. For a file attached in chat, click
its **Ingest into wiki** button. Localist reads the file (using on-device text recognition for PDFs and images),
writes a structured wiki page from it, and indexes that page. Ingesting uses the chat model, so it
takes a moment.

## Use them

Ask about the content. When Localist answers from your documents, the reply shows the route
"P4 · Vault" and source chips naming the files used. To make sure a particular page is used, click
**Pin a wiki page** in the chat; the whole page then goes into the prompt.

## Removing

Delete files from the Files tab, which also removes them from search. Files you delete in Finder
drop out of search the next time Localist starts.

Related: [[troubleshoot-documents-ignored]], [[setup-embeddings]], [[setup-where-files-live]].
