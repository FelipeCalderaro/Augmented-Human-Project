---
name: morning-brief
description: The day's plan: events, reminders, what's pending, and today's step toward each goal, delivered where the user is.
---

1. Call get_presence.
2. If a calendar is connected, list_events from now until the end of today. Call list_jobs for reminders due today and anything missed while the PC was off. Call tasks_status for background work.
3. memory_read goals. If there are none yet, end the brief by asking what two or three things they're working on these weeks; save each answer with memory_add (goals) when they reply.
4. Plan the day on the board: task_list. For each goal, make sure its project has a concrete next card (task_add if not; task_split one that's too big) and move today's into doing or todo, around today's events. If a step needs a time, schedule a reminder for it. If you can do part of it yourself now (look something up, compare options, draft a message), start it with delegate.
5. Body and weather: phone_health (how long they slept and when they woke, resting heart rate and HRV against their baseline, yesterday's steps and workout) and weather_forecast (today hour by hour). Read them together: short sleep or low HRV means a lighter day and an earlier night; rain or high UV at the time of an outdoor plan or training means a time or place to change. Say what to do about it, not just the numbers.
6. Your final answer is the report, in Markdown: `# Morning brief, <weekday> <date>`, then `## Today` (events and how full the day is, reminders, anything missed), `## Body` (sleep, recovery, what it means for today), `## Weather` (a small table of the hours that matter, and what to plan around), `## Goals` (today's step for each). Short sentences, real figures. Don't call notify: the report is delivered for you, a spoken summary where they are and the PDF on their Telegram. If you are already talking to the user, just say it.
