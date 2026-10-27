"""Calendar (6.18, CAP-06): provider-neutral tools with adapters for the Google Calendar REST API and Microsoft
Graph, called directly over aiohttp (no SDKs). OAuth "installed app" flow with PKCE and a loopback redirect
(CAL-01); the refresh token lives in .env as CALENDAR_REFRESH_TOKEN (the project keeps secrets in .env instead of
Credential Manager: ADR 0001, deviation 2). All tool I/O is ISO 8601 with the PC's UTC offset (CAL-02).

Risk (CAL-03): reads are read; create without attendees is write, with attendees outbound (it sends invites);
update of an event with attendees is outbound; delete is destructive. Unknown attendees fail closed.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import re
import secrets
import time
import webbrowser
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import aiohttp
from aiohttp import web
from loguru import logger
from pydantic import BaseModel, Field

from ah import config
from ah.agent.tools import Tool

TOKEN_KEY = "CALENDAR_REFRESH_TOKEN"  # Microsoft's one account (and a Google account connected before multi-account)
GOOGLE_KEY = "GOOGLE_ACCOUNTS"  # "email refresh-token;email refresh-token": one OAuth client, several Google accounts
REDIRECT_PORT = 8773  # fixed, so the redirect URI can be registered on any client type (Desktop or Web)
REDIRECT = f"http://127.0.0.1:{REDIRECT_PORT}/oauth/callback"
PROVIDERS = {
    "google": {"auth": "https://accounts.google.com/o/oauth2/v2/auth",
               "token": "https://oauth2.googleapis.com/token",
               # events: read and write; calendarlist.readonly: which calendars you show, to read them all;
               # openid email: which account just signed in, to keep several apart
               "scope": "openid email https://www.googleapis.com/auth/calendar.events "
                        "https://www.googleapis.com/auth/calendar.calendarlist.readonly"},
    "microsoft": {"auth": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize",
                  "token": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
                  "scope": "offline_access Calendars.ReadWrite"},
}


def local_iso(dt: datetime) -> str:
    return dt.astimezone().isoformat(timespec="minutes")


def parse(s: str) -> datetime:
    """ISO 8601; a time without an offset is the PC's local time (CAL-02)."""
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.astimezone()


def parse_local(s: str) -> datetime:
    """A time from the model: the user's local time. The "Z" (or +00:00) it adds by habit is dropped: "14:00Z" put the
    14:00 workshop call at 11:00 (GMT-3) while the confirmation still said 14:00. A real other offset is kept."""
    return parse(re.sub(r"(?:Z|[+-]00:?00)$", "", s.strip()))


def free_slots(busy: list[tuple[datetime, datetime]], start: datetime, end: datetime, minutes: int,
               limit: int = 5) -> list[tuple[datetime, datetime]]:
    """Gaps of at least `minutes` between busy intervals inside [start, end]."""
    out, cursor = [], start
    for b0, b1 in sorted(busy):
        if b0 - cursor >= timedelta(minutes=minutes):
            out.append((cursor, b0))
        cursor = max(cursor, b1)
    if end - cursor >= timedelta(minutes=minutes):
        out.append((cursor, end))
    return out[:limit]


def google_accounts() -> dict[str, str]:
    """email -> refresh token. A Google account connected before multi-account keeps working as "account 1"."""
    out = dict(p.split(" ", 1) for p in config.secret(GOOGLE_KEY).split(";") if " " in p)
    if not out and (legacy := config.secret(TOKEN_KEY)):
        out["account 1"] = legacy
    return out


def save_google_accounts(accounts: dict[str, str]) -> None:
    config.set_secret(GOOGLE_KEY, ";".join(f"{e} {t}" for e, t in accounts.items() if e != "account 1"))
    if "account 1" not in accounts:
        config.set_secret(TOKEN_KEY, "")  # the legacy one was replaced or removed


def id_token_email(id_token: str) -> str:
    """The signed-in account's email from the id_token Google returns with the openid scope (straight from
    Google's token endpoint over TLS, so the signature check adds nothing here)."""
    import json

    try:
        payload = id_token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("email", "")
    except (IndexError, ValueError):
        return ""


class Calendar:
    def __init__(self, core):
        self.core = core
        self._access: dict[str, tuple[str, float]] = {}  # account -> (access token, expiry)
        self.titles: dict[str, str] = {}  # event id -> title, for approval sentences
        self.attendees: dict[str, int] = {}  # event id -> attendee count, for update risk
        self.where: dict[str, str] = {}  # event id -> the Google account it was listed from

    @property
    def cfg(self):
        return self.core.cfg.calendar

    def accounts(self) -> list[str]:
        """The connected accounts: Google's emails, or Microsoft's single one ("me")."""
        if self.cfg.provider == "google":
            return list(google_accounts())
        return ["me"] if config.secret(TOKEN_KEY) else []

    def write_account(self, wanted: str | None = None) -> str:
        """Where a new event goes: the account the user named (create_event's `account`), else the first one.
        Reading never depends on this: every account is always read."""
        acc = self.accounts()
        return wanted if wanted in acc else (acc[0] if acc else "")

    def _refresh_token(self, account: str) -> str:
        return google_accounts().get(account, "") if self.cfg.provider == "google" else config.secret(TOKEN_KEY)

    def connected(self) -> bool:
        return bool(self.cfg.provider and self.cfg.client_id and self.accounts())

    def disconnect(self, account: str) -> None:
        if self.cfg.provider == "google":
            acc = google_accounts()
            acc.pop(account, None)
            save_google_accounts(acc)
        else:
            config.set_secret(TOKEN_KEY, "")
        self._access.pop(account, None)
        logger.info("calendar: disconnected {}", account)

    def _url(self, kind: str) -> str:
        return PROVIDERS[self.cfg.provider][kind].format(tenant=self.cfg.tenant)

    # --- OAuth (CAL-01) -----------------------------------------------------------------------------
    async def connect(self) -> str:
        """Opens the provider's sign-in in the browser; a one-shot loopback server on REDIRECT receives the code.
        With Google, each sign-in adds that account (sign in with another one to add it too)."""
        if self.cfg.provider not in PROVIDERS or not self.cfg.client_id:
            raise ValueError("Set the OAuth client ID first (Settings → Integrations).")
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(16)
        got: asyncio.Future = asyncio.get_running_loop().create_future()

        async def callback(request: web.Request):
            if request.query.get("state") != state:
                return web.Response(text="State mismatch; try again.", status=400)
            if not got.done():
                got.set_result(request.query.get("code", "") or f"error:{request.query.get('error', '')}")
            return web.Response(text="Connected. You can close this tab.")

        app = web.Application()
        app.router.add_get("/oauth/callback", callback)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", REDIRECT_PORT).start()
        except OSError:
            await runner.cleanup()
            raise ValueError(f"Port {REDIRECT_PORT} is busy (another sign-in still open?); try again in a few minutes.")
        redirect = REDIRECT
        scope = PROVIDERS[self.cfg.provider]["scope"]
        if self.cfg.provider == "google" and self.core.cfg.senses.email:  # the email sense: headers of unread mail
            scope += " https://www.googleapis.com/auth/gmail.modify"  # read, and mark as read (never send or delete)
        url = self._url("auth") + "?" + urlencode({
            "client_id": self.cfg.client_id, "response_type": "code", "redirect_uri": redirect,
            "scope": scope, "code_challenge": challenge,
            "code_challenge_method": "S256", "state": state, "access_type": "offline",
            "prompt": "consent select_account"})  # always the account picker: the way to add a second account

        async def finish():
            try:
                code = await asyncio.wait_for(got, 300)
                if code.startswith("error:"):
                    raise RuntimeError(f"sign-in refused ({code[6:] or 'no code'})")
                tok = await self._token({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
                                         "code_verifier": verifier}, account="")
                if not tok.get("refresh_token"):
                    raise RuntimeError("no refresh token returned; remove the app's access in your Google account and retry")
                if self.cfg.provider == "google":
                    email = id_token_email(tok.get("id_token", "")) or f"account {len(google_accounts()) + 1}"
                    acc = google_accounts()  # an "account 1" from before stays until removed in Settings
                    acc[email] = tok["refresh_token"]
                    save_google_accounts(acc)
                    self._access[email] = (tok["access_token"], time.time() + int(tok.get("expires_in", 3600)) - 60)
                else:
                    email = "me"
                    config.set_secret(TOKEN_KEY, tok["refresh_token"])
                self.core.events.publish("calendar", connected=True, account=email)
                logger.info("calendar: connected {} ({})", email, self.cfg.provider)
            except Exception as e:
                logger.error("calendar sign-in failed: {}", e)
                self.core.events.publish("calendar", connected=False, error=str(e))
            finally:
                await runner.cleanup()

        asyncio.create_task(finish())
        webbrowser.open(url)
        return url

    async def _token(self, data: dict, account: str) -> dict:
        data = {"client_id": self.cfg.client_id, **data}
        if self.cfg.provider == "google" and config.secret("GOOGLE_CLIENT_SECRET"):
            data["client_secret"] = config.secret("GOOGLE_CLIENT_SECRET")  # Google wants it even for desktop apps
        async with aiohttp.ClientSession() as s, s.post(self._url("token"), data=data) as r:
            body = await r.json()
        if "error" in body:
            raise RuntimeError(f"{body.get('error')}: {body.get('error_description', '')}")
        if account:
            self._access[account] = (body["access_token"], time.time() + int(body.get("expires_in", 3600)) - 60)
        if body.get("refresh_token") and data.get("grant_type") == "refresh_token" and self.cfg.provider != "google":
            config.set_secret(TOKEN_KEY, body["refresh_token"])  # Microsoft rotates them
        return body

    async def _api(self, method: str, url: str, account: str | None = None, **kw) -> dict:
        """One request as `account` (default: the one new events go to)."""
        account = account or self.write_account()
        if not self.connected() or not account:
            raise RuntimeError("The calendar isn't connected (Settings → Integrations → Google account).")
        access, expires = self._access.get(account, ("", 0.0))
        if time.time() > expires:
            await self._token({"grant_type": "refresh_token", "refresh_token": self._refresh_token(account)}, account)
            access = self._access[account][0]
        async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {access}"}) as s, \
                s.request(method, url, **kw) as r:
            if r.status == 204:
                return {}
            body = await r.json(content_type=None)
            if r.status >= 400:
                raise RuntimeError(f"{r.status}: {(body or {}).get('error', body)}")
            return body or {}

    # --- adapters ----------------------------------------------------------------------------------
    def _compact(self, e: dict) -> dict:
        if self.cfg.provider == "google":
            start = e.get("start", {}).get("dateTime") or e.get("start", {}).get("date", "")
            end = e.get("end", {}).get("dateTime") or e.get("end", {}).get("date", "")
            out = {"id": e["id"], "title": e.get("summary", "(no title)"), "start": start, "end": end,
                   "location": e.get("location", ""), "attendees": len(e.get("attendees", []))}
            if e.get("_account"):
                self.where[out["id"]] = e["_account"]  # get, change or delete it through the account it's in
                if len(self.accounts()) > 1:
                    out["account"] = e["_account"]
        else:
            conv = lambda t: local_iso(datetime.fromisoformat(t["dateTime"][:19]).replace(tzinfo=timezone.utc))
            out = {"id": e["id"], "title": e.get("subject", "(no title)"), "start": conv(e["start"]),
                   "end": conv(e["end"]), "location": (e.get("location") or {}).get("displayName", ""),
                   "attendees": len(e.get("attendees", []))}
        self.titles[out["id"]], self.attendees[out["id"]] = out["title"], out["attendees"]
        return out

    def _base(self, account: str | None = None) -> str:
        """Events of the write account's calendar_id, or the primary calendar of another account.
        # ponytail: an event in a secondary calendar of another account is reached through its primary only."""
        if self.cfg.provider == "google":
            cal = self.cfg.calendar_id if (account or self.write_account()) == self.write_account() else "primary"
            return f"https://www.googleapis.com/calendar/v3/calendars/{cal}/events"
        return "https://graph.microsoft.com/v1.0/me/events"

    def _body(self, f: dict) -> dict:
        """Provider body from our fields (title, start, end, attendees, location, description, reminders)."""
        utc = lambda s: {"dateTime": parse_local(s).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": "UTC"}
        if self.cfg.provider == "google":
            b = {"summary": f.get("title"), "location": f.get("location"), "description": f.get("description"),
                 # RFC 3339 with seconds: "17:00-03:00" (local_iso's minutes) is a bare 400 Bad Request from Google
                 "start": {"dateTime": parse_local(f["start"]).astimezone().isoformat(timespec="seconds")} if f.get("start") else None,
                 "end": {"dateTime": parse_local(f["end"]).astimezone().isoformat(timespec="seconds")} if f.get("end") else None,
                 "attendees": [{"email": a} for a in f["attendees"]] if f.get("attendees") is not None else None,
                 "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": m} for m in f["reminders"]]}
                 if f.get("reminders") else None}
        else:
            b = {"subject": f.get("title"), "location": {"displayName": f["location"]} if f.get("location") else None,
                 "body": {"contentType": "text", "content": f["description"]} if f.get("description") else None,
                 "start": utc(f["start"]) if f.get("start") else None, "end": utc(f["end"]) if f.get("end") else None,
                 "attendees": [{"emailAddress": {"address": a}, "type": "required"} for a in f["attendees"]]
                 if f.get("attendees") is not None else None,
                 "isReminderOn": True if f.get("reminders") else None,
                 "reminderMinutesBeforeStart": f["reminders"][0] if f.get("reminders") else None}
        return {k: v for k, v in b.items() if v is not None}

    async def _google_calendars(self, account: str) -> list[str]:
        """Every calendar an account shows in Google Calendar (its own, shared, the ones Samsung Calendar syncs to
        it), when calendar.read_all; else just its primary. Writes go to calendar_id of the write account."""
        default = self.cfg.calendar_id if account == self.write_account() else "primary"
        if not self.cfg.read_all:
            return [default]
        try:
            body = await self._api("GET", "https://www.googleapis.com/calendar/v3/users/me/calendarList", account,
                                   params={"minAccessRole": "reader"})
        except RuntimeError as e:  # connected before the calendarlist scope existed: reconnect to get it
            logger.debug("calendar list ({}): {}", account, e)
            return [default]
        return [c["id"] for c in body.get("items", []) if c.get("selected", c.get("primary"))] or [default]

    async def list_events(self, start: str, end: str) -> list[dict]:
        """Events from every connected account, merged in time order; each says which account it's from."""
        s, e = parse_local(start), parse_local(end)
        if self.cfg.provider == "google":
            from urllib.parse import quote

            items, seen = [], set()
            for account in self.accounts():
                try:
                    cals = await self._google_calendars(account)
                except RuntimeError as err:  # one account's revoked access doesn't hide the others
                    logger.warning("calendar: {} unreadable: {}", account, err)
                    continue
                for cal in cals:
                    body = await self._api("GET", f"https://www.googleapis.com/calendar/v3/calendars/{quote(cal)}/events",
                                           account, params={"timeMin": s.isoformat(), "timeMax": e.isoformat(),
                                                            "singleEvents": "true", "orderBy": "startTime",
                                                            "maxResults": "100"})
                    for x in body.get("items", []):  # a calendar shared between your accounts: once
                        if x.get("iCalUID", x["id"]) not in seen:
                            seen.add(x.get("iCalUID", x["id"]))
                            items.append({**x, "_account": account})
            items.sort(key=lambda x: x.get("start", {}).get("dateTime") or x.get("start", {}).get("date", ""))
        else:
            body = await self._api("GET", "https://graph.microsoft.com/v1.0/me/calendarView", params={
                "startDateTime": s.astimezone(timezone.utc).isoformat(), "endDateTime": e.astimezone(timezone.utc).isoformat(),
                "$orderby": "start/dateTime", "$top": "100"})
            items = body.get("value", [])
        return [self._compact(x) for x in items]

    async def mark_emails_read(self, query: str) -> tuple[bool, str]:
        """Unread emails matching a Gmail search, in every connected Google account, marked as read (at most 50
        per account). Needs the gmail.modify permission: accounts connected before it say to reconnect."""
        base = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
        from ah.agent.senses import MAIL_Q

        q = f"is:unread ({query.strip() or MAIL_Q})"
        done, refused, total = [], [], 0
        for account in self.accounts():
            try:
                ids = [m["id"] for m in (await self._api("GET", base, account, params={"q": q, "maxResults": "50"}))
                       .get("messages", [])]
                if ids:
                    await self._api("POST", f"{base}/batchModify", account, json={"ids": ids, "removeLabelIds": ["UNREAD"]})
                    total += len(ids)
                    done.append(f"{len(ids)} in {account}")
                    mail = getattr(self.core, "mail", None)
                    if mail:  # the Now note stops showing them before the next refresh
                        self.core.mail = [m for m in mail if m.get("id") not in ids]
            except RuntimeError as e:
                logger.info("mark read ({}): {}", account, e)
                refused.append(account)
        if refused and not total:
            return False, (f"Couldn't mark emails in {', '.join(refused)}: that account hasn't allowed it yet. "
                           "Reconnect it once in Settings → Integrations → Google.")
        out = f"Marked {total} as read ({', '.join(done)})." if total else "No unread emails matched."
        if refused:
            out += f" {', '.join(refused)} needs reconnecting in Settings → Integrations → Google to allow it."
        logger.info("mark read: {}", out)
        return True, out

    async def created_since(self, since: datetime) -> list[dict]:
        """Events created after `since`, for any future date, in every connected Google account and calendar
        (Google's updatedMin, then only the ones whose `created` is new: edits of old events don't count)."""
        if self.cfg.provider != "google":
            return []  # ponytail: Microsoft would use a delta query; one account there, its agenda covers it
        from urllib.parse import quote

        out, seen = [], set()
        for account in self.accounts():
            try:
                cals = await self._google_calendars(account)
                for cal in cals:
                    body = await self._api("GET", f"https://www.googleapis.com/calendar/v3/calendars/{quote(cal)}/events",
                                           account, params={"updatedMin": since.isoformat(), "singleEvents": "true",
                                                            "timeMin": datetime.now(timezone.utc).isoformat(),
                                                            "maxResults": "50", "showDeleted": "false"})
                    for x in body.get("items", []):
                        uid = x.get("iCalUID", x["id"])
                        if x.get("created", "") >= since.astimezone(timezone.utc).isoformat()[:19] and uid not in seen:
                            seen.add(uid)
                            out.append(self._compact({**x, "_account": account}))
            except RuntimeError as err:
                logger.warning("calendar: new events in {}: {}", account, err)
        return out

    async def get_event(self, event_id: str) -> dict:
        acc = self.where.get(event_id)
        e = {**await self._api("GET", f"{self._base(acc)}/{event_id}", acc), "_account": acc}
        full = self._compact(e)
        full["description"] = e.get("description") or (e.get("body") or {}).get("content", "")
        return full

    async def create_event(self, account: str | None = None, **f) -> str:
        if account and account not in self.accounts():
            return f"No connected account {account!r}; connected: {', '.join(self.accounts())}."
        acc = self.write_account(account)
        params = {"sendUpdates": "all"} if self.cfg.provider == "google" and f.get("attendees") else None
        e = await self._api("POST", self._base(acc), acc, json=self._body(f), params=params)
        c = self._compact({**e, "_account": acc})
        return f"Created '{c['title']}' {c['start']} in {acc} (id {c['id']})."

    async def update_event(self, event_id: str, **f) -> str:
        params = {"sendUpdates": "all"} if self.cfg.provider == "google" else None
        acc = self.where.get(event_id)
        e = await self._api("PATCH", f"{self._base(acc)}/{event_id}", acc, json=self._body(f), params=params)
        return f"Updated '{self._compact({**e, '_account': acc})['title']}'."

    async def delete_event(self, event_id: str) -> str:
        acc = self.where.get(event_id)
        await self._api("DELETE", f"{self._base(acc)}/{event_id}", acc)
        return f"Deleted '{self.titles.pop(event_id, event_id)}'."

    async def find_free_slots(self, duration_min: int, window_start: str, window_end: str) -> list[dict]:
        events = await self.list_events(window_start, window_end)
        busy = [(parse(e["start"]), parse(e["end"])) for e in events if "T" in e["start"]]
        return [{"start": local_iso(a), "end": local_iso(b)}
                for a, b in free_slots(busy, parse_local(window_start), parse_local(window_end), duration_min)]

    # --- tools -------------------------------------------------------------------------------------
    def tools(self) -> list[Tool]:
        def when(a):
            try:
                return parse_local(a["start"]).astimezone().strftime("%a %d %b at %H:%M")  # what will be saved
            except Exception:
                return a.get("start", "")

        mail_tools = [Tool(
            "mark_emails_read", "Mark unread emails as read, in every connected Google account, chosen by a Gmail "
            "search: 'from:ana', 'subject:invoice', 'newer_than:2d', or empty for the ones in the Now note. "
            "Only when the user asks.", self.mark_emails_read, MarkRead, risk="write",
            summary=lambda a: f"Mark as read: {a.get('query') or 'the unread ones in your inbox'}")] if self.cfg.provider == "google" else []
        return mail_tools + [
            Tool("list_events", "List calendar events between two ISO 8601 times, from every connected account "
                 "(each says which account when there are several).", self.list_events, Window),
            Tool("get_event", "Full detail of one event.", self.get_event, EventId),
            Tool("find_free_slots", "Free time of at least duration_min inside a window.", self.find_free_slots, Slots),
            Tool("create_event", "Create a calendar event. Attendees get invitations.", self.create_event, NewEvent,
                 risk=lambda a: "outbound" if a.get("attendees") else "write",
                 summary=lambda a: f"Create '{a.get('title')}' {when(a)}"
                                   + (f" in {a['account']}" if a.get("account") else "")
                                   + (f" and invite {', '.join(a['attendees'])}" if a.get("attendees") else "")),
            Tool("update_event", "Change an event (only the fields given).", self.update_event, EventPatch,
                 risk=lambda a: "write" if self.attendees.get(a.get("event_id")) == 0 and not a.get("attendees") else "outbound",
                 summary=lambda a: f"Change '{self.titles.get(a.get('event_id'), 'the event')}'"
                                   + (f" to {when(a)}" if a.get("start") else "")),
            Tool("delete_event", "Delete a calendar event.", self.delete_event, EventId, risk="destructive",
                 summary=lambda a: f"Delete '{self.titles.get(a.get('event_id'), 'that event')}'"),
        ]


class MarkRead(BaseModel):
    query: str = Field("", description="A Gmail search for which unread emails, e.g. 'from:ana' or "
                                       "'subject:invoice'; empty = the unread ones in the Now note")


class Window(BaseModel):
    start: str = Field(description="ISO 8601, e.g. 2026-10-20T00:00")
    end: str


class EventId(BaseModel):
    event_id: str


class Slots(BaseModel):
    duration_min: int
    window_start: str
    window_end: str


class NewEvent(BaseModel):
    account: str | None = Field(None, description="Which connected Google account to add it to (an email from the "
                                "events' `account` field), only if the user says which; else the first account")
    title: str
    start: str = Field(description="ISO 8601 local time")
    end: str
    attendees: list[str] | None = Field(None, description="Email addresses; they receive an invitation")
    location: str | None = None
    description: str | None = None
    reminders: list[int] | None = Field(None, description="Minutes before the start: a popup on their devices only. "
                                        "\"Call me / message me N min before\" is not this: use `schedule` for that")


class EventPatch(BaseModel):
    event_id: str
    title: str | None = None
    start: str | None = None
    end: str | None = None
    attendees: list[str] | None = None
    location: str | None = None
    description: str | None = None
