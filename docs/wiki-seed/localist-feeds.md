---
type: SYSTEM
title: The Localist Live Feed (News Brief, Hacker News, GitHub Watch Feed)
description: The Live Feed panel beside the chat. It holds a Daily News Brief, the top Hacker News stories and a GitHub Watch Feed of new releases. "Tell me more" on a story brings it into the chat.
tags: [localist, live-feed, news, hacker-news, github, feeds]
created: 2026-12-09
updated: 2026-12-21
---

## The three blocks

- **Daily News Brief:** headlines for your home country, your state and 3 topics you pick
  (Settings → Advanced → Daily News Brief). It needs a NewsAPI key in Settings → Advanced → API
  Keys.
- **Hacker News:** today's top stories. No key needed.
- **GitHub Watch Feed:** new releases from repos you watch on GitHub, plus repos you pin by
  `owner/repo` in Settings → Advanced → Pinned GitHub Repos. It needs a GitHub token in API Keys: a
  classic token with no scopes selected, since Localist only reads public data. Chat uses the same
  list: a watched or pinned repo is recognised by name, and "my repo" means your own one.

Each block can be collapsed.

## Tell me more

**Tell me more** on a news or Hacker News story starts a chat about it. Localist fetches that
article, or the Hacker News story with its top comments, and talks it through with you.

## The same sources in chat

"What's the latest news about …", "what's on Hacker News" and "latest release of owner/repo" use
the same sources (routes P3). "Daily news brief" in chat uses the settings above and adds world
news and Hacker News; it also uses Brave News if you've saved a Brave key (see
[[localist-daily-news-brief]]). News questions in chat fall back to web search when NewsAPI has
nothing.

Related: [[localist-tools]], [[localist-user-interface]].
