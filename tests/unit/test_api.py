"""Local API (7.2): token auth, the separate webhook token, settings validation, path safety, chat streaming."""
import asyncio
import json
import types

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ah import config
from ah.agent import phone
from ah.agent.core import Agent
from ah.api import server
from ah.config import Config
from ah.persona import Persona

TOKEN, HOOK = "api-token", "hook-token"


class Script:
    def __init__(self, *steps):
        self.steps = list(steps)

    async def stream_chat(self, body, read_timeout=None, source=None):
        yield {"choices": [{"delta": {"content": self.steps.pop(0)}}]}


class FakeJobs:
    def __init__(self):
        self.hooks = []

    async def webhook(self, source, body):
        self.hooks.append((source, body))
        return "hook-1"

    async def list_jobs(self):
        return "Nothing scheduled."

    async def tasks_status(self):
        return "No background tasks."


def make_core(tmp_path, *replies):
    cfg = Config()
    cfg.paths.models_root = str(tmp_path / "models")
    agent = Agent(cfg, Script(*replies), Persona(id="t", name="T", soul="You are T."))
    agent.db.execute("DELETE FROM traces")  # agent.db is shared by the whole test run
    applied = []
    core = types.SimpleNamespace(
        cfg=cfg, agent=agent, persona=agent.persona, events=server.Events(), jobs=FakeJobs(), voice=None,
        discord=None, telegram=None, llm_status="loaded", tuning=None, applied=applied,
        runtime=types.SimpleNamespace(model="m", kind="llama"),
        calendar=types.SimpleNamespace(connected=lambda: False, accounts=lambda: []),
        voice_joined=lambda: False, apply_settings=lambda: applied.append(1))
    return core


@pytest.fixture
def api(tmp_path, monkeypatch):
    saved = []
    monkeypatch.setattr(server.config, "save", lambda cfg: saved.append(cfg))  # never the real config/ah.toml
    monkeypatch.setattr(server.config, "secret", lambda k: HOOK if k == "WEBHOOK_TOKEN" else "")
    phone.FILE.unlink(missing_ok=True)

    def run(test, *replies, hook_token=HOOK):
        monkeypatch.setattr(server.config, "secret", lambda k: hook_token if k == "WEBHOOK_TOKEN" else "")
        core = make_core(tmp_path, *replies)

        async def go():
            async with TestClient(TestServer(server.make_app(core, TOKEN))) as c:
                return await test(c, core, saved)
        return asyncio.run(go())
    return run


AUTH = {"Authorization": f"Bearer {TOKEN}"}


def test_every_route_needs_the_api_token(api):
    async def t(c, core, saved):
        assert (await c.get("/health")).status == 401
        assert (await c.get("/health", headers={"Authorization": "Bearer wrong"})).status == 401
        r = await c.get("/health", headers=AUTH)
        assert r.status == 200 and (await r.json())["ok"]
        assert (await c.get(f"/health?token={TOKEN}")).status == 200
        r = await c.get("/api/settings")
        assert r.status == 401 and r.headers["Access-Control-Allow-Origin"]  # CORS even on refusals
        assert (await c.options("/api/settings")).status == 200  # preflight carries no token
        assert (await c.get("/health", headers={"X-Webhook-Token": TOKEN})).status == 401  # header only for hooks
    api(t)


def test_webhooks_use_their_own_token(api):
    async def t(c, core, saved):
        assert (await c.post("/webhook/ha", data="x", headers=AUTH)).status == 401  # the API token isn't it
        r = await c.post("/webhook/ha", data="door open", headers={"X-Webhook-Token": HOOK})
        assert r.status == 202 and core.jobs.hooks == [("ha", "door open")]
        assert (await c.post(f"/webhook/ci?token={HOOK}", data="ok")).status == 202
        assert (await c.post("/phone", json={"place": "home"}, headers=AUTH)).status == 401
        assert (await c.get("/api/settings", headers={"Authorization": f"Bearer {HOOK}"})).status == 401
    api(t)


def test_webhooks_closed_without_a_token(api):
    async def t(c, core, saved):
        assert (await c.post("/webhook/ha", data="x")).status == 401
        assert (await c.post("/webhook/ha", data="x", headers={"X-Webhook-Token": ""})).status == 401
        assert core.jobs.hooks == []
    api(t, hook_token="")


def test_phone_reports(api):
    async def t(c, core, saved):
        h = {"X-Webhook-Token": HOOK}
        r = await c.post("/phone", json={"place": "home", "battery": 50, "x": "ignored"}, headers=h)
        assert r.status == 200 and (await r.json())["place"] == "home"
        assert (await c.post("/phone", data="not json", headers=h)).status == 400
        assert (await c.post("/phone", json=[1, 2], headers=h)).status == 400
        assert (await (await c.get("/health", headers=AUTH)).json())["phone"]["battery"] == 50
    api(t)


def test_settings_patch_validates_and_saves(api):
    async def t(c, core, saved):
        r = await c.patch("/api/settings", json={"nope": {"a": 1}}, headers=AUTH)
        assert r.status == 400 and not saved
        r = await c.patch("/api/settings", json={"companion": {"idle_minutes": "soon"}}, headers=AUTH)
        assert r.status == 500 and not saved and core.cfg.companion.idle_minutes == 25  # rejected, unchanged
        r = await c.patch("/api/settings", json={"companion": {"idle_minutes": 40}}, headers=AUTH)
        assert r.status == 200 and (await r.json())["companion"]["idle_minutes"] == 40
        assert saved[-1].companion.idle_minutes == 40 and core.applied == [1]
    api(t)


def test_avatar_files_stay_in_their_folder(api, tmp_path):
    d = tmp_path / "models" / "avatars"
    d.mkdir(parents=True)
    (d / "a.vrm").write_bytes(b"vrm")
    (tmp_path / "models" / "secret.vrm").write_bytes(b"no")
    (d / "notes.txt").write_text("no")

    async def t(c, core, saved):
        assert await (await c.get("/api/avatars", headers=AUTH)).json() == ["a.vrm"]
        assert (await c.get("/api/avatars/a.vrm", headers=AUTH)).status == 200
        assert (await c.get("/api/avatars/..%2Fsecret.vrm", headers=AUTH)).status == 404
        assert (await c.get("/api/avatars/notes.txt", headers=AUTH)).status == 404
        assert (await c.get("/api/avatars/missing.vrm", headers=AUTH)).status == 404
    api(t)


def test_chat_streams_and_records(api):
    async def t(c, core, saved):
        assert (await c.post("/api/chat", json={"text": "  "}, headers=AUTH)).status == 400
        r = await c.post("/api/chat", json={"text": "hi"}, headers=AUTH)
        events = [json.loads(line[5:]) for line in (await r.text()).split("\n\n") if line.startswith("data:")]
        assert [e["type"] for e in events] == ["text_delta", "done"] and events[0]["text"] == "Hello."
        assert core.agent.db.execute("SELECT COUNT(*) FROM traces WHERE channel='text'").fetchone()[0] == 1
    api(t, "Hello.")


def test_unknown_ids_are_404(api):
    async def t(c, core, saved):
        assert (await c.post("/api/approvals/nope", json={"yes": True}, headers=AUTH)).status == 404
        assert (await c.post("/api/harness/abc123", json={"accept": True}, headers=AUTH)).status == 404
        assert (await c.get("/api/personas/..%2F..%2Fetc", headers=AUTH)).status == 404
        r = await c.get("/api/harness", headers=AUTH)
        assert r.status == 200 and (await r.json())["proposals"] == []
    api(t)


def test_active_persona_cant_be_deleted(api):
    async def t(c, core, saved):
        assert (await c.delete("/api/personas/t", headers=AUTH)).status == 409
    api(t)
