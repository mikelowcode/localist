"""
Built-in docs: pages about Localist itself that ship with the app.

Two doc sets, written and reviewed in the repo and bundled read-only into the
packaged app (localist-sidecar.spec `datas` -> <bundle>/builtin_docs/):

    docs/wiki-seed/          -> doc_type "app_docs"     how Localist works
    docs/user-setup-guide/   -> doc_type "setup_guide"  setup and troubleshooting

They are indexed into document_index at startup so ordinary retrieval (P4,
the RAG slot) can answer "how does Localist route a question?" or "Localist
can't reach Ollama" from them. They are never copied into the user's wiki:
the user's folders stay theirs, and a new release replaces the pages
outright (PLAN_self_docs_wiki.md, decision 6).

Rows are stored under a logical key, "builtin:<folder>/<file>", not a
filesystem path. The source tree and the packaged app share one database in
development, and their files live in different places; real paths would
index every page twice. The key has no "//" so it survives a Path() round
trip unchanged (Path("builtin://x") collapses to "builtin:/x").

The user-file features don't see these rows: the sidebar and list_files read
the folders on disk, WikiAgent and reconcile_wiki() only ask for doc_type
"wiki", the graph is built from the wiki folder, and the /files delete
endpoint refuses anything outside the user's folders.
"""

from __future__ import annotations

import functools
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING

from .paths import get_builtin_docs_root

if TYPE_CHECKING:
    from .memory_manager import MemoryManager

logger = logging.getLogger(__name__)

# doc_type -> folder under the built-in docs root.
BUILTIN_DOC_SETS: dict[str, str] = {
    "app_docs":    "wiki-seed",
    "setup_guide": "user-setup-guide",
}
BUILTIN_DOC_TYPES: frozenset[str] = frozenset(BUILTIN_DOC_SETS)

BUILTIN_KEY_PREFIX = "builtin:"

# Contributor notes in each folder, not pages for the assistant.
_EXCLUDED_FILENAMES: frozenset[str] = frozenset({"README.md"})

_ENABLED_ENV_VAR = "LOCALIST_BUILTIN_DOCS_ENABLED"


def builtin_docs_enabled() -> bool:
    """LOCALIST_BUILTIN_DOCS_ENABLED, read at call time. Default ON."""
    raw = os.environ.get(_ENABLED_ENV_VAR, "true").strip().lower()
    return raw not in ("false", "0", "no", "off")


def builtin_key(folder: str, filename: str) -> str:
    return f"{BUILTIN_KEY_PREFIX}{folder}/{filename}"


def is_builtin_path(path: Path | str) -> bool:
    return str(path).startswith(BUILTIN_KEY_PREFIX)


def discover_builtin_docs(root: Path) -> dict[str, list[Path]]:
    """
    doc_type -> the set's pages, sorted. Top-level .md files only; README.md
    and hidden files are skipped. A missing folder gives an empty list.
    """
    found: dict[str, list[Path]] = {}
    for doc_type, folder in BUILTIN_DOC_SETS.items():
        d = root / folder
        if not d.is_dir():
            found[doc_type] = []
            continue
        found[doc_type] = sorted(
            p for p in d.iterdir()
            if p.is_file()
            and p.suffix.lower() == ".md"
            and p.name not in _EXCLUDED_FILENAMES
            and not p.name.startswith(".")
        )
    return found


def sync_builtin_docs(
    memory_manager: "MemoryManager",
    root:           Path | None = None,
    embed:          bool        = True,
    enabled:        bool | None = None,
) -> dict[str, dict]:
    """
    Make document_index's built-in rows match the pages on disk: index new or
    changed pages (unchanged ones are skipped by content hash) and delete rows
    whose page is gone. Turned off (LOCALIST_BUILTIN_DOCS_ENABLED=false), it
    deletes every built-in row, so the switch really takes them out of
    retrieval.

    Returns {doc_type: {"pages": int, "removed": [key, ...]}}.
    """
    if enabled is None:
        enabled = builtin_docs_enabled()
    root = root if root is not None else get_builtin_docs_root()

    summary: dict[str, dict] = {}
    if not enabled:
        for doc_type in BUILTIN_DOC_TYPES:
            removed = memory_manager.remove_documents_by_type(doc_type)
            summary[doc_type] = {"pages": 0, "removed": removed}
        logger.info("Built-in docs disabled (%s) — none indexed.", _ENABLED_ENV_VAR)
        return summary

    if not root.is_dir():
        logger.warning("Built-in docs folder not found (%s).", root)

    for doc_type, pages in discover_builtin_docs(root).items():
        folder = BUILTIN_DOC_SETS[doc_type]
        if not pages and root.is_dir():
            logger.info("Built-in docs: no pages in %s/.", folder)
        keys: set[str] = set()
        for page in pages:
            try:
                content = page.read_text(encoding="utf-8")
            except Exception as exc:
                logger.warning("Built-in docs: cannot read %s — %s", page, exc)
                continue
            key = builtin_key(folder, page.name)
            memory_manager.index_document(
                page, doc_type=doc_type, content=content, embed=embed, key=key,
            )
            keys.add(key)
        removed = memory_manager.remove_documents_by_type(doc_type, keep=keys)
        summary[doc_type] = {"pages": len(keys), "removed": removed}
    return summary


# The short name a page's source chip shows in the chat (2026-12-10,
# PLAN_clickable_help_links.md Phase 3); the chip's tooltip has the full
# title. Kept here, not in front matter: indexing embeds each page's first
# 500 characters, front matter included, so a new field would shift every
# page's retrieval. Every page needs an entry (test_builtin_docs.py checks).
CHIP_LABELS: dict[str, str] = {
    # docs/wiki-seed — how Localist works
    "localist-attachments-and-images": "Attachments & images",
    "localist-calendar":               "Calendar & reminders",
    "localist-daily-news-brief":       "Daily news brief",
    "localist-design-philosophy":      "Design philosophy",
    "localist-desktop-app":            "The Mac app",
    "localist-document-retrieval":     "Document search",
    "localist-episodic-memory":        "Episodic memory",
    "localist-feeds":                  "Live Feed",
    "localist-follow-up-suggestions":  "Follow-up buttons",
    "localist-graph-retrieval":        "Concept graph",
    "localist-overview":               "How Localist works",
    "localist-planner-routing":        "Planner routing",
    "localist-privacy-and-data":       "Privacy & your data",
    "localist-prompt-contract":        "Prompt contract",
    "localist-release-history":        "Release history",
    "localist-request-flow":           "Request flow",
    "localist-runtime-backends":       "AI models & backends",
    "localist-tools":                  "Assistant tools",
    "localist-user-interface":         "App tour & Settings",
    "localist-wiki-ingestion":         "Wiki ingestion",
    # docs/user-setup-guide — setup and troubleshooting
    "setup-adding-documents":           "Adding documents",
    "setup-api-keys":                   "API keys",
    "setup-backup-and-reset":           "Backup & reset",
    "setup-choose-backend":             "Choosing a backend",
    "setup-embeddings":                 "Embeddings setup",
    "setup-first-launch":               "First launch",
    "setup-updating":                   "Updating Localist",
    "setup-where-files-live":           "Where files live",
    "troubleshoot-documents-ignored":   "Files missing from answers",
    "troubleshoot-ocr-images":          "Image & OCR problems",
    "troubleshoot-ollama-cloud":        "Ollama Cloud problems",
    "troubleshoot-reporting-problems":  "Reporting a problem",
    "troubleshoot-runtime-unreachable": "Can't reach the model",
    "troubleshoot-slow-or-memory":      "Slow or high memory",
    "troubleshoot-web-search":          "Web search problems",
}


def builtin_page_name(key: str) -> str:
    """"builtin:user-setup-guide/setup-api-keys.md" → "setup-api-keys"."""
    return key.rsplit("/", 1)[-1].removesuffix(".md")


def builtin_chip_label(key: str) -> str:
    """The source chip's text for a built-in page: its CHIP_LABELS entry, or
    the file name made readable for a page with none."""
    name = builtin_page_name(key)
    return CHIP_LABELS.get(name) or name.replace("-", " ").capitalize()


@functools.lru_cache(maxsize=64)
def builtin_page_title(key: str) -> str | None:
    """A built-in page's front-matter title, for the chip's tooltip. None if
    the page can't be read. Cached: the bundle is read-only."""
    from .wiki_doc import parse_wiki_doc   # local: keeps this module's imports light

    rest = key.removeprefix(BUILTIN_KEY_PREFIX)
    path = get_builtin_docs_root() / rest
    try:
        doc = parse_wiki_doc(path.read_text(encoding="utf-8"), lenient=True)
    except OSError:
        return None
    title = (doc.frontmatter or {}).get("title")
    return str(title) if title else None


def builtin_source_label(path: str, title: str | None) -> str | None:
    """What the prompt calls a built-in page used as a RAG source: "Localist
    setup guide: <title>" or "Localist docs: <title>". None for any other
    path, which keeps its own path as the label (prompt_builder.RagSource)."""
    if not is_builtin_path(path):
        return None
    kind = "Localist setup guide" if f"{BUILTIN_DOC_SETS['setup_guide']}/" in path else "Localist docs"
    name = title or path.rsplit("/", 1)[-1].removesuffix(".md")
    return f"{kind}: {name}"
