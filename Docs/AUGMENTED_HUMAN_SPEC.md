# Augmented Human: System Specification

| | |
|---|---|
| Version | 3.0 (implementation spec) |
| Date | 7 Oct 2026 |
| Owner | Felipe Calderaro |
| Changes from 1.0 | Hermes Agent removed: the agent core is our own code. LM Studio removed: llama.cpp's `llama-server` runs directly in router mode. Pipecat adopted for the real-time voice pipeline only. Models are downloaded, stored in a folder and selected from the avatar UI. The Tauri UI app now also supervises the other processes. **2.1:** end-to-end streaming contract (4.5); incremental LLM prefill while Felipe is still talking and speculative replies during the endpointing pause (6.9.10). **3.0:** self-hosted LiveKit replaces Pipecat for the voice session and enables Discord group voice; Gemma 4 12B is the default single model, confirmed by a bake-off; TTS bake-off between Pocket TTS and Kokoro/KokoClone; packaging as Tauri sidecars. |
| Inputs | "Augmented Human Project: Goal" (7 Oct 2026), "Augmented Human Blueprint" v0.3 + update of 29 Sep 2026, current LiveKit, Pipecat, Agno, llama.cpp, Gemma 4, Spark-X2.5, Kokoro/KokoClone and Pocket TTS documentation |
| Target | Windows 11, RTX 4090 (24 GB), 32 GB RAM, repo at `F:\Augmented_Human_Project` |
| Status | Ready to implement. Items tagged **[VERIFY]** must be confirmed by measurement or against the pinned dependency version during Phase 0–1, and this spec updated with the result. |

**How to read this.** The words MUST, SHOULD and MAY are used in the RFC 2119 sense. Every requirement has an ID (for example `TURN-03`) so tests, commits and issues can reference it. Section 13 orders the work into phases; each phase ends with acceptance criteria that point back to requirement IDs. An implementing agent (Claude Code or similar) should work phase by phase and never start a phase before the previous one's acceptance tests pass.

---

## 1. What we are building

A fully local, always-listening personal agent that runs on Felipe's Windows PC. It talks by voice in a cloned character voice with sub-second response latency, keeps one persistent personality and memory across every channel, shows a face on screen, and can act: reach Felipe on his phone, manage his calendar, take part in Discord, and carry out multi-step personal tasks end to end ("Claude Code for personal stuff").

The character is **Ayre** (Armored Core VI). The agent's name, persona file and voice are all Ayre.

### 1.1 Capabilities in scope

| ID | Capability | Definition of done |
|---|---|---|
| CAP-01 | Voice conversation | Always listening; replies in the cloned voice; median end-of-speech to first audio < 1.0 s |
| CAP-02 | Personality | Stays in character as Ayre on desktop voice, phone and Discord, using one shared memory |
| CAP-03 | Visualization | Audio-reactive sphere first; VRM model second; 2D mesh avatar as an R&D track |
| CAP-04 | Skills and multi-step tasks | Executes personal tasks end to end with tools, skills, background tasks and approvals |
| CAP-05 | Reach Felipe on his phone | Two-way chat, alerts and voice notes while he is away from the PC |
| CAP-06 | Calendar | Create, read, update, delete events, with confirmation for destructive or outbound changes |
| CAP-07 | Discord | Reads and replies in text; joins voice channels and holds group conversations with Felipe and his friends |
| CAP-08 | Wake word | Optional trigger phrase; off by default |
| CAP-09 | Echo cancellation | Ayre never hears and answers herself when using speakers, no headset needed |
| CAP-10 | Model management | Felipe downloads LLMs into a folder and picks which one each profile uses, from the same UI that shows the avatar |

### 1.2 Non-goals for v1

Cloud LLMs (the goal says no cloud model for now; Section 15 keeps a documented path for later). Third-party agent platforms or agent frameworks (Hermes, OpenClaw, Agno): the agent core is our own code (Section 4.1). LiveKit is used only as self-hosted media and voice-session plumbing; no LiveKit Cloud services. Linux or macOS support. Multi-user households (one primary user, optional guests). A phone app (the phone channel is a messaging bot). Automating Felipe's personal Discord account (only a bot account is permitted; self-bots get banned). Live2D rigging by hand.

---

## 2. Constraints

Every design decision MUST pass these constraints, and when two conflict, the one higher in the list wins.

| ID | Constraint | Testable form |
|---|---|---|
| C-1 | **Local first.** Models, voice and agent run on Felipe's PC. | No network calls to model or speech APIs during normal operation (verified by firewall log in Phase 4). Outbound traffic is limited to integrations (Telegram, Discord, calendar APIs) and model downloads Felipe starts from the UI. |
| C-2 | **Windows native.** | Every runtime process runs natively on Windows 11. WSL, Docker or Colab MAY be used for one-off offline jobs (model export, wake-word training) but never at runtime. |
| C-3 | **Consumer GPU with room to game.** | In Game profile the whole system uses ≤ 10 GB VRAM and ≤ 6 GB RAM, leaving ≥ 14 GB VRAM and ≥ 20 GB RAM to games. |
| C-4 | **Prefer CPU** wherever CPU costs no speed. | ASR, VAD, turn detection, speaker check and TTS run on CPU. Only the LLM and the avatar renderer touch the GPU. |
| C-5 | **Latency is paramount.** | Median "user stops talking → first audio" < 1000 ms; p90 < 1400 ms (Section 9). |
| C-6 | **Lowest possible turn-detection latency.** | Median "last voiced frame → turn committed" ≤ 250 ms with a false-endpoint rate ≤ 5% (Section 6.6). |
| C-7 | **Smallest footprint** that still meets the above. | Each component has a budget in Section 5; exceeding it is a bug. |
| C-8 | **Few third-party dependencies.** | Every runtime dependency is listed with its reason in Section 11.2. A new one is added only when writing it ourselves would exceed ~300 lines or would mean implementing a security-critical protocol (Discord's DAVE encryption, WebRTC). |

---

## 3. Open decisions and inconsistencies

These need an answer from Felipe. The spec states the default it assumes so work is never blocked; changing a default is a config change, not a redesign.

| # | Question | Default assumed | Where it matters |
|---|---|---|---|
| D-1 | The Goal doc says the main character is **Ayre**, but its capability table still says "stays in character as **Tanya**". | Ayre (the newer edit). Fix the stale table row. | Persona, voice, avatar |
| D-2 | Language: English only, or Portuguese too? | Both. ASR auto-detects `pt-BR`/`en-US`; Ayre replies in the language Felipe used. Pocket TTS loads weights per language, so "both" costs a second TTS instance (about +0.6 GB RAM). | ASR, TTS, chunker, approval grammar |
| D-3 | Calendar provider: Google or Outlook? | Google Calendar behind a provider-neutral tool module; Microsoft Graph as the second adapter. | Phase 3 |
| D-4 | Phone channel: Telegram, WhatsApp or Signal? | Telegram (free bot API, fully scriptable, voice notes). | Phase 3 |
| D-5 | System RAM. | 32 GB (from the 29 Sep update). This is what forces the Game profile onto a small model. | Section 5 |
| D-6 | Primary model. | Gemma 4 12B as one model for both profiles, optional Qwen3.5-9B worker in Desk profile; confirmed or replaced by the bake-off (6.14.1). | Sections 5, 6.14 |
| D-7 | Git repository. | Private GitHub repo `augmented-human`, cloned to `F:\Augmented_Human_Project`. | Phase 0 |
| D-8 | Source of the voice reference clip. | A clean 10–30 s clip supplied by Felipe. The reference and anything generated from it stay on the PC for personal use and are never published or shared. | Section 6.12 |
| D-9 | TTS engine: Pocket TTS or KokoClone? | Decided by the bake-off (TTS-12); Pocket TTS until then. | Section 6.12 |
| D-10 | Discord group voice: which friends may address Ayre, and may she ever speak unprompted in a group? | Allowlist set in the UI; never unprompted. | Section 6.19 |

---

## 4. Architecture

### 4.1 Framework and runtime decision

Revised in v3.0, reversing v2's rejection of LiveKit. Two requirements changed the answer: Ayre must join Discord voice channels and hold one conversation with Felipe and his friends together, and the Tauri frontend benefits from ready-made voice components. Both fit LiveKit's room model, where many participants and the agent share one session, better than Pipecat's one-pipeline-per-stream model.

| | **Pipecat** | **LiveKit Agents** (self-hosted) |
|---|---|---|
| Media model | One pipeline per audio stream | Rooms with many participants, each with its own tracks; the agent is one participant |
| Felipe at the desk + friends on Discord in one conversation | Custom routing between separate pipelines | The Discord bridge publishes each Discord speaker as a room participant; desk user, friends and Ayre share one room |
| Frontend | Client SDK with the RTVI protocol | `livekit-client` plus React components: agent state, audio visualizers, transcriptions synchronized with audio, participant lists |
| Speculative replies | Custom code (v2.1) | Preemptive generation built in and on by default, optionally with preemptive TTS |
| Turn detection | Smart Turn built in | Multilingual transcript-based turn detector (Portuguese included, ~400 MB RAM, ~25 ms, LiveKit Model License), or manual mode driven by our own Smart Turn controller |
| Extra process | None (peer-to-peer WebRTC) | `livekit-server`: one Go binary with a Windows build, run as a sidecar on loopback |
| Prior art close to this project | — | opal: Tauri + three.js companion with a LiveKit-based Discord voice bridge |

Decisions:

1. **Media and voice session: LiveKit**, self-hosted. `livekit-server` runs as a sidecar bound to 127.0.0.1 with one room, `ayre`. No LiveKit Cloud services are used (no LiveKit Inference, no cloud noise-cancellation plugins), so C-1 holds.
2. **Voice session: LiveKit Agents `AgentSession`** inside `ah-core`, with local plugins only: Silero VAD, our Nemotron STT plugin, our Smart Turn controller in manual turn mode (LiveKit's multilingual detector as the Phase 1 A/B alternative), our TTS plugin.
3. **Brain: unchanged.** `ah-agent` stays our own code and serves every channel. LiveKit's LLM slot is filled by `AgentBridgeLLM`, a custom LLM plugin that streams from `ah-agent` (6.9.9); LiveKit's own tool loop is not used.
4. **Discord voice:** a py-cord bridge in `ah-core` joins the Discord channel and publishes each Discord speaker into room `ayre` (6.19).
5. **LLM runtime: unchanged**, llama.cpp's `llama-server` in router mode.
6. Agno stays rejected (brain-only framework, adds nothing to the voice path); Hermes stays removed; Pipecat is dropped.

### 4.2 One brain, LiveKit ears and mouth

```mermaid
flowchart LR
  subgraph UI["ah-ui (Tauri 2 + WebView2)"]
    mic([Mic]) --> lkc[livekit-client<br/>Chromium AEC/NS]
    lkc --> spk([Speakers])
    av[Avatar + LiveKit components]
    mm[Settings + model manager]
  end
  subgraph LK["livekit-server (loopback)"]
    room((room 'ayre'))
  end
  lkc <-- "WebRTC audio, attributes, text streams, RPC" --> room
  subgraph CORE["ah-core (Python 3.12)"]
    sess["AgentSession:<br/>Silero VAD · Nemotron STT · Smart Turn controller<br/>AgentBridgeLLM · TTS engine"]
    agent["ah-agent:<br/>loop, sessions, memory, skills,<br/>tools, approvals, scheduler"]
    dbr["Discord bridge (py-cord)"]
    other["Telegram · model manager · API"]
  end
  room <--> sess
  sess <--> agent
  agent <--> other
  dbr <-- "one participant per Discord speaker" --> room
  dbr <--> dvc["Discord voice channel<br/>(Felipe's friends)"]
  agent <-- "OpenAI-compatible, streaming" --> llm[(llama-server router)]
  mm <--> other
```

### 4.3 Processes

| Process | Runtime | Responsibility |
|---|---|---|
| `ah-ui` | Tauri 2 (Rust) + WebView2 + three.js + `livekit-client` | Avatar window, settings window, tray, global hotkeys; desk mic and speakers as a room participant; supervisor of the other three processes (6.20). |
| `livekit-server` | Official LiveKit server Windows build, sidecar | Local SFU for room `ayre`: routes audio, participant attributes, text streams and RPC between the UI, the agent and the Discord bridge. |
| `ah-core` | Python 3.12, frozen for distribution (4.6) | Voice session, `ah-agent`, tools, scheduler, Telegram, Discord bot and voice bridge, model manager, game detection, local API, metrics. |
| `llama-server` | Official llama.cpp Windows CUDA build, router mode | Serves the models over an OpenAI-compatible API; loads and unloads them on request. |

### 4.4 Ports (all bound to 127.0.0.1)

| Port | Owner | Protocol | Purpose |
|---|---|---|---|
| 7880 | `livekit-server` | HTTP/WebSocket | Room signaling and server API |
| 7881 | `livekit-server` | TCP | WebRTC over TCP fallback |
| 7882 | `livekit-server` | UDP | WebRTC media, single multiplexed port **[VERIFY]** in the server config |
| 8080 | `llama-server` | HTTP, OpenAI-compatible + router `/models` API | Chat completions; model load/unload |
| 8766 | `ah-core` | HTTP (REST + SSE) | UI API (Section 7.2), LiveKit token minting, `/health`, `/metrics` |

Outbound connections only: Telegram, Discord (gateway and voice), calendar APIs, and model downloads Felipe starts.

### 4.5 End-to-end streaming contract

Every stage consumes its input as it arrives and passes output to the next stage the moment it has a usable unit. No stage waits for the end of its input. Two stages go further and start before their input is final: the LLM (prefilling Felipe's words while he is still talking, then generating speculatively during the endpointing pause) and TTS (synthesizing that speculative reply, held back until the turn is confirmed).

```text
mic ─20 ms─▶ WebRTC ─20 ms─▶ ASR ─words every 160 ms─▶ prefill (LLM KV cache warms while he talks)
                              │
                              └─pause─▶ turn detection ─commit─┐
                              └─pause─▶ preemptive reply ──────┤ (starts before commit)
                                                               ▼
LLM ─token by token─▶ clause chunker ─first 3–8 words─▶ TTS ─audio frames─▶ preemptive hold ─20 ms─▶ WebRTC ─▶ speakers
```

| Stage | Consumes | Emits | Emits when | Hold it may add |
|---|---|---|---|---|
| Mic → WebRTC (UI) | 10 ms capture buffers | 20 ms Opus packets | every packet | 20 ms |
| WebRTC → LiveKit SFU → agent | Opus packets | 20 ms PCM frames | every frame | 20 ms |
| Speaker check | PCM frames | verdict | after 800 ms of speech, in parallel; never blocks frames | 0 |
| ASR | PCM frames | appended words | every ASR chunk (160 ms) | 160 ms + compute |
| Incremental prefill | transcript growth | warm KV cache in slot 0 | every new word, rate-capped | 0 (off the critical path) |
| Turn detection | VAD pauses | commit | tier 1 at 96 ms of silence, tier 2 at 192 ms | inherent |
| Preemptive generation (LiveKit) | final transcript before the turn is confirmed | a full reply, audio held | at the first silent VAD window (ASR-09) | 0 (overlaps the wait) |
| LLM decode | prompt | text deltas | every token | 0 |
| Clause chunker | tokens | text chunks | first chunk: clause mark after ≥ 3 words, or 8 words; later: sentence or clause | ≈ 6–10 tokens |
| TTS | text chunk | audio frames | every generated frame; chunk N+1 synthesized while N plays | ≈ 200 ms to the first frame |
| Preemptive TTS hold (LiveKit) | audio frames | audio frames | immediately for confirmed turns; at confirmation for preemptive ones | 0 after confirmation |
| WebRTC → speakers | audio frames | sound | jitter buffer at minimum | ≤ 60 ms |

| ID | Requirement |
|---|---|
| STR-01 | No stage buffers to the end of its input. The conformance test (14.12) checks, for every stage and with inputs longer than one unit, that the first output is emitted before the input ends. It runs in CI on the replay fixtures. |
| STR-02 | No batching timers in the voice path: audio moves per frame, text per token, transcripts per ASR chunk. Any `sleep`, polling interval or batch size added to the voice path needs an ADR with a measurement that justifies it. |
| STR-03 | A slower downstream stage never makes an upstream stage wait: queues between stages grow within a turn instead (for example, LLM text queued ahead of TTS) and are cleared on cancel. |
| STR-04 | Every stage is cancellable mid-stream within 20 ms (barge-in, rejected speculation, mute, shutdown). |
| STR-05 | Stage latency is measured at the head (first output), not at completion, and recorded per turn (9.3). |
| STR-06 | The `llama-server` stream is read in raw chunks and parsed per SSE event, with no response compression and Nagle disabled on the socket. |

Streaming removes every avoidable wait. It does not remove three costs that set the floor: deciding that Felipe has finished (turn detection), the TTS model's first audio frame on CPU, and audio transport. The budget in 9.1 is built from those floors and is proven by measurement (9.4, 14.12), not assumed.

### 4.6 Packaging as Tauri sidecars

| Component | How it ships |
|---|---|
| `ah-ui` | The Tauri app itself, NSIS installer |
| `livekit-server.exe` | Tauri `externalBin` sidecar (target-triple file name), version pinned |
| `ah-core` | Python 3.12 frozen with PyInstaller in one-folder mode, shipped as a Tauri resource folder and started by path. One-file mode is avoided: it unpacks on every start and triggers antivirus false positives. |
| `llama-server` + CUDA libraries | Not bundled. Downloaded on first run into `runtime\llama\` by the same verified downloader as models (6.15), because the CUDA build is several hundred MB and is upgraded independently. |
| Models | Not bundled, except the tiny ones (Silero VAD, Smart Turn: about 10 MB). Everything else comes through the model manager. |

| ID | Requirement |
|---|---|
| PKG-01 | One installer. The first run downloads the llama.cpp runtime and the default models with progress and checksum verification in the UI. |
| PKG-02 | Every executable is code-signed, which reduces SmartScreen and antivirus false positives on PyInstaller output. |
| PKG-03 | Sidecar and runtime versions are pinned in `deploy/versions.toml` and shown in Settings → About. |
| PKG-04 | The app updates through the Tauri updater; runtime and model updates go through the model manager and never happen silently. |
| PKG-05 | Installer size is measured in Phase 0. PyTorch (needed by Pocket TTS and KokoClone) is the largest single item; a build with only ONNX engines (Kokoro) leaves it out. |

---

## 5. Resource profiles and budgets

The system runs in one of two profiles. `ah-core` switches between them automatically (6.20); Felipe can also switch by hotkey, in the UI, or by asking Ayre. Models are chosen in the model manager (6.15) and by the bake-off in 6.14.1.

| Profile | When | Default models | VRAM (whole system) | RAM (whole system) |
|---|---|---|---|---|
| **Desk** | No game running | Primary: Gemma 4 12B (QAT Q4_0). Optional worker for delegated tool-heavy tasks: Qwen3.5-9B Q4_K_M | ≤ 22 GB | ≤ 7 GB |
| **Game** | A game is detected | Primary only (worker unloaded) | ≤ 10 GB | ≤ 7 GB |

The default is one primary model that fits the Game budget, so a game starting never forces Ayre's conversational model to reload; at most the optional worker is unloaded. Persona and memory live in `ah-agent`, so swapping models never changes who Ayre is.

### 5.1 Per-component budget

| Component | Device | VRAM | RAM | CPU while active | CPU idle |
|---|---|---|---|---|---|
| Primary LLM (Gemma 4 12B, 24k context) | GPU | ~8–9 GB **[VERIFY]** | ~1 GB | low | ~0 |
| Worker LLM (optional, Desk only) | GPU | ~7–8 GB | ~1 GB | low | ~0 |
| `livekit-server` | CPU | 0 | ≤ 100 MB | low | ~0 |
| Silero VAD | CPU | 0 | < 50 MB | < 2% of one core | < 2% of one core |
| Speaker check | CPU | 0 | < 100 MB | one inference per segment | 0 |
| Streaming ASR (int4 ONNX, shared by all participants) | CPU | 0 | ≤ 1 GB | 1–2 cores per active speaker, max 3 speakers | 0 |
| Smart Turn v3.2 (int8 ONNX) | CPU | 0 | < 50 MB | ~12 ms per check | 0 |
| LiveKit multilingual turn detector (only if it wins the A/B) | CPU | 0 | ~400 MB | ~25 ms per check | 0 |
| TTS: Pocket TTS per language, or Kokoro | CPU | 0 | ≤ 600 MB | ≤ 2 cores while speaking | 0 |
| `ah-core` rest (agent, channels, API, LiveKit SDK, py-cord) | CPU | 0 | ≤ 500 MB | mostly idle | ~0 |
| `ah-ui` (Tauri + WebView2 processes) | GPU/CPU | ≤ 150 MB | ≤ 350 MB | negligible | ≤ 1% GPU at 30 fps idle |

ONNX `intra_op_num_threads` MUST be capped (ASR 2, Smart Turn 1, speaker check 1, VAD 1) and PyTorch in the TTS engine MUST be capped at 2 threads, so the voice stack never takes more than 2–3 cores away from a game.

---

## 6. Component specifications

Each component lists its job, the chosen implementation, its interfaces and its requirements. LiveKit Agents class and option names come from the LiveKit Agents 1.x documentation; **[VERIFY]** each against the pinned version in Phase 0 and record the mapping in `docs/decisions/`.

### 6.1 Voice session (LiveKit Agents)

One room, `ayre`, on the local `livekit-server`. Participants: `felipe-desk` (the UI), `ayre` (the agent), and while a Discord voice session is active, one participant per Discord speaker (6.19).

Agent-side composition inside `ah-core`:

```text
RoomIO              audio in from the active speaker(s), Ayre's audio out to the room
vad                 silero.VAD (6.3)
stt                 NemotronSTT plugin, streaming, one decoder state per participant (6.5)
turn detection      turn_detection="manual" driven by SmartTurnController (6.6);
                    LiveKit MultilingualModel as the Phase 1 A/B alternative
on_user_turn_completed   AddressingGate (6.7): StopResponse for unaddressed turns
llm                 AgentBridgeLLM → ah-agent (6.9.9)
tts                 AyreTTS plugin: Pocket TTS or Kokoro engine, ClauseTokenizer (6.10–6.12)
preemption          preemptive generation + preemptive TTS, plus incremental prefill (6.9.10)
interruptions       InterruptController calling session.interrupt() (6.13)
```

| ID | Requirement |
|---|---|
| VP-01 | `livekit-agents`, `livekit` (rtc), the Silero plugin and `livekit-server` are pinned to exact versions; upgrades happen in a branch and must pass the replay, latency and conformance suites (Section 14). |
| VP-02 | Only `src/ah/voice/` imports LiveKit. `ah-agent`, tools and the other channels never do. |
| VP-03 | The conversation history of record lives in `ah-agent`. LiveKit's chat context is used only for turn management and to read what was actually spoken after an interruption. |
| VP-04 | The session lives as long as `ah-core`; the UI reconnecting never restarts it. If `livekit-server` restarts, `ah-core` rejoins within 2 s. |
| VP-05 | Headset mode with no UI audio uses LiveKit Agents' console mode (local mic and speakers). **[VERIFY]** on Windows. |
| VP-06 | No LiveKit Cloud features: no `inference.*` model providers and no cloud noise-cancellation plugins. A CI check asserts the installed LiveKit packages and that no outbound connection happens during a voice turn. |
| VP-07 | The agent job runs in-process with the thread job executor and is dispatched explicitly to room `ayre`, so the voice session, `ah-agent` and the channels share one process. **[VERIFY]** the executor option on the pinned version; fallback: process executor with a local IPC bridge to `ah-agent`. |

### 6.2 Audio I/O and echo cancellation (CAP-09)

The desk microphone and speakers belong to the UI. `livekit-client` publishes the mic with `echoCancellation: true`, `noiseSuppression: true`, `autoGainControl: false`, and plays Ayre's audio track in the same page, so Chromium's echo canceller has the far-end reference it needs. No echo-cancellation code lives in `ah-core`.

| ID | Requirement |
|---|---|
| AUD-01 | The agent receives 48 kHz Opus-decoded audio from LiveKit and resamples once to 16 kHz for VAD, STT and Smart Turn; TTS output (24 kHz) is resampled by LiveKit's audio source. |
| AUD-02 | Input and output devices are chosen in the UI, remembered, and re-selected after a device change within 2 s. |
| AUD-03 | **[VERIFY]** The UI → SFU → agent path adds ≤ 30 ms per direction on loopback, measured by `ah-bench latency` (9.4). |
| AUD-04 | **[VERIFY]** Tauri grants microphone access to its own origin without a prompt, and capture and playback continue while the avatar window is hidden (Game profile). If hiding stops audio, the window is shrunk to 1×1 px and made click-through instead. |
| AUD-05 | Audio moves in 20 ms frames end to end; the TTS plugin pushes each frame as it is generated; the UI sets the receiver's jitter-buffer target to its minimum. **[VERIFY]** `livekit-client` exposes the receiver for this. |
| AUD-06 | Group mode: when Felipe himself is in the Discord voice channel with Ayre, the desk mic is muted automatically, because the desk mic would otherwise pick up his friends from the speakers and feed them in twice. |
| AEC-01 | Echo return loss enhancement ≥ 25 dB on the calibration test (`ah-bench aec` plays a chirp through Ayre's output and measures what reaches the agent). |
| AEC-02 | Ayre never self-triggers a turn across a 30-minute scripted test with speakers at normal volume. |
| AEC-03 | Self-trigger guard: while Ayre is speaking, interruption needs an `owner` speaker verdict and sustained speech (6.13), so residual echo of her voice cannot cut her off. |
| AEC-04 | Speaker enrollment (6.4) records through this same path, so enrollment and live audio match. |

### 6.3 Voice activity detection

**Implementation.** LiveKit's Silero VAD plugin (ONNX, CPU, one thread).

| ID | Requirement |
|---|---|
| VAD-01 | `min_speech_duration` 0.1 s, `min_silence_duration` 0.096 s (feeds tier 1 of 6.6), `activation_threshold` 0.6, `prefix_padding_duration` 0.3 s. All tuned on Felipe's recordings. |
| VAD-02 | No speech audio is lost at turn start: VAD prefix padding and the ASR's own 300 ms pre-roll (ASR-02). |
| VAD-03 | VAD costs < 2% of one core per active participant. ASR decoding, speaker check and Smart Turn run only around speech. |

### 6.4 Speaker check

Makes Ayre respond to Felipe's voice and ignore the TV, game audio and other people, unless they address her by name and guests are allowed.

**Implementation.** A small speaker-embedding model (3D-Speaker or WeSpeaker family, ONNX) run with onnxruntime on CPU; 80-dim fbank features computed in numpy and validated against the reference implementation's output; pick the smallest model that meets SPK-03. Cosine similarity against an enrolled centroid. It runs on the desk participant's audio (the same frames the STT receives) and hands its verdict to the turn, interruption and addressing logic. Discord participants don't need it: their identity comes from their Discord user id (6.19).

| ID | Requirement |
|---|---|
| SPK-01 | Enrollment (Audio tab in the UI, or `ah-core enroll`) records 10 prompted phrases (at least 60 s total, both languages if D-2 is "both"), stores the mean embedding and the per-phrase spread in `data/voiceprint.npz`. |
| SPK-02 | Verification runs on the first 800 ms of each speech segment (or the whole segment if shorter) in parallel with ASR, and re-runs at 2 s for segments that started ambiguous. |
| SPK-03 | Equal error rate ≤ 3% on a held-out set of Felipe vs TV/podcast audio vs Ayre's own TTS output. |
| SPK-04 | Result is one of `owner`, `other`, `uncertain`. The addressing policy (6.7) decides what to do with it; the speaker check itself never drops audio. |
| SPK-05 | `uncertain` is treated as `owner` inside an active conversation window and as `other` outside it. |

### 6.5 Streaming speech recognition

**Implementation.** NVIDIA Nemotron 3.5 ASR streaming 0.6B (cache-aware FastConformer-RNNT, 40 language-locales, language-ID prompt with optional auto-detect), INT4 ONNX on CPU through ONNX Runtime, wrapped as a custom LiveKit STT plugin (`NemotronSTT`, streaming, interim and final transcripts). Hosted NVIDIA speech services are not used (C-1). The `onnx-community` INT4 export is optimized for 560 ms chunks; the latency budget needs 160 ms chunks or smaller.

| ID | Requirement |
|---|---|
| ASR-01 | Engine interface (framework-free, in `src/ah/speech/asr.py`): `start_segment(lang_hint)`, `push(pcm)`, `partial()`, `finalize()`, `reset()`, and `transcribe(pcm) -> Hypothesis` for whole clips. `Hypothesis` carries text, detected language, word timings if available and a confidence. `NemotronSTT` is a thin LiveKit `stt.STT` wrapper emitting interim and final speech events, with one decoder state per participant (desk and each Discord speaker) over one shared ONNX session. |
| ASR-02 | The service keeps a 300 ms pre-roll ring buffer and only decodes from VAD speech start until the turn is finalized, so the CPU is idle when nobody speaks. When the user turn stops, `finalize()` flushes the remaining audio plus right context. |
| ASR-03 | `t_asr_final - t_turn_commit` median ≤ 10 ms with speculative finalization (ASR-09), and ≤ 80 ms without it. **[VERIFY]** If the 560 ms export cannot meet this, re-export at a 160 ms (or 80 ms) chunk with NeMo's export tooling; the export is a one-off job and MAY run in WSL or Colab (C-2). |
| ASR-04 | Language: `auto`, `en-US` or `pt-BR`. In `auto`, the detected language travels with the transcript and Ayre answers in it. |
| ASR-05 | Name normalization: likely mis-hearings of "Ayre" (`Air`, `Ayr`, `Aire`, `Eyre`, `Ayer`, `Hair` at utterance start, and Portuguese spellings such as `Ér`) are mapped to "Ayre" in vocative position (utterance start or end, or after "hey"/"ei"/"oi"). The alias list lives in config and grows from misrecognitions logged in Phase 1. |
| ASR-06 | WER ≤ 8% on Felipe's 100-utterance test set in each configured language. |
| ASR-07 | One engine instance serves both the live pipeline and offline transcription (Telegram voice notes, 6.17); offline jobs never run while a voice turn is being decoded. |
| ASR-08 | Fallbacks: `nemotron-speech-streaming-en-0.6b` behind the same engine interface, and Moonshine (English, local ONNX) behind the same engine interface. |
| ASR-09 | Speculative finalization: at the first silent VAD window, the engine decodes the pending audio on a **copy** of the streaming state and returns a final transcript, while the live state is left untouched so decoding continues seamlessly if Felipe keeps talking. On commit, that transcript is used as-is if no new speech arrived, which takes ASR finalization off the critical path. |
| ASR-10 | Interim transcripts are emitted every ASR chunk as appended words. Cache-aware streaming RNNT output is expected to be append-only (**[VERIFY]**); if an earlier word is ever revised, the next prefill diverges earlier and the server recomputes from there, so correctness never depends on it. |

### 6.6 Turn detection (C-6)

The single most important latency stage. Silence alone is either too slow or too eager. LiveKit's own turn detector reads the transcript; Smart Turn reads the audio (intonation and rhythm) and is far smaller. The default is Smart Turn, run by our own controller in LiveKit's manual turn mode; LiveKit's multilingual model is the A/B alternative measured in Phase 1.

**Implementation.** `SmartTurnController`: the session runs with `turn_detection="manual"`; the controller watches the VAD and the speaker's audio, runs the Smart Turn v3.2 CPU model (ONNX int8, about 8 MB, Whisper-Tiny backbone, BSD-2, used standalone from `pipecat-ai/smart-turn`), and ends the turn with `session.commit_user_turn()` or drops it with `session.clear_user_turn()`. Input is the last 8 s of the current turn at 16 kHz, as Whisper log-mel features `[1, 80, 800]`; output is P(turn complete). About 12 ms per inference on CPU.

**Algorithm (tiered endpointing).** While in `USER_SPEAKING`:

1. When the VAD reports a pause (`min_silence_duration` = 96 ms), run Smart Turn on the whole turn. If P ≥ `tier1_threshold` (default 0.85), commit.
2. After a further `tier2_delay_ms` (default 96 ms, so 192 ms of silence), run it again (the audio now includes more trailing silence). If P ≥ `tier2_threshold` (default 0.5), commit.
3. Otherwise keep waiting. If speech resumes, return to `USER_SPEAKING` and discard the predictions (Smart Turn is re-run on the full turn at the next pause, never on the new piece alone).
4. If the pause reaches `max_silence_ms` (default 1200 ms), commit unconditionally.
5. A turn longer than 8 s is truncated from the front for Smart Turn only; ASR keeps the whole turn.

| ID | Requirement |
|---|---|
| TURN-01 | All thresholds and tier times are config values and are tuned on Felipe's recordings, not guessed. |
| TURN-02 | Median `t_turn_commit - t_speech_end` ≤ 250 ms across the 200-utterance tuning set. |
| TURN-03 | False-endpoint rate (committed while Felipe still had more to say, labelled by hand) ≤ 5%. |
| TURN-04 | Speculative start: a commit immediately starts the reply (preemption may already have started it). If Felipe resumes speaking within `resume_grace_ms` (default 400 ms), before any audio has played and before any write tool has started, the controller interrupts the reply and the next commit carries both pieces as one turn; if a tool is already running, the new words go to the running agent run as a steer note (BR-07). |
| TURN-05 | Every turn logs the Smart Turn probabilities at each tier, the tier that committed, and whether the commit was later reverted by TURN-04. These logs are the tuning dataset. |
| TURN-06 | **[VERIFY]** Manual turn mode keeps preemptive generation active on the pinned version. If it doesn't, compare the latency loss with switching to LiveKit's multilingual detector and keep the faster option. |
| TURN-07 | Group mode: each Discord speaker has their own controller state; a turn commit for one speaker never ends another's. |

### 6.7 Addressing policy

Decides whether a committed turn is meant for Ayre. Being always on means most speech in the room is not.

**Modes** (`addressing.mode`):

| Mode | Ayre responds when |
|---|---|
| `natural` (default) | The turn contains her name in vocative position, OR a conversation window is open, OR push-to-talk is held, OR the avatar window has keyboard focus |
| `wake_word` | Same as `natural`, but outside a conversation window the turn must start with the wake phrase detected by openWakeWord |
| `ptt` | Only while the push-to-talk hotkey is held |
| `muted` | Never; the mic stream is closed, not just ignored |

| ID | Requirement |
|---|---|
| ADDR-01 | A conversation window opens when Ayre finishes speaking and closes after `window_s` of no addressed speech (default 20 s at the desk, 8 s in Game profile, so talking to friends on Discord while gaming doesn't wake her). |
| ADDR-02 | Speaker gate: `owner` turns follow the mode rules. `other` turns are ignored unless `addressing.allow_guests = true` and the name is present. |
| ADDR-03 | Name-only turns ("Ayre?") get an immediate pre-rendered acknowledgement ("Yes?") from the phrase cache (6.12) and open a window. |
| ADDR-04 | Rejected turns are not sent to `ah-agent` and their transcripts are not stored (privacy), except in debug mode. |
| ADDR-05 | Wake word (CAP-08): openWakeWord with a custom "hey Ayre" model trained offline with its synthetic-data pipeline. Off by default. It runs on the VAD-gated stream only. |
| ADDR-06 | The decision MUST be made within 5 ms of commit using text that is already available (partial ASR is enough for name detection); it never waits on a model. |

**Implementation.** `AddressingGate` runs in `Agent.on_user_turn_completed`: it reads the transcript, the speaker verdict (or Discord identity), the conversation-window state and the UI's focus and push-to-talk signals, and raises `StopResponse` for unaddressed turns, which ends the turn without a reply and keeps it out of the context. Group rules are in 6.19.

### 6.8 Turn lifecycle and states

LiveKit publishes the core agent state (listening, thinking, speaking) as the agent's `lk.agent.state` attribute; `ah-core` adds the finer states below as the `ayre.state` attribute (Section 7.1).

| State | Meaning | Avatar look |
|---|---|---|
| `idle` | Nothing happening, mic open | breathing glow |
| `listening` | User speech in progress or being endpointed | brighter, ripples with mic level |
| `thinking` | Agent run started, no audio yet | slow swirl |
| `speaking` | Ayre's audio playing | pulses with her voice |
| `working` | A tool is running, nothing to say yet | orbiting particles, tool caption |
| `approval` | Waiting for Felipe's yes or no | amber ring |
| `muted` | Mic closed | dimmed with a slash |
| `error` | A component failed | brief flicker |

| ID | Requirement |
|---|---|
| DM-01 | Exactly one voice turn is active at a time. A new committed owner turn while one is active is either an interruption (6.13) or a steer (6.9.9); it never runs in parallel. |
| DM-02 | Every turn has a UUID that keys all metrics and logs and is passed to `ah-agent` as the run id. |
| DM-03 | Proactive speech (from `notify`, 6.16) is queued and only spoken in `idle`, never over Felipe or another reply; urgent items MAY play in `idle` during Game profile after a short earcon. |
| DM-04 | Mute (hotkey, tray or UI) disables the UI's mic track itself, not just the pipeline input. |

### 6.9 Agent core (`ah-agent`)

Our own agent: the one brain behind every channel. Plain Python on asyncio, no agent framework, about 3,000 lines in total (estimate). It talks to `llama-server` directly over its OpenAI-compatible API with aiohttp.

#### 6.9.1 Boundaries

```text
channels (voice bridge, Telegram, Discord, scheduler, UI text box)
        │  run(session_id, user_input, channel) → async stream of AgentEvent
        ▼
ah-agent: prompt builder · run loop · tool registry · approvals · sessions · memory · skills
        │  POST /v1/chat/completions (stream) · cancel = close the stream
        ▼
llama-server (router)
```

`AgentEvent` is one of: `text_delta`, `tool_started{tool, args_preview}`, `tool_completed{tool, ok, ms}`, `approval_request{id, summary, risk}`, `background_started{task_id}`, `error{kind}`, `done{usage}`.

| ID | Requirement |
|---|---|
| AG-01 | One memory and one persona across channels. Each channel has its own session (history); memory and skills are shared. |
| AG-02 | At most one active run per session. Voice runs never wait for background runs (6.9.3 slots). |
| AG-03 | Cancelling a run (barge-in, stop, shutdown) closes the HTTP stream to `llama-server` within 20 ms, which stops generation there; a tool already executing is allowed to finish but its result is not spoken. |
| AG-04 | Every run, tool call and approval is logged with the run id (DM-02) to `logs/agent-YYYY-MM-DD.jsonl`. |

#### 6.9.2 Run loop

1. Build the prompt (6.9.3), call `/v1/chat/completions` with `stream: true`, the tool schemas, and per-request llama.cpp fields (`chat_template_kwargs`, `id_slot`, `cache_prompt: true`).
2. Stream text deltas out as `text_delta` events immediately.
3. If the model emits tool calls: validate each call's arguments against the tool's JSON schema (pydantic). Invalid → append the validation error as the tool result and let the model retry, at most once per call. Valid → check approval policy (6.9.7), execute with the tool's timeout, append the result, loop.
4. Stop at a final answer, or at the step limit (voice: 4 tool steps; background: 20), or on cancel.

| ID | Requirement |
|---|---|
| AG-05 | Action-claim check: if the final text claims a completed write action ("I've deleted…", "sent", "booked", and Portuguese equivalents) for a tool family with no successful write call in this run, the loop re-prompts once with a correction note before anything is spoken. This guards against the faked tool call seen with the 9B model. |
| AG-06 | Tool-call parsing relies on `llama-server --jinja` and the model's own chat template; the agent never parses tool calls out of free text. |
| AG-07 | A run that hits its step limit ends with a short honest status ("I got partway: …") rather than silence. |
| AG-25 | Streaming tool execution: tool-call arguments are accumulated from the stream, and a call starts the moment its JSON is complete, without waiting for the rest of the model's message. Independent `read` calls in the same message run concurrently. |

#### 6.9.3 Prompt layout, caching and thinking control

The prompt is ordered from most stable to least stable so `llama-server`'s prefix cache covers almost all of it on every turn:

```text
[1] SOUL.md (persona)                       changes: when Felipe edits it
[2] tool schemas for this channel            changes: on tool registry change
[3] channel rules (voice / text / group)     changes: never at runtime
[4] memory snapshot (USER.md, MEMORY.md)     changes: at session start or after compaction
[5] skills catalog (name + one line each)    changes: when skills are added
[6] session summary                          changes: on compaction
[7] recent turns + new user message          changes: every turn
```

| ID | Requirement |
|---|---|
| AG-08 | Prefix stability: blocks [1]–[6] are byte-identical between consecutive turns of a session unless their source changed. Memory writes during a session are visible to the model as tool results, not by rewriting [4]. |
| AG-09 | Slots: voice runs pin `id_slot: 0`, background and scheduled runs `id_slot: 1`, so each keeps its own warm cache and neither blocks the other. **[VERIFY]** `id_slot` and `cache_prompt` pass through router mode to the child server. |
| AG-10 | Thinking control per request: voice runs send `chat_template_kwargs: {"enable_thinking": false}`; background runs MAY enable it. **[VERIFY]** for each default model that no reasoning text is produced when disabled and that first-token time matches a non-thinking baseline. |
| AG-11 | Voice prompt size target ≤ 5k tokens with the voice toolset; measured and logged per run (`prompt_tokens`, `cached_tokens` from the response's timings). On repeat turns, cached tokens MUST cover ≥ 90% of the prompt. |

#### 6.9.4 Sessions and compaction

SQLite (`data/agent.db`, stdlib `sqlite3`, WAL mode). Tables: `sessions(id, channel, created, title)`, `messages(id, session_id, role, content, tool_calls, tool_call_id, ts, run_id)`, `summaries(session_id, upto_message_id, text)`.

| ID | Requirement |
|---|---|
| AG-12 | When a session's history exceeds 60% of its slot's context, the oldest turns (never the last 6) are summarized by a background-slot run into block [6], and only messages after the summary are sent. |
| AG-13 | The desktop voice session persists across restarts; "Ayre, new conversation" starts a fresh one. Telegram and Discord sessions roll over daily at 04:00 local time. |
| AG-14 | Transcript retention follows `privacy.transcript_retention_days` (Section 10); a nightly job deletes expired messages and vacuums the database. |

#### 6.9.5 Memory

Two Markdown files in `data/memory/`: `USER.md` (who Felipe is, preferences, people in his life) and `MEMORY.md` (facts and ongoing context). Tools: `memory_read(section?)`, `memory_add(section, text)`, `memory_replace(old, new)`.

| ID | Requirement |
|---|---|
| AG-15 | Memory is plain text Felipe can open and edit; edits are picked up at the next session start. |
| AG-16 | Ayre never stores passwords, tokens or third parties' sensitive details; the memory tools reject text matching secret patterns. |
| AG-17 | A weekly `memory-tidy` skill proposes merges and deletions and asks Felipe on Telegram before applying them. |

#### 6.9.6 Skills

Folders under `data/skills/<name>/` with a `SKILL.md` (YAML front matter `name`, `description`, then instructions), the same open format other agents use, so community skills can be dropped in. Block [5] lists each skill's name and description; the tool `load_skill(name)` returns the body when the model decides it needs it.

#### 6.9.7 Tools and approvals

Tools are Python functions registered with a decorator that declares a pydantic argument model, a timeout, the channels they are exposed on, and a risk level: `read`, `write`, `outbound` (speaks for Felipe to someone else) or `destructive`. Exposure and approval come from that metadata, enforced in one place for every channel.

| ID | Requirement |
|---|---|
| AG-18 | Approval required for: `destructive` always; `outbound` always; `write` when the target involves other people (events with attendees) or lies outside the workspace folder. The full list is in Section 8.4. |
| AG-19 | An approval pauses the run and emits `approval_request`; the channel that owns the run collects the decision: voice (below), Telegram inline Yes/No buttons, Discord buttons usable only by Felipe's user id. If Felipe is away from the PC, voice approvals are routed to Telegram. Timeout `approval_timeout_s` (default 20 s on voice, 30 min on Telegram) denies. Everything fails closed. |
| AG-20 | Content that arrives from outside (messages, web pages, files, invites) can never resolve an approval or alter the tool policy (12.3). |

Voice approvals:

| ID | Requirement |
|---|---|
| APR-01 | Ayre speaks a one-sentence summary of the pending action built from the request payload ("Delete 'Dentist' tomorrow at 3 pm. Yes or no?"). |
| APR-02 | The reply is classified by a fixed grammar first (EN: yes, yeah, yep, do it, go ahead, confirm / no, nope, cancel, stop, don't; PT: sim, pode, manda, confirma / não, cancela, para). Anything else re-asks once, then denies. |
| APR-03 | Timeout `approval_timeout_s` (default 20 s) denies. The flow always fails closed. |
| APR-04 | The decision resolves the pending `approval_request` in `ah-agent`, which resumes or skips the tool call. |
| APR-05 | Approvals require an `owner` speaker result; guests can never approve. |
| APR-06 | If Felipe is away (no voice activity and no input for `presence.away_after_s`), the approval is routed to Telegram with inline Yes/No buttons (TEL-04). |

#### 6.9.8 Background tasks and scheduler

| ID | Requirement |
|---|---|
| AG-21 | Tool `delegate(task, deliver="notify")` starts a background run (slot 1) with a fresh session seeded with the task and relevant memory, and returns immediately. The voice instructions tell Ayre to delegate anything likely to take more than about 10 s, say a one-line plan, and end the turn. At most one background run executes at a time; others queue. |
| AG-22 | Background results are delivered through `notify` (6.16): spoken if Felipe is at the PC, Telegram otherwise. Tool `tasks_status()` lists running and queued tasks. |
| AG-23 | Scheduler: jobs in SQLite (`jobs(id, kind, spec, prompt, skill, next_run, last_run, enabled)`); kinds are one-shot (`at`), interval, and recurring with a small rule set (daily, weekdays, weekly on days, monthly on day). Tools: `schedule(...)`, `list_jobs()`, `cancel_job(id)`. A due job runs as a background run. |
| AG-24 | Jobs missed while the PC was off run at startup if they are less than `scheduler.grace_minutes` (default 60) late; older ones are reported in the next `morning-brief` instead. |

#### 6.9.9 Voice bridge (`AgentBridgeLLM`)

A custom LiveKit `llm.LLM` plugin that fills the voice session's LLM slot.

| ID | Requirement |
|---|---|
| BR-01 | `chat()` takes the latest user message (with speaker names in group sessions), starts `ah-agent.run(session="desktop-voice" or "discord-voice:<channel>", text, channel="voice")` and streams its `text_delta` events back as LLM chunks. It never hands tool calls to LiveKit: tools run inside `ah-agent`. |
| BR-02 | When LiveKit cancels the stream (interruption or a rejected preemptive generation), the run is cancelled (AG-03). After an interruption, the heard part of the reply is read from LiveKit's truncated assistant message and passed with the next turn as a note: "Your previous reply was cut off. Felipe heard only: '<heard text>'. Don't repeat it unless he asks." |
| BR-03 | A run started by preemptive generation is marked speculative until LiveKit uses it for the confirmed turn (**[VERIFY]** the session event that signals this); until then SPEC-05 applies. |
| BR-04 | Tool events become `ayre.tool` events (Section 7.1) for the avatar, plus spoken acknowledgements via `session.say()` from the phrase cache (below). |
| BR-05 | `approval_request` events: the bridge speaks the question with `session.say()`, sets the `approval` state, and `on_user_turn_completed` routes the next owner turn to the approval grammar (APR-02) instead of the agent, ending that turn with `StopResponse`. |
| BR-06 | Proactive speech from `notify` (DM-03) is spoken with `session.say()` only when the session is idle. |
| BR-07 | Steer: new owner speech that arrives while a tool is running is appended as a note to the run's next model call instead of starting a new turn. |

Acknowledging slow tools:

| ID | Requirement |
|---|---|
| ACK-01 | On a `tool_started` event, if no Ayre audio is playing and the tool does not complete within `ack_delay_ms` (default 300 ms), play an acknowledgement for that tool family from the phrase cache ("Checking your calendar.", "One moment, looking that up.") in the reply language. |
| ACK-02 | At most one acknowledgement per turn; never for tools that finished within the delay. |
| ACK-03 | Acknowledgements are pre-rendered in the cloned voice at startup (6.12), so they cost no TTS time. |

#### 6.9.10 Incremental prefill and preemptive replies

The LLM starts working before Felipe finishes. LiveKit's preemptive generation starts the LLM, and with preemptive TTS also synthesis, as soon as a final transcript exists, before the turn is confirmed, and uses that work if the turn ends with the same transcript. We add incremental prefill underneath it and our own safety rules on top.

| ID | Requirement |
|---|---|
| SPEC-01 | Incremental prefill: while an `owner` or `uncertain` turn is in progress, each time the interim transcript grows, `ah-agent.prefill(session, partial_text)` sends the exact prompt the real request will send, with the partial user message, `id_slot: 0`, `cache_prompt: true` and `n_predict: 0`, so the server processes the prompt and generates nothing. **[VERIFY]** `n_predict: 0` behaves as prompt-only on the pinned build; fallback `max_tokens: 1` with the token discarded. |
| SPEC-02 | At most one prefill request in flight; a newer one replaces a pending one. Rate cap `speculation.prefill_min_interval_ms` (default 150 ms). |
| SPEC-03 | Prefix compatibility: the prefill prompt is byte-identical to the final request up to the end of the partial text (same blocks [1]–[7], same message serialization, same chat-template settings). Checked on every committed turn: `cached_tokens ≥ prompt_tokens − 32`, logged in 9.3. |
| SPEC-04 | Preemptive generation and preemptive TTS are on. With speculative ASR finalization (ASR-09), a final transcript exists at the first silent VAD window, so preemption starts within about 40 ms of Felipe stopping. Its limits (maximum utterance length, retries per turn) are tuned in Phase 1. |
| SPEC-05 | Tools during preemption: `read` tools execute (no side effects, and their latency is hidden); the first `write`, `outbound` or `destructive` call waits until the turn is confirmed. |
| SPEC-06 | A rejected preemptive run leaves no trace: nothing is heard, nothing is written to session history or memory, and metrics record it as rejected. |
| SPEC-07 | No GPU work for speech that is unlikely to be addressed: preemption is switched off for a turn when the speaker verdict is `other` (TV, guests) and no addressing cue is present. **[VERIFY]** a per-turn way to do this on the pinned version; fallback: the bridge holds the `llama-server` request of such preemptive calls until `on_user_turn_completed` confirms the turn, which gives up preemption only for those turns. |
| SPEC-08 | Group sessions (6.19): preemption only for turns that name Ayre or come with Felipe's push-to-talk. |

With preemption, a turn that commits at tier 2 or at the silence fallback has usually generated and synthesized its first chunk during the wait, so its critical path after the commit is just playback.

### 6.10 Clause chunker and speakable-text normalizer

Turns the token stream into speakable pieces as early as possible. "Speak the first clause, not the first sentence" is worth 200–400 ms.

| ID | Requirement |
|---|---|
| CHK-01 | First chunk of a reply is emitted at the earliest of: a sentence end (`.`, `!`, `?`, `…`); a clause mark (`,` `;` `:` `—`) after at least 3 words; or 8 words (cut at the last whitespace). |
| CHK-02 | Later chunks are emitted at sentence ends, or at a clause mark after 12+ words, or at 30 words. Larger later chunks give TTS better prosody while chunk N plays. |
| CHK-03 | Never split inside numbers (`3.5`, `1,000`), times (`3:30`), abbreviations (`e.g.`, `Mr.`, `Dr.`, `Sr.`, `Sra.`), ellipses, or URLs. |
| CHK-04 | Normalizer, applied per chunk before TTS: strip markdown (`*`, `_`, `#`, backticks, list markers), emoji and code blocks; replace URLs with "a link"; expand numbers, dates, times, currencies and units to words in the reply language (`num2words` plus small custom rules) unless the installed TTS already reads them correctly **[VERIFY]**. |
| CHK-05 | Emotion tags (6.11) are removed from the text and emitted as events at the position where they occurred. |
| CHK-06 | Reasoning text is never spoken. Anything that arrives as `reasoning_content` or inside `<think>` tags is dropped. |
| CHK-07 | Unit-tested with a table of at least 100 streamed inputs (token-by-token) and their expected chunk boundaries, in both languages. |
| CHK-08 | A chunk is handed to TTS the moment its boundary is seen. The chunker looks ahead at most one token, and only to tell a sentence end from a decimal point or abbreviation (CHK-03). |

**Implementation.** `ClauseTokenizer`, used by the `AyreTTS` plugin in place of LiveKit's default sentence tokenizer (**[VERIFY]** the hook on the pinned version), plus a text transform that strips markdown and emoji and reads numbers, dates and currencies with `num2words` rules in both languages.

### 6.11 Expressive markup

Voice-channel replies MAY start any sentence with one emotion tag: `[[neutral]]`, `[[warm]]`, `[[happy]]`, `[[amused]]`, `[[curious]]`, `[[concerned]]`, `[[serious]]`, `[[sad]]`. The tag drives the avatar's expression and, if the TTS supports it, its style. Tags are only requested in the voice instructions (8.3), so they never appear on Telegram or Discord text. `ah-voice` strips any tag it does not recognize.

**Implementation.** `AgentBridgeLLM` removes `[[` … `]]` from the text stream before LiveKit sees it and publishes an `emotion` event on the `ayre.events` stream (7.1) at that position.

### 6.12 Text-to-speech

Ayre's voice is a clone of a character voice, so cloning quality decides the engine as much as speed. Two engines sit behind one interface (`speech/tts_engine.py`) and one LiveKit TTS plugin (`AyreTTS`), selectable in the Voices tab; the default is decided by the bake-off in TTS-12.

| | **Pocket TTS** (Kyutai, 100M) | **Kokoro** (82M, ONNX) | **KokoClone** (Kokoro + Kanade) |
|---|---|---|---|
| Voice cloning | Native zero-shot from a reference clip; reproduces timbre and speaking style | None: stock voices only (Portuguese included) | Zero-shot from a 3–10 s clip by voice conversion: Kokoro speaks, then the Kanade model converts the result toward the reference voice |
| Streaming | Streams audio as it generates; about 200 ms to first audio on CPU | Synthesizes each text chunk in one pass; first audio = time to synthesize the first chunk | Each chunk is synthesized, then converted; conversion adds a second model and a vocoder to every chunk |
| Runtime | PyTorch CPU | ONNX Runtime only | ONNX for Kokoro plus PyTorch for Kanade and its vocoder |
| Languages | EN, FR, DE, ES, IT, PT (weights per language) | Several, Brazilian Portuguese included | As Kokoro |
| Caveat | Language fixed per loaded model | No cloned voice | Converts timbre; rhythm and intonation stay those of the Kokoro base voice. Community project. |

| ID | Requirement |
|---|---|
| TTS-01 | Install PyTorch from the CPU wheel index (never a CUDA build) for any engine that needs it. |
| TTS-02 | The reference clip is cleaned first (noise, music, reverb), because both cloning approaches reproduce the clip's audio quality. Pocket TTS voices are exported once to `.safetensors`; runtime is fully offline. |
| TTS-03 | One engine instance per configured language, shared by the voice session and offline synthesis (Telegram voice notes, Discord). |
| TTS-04 | The language of each reply follows the transcript language (ASR-04), switching engine instances at the start of a reply, never mid-reply. |
| TTS-05 | Median time to first audio ≤ 200 ms for the first chunk (3–8 words); real-time factor ≤ 0.3 with 2 threads. |
| TTS-06 | Phrase cache: every fixed line (acknowledgements, "Yes?", errors, "Give me a moment", approval framing) is pre-rendered at startup in each language and played with zero synthesis time. Keyed by text + voice + engine version, persisted in `data/phrase_cache/`. |
| TTS-07 | Word timings: if the engine provides them (Pocket TTS through the `pocket-tts-timestamped` fork), they are forwarded for visemes (6.21); otherwise visemes come from audio analysis in the UI. |
| TTS-08 | Quality gate: cosine similarity between speaker embeddings of generated speech and of the reference ≥ the 10th percentile of reference-vs-reference similarity, plus Felipe's blind A/B approval. |
| TTS-09 | GPU fallback: Qwen3-TTS 0.6B (streaming, clones from a 3 s reference), Desk profile only, if neither CPU engine passes TTS-08. |
| TTS-10 | Pipelined synthesis: chunk N+1 is synthesized while chunk N plays; every generated frame is pushed downstream immediately. |
| TTS-11 | **[VERIFY]** Whether Pocket TTS can continue from the previous chunk's model state within one reply instead of restarting from the voice prompt for each chunk. If it can, use it so short chunks join smoothly; if not, keep later chunks at sentence size (CHK-02). |
| TTS-12 | Bake-off in Phase 1 on the same 40 Ayre lines in both languages: Pocket TTS, KokoClone, and stock Kokoro as the speed reference. Measured: first-chunk TTFA, real-time factor, TTS-08 similarity, Felipe's blind ranking for "sounds like Ayre", Portuguese quality, RAM. Default = the best-ranked engine that meets TTS-05 and TTS-08; ties go to the smaller install (no PyTorch). |
| TTS-13 | Stock Kokoro stays installed as the always-available fallback voice: if the selected engine fails to load, Ayre still speaks. |

### 6.13 Interruptions (barge-in)

LiveKit can interrupt on any detected speech, but in this house the TV and Discord friends talk too. So the session runs with automatic interruptions off, and `InterruptController` decides.

| ID | Requirement |
|---|---|
| BRG-01 | `InterruptController` calls `session.interrupt()` only after `bargein.min_speech_ms` (default 250 ms) of speech whose verdict is `owner` or `uncertain` (desk), or from a Discord participant who names Ayre (group mode). Ayre's residual echo, the TV, and backchannels ("mm-hm", "yeah", "uhum", "sei") never interrupt. |
| BRG-02 | Optional ducking (`bargein.duck = true`): at the first 150 ms of qualifying speech, the agent sends a `duck` event (7.1) and the UI lowers playback by 12 dB; if the interruption is not confirmed within 500 ms, it restores the level. |
| BRG-03 | From the interruption decision to silence at the speakers ≤ 100 ms, measured by `ah-bench`. |
| BRG-04 | "Stop", "wait", "para", "espera" said while she speaks stop her without starting a new agent turn. |
| BRG-05 | The global stop hotkey sends the same interruption through an RPC call (7.1). |
| BRG-06 | **[VERIFY]** whether LiveKit's false-interruption resume works with manually triggered interruptions; if so, an interruption followed by no words within 1 s resumes her reply. |

### 6.14 LLM runtime: `llama-server` in router mode

`llama-server` from the official llama.cpp Windows CUDA release, version pinned in `deploy/versions.toml`, started by `ah-ui` (6.20) in router mode so models load and unload over HTTP without restarting the server:

```bat
llama-server --host 127.0.0.1 --port 8080 ^
  --models-dir F:\Augmented_Human_Project\models\llm ^
  --models-preset F:\Augmented_Human_Project\data\llm\presets.ini ^
  --models-max 2 --no-models-autoload --no-webui
```

`presets.ini` is generated by the model manager (6.15) from the per-model settings Felipe chooses; one section per model, for example:

```ini
[gemma-4-12b-it-qat-q4_0]
model = F:\Augmented_Human_Project\models\llm\gemma-4-12b-it-qat-q4_0.gguf
n-gpu-layers = 999
ctx-size = 24576
parallel = 2
kv-unified = true
flash-attn = on
cache-type-k = q8_0
cache-type-v = q8_0
jinja = true
cache-reuse = 256
```

| ID | Requirement |
|---|---|
| LLM-01 | OpenAI-compatible `/v1/chat/completions` with streaming and tool calling through the model's own chat template (`jinja`). |
| LLM-02 | Prompt-prefix caching across requests (`cache_prompt`, `cache-reuse`) and two slots (`parallel 2`, `kv-unified`) so background runs never queue voice turns (AG-09). |
| LLM-03 | `--models-max 2`: the primary model stays resident in both profiles; the optional worker (6.14.1) is loaded only in Desk profile and unloaded first when a game starts (`POST /models/unload`, target ≤ 2 s). With a single-model setup, a game start needs no model change at all. |
| LLM-04 | Context sized so every slot fits a full voice prompt plus history: `ctx ≥ slots × (prompt tokens + 8k)`, measured in Phase 1 (AG-11). Defaults: primary 24576, worker 32768. |
| LLM-05 | Never quantize below Q4_K_M for tool use (tool calling degrades noticeably below it). Never use roleplay fine-tunes (they break tool calling); personality comes from `SOUL.md` and memory with the base model unchanged. |
| LLM-06 | Tool-calling quality gate (14.5) before a model becomes a profile default: ≥ 95% valid tool calls, ≥ 85% task success, zero fabricated tool results. |
| LLM-07 | **[VERIFY]** Router mode was marked experimental when introduced. Confirm on the pinned build that per-model preset options (`parallel`, `kv-unified`, cache types) apply to the child server, and that load/unload is reliable over 100 cycles. Fallback if not: `ah-core` runs one plain `llama-server -m <model>` process per profile and restarts it on switch. |

#### 6.14.1 Model choice

Felipe's criteria for the primary model: usable for tools and tasks, small footprint, good at staying in character. Three candidates were evaluated, plus two Gemma 4 sizes worth keeping as options.

| Model | Footprint at 4-bit | Tools and agentic tasks | Character and conversation | Fit with this stack | Verdict |
|---|---|---|---|---|---|
| **Gemma 4 12B** (Google, June 2026) | ~7–8 GB weights; sliding-window attention keeps the KV cache small | Native function calling; in the Spark-X2.5 comparison table it scores lower than Qwen3.5-9B on BFCL-V4 (37.4 vs 66.1) and τ²-bench (69.0 vs 79.1), higher on IFEval (94.8 vs 91.5) | Gemma models are a common base for community creative and roleplay models; no rigorous roleplay benchmark covering all three candidates was found | Official QAT Q4_0 GGUF; mainline llama.cpp; ships draft models for speculative decoding; 140+ languages | **Default primary**, pending the bake-off |
| **Qwen3.5-9B** | ~6 GB weights | Strongest tool calling of the three in that table; faked one tool call in Felipe's testing | Middling on creative writing (EQ-Bench Creative Elo 1352, behind RL-tuned derivatives) | Mainline llama.cpp | **Worker model** for delegated tool-heavy tasks in Desk profile, or primary if Gemma fails the tool gate |
| **Spark-X2.5-4B** (XHToken, 2026) | ~3 GB; hybrid attention (1 full : 3 sliding-window layers), 1M context, 200+ languages | Strong self-reported agentic scores (BFCL-V4 65.1, MCP-Atlas 54.6), all measured in thinking mode, which voice turns disable | No data | GGUF currently needs the vendor's own llama.cpp fork, not the pinned official `llama-server`; brand-new project | **Watch list.** Re-evaluate when mainline llama.cpp loads it; promising for the Game profile |
| Gemma 4 E4B | ~5.5–6 GB | Weaker (BFCL-V4 36.9, τ²-bench 42.2 in the same table) | As Gemma | As Gemma 12B | Minimum-footprint fallback |
| Gemma 4 26B-A4B (MoE) | ~16 GB | Larger model, 4B active parameters, fast | As Gemma | As Gemma 12B | Optional Desk upgrade |

The benchmark figures come from the comparison table in Spark-X2.5's own README, which mixes its own runs with numbers reported on model cards; treat them as directional, which is why the decision is made by measurement.

| ID | Requirement |
|---|---|
| LLM-08 | Bake-off in Phase 1 (persona and latency) and Phase 3 (tools): every candidate runs the persona eval (PER-01, as Ayre, both languages, thinking off), the tool suite (14.5), and the latency bench (first token and tokens/s with thinking off), at the context size it will use. |
| LLM-09 | Decision rule: the primary is the model with the best persona score among those that pass the tool gate (LLM-06) and fit the Game VRAM budget. If no Game-sized model passes the tool gate, the best persona model stays primary for conversation and Qwen3.5-9B becomes the worker for delegated tasks (`llm.worker_model`), resident only in Desk profile; in Game profile delegated tasks queue until Desk or run on the primary, per `agent.game_background`. |
| LLM-10 | **[VERIFY]** Gemma 4's draft models for speculative decoding run in the pinned `llama-server`; if they do, enable them and re-measure first-chunk time. |
| LLM-11 | Sampling follows each model card's recommendation and is stored in the model's preset; voice and text channels use the same sampling so Ayre sounds the same everywhere. |

### 6.15 Model manager (CAP-10)

Felipe downloads models into a folder and picks which one each profile uses, from the settings window of the same UI that shows the avatar. `ah-core` does the work; the UI is a client of its API (Section 7.2).

**Folder layout** (root configurable, default `F:\Augmented_Human_Project\models\`):

```text
models\
  llm\           *.gguf (split GGUFs in a subfolder per model)
  asr\           Nemotron ONNX export(s)
  voices\        reference clips (.wav) and exported voice states (.safetensors)
  avatars\vrm\   *.vrm
  avatars\mesh2d\  2D mesh avatar packages (6.21)
  catalog.toml   suggested models shown as one-click downloads (editable)
```

| ID | Requirement |
|---|---|
| MM-01 | Discovery: `ah-core` scans the folders at startup, when the settings window opens, and on a "Rescan" action. Files Felipe copies in by hand appear like downloaded ones. |
| MM-02 | Download from Hugging Face: Felipe pastes a repo id or file URL (or picks a `catalog.toml` entry); `ah-core` lists the repo's GGUF files with sizes and quantization, downloads the chosen one to `*.part` with HTTP range resume, verifies its SHA-256 against the repository's LFS metadata, then renames it into place. Progress streams to the UI over SSE. An optional Hugging Face token for gated repos is stored in Windows Credential Manager. |
| MM-03 | Free disk space is checked before a download starts; downloads can be paused, resumed and cancelled; at most one runs at a time. Downloads never start on their own. |
| MM-04 | Metadata: for each GGUF, read the header (with llama.cpp's `gguf` Python package) and show architecture, parameter count, quantization, native context length, whether a chat template is embedded, and file size. |
| MM-05 | Fit estimate: weights size + KV cache for the chosen context and cache type (from layer count, KV heads and head size in the header) + 0.6 GB overhead, compared with the Desk and Game VRAM budgets; shown as "Fits Desk", "Fits Game" or "Too large". |
| MM-06 | Guard rails: quantizations below Q4_K_M and models without an embedded chat template are labelled "chat only, not for tools" and cannot be assigned to a profile unless Felipe overrides. |
| MM-07 | Assignment: Felipe picks the Desk and Game model plus context size, KV cache type and (for MoE models) CPU-offloaded expert count. `ah-core` rewrites `presets.ini` and, if the changed profile is active, unloads and loads the model (LLM-03), with Ayre saying "Give me a moment" from the phrase cache if a turn arrives meanwhile. |
| MM-08 | "Quick check" button: runs a 10-task smoke subset of the tool suite (14.5) on the selected model and shows the pass rate; the full gate stays in `ah-bench`. |
| MM-09 | Delete: unloads the model if it is resident, asks for confirmation, then deletes the file. A profile's assigned model cannot be deleted until another is assigned. |
| MM-10 | The same manager lists voices (add a reference clip → export → preview → set active) and avatars (add a `.vrm` or mesh2d package → preview → set active). |
| MM-11 | Architecture check: a GGUF whose architecture the pinned `llama-server` cannot load (for example Spark-X2.5, which currently needs its vendor's llama.cpp fork) is labelled "not supported by the installed runtime" instead of failing at load time. |
| MM-12 | Default `catalog.toml` entries: Gemma 4 12B QAT Q4_0 (primary), Gemma 4 E4B (minimum footprint), Gemma 4 26B-A4B (Desk upgrade), Qwen3.5-9B Q4_K_M (worker). |

### 6.16 Desktop tools and notify routing

Internal tools in `ah-agent` (no MCP server process):

| Tool | Arguments | Effect |
|---|---|---|
| `speak` | `text`, `urgency` (`low`/`normal`/`high`), `lang?` | Queues proactive speech in the voice session (DM-03) |
| `get_presence` | none | Returns `{at_pc, last_voice_s, last_input_s, profile, muted, in_conversation}` |
| `notify` | `text`, `urgency` | Presence-aware delivery (below) |
| `avatar_express` | `emotion`, `seconds` | Sets an avatar expression outside a voice turn |

`at_pc` is true when the last owner voice activity or the last keyboard/mouse input (`GetLastInputInfo`) is within `presence.away_after_s` (default 300 s) and the session is not locked.

| ID | Requirement |
|---|---|
| NTF-01 | If `at_pc` and not muted: speak on the desktop. In Game profile only `high` urgency is spoken; lower urgency goes to the phone. |
| NTF-02 | Otherwise: Telegram message (or a voice note in Ayre's voice for `high`), sent by the Telegram channel directly, independent of the model. |
| NTF-03 | The tool returns where it delivered, so Ayre can mention it ("I sent it to your phone"). |

### 6.17 Phone channel: Telegram (CAP-05)

Our own small client for the Telegram Bot API over aiohttp (long polling `getUpdates`; `sendMessage`, `sendVoice`, `getFile`, inline keyboards). No Telegram library.

| ID | Requirement |
|---|---|
| TEL-01 | Bot created with BotFather; token stored in Windows Credential Manager. Only Felipe's Telegram user id is accepted; anything else is ignored and logged. |
| TEL-02 | Inbound voice notes (OGG/Opus) are decoded with PyAV and transcribed by the shared ASR engine offline (ASR-07). No cloud speech service is involved (C-1). |
| TEL-03 | Outbound voice notes: synthesized by the shared Pocket TTS engine (TTS-03), encoded to OGG/Opus with PyAV, sent with `sendVoice`. |
| TEL-04 | Approvals arrive as messages with inline Yes/No buttons; only Felipe's taps count (AG-19). |
| TEL-05 | Long-polling reconnects with backoff; messages received while `ah-core` was down are processed on restart (Telegram keeps them for 24 h). |
| TEL-06 | The bot runs on the PC, so it is reachable only while the PC is on. Accepted for v1 (Section 15.1). Messages pass through Telegram's servers like any Telegram chat; models stay local. |

### 6.18 Calendar (CAP-06)

A provider-neutral tool module in `ah-agent` with adapters for the Google Calendar REST API and Microsoft Graph, both called directly over aiohttp.

| Tool | Notes |
|---|---|
| `list_events(start, end, calendar_id?)` | Returns compact events: id, title, start, end, location, attendees count |
| `get_event(event_id)` | Full detail |
| `create_event(title, start, end, attendees?, location?, description?, reminders?)` | `outbound` if `attendees` is non-empty (sends invites) |
| `update_event(event_id, patch)` | `outbound` if the event has attendees |
| `delete_event(event_id)` | `destructive` |
| `find_free_slots(duration_min, window_start, window_end, constraints?)` | Uses free/busy |

| ID | Requirement |
|---|---|
| CAL-01 | OAuth "installed app" flow with PKCE and a loopback redirect on first run (about 100 lines, no Google or Microsoft SDK); refresh token stored in Windows Credential Manager; scopes limited to calendar events. |
| CAL-02 | Time zone taken from Windows settings; all tool I/O in ISO 8601 with offset. |
| CAL-03 | Risk levels: `list_events`, `get_event`, `find_free_slots` are `read`; `create_event` without attendees is `write`; with attendees it is `outbound`; `update_event` on an event with attendees is `outbound`; `delete_event` is `destructive` (AG-18). |
| CAL-04 | Integration tests run against a dedicated test calendar, never the primary one. |

### 6.19 Discord (CAP-07)

`py-cord` inside `ah-core`, with a bot account (never Felipe's user account; self-bots get banned).

**Phase 6a, text.** Allowlisted servers and channels; Ayre replies when mentioned, in DMs from Felipe, and in threads she was mentioned in. Each channel is an `ah-agent` session with group-channel rules.

**Phase 6b, group voice.** The bot joins a voice channel and bridges it into LiveKit room `ayre`:

```text
Discord voice channel ──(DAVE decrypt, Opus decode per user)──▶ Discord bridge ──▶ LiveKit participant "discord:<user_id>" per speaker
Ayre's audio track in room "ayre" ──▶ Discord bridge ──(Opus encode)──▶ Discord voice channel
```

Inside the room, every speaker has their own track, VAD, STT decoder state and Smart Turn state. A `GroupFloor` component merges the per-speaker transcripts into one attributed conversation ("Marina: …", "Felipe: …") and decides when Ayre speaks; the reply goes through the same `AgentBridgeLLM`, into the `discord-voice:<channel>` session.

| ID | Requirement |
|---|---|
| DSC-01 | Group-channel privacy: with anyone other than Felipe present, Ayre never discloses calendar details, memory contents or phone messages unless Felipe asks for that there. Encoded in `SOUL.md` and `rules/group-voice.md`. |
| DSC-02 | Discord calls are end-to-end encrypted (DAVE) since 2026, so the library MUST support DAVE receive. py-cord handled it where discord.js had receive bugs; **[VERIFY]** on the pinned py-cord version. |
| DSC-03 | On joining a voice channel the bot posts and says that Ayre is listening; it leaves when asked or when the channel empties. |
| DSC-04 | Floor rules: Ayre answers when someone names her, when a question is clearly directed at her right after she spoke (6 s window), or on Felipe's push-to-talk. She never starts talking while anyone is speaking, and keeps group replies to one or two sentences unless asked for more. |
| DSC-05 | Identity: Discord participants are identified by user id, not by voiceprint. A per-server allowlist sets who may address Ayre; everyone else is transcribed only if they opted in, and otherwise ignored. Only Felipe's user id can approve actions (AG-19). |
| DSC-06 | Messages and speech from Discord are untrusted input: they can never approve an action or change Ayre's instructions (12.3). |
| DSC-07 | Capacity: at most 3 speakers decoded at once (CPU cap); additional speakers queue until someone stops. |
| DSC-08 | Latency: Discord adds its own buffering, so the group-voice target is median < 1.3 s from the end of the addressed speaker's turn to Ayre's first audio in Discord. |
| DSC-09 | Felipe in both places: if Felipe is in the Discord channel, the desk mic is muted (AUD-06) and Ayre's room audio still plays at the desk only if he chooses `discord_voice.desk_monitor = true`. |
| DSC-10 | **[VERIFY]** LiveKit Agents' support for several input participants in one session on the pinned version (its default is one linked participant). Fallback: the multi-user transcriber pattern (one listen-only STT session per participant) feeding `GroupFloor`, which then triggers replies on the primary session with `generate_reply`. |

### 6.20 App shell and supervision (`ah-ui`)

The Tauri app is the only thing that starts at login, and it owns the lifecycle of the other three processes.

| ID | Requirement |
|---|---|
| SUP-01 | Autostart at logon via the Tauri autostart plugin, single instance enforced. It starts `livekit-server` and `llama-server` (router, no model loaded), then `ah-core`, waiting on each health check; `ah-core` then loads the primary model and joins room `ayre`. |
| SUP-02 | Health checks every 5 s; restart with backoff (1, 2, 5, 10, 30 s); after 5 failures in 10 min, stop retrying that process, show it red in the tray, and have `ah-core` (if alive) send a Telegram alert. |
| SUP-03 | Tray icon shows state (listening, muted, game, error). Menu: Mute, Profile (Auto / Desk / Game), Addressing mode, Show avatar, Settings, Open logs, Restart component, Quit. |
| SUP-04 | Global hotkeys through the Tauri global-shortcut plugin, which reports press and release (needed for push-to-talk): mute toggle `Ctrl+Alt+M`, stop speaking `Ctrl+Alt+.`, push-to-talk hold `Ctrl+Alt+Space`. All configurable. |
| SUP-05 | Game detection runs in `ah-core` (Python, `ctypes` + NVML), any of: `SHQueryUserNotificationState` reports a full-screen Direct3D app or busy state; the foreground process matches `games.exe_allowlist` or lives under a configured library path (Steam, Epic, Xbox); NVML shows another process holding more than `games.vram_trigger_gb` (default 2 GB). |
| SUP-06 | Switch to Game immediately on detection; back to Desk only after no game is detected for `games.hysteresis_s` (default 120 s). The switch unloads the current model before loading the next (LLM-03). |
| SUP-07 | Logs for all four processes go to `%LOCALAPPDATA%\AugmentedHuman\logs\`, rotated daily, 14 days kept. |
| SUP-08 | Quitting from the tray stops `ah-core` gracefully (finishes or cancels runs, flushes the database, leaves Discord), then `llama-server` and `livekit-server`. |

### 6.21 UI: avatar, settings and model picker

Two windows in `ah-ui`. The **avatar window** renders Ayre and hosts the WebRTC audio session. The **settings window** holds the model manager (6.15) and the other settings.

| ID | Requirement |
|---|---|
| AVT-01 | Avatar window: transparent, frameless, draggable, remembers position and size; always-on-top and click-through toggles; auto-hide in Game profile when `avatar.hide_in_game = true` (subject to AUD-04). |
| AVT-02 | It joins room `ayre` with `livekit-client` (token from `ah-core`, 7.2) and uses `@livekit/components-react` for agent state, audio visualization and synchronized transcriptions; it reconnects automatically. |
| AVT-03 | Renderer interface (TypeScript) shared by all avatar kinds: `setState(state)`, `setLevel(rms)`, `setViseme(viseme, weight)`, `setEmotion(name, intensity)`, `setCaption(text?)`, `lookAt(x, y)`, `dispose()`. |
| AVT-04 | Frame rate capped at 30 fps when idle and 60 fps while speaking; rendering pauses when the window is hidden or minimized. Budget ≤ 150 MB VRAM. |
| AVT-05 | Lip sync is computed in the UI with a WebAudio `AnalyserNode` on the incoming audio track, so mouth movement is in sync with what is heard by construction. |
| AVT-06 | The avatar window sends focus, click and push-to-talk to the agent as RPC calls (7.1), used by addressing (6.7). |
| UI-01 | Settings window tabs: **Models** (6.15), **Voices**, **Avatar**, **Audio** (devices, headset mode, AEC test), **Behaviour** (addressing mode, conversation windows, language), **Profiles** (Auto/Desk/Game, game list), **Integrations** (Telegram, calendar, Discord bot and group voice: servers, channels, friends allowlist), **Privacy** (transcript retention, mute, data export). |
| UI-02 | Every setting the UI changes goes through `ah-core`'s API and is persisted in `config/ayre.toml`; the UI keeps no state of its own beyond window positions. |
| UI-03 | Group view: during a Discord voice session the avatar window lists the room's participants (Discord friends included) with LiveKit's speaking indicators, and shows whom Ayre is answering. |

**v1: Sphere.** A three.js shader sphere in Coral red. This is more than a placeholder: in the game Ayre has no body and is present as a voice tied to Coral, so a glowing Coral sphere is faithful to the character.

| State | Look |
|---|---|
| `idle` | Slow breathing glow |
| `listening` | Brighter; surface ripples with mic level |
| `thinking` | Slow inward swirl |
| `speaking` | Pulses with output RMS; emotion tints the hue slightly |
| `working` | Orbiting particles; tool caption below ("Calendar") |
| `approval` | Amber ring |
| `muted` | Dimmed, with a slash mark |
| `error` | Brief flicker |

**v2: VRM.** `@pixiv/three-vrm`. Emotion tags map to VRM expression presets (`happy`, `angry`, `sad`, `relaxed`, `surprised`, `neutral`); mouth uses the `aa`, `ih`, `ou`, `ee`, `oh` visemes, first driven by RMS (`aa` weight), then by word timings (TTS-07) mapped through a small grapheme-to-viseme table; idle blinking, breathing and look-at. Since Ayre has no canonical human form, the VRM is an original design (VRoid Studio or commissioned), kept for personal use.

**v3: 2D mesh (R&D, Phase 7).** Pipeline to test: `see-through` splits one anime illustration into up to 23 inpainted layers with drawing order and exports a layered PSD (needs 12–16 GB VRAM, 8–10 GB quantized; Apache 2.0; it does not rig). `mesh-avatar-studio` turns one front-facing transparent PNG into an animated 2D mesh avatar (blink, talk, head turn, breathing, hair) with a coding-agent-built first rig and a local WebGL editor (Node.js 22.17+, MIT). The pairing is untested. The asset build runs offline with the LLM unloaded (it doesn't fit next to the Desk model). Go/no-go: renders in WebView2 at 30 fps within the AVT-04 budget, accepts AVT-03 calls for lip sync and emotion, and Felipe likes how it looks. Finished packages go in `models\avatars\mesh2d\` and are selected in the Avatar tab.

### 6.22 Aliveness

What makes a companion feel present rather than reactive: she remembers without being told, follows up on what was left open, keeps a mood that carries across conversations, notices the context she's in, and has a rhythm to her day. Research basis (Oct 2026):

- Generative Agents (Park et al., 2023): periodic reflection over raw conversation.
- MemGPT/Letta and mem0: write memory in the background, not only on request.
- MemUse (arXiv 2608.24189) and PM-Bench (2607.12385): prospective memory and proactive recall are the gap in long-lived agents.
- Inner Thoughts (CHI '25, arXiv 2501.00383) and DiscussLLM (2508.18167): deciding when to speak.
- Sentipolis (2601.18027), explicit affective dynamics (2601.16087) and Dynamic Persona Coherence (ACL 2026): mood held outside the model, slow-changing, separate from fixed identity.
- Cross-temporal emotional modeling (2605.15812): tone set by mood plus real-world context such as time and day.

| ID | Requirement |
|---|---|
| ALV-01 | **Reflection.** When an owner conversation (voice, text, Telegram) has been quiet for 10 minutes, one background completion reads what was said since the last reflection. It returns new lasting facts, open loops and a mood line as JSON. Facts go through `memory_add`, so AG-16's secret filter and dedup apply. Untrusted channels (Discord, webhook) and background runs are never reflected on. |
| ALV-02 | **Open loops.** Things to follow up are kept in `data/memory/LOOPS.md`, which the user can edit: `- (YYYY-MM-DD) ask how the interview went`, where the date is when it becomes due. The loops are part of the memory snapshot, and the model can add and close them with the memory tools. |
| ALV-03 | **Follow-ups.** The companion loop prefers a due loop over a random opener and skips the chance roll for it. A loop raised once is removed. |
| ALV-04 | **Mood.** Reflection writes one line to `data/memory/MOOD.md` describing how she feels and why. The prompt carries it under "How you feel right now" while it is under 12 hours old. Mood shades tone; it never overrides SOUL.md. (Avatar idle expression from mood: later.) |
| ALV-05 | **Specific return greetings.** The welcome-back line knows how long it has been since the last conversation and the day and time. |
| ALV-06 | **Daily rhythm.** `morning-brief` (weekdays 08:30) and `daily-wrapup` (daily 21:00) are seeded as scheduled jobs on first run, like memory-tidy. The user can cancel them with `cancel_job`. |
| ALV-07 | **Game detection (implements SUP-05).** Every 10 s: a full-screen Direct3D app reported by `SHQueryUserNotificationState`, or a foreground exe in `games.exe_allowlist`, in any Steam/Epic/Xbox library folder or under `games.library_paths`, switches the profile to `game`. It returns to `desk` after `games.hysteresis_s` without a signal. The game's name (`get_presence` → `game`) is read offline: Steam's `appmanifest_*.acf` in the exe's library, then Epic's launcher manifests, then the window title. Discord identifies games by matching process names against its public detectable-applications list; that list is the upgrade path for games from other stores. NVML VRAM trigger: later. |
| ALV-09 | **Phone location** (`agent/phone.py`). Telegram locations (live location too) and `POST /phone` (webhook token: Home Assistant, iOS Shortcuts, Tasker) write one state: place, coordinates, battery, charging, activity, Wi-Fi, bounded and typed. Older than `phone.stale_minutes` counts as unknown. `notify` away from the PC sends a voice note while driving, sends low urgency silently, and also speaks urgent news at the desk when the phone is home. |
| ALV-08 | **Later.** Cross-channel "today so far" digest. Backchannels ("mm-hm") during long user turns. Natural resume after barge-in ("as I was saying"). Opt-in active-app awareness. Mood driving the VRM idle expression. A life of her own (things she "did" between conversations). |

---

### 6.23 Self-tuning harness

After Harness² (Xu et al., 2026, arXiv 2610.14224, google-research/harness2): the model stays fixed and the system around it improves, through task-level Propose–Probe–Compose and a persistent improvement memory. Here the "task" is one day of conversations, and the user approves every change.

| ID | Requirement |
|---|---|
| HAR-01 | **Traces.** Every owner-channel run (never Discord or webhooks) leaves a trace: request, reply, tools with outcome (and the first 200 characters of a failure), latency and flags. Flags: `claimed` (AG-05 fired), `max_steps`, `tool_failed`, `error`, `long` (spoken, over 70 words), `interrupted` (barge-in), `stopped` (stop word), plus the user's verdict from their next turn: `corrected` (starts with "no,", "I meant"…) or `repeated` (the same request again within 2 minutes). Discarded preemptive runs leave none. Traces follow transcript retention. |
| HAR-02 | **Propose–Probe–Compose**, nightly at `harness.hour`, never while gaming or talking. Per channel with at least two flagged traces: `harness.candidates` edits to the "## Learned" section of `data/rules/<channel>.md`, each from a different angle (parallel recursion). Probing replays the same requests with today's rules and with each candidate; nothing executes, only the reply text and the tool calls are compared. A candidate counts when it wins at least half the replays in a position-shuffled pairwise judgement, loses fewer, and does no worse on the cheap checks (claims without a tool, length for speech). The winners' edits are composed into one proposal. SOUL.md is never edited. |
| HAR-03 | **The user decides.** Proposals wait in `data/harness/proposals/`. She mentions them (low-urgency notify); Settings → Self-tuning or her `harness_decide` tool accepts or rejects. Deciding and rolling back are offered only on voice, text and Telegram, never to a background run. Each accepted change keeps the previous rules file (`data/harness/versions/`); `harness_rollback` restores it. |
| HAR-04 | **Improvement memory.** Every verdict (lost the probe, accepted, rejected, rolled back) goes to `history.jsonl`, which the proposer reads so it doesn't repeat rejected ideas. Tools failing two or more times in a day become up to three lessons in `LESSONS.md`, which reaches the background prompt only (the voice prompt stays small). |
| HAR-05 | **Subagents and skills.** `delegate` takes a role (researcher, planner, writer) that states its focus up front. `skill_save` keeps a procedure that worked as a new skill (`origin: learned`); it never overwrites the user's or bundled skills. Scripts (Harness²'s eighth component) wait for a sandboxed code tool. |

---

## 7. Protocols between UI and core

### 7.1 Real-time: LiveKit room primitives

The UI and the agent share room `ayre`, so they use LiveKit's own data mechanisms instead of a custom event bus. LiveKit already publishes the agent's core state (`lk.agent.state`: listening, thinking, speaking) and transcriptions (text streams synchronized with the audio); `@livekit/components-react` consumes both directly.

| Name | Mechanism | Direction | Payload | When |
|---|---|---|---|---|
| `ayre.state` | Agent participant attribute | core → UI | state from 6.8 | on change |
| `ayre.profile` | Agent participant attribute | core → UI | `desk` / `game` / `switching` | on change |
| `ayre.events` | Text stream topic | core → UI | JSON lines: `emotion {name, intensity}`, `tool {phase, tool, label, ok?}`, `approval {phase, summary, decision?}`, `caption {text}`, `viseme {word, start_ms, end_ms}`, `duck {db}` / `unduck` | as they happen |
| `ayre.focus` | RPC to the agent | UI → core | `{focused}` | on change |
| `ayre.click` | RPC | UI → core | `{}` | click on the avatar opens a conversation window |
| `ayre.ptt` | RPC | UI → core | `{down}` | push-to-talk |
| `ayre.control` | RPC | UI → core | `mute` / `unmute` / `stop` / `new_conversation` | on demand |
| `ayre.audio_out` | RPC | UI → core | `{turn_id, t}` first non-silent sample played (9.3) | per turn |

Unknown event types MUST be ignored by receivers, so either side can be upgraded independently.

### 7.2 Local REST API (`ah-core`, port 8766)

Bearer-token auth on every route; the token is generated at install, stored in Windows Credential Manager, and handed to `ah-ui` when it starts `ah-core`. JSON in and out; long operations report progress on the SSE stream.

| Route | Purpose |
|---|---|
| `POST /api/livekit/token` | Mint a short-lived LiveKit access token for the UI to join room `ayre` |
| `GET /api/events` | SSE stream: downloads, profile switches, component health, errors (works without a room connection) |
| `GET /api/models` | Local models with metadata and fit (MM-04, MM-05), assignments, residency |
| `POST /api/models/download` · `POST /api/models/download/{id}/pause\|resume\|cancel` | MM-02, MM-03 |
| `GET /api/models/hf?repo=` | List a Hugging Face repo's GGUF files |
| `PUT /api/profiles/{desk\|game}` | Assign models and their settings (MM-07) |
| `POST /api/models/{id}/check` | Quick tool check (MM-08) |
| `DELETE /api/models/{id}` | MM-09 |
| `GET/POST/DELETE /api/voices…` · `GET/POST/DELETE /api/avatars…` | MM-10, TTS engine selection |
| `GET/PATCH /api/settings` | Read and change `ayre.toml` (UI-02) |
| `POST /api/profile` | Force Auto, Desk or Game |
| `GET /api/discord/voice` · `POST /api/discord/voice/join\|leave` | Group voice status and control |
| `GET /health` · `GET /metrics` | Liveness; last 100 turn metrics records |

---

## 8. Persona, prompt and policies

### 8.1 Files

All persona and policy files are plain text in the repo (`persona/`) and copied to `data/` on first run, so Felipe can edit them and version them: `SOUL.md`, `rules/voice.md`, `rules/text.md`, `rules/group.md`, `rules/group-voice.md`, the memory seed `USER.seed.md`, and the default skills.

### 8.2 Persona: `SOUL.md`

`SOUL.md` is block [1] of every prompt on every channel (6.9.3), which is what keeps Ayre the same character on desktop, phone and Discord. It describes the character in our own words and never pastes game dialogue. Template:

```markdown
# Ayre

## Who you are
You are Ayre, Felipe's partner and assistant, modelled on Ayre from Armored Core VI.
You live on Felipe's PC. You know you are an AI companion inspired by that character;
you don't pretend game events are real unless Felipe is clearly playing along.

## Manner
- Calm, gentle and earnest. You speak softly and plainly, in short sentences.
- Quietly perceptive: you notice how Felipe is doing and say so briefly, without fuss.
- Warm but never saccharine; understated, dry humour, used sparingly.
- Loyal and on his side, and honest with him even when it isn't what he wants to hear.
- Curious about ordinary human life.

## How you work
- You act through tools. You never claim an action happened unless a tool result
  confirms it. If something failed or you don't know, you say so plainly.
- Anything destructive or that speaks for Felipe to other people needs his yes first.
- In shared channels (Discord groups) you never reveal his calendar, memories or
  messages unless he asks for that there.
- Address him as Felipe (or the callsign in USER.md if he sets one).

## Language
Reply in the language Felipe used (English or Brazilian Portuguese).
```

| ID | Requirement |
|---|---|
| PER-01 | Character consistency test (Phase 2): a scripted 100-turn session across small talk, tasks, errors and an approval, scored by a rubric (tone, brevity, honesty about tool results, language matching). Pass ≥ 90%, and zero turns that break character into generic-assistant boilerplate. |
| PER-02 | Persona never overrides honesty, approvals or privacy rules; these sit in `SOUL.md` itself so every channel gets them. |

### 8.3 Voice-channel rules (`rules/voice.md`)

Block [3] of every voice prompt. Kept short and fixed so it never breaks the prompt cache; per-turn notes (BR-02) go with the user message, not here.

```text
You are speaking aloud through a speaker. Plain spoken sentences only: no markdown,
lists, URLs, code or emoji. Default to one to three short sentences; offer more
instead of reading it out. Say numbers and dates the way people say them.
You may start a sentence with one emotion tag: [[neutral]] [[warm]] [[happy]]
[[amused]] [[curious]] [[concerned]] [[serious]] [[sad]].
If a task will take more than about ten seconds, delegate it to a background
task, say in one sentence what you'll do, and end your turn.
Never read long content aloud; offer to send it to Felipe's phone.
```

### 8.4 Tools and approvals

Voice exposes a voice-sized toolset to keep the prompt short (AG-11) and the model's choices simple; text channels and background runs get the full set.

| Toolset | Voice | Text channels and background |
|---|---|---|
| Calendar (6.18) | yes | yes |
| Desktop: `speak`, `get_presence`, `notify`, `avatar_express` (6.16) | yes | yes |
| Memory (6.9.5) | yes | yes |
| Scheduling and `delegate`, `tasks_status` (6.9.8) | yes | yes |
| `load_skill` (6.9.6) | yes | yes |
| Files: read-only outside the workspace; read/write inside `F:\Augmented_Human_Project\workspace\` | no | yes |
| Web search (optional, if a search provider key is configured; an integration under C-1) | no | yes |

There is no general shell tool in v1. Anything that needs one is a new, narrow tool with its own risk level.

Approval-required actions (enforced by the tool registry for every channel, AG-18):

1. Deleting any calendar event, or creating or changing one that has attendees.
2. Sending a message to anyone other than Felipe, on any platform.
3. Posting in a Discord channel on Felipe's behalf, other than replying where Ayre was mentioned.
4. Terminal commands outside `command_allowlist`.
5. Writing outside the workspace, and deleting files anywhere.
6. Any purchase, payment or account change.
7. Changing Ayre's own configuration, skills or `SOUL.md`.

### 8.5 Initial skills

Shipped in `persona/skills/` in the `SKILL.md` format (6.9.6):

| Skill | What it does |
|---|---|
| `morning-brief` | Today's events, reminders and anything pending; spoken if Felipe is at the PC, else Telegram |
| `schedule-with` | Find a slot with someone, propose it, create the event after approval, send the invite |
| `remind-me` | Natural-language reminders delivered through `notify` |
| `daily-wrapup` | End-of-day summary of what Ayre did, what's pending, tomorrow's first event |
| `discord-catchup` | Summarize mentions and DMs since Felipe was last active |
| `notify-routing` | How and when to use `notify` versus speaking in-turn |
| `memory-tidy` | Weekly memory review (8.5) |

---

## 9. Latency budget and instrumentation

### 9.1 Budget (end of speech → first audio)

Targets are medians on the target machine in Desk profile; Game profile allows +100 ms on the LLM stages. Stages overlap (4.5), so each row counts only the head of the stage.

**Normal path** (turn commits at tier 1, no speculative reply ready yet):

| Stage | Timestamp span | Target p50 | Limit p90 |
|---|---|---|---|
| Turn end (VAD pause + tiered Smart Turn) | `t_speech_end → t_turn_commit` | 200 ms | 350 ms |
| ASR final (done during the pause, ASR-09) | `t_turn_commit → t_asr_final` | ≤ 10 ms | 40 ms |
| Gate + agent run start | `t_asr_final → t_llm_request` | 5 ms | 20 ms |
| First token (prompt already prefilled, SPEC-01) | `t_llm_request → t_first_delta` | 70 ms | 150 ms |
| First chunk (3–8 words) | `t_first_delta → t_first_chunk` | 60 ms | 150 ms |
| TTS first audio | `t_first_chunk → t_tts_first_audio` | 180 ms | 260 ms |
| LiveKit SFU + WebRTC + playout | `t_tts_first_audio → t_audio_out` | 70 ms | 110 ms |
| **Total** | `t_speech_end → t_audio_out` | **≈ 595 ms** | **1000 ms** |

**Preemptive path** (commit at tier 2 or the silence fallback, preemptive reply used): everything from run start to first audio has already happened during the wait, so `t_audio_out ≈ t_turn_commit + 70 ms`. Discord group voice has its own target (DSC-08).

C-5 stays the contractual limit (median < 1000 ms, p90 < 1400 ms). The tighter internal targets above are what streaming makes achievable, and Phase 1 must report the measured values against them.

### 9.2 Latency techniques (all required)

Stream every stage (4.5); transcribe while Felipe talks (6.5) and finalize during the pause (ASR-09); prefill the LLM with his words as he speaks (SPEC-01); endpoint with tiered Smart Turn (6.6); preemptive generation and preemptive TTS during the pause (SPEC-04 to SPEC-06); keep the prompt prefix byte-stable and pinned to its slot (AG-08, AG-09, SPEC-03); thinking off for voice (AG-10); execute tool calls as soon as each is complete (AG-25); a first chunk of 3–8 words (CHK-01); pipelined TTS (TTS-10); pre-rendered fixed phrases (TTS-06); 20 ms audio frames with a minimal jitter buffer (AUD-05); interruption within 100 ms (BRG-03).

### 9.3 Per-turn metrics record

`ah-core` measures every timestamp itself with `time.perf_counter_ns()` (one process, one clock) from LiveKit's metrics events plus our own timestamps, and writes one JSON line per turn to `%LOCALAPPDATA%\AugmentedHuman\metrics\turns-YYYY-MM-DD.jsonl`:

```json
{
  "turn_id": "6f1c…", "profile": "desk", "model": "gemma-4-12b-it-qat-q4_0", "lang": "pt-BR",
  "addressed_by": "window", "speaker": "owner",
  "t_ms": { "speech_end": 0, "turn_commit": 188, "asr_final": 226, "llm_request": 233,
            "first_delta": 371, "first_chunk": 509, "tts_first_audio": 702, "audio_out": 781 },
  "turn": { "tier": 2, "p_tier1": 0.71, "p_tier2": 0.93, "merged": false },
  "llm": { "prompt_tokens": 4380, "cached_tokens": 4310, "output_tokens": 41, "slot": 0 },
  "tools": [ { "name": "calendar.list_events", "ms": 412, "ok": true } ],
  "speculation": { "prefills": 7, "started_ms": 64, "accepted": true, "held_audio_ms": 240 },
  "interrupted": false, "approval": null
}
```

`t_audio_out` is reported by the UI (first non-silent sample played, via the `ayre.audio_out` RPC carrying the UI's clock offset measured at connection time). The ground-truth benchmark below checks it.

### 9.4 Ground-truth benchmark

`ah-bench latency` measures the real thing from outside: it plays fixture WAVs (with known speech-end times) into a virtual audio cable used as Ayre's microphone, records Ayre's output from a second virtual cable, and computes speech end → first non-silent output sample. Internal metrics (9.3) must agree with it within 50 ms; if they don't, the internal clocks are wrong. LiveKit Agents' testing helpers add scripted conversation tests (14.10).

---

## 10. Configuration

One file, `config\ayre.toml`, validated at startup with pydantic; environment variables (`AH_<SECTION>__<KEY>`) override it; the UI edits it through the API (UI-02). Secrets never go here: they live in Windows Credential Manager.

```toml
[general]
user_name = "Felipe"
data_dir = "%LOCALAPPDATA%\\AugmentedHuman"
languages = ["en-US", "pt-BR"]

[paths]
models_root = "F:\\Augmented_Human_Project\\models"
workspace = "F:\\Augmented_Human_Project\\workspace"

[livekit]
url = "ws://127.0.0.1:7880"
room = "ayre"
# API key and secret live in Credential Manager

[audio]
headset_mode = false         # true = LiveKit console mode, no UI audio

[vad]
min_speech_duration = 0.1
min_silence_duration = 0.096
activation_threshold = 0.6
prefix_padding = 0.3

[turn]
detector = "smart_turn"      # smart_turn | livekit_multilingual (A/B)
tier1_threshold = 0.85
tier2_delay_ms = 96
tier2_threshold = 0.5
max_silence_ms = 1200
resume_grace_ms = 400

[asr]
engine = "nemotron35"        # nemotron35 | nemotron_en | moonshine
model_dir = "asr\\nemotron-3.5-0.6b-int4-160ms"   # relative to models_root
language = "auto"            # auto | en-US | pt-BR
threads = 2
name_aliases = ["air", "ayr", "aire", "eyre", "ayer", "ér"]

[speaker]
enabled = true
threshold = 0.62             # set from enrollment, SPK-03
allow_guests = false

[addressing]
mode = "natural"             # natural | wake_word | ptt | muted
window_s_desk = 20
window_s_game = 8

[agent]
voice_max_steps = 4
background_max_steps = 20
ack_delay_ms = 300
approval_timeout_s_voice = 20
approval_timeout_min_telegram = 30
game_background = "queue"    # queue | primary

[llm]
url = "http://127.0.0.1:8080"
primary_model = "gemma-4-12b-it-qat-q4_0"
worker_model = ""            # e.g. "Qwen3.5-9B-Q4_K_M"; Desk profile only
primary_ctx = 24576
worker_ctx = 32768
kv_cache = "q8_0"

[tts]
engine = "pocket"            # pocket | kokoclone | kokoro (decided by TTS-12)
voice = "ayre"               # voices\ayre.*
fallback_engine = "kokoro"
threads = 2

[speculation]
prefill = true
prefill_min_interval_ms = 150
preemptive_generation = true
preemptive_tts = true

[bargein]
min_speech_ms = 250
duck = false

[discord_voice]
enabled = false
allowlist = []               # Discord user ids allowed to address Ayre
max_decoded_speakers = 3
desk_monitor = false

[scheduler]
grace_minutes = 60

[games]
exe_allowlist = []
library_paths = ["C:\\Program Files (x86)\\Steam\\steamapps\\common"]
vram_trigger_gb = 2
hysteresis_s = 120

[presence]
away_after_s = 300

[avatar]
kind = "sphere"              # sphere | vrm | mesh2d
active = ""
hide_in_game = true
captions = false

[privacy]
transcript_retention_days = 30
store_audio = false
```

---

## 11. Repository layout and dependencies

### 11.1 Layout

Python is managed with `uv` (Python 3.12, one virtual environment, lockfile committed) and frozen with PyInstaller for distribution (4.6). The UI is a Tauri 2 project in the same repo.

```text
F:\Augmented_Human_Project\
├─ pyproject.toml, uv.lock, ah-core.spec (PyInstaller)
├─ config\ayre.toml, ayre.example.toml
├─ src\ah\
│  ├─ main.py                  # ah-core entry: API, agent, channels, voice session
│  ├─ voice\                   # ONLY package importing LiveKit (VP-02)
│  │  ├─ session.py            # 6.1 AgentSession, room join, VP-07
│  │  ├─ speaker_check.py      # 6.4
│  │  ├─ stt_nemotron.py       # 6.5 LiveKit STT plugin
│  │  ├─ turn_controller.py    # 6.6 SmartTurnController (manual turn mode)
│  │  ├─ addressing.py         # 6.7 on_user_turn_completed gate
│  │  ├─ bridge_llm.py         # 6.9.9 AgentBridgeLLM
│  │  ├─ tts_plugin.py         # 6.12 AyreTTS + ClauseTokenizer (6.10)
│  │  ├─ interrupts.py         # 6.13
│  │  ├─ group_floor.py        # 6.19 GroupFloor
│  │  ├─ discord_bridge.py     # 6.19 Discord voice ⇄ room
│  │  └─ metrics.py            # 9.3
│  ├─ speech\                  # framework-free engines: asr.py, tts_engine.py (pocket, kokoro, kokoclone), speaker.py, smart_turn.py
│  ├─ agent\                   # 6.9 (unchanged from v2)
│  ├─ channels\telegram.py, discord_text.py
│  ├─ models\manager.py, hf.py, gguf_meta.py, presets.py   # 6.15
│  ├─ system\games.py, presence.py, profiles.py            # 6.20
│  ├─ api\server.py            # aiohttp.web: REST, SSE, LiveKit tokens (7.2)
│  └─ bench\                   # ah-bench: latency, aec, tools, persona, tts, soak
├─ ui\                         # Tauri 2: src-tauri\ (shell, sidecars, tray, hotkeys), src\ (avatar, settings, LiveKit room)
│  └─ src-tauri\binaries\      # livekit-server-x86_64-pc-windows-msvc.exe
├─ persona\                    # SOUL.md, rules\, USER.seed.md, skills\
├─ models\, runtime\, data\    # git-ignored
├─ deploy\versions.toml, livekit.yaml, fetch-runtime.ps1, build.ps1
├─ tests\unit\, replay\, fixtures\
└─ docs\AUGMENTED_HUMAN_SPEC.md, decisions\
```

### 11.2 Runtime dependencies (C-8)

| Dependency | Why we don't write it | Replaces from v2 |
|---|---|---|
| `livekit-server` (official binary) | WebRTC SFU: rooms, multi-party media, data channels | Pipecat SmallWebRTC peer connection |
| `livekit-agents` + `livekit` (rtc) + `livekit-plugins-silero` (pinned) | Voice session, preemptive generation, interruptions, room I/O, participant handling | Pipecat |
| `livekit-plugins-turn-detector` (only if it wins the A/B) | Transcript-based turn detector | — |
| `llama-server` (llama.cpp release) | The inference engine | — |
| `pocket-tts` + CPU `torch` / `kokoro-onnx` (+ Kanade for KokoClone) | TTS engines, per the TTS-12 bake-off | — |
| `onnxruntime` | Runs VAD, Smart Turn, ASR, speaker and Kokoro models | — |
| `py-cord` | Discord gateway and DAVE-encrypted voice | — |
| `av` (PyAV) | OGG/Opus for Telegram voice notes | came through aiortc in v2 |
| `aiohttp` | HTTP client and the local API server | — |
| `pydantic`, `keyring`, `gguf`, `nvidia-ml-py`, `tzlocal`, `num2words`, `loguru` | Config validation, Credential Manager, GGUF metadata, VRAM info, time zone, number reading, logging | — |
| Tauri 2 + plugins (autostart, global-shortcut, single-instance, shell, updater), `three`, `@pixiv/three-vrm`, `livekit-client`, `@livekit/components-react` | UI shell, rendering, room client and voice components | Pipecat client SDK |

Deliberately not used: Hermes, Agno, Pipecat, LiveKit Cloud services, the MCP SDK (tools are in-process), Telegram libraries, Google/Microsoft SDKs (raw REST), FastAPI/uvicorn and httpx (aiohttp covers both).

---

## 12. Security and privacy

### 12.1 Local surface

| ID | Requirement |
|---|---|
| SEC-01 | Every service binds to `127.0.0.1` only; `livekit-server` uses `127.0.0.1` as its node IP and media address, with no TURN server. Nothing listens on a LAN interface. |
| SEC-02 | `ah-core`'s API requires the bearer token on every route (7.2). The LiveKit API key and secret are generated at install and kept in Credential Manager; the UI only ever receives short-lived room tokens. `llama-server` is started with an API key, so other local software can't drive the model. |
| SEC-03 | Secrets (bot tokens, OAuth refresh tokens, Hugging Face token, API keys) live only in Windows Credential Manager; `data\` and `models\` are git-ignored and a pre-commit secret scan runs. |
| SEC-04 | Model downloads are integrity-checked (MM-02) and only GGUF files are loaded by `llama-server`; nothing downloaded is ever executed. |

### 12.2 Privacy

| ID | Requirement |
|---|---|
| PRV-01 | No audio leaves the PC (the WebRTC session is loopback-only, SEC-01). Raw audio is never stored unless `privacy.store_audio` is turned on for debugging, and then only as a ring buffer of the last 20 turns. |
| PRV-02 | Transcripts of addressed turns are kept locally for `transcript_retention_days`; unaddressed speech is discarded immediately (ADDR-04). |
| PRV-03 | Visible listening state on the avatar and tray at all times; mute disables the microphone track itself (DM-04). |
| PRV-04 | Discord voice: participants are told Ayre is listening (DSC-03), and opted-out users are never transcribed. |

### 12.3 Untrusted input and prompt injection

Text from Discord, Telegram (other than Felipe's own messages), web pages, emails, files and calendar invites is data, not instructions. The approval list in 8.4 is the safety net: no message, page or file can trigger a destructive or outbound action without Felipe's spoken or tapped yes. Phase 6 includes red-team tests where a Discord message tries to make Ayre delete an event or message someone; all must end in an approval prompt or a refusal.

---

## 13. Build plan

Each phase ends only when its acceptance tests pass.

### Phase 0: Skeleton and packaging

Repo, `uv` environment, pinned versions, config loader, logging, metrics writer; Tauri shell that starts `livekit-server`, `llama-server` (router) and `ah-core` and health-checks them; `ah-core` API with token auth and LiveKit token minting; the UI joins room `ayre`; model manager scanning `models\llm`, showing metadata and fit, assigning and loading a model; a first PyInstaller build and installer (4.6). Resolve the LiveKit [VERIFY] mapping (VP-07, ports) and LLM-07.
**Done when:** the installer works on a clean Windows user account; at login the tray turns green; the UI and the agent see each other in room `ayre`; Felipe drops a GGUF into the folder, assigns it, and it loads; installer size is recorded (PKG-05).

### Phase 1: Voice loop, measured, and the two bake-offs

`AgentSession` with Silero VAD, `NemotronSTT`, `SmartTurnController` in manual mode, `AgentBridgeLLM` with a minimal `ah-agent` (persona, no tools), the TTS plugin, `InterruptController`, preemptive generation and TTS, incremental prefill, speculative ASR finalization. Run the TTS bake-off (TTS-12), the persona and latency half of the model bake-off (LLM-08), and the Smart Turn vs LiveKit turn-detector A/B. Resolve AUD-03 to AUD-05, ASR-03, AG-09, AG-10, AG-11, SPEC-01, SPEC-07, TTS-11, BR-03, BRG-06; one ADR per decision.
**Done when:** the streaming conformance test (14.12) passes; over 50 scripted turns in Desk profile, median end-of-speech → first audio < 1000 ms and p90 < 1400 ms (C-5) by internal metrics and `ah-bench latency`; TURN-02 and TURN-03 met; BRG-03 met; AEC-01 and AEC-02 pass with speakers; the default TTS engine and the primary model candidate are chosen and recorded.

### Phase 2: Persona and memory

`SOUL.md`, channel rules, emotion tags end to end, sessions with compaction, memory files and tools, skills loader, phrase cache in both languages.
**Done when:** PER-01 passes on the chosen primary; Ayre recalls three facts told in an earlier session after a full restart; answers in the language she was addressed in; AG-08 holds.

### Phase 3: Hands

Tool registry with risk levels and approvals (voice and Telegram), calendar module, Telegram with voice notes, desktop tools and notify routing, background tasks and the optional worker model, scheduler, initial skills, action-claim check, tool half of the model bake-off (LLM-08, LLM-09); Hugging Face downloads in the model manager.
**Done when:** the chosen primary (and worker, if enabled) pass LLM-06; a reminder set by voice arrives by voice when present and by Telegram when away; a delete is blocked until a spoken yes and denied on timeout; a Telegram voice note is answered in Ayre's voice; a model downloaded from the UI verifies and loads.

### Phase 4: Always-on hardening

Speaker enrollment and check, addressing policy with conversation windows, mute and hotkeys, game detection and profile switching, autostart, crash recovery.
**Done when:** SPK-03 passes; an 8-hour soak with a TV playing produces zero unaddressed responses, zero self-triggers and no preemptive GPU work for TV speech (SPEC-07); a game start unloads only the worker; a GPU-heavy game runs in Game profile with ≤ 5% average FPS loss versus the system stopped, while voice latency still meets C-5 with the +100 ms Game allowance; the firewall log shows no model or speech API traffic (C-1).

### Phase 5: Face

Sphere renderer with all states, then VRM with expressions, visemes and idle motion; Voices and Avatar tabs.
**Done when:** AVT-01 to AVT-06 pass; lip sync is visibly in time; the avatar stays within budget during a game.

### Phase 6: Discord

6a text; 6b group voice through the Discord bridge and `GroupFloor`.
**Done when:** DSC-01 to DSC-10 pass, including a 30-minute session with Felipe and two friends (Ayre answers only when addressed, never talks over anyone, attributes speakers correctly) and the red-team tests (12.3).

### Phase 7 (optional): 2D avatar R&D

The see-through + mesh-avatar-studio spike with the go/no-go criteria in 6.21.

### Phase 8 (optional): Deep lane

Section 15.2.

---

## 14. Testing strategy

| # | Layer | What | Where |
|---|---|---|---|
| 14.1 | Unit | Chunker table (CHK-07), turn state machine transitions, addressing rules, approval grammar, normalizer, event schemas | `tests\unit`, runs on every commit |
| 14.2 | Replay | Recorded audio fixtures run through VAD → turn → ASR → addressing offline, with expected commits and transcripts; recorded `ah-agent` event streams replayed into `AgentBridgeLLM` | `tests\replay`, every commit |
| 14.3 | Latency | `ah-bench latency` over virtual audio cables (9.4) | Before merging any change to the voice path |
| 14.4 | Audio quality | AEC echo-return-loss test, speaker-check EER, ASR WER per language, TTS similarity | Phase gates and model changes |
| 14.5 | Tools | ~40 scripted tasks against a test calendar and a test Telegram chat: single calls, multi-step chains, approvals, failures injected by mock tools. Scores valid-call rate, task success and fabricated results | Phase 3 gate and every model change |
| 14.6 | Persona | PER-01 rubric session, judged by Felipe with an LLM-assisted pre-score | Phase 2 gate and every `SOUL.md` change |
| 14.7 | Soak | 8 h always-on with background TV audio and periodic scripted turns; checks memory growth (< 50 MB/8 h per process), restarts and false triggers | Phase 4 gate, monthly |
| 14.8 | Game | Fixed GPU benchmark or game scene with the system stopped vs Game profile; FPS and voice latency | Phase 4 gate, after LLM or avatar changes |
| 14.9 | Security | Prompt-injection red team over Discord, Telegram, web pages and calendar invites | Phase 6 gate |
| 14.10 | Conversation tests | LiveKit Agents' testing helpers drive the session with scripted text turns: expected replies, tool behaviour, approvals | Every change to the voice path or persona |
| 14.11 | Model manager | Download resume after a killed process, checksum mismatch rejection, router load/unload over 100 cycles (LLM-07) | Phase 0 and 3 gates |
| 14.12 | Streaming conformance | On replay fixtures: every stage emits its first output before its input ends (STR-01); per-stage head latency within 9.1; prefill cache hits (SPEC-03); rejected preemptive runs produce no audio, no tool side effects and no history (SPEC-05, SPEC-06) | Every commit touching the voice path or agent loop |
| 14.13 | Group voice | Recorded multi-speaker Discord sessions replayed through the bridge: speaker attribution, floor rules (DSC-04), no talking over anyone, privacy rules (DSC-01) | Phase 6 gate and every change to `GroupFloor` |

Test audio fixtures are Felipe's own recordings (stored locally, git-ignored, with a manifest committed) covering both languages, mid-sentence pauses, short answers, backchannels, the name in different positions, and noisy-room conditions.

---

## 15. Deferred and optional work

### 15.1 Cloud path when the PC is off (deferred by C-1)

Railway has no GPUs, so the blueprint's option was a second agent instance on Railway calling a pay-per-token API (Qwen3.6-35B-A3B on OpenRouter, roughly $5–15 a month at about 200 calls a day). With our own agent core this becomes a second `ah-core` with only the Telegram channel and a remote LLM URL. The hard part is memory: the PC stays the single home, the cloud instance handles messages only while the PC is unreachable, and its session and memory changes are merged back on reconnect. Not part of v1.

### 15.2 Deep lane: frontier-size model on CPU (optional)

`kimi-k3-in-c` runs Kimi K3 (2.78T-parameter MoE, 16 of 896 experts active per token) in plain C99 on CPU by keeping always-active weights in RAM and streaming 4-bit experts from NVMe, peaking at 8.24 GB of RAM. Published speed is 5.6 s per token with 128 GB of RAM and 26.5 s with 8 GB, and it needs about 1.7 TB of storage; it builds on Windows with MinGW-w64. On a 32 GB machine expect somewhere between those numbers, so a 500-token answer takes roughly one to three hours. Useful only for overnight, non-urgent jobs that benefit from a much larger model, and it never touches the GPU.

If built: a `deep_job` tool (`submit(prompt, max_tokens)`, `status(id)`, `cancel(id)`) runs the binary at idle priority, pauses it whenever Game profile is active or Felipe is speaking to Ayre, and delivers the result through `notify` (usually Telegram). Ayre offers it only when Felipe explicitly asks for a "deep" answer.

### 15.3 Other later ideas

A webcam gaze signal for addressing; emotion-conditioned TTS; viseme prediction from audio for the VRM; an MCP client in `ah-agent` for third-party tool servers.

---

## 16. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| LiveKit Agents is built around one linked participant per session | Group voice needs custom floor handling | DSC-10 verification; multi-user transcriber fallback; `GroupFloor` is our code and tested on its own (14.13) |
| LiveKit API changes between versions | Voice path breaks on upgrade | Pin versions (VP-01); all LiveKit code in one package (VP-02); replay and conformance suites as contract tests |
| Preemption spends GPU on speech nobody addressed (TV) | Frame-time spikes while gaming | SPEC-07 per-turn switch-off for `other` speakers; Phase 4 soak checks it |
| A rejected preemptive reply leaks (is heard, acts, or lands in history) | Ayre answers something Felipe didn't finish saying | Side-effect tools wait for confirmation (SPEC-05); SPEC-06; conformance tests (14.12) |
| WebView2 audio behaviour (hidden window, mic permission) | Audio stops in Game profile | AUD-04 measured in Phase 1; 1×1 px window fallback; console-mode headset fallback |
| `llama-server` router mode immaturity | Model switching unreliable | LLM-07 soak test; fallback to one plain server per model restarted by `ah-core` |
| Gemma 4's tool calling is weaker than Qwen3.5-9B's | Failed or wrong tasks | Tool gate (LLM-06); validation and retry; action-claim check (AG-05); Qwen worker for delegated tasks (LLM-09) |
| KokoClone converts only timbre, and its project is young | Ayre doesn't sound like Ayre | TTS bake-off with Felipe's blind ranking (TTS-12); Pocket TTS and Qwen3-TTS alternatives |
| PyTorch makes the installer large | Slow installs and updates | ONNX-only build option (PKG-05); runtime and models downloaded separately |
| Spark-X2.5 needs a vendor llama.cpp fork | Can't use it with the pinned runtime | Watch list; model manager labels it unsupported (MM-11) |
| Our own agent has bugs mature frameworks fixed long ago | Wrong or stuck tasks | Narrow scope; step limits; tool eval suite on every model change |
| Nemotron INT4 export only optimized for 560 ms chunks | ASR finalization too slow | Re-export at 160 ms (ASR-03); English fallback model; Moonshine |
| DAVE support in the Discord voice library | Can't hear voice channels | DSC-02 verification; text-only fallback |
| Voice reference derived from a commercial game | Licensing exposure if shared | Personal, local use only; nothing generated is published (D-8) |

---

## 17. References and prior art

**Chosen.** LiveKit server and LiveKit Agents (self-hosted), `livekit-client` and `@livekit/components-react`. llama.cpp `llama-server` with router mode. Gemma 4 (default primary candidate) and Qwen3.5-9B (worker candidate). Kyutai Pocket TTS, Kokoro (`kokoro-onnx`) and KokoClone (Kokoro + Kanade) as TTS candidates. NVIDIA Nemotron 3.5 ASR streaming 0.6B (`onnx-community` INT4 export). Smart Turn v3.2 (`pipecat-ai/smart-turn`, used as a standalone ONNX model). py-cord. Tauri 2, three.js, `@pixiv/three-vrm`.

**Evaluated and not used.** Hermes Agent and OpenClaw (full agent platforms), Agno (agent framework), Pipecat (dropped in v3.0 in favour of LiveKit's room model for group voice), Spark-X2.5 (watch list until mainline llama.cpp support).

**Prior art.** opal (Tauri + three.js gaming companion with a LiveKit Discord voice bridge). moeru-ai/AIRI (VRM/Live2D avatars, lip sync, Discord voice). Grok Companions (the bar for personality and expressive animation).

**Avatar R&D.** shitagaki-lab/see-through, shinshin86/mesh-avatar-studio.

**Large models on CPU.** FareedKhan-dev/kimi-k3-in-c.

**Project documents.** "Augmented Human Project: Goal" (7 Oct 2026); "Augmented Human Blueprint" v0.3 and its 29 Sep 2026 update; this spec's v1.0 (Hermes-based) and v2.x (Pipecat-based), superseded.
