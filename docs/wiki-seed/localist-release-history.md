---
type: SYSTEM
title: Localist release history (what's new in each version)
description: What changed in each Localist release, newest first, from v0.1.10 back to v0.1.3. The built-in docs describe the latest version.
tags: [localist, releases, changelog, whats-new, versions]
created: 2026-12-09
updated: 2026-12-11
---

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
