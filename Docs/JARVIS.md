# Toward "Jarvis": awareness, prediction, acting on your behalf

What Jarvis does for Tony Stark comes down to four things: it **knows the situation** (where he is, what he is
doing, what's next), it **predicts** what he'll want, it **acts for him** within the trust he has given it, and it
is **present everywhere** (suit, lab, phone). This document maps those to the Augmented Human system: what exists,
what was added in step 1, and what comes next. Diagrams are Mermaid.

## 1. Where we are

```mermaid
flowchart LR
    subgraph Have["Already in place"]
        V[Voice: Nemotron ASR, Smart Turn,<br/>Pocket/IndexTTS-2, barge-in]
        M[Memory: USER/MEMORY, open loops,<br/>mood, nightly reflection]
        T[Tools: MCP, calendar, Discord,<br/>Telegram, AniList, approvals]
        P[Presence: game detection, PC idle,<br/>phone place/battery/activity]
        S[Scheduler, companion openers,<br/>self-tuning harness]
    end
    subgraph Step1["Step 1 (this change)"]
        E[(Event log<br/>agent.db: events)]
        N[Now block in every<br/>trusted prompt]
        W[Watch data: heart rate,<br/>steps, sleep via /phone]
    end
    subgraph Next["Next"]
        R[Routine model:<br/>prediction]
        A[Earned autonomy:<br/>ask / tell / do]
        G[Personal knowledge graph]
        X[VPS node: always-on brain]
    end
    P --> E
    W --> E
    E --> N
    E --> R --> A
    M --> G
    E --> X
```

| Capability | Jarvis | Here today |
|---|---|---|
| Knows where you are and what you're doing | always | **Now block** (step 1): PC active/idle/away, game, phone place/activity, watch |
| Remembers people, preferences, promises | always | memory files, open loops, nightly reflection |
| Predicts what you'll want | yes | not yet: routine model (step 2) |
| Acts for you | with trust | tools behind approvals; no earned autonomy yet (step 3) |
| Present on every device | yes | PC voice, Telegram, Discord; phone/VPS nodes (step 4) |

## 2. Step 1: the event log and the Now block (implemented)

`src/ah/agent/context.py`. Every 30 s it samples what ah-core already knows and logs **only changes**. The Now
block reads the current values plus "since when" from the log and goes with the newest user message, so the cached
system prompt stays identical (prompt caching) and replies fit the moment without being told.

```mermaid
flowchart TB
    subgraph Sources
        PC[desk.presence:<br/>input idle, voice, game]
        PH[phone.json:<br/>place, activity, battery]
        WT[watch fields:<br/>heart_rate, steps, sleeping]
    end
    PH --- WT
    Sources -->|every 30 s| SMP[context.sample]
    SMP -->|value changed?| LOG[(events<br/>ts, kind, value)]
    LOG -->|"since when"| NOW[context.now_block]
    SMP --> NOW
    LOOPS[memory.due_loops] --> NOW
    NOW -->|"[Now: ...] + user message"| TRUST{channel trusted?}
    TRUST -->|voice, text, Telegram, background| LLM[LLM request]
    TRUST -->|Discord, webhook| DROP[not sent: carries your location]
    LOG -->|older than privacy.event_retention_days| PRUNE[deleted daily]
```

Example of what the model sees before your message:

```
[Now: It is Sunday 21:40. Felipe is at the PC, using it (for 2.1 h). Playing Titanfall 2 for 40 min.
Phone at home for 6.0 h; battery 34%. Watch: heart rate 72, 5400 steps today.]
```

Rules it follows (system prompt, `NOW_NOTE`): use it to shape replies, don't read it back, don't mention it
unless it matters.

Privacy: the log lives in `agent.db` on your PC, holds state changes only (no window titles, no audio, no message
text), is pruned after `privacy.event_retention_days` (90), and never reaches Discord or webhooks.

## 3. Phone location and watch health: connectors

Everything enters through one door, **`POST /phone`**, with the webhook token (or a Telegram location). It
accepts the phone apps' own formats as they are (`phone.from_apps`): OwnTracks, HC Webhook, or the flat shape
below from anything else (Tasker, scripts). Fields are typed and bounded; anything else is dropped; nothing in it
is ever an instruction.

```json
{"place": "gym", "lat": -23.55, "lon": -46.63, "battery": 80, "charging": false, "activity": "walking",
 "heart_rate": 118, "steps": 7400, "sleeping": false}
```

Watch data has its own freshness, so a heart-rate report never makes an old location look current.

**This setup (Galaxy S24 Ultra + Galaxy Watch):** two apps post straight to `https://ahp.calderaro.dev/phone`
through the Cloudflare Tunnel (§5).

```mermaid
flowchart LR
    W[Galaxy Watch] --> SH[Samsung Health] --> HCONN[Health Connect<br/>built into the S24]
    HCONN --> HCW[HC Webhook<br/>heart rate, steps, sleep]
    GPS[S24 location, zones,<br/>battery, speed] --> OT[OwnTracks]
    TG[Telegram:<br/>share location]
    OT -->|HTTPS, Basic auth| PHONE["POST /phone"]
    HCW -->|HTTPS, Bearer| PHONE
    TG --> PHONE
    PHONE --> FMT[phone.from_apps:<br/>their formats → our fields] --> STATE[(phone.json)] --> CTX[context watcher]
```

| App | What it sends | Settings |
|---|---|---|
| [OwnTracks](https://play.google.com/store/apps/details?id=org.owntracks.android) | location, named zones (`inregions`), battery and charging, speed → still / walking / driving | Mode: HTTP; URL `https://ahp.calderaro.dev/phone`; user: anything; password: `WEBHOOK_TOKEN`; add regions (home, work, gym) |
| HC Webhook: free AGPL build `app-foss-release.apk` from [GitHub Releases](https://github.com/mcnaveen/health-connect-webhook/releases) (via [Obtainium](https://obtainium.imranr.dev/) for updates), or paid on [Play](https://play.google.com/store/apps/details?id=com.hcwebhook.app) | heart rate, steps (today's total), last night's sleep | Webhook URL `https://ahp.calderaro.dev/phone`; header `Authorization: Bearer <WEBHOOK_TOKEN>`; data types: heart rate, steps, sleep only; interval sync |

The watch syncs into Samsung Health; Samsung Health → Settings → Health Connect: allow it to write steps, heart
rate and sleep. Grant HC Webhook read access to only those types (Health Connect has read quotas).

Other phones: iPhone → [Health Auto Export](https://apps.apple.com/app/id1115567069) (REST) and Shortcuts
arrive/leave automations; any Android → Tasker posting the flat shape above.
Ideas this enables (step 2+): "your heart rate has been up for an hour while gaming, take a break?", "you're
leaving work, want me to tell your friends you're on your way?", quiet mode when the watch says asleep, morning brief
when you wake.

## 4. Prediction and autonomy (next steps)

```mermaid
stateDiagram-v2
    [*] --> Observe: events logged
    Observe --> Pattern: nightly, repeated (weekday, hour, place, activity)
    Pattern --> Prediction: confidence over threshold
    Prediction --> Ask: new or risky action
    Prediction --> Tell: low risk, done often
    Prediction --> Do: earned trust
    Ask --> Approved: you say yes
    Ask --> Denied: you say no
    Approved --> TrustLedger
    Denied --> TrustLedger
    TrustLedger --> Prediction: N approvals of the same action → offer to stop asking
```

- **Step 2, routine model (implemented, `context.likely_next`).** For the next 1-3 hours, each signal's value
  at the same hour on the same weekday over the last 6 weeks, else at the same hour on each of the last 14 days.
  A value seen at least 3 times and 60% of the time, different from now, becomes a line in the Now block:
  `Usually next: phone at gym around 19:00 (Thursdays, 5/5).` The model is told these are habits, not plans: it
  anticipates (offers, prepares, reminds) and never states them as fact. Plain frequencies; a sequence model
  only when these miss obvious habits.
- **Implemented since (2026-10-25):** the **initiative loop** (`agent/initiative.py`: triggers from the event log,
  calendar, follow-ups and workouts → a gate with no model → the model's one call, worth saying or NONE → said
  where you are; outcomes learned: a kind of trigger ignored 3 of its last 4 times in a week is dropped), the
  **trust ledger** (after `autonomy.trust_after` clean approvals of an outbound tool it offers "always"; destructive
  never), **recall** (FTS5 over every owner conversation), the **audit log** (every side effect on your behalf),
  **pause** ("pause"/"resume" from any channel), and more senses: the app in front (name only), Spotify, Discord
  calls, the next calendar events, when you last talked.
- **Senses added next (2026-10-25):** weather and air quality (Open-Meteo), travel time to the next event and
  "time to leave" (OpenStreetMap), important unread Gmail (sender + subject), new AniList episodes, PC health
  (disks, GPU, finished downloads), and from the phone: notifications, car Bluetooth, screen time, watch HRV
  against a personal baseline. **Reaching you:** `call_user` joins a Discord voice channel, DMs (and Telegrams)
  you the link, and says why as soon as you join. Real phone calls (your number ringing) need a telephony
  provider's SIP trunk (Twilio, Telnyx) plus LiveKit's SIP service, which bridges the call into the same voice
  room: not built yet, it needs an account and costs per minute.
- **Step 3, earned autonomy.** A risk × action matrix decides ask / tell / do. Every approval and denial (already
  recorded by the approvals system) feeds a trust ledger; after several approvals of the same action the agent
  offers to stop asking for that one. Destructive and outbound actions always ask.
- **Personal knowledge graph.** The nightly reflection extracts people, places, projects and preferences and
  their relations, so "who is Leinadsil to me?" doesn't need a search.
- **Acting as you.** Drafts first (email, messages, calendar replies), sent after approval; credentials in a vault
  with narrow scopes, never in prompts.

## 5. The full system: nodes

```mermaid
flowchart TB
    subgraph PCNode["PC node (this machine)"]
        direction TB
        VOICE[Voice + avatar]
        GPU[LLM on the GPU<br/>llama-server, Gemma 12B]
        DESK[Desktop control, games]
    end
    subgraph VPSNode["VPS node (always on, ~$5/month)"]
        direction TB
        SCHED[Scheduler, reminders]
        CHAN[Telegram, webhooks,<br/>/phone inbox]
        MEM[(Memory, event log,<br/>knowledge graph:<br/>source of truth)]
        SMALL[Small model or API<br/>fallback when the PC is off]
    end
    subgraph PhoneNode["Phone + watch"]
        LOC[Location, activity]
        HEALTH[Heart rate, steps, sleep]
        NOTIF[Notifications, push-to-talk later]
    end
    PhoneNode -->|/phone, Telegram| VPSNode
    VPSNode <-->|private network: Tailscale / WireGuard<br/>event bus + replica sync| PCNode
    PCNode -->|tools run where the capability is| DESK
```

### For now: the PC is the hub too

Until a VPS exists, the PC plays both roles: the hub endpoints are already part of ah-core, and a Cloudflare
Tunnel gives them a public HTTPS address without opening a port: `https://ahp.calderaro.dev` → `127.0.0.1:4621`.
That port is ah-core's **hub listener** (`hub.public_port`), a second server with only `/phone` and
`/webhook/<name>` on it, so even a misrouted tunnel can't reach the full API (127.0.0.1:8766: settings, tools,
personas). Config: [`deploy/cloudflared/config.example.yml`](../deploy/cloudflared/config.example.yml).

```mermaid
flowchart LR
    subgraph Phone["Galaxy S24 Ultra + Galaxy Watch"]
        OT[OwnTracks<br/>location, zones, battery, speed]
        HCW[HC Webhook<br/>Health Connect: heart rate,<br/>steps, sleep]
        SH[Samsung Health] --> HCONN[Health Connect] --> HCW
        TG[Telegram<br/>location, chat]
    end
    OT -->|"HTTPS, Basic auth<br/>password = WEBHOOK_TOKEN"| CF
    HCW -->|"HTTPS, Authorization:<br/>Bearer WEBHOOK_TOKEN"| CF
    CF["Cloudflare edge<br/>ahp.calderaro.dev"] -->|tunnel: only /phone, /webhook/*| CFD[cloudflared<br/>on the PC]
    CFD --> API["ah-core hub port<br/>127.0.0.1:4621<br/>(/phone, /webhook/* only)"]
    TG -.->|bot polling, no tunnel needed| API
    API --> PJ[(phone.json)] --> CTX[context watcher → events → Now]
```

While the PC is off, nothing answers: OwnTracks and HC Webhook keep their reports and resend them when the
endpoint is back (HC Webhook keeps up to 16 MB per webhook), so the log fills in its gaps but nothing reacts in
the meantime. That's exactly what the VPS fixes later: the same ah-core, started with `--no-voice`, a small
CPU model, and the tunnel pointed at the VPS instead; the PC then syncs memory and events from it.

```mermaid
flowchart LR
    subgraph Now["Now"]
        P1[PC: voice + GPU LLM + hub + tunnel]
    end
    subgraph Later["Later (VPS, ~€5-9/month)"]
        V[VPS: hub + small CPU model<br/>+ tunnel, always on]
        P2[PC: voice + GPU LLM]
        V <-->|Tailscale: events, memory sync,<br/>tool calls by capability| P2
    end
    Now -->|move the tunnel + data, start ah-core --no-voice on the VPS| Later
```

- **One event bus, one memory.** Every node writes events; the VPS keeps the master copy, the PC a replica
  (e.g. SQLite + Litestream, or a small Postgres later).
- **Capability routing.** A tool runs on the node that has it: desktop control on the PC, reminders and Telegram
  on the VPS, location on the phone.
- **Degrades gracefully.** PC off: the VPS still answers Telegram, sends reminders, keeps logging; heavy thinking
  waits for the PC or goes to a cloud model you allow.

## 6. A VPS under $10/month

The VPS node needs no GPU: scheduler, Telegram, webhooks, memory and a small fallback model. 2 vCPU / 4 GB RAM is
plenty; 4 GB also fits a ~3B model on CPU for simple fallback replies.

| Provider / plan | Specs | Price (check before buying) | Notes |
|---|---|---|---|
| Hetzner CAX11 (ARM) | 2 vCPU, 4 GB | ~$4.35/mo | cheapest per resource; ARM64 builds needed (Python is fine) |
| Hetzner CX23 | 2 vCPU, 4 GB | €5.99/mo (raised from €3.99) | x86, simple; EU/US data centres |
| OVHcloud VPS | from 4 GB | from ~$4.54/mo | daily backup included |
| Contabo Cloud VPS 10 | 4 vCPU, 4 GB (reported) | €4.50/mo | lots of resources, slower support |
| IONOS VPS M | 2 vCPU, 4 GB, 120 GB | $4 first months, then $8/mo | watch the renewal price |
| Oracle Cloud Free Tier | ARM, generous | free | not verified in this research; capacity is often hard to get |

**With a small model on the VPS (recommended: the PC is off while you're out).** Then the VPS answers Telegram,
reads the phone and watch, runs routines and reminders, and decides what's worth a notification, all without the
PC. That needs 8 GB of RAM and 4 vCPUs: a 4B model at 4 bits (Qwen3 4B, Gemma 3 4B: ~2.5 GB) runs at a few to
~15 tokens/s on CPU, fine for text and notifications, not for live voice; a 1.7B model is about twice as fast.
Small decision models (classifiers for routing, "is this worth interrupting him", turn decisions) are tiny on CPU.

| 8 GB plan | Specs | Price (verify) |
|---|---|---|
| Contabo Cloud VPS (4 vCPU, 8 GB, 100 GB) | x86 | ~€5.50/mo monthly, €4.40 on 24-month prepay |
| Hetzner CAX21 | 4 vCPU ARM, 8 GB | €7.99 + €0.50 IPv4 |
| Hetzner CX33 | 4 vCPU x86, 8 GB | €6.49-8.99 (sources disagree) |
| OVH VPS-2 | 4 vCPU, 8 GB | ~$10/mo |

**Recommendation:** Hetzner CAX21 for reliability (ARM is fine for llama.cpp and Python), or Contabo if price
matters most (more resources per euro, noisier neighbours). For a node with no model, Hetzner CAX11 or CX23. None of these sit in
Brazil; the VPS node does no live voice, so ~150-200 ms to Europe/US is fine for Telegram and reminders. Pick a
São Paulo region (e.g. Vultr, DigitalOcean, Oracle) only if something latency-sensitive moves there.

## 7. Roadmap

```mermaid
flowchart LR
    S1["1. Event log + Now block<br/>(done)"] --> S2["2. Routine model<br/>predictions in Now (done)"]
    S2 --> S3["3. Initiative loop, trust ledger,<br/>recall, audit, pause (done)"]
    S1 --> C["Connectors:<br/>OwnTracks, HC Webhook → /phone<br/>(done)"]
    S3 --> S4["4. VPS node<br/>event bus, memory master"]
    C --> S2
    S4 --> S5["5. Knowledge graph,<br/>acting as you (drafts)"]
```

Success for each step is observable: (1) openers and replies refer to what you're actually doing; (2) the agent
is right about what you'll do next more often than not; (3) fewer approval prompts for things you always approve;
(4) the agent answers on Telegram with the PC off.

## 8. Evaluation against the goal (2026-10-25)

Every new system was checked three ways: the unit suite (309 tests, all passing), the live ah-core (health, sense
status, logs), and eight Jarvis-style questions put to the running agent over the text API. Scored against the four
Jarvis traits from the top of this document.

```mermaid
flowchart LR
    subgraph Knows["Knows the situation"]
        K1[Phone ping, place, address ✅]
        K2[Weather, PC, anime senses ✅ live]
        K3[Calendar, money, Steam ⚠️ not set up]
        K4[Knows its blind spots ✅ fixed today]
    end
    subgraph Predicts["Predicts"]
        P1[Routines in Now ✅]
        P2[Few events logged ⚠️ 48 in 3 days]
    end
    subgraph Acts["Acts and reaches out"]
        A1[Initiative loop ✅ 5 runs in 3 days]
        A2[One route to the owner:<br/>bot → account → Discord ✅]
        A3[Telegram call ❌ no reply heard yet]
        A4[Trust ledger unused: 0 trusted]
    end
    subgraph Everywhere["Present everywhere"]
        E1[PC voice, Discord, Telegram bot ✅]
        E2[Own Telegram account ✅ profile follows persona]
        E3[PC off = agent off ❌ VPS node not built]
    end
```

### What was tested, and what happened

| Question to the agent | Tool / source used | First words | Verdict |
|---|---|---|---|
| Where am I right now? | Now block (OwnTracks, 13 min old) | 3.8 s | ✅ right ("at home") |
| Anything I should know about the weather? | weather sense (2 alerts) | 3.6 s | ✅ heat, UV, afternoon rain: matches the alerts |
| How's my PC doing? | PC sense | 3.4 s | ❌ said "sixty percent claimed"; truth is D: and F: at 6 % free (52-58 GB) |
| Anything new in my anime? | AniList tool | 5.2 s | ✅ called the tool, correct next-episode answer |
| How much have I spent this month? | none (not set up) | 3.4-9.2 s | ✅ honest "can't see it" |
| Steam friends online / wishlist sales? | none (not set up) | 3.8-6.4 s | ✅ honest |
| What's on my calendar today? | none (not connected) | 1.1 s | ❌ **before the fix: "no appointments today", made up.** ✅ after: "I can't see your calendar" |
| How would you reach me if it's urgent? | none | 2.8-9.8 s | ⚠️ vague ("a message… calling to you"); doesn't know its own routes |

Live sense status after the restart: weather "2 alerts", anime "watching 17", PC "2 disks low". Agenda, travel,
mail, money and Steam produce nothing: the calendar isn't connected (no Google client secret), `money.item_ids`
and `steam.steam_id` are empty.

The initiative log over 3 days: 5 rounds, 2 said out loud (1 answered, 1 ignored), 3 judged not worth saying; the
triggers were disk, weather and place. The trust ledger has never granted "always", and the audit table is empty:
the agent hasn't acted on its own yet.

### Findings, most important first

1. **It filled the gaps it couldn't see.** With no calendar connected, the Now block said nothing about the
   calendar, and the model read that as an empty day. A Jarvis that invents a free afternoon is worse than none.
   *Fixed:* the Now block now lists what isn't set up ("Not set up, so you can't see it: their calendar, their bank
   accounts and spending, Steam friends and wishlist"), and the agent says so. Regression test in
   `test_initiative_money.py`.
2. **The Telegram call connected but never answered.** The log shows the call picked up and ending 16 s later,
   with nothing in between: no utterance, no reply. Per-call audio logging now says which of these it is (no
   incoming frames, audio below the speech threshold, or heard but the ASR came back empty), and the agent now greets
   you when you call, so a silent line means a failure, not waiting. *Needs one more real call to read the logs.*
3. **It misreads numbers in its context.** "6 % free" became "sixty percent claimed". The 12B model paraphrases
   figures in character. The sense line could lead with what matters ("D: almost full, 58 GB left"); worth doing
   for disks, money and travel times, where a wrong number misleads.
4. **It doesn't know its own reach.** Asked how it would contact you, it gave a poetic non-answer. The routes
   exist (Telegram bot → its own account → Discord DM; calls by Telegram, else Discord) but aren't in its prompt. A
   one-line "how you can reach the user" note in the Now block would fix it.
5. **Text replies are slow for Jarvis.** First words in 1.1-16 s on the text channel (voice is 0.2-0.6 s). The
   16 s was right after a restart; the usual 3-4 s is the 12B model thinking before it answers.
6. **The persona overrides the facts.** Nearly every reply ends with a wellbeing aside ("you have sat before the
   flame for many hours"). Fine once a day, noise on every answer: a rule for the persona to drop it when the
   question is factual.
7. **The senses are mostly unfed.** Calendar, money and Steam are built but not set up, and only 48 events were
   logged in 3 days (32 of them app switches), so the routine model has little to predict from. More signal beats
   more features right now.
8. **Autonomy is unused.** Zero trusted actions and an empty audit table: everything it can do still waits for a
   yes. That's correct while the trust is being earned, but it means "acts for you" hasn't started.

### Against the final objective

| Jarvis trait | Where it stands | What closes the gap |
|---|---|---|
| Knows the situation | Phone, weather, PC, anime live; knows what it can't see | Connect calendar, Pluggy item IDs, SteamID; numbers stated plainly |
| Predicts | Routine model exists but starved of events | Days of OwnTracks + app/game events; check predictions against what happened |
| Acts for you | Initiative loop speaks up sensibly (2 of 5 rounds) | First trusted actions; reply-to-initiative tracking already in place |
| Present everywhere | PC, Discord, Telegram bot and own account | Working two-way phone call; the VPS node so it survives the PC being off |

Next, in order: read the logs of one real Telegram call and fix what they show; set up the calendar, Pluggy and
Steam; add the "how you reach the user" line and plain-number sense lines; then the VPS node (step 4).

### Follow-up, same day

| Finding | Root cause | Fix | Re-tested |
|---|---|---|---|
| Only 48 events, PC signal logged once in 10 h | Windows' idle timer (`GetLastInputInfo`) reset every few ms by a non-keyboard device (controller driver, Parsec or Armoury Crate): the user always looked active | Presence from low-level keyboard/mouse hooks only (`desk._watch_input`) | Hook idle counts up while Windows' stays at 0 s |
| "Few events" looked like a failure | The log is 10 h old, not 3 days; routines need 3 days | Settings → Awareness explains it: timeline, counts, and which reasons are expected | Page shows "predictions can start around Wed 28 Oct" |
| "You should rest" on every answer | Persona trait plus "at the PC for 9 h" in every Now block | Prompt rule: caring asides only when warranted, once a day, never on a factual answer | 0 of 8 answers had one |
| Vague "how would you reach me" | Routes weren't in its prompt | Reaching-the-user section in the prompt, live routes in the Now block | Names Telegram bot, own account, Discord, Telegram/Discord calls |
| Telegram call: silence, then a hang-up | 3.9 s from end of speech to first word (0.7 s endpoint + 1.3 s ASR + 1.9 s reply); the user hung up at 3 s | 600 ms endpoint, "Hmm." filler at `agent.filler_ms`, greeting on pickup, answer sent as a message if the call drops | Unit-tested; needs one more real call |
| Telegram account kept its old name | Telegram did rename it (read back: "C.C."); a saved contact name overrides the profile name on the phone | Name read back and shown in Settings, with that explanation; the bot's name follows the persona too | `name: C.C.` in /health |
| Steam 400 errors; API key in the error text | Profile name (not SteamID64) in config; aiohttp errors include the request URL | Profile names and URLs resolve to SteamID64; sense errors drop query strings | 8 friends online, 27 on sale; regression test for redaction |

### Week review: it talked, it didn't act (2026-10-25)

In 7 days: 33 initiatives, all spoken reminders (mostly the calendar); 10 actions with write tools, all asked for by
the user; the weekday morning brief never ran (the PC is off at 08:30); a done follow-up kept coming back.

| Gap | Now |
|---|---|
| No goals: initiative was calendar nagging | `GOALS.md` in memory (in every prompt); nightly reflection learns goals from conversations; the agent saves and updates them |
| Talks, doesn't act | Initiative answers `DO: <task>` too: background work (read, look up, prepare, draft), then it tells the user. Write tools still ask; "Always" in the trust ledger widens what it does alone |
| No plan, no review | The morning brief plans one step per goal around the day; the evening wrap-up reviews how each goal moved, closes handled follow-ups and plans tomorrow, starting overnight prep with `delegate` |
| Loops never close | A caught commitment's follow-up carries its reminder's `[job id]` and is closed when the reminder goes out; a follow-up isn't raised twice in a day, restarts included |
| Rituals die with the PC | A daily ritual missed earlier today runs when the PC comes on, instead of being marked missed |
| Skill improvements never reached installs | Bundled skills update untouched copies; edited ones are left alone |

Still open: always-on (the VPS node in §5; it needs a provider chosen and paid for), and prediction (it needs days
of events; Settings → Awareness shows when).

## Sources

Health and location connectors:
[HealthConnect Export](https://github.com/nachojrs/healthconnect-export) ·
[Health Export to Sheets](https://github.com/teqxnology/healthexport) ·
[Life Dashboard Companion](https://github.com/owen282000/life-dashboard-companion-app) ·
[Health Connect Webhook (Play)](https://play.google.com/store/apps/details?id=com.wonkru.healthconnectwebhook&hl=en) ·
[ya-breeze/health-connect-webhook](https://github.com/ya-breeze/health-connect-webhook) ·
[training-coach PR on HC quotas](https://github.com/LDoyleDev/training-coach/pull/257) ·
[HealthConnect to Home Assistant](https://github.com/AyraHikari/HealthConnect_to_HomeAssistant) ·
[HC Webhook](https://hcwebhook.com/android) ·
[Health Auto Export](https://apps.apple.com/app/id1115567069) ·
[Automating Apple Health exports](https://tzovar.as/exporting-data-apple-health/) ·
[Home Assistant: OwnTracks](https://www.home-assistant.io/integrations/owntracks/) ·
[Home Assistant: Locative](https://www.home-assistant.io/integrations/locative/)

VPS pricing:
[ServerSearcher: cheapest 4 GB VPS](https://www.serversearcher.com/servers/answers/cheapest-4gb-ram-vps/) ·
[Cybernews: cheapest VPS](https://cybernews.com/vps/cheapest-vps-hosting/) ·
[VPSBenchmarks](https://www.vpsbenchmarks.com/cheap_vps) ·
[Shattered: Hetzner vs DigitalOcean vs AWS](https://shattered.io/cheapest-cloud-vps-2026-provider-comparison/) ·
[CompareVPS](https://www.comparevps.com/blog/best-cheap-vps) ·
[VPSSOS price comparison](https://vpssos.com/vps-pricing-guide-2026-compare-1gb-2gb-4gb-and-8gb-vps-plans/)
