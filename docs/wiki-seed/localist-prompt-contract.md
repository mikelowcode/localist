---
type: SYSTEM
title: How Localist builds the prompt (the prompt contract and its slots)
description: How Localist assembles the prompt it sends to the chat model. A fixed order of labelled slots, each with its own size limit, with the unchanging parts first so the model server can reuse its cache.
tags: [localist, prompt, prompt-contract, slots, kv-cache]
created: 2026-12-09
updated: 2026-12-09
---

## System message

A one-line identity ("You are Localist, a local research assistant…", using your assistant name),
then the persona from `wiki/persona.md`, up to 1,200 tokens. It's the same on every turn, so
Ollama and oMLX can reuse the cached work for it instead of reprocessing it.

## User message, in order

1. `[CURRENT DATETIME]`
2. `[SESSION FILES]`: files attached or pinned to the chat (up to 4,000 tokens each, 20,000 in total)
3. `[EPISODIC MEMORY]` (150 tokens) and `[USER PROFILE]` lines (100 tokens)
4. `[CONTEXT]`: up to 3 document excerpts (800 tokens)
5. Related wiki pages from the concept graph (500 characters)
6. `[TOOL RESULTS]` (1,500 tokens) and `[TOOL FAILED]` notes
7. `[GRAPH RESULT]`, for questions about links between pages
8. `[WORKING STATE]`: the current project and files in play (100 tokens)
9. `[WORKING MEMORY]`: recent turns of this conversation, sized to the model's context
10. `[INSTRUCTION]`: your message

Empty slots are left out. Because every slot has its own budget, a long tool result or file can't
push your question out of the prompt. The route decides which slots get filled: P4 fills
`[CONTEXT]`, P3 fills `[TOOL RESULTS]`, and personal questions fill `[EPISODIC MEMORY]`.

Related: [[localist-request-flow]], [[localist-document-retrieval]], [[localist-episodic-memory]].
