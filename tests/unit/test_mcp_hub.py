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
    assert status == {"echo": "ok", "dead": "error"}
    assert ok and out == "echo: hi"
    assert checked == {"echo": "ok", "dead": "error"} and ok2
