"""ah-core entry point: API, agent, LLM router, voice session (4.3).

Secrets (AH_API_TOKEN, LIVEKIT_API_KEY, LIVEKIT_API_SECRET) come from the environment or the repo's
git-ignored `.env`, shared with ah-ui and livekit-server, so ah-core can also be started by hand.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from aiohttp import web
from loguru import logger

from ah import config
from ah import persona as persona_store
from ah.agent.core import Agent
from ah.api.server import Events, make_app
from ah.models_manager.runtime import make_runtime


class Core:
    def __init__(self, cfg: config.Config, lk_key: str, lk_secret: str):
        self.cfg = cfg
        self.lk_key, self.lk_secret = lk_key, lk_secret
        self.events = Events()
        self.logs = Path(os.path.expandvars(cfg.general.data_dir)) / "logs"
        self.runtime = make_runtime(cfg, self.logs)
        self.agent = Agent(cfg, self.runtime.client, _active_persona(cfg))
        self.agent.model = self.runtime.model
        self.voice = None
        self.hub = None
        self.discord = None  # DiscordBot when DISCORD_BOT_TOKEN is set
        self.llm_status = "starting"

    def voice_joined(self) -> bool:
        return bool(self.voice and self.voice.room and self.voice.room.isconnected())

    async def switch_model(self, model: str) -> None:
        self.llm_status = "switching"
        self.events.publish("model_switch", model=model, phase="start")
        self.runtime.cfg = self.cfg
        await self.runtime.restart()  # llama: presets may have changed, and the router reads them at start
        await self.runtime.ensure_loaded(model)
        self.agent.model = model
        self.llm_status = "loaded"
        self.events.publish("model_switch", model=model, phase="done")

    async def set_backend(self, backend: str, lmstudio_url: str | None = None) -> None:
        """Live switch between ah-core's own llama-server and an LM Studio server."""
        llm = self.cfg.llm.model_copy(update={"backend": backend, **({"lmstudio_url": lmstudio_url} if lmstudio_url else {})})
        new_cfg = self.cfg.model_copy(update={"llm": llm})
        new = make_runtime(new_cfg, self.logs)
        previous, self.llm_status = self.llm_status, "switching"
        try:  # fails before anything changes if the new backend isn't reachable
            await new.start()
            await new.ensure_loaded(new.model)
        except Exception:
            self.llm_status = previous
            await new.stop()
            await new.client.close()
            raise
        old, self.runtime, self.cfg = self.runtime, new, new_cfg
        self.agent.cfg, self.agent.llm, self.agent.model = new_cfg, new.client, new.model
        await old.stop()
        await old.client.close()
        config.save(self.cfg)
        self.llm_status = "loaded"
        self.events.publish("llm_backend", backend=backend, model=new.model)

    def apply_settings(self) -> None:
        """Settings saved from the UI that matter to the running agent and voice take effect now."""
        self.agent.cfg = self.cfg
        self.agent._system.clear()  # the language rule lives in the system prompt
        if self.voice:
            self.voice.apply_language(self.cfg)

    async def reload_mcp(self) -> list[dict]:
        """(Re)connects the MCP servers in config/mcp.json; the agent sees the new tool list next turn."""
        from ah.agent.mcp_hub import McpHub

        old, self.hub = self.hub, McpHub()
        if old:
            await old.close()
        await self.hub.start()
        self.agent.hub = self.hub
        self.events.publish("mcp", servers=self.hub.status())
        return self.hub.status()

    @property
    def persona(self) -> persona_store.Persona:
        return self.agent.persona

    async def activate_persona(self, pid: str) -> persona_store.Persona:
        """Hot switch: the next turn speaks as the new persona, in its voice, with its own history."""
        p = persona_store.load(pid)
        self.agent.set_persona(p)
        self.cfg = self.cfg.model_copy(update={"persona": config.PersonaSel(active=pid)})
        config.save(self.cfg)
        if self.voice:
            try:
                await self.voice.apply_persona(p)
            except Exception as e:  # the switch stands; the voice falls back (TTS-13) and Settings shows which
                logger.exception("voice for persona {}: {}", p.id, e)
                self.events.publish("error", component="tts", message=str(e))
        self.events.publish("persona", id=p.id, name=p.name)
        logger.info("persona is now {} ({})", p.name, p.id)
        return p

    async def control(self, cmd: str) -> dict:
        if not self.voice:
            return {"ok": False, "error": "voice session not running"}
        if cmd in ("mute", "unmute"):
            self.voice.set_mic(muted=cmd == "mute")
        elif cmd == "stop" and self.voice.session:
            self.voice.session.interrupt()
        elif cmd == "new_conversation":
            self.agent.new_session("desktop-voice")
        else:
            return {"ok": False, "error": f"unknown command {cmd!r}"}
        self.events.publish("control", cmd=cmd)
        return {"ok": True}


def _active_persona(cfg: config.Config) -> persona_store.Persona:
    persona_store.seed()
    try:
        return persona_store.load(cfg.persona.active)
    except (FileNotFoundError, ValueError):
        available = persona_store.list_all()
        if not available:
            raise RuntimeError(f"no personas in {persona_store.PERSONAS}")
        logger.warning("persona {!r} not found; using {!r}", cfg.persona.active, available[0].id)
        return available[0]


async def amain(args) -> None:
    cfg = config.load()
    s = config.load_secrets()  # same .env as ah-ui and livekit-server
    core = Core(cfg, s["LIVEKIT_API_KEY"], s["LIVEKIT_API_SECRET"])

    runner = web.AppRunner(make_app(core, s["AH_API_TOKEN"]), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", args.port).start()  # SEC-01
    except OSError:
        logger.error("port {} is taken: another ah-core is already running (the app starts one).", args.port)
        await runner.cleanup()
        return
    logger.info("API on http://127.0.0.1:{}", args.port)

    try:  # an unreachable LM Studio or a missing token is reported in Settings, not a crash
        await core.runtime.start()
        await core.runtime.ensure_loaded(core.runtime.model)
        core.llm_status = "loaded"
    except Exception as e:
        core.llm_status = f"error: {e}"
        logger.error("LLM ({}): {}", core.runtime.kind, e)
        core.events.publish("error", component="llm", message=str(e))

    await core.reload_mcp()

    tasks = []
    if not args.no_voice:
        from ah.speech.tts_engine import TTS
        from ah.voice.session import VoiceSession

        engines = await asyncio.to_thread(TTS, cfg, core.persona)
        core.voice = await asyncio.to_thread(VoiceSession, cfg, core.agent, engines, core.lk_key, core.lk_secret)
        tasks.append(asyncio.create_task(core.voice.run(), name="voice"))
    token = os.environ.get("DISCORD_BOT_TOKEN") or config.env_file().get("DISCORD_BOT_TOKEN")
    if token and cfg.discord.enabled:
        from ah.channels.discord_bot import DiscordBot

        core.discord = DiscordBot(core, token)
        core.agent.local.update(core.discord.tools())
        asyncio.create_task(core.discord.run(), name="discord")  # a failed login is a status, not a crash
    if token:
        from ah.channels.presence import Presence, app_id

        asyncio.create_task(Presence(core, app_id(token)).run(), name="presence")  # toggle: [discord] presence
    try:
        await asyncio.gather(*tasks) if tasks else await asyncio.Event().wait()
    finally:
        if core.discord:
            await core.discord.close()
        await core.runtime.stop()  # SUP-08
        await core.runtime.client.close()
        if core.hub:
            await core.hub.close()
        await runner.cleanup()


def main() -> None:
    from ah import ensure_utf8

    ensure_utf8("ah.main")
    p = argparse.ArgumentParser(prog="ah-core")
    p.add_argument("--port", type=int, default=8766)
    p.add_argument("--no-voice", action="store_true", help="API + agent only")
    args = p.parse_args()
    level = os.environ.get("AH_LOG_LEVEL", "INFO").upper()
    logger.remove()
    logger.add(sys.stderr, level=level)
    if level == "DEBUG":
        import logging

        logging.basicConfig(level=logging.INFO)  # LiveKit's own logs
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
