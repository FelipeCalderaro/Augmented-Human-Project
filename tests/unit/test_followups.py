"""Follow-ups are raised once, go with their job, and aren't stored twice in other words."""
import asyncio

from ah.agent import memory


def test_rewordings_are_one_follow_up_but_facts_can_change(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "path", lambda f: tmp_path / memory.FILES[f])
    add = lambda f, t: asyncio.run(memory.memory_add(f, t))[1]  # noqa: E731
    assert add("loops", "(2026-10-27) Follow up on the status of the down modules browseros-neo and obsidian.").startswith("Remembered")
    assert add("loops", "(2026-10-28) Follow up on the status of the down modules: browseros-neo and obsidian") == "Already remembered."
    assert add("loops", "(2026-10-28) Ask how the dentist went").startswith("Remembered")
    assert add("memory", "Weighs 80 kg").startswith("Remembered") and add("memory", "Weighs 82 kg").startswith("Updated")
    assert "80 kg" not in memory.path("memory").read_text("utf-8")  # news replaces the old fact


def test_a_follow_up_waiting_on_its_job_isnt_raised(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "path", lambda f: tmp_path / memory.FILES[f])
    asyncio.run(memory.memory_add("loops", "(2026-10-27) Get the apartment invoice downstairs [job 93b4d10e]"))
    asyncio.run(memory.memory_add("loops", "(2026-10-27) Ask how the dentist went"))
    assert memory.due_loops("2026-10-27") == ["- (2026-10-27) Ask how the dentist went"]


def test_a_job_that_told_them_itself_doesnt_send_its_status_too(monkeypatch):
    """12:43: "reminder: get the apartment invoice" and then "Done. Reminder sent to your phone"."""
    import types

    from ah.agent.jobs import Jobs
    sent = []

    class Agent:
        async def run(self, session, task, channel):
            yield types.SimpleNamespace(type="tool_completed", data={"tool": "notify", "ok": True}, text="")
            yield types.SimpleNamespace(type="text_delta", data={}, text="Done. Reminder sent to your phone.")

    async def notify(text, urgency="normal"):
        sent.append(text)
    j = object.__new__(Jobs)
    j.core = types.SimpleNamespace(agent=Agent(), notify=notify, board=None)
    j.tasks, j.queue = {}, asyncio.Queue()
    j.db = types.SimpleNamespace(execute=lambda *a: None)

    async def go():
        await j.queue.put(("job-1", "(Scheduled job, due now.) Remind the user (notify): invoice", "notify"))
        worker = asyncio.create_task(j._worker())
        await asyncio.sleep(0.05)
        worker.cancel()
    asyncio.run(go())
    assert sent == [] and j.tasks["job-1"]["state"] == "done"


def test_stop_watching_a_steam_friend(tmp_path, monkeypatch):
    import types

    from ah.agent import steam
    monkeypatch.setattr(steam, "WATCH", tmp_path / "steam_watch.json")
    monkeypatch.setattr(steam.config, "secret", lambda k: "key")
    steam._save([{"id": "1", "name": "Kairan", "game": "", "once": False}, {"id": "2", "name": "Lilith", "game": "", "once": False}])
    cfg = types.SimpleNamespace(senses=types.SimpleNamespace(steam=True), steam=types.SimpleNamespace(steam_id="x"))
    watch = next(t for t in steam.tools(types.SimpleNamespace(cfg=cfg)) if t.name == "steam_watch")
    ok, out = asyncio.run(watch.fn(friend="kairan", game="", once=False, remove=True))
    assert ok and "Stopped watching 1" in out and [w["name"] for w in steam.watches()] == ["Lilith"]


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


def test_a_done_reminder_job_isnt_raised_again():
    """2026-11-04: a fired "Remind Felipe to contact Base T1" job sat in the Now note as an order and went out 3 times,
    the last right after "Thx, just contacted them"."""
    import sqlite3
    import time
    import types

    from ah.agent import context, initiative
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE jobs(id, skill, prompt, next_run, enabled)")
    db.execute("CREATE TABLE traces(ts, channel, user_text, reply)")
    db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id, role, content, ts)")
    core, now = types.SimpleNamespace(), time.time()
    db.execute("INSERT INTO traces VALUES (?, 'background', '(Scheduled job, due now.) Remind them to call T1', 'ok')",
               (now - 600,))
    line = context.own_status(core, db)
    assert "finished" in line and "nothing left to do" in line and "Scheduled job" not in line
    db.execute("UPDATE traces SET ts = ?", (now - 3 * 3600,))
    assert context.own_status(core, db) == ""  # hours old: no longer what it's doing
    db.executemany("INSERT INTO messages(session_id, role, content, ts) VALUES (?, 'user', ?, ?)",
                   [("2b:telegram:2026-11-04", "Thx, just contacted them", now - 60),
                    ("2b:task:job-1", "(Scheduled job, due now.) Remind them", now - 30),
                    ("2b:sbx-test-1", "make a QR code", now - 20)])
    assert initiative.recent_owner(db, now) == ["Thx, just contacted them"]
