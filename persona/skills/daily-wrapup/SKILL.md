---
name: daily-wrapup
description: End of day: what got done, how each goal moved, what's open, and tomorrow planned.
---

1. tasks_status and list_jobs for what ran and what's pending. memory_read goals and loops.
2. If a calendar is connected, list_events for tomorrow; find the first event.
3. Review on the board: task_list (include_done for today's). Complete cards that got done today (task_done), move stuck ones back to todo or to waiting with task_ask if they need the user. For each goal, update its next step with memory_replace when it moved; drop it if they finished or abandoned it. Close follow-ups in loops that were handled today the same way.
4. Plan tomorrow: one next card per goal in todo that fits around tomorrow's events (task_add or task_update); schedule a reminder for any step with a time. Anything you can prepare tonight on your own (research, a comparison, a draft), start with delegate so it's ready in the morning.
5. own_record: what went wrong for you today. If something did (a wrong answer, a failed tool, initiatives they ignored), one honest sentence on it and what you'll do differently; mention rule proposals waiting for them.
6. pc_time for today: hours of work, play and the rest, and the top programs.
7. Health check: phone_health for today's activity (steps, distance, active calories, any workout, heart rate, screen time) and last night's sleep; weather_forecast for tomorrow. Judge the day: moved enough or not (under about 5000 steps is a sitting day), trained as planned or not, and what that means for tonight (sleep time) and tomorrow (tomorrow's weather against any outdoor plan or training).
8. Your final answer is the report, in Markdown: `# Wrap-up, <weekday> <date>`, then `## Done` (what got done, how each goal moved), `## Open` (what's still open, waiting on them), `## Time` (the PC time from step 6 in one line: work, play, other, and the top program), `## Health` (the day's activity and sleep in a small table, and your one-line judgement), `## Tomorrow` (first event, when to leave, the weather and what to plan around it), then your own line from step 5, if any. Don't call notify: it's delivered for you as a spoken summary and a PDF on their Telegram.
