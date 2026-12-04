# Third-Party Licenses

Localist's own code is MIT-licensed (see `LICENSE`). This file audits the
licenses of everything it depends on — backend (Python), `localist-mcp`
(Python), `localist-ui` (npm) — plus the model weights the code downloads
at runtime, which are **not** covered by the MIT license above and carry
their own terms.

Audited 2026-08-30 by inspecting each installed package's own metadata
(`pip show`, `pip-licenses --from=mixed`) and, for the frontend, a full
`npm install` + `license-checker` run against `localist-ui`'s actual
resolved dependency tree — not just the top-level `package.json` entries.
Updated 2026-09-12: `pymupdf` replaced by `pypdfium2` (see below).

This lists dependencies, which is more than the desktop app ships. Since
2026-12-04 the packaged app's sidecar leaves out `cryptography`, `PyJWT`,
`Pygments`, `rich`, `setuptools` and `pytest`, which are installed but never
run (`backend/packaging/localist-sidecar.spec`, architecture §22.15). They
stay listed here because they are still dependencies of the source install.

## Backend / `localist-mcp` (Python)

All direct and transitive dependencies are permissively licensed
(MIT / BSD / Apache-2.0 / ISC / MPL-2.0 / PSF) — **no copyleft dependencies
remain.**

| Package | Version | License | Used for |
|---|---|---|---|
| `pypdfium2` | 5.13.0 | Apache-2.0 OR BSD-3-Clause | PDF text-layer extraction + page rasterization in the local OCR service (`mcp_server/ocr.py`), wraps Google's PDFium |

**Resolved 2026-09-12:** `pymupdf` (AGPL-3.0-or-later / Artifex commercial)
was the one copyleft dependency in this repo, used for PDF text-layer
extraction and per-page rasterization in `mcp_server/ocr.py`'s
`_extract_pdf` (the scanned-PDF OCR fallback path). Replaced with
`pypdfium2`, which covers both roles PyMuPDF played — no split across a
separate text-extraction library (`pypdf`/`pdfminer.six`) and a separate
rasterizer was needed, and no Poppler/GPL system-binary exposure either,
since PDFium is bundled as prebuilt binaries under pypdfium2's own
Apache-2.0/BSD-3-Clause license. Verified as a drop-in: full backend test
suite (1599 tests) passes with `pymupdf` fully uninstalled.

`sentencepiece` (0.2.1) reports no license classifier in package metadata
(`UNKNOWN`) — its actual license is Apache-2.0, publicly documented at
https://github.com/google/sentencepiece; metadata gap only, not a real
concern.

Full audited list (via `pip-licenses --from=mixed` against a clean
`backend/.venv`):

| Name | Version | License |
|---|---|---|
| Jinja2 | 3.1.6 | BSD License |
| MarkupSafe | 3.0.3 | BSD-3-Clause |
| PyJWT | 2.13.0 | MIT |
| PyYAML | 6.0.3 | MIT License |
| Pygments | 2.20.0 | BSD-2-Clause |
| aiohappyeyeballs | 2.6.2 | Python Software Foundation License |
| aiohttp | 3.14.1 | Apache-2.0 AND MIT |
| aiosignal | 1.4.0 | Apache Software License |
| annotated-doc | 0.0.4 | MIT |
| annotated-types | 0.7.0 | MIT License |
| anyio | 4.13.0 | MIT |
| attrs | 26.1.0 | MIT |
| certifi | 2026.5.20 | Mozilla Public License 2.0 (MPL 2.0) |
| cffi | 2.0.0 | MIT |
| chardet | 7.4.3 | 0BSD |
| charset-normalizer | 3.4.7 | MIT |
| click | 8.4.1 | BSD-3-Clause |
| contourpy | 1.3.3 | BSD License |
| cryptography | 49.0.0 | Apache-2.0 OR BSD-3-Clause |
| cssselect | 1.4.0 | BSD-3-Clause |
| cycler | 0.12.1 | BSD License |
| datasets | 5.0.0 | Apache Software License |
| dill | 0.4.1 | BSD License |
| fastapi | 0.136.3 | MIT |
| filelock | 3.29.3 | MIT |
| fonttools | 4.63.0 | MIT |
| frozenlist | 1.8.0 | Apache-2.0 |
| fsspec | 2026.4.0 | BSD-3-Clause |
| h11 | 0.16.0 | MIT License |
| hf-xet | 1.5.1 | Apache-2.0 |
| httpcore | 1.0.9 | BSD-3-Clause |
| httptools | 0.8.0 | MIT |
| httpx | 0.28.1 | BSD License |
| httpx-sse | 0.4.3 | MIT |
| huggingface_hub | 1.18.0 | Apache Software License |
| idna | 3.17 | BSD-3-Clause |
| iniconfig | 2.3.0 | MIT |
| jsonschema | 4.26.0 | MIT |
| jsonschema-specifications | 2025.9.1 | MIT |
| kiwisolver | 1.5.0 | BSD License |
| llguidance | 1.7.6 | MIT |
| lxml | 6.1.1 | BSD-3-Clause |
| lxml_html_clean | 0.4.5 | BSD-3-Clause |
| markdown-it-py | 4.2.0 | MIT License |
| matplotlib | 3.11.1 | Python Software Foundation License |
| mcp | 1.28.1 | MIT License |
| mdurl | 0.1.2 | MIT License |
| miniaudio | 1.71 | MIT License |
| mlx | 0.31.2 | MIT |
| mlx-audio | 0.4.4 | MIT |
| mlx-lm | 0.31.3 | MIT |
| mlx-metal | 0.31.2 | MIT |
| mlx-vlm | 0.6.3 | MIT License |
| multidict | 6.7.1 | Apache License 2.0 |
| multiprocess | 0.70.19 | BSD License |
| numpy | 2.4.6 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| opencv-python | 4.13.0.92 | Apache Software License |
| packaging | 26.2 | Apache-2.0 OR BSD-2-Clause |
| pandas | 3.0.3 | BSD License |
| pillow | 12.2.0 | MIT-CMU |
| pluggy | 1.6.0 | MIT License |
| propcache | 0.5.2 | Apache Software License |
| protobuf | 7.35.0 | 3-Clause BSD License |
| psutil | 7.2.2 | BSD-3-Clause |
| pyarrow | 24.0.0 | Apache-2.0 |
| pycparser | 3.0 | BSD-3-Clause |
| pydantic | 2.13.4 | MIT |
| pydantic-settings | 2.14.1 | MIT |
| pydantic_core | 2.46.4 | MIT |
| pypdfium2 | 5.13.0 | Apache-2.0 OR BSD-3-Clause |
| pyobjc-core | 12.2.1 | MIT |
| pyobjc-framework-Cocoa | 12.2.1 | MIT |
| pyobjc-framework-CoreML | 12.2.1 | MIT |
| pyobjc-framework-Quartz | 12.2.1 | MIT |
| pyobjc-framework-Vision | 12.2.1 | MIT |
| pyparsing | 3.3.2 | MIT |
| pytest | 9.1.1 | MIT |
| python-dateutil | 2.9.0.post0 | Apache Software License; BSD License |
| python-dotenv | 1.2.2 | BSD-3-Clause |
| python-multipart | 0.0.32 | Apache-2.0 |
| readability-lxml | 0.8.4.1 | Apache License 2.0 |
| referencing | 0.37.0 | MIT |
| regex | 2026.5.9 | Apache-2.0 AND CNRI-Python |
| requests | 2.34.2 | Apache Software License |
| rich | 15.0.0 | MIT License |
| rpds-py | 2026.6.3 | MIT |
| safetensors | 0.8.0 | Apache Software License |
| scipy | 1.17.1 | BSD License |
| sentencepiece | 0.2.1 | Apache-2.0 (see note above re: metadata gap) |
| shellingham | 1.5.4 | ISC License (ISCL) |
| six | 1.17.0 | MIT License |
| sounddevice | 0.5.5 | MIT |
| sse-starlette | 3.4.5 | BSD-3-Clause |
| starlette | 1.2.0 | BSD-3-Clause |
| tokenizers | 0.22.2 | Apache Software License |
| tqdm | 4.68.2 | MPL-2.0 AND MIT |
| transformers | 5.11.0 | Apache 2.0 License |
| typer | 0.25.1 | MIT |
| typing-inspection | 0.4.2 | MIT |
| typing_extensions | 4.15.0 | PSF-2.0 |
| urllib3 | 2.7.0 | MIT |
| uvicorn | 0.48.0 | BSD-3-Clause |
| uvloop | 0.22.1 | Apache Software License; MIT License |
| watchfiles | 1.2.0 | MIT License |
| websockets | 16.0 | BSD-3-Clause |
| xxhash | 3.7.0 | BSD License |
| yarl | 1.24.2 | Apache-2.0 |

Some rows above (`mlx`, `mlx-audio`, `mlx-lm`, `mlx-metal`, `mlx-vlm`,
`datasets`, `pyarrow`, `opencv-python`, `scipy`, etc.) are incidental to
this dev venv — pulled in transitively by other local tooling (`transformers`
and friends), not by anything `backend/pyproject.toml` itself declares —
included here for completeness since they ship into the same environment,
not because this repo depends on them directly.

## Frontend (`localist-ui`, npm)

98 production dependencies audited via `license-checker` against a real,
freshly-installed `node_modules` (not just declared `package.json` entries).
All permissive:

| License | Count |
|---|---|
| MIT | 77 |
| ISC | 13 |
| Apache-2.0 | 4 |
| CC0-1.0 | 1 |
| BSD-3-Clause | 1 |
| 0BSD | 1 |

No copyleft dependencies on the frontend.

## Model weights — not covered by the MIT license

Localist's code is MIT-licensed; the model weights it downloads and runs
are separate works under their own terms, chosen at install/runtime by
whichever backend and models the user configures.

Chat models (oMLX/Ollama) and any Ollama-served embedding model
(e.g. `nomic-embed-text`) are entirely user-chosen and pulled by the user's
own runtime — never bundled or shipped by this repo — so they carry
whatever license the user's chosen model/provider sets. As of the 2026-09
retirement of the local MLX EmbeddingGemma embedding path (see
docs/architecture/16-runtime-backend-layer.md §16.18), Localist ships no
model weights of its own at all; embeddings are either Ollama-served or
keyword-only (BM25), both zero-weights-shipped-by-this-repo paths.

## Open items

None. (Naming: no formal trademark filed — see `NAMING.md` for the
lightweight, non-legal naming courtesy asked of forks.)
