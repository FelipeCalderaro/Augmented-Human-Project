"""Discord Rich Presence on the user's own Discord client, shown as the bot's application.

Speaks Discord's local IPC (a named pipe, 8-byte header + JSON). Images are the application's Art Assets
(developer portal → Rich Presence → Art Assets). Only sent when something changes, far under the 5/20 s limit.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import struct
import time

from loguru import logger


def app_id(token: str) -> str:
    """A bot token starts with its user id in base64, which is the application id."""
    head = token.split(".")[0]
    return base64.b64decode(head + "=" * (-len(head) % 4)).decode()


def activity(core, started: int) -> dict | None:
    """details: what the persona is doing. state: where. Party: the Discord call, when it's in one."""
    d = core.cfg.discord
    if not d.presence:
        return None
    vc = core.discord.vc if core.discord else None
    voice = core.voice
    act = {"timestamps": {"start": started},
           "assets": {"large_image": d.presence_image, "large_text": core.persona.name}}
    if vc and vc.is_connected():
        members = [m for m in vc.channel.members if not m.bot]
        act |= {"details": "In a voice call", "state": f"#{vc.channel.name}",
                "party": {"id": str(vc.channel.id),
                          "size": [len(members) + 1, max(vc.channel.user_limit, len(members) + 1)]}}
    else:
        who = core.cfg.general.user_name or "you"
        act |= {"details": "Muted" if voice and voice.muted else "At the desk" if voice else "Text only",
                "state": f"With {who}"}
    return act


class Presence:
    def __init__(self, core, client_id: str):
        self.core, self.client_id = core, client_id
        self.pipe = None
        self.started = int(time.time())

    def _send(self, op: int, payload: dict) -> dict:
        data = json.dumps(payload).encode()
        self.pipe.write(struct.pack("<II", op, len(data)) + data)
        _, n = struct.unpack("<II", self.pipe.read(8))
        resp = json.loads(self.pipe.read(n))
        if resp.get("evt") == "ERROR":
            raise RuntimeError(resp.get("data"))
        return resp

    def push(self, act: dict | None) -> None:
        if not self.pipe:
            for i in range(10):  # discord-ipc-0..9: one per running Discord client
                try:
                    self.pipe = open(rf"\\.\pipe\discord-ipc-{i}", "r+b", buffering=0)
                    break
                except OSError:
                    continue
            else:
                raise OSError("Discord isn't running")
            self._send(0, {"v": 1, "client_id": self.client_id})  # handshake; answers READY
        self._send(1, {"cmd": "SET_ACTIVITY", "args": {"pid": os.getpid(), "activity": act}, "nonce": str(time.time())})

    async def run(self) -> None:
        sent = "unset"
        while True:
            act = activity(self.core, self.started)
            if act != sent:
                try:
                    await asyncio.to_thread(self.push, act)
                    sent = act
                except Exception as e:  # Discord closed or not started: try again next round
                    if self.pipe:
                        self.pipe.close()
                    self.pipe = None
                    logger.debug("Rich Presence: {}", e)
            await asyncio.sleep(5)
