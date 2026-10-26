---
name: morning-brief
description: The day's plan: events, reminders, what's pending, and today's step toward each goal, delivered where the user is.
---

1. Call get_presence.
2. If a calendar is connected, list_events from now until the end of today. Call list_jobs for reminders due today and anything missed while the PC was off. Call tasks_status for background work.
3. memory_read goals. If there are none yet, end the brief by asking what two or three things they're working on these weeks; save each answer with memory_add (goals) when they reply.
4. Plan the day: for each goal, pick one concrete next step that fits around today's events. If a step needs a time, schedule a reminder for it. If you can do part of it yourself now (look something up, compare options, draft a message), say you'll do it and start it with delegate.
5. Write the brief: the first event and its time, how full the day is, reminders, anything pending or missed, then today's steps toward the goals. Under 100 words, spoken style, no lists.
6. Deliver it with notify (it speaks at the PC or goes to the phone). If you are already talking to the user, just say it.
