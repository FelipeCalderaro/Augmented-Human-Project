// Human labels, hints and choices for config/ah.toml keys (UX layer of the Settings editor).
// Keys not listed here still show, under "Advanced", with their raw name.

export type Opt = { value: string | number; label: string; group?: string; note?: string };
export type Meta = {
  label: string;
  hint?: string;
  options?: Opt[] | "avatars";  // a dropdown; "avatars" = the .vrm files in models\avatars
  // "23-08": a from/to pair of hour dropdowns | {k: v} as "k = v; k2 = v2" | an engine picker: the options grouped
  // (Local · CPU, Local · GPU, Hosted…) in the blur-glide menu, so new hosted or speech engines slot in by group
  kind?: "hours" | "pairs" | "engine";
  unit?: string;
  min?: number; max?: number; step?: number;
  advanced?: boolean;  // folded under "Advanced"
  hidden?: boolean;    // shown elsewhere (its own panel) or not meant to be edited here
  restart?: boolean;   // overrides the section default below
};

/** Sections read once when ah-core starts: their changes apply after a restart. */
export const RESTART_SECTIONS = new Set(["vad", "turn", "asr", "llm", "livekit", "speculation", "discord", "telegram", "scheduler", "hub"]);

export const SECTION_TITLES: Record<string, string> = {
  general: "You and greetings", addressing: "Listening", turn: "Turn taking", asr: "Speech recognition",
  speculation: "Speed tricks", speaker: "Voice check", tts: "Speech engines", hub: "Public endpoint (tunnel)", autonomy: "Initiative and trust",
  senses: "What it notices on this PC", audio: "Audio device",
  vad: "Voice detection", bargein: "Interrupting", games: "Game profile", proactive: "What it watches for you", phrases: "Unload-mode lines (templates)", presence: "At the PC",
  telegram: "Telegram", calendar: "Calendar", discord: "Discord", scheduler: "Scheduled jobs",
  companion: "Starting conversations", privacy: "Privacy", avatar: "Avatar", phone: "Phone location", harness: "Nightly review", anilist: "AniList",
  money: "Money (Open Finance)", steam: "Steam", agent: "Conversation memory and limits",
};

const SECONDS = (xs: number[]): Opt[] => xs.map((s) => ({ value: s, label: s < 60 ? `${s} s` : `${s / 60} min` }));
const MINUTES = (xs: number[]): Opt[] => xs.map((m) => ({ value: m, label: m < 60 ? `${m} min` : `${m / 60} h` }));

const CPU = "Local · CPU", GPU = "Local · GPU", HOSTED = "Hosted";
const TTS_ENGINES: Opt[] = [
  { value: "pocket", label: "Pocket TTS", group: CPU, note: "cloned voice · ~0.15 s to first word" },
  { value: "kokoro", label: "Kokoro", group: CPU, note: "stock voices · ~0.15 s" },
  { value: "cosyvoice", label: "CosyVoice", group: GPU, note: "its own server · cloned" },
  { value: "fishspeech", label: "Fish Speech", group: GPU, note: "cloned voice" },
  { value: "chatterbox", label: "Chatterbox Turbo", group: GPU, note: "cloned · English" },
  { value: "indextts2", label: "IndexTTS-2", group: GPU, note: "cloned · emotional" },
  { value: "qwen3", label: "Qwen3-TTS 1.7B", group: GPU, note: "cloned · 10 languages" },
  { value: "ming", label: "Ming-3.0-tts 0.5B", group: GPU, note: "cloned · streamed · no Portuguese" }];
const HOSTED_TTS: Opt[] = [{ value: "openrouter", label: "Fish Audio S2.1 Pro", group: HOSTED, note: "OpenRouter · cloned · many languages · whole sentences" }];

export const FIELDS: Record<string, Meta> = {
  // general
  "general.user_name": { label: "Your name", hint: "How personas address you. Empty: \"the user\"." },
  "general.language": { label: "Language you speak", hidden: true },
  "general.reply_language": { label: "Reply language", hint: "Every voice speaks only this language, so it is fixed for now.",
    options: [{ value: "en-US", label: "English" }] },
  "general.greet_on_connect": { label: "Welcome me back", hint: "A short hello when the avatar window connects." },
  "general.greeting_cooldown_s": { label: "Greet at most every", options: SECONDS([30, 60, 120, 300, 600, 1800, 3600]) },
  "general.boot_greeting": { label: "Start-up greeting", hint: "Your own lines, separated by |. {name} and {user} are filled in. Empty: in the persona's own words." },
  "general.return_greeting": { label: "Welcome-back greeting", hint: "Same format. Empty: the persona says it fitting the time and how long you were away." },
  "general.data_dir": { label: "Logs folder", hidden: true },
  "general.languages": { label: "Languages", hidden: true },

  // addressing
  "addressing.mode": { label: "When to reply", hidden: true },
  "addressing.wake_phrase": { label: "Wake phrase", hint: "Only for the wake-word mode. {name} is the persona's name.", advanced: true },
  "addressing.window_s_desk": { label: "Keep listening after a reply", hint: "You can go on without the name for this long.",
    options: SECONDS([5, 10, 15, 20, 30, 45, 60]) },
  "addressing.window_s_game": { label: "…while gaming", options: SECONDS([0, 4, 8, 12, 20]) },

  // turn
  "turn.detector": { label: "End-of-turn detector", options: [{ value: "smart_turn", label: "Smart Turn (recommended)" }], advanced: true },
  "turn.tier1_threshold": { label: "Sure-it-ended threshold", min: 0, max: 1, step: 0.05, advanced: true },
  "turn.tier2_delay_ms": { label: "Second check after", unit: "ms", min: 0, step: 16, advanced: true },
  "turn.tier2_threshold": { label: "Second-check threshold", min: 0, max: 1, step: 0.05, advanced: true },
  "turn.max_silence_ms": { label: "Reply anyway after silence of", hint: "The longest pause before the agent answers even if you sound unfinished.",
    options: [600, 800, 1000, 1200, 1500, 2000].map((v) => ({ value: v, label: `${v / 1000} s` })) },
  "turn.eagerness": { label: "How quickly the agent replies", hint: "Eager answers at the first likely end of your sentence; Patient lets you pause to think. Normal uses the thresholds below.",
    options: [{ value: "eager", label: "Eager" }, { value: "normal", label: "Normal" }, { value: "patient", label: "Patient" }] },
  "turn.resume_grace_ms": { label: "Resume grace", unit: "ms", advanced: true },

  // asr
  "asr.engine": { label: "Engine", kind: "engine", options: [{ value: "nemotron35", label: "Nemotron 3.5 streaming", group: "Local · CPU", note: "on this PC · streamed" }] },
  "asr.model_dir": { label: "Model folder", advanced: true },
  "asr.threads": { label: "CPU threads", options: [1, 2, 3, 4, 6, 8].map((v) => ({ value: v, label: String(v) })), advanced: true },

  // speculation
  "speculation.prefill": { label: "Read ahead while you speak", hint: "Faster replies; off on LM Studio regardless." },
  "speculation.prefill_min_interval_ms": { label: "Read-ahead interval", unit: "ms", advanced: true },
  "speculation.preemptive_generation": { label: "Start the reply early", hint: "Begins thinking before you finish; discarded if you go on." },
  "speculation.preemptive_tts": { label: "Start speaking early", advanced: true },

  // speaker
  "speaker.enabled": { label: "Only answer my voice", hint: "Ignores the TV, games and other people. Enroll your voice first (Audio).", restart: true },
  "speaker.threshold": { label: "How strict", options: [{ value: 0.5, label: "Relaxed" }, { value: 0.62, label: "Normal" }, { value: 0.72, label: "Strict" }] },
  "speaker.allow_guests": { label: "Also answer guests", hint: "Other voices may talk to the agent too." },

  // tts
  "tts.engine": { label: "Main engine", hint: "Voice notes and Speak. Live conversation uses the live engine below.",
    kind: "engine", options: [...TTS_ENGINES, ...HOSTED_TTS] },
  "tts.openrouter_voice_model": { label: "OpenRouter voice", hint: "Clones the persona's clip on every request (the clip and each sentence go to OpenRouter and Fish Audio). Free: Fish Audio's non-commercial terms, rate limited. Needs the OpenRouter key (Models tab). Whole sentences, no streaming: not for live talk.",
    options: [{ value: "fish-audio/s2.1-pro-free:free", label: "Fish Audio S2.1 Pro, free" }, { value: "fish-audio/s2.1-pro", label: "Fish Audio S2.1 Pro, paid ($15 per million bytes of text)" }] },
  "tts.live_engine": { label: "Live conversation engine", hint: "Desk voice and Discord calls, where the first word should come in well under a second. Pocket TTS (with emotion clips) or Kokoro start in ~0.15 s; the GPU engines take seconds.",
    kind: "engine", options: [{ value: "", label: "Same as the main engine", group: "" }, ...TTS_ENGINES] },
  "tts.fallback_engine": { label: "Fallback engine", hint: "Always loadable, no cloning: speaks when the chosen one can't.", kind: "engine", options: TTS_ENGINES.filter((o) => o.group === CPU) },
  "autonomy.enabled": { label: "Bring things up on its own", hint: "When something changes (you arrive somewhere, a game ends, a meeting is near, a follow-up is due), the agent decides whether it's worth telling you. Say \"pause\" anywhere to stop it for a while." },
  "autonomy.check_every_min": { label: "Also check every", unit: "min", options: [2, 5, 10, 15, 30].map((v) => ({ value: v, label: `${v} min` })), advanced: true },
  "autonomy.cooldown_min": { label: "At most once every", hint: "A meeting about to start still gets through.", options: [15, 30, 45, 60, 120].map((v) => ({ value: v, label: `${v} min` })) },
  "autonomy.daily_max": { label: "At most per day", options: [2, 4, 8, 12, 20].map((v) => ({ value: v, label: String(v) })) },
  "autonomy.trust_after": { label: "Offer \"always\" after", hint: "This many approvals in a row of the same action (sending a message...) before it offers to stop asking. Deleting things always asks.", options: [0, 3, 5, 10].map((v) => ({ value: v, label: v ? `${v} approvals` : "Never" })) },
  "senses.local_only": { label: "Only with a local model", hidden: true },  // its own panel: Settings.LocalOnly
  "senses.apps": { label: "Which app you're in", hint: "The program's name only (VS Code, Chrome), never its window title." },
  "senses.media": { label: "What's playing on Spotify" },
  "senses.travel": { label: "Travel time to your next event", hint: "Drive time from your phone's location to the next event's place (OpenStreetMap), so it can say when to leave." },
  "senses.email": { label: "Important unread email", hint: "Sender and subject only, from Gmail (asked for when you connect the Google calendar)." },
  "senses.anime": { label: "New episodes you're watching", hint: "From your AniList list (Integrations → AniList)." },
  "senses.pc_health": { label: "PC health", hint: "Disks almost full, a hot GPU, a download that just finished." },
  "senses.weather": { label: "Weather where you are", hint: "Open-Meteo forecast for your phone's location (rounded to about 1 km), every 30 min: rain coming, storms, UV, heat, cold." },
  "hub.public_port": { label: "Port for the tunnel", hint: "A Cloudflare Tunnel points here: only /phone and /webhook/* answer on it (OwnTracks, HC Webhook), with the webhook token. 0 turns it off.", min: 0, max: 65535 },
  "tts.first_clause": { label: "Start the first sentence at a comma", hint: "Only the reply's first sentence: faster first word, one comma's worth of a sentence-ending tone." },
  "agent.filler_ms": { label: "Say “Hmm.” after a silence of", hint: "When the reply isn't ready yet. 0 turns it off.", unit: "ms",
    options: [0, 1000, 1500, 2000, 3000].map((v) => ({ value: v, label: v ? `${v} ms` : "Off" })) },
  "agent.voice_history_tokens": { label: "Compact voice conversations past", hint: "Older turns become a short summary so replies stay fast. Spoken prompts are kept small: every token waits before the first word.",
    options: [1500, 2500, 4000, 6000].map((v) => ({ value: v, label: `${v / 1000}k tokens` })) },
  "agent.text_history_tokens": { label: "Compact text conversations past", hint: "Console, Telegram and Discord. Lower keeps the model on the current request; higher remembers more word for word.",
    options: [4000, 8000, 12000, 16000, 24000].map((v) => ({ value: v, label: `${v / 1000}k tokens` })) },
  "agent.keep_recent": { label: "Keep word for word after compacting", hint: "None leaves only the summary of what you were talking about.",
    options: [0, 2, 4, 6, 10].map((v) => ({ value: v, label: v ? `Last ${v} messages` : "None, only the summary" })) },
  "agent.voice_max_tokens": { label: "Longest spoken reply", unit: "tokens", advanced: true },
  "agent.max_tokens": { label: "Longest text reply per step", unit: "tokens", advanced: true },
  "agent.voice_max_steps": { label: "Tool steps per spoken request", advanced: true },
  "agent.background_max_steps": { label: "Tool steps per background task", advanced: true },
  "agent.ack_delay_ms": { label: "Acknowledge after", unit: "ms", advanced: true },
  "agent.approval_timeout_s_voice": { label: "Wait for a spoken yes/no", unit: "s", advanced: true },
  "agent.approval_timeout_min_telegram": { label: "Wait for a yes/no on Telegram", unit: "min", advanced: true },
  "agent.game_background": { label: "Background work while gaming", advanced: true },
  "agent.disabled_tools": { label: "Switched-off tools", hidden: true },  // the console's Tools drawer
  "avatar.show_at_start": { label: "Show the avatar at start", hint: "Off: it starts hidden but keeps listening (it holds the mic). The tray's Show / hide avatar brings it back." },
  "llm.voice_model": { label: "Voice model (LM Studio)", hint: "A smaller model just for spoken replies answers sooner. Empty: the main model." },
  "llm.draft_model": { label: "Draft model (LM Studio)", hint: "A tiny model of the same family for speculative decoding on spoken replies: faster, same answers. Empty: off." },
  "tts.fishspeech_url": { label: "Fish Speech server", advanced: true },
  "tts.fishspeech_model": { label: "Fish Speech model", hint: "Under models_root. deploy\\setup-fishspeech.ps1 downloads it.", advanced: true },
  "tts.fishspeech_sample_rate": { label: "Fish Speech sample rate", unit: "Hz", advanced: true },
  "tts.threads": { label: "CPU threads", options: [1, 2, 3, 4, 6, 8].map((v) => ({ value: v, label: String(v) })), advanced: true },
  "tts.split_clauses": { label: "Start at the first comma", hint: "A bit faster on long sentences, slightly less natural intonation." },
  "tts.normalize": { label: "Even out voice volume", hint: "Cloned voices are as loud as their clip was recorded; this brings quiet ones up and loud ones down." },
  "tts.target_level": { label: "Loudness", options: [{ value: 0.05, label: "Soft" }, { value: 0.08, label: "Normal" }, { value: 0.11, label: "Loud" }, { value: 0.14, label: "Louder" }] },
  "tts.pronunciations": { kind: "pairs", label: "Pronunciations", hint: "How to say words the voice gets wrong, for every persona: written = said, separated by ;  e.g. C.C. = See See; Leinadsil = Lay nad seel. A persona can add its own in its persona.toml." },
  "tts.save_audio": { label: "Save everything the agent says", hint: "Each sentence as a WAV, with its text, in <data_dir>\\tts\\<date>. For checking voices; it fills up." },
  "tts.cosyvoice_url": { label: "CosyVoice server", advanced: true },
  "tts.cosyvoice_model": { label: "CosyVoice model", advanced: true },

  // audio / vad / bargein
  "audio.headset_mode": { label: "Headset mode", hint: "Turn on if you use headphones: no echo to cancel, quicker interruptions." },
  "vad.min_speech_duration": { label: "Shortest speech", unit: "s", step: 0.05, advanced: true },
  "vad.min_silence_duration": { label: "Shortest silence", unit: "s", step: 0.016, advanced: true },
  "vad.activation_threshold": { label: "Sensitivity", hint: "Higher ignores more background noise.",
    options: [{ value: 0.4, label: "High (quiet room)" }, { value: 0.6, label: "Normal" }, { value: 0.75, label: "Low (noisy room)" }] },
  "vad.prefix_padding": { label: "Padding before speech", unit: "s", step: 0.05, advanced: true },
  "bargein.min_speech_ms": { label: "Interrupt the agent after", hint: "How long you must talk over the agent before it stops.",
    options: [250, 400, 500, 700, 1000].map((v) => ({ value: v, label: `${v} ms` })) },
  "bargein.min_words": { label: "Words needed to interrupt", options: [1, 2, 3].map((v) => ({ value: v, label: String(v) })) },
  "bargein.duck": { label: "Lower the agent's volume while you talk", advanced: true },

  // games / presence
  "games.exe_allowlist": { hidden: true, label: "Also count as games", hint: "Program names, comma-separated, e.g. eldenring.exe. Steam, Epic and Xbox games are found by themselves." },
  "games.library_paths": { label: "Extra game folders", hint: "Comma-separated folders.", advanced: true },
  "games.vram_trigger_gb": { label: "VRAM trigger", unit: "GB", advanced: true },
  "claude.think_in_background": { label: "Let Claude think in the background", hint: "Your standing yes: the morning plan, evening review and work on your goals may ask Claude (your subscription) without asking you each time. Read-only, no workspace files, at most the daily limit below. Off: every use asks." },
  "claude.background_daily_max": { label: "Background Claude calls per day", min: 0, max: 50 },
  "games.think_while_gaming": { label: "Think before replying while gaming", hint: "Off: Telegram and chat replies skip the model's thinking while a game shares the GPU, so they come about twice as fast. Voice never thinks." },
  "games.unload_on_game": { hidden: true, label: "Unload the models for heavy games", hint: "Frees the GPU and CPU while you play: the language model and speech recognition stop, and come back when the game ends. Urgent alerts (an event in 15 min, time to leave, a storm) still reach you, worded without the model. The console's Unload button does the same by hand." },
  "games.unload_games": { hidden: true, label: "Only for these games", hint: "Part of each game's name, comma-separated, e.g. Cyberpunk 2077, Alan Wake. Empty: every game." },
  "games.keep_tts": { label: "Keep a CPU voice for alerts", hint: "Pocket TTS and Kokoro run on the CPU, so they can keep speaking alerts during the game. A GPU voice is always switched off; alerts then go to your phone." },
  "games.hysteresis_s": { label: "Back to Desk after the game for", options: SECONDS([30, 60, 120, 300, 600]) },
  "proactive.feeds": { label: "Feeds to watch", hint: "RSS or Atom URLs, comma-separated: news on a topic, job boards, course openings, releases. New items that match your interests and goals come up on their own. You can also just ask it to follow one." },
  "proactive.repos": { label: "Project folders (git)", hint: "Repositories whose commits count as project activity, comma-separated." },
  "proactive.notes": { label: "Notes folders", hint: "Folders of Markdown or text notes. Only titles and headings are read, for your interest profile." },
  "proactive.browsing": { label: "Learn interests from browsing", hint: "Reads this PC's Chrome, Edge or Brave history once a day (page titles only) to know what you're into. It never leaves the PC and is never shown to the model as a list. Off by default." },
  "proactive.app_categories": { kind: "pairs", label: "Program categories", hint: "Which programs are work, learning, play or social, for time per category: program = category, separated by ;  e.g. Code = work; Anki = learning.", advanced: true },
  "proactive.mood_checkin_days": { label: "Ask how you feel every", unit: "days", hint: "A one-line check-in (1 to 5). Your answers teach it what a hard week looks like for you. 0: never." },
  "proactive.min_score": { label: "How important before it interrupts", hint: "0 to 1, the score every finding gets (impact, urgency, fit with your goals, confidence, novelty). Higher: fewer, bigger things.", advanced: true },
  "phrases.unloaded": { label: "While unloaded, a message gets", hint: "{why} becomes the reason, e.g. you're playing Cyberpunk 2077. Each persona rewrites this once in its own voice (above)." },
  "phrases.budget": { label: "A heavy game starts", hint: "{game} becomes the game's name. Said just before the models unload." },
  "phrases.full": { label: "The game ends", hint: "Said once the models are back." },
  "presence.away_after_s": { label: "Away after no input for", hint: "Then messages go to your phone instead of being spoken.",
    options: SECONDS([60, 120, 300, 600, 900, 1800]) },

  // harness
  "harness.enabled": { label: "Review every night" },
  "harness.hour": { label: "At", options: Array.from({ length: 24 }, (_, h) => ({ value: h, label: `${String(h).padStart(2, "0")}:00` })) },
  "harness.candidates": { label: "Ideas tested per channel", hint: "More finds better rules and takes longer.", options: [1, 2, 3, 4].map((v) => ({ value: v, label: String(v) })) },
  "harness.max_traces": { label: "Replies replayed per channel", options: [3, 6, 10, 15].map((v) => ({ value: v, label: String(v) })), advanced: true },

  // phone
  "phone.home": { label: "Home location", hint: "lat,lon. Easiest: send your location to the Telegram bot at home and say \"this is home\"." },
  "phone.work": { label: "Work location", hint: "lat,lon, same way." },
  "phone.radius_m": { label: "Counts as there within", options: [100, 200, 300, 500, 1000].map((v) => ({ value: v, label: `${v} m` })) },
  "phone.live_move_km": { label: "Live location: check moves over", hint: "While you share a live location on Telegram, arriving somewhere gets a reply at once; moving on gets a one-line \"does this matter?\" check only past this distance (it may say nothing).",
    options: [0.5, 1, 2, 5, 10].map((v) => ({ value: v, label: `${v} km` })) },
  "phone.live_every_min": { label: "…at most every", hint: "The shortest time between two of those checks.",
    options: MINUTES([5, 10, 15, 30, 60]) },
  "phone.stale_minutes": { label: "Trust a location for", hint: "Older reports count as unknown.", options: MINUTES([30, 60, 180, 360, 720]) },
  // The companion app's own card (Integrations → Companion app) edits these:
  "phone.app_url": { label: "Companion app: hub address", hidden: true },
  "phone.hr_every_s": { label: "Watch: heart rate every", hidden: true },
  "phone.motion": { label: "Watch: arm movement", hidden: true },
  "phone.location_every_s": { label: "Phone: location every", hidden: true },
  "phone.health_every_min": { label: "Phone: Health Connect every", hidden: true },
  "phone.apps": { label: "Phone: foreground app", hidden: true },

  // anilist
  "anilist.client_id": { label: "Client ID", hint: "From your client on anilist.co/settings/developer. Its secret goes in Connections above." },

  // money / steam
  "senses.money": { label: "Your bank accounts", hint: "Balances, this month's spending, big purchases and card bills due, via Open Finance (Integrations → Money)." },
  "senses.steam": { label: "Steam friends and wishlist", hint: "Who's online or playing, and wishlist games on sale (Integrations → Steam)." },
  "money.item_ids": { label: "Pluggy Item IDs", hint: "One per bank you connected on meu.pluggy.ai, comma-separated. PLUGGY_CLIENT_ID and PLUGGY_CLIENT_SECRET go in .env." },
  "money.big_purchase": { label: "Mention purchases over", unit: "R$", min: 0, step: 50 },
  "steam.steam_id": { label: "Your SteamID64", hint: "17 digits (steamid.io). Friends need STEAM_API_KEY in .env; profile and wishlist must be visible." },
  "steam.country": { label: "Store region", hint: "Prices in this country's currency, e.g. br, us.", advanced: true },
  "steam.min_discount": { label: "Mention wishlist sales from", options: [10, 20, 30, 50, 75].map((v) => ({ value: v, label: `${v}% off` })) },

  // integrations
  "telegram.enabled": { label: "Telegram bot" },
  "telegram.userbot": { label: "Telegram account", hint: "The agent's own account on a second number: name, bio and photo follow the persona; it can ring your phone." },
  "telegram.userbot_handle": { label: "Account handle", hint: "Its @username. Set once; Telegram rate-limits changes.", advanced: true },
  "telegram.owner_id": { label: "Your Telegram user id", hint: "Message the bot; it replies with yours." },
  "calendar.provider": { label: "Calendar", options: [{ value: "", label: "None" }, { value: "google", label: "Google Calendar" }, { value: "microsoft", label: "Microsoft (Outlook)" }], restart: false },
  "calendar.client_id": { label: "OAuth client id", hint: "Google Cloud \"desktop app\" client, or Microsoft Entra app registration.", restart: false },
  "calendar.calendar_id": { label: "Calendar id", hint: "Google only: where new events go. primary = your main calendar.", advanced: true, restart: false },
  "calendar.read_all": { label: "Read all my Google calendars", hint: "Every calendar you show in Google Calendar, including shared ones and the one Samsung Calendar syncs to your Google account.", restart: false },
  "calendar.tenant": { label: "Tenant", hint: "Microsoft only.", advanced: true, restart: false },
  "discord.enabled": { label: "Discord bot" },
  "discord.owner_id": { label: "Your Discord user id", hint: "Developer mode → right-click yourself → Copy User ID." },
  "discord.call_channel": { label: "Voice channel it calls you in", hint: "When the agent calls you, it waits here and sends you the link. Channel id (right-click → Copy Channel ID); empty: the first one it can join." },
  "discord.guild_ids": { label: "Servers", hint: "Server ids, comma-separated. Empty: every server the bot is in." },
  "discord.voice_allowlist": { label: "Who may talk to the agent in calls", hint: "User ids, comma-separated. Empty: everyone." },
  "discord.greet_on_join": { label: "Say hi when joining a call" },
  "discord.join_greeting": { label: "Join greeting", hint: "Lines separated by |; {name}, {user}, {channel}. Empty: the agent's own words." },
  "discord.greet_newcomers": { label: "Greet people who join the call", hint: "By their handle, said the way it reads: felipe.calderaro → \"felipe calderaro\". Once per person per 10 min." },
  "discord.newcomer_greeting": { label: "Newcomer greeting", hint: "Lines separated by |; {who}, {name}, {channel}. Empty: the agent's own words." },
  "discord.presence": { label: "Rich Presence on my profile" },
  "discord.presence_image": { label: "Rich Presence image",
    options: [{ value: "ayre_1", label: "Ayre" }, { value: "ayre_ibis", label: "Ayre (Ibis)" }, { value: "reddress", label: "Red dress" }] },
  "discord.followup_s": { label: "Follow-up without its name for", unit: "s", advanced: true },
  "discord.reply_window_s": { label: "Anyone can answer the agent for", hint: "Right after it speaks, a reply from anyone in the call (\"e o que você pode fazer?\") reaches it without its name.", unit: "s", advanced: true },
  "discord.end_of_speech_ms": { label: "End of speech after", unit: "ms", advanced: true },
  "discord.max_speakers": { label: "Speakers decoded at once", advanced: true },
  "scheduler.grace_minutes": { label: "Run missed jobs up to", hint: "After the PC was off.", options: MINUTES([0, 15, 30, 60, 120, 240]) },

  // companion
  "companion.enabled": { label: "Start conversations on its own", hint: "Only at the desk, never over anyone, not while gaming or muted." },
  "companion.idle_minutes": { label: "After a quiet spell of", options: MINUTES([10, 15, 25, 45, 60, 120]) },
  "companion.min_gap_minutes": { label: "At most once every", options: MINUTES([30, 60, 90, 120, 180, 240]) },
  "companion.quiet_hours": { label: "Quiet hours", hint: "The agent doesn't start conversations between these hours.", kind: "hours" },
  "companion.chance": { label: "How often", hint: "Follow-ups the agent noted earlier don't wait for chance.",
    options: [{ value: 0.1, label: "Rarely" }, { value: 0.25, label: "Sometimes" }, { value: 0.5, label: "Often" }, { value: 1, label: "Whenever it can" }] },

  // privacy
  "privacy.transcript_retention_days": { label: "Keep conversations for",
    options: [{ value: 1, label: "1 day" }, { value: 7, label: "1 week" }, { value: 30, label: "30 days" }, { value: 90, label: "90 days" }, { value: 365, label: "1 year" }] },
  "privacy.store_audio": { label: "Save audio recordings", hint: "For debugging only. Off keeps no audio on disk." },

  // avatar
  "avatar.start_window": { label: "Open at start", hint: "The window shown when the app starts. Whether the avatar shows too is the next setting.",
    options: [{ value: "console", label: "The app (console and settings)" }, { value: "avatar", label: "Only the floating avatar" }] },
  "avatar.kind": { label: "Avatar", options: [{ value: "sphere", label: "Orb" }, { value: "vrm", label: "3D model (VRM)" }] },
  "avatar.active": { label: "3D model", hint: ".vrm files in models\\avatars.", options: "avatars" },
  "avatar.hide_in_game": { label: "Hide while gaming" },
  "avatar.captions": { label: "Show captions", hint: "What the agent says, under the avatar." },
  "avatar.orb": { label: "Orb states", hidden: true },  // its own panel (OrbStates)
};

export const meta = (section: string, key: string): Meta =>
  FIELDS[`${section}.${key}`] ?? { label: key.replaceAll("_", " "), advanced: true };

const LIVE_TTS = new Set(["normalize", "target_level", "save_audio"]);  // engines load at start; these apply live
export const needsRestart = (section: string, key: string) =>
  FIELDS[`${section}.${key}`]?.restart ?? (RESTART_SECTIONS.has(section) || (section === "tts" && !LIVE_TTS.has(key)));
