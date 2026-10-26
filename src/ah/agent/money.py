"""Money sense (senses.money): your own accounts through Open Finance, via the free personal plan of Pluggy
(Meu Pluggy: up to 5 banks of your own CPF, updated daily). Read only; nothing here can move money.

Setup: meu.pluggy.ai (connect your banks) → dashboard.pluggy.ai (an application with the MeuPluggy connector)
→ PLUGGY_CLIENT_ID / PLUGGY_CLIENT_SECRET in .env, and each bank's Item ID in money.item_ids (the personal plan
can't list items). API details verified against the plan: github.com/fellipefbarros/open-finance-pessoal.

What the agent gets: balances, card balances and bills due, what was spent this month, big purchases.
"""
from __future__ import annotations

import time
from datetime import date, timedelta
from urllib.parse import urlsplit

import aiohttp
from loguru import logger

from ah import config

API = "https://api.pluggy.ai"
NOT_SPENDING = ("transfer", "credit card payment", "investment", "salary", "income")  # money moving, not spent


async def fetch(item_ids: list[str], days: int = 35) -> dict:
    """Accounts, their recent transactions and closed card bills, straight from Pluggy."""
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as s:
        async with s.post(f"{API}/auth", json={"clientId": config.secret("PLUGGY_CLIENT_ID"),
                                                "clientSecret": config.secret("PLUGGY_CLIENT_SECRET")}) as r:
            r.raise_for_status()
            s.headers["X-API-KEY"] = (await r.json())["apiKey"]

        async def get(path: str, **params) -> dict:
            async with s.get(f"{API}{path}", params=params) as r:
                r.raise_for_status()
                return await r.json()

        async def _item_status(item: str) -> str:
            try:
                return str((await get(f"/items/{item}")).get("status", ""))
            except Exception:
                return ""

        accounts, txs, bills = [], [], []
        since = (date.today() - timedelta(days=days)).isoformat()
        for item in item_ids:
            accounts += (await get("/accounts", itemId=item)).get("results", [])
        for a in accounts:
            body = await get("/v2/transactions", accountId=a["id"], dateFrom=since)
            while True:  # `next` is a ready query string; dateFrom has to be repeated (personal plan)
                txs += [{**t, "_kind": a.get("type", "")} for t in body.get("results", [])]
                if not body.get("next"):
                    break
                async with s.get(f"{API}/v2/transactions{body['next']}&dateFrom={since}") as r:
                    r.raise_for_status()
                    body = await r.json()
            if a.get("type") == "CREDIT":
                bills += [{**b, "_card": a.get("name", "card")} for b in (await get("/bills", accountId=a["id"])).get("results", [])]
        for item in item_ids:  # a bank whose consent expired keeps old data: say so, it needs reconnecting
            if (st := (await _item_status(item))) not in ("UPDATED", "UPDATING", ""):
                logger.warning("money: Pluggy item {}… is {}; reconnect that bank on meu.pluggy.ai", item[:8], st)
    logger.info("money: {} accounts, {} transactions since {}, {} card bills from {} banks", len(accounts),
                len(txs), since, len(bills), len(item_ids))
    return {"accounts": accounts, "transactions": txs, "bills": bills}


FOUND = config.DATA / "pluggy_items.json"  # Item IDs Pluggy has announced through its webhook


def found() -> list[str]:
    import json

    try:
        return json.loads(FOUND.read_text("utf-8"))
    except (OSError, ValueError):
        return []


def on_webhook(body: dict) -> str:
    """A Pluggy webhook event: the only way the personal plan reveals Item IDs (GET /items is refused). Every
    connected bank sends item/updated at its daily sync, and item/created when it's connected. Returns what changed."""
    import json
    import re

    item, event = str(body.get("itemId", "")), str(body.get("event", ""))
    if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", item):
        return ""
    ids = found()
    if event == "item/deleted":
        ids = [i for i in ids if i != item]
    elif item not in ids:
        ids.append(item)
    else:
        return ""
    FOUND.write_text(json.dumps(ids), "utf-8")
    logger.info("money: Pluggy {} for item {}…", event, item[:8])
    return event


async def watch(public_url: str, token: str) -> str:
    """Registers a Pluggy webhook to the tunnel (once), so banks announce their Item IDs. The user's own action."""
    base = urlsplit(public_url)  # the tunnel's origin: a pasted ".../phone" (the OwnTracks URL) isn't part of it
    url = f"{base.scheme}://{base.netloc}/webhook/pluggy?token={token}"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
        async with s.post(f"{API}/auth", json={"clientId": config.secret("PLUGGY_CLIENT_ID"),
                                                "clientSecret": config.secret("PLUGGY_CLIENT_SECRET")}) as r:
            r.raise_for_status()
            s.headers["X-API-KEY"] = (await r.json())["apiKey"]
        async with s.get(f"{API}/webhooks") as r:
            existing = (await r.json()).get("results", [])
        if any(w.get("url") == url for w in existing):
            return "already watching"
        async with s.post(f"{API}/webhooks", json={"event": "all", "url": url}) as r:
            if r.status >= 400:
                raise RuntimeError(f"Pluggy refused the webhook ({r.status}): {(await r.text())[:200]}")
    logger.info("money: Pluggy webhook registered")
    return "watching"


async def items(item_ids: list[str]) -> list[dict]:
    """Each Item ID as Pluggy knows it: [{"id", "name" (the bank), "status", "updated"}] or {"id", "error"}.
    GET /items/{id} works on the personal plan; listing them (GET /items) doesn't."""
    if not item_ids:
        return []
    if not config.secret("PLUGGY_CLIENT_ID"):
        return [{"id": i, "error": "no Pluggy Client ID / Secret yet"} for i in item_ids]
    out = []
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
        async with s.post(f"{API}/auth", json={"clientId": config.secret("PLUGGY_CLIENT_ID"),
                                                "clientSecret": config.secret("PLUGGY_CLIENT_SECRET")}) as r:
            if r.status != 200:
                return [{"id": i, "error": f"Client ID / Secret refused ({r.status})"} for i in item_ids]
            s.headers["X-API-KEY"] = (await r.json())["apiKey"]
        for i in item_ids:
            async with s.get(f"{API}/items/{i}") as r:
                body = await r.json(content_type=None)
            if r.status != 200:
                out.append({"id": i, "error": "not found for these keys" if r.status in (400, 404) else f"{r.status}"})
                continue
            out.append({"id": i, "name": (body.get("connector") or {}).get("name", "bank"),
                        "status": body.get("status", ""), "updated": body.get("lastUpdatedAt") or body.get("updatedAt")})
    return out


def summarize(data: dict, big: float, now: float | None = None) -> dict:
    """{"accounts": ["Nubank checking R$ 1.234", ...], "spent_month", "big": [...], "bills_due": [...]}"""
    now = now or time.time()
    today = date.fromtimestamp(now)
    month = today.strftime("%Y-%m")
    accounts = [f"{a.get('name', 'account')} {money(a.get('balance', 0))}" for a in data.get("accounts", [])]
    spent, recent_big = 0.0, []
    for t in data.get("transactions", []):
        amount, day = float(t.get("amount") or 0), str(t.get("date", ""))[:10]
        out = -amount if t["_kind"] == "BANK" else amount  # bank: negative is money out; card: positive is a purchase
        if out <= 0 or any(w in str(t.get("category", "")).lower() for w in NOT_SPENDING):
            continue
        if day.startswith(month):
            spent += out
        if out >= big and day >= (today - timedelta(days=3)).isoformat():
            recent_big.append({"id": t.get("id", day), "what": str(t.get("description", ""))[:50], "amount": out,
                               "date": day})
    due = []
    for b in data.get("bills", []):
        try:
            d = date.fromisoformat(str(b.get("dueDate", ""))[:10])
        except ValueError:
            continue
        paid = sum(float(p.get("amount") or 0) for p in b.get("payments") or [])
        if today <= d <= today + timedelta(days=10) and paid < float(b.get("totalAmount") or 0):
            due.append({"card": b["_card"], "amount": float(b["totalAmount"]) - paid, "due": d.isoformat(),
                        "days": (d - today).days})
    return {"accounts": accounts, "spent_month": round(spent, 2), "big": recent_big, "bills_due": due, "ts": now}


def money(v) -> str:
    """R$ 1.234,56, the Brazilian way."""
    s = f"{abs(float(v)):,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
    return f"{'-' if float(v) < 0 else ''}R$ {s}"
