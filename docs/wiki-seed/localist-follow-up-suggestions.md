---
type: SYSTEM
title: How follow-up suggestion buttons work
description: The 2 or 3 buttons under each reply suggest what to ask next. Some come from the results Localist found, some from the model, and every one is checked so it does what it says. Settings → General → Suggested follow-ups chooses Smart, Simple or Off.
tags: [localist, follow-ups, suggestions, buttons, chat, settings]
created: 2026-12-21
updated: 2026-12-23
---

Under the latest reply, 2 or 3 buttons suggest what you're most likely to ask next. Click one to
send it. With the chat box empty, press **Tab** to put the first one in the box to edit, or **Esc**
to skip it.

**Where they come from.**

- **Built-in rules** turn the reply's results into buttons: "Tell me more about <story>" for a story
  the reply didn't read, "Summarize the comments on <story>" for Hacker News, "Summarize the README
  of owner/repo" after a release, or "Do a web search for <headline>" after one article.
- **The model** that answered then suggests 3 more, in one short extra call (about half a second on
  a cloud model, one to two seconds on a local one). The buttons can change once these arrive.

**The checks.** A suggestion becomes a button only if Localist can carry it out:

- A search or page to read has to name what it's about.
- Nothing that changes your memory, wiki or calendar, and nothing Localist can't do, like email.
- No near-repeats, and one button per story.
- A plain question is kept, to be answered from the conversation.
- No web-search buttons while no search key is set (they could only fail). Hacker News and
  Wikipedia buttons need no key, so they stay. To add a key: `/help setup-api-keys`.

When the rules found a button, at least one of theirs keeps its place.

**Daily news brief.** It's the first button in a new chat. Later it's offered only after a broad
news reply, and then last. See [[localist-daily-news-brief]].

**Settings → General → Suggested follow-ups:**

- **Smart** (the default): rules and the model.
- **Simple:** rules only, with no extra model call. Plain answers get no buttons.
- **Off:** no buttons under replies. A new chat's starter buttons stay.

No buttons follow `/help`, `/docs`, memory commands, file edits or errors.

Related: [[localist-user-interface]], [[localist-planner-routing]].
