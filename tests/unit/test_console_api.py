"""What the console stands on: every run's steps on the live bus (thinking included, never in a reply), approvals
with arguments and Edit & Override, tools switched off, the workspace canvas (confined to its folder)."""
import asyncio
import json

from test_core_safety import N, Script, agent, run

from ah.agent.tools import Tool


def test_runs_are_traced_live_with_thinking_tools_and_the_end():
    class Thinker(Script):
        async def stream_chat(self, body, read_timeout=None, source=None):
            if not self.bodies:
                yield {"choices": [{"delta": {"reasoning_content": "They want the calendar. "}}]}
            async for ev in super().stream_chat(body, read_timeout):
                yield ev

    async def events(n):
        return "Workshop call 14:00"
    a = agent(Thinker(("list_events", {"n": 0}), "The workshop call is at 14:00."), Tool("list_events", "x", events, N))
    bus = []
    a.publish = lambda kind, **d: bus.append(d)
    evs = asyncio.run(run(a, "what's on today?", "telegram"))
    phases = [d["phase"] for d in bus]
    assert phases[0] == "start" and phases[-1] == "done" and "thinking" in phases
    assert {"tool_started", "tool_completed", "text_delta"} <= set(phases)
    done = next(d for d in bus if d["phase"] == "tool_completed")
    assert done["tool"] == "list_events" and "14:00" in done["out"]
    assert all(e.type != "thinking" for e in evs)  # reasoning never reaches a channel's reply
    assert next(d for d in bus if d["phase"] == "done")["usage"]["output_tokens"] > 0


def test_a_failed_run_is_traced_not_broken_by_the_trace():
    """An error event carries "kind"; passed into publish(kind, **data) it raised instead of being reported."""
    class Broken(Script):
        async def stream_chat(self, body, read_timeout=None, source=None):
            raise RuntimeError("model went away")
            yield
    a = agent(Broken())
    bus = []
    a.publish = lambda kind, **d: bus.append((kind, d))  # the real signature: kind is positional
    evs = asyncio.run(run(a, "hi", "text"))
    assert any(e.type == "error" for e in evs)
    err = next(d for k, d in bus if d.get("phase") == "error")
    assert err["error_kind"] == "RuntimeError" and "model went away" in err["message"]


def test_approval_carries_args_and_runs_with_the_edited_ones():
    sent = []

    async def send(n):
        sent.append(n)
        return "sent"
    a = agent(Script(("send", {"n": 1}), "Sent."), Tool("send", "x", send, N, risk="outbound"))
    bus = []
    a.publish = lambda kind, **d: bus.append(d)

    async def go():
        gen = a.run("s", "send it", "text")
        async for ev in gen:
            if ev.type == "approval_request":
                assert ev.data["args"] == {"n": 1}
                assert a.resolve(ev.data["id"], True, args={"n": 7})  # Edit & Override
        return True
    asyncio.run(go())
    assert sent == [7] and any(d["phase"] == "approval_request" and d["args"] == {"n": 1} for d in bus)


def test_switched_off_tools_are_not_offered():
    async def f(n):
        return "x"
    a = agent(Script(), Tool("list_events", "x", f, N), Tool("send_to_me", "x", f, N))
    a.cfg.agent.disabled_tools = ["send_to_me"]
    names = [s["function"]["name"] for s in a.tool_schemas("text")]
    assert "list_events" in names and "send_to_me" not in names


def test_workspace_canvas_stays_inside_the_workspace(api, tmp_path):  # noqa: F811
    ws = tmp_path / "ws"
    (ws / "projects" / "ahp").mkdir(parents=True)
    (ws / "projects" / "ahp" / "vps.md").write_text("# VPS\nHetzner CAX21", "utf-8")
    (tmp_path / "secret.txt").write_text("nope", "utf-8")

    async def t(c, core, saved):
        core.cfg.paths.workspace = str(ws)
        files = await (await c.get("/api/workspace", headers=AUTH)).json()
        assert [f["path"] for f in files] == ["projects/ahp/vps.md"]
        r = await c.get("/api/workspace/file", params={"path": "projects/ahp/vps.md"}, headers=AUTH)
        assert r.status == 200 and "Hetzner" in (await r.json())["text"]
        assert (await c.get("/api/workspace/file", params={"path": "../secret.txt"}, headers=AUTH)).status == 404
    api(t)


from test_api import AUTH, api  # noqa: E402,F401  (the fixture)


def test_claiming_background_work_without_delegate_gets_a_second_chance():
    """"I have initiated the background research task" after only memory_add: the relocation research never ran."""
    work = []

    async def f(n):
        return "ok"

    async def delegate(n):
        work.append(n)
        return "Started task t1."
    a = agent(Script(("memory_add", {"n": 0}), "I have initiated the background research task.",
                     ("delegate", {"n": 1}), "Research is running; the report comes when it's done."),
              Tool("memory_add", "x", f, N, risk="write"), Tool("delegate", "x", delegate, N))
    evs = asyncio.run(run(a, "Yes, do it in the background", "telegram"))
    assert work == [1] and any(e.type == "retract" for e in evs)
    assert "running" in "".join(e.text for e in evs if e.type == "text_delta").split("initiated")[-1]
    from ah.agent.core import STARTED
    assert STARTED.search("Mission accepted. Initiating deep research into cost of living for Singapore.")
    assert not STARTED.search("Starting tomorrow, the gym opens at six.")


def test_budget_sums_every_request_and_prices_the_same_traffic(tmp_path, monkeypatch):
    import time as _t

    from ah import config
    from ah.agent import budget
    monkeypatch.setattr(config, "ROOT", tmp_path)
    (tmp_path / "logs").mkdir()
    now = _t.time()
    rows = [{"ts": now, "channel": "telegram", "prompt_tokens": 30000, "output_tokens": 100, "requests": 2, "ms": 9000,
             "gen_ms": 8000, "model": "gemma"},
            {"ts": now, "channel": "background", "kind": "line", "prompt_tokens": 2000, "output_tokens": 50, "ms": 900,
             "model": "gemma"},
            {"ts": now, "run_id": "r", "tool": "web__search", "ok": False, "ms": 5}]
    (tmp_path / "logs" / f"agent-{_t.strftime('%Y-%m-%d')}.jsonl").write_text("\n".join(json.dumps(r) for r in rows), "utf-8")
    s = budget.summary(7, now)
    assert s["totals"]["input"] == 32000 and s["totals"]["requests"] == 3 and s["totals"]["lines"] == 1
    assert s["tools"] == [{"tool": "web__search", "calls": 1, "failed": 1}]
    sonnet = next(p for p in s["paid"] if "Sonnet" in p["model"])
    assert abs(sonnet["period"] - (32000 * 2 + 150 * 10) / 1e6) < 1e-6 and sonnet["period_cached"] < sonnet["period"]


def test_an_empty_answer_from_the_model_is_retried(monkeypatch):
    """A delegated task started while the chat was still running got an empty stream; "Done." closed its card."""
    class Flaky(Script):
        async def stream_chat(self, body, read_timeout=None, source=None):
            if not getattr(self, "flaked", False):
                self.flaked = True
                return
                yield
            async for ev in super().stream_chat(body, read_timeout):
                yield ev

    async def fast(_):
        return None
    monkeypatch.setattr("ah.agent.core.asyncio.sleep", fast)
    evs = asyncio.run(run(agent(Flaky("Singapore costs about twice Paraguay.")), "research it", "background"))
    assert "Singapore" in "".join(e.text for e in evs if e.type == "text_delta")


def test_the_budget_counts_every_request_the_client_makes(tmp_path, monkeypatch):
    """The embedded llama-server's own counts (timings, cache hits), from the client, whoever asked: summaries and
    tuning included. A day with those records doesn't count its run records again."""
    import time as _t

    from ah import config
    from ah.agent import budget
    from ah.agent.llm_client import LlamaClient
    got = []
    c = LlamaClient("http://x")
    c.meter = got.append
    c._meter("tuning", "gemma", c._usage({"timings": {"prompt_n": 900, "cache_n": 800, "predicted_n": 20}}), 0, _t.perf_counter())
    assert got[0]["source"] == "tuning" and got[0]["cached_tokens"] == 800 and got[0]["output_tokens"] == 20
    monkeypatch.setattr(config, "ROOT", tmp_path)
    (tmp_path / "logs").mkdir()
    now = _t.time()
    rows = [{"ts": now, **got[0], "backend": "llama"},
            {"ts": now, "kind": "call", "source": "voice", "model": "gemma", "prompt_tokens": 100, "output_tokens": 5,
             "ms": 300, "backend": "llama"},
            {"ts": now, "channel": "voice", "prompt_tokens": 100, "output_tokens": 5, "requests": 1, "ms": 300}]
    (tmp_path / "logs" / f"agent-{_t.strftime('%Y-%m-%d')}.jsonl").write_text("\n".join(json.dumps(r) for r in rows), "utf-8")
    s = budget.summary(1, now)
    assert s["totals"]["input"] == 1000 and s["totals"]["runs"] == 1 and s["cache_hit_pct"] == 80
    assert list(s["by_runtime"]) == ["embedded llama-server"] and "upkeep" in " ".join(s["by_source"])


def test_fresh_start_clears_the_conversation_and_the_turn_goes_on_without_it():
    """"It gets stuck on minor things": it (or the user) can clear the channel's history; memory stays."""
    from ah.agent import doctor
    fresh = doctor.tools(None)[0]
    assert fresh.name == "fresh_start"

    class Watch(Script):
        async def stream_chat(self, body, read_timeout=None, source=None):
            self.seen = getattr(self, "seen", []) + [[m.get("content") for m in body["messages"]]]
            async for ev in super().stream_chat(body, read_timeout):
                yield ev
    s = Watch(("fresh_start", {"reason": "stuck on the old weather question"}), "Okay, fresh start. Booking it now.")
    a = agent(s, fresh)
    a.note("s", "user", "what's the weather in Lisbon?", "text")
    a.note("s", "assistant", "Lisbon is sunny.", "text")
    asyncio.run(run(a, "forget that, book the dentist", "text"))
    assert any("Lisbon" in str(c) for c in s.seen[0])  # before: the old talk was in the prompt
    assert not any("Lisbon" in str(c) for c in s.seen[-1])  # after the tool: gone, this turn goes on
    left = [r[1] for r in a.db.execute("SELECT role, content FROM messages WHERE session_id=?", (a._key("s"),))]
    assert not any("Lisbon" in str(c) for c in left)


def test_a_tool_call_cut_by_the_voice_cap_is_retried_with_room():
    """Voice's short output cap truncated send_to_me's message: "Unterminated string", nothing sent."""
    sent, caps = [], []

    async def send(n):
        sent.append(n)
        return "sent"

    class Capped(Script):
        async def stream_chat(self, body, read_timeout=None, source=None):
            caps.append(body["max_tokens"])
            if len(caps) == 1:  # the first try runs out mid-arguments
                yield {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {
                    "name": "send", "arguments": '{"n": 4'}}]}, "finish_reason": "length"}]}
                return
            async for ev in super().stream_chat(body, read_timeout):
                yield ev
    a = agent(Capped(("send", {"n": 4}), "Sent to your Telegram."), Tool("send", "x", send, N))
    asyncio.run(run(a, "send my friends list to telegram", "voice"))
    assert sent == [4] and caps[1] >= 1024 > caps[0]
    from ah.agent.core import STARTED
    assert STARTED.search("I will proceed to gather information about your Steam friends and send it immediately.")
    assert STARTED.search("Please hold on for a moment while I prepare the details.")
