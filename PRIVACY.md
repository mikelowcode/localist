# Privacy

Localist Framework is local-first by design. This document is a plain-language
account of what stays on your machine, what can leave it, and what a fresh
clone of this repository actually contains.

## What never leaves your machine

The following are excluded from this repository wholesale (see `.gitignore`)
and are never committed, regardless of how the code evolves:

| Path | Contents | Why it's excluded |
|---|---|---|
| `backend/wiki/` | Persona, user profile, all ingested/generated wiki pages, `MEMORY.md`, `index.md`, `logs.md` | Your persona configuration and everything the assistant has learned about you |
| `backend/raw/` | Documents you've fed the assistant for ingestion | Your own source material — could be anything |
| `chat_uploads/` (any depth; in a source install, `backend/chat_uploads/`) | Images, PDFs and other files you attach to a chat | Your own photos and documents |
| `backend/generated_files/` | Files the assistant has written to disk (chart exports, saved chat turns, Compose Mode documents) | Generated from your conversations |
| `*.db`, `*.sqlite`, `*.sqlite3` | Episodic memory and the RAG corpus (SQLite, WAL mode) | Every fact the assistant has stored about you, and every document it has indexed |
| `backend/.env` | API keys, runtime backend selection | Secrets |
| `sessions-log.md` | Development session history | Internal changelog, not runtime data, but kept local by the same convention |

None of this has ever been committed to this repository. `.gitignore` has
excluded all of it from the start of the project, except `chat_uploads/`,
which was added in v0.1.9 (nothing from it had been committed before then).
A pre-commit check, `scripts/check_no_private_data.py`, refuses these paths
too. This document exists to make that boundary explicit, not to describe a
change in behavior.

### Files you attach to a chat

Since v0.1.9, an image or PDF you attach is kept with the conversation, so it
can be shown in your message when you come back to the chat. It stays on your
Mac, in `chat_uploads/`, and is deleted:

- when you delete the conversation;
- when the conversation's messages expire under **Settings → General → Data
  Retention**;
- when you remove it before sending, or, if it was attached but never sent,
  the next time Localist starts once it is more than a day old.

Localist also keeps a second copy of any attached file, under its own name,
so you can add it to your wiki. That copy is deleted when you remove the
attachment, or the next time Localist starts once it is more than a day old.
Messages from before v0.1.9 never kept their images.

## Where the desktop app keeps your data

The desktop app (`Localist.app`) keeps the same kinds of data as a source
install, in your user Library instead of the repository folder:

- `~/Library/Application Support/Localist/`: your wiki, documents, database,
  generated files, files you attach to a chat (`chat_uploads/`) and its own
  `.env` (including API keys)
- `~/Library/Logs/Localist/`: log files. These can include your questions and
  the pages Localist fetched, but never API keys. They stay on your Mac.

## What can leave your machine, and when

Localist only reaches the network when a tool call actually fires, and only
with the specific query, URL, or parameters that call needs — never your
wiki, memory, or raw documents wholesale:

- **`web_search`** (LangSearch or Brave) and **`fetch_url`** — the search
  query or the URL you asked it to fetch.
- **Ollama Cloud web search and fetch**: only if you save an Ollama API key.
  They are a fallback when the main search or page reader comes up empty, or
  the only search provider if you set `WEB_SEARCH_PROVIDER=ollama`. Again,
  only the query or URL.
- **`news_search`** (NewsAPI, falling back to `web_search`) and the Daily
  News Brief in the Live Feed: the search terms, plus the country, local-area
  keyword and topics you chose in Settings.
- **`github_search`** / **`github_read`** / **`github_release`** and the
  GitHub Watch Feed: public GitHub data only, read-only; nothing is ever
  written back to GitHub. With a token saved, Localist also asks GitHub for
  the token's username (once each time it starts, retried later if GitHub
  can't be reached; only when you say "my repo" in chat), so it knows which
  repos are yours. The token is sent only to GitHub.
- **Hacker News**: `hacker_news_search` (Algolia's public HN Search API) and
  the Live Feed's top stories (Hacker News' public API).
- **Wikipedia** (Wikipedia's public API): the topic or article title being
  looked up.

**Inference** (the chat model reading your conversation and writing the
reply) stays fully local when you use oMLX or a local Ollama model. Your
conversation, including the memories, documents and search results added to
the prompt, leaves your machine only when you choose a cloud model:

- **An Ollama Cloud model** (a model whose name ends in `-cloud`), chosen as
  the chat model, or as the cloud half of **Hybrid Inference**, which moves a
  conversation from your local model to the cloud model once it passes the
  token limit you set.
- **OpenRouter** as the runtime backend. Requests go to OpenRouter and to
  the provider serving the model you picked. Providers of free models may use
  prompts for training; Settings says so next to the OpenRouter key.

**Images you attach** are read on your Mac by Apple's Vision framework. By
default the short description is also written by a model on your Mac. It is
sent to Ollama Cloud only if you choose a `-cloud` model under Settings →
General → Image Understanding.

**Embeddings** (used for memory and document search) are always computed on
your machine, by the embedding model your oMLX or local Ollama serves, and
never by a remote service. While OpenRouter handles chat, embeddings still
run through local Ollama. With no embedding model at all, search uses
keyword matching, which is entirely local.

## What a fresh clone actually contains

A clone of this repository ships with:

- An empty `backend/wiki/` (see `backend/wiki/.gitkeep` — pages are created
  as raw documents are ingested; the app runs fine with nothing there)
- An empty `backend/raw/`
- No database — created fresh on first run
- No `backend/.env` — you copy `backend/.env.example` yourself and fill in
  your own keys

Nothing from a previous user's runtime state — persona, memory, documents,
or credentials — ships with the repository or with any release of it.

See `examples/` for sample content you can use to try the assistant out
without supplying your own documents first.
