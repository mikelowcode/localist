---
type: SYSTEM
title: The Localist concept graph (links between wiki pages)
description: What Localist's concept graph is for. It records the links between your wiki pages, adds related pages to answers, and answers questions like "what links to this page?".
tags: [localist, concept-graph, graph-retrieval, wiki-links]
created: 2026-12-09
updated: 2026-12-09
---

## What it is

A set of nodes (one per wiki page, plus memories linked to pages) and edges (the `[[page-name]]`
links between pages), stored in SQLite. It's rebuilt from the wiki folder at every startup and
after every wiki write.

## How Localist uses it

- **Related pages:** when the best document for a question is a wiki page with links, the names of
  up to 5 pages that link to it and 5 pages it links to are added to the prompt. That tells the
  model what else is relevant.
- **Questions about links** (route P3): "what links to <page>?", "what does <page> link to?" and
  similar are answered directly from the graph, without a document search.
- **Finding a page by name:** when you ask to update a page, the graph's list of pages is used to
  work out which page you mean.
- **Related memories:** a memory that mostly spells out a wiki page's name is linked to that page.
  When that memory is recalled for a question, other memories linked to the same page come with
  it. These links are redone at every rebuild, so they follow page changes.

Raw files and Localist's built-in docs aren't part of the graph.

Related: [[localist-wiki-ingestion]], [[localist-document-retrieval]], [[localist-planner-routing]].
