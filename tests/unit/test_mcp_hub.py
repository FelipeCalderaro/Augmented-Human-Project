import asyncio
import json
import sys

from ah.agent.mcp_hub import McpHub

# A minimal stdio MCP server built with the SDK, so the test needs no network and no npx.
SERVER = '''
from mcp.server.mcpserver import MCPServer
app = MCPServer("echo")
@app.tool()
def echo(text: str) -> str:
    return "echo: " + text
app.run()
'''


def test_dead_server_fails_alone(tmp_path):
    """A server that refuses connections (the crash Felipe hit) must fail only itself, and close() must return."""
    script = tmp_path / "echo_server.py"
    script.write_text(SERVER, "utf-8")
    cfg = tmp_path / "mcp.json"
    cfg.write_text(json.dumps({"mcpServers": {
        "echo": {"command": sys.executable, "args": [str(script)]},
        "dead": {"url": "http://127.0.0.1:9/mcp", "startup_timeout_s": 5},
        "anilist": {"disabled": True},  # a built-in, turned off by name
    }}), "utf-8")

    async def main():
        hub = McpHub(cfg)
        await hub.start()
        status = {s["name"]: s["status"] for s in hub.status()}
        ok, out = await hub.call("echo__echo", {"text": "hi"})
        await asyncio.sleep(0.2)  # the dead server's failure must not have cancelled this task
        hub.servers["echo"].status = "error"  # as if its connection had died: validate must reconnect it
        checked = {s["name"]: s["status"] for s in await hub.validate()}
        ok2, _ = await hub.call("echo__echo", {"text": "again"})
        await asyncio.wait_for(hub.close(), 10)
        return status, ok, out, checked, ok2

    status, ok, out, checked, ok2 = asyncio.run(asyncio.wait_for(main(), 90))
    assert status == {"echo": "ok", "dead": "error", "anilist": "disabled"}
    assert ok and out == "echo: hi"
    assert checked["echo"] == "ok" and checked["dead"] == "error" and ok2


def test_builtin_anilist_starts_without_config(tmp_path):
    """No mcp.json at all (a fresh install): AniList's tools are there, read-only and offered on voice."""
    async def main():
        hub = McpHub(tmp_path / "missing.json")
        await hub.start()
        names = {n: t.risk for n, t in hub.tools.items()}
        voice = {s["function"]["name"] for s in hub.schemas("voice")}
        await asyncio.wait_for(hub.close(), 10)
        return names, voice

    names, voice = asyncio.run(asyncio.wait_for(main(), 60))
    assert {f"anilist__anilist_{t}" for t in ("media", "staff", "character", "browse", "me", "notifications",
                                             "list", "recommend", "update")} <= set(names)
    assert names.pop("anilist__anilist_update") == "write"  # changes the user's own list
    assert set(names.values()) == {"read"} and "anilist__anilist_staff" in voice


def test_anilist_notification_text():
    from ah.mcp_servers.anilist import notification_text
    t = 1792640000
    assert notification_text({"__typename": "AiringNotification", "createdAt": t, "episode": 7,
                              "media": {"title": {"english": "Frieren"}}}).endswith("episode 7 of Frieren aired")
    assert notification_text({"__typename": "ActivityLikeNotification", "createdAt": t, "context": " liked your activity.",
                              "user": {"name": "ana"}}).endswith("ana liked your activity.")
    assert notification_text({"__typename": "MediaDeletionNotification", "createdAt": t, "context": " was removed",
                              "deletedMediaTitle": "Old Show"}).endswith("Old Show was removed")


def test_anilist_text_cleanup():
    from ah.mcp_servers.anilist import clean, day
    assert clean("Hi<br>there ~!secret end!~ [a link](http://x) __bold__") == "Hi there [spoiler hidden] a link bold"
    assert day({"year": 2020, "month": 4}) == "2020-4" and day(None) == "?"


def test_shipped_template_points_at_the_install():
    """The installer seeds config/mcp.json from the example; its paths must follow the install, not this PC."""
    from ah.agent.mcp_hub import ROOT, _expand
    spec = McpHub(ROOT / "config" / "mcp.example.json").load_config()
    assert _expand(spec["files"]["cwd"]) == str(ROOT) + "\\workspace"  # relative paths land in the workspace
    assert spec["workspace"]["disabled"]  # replaced by files
    on = [n for n, o in spec["files"]["tools"].items() if o.get("enabled", True)]
    assert len(on) == 8 and spec["files"]["tools"]["start_process"]["risk"] == "destructive"  # asks every time
