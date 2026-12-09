---
type: SYSTEM
title: macOS says Localist can't be opened (first launch, Open Anyway)
description: How to open Localist the first time when macOS blocks it, says it's from an unidentified developer, or offers Move to Trash. Allow it once under System Settings → Privacy & Security → Open Anyway.
asks:
  - "macOS won't open Localist"
  - "Localist is damaged or from an unidentified developer"
  - "how do I install Localist"
  - "Move to Trash when I open the app"
tags: [localist, setup, install, first-launch, gatekeeper, open-anyway]
created: 2026-12-09
updated: 2026-12-09
---

## Why macOS blocks it

Localist isn't signed with an Apple developer certificate, so macOS stops it the first time you
open it. That's expected, and you only need to allow it once.

## Allow it

1. Open **Localist** from your Applications folder. macOS offers **Move to Trash** or **Done**.
   Click **Done**.
2. Open **System Settings → Privacy & Security** and scroll down to **Security**. It says
   "Localist" was blocked to protect your Mac.
3. Click **Open Anyway**, then enter your Mac password when asked.

Localist opens, and from then on it opens normally. A new version you install later may need the
same steps once.

Removing the quarantine flag in Terminal (`xattr`) is not needed and isn't the supported way.

## Next

A fresh install starts on the oMLX backend. If you use Ollama or OpenRouter, switch first: see
[[setup-choose-backend]]. Localist needs a Mac with Apple Silicon (M1 or later).

Related: [[setup-updating]], [[troubleshoot-runtime-unreachable]].
