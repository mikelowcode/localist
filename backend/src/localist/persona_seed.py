"""
Default persona on first launch (2026-12-23, §3.7g)
====================================================
A fresh install has no ``persona.md`` (the wiki is the user's data, so it's
gitignored and never bundled), and ran on the one-sentence identity line
alone: no rules, no tool descriptions, and a system message too short to
fill one 1,024-token cache block on Gemma 4 12B (§3.7e).

``seed_default_persona()`` runs at startup, after the wiki folder is created
and before it is indexed, so the first reply already has the persona. It
copies ``templates/persona.md`` (bundled with the app) into the wiki when:

- the wiki has no ``persona.md`` (an existing one is never read, changed or
  overwritten), and
- this wiki folder has never had the default written (the marker file below).
  Someone who deletes the persona meant to; it doesn't come back.

The marker is a hidden file in the wiki folder itself, not a database row,
so pointing the app at a different wiki folder gives that folder its own
default. It has no ``.md`` suffix, so the Files sidebar, ``list_files``,
indexing and the graph all skip it.

Never raises: any failure logs a WARNING and startup carries on without a
persona, as before.

Settings → Advanced → Persona (§7.45) uses ``persona_status()`` and
``restore_default_persona()``. Restoring moves the current persona out of
the wiki into ``<wiki>/../backups/`` first (inside the wiki it would be
indexed as an ordinary page and returned as a source), then writes the
default, so a restore never loses anyone's own persona.
"""

from __future__ import annotations

import datetime
import logging
import shutil
from pathlib import Path
from typing import Literal

logger = logging.getLogger(__name__)

PERSONA_FILENAME = "persona.md"
SEED_MARKER_FILENAME = ".persona-default-written"

SeedResult = Literal["written", "exists", "already_seeded", "no_template", "failed"]


def default_persona_path(templates_dir: Path) -> Path:
    """The bundled default persona inside the templates folder."""
    return templates_dir / PERSONA_FILENAME


def seed_default_persona(wiki_dir: Path, templates_dir: Path) -> SeedResult:
    """Copy the default persona into ``wiki_dir`` if it has none and never had
    the default. Returns what happened; never raises."""
    target = wiki_dir / PERSONA_FILENAME
    marker = wiki_dir / SEED_MARKER_FILENAME
    try:
        if target.exists():
            return "exists"
        if marker.exists():
            return "already_seeded"
        source = default_persona_path(templates_dir)
        if not source.is_file():
            logger.warning(
                "Default persona: template not found (%s) — continuing without a persona.",
                source,
            )
            return "no_template"
        # Write to a temporary name and rename, so a crash mid-copy never
        # leaves a half-written persona.md that would be indexed and used.
        tmp = wiki_dir / f".{PERSONA_FILENAME}.tmp"
        shutil.copyfile(source, tmp)
        tmp.replace(target)
        marker.write_text(
            "The default persona.md was written here on "
            f"{datetime.date.today().isoformat()}. While this file exists, "
            "Localist won't write it again, even if persona.md is deleted.\n",
            encoding="utf-8",
        )
        logger.info("Default persona: wrote %s (first launch).", target.name)
        return "written"
    except Exception as exc:
        try:
            (wiki_dir / f".{PERSONA_FILENAME}.tmp").unlink(missing_ok=True)
        except Exception:
            pass
        logger.warning(
            "Default persona: could not write %s (%s) — continuing without a persona.",
            target, exc,
        )
        return "failed"


BACKUP_DIRNAME = "backups"


def backups_dir(wiki_dir: Path) -> Path:
    """Where a restore puts the replaced persona: next to the wiki, not in it."""
    return wiki_dir.parent / BACKUP_DIRNAME


def persona_status(wiki_dir: Path, templates_dir: Path) -> dict:
    """Whether the wiki has a persona, and whether it's still the unedited
    default. Never raises."""
    target = wiki_dir / PERSONA_FILENAME
    source = default_persona_path(templates_dir)
    exists = target.is_file()
    template_available = source.is_file()
    is_default = False
    if exists and template_available:
        try:
            is_default = target.read_bytes() == source.read_bytes()
        except OSError:
            is_default = False
    return {
        "exists":             exists,
        "is_default":         is_default,
        "template_available": template_available,
    }


def restore_default_persona(wiki_dir: Path, templates_dir: Path) -> Path | None:
    """Replace the wiki's persona with the default. The current one, if any,
    is moved to ``backups/persona-backup-<date>-<time>.md`` first; returns that
    path (None when there was nothing to back up). Raises FileNotFoundError
    when the template is missing and OSError when a write fails; the current
    persona is only moved once the default has been copied beside it."""
    source = default_persona_path(templates_dir)
    if not source.is_file():
        raise FileNotFoundError(f"default persona template not found: {source}")
    wiki_dir.mkdir(parents=True, exist_ok=True)
    target = wiki_dir / PERSONA_FILENAME
    tmp = wiki_dir / f".{PERSONA_FILENAME}.tmp"
    shutil.copyfile(source, tmp)
    backup: Path | None = None
    try:
        if target.exists():
            bdir = backups_dir(wiki_dir)
            bdir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.datetime.now().strftime("%Y-%m-%d-%H%M%S")
            backup = bdir / f"persona-backup-{stamp}.md"
            n = 2
            while backup.exists():
                backup = bdir / f"persona-backup-{stamp}-{n}.md"
                n += 1
            shutil.move(str(target), backup)
        tmp.replace(target)
    except Exception:
        tmp.unlink(missing_ok=True)
        if backup is not None and backup.exists() and not target.exists():
            shutil.move(str(backup), target)   # put the user's own one back
            backup = None
        raise
    marker = wiki_dir / SEED_MARKER_FILENAME
    if not marker.exists():
        marker.write_text(
            "The default persona.md was written here on "
            f"{datetime.date.today().isoformat()} (restored from Settings).\n",
            encoding="utf-8",
        )
    logger.info("Default persona: restored from Settings (backup: %s).",
                backup.name if backup else "none")
    return backup
