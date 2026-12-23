---
type: SYSTEM
title: How the calendar and reminders work
description: Save reminders and important dates in the sidebar calendar, or ask in chat ("remind me to call the dentist on Friday at 3pm", "every Monday", "on the 5th of every month"). Saved days show in blue, and reminders are remembered for recall in chat.
tags: [localist, calendar, reminders, dates, birthday, schedule, weekly, monthly, repeat]
created: 2026-12-23
updated: 2026-12-23
---

The month calendar sits in the sidebar, under Settings. Days with a reminder or important date
show their number in **bold blue**, faded once it's done. Today has a box.

**Without the AI.** Click a day, then **+ Add**: a title, an optional time, Reminder or Important
date, and **Repeats**: weekly, monthly, yearly or not at all. Tick entries done, or delete them,
in the same list. Ticking a repeating entry ticks that day only.

**From chat:**

- "Remind me to call the dentist on Friday at 3pm"
- "Save the date: Sam's birthday is March 4" (birthdays repeat every year)
- "Remind me every Monday to write a LinkedIn post"
- "Remind me to pay my subscription on the 5th of every month"

It's saved at once, with no model, and the card under the reply has **Undo**. "Every month" with
no day named starts today. Daily repeats and patterns like "every other Friday" aren't supported:
nothing is saved and the reply says so. Only a date Localist can't read ("the week after
Thanksgiving") goes to the model, once.

**Seeing what's coming:** "what's on my calendar this week?", or `/calendar` (add `today`, `week`,
`next week` or `month`).

**Memories.** Each entry is also a memory, so "what am I doing on Friday?" works in any
conversation. A one-off reminder's memory expires after its day (then shown as **Expired** in the
Memory tab); repeating ones never do. Deleting an entry removes its memory.

**Alerts:** a timed reminder shows a bar above the chat when due, only while Localist is open. No
Mac notifications or Apple Calendar sync.

**Settings → General → Calendar:** show or hide it, and start the week on Sunday or Monday.

Related: [[localist-episodic-memory]], [[localist-user-interface]], [[localist-planner-routing]].
