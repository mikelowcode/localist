---
type: SYSTEM
title: How to report a problem with Localist (log files, GitHub issues)
description: How to report a bug or problem with Localist. Find the log files in ~/Library/Logs/Localist, check them for anything private, and open an issue on the Localist GitHub repository with your version and backend.
asks:
  - "how do I report a bug"
  - "where do I file an issue"
  - "send logs to the developer"
  - "something is broken, who do I tell"
tags: [localist, troubleshooting, bug-report, logs, github-issues, support]
created: 2026-12-09
updated: 2026-12-09
---

## 1. Find the log files

**Settings → Advanced → Logs → Show logs** opens `~/Library/Logs/Localist/`:

- `backend.log`: routing, models, memory and settings changes.
- `app.log`: the Mac app and startup.
- `mcp.log`: web search, page fetching, news, GitHub and text recognition.

Note the time the problem happened, so you can find it in the logs.

## 2. Check them for anything private

The logs never contain API keys, but they do include your questions and the pages Localist
fetched. Copy only the lines around the problem, and remove anything you don't want to share.

## 3. Open an issue

Go to https://github.com/mikelowcode/localist/issues and click **New issue**. Include:

- the Localist version (**Settings → Advanced → Version**) and your macOS version;
- the runtime backend and chat model (**Settings → General**);
- what you did, what you expected, and what happened, with any message shown in the app;
- the relevant log lines.

A GitHub account is needed to open an issue.

Related: [[setup-where-files-live]], [[troubleshoot-runtime-unreachable]].
