"""
localist-mcp — list_files: what's in the user's wiki / raw / generated folders
==============================================================================
Answers "list the files in my wiki" from the real folders (2026-12-08). Before
this no route or tool could list a folder, so the model made the answer up.

The caller names folder kinds only (wiki / raw / generated) — never a path —
so this tool can't be pointed at any other folder. The folders come from
paths.resolve_data_dirs(), the same function the backend's startup uses, and
which files count comes from folder_listing.list_folder(), the same rules as
the Files sidebar.

Returns names, titles and last-changed dates only, never file contents.
Folder locations are given relative to the app's data folder (or as the
folder's own name when it lives elsewhere), never as full home paths.
"""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

from ..folder_listing import FOLDER_KINDS, list_folder, page_title
from ..paths import get_backend_root, resolve_data_dirs

# Per-folder cap on the entries returned. The dispatcher cuts the prompt
# text shorter still (Slot 5's budget); "total" always carries the real count.
MAX_FILES_PER_FOLDER = 200


def display_folder(folder: Path, root: Path | None = None) -> str:
    """folder relative to the data root ("wiki"), else just its own name."""
    root = root if root is not None else get_backend_root()
    try:
        return folder.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return folder.name


def resolve_kinds(kinds: list[str] | None) -> list[str]:
    """Validated, de-duplicated kinds in the order given; none means all three."""
    if not kinds:
        return list(FOLDER_KINDS)
    out: list[str] = []
    for k in kinds:
        k = str(k).strip().lower()
        if k not in FOLDER_KINDS:
            raise ValueError(
                f"ERROR: unknown folder {k!r} — list_files lists only "
                f"{', '.join(FOLDER_KINDS)}"
            )
        if k not in out:
            out.append(k)
    return out


def _modified_date(p: Path) -> str:
    return datetime.datetime.fromtimestamp(p.stat().st_mtime).date().isoformat()


def list_files(
    kinds: list[str] | None = None,
    dirs:  dict[str, Path] | None = None,
    root:  Path | None = None,
) -> dict[str, Any]:
    """
    {"folders": [{"kind", "folder", "exists", "total", "truncated",
                  "files": [{"filename", "title", "modified"}]}]}

    dirs/root exist for tests; localist-mcp resolves both itself.
    """
    wanted = resolve_kinds(kinds)
    root = root if root is not None else get_backend_root()
    dirs = dirs if dirs is not None else resolve_data_dirs(root=root)

    folders: list[dict[str, Any]] = []
    for kind in wanted:
        folder = dirs[kind]
        paths = list_folder(kind, folder)  # type: ignore[arg-type]
        files = [
            {"filename": p.name, "title": page_title(p), "modified": _modified_date(p)}
            for p in paths[:MAX_FILES_PER_FOLDER]
        ]
        folders.append({
            "kind":      kind,
            "folder":    display_folder(folder, root),
            "exists":    folder.is_dir(),
            "total":     len(paths),
            "truncated": len(paths) > MAX_FILES_PER_FOLDER,
            "files":     files,
        })
    return {"folders": folders}
