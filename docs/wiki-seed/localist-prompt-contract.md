---
type: SYSTEM
title: How Localist builds the prompt (the prompt contract and its slots)
description: How Localist assembles the prompt it sends to the chat model. A fixed order of labelled slots, each with its own size limit, with the unchanging parts first so the model server can reuse its cache.
tags: [localist, prompt, prompt-contract, slots, kv-cache]
created: 2026-12-09
updated: 2026-12-23
---

## System message

A one-line identity ("You are Localist, a local research assistant…", using your assistant name),
then the persona from `wiki/persona.md`, up to 1,200 tokens. It's the same on every turn, so
Ollama and oMLX can reuse the cached work for it instead of reprocessing it.

On first launch, Localist writes a default `persona.md` into a wiki that has none. Edit it freely:
it's never overwritten. Delete it and Localist runs without one; it isn't written again.

## Conversation history

Earlier turns of this conversation come next, each as its own chat message (your question, then
Localist's answer as plain text), oldest first and sized to the model's context. They don't change
once sent, so on the next turn the model server reuses its cached work for all of them and reads
only the newest exchange and the new message below. Ollama, oMLX and OpenRouter all take history
this way.

## User message, in order

1. `[CURRENT DATETIME]`
2. `[SESSION FILES]`: files attached or pinned to the chat (up to 4,000 tokens each, 20,000 in total)
3. `[EPISODIC MEMORY]` (150 tokens), headed as background notes about you from past sessions, and
   `[USER PROFILE]` lines (100 tokens)
4. `[CONTEXT]`: up to 3 document excerpts (800 tokens)
5. Related wiki pages from the concept graph (500 characters)
6. `[TOOL RESULTS]` (1,500 tokens) and `[TOOL FAILED]` notes
7. `[GRAPH RESULT]`, for questions about links between pages
8. `[WORKING STATE]`: the current project and files in play (100 tokens)
9. `[WORKING MEMORY]`: the same history as text, only for a model server that can't take it as
   chat messages. Each line is `[user]: …` or `[assistant]: …`, newest last
10. `[FOLLOW-UP]`: only when your message points back ("the second one", "that story") and
    nothing was fetched for it. It tells the model you mean its most recent answer, not the
    memory notes
11. `[INSTRUCTION]`: your message

Empty slots are left out. Because every slot has its own budget, a long tool result or file can't
push your question out of the prompt. The route decides which slots get filled: P4 fills
`[CONTEXT]`, P3 fills `[TOOL RESULTS]`, and personal questions fill `[EPISODIC MEMORY]`.

Related: [[localist-request-flow]], [[localist-document-retrieval]], [[localist-episodic-memory]].
