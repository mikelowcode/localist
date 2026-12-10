# user-setup-guide: built-in setup and troubleshooting pages

The pages in this folder ship inside the Localist app. At startup they're indexed for retrieval
(document type `setup_guide`), so the assistant can answer setup and troubleshooting questions
from them: first launch, choosing a backend, API keys, embeddings, "Localist can't reach Ollama",
and so on. They are never copied into the user's wiki folder, and a new release replaces them.

This README is not indexed.

These pages also work with **no model at all**: `/help` lists them, `/help <question>` shows the
best match (or offers the closest three when nothing matches well), and when no model is reachable a chat reply shows the matching page instead of an
error (`setup_help.py`). So a page must make sense read on its own, word for word.

In the chat, every `/help <page>` command, every `[[page]]` link a reply shows and every 📘 source
chip can be clicked to open the page. A new page also needs a short chip label in
`CHIP_LABELS` (`backend/src/localist/builtin_docs.py`); `TestChipLabels` fails without one.

## Writing a page

- **One task or one problem per page.** The body is cut at 2,000 characters when it goes into the
  prompt, so keep it under about 1,800.
- **Open with the symptom or the task, in the user's words.** For example: "Localist says it
  can't reach Ollama", or "How to add a web search key". Only the first 500 characters of the file
  are embedded, front matter included, so put `type`, `title` and `description` first and phrase
  the title and description that way.
- Use the exact labels the app shows: Settings section names, button text, error messages. Use
  the exact `.env` key names, and check them against the code.
- Use the same OKF front matter as wiki pages. Link related pages with `[[page-name]]`.
- These files are public and ship to every user. Don't include personal details, real API keys
  or home-folder paths: write `~/Library/...`.

## Keeping pages current

When a change alters a setup step, a setting, or an error message, update the matching page in
the same change.
