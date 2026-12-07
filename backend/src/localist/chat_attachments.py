"""
Chat attachments kept with the message they were sent with (§11.10).

POST /chat/files reads every upload into the session file cache, as before.
For images and PDFs it now also keeps a copy under its own random id:

    chat_uploads/attachments/<id><ext>          the file as uploaded
    chat_uploads/attachments/<id>.json          {filename, mime_type, kind, size_bytes, ext}
    chat_uploads/attachments/<id>.preview.jpg   HEIC only, when Quartz is available

The id is a uuid4 hex string (32 lowercase hex characters), so two uploads
with the same file name never overwrite each other. When the message is
sent, TaskRequest.attachment_ids carries the ids, and the user turn's
metadata records them as {"attachments": [...]} (entries_for_turn), with no
schema change: chat_turns.metadata_json already exists. GET
/chat/attachments/{id} serves the file back (file_for_serving).

The HEIC preview exists because only WebKit displays HEIC. A source install
with the [ocr] extra (which is how the dev UI runs in Chrome) has Quartz and
writes the JPEG copy; the packaged backend is built without [ocr], so it
skips the copy and serves the HEIC itself, which the desktop app's WebKit
view displays natively.

Everything here is best effort on the upload side: a failure to keep the
copy is logged and the upload still succeeds without an id.

Cleanup (Phase 2): an attachment's files go when its message does —
MemoryManager.delete_conversation() and sweep_expired_memory() call
remove_attachments() after their commit — and the startup sweep
(sweep_orphans) deletes files no message refers to once they are more than
24 hours old, which covers uploads that were attached and never sent.
The same startup sweep (sweep_stale_uploads) deletes the older by-name
copies directly in chat_uploads/ once they are more than 24 hours old.
Detaching an unsent attachment removes its files at once (DELETE
/chat/files/{filename}?attachment_id=...). Removal never raises.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

from .mcp_server.image_codec import reencode_image
from .mcp_server.ocr import OCR_MIME_BY_EXTENSION, get_upload_root

logger = logging.getLogger(__name__)

ATTACHMENT_ID_RE = re.compile(r"^[0-9a-f]{32}$")

# Longest side of the HEIC preview: big enough for the full-size overlay on
# a Retina screen, small enough to keep the copy to a few hundred KB.
_PREVIEW_MAX_SIDE = 2048
_PREVIEW_SUFFIX = ".preview.jpg"


def attachments_dir() -> Path:
    """chat_uploads/attachments/, created on first use."""
    path = get_upload_root() / "attachments"
    path.mkdir(parents=True, exist_ok=True)
    return path


def kind_for_extension(ext: str) -> str | None:
    """"image" or "pdf" for the extensions kept as attachments, else None."""
    mime = OCR_MIME_BY_EXTENSION.get(ext.lower())
    if mime is None:
        return None
    if mime.startswith("image/"):
        return "image"
    if mime == "application/pdf":
        return "pdf"
    return None


def is_valid_id(attachment_id: str) -> bool:
    return isinstance(attachment_id, str) and ATTACHMENT_ID_RE.fullmatch(attachment_id) is not None


def save_attachment(raw: bytes, filename: str) -> dict[str, Any] | None:
    """
    Keep a copy of an uploaded image or PDF under a new id. Returns
    {attachment_id, mime_type, kind, size_bytes} for the upload response, or
    None when the file type isn't kept or the copy couldn't be written.
    """
    ext = os.path.splitext(filename or "")[1].lower()
    kind = kind_for_extension(ext)
    if kind is None:
        return None

    attachment_id = uuid.uuid4().hex
    folder = attachments_dir()
    info = {
        "filename":   os.path.basename(filename),
        "mime_type":  OCR_MIME_BY_EXTENSION[ext],
        "kind":       kind,
        "size_bytes": len(raw),
        "ext":        ext,
    }
    try:
        (folder / f"{attachment_id}{ext}").write_bytes(raw)
        (folder / f"{attachment_id}.json").write_text(json.dumps(info), encoding="utf-8")
    except OSError:
        logger.warning("Could not keep a copy of attachment %r.", filename, exc_info=True)
        _remove_files(attachment_id, ext)
        return None

    if ext == ".heic":
        _write_heic_preview(raw, attachment_id, info["filename"])

    return {
        "attachment_id": attachment_id,
        "mime_type":     info["mime_type"],
        "kind":          kind,
        "size_bytes":    info["size_bytes"],
    }


def _write_heic_preview(raw: bytes, attachment_id: str, name: str) -> None:
    """JPEG copy of a HEIC photo for non-WebKit browsers; skipped without Quartz."""
    try:
        jpeg = reencode_image(raw, max_side=_PREVIEW_MAX_SIDE, as_png=False, name=name)
    except ImportError:
        return
    except Exception:
        logger.warning("Could not make a JPEG preview of %r.", name, exc_info=True)
        return
    try:
        (attachments_dir() / f"{attachment_id}{_PREVIEW_SUFFIX}").write_bytes(jpeg)
    except OSError:
        logger.warning("Could not write the JPEG preview of %r.", name, exc_info=True)


def load_info(attachment_id: str) -> dict[str, Any] | None:
    """
    The stored info for an id, or None if the id is malformed, unknown, its
    file is missing, or its info file doesn't describe a kept file type.
    """
    if not is_valid_id(attachment_id):
        return None
    folder = attachments_dir()
    try:
        info = json.loads((folder / f"{attachment_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(info, dict):
        return None
    ext = info.get("ext")
    if not isinstance(ext, str) or kind_for_extension(ext) is None:
        return None
    if not (folder / f"{attachment_id}{ext}").is_file():
        return None
    return info


def entries_for_turn(attachment_ids: list[str]) -> list[dict[str, Any]]:
    """
    The {"id", "filename", "mime_type", "kind", "size_bytes"} entries to
    store in a user turn's metadata, in the order given. Unknown, malformed
    and repeated ids are dropped with a warning, never an error.
    """
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for attachment_id in attachment_ids:
        if attachment_id in seen:
            continue
        info = load_info(attachment_id)
        if info is None:
            logger.warning("Ignoring unknown attachment id %r.", str(attachment_id)[:64])
            continue
        seen.add(attachment_id)
        entries.append({
            "id":         attachment_id,
            "filename":   info.get("filename", ""),
            "mime_type":  OCR_MIME_BY_EXTENSION[info["ext"]],
            "kind":       kind_for_extension(info["ext"]),
            "size_bytes": info.get("size_bytes", 0),
        })
    return entries


def file_for_serving(attachment_id: str) -> tuple[Path, str, str] | None:
    """
    (path, media_type, filename) to serve for an id, or None if unknown.
    HEIC is served as its JPEG preview when one was written. The path is
    built only from the validated id and a known extension, so it always
    stays inside attachments_dir().
    """
    info = load_info(attachment_id)
    if info is None:
        return None
    folder = attachments_dir()
    ext = info["ext"]
    filename = str(info.get("filename") or f"{attachment_id}{ext}")
    if ext == ".heic":
        preview = folder / f"{attachment_id}{_PREVIEW_SUFFIX}"
        if preview.is_file():
            return preview, "image/jpeg", f"{os.path.splitext(filename)[0]}.jpg"
    return folder / f"{attachment_id}{ext}", OCR_MIME_BY_EXTENSION[ext], filename


ORPHAN_MAX_AGE_SECONDS = 24 * 60 * 60


def attachment_ids_in_metadata(metadata_json: str | None) -> list[str]:
    """The valid attachment ids in one chat turn's metadata_json, else []."""
    if not metadata_json or '"attachments"' not in metadata_json:
        return []
    try:
        metadata = json.loads(metadata_json)
    except ValueError:
        return []
    entries = metadata.get("attachments") if isinstance(metadata, dict) else None
    if not isinstance(entries, list):
        return []
    return [
        e["id"] for e in entries
        if isinstance(e, dict) and is_valid_id(e.get("id"))
    ]


def _existing_dir() -> Path | None:
    """attachments_dir() without creating it: None when it doesn't exist."""
    path = get_upload_root() / "attachments"
    return path if path.is_dir() else None


def remove_attachments(attachment_ids: list[str] | set[str]) -> int:
    """
    Delete every file of each attachment (the file, its info file and any
    HEIC preview). Malformed ids are skipped. Never raises; returns how many
    files were removed.
    """
    ids = [a for a in attachment_ids if is_valid_id(a)]
    if not ids:
        return 0
    try:
        folder = _existing_dir()
    except Exception:
        logger.warning("Could not find the attachments folder.", exc_info=True)
        return 0
    if folder is None:
        return 0
    removed = 0
    for attachment_id in ids:
        try:
            paths = list(folder.glob(f"{attachment_id}*"))
        except OSError:
            logger.warning("Could not list attachment %s.", attachment_id, exc_info=True)
            continue
        for path in paths:
            if not path.name.startswith(attachment_id) or not path.is_file():
                continue
            try:
                path.unlink()
                removed += 1
            except FileNotFoundError:
                pass
            except OSError:
                logger.warning("Could not remove %s.", path.name, exc_info=True)
    return removed


def sweep_orphans(
    referenced_ids: set[str],
    max_age_seconds: float = ORPHAN_MAX_AGE_SECONDS,
    now: float | None = None,
) -> int:
    """
    Delete the files of attachments no chat turn refers to, once every file
    of that attachment is older than max_age_seconds (so an attachment
    waiting to be sent is never touched). Files whose names don't start with
    an attachment id are left alone. Never raises; returns how many
    attachments were removed.
    """
    try:
        folder = _existing_dir()
        if folder is None:
            return 0
        now = time.time() if now is None else now
        newest: dict[str, float] = {}
        for path in folder.iterdir():
            attachment_id = path.name[:32]
            if not path.is_file() or not is_valid_id(attachment_id):
                continue
            mtime = path.stat().st_mtime
            newest[attachment_id] = max(newest.get(attachment_id, 0.0), mtime)
    except Exception:
        logger.warning("Could not scan the attachments folder.", exc_info=True)
        return 0

    orphans = [
        a for a, mtime in newest.items()
        if a not in referenced_ids and now - mtime > max_age_seconds
    ]
    for attachment_id in orphans:
        remove_attachments([attachment_id])
    return len(orphans)


def sweep_stale_uploads(
    max_age_seconds: float = ORPHAN_MAX_AGE_SECONDS,
    now: float | None = None,
) -> int:
    """
    Delete the by-name upload copies directly in chat_uploads/ (the ones
    POST /chat/files keeps for wiki ingest, and any OCR temp file a crash
    left behind) once they are more than max_age_seconds old. Those copies
    are normally removed on detach, but the list of attached files is lost
    on restart, so without this they would stay for good. Subfolders
    (attachments/) and hidden files are left alone. Never raises; returns
    how many files were removed.
    """
    try:
        root = get_upload_root()
        now = time.time() if now is None else now
        stale = [
            path for path in root.iterdir()
            if not path.name.startswith(".")
            and path.is_file()
            and not path.is_symlink()
            and now - path.stat().st_mtime > max_age_seconds
        ]
    except Exception:
        logger.warning("Could not scan the uploads folder.", exc_info=True)
        return 0
    removed = 0
    for path in stale:
        try:
            path.unlink()
            removed += 1
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning("Could not remove %s.", path.name, exc_info=True)
    return removed


def _remove_files(attachment_id: str, ext: str) -> None:
    folder = attachments_dir()
    for name in (f"{attachment_id}{ext}", f"{attachment_id}.json", f"{attachment_id}{_PREVIEW_SUFFIX}"):
        try:
            (folder / name).unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove %s.", name, exc_info=True)
