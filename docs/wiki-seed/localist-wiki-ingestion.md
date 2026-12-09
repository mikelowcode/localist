---
type: SYSTEM
title: How documents become wiki pages in Localist (ingesting raw files)
description: How Localist turns your documents into wiki pages. Upload a file to the raw folder and click Ingest, and the WikiAgent writes a structured wiki page. It can also propose edits to existing pages for you to review.
tags: [localist, wiki, ingest, raw-folder, wikiagent, okf]
created: 2026-12-09
updated: 2026-12-09
---

## The folders

`raw/` holds your source documents (`.md`, `.txt`, PDFs and images). `wiki/` holds the structured
pages Localist writes. `generated_files/` holds files saved from chats.

## Ingesting a document

- In the Files sidebar, use **Upload file**, then click **Ingest into the wiki** on the file. Or
  attach a file in chat and click **Ingest into wiki**. Or ask "ingest <file>" or "add to
  wiki".
- The WikiAgent reads the document (PDFs and images go through local OCR first) and writes a page.
  Each page has front matter (type CONCEPT, RESEARCH_NOTE or SYSTEM, plus title, description, tags
  and dates), a summary, details and links to related pages.
- After each write, `index.md` (every page, by type) and `logs.md` (a dated changelog) are
  regenerated, the page is indexed for search, and the concept graph is rebuilt.

## Editing pages

"Update page <name> …" (or "revise page", "modify page"), or any edit request with a page pinned
to the chat, makes the WikiAgent propose a change as a diff in the chat, for you to review and
apply. Before a change is written, the old version is kept in `wiki/.snapshots/` for 30 days.
Pages you edit by hand are picked up at the next start.

Related: [[localist-document-retrieval]], [[localist-graph-retrieval]],
[[localist-attachments-and-images]].
