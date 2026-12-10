# wiki-seed: built-in pages about how Localist works

The pages in this folder ship inside the Localist app. At startup they're indexed for retrieval
(document type `app_docs`), so the assistant can answer questions about its own architecture:
how it routes a question, which backends it supports, how memory and document search work, and
so on. They are never copied into the user's wiki folder, and a new release replaces them.

This README is not indexed.

## Writing a page

Retrieval sets the rules:

- **Each file is one retrieval source.** Pages aren't split into chunks, so keep each one to a
  single topic.
- **The opening matters most.** Only the first 500 characters of the file are embedded, front
  matter included. Put `type`, `title` and `description` first, and make `description` a one or
  two sentence summary in the words a user would ask with.
- **The body is cut at 2,000 characters** when it goes into the prompt (front matter is stripped
  first), and at most about 3,200 characters reach the model across up to 3 sources. Keep the body
  under about 1,800 characters, and open it with the summary and the most important facts.
- Front matter: `type: SYSTEM`, `title`, `description`, `tags`, `created`, `updated`.
- Link related pages with `[[page-name]]`. In the chat, a link becomes a clickable `/docs` (or
  `/help`) command, and `/docs <page-name>` opens a page with no model.
- A new page also needs a short chip label in `CHIP_LABELS`
  (`backend/src/localist/builtin_docs.py`), the name its 📘 source chip shows. `TestChipLabels`
  fails without one.
- These files are public and ship to every user. Don't include personal details, real API keys
  or home-folder paths: write `~/Library/...`.

## Keeping pages current

When a change alters something a page describes, update the page in the same change. Each
release also updates `localist-release-history.md`.
