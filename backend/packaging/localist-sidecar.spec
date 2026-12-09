# PyInstaller spec — the one Localist sidecar: the backend (port 8001) and
# localist-mcp (port 8003) frozen as a single program, base + `[ocr]`.
# Tauri starts it twice: `localist-sidecar backend` and `localist-sidecar
# mcp` (run_sidecar.py). Until app-size Phase 3 (2026-12-04) these were two
# specs and two bundles, each with its own copy of Python and every shared
# library; one bundle stores them once.
#
# onedir mode (not onefile): startup is near-instant and a missing-module
# error is far easier to diagnose than in a single self-extracting
# executable.
#
# The bundle includes the `[ocr]` extra (Apple Vision via pyobjc,
# pypdfium2 + its PDFium binary, Pillow) for localist-mcp's ocr_extract
# (§22.14) — the build venv must have `[ocr]` installed, see
# backend/packaging/README.md. The backend process never loads it: every
# import of those libraries in backend/src/localist/ is deferred, and the
# backend only calls ocr.py's get_upload_root/OCR_MIME_BY_EXTENSION.
#
# uvicorn's dynamic loop/protocol selection is covered automatically by
# pyinstaller-hooks-contrib's hook-uvicorn.py (collect_submodules('uvicorn'),
# auto-discovered — no manual hiddenimports needed for it).
#
# collect_submodules('mcp') was tried and removed: it actually imports
# every submodule to verify it, and mcp.cli.cli requires an optional
# `typer` dependency we don't install (we only use mcp's FastMCP/server
# pieces, never its CLI) — that import failure crashed spec evaluation
# entirely. Letting PyInstaller's normal static analysis follow our own
# `from mcp... import ...` statements is sufficient; add specific
# hiddenimports here only if a real frozen-binary run surfaces a genuine
# ModuleNotFoundError.
#
# Build: pyinstaller localist-sidecar.spec  (from backend/packaging/)
# Run:   ./dist/localist-sidecar/localist-sidecar backend   (or: mcp)

# Never imported by Localist at runtime, but reachable by PyInstaller's
# static analysis (app-size Phase 2, 2026-12-04):
#  - cryptography (~11.5 MB): only requests'/urllib3's optional pyOpenSSL
#    path (try/except ImportError) and PyJWT, which only mcp's OAuth
#    client extension uses. Python's own ssl (libcrypto.3.dylib) is
#    separate and stays.
#  - pygments / rich: rich is only mcp's optional pretty log handler (it
#    falls back to logging.StreamHandler); pygments comes in through the
#    [dev] extra's pytest.
#  - setuptools / pkg_resources / _distutils_hack / pytest: build and test
#    tools only.
# CI fails the build if any of these come back ("Check excluded modules").
UNUSED_EXCLUDES = [
    'cryptography', 'jwt', 'rich', 'pygments',
    'setuptools', 'pkg_resources', '_distutils_hack', 'pytest', '_pytest',
]

block_cipher = None

a = Analysis(
    ['run_sidecar.py'],
    pathex=['.', '../src'],
    binaries=[],
    # Read-only, ship-with-the-app resources WikiAgent requires (validated,
    # not best-effort — see wiki_agent.py). Found at runtime via
    # localist.paths.get_resource_root() -> sys._MEIPASS when frozen.
    datas=[
        ('../SCHEMA.md', '.'),
        ('../templates', 'templates'),
        # Built-in docs: read-only pages about Localist itself, indexed at
        # startup (localist.builtin_docs). Found at runtime via
        # localist.paths.get_builtin_docs_root() -> sys._MEIPASS/builtin_docs.
        ('../../docs/wiki-seed', 'builtin_docs/wiki-seed'),
        ('../../docs/user-setup-guide', 'builtin_docs/user-setup-guide'),
    ],
    hiddenimports=[
        # run_sidecar.py imports these inside main(); static analysis
        # follows that, but name them so a refactor can't lose a service.
        'run_backend', 'run_mcp_server',
        # pypdfium2's bitmap.to_pil() (ocr.py's scanned-PDF fallback)
        # imports PIL lazily in a way static analysis doesn't follow —
        # without this the frozen build fails scanned PDFs with "No module
        # named 'PIL'".
        'PIL.Image',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=UNUSED_EXCLUDES,
    noarchive=False,
    cipher=block_cipher,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='localist-sidecar',
    debug=False,
    strip=False,
    upx=False,
    console=True,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name='localist-sidecar',
)
