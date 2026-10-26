"""Money and Steam reach the initiative loop and the "Now" block once each, not on every check."""
import time
import types

from ah.agent import context
from ah.agent.initiative import Initiative
from ah.config import Config


def test_money_and_sales_trigger_once_and_show_in_now():
    core = types.SimpleNamespace(cfg=Config(), agenda=[], profile="desk")
    core.money = {"accounts": ["Nubank R$ 1.000,00"], "spent_month": 900.0, "ts": time.time(),
                  "big": [{"id": "b", "what": "Monitor", "amount": 900.0, "date": "2026-10-24"}],
                  "bills_due": [{"card": "Nubank", "amount": 1000.0, "due": "2026-10-27", "days": 2}]}
    core.sales = [{"appid": 10, "name": "Hades", "discount": 50, "price": "R$ 10"}]
    core.friends = [{"name": "Ana", "game": "Elden Ring"}]
    ini = Initiative(core)
    ini._ignored_lately = ini._handled_today = lambda kind, now: False  # no database in this fake core
    kinds = [k for k, _ in ini.triggers([], time.time())]
    assert {"money", "bill", "sale"} <= set(kinds)
    assert not {"money", "bill", "sale"} & {k for k, _ in ini.triggers([], time.time())}  # already said
    lines = " ".join(context.senses_lines(core, {}, time.time()))
    assert "R$ 900,00" in lines and "Hades -50%" in lines and "Ana (playing Elden Ring)" in lines
    assert "can't see it" in lines and "their calendar" in lines  # not connected: it says so, not "a quiet day"
    core.calendar = types.SimpleNamespace(connected=lambda: True)
    assert "their calendar" not in " ".join(context.senses_lines(core, {}, time.time()))
