"""One Google OAuth client, several accounts: stored apart, read together, written where chosen; Pluggy banks by ID."""
import asyncio
import base64
import json
import types

from ah.agent import calendar as cal_mod
from ah.config import Config


def fake_env(monkeypatch, **values):
    env = dict(values)
    monkeypatch.setattr(cal_mod.config, "secret", lambda k: env.get(k, ""))
    monkeypatch.setattr(cal_mod.config, "set_secret", lambda k, v: env.__setitem__(k, v))
    return env


def test_accounts_stored_apart_and_legacy_kept(monkeypatch):
    env = fake_env(monkeypatch, CALENDAR_REFRESH_TOKEN="old")
    assert cal_mod.google_accounts() == {"account 1": "old"}  # connected before multi-account: still works
    cal_mod.save_google_accounts({"account 1": "old", "a@x.com": "1//t1", "b@y.com": "1//t2"})
    assert env["GOOGLE_ACCOUNTS"] == "a@x.com 1//t1;b@y.com 1//t2" and env["CALENDAR_REFRESH_TOKEN"] == "old"
    assert cal_mod.google_accounts() == {"a@x.com": "1//t1", "b@y.com": "1//t2"}
    cal_mod.save_google_accounts({"b@y.com": "1//t2"})  # "account 1" removed: its token goes too
    assert env["CALENDAR_REFRESH_TOKEN"] == ""


def test_email_from_id_token():
    payload = base64.urlsafe_b64encode(json.dumps({"email": "a@x.com"}).encode()).decode().rstrip("=")
    assert cal_mod.id_token_email(f"h.{payload}.s") == "a@x.com" and cal_mod.id_token_email("junk") == ""


def test_events_from_all_accounts_merged_and_written_to_the_chosen_one(monkeypatch):
    fake_env(monkeypatch, GOOGLE_ACCOUNTS="a@x.com t1;b@y.com t2")
    cfg = Config()
    cfg.calendar.provider, cfg.calendar.client_id, cfg.calendar.read_all = "google", "id", False
    cal = cal_mod.Calendar(types.SimpleNamespace(cfg=cfg))
    calls = []

    async def api(method, url, account=None, **kw):
        calls.append((method, url.rsplit("/calendars/", 1)[-1], account))
        if method != "GET":
            return {"id": "e2", "summary": "Moved", "start": {"dateTime": "2026-10-30T15:00"}}
        shared = {"id": "s", "iCalUID": "shared", "summary": "Team", "start": {"dateTime": "2026-10-26T09:00"}}
        own = {"id": f"e-{account[0]}", "summary": account, "start": {"dateTime": "2026-10-26T08:00"}}
        return {"items": [own, shared]}

    monkeypatch.setattr(cal, "_api", api)
    events = asyncio.run(cal.list_events("2026-10-26T00:00", "2026-10-27T00:00"))
    assert [e["title"] for e in events] == ["a@x.com", "b@y.com", "Team"]  # time order, the shared one once
    assert {e["account"] for e in events} == {"a@x.com", "b@y.com"}
    asyncio.run(cal.update_event("e-b", title="x"))  # an event of the second account: changed through it
    assert calls[-1][0] == "PATCH" and calls[-1][2] == "b@y.com" and calls[-1][1].startswith("primary/")
    # new events: the account the user named, else the first; never one that isn't connected
    assert "in b@y.com" in asyncio.run(cal.create_event(account="b@y.com", title="Gym", start="2026-10-30T15:00",
                                                        end="2026-10-30T16:00"))
    assert calls[-1][:1] == ("POST",) and calls[-1][2] == "b@y.com"
    assert "in a@x.com" in asyncio.run(cal.create_event(title="Gym", start="2026-10-30T15:00", end="2026-10-30T16:00"))
    assert "No connected account" in asyncio.run(cal.create_event(account="z@z.com", title="x", start="2026-10-30T15:00",
                                                                  end="2026-10-30T16:00"))


def test_mark_emails_read_across_accounts(monkeypatch):
    fake_env(monkeypatch, GOOGLE_ACCOUNTS="a@x.com t1;b@y.com t2")
    cfg = Config()
    cfg.calendar.provider, cfg.calendar.client_id = "google", "id"
    core = types.SimpleNamespace(cfg=cfg, mail=[{"id": "m1", "from": "Ana"}, {"id": "keep", "from": "Bo"}])
    cal = cal_mod.Calendar(core)
    calls = []

    async def api(method, url, account=None, **kw):
        calls.append((method, url.rsplit("/", 1)[-1], account, kw))
        if account == "b@y.com":
            raise RuntimeError("403: insufficient scope")  # connected before gmail.modify
        return {"messages": [{"id": "m1"}, {"id": "m2"}]} if method == "GET" else {}
    monkeypatch.setattr(cal, "_api", api)
    ok, out = asyncio.run(cal.mark_emails_read("from:ana"))
    assert ok and "Marked 2 as read" in out and "b@y.com needs reconnecting" in out
    assert calls[0][3]["params"]["q"] == "is:unread (from:ana)"
    assert calls[1][:2] == ("POST", "batchModify") and calls[1][3]["json"]["removeLabelIds"] == ["UNREAD"]
    assert core.mail == [{"id": "keep", "from": "Bo"}]  # gone from the Now note at once
    assert "mark_emails_read" in {t.name for t in cal.tools()}


def test_telegram_reaction_follows_the_reply_mood():
    from ah.channels import telegram
    assert telegram.reaction("[[amused]] Ha, nice.") == "🤣" and telegram.reaction("Done.") == "👍"
    seen = []

    async def run(session, text, channel):
        yield types.SimpleNamespace(type="text_delta", text="[[warm]] Of course.", data={})

    async def react(emoji):
        seen.append(emoji)
    core = types.SimpleNamespace(agent=types.SimpleNamespace(run=run))
    assert asyncio.run(telegram.ask_agent(core, "hi", None, react)) == "Of course."
    assert seen == ["👀", "❤"]  # seen at once, then the reply's mood


def test_event_times_are_full_rfc3339_with_seconds():
    import re
    cfg = Config()
    cfg.calendar.provider = "google"
    body = cal_mod.Calendar(types.SimpleNamespace(cfg=cfg))._body({"title": "Contagem de votos",
                                                                    "start": "2026-10-25T17:00:00", "end": "2026-10-25T17:30"})
    rfc3339 = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d"  # Google answers a bare 400 to "17:00-03:00"
    assert re.fullmatch(rfc3339, body["start"]["dateTime"]) and re.fullmatch(rfc3339, body["end"]["dateTime"])


def test_call_me_before_is_a_scheduled_call_not_a_reminder():
    from ah.agent.calendar import NewEvent
    assert "use `schedule`" in NewEvent.model_fields["reminders"].description
    from ah.agent.core import NOW_NOTE
    assert "Call me 15 min before X" in NOW_NOTE and "call_user" in NOW_NOTE


def test_pluggy_banks_added_by_id_only_when_pluggy_confirms(monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    from ah.agent import money
    from ah.api import server
    from test_api import AUTH, TOKEN, make_core

    saved = []
    monkeypatch.setattr(server.config, "save", lambda cfg: saved.append(cfg))
    monkeypatch.setattr(server.config, "secret", lambda k: "")

    async def items(ids):
        return [{"id": i, "name": "Nubank", "status": "UPDATED"} if i.startswith("a") else {"id": i, "error": "not found"}
                for i in ids]
    monkeypatch.setattr(money, "items", items)

    async def go(tmp=__import__("tempfile").mkdtemp()):
        core = make_core(__import__("pathlib").Path(tmp))
        async with TestClient(TestServer(server.make_app(core, TOKEN))) as c:
            assert (await c.post("/api/money/items", json={"id": "nope"}, headers=AUTH)).status == 400
            bad = "b" * 8 + "-0000-0000-0000-" + "0" * 12
            assert (await c.post("/api/money/items", json={"id": bad}, headers=AUTH)).status == 400
            good = "a" * 8 + "-0000-0000-0000-" + "0" * 12
            r = await c.post("/api/money/items", json={"id": good}, headers=AUTH)
            assert r.status == 200 and (await r.json())["using"][0]["name"] == "Nubank" and core.cfg.money.item_ids == [good]
            r = await c.delete(f"/api/money/items/{good}", headers=AUTH)
            assert (await r.json())["using"] == [] and core.cfg.money.item_ids == []
            core.cfg.hub.public_url = ""
            assert (await c.post("/api/money/watch", headers=AUTH)).status == 400  # no tunnel address: says so
    asyncio.run(go())


def test_pluggy_webhook_reveals_item_ids(monkeypatch, tmp_path):
    from ah.agent import money
    monkeypatch.setattr(money, "FOUND", tmp_path / "found.json")
    a, b = "a" * 8 + "-0000-0000-0000-" + "0" * 12, "b" * 8 + "-0000-0000-0000-" + "0" * 12
    assert money.on_webhook({"event": "item/updated", "itemId": a}) == "item/updated"
    assert money.on_webhook({"event": "item/updated", "itemId": a}) == ""  # known: nothing new
    money.on_webhook({"event": "item/created", "itemId": b})
    assert money.on_webhook({"event": "item/updated", "itemId": "../etc"}) == "" and money.found() == [a, b]
    money.on_webhook({"event": "item/deleted", "itemId": a})
    assert money.found() == [b]


def test_new_events_watched_across_accounts(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from ah.agent import context
    fake_env(monkeypatch, GOOGLE_ACCOUNTS="a@x.com t1;b@y.com t2")
    cfg = Config()
    cfg.calendar.provider, cfg.calendar.client_id, cfg.calendar.read_all = "google", "id", False
    cal = cal_mod.Calendar(types.SimpleNamespace(cfg=cfg))
    since = datetime.now(timezone.utc) - timedelta(minutes=5)

    async def api(method, url, account=None, **kw):
        assert "updatedMin" in kw["params"]
        old = (since - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%S.000Z")  # edited today, created long ago
        new = (since + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        return {"items": [{"id": f"n-{account}", "summary": f"Dinner {account}", "created": new,
                           "start": {"dateTime": "2026-11-02T20:00"}},
                          {"id": "o", "summary": "Old", "created": old, "start": {"dateTime": "2026-11-03T09:00"}}]}
    monkeypatch.setattr(cal, "_api", api)
    fresh = asyncio.run(cal.created_since(since))
    assert [e["title"] for e in fresh] == ["Dinner a@x.com", "Dinner b@y.com"]  # both accounts; the edit isn't new

    core = types.SimpleNamespace(cfg=cfg, calendar=cal)
    assert "watching 2" in asyncio.run(context._new_events(core))  # first look: sets the mark, no flood
    core.events_checked = since
    asyncio.run(context._new_events(core))
    assert len(core.new_events) == 2
    assert "Added to the calendar today: Dinner a@x.com" in " ".join(context.senses_lines(core, {}, __import__("time").time()))
