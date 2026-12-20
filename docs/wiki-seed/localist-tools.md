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
- **news_search:** NewsAPI (key in API Keys), falling back to web search. Localist searches for
  the subject of your request, not the whole sentence, and a quoted headline is searched as
  written. "Top headlines" (optionally "tech", "business", "sports"…) gets the current top US
  stories. "Daily news brief" is the key phrase for the day's news: about 16 stories from Brave
  News, NewsAPI and Hacker News, in sections for your country, the world, your state and your
  topics (Settings → Advanced → Daily News Brief). It's kept for 30 minutes; "refresh my daily news
  brief" gets a new one. Each story shows its age, since NewsAPI's free plan runs about a day behind.
  Follow up with "tell me more about the first Hacker News story". Add
  a topic ("daily news brief on Nvidia") to search for that instead. Naming an outlet ("What is CNBC reporting about Nvidia?", "What does CNBC have on Nvidia?",
  "What's TechCrunch running?")
  searches that outlet's own stories. NewsAPI's top-headlines list covers the US only; for another
  country, name it as a topic ("news about the UK").
- **github_search, github_read, github_release:** public GitHub repos, files and release notes. A
  GitHub token raises the rate limits. Name a repo as `owner/repo` (for example
  `ollama/ollama`) for an exact match; a bare name searches by that name, and common names can
  match other people's repos first. If a search finds nothing, the reply says what was searched.
  Name a repo once per chat: later requests like "read me the release notes" or "my repo" use it.
  Ask for a repo's README, a summary of it, what it does, or a named file ("show me setup.py in
  owner/repo") and Localist reads it from GitHub, not just the search listing. A bare name is read
  only when the search finds a repo with exactly that name; otherwise the reply lists the matches
  and asks which one. Logos, badges and HTML at the top of a README are removed first, so the text
  Localist reads starts with the README's own words.
  Repos you watch or pin on GitHub are recognised by name ("release notes for oMLX"), and come
  first in searches.
  A follow-up such as "How many stars does the repo have?" or "How many stars does it have?" uses
  the repo already named in the chat. If no repo has been named yet, the reply asks which one you
  mean. A typed repo with such a question ("star count of allenai/molmoweb") goes to GitHub, not web
  search. "Summarize the README" with no repo named reads the chat's repo, or asks which one. The
  chat's repo is the one mentioned most recently, including one linked by a story Localist just
  showed ("Look up its repo" after a Show HN post).
- **hacker_news_search:** Hacker News stories and their comments. No key needed. "Find me the
  Skillworld Hacker News article" searches "Skillworld": the request wording around the name is
  removed first. Stories that don't mention what you asked for are left out; if none do, the reply
  says nothing was found rather than offering an unrelated story. Each story shows its discussion
  link as well as the article it points to. Asking for "the discussion" or "the comments" prefers
  stories people commented on, including another submission of the same news when the closest
  match has no comments.
- **Earlier results:** Localist remembers the titles and links its tools found in the last few
  replies of a chat. Asking for "the Skillworld Hacker News article", "that Chipotle story" or "the
  skillworld repo" uses the item already found (the article itself, or the repo a story linked to)
  instead of starting a new search. Asking for "the latest" or "news about" something still
  searches afresh. Follow-ups such as "Tell me more about the second one", "tell me more about the
  Zipline deal" or "Summarize the top comments on that story" open that item: the article, the
  Hacker News story with its top comments, or the repo. "The second one" counts the list in
  Localist's reply; if that item isn't clearly one result, the reply answers from the conversation.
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
