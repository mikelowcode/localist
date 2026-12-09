---
type: SYSTEM
title: How to back up, restore or reset Localist (start over)
description: How to back up Localist, restore a backup, or reset it to a fresh install. Quit Localist, then copy, replace or remove the ~/Library/Application Support/Localist folder.
asks:
  - "how do I start over"
  - "back up my chats"
  - "reset Localist to factory settings"
  - "restore a backup"
tags: [localist, setup, backup, restore, reset, start-over, data]
created: 2026-12-09
updated: 2026-12-09
---

Everything Localist keeps about you is in one folder:
`~/Library/Application Support/Localist/`. In Finder, choose **Go → Go to Folder…** and paste
that path.

**Always quit Localist first.** Copying the database while Localist is running can give you a
damaged copy.

## Back up

Quit Localist, then copy the whole `Localist` folder somewhere safe, such as an external drive. It
includes your API keys (in the `.env` file), so keep the copy private.

## Restore

Quit Localist, move the current `Localist` folder out of the way, put the backup in its place, and
open Localist.

## Reset (start over)

Quit Localist and move the `Localist` folder to the Trash, or rename it to keep it. The next time
Localist opens it starts as a new install: no chats, memories, documents, settings or keys, and
the oMLX backend selected.

To remove only part of your data, you don't need a reset:

- Conversations: delete them in **Chat**.
- Memories: delete them in **Memory**.
- Documents: delete them in **Files**.
- **Settings → General → Data Retention** can expire old chats and memories automatically.

Your AI models are kept by Ollama or oMLX, not in this folder, so a reset doesn't remove them. Log
files are separate, in `~/Library/Logs/Localist/`.

Related: [[setup-where-files-live]], [[setup-updating]].
