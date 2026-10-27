# Model requirements

What a language model must do to run Augmented Human. These are the hard constraints for picking a model. Everything
here comes from how the system works and was measured on this PC (RTX 4090, 24 GB) on 2026-10-27.

The prompts are written for **any** model. Nothing in them is tuned to one family, and nothing will be: a model that
needs special wording to work fails this spec. Template quirks are handled in the runtime instead (see
[Prompt shape](#2-prompt-shape-and-caching)), automatically and for any model that has them.

---

## 1. Runtime and format

| Requirement | Why |
|---|---|
| **GGUF**, loadable by the bundled llama.cpp `llama-server` (router mode) | The embedded runtime. LM Studio and OpenAI-compatible APIs also work, but the GGUF path is the default. |
| **A chat template with tool support** (`tokenizer.chat_template` in the GGUF) | Tools go through the template (`--jinja`). No template, no tools: the Models tab marks it "chat only". |
| **OpenAI-style function calling**: `tool_calls` with valid JSON `arguments` | Every action (calendar, Telegram, Steam, board, jobs) is a tool call. Free-text "calls" are never executed. |
| **Quantization**: Q4_K_M or better (QAT Q4_0 accepted) | Lower quants break tool-call JSON more often. |
| **A non-thinking mode**, or no thinking at all | Voice switches reasoning off (`enable_thinking: false` / `reasoning_effort: none`) for speed. A model that must think before every answer is too slow for voice. |
| **English and Brazilian Portuguese** | The user speaks both, often mid-sentence; replies follow the user's language. |

## 2. Prompt shape and caching

Every request has the same shape, and only the end changes from turn to turn:

```
[system: persona SOUL.md + rules for the channel + standing instructions]   ~3k tokens   fixed
[tools: ~78 definitions (52 built-in + MCP modules)]                       ~15k tokens  fixed
[history since the last summary]                                            grows, then compacts
[user: "[Now: …live context…]" + the message]                               new every turn
```

- **About 18,500 tokens of fixed prefix.** It **must** stay cached, or every turn re-reads it: about 5.8 s on a 24B model
  before the first word, and about 0.5–0.8 s when cached (measured).
- **The tool list must render at a fixed place, before the history.** Templates that put it before the *last* user
  message (Mistral's does) break the cache every turn. The runtime detects that pattern and loads a patched copy of
  the template that puts the tools first (`models_manager.tools_first`). A template that breaks the prefix in some other
  way (dates, random ids, reordered tools) has to be fixed the same way before the model qualifies.
- **Context: 49,152 tokens, shared by 3 slots** (`kv-unified`): voice, conversations (text, Telegram, Discord) and
  background work each keep their own cached prompt. Below about 40k, the slots evict each other.
- **The cache is warmed** right after a model loads and when the persona changes, so even the first turn hits it.
- History is compacted into a summary past **2,500 tokens on voice** and **8,000 on text**, keeping the last 6 messages.

## 3. Footprint (VRAM)

| Budget | Limit | Covers |
|---|---|---|
| **Desk** | 22 GB total | weights + KV cache for 49,152 tokens (q8_0) + about 0.6 GB overhead |
| **Gaming** | 10 GB total | the game model, next to a game holding the rest of the GPU |
| Also on the GPU | about 2–3.5 GB | speech recognition, the UI, and TTS when a GPU voice engine runs |

- The Models tab estimates each model's VRAM from its GGUF header (weights + KV for the configured context) and tags it
  **Fits game / Fits desk / Too large**.
- Measured: Mistral Small 3.2 24B Q4_K_M at 49k context: 20.6 GB on the card in total.
- Models with sliding-window or hybrid attention (Gemma 4, Qwen 3.5/3.6) need far less KV per token than dense full
  attention, so they fit long contexts more easily.

## 4. Speed

| Measure | Minimum | Target | Why |
|---|---|---|---|
| Generation | 25 tok/s | 40+ tok/s | A 30-word spoken reply should finish while the first sentence plays. |
| Prompt processing (uncached) | 2,000 tok/s | 3,000+ tok/s | Cold turns and new conversations read the whole ~18.5k prefix. |
| Voice: first words (cached) | under 2 s | under 1 s | From the end of your sentence to the first audio, including TTS. |
| Voice reply length | up to 400 tokens | 1–3 sentences | Short replies; a longer answer goes to Telegram or the canvas. |

Measured: Mistral Small 3.2 24B: 44–45 tok/s generation, 3,200 tok/s prompt processing. Gemma 4 12B: about 46 tok/s and
roughly twice the prompt speed.

## 5. Tool use: hard requirements

The deciding test. A model that role-plays beautifully but calls tools badly breaks reminders, the calendar and
everything else.

1. **Calls the tool instead of describing the action.** "I've sent it", "I'll check now" or "Initiating research…"
   with no tool call is a failure. The agent catches these claims and asks again once, but a model that needs that
   on most turns is unusable.
2. **Picks the right tool from about 78**, including when told in Portuguese, and without being told the tool's name.
3. **Valid JSON arguments, every time**, including long string arguments (a message to send). Arguments over the voice
   output cap are retried once with more room, but malformed JSON is a failure.
4. **Multi-step**: up to 4 tool steps in voice, 20 in background work. It reads a result, then acts on it (find the
   friends → send the list).
5. **Never invents tools or paths**: no made-up file paths, endpoints or tool names. (Mistral on 2026-10-27: read
   `workspace\inbox\*.eml`, which doesn't exist.)
6. **Says failures plainly**, in one sentence, never "Sorry, something went wrong" for a tool error it can explain.
7. **Follows tiny output formats**: initiative answers `DO: …`, `SAY: …` or `NONE`; webhooks `URGENT: …` or `SKIP`.
   Reasoning out loud instead of the format fails (it gets dropped, but the turn is lost).

## 6. Role-play and character

- **Stays in character** across long sessions: the persona's SOUL.md is the first block of every prompt. It never says
  it's an AI playing the character, and never slips into an assistant voice.
- **Emotion tag at the start of voice replies**, `[[neutral]]`, `[[warm]]`… (stripped before speech, drives the
  avatar). Missing tags are tolerated; tags spoken aloud are not.
- **Short, spoken style on voice**: no lists, no markdown, no URLs, numbers said the way people say them.
- **Character over compliance in tone, never in facts**: in-character phrasing, real tool results.

## 7. Long-running and autonomous work

- **Background tasks** (delegate, jobs, initiative): up to 20 steps, 2,048 output tokens per step, a self-contained
  task with no conversation history. It must plan, call tools, check results and finish with a usable answer.
- **Reports**: a Markdown report with headings, then a 2–3 sentence spoken summary of it.
- **Goal and board work**: reads goals, splits tasks into cards, moves them, closes them, across days.
- **Honest under failure**: when every attempt fails, it says so (initiative work that fails isn't announced).
- **Knows when to start over**: calls `fresh_start` when it's going in circles, rather than repeating itself.

## 8. How to test a candidate

1. Download the Q4_K_M GGUF in **Settings → Models → Get models** and check its fit tag.
2. Set it as the desk model. After it loads, the log shows `prompt cache warmed`.
3. In the console, three short questions in a row: **Settings → Budget** should show over 90% of the input from cache,
   and replies under 1 s.
4. Ask by voice, in Portuguese and English, without naming tools:
   - "Who of my Steam friends is online, and what are they playing?" (`steam_friends`)
   - "Send that list to my Telegram." (`send_to_me`, a long string argument)
   - "How's your status?" (`self_check`)
   - "Remind me to stretch in 10 minutes." (`schedule`)
5. Check **Settings → Self-tuning / Logs** for runs flagged `claimed`, `tool_failed` or `truncated`. More than one in
   ten is a fail.
6. Leave it for an evening: initiative should say little, and only `SAY:` lines; background work shouldn't announce
   failures.

---

## Current candidates (2026-10-27)

Q4_K_M file sizes (GiB). "Measured" means tested on this PC with this system; the rest come from public benchmarks and still need
section 8.

| Model | Size | Fits | Tools | Role-play | Long tasks | Status |
|---|---|---|---|---|---|---|
| **Gemma 4 12B** (it / QAT) | 6.5–6.9 GB | game, desk | good (τ2 69.0) | good | good | **Measured baseline.** Fast, reliable tools in voice. Default gaming model. |
| **Qwen 3.6 27B** | 15.7 GB | desk (19.6 GB at 49k) | **strong in voice** (tested by the user, 2026-10-27) | good | very good | **Measured. Recommended desk model.** Hybrid attention: only 16 of 64 layers keep a KV cache. |
| **Qwen 3.5 27B** | ~15.7 GB | desk | strong (BFCL v4 ~68.5) | top open model on BenchLM's role-play board (95) | good | Not downloaded. Strong role-play pick. |
| **Mistral Small 3.2 24B** | 13.3 GB | desk | **weak in voice** (measured: answered without tools) | good | fair | **Measured.** Cache fixed by the template patch, but it avoids tools. Text and role-play only. |
| **Qwen 3.8 27B** | 15.7 GB | desk | unverified | unverified | unverified | Downloaded; no trusted benchmarks yet. Test with section 8. |
| **Gemma 4 26B-A4B** (mixture of experts) | ~16 GB | desk | ≈ Gemma 4 12B (τ2 68.2) | good | good | Faster, but no smarter at tools than the 12B. |
| **Qwen 3.6 35B-A3B** (mixture of experts) | 19.7 GB | too large | strong | good | very good | Doesn't fit next to speech and voice on 24 GB at 49k context. |
| **Qwen 3.5 9B** | 5.2 GB | game | fair | fair | fair | Light gaming fallback. |
| **LFM2.5-24B-A2B** (Liquid) | ~15 GB | desk | advertised, unverified | unknown | unknown | Trending on Hugging Face (185k downloads, 2026-10-27). Worth a section 8 test. |
| **GLM-4.7-Flash** (30B-A3B, mixture of experts) | ~18 GB | desk | strong (τ²-Bench 79.5, vendor) | unknown | good | MIT licence; fast like the 35B-A3B. Next to try after Qwen. |
| **gpt-oss-20b** | ~12 GB | desk | good (native function calling) | weak (flat, assistant voice) | good | Fast and light; tools first, character second. |
| **Nemotron 3.5 Bolt E4B** (NVIDIA) | ~4–5 GB | game | unverified | unknown | unknown | Trending, 8B-class: a candidate gaming model next to Gemma 4 12B. |
| **Nanbeige4.3-33B** | ~20 GB | probably too large | unverified | unknown | unknown | Trending, released this week; no independent numbers yet. |
| *Abliterated / "uncensored" fine-tunes* (Qwen 3.8 27B Heretic, OBLITERATED…) | — | — | usually worse | varies | worse | Popular on the trending page, but removing refusals often breaks tool calling and the chat template. Not recommended. |

Sources: Hugging Face trending GGUF models (2026-10-19 and 2026-10-27), localllm.in / runaihome.com / vdf.ai 24 GB
roundups (October 2026), BenchLM role-play and open-source boards (2026-10-23), BFCL v4
aggregators, the Gemma 4 model card, and the Qwen 3.6 release notes. Aggregators disagree; treat the numbers as
indicative and section 8 as the deciding test.
