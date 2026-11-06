# Augmented Human

A local, always-listening voice agent that takes on any persona: you write the character, pick or upload the
voice, and switch personas whenever you like. It ships with one example persona, Ayre.

Spec: [Docs/AUGMENTED_HUMAN_SPEC.md](Docs/AUGMENTED_HUMAN_SPEC.md) (written around Ayre, the first persona).
Current state and deviations: [Docs/decisions/0001-first-build.md](Docs/decisions/0001-first-build.md).
Shipping it to other people: [Docs/deploy/model-access.md](Docs/deploy/model-access.md).

## Setup (once)

```bash
uv sync
```

```bash
powershell -File deploy\fetch-runtime.ps1
```

```bash
cd ui && npm install
```

Put GGUF models in `models\llm` (hard links work). Optional GPU voice: `powershell -File deploy\setup-cosyvoice.ps1`.

## Run

```bash
cd ui && npx tauri dev
```

The app starts livekit-server and ah-core; ah-core starts llama-server and loads `llm.primary_model`.
Settings live in `config\ah.toml` (start from [config/ah.example.toml](config/ah.example.toml); set
`general.user_name` to the name personas should call you). Logs: `%LOCALAPPDATA%\AugmentedHuman\logs`.

Secrets live in `.env` (git-ignored; see [.env.example](.env.example)). Whichever starts first creates it
with random values. To watch ah-core's log in a terminal, start it by hand first (`uv run ah-core`); the
app adopts a running ah-core that answers with the `.env` token. Stopping the app stops the processes it
started. Hotkeys are set in Settings → Hotkeys.

**Start with Windows**: the installer turns it on. It's a Task Scheduler logon task ("Augmented Human")
that starts the app 30 s after you sign in and restarts it up to 3 times if it crashes. Turn it off in
Settings → Appearance, and it stays off across reinstalls. `tauri dev` never registers itself: it needs the
dev server. What the supervisor did at each start is in `logs\supervisor.log`.

## Installer

```bash
powershell -File deploy\build-installer.ps1
```

This builds `ui\src-tauri\target\release\bundle\nsis\Augmented Human_<version>_x64-setup.exe` (~30 MB). It
fetches the pinned sidecars (livekit-server, uv) and builds the UI. The installer holds the app, the sidecars,
ah-core's source and `uv.lock`. It installs per user, under `%LOCALAPPDATA%`, with no admin prompt.

The installed app is self-contained in `%LOCALAPPDATA%\Augmented Human\app`, with its own Python
environment, `.env`, `config\` and `data\`. At the end of the install, the installer (`deploy\post-install.ps1`,
log in `logs\setup.log`) does three things:

1. Creates the Python environment (`uv sync`). Packages come from uv's cache when this PC already has them,
   otherwise from the internet. This takes a few minutes the first time.
2. On the PC it was built on, copies this project's `.env`, `config\ah.toml`, `config\mcp.json` and `data\`
   (memory, personas, conversations, voiceprint) into the install, once. It never overwrites, so a
   reinstall keeps the installed copy's own memory. `models\`, `runtime\` and `workspace\` are linked, not
   copied.
3. Registers Start with Windows.

From then on the installed app and the repo (`tauri dev`) keep separate memory and settings. Close one
before starting the other: they use the same ports. Code changes reach the installed app with a new
installer. If the setup step failed (no internet, for example), run it again:

```bash
powershell -ExecutionPolicy Bypass -File "%LOCALAPPDATA%\Augmented Human\app\deploy\post-install.ps1"
```

**On another PC** the same setup runs, with nothing to import. That needs
internet and takes a few minutes; output goes to `logs\setup.log`. Not in the installer, so set them up once in
`<install>\app`:

- **Models**: put them in `<install>\app\models`, or point `paths.models_root` in `config\ah.toml` at an existing
  folder. For the GGUF models, Hugging Face access is covered in
  [Docs/deploy/model-access.md](Docs/deploy/model-access.md).
- **LLM runtime**: use LM Studio (Settings → Models → Runtime), or run `deploy\fetch-runtime.ps1` there for llama.cpp.
- **MCP tools**: on a fresh PC the installer copies `config\mcp.example.json` to `config\mcp.json`: web search, and
  `files` (desktop-commander) limited to the workspace, Documents, Downloads and Desktop by `deploy\sandbox-files.ps1`.
  Every command it runs asks you first, by voice or message, saying what it's for. The bundled `uvx` runs `web`.

## Personas

A persona is a folder in `data\personas\<id>\`:

- `persona.toml`: name, description, voice clip, stock fallback voices, name aliases for speech
  recognition, avatar color;
- `SOUL.md`: the character, in your own words. `{name}` and `{user_name}` are filled in.

Create, edit and activate them in Settings → Persona; switching is live, no restart. Each persona keeps its own
conversation history; memory about you (`data\memory\USER.md`) is shared by all of them. New personas start from
[persona/personas/_template](persona/personas/_template); bundled ones are copied to `data\` on first run.

### Voices

A persona's voice is a reference clip in `models\voices\<voice>.wav` (10-30 s of clean speech; upload it in
Settings → Persona). Pocket TTS clones it once, the first time the persona is activated, and saves the result
as `<voice>.pocket-<language>.safetensors`; after that it loads instantly, with no login. Cloning itself needs
Kyutai's gated weights once: accept the terms at https://huggingface.co/kyutai/pocket-tts, then

```bash
uv run hf auth login
```

Until then personas speak in their stock voice, and the Settings sidebar says so. Only clone voices whose owner
agreed to it.

## Talking to it

The persona listens all the time but only answers speech meant for it (Settings → Behaviour → addressing):

- **natural** (default): say its name ("Ayre, …", "hey Ayre …", "…, Ayre?"). After it answers, a 20 s
  conversation window stays open and you can go on without the name. Push-to-talk, or the avatar window having
  focus, also counts. Just the name ("Ayre?") gets an instant "Yes?".
- **wake_word**: outside a window, the turn must start with `wake_phrase` (default "hey {name}").
- **ptt**: push-to-talk only. **muted**: never.

If speech recognition keeps mishearing the name, add what it hears to the persona's **name aliases**.

**Your voice** (Settings → Audio → Enroll my voice): read ten short phrases. After that it answers only your
voice. The TV, games and other people are ignored, even when they say its name, unless you allow guests
(Behaviour → speaker). It also won't let its own voice coming back through the speakers interrupt it. Without
enrollment, everyone counts as you.

**Interrupting**: talk over it and it stops after about a second of your speech. "Stop", "wait", "para" or
"espera" stop it at once. "Mm-hm" and "yeah" don't. The stop hotkey works too. The echo test (Settings → Audio)
measures how much of its voice reaches your mic; under 25 dB, lower the volume or use a headset.

**Turn ends** come from Smart Turn (`models\turn\smart-turn-v3.2-cpu.onnx`, fetched by `deploy\fetch-runtime.ps1`),
which listens to your intonation, so a pause mid-sentence doesn't cut you off.

## What it can do

- **Ask before acting**: anything that deletes, or speaks for you to someone else (invitations, messages), asks
  first. At the desk it asks out loud: answer "yes"/"sim" or "no"/"não"; unclear twice, or 20 s of silence, means
  no. In Chat it shows Yes/No buttons; on Telegram, buttons. Away from the PC, voice questions go to Telegram.
- **Memory**: it remembers things you tell it (`data\memory\USER.md` and `MEMORY.md`, plain text you can edit),
  never passwords or tokens. Long conversations are summarized as they grow. Ten minutes after a conversation
  (desk, chat or Telegram, never Discord) she reflects on it by herself: new facts, things to follow up on
  (`LOOPS.md`, `- (2026-10-23) ask how the interview went`, which she brings up when the date comes) and how
  she feels (`MOOD.md`, kept 12 hours). Edit or delete any of them.
- **Skills** (`data\skills\<name>\SKILL.md`, the common format): morning-brief (weekdays 08:30), schedule-with,
  remind-me, daily-wrapup (daily 21:00), discord-catchup, notify-routing, memory-tidy (Sundays). The three timed
  ones are scheduled on first start; "cancel the morning brief" (or `cancel_job`) turns one off.
- **Self-tuning** (Settings → Self-tuning): every night at 03:00 she goes over the replies that missed (you
  corrected her, repeated yourself, talked over her, a tool failed, she said she did something she didn't, or a
  spoken reply ran long). She tests a few rule changes by replaying those requests, and proposes only the ones
  that won at least half the replays. Nothing changes until you accept, from that page or by telling her. "Undo the last rule
  change" rolls it back. Tools that keep failing become lessons for her background tasks (`data\harness\`).
  Background tasks can take a role (researcher, planner, writer), and she can save a procedure that worked as
  a new skill.
- **Game profile**: a full-screen game, or any program in a Steam/Epic/Xbox library, switches to Game profile
  (she only interrupts for urgent things, no conversation openers); back to Desk 2 minutes after you stop.
  She knows which game it is (Steam and Epic names, read from the launchers' local files; otherwise the window
  title), so "what am I playing?" works.
- **Background tasks and reminders**: "remind me at three to call Ana", "every weekday at 9 give me the morning
  brief". Results reach you out loud at the PC, or on Telegram when you're away.
- **Desktop**: it can speak later when nobody's talking, check whether you're at the PC, and show an emotion.
- **Scheduled checks**: "check the weather in Lisbon for me every day at 3 pm" becomes a daily job (also weekdays,
  weekly on given days, monthly, every N minutes, or once at a time). The result reaches you like any notification.
  Ask "what's scheduled?" or "cancel that job" to manage them.
- **Companion**: when you're at the PC and nothing has been said for a while (`[companion] idle_minutes`, 25), it
  sometimes starts a conversation itself: a check-in, a thought, something it remembers. At most every
  `min_gap_minutes` (90), never in `quiet_hours` (23-08), while muted, gaming or in a Discord call. You can answer
  without its name; the conversation picks up from its opener. Turn it off with `[companion] enabled = false`.

**Where messages reach you** (`notify`, used by reminders, background tasks, webhooks):

| You are | You get it |
|---|---|
| In a Discord call with it | Spoken in the call |
| At the PC (voice or input in the last 5 min) | Spoken at the desk |
| Away | Telegram message (and voice note if urgent); without Telegram, a Discord DM |

## Webhooks

Other programs (Home Assistant, n8n, a CI job, a script) can send it events:

```bash
curl -X POST "http://127.0.0.1:8766/webhook/github" -H "X-Webhook-Token: <WEBHOOK_TOKEN from .env>" -H "Content-Type: application/json" -d "{\"workflow\":\"deploy\",\"conclusion\":\"failure\"}"
```

The name after `/webhook/` says where it came from. The persona reads the event, decides whether you need to know
(routine "all OK" events are dropped), and tells you through the table above, marked urgent when it can't wait.
The token is its own (`WEBHOOK_TOKEN`, generated in `.env`), so senders never hold the API token. The payload is
treated as untrusted data: that run has read-only tools and none of its memory of you. ah-core listens on
127.0.0.1 only: senders on other machines need a tunnel you set up yourself.

## Output language

Everything it says or writes is in **English** (`[general] reply_language = "en-US"`), on every channel: voice,
chat, Discord, Telegram, voice notes. You can talk to it in Portuguese (Settings → Behaviour → Language is the
language *you* speak); it understands and answers in English. A voice never speaks a language other than the
output language: a cloned voice fed another language comes out garbled, so only that language's voice model is
loaded.

## Telegram (your phone)

1. Talk to [@BotFather](https://t.me/BotFather), `/newbot`, and put the token in `.env` as `TELEGRAM_BOT_TOKEN=...`.
2. Restart ah-core and message your bot: it replies with your Telegram user id. Put it in Settings →
   Integrations → telegram → `owner_id`.

It answers only you. Send a voice note and it replies with one in the persona's voice.

## Phone location

Where your phone says you are changes how she reaches you when you're not at the PC:

| Phone says | Message |
|---|---|
| driving | a voice note on Telegram (hands-free) |
| home, urgent | Telegram, and said out loud at the PC |
| low urgency | Telegram, silent (no buzz) |
| anything else | Telegram text |

She also sees it (`get_presence`): place, activity, battery, how old. Reports older than 3 hours count as
unknown (Settings → Integrations → Phone location). Ways to report it, any or all:

- **Telegram**: send the bot your location (📎 → Location). Share *live* location to keep it updated. At home,
  say "this is home" once (same for work).
- **POST `/phone`** with the webhook token, from Home Assistant (a `rest_command` on zone changes), an iOS
  Shortcuts automation (arrive/leave, or "when CarPlay connects"), or Tasker/MacroDroid on Android:

  ```bash
  curl -X POST http://<pc>:8766/phone -H "X-Webhook-Token: <WEBHOOK_TOKEN>" -H "Content-Type: application/json" -d "{\"place\": \"home\", \"battery\": 80, \"activity\": \"still\"}"
  ```

  Fields, all optional: `place` (any name), `lat`/`lon`, `battery` (0–100), `charging`, `activity` (still,
  walking, running, cycling, driving, in_vehicle), `wifi`. ah-core listens on 127.0.0.1 only: from the phone
  you need a tunnel or Home Assistant on the same PC.

## Calendar

Google or Microsoft, via your own OAuth app (no SDKs; the refresh token goes to `.env`):

- **Google**: in Google Cloud, enable the Calendar API, create an OAuth client of type *Desktop app*, put its id in
  Settings → Integrations → calendar (`provider = google`, `client_id`) and `GOOGLE_CLIENT_SECRET=...` in `.env`.
- **Microsoft**: in Entra ID, register an app (public client, redirect `http://127.0.0.1`), add the delegated
  permission `Calendars.ReadWrite`, and put its id in `client_id` with `provider = microsoft`.

Then **Connect calendar** in Settings → Integrations and sign in in the browser. Reading is free; creating an
event with attendees, changing one that has attendees, and deleting ask first.

## Avatar

Settings → Appearance → avatar: `kind = sphere` (the orb) or `vrm`. For VRM, put `.vrm` files in `models\avatars`.
`active` picks one, and empty means the first. Its expressions follow the persona's emotions, its mouth moves with
its voice, and it blinks, breathes and follows your mouse.

## Language and LLM runtime

Settings → Behaviour → Language is the language **you speak**: English (default), Português, or auto-detect. A
fixed language makes recognition more accurate. It answers in the output language (see Output language).

Settings → Models → Runtime: llama.cpp (ah-core runs `llama-server` with the GGUFs in `models\llm`) or LM Studio
(your running LM Studio server and its models). If LM Studio requires authentication, create a token in LM Studio
(Developer → Server Settings → Manage Tokens) and put `LMSTUDIO_API_KEY=...` in `.env`.

For the fastest voice replies use llama.cpp. It keeps separate caches for voice and everything else, so chat,
Discord or a background task never evict the voice conversation. LM Studio has one cache, and ah-core doesn't
send it the speculative prefill (it can't cancel those).

## Fish Speech (optional TTS engine)

[Fish Speech](https://github.com/fishaudio/fish-speech) clones the persona's voice on the GPU. It runs its own
API server as a sidecar (`runtime\fish-speech`, log `logs\fishspeech.log`).

```bash
powershell -File deploy\setup-fishspeech.ps1 -Model s1-mini
```

- **S1-mini** (default): 3.4 GB, fits next to the LLM on a 24 GB GPU. It's gated: accept its terms on
  Hugging Face and run `hf auth login` once yourself before the script.
- **S2-Pro** (`-Model s2-pro`): 10.3 GB, about 24 GB of VRAM recommended. It only fits with the LLM unloaded.

The weights are licensed for non-commercial use. Then set Settings → Speech → Main engine → Fish Speech.

Measured on an RTX 4090 next to the LLM: about 117 tokens/s, so a 4.7 s sentence takes 2.1 s, and first audio
arrives in about 2 s per sentence. Pocket TTS starts speaking sooner (0.2–0.4 s); Fish clones more
faithfully. Speed needs `torch.compile` (the script installs `triton-windows`). The first start compiles for
about 4 minutes, later starts are faster, and voice falls back to the other engine meanwhile. Without compile
(`tts.fishspeech_compile = false`) it runs at about a quarter of speaking speed.

Fish needs the clip's transcript. `models\voices\<voice>.txt` is written by the speech recognizer the first
time; correct it if it misheard. A persona without a clip keeps speaking with the fallback engine.

## AniList

Built in, nothing to set up: "who wrote Frieren?", "what else did Kanehito Yamada write?", "who voices Asuna?",
"when's the next episode of …?", "what's trending this season?", "show me Taichi's list". It covers anime and
manga (with authors, staff and studio), people, characters, and browsing (trending, popular, by season or
genre). It uses AniList's public API (`src\ah\mcp_servers\anilist.py`, an MCP server any MCP client can also
run: `python -m ah.mcp_servers.anilist`). To turn it off, add `"anilist": {"disabled": true}` to
`config\mcp.json`.

**Your account**: "what are my latest notifications?", "what am I watching?", "recommend me a manga based on my
list", "mark episode 5 of Frieren as watched". Connect it once:

1. On [anilist.co/settings/developer](https://anilist.co/settings/developer), create a client. Any name; set
   the redirect URL to exactly `http://127.0.0.1:8774/anilist/callback`.
2. In Settings → Integrations, put the client's ID in **AniList → Client ID** and its secret in the AniList row
   under Connections. The secret goes to `.env`, never `config\`.
3. Click **Connect AniList** and approve in the browser tab that opens. The token (valid for a year) is saved
   to `.env` as `ANILIST_TOKEN`, and the AniList tools reconnect with it. **Disconnect** removes it.

Updating your list is the only thing it changes on AniList.

## More voice-cloning engines (optional)

Three more GPU engines, each in its own environment in `runtime\<engine>`, run as a sidecar the same way as
CosyVoice and Fish. They clone the persona's clip (`models\voices\<voice>.wav`) and load in the background
while the fallback speaks. Pick one in Settings → Speech → Main engine.

```bash
powershell -File deploy\setup-tts.ps1 -Engine chatterbox
```

```bash
powershell -File deploy\setup-tts.ps1 -Engine indextts2
```

```bash
powershell -File deploy\setup-tts.ps1 -Engine qwen3
```

- **Chatterbox Turbo** (MIT): fast and English-only.
- **IndexTTS-2**: has emotion control, so each persona speaks in their own manner (below). Check its licence
  before any non-personal use.
- **Qwen3-TTS 1.7B Base** (Apache-2.0): 10 languages; needs the clip's transcript (`models\voices\<voice>.txt`,
  written by the speech recognizer the first time). Its cloning model takes no emotion instructions; tone
  follows the text.

**Manner of speech** (IndexTTS-2): each persona's `voice_style` in `persona.toml` is a baseline mix of happy,
angry, sad, afraid, disgusted, melancholic, surprised and calm, plus an intensity. The emotion tag the model
writes at the start of each reply (`[[warm]]`, `[[sad]]`…) is blended over it, so BT stays steady even when
sad, and the Fire Keeper stays serene even when warm. The defaults:

| Persona | voice_style |
|---|---|
| BT-7274 | calm 0.75, intensity 0.45 |
| Fire Keeper | calm 0.6, melancholic 0.35, sad 0.05, intensity 0.6 |
| Asuna | happy 0.35, calm 0.35, intensity 0.65 |
| Ayre | calm 0.5, happy 0.2, melancholic 0.1, intensity 0.55 |

## MCP tools

`config\mcp.json` (git-ignored; start from [config/mcp.example.json](config/mcp.example.json)) lists MCP servers
in the usual `mcpServers` format. Give each a `risk` (read, write, outbound, destructive) and optionally per-tool
overrides; put tokens in `.env` and write `${NAME}` in the file. Settings → Tools shows the servers and reloads
them, and pings each one when opened (or with Validate): a server that doesn't answer is reconnected. A server
that is down only fails itself.

Web: the example config includes `web` (`uvx duckduckgo-mcp-server==0.7.0`): `search`, `fetch_content` (a page as
text) and `expand_link`. It refuses private and localhost URLs.

## Discord

The persona can be a Discord bot. Set it up once:

1. In the [developer portal](https://discord.com/developers/applications), create an application. Under Bot,
   copy the token into `.env` as `DISCORD_BOT_TOKEN=...` and turn on **Message Content Intent**.
2. Under OAuth2 → URL Generator, choose the scopes `bot` and `applications.commands` and the permissions
   Send Messages, Attach Files, Read Message History, Connect and Speak. Open the URL to invite the bot.
3. In `config\ah.toml`, under `[discord]`, set `owner_id` to your Discord user id (Settings → Advanced →
   Developer Mode, then right-click yourself → Copy User ID). Only the owner can DM the bot. `guild_ids` limits
   it to some servers and registers the slash commands there at once; global ones can take up to an hour.

Then, with ah-core running:

- **@mention** it in a channel and it replies. Attach audio or send a voice message and it hears it.
- **@mention + "summarize"** (or "resume"/"resumo") gets a summary of the last 50 messages as text plus a voice
  note in the persona's voice.
- **/join** brings it into your voice channel, and **/leave** sends it away. It also leaves when everyone else has.
  In a call it hears everyone. It answers when someone says its name, or when the person it just answered goes on
  within `followup_s`. While it's in a call, the desk mic is off and it hears you through Discord.
  It says hi when it joins (`greet_on_join`, `join_greeting`). When someone joins the call later, it greets
  them by their handle said the way it reads: `felipe.calderaro` → "felipe calderaro", `BigBoss_77` → "Big
  Boss". That's once per person per 10 minutes (`greet_newcomers`, `newcomer_greeting` with `{who}`). Each turn
  in a call tells her who is in it, so she knows who's there.
- **Answers from anyone**: right after she speaks, anyone in the call can reply to her without her name
  ("Que bom, e o que você pode fazer?"), within 8 s (`reply_window_s`). It has to be one of the first two turns
  after hers, sound like it's said to her ("you"/"você", or a question), and not name someone else in the call.
- **Greeting or messaging someone for you**, from anywhere (Telegram, desk, chat): "greet Ana on Discord for
  me", "tell Bruno in the call I'm late", "send Carla a message saying…". She finds the person by name, then
  says it in the voice call they're in (joining it if needed) or sends them a DM. It speaks for you, so she
  asks first.
- **Picture per persona**: put `avatar.png` (or `.jpg`) in `data\personas\<id>\` and the bot's picture
  changes with the persona. It's set per server where Discord allows it, otherwise the bot's global picture.
  Discord limits picture changes to a few an hour; a change that's refused is retried at the next switch.

**Greetings** (Settings → Behaviour → general, and → Integrations → discord): `boot_greeting` is spoken the first
time after ah-core starts, `return_greeting` when the avatar reconnects later, and `join_greeting` when it joins
a Discord call. Separate alternatives with `|` (one is picked at random); `{name}`, `{user}` and, for Discord,
`{channel}` are filled in. Empty means the persona says it in its own words.

On Discord, tools are read-only and its memory of you stays out of the prompt, because other people read the replies.

The bot's **nickname** in each server follows the active persona (on start and on every switch; it needs the
Change Nickname permission, which @everyone has by default). Its global username and avatar stay as set in the
developer portal: Discord allows only about two username changes an hour.

In calls, if replies stop, check `core.log` for `Discord speech ended ... dave_dropped=N`: a high N means py-cord
couldn't decrypt the call audio (DAVE), so the persona heard near-silence.

## Tests and benches

```bash
uv run pytest -q
```

About 210 regression tests, under 15 s, with no models, GPU, network or running app needed. A scripted fake
model stands in for the LLM, and data goes to a temporary folder (never your `data\` or `config\ah.toml`).
They cover:

- **API:** token auth, the separate webhook token, settings validation, avatar path safety, chat streaming.
- **Agent:** the run loop (approvals, commit gate, claimed actions, max steps), and untrusted channels (no
  owner tools, no memory, no traces).
- **Memory and self-improvement:** memory, reflection, self-tuning (propose, probe, compose, accept, roll back),
  and lessons.
- **Jobs:** scheduling, catch-up after the PC was off, webhook decisions, delegate roles.
- **Phone:** state and notify routing.
- **Voice decisions:** addressing, speaker-check bands, Smart Turn features, chunking and tags.
- **Channels:** Discord and Telegram logic.
- **Configuration:** config and secrets, personas, skills, model fit, the LLM client's stream parsing, game
  detection.

Not covered, since they need models, audio devices or accounts: the LiveKit voice session end to end,
Nemotron streaming, TTS synthesis, Discord voice, calendar sign-in, and the Tauri supervisor. `ah-bench loop`
and a real conversation check those.

```bash
uv run ah-bench tts --engines kokoro,pocket,cosyvoice
```

`ah-bench loop` measures end of speech → first audio through the room. It joins as the desk participant, so
close the avatar window (or the app) first; it reads the same `.env`.
