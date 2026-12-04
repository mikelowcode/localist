# Packaging — PyInstaller (Phase B of native `.app` packaging)

Freezes the backend (`localist.main`) and `localist-mcp`
(`localist.mcp_server.main`) into one standalone program,
`localist-sidecar`, that runs either service:

```bash
localist-sidecar backend   # port 8001 (run_backend.py)
localist-sidecar mcp       # port 8003 (run_mcp_server.py)
```

The Tauri app starts it twice, once per service. Until 2026-12-04 these
were two separate builds (`localist-backend`, `localist-mcp`), each with its
own copy of Python and every shared library; one build stores them once
(about 37 MB smaller).

- The bundle includes the `[ocr]` extra (Apple Vision via pyobjc,
  pypdfium2, Pillow) for localist-mcp's `ocr_extract`, so image and PDF
  uploads work in the packaged app. The extra was originally left out for
  license footprint (PyMuPDF, AGPL); PyMuPDF was replaced by pypdfium2
  (Apache-2.0/BSD-3), and pyobjc and Pillow are permissive, so that no
  longer applies — see §22.14.
- The backend process never loads the OCR libraries: every import of them
  in `backend/src/localist/` is deferred, and each service's imports happen
  inside its own `main()`. `scripts/smoke_test_sidecar.sh` checks this.

`[chart]` (matplotlib) is not shipped — `generate_chart` is unavailable in
the packaged app.

## Build from a clean venv with only `[ocr]` — not `backend/.venv`

This matters more than it looks. PyInstaller's static analysis bundles
anything syntactically importable anywhere in the source tree,
**regardless of whether that code path actually runs** — a deferred
`import mlx_embeddings` inside a function body is still found and
bundled, exactly like a module-level one. Building from `backend/.venv`
(which has every extra installed for day-to-day development) pulls in
MLX, PyMuPDF, OpenCV, transformers, pyarrow — over 500MB of dependencies
that were never supposed to ship, discovered the hard way during Phase B.

```bash
cd backend
python3 -m venv .venv-packaging      # separate from .venv, gitignored
source .venv-packaging/bin/activate
pip install -e ".[dev,packaging,ocr]"    # base + [ocr] + pytest/pre-commit + pyinstaller — no chart
```

## Build

```bash
cd backend/packaging
source ../.venv-packaging/bin/activate
pyinstaller -y --clean localist-sidecar.spec
```

`--clean` empties PyInstaller's cache of processed binaries
(`~/Library/Application Support/pyinstaller/`). Without it, a build can reuse
a cached file from a different pyobjc version: pyobjc 12.2.2 names Quartz's
module `_coregraphics.so` and newer versions `_CoreGraphics.so`, the same path
on macOS's case-insensitive disk. A stale copy fails only at the first image
upload ("dynamic module does not define module export function
(PyInit__coregraphics)"), not at startup or in the smoke test; seen
2026-12-04 after a fresh-venv build on the same Mac. CI starts with an empty
cache.

Output: `dist/localist-sidecar/` — a onedir build (not onefile:
near-instant startup, and a missing-module error is far easier to diagnose
than in a single self-extracting executable).

Then smoke-test it (from the repo root; quit Localist first, it needs
ports 8001 and 8003):

```bash
scripts/smoke_test_sidecar.sh backend/packaging/dist/localist-sidecar/localist-sidecar
```

It starts both services in a throwaway folder, waits for `/health` on
both, and checks the backend process has no OCR libraries loaded.

## Libraries left out on purpose

The spec has an `UNUSED_EXCLUDES` list (`cryptography`, `jwt`, `rich`,
`pygments`, `setuptools`, `pkg_resources`, `_distutils_hack`, `pytest`,
`_pytest`). PyInstaller's static analysis reaches them through optional
or build/test-only imports, but nothing Localist runs imports them — the
spec comment says where each one comes from. Leaving them out saves about
33 MB. The release workflow's "Check excluded modules" step fails the
build if a new dependency brings any of them back; if a real feature ever
needs one, take it off the list in the spec and in that step.

## Bundling into Localist.app: restore the symlinks

Tauri copies `dist/localist-sidecar/` into the `.app` as
`bundle.resources`, and that copy follows symlinks: a link to a file
becomes a second full copy, and a link to a folder is dropped. Left as is,
the sidecar stores the 6.4 MB Python binary three times and Pillow's image
libraries twice — about 19 MB of the app. After `npm run tauri:build`, put the links back, then re-sign (the
signature has to cover the final bundle):

```bash
APP=localist-ui/src-tauri/target/release/bundle/macos/Localist.app
scripts/relink_sidecar_symlinks.sh "$APP"     # from the repo root
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP"
scripts/report_app_size.sh "$APP"             # sizes + duplicate files left
scripts/smoke_test_sidecar.sh "$APP/Contents/Resources/localist-sidecar/localist-sidecar"
```

The script only replaces a copy that is identical to what the link points
at, and stops on anything else. The release workflow runs the same steps
(`release-macos.yml`, "Restore sidecar symlinks").

## Run

```bash
./dist/localist-sidecar/localist-sidecar backend   # port 8001
./dist/localist-sidecar/localist-sidecar mcp       # port 8003
```

Both respect the same env vars as the source-tree app (`LOCALIST_RUNTIME_BACKEND`,
`LOCALIST_CHAT_MODEL`, etc. — see `backend/.env.example`), read from the
process environment and from `.env` in the data root (`paths.py`, below).

For local testing without writing to your real
`~/Library/Application Support/Localist`, set `LOCALIST_BACKEND_ROOT` to
a scratch directory **and start it from a folder with no `.env`** — not
from `backend/`. The backend's settings also read `.env` from the current
directory, and the dev `backend/.env` points `LOCALIST_MEMORY_DB`,
`LOCALIST_WIKI_DIR` and `LOCALIST_RAW_DIR` at the real data, overriding
`LOCALIST_BACKEND_ROOT`. (The packaged app starts from `/`, so it isn't
affected.) `scripts/smoke_test_sidecar.sh` handles both.

To smoke-test a frozen localist-mcp next to an installed, running Localist
(which already holds port 8003), move it to another port and sandbox its
uploads: `LOCALIST_MCP_PORT=8013 LOCALIST_MCP_UPLOAD_ROOT=/tmp/ocr-test
./dist/localist-sidecar/localist-sidecar mcp`, then call `ocr_extract` over MCP SSE at
`http://127.0.0.1:8013/sse` on an image, a text-layer PDF and a scanned
(image-only) PDF placed in `/tmp/ocr-test/chat_uploads/`. The scanned PDF is
the one that matters most — it is the only path that needs Pillow.

## Where a frozen build's data lives

`localist/paths.py` centralizes this (previously 13 independent
`Path(__file__)`-based computations scattered across the codebase — see
its module docstring for the full story). Two distinct roots:

- **`get_backend_root()`** — user-writable data: `wiki/`, `raw/`,
  `generated_files/`, the SQLite db, logs. Frozen default:
  `~/Library/Application Support/Localist` (created on first run).
  Override: `LOCALIST_BACKEND_ROOT`.
- **`get_resource_root()`** — read-only, ship-with-the-app resources:
  `SCHEMA.md` and `templates/`, which `WikiAgent` requires to exist
  (validated, not best-effort). Frozen default: PyInstaller's own bundle
  extraction directory (`sys._MEIPASS`), populated via the `.spec`
  file's `datas`. Override: `LOCALIST_RESOURCE_ROOT`.

Both fall back to the source tree's `backend/` directory when not frozen
— unchanged from before this centralization.

## What's verified so far (Phase B)

Both frozen executables start cleanly, respond on their real ports, and
a real raw-document ingestion (`POST /task` with `context.raw_path`) run
end-to-end against the frozen backend — Ollama as the runtime backend,
producing a real OKF-formatted wiki page on disk. Not yet
covered: Tauri sidecar spawning (Phase C), first-run config UX (Phase D),
code signing / Gatekeeper (Phase E).
