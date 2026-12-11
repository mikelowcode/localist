# Changelog

What changed in each version of Localist, newest first. Download the app from the
[Releases page](https://github.com/mikelowcode/localist/releases).

> **For contributors:** the release workflow builds each version's release notes from the bullets
> in this file that contain its tag, written as the version in brackets, like `(vX.Y.Z)`. Every bullet for a version needs the
> exact tag, even under that version's heading, or it is left out of the notes. See
> [CONTRIBUTING.md](CONTRIBUTING.md#releasing).

## v0.1.10

- **Ask Localist about itself** (v0.1.10) — questions like "How does Localist decide how to handle my question?", "Which inference backends can Localist use?" or "Where does Localist keep my data?" are now answered from up-to-date documentation that ships inside the app: 17 pages on how Localist works and a 15-page setup and troubleshooting guide. Before, questions about Localist went to a web search, which found an unrelated product with the same name, or were answered from memory, often wrongly. Replies show **P4 · Localist docs** and list the pages they used. The pages are part of the app, not your wiki: they don't appear in your Files, and each new version replaces them.
- **Setup help that works without a model** (v0.1.10) — type **/help** to see the setup guide, or **/help** followed by a question ("/help where do I put my API key") to open the best page. A one-word topic like **/help ollama** offers the closest three pages. It works even before any AI model is set up: if Localist can't reach Ollama or oMLX, or the chat model isn't downloaded, your message gets the matching setup page and what to fix, instead of an error. The model status banner now points to **/help**.
- **Click to open a help page** (v0.1.10) — the `/help` list and the pages it opens used to show commands like `/help setup-choose-backend` that you had to copy into the message box. Every one of those commands is now a link: click it to open the page. The 📘 chips under a reply that name a built-in page can be clicked too, and now show a short name ("Choosing a backend") with the full title when you hover.
- **/docs: how Localist works, with no model** (v0.1.10) — type **/docs** to list the built-in pages on how Localist works (routing, memory, document search, tools, privacy), or **/docs** followed by a topic ("/docs planner") to open one. Like /help, it works even when no AI model is running. When an answer about Localist refers to one of these pages, the reference is now a link that opens it, instead of a bare `[[page-name]]`.
- **Your profile can have any file name** (v0.1.10) — Localist read your profile only from one fixed file name in `wiki/users/`, so a profile under any other name was ignored. Every `.md` file in `wiki/users/` is now read, whatever it's called.
- **Clearer Brave Search hint** (v0.1.10) — Settings → API Keys said a Brave key was a backup for when LangSearch fails. It never was: Localist uses one search provider, and Brave is used only when `SEARCH_PROVIDER=brave` is set in Localist's `.env` file. The hint and the README now say so.
- **GitHub requests find what you asked for** (v0.1.10) — asking "Search GitHub for Localist" or "read me the release notes for owner/repo" used to send your whole sentence to GitHub, which looks for repos matching every word, so it usually found nothing. Localist now sends just the name or topic, and a repo you type as `owner/repo` (like `ollama/ollama`) is looked up exactly. When a GitHub search really finds nothing, the reply says what was searched and asks for the exact repo, instead of guessing at a reason. Telling Localist "my repository is owner/repo" no longer starts a search you didn't ask for.
- **Localist remembers the repo you're talking about** (v0.1.10) — name a repo once in a chat ("my repository is owner/repo", or a search that finds it), and later requests in the same chat like "read me the release notes" or "what's the latest release of my repo" use it, without you typing it again. A new chat starts fresh. Repos you watch or pin on GitHub are recognised by name too: "release notes for oMLX" goes straight to the right repo, and searching for one of them puts it first. With a GitHub token saved, "my repo" means your own repo. The reply notes where the repo came from, so you can correct it.
- Fixes (v0.1.10): a wiki page whose header block (front matter) has a typo no longer stops a reply from using any of your documents; the page is still used, without its header. Pages you delete from the wiki no longer linger in the concept graph.

## v0.1.9

- **Hacker News "Tell me more" finds the story** (v0.1.9) — clicking **Tell me more** on a Hacker News story in the Live Feed used to come back empty, because the whole sentence was sent to Hacker News' search instead of the story's title. It now reads the story you clicked directly, with its top comments, even if Hacker News has renamed it since the feed last refreshed. Questions you type, like "what is Hacker News saying about MiniMax M4", search for just the topic, "what's on Hacker News today?" shows today's front page, and when nothing matches, the reply says so instead of promising to search.
- **Your pictures and PDFs stay in the conversation** (v0.1.9) — an image or PDF you attach now appears in your message, as a thumbnail or a small card with its name and size, and is still there when you come back to the chat later, including in Episodes. Click it to see the whole image, or read the PDF, in a window over the chat; Esc closes it. The files stay on your Mac and are deleted with the conversation, or when its messages expire under Data Retention. Messages sent before this version stay text-only. Two files with the same name no longer overwrite each other.
- **Localist can see your images** (v0.1.9) — attach a photo or screenshot to a chat and Localist now understands what's in it, not just the text. A vision model writes a short description, and your Mac's own image analysis adds what it recognises, any QR codes or barcodes, how many faces there are, and any text. Photos with no text in them used to be turned away; now they work. By default the description comes from a model on your Mac, so your photos stay there; you can switch it off or pick a different model, including a cloud one, in **Settings → General → Image Understanding**. Works with every chat backend.
- **Smaller download and install** (v0.1.9) — the desktop app takes less than half the disk space it did (189 MB → about 82 MB). Its two background services each carried their own copy of Python and every library, some files were stored two or three times over, and it shipped libraries it never uses. The two services now share one copy, each file is stored once, and the unused libraries are left out. Nothing about how the app works has changed.
- **Ask what's in your wiki** (v0.1.9) — "list the files in my wiki", "what's in my raw folder" or "how many pages are in my wiki?" now get the real answer: the file names, page titles and the date each was last changed, the same files the Files sidebar shows. Before, the assistant couldn't see your folders and made up an answer, sometimes saying your wiki was empty. Type **/files** to list everything, or **/files wiki**, **/files raw** or **/files generated** for one folder. It never reads the files' contents; asking what a page says works as before.
- **Files sidebar loads on a cold start** (v0.1.9) — opening the app from closed could leave the Wiki, Raw and Generated lists stuck on "Load failed" until you clicked Retry, because the app's background service can take several seconds to start. The lists now show "Loading…" and fill in on their own once it's ready.
- **Fresh installs work again** (v0.1.9) — a library FastAPI depends on (`opentelemetry-api` 1.46.0, released 2026-12-04) changed in a way FastAPI doesn't handle yet, so on a fresh install every request to the backend failed. Localist now stays on the previous version until FastAPI catches up. Existing installs weren't affected.

## v0.1.8

- **Wikipedia, no account needed** (v0.1.8) — mention Wikipedia ("what does Wikipedia say about the transistor") or type `/wikipedia <topic>` and Localist reads the best-matching article and its cited sources, falling back to a web search if nothing matches. Wikipedia links you paste, or that come up in search results, are now read cleanly through Wikipedia's free public API instead of scraped — whole article, reference lists dropped, and a link to a section puts that section first. Every answer built on it credits Wikipedia (CC BY-SA). Only the full word "wikipedia" triggers this; "wiki" still means your own wiki. **Settings → Advanced → Wikipedia** turns it off, or adds a short Wikipedia background to ordinary web searches when one article clearly matches (off by default, since it can occasionally pick the wrong article); changes apply from your next message. When Wikipedia is off, or has no matching article, the answer says so instead of crediting Wikipedia for what it didn't read.
- **`/research` works for any question, not just prices** (v0.1.8) — research mode used to check whether a page gave "a specific number", so research on anything other than a price or spec couldn't succeed and gave up after three rounds. Price and spec questions work exactly as before; every other question now gets a check for a direct answer, a short Wikipedia background when one clearly matches, and up to two of that article's cited sources to read if the web results fall short.
- **Chat labels for slash commands** (v0.1.8) — replies to `/research` and `/chart` showed "P6 · Inference" in the route label, as if no tool had run. They now show the command that ran (`P0 · /research`, `P0 · /chart`, `P0 · /wikipedia`), and replies that used Wikipedia show `P3 · Wikipedia`.
- **Up-to-date `.env.example`** (v0.1.8) — `LOCALIST_OLLAMA_URL` now defaults to `http://localhost:11434` instead of blank (a blank value left the Ollama backend unable to connect), `LOCALIST_OMLX_URL` and the four hybrid-inference settings are listed, and the retired `LOCALIST_EMBEDDING_ENGINE_ENABLED` setting is gone.
- **Simpler Settings** (v0.1.8) — Settings is split into **General** (backend, chat model, assistant name, embeddings, data retention, streaming, theme, font size) and **Advanced** (API keys, Wikipedia, pinned GitHub repos, Daily News Brief, server URL, logs). The embedding model and Re-embed Memory now share one card, and LangSearch, Brave and NewsAPI each get a link to the page where you create a key, like GitHub and OpenRouter already had. Card hints are rewritten in plain language instead of naming API routes and spec sections.

## v0.1.7

- **Faster oMLX replies: a persona long enough to cache** (v0.1.7) — oMLX only reuses its prompt cache in whole blocks, and on Gemma 4 12B a block is 1,024 tokens, more than the old 500-token persona limit allowed, so none of it was reused. The persona limit is now 1,200 tokens, and Settings → Chat Model shows how much of it each reply reuses, with a warning when it's too short to be cached. In a 4-turn test chat, oMLX reused 46% of its prompt instead of 8%.
- **Keep the model loaded (Ollama)** (v0.1.7) — Settings → Chat Model → **Keep model loaded** sets how long Ollama keeps the chat model in memory after your last message: from 1 minute (frees the memory quickly) up to always (the first message after a break doesn't wait for a reload). Off by default: Ollama uses its own default, 5 idle minutes unless you've set `OLLAMA_KEEP_ALIVE`, and switching back to Off restores that default.
- **Hybrid inference (Ollama)** (v0.1.7) — Settings → **Hybrid Inference — Ollama** answers on a local model (e.g. Gemma 4 12B) until a conversation grows past a token limit you choose (4,000 by default), then moves that conversation to an Ollama Cloud model (e.g. `gemma4:31b-cloud`), which reads long prompts far faster and keeps much more of the conversation in view. A new chat starts local again, embeddings stay on your Mac, and if the cloud model fails the local one answers instead. The top bar shows **Ollama Local** or **Ollama Cloud**, and the chat notes when a conversation moves. Off by default.
- **Fewer Ollama Cloud web fetches** (v0.1.7) — when Localist's own page reader can't open a link, it now tries once more if the problem looks temporary, then falls back to your Brave or LangSearch web search instead of Ollama Cloud's web fetch: it reads another copy of the page if the search finds one, or uses the search results, and the model is told it isn't the page you asked for. Article text added to search answers comes only from your own reader. Ollama Cloud's web fetch is used only when no Brave or LangSearch key is saved.

## v0.1.6

- **Connect GitHub from Settings** (v0.1.6) — paste your GitHub token into Settings → API Keys instead of editing `.env`. It's checked with GitHub before saving, so an expired, revoked or fine-grained token is refused and your working one stays in place, and you see when the new one expires. A successful save refreshes the GitHub Watch Feed right away.
- **API keys take effect without a restart** (v0.1.6) — a key saved in Settings now reaches web search, news and GitHub tools immediately.
- Fixes (v0.1.6): the GitHub Watch Feed now explains a missing or rejected token and points to Settings, instead of showing a raw `401` error; pasted API keys are trimmed, and ones with spaces or line breaks are refused.
- **OpenRouter as a chat backend** (v0.1.6) — pick OpenRouter in Settings → Runtime Backend and chat with its free models (Nemotron 3 Ultra by default), a free option now that Ollama Cloud's free plan has ended. Paste your key into Settings → API Keys, where it's checked before saving. Free models allow 50 requests a day (1,000 after a one-time $10 credit purchase); the status bar shows how many are left, and Settings notes that providers of free models may use prompts for training.
- **Embeddings stay local with a hosted chat model** (v0.1.6) — while OpenRouter handles chat, memory and document search still embed on your Mac through Ollama. If Ollama isn't running, the chat view says so and search uses keyword matching until it starts, then switches back by itself.
- Fixes (v0.1.6): clear messages in the chat view when a free model is busy at its provider, the daily or per-minute free limit is reached, or the OpenRouter key is missing or rejected.
- **Garbled or empty replies are caught and retried** (v0.1.6) — some free hosted models sometimes end a reply after a few junk characters, return nothing, or say "Let me search for that…" and stop. Localist now spots these, clears them from the chat, and asks the model once more; if the second reply is also unusable, you get a short "couldn't answer — please ask again" message instead of the junk. Each saved answer also records which model wrote it, why the reply ended and how many tokens it used.
- **"Tell me more" reads the story you clicked** (v0.1.6) — a News Feed story now always gets its own article fetched, even when the news search only turns up another site's copy of it. If the search results are other outlets' reports, the model is told so.
- **Log files for the desktop app** (v0.1.6) — the backend, tools and app now keep size-capped logs in `~/Library/Logs/Localist/`, and Settings → Logs → **Show logs** opens the folder. Logs stay on your Mac; they include your questions and the pages fetched, never API keys.

## v0.1.5

- **User-profile matching tuned per embedding model** (v0.1.5) — how closely a profile line must match before it's added to the prompt is now set per model, like memory recall, so off-topic questions stop picking up unrelated profile lines; every embedding model is calibrated automatically when it becomes active, at startup too, and again after an update that changes calibration
- Fixes (v0.1.5): new or edited documents now show up in answers to questions you'd already asked (cached document-search results were never cleared); your user profile no longer comes back whole as a document-search result, only as the individual lines that match your question
- **Web-search detection works the same for every embedding model** (v0.1.5) — whether a request needs a web search is now decided by keyword scoring on short command-style phrasings ("look up …", "search github for …", "research …"), not by embedding similarity, which didn't separate search requests from other messages on any model; long pasted messages and "look at this image" no longer trigger searches
- **Document matching tuned per embedding model** (v0.1.5) — how closely a document must match before it's used as a source is set per model, like memory recall, so EmbeddingGemma stops dropping half of its right documents and embeddinggemma-2 stops pulling documents into every answer
- Fixes (v0.1.5): the "episodic" chip under a reply now appears when memories were actually used, not only when the question sounded personal; questions like "what's wrong with this regex" no longer count as memory questions
- Fixes (v0.1.5): the same document no longer fills several answer sources when it was indexed under two paths; index entries for raw files deleted outside the app are removed at startup; a backend pointed at another wiki folder (`LOCALIST_WIKI_DIR`) now reads the user profile and writes `MEMORY.md` there
- Fixes (v0.1.5): MSN news links now open the original article (Engadget, GameRant, …) instead of failing; pages that only load with JavaScript get an honest "can't be read" message instead of a misleading 404; when a page can't be fetched, the reply now gives the real reason rather than the backup fetcher's error

## v0.1.4

- **Embedding model per backend** (v0.1.4) — Ollama and oMLX each keep their own, chosen in Settings for either backend; switching the runtime backend switches embeddings with it
- **Vectors kept per model** (v0.1.4) — switching back to an embedding model you've used before needs no re-embed; Re-embed Memory only fills in what the active model is missing
- **Memory recall tuned per embedding model** (v0.1.4) — how closely a memory must match to be recalled is set per model (measured, then calibrated automatically for new models), so EmbeddingGemma stops dropping half its right matches and nomic stops pulling unrelated memories into answers
- Fixes (v0.1.4): facts recalled for your question are no longer crowded out by recent preferences; the Chat Model dropdown shows the model actually in use; Episodes, Memory, the Live Feed and the Memory badge load once the backend is up instead of staying empty after a slow start; Ollama with no chat model set no longer crashes at startup

## v0.1.3

- Fixes (v0.1.3): Settings no longer opens blank at launch (it now waits for the backend, with a short "Waiting for the Localist backend to start…" note, then fills in by itself); chat history is now re-embedded along with everything else, where before its search quietly stayed on keyword matching

## Earlier work

Built before v0.1.3, when change notes started carrying version tags.

- Localist CLI launcher; MCP migration off legacy dispatcher/Fetcher
- Identity continuity + user profile injection
- Graph retrieval layer (SQLite schema v6)
- Ollama runtime backend (incl. Cloud), real `/api/embed`, cross-platform embeddings
- Wiki diff review/apply UI with pre-write snapshots (30-day undo)
- Episodic memory hardening — cosine retrieval, write-approval gate, semantic retraction
- KaTeX math rendering in chat output
- oMLX multi-turn prompt caching, sized from real context window
- Live-switchable runtime backend with per-backend chat-model pinning
- `generate_chart` tool with interactive Chart.js rendering
- Bounded research loop with relevance-aware answer gate
- `/chart` and `/research` slash commands
- Chat attachments can pin an existing wiki page, not just upload a file
- OKF-aligned wiki front matter, generated `index.md`/`logs.md`
- Episode Browsing UI (`/episodes`) — semantic chat-history search, tool-result rendering
- `news_search` tool (NewsAPI, falls back to Brave `web_search`)
- Daily News Brief Live Feed panel, always-fresh regeneration
- Related Memory panel now does real semantic similarity, not exact-turn matching
- Hand-rolled BM25 keyword scoring (`backend/bm25.py`) replacing Jaccard, for corpus + episodic recall when no embedding is available
- Generalize the bullet/diff-marker collision edge case
- GitHub integration: Watch Feed Live Feed panel (watched-repo releases, plus repos pinned by `owner/repo` slug independently of GitHub's Watch relationship) + `github_search`/`github_read`/`github_release` crawl tools, the latter keyword-routable without a pasted URL
- Hacker News integration: top-stories Live Feed panel block + `hacker_news_search` crawl tool (Algolia HN Search, URL-pinning + real comment grounding); per-block Live Feed collapse/expand
- Local OCR service — chat image (incl. HEIC) and PDF uploads extracted to text at upload time via a local `ocr_extract` MCP tool (Apple Vision framework + pypdfium2), independent of the active chat runtime backend
- Cross-platform image OCR — a configured Ollama vision-capable chat model as a second `OCRProvider`, so image uploads work on non-Apple-Silicon platforms too (PDFs still require Apple Silicon)
- Per-turn "Save as" — edit any assistant reply in place and save it to disk as `.md`/`.txt`, no model round trip
- Compose Mode — accumulate multiple turns into one document in a persistent, drag-resizable side panel, then save the assembled draft as a single file
- Native macOS `.app` packaging — both backend services frozen with PyInstaller (base-only: no MLX/Vision/pypdfium2 bundled) and wrapped in a Tauri shell that spawns/kills them; see `backend/packaging/README.md` and `localist-ui/src-tauri/README.md`
- **oMLX embeddings** — load an embedding model (e.g. `embeddinggemma-300m-4bit`) alongside the chat model on oMLX for full RAG; verified dual-loaded with Gemma 4 12B 4-bit
- **Re-embed Memory** — one Settings button re-embeds documents, chat history and episodes after an embedding-model switch; partial failures are reported, not hidden

## Still to do

- Native `.app`: first-run config UX (a fresh app defaults to unreachable `omlx`), code signing/notarization, `tauri build` auto-triggering the PyInstaller build
