---
type: SYSTEM
title: Localist release history (what's new in each version)
description: What changed in each Localist release, newest first, from v0.2.2 back to v0.1.3. The built-in docs describe the latest version.
tags: [localist, releases, changelog, whats-new, versions]
created: 2026-12-09
updated: 2026-12-24
---

- **v0.2.2:** with oMLX as the backend, your oMLX chat model describes the images you attach. Ollama
  is no longer started for them, which could leave too little memory for the chat model to answer.
  If your Mac does run short of memory, Localist says so and what to do.
  Switching backend now unloads the old one's models once it has finished any reply in progress.
- **v0.2.1:** a **calendar** in the sidebar. Save reminders and important dates there, or in chat
  ("remind me to call the dentist on Friday at 3pm"), with Undo. They can repeat weekly, monthly or
  yearly ("every Monday"), and `/calendar` lists what's coming.
  Each one is also remembered until its day has passed. A timed reminder shows a bar when it's due.
  A new install starts with a default persona (`wiki/persona.md`).
- **v0.2.0:** ask for the **daily news brief** in chat: about 16 stories from several sources at
  once (US, world, your state, your saved topics and Hacker News), each with its age, using the
  Daily News Brief settings. Local news is now statewide, chosen from a list. "Top US stories" shows
  up to 8 stories. 2 or 3 buttons under every reply suggest follow-ups, from the results and from
  the model, each checked to do what it says (Settings → General → Suggested follow-ups), and a new
  chat starts with some. Click to send, or press Tab in the empty chat box to fill in the first one.
  The brief's section headings are blue.
- **v0.1.12:** follow-up questions work on the local model: it keeps up to 4,000 tokens of the
  chat instead of about 300. "Tell me more about the second one", "that story" and "tell me more
  about X" open the item Localist just showed. Replies no longer claim a search that didn't run.
  "Summarize the README" and "its repo" use the repo mentioned most recently, including one a story
  linked to. Hacker News results show the discussion link, and a request for the discussion finds
  the submission people commented on. Links lose tracking tags like `?utm=hn`. Follow-ups on the
  local model are faster: earlier messages go to the model as separate, unchanging chat messages, so
  the model server reuses its work on them instead of re-reading the whole chat every turn.
- **v0.1.11:** top headlines and news from an outlet you name ("What is CNBC reporting about
  Nvidia?"). Searches send the subject, not the whole sentence. "That article" or "the skillworld
  repo" uses what an earlier reply found. Unrelated results are dropped rather than passed off as
  the answer. READMEs and named files are read from GitHub in chat, and repo questions such as "How
  many stars does it have?" use the repo already named. Replies no longer promise fetches the
  tools can't make.
- **v0.1.10:** questions about Localist are answered from built-in docs that ship inside the app.
  `/help` shows the setup guide and `/docs` shows the pages on how Localist works, even with no
  model running. Every `/help` or `/docs` command, page link and 📘 source chip in a reply can be
  clicked to open the page. The profile can be any `.md`
  file in `wiki/users/`. Clearer Brave Search hint. A page with a broken header no longer blocks
  document answers. GitHub requests in plain words search for the right thing, a typed
  `owner/repo` is used directly, and a repo named once is remembered for the rest of the chat.
- **v0.1.9:** image understanding for attached photos (Apple Vision plus a vision model's
  description). Attached images and PDFs stay in the conversation, shown inline. "List the files in
  my wiki" and `/files`. The app download shrank from 189 MB to about 82 MB. Hacker News **Tell me
  more** reads the right story, and the Files sidebar loads on a cold start.
- **v0.1.8:** Wikipedia lookup and `/wikipedia`. `/research` works for any question. Route labels
  for slash commands. Settings split into General and Advanced.
- **v0.1.7:** Hybrid inference for Ollama (local model, then a cloud model past a token cap). **Keep
  model loaded**. A longer persona limit so oMLX can cache it. Fewer Ollama Cloud web fetches.
- **v0.1.6:** OpenRouter as a chat backend. GitHub token in Settings, and API keys work without a
  restart. Embeddings stay local with a hosted chat model. Garbled or empty replies are retried.
  Log files in `~/Library/Logs/Localist`.
- **v0.1.5:** document matching and user-profile matching tuned per embedding model. Web-search
  detection by keyword scoring. Duplicate documents counted once. Better page fetching.
- **v0.1.4:** an embedding model per backend, vectors kept per model, memory recall tuned per
  model.
- **v0.1.3:** Settings waits for the backend at launch, and chat history is re-embedded with
  everything else.
- **Before v0.1.3:** the MCP tool server, concept graph, Ollama backend, wiki edit review,
  episodic memory, charts, the research loop, local OCR, Compose Mode and the Mac app.

The full changelog is CHANGELOG.md in the Localist repository on GitHub.

Related: [[localist-overview]].
