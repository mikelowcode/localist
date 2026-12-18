# Contributing to Localist

This guide is for developers who want to run Localist from source, understand how it is built, or
send a change. If you only want to use the app, the [README](README.md) is the place to start.

Localist is a local-first assistant for macOS on Apple Silicon. It keeps memory across sessions,
searches and reads the web, retrieves from your own documents, and routes every request with a
deterministic rule engine before any model is called. It works with several inference engines
(oMLX, Ollama including Ollama Cloud, and OpenRouter), and embeddings always stay on your machine.

- [Where things are documented](#where-things-are-documented)
- [Architecture](#architecture)
- [Setting up a development environment](#setting-up-a-development-environment)
- [Configuration](#configuration)
- [Embeddings and retrieval](#embeddings-and-retrieval)
- [Building the desktop app](#building-the-desktop-app)
- [How it works](#how-it-works)
- [Project structure](#project-structure)
- [Tests and checks](#tests-and-checks)
- [Making a change](#making-a-change)
- [Releasing](#releasing)

---

## Where things are documented

| Document | What it is for |
|---|---|
| [`LOCALIST-Architecture.md`](LOCALIST-Architecture.md) | Index of the architecture spec: one row per numbered section, with its status and last-updated date. Read this first. |
| [`docs/architecture/NN-*.md`](docs/architecture/) | The spec itself, one file per section. Open only the section you need. Retired sections are in `archive/`. |
| [`sessions-log.md`](sessions-log.md) | A dated log of past investigation and fix sessions, grouped by spec section. Search it for the history of a bug; it is long, so don't read it top to bottom. |
| [`CHANGELOG.md`](CHANGELOG.md) | What changed in each released version. The release notes are built from it. |
| [`docs/wiki-seed/`](docs/wiki-seed/), [`docs/user-setup-guide/`](docs/user-setup-guide/) | The built-in docs that ship inside the app: how Localist works, and the setup and troubleshooting guide. The assistant answers questions about Localist from them, and `/help` (setup guide) and `/docs` (how Localist works) show them even with no model. Each folder's `README.md` has its writing rules. Spec: §26. |
| [`PRIVACY.md`](PRIVACY.md) | What stays on the machine, what can leave it and when, and what a fresh clone contains. |
| [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md) | License audit of dependencies and model weights. The backend has no copyleft dependencies. |
| [`NAMING.md`](NAMING.md) | The naming convention forks are asked to follow. |
| [`backend/packaging/README.md`](backend/packaging/README.md), [`localist-ui/src-tauri/README.md`](localist-ui/src-tauri/README.md) | How the desktop app is built. |

---

## Architecture

The SvelteKit frontend talks over HTTP to a FastAPI backend on port 8001
(`backend/src/localist/main.py`). The backend's `ControllerAgent` runs each request through
`Planner`, a priority-ordered rule engine that uses no inference, and hands the resulting
`RoutingPlan` to either `ConversationalAgent` (answers, retrieval, tool calls) or `WikiAgent`
(turning raw documents into wiki pages, and proposing diffs to existing ones).

Tool calls go through `MCPToolDispatcher`, which opens an MCP session (SSE transport) to
**localist-mcp**, a separate FastAPI/FastMCP server on port 8003
(`backend/src/localist/mcp_server/`).

All inference goes through a `BaseRuntimeClient` implementation chosen at startup by
`LOCALIST_RUNTIME_BACKEND` and built by `runtime_factory.py`. The backend can be switched while the
server is running (see [Switching the runtime backend](#switching-the-runtime-backend)), so code
must look up the active runtime from `_state.runtime` at request time and never hold on to it.

Episodic memory, document embeddings and chat history live in SQLite (WAL mode) and survive
restarts.

```
Localist UI ──HTTP──► FastAPI :8001
                          │
              Planner Priority 0 — /chart, /research, /wikipedia, /files
                    (explicit tool bypass)
                          │
                    ControllerAgent → Planner → RoutingPlan
                          │
        ┌─────────────────┴─────────────────┐
        ▼                                    ▼
 ConversationalAgent                    WikiAgent
   │        │                         (ingestion/diff)
   │        └── MCPToolDispatcher ──► localist-mcp :8003
   │                                    ├─ web_search (+ research loop)
   │                                    ├─ fetch_url
   │                                    ├─ read_file / write_file / append_file
   │                                    ├─ list_files (wiki / raw / generated)
   │                                    ├─ generate_chart
   │                                    ├─ news_search (NewsAPI → web_search fallback)
   │                                    ├─ github_search / github_read / github_release
   │                                    ├─ hacker_news_search
   │                                    ├─ wikipedia_search / wikipedia_read
   │                                    └─ ollama_web_search / ollama_web_fetch (fallbacks)
   └── MemoryManager (SQLite: episodic memory + RAG corpus)
```

`ocr_extract` (PDFs) and `read_image` (images) are also served by localist-mcp, but they are not
part of the chat path above. `POST /chat/files` calls them directly when a file is uploaded; the
Planner never routes to them.

---

## Setting up a development environment

### Prerequisites

- **Python 3.11 or later.** CI and the desktop app build use 3.13.
- **Node.js 20** for the frontend.
- **An inference backend**, running separately. Localist does not start or manage it:
  - [Ollama](https://ollama.com) on `:11434`, with local models or Ollama Cloud models (any OS)
  - [oMLX](https://github.com/jundot/omlx) on `:8000` (macOS on Apple Silicon only)
  - an [OpenRouter](https://openrouter.ai) API key for hosted chat, with free and paid models (any
    OS; embeddings still need a local Ollama)
- **macOS on Apple Silicon** for local OCR. On other platforms, PDF uploads are refused with a
  clear error, and image text recognition falls back to an Ollama vision model
  (`LOCALIST_OLLAMA_VISION_MODEL`). Everything else works on any OS.

### Install

```bash
cd backend
python -m venv .venv
source .venv/bin/activate
pip install -e ".[ocr,chart,dev]"   # Apple Silicon: full local stack
# pip install -e ".[dev]"           # any OS: base install
```

`backend/pyproject.toml` is the single source of truth for dependencies. The package uses a
`src/` layout (`backend/src/localist/`) and is installed in editable mode. The extras are:

| Extra | What it adds | Platforms |
|---|---|---|
| `ocr` | Apple Vision (via pyobjc), pypdfium2 and Pillow, for `ocr_extract` and `read_image` | Apple Silicon only; a platform marker makes it a no-op elsewhere |
| `chart` | matplotlib, for `generate_chart` | All |
| `dev` | pytest and pre-commit | All |
| `packaging` | PyInstaller, for building the desktop app's sidecar | macOS |

Then the frontend:

```bash
cd localist-ui
npm install
```

Copy `backend/.env.example` to `backend/.env` (see [Configuration](#configuration)), and run
`pre-commit install` once per clone (see [Tests and checks](#tests-and-checks)).

### Run

```bash
./start_localist.sh          # starts backend (:8001), localist-mcp (:8003) and frontend (:5173)
./start_localist.sh --stop   # stops all three, from another terminal
```

The launcher tails all three logs into one terminal with `[backend]`, `[mcp]` and `[frontend]`
prefixes, writes them to `logs/`, and stops everything on Ctrl+C. It does not start your inference
backend; that must already be running. Spec: [§13](docs/architecture/13-localist-cli.md).

`backend/wiki/` and `backend/raw/` start empty on a fresh clone. [`examples/`](examples/) has a
sample document you can ingest to try the raw-to-wiki pipeline straight away.

---

## Configuration

Settings are read from `backend/.env`. Only an API key for the active web search provider is
needed for full functionality (`LANGSEARCH_API_KEY` by default, or `BRAVE_API_KEY`); everything else
has a working default. API keys and the GitHub token can also be entered in the app under
**Settings → Advanced → API Keys**, which checks each one with its provider before saving.

The desktop app keeps its own `.env` in `~/Library/Application Support/Localist/`, separate from the
one in the repo.

The most commonly used variables are below. `backend/.env.example` lists every variable, with
comments.

| Variable | Default | Description |
|---|---|---|
| `LOCALIST_RUNTIME_BACKEND` | `omlx` | `omlx`, `ollama` or `openrouter`. Can also be switched while running. |
| `LOCALIST_CHAT_MODEL` | *(none)* | Chat model override. Takes priority over the per-backend values below. If neither is set, Localist picks a model the backend serves on first run and saves it as that backend's value. |
| `LOCALIST_CHAT_MODEL_OLLAMA` / `_OMLX` / `_OPENROUTER` | *(none)* | Each backend's own chat model, so switching backends keeps each one's choice. OpenRouter defaults to the free `nvidia/nemotron-3-ultra-550b-a55b:free`. |
| `LOCALIST_EMBEDDING_MODEL_OLLAMA` / `_OMLX` | *(none)* | Each backend's embedding model (set for you by Settings). When set and served, it replaces keyword-only retrieval. |
| `LOCALIST_EMBEDDING_MODEL` | *(none)* | Legacy single embedding model. Moved into the matching per-backend key the first time the backend that serves it starts. |
| `LOCALIST_OLLAMA_URL` / `LOCALIST_OMLX_URL` | `http://localhost:11434` / `http://localhost:8000` | Where each inference server runs. Keep a real URL; a blank value is not replaced with the default. |
| `OPENROUTER_API_KEY` | *(none)* | Required for the `openrouter` backend. Read only by the backend, never by localist-mcp. Free models allow 50 requests a day (1,000 after a one-time $10 credit purchase); a chat turn uses about 2–3. Providers of free models may use prompts for training. |
| `SEARCH_PROVIDER` | `langsearch` | Provider used inside the `web_search` tool: `langsearch` or `brave`. |
| `LANGSEARCH_API_KEY` / `BRAVE_API_KEY` | *(none)* | Key for the chosen `SEARCH_PROVIDER`. Without it, `web_search` fails and the answer falls back to your documents. |
| `WEB_SEARCH_PROVIDER` / `OLLAMA_API_KEY` | `brave` / *(none)* | Whether Ollama Cloud's web search is used as a fallback (`brave`) or as the only provider (`ollama`). Needs an ollama.com API key. |
| `NEWSAPI_API_KEY` | *(none)* | Optional. Powers `news_search` (which falls back to `web_search` without it) and the Daily News Brief in the Live Feed. NewsAPI's free Developer tier only: 100 requests a day, not licensed for production use. |
| `GITHUB_TOKEN` | *(none)* | Optional for the GitHub tools, which work without it at a lower rate limit. Required for the GitHub Watch Feed. Use a classic token with no scopes; fine-grained tokens can't read watched repos. |
| `LOCALIST_WIKIPEDIA_ENABLED` / `LOCALIST_WIKIPEDIA_ENRICH` | `true` / `false` | Turns the "wikipedia" keyword route on or off (`/wikipedia` always works), and adds a short Wikipedia background to ordinary web searches. |
| `LOCALIST_LIST_FILES_ENABLED` | `true` | Turns the "list the files in my wiki" phrase matching on or off (`/files` always works). A `.env` line only; there's no Settings switch. |
| `LOCALIST_IMAGE_DESCRIPTION_MODEL` | *(automatic)* | Ollama vision model that describes attached images. Blank picks a model on this Mac; `off` uses only Apple Vision's analysis; a `-cloud` model sends the image to Ollama Cloud. |
| `LOCALIST_OLLAMA_VISION_MODEL` | *(none)* | Ollama vision model used to read text in images on platforms other than Apple Silicon. No effect on Apple Silicon. |
| `LOCALIST_OLLAMA_KEEP_ALIVE` | `off` | How long Ollama keeps the chat model loaded after a message: `off`, `15m`, `30m`, `1h`, `4h` or `always`. |
| `LOCALIST_OLLAMA_HYBRID_*` | off | Hybrid inference: answer on a local model until a conversation passes a token cap (4,000 by default), then move it to an Ollama Cloud model. Spec: [§16.37](docs/architecture/16-runtime-backend-layer.md). |
| `LOCALIST_EPISODIC_WRITE_APPROVAL` | `false` | Hold implicitly extracted memories for approval instead of saving them straight away. |
| `LOCALIST_RESEARCH_LOOP_ENABLED` | `false` | Automatically upgrade `web_search` to the research loop for price and spec questions. `/research` always runs the loop, whatever this is set to. |
| `LOCALIST_MCP_URL` | `http://localhost:8003` | Where localist-mcp runs. |
| `LOCALIST_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO` or `WARNING`. |

### Switching the runtime backend

Changing backends doesn't need a restart. Settings → General → Runtime Backend (or
`POST /settings/runtime-backend`) health-checks the target backend, swaps it in, and saves the
choice to `.env` while the server keeps running. Each backend keeps its own chat model and
embedding model, so switching back restores what you had. Spec:
[§16](docs/architecture/16-runtime-backend-layer.md).

---

## Embeddings and retrieval

There is no bundled embedding model and no extra to install. Retrieval works in one of three
ways:

- **Ollama embeddings.** Pick any embedding model already pulled into Ollama (for example
  `nomic-embed-text`) in Settings → General → Embedding Model. It takes effect without a restart.
- **oMLX embeddings** (Apple Silicon). Load an embedding model such as `embeddinggemma-300m-4bit`
  in oMLX alongside your chat model (tested with Gemma 4 12B 4-bit), then pick it in Settings.
- **Keyword-only (BM25).** The default when no embedding model is set. Memory and document
  retrieval use a hand-rolled Okapi BM25 scorer, and semantic gating uses its own BM25-calibrated
  thresholds. This is a fully supported mode, not a fallback that turns features off.

While OpenRouter is the chat backend, embeddings run through a local Ollama. If Ollama isn't
running, search uses keywords until it is, then switches back by itself.

**Calibration.** Each embedding model is calibrated automatically the first time it becomes active,
and again after an update changes what calibration measures. This sets the thresholds for research
and memory-relevance gating, memory recall, user-profile line matching, and document matching. It
takes a few seconds. Hand-picked values for known models (nomic, EmbeddingGemma) take priority.
Deciding whether a request needs a web search uses keyword scoring and does not depend on the
embedding model.

**Switching models.** Vectors are stored per model, so switching back to a model that has already
embedded everything needs nothing. After switching to a new model, documents and chat history use
keyword search until you click **Re-embed Memory Now** in Settings (`POST /memory/reembed`), which
embeds only what that model is missing. Each item gets up to three attempts; anything that still
fails is listed, and that part of memory stays on keyword search rather than mixing two models'
vectors. Running it again redoes only the failed items.

---

## Building the desktop app

`Localist.app` is a Tauri shell around one PyInstaller-frozen program, `localist-sidecar`, which it
runs twice: once as the backend and once as localist-mcp. Local OCR is bundled; `[chart]`
(matplotlib) is not, so `generate_chart` isn't available in the packaged app.

1. Build the sidecar: [`backend/packaging/README.md`](backend/packaging/README.md). Use a clean
   virtual environment with only `[dev,packaging,ocr]`, not `backend/.venv`.
2. Build the app: [`localist-ui/src-tauri/README.md`](localist-ui/src-tauri/README.md), which also
   covers cutting a release.

Release builds run in GitHub Actions (`.github/workflows/release-macos.yml`) on an arm64 macOS
runner when a version tag is pushed. The app is unsigned, so on first launch users must allow it
in System Settings → Privacy & Security → **Open Anyway** (see the README's "Get the Mac app"). The packaged app writes logs to
`~/Library/Logs/Localist/`. Spec: [§25](docs/architecture/25-macos-desktop-app-migration.md).

---

## How it works

This is an overview. The linked spec sections have the details.

**Routing** ([§4](docs/architecture/04-planner-routing-model.md)). `Planner` checks priority rules in
order, with no inference: a slash command (`/chart`, `/research`, `/wikipedia`, `/files`) forces that tool
(P0); a raw file or ingest request goes to `WikiAgent`; diff wording, or a pinned wiki page with any
diff wording, produces a targeted wiki diff; memory phrases write an episode; a request to list the
wiki, raw or generated folders lists them (P2b); tool signals (a URL,
file, search, chart, news, GitHub, Hacker News or Wikipedia request) dispatch a tool; factual gaps
trigger a web search; a corpus match uses RAG; anything else gets a direct answer. A request that
reaches the end of the rules is checked by a classifier ([§15](docs/architecture/15-p6-fallthrough-classifier.md)).

**Tools** ([§14](docs/architecture/14-localist-mcp-tool-layer.md)). All served by localist-mcp:

- `web_search` (LangSearch or Brave), with Ollama Cloud's search as an optional fallback
- `fetch_url` (readability-lxml extraction, with retries and a search-based fallback when a page
  can't be read)
- `read_file`, `write_file` and `append_file`, sandboxed under `LOCALIST_MCP_PROJECT_ROOT` and
  versioned on name collisions. Writes for content that hasn't been generated yet happen after the
  answer and are confirmed in the chat.
- `generate_chart`: bar, line and pie charts, rendered on the server and as interactive Chart.js
  widgets in the UI
- `news_search` (NewsAPI), falling back to `web_search`
- `github_search`, `github_read` and `github_release`. `github_release` can resolve a bare project
  name to `owner/repo`, so "fetch the oMLX 0.5.3 release notes" works without a URL.
- `hacker_news_search` (Algolia). When pinned to one story, it fetches that story's real top
  comments, so the model never summarises comments it hasn't seen.
- `wikipedia_search` and `wikipedia_read` (Wikipedia's public API, no key). Answers built on them
  credit Wikipedia.
- `list_files`: the names, titles and dates of the files in the wiki, raw and generated folders,
  never their contents. It takes folder names only, never a path, and uses the same rules as the
  Files sidebar.

**Research loop** ([§18](docs/architecture/18-research-loop.md)). A bounded search → evaluate →
fetch → reformulate loop, capped at three rounds. For price and spec questions, it checks that a
page actually answers the question asked; for other questions, it checks for a direct answer and
can read a matching Wikipedia article's cited sources.

**Live Feed** ([§7](docs/architecture/07-localist-ui.md)). A collapsible right-hand panel with three
blocks: Daily News Brief (NewsAPI), Hacker News top stories, and the GitHub Watch Feed (releases
from repos you watch on GitHub, plus repos you pin by `owner/repo` in Settings). News and Hacker
News stories have a **Tell me more** button that sends that exact story into the chat.

**Attachments** ([§11](docs/architecture/11-session-file-attachments.md),
[§22](docs/architecture/22-local-ocr-service.md)). Files attached with "+" go into a session cache
that is added to every prompt until the backend restarts. Images (including HEIC) and PDFs are
turned into text once, at upload time, by `read_image` and `ocr_extract`, whichever chat backend is
active. For images, Apple Vision adds labels, QR and barcode contents, a face count and any text,
and an Ollama vision model writes a short description (a local model by default). PDFs use their
text layer first, then fall back to per-page OCR for scanned pages. A second control pins an
existing wiki page into the same cache, so a requested diff works on the page's real content.

**Chat editing and Compose Mode** ([§7](docs/architecture/07-localist-ui.md)). Any assistant reply
can be edited in place and saved to disk as `.md` or `.txt` through `POST /files/generated`, the
same sandboxed write the file tools use, with no model call. Compose Mode adds a resizable side
panel where replies are appended to one draft, which is then edited and saved as a single file.
Both are frontend-only apart from that one endpoint.

**Memory** ([§2](docs/architecture/02-episodic-memory-schema.md)). Two SQLite stores:

- **Episodic memory**: typed facts (preferences, decisions, corrections and so on) with confidence
  scores and a `pending → active → superseded/retracted` lifecycle. Facts are extracted when you
  ask Localist to remember something, and implicitly after each exchange. They are retrieved by
  subject, recency or similarity (cosine with embeddings, BM25 without). Retraction by semantic match
  uses a strict threshold, because a wrong retraction silently deletes the wrong memory. Every write
  is scanned for prompt-injection and credential content first. A readable snapshot is regenerated
  at `wiki/MEMORY.md`.
- **The RAG corpus**: embedded wiki pages and documents, with OKF-aligned front matter (`type`
  required; `title`, `description`, `resource`, `tags` and `timestamp` optional). Each directory's
  `index.md` and dated `logs.md` are regenerated from what's on disk after every write, never written
  by a model. Generated files are excluded from indexing, the graph and the attachment picker.

A user profile in `wiki/users/` is embedded line by line, and only lines that match the question are
added to the prompt. The **graph retrieval layer** ([§8](docs/architecture/08-graph-retrieval-layer.md))
keeps an offline concept graph over wiki pages for questions that span documents. It is rebuilt on
request, not on every message.

**Episode browsing** ([§20](docs/architecture/20-episode-browsing-ui.md)). The `/episodes` view
searches past chat turns by keyword or similarity, filters by conversation, date and tool use, and
shows tool results (charts, wiki diffs that can be applied from there, research steps) with related
memories alongside.

**Prompt layout** ([§3](docs/architecture/03-unified-prompt-contract.md)). A fixed slot structure:
identity, persona, episodic memory and profile, RAG, tool results, working memory, instruction.
Identity and persona form one system message shared by every reply, so the engine can reuse it from
its prompt cache. On a block-based cache like oMLX's, that only happens once the system message
fills a whole block (1,024 tokens on Gemma 4 12B); Settings → Chat Model shows whether it does. The
working-memory budget is sized from the model's real context window.

---

## Project structure

```
localist/
├── backend/
│   ├── pyproject.toml              # Dependencies and extras (ocr, chart, dev, packaging)
│   ├── .env.example                # Every setting, with comments
│   ├── src/localist/               # The installable package
│   │   ├── main.py                   # FastAPI app, port 8001
│   │   ├── controller_agent.py       # Request orchestration
│   │   ├── planner.py                # Routing rules (P0–P6)
│   │   ├── conversational_agent.py   # Answers, RAG, tool calls
│   │   ├── wiki_agent.py             # Document ingestion and wiki diffs
│   │   ├── prompt_builder.py         # Prompt slot assembly
│   │   ├── mcp_tool_dispatcher.py    # MCP client to localist-mcp; research loop
│   │   ├── memory_manager.py         # SQLite episodic memory and RAG corpus
│   │   ├── episodic_extractor.py     # Memory extraction
│   │   ├── content_safety.py         # Scans memory writes before saving
│   │   ├── bm25.py                   # Keyword scoring when there are no embeddings
│   │   ├── threshold_calibration.py  # Per-embedding-model threshold calibration
│   │   ├── build_graph.py            # Graph retrieval layer
│   │   ├── runtime_factory.py        # Picks and swaps the runtime backend
│   │   ├── *_runtime_client.py       # oMLX, Ollama and OpenRouter clients
│   │   ├── ollama_hybrid.py          # Local-to-cloud hybrid inference
│   │   ├── news_brief.py, hacker_news.py, github_watch.py   # Live Feed blocks
│   │   └── mcp_server/               # localist-mcp, port 8003 (all tools)
│   ├── packaging/                  # PyInstaller sidecar build for the desktop app
│   ├── wiki/, raw/                 # Your data (gitignored, empty on a fresh clone)
│   └── tests/                      # pytest suite
├── localist-ui/                    # SvelteKit frontend
│   └── src-tauri/                  # Tauri shell for the desktop app
├── docs/architecture/              # The architecture spec, one file per section
├── diagnostics/                    # Live verification scripts (not part of the test suite)
├── examples/                       # Sample document for the ingestion pipeline
├── scripts/                        # Pre-commit check, sidecar smoke test, app size report
└── start_localist.sh               # Starts and stops the three development services
```

---

## Tests and checks

```bash
cd backend
source .venv/bin/activate
python -m pytest tests/ -v                                  # full suite
python -m pytest tests/routing/test_planner.py -v           # one file
python -m pytest tests/routing/test_planner.py -k <name> -v # one test
```

The tests mock inference and SQLite, so they need no running server and no API keys.

**Where tests live.** `backend/tests/` is split by the part of the backend under test:

| Folder | What it tests |
|---|---|
| `api/` | FastAPI endpoints in `main.py`: settings, files, feeds, chat turns, memory, backend switching |
| `routing/` | The Planner and the routing classifiers |
| `agents/` | ControllerAgent, ConversationalAgent, the end-to-end pipeline, warmup |
| `prompt/` | PromptBuilder, session files, KV-cache levers |
| `memory/` | MemoryManager, episodic memory, chat turns, retrieval, calibration |
| `tools/` | MCPToolDispatcher (`test_dispatch_*.py`), the localist-mcp server, GitHub / news / Hacker News / Wikipedia helpers |
| `runtime/` | Runtime clients (Ollama, oMLX, OpenRouter) and hybrid inference |
| `wiki/` | WikiAgent, wiki docs, the concept graph, built-in docs and `/help` |
| `files/` | Chat attachments, uploads and OCR |

- Add a test to the existing file for the module or feature it covers. Start a new file only for a new
  module, and put it in the matching folder.
- Shared setup goes in `tests/conftest.py` (fixtures: `app_state` to swap `main._state` fields for one
  test, `mm` for a temp-file MemoryManager) or `tests/support.py` (plain helpers such as
  `make_runtime`, `make_conv_agent`, `BACKEND_ROOT`). Never import helpers from another test file.
- A module-level `autouse` fixture applies to every test in its file, so keep it out of `conftest.py`
  unless every test in that folder needs it.

For the frontend there is no separate lint or test script; type checking is:

```bash
cd localist-ui
npm run check
```

**Pre-commit.** Run `pre-commit install` once per clone, after installing `[dev]`. The hook blocks
commits of runtime and personal data (`backend/wiki/`, `backend/raw/`, database files, `.env`) and of
private keys, on top of what `.gitignore` excludes. See [`PRIVACY.md`](PRIVACY.md) for the boundary
it enforces.

**Diagnostics.** Scripts in `diagnostics/` are read-only checks run against real, running services
to confirm or rule out how something behaves before a fix is built. They are not part of the test
suite. If one reports an unexpected result, that result is the finding; don't edit the script to
change its output.

---

## Making a change

- **Read the relevant spec section first**, starting from the index in
  [`LOCALIST-Architecture.md`](LOCALIST-Architecture.md).
- **Update the spec with the code.** Substantive edits go in the section file under
  `docs/architecture/`, never in the index. Then update that section's row in the index: bump the
  last-updated date, and revise the status and summary if the change is significant.
- **Add tests** alongside the change, and keep them free of real services and credentials. Use
  neutral placeholder values in tests, never strings shaped like real API keys.
- **Don't commit personal paths or data**: no `/Users/<name>/...` paths, and nothing from `wiki/`,
  `raw/`, databases or `.env`.
- **Add a change note** to [`CHANGELOG.md`](CHANGELOG.md) for anything a user would notice (see
  below).
- **Update the built-in docs.** If the change alters anything a page in `docs/wiki-seed/` or
  `docs/user-setup-guide/` describes (a setting, a route, a file location, a step), update that page
  in the same change. Users get these pages as answers, so a stale page means a wrong answer. Keep
  the subject in the title and description (only a page's first 500 characters are embedded), keep
  the body under 2,000 characters, and keep the front matter valid YAML: quote a value that contains
  `: `. `TestBundledPagesParse` checks the last one. A new page also needs a short label in
  `CHIP_LABELS` (`backend/src/localist/builtin_docs.py`) for its 📘 source chip; `TestChipLabels`
  checks that every page has one.
- **Forks**: please follow [`NAMING.md`](NAMING.md).

---

## Releasing

Work is pushed to the `public-beta` branch, which is the repository's default branch. Releases are
tagged there.

1. **Write the change notes.** Each user-visible change gets one bullet in `CHANGELOG.md`, written
   in plain language and ending in the exact version tag, for example `(v0.2.0)`. The release
   workflow collects every line containing that tag to build the release notes, so a missing or
   misspelled tag means the change is left out of them.
2. **Add the release to the built-in docs.** Add the version's entry to
   `docs/wiki-seed/localist-release-history.md`, so "what's new in vX.Y.Z?" has an answer.
3. **Bump the version** in both `localist-ui/package.json` and
   `localist-ui/src-tauri/tauri.conf.json` (they must match), and commit it.
4. **Tag and push.** Pushing a `vX.Y.Z` tag runs `release-macos.yml`, which builds the app, makes
   the DMG, and attaches it to a **draft** GitHub release with those notes. If the tag is moved
   while the release is still a draft, the notes are refreshed on the next run.
5. **Check and publish.** Install the draft DMG, check it, then publish the release on GitHub.
