---
name: memory-tidy
description: Weekly memory review: tidy facts, follow-ups and goals, then tell the user what changed.
---

1. Call tidy_memory. It deletes repeats, stale facts, finished goals and done follow-ups (with a backup).
2. memory_read goals. If a goal's next step looks already done or out of date, fix that line with memory_replace.
3. Notify the user (low urgency) in two or three lines: what was removed or updated, and that the backups are in the memory folder. If nothing changed, notify nothing.
