"""
Localist — which files count as being "in" the wiki / raw / generated folders
=============================================================================
One set of rules, shared by the sidebar's GET /files/{wiki,raw,generated}
endpoints (main.py) and localist-mcp's list_files tool
(mcp_server/folder_list.py), so the chat and the sidebar can never disagree
about what a folder holds (2026-12-08). Until then the three filters were
written inline in each endpoint.

The rules, unchanged from those endpoints:
  wiki      — ".md" files (suffix match is case-sensitive, as before), minus
              META_WIKI_FILENAMES (index.md, logs.md, MEMORY.md).
  raw       — ".md", ".txt" and the OCR-eligible image/PDF types, any case.
  generated — every file whose name doesn't start with a dot.
Only the folder's top level counts (wiki/users/ is not listed), files only,
sorted by name. A missing folder lists as empty.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml

from .mcp_server.ocr import OCR_MIME_BY_EXTENSION
from .wiki_doc import META_WIKI_FILENAMES

FolderKind = Literal["wiki", "raw", "generated"]
FOLDER_KINDS: tuple[FolderKind, ...] = ("wiki", "raw", "generated")

_RAW_SUFFIXES = frozenset({".md", ".txt", *OCR_MIME_BY_EXTENSION})

# How much of a file page_title() reads — front matter and a first heading
# sit at the top; never read a whole large file just for its title.
_TITLE_READ_BYTES = 8192


def is_listed(kind: FolderKind, p: Path) -> bool:
    """True when p (a file directly inside the kind's folder) is listed."""
    if kind == "wiki":
        return p.suffix == ".md" and p.name not in META_WIKI_FILENAMES
    if kind == "raw":
        return p.suffix.lower() in _RAW_SUFFIXES
    if kind == "generated":
        return not p.name.startswith(".")
    raise ValueError(f"unknown folder kind {kind!r}")


def list_folder(kind: FolderKind, folder: Path) -> list[Path]:
    """The kind's listed files directly inside folder, sorted by path."""
    if kind not in FOLDER_KINDS:
        raise ValueError(f"unknown folder kind {kind!r}")
    if not folder.is_dir():
        return []
    return [p for p in sorted(folder.iterdir()) if p.is_file() and is_listed(kind, p)]


def page_title(p: Path) -> str | None:
    """
    A text file's title: front matter "title:", else its first "# " heading.
    None for other file types, unreadable files, or no title found.
    """
    if p.suffix.lower() not in (".md", ".txt"):
        return None
    try:
        with p.open("r", encoding="utf-8", errors="replace") as fh:
            head = fh.read(_TITLE_READ_BYTES)
    except OSError:
        return None

    lines = head.splitlines()
    body_start = 0
    if lines and lines[0].strip() == "---":
        for i, line in enumerate(lines[1:], start=1):
            if line.strip() == "---":
                try:
                    meta = yaml.safe_load("\n".join(lines[1:i]))
                except yaml.YAMLError:
                    meta = None
                if isinstance(meta, dict):
                    title = meta.get("title")
                    if isinstance(title, (str, int, float)) and str(title).strip():
                        return str(title).strip()
                body_start = i + 1
                break

    for line in lines[body_start:]:
        if line.startswith("# "):
            title = line[2:].strip()
            if title:
                return title
    return None
