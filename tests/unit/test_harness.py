import asyncio
import json
import time

from ah import persona as persona_store
from ah.agent import harness
from ah.agent.core import Agent
from ah.config import Config

RULE = "Keep spoken replies to two sentences."
LONG = " ".join(["word"] * 80) + "."


class FakeLLM:
    """Plays proposer, judge, reflector and the replying model, by what the prompt asks."""
    async def stream_chat(self, body, read_timeout=None, source=None):
        system = "\n".join(m["content"] for m in body["messages"])  # every call now leads with the language rule
        if "You improve the rules" in system:
            out = json.dumps({"add": [RULE], "remove": [], "why": "replies ran long"})
        elif "Two candidate replies" in system:
            a = system.split("\nA: ", 1)[1].split("\nB: ", 1)
            out = "A" if len(a[0]) < len(a[1]) else "B"  # prefers the shorter reply
        elif "failed repeatedly" in system:
            out = json.dumps({"lessons": ["web_search times out on long queries: keep them short"]})
        else:  # the replying model: follows the learned rule when it's in its prompt
            out = "Sure, done shortly." if RULE in system else LONG
        yield {"choices": [{"delta": {"content": out}}]}


def agent():
    persona_store.seed()
    a = Agent(Config(), FakeLLM(), persona_store.load("ayre"))
    a.db.execute("DELETE FROM traces")
    return a


def test_tune_proposes_probes_and_applies():
    a, cfg = agent(), Config()
    for f in harness.PROPOSALS.glob("*.json") if harness.PROPOSALS.exists() else []:
        f.unlink()
    for i in range(3):
        a.db.execute("INSERT INTO traces(run_id, session_id, channel, ts, user_text, reply, tools, flags) "
                     "VALUES (?,?,?,?,?,?,?,?)", (f"r{i}", "ayre:desktop-voice", "voice", time.time(),
                                                   f"what's the weather {i}", LONG, "[]", "long,interrupted"))
    p = asyncio.run(harness.tune_channel(a, cfg, "voice", time.time() - 3600))
    # Both candidates proposed the rule (merged once); each won all 3 replays.
    assert p and p["add"] == [RULE] and p["score"]["wins"] == 6 and p["score"]["losses"] == 0
    tools = {t.name: t for t in harness.tools(type("Core", (), {"agent": a})())}
    before = harness.rules_path("voice").read_text("utf-8")
    assert "background" not in tools["harness_decide"].channels  # never decided by a background run
    ok, _ = asyncio.run(tools["harness_decide"].fn(p["id"], True))
    assert ok and harness.learned(harness.rules_path("voice").read_text("utf-8")) == [RULE]
    assert RULE in a.system_prompt("voice") and harness.pending() == []
    asyncio.run(tools["harness_rollback"].fn("voice"))
    assert harness.rules_path("voice").read_text("utf-8") == before


def test_learned_section_roundtrip():
    rules = "# Voice\n\nBe brief.\n\n## Tools\n\nUse them."
    out = harness.with_learned(rules, ["One.", "Two."])
    assert harness.learned(out) == ["One.", "Two."] and "## Tools\n\nUse them." in out
    assert harness.learned(harness.with_learned(out, [])) == [] and "Be brief." in harness.with_learned(out, [])


def test_traces_flags_and_lessons():
    a = agent()
    a.db.execute("INSERT INTO traces(run_id, session_id, channel, ts, user_text, reply, tools, flags) VALUES "
                 "('t1','ayre:s','text',?,'set a timer','I set it.','[]','')", (time.time(),))
    a._react("ayre:s", "No, I meant tomorrow")
    assert a.db.execute("SELECT flags, next_user FROM traces WHERE run_id='t1'").fetchone() == ("corrected", "No, I meant tomorrow")
    a.flag("t1", "corrected")  # idempotent
    assert a.db.execute("SELECT flags FROM traces WHERE run_id='t1'").fetchone()[0] == "corrected"
    fail = json.dumps([{"name": "web_search", "ok": False, "out": "timeout"}])
    for i in range(2):
        a.db.execute("INSERT INTO traces(run_id, session_id, channel, ts, tools, flags) VALUES (?,?,?,?,?,?)",
                     (f"f{i}", "ayre:task", "background", time.time(), fail, "tool_failed"))
    harness.LESSONS.unlink(missing_ok=True)
    assert asyncio.run(harness.reflect_lessons(a, time.time() - 3600)) == 1
    assert "web_search times out" in a.system_prompt("background") and "web_search" not in a.system_prompt("voice")
