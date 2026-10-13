"""ah-agent: the one brain behind every channel (6.9): the active persona, sessions, streaming, prefill, tools.

Tools, approvals, memory tools, skills, compaction and the scheduler arrive in Phases 2-3; the prompt is
already laid out in the cache-friendly block order of 6.9.3 so they slot in without breaking AG-08.
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import sqlite3
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger

from ah import persona as persona_store
from ah.agent.llm_client import LlamaClient
from ah.config import DATA, ROOT, Config
from ah.persona import Persona, render

PERSONA = ROOT / "persona"
SPOKEN_CHANNELS = {"voice", "discord_voice"}  # short replies, no thinking, voice tool list
READ_ONLY_CHANNELS = {"voice", "discord", "discord_voice"}
HISTORY_TURNS = 20  # ponytail: fixed window until compaction (AG-12) lands
THINK = re.compile(r"<think>.*?(</think>|$)", re.S)


@dataclass
class AgentEvent:
    type: str  # text_delta | tool_started | tool_completed | done | error
    text: str = ""
    data: dict = field(default_factory=dict)


class Agent:
    def __init__(self, cfg: Config, llm: LlamaClient, persona: Persona):
        self.cfg = cfg
        self.llm = llm
        self.model = cfg.llm.primary_model
        self.persona = persona
        _seed_data(cfg)
        # Autocommit: with Python's implicit transactions, a run cancelled between its first write and its
        # commit (an interruption, a discarded speculative reply) kept the write lock forever, and any other
        # writer of agent.db got "database is locked". timeout: wait for a briefly busy database instead.
        self.db = sqlite3.connect(DATA / "agent.db", check_same_thread=False, isolation_level=None, timeout=10)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, channel TEXT, created REAL, title TEXT);
            CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT,
                tool_calls TEXT, tool_call_id TEXT, ts REAL, run_id TEXT);
            CREATE TABLE IF NOT EXISTS summaries(session_id TEXT, upto_message_id INTEGER, text TEXT);
            -- History from before personas was all Ayre's.
            UPDATE messages SET session_id = 'ayre:' || session_id WHERE instr(session_id, ':') = 0;
            UPDATE OR IGNORE sessions SET id = 'ayre:' || id WHERE instr(id, ':') = 0;
        """)
        self._system: dict[str, str] = {}  # per channel, built once per session start (AG-08)
        self._locks: dict[str, asyncio.Lock] = {}
        self._prefill_task: asyncio.Task | None = None
        self.hub = None  # McpHub, set by ah-core once its servers are connected
        # Built-in tools, name -> (OpenAI schema, async fn(**args) -> (ok, text)); desk channels only (not Discord).
        self.local: dict[str, tuple[dict, object]] = {}

    def set_persona(self, persona: Persona) -> None:
        """Hot switch: the next turn uses the new character and its own history; memory stays shared."""
        self.persona = persona
        self._system.clear()

    def _key(self, session_id: str) -> str:
        """Conversation history is per persona: "desktop-voice" with Ayre is not the same chat as with another."""
        return f"{self.persona.id}:{session_id}"

    # --- prompt (6.9.3) --------------------------------------------------------------------------
    def system_prompt(self, channel: str) -> str:
        if channel not in self._system:
            fill = lambda t: render(t, self.persona, self.cfg.general.user_name)
            rules = DATA / "rules" / f"{channel}.md"
            # Not on Discord: others read the replies, and a guest could ask a fetch tool to send it anywhere.
            memory = "" if channel.startswith("discord") else "\n\n".join(
                p.read_text("utf-8") for p in (DATA / "memory" / "USER.md", DATA / "memory" / "MEMORY.md") if p.exists())
            blocks = [fill(self.persona.soul),                                  # [1] persona
                      # [2] tool schemas travel in the request's `tools` field (request())
                      fill(rules.read_text("utf-8")) if rules.exists() else "",  # [3] channel rules
                      self._language_rule(),                                     # [3] system language
                      "# What you remember\n\n" + fill(memory) if memory else ""]  # [4] memory snapshot
            self._system[channel] = "\n\n".join(b.strip() for b in blocks if b.strip())
        return self._system[channel]

    LANGUAGE_NAMES = {"en": "English", "pt": "Brazilian Portuguese", "es": "Spanish", "fr": "French",
                      "de": "German", "it": "Italian"}

    def _language_rule(self) -> str:
        """Settings → Language. A fixed language overrides the persona's "reply in the language used"."""
        lang = self.cfg.general.language
        if lang == "auto":
            return ""
        name = self.LANGUAGE_NAMES.get(lang.split("-")[0], lang)
        return f"Always reply in {name}, even if {self.cfg.general.user_name or 'the user'} writes in another language."

    def messages(self, session_id: str, channel: str, user_text: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT role, content FROM messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
            (self._key(session_id), HISTORY_TURNS * 2)).fetchall()
        history = [{"role": r, "content": c} for r, c in reversed(rows)]
        return [{"role": "system", "content": self.system_prompt(channel)}, *history,
                {"role": "user", "content": user_text}]

    def tool_schemas(self, channel: str) -> list[dict]:
        local = [] if channel.startswith("discord") else [s for s, _ in self.local.values()]
        if not self.hub:
            return local
        # Read-only tools on: voice (a preemptive reply LiveKit later discards must never have changed anything;
        # SPEC-05/BR-03 don't exist yet) and Discord (anyone in the server can talk to it: untrusted, DSC-06).
        return [s for s in self.hub.schemas("voice" if channel in SPOKEN_CHANNELS else "text")
                if channel not in READ_ONLY_CHANNELS or self.hub.tools[s["function"]["name"]].risk == "read"] + local

    def request(self, session_id: str, channel: str, user_text: str, messages: list[dict] | None = None) -> dict:
        voice = channel in SPOKEN_CHANNELS
        body = {"model": self.model, "messages": messages or self.messages(session_id, channel, user_text)}
        if self.cfg.llm.backend == "lmstudio":
            if voice:  # AG-10; LM Studio honours this, not chat_template_kwargs, for thinking models
                body["reasoning_effort"] = "none"
        else:
            body.update({"id_slot": 0 if channel == "voice" else 1, "cache_prompt": True,  # AG-09
                         "chat_template_kwargs": {"enable_thinking": False} if voice else {}})  # AG-10
        if tools := self.tool_schemas(channel):  # block [2]: same list every turn (AG-08, SPEC-03)
            body["tools"] = tools
        return body

    # --- runs (6.9.2) ----------------------------------------------------------------------------
    async def run(self, session_id: str, user_text: str, channel: str = "voice",
                  run_id: str | None = None) -> AsyncIterator[AgentEvent]:
        """Streams the reply, running tool calls in between. History keeps only the user message and the
        final text, written when the run completes, so a cancelled or rejected preemptive run leaves no
        trace (SPEC-06)."""
        run_id = run_id or uuid.uuid4().hex
        key = self._key(session_id)  # fixed for the whole run, even if the persona switches meanwhile
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:  # AG-02: one active run per session
            if self._prefill_task:
                self._prefill_task.cancel()
            self._ensure_session(key, channel)
            messages = self.messages(session_id, channel, user_text)
            allowed = {s["function"]["name"] for s in self.tool_schemas(channel)}
            max_steps = self.cfg.agent.voice_max_steps if channel in SPOKEN_CHANNELS else self.cfg.agent.background_max_steps
            t0 = time.perf_counter()
            reply, usage, steps = [], {}, 0
            try:
                while True:
                    step_text, calls = [], {}
                    async for ev in self.llm.stream_chat(self.request(session_id, channel, user_text, messages)):
                        for choice in ev.get("choices", []):
                            d = choice.get("delta", {})
                            if d.get("content"):  # reasoning_content is dropped (CHK-06)
                                step_text.append(d["content"])
                                yield AgentEvent("text_delta", d["content"])
                            for tc in d.get("tool_calls") or []:  # AG-06: from the template, never free text
                                c = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "args": ""})
                                c["id"] = tc.get("id") or c["id"]
                                fn = tc.get("function") or {}
                                c["name"] += fn.get("name") or ""
                                c["args"] += fn.get("arguments") or ""
                        if ev.get("timings"):
                            usage = {"prompt_tokens": ev["timings"].get("prompt_n"),
                                     "cached_tokens": ev["timings"].get("cache_n"),
                                     "output_tokens": ev["timings"].get("predicted_n")}
                    reply += step_text
                    if not calls:
                        break
                    if steps >= max_steps:  # AG-07: an honest status, never silence
                        note = " I got partway, but that took more steps than I can take in one go."
                        reply.append(note)
                        yield AgentEvent("text_delta", note)
                        break
                    steps += 1
                    ordered = [calls[i] for i in sorted(calls)]
                    for c in ordered:
                        c["id"] = c["id"] or f"call_{uuid.uuid4().hex[:8]}"
                    messages.append({"role": "assistant", "content": "".join(step_text) or None,
                                     "tool_calls": [{"id": c["id"], "type": "function",
                                                     "function": {"name": c["name"], "arguments": c["args"] or "{}"}}
                                                    for c in ordered]})
                    for c in ordered:
                        yield AgentEvent("tool_started", data={"tool": c["name"], "args_preview": c["args"][:120]})
                        t_tool = time.perf_counter()
                        try:
                            args = json.loads(c["args"] or "{}")
                            if c["name"] not in allowed:  # only what this channel offers, whatever the model asks
                                ok, out = False, f"Tool {c['name']} is not available here."
                            elif c["name"] in self.local:
                                ok, out = await self.local[c["name"]][1](**args)
                            else:
                                ok, out = await self.hub.call(c["name"], args) if self.hub else (False, "No tools.")
                        except json.JSONDecodeError as e:  # the model sees the error and may retry once
                            ok, out = False, f"Invalid JSON arguments: {e}"
                        ms = round((time.perf_counter() - t_tool) * 1000)
                        _log_tool(run_id, c["name"], ok, ms)
                        yield AgentEvent("tool_completed", data={"tool": c["name"], "ok": ok, "ms": ms})
                        messages.append({"role": "tool", "tool_call_id": c["id"], "content": out})
            except Exception as e:
                logger.exception("run {} failed", run_id)
                yield AgentEvent("error", data={"kind": type(e).__name__, "message": str(e)})
                return
            text = THINK.sub("", "".join(reply)).strip()
            now = time.time()
            self.db.execute("BEGIN")  # the pair goes in together, released at once: nothing held across awaits
            self.db.executemany(
                "INSERT INTO messages(session_id, role, content, ts, run_id) VALUES (?,?,?,?,?)",
                [(key, "user", user_text, now, run_id), (key, "assistant", text, now, run_id)])
            self.db.execute("COMMIT")
            usage["ms"] = round((time.perf_counter() - t0) * 1000)
            _log_run(run_id, key, channel, usage)
            yield AgentEvent("done", data={"usage": usage})

    async def one_line(self, instruction: str, channel: str = "voice", max_tokens: int = 48) -> str:
        """A single in-character line outside any conversation: not stored in history, background slot so
        the voice slot's cache stays warm. Used for the greeting."""
        body = {"model": self.model, "max_tokens": max_tokens, "temperature": 1.0,
                "messages": [{"role": "system", "content": self.system_prompt(channel)},
                             {"role": "user", "content": instruction}]}
        if self.cfg.llm.backend == "lmstudio":
            body["reasoning_effort"] = "none"
        else:
            body.update({"id_slot": 1, "cache_prompt": True, "chat_template_kwargs": {"enable_thinking": False}})
        out = []
        async for ev in self.llm.stream_chat(body):
            for choice in ev.get("choices", []):
                out.append(choice.get("delta", {}).get("content") or "")
        return THINK.sub("", "".join(out)).strip()

    def prefill(self, session_id: str, partial_text: str, channel: str = "voice") -> None:
        """SPEC-01/02: warm the slot with the exact prompt the real request will send; newest wins."""
        if self._prefill_task and not self._prefill_task.done():
            self._prefill_task.cancel()
        body = self.request(session_id, channel, partial_text)
        self._prefill_task = asyncio.create_task(self._prefill(body))

    async def _prefill(self, body: dict) -> None:
        try:
            # llama-server takes a prompt-only request; LM Studio needs at least one token generated.
            await self.llm.prefill(body, max_tokens=1 if self.cfg.llm.backend == "lmstudio" else 0)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug("prefill failed: {}", e)

    def new_session(self, session_id: str) -> None:
        """"New conversation" (AG-13): this persona's history starts over; persona and memory stay."""
        self.db.execute("DELETE FROM messages WHERE session_id=?", (self._key(session_id),))
        self._system.clear()

    def _ensure_session(self, key: str, channel: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO sessions(id, channel, created, title) VALUES (?,?,?,?)",
                        (key, channel, time.time(), ""))


def _seed_data(cfg: Config) -> None:
    """Rules, personas and the memory seed are copied to data/ on first run, then they're the user's (8.1)."""
    (DATA / "memory").mkdir(parents=True, exist_ok=True)
    (DATA / "rules").mkdir(exist_ok=True)
    for f in (PERSONA / "rules").glob("*.md"):  # per file, so rules for new channels reach existing installs
        if not (DATA / "rules" / f.name).exists():
            shutil.copy(f, DATA / "rules" / f.name)
    if not (DATA / "memory" / "USER.md").exists():
        shutil.copy(PERSONA / "USER.seed.md", DATA / "memory" / "USER.md")
    persona_store.seed()


def _log_tool(run_id: str, tool: str, ok: bool, ms: int) -> None:
    logs = ROOT / "logs"
    logs.mkdir(exist_ok=True)
    with open(logs / f"agent-{time.strftime('%Y-%m-%d')}.jsonl", "a", encoding="utf-8") as f:  # AG-04
        f.write(json.dumps({"ts": time.time(), "run_id": run_id, "tool": tool, "ok": ok, "ms": ms}) + "\n")


def _log_run(run_id: str, session_id: str, channel: str, usage: dict) -> None:
    logs = ROOT / "logs"
    logs.mkdir(exist_ok=True)
    with open(logs / f"agent-{time.strftime('%Y-%m-%d')}.jsonl", "a", encoding="utf-8") as f:  # AG-04
        f.write(json.dumps({"ts": time.time(), "run_id": run_id, "session": session_id,
                            "channel": channel, **usage}) + "\n")
