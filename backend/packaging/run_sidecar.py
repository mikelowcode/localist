"""
PyInstaller entrypoint — the one Localist sidecar executable.

Both services ship as one frozen program so they share a single copy of
Python and every library (app-size Phase 3, 2026-12-04). Tauri starts it
twice, once per service:

    localist-sidecar backend   # Localist backend, port 8001 (run_backend.py)
    localist-sidecar mcp       # localist-mcp, port 8003 (run_mcp_server.py)

Each service's imports happen inside its own main(), so the backend
process still never loads the OCR libraries (Vision, pypdfium2, Pillow)
that only localist-mcp uses, and memory use per process is unchanged.

See backend/packaging/README.md for how this gets built.
"""

from __future__ import annotations

import sys

USAGE = "usage: localist-sidecar {backend|mcp}"


def main(argv: list[str]) -> int:
    service = argv[1] if len(argv) > 1 else ""
    if service == "backend":
        from run_backend import main as run
    elif service == "mcp":
        from run_mcp_server import main as run
    else:
        print(USAGE, file=sys.stderr)
        return 2
    run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
