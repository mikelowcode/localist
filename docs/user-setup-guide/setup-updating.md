---
type: SYSTEM
title: How to update Localist to a new version
description: How to install a new version of Localist. Download the latest .dmg from the GitHub Releases page and replace the app in Applications. Your chats, documents, memories and settings are kept.
asks:
  - "how do I upgrade Localist"
  - "install the new version"
  - "is there an update"
  - "will I lose my data if I update"
tags: [localist, setup, update, upgrade, install, releases, version]
created: 2026-12-09
updated: 2026-12-09
---

Localist doesn't update itself. To install a new version:

1. **See what you have:** **Settings → Advanced → Version**.
2. **Download** the latest `.dmg` from the Releases page:
   https://github.com/mikelowcode/localist/releases. Each release lists what changed.
3. **Quit Localist.**
4. **Open the `.dmg`** and drag **Localist** into **Applications**. Choose **Replace** when asked.
5. **Open Localist.** If macOS blocks it, allow it once more under **System Settings → Privacy &
   Security → Open Anyway** (see [[setup-first-launch]]).

## What's kept

Everything in `~/Library/Application Support/Localist/`: your chats, memories, wiki and raw files,
settings and API keys. Replacing the app doesn't touch it. Any changes the new version needs to
its database are made automatically the first time it opens. Your models in Ollama or oMLX aren't
affected.

## What changes

The app itself, and Localist's built-in help pages, which are replaced with the new version's. A
new version can't be undone automatically, so if you want to be able to go back, make a backup
first: see [[setup-backup-and-reset]].

Related: [[setup-where-files-live]].
