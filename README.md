# Localist Framework

A local-first, agentic general assistant built primarily for macOS Apple Silicon. Persistent memory across sessions, live web search/fetch, indexed document search, and a deterministic priority-based router — no inference spent deciding how to route a query.

Inference-engine-agnostic: ships with oMLX, Ollama (including Ollama Cloud models) and [OpenRouter](https://openrouter.ai) (hosted chat, including free models), swappable via one config variable or live at runtime with no restart. Embeddings, when configured, always run locally — via an embedding model served by whichever backend is active: oMLX (e.g. `embeddinggemma-300m-4bit`, loaded alongside your chat model) or Ollama (e.g. `nomic-embed-text`, live-switchable from Settings with no restart). OpenRouter only does chat, so while it's active, embeddings run through local Ollama. With no embedding model configured, the framework runs zero-config on keyword (BM25) retrieval instead — real semantic-gating signal, not a degraded no-op, across every platform.

See `PRIVACY.md` for what stays local, what can leave your machine and when, and what a fresh clone actually contains; `THIRD_PARTY_LICENSES.md` for the dependency/model-weight license audit; `NAMING.md` for the naming convention forks are asked to follow.

---

## Architecture

SvelteKit frontend → FastAPI backend (port 8001). The backend's `ControllerAgent` runs each task through `Planner` (a priority-ordered rule engine, plus an explicit `/chart`/`/research` slash-command bypass ahead of it) and dispatches to `ConversationalAgent` (answers/tools) or `WikiAgent` (document ingestion). Tool calls go through `MCPToolDispatcher` to **localist-mcp** (port 8003), a standalone MCP server exposing `web_search`, `fetch_url`, `file_op`, `generate_chart`, `news_search`, `github_search`/`github_read`/`github_release`, and `hacker_news_search` tools. All inference runs through a `BaseRuntimeClient` implementation selected via `LOCALIST_RUNTIME_BACKEND` — swappable live, without a restart, via the Settings UI or `POST /settings/runtime-backend`. Episodic memory and embeddings live in SQLite (WAL mode), surviving restarts.

```
Localist UI ──HTTP──► FastAPI :8001
                          │
              Planner Priority 0 — /chart, /research
                    (explicit tool bypass)
                          │
                    ControllerAgent → Planner → RoutingPlan
                          │
        ┌─────────────────┴─────────────────┐
        ▼                                    ▼
 ConversationalAgent                    WikiAgent
   │        │                         (ingestion/diff)
   │        └── MCPToolDispatcher ──► localist-mcp :8003
   │                                    ├─ web_search (research loop upgrade)
   │                                    ├─ fetch_url
   │                                    ├─ file_op
   │                                    ├─ generate_chart
   │                                    ├─ news_search (NewsAPI → Brave fallback)
   │                                    ├─ github_search / github_read / github_release
   │                                    └─ hacker_news_search (Algolia HN Search)
   └── MemoryManager (SQLite episodic + RAG)
```

`ocr_extract` is also served by localist-mcp but bypasses this whole path — called directly by
`POST /chat/files` at upload time (Apple Vision framework + pypdfium2), never planner-routed and never
reached via `MCPToolDispatcher`'s normal chat-turn dispatch; see Attachments below.

---

## Prerequisites

- Python 3.13, Node.js
- One runtime backend: oMLX (chat model on :8000, macOS Apple Silicon only), [Ollama](https://ollama.com) (local or Ollama Cloud, :11434, any OS), or an [OpenRouter](https://openrouter.ai) API key (hosted chat with free and paid models, any OS; embeddings still need local Ollama)
- Local embeddings (optional): pick an embedding model your active backend already serves in Settings → Embedding Model — any OS with Ollama (e.g. `nomic-embed-text`), or macOS Apple Silicon with oMLX (e.g. `embeddinggemma-300m-4bit`) — no separate extra or download to install. Without one, retrieval runs keyword-only (BM25), automatically, with no configuration at all
- OCR'd PDF chat uploads (see Attachments below) require macOS on Apple Silicon (Apple Vision framework + pypdfium2); on other platforms those uploads are cleanly rejected with an explanatory error, everything else in the app is unaffected. Image uploads work everywhere: Apple Silicon uses Vision framework, other platforms fall back to a configured Ollama vision-capable chat model (`LOCALIST_OLLAMA_VISION_MODEL`)

## Installation

```bash
cd backend
python -m venv .venv
source .venv/bin/activate
pip install -e ".[ocr,chart,dev]"   # Apple Silicon: full local stack (OCR, chart tool)
# pip install -e ".[dev]"           # any OS: base install — Ollama only, keyword-only retrieval
```

`[ocr]` is Apple-Silicon-only (a platform marker makes it a no-op elsewhere); `[chart]` is
cross-platform. See `THIRD_PARTY_LICENSES.md` for the full dependency license audit — the
backend has no copyleft dependencies.

Embeddings need no separate extra or download at all — there is no bundled local embedding model.
Three supported configurations:

- **Ollama-served embeddings**: pick any embedding model already pulled in your Ollama daemon
  (e.g. `nomic-embed-text`) in Settings → Embedding Model, live with no restart — or set
  `LOCALIST_EMBEDDING_MODEL_OLLAMA` (see the Configuration table below).
- **oMLX-served embeddings** (macOS Apple Silicon): pull an embedding model such as
  `embeddinggemma-300m-4bit` from the oMLX model library and load it alongside your chat model
  (tested dual-loaded with Gemma 4 12B 4-bit), then pick it in Settings → Embedding Model (or set
  `LOCALIST_EMBEDDING_MODEL_OMLX`). You get full RAG on oMLX — semantic retrieval over wiki/raw
  documents, chat history and episodes.

Each backend keeps its own embedding model, so switching the runtime backend switches embeddings
too. Every embedding model is calibrated automatically the first time it's active, and again after an
update changes what calibration measures. Calibration covers research and memory-relevance gating, how
closely a memory must match before it's recalled, how closely a user-profile line must match before it's
added to the prompt, and how closely a document must match before it's used as a source. It takes a few
seconds, at startup or when you switch models. Where a model has hand-picked values (nomic,
EmbeddingGemma), those still win. Deciding whether a request needs a web search doesn't depend on the
embedding model at all; it uses keyword scoring that works the same for every model.
- **Keyword-only (BM25) retrieval**: the zero-config default when no embedding model is set.
  Episodic memory and RAG retrieval both fall back to hand-rolled Okapi BM25 keyword scoring, and
  semantic-gating (search-intent classification, episodic-relevance detection) resolves to its own
  BM25-calibrated fallback thresholds rather than being silently disabled — this is a fully
  supported mode, not a degraded stopgap.

**Switching embedding models** — vectors are kept per model, so switching back to a model that has
already embedded everything needs nothing at all. After switching to a model that hasn't, documents and
chat history use keyword search until you click **Re-embed Memory Now** in Settings → Embedding & Memory (`POST /memory/reembed`),
which embeds only what that model is missing (episodes fill in by themselves). Each item gets up to three
attempts; anything that still fails is listed in a warning, and that part of your memory stays on keyword
search rather than mixing two models' embeddings. Run Re-embed Memory again and only the failed items are redone.

## Running

```bash
./start_localist.sh         # starts backend, localist-mcp, and frontend
./start_localist.sh --stop  # stops all three
```

`backend/wiki/` starts empty — see `examples/` for a sample document you can ingest right away to try the raw→wiki pipeline without supplying your own documents first.

### Native macOS app (optional)

`./start_localist.sh` runs from source and is the recommended way to use every feature, including
local OCR (Vision/pypdfium2, Apple Silicon only). A native `Localist.app` is also buildable — a Tauri
shell that runs one PyInstaller-frozen program, `localist-sidecar`, twice: once as the backend and
once as localist-mcp. Local OCR is bundled, but `[chart]` (matplotlib) is not, so `generate_chart`
isn't available from the packaged app. See `backend/packaging/README.md` (build the frozen sidecar)
then `localist-ui/src-tauri/README.md` (build the `.app`). No first-run config UX yet — a fresh build defaults to the unreachable `omlx`
runtime backend, same as an unconfigured source install.

The packaged app writes its logs to `~/Library/Logs/Localist/` (Settings → Advanced → Logs → **Show logs**).

**Unsigned build — Gatekeeper will flag it.** There's no Apple Developer ID certificate behind
this build, so macOS treats `Localist.app`/the `.dmg` as from an unidentified developer. After
dragging `Localist.app` to Applications (or wherever you keep it), run this once from Terminal:

```bash
xattr -cr /Applications/Localist.app
```

Then launch normally. This strips the quarantine flag macOS attaches to anything downloaded from
the internet; once removed, Gatekeeper no longer blocks the launch. On current macOS (Sequoia and
later), **right-click → Open does not bypass this** the way it used to on older versions — it will
still report "is damaged and can't be opened," which looks alarming but isn't a sign of a broken
download; `xattr -cr` is the fix. This is expected for an unsigned OSS build.

## Configuration

Copy `backend/.env.example` to `backend/.env`. Only an API key for the active `web_search` provider — `LANGSEARCH_API_KEY` by default, or `BRAVE_API_KEY` if you switch providers — is required for full functionality; everything else has a working default. API keys and the GitHub token can also be set in the app under Settings → Advanced → API Keys, with no need to edit `.env` (the packaged app keeps its own `.env` in `~/Library/Application Support/Localist/`).

| Variable | Default | Description |
|---|---|---|
| `LOCALIST_RUNTIME_BACKEND` | `omlx` | `omlx`, `ollama` or `openrouter` — also swappable live at runtime, see below |
| `LOCALIST_CHAT_MODEL` | *(none)* | Chat model ID override — wins over any per-backend pin below. If neither is set, Localist picks a served chat model on first run and saves it as that backend's pin |
| `LOCALIST_CHAT_MODEL_OLLAMA` / `_OMLX` / `_OPENROUTER` | *(none)* | Per-backend chat model pin (OpenRouter defaults to the free `nvidia/nemotron-3-ultra-550b-a55b:free`), used when `LOCALIST_CHAT_MODEL` is unset — lets each backend remember its own model choice independently, including across a live runtime-backend switch |
| `LOCALIST_EMBEDDING_MODEL_OLLAMA` / `_OMLX` | *(none)* | Per-backend embedding model ID (set for you by Settings → Embedding Model); if set and served, it's used instead of the zero-config keyword-only (BM25) retrieval default |
| `LOCALIST_EMBEDDING_MODEL` | *(none)* | Legacy single embedding model, used only by a backend with no per-backend value; moved into the matching per-backend key automatically the first time the backend that serves it starts |
| `SEARCH_PROVIDER` | `langsearch` | `web_search` provider: `langsearch` or `brave` |
| `LANGSEARCH_API_KEY` | *(none)* | Required when `SEARCH_PROVIDER=langsearch`; without it, `web_search` fails and falls back to corpus |
| `BRAVE_API_KEY` | *(none)* | Required when `SEARCH_PROVIDER=brave`; without it, `web_search` fails and falls back to corpus |
| `NEWSAPI_API_KEY` | *(none)* | Optional — powers `news_search` (falls back to Brave-backed `web_search` without it) and the Daily News Brief Live Feed panel (individual sections degrade to "unavailable" without it, no fallback). Free Developer tier only (100 req/day); not licensed for production use |
| `GITHUB_TOKEN` | *(none)* | Optional for `github_search`/`github_read`/`github_release` (works unauthenticated at a lower rate limit); **required** for the GitHub Watch Feed Live Feed panel, for watched *and* pinned repos alike (`GET /user/subscriptions` and the per-repo releases lookup both need an authenticated identity). A classic PAT with no scopes selected is sufficient — public data only, read-only, nothing is ever written back to GitHub. Paste it into Settings → Advanced → API Keys, which checks it with GitHub before saving |
| `OPENROUTER_API_KEY` | *(none)* | Required for the `openrouter` runtime backend. Paste it into Settings → Advanced → API Keys, which checks it with OpenRouter before saving. Read only by the backend, never by localist-mcp. Free models allow 50 requests a day (1,000 after a one-time $10 credit purchase on OpenRouter); a chat turn uses about 2–3. Providers of free models may use prompts for training |
| `LOCALIST_MCP_URL` | `http://localhost:8003` | localist-mcp server URL |
| `LOCALIST_IMAGE_DESCRIPTION_MODEL` | *(automatic)* | Ollama vision model that describes images attached to a chat: blank = a model on this Mac (the hybrid local model first), `off` = Apple Vision's analysis only, or a model name (a `-cloud` model sends the image to Ollama Cloud). Settings → General → Image Understanding |
| `LOCALIST_OLLAMA_VISION_MODEL` | *(none)* | Vision-capable Ollama chat model (e.g. `llava`, `qwen2.5vl`) for image OCR on non-Apple-Silicon platforms — see Attachments above; no effect on Apple Silicon, where Vision framework is always used |
| `LOCALIST_EPISODIC_WRITE_APPROVAL` | `false` | Gate implicit memory writes behind approve/reject |
| `LOCALIST_RESEARCH_LOOP_ENABLED` | `false` | Upgrade `web_search` to a bounded search/evaluate/fetch/reformulate loop for price/spec-lookup queries — a request can also always force this loop directly with a leading `/research`, regardless of this flag (see Tools below) |
| `LOCALIST_LOG_LEVEL` | `INFO` | `DEBUG`/`INFO`/`WARNING` |

See `backend/.env.example` for the full list (embedding engine, wiki/raw directories, MCP project root, etc.).

**Live runtime-backend switching** — the active backend doesn't require a restart to change: the Settings UI (or `POST /settings/runtime-backend` directly) health-checks the target backend, swaps it in, and persists the choice to `.env`, all while the server keeps running. Each backend remembers its own chat-model pin (`LOCALIST_CHAT_MODEL_OLLAMA`/`_OMLX`/`_OPENROUTER` above), so switching back to a backend you'd previously configured doesn't lose that choice.

---

## How It Works

**Routing** — `Planner` evaluates priority rules (P0–P6) in order, no inference required: an explicit `/chart` or `/research` slash command → force that tool directly (P0, ahead of everything else); raw file/ingest → `WikiAgent`; diff keywords, or a pinned wiki page (see Attachments below) with any diff phrasing anywhere in the instruction → targeted wiki diff; memory keywords → episode write; tool signals (URL, file, search, chart) → tool dispatch; factual gaps → web search; corpus match → RAG; fallback → direct answer.

**Slash commands** — `/chart <data>` and `/research <question>` bypass the normal detection paths and force that tool directly, even on input that wouldn't otherwise trigger it (a bare `/chart` with no data still reaches the tool and degrades gracefully; `/research` runs the full search/evaluate/fetch/reformulate loop even when `LOCALIST_RESEARCH_LOOP_ENABLED` is off). An explicit, user-invoked escape hatch — normal (non-slash) instructions are routed exactly as before.

**Tools** — served over MCP/SSE by localist-mcp: `web_search` (LangSearch or Brave), `fetch_url` (readability-lxml extraction), sandboxed `file_op` (`read_file`/`write_file`/`append_file`, versioned on collision), `generate_chart` (bar/line/pie charts rendered server-side and as an interactive Chart.js widget in the UI), `news_search` (NewsAPI.org, purpose-built for news-shaped queries — headlines, breaking news — that `web_search` has no freshness/source concept for; falls back to the existing Brave-backed `web_search` on a NewsAPI miss or error), a public-GitHub crawl trio — `github_search` (repo/code search), `github_read` (README or file/directory contents via the Contents API), and `github_release` (a specific or latest release's notes, defaulting to latest; resolves a bare project name to owner/repo by chaining an internal `github_search` call, so "fetch the oMLX 0.5.3 release notes" is keyword-routable without a pasted URL) — and `hacker_news_search` (Algolia's HN Search API, public/no key; an optional `url` param pins the result to one already-known story and, only in that case, fetches its real top comments via Algolia's separate item API — added after live testing caught the model fabricating plausible-sounding commentary from a bare comment count with no real text behind it). File writes for not-yet-generated content are deferred until after the answer, then confirmed inline. A bounded research loop (search → evaluate → fetch → reformulate, capped at 3 iterations, with a relevance-aware gate that checks the candidate text actually answers the question asked rather than just containing pricing-shaped content) can upgrade `web_search` for price/spec-lookup queries a single search snippet can't resolve — automatically above a semantic-intent threshold when `LOCALIST_RESEARCH_LOOP_ENABLED` is on (off by default), or always on-demand via `/research`.

**Live Feed** — a collapsible right-side panel (collapsed by default to a slim vertical tab) surfacing daily-update content outside the normal chat flow, with three blocks — Daily News Brief, Hacker News, and GitHub Watch Feed, in that order — each independently collapsible/expandable (state persisted across reloads) on top of the whole-panel collapse. The Daily News Brief block shows the latest cached World/National/Local + 3 user-chosen special-interest topics (home country, local-area keyword, and topic picker configured under Settings), with a "Daily News Brief Refresh" link that always fetches a fresh brief from NewsAPI. The Hacker News block shows the current top 10 stories (HN's public Firebase API, no key), each linking straight to the original article (or the HN discussion page itself for a self-post with no external link); a "Hacker News Refresh" link always fetches fresh. The GitHub Watch Feed block mirrors that same refresh-link pattern: it lists the repos you watch (GitHub's native Watch feature, via `GET /user/subscriptions`) plus any repos you've *pinned* by `owner/repo` slug under Settings — pinning tracks a repo's releases independently of GitHub's Watch relationship, so it doesn't subscribe you to that repo's PR/issue emails the way clicking Watch on GitHub does. Both kinds are merged into one list (a pinned slug matching an already-watched repo is deduped, not shown twice), each row linking straight to that repo's Releases page and a small 📌 badge marking the pinned ones, cached in SQLite until the next explicit refresh; a missing or rejected `GITHUB_TOKEN` surfaces as a single inline message pointing to Settings → Advanced → API Keys rather than an error. Both the News Brief and Hacker News blocks additionally have a per-story "Ask about this" button that sends just that one item into the current chat conversation, pinned to it specifically (`news_search`'s/`hacker_news_search`'s `url` param) rather than trusting a fresh query to find the same story again — GitHub Watch has no such button, correctly, since it has no chat-callable tool behind it.

**Attachments** — the "+" button in the chat UI uploads a local file into an ephemeral, session-scoped cache injected into every subsequent prompt. Text files, images (including HEIC), and PDFs are all supported: images and PDFs are read into plain text once at upload time by local MCP tools (`read_image` for images, `ocr_extract` for PDFs) — entirely independent of whichever chat runtime backend is active, so the attach button works the same whether oMLX or Ollama is running. On Apple Silicon, both use Apple's Vision framework (images) and pypdfium2 (PDFs — text-layer extraction first, falling back to per-page rasterize+OCR for scanned PDFs); on other platforms, image uploads fall back to a configured Ollama vision-capable chat model (`LOCALIST_OLLAMA_VISION_MODEL`, prompted for verbatim text transcription — same OCR-only contract, not image captioning), while PDF uploads still require Apple Silicon. Images are more than OCR: `read_image` adds a short description by an Ollama vision model (a local one by default — see `LOCALIST_IMAGE_DESCRIPTION_MODEL`) plus Apple Vision's labels, QR/barcode contents and a face count, so a photo with no text is described rather than rejected. A "Reading image…" (or, for a PDF, "Extracting text…") state shows briefly (real OCR latency, not mocked) before the file lands in the same cache as a text upload — same budget, same prompt slot, no separate image handling anywhere downstream. A second, paperclip-icon control pins an *existing wiki page* into the same cache instead, so asking Assistant to propose a diff against a specific page hands it the real, current file content rather than the model's own (possibly stale) memory of it. Either kind bypasses Planner routing and wiki indexing entirely for as long as it's attached, and clears on backend restart.

**Chat turn editing & Compose Mode** — any completed assistant reply can be saved straight to disk. Hovering a reply reveals a pencil toggle that swaps the rendered markdown for a full-width editable textarea in place, with a filename + `.md`/`.txt` picker beneath it; editing is export-only (never rewrites the actual chat turn) and Save goes through a direct `POST /files/generated` endpoint — the same sandboxed, collision-versioned write the `file_op` tool above uses, just triggered by a user click instead of a model call, so no inference round trip. **Compose Mode** extends this across several turns: a document icon in the composer opens a persistent, drag-resizable side panel (280–800px, mirrors the left sidebar's own resize handle), and each turn gains an "Add to document" button that appends its content to one growing draft — always onto the end of whatever's there, never recomputed from the included turns, so a hand-edit is never clobbered by a later addition. The assembled document is then edited and saved as a single artifact through the same save flow. Both features are entirely frontend-side; neither adds backend state beyond the one write endpoint they share.

**Memory** — two SQLite-backed stores. Episodic memory captures typed facts (preferences, decisions, corrections, etc.) with confidence scores and a `pending → active → superseded/retracted` lifecycle; retrieval by subject, recency, or similarity — real cosine similarity where an embedding exists, hand-rolled Okapi BM25 keyword ranking otherwise (no embed_fn, or a stale corpus); retraction via semantic match, kept to a strict floor even in keyword-only mode since a false-positive retraction silently destroys the wrong memory. Every write scanned for prompt-injection/credential content before storing. A human-readable snapshot regenerates at `wiki/MEMORY.md`. The corpus (RAG) stores embeddings of wiki pages and documents, each following an OKF (Open Knowledge Framework)-aligned front-matter convention (`type` required; `title`/`description`/`resource`/`tags`/`timestamp` optional); the same cosine/BM25 split scores corpus retrieval, with results below a fixed relevance floor excluded only when the score is a genuine cosine similarity — a BM25 match is included on rank alone, since its raw score isn't on a comparable scale. A per-directory `index.md` and a dated `logs.md` changelog are deterministically regenerated from on-disk state after every write, never model-authored. `MEMORY.md`/`index.md`/`logs.md` are structural/generated files, always excluded from RAG indexing, the graph, and the attachment picker. A user profile (`wiki/users/user_name.md`) is embedded line-by-line and injected only where relevant (cosine ≥ 0.45).

**Episode browsing** — a three-pane `/episodes` view (Filters / Episode list / Episode detail) for searching past chat turns as a semantic event stream rather than a linear log: keyword or embedding-similarity search over `chat_turns`, filters by conversation, date range, and tool-result presence, and a detail pane that renders tool-result turns inline — charts, wiki diffs (reviewable and directly applicable from the pane), and research-loop step chains — alongside a read-only "Related Memory" overlay of episodic-memory facts semantically related to that turn's own content (not just facts stamped with that exact turn's id, which is sparse and usually empty). Supersedes the earlier, narrower `/history` tab.

**Prompt layout** — fixed 7-slot structure (identity, persona, episodic+profile, RAG, tool results, working memory, instruction). Identity and persona form one system message shared by every chat reply and working-state update, so the engine can reuse it from its prompt cache; everything after it changes each turn. On a block-based cache like oMLX's, that reuse only happens once the system message fills a whole block (1,024 tokens on Gemma 4 12B) — Settings → Chat Model shows whether it does. Local working-memory budget is sized from the active model's real context window (oMLX's reported `max_model_len`) rather than a fixed turn count; on oMLX, working-memory turns are sent as separate messages, mirroring oMLX's own client.

---

## Project Structure

```
localist/
├── backend/
│   ├── pyproject.toml            # Dependency source of truth (base + mlx/ocr/chart/dev extras)
│   ├── src/localist/              # Installable package (pip install -e .), src/ layout
│   │   ├── main.py                  # FastAPI entry, port 8001
│   │   ├── controller_agent.py      # Task orchestration
│   │   ├── planner.py               # Routing rules (P0–P6)
│   │   ├── conversational_agent.py  # Prompt assembly, RAG, tools
│   │   ├── wiki_agent.py            # Document ingestion / diff
│   │   ├── prompt_builder.py        # 7-slot prompt assembler
│   │   ├── mcp_tool_dispatcher.py   # MCP/SSE client to localist-mcp; research loop
│   │   ├── memory_manager.py        # Episodic + RAG memory
│   │   ├── bm25.py                  # Okapi BM25 keyword scorer (no-embedding fallback)
│   │   ├── episodic_extractor.py    # Episode extraction
│   │   ├── content_safety.py        # Pre-write content scanner
│   │   ├── embedding_engine.py      # Local embedding engine
│   │   ├── runtime_factory.py       # Backend selection (omlx/ollama/openrouter), live-swappable
│   │   ├── chart_tool_schema.py     # generate_chart argument extraction/validation
│   │   ├── news_brief.py            # Daily News Brief: NewsAPI calls, formatting (Live Feed panel)
│   │   ├── github_watch.py          # GitHub Watch Feed: watched-repo releases (Live Feed panel)
│   │   ├── hacker_news.py           # Hacker News: top-stories feed (Live Feed panel)
│   │   └── mcp_server/              # localist-mcp — port 8003 (web_search, fetch_url, file_op, generate_chart, news_search, github_search/github_read/github_release, hacker_news_search, ocr_extract, read_image)
│   ├── wiki/                    # Persona, user profile, indexed pages, MEMORY.md/index.md/logs.md (gitignored, empty on a fresh clone)
│   └── tests/                   # Unit + integration tests by phase
├── diagnostics/                 # Read-only live-verification scripts (not part of the test suite)
├── examples/                    # Sample document + walkthrough for the raw→wiki ingestion pipeline
└── localist-ui/                 # Frontend
```

## Development

```bash
cd backend
source .venv/bin/activate
python -m pytest tests/ -v
```

Run `pre-commit install` once per clone (after `pip install -e ".[dev]"`) — it wires in a hook that blocks accidentally committing runtime/personal data (`backend/wiki/`, `backend/raw/`, database files, `.env`) or stray credentials, on top of what `.gitignore` already excludes. See `PRIVACY.md` for the full boundary this enforces.

Tests are organized by phase (memory substrate, routing, controller dispatch, extraction, tool dispatcher, integration, content safety, REST API) and mock inference/SQLite — no live server or API keys required.

---

## Roadmap

**Done**
- ✅ Localist CLI launcher; MCP migration off legacy dispatcher/Fetcher
- ✅ Identity continuity + user profile injection
- ✅ Graph retrieval layer (SQLite schema v6)
- ✅ Ollama runtime backend (incl. Cloud), real `/api/embed`, cross-platform embeddings
- ✅ Wiki diff review/apply UI with pre-write snapshots (30-day undo)
- ✅ Episodic memory hardening — cosine retrieval, write-approval gate, semantic retraction
- ✅ KaTeX math rendering in chat output
- ✅ oMLX multi-turn prompt caching, sized from real context window
- ✅ Live-switchable runtime backend with per-backend chat-model pinning
- ✅ `generate_chart` tool with interactive Chart.js rendering
- ✅ Bounded research loop with relevance-aware answer gate
- ✅ `/chart` and `/research` slash commands
- ✅ Chat attachments can pin an existing wiki page, not just upload a file
- ✅ OKF-aligned wiki front matter, generated `index.md`/`logs.md`
- ✅ Episode Browsing UI (`/episodes`) — semantic chat-history search, tool-result rendering
- ✅ `news_search` tool (NewsAPI, falls back to Brave `web_search`)
- ✅ Daily News Brief Live Feed panel, always-fresh regeneration
- ✅ Related Memory panel now does real semantic similarity, not exact-turn matching
- ✅ Hand-rolled BM25 keyword scoring (`backend/bm25.py`) replacing Jaccard, for corpus + episodic recall when no embedding is available
- ✅ Generalize the bullet/diff-marker collision edge case
- ✅ GitHub integration: Watch Feed Live Feed panel (watched-repo releases, plus repos pinned by `owner/repo` slug independently of GitHub's Watch relationship) + `github_search`/`github_read`/`github_release` crawl tools, the latter keyword-routable without a pasted URL
- ✅ Hacker News integration: top-stories Live Feed panel block + `hacker_news_search` crawl tool (Algolia HN Search, URL-pinning + real comment grounding); per-block Live Feed collapse/expand
- ✅ Local OCR service — chat image (incl. HEIC) and PDF uploads extracted to text at upload time via a local `ocr_extract` MCP tool (Apple Vision framework + pypdfium2), independent of the active chat runtime backend
- ✅ Cross-platform image OCR — a configured Ollama vision-capable chat model as a second `OCRProvider`, so image uploads work on non-Apple-Silicon platforms too (PDFs still require Apple Silicon)
- ✅ Per-turn "Save as" — edit any assistant reply in place and save it to disk as `.md`/`.txt`, no model round trip
- ✅ Compose Mode — accumulate multiple turns into one document in a persistent, drag-resizable side panel, then save the assembled draft as a single file
- ✅ Native macOS `.app` packaging — both backend services frozen with PyInstaller (base-only: no MLX/Vision/pypdfium2 bundled) and wrapped in a Tauri shell that spawns/kills them; see `backend/packaging/README.md` and `localist-ui/src-tauri/README.md`
- ✅ **oMLX embeddings** — load an embedding model (e.g. `embeddinggemma-300m-4bit`) alongside the chat model on oMLX for full RAG; verified dual-loaded with Gemma 4 12B 4-bit
- ✅ **Re-embed Memory** — one Settings button re-embeds documents, chat history and episodes after an embedding-model switch; partial failures are reported, not hidden
- ✅ Fixes (v0.1.3): Settings no longer opens blank at launch (it now waits for the backend, with a short "Waiting for the Localist backend to start…" note, then fills in by itself); chat history is now re-embedded along with everything else, where before its search quietly stayed on keyword matching
- ✅ **Embedding model per backend** (v0.1.4) — Ollama and oMLX each keep their own, chosen in Settings for either backend; switching the runtime backend switches embeddings with it
- ✅ **Vectors kept per model** (v0.1.4) — switching back to an embedding model you've used before needs no re-embed; Re-embed Memory only fills in what the active model is missing
- ✅ **Memory recall tuned per embedding model** (v0.1.4) — how closely a memory must match to be recalled is set per model (measured, then calibrated automatically for new models), so EmbeddingGemma stops dropping half its right matches and nomic stops pulling unrelated memories into answers
- ✅ Fixes (v0.1.4): facts recalled for your question are no longer crowded out by recent preferences; the Chat Model dropdown shows the model actually in use; Episodes, Memory, the Live Feed and the Memory badge load once the backend is up instead of staying empty after a slow start; Ollama with no chat model set no longer crashes at startup
- ✅ **User-profile matching tuned per embedding model** (v0.1.5) — how closely a profile line must match before it's added to the prompt is now set per model, like memory recall, so off-topic questions stop picking up unrelated profile lines; every embedding model is calibrated automatically when it becomes active, at startup too, and again after an update that changes calibration
- ✅ Fixes (v0.1.5): new or edited documents now show up in answers to questions you'd already asked (cached document-search results were never cleared); your user profile no longer comes back whole as a document-search result, only as the individual lines that match your question
- ✅ **Web-search detection works the same for every embedding model** (v0.1.5) — whether a request needs a web search is now decided by keyword scoring on short command-style phrasings ("look up …", "search github for …", "research …"), not by embedding similarity, which didn't separate search requests from other messages on any model; long pasted messages and "look at this image" no longer trigger searches
- ✅ **Document matching tuned per embedding model** (v0.1.5) — how closely a document must match before it's used as a source is set per model, like memory recall, so EmbeddingGemma stops dropping half of its right documents and embeddinggemma-2 stops pulling documents into every answer
- ✅ Fixes (v0.1.5): the "episodic" chip under a reply now appears when memories were actually used, not only when the question sounded personal; questions like "what's wrong with this regex" no longer count as memory questions
- ✅ Fixes (v0.1.5): the same document no longer fills several answer sources when it was indexed under two paths; index entries for raw files deleted outside the app are removed at startup; a backend pointed at another wiki folder (`LOCALIST_WIKI_DIR`) now reads the user profile and writes `MEMORY.md` there
- ✅ Fixes (v0.1.5): MSN news links now open the original article (Engadget, GameRant, …) instead of failing; pages that only load with JavaScript get an honest "can't be read" message instead of a misleading 404; when a page can't be fetched, the reply now gives the real reason rather than the backup fetcher's error
- ✅ **Connect GitHub from Settings** (v0.1.6) — paste your GitHub token into Settings → API Keys instead of editing `.env`. It's checked with GitHub before saving, so an expired, revoked or fine-grained token is refused and your working one stays in place, and you see when the new one expires. A successful save refreshes the GitHub Watch Feed right away.
- ✅ **API keys take effect without a restart** (v0.1.6) — a key saved in Settings now reaches web search, news and GitHub tools immediately.
- ✅ Fixes (v0.1.6): the GitHub Watch Feed now explains a missing or rejected token and points to Settings, instead of showing a raw `401` error; pasted API keys are trimmed, and ones with spaces or line breaks are refused.
- ✅ **OpenRouter as a chat backend** (v0.1.6) — pick OpenRouter in Settings → Runtime Backend and chat with its free models (Nemotron 3 Ultra by default), a free option now that Ollama Cloud's free plan has ended. Paste your key into Settings → API Keys, where it's checked before saving. Free models allow 50 requests a day (1,000 after a one-time $10 credit purchase); the status bar shows how many are left, and Settings notes that providers of free models may use prompts for training.
- ✅ **Embeddings stay local with a hosted chat model** (v0.1.6) — while OpenRouter handles chat, memory and document search still embed on your Mac through Ollama. If Ollama isn't running, the chat view says so and search uses keyword matching until it starts, then switches back by itself.
- ✅ Fixes (v0.1.6): clear messages in the chat view when a free model is busy at its provider, the daily or per-minute free limit is reached, or the OpenRouter key is missing or rejected.
- ✅ **Garbled or empty replies are caught and retried** (v0.1.6) — some free hosted models sometimes end a reply after a few junk characters, return nothing, or say "Let me search for that…" and stop. Localist now spots these, clears them from the chat, and asks the model once more; if the second reply is also unusable, you get a short "couldn't answer — please ask again" message instead of the junk. Each saved answer also records which model wrote it, why the reply ended and how many tokens it used.
- ✅ **"Tell me more" reads the story you clicked** (v0.1.6) — a News Feed story now always gets its own article fetched, even when the news search only turns up another site's copy of it. If the search results are other outlets' reports, the model is told so.
- ✅ **Log files for the desktop app** (v0.1.6) — the backend, tools and app now keep size-capped logs in `~/Library/Logs/Localist/`, and Settings → Logs → **Show logs** opens the folder. Logs stay on your Mac; they include your questions and the pages fetched, never API keys.
- ✅ **Faster oMLX replies: a persona long enough to cache** (v0.1.7) — oMLX only reuses its prompt cache in whole blocks, and on Gemma 4 12B a block is 1,024 tokens, more than the old 500-token persona limit allowed, so none of it was reused. The persona limit is now 1,200 tokens, and Settings → Chat Model shows how much of it each reply reuses, with a warning when it's too short to be cached. In a 4-turn test chat, oMLX reused 46% of its prompt instead of 8%.
- ✅ **Keep the model loaded (Ollama)** (v0.1.7) — Settings → Chat Model → **Keep model loaded** sets how long Ollama keeps the chat model in memory after your last message: from 1 minute (frees the memory quickly) up to always (the first message after a break doesn't wait for a reload). Off by default: Ollama uses its own default, 5 idle minutes unless you've set `OLLAMA_KEEP_ALIVE`, and switching back to Off restores that default.
- ✅ **Hybrid inference (Ollama)** (v0.1.7) — Settings → **Hybrid Inference — Ollama** answers on a local model (e.g. Gemma 4 12B) until a conversation grows past a token limit you choose (4,000 by default), then moves that conversation to an Ollama Cloud model (e.g. `gemma4:31b-cloud`), which reads long prompts far faster and keeps much more of the conversation in view. A new chat starts local again, embeddings stay on your Mac, and if the cloud model fails the local one answers instead. The top bar shows **Ollama Local** or **Ollama Cloud**, and the chat notes when a conversation moves. Off by default.
- ✅ **Fewer Ollama Cloud web fetches** (v0.1.7) — when Localist's own page reader can't open a link, it now tries once more if the problem looks temporary, then falls back to your Brave or LangSearch web search instead of Ollama Cloud's web fetch: it reads another copy of the page if the search finds one, or uses the search results, and the model is told it isn't the page you asked for. Article text added to search answers comes only from your own reader. Ollama Cloud's web fetch is used only when no Brave or LangSearch key is saved.
- ✅ **Wikipedia, no account needed** (v0.1.8) — mention Wikipedia ("what does Wikipedia say about the transistor") or type `/wikipedia <topic>` and Localist reads the best-matching article and its cited sources, falling back to a web search if nothing matches. Wikipedia links you paste, or that come up in search results, are now read cleanly through Wikipedia's free public API instead of scraped — whole article, reference lists dropped, and a link to a section puts that section first. Every answer built on it credits Wikipedia (CC BY-SA). Only the full word "wikipedia" triggers this; "wiki" still means your own wiki. **Settings → Advanced → Wikipedia** turns it off, or adds a short Wikipedia background to ordinary web searches when one article clearly matches (off by default, since it can occasionally pick the wrong article); changes apply from your next message. When Wikipedia is off, or has no matching article, the answer says so instead of crediting Wikipedia for what it didn't read.
- ✅ **`/research` works for any question, not just prices** (v0.1.8) — research mode used to check whether a page gave "a specific number", so research on anything other than a price or spec couldn't succeed and gave up after three rounds. Price and spec questions work exactly as before; every other question now gets a check for a direct answer, a short Wikipedia background when one clearly matches, and up to two of that article's cited sources to read if the web results fall short.
- ✅ **Chat labels for slash commands** (v0.1.8) — replies to `/research` and `/chart` showed "P6 · Inference" in the route label, as if no tool had run. They now show the command that ran (`P0 · /research`, `P0 · /chart`, `P0 · /wikipedia`), and replies that used Wikipedia show `P3 · Wikipedia`.
- ✅ **Up-to-date `.env.example`** (v0.1.8) — `LOCALIST_OLLAMA_URL` now defaults to `http://localhost:11434` instead of blank (a blank value left the Ollama backend unable to connect), `LOCALIST_OMLX_URL` and the four hybrid-inference settings are listed, and the retired `LOCALIST_EMBEDDING_ENGINE_ENABLED` setting is gone.
- ✅ **Simpler Settings** (v0.1.8) — Settings is split into **General** (backend, chat model, assistant name, embeddings, data retention, streaming, theme, font size) and **Advanced** (API keys, Wikipedia, pinned GitHub repos, Daily News Brief, server URL, logs). The embedding model and Re-embed Memory now share one card, and LangSearch, Brave and NewsAPI each get a link to the page where you create a key, like GitHub and OpenRouter already had. Card hints are rewritten in plain language instead of naming API routes and spec sections.
- ✅ **Hacker News "Tell me more" finds the story** (v0.1.9) — clicking **Tell me more** on a Hacker News story in the Live Feed used to come back empty, because the whole sentence was sent to Hacker News' search instead of the story's title. It now reads the story you clicked directly, with its top comments, even if Hacker News has renamed it since the feed last refreshed. Questions you type, like "what is Hacker News saying about MiniMax M4", search for just the topic, "what's on Hacker News today?" shows today's front page, and when nothing matches, the reply says so instead of promising to search.
- ✅ **Localist can see your images** (v0.1.9) — attach a photo or screenshot to a chat and Localist now understands what's in it, not just the text. A vision model writes a short description, and your Mac's own image analysis adds what it recognises, any QR codes or barcodes, how many faces there are, and any text. Photos with no text in them used to be turned away; now they work. By default the description comes from a model on your Mac, so your photos stay there; you can switch it off or pick a different model, including a cloud one, in **Settings → General → Image Understanding**. Works with every chat backend.
- ✅ **Smaller download and install** (v0.1.9) — the desktop app takes less than half the disk space it did (189 MB → about 82 MB). Its two background services each carried their own copy of Python and every library, some files were stored two or three times over, and it shipped libraries it never uses. The two services now share one copy, each file is stored once, and the unused libraries are left out. Nothing about how the app works has changed.
- ✅ **Fresh installs work again** (v0.1.9) — a library FastAPI depends on (`opentelemetry-api` 1.46.0, released 2026-12-04) changed in a way FastAPI doesn't handle yet, so on a fresh install every request to the backend failed. Localist now stays on the previous version until FastAPI catches up. Existing installs weren't affected.

**Open**
- ⬜ Native `.app`: first-run config UX (a fresh app defaults to unreachable `omlx`), code signing/notarization, `tauri build` auto-triggering the PyInstaller build
