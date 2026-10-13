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

**Start with Windows**: Settings → Appearance. Turn it on from the installed app: in `tauri dev` it would
register the dev build, which needs the dev server.

## Installer

```bash
powershell -File deploy\build-installer.ps1
```

This builds `ui\src-tauri\target\release\bundle\nsis\Augmented Human_<version>_x64-setup.exe` (~30 MB). It
fetches the pinned sidecars (livekit-server, uv) and builds the UI. The installer holds the app, the sidecars,
ah-core's source and `uv.lock`. It installs per user, under `%LOCALAPPDATA%`, with no admin prompt.

On first start, the app runs `uv sync` in `<install>\app` to create ah-core's Python environment. That needs
internet and takes a few minutes; output goes to `logs\setup.log`. Not in the installer, so set them up once in
`<install>\app`:

- **Models**: put them in `<install>\app\models`, or point `paths.models_root` in `config\ah.toml` at an existing
  folder. For the GGUF models, Hugging Face access is covered in
  [Docs/deploy/model-access.md](Docs/deploy/model-access.md).
- **LLM runtime**: use LM Studio (Settings → Models → Runtime), or run `deploy\fetch-runtime.ps1` there for llama.cpp.
- **MCP tools**: copy `config\mcp.example.json` to `config\mcp.json`. The bundled `uvx` runs the `web` server.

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

## Language and LLM runtime

Settings → Behaviour → Language: English (default), Português, or auto-detect. A fixed language makes recognition
more accurate and the persona always answers in it.

Settings → Models → Runtime: llama.cpp (ah-core runs `llama-server` with the GGUFs in `models\llm`) or LM Studio
(your running LM Studio server and its models). If LM Studio requires authentication, create a token in LM Studio
(Developer → Server Settings → Manage Tokens) and put `LMSTUDIO_API_KEY=...` in `.env`.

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
  It says hi when it joins (`greet_on_join`, `join_greeting`).

**Greetings** (Settings → Behaviour → general, and → Integrations → discord): `boot_greeting` is spoken the first
time after ah-core starts, `return_greeting` when the avatar reconnects later, and `join_greeting` when it joins
a Discord call. Separate alternatives with `|` (one is picked at random); `{name}`, `{user}` and, for Discord,
`{channel}` are filled in. Empty means the persona says it in its own words.

On Discord, tools are read-only and its memory of you stays out of the prompt, because other people read the replies.

## Tests and benches

```bash
uv run pytest -q
```

```bash
uv run ah-bench tts --engines kokoro,pocket,cosyvoice
```

`ah-bench loop` measures end of speech → first audio through the room. It joins as the desk participant, so
close the avatar window (or the app) first; it reads the same `.env`.
