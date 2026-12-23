---
type: SYSTEM
title: How Localist remembers you between conversations (episodic memory)
description: How Localist remembers things about you across conversations. Short typed facts (episodic memories) are taken from your chats, stored on your Mac, recalled when relevant, and listed in the Memory tab.
tags: [localist, episodic-memory, memory, remember, user-profile]
created: 2026-12-09
updated: 2026-12-23
---

An episodic memory is one short fact, not a transcript. Its type is a preference, correction,
decision, workflow, project fact, completed task, naming rule or reminder, and it carries a
confidence and its source.

## How memories are made

- **When you ask:** "remember that…", "my preference is…", "that's wrong, …" and "forget that"
  are memory commands (route P2), handled before the reply.
- **On their own:** after every exchange, the model may pick out one durable fact and save it
  straight away. Turning **Episodic write-approval** on (Settings → General; off by default) makes
  these wait in the Memory tab for you to approve or reject instead.
- A new fact on the same subject **supersedes** the old one rather than duplicating it, and
  "forget that" retracts it. Writes that look like prompt injection, or that contain strings
  shaped like API keys, are refused.

- **From the calendar:** every reminder or important date is also a memory, until the end of its
  day (weekly, monthly and yearly ones never expire). Then it's listed as **Expired** and no longer recalled. See
  [[localist-calendar]].

## How they're used

When a question is personal, or a memory matches it closely enough, the best few memories are added
to the prompt. "Closely enough" is a cutoff that is calibrated for your embedding model. With no
embedding model, matching uses keywords.

## Your user profile

Separately from memories, you can keep a hand-written profile in the wiki's `users/` folder. Only
the lines that match your question are added to the prompt, never the whole file.

## Where to see and manage them

The **Memory** tab lists your active memories. `wiki/MEMORY.md` is a generated snapshot that
shouldn't be edited by hand. By default memories never expire; Settings → General → Data Retention
has a separate setting for them.

Related: [[localist-prompt-contract]], [[localist-privacy-and-data]], [[localist-user-interface]].
