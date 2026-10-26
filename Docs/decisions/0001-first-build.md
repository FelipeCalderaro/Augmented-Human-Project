# ADR 0001: first build (Phase 0 + Phase 1 skeleton), findings and deviations

Date: 2026-10-07. Status: accepted for now; revisit in the refinement pass.

## What exists

- `ah-core` (Python 3.12, uv): config (`config/ayre.toml`, pydantic, `AH_<SECTION>__<KEY>` overrides), local API
  on 127.0.0.1:8766 with bearer auth, model manager (scan, GGUF metadata, fit, presets), llama-server router
  supervision, minimal `ah-agent` (persona, sessions in SQLite, streaming, prefill), LiveKit voice session
  (Silero VAD, placeholder Whisper STT, `AgentBridgeLLM`, `AyreTTS`), TTS engines (Kokoro, Pocket TTS,
  CosyVoice sidecar), clause chunker + normalizer, `ah-bench tts` and `ah-bench loop`.
- `ah-ui` (Tauri 2): avatar window (LiveKit room client, thinking-orbs avatar), settings window (Models, Chat,
  generic settings tabs), tray, hotkeys, supervisor of livekit-server and ah-core.
- `deploy/`: pinned versions, livekit.yaml, fetch-runtime.ps1, setup-cosyvoice.ps1.

## Verified (the spec's [VERIFY] items)

| Item | Result |
|---|---|
| LLM-07 router presets | Preset options (`parallel`, `kv-unified`, cache types, ctx) reach the child server. The router reads `presets.ini` **only at start**. Passing `--models-dir` alongside presets lists every model twice, so only presets are passed. |
| AG-09 slots | `id_slot` and `cache_prompt` pass through router mode: repeat turns show ~500 cached vs ~25 new prompt tokens. |
| AUD-04 (half) | WebView2 in Tauri published the microphone track without a permission prompt. Hidden-window behaviour not tested yet. |
| VP-06 | LiveKit Agents 1.8.5 defaults `turn_detection` to `inference.TurnDetector()` (LiveKit Cloud). It is always set explicitly; interruption mode is `vad`, not `adaptive`. |
| VP-07 | `AgentSession.start(room=...)` works in-process without a worker or job context. |
| TTS-11 | Not tested. |

## Deviations from the spec

1. **ah-core owns llama-server**, not ah-ui (6.20). Whoever rewrites `presets.ini` (MM-07) must restart the
   router. A Windows job object kills llama-server with ah-core.
2. **Secrets in `.env`** (git-ignored, `.env.example` committed) instead of Credential Manager: the API token
   and LiveKit key/secret are generated on first run by whichever of ah-ui or ah-core starts first, and read by
   both plus ah-bench, so ah-core can be started by hand. Process env overrides the file. llama-server still gets a
   per-launch API key from ah-core. The app adopts an ah-core that answers with the `.env` token, never a stray
   livekit-server (its keys can't be checked cheaply; the tray reports the port clash instead), and puts its
   children in a kill-on-close job object so stopping it never leaves a process holding a port.
3. **Avatar v1 is a thinking-orbs orb** (MIT, Jakub Antalik) instead of a three.js shader sphere, at Felipe's
   request. State mapping: idle→breathing, listening→listening, thinking→weaving, speaking→composing,
   working→working, approval→shaping (amber), muted→dim breathing, error→solving (red).
4. **CosyVoice** (Fun-CosyVoice3-0.5B) added as a third engine, GPU, Desk profile only, in its own Python 3.10
   venv as a sidecar on 127.0.0.1:8767 (it needs CUDA torch 2.3; TTS-01 keeps ah-core CPU-only). It does **not**
   support Portuguese: pt-BR replies fall back to `tts.fallback_engine`. KokoClone was not implemented.
5. **Placeholders**: LiveKit VAD endpointing instead of SmartTurnController (6.6); LiveKit VAD interruptions
   instead of InterruptController (6.13); no addressing gate (6.7). (Whisper is gone, see 2026-10-08 below.)
6. **MCP tools now, not in 15.3's "later"**, at Felipe's request: `config/mcp.json` (standard `mcpServers`,
   plus Ayre's `risk`/`tools`/`voice`/`timeout_s` keys), the official `mcp` SDK, and tool calling in the agent
   loop. Outbound and destructive tools are refused until the approval flows exist; voice gets read tools only,
   because a discarded preemptive run must not have changed anything (SPEC-05/BR-03 not built yet).
7. **UI in the Inkwright design system** (claude.ai/artifact/HwknCFVuLstpR86xUh6UJA): its tokens, both themes
   (`[ui] theme`), bundled Archivo and IBM Plex Mono, and its components ported to `ui/src/ds.tsx`.

## 2026-10-21: output language, webhooks, companion, Laya

- **English-only output**: `general.reply_language` (en-US) is every output on every channel. The prompt says so,
  and every voice line, phrase, greeting and voice note is synthesized in it. Only that language's Pocket model is
  loaded. `general.language` is now only what the user speaks (recognition). The reason: an English reply sent to
  the Portuguese voice came out garbled, and a cloned voice speaks one language well.
- **Webhooks**: `POST /webhook/<source>` with its own `WEBHOOK_TOKEN`. It runs on an untrusted `webhook` channel
  (read-only tools, no memory) that answers SKIP or a message, and the message is delivered by `notify`. Verified:
  a failed deploy was judged worth telling and a routine uptime ping was skipped; both tokens were checked.
- **notify routing**: Discord call (when the bot is in one), then the desk (at the PC), then Telegram, then a
  Discord DM.
- **Scheduled checks**: the existing scheduler covers "every day at 3 pm". Verified live: the model called
  `schedule(kind=daily, time=15:00)`, and the job is listed.
- **Companion**: openers at the desk when idle, with gaps, quiet hours and a random chance. The opener is added to
  the voice history so the reply continues it.
- **Laya (rejected)**: tested zero-shot as "was this said to the assistant?" on 60 utterances without the name
  (30 to the assistant, 30 not, English and Portuguese).
  - Accuracy was 52–57%: the yes-scores overlapped almost completely (0.20 vs 0.08 on average).
  - It cost about 300 ms on CPU and 600–800 MB per checkpoint.
  - Not wired in, and the package was removed. Fine-tuning on labelled turns would be the way to try again.

## 2026-10-19: CAP-01 to CAP-09 (all but model management)

**Agent (CAP-02, CAP-04)**
- *Tool registry and approvals* (`agent/tools.py`, `agent/core.py`):
  - Every built-in tool declares pydantic arguments, a risk (it can depend on the arguments) and channels.
  - MCP and built-in tools go through one approval step. Outbound and destructive calls pause the run with an
    `approval_request`, and denial is the default (timeout or unclear answer).
  - The hub no longer refuses those calls; the agent asks instead.
  - Discord channels stay read-only (DSC-06). Voice is no longer read-only: tools with side effects wait for the
    committed turn instead (SPEC-05, the `gate`).
- *AG-05 action-claim check*: a reply that claims an action no tool performed gets one correction round. This also
  catches the "I will join your Discord channel now" pattern.
- *Memory tools*: secret patterns are rejected.
- *Skills*: `SKILL.md` front matter is parsed as `key: value` lines, because strict YAML rejects colons in
  descriptions. The seven skills from 8.5 are included.
- *Compaction*: the summary becomes block [6].
  - Voice compacts past about 2.5k history tokens, not 60% of the context. Measured: llama-server's router took
    about 3 s before the first token at 14.7k prompt tokens.
  - There is no sliding window: dropping the oldest message each turn invalidated the whole cache.
- *Background tasks, scheduler, retention*: daily rollover is done by date-keyed sessions. `memory-tidy` is
  seeded weekly.

**Desk and phone (6.16, CAP-05)**
- Presence uses `GetLastInputInfo` plus the owner's last voice.
- `notify` speaks at the PC, else sends to Telegram, else queues.
- Telegram is our own Bot API client: owner-only, voice notes in and out, Yes/No approval buttons. Voice
  approvals go there when the user is away (APR-06).

**Calendar (CAP-06)**
- Google and Microsoft Graph adapters, with PKCE and a loopback redirect, and no SDKs.
- *Deviation*: the refresh token goes to `.env`, not Credential Manager (same as deviation 2).
- `find_free_slots` computes free time from the event list, so the free/busy scope isn't needed.

**Voice (CAP-01, CAP-08, CAP-09)**
- *Smart Turn v3.2*: plugged in as LiveKit's streaming turn detector, not manual mode. LiveKit keeps endpointing
  and preemptive generation (TURN-06), and requires the session VAD's min silence to be at least 0.25 s, so the
  STT keeps its own 96 ms VAD. The Whisper log-mel features are written in numpy and checked by behaviour: real
  speech scores about 0.01 mid-sentence and above 0.96 at sentence ends.
- *Speaker check*: Kaldi fbank in numpy plus WeSpeaker ResNet34-LM, with enrollment through the desk mic.
  - Measured: same voice 0.84–0.88, a different voice of the same gender 0.57, opposite gender about 0.
  - Short commands score low (0.49 on 0.8 s, 0.67 on 1.5 s), so "owner" starts at the threshold, "other" sits
    0.25 below it, and uncertain segments are re-checked on the whole segment (SPK-02).
- *Addressing gate*: `on_user_turn_completed` raises StopResponse for turns not meant for the persona (ADDR-04).
  - *Wake word*: matched on the transcript, not with openWakeWord (CAP-08 deviation; no model to train).
  - The preemptive reply for an unaddressed-looking turn waits for the gate (SPEC-07).
- *Barge-in*: LiveKit's automatic interruptions are off. LiveKit interrupts the current speech *before* calling
  `on_user_turn_completed`, so its own barge-in would let the TV cut the persona off. Our controller interrupts on
  sustained owner speech (after the verdict, when enrolled), never on backchannels, and at once on a stop word.
- *Spoken approvals*: LiveKit drops user turns while an uninterruptible reply is open. So the reply asking the
  question ends, and the run resumes as a new `say()` after the answer, with our own 20 s timeout.
- *Phrase cache*: "Yes?" and the approval prompts, kept on disk.
- *ACK*: injected into the reply text instead of being pre-rendered (ACK-03 not met).
- *Echo test*: plays a chirp through the persona's track and measures the desk mic. It's an approximation of
  AEC-01; the true ERLE needs the signal before cancellation.

**Bugs found on the way**
- *A closed run kept its session lock*: an abandoned `agent.run()` generator, paused between events, held the
  lock, and the next turn waited forever. All consumers now close it (`aclosing`).
- *LM Studio prefill*: LM Studio doesn't abort cancelled requests, so a prefill per interim transcript queued
  behind each other and stalled replies. No prefill on LM Studio.
- *Stalls*: the LLM client now has a read timeout (15 s on voice) instead of aiohttp's 5 minutes.
- *Watchdog*: the supervisor killed ah-core after a single slow `/health` check. It now waits for three misses or
  an exited process, and logs every miss and restart to `supervisor.log`. ah-core also writes its own `core.log`.
- *Greeting*: the cooldown is stored on disk, so a restart doesn't greet again.
- *Autostart*: only the installed build registers itself; it had registered `target\debug`.

**Avatar (CAP-03)**
- The VRM renderer (`ui/src/vrm.ts`, three 0.186.1 + @pixiv/three-vrm 3.5.5) implements AVT-03. Rendering was
  checked with `models\avatars\Ayre_r.vrm`.
- The 2D mesh R&D track (Phase 7) is not started.

**Measured** (isolated test stack, own llama-server, a second ah-core and the live app on the same PC):
- `ah-bench loop`: median 1.52 s end of speech to first audio. Both named turns and the in-window turns were
  answered, and a line without the name after the window closed was not.
- Turn commit about 100 ms after the final transcript.

**Not verified live**: Telegram and calendar (they need your token and OAuth app), barge-in with real speakers,
and a spoken approval through LiveKit (covered by unit tests through the bridge).

## 2026-10-13: Discord, web tools, MCP validation

- **Discord** (`ah/channels/discord_bot.py`, py-cord 2.8.1 + davey for DAVE E2EE) runs inside ah-core when
  `DISCORD_BOT_TOKEN` is set. Text runs on channel `discord` and calls on `discord_voice`, each with its own
  rules file. Both get read-only tools only (DSC-06), and the memory block is left out of their system prompt.
  The reason is that other people read the replies, and a guest could ask a web tool to carry that memory elsewhere.
- **py-cord voice receive is broken upstream** (#3139). It applies DAVE decryption to the decoded PCM instead of
  the Opus frame. We monkeypatch `PacketDecoder._decode_packet` to decrypt first, then decode. Its base `Sink`
  also lacks the `is_opus`, `walk_children` and `__sink_listeners__` members the receive path calls. Remove the
  patch once #3139 is fixed.
- **Call turns**: Discord sends no packets during silence, so a speaker's turn ends after `end_of_speech_ms`
  without packets. Each turn is transcribed whole with the same Nemotron engine. Addressing works like this: the
  persona's name or one of its aliases counts anywhere in the turn, and so does a follow-up from the same person
  within `followup_s`. That is a heuristic with a known false positive ("I told Ayre…").
- **Call audio**: replies stream sentence by sentence. The reply waits up to 3 s for a pause so the persona
  doesn't talk over anyone. Between sentences the player gets silence frames, which keeps its clock steady.
- **Desk mic**: `VoiceSession.set_mic(discord=True)` turns the LiveKit input off while the persona is in a call,
  and the greeting is skipped. Mute and Discord are separate flags, and a room rejoin reapplies both.
- **Web tools**: `duckduckgo-mcp-server==0.7.0` provides search and fetch_content over httpx, and refuses private
  URLs. `mcp-server-fetch` was dropped. It runs Node's readability through `npm install` on first use, so its npm
  output corrupted the stdio JSON-RPC stream, and each page took about 23 s.
- **MCP validation**: `McpHub.validate()` sends a `ping` to each connected server and restarts any server that
  doesn't answer or had failed. It backs `POST /api/mcp/validate` and runs when the Tools tab opens.
- Verified: the bot logs in, the Message Content intent is accepted, and `/join` and `/leave` are registered.
  Web search and fetch_content work live, and the unit tests pass. **Not verified live**: a mention reply, or
  receiving and speaking in a call. Both need a person in Discord and a running LLM.

## 2026-10-08 (later): language, greeting, intonation, CPU, LM Studio

- **Language**: `general.language` (default `en-US`; `pt-BR`; `auto`). A fixed language locks recognition to it,
  sets the reply voice, and adds "always reply in …" to the prompt. Settings → Behaviour → Language, applied live.
- **Greeting**: when the desk joins, the persona welcomes the user back in its own words (LLM, background slot,
  not stored in history; fixed variants if the LLM takes over 4 s). At most every `greeting_cooldown_s` (120 s).
- **Intonation**: Pocket TTS speaks each chunk as a whole utterance (capitalized, closed with a full stop), so
  CHK-01's clause-sized first chunk fell like a sentence end mid-sentence. Default is now sentence-sized chunks
  (`tts.split_clauses = false`); a sentence breaks at a clause only past 20 words. Cost: ~0.1-0.2 s more to first
  audio on long first sentences. Also: interruptions need 500 ms of speech and one transcribed word, and resume
  if nothing follows (`bargein`), since there's no speaker check yet to reject echo.
- **CPU** (`ah-bench loop`, 4 turns, test stack): llama-server ran `-t -1 --poll 50` (every core, busy-wait);
  now `threads 2, poll 0` (`llm.cpu_threads`, `llm.poll`). Pocket used 4 cores at 2 torch threads for the same
  speed as 1 thread at 1.9 (it generates and decodes in parallel); now 1 per worker. Native libraries capped at 2
  threads (OMP/OpenBLAS/MKL). Result: ah-core peak 4.5 → 2.6 cores while talking, idle 0.19 → 0.02.
- **LM Studio**: `llm.backend = lmstudio` uses a running LM Studio (0.4+ REST API for list/load, OpenAI endpoint
  for chat, `reasoning_effort: none` for voice, 1-token prefill). Token in `.env` as `LMSTUDIO_API_KEY`. Switchable
  live in Settings → Models → Runtime; a failed switch leaves the old backend serving. It never unloads models it
  didn't load.
- **Bug fixed**: SQLite held its write lock after a cancelled run (implicit transaction opened by the first write),
  so any other writer got "database is locked". Now autocommit with an explicit transaction for the message pair.
- **LiveKit room**: kept open while only the agent is in it (it was closed every 5 minutes).

## 2026-10-08: generic personas

The system is no longer Ayre; Ayre is one persona. A persona (`data/personas/<id>/persona.toml` + `SOUL.md`)
holds the name, character, voice clip, stock fallback voices, ASR name aliases and avatar color; `[persona]
active` in `config/ah.toml` (renamed from `ayre.toml`, migrated automatically) picks it, and switching is hot:
prompt, voice and name correction change without a restart. History is per persona (`<persona>:<session>`;
earlier history was migrated to `ayre:`), memory about the user is shared. Generic system names: room `ah`,
participants `agent` and `desk`, protocol `ah.state` / `ah.events` / `ah.*` RPCs, app "Augmented Human".
The spec keeps Ayre as its worked example.

Also fixed that day:
- Black Settings window: an effect returned `scrollIntoView()`'s Promise (WebView2 returns one), which React
  treats as a broken cleanup and unmounts the tree. Effects now use block bodies, and an error boundary shows
  any render error instead of a blank window. `apply_hotkeys` is now async: a sync Tauri command runs on the
  main thread, and registering a global shortcut waits for it.
- MCP: each server runs in its own task. Entered from ah-core's main task, a failing server's anyio task group
  (a refused connection, a startup timeout) cancelled the whole ah-core startup.
- Pocket TTS clones from the trimmed ~10 s reference: the first 30 s of a 43 s clip made Portuguese run to the
  length limit. First audio now 106-160 ms.

## 2026-10-08: streaming ASR

Nemotron 3.5 ASR streaming 0.6B INT4 (onnx-community) through onnxruntime-genai's `StreamingProcessor`,
wrapped as `NemotronSTT` with its own Silero VAD gate and a 600 ms pre-roll; Whisper and faster-whisper removed.
Interim transcripts drive the LLM prefill (SPEC-01).

| What | Whisper small | Nemotron, 2 threads |
|---|---|---|
| Speech end → final transcript | ~3,900 ms | ~250 ms in the loop (~150 ms compute) |
| `ah-bench loop`, end of speech → first audio (median, 4 turns) | 4,770 ms | 1,273 ms |

The remaining ~700 ms is LLM first tokens plus TTS first audio. Language is guessed from the transcript
(pt-BR vs en-US marker words) for the reply voice, because the genai API doesn't expose the detected language.

Pocket TTS cloning: the library downloads its cloning weights from the gated `kyutai/pocket-tts` repo and
silently falls back to no-cloning weights without access; its own CLI fails the same way. One-time fix: accept
the terms on Hugging Face, `uv run hf auth login`, restart. The exported `.safetensors` state then loads with no
login. Settings shows which voice each language actually uses.

## Measurements

| What | Result | Target |
|---|---|---|
| Kokoro fp32, 2 threads, short line TTFA | ~600–840 ms, RTF ~0.44 | 200 ms, 0.3 |
| Kokoro fp32, 8 threads | ~270 ms, RTF ~0.19 | |
| Kokoro int8 | 3–4× slower than fp32 on this CPU (Ryzen 9 5950X) | |
| Pocket TTS, 2 threads | ~2.4× faster than real time | |
| CosyVoice3 on RTX 4090, fp16, eager | TTFA ~1.8–2.4 s, RTF ~1.4 | ~150 ms |
| Agent first token (Gemma 4 12B QAT, prefilled) | ~200 ms | 70 ms |
| `ah-bench loop`, end of speech → first audio | median 4.8 s (~3.9 s of it Whisper) | < 1.0 s |

CosyVoice is launch-bound on this machine: an eager fp16 linear costs ~70 µs per call (torch 2.3 and 2.11
alike), ~318 kernel calls per speech token. A CUDA graph replays 300 linears in 1.3 ms. Path to ~150 ms:
TensorRT for the flow decoder (`load_trt`, wheels already installed in the sidecar venv) and a CUDA-graph
decode step for the LLM.

## Known issues for the refinement pass

- ASR alias normalization (ASR-05) not done: "Hi Ayre" is transcribed "Hi, Air".
- A mid-sentence pause splits one utterance into two turns (no Smart Turn yet).
- Ctrl+Alt+Space (push-to-talk) is taken by another app on this PC; pick another in Settings → Hotkeys, which
  saves to `[hotkeys]` in ayre.toml and re-registers live, reporting combos owned by other apps.
- No voice reference clip yet (`models/voices/ayre.wav`, D-8); Pocket TTS cloning also needs the gated
  weights on Hugging Face (accept the terms, then `uvx hf auth login`). Until then Pocket uses its stock voice.
- Per-turn metrics record (9.3) is raw LiveKit metrics, not the joined record.
