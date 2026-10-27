"""Memory tidy: orphaned follow-ups go by rule; the model only picks lines to delete, backed up, never half a file."""
import asyncio
import json
import sqlite3
import types

from ah.agent import memory, tidy

GOALS = """# What the user is working towards
- [high] Relocation Research (Singapore, Japan, Paraguay): next, research costs
- Leave the country: investigate cost of living for Singapore, Japan, and Paraguay
- Finish building AHP: next, choose a VPS
- Learn Japanese: next, pick a course
"""
LOOPS = "# Things to follow up on\n- (2099-01-01) Fill out your timesheet [job dead1234]\n- (2099-01-01) Ask about the trip\n"
USER = "# Felipe\n- Work starts at 09:00.\n- Felipe has training at 20:00 today.\n"


def core_with(tmp_path, monkeypatch, answer):
    monkeypatch.setattr(memory, "path", lambda f: tmp_path / memory.FILES[f])
    for f, body in (("goals", GOALS), ("loops", LOOPS), ("user", USER)):
        memory.path(f).write_text(body, "utf-8")
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.execute("CREATE TABLE jobs(id TEXT, kind TEXT, spec TEXT, prompt TEXT, enabled INT, next_run REAL)")
    seen = []

    async def complete(prompt, max_tokens=0, source=""):
        seen.append(prompt)
        return answer(prompt)
    agent = types.SimpleNamespace(db=db, complete=complete, persona=types.SimpleNamespace(name="2B"),
                                  cfg=types.SimpleNamespace(general=types.SimpleNamespace(user_name="Felipe")),
                                  _system={"voice": "x"})
    return types.SimpleNamespace(agent=agent), seen


def number_of(prompt, text):
    return next(int(ln.split(".")[0]) for ln in prompt.splitlines() if text in ln and ln[:1].isdigit())


def test_tidy_removes_orphans_repeats_and_stale_lines_with_a_backup(tmp_path, monkeypatch):
    core, seen = core_with(tmp_path, monkeypatch, lambda p: json.dumps({"drop": [
        {"n": number_of(p, "Leave the country"), "repeats": number_of(p, "Relocation Research")},
        {"n": number_of(p, "training at 20:00 today"), "why": "only true that day"}]}))
    gone = asyncio.run(tidy.tidy(core))
    assert "timesheet" not in memory.path("loops").read_text("utf-8") and "Ask about the trip" in memory.path("loops").read_text("utf-8")
    assert "timesheet" not in seen[0]  # the orphan went before the model saw anything
    goals = memory.path("goals").read_text("utf-8")
    assert "Leave the country" not in goals and "Relocation Research" in goals and "Learn Japanese" in goals
    assert "training" not in memory.path("user").read_text("utf-8") and "09:00" in memory.path("user").read_text("utf-8")
    assert len(gone) == 3 and core.agent._system == {}
    assert "Leave the country" in next(tmp_path.glob("GOALS.md.bak-*")).read_text("utf-8")


def test_a_repeat_must_keep_what_the_dropped_line_said():
    """The live run: "watching Blue Box" was called a repeat of "watching Even the Student Council"."""
    from ah.agent.tidy import checked
    entries = [("memory", "- Felipe is watching 'Blue Box' Season two."),
               ("memory", "- Felipe is currently watching the anime 'Even the Student Council Has Its Holes'."),
               ("user", "- Felipe's work shift begins at 09:00."), ("user", "- Work starts at 09:00 from Monday to Friday."),
               ("user", "- Felipe has training scheduled for today (2026-10-27) at 20:00.")]
    out = checked(entries, [{"n": 1, "repeats": 2}, {"n": 3, "repeats": 4}, {"n": 5, "why": "over"},
                            {"n": 2, "repeats": 99}, {"n": 2, "repeats": "x"}], "Felipe", "2026-10-27")  # bad refs: ignored
    assert list(out) == ["user"] and list(out["user"]) == ["- Felipe's work shift begins at 09:00."]


def test_lasting_facts_cant_go_as_stale(tmp_path, monkeypatch):
    """The live run: "Work starts at 09:00" and the goals were called "that day is over"; only time-bound lines can."""
    core, _ = core_with(tmp_path, monkeypatch, lambda p: json.dumps({"drop": [
        {"n": number_of(p, t), "why": "that day is over"} for t in ("Work starts", "Learn Japanese", "training at 20:00")]}))
    asyncio.run(tidy.tidy(core))
    user, goals = memory.path("user").read_text("utf-8"), memory.path("goals").read_text("utf-8")
    assert "Work starts" in user and "Learn Japanese" in goals and "training at 20:00" not in user


def test_a_done_claim_without_i_is_caught():
    """2026-10-27: "Memory cleaned up." with no tool called slipped past the claim check (it wanted an "I")."""
    from ah.agent.core import CLAIM
    assert all(CLAIM.search(s) for s in ("Memory cleaned up.", "Done.", "Email sent. Anything else?",
                                          "I have removed the old goal."))
    assert not any(CLAIM.search(s) for s in ("Your package was delivered yesterday.", "The election is done and "
                                             "dusted, Lula won.", "Status: all systems nominal."))


def test_a_greedy_or_broken_answer_changes_nothing(tmp_path, monkeypatch):
    core, _ = core_with(tmp_path, monkeypatch, lambda p: json.dumps({"drop": [
        {"n": number_of(p, t)} for t in ("Relocation", "Leave the country", "Finish building", "Learn Japanese")]}))
    asyncio.run(tidy.tidy(core))
    assert memory.path("goals").read_text("utf-8") == GOALS  # lasting goals with no reason and no repeat: all kept
    # A "repeat" of an unrelated line, or of a line also being dropped, isn't one.
    core, _ = core_with(tmp_path, monkeypatch, lambda p: json.dumps({"drop": [
        {"n": number_of(p, "Learn Japanese"), "repeats": number_of(p, "Work starts")},
        {"n": number_of(p, "Relocation"), "repeats": number_of(p, "Leave the country")},
        {"n": number_of(p, "Leave the country"), "repeats": number_of(p, "Relocation")}]}))
    asyncio.run(tidy.tidy(core))
    goals = memory.path("goals").read_text("utf-8")
    assert "Learn Japanese" in goals and "Relocation" in goals and "Leave the country" in goals
    # Fenced and cut off mid-list (the live model, 2026-10-27): the entries it did write still count.
    core, _ = core_with(tmp_path, monkeypatch, lambda p: '```json\n{"drop": [{"n": %d, "repeats": %d}, {"n": 9' %
                        (number_of(p, "Leave the country"), number_of(p, "Relocation Research")))
    asyncio.run(tidy.tidy(core))
    assert "Leave the country" not in memory.path("goals").read_text("utf-8")
    core, _ = core_with(tmp_path, monkeypatch, lambda p: "I think line 3 should go")
    assert all("job is gone" in g for g in asyncio.run(tidy.tidy(core)))  # only the rule-based part ran
    assert memory.path("goals").read_text("utf-8") == GOALS
