---
type: SYSTEM
title: How the Localist Planner decides how to handle your message (routing priorities P0 to P6, slash commands)
description: How Localist decides what to do with each question. A fixed, priority-ordered list of rules (P0 to P6, starting with slash commands like /research) that never calls a model. The first rule that matches wins, and the reply's label names it, like "P4 · Vault". The slash commands are /research, /wikipedia, /files, /calendar, /chart, /help and /docs.
tags: [localist, planner, routing, priorities, slash-commands]
created: 2026-12-09
updated: 2026-12-23
---

Routing is deterministic: the same message always takes the same route. The rules are checked in
this order, and the first match wins.

- **P0, slash commands:** `/research` (several rounds of web research), `/wikipedia <topic>`,
  `/files` (lists your wiki, raw and generated files), `/calendar` (what's coming up), `/chart` (draws a chart; source
  version only), `/help` (shows the setup guide) and `/docs` (shows these pages about how
  Localist works). `/help` and `/docs` need no model at all. In a reply, each `/help` or `/docs`
  command is a link: click it to open the page.
- **Questions about Localist itself** are answered from its built-in docs, never the web
  (**P4 · Localist docs**). With no model reachable, the reply shows the best setup guide page
  (**Setup guide · no model**).
- **P1, wiki work:** ingest a document into the wiki ("ingest …", "add to wiki", or an Ingest
  button), or edit a page ("update page <name> …"), or the page pinned to the chat. The WikiAgent
  handles these.
- **P2 · Calendar:** "remind me to … on Friday", "save the date", "what's on my calendar?", and
  "remember that …" with a date to come. Saved and answered in code. See [[localist-calendar]].
- **P2, memory commands:** "remember that…", "my preference is…", "that's wrong", "forget that".
  **P2 · Files:** "list the files in my wiki", "what's in my
  raw folder".
- **P3, tools,** in this order: questions about links between wiki pages ("what links to X");
  Hacker News; news ("news", "headlines"); GitHub releases and repos; Wikipedia when you name it;
  then web search for current things ("latest", "current price", a specific date, "look up …"),
  file reads and writes, a pasted link, or a chart request.
- **P3b:** factual questions ("who founded…", "when did…") search the web only if none of your
  documents is a good match.
- **P4 · Vault:** answer from your documents, when you say "check the wiki" or "vault", or when
  a document scores above your embedding model's relevance cutoff.
- **P5 · Episodic:** personal questions ("do you remember…") bring in your memories.
- **P6 · Inference:** otherwise, the model answers from its own knowledge and recent turns.

Wording matters: "look up …" forces a web search; "check the wiki" forces document retrieval.
**"Daily news brief"** gets the pooled brief: several sources, in sections, using the settings in
Settings → Advanced → Daily News Brief. "Tell me more about the second one", "the first Hacker News
story" or "tell me more about" plus a headline open an item Localist showed you. The buttons under
a reply are checked against these same rules, so each one reaches the tool it names.

Related: [[localist-request-flow]], [[localist-document-retrieval]], [[localist-tools]].
