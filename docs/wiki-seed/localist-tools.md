---
type: SYSTEM
title: The tools the Localist assistant can use
description: The tools Localist can use, all served by localist-mcp on port 8003. Web search, page reading, news, GitHub, Hacker News, Wikipedia, file reading and writing, listing your folders, charts, and reading images and PDFs.
tags: [localist, tools, mcp, web-search, github, wikipedia, hacker-news]
created: 2026-12-09
updated: 2026-12-11
---

- **web_search:** LangSearch, or Brave when `SEARCH_PROVIDER=brave` is set in the `.env` file,
  using a key from Settings → Advanced → API Keys. If you've saved an Ollama API key, Ollama's web
  search and fetch are a fallback when results come up empty.
- **fetch_url:** reads a page you paste, or a search result. Wikipedia links are read through
  Wikipedia's API. Pages that only work with JavaScript get an honest "can't be read".
- **news_search:** NewsAPI (key in API Keys), falling back to web search.
- **github_search, github_read, github_release:** public GitHub repos, files and release notes. A
  GitHub token raises the rate limits. Name a repo as `owner/repo` (for example
  `ollama/ollama`) for an exact match; a bare name searches by that name, and common names can
  match other people's repos first. If a search finds nothing, the reply says what was searched.
  Name a repo once per chat: later requests like "read me the release notes" or "my repo" use it.
  Repos you watch or pin on GitHub are recognised by name ("release notes for oMLX"), and come
  first in searches.
- **hacker_news_search:** Hacker News stories and their comments. No key needed.
- **wikipedia_search, wikipedia_read:** Wikipedia articles and their cited sources. No key needed.
  Can be turned off in Settings → Advanced → Wikipedia, but `/wikipedia` always works.
- **read_file, write_file, append_file:** files in Localist's `generated_files/` folder, for
  example "save this as notes.md".
- **list_files:** the names of your wiki, raw and generated files (`/files`).
- **generate_chart:** charts from data (`/chart`; the source version only).
- **ocr_extract, read_image:** text from PDFs and images, and image descriptions. See
  [[localist-attachments-and-images]].
- **/research:** several rounds of searching and reading, for questions one search can't answer.

Tools run only when a route calls for them (see [[localist-planner-routing]]), and each sends only
the query or link it needs.

Related: [[localist-privacy-and-data]], [[localist-feeds]].
