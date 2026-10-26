# Setting up the integrations

Everything here is done from **Settings → Integrations**. Each integration is a card with its status, the keys it
needs and a **How to set it up** section with the steps below (open while it isn't set up, folded once it is).
Keys and tokens are saved to `.env` and never shown again; the options mentioned below are under **Options** on the
same page.

| Integration | What the agent gets | You need |
|---|---|---|
| [Telegram bot](#telegram-bot) | Messages and voice notes with you, approval buttons | A Telegram account |
| [Telegram account](#telegram-account) | Its own profile, real phone calls both ways | A second phone number |
| [Discord](#discord) | Server chat, voice calls with friends | A Discord server you manage |
| [Phone location](#phone-location) | Where you are, steps, sleep, workouts | OwnTracks / HC Webhook, a tunnel |
| [Phone status](#phone-status-with-automate-free) | Calls, Do Not Disturb, earbuds, car, alarm, app in use | Automate (free) |
| [Google](#google-cloud-console-oauth) | Calendar and important Gmail, from several accounts | A Google Cloud OAuth client |
| [AniList](#anilist) | New episodes, your lists | An AniList account |
| [Claude](#claude) | A much stronger model on demand | A Claude subscription |
| [Bank accounts](#bank-accounts) | Balances, spending, card bills | Brazilian banks, your CPF |
| [Steam](#steam) | Friends online, wishlist sales | A public Steam profile |

## Telegram bot

1. In Telegram, open **@BotFather**, send `/newbot` and pick a name. Copy the token it gives you.
2. Paste it in the card's **Bot token** field and restart ah-core.
3. Send your bot any message: it replies with your Telegram user id. Put it in **Options → Telegram → Your
   Telegram user id**. Only that id is ever answered.
4. Optional: send it your location at home and say "this is home".

## Telegram account

The agent's own Telegram account, on a second number, so it can have its own profile and call your phone.

1. Get a second phone number with Telegram (a cheap SIM or eSIM is enough; it only needs to receive the login code).
2. On [my.telegram.org](https://my.telegram.org), log in with **that** number → **API development tools** → create
   an app (any name). Copy **api_id** and **api_hash**.
3. Paste both in the card. It then asks, one at a time, for the account's number, the code Telegram sends to that
   account, and its two-step password if it has one. Nothing but the login session is stored
   (`data/userbot.session`: keep it private, it is a full login).
4. **On your own phone**: Telegram → Settings → Privacy and Security → **Calls** → **Always allow** → add the
   account. Without this, Telegram refuses its calls ("privacy settings do not allow").
5. Its name, bio and photo follow the active persona. Its @handle is **Options → Account handle**.

If your phone shows another name for it, you saved it as a contact: Telegram shows your contact name instead.

## Discord

1. [Discord developer portal](https://discord.com/developers/applications) → **New Application** → **Bot** →
   **Reset Token** and copy it.
2. Same page: turn on **Server Members Intent** and **Message Content Intent**.
3. **OAuth2 → URL Generator**: scopes `bot` and `applications.commands`; permissions Send Messages, Read Message
   History, Connect, Speak, Change Nickname. Open the URL and add the bot to your server.
4. Paste the token in the card and restart ah-core.
5. In Discord, turn on Developer Mode (User Settings → Advanced), right-click yourself → **Copy User ID**, and put
   it in **Options → Discord → Your Discord user id**. For Discord calls, pick a channel in **Voice channel it
   calls you in**.

## Phone location

The phone reports to ah-core through a tunnel, so it works away from home.

1. Run a Cloudflare Tunnel to `127.0.0.1:4621` (see `deploy/cloudflared/config.example.yml`). Only `/phone` and
   `/webhook/*` answer there, and only with the webhook token.
2. Install **OwnTracks** on the phone. Mode **HTTP**, URL `https://<your tunnel>/phone`, authentication on: any
   user name, password = the `WEBHOOK_TOKEN` line in `.env`.
3. Optional, watch data (steps, heart rate, sleep, workouts): **HC Webhook** (Android) posting to the same URL with
   header `X-Webhook-Token: <WEBHOOK_TOKEN>`.
4. Set home: send your location to the Telegram bot at home and say "this is home" (or type lat,lon in
   **Options → Phone location → Home location**).

## Phone status with Automate (free)

[Automate](https://llamalab.com/automate/) (LlamaLab; free, the only limit is 30 blocks running at once) tells the
agent what your phone is doing, so it knows when not to call, when to send a voice note, when you're asleep or
driving. Each flow is the same shape: **a trigger block → an HTTP request block → back to the trigger.**

**The HTTP request block, in every flow:**

- Method **POST**, URL `https://<your tunnel>/phone`
- Request headers: `X-Webhook-Token` = the `WEBHOOK_TOKEN` line in `.env`
- Request content type **application/json**, request content = the JSON in the table (Automate's `{expression}`
  syntax fills in values)

Each status is believed until a new report changes it, or until it expires on its own (in a call 3 h, Do Not Disturb
12 h, earbuds and screen 8 h, app in use 2 h, an alarm when it rings), so a missed "off" can't silence the agent for
good. Values can be `true`/`false`, `on`/`off` or `1`/`0`.

| Flow | Trigger (search the block picker for…) | JSON to send | What the agent does with it |
|---|---|---|---|
| **In a call** | "call" (answered / ended); one flow, two exits | `{"in_call": true}` on answer, `{"in_call": false}` on end | Never calls you and never speaks up while you're on a call |
| **Do Not Disturb** | "interruption" / "do not disturb" (changed) | `{"dnd": true}` or `{"dnd": false}` | Holds back anything that isn't urgent |
| **Earbuds** | "bluetooth device connected" (your Buds) | `{"earbuds": true}` / `{"earbuds": false}` on disconnect | Sends voice notes instead of text |
| **Car** | "bluetooth device connected" (the car) | `{"car": true}` / `{"car": false}` | Knows you're driving: voice notes, no calls, leave times from your real departure |
| **Screen** | "screen on" / "display" (changed) | `{"screen_on": true}` / `{"screen_on": false}` | With the phone charging at night: "probably asleep" |
| **App in use** | "app start" / "foreground app" | `{"foreground_app": "Maps"}`, `{"foreground_app": ""}` to clear | Knows you're navigating or gaming on the phone |
| **Next alarm** | "alarm" (next alarm changed), or daily at 22:00 | `{"next_alarm": <next alarm time>}`: epoch ms/s or ISO, `0` = none | Knows when you plan to wake |
| **Activity** | "activity" / "physical activity" (changed) | `{"activity": "walking"}`: still, walking, running, cycling, in_vehicle | Real activity, beyond OwnTracks' speed |
| **Notifications** | "notification posted" (pick the apps) | `{"notification": {"app": "<app name>", "title": "<title>"}}` | Mentions what matters ("Ana messaged twice") |
| **Screen time** | daily at 21:00, "app usage" | `{"screen_time_min": <minutes today>}` | Notices long phone days |

**Privacy:** send app names and titles only, never message bodies; leave out one-time codes and bank SMS; pick the
notification apps one by one rather than "all apps". Everything stays on your PC.

To test a flow, run it once and check **Settings → Integrations → Phone location**, or **Settings → Flow**, where the
phone reports appear as they arrive.

## Google (Cloud Console OAuth)

One OAuth client in Google Cloud serves every Google account you add. The agent reads Calendar (agenda, time to
leave, newly added events) and important unread Gmail across all of them, always.

1. [Google Cloud console](https://console.cloud.google.com) → new project → APIs & Services → enable
   **Google Calendar API** and **Gmail API**.
2. **OAuth consent screen**: External; add **every** Google account you'll connect as a test user.
3. **Credentials → Create OAuth client ID**:
   - **Desktop app** (simplest): no redirect to register.
   - or **Web application**: add the card's **Authorized redirect URI**, `http://127.0.0.1:8773/oauth/callback`.

   Paste its **client ID** and **client secret** in the card.
4. Press **Connect a Google account** and pick the account in the browser. For each other email, press
   **Add another Google account**. Every account in the list is always read; when the agent creates an event it
   uses the account you name ("…in my work calendar"), else the first one.

Remove an account from the list to disconnect it (its token leaves `.env`). An account connected before
multi-account support shows as "account 1"; add it again and remove "account 1" to see its email.

Microsoft (one account): register an app in Azure (Entra ID) with redirect `http://127.0.0.1:8773/oauth/callback`,
set **Options → Calendar → Calendar** to Microsoft with its client id and tenant, and press **Connect**.

Until a calendar is connected, the agent says it can't see your calendar instead of guessing.

## AniList

1. [anilist.co/settings/developer](https://anilist.co/settings/developer) → **Create new client**, redirect URL
   `http://127.0.0.1:8774/anilist/callback`.
2. Put its id in **Options → AniList → Client ID**, paste its secret in the card, and press **Connect AniList**.

## Claude

A much stronger model for hard tasks, on your Claude **subscription** (not API credits). Every task asks you first;
it is never automatic, and it can't run commands.

1. In a terminal, run `claude setup-token` and sign in with your Claude account. Copy the token it prints.
2. Paste it in the card's **Claude Code token** field.

It uses the `claude` command, or the copy bundled with the Claude desktop app when that isn't installed (that copy
moves with app updates; installing Claude Code or setting `claude.path` pins it).

## Bank accounts

Open Finance through Meu Pluggy, free for your own CPF (up to 5 banks). Read only: nothing here can move money.

1. On [meu.pluggy.ai](https://meu.pluggy.ai), sign in and connect your banks (each asks for consent in that bank's
   app).
2. On [dashboard.pluggy.ai](https://dashboard.pluggy.ai), create an application with the MeuPluggy connector and
   copy its **Client ID** and **Client Secret** into the card.
3. Press **Find my banks** in the card. Each bank then appears in the **Add a bank Pluggy found** dropdown at its
   next daily sync (within 24 h); pick the ones to use. In a hurry, **Add by Item ID instead** takes an Item ID
   from the Pluggy dashboard (your application → its connections) right away.

Why it works this way: Pluggy's personal plan refuses to list items (`GET /items` → 401) and every data endpoint
needs an Item ID. What it does allow is webhooks: **Find my banks** registers one on your Pluggy application,
pointing at your tunnel (`https://<tunnel>/webhook/pluggy`, with the webhook token), and Pluggy then announces each
bank's Item ID when it syncs. Those events only record the ID; the agent never reads them. It needs the tunnel
address in **Options → Public endpoint** (`hub.public_url`).

Data updates about once a day. Bank consents expire (usually after 12 months): the log says which bank to reconnect.

## Steam

1. Put your profile in **Options → Steam → Your SteamID64**: the 17-digit id, your profile URL or your custom
   profile name all work.
2. Steam → Profile → Edit Profile → **Privacy Settings**: **Game details** and **Friends list** Public (the wishlist
   follows game details).
3. For friends online, get a Web API key at [steamcommunity.com/dev/apikey](https://steamcommunity.com/dev/apikey)
   (any domain name) and paste it in the card.

Prices come from the Steam Store in your region (**Options → Store region**).

## When something doesn't work

- The card's status line says what it last found or why it failed; **Settings → Awareness → What it notices**
  lists every sense.
- **Logs** has the details: each integration logs what it does (never keys or message contents).
- A key saved for the Telegram bot or Discord needs a restart of ah-core; everything else takes effect at once.
