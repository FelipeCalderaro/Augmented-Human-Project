# Model access when distributing the app

What the app downloads, from where, and how to handle the one gated model (Pocket TTS voice cloning) once
other people install it. Verified on 2026-10-08 with `pocket-tts` 3.3.0.

## What is downloaded, and from where

| Component | Source | Access | License | When |
|---|---|---|---|---|
| llama.cpp `llama-server` + CUDA runtime | GitHub releases, `ggml-org/llama.cpp` | public | MIT | first run (`deploy/fetch-runtime.ps1`, PKG-01) |
| `livekit-server` | GitHub releases, `livekit/livekit` | public | Apache-2.0 | bundled as a Tauri sidecar |
| LLM (GGUF) | Hugging Face, chosen by the user | depends on the repo | per model | from the model manager (MM-02) |
| ASR: Nemotron 3.5 streaming INT4 | HF `onnx-community/nemotron-3.5-asr-streaming-0.6b-onnx-int4` | public | MIT (per its card) | first run |
| TTS: Kokoro v1.0 | GitHub releases, `thewh1teagle/kokoro-onnx` | public | Apache-2.0 | first use of Kokoro |
| TTS: Pocket TTS, **no cloning** | HF `kyutai/pocket-tts-without-voice-cloning` | public | CC-BY-4.0 | first use of Pocket |
| TTS: Pocket TTS, **cloning** | HF `kyutai/pocket-tts` | **gated** (auto-approved after accepting terms) | CC-BY-4.0 + use policy | only to clone a voice from a clip |
| Pocket stock voices | HF `kyutai/tts-voices` | public | per voice (see that repo) | when a stock voice is used |
| TTS: Fun-CosyVoice3 (optional, GPU) | HF `FunAudioLLM/Fun-CosyVoice3-0.5B-2512` | public | see its card | `deploy/setup-cosyvoice.ps1` |

Hugging Face downloads land in the user's Hugging Face cache (`%USERPROFILE%\.cache\huggingface`, or
`HF_HOME`). Nothing is downloaded without the user starting it, except the first-run set above (MM-03).

## The gated part, precisely

`TTSModel.load_model()` first tries the cloning weights in `kyutai/pocket-tts`. Without access it falls
back **silently** to `kyutai/pocket-tts-without-voice-cloning` and sets `has_voice_cloning = False`; turning a
`.wav` into a voice then fails with Kyutai's message ("go to https://huggingface.co/kyutai/pocket-tts and
accept the terms, then make sure you're logged in locally"). The library's own CLI behaves the same way.

What needs the gated weights, and what doesn't:

| Action | Needs `kyutai/pocket-tts` access |
|---|---|
| Speak with a stock voice (`alba`, …) | no |
| Speak with an **exported voice state** (`<voice>.pocket-<language>.safetensors`) | **no**: verified, the state loads on the no-cloning weights and generates normally |
| Turn a reference clip (`.wav`) into a voice state | **yes**, once per voice and language |

The app exports a state the first time it clones a clip (TTS-02) and afterwards only reads the file.

Kyutai's access conditions: sharing contact information, and a prohibited-use policy that forbids, among other
things, "voice impersonation or cloning without explicit and lawful consent" and presenting generated audio as
genuine recordings of real people. Every distribution option below has to keep that policy in front of the
person who clones a voice.

## Options for a distributed build

### A. Ship the voices you provide as exported states (do this in any case)

For every persona that ships with the app, export its voice states on your machine (with your own access)
and include the `.safetensors` files in the installer or the persona package:

```bash
uv run python -X utf8 -c "from ah import config; from ah.speech.tts_engine import PocketEngine; PocketEngine(config.load())"
```

That writes `models\voices\<voice>.pocket-english.safetensors` and `…-portuguese.safetensors` (one per
configured language). End users then hear those voices with **no Hugging Face account at all**. Only ship
voices you have the right to use: the reference clip's owner must have consented (Kyutai's policy, and
plain law), and the clip's own license must allow it.

### B. Let each user unlock cloning with their own Hugging Face access (recommended for custom voices)

The user accepts Kyutai's terms themselves, which is what the gate is for. Flow for the first-run wizard /
Settings → Voices:

1. Explain why: cloning a voice from a clip needs Kyutai's cloning model; it is free, but Kyutai requires
   accepting their terms, including the consent rule above.
2. Open https://huggingface.co/kyutai/pocket-tts in the browser; the user signs in (or signs up) and clicks
   "Agree and access repository". Approval is automatic.
3. The user creates a **fine-grained, read-only** token at https://huggingface.co/settings/tokens with only
   "Read access to contents of all public gated repos you can access", and pastes it into the app.
4. The app stores the token in **Windows Credential Manager** (`keyring`, as MM-02 and SEC-03 require), never
   in `ayre.toml`, `.env` or logs, and passes it to ah-core as `HF_TOKEN` for the download only.
5. The app verifies with `huggingface_hub.whoami()` and a HEAD request on the cloning weights (401 = terms
   not accepted yet), then clones the user's clip and exports the state. From then on the token is no longer
   needed for that voice; the user may delete it.

Developer shortcut, equivalent to steps 3–4 for one machine:

```bash
uv run hf auth login
```

(This stores the token in `%USERPROFILE%\.cache\huggingface\token` instead of Credential Manager; fine for
development, not for the installed app.)

Users who skip this still get the stock voices and every voice shipped as an exported state (option A).

### C. Mirror the cloning weights inside the installer (only after checking with Kyutai)

CC-BY-4.0 permits redistribution with attribution, so technically the weights could be bundled and loaded
from disk (Pocket accepts a local `--config` YAML whose `weights_path` points at a local file; set
`HF_HUB_OFFLINE=1` so nothing is fetched). But the gate is how Kyutai makes each user accept the use policy;
mirroring removes that step. Do not ship this without written confirmation from Kyutai, and if you do, show
the use policy and require acceptance in the app before the first clone, and include the attribution.

## Build and release checklist

- [ ] Export voice states for every bundled persona (option A); ship them, not the raw clips, unless the
      clip's license allows redistribution.
- [ ] Do not ship anyone's Hugging Face token, `.env`, or `%USERPROFILE%\.cache\huggingface`.
- [ ] Implement option B's token step with Credential Manager before the first public build.
- [ ] Credit Kyutai (CC-BY-4.0 attribution) in Settings → About and the installer license page.
- [ ] Record the pinned model revisions in `deploy/versions.toml` (PKG-03); `pocket-tts` pins its own weight
      revisions in its YAML configs (`…@<commit>`), so the library version decides them.
- [ ] Test the first run on a clean Windows account with **no** Hugging Face login: the app must start, speak
      the shipped voices, and explain how to unlock cloning instead of failing.
