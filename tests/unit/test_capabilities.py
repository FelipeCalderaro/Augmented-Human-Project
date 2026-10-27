"""Self-extension: asks first, builds in the sandbox, plugs in only when its tests pass, never runs on the host."""
import asyncio
import json
import types

from ah.agent import capabilities as cap
from ah.agent.mcp_hub import McpHub


def test_build_runs_sandboxed_and_plugs_in_only_after_its_tests_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(cap, "HOME", tmp_path / "caps")
    monkeypatch.setattr(cap.config, "secret", lambda k: "tok")
    calls, results = [], {"pytest": 0}

    async def run(*args, cwd=None, env=None, timeout=600):
        calls.append(args)
        if "claude" in args:  # Claude Code "builds" it: writes the server into the mounted folder
            folder = args[args.index("-v") + 1].rsplit(":/work", 1)[0]
            (cap.Path(folder) / "server.py").write_text("# built", "utf-8")
            assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "tok" and "ANTHROPIC_API_KEY" not in env  # subscription only
        return (results["pytest"] if "pytest" in args else 0), "ok"
    monkeypatch.setattr(cap, "_run", run)
    added = []

    class Hub:
        async def add(self, name, spec):
            added.append((name, spec))
            return types.SimpleNamespace(status="ok", error="", tools=[types.SimpleNamespace(name="play")])
    cards = []
    board = types.SimpleNamespace(add=lambda *a, **k: cards.append(k) or 1, update=lambda n, **f: cards.append(f))
    core = types.SimpleNamespace(hub=Hub(), board=board, cfg=types.SimpleNamespace(claude=types.SimpleNamespace(model="")))

    ok, text = asyncio.run(cap.build(core, "Spotify control", "play music", ""))
    assert ok and "plugged in" in text and added[0][0] == "spotify_control"
    claude = next(a for a in calls if "claude" in a)
    assert claude[:3] == ("docker", "run", "--rm") and "--dangerously-skip-permissions" in claude  # in the container
    assert added[0][1]["command"] == "docker" and added[0][1]["args"][:2] == ["run", "-i"]  # runs sandboxed too
    assert added[0][1]["risk"] == "write" and cards[-1]["status"] == "done"
    assert "FastMCP" in (tmp_path / "caps" / "spotify_control" / "SPEC.md").read_text("utf-8")

    results["pytest"] = 1  # its tests fail: not plugged in
    ok, text = asyncio.run(cap.build(core, "Spotify control", "play music", ""))
    assert not ok and "tests failed" in text and len(added) == 1 and cards[-1]["status"] == "waiting"


def test_asks_first_needs_claude_and_docker_and_builds_one_at_a_time(monkeypatch):
    tool = cap.tools(types.SimpleNamespace(cfg=None))[0]
    assert tool.meta["always_ask"] and tool.risk == "outbound"  # every new project is approved first
    monkeypatch.setattr(cap.config, "secret", lambda k: "")
    assert "Claude isn't connected" in asyncio.run(cap.ready(None))
    monkeypatch.setattr(cap.config, "secret", lambda k: "tok")

    async def no_docker(*a, **k):
        return 1, "error"
    monkeypatch.setattr(cap, "_run", no_docker)
    assert "Docker isn't running" in asyncio.run(cap.ready(None))

    async def fine(cfg):
        return ""
    monkeypatch.setattr(cap, "ready", fine)
    cap._state.update(busy="other thing", day="", count=0)
    ok, text = asyncio.run(tool.fn("x", "y", ""))
    assert not ok and "one project at a time" in text
    cap._state.update(busy="")


def test_hub_hot_plugs_a_server_into_its_config(tmp_path, monkeypatch):
    hub = McpHub(tmp_path / "mcp.json")
    (tmp_path / "mcp.json").write_text(json.dumps({"mcpServers": {"kept": {"command": "x"}}}), "utf-8")

    async def launch(name, spec):
        from ah.agent.mcp_hub import Server
        hub.servers[name] = Server(name, status="ok")
    monkeypatch.setattr(hub, "_launch", launch)
    srv = asyncio.run(hub.add("spotify", {"command": "docker", "args": ["run"]}))
    saved = json.loads((tmp_path / "mcp.json").read_text("utf-8"))["mcpServers"]
    assert srv.status == "ok" and set(saved) == {"kept", "spotify"}
