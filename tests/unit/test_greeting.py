import asyncio
import types

from ah.config import Config
from ah.voice.session import fill, make_greeting


def test_fill():
    assert fill("Hi, {user}. I'm {name}.", user="Felipe", name="Ayre") == "Hi, Felipe. I'm Ayre."
    assert fill("Hi, {user}. Ready.", user="") == "Hi. Ready."  # no user name set
    assert fill("In {channel} {odd}", channel="general") == "In general {odd}"  # unknown placeholder kept


def test_configured_lines_skip_the_llm():
    cfg = Config()
    cfg.general.user_name = "Felipe"

    async def boom(*_a, **_k):
        raise AssertionError("LLM called")

    agent = types.SimpleNamespace(persona=types.SimpleNamespace(name="Ayre"), one_line=boom)
    text = asyncio.run(make_greeting(agent, cfg, "Yo {user} | Hey {user}, {name} in #{channel}", "x", [], channel="gen"))
    assert text in ("Yo Felipe", "Hey Felipe, Ayre in #gen")


def test_llm_failure_falls_back():
    async def slow(*_a, **_k):
        raise TimeoutError

    agent = types.SimpleNamespace(persona=types.SimpleNamespace(name="Ayre"), one_line=slow)
    assert asyncio.run(make_greeting(agent, Config(), "", "x", ["Hi everyone, {name} here."])) == "Hi everyone, Ayre here."
