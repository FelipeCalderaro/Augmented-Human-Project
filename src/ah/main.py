"""ah-core entry point: API, agent, LLM router, voice session (4.3).

Secrets (AH_API_TOKEN, LIVEKIT_API_KEY, LIVEKIT_API_SECRET) come from the environment or the repo's
git-ignored `.env`, shared with ah-ui and livekit-server, so ah-core can also be started by hand.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import sys
import time
from pathlib import Path

from aiohttp import web
from loguru import logger

from ah import config
from ah import persona as persona_store
from ah.agent.core import Agent
from ah.api.server import Events, make_app, make_public_app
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
        # OpenRouter: the backend chosen in Settings, why it's on the local default instead (if it is), and its spend
        from ah.agent import budget
        self.wanted_backend, self.fell_back = cfg.llm.backend, ""
        self.spent = {**budget.openrouter_spend(), "at": time.strftime("%Y-%m-%d")}
        self.agent.on_meter = self._on_meter
        self._wire(self.runtime)
        self.voice = None
        self.hub = None
        self.discord = None  # DiscordBot when DISCORD_BOT_TOKEN is set
        self.telegram = None  # Telegram when TELEGRAM_BOT_TOKEN is set
        self.userbot = None  # the agent's own Telegram account when TELEGRAM_API_ID is set
        self.profile = "desk"  # desk | game (5.x), switched by desk.watch_games (SUP-05)
        self.game = ""  # the game being played, by name (Steam/Epic manifests, else the window title)
        self.tuning: asyncio.Task | None = None  # a nightly tune started from Settings (6.23)
        self.last_opener = time.monotonic()  # companion: no opener in the first min_gap after start
        self.llm_status = "starting"
        self.unloaded_for = ""  # "you play Cyberpunk 2077" while the models are unloaded for a heavy game
        self.agent.unloaded = lambda: self.unloaded_for  # set here, not at the end of startup: an unload can come first
        from ah.agent import (animate, desk, doctor, documents, dreams, feeds, graph, harness, phone, report, sandbox,
                              steam, tidy)
        from ah.agent.calendar import Calendar
        from ah.agent.jobs import Jobs

        from ah.agent.board import Board

        self.jobs = Jobs(self)
        self.board = Board(self)
        self.calendar = Calendar(self)
        self.agent.register(*desk.tools(self), *self.jobs.tools(), *self.board.tools(), *phone.tools(self), *steam.tools(self), *doctor.tools(self),
                            *harness.tools(self), *animate.tools(self), *tidy.tools(self), *report.tools(self),
                            *graph.tools(self), *feeds.tools(self), *dreams.tools(self.agent), *sandbox.tools(self),
                            *documents.tools(self))
        if cfg.claude.enabled:
            from ah.agent import capabilities, claude_code

            # Self-extension rides on Claude: it builds the new capabilities, so it has to be set up first.
            self.agent.register(*claude_code.tools(self), *capabilities.tools(self))
        self._calendar_tools()

    def _calendar_tools(self) -> None:
        """Calendar tools only once a provider is chosen: unconfigured, they'd only invite failing calls."""
        if self.cfg.calendar.provider and "list_events" not in self.agent.tools:
            self.agent.register(*self.calendar.tools())
        if self.cfg.calendar.provider == "google" and "read_email" not in self.agent.tools:
            from ah.agent import senses
            self.agent.register(senses.mail_tool(self))  # same Google sign-in as the calendar and the email sense

    async def notify(self, text: str, urgency: str = "normal") -> str:
        from ah.agent.desk import notify

        return await notify(self, text, urgency)

    async def ask_approval(self, approval: dict) -> None:
        """For runs with nobody to ask in-channel (background, scheduler, a Telegram call): out loud at the desk when
        they're at it, and on Telegram, saying what it's doing and what needs the OK. Neither answered in
        autonomy.call_if_unanswered_min: a Telegram call, where their yes or no answers it. Unanswered that long
        again, it's rejected (fails closed)."""
        from ah.agent import desk

        ub = self.userbot if self.userbot and self.userbot.ready() and self.userbot.owner else None
        ask = approval  # each channel words it with core.approval_text: what it would do and what it's for
        if ub and ub.in_call:  # the call asks out loud itself; the DM keeps a copy to answer
            await ub.ask(ask)
            return
        pres = desk.presence(self)
        spoken = bool(self.voice and self.voice.session and pres["at_pc"] and not pres["muted"])
        if spoken:
            self.voice.ask_approval(ask)
        if ub:
            await ub.ask(ask)
        elif self.telegram and self.telegram.ready():
            await self.telegram.ask(ask)
        elif self.voice and not spoken:
            self.voice.ask_approval(ask)
        asyncio.create_task(self._escalate(ask, ub))

    async def _escalate(self, ask: dict, ub) -> None:
        """Unanswered for `autonomy.call_if_unanswered_min`: a Telegram call (any approval, its own work too).
        Still unanswered that long again: rejected. 0: no call, and it times out as before."""
        a = self.agent.approvals.get(ask["id"])
        wait = self.cfg.autonomy.call_if_unanswered_min * 60
        if not a or not wait:
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.shield(a.future), wait)
        if not a.future.done() and ub and not ub.in_call:
            from ah.agent import desk
            from ah.agent.core import approval_text

            logger.info("approval {}: no answer in {} min; calling on Telegram", a.tool, wait // 60)
            ub.pending = ask  # their spoken yes / no in the call answers it
            # Not awaited: ringing can take a while, and the second wait counts from the call.
            asyncio.create_task(desk.call_owner(self, f"Sorry to call. {approval_text(ask)} Yes or no?"))
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.shield(a.future), wait)
        if not a.future.done():
            logger.info("approval {}: no answer after the call either; rejected", a.tool)
            self.agent.resolve(ask["id"], False)
        with contextlib.suppress(Exception):
            await a.future
        if self.voice and self.voice.pending and self.voice.pending.approval.get("id") == ask["id"]:
            self.voice.pending, self.voice.approving = None, False  # answered elsewhere: stop waiting for it here
            self.voice._set_state()

    def voice_joined(self) -> bool:
        return bool(self.voice and self.voice.room and self.voice.room.isconnected())

    async def _persona_model(self) -> None:
        """After a persona switch: its preferred model (which warms itself), else re-warm: a new persona is a new
        system prompt, so the old cached prefix is useless."""
        if not await self.follow_model():
            self.agent.warm()
        from ah.agent import phrases
        await phrases.ensure(self.agent, self.persona)  # its own unload-mode lines, once

    def wanted_model(self) -> str:
        """The model this moment calls for: the game model while a game holds the GPU, else the active persona's
        preferred one, else the desk model."""
        llm = self.cfg.llm
        if self.profile == "game" and llm.game_model:
            return llm.game_model
        if self.runtime.kind == "openrouter":  # a hosted model: the persona's and the game's are local presets
            return llm.openrouter_model
        return self.persona.model or (llm.lmstudio_model if self.runtime.kind == "lmstudio" else llm.primary_model)

    async def follow_model(self) -> str:
        """Hot swap to wanted_model() when it isn't loaded (a game started or ended, the persona changed). A model
        that isn't installed is reported and skipped: the current one keeps serving."""
        want = self.wanted_model()
        # Unloaded (by hand, or for a heavy game): no model until reload. A game starting after "free the GPU"
        # loaded one anyway (2026-10-30 23:01 and 23:07).
        if getattr(self, "unloaded_for", "") or not want or want.lower() == str(self.agent.model).lower() or self.llm_status == "switching":
            return ""
        known = {m["id"].lower(): m["id"] for m in await self.runtime.models()}
        if want.lower() not in known:
            logger.warning("model {} isn't installed; staying on {}", want, self.agent.model)
            self.events.publish("error", component="llm", message=f"{want} isn't installed (Settings → Models)")
            return ""
        logger.info("model: {} → {} ({}, persona {})", self.agent.model, known[want.lower()], self.profile, self.persona.id)
        await self.switch_model(known[want.lower()])
        return known[want.lower()]

    # --- game unload mode: a heavy game gets the GPU and CPU back ------------------------------------------------
    def unload_wanted(self) -> bool:
        """games.unload_on_game is on and the game playing is one it's for (games.unload_games, or any)."""
        g = self.cfg.games
        names = [n.strip().lower() for n in g.unload_games if n.strip()]
        return g.unload_on_game and self.profile == "game" and (
            not names or any(n in self.game.lower() for n in names))

    async def unload_models(self, why: str) -> None:
        """Stops llama-server (the LLM), frees the ASR and switches the mics off. A CPU TTS (Pocket, Kokoro) stays,
        so the light models (habits, the initiative bandit, alerts) can still speak urgent things as plain text."""
        if self.unloaded_for:
            return
        self.say_phrase("budget", game=self.game or "the game")  # in the persona's words, before the voice may go
        self.unloaded_for, self.llm_status = why, "unloaded"
        logger.info("models unloaded: {}", why)
        if self.runtime.kind == "llama":
            await self.runtime.stop()
        from ah.agent import decide, rank
        rank.stop()  # the embedding server too; it starts again on first use
        decide.stop()  # and the decision model: the GPU is the game's
        if self.voice:
            self.voice.set_mic(unloaded=True)
            await asyncio.to_thread(self.voice.asr.unload)
            if not (self.cfg.games.keep_tts and self.voice.engines.cpu_live()):
                self.voice.set_mic(speaker_off=True)
        self.events.publish("models", state="unloaded", why=why)
        from ah import flow
        flow.emit("doctor", "doctor", f"models unloaded because {why}")

    async def reload_models(self) -> None:
        if not self.unloaded_for:
            return
        logger.info("models reloading after: {}", self.unloaded_for)
        self.unloaded_for, self.llm_status = "", "switching"
        self.events.publish("models", state="loading")
        if self.voice:
            await asyncio.to_thread(self.voice.asr.ensure)
            self.voice.set_mic(unloaded=False, speaker_off=False)
        try:
            if self.runtime.kind == "llama":
                await self.runtime.start()
            await self.runtime.ensure_loaded(self.wanted_model())
            self.agent.model = self.wanted_model()
            self.llm_status = "loaded"
            self.agent.warm()
            self.say_phrase("full")
            if missed := self.agent.missed:  # they only got "my models are unloaded": answer them for real now
                self.agent.missed = []
                user = self.cfg.general.user_name or "the user"
                lines = "\n".join(f"- ({ch}) {t[:500]}" for ch, t in missed)
                await self.jobs.delegate(
                    f"While your models were unloaded for a game, {user} sent you these and got only an automatic "
                    f"'my models are unloaded' reply:\n{lines}\nAnswer or do each one now, in one message, starting "
                    f"with 'While you were playing:'. Skip any that no longer matter.", deliver="notify")
        except Exception as e:
            logger.exception("reload after the game")
            self.llm_status = "error"
            self.events.publish("error", component="llm", message=f"couldn't reload the model: {e}")
        self.events.publish("models", state="loaded")

    def say_phrase(self, key: str, **slots: str) -> None:
        """One of the persona's own unload-mode lines (agent/phrases.py), out loud at the desk when it can be heard."""
        from ah.agent import desk, phrases

        text = phrases.say(self.persona, self.cfg, key, **slots)
        if self.voice and self.voice.session and not self.voice.muted and desk.presence(self)["at_pc"]:
            self.voice.say_proactive(text)
        self.events.publish("voice_event", event="caption", text=text)

    async def follow_profile(self) -> None:
        """A game started or ended: unload for a heavy one when configured, else the game model swap."""
        if self.unload_wanted():
            await self.unload_models(f"you're playing {self.game or 'a game'}")
        elif self.unloaded_for and not self.unloaded_for.startswith("you asked"):
            await self.reload_models()
        else:
            await self.follow_model()

    async def switch_model(self, model: str) -> None:
        self.llm_status = "switching"
        self.events.publish("model_switch", model=model, phase="start")
        self.runtime.cfg = self.cfg
        await self.runtime.restart()  # llama: presets may have changed, and the router reads them at start
        await self.runtime.ensure_loaded(model)
        self.agent.model = model
        self.llm_status = "loaded"
        self.events.publish("model_switch", model=model, phase="done")
        self.agent.warm()  # its prompt cache, before anyone speaks

    async def set_backend(self, backend: str, lmstudio_url: str | None = None, save: bool = True,
                          model: str | None = None) -> None:
        """Live switch between ah-core's own llama-server, an LM Studio server and OpenRouter, optionally to a given
        model of it. save=False: a temporary fallback, the user's choice stays in ah.toml."""
        upd: dict = {"backend": backend, **({"lmstudio_url": lmstudio_url} if lmstudio_url else {})}
        if model:
            upd[{"openrouter": "openrouter_model", "lmstudio": "lmstudio_model"}.get(backend, "primary_model")] = model
        llm = self.cfg.llm.model_copy(update=upd)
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
        self._wire(new)
        await old.stop()
        await old.client.close()
        if save:  # the user's own choice: a fallback is over
            self.wanted_backend, self.fell_back, config.held_backend = backend, "", ""
        else:
            config.held_backend = self.wanted_backend if backend != self.wanted_backend else ""
        config.save(self.cfg)
        self.llm_status = "loaded"
        self.events.publish("llm_backend", backend=backend, model=new.model, fell_back=self.fell_back)
        self.agent.warm()

    # --- OpenRouter: spending limits, and the local default when it can't answer ---------------------------------
    def _wire(self, runtime) -> None:
        if runtime.kind == "openrouter":
            runtime.client.on_fail = lambda why: self.fall_back(f"OpenRouter failed ({why})")

    def over_budget(self) -> str:
        """Why OpenRouter is over a spending limit, or ""."""
        llm = self.cfg.llm
        if llm.budget_day_usd and self.spent["day"] >= llm.budget_day_usd:
            return f"today's OpenRouter budget (${llm.budget_day_usd:g}) is spent"
        if llm.budget_month_usd and self.spent["month"] >= llm.budget_month_usd:
            return f"this month's OpenRouter budget (${llm.budget_month_usd:g}) is spent"
        return ""

    def _on_meter(self, rec: dict) -> None:
        """Every logged request: OpenRouter's cost against the limits; over one, fall back."""
        if rec.get("backend") != "openrouter" or not rec.get("cost_usd"):
            return
        day = time.strftime("%Y-%m-%d")
        if self.spent["at"] != day:  # a new day (or month): re-read from the logs, this request already in them
            from ah.agent import budget
            self.spent = {**budget.openrouter_spend(), "at": day}
        else:
            self.spent["day"] += rec["cost_usd"]
            self.spent["month"] += rec["cost_usd"]
        if why := self.over_budget():
            self.fall_back(why)

    def fall_back(self, why: str) -> None:
        """OpenRouter can't be used now: switch to llm.fallback_backend (and its model) without saving it. The
        request that failed isn't retried; the next one is answered locally. watch_openrouter() comes back."""
        if self.runtime.kind != "openrouter" or self.fell_back or self.llm_status == "switching":
            return
        self.fell_back = why
        logger.warning("LLM: {}; falling back to {}", why, self.cfg.llm.fallback_backend)
        self.events.publish("error", component="llm", message=f"{why}: using the local model until it's back")

        async def go() -> None:
            try:
                await self.set_backend(self.cfg.llm.fallback_backend, save=False)
            except Exception as e:
                logger.error("LLM fallback to {} failed: {}", self.cfg.llm.fallback_backend, e)
                self.fell_back = ""  # still on OpenRouter: the next failure tries again
        asyncio.create_task(go(), name="llm-fallback")

    async def watch_openrouter(self, every_s: int = 600) -> None:
        """While fallen back from OpenRouter: back to it once it answers and the budget allows."""
        while True:
            await asyncio.sleep(every_s)
            if self.wanted_backend != "openrouter" or self.runtime.kind == "openrouter" or self.unloaded_for:
                continue
            from ah.agent import budget
            self.spent = {**budget.openrouter_spend(), "at": time.strftime("%Y-%m-%d")}
            if self.over_budget():
                continue
            try:
                await self.set_backend("openrouter", save=False)
                logger.info("LLM: back on OpenRouter after: {}", self.fell_back)
                self.fell_back, config.held_backend = "", ""
            except Exception as e:
                logger.info("LLM: OpenRouter still unavailable ({}); staying local", e)

    def apply_settings(self) -> None:
        """Settings saved from the UI that matter to the running agent and voice take effect now."""
        self.agent.cfg = self.cfg
        self.runtime.cfg = self.cfg  # the models folder (llm.models_dir) and the game model
        self.agent._system.clear()  # the language rule lives in the system prompt
        self._calendar_tools()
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
        if any(s["status"] == "error" for s in self.hub.status()):
            asyncio.create_task(self._retry_mcp(self.hub))
        return self.hub.status()

    async def _retry_mcp(self, hub, wait_s: float = 120) -> None:
        """A server that missed its startup window (files, 2026-10-31: npx took >30 s while the models loaded)
        stayed gone until a restart. One more try once startup has settled."""
        await asyncio.sleep(wait_s)
        if hub is self.hub:
            await hub.validate()
            self.events.publish("mcp", servers=hub.status())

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
        self.push_profile(p)
        asyncio.create_task(self._persona_model(), name="model")  # its own model if it has one; a warm cache either way
        self.events.publish("persona", id=p.id, name=p.name)
        logger.info("persona is now {} ({})", p.name, p.id)
        return p

    def push_profile(self, p: persona_store.Persona) -> None:
        """Every account the agent has shows the persona: the Discord bot's nickname and picture, the Telegram
        account's name, bio and photo."""
        logger.info("profile {} → Discord: {}, Telegram account: {}, Telegram bot: {}", p.name, bool(self.discord),
                    bool(self.userbot and self.userbot.ready()), bool(self.telegram and self.telegram.ready()))
        if self.discord:
            asyncio.create_task(self.discord.apply_persona(p))
        if self.userbot and self.userbot.ready():
            asyncio.create_task(self.userbot.apply_persona(p))
        if self.telegram and self.telegram.ready():
            asyncio.create_task(self.telegram.apply_persona(p))

    def start_userbot(self) -> None:
        """The agent's own Telegram account, once its API keys are in .env (at start, or saved from Settings)."""
        if self.userbot or not self.cfg.telegram.userbot or not (
                config.secret("TELEGRAM_API_ID") and config.secret("TELEGRAM_API_HASH")):
            return
        from ah.channels.userbot import Userbot

        self.userbot = Userbot(self)
        asyncio.create_task(self.userbot.run(), name="userbot")

    async def control(self, cmd: str) -> dict:
        if cmd == "unload":  # by hand (console, tray): stays unloaded until "reload", whatever the game does
            await self.unload_models("you asked me to free the GPU")
            return {"ok": True, "models": "unloaded"}
        if cmd == "reload":
            await self.reload_models()
            return {"ok": True, "models": self.llm_status}
        if cmd == "clear_context":  # every conversation, not just the voice one; needs no voice session
            n = self.agent.clear_context()
            self.events.publish("control", cmd=cmd)
            self.agent.warm()  # the cache held the old history: rebuild it for the next turn
            return {"ok": True, "cleared": n}
        if cmd == "stop":  # the reply being spoken, and every run generating right now (console, Telegram…)
            self.agent.stopped_at = time.perf_counter()
            if self.voice and self.voice.session:
                self.voice.session.interrupt(force=True)  # unforced, LiveKit may let the speech finish
            self.events.publish("control", cmd=cmd)
            return {"ok": True}
        if not self.voice:
            return {"ok": False, "error": "voice session not running"}
        if cmd in ("mute", "unmute"):
            self.voice.set_mic(muted=cmd == "mute")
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
    if port := cfg.hub.public_port:  # for a tunnel (Cloudflare): phone and webhooks only, never the API
        public = web.AppRunner(make_public_app(core), access_log=None)
        await public.setup()
        try:
            await web.TCPSite(public, "127.0.0.1", port).start()
            logger.info("hub endpoints (/phone, /webhook/*) on http://127.0.0.1:{}", port)
        except OSError:
            logger.error("hub port {} is taken; phone and webhooks only reach the local API", port)

    async def load_llm() -> None:
        try:  # an unreachable LM Studio or a missing token is reported in Settings, not a crash
            await core.runtime.start()
            await core.runtime.ensure_loaded(core.runtime.model)
            core.agent.model = core.runtime.model
            if core.unloaded_for:  # unloaded (a game, or by hand) while it was still loading: stay unloaded
                await core.runtime.stop()
                return
            core.llm_status = "loaded"
            if not await core.follow_model():  # the active persona's own model, or the game one (it warms itself)
                core.agent.warm()
            from ah.agent import phrases
            asyncio.create_task(phrases.ensure(core.agent, core.persona), name="phrases")  # a persona from before: once
            if core.runtime.kind == "openrouter" and (why := core.over_budget()):  # spent before this start
                core.fall_back(why)
        except Exception as e:
            core.llm_status = f"error: {e}"
            logger.error("LLM ({}): {}", core.runtime.kind, e)
            core.events.publish("error", component="llm", message=str(e))
            if core.runtime.kind == "openrouter":  # no key, or unreachable: the local default answers meanwhile
                core.fall_back(f"OpenRouter didn't start ({e})")
            else:
                await fallback_llm(str(e))

    async def fallback_llm(why: str) -> None:
        """The desk model didn't load (moved, deleted, too big): rather than no model at all, the game model or the
        smallest installed one that does tools. Settings still shows the error, and picking a model fixes it."""
        if core.runtime.kind != "llama":
            return
        try:
            models = [m for m in await core.runtime.models() if m["supported"] and m["tools_ok"] and m["id"] != core.runtime.model]
        except Exception:
            return
        pick = next((m for m in models if m["id"] == core.cfg.llm.game_model.lower()), None) or \
            min(models, key=lambda m: m["size_gb"], default=None)
        if not pick:
            return
        try:
            await core.runtime.restart()  # a router stuck on the failed load answers nothing else
            await core.runtime.ensure_loaded(pick["id"])
            core.agent.model, core.llm_status = pick["id"], f"loaded {pick['id']} (fallback: {why[:120]})"
            logger.warning("LLM: fell back to {} because {}", pick["id"], why)
        except Exception as e2:
            logger.error("LLM fallback to {} failed too: {}", pick["id"], e2)

    # The model load (~30 s) and the MCP servers (up to 30 s each when one hangs) run while the voices load:
    # at sign-in, voice used to wait ~100 s behind them. Tools appear in the agent as their servers answer.
    llm_task = asyncio.create_task(load_llm(), name="llm")
    asyncio.create_task(core.watch_openrouter(), name="openrouter-watch")
    asyncio.create_task(core.reload_mcp(), name="mcp")

    tasks = []
    if not args.no_voice:
        from ah.speech.tts_engine import TTS
        from ah.voice.session import VoiceSession

        engines = await asyncio.to_thread(TTS, cfg, core.persona)
        core.voice = await asyncio.to_thread(VoiceSession, cfg, core.agent, engines, core.lk_key, core.lk_secret)
        await llm_task  # her greeting needs the model
        tasks.append(asyncio.create_task(core.voice.run(), name="voice"))
    else:
        await llm_task
    token = os.environ.get("DISCORD_BOT_TOKEN") or config.env_file().get("DISCORD_BOT_TOKEN")
    if token and cfg.discord.enabled:
        from ah.channels.discord_bot import DiscordBot

        from ah.agent.tools import Tool

        core.discord = DiscordBot(core, token)
        for name, (schema, fn) in core.discord.tools().items():  # desk channels: "join me on Discord"
            core.agent.register(Tool(name, schema["function"]["description"], fn, risk="write"))
        core.agent.register(core.discord.inbox_tool(), core.discord.message_tool(), core.discord.away_tool())
        asyncio.create_task(core.discord.run(), name="discord")  # a failed login is a status, not a crash
    if token:
        from ah.channels.presence import Presence, app_id

        asyncio.create_task(Presence(core, app_id(token)).run(), name="presence")  # toggle: [discord] presence
    tg_token = config.secret("TELEGRAM_BOT_TOKEN")
    if tg_token and cfg.telegram.enabled:
        from ah.channels.telegram import Telegram

        core.telegram = Telegram(core, tg_token)
        asyncio.create_task(core.telegram.run(), name="telegram")
    if core.voice:  # APR-06: voice approvals go to the phone while the user is away (the account, else the bot)
        async def phone_ask(approval: dict) -> None:
            if core.userbot and core.userbot.ready() and core.userbot.owner:
                await core.userbot.ask(approval)
            elif core.telegram and core.telegram.ready():
                await core.telegram.ask(approval)
        core.voice.phone_ask = phone_ask
    core.start_userbot()
    asyncio.create_task(core.jobs.run(), name="jobs")  # background tasks, scheduler, retention
    from ah.agent import companion, context, desk, harness, initiative, reflect

    asyncio.create_task(companion.run(core), name="companion")  # she starts conversations herself
    asyncio.create_task(reflect.run(core), name="reflect")  # ALV-01: remembers without being told
    asyncio.create_task(desk.watch_games(core), name="games")  # SUP-05: Desk/Game profile
    core.agent.context = lambda: context.now_block(core)  # Jarvis step 1: what's going on, in each trusted prompt
    core.initiative = initiative.Initiative(core)  # step 3: decides on its own what's worth bringing up
    from ah import flow
    from ah.agent import commitments, doctor

    flow.connect(core.events.publish)  # Settings → Flow: information moving between the parts, live
    core.agent.publish = core.events.publish  # the console's trace: every run's steps, live
    if core.voice:  # the console's sphere: listening / speaking / emotion, like the floating avatar
        core.voice.publish = core.events.publish
        if core.unloaded_for:  # unloaded while the voice was still starting: its mic stays off too
            core.voice.set_mic(unloaded=True)

    core.agent.on_turn = lambda text, used: commitments.consider(core, text, used)  # "I'll pay it Friday"
    core.agent.gaming = lambda: core.profile == "game"  # replies get lighter while a game holds the GPU
    core.doctor = doctor.Doctor(core)  # notices when it is itself broken, fixes or says what to do
    asyncio.create_task(core.doctor.run(), name="doctor")
    if core.voice:  # muted at the desk: queued speech goes to the phone (Telegram), else a Discord DM
        async def off_desk(text: str) -> None:
            if not await desk.message_owner(core, text):
                raise RuntimeError("no Telegram or Discord")
        core.voice.off_desk = off_desk
    asyncio.create_task(context.watch(core), name="context")  # ... the activity log both read
    asyncio.create_task(core.initiative.run(), name="initiative")
    asyncio.create_task(harness.run(core), name="harness")  # 6.23: nightly self-tuning
    try:
        await asyncio.gather(*tasks) if tasks else await asyncio.Event().wait()
    finally:
        if core.discord:
            await core.discord.close()
        if core.telegram:
            await core.telegram.close()
        if core.userbot:
            await core.userbot.close()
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
    # Its own file too, whoever started it (the app, a terminal): restarts and crashes must leave a trace.
    logs = Path(os.path.expandvars(config.load().general.data_dir)) / "logs"
    logger.add(logs / "core.log", level=level, rotation="10 MB", retention=5, encoding="utf-8", enqueue=True)
    if level == "DEBUG":
        import logging

        logging.basicConfig(level=logging.INFO)  # LiveKit's own logs
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
