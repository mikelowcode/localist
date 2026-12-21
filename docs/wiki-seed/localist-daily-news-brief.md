---
type: SYSTEM
title: How the daily news brief works
description: Ask for the "daily news brief" in chat to get about 16 of the day's stories in sections (US or your country, World, your state, your topics, Hacker News) from several sources at once, each with its age.
tags: [localist, news, daily-news-brief, chat, live-feed]
created: 2026-12-21
updated: 2026-12-21
---

**"Daily news brief"** is the phrase that asks for the day's news. Localist gathers about 16
stories in sections, using the settings in Settings → Advanced → Daily News Brief:

- **US** (or your home country): 3 stories.
- **World:** 3 stories.
- **Your state:** 3 stories whose headline names it.
- **Each saved topic:** 2 stories. With no topics saved: Business and Technology.
- **Hacker News:** the top 2 from the front page.

**Sources.** NewsAPI, Brave News (if you saved a Brave key) and Hacker News, all asked at once. If
one fails, the next is tried, and the brief says which source had nothing.

**Choosing stories** uses no model. Stories older than 48 hours, home pages and repeats of the
same story are left out, opinion pieces and live blogs are used only when a section has nothing
else, and no outlet gets more than 2 stories. Each story shows how
old it is, because NewsAPI's free plan runs about a day behind.

**In the chat** the section headings are blue and each story is on its own line. The stories'
links are listed under the reply. The brief is kept for 30 minutes; ask to "refresh" it for a new
one.

**Other wordings.** "Daily news brief on Nvidia" searches the news for Nvidia instead. Other ways of
asking for the news ("What's happening today?") run a single news search.

**Following up.** "Tell me more about the second one", "the first Hacker News story", or a
headline you paste opens that story. The buttons under the reply suggest a story or its comments;
see [[localist-follow-up-suggestions]].

Related: [[localist-feeds]], [[localist-tools]].
