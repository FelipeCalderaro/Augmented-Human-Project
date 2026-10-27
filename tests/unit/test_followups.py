"""Follow-ups are raised once, go with their job, and aren't stored twice in other words."""
import asyncio

from ah.agent import memory


def test_rewordings_are_one_follow_up_but_facts_can_change(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "path", lambda f: tmp_path / memory.FILES[f])
    add = lambda f, t: asyncio.run(memory.memory_add(f, t))[1]  # noqa: E731
    assert add("loops", "(2026-10-27) Follow up on the status of the down modules browseros-neo and obsidian.").startswith("Remembered")
    assert add("loops", "(2026-10-28) Follow up on the status of the down modules: browseros-neo and obsidian") == "Already remembered."
    assert add("loops", "(2026-10-28) Ask how the dentist went").startswith("Remembered")
    assert add("memory", "Weighs 80 kg").startswith("Remembered") and add("memory", "Weighs 82 kg").startswith("Remembered")


def test_cancelling_or_deleting_a_job_closes_its_follow_up(tmp_path, monkeypatch):
    import sqlite3
    import types

    from ah.agent.jobs import Jobs
    monkeypatch.setattr(memory, "path", lambda f: tmp_path / memory.FILES[f])
    asyncio.run(memory.memory_add("loops", "(2026-10-27) Fill out your work timesheet [job 4e74853d]"))
    asyncio.run(memory.memory_add("loops", "(2026-10-27) Ask about the trip [job aaaa1111]"))
    j = object.__new__(Jobs)
    j.db = sqlite3.connect(":memory:", isolation_level=None)
    j.db.execute("CREATE TABLE jobs(id TEXT, enabled INT)")
    j.db.executemany("INSERT INTO jobs VALUES (?, 1)", [("4e74853d",), ("aaaa1111",)])
    j.core = types.SimpleNamespace()
    assert asyncio.run(j.cancel_job("4e74853d"))[0]
    assert j.delete_job("aaaa1111") == "deleted"
    assert memory.due_loops("2026-12-31") == []
