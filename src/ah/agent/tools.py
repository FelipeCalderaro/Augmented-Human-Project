"""Built-in tool registry (6.9.7): each tool declares its arguments (pydantic), risk, channels and timeout, and
the agent enforces exposure, validation and approvals for every channel in one place (agent/core.py).

Risk: read | write | outbound (speaks for the user to someone else) | destructive. A tool's risk may depend on
its arguments (a calendar event with attendees is outbound), so `risk` can be a function of the args.
"""
from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from pydantic import BaseModel, ValidationError

RISKS = ("read", "write", "outbound", "destructive")
NEEDS_APPROVAL = {"outbound", "destructive"}  # AG-18; tools return outbound themselves when others are involved
# Channels where the user is the one talking. Discord is everyone in the server: untrusted (DSC-06).
OWNER_CHANNELS = frozenset({"voice", "text", "telegram", "background"})


class NoArgs(BaseModel):
    pass


@dataclass
class Tool:
    name: str
    description: str
    fn: Callable[..., Awaitable[tuple[bool, str] | str]]  # fn(**validated args)
    params: type[BaseModel] = NoArgs
    risk: str | Callable[[dict], str] = "read"
    channels: frozenset[str] = OWNER_CHANNELS
    timeout_s: float = 30
    summary: Callable[[dict], str] | None = None  # APR-01: the one sentence an approval asks about
    meta: dict = field(default_factory=dict)

    def schema(self) -> dict:
        params = self.params.model_json_schema()
        params.pop("title", None)
        return {"type": "function", "function": {"name": self.name, "description": self.description[:1024],
                                                 "parameters": params}}

    def risk_for(self, args: dict) -> str:
        return self.risk(args) if callable(self.risk) else self.risk

    def describe(self, args: dict) -> str:
        if self.summary:
            return self.summary(args)
        shown = ", ".join(f"{k} {v}" for k, v in args.items() if v not in (None, "", [], {}))
        return f"{self.name.replace('_', ' ')}{': ' + shown if shown else ''}"

    async def call(self, args: dict) -> tuple[bool, str]:
        try:
            parsed = self.params.model_validate(args)
        except ValidationError as e:  # the model sees the error and may retry once (6.9.2)
            return False, f"Invalid arguments for {self.name}: {e.errors(include_url=False)}"
        out = await self.fn(**parsed.model_dump())
        if isinstance(out, tuple):
            return out
        return True, out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, default=str)


def tool(name: str, description: str, params: type[BaseModel] = NoArgs, risk: str | Callable = "read",
         channels: frozenset[str] = OWNER_CHANNELS, timeout_s: float = 30, summary: Callable | None = None):
    """Decorator form: `@tool("memory_add", "...", MemoryAdd, risk="write")` on `async def f(**args)`."""
    def wrap(fn) -> Tool:
        return Tool(name, description, fn, params, risk, channels, timeout_s, summary)
    return wrap
