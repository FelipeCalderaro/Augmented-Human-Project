// Settings window (6.21, UI-01) in the Inkwright design system. Every change goes through ah-core (UI-02).
import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { invoke } from "@tauri-apps/api/core";
import { api, coreInfo, inTauri, sse } from "./api";
import { Button, Field, Meter, Panel, Segmented, Select, Switch, Table, Tag, type Tone } from "./ds";
import { meta, needsRestart, RESTART_SECTIONS, SECTION_TITLES, type Meta, type Opt } from "./fields";
import { GlideMenu, type GItem, type GStep } from "./Memory";
import { DEFAULT_LOOK, mergeLooks, ORB_ANIMATIONS, type AgentState, type OrbLook } from "./orb";
import Hotkeys from "./Hotkeys";
import PersonaTab from "./Persona";
import Flow from "./Flow";
import Senses from "./Senses";
import ModelMap from "./ModelMap";
import Board from "./Board";
import Budget from "./Budget";
import { SensorPanel } from "./Presence";
import Shard from "./Shard";
import Setup, { DownloadDialog } from "./Setup";
import { GameWatcher, PersonaLines } from "./Profiles";

const HF_STEPS = ["Make a free account at huggingface.co (or sign in).",
  "Open the model's page (link above) and accept its terms.",
  "Create a token: huggingface.co/settings/tokens → New token → type Read.",
  "Paste the token below. It's saved in this PC's .env file only and never shown again."];

/** The active persona's name: the system is generic, the persona is who it talks as. */
const PersonaName = createContext("the persona");

export type Tab = { id: string; group: string; sections?: string[]; title: string; lede: string };
export const TABS: Tab[] = [
  { id: "Chat", group: "Talk", title: "Chat", lede: "Type to {name}. Same persona and memory as voice, its own session." },
  { id: "Persona", group: "Talk", title: "Persona", lede: "Who the system is: character, voice and color. Switch any time; each persona keeps its own conversations." },
  { id: "Companion", group: "Talk", sections: ["general", "companion", "autonomy", "senses", "proactive"], title: "Companion", lede: "How {name} greets you and when it starts a conversation on its own." },
  { id: "Behaviour", group: "Voice", sections: ["addressing", "speaker", "turn", "speculation", "asr"], title: "Listening", lede: "When {name} listens, whose voice counts, and how fast the reply starts." },
  { id: "Voices", group: "Voice", sections: ["tts"], title: "Speech", lede: "Text-to-speech engines. Which voice they speak in belongs to the persona." },
  { id: "Audio", group: "Voice", sections: ["audio", "bargein", "vad"], title: "Audio", lede: "Your voiceprint, echo, and interrupting." },
  { id: "Speak", group: "Voice", title: "Speak", lede: "Type anything and hear it in {name}'s voice, and keep the ones you like as WAV files." },
  { id: "Models", group: "Brain", sections: ["agent"], title: "Models", lede: "The language model that serves voice and text, and how much of the conversation it keeps." },
  { id: "Tools", group: "Brain", title: "Tools", lede: "Everything {name} can do: its own tools, and those of the MCP servers in config\\mcp.json. It calls them when a request needs them; outbound and destructive ones ask first." },
  { id: "Board", group: "Brain", title: "Board", lede: "What {name} and you are working on, per project: the same cards {name} plans, moves and completes. Drag a card or use its buttons; approvals waiting on you are at the top of Waiting." },
  { id: "Budget", group: "Brain", title: "Budget", lede: "The tokens {name} spends: per day and hour, where they go, the heaviest runs, speed and GPU time, and what the same traffic would cost on paid Claude models." },
  { id: "Flow", group: "Brain", title: "Flow", lede: "{name}'s parts at work, live: senses, decisions, tools and messages moving between them. A quiet node is idle; a red one just failed." },
  { id: "Senses", group: "Brain", title: "Senses", lede: "What your phone and watch are sending {name} right now, message by message: who's connected, each value with its recent trend, and anything the hub rejected." },
  { id: "Map", group: "Brain", title: "Model map", lede: "Every ML model behind {name}, laid out like a floor plan and wired the way their outputs feed each other. Click one to see what it actually decided: each language model step's prompt, cache, speed, tools and words, d1's probabilities, the turn and voiceprint scores." },
  { id: "Schedule", group: "Brain", title: "Schedule", lede: "Everything {name} does at a set time: your reminders and calls, and its own daily rhythm. Create, change, switch off or delete them here." },
  { id: "Tuning", group: "Brain", sections: ["harness"], title: "Self-tuning", lede: "Each night {name} replays the replies that missed, tests better rules for them, and proposes the winners. Nothing changes until you accept." },
  { id: "Integrations", group: "Connections", sections: ["telegram", "phone", "hub", "discord", "calendar", "anilist", "money", "steam", "scheduler"], title: "Integrations", lede: "Everything {name} is connected to: how it reaches you, what it can see, and the keys each one needs. Keys go to .env and are never shown again." },
  { id: "Profiles", group: "System", sections: ["games", "phrases", "presence"], title: "Profiles", lede: "Desk and Game: the game watcher, unloading the models for heavy games, what {name} says around it, and when you count as away." },
  { id: "Setup", group: "System", title: "Setup", lede: "Everything this install downloads, one button each: the language runtime, hearing, voices. Each says its size, source and licence first, and whether it needs a Hugging Face login." },
  { id: "Hotkeys", group: "System", title: "Hotkeys", lede: "Global shortcuts. They work while a game has focus." },
  { id: "Privacy", group: "System", sections: ["privacy"], title: "Privacy", lede: "What is kept, and for how long." },
  { id: "Logs", group: "System", title: "Logs", lede: "Every log in the logs folder, live." },
  { id: "Appearance", group: "System", sections: ["avatar"], title: "Appearance", lede: "Theme, avatar and starting with Windows." },
];
export const GROUPS = [...new Set(TABS.map((t) => t.group))];
const ALL_SECTIONS = TABS.flatMap((t) => t.sections ?? []);
const tabOf = (section: string) => TABS.find((t) => t.sections?.includes(section))!;

export function applyTheme(theme?: string) {
  document.documentElement.dataset.theme = theme === "light" ? "light" : "dark";
}

/** One settings page, shown inside the console's main area (settings and the console are one window now).
 *  `query` set: the search across every setting instead. `onOpen` moves to another page. */
export function SettingsPage({ tab: saved, query = "", onOpen }: { tab: string; query?: string; onOpen: (id: string) => void }) {
  const [health, setHealth] = useState<any>(null);
  const poll = () => api("/health").then(setHealth, () => setHealth(null));
  useEffect(() => {
    poll();
    const t = setInterval(poll, 5000);
    return () => clearInterval(t);
  }, []);
  const open = onOpen;
  // Render from the tab that exists: a saved "Awareness" (renamed Brain) matched no view and crashed the page.
  const current = TABS.find((t) => t.id === saved) ?? TABS[0];
  const tab = current.id;
  const name = health?.persona?.name ?? "the persona";
  const q = query.trim();

  return (
    <PersonaName.Provider value={name}>
      <div className="view">
        {q ? <>
          <header className="view__head">
            <h1 className="iw-headline">Search</h1>
            <p className="iw-body-sm">Settings matching “{q}”. Esc clears.</p>
          </header>
          <SectionEditor key={"q"} sections={ALL_SECTIONS} filter={q} onOpen={(s) => open(tabOf(s).id)} />
        </> : <>
          <header className="view__head">
            <h1 className="iw-headline">{current.title}</h1>
            <p className="iw-body-sm">{current.lede.replaceAll("{name}", name)}</p>
          </header>
          {tab === "Persona" ? <PersonaTab onChanged={poll} /> : tab === "Models" ? <Models /> : tab === "Setup" ? <Setup onModels={() => open("Models")} /> : tab === "Chat" ? <Chat />
            : tab === "Tools" ? <Tools /> : tab === "Hotkeys" ? <Hotkeys />
            : tab === "Speak" ? <Speak /> : tab === "Logs" ? <Logs /> : tab === "Schedule" ? <Schedule /> : tab === "Flow" ? <Flow /> : tab === "Senses" ? <><Panel title="What it senses" index="§sense" meta="switch one off and its wire is cut">
              <SensorPanel glyph={name[0] ?? "·"} /></Panel><Senses /></> : tab === "Map" ? <ModelMap /> : tab === "Board" ? <Board name={name} /> : tab === "Budget" ? <Budget name={name} />
            : tab === "Companion" ? <><SectionEditor key={tab} sections={current.sections!} /><LocalOnly /></>
            : tab === "Integrations" ? <><Connections health={health} onChanged={poll} />
              <h2 className="group-h iw-eyebrow">Options</h2><SectionEditor key={tab} sections={current.sections!} /></>
            : tab === "Audio" ? <><VoiceChecks /><SectionEditor key={tab} sections={current.sections!} /></>
            : tab === "Tuning" ? <><Tuning /><SectionEditor key={tab} sections={current.sections!} /></>
            : tab === "Profiles" ? <><GameWatcher /><PersonaLines /><SectionEditor key={tab} sections={current.sections!} /></>
            : <SectionEditor key={tab} sections={current.sections!} withTheme={tab === "Appearance"} withLanguage={tab === "Behaviour"} />}
        </>}
      </div>
    </PersonaName.Provider>
  );
}

/** The system at a glance: one summary line ("All systems OK" / "2 warnings"), the details folded under it (open by
 * itself when something's wrong). It used to fill the top of the rail, cut off ("mistral-small…"), and push the
 * sections below the fold. */
/** The rail's telemetry: ah-core, the language model, voice, the speech engines, issues in 24 h. */
export function SystemStatus({ health }: { health: any }) {
  const issues = Object.entries((health?.issues ?? {}) as Record<string, number>);
  const lines: [string, Tone, string][] = [
    ["core", health ? "ok" : "err", health ? "up" : "down"],
    ["llm", health?.llm === "loaded" ? "ok" : health?.llm === "unloaded" ? "idle" : health ? "warn" : "idle",
      health?.llm === "unloaded" ? "unloaded for a game" : health?.model ?? "—"],
    ["voice", health?.voice ? "ok" : health ? "warn" : "idle", health?.voice ? "in room" : "not joined"],
    ...Object.entries((health?.tts ?? {}) as Record<string, string>).map(([lang, d]) =>
      [`tts ${lang}`, d.includes("stock") ? "warn" : "ok", d] as [string, Tone, string]),
    ...(health?.issues ? [["issues 24h", issues.length ? "warn" : "ok",
      issues.length ? issues.map(([k, n]) => `${n} ${k.replace("_", " ")}`).join(", ") + " · see Logs" : "none"] as [string, Tone, string]] : []),
  ];
  const bad = lines.filter(([, t]) => t === "err").length, warn = lines.filter(([, t]) => t === "warn").length;
  const [open, setOpen] = useState(() => { try { return localStorage.getItem("settings.status") === "open"; } catch { return false; } });
  const flip = (e: React.MouseEvent) => {  // only a click is a preference; opening by itself on a failure isn't
    e.preventDefault();
    setOpen((o) => { try { localStorage.setItem("settings.status", o ? "" : "open"); } catch { /* */ } return !o; });
  };
  return (
    <details className="rail__status" open={open || (!!health && bad > 0)}>
      <summary className="rail__status-sum" onClick={flip}
        title={!health ? "Connecting to ah-core…" : bad ? `${bad} down` : warn ? `${warn} warning${warn > 1 ? "s" : ""}` : "All systems OK"}>
        <Tag tone={bad ? "err" : warn ? "warn" : health ? "ok" : "idle"} />
        <span>{!health ? "Connecting to ah-core…" : bad ? `${bad} down` : warn ? `${warn} warning${warn > 1 ? "s" : ""}` : "All systems OK"}</span>
      </summary>
      {lines.map(([label, tone, text]) => <StatusLine key={label} label={label} tone={tone} text={text} />)}
    </details>
  );
}

function StatusLine({ label, tone, text }: { label: string; tone: Tone; text: string }) {
  return <div className="statusline" title={`${label}: ${text}`}><span className="iw-eyebrow">{label}</span><Tag tone={tone} /><span className="iw-mono statusline__v">{text}</span></div>;
}

// --- §01 Models ----------------------------------------------------------------------------------

const FIT_TONE: Record<string, Tone> = { "Fits Game": "ok", "Fits Desk": "warn", "Too large": "err" };

const ENGINE_NAME: Record<string, string> = { llama: "llama.cpp", lmstudio: "LM Studio", openrouter: "OpenRouter" };

/** §01: which engine and model answer right now. Browse any engine's models and run one: engine and model switch
 * in one go. OpenRouter falls back to a local engine when it can't answer or a spending limit is reached. */
function Models() {
  const [engine, setEngine] = useState("");
  const [data, setData] = useState<any>(null);
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState<{ tone: Tone; text: string } | null>(null);
  const [q, setQ] = useState("");
  const [freeOnly, setFreeOnly] = useState(true);
  const [url, setUrl] = useState("");
  const load = (e = engine) => api(`/api/models${e ? `?engine=${e}` : ""}`).then((d) => {
    setData(d); setUrl((u) => u || d.lmstudio_url); if (!e) setEngine(d.engine);
  }, (err) => setMsg({ tone: "err", text: err.message }));
  useEffect(() => { load(); }, []);
  const browse = (e: string) => { setEngine(e); setData((d: any) => d && { ...d, models: [], engine: e }); load(e); };

  const run = async (id: string, override = false) => {
    setBusy(id);
    const same = data.backend === engine;
    setMsg({ tone: "run", text: same ? `Loading ${id}.` : `Switching to ${ENGINE_NAME[engine]} · ${id}.` });
    try {
      if (same && engine !== "openrouter")  // the desk model of the engine already running: the hot swap
        await api("/api/profiles/desk", { method: "PUT", body: JSON.stringify({ model: id, override }) });
      else
        await api("/api/llm/backend", { method: "PUT", body: JSON.stringify({ backend: engine, model: id, lmstudio_url: url }) });
      setMsg({ tone: "ok", text: `${ENGINE_NAME[engine]} · ${id} is answering.` });
    } catch (e: any) { setMsg({ tone: "err", text: `${e.message} The previous model is still in use.` }); }
    setBusy(""); load();
  };

  if (!data) return msg?.tone === "err"
    ? <p className="msg"><Tag tone="err" /> Couldn't read the models: {msg.text} <Button size="sm" onClick={() => { setMsg(null); load(); }}>Retry</Button></p>
    : <Shard compact label="Reading the models" />;
  const p = data.profiles, hosted = engine === "openrouter", active = engine === data.backend;
  const chosen = data.chosen?.[engine];
  const running = (m: any) => active && m.id === p.loaded;
  const roles = (id: string) => active && !hosted ? [id === p.desk && "DESK", id === (p.game || "") && "GAME",
    id === p.persona?.model && p.persona.name.toUpperCase()].filter(Boolean) as string[] : [];
  const rows = data.models.filter((m: any) => (!hosted || !freeOnly || m.free)
    && (!q || `${m.id} ${m.name}`.toLowerCase().includes(q.toLowerCase())));
  const f = data.fallback;
  return (
    <div className="stack">
      <Panel title="Engine" index="§01.0" meta={`answering now: ${ENGINE_NAME[data.backend]} · ${p.loaded || "—"}`}>
        <div className="form-grid">
          <label className="iw-field">
            <span className="iw-eyebrow">Browse models of</span>
            <Segmented label="Engine" value={engine} onChange={browse}
              options={Object.entries(ENGINE_NAME).map(([value, label]) => ({ value, label: value === data.backend ? `${label} ●` : label }))} />
          </label>
          {engine === "lmstudio" && <Field label="LM Studio server" mono value={url} onChange={(e) => setUrl(e.target.value)}
            hint="Its server must be running. If it requires a token, put LMSTUDIO_API_KEY=… in .env." />}
        </div>
        {f.fell_back && <p className="msg"><Tag tone="warn" /> On the local default: {f.fell_back}. It goes back to {ENGINE_NAME[f.wanted]} by itself once that's fixed (checked every 10 min).</p>}
        <p className="iw-body-sm hint-line">Pick an engine to see its models, then <b>Run</b> one: the engine and the model switch together, and the
          previous one keeps answering if the new one fails. ● marks the engine in use.</p>
      </Panel>
      {active && !hosted && <ModelProfiles data={data} reload={load} />}
      <Panel title={hosted ? "OpenRouter models" : engine === "lmstudio" ? "LM Studio models" : "Installed models"} index="§01.2"
        meta={hosted ? `${rows.length} of ${data.models.length} that call tools` : `${data.models.length} found${engine === "llama" ? ` · ${data.dir}` : ""}`}
        actions={<Button size="sm" onClick={() => load()}>{hosted ? "Refresh" : "Rescan"}</Button>}>
        {msg && <p className="msg"><Tag tone={msg.tone} /> {msg.text}</p>}
        {data.error && <p className="msg"><Tag tone="err" /> {data.error}</p>}
        {hosted && !data.openrouter_key && <p className="msg"><Tag tone="warn" /> No OpenRouter key yet: paste it in “OpenRouter, limits and fallback” below, then Run a model.</p>}
        {hosted && <div className="or-tools">
          <Field prefix="/" value={q} placeholder="Search: gemma, nemotron, qwen…" aria-label="Search OpenRouter models" onChange={(e) => setQ(e.target.value)} />
          <Segmented label="Price" value={freeOnly ? "free" : "all"} onChange={(v) => setFreeOnly(v === "free")}
            options={[{ value: "free", label: `Free · ${data.models.filter((m: any) => m.free).length}` }, { value: "all", label: `All · ${data.models.length}` }]} />
          <span className="pc-micro or-tools__note">Free: $0, rate limited; their providers may keep prompts.</span>
        </div>}
        <Table rows={rows} rowKey={(m: any) => m.id} activeRow={running}
          columns={[
            { key: "name", label: "Model", render: (m: any) => <><div className="cell-strong">{niceName(m.name)}</div>
              <div className="iw-mono cell-sub">{m.id}{m.label && !hosted ? ` · ${m.label}` : ""}{!m.supported ? " · not supported by the installed runtime" : ""}</div></> },
            ...(hosted ? [
              { key: "price", label: "Price", render: (m: any) => m.free ? <Tag tone="ok">FREE</Tag>
                : m.label === "price varies" ? <span className="cell-sub">varies per request</span>
                : <span className="iw-mono">${m.price_in} · ${m.price_out}<span className="cell-sub"> /M in·out</span></span> },
              { key: "context_length", label: "Context", align: "num" as const, render: (m: any) => `${Math.round(m.context_length / 1000)}k` },
            ] : [
              { key: "quant", label: "Quant", mono: true },
              { key: "vram_gb", label: "VRAM", align: "num" as const, render: (m: any) => `${m.vram_gb.toFixed(1)} GB` },
              { key: "fit", label: "Fits", render: (m: any) => <Tag tone={FIT_TONE[m.fit] ?? "idle"}>{m.fit.replace("Fits ", "").toUpperCase()}</Tag> },
            ]),
            { key: "role", label: "Used for", render: (m: any) => <span className="row-gap">
              {running(m) && <Tag tone="run">RUNNING</Tag>}{m.id === chosen && !running(m) && <Tag tone="plain">CHOSEN</Tag>}
              {roles(m.id).map((r) => <Tag key={r} tone="ok">{r}</Tag>)}
              {m.vision && <span title="Reads photos and scanned pages"><Tag tone="plain">VISION</Tag></span>}</span> },
            { key: "act", label: "", render: (m: any) => running(m) ? null
              : <Button size="sm" disabled={!!busy || !m.supported || m.fit === "Too large" || (hosted && !data.openrouter_key)}
                  title={hosted && !data.openrouter_key ? "Add the OpenRouter key first" : m.fit === "Too large" ? "Needs more VRAM than this GPU has" : `Run it on ${ENGINE_NAME[engine]}`}
                  onClick={() => run(m.id, !m.tools_ok && confirm("Chat only, not for tools. Run anyway?"))}>
                  {busy === m.id ? "Starting…" : "Run"}</Button> },
          ]} />
        <p className="iw-body-sm hint-line">{hosted
          ? <>Hosted models only answer with a key (below). Prompts go to OpenRouter and the model's provider: senses marked local-only stay on this PC (Senses tab).</>
          : engine === "lmstudio" ? <>Models come from LM Studio. Download them there; running one loads it in LM Studio.</>
          : <>Download below, or drop .gguf files into the models folder, then Rescan. VRAM is an estimate: weights plus context.</>}</p>
      </Panel>
      {(hosted || data.backend === "openrouter" || data.fallback.fell_back) && <Fallback data={data} reload={() => load()} />}
      {!hosted && <>
        <ClearContext />
        <SectionEditor sections={["agent"]} />
        {engine === "llama" && <ModelDownloads data={data} reload={load} />}
      </>}
    </div>
  );
}

const PRIVATE_SENSES: [string, string][] = [["phone", "Location, health and sleep (phone, watch)"], ["money", "Bank accounts and spending"],
  ["email", "Unread email"], ["calendar", "Calendar events"], ["travel", "Travel time to your next event"],
  ["weather", "Weather where you are"], ["apps", "Which app you're in"], ["media", "What's playing"],
  ["steam", "Steam friends and wishlist"], ["anime", "Anime episodes"], ["pc_health", "PC health"]];

/** Senses that run only while a model on this PC answers (llama.cpp, LM Studio): with OpenRouter they aren't read,
 * stay out of every prompt, and their tools are hidden, so that data never leaves the PC. */
function LocalOnly() {
  const [list, setList] = useState<string[] | null>(null);
  const [msg, setMsg] = useState<{ tone: Tone; text: string } | null>(null);
  useEffect(() => { api("/api/settings").then((c) => setList(c.senses?.local_only ?? []), (e) => setMsg({ tone: "err", text: e.message })); }, []);
  const set = async (name: string, on: boolean) => {
    const next = on ? [...new Set([...(list ?? []), name])] : (list ?? []).filter((x) => x !== name);
    setList(next);
    try { await api("/api/settings", { method: "PATCH", body: JSON.stringify({ senses: { local_only: next } }) }); setMsg(null); }
    catch (e: any) { setMsg({ tone: "err", text: e.message }); }
  };
  return (
    <Panel title="Private senses" index="§local" meta="only with a model on this PC">
      <p className="iw-body-sm">On: the sense works with llama.cpp or LM Studio, and switches off while OpenRouter answers (or another hosted
        model): it isn't read, stays out of every prompt, and its tools are hidden, so that data never leaves this PC.</p>
      {msg && <p className="msg"><Tag tone={msg.tone} /> {msg.text}</p>}
      {list && <div className="form-grid">{PRIVATE_SENSES.map(([name, label]) => (
        <label key={name} className="iw-field"><span className="iw-eyebrow">{label}</span>
          <Switch label={`${label}: only with a local model`} checked={list.includes(name)} onChange={(v) => set(name, v)} /></label>))}</div>}
    </Panel>
  );
}

/** OpenRouter's key, its spending limits, and the local engine that answers when it can't. */
function Fallback({ data, reload }: { data: any; reload: () => void }) {
  const f = data.fallback;
  const [msg, setMsg] = useState<{ tone: Tone; text: string } | null>(null);
  const [day, setDay] = useState(String(f.budget_day_usd || ""));
  const [month, setMonth] = useState(String(f.budget_month_usd || ""));
  const save = async (patch: object, done: string) => {
    try { await api("/api/settings", { method: "PATCH", body: JSON.stringify({ llm: patch }) }); setMsg({ tone: "ok", text: done }); reload(); }
    catch (e: any) { setMsg({ tone: "err", text: e.message }); }
  };
  const money = (v: string) => Math.max(0, Number(v.replace(",", ".")) || 0);
  return (
    <Panel title="OpenRouter, limits and fallback" index="§01.4"
      meta={`spent today $${f.spent.day.toFixed(4)} · this month $${f.spent.month.toFixed(4)}`}>
      {msg && <p className="msg"><Tag tone={msg.tone} /> {msg.text}</p>}
      {f.over && <p className="msg"><Tag tone="warn" /> {f.over}: answering locally until it resets.</p>}
      <div className="form-grid">
        <Field label="OpenRouter API key" type="password" mono autoComplete="off"
          placeholder={data.openrouter_key ? "saved · paste to replace" : "sk-or-…"}
          hint="openrouter.ai → Keys. Saved in this PC's .env only, never shown again. A key with $10+ of credit lifts the free models' daily cap."
          onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
          onBlur={async (e) => {
            const value = e.target.value.trim(); if (!value) return; e.target.value = "";
            try { await api("/api/secret", { method: "PUT", body: JSON.stringify({ key: "OPENROUTER_API_KEY", value }) });
              setMsg({ tone: "ok", text: "OpenRouter key saved." }); reload(); }
            catch (err: any) { setMsg({ tone: "err", text: err.message }); }
          }} />
        <Select label="When OpenRouter can't answer" value={f.backend}
          onChange={(v) => save({ fallback_backend: v }, `Falls back to ${ENGINE_NAME[v]}.`)}
          options={[["llama", "llama.cpp (its chosen model)"], ["lmstudio", "LM Studio (its chosen model)"]]}
          hint="Unreachable, out of credit, rate limited, or over a limit below: this engine answers, with the model chosen for it, until OpenRouter is usable again." />
        <Field label="Daily limit" prefix="$" mono value={day} placeholder="no limit" onChange={(e) => setDay(e.target.value)}
          onBlur={() => money(day) !== f.budget_day_usd && save({ budget_day_usd: money(day) }, money(day) ? `Daily limit $${money(day)}.` : "No daily limit.")}
          hint="What OpenRouter may charge per day before the local fallback. Empty: no limit." />
        <Field label="Monthly limit" prefix="$" mono value={month} placeholder="no limit" onChange={(e) => setMonth(e.target.value)}
          onBlur={() => money(month) !== f.budget_month_usd && save({ budget_month_usd: money(month) }, money(month) ? `Monthly limit $${money(month)}.` : "No monthly limit.")}
          hint="Per calendar month. The Budget tab shows where it went." />
      </div>
    </Panel>
  );
}

/** Every conversation of the active persona starts over (voice, console, Telegram, Discord). For when the model got
 * stuck on old details. Memory, goals, the board and the persona stay. */
function ClearContext() {
  const name = useContext(PersonaName);
  const [msg, setMsg] = useState<{ tone: Tone; text: string } | null>(null);
  const clear = async () => {
    if (!confirm(`Clear every conversation with ${name}? Memory, goals and the board stay.`)) return;
    setMsg({ tone: "run", text: "Clearing." });
    try {
      const r = await api("/api/control", { method: "POST", body: JSON.stringify({ cmd: "clear_context" }) });
      setMsg({ tone: "ok", text: `Cleared ${r.cleared} messages. The next reply starts fresh.` });
    } catch (e: any) { setMsg({ tone: "err", text: e.message }); }
  };
  const tidy = async () => {
    setMsg({ tone: "run", text: "Tidying memory: repeats, stale facts, finished goals and done follow-ups." });
    try {
      const r = await api("/api/memory/tidy", { method: "POST" });
      setMsg({ tone: "ok", text: r.removed.length ? `Removed ${r.removed.length}: ${r.removed.join(" · ")}` : "Memory is clean: nothing to remove." });
    } catch (e: any) { setMsg({ tone: "err", text: e.message }); }
  };
  return (
    <Panel title="Current conversation" index="§01.3"
      actions={<span className="row-gap"><Button size="sm" onClick={tidy}>Tidy memory</Button><Button size="sm" onClick={clear}>Clear context</Button></span>}>
      <p className="iw-body-sm">Clear context starts every conversation with {name} over: voice, console, Telegram and Discord. What it remembers
        about you, goals and the board stay. Tidy memory removes repeats, facts that were only true for a day, finished goals and done
        follow-ups (it also runs by itself once a day; backups stay in the memory folder).</p>
      {msg && <p className="msg" aria-live="polite"><Tag tone={msg.tone} /> {msg.text}</p>}
    </Panel>
  );
}

/** "Google_Gemma 4 12B It" → "Gemma 4 12B It": the GGUF's own name, without the uploader's org prefix. */
const niceName = (n: string) => n.replace(/^(google|qwen|mistralai|meta-llama|microsoft|nvidia|deepseek-ai)_/i, "").replaceAll("_", " ");

/** Which model serves when: desk, while gaming (hot swap, frees VRAM for the game), and per persona (Persona tab). */
function ModelProfiles({ data, reload }: { data: any; reload: () => void }) {
  const [msg, setMsg] = useState<{ tone: Tone; text: string } | null>(null);
  const p = data.profiles;
  const usable = data.models.filter((m: any) => m.supported).map((m: any) => [m.id, `${niceName(m.name)} · ${m.vram_gb.toFixed(1)} GB · ${m.fit}`] as [string, string]);
  const put = async (profile: string, model: string) => {
    setMsg({ tone: "run", text: `Setting the ${profile} model.` });
    try {
      await api(`/api/profiles/${profile}`, { method: "PUT", body: JSON.stringify({ model, override: true }) });
      setMsg({ tone: "ok", text: `${profile === "game" ? "While gaming" : "At the desk"}: ${model}.` });
    } catch (e: any) { setMsg({ tone: "err", text: e.message }); }
    reload();
  };
  const byId = (id: string) => data.models.find((m: any) => m.id === id);
  const desk = byId(p.desk), game = byId(p.game || p.desk);
  return (
    <Panel title="Which model, when" index="§01.1" meta={`now: ${niceName(byId(p.loaded)?.name ?? p.loaded)} · ${p.profile === "game" ? "gaming" : "at the desk"}`}>
      {msg && <p className="msg"><Tag tone={msg.tone} /> {msg.text}</p>}
      <div className="form-grid">
        <Select label="At the desk" value={p.desk} onChange={(v) => put("desk", v)} options={usable}
          hint="The main model, unless the active persona prefers another." />
        <Select label="While gaming (hot swap)" value={p.game} onChange={(v) => put("game", v)}
          options={[["", "Same as the desk model"], ...usable]}
          hint="Loaded when a game takes the GPU, and swapped back after: pick a lighter one to leave VRAM to the game." />
      </div>
      <div className="grid2">  {/* each role against its own budget: the desk model never had to fit next to a game */}
        {desk && <Meter label={`Desk · ${niceName(desk.name)} · of 22 GB`} value={desk.vram_gb / 22} warnAt={0.9}
          detail={`${desk.vram_gb.toFixed(1)} GB estimated · ${desk.quant}`} />}
        {game && <Meter label={`Gaming · ${niceName(game.name)} · of 10 GB`} value={game.vram_gb / 10} warnAt={0.9}
          detail={game.vram_gb > 10 ? "Too big next to a game: pick a lighter gaming model above." : `${game.vram_gb.toFixed(1)} GB estimated · leaves room for the game`} />}
      </div>
      <p className="iw-body-sm hint-line">{p.persona.model
        ? <>{p.persona.name} prefers <span className="iw-mono">{p.persona.model}</span> (Persona tab), used at the desk.</>
        : <>Each persona can prefer its own model: Persona tab, “Preferred model”.</>} Right now it wants <span className="iw-mono">{p.wanted}</span>.</p>
    </Panel>
  );
}

const SUGGESTED = [["Mistral Small 3.2 24B", "unsloth/Mistral-Small-3.2-24B-Instruct-2506-GGUF"],
  ["Qwen 3.6 27B", "unsloth/Qwen3.6-27B-GGUF"], ["Gemma 4 12B", "unsloth/gemma-4-12b-it-GGUF"]];
const gb = (b: number) => `${(b / 1e9).toFixed(1)} GB`;

/** Hugging Face: search GGUF repos (most downloaded first), pick a file, download it into the models folder. */
function ModelDownloads({ data, reload }: { data: any; reload: () => void }) {
  const [q, setQ] = useState("");
  const [repos, setRepos] = useState<any[]>([]);
  const [repo, setRepo] = useState("");
  const [files, setFiles] = useState<any[]>([]);
  const [dir, setDir] = useState<string>(data.dir);
  const [msg, setMsg] = useState<{ tone: Tone; text: string } | null>(null);
  const [downloads, setDownloads] = useState<any[]>(data.downloads ?? []);
  const [gated, setGated] = useState(false);
  const [asking, setAsking] = useState<{ file: string; size: number } | null>(null);
  const [blocked, setBlocked] = useState("");
  useEffect(() => {  // progress while anything downloads
    if (!downloads.some((d) => d.state === "downloading")) return;
    const t = setInterval(() => api("/api/models").then((r) => {
      setDownloads(r.downloads);
      if (!r.downloads.some((d: any) => d.state === "downloading")) reload();
    }, () => {}), 2000);
    return () => clearInterval(t);
  }, [downloads]);
  const search = async (term: string) => {
    setMsg({ tone: "run", text: "Searching Hugging Face." }); setRepo(""); setFiles([]);
    try { setRepos((await api(`/api/models/hf?q=${encodeURIComponent(term)}`)).repos); setMsg(null); }
    catch (e: any) { setMsg({ tone: "err", text: e.message }); }
  };
  const open = async (r: string) => {
    setRepo(r); setFiles([]); setMsg({ tone: "run", text: `Reading ${r}.` });
    try { const x = await api(`/api/models/hf?repo=${encodeURIComponent(r)}`); setFiles(x.files); setGated(!!x.gated); setMsg(null); }
    catch (e: any) { setMsg({ tone: "err", text: e.message }); }
  };
  const download = async () => {
    if (!asking) return;
    try {
      const st = await api("/api/models/download", { method: "POST", body: JSON.stringify({ repo, file: asking.file }) });
      setDownloads((ds) => [...ds.filter((d) => d.file !== asking.file), st]);
      setAsking(null);
    } catch (e: any) { setBlocked(e.message); }
  };
  const saveDir = async () => {
    try {
      await api("/api/settings", { method: "PATCH", body: JSON.stringify({ llm: { models_dir: dir.trim() } }) });
      setMsg({ tone: "ok", text: "Models folder saved. Move your .gguf files there, then Rescan." }); reload();
    } catch (e: any) { setMsg({ tone: "err", text: e.message }); }
  };
  return (
    <Panel title="Get models" index="§01.3" meta="Hugging Face, GGUF"
      actions={<Button size="sm" onClick={() => api("/api/models/open-folder", { method: "POST" }).catch((e) => setMsg({ tone: "err", text: e.message }))}>Open folder</Button>}>
      {msg && <p className="msg"><Tag tone={msg.tone} /> {msg.text}</p>}
      <div className="form-grid">
        <Field label="Models folder" mono value={dir} onChange={(e) => setDir(e.target.value)}
          hint="The one place language models live and download to; another SSD is fine. Empty: models\llm beside the installation. Voices, speech and hearing models stay beside the installation."
          onKeyDown={(e) => e.key === "Enter" && saveDir()} />
        <label className="iw-field"><span className="iw-eyebrow">&nbsp;</span>
          <span><Button size="sm" onClick={saveDir} disabled={dir === data.dir}>Save folder</Button></span></label>
      </div>
      {downloads.length > 0 && <div className="stack">{downloads.map((d) => (
        <Meter key={d.file} label={`${d.state === "done" ? "Downloaded" : d.state === "error" ? "Failed" : "Downloading"} · ${d.file}`}
          value={d.total ? d.done / d.total : 0} warnAt={2}
          detail={d.state === "error" ? d.error : `${gb(d.done)} of ${gb(d.total)} · ${d.repo}`} />))}</div>}
      <div className="form-grid">
        <Field label="Search Hugging Face" value={q} placeholder="e.g. Qwen3.6 27B" onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && search(q)} hint="GGUF repos, most downloaded first." />
        <label className="iw-field"><span className="iw-eyebrow">Suggested</span>
          <span className="row-gap">{SUGGESTED.map(([label, r]) => <Button key={r} size="sm" onClick={() => open(r)}>{label}</Button>)}</span></label>
      </div>
      {repos.length > 0 && !repo && <Table rows={repos} rowKey={(r: any) => r.repo} columns={[
        { key: "repo", label: "Repository", mono: true },
        { key: "downloads", label: "Downloads", align: "num", render: (r: any) => r.downloads.toLocaleString() },
        { key: "likes", label: "Likes", align: "num" },
        { key: "updated", label: "Updated", mono: true },
        { key: "go", label: "", render: (r: any) => <Button size="sm" onClick={() => open(r.repo)}>Files</Button> }]} />}
      {repo && <>
        <p className="iw-body-sm hint-line"><span className="iw-mono">{repo}</span> · <a href={`https://huggingface.co/${repo}`} target="_blank" rel="noreferrer">model card</a> ·{" "}
          <button className="linkish" onClick={() => setRepo("")}>back to results</button></p>
        <Table rows={files} rowKey={(f: any) => f.file} columns={[
          { key: "file", label: "File", mono: true },
          { key: "size", label: "Size", align: "num", render: (f: any) => gb(f.size) },
          { key: "fit", label: "", render: (f: any) => f.vision
            ? <span title="Lets this repo's model read photos and scanned pages. Download it alongside the model."><Tag tone="plain">VISION ADD-ON</Tag></span>
            : <Tag tone={f.size / 1e9 + 1.5 <= 10 ? "ok" : f.size / 1e9 + 1.5 <= 22 ? "warn" : "err"}>
            {f.size / 1e9 + 1.5 <= 10 ? "FITS GAME" : f.size / 1e9 + 1.5 <= 22 ? "FITS DESK" : "TOO LARGE"}</Tag> },
          { key: "go", label: "", render: (f: any) => <Button size="sm" variant="primary"
            disabled={downloads.some((d) => d.file === f.file && d.state === "downloading")} onClick={() => { setBlocked(""); setAsking({ file: f.file, size: f.size }); }}>Download</Button> }]} />
        <p className="iw-body-sm hint-line">Q4_K_M is the usual sweet spot; the fit tag is a rough guess (weights + 1.5 GB), Rescan shows the real estimate.
          {files.some((f) => f.vision) && <> The <span className="iw-mono">mmproj</span> file is the vision add-on: it goes beside the model and works with any of its quants.</>}</p>
      </>}
      <DownloadDialog open={!!asking} title={asking?.file ?? ""} source={`https://huggingface.co/${repo}`} dest={data.dir}
        what={asking?.file.toLowerCase().includes("mmproj")
          ? `The vision add-on for ${repo}'s model: it lets the agent read photos you send and scanned pages. It's saved beside the model, and the model reloads with it when done.`
          : `A language model from ${repo}. Check its model card for the licence and the prompt format.`}
        size={asking?.size} login={gated} steps={gated ? HF_STEPS : undefined} blocked={blocked}
        onToken={() => setBlocked("")} onConfirm={download} onClose={() => setAsking(null)} />
    </Panel>
  );
}

// --- §02 Chat ------------------------------------------------------------------------------------

type Line = { who: "you" | "agent" | "tool"; text: string; tone?: Tone };

function Chat() {
  const name = useContext(PersonaName);
  const [log, setLog] = useState<Line[]>([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<{ id: string; summary: string; risk: string } | null>(null);
  const end = useRef<HTMLDivElement>(null);
  // Block body: WebView2's scrollIntoView returns a Promise, and an effect returning one crashes React on unmount.
  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [log]);

  const send = async () => {
    const t = text.trim();
    if (!t || busy) return;
    setText(""); setBusy(true);
    setLog((l) => [...l, { who: "you", text: t }, { who: "agent", text: "" }]);
    const append = (s: string) => setLog((l) => {
      const i = l.map((x) => x.who).lastIndexOf("agent");
      return l.map((x, j) => (j === i ? { ...x, text: x.text + s } : x));
    });
    try {
      for await (const ev of sse("/api/chat", { text: t })) {
        if (ev.type === "text_delta") append(ev.text);
        else if (ev.type === "tool_started")
          setLog((l) => [...l.slice(0, -1), { who: "tool", text: ev.tool.replace("__", " · "), tone: "run" }, l[l.length - 1]]);
        else if (ev.type === "tool_completed")
          setLog((l) => l.map((x) => (x.who === "tool" && x.tone === "run" && x.text === ev.tool.replace("__", " · ")
            ? { ...x, tone: ev.ok ? "ok" : "err", text: `${x.text}  ${ev.ms} ms` } : x)));
        else if (ev.type === "approval_request") setPending({ id: ev.id, summary: ev.summary, risk: ev.risk });
        else if (ev.type === "error") append(`[ERR] ${ev.message}`);
      }
    } finally { setBusy(false); setPending(null); }
  };
  const decide = async (yes: boolean) => {  // AG-19: the run is paused until this, or until it times out (denied)
    const p = pending;
    setPending(null);
    if (p) await api(`/api/approvals/${p.id}`, { method: "POST", body: JSON.stringify({ yes }) }).catch(() => {});
  };

  return (
    <Panel title="Session desktop-text" index="§02.1" meta={busy ? `${name} is writing` : `${log.filter((l) => l.who === "you").length} messages`}>
      <div className="iw-console chatlog">
        {log.length === 0 && <div className="iw-console__line"><span className="iw-console__who">--</span><span className="iw-body-sm">No messages yet.</span></div>}
        {log.map((m, i) => (
          <div key={i} className="iw-console__line">
            <span className={`iw-console__who ${m.who === "agent" ? "iw-console__who--agent" : ""}`}>
              {m.who === "tool" ? <Tag tone={m.tone} /> : m.who === "agent" ? name.toLowerCase() : m.who}
            </span>
            <span>{m.text}{busy && i === log.length - 1 && m.who === "agent" && <span className="iw-console__cursor" />}</span>
          </div>))}
        <div ref={end} />
      </div>
      {pending && (
        <div className="msg approval" role="alertdialog" aria-label="Approval needed">
          <Tag tone={pending.risk === "destructive" ? "err" : "warn"}>{pending.risk.toUpperCase()}</Tag> {pending.summary}?
          <Button size="sm" variant="primary" onClick={() => decide(true)} autoFocus>Yes</Button>
          <Button size="sm" onClick={() => decide(false)}>No</Button>
        </div>)}
      <form className="chatform" onSubmit={(e) => { e.preventDefault(); send(); }}>
        <Field prefix=">" mono value={text} onChange={(e) => setText(e.target.value)} placeholder={`Ask ${name} something`} autoFocus />
        <Button variant="primary" type="submit" disabled={busy || !text.trim()} kbd="⏎">Send</Button>
      </form>
    </Panel>
  );
}

// --- Audio: voiceprint enrollment (SPK-01) and the echo test (AEC-01) -------------------------------

function VoiceChecks() {
  const name = useContext(PersonaName);
  const [enroll, setEnroll] = useState<any>(null);
  const [echo, setEcho] = useState<any>(null);
  const [err, setErr] = useState("");
  const load = () => api("/api/enroll").then(setEnroll, (e) => setErr(e.message));
  useEffect(() => { load(); }, []);
  useEffect(() => {  // follow the phrases while enrolling
    if (!enroll?.active) return;
    const t = setInterval(load, 700);
    return () => clearInterval(t);
  }, [enroll?.active]);
  const start = () => api("/api/enroll", { method: "POST" }).then(setEnroll, (e) => setErr(e.message));
  const test = async () => {
    setEcho({ running: true }); setErr("");
    try { setEcho(await api("/api/echo-test", { method: "POST" })); } catch (e: any) { setEcho(null); setErr(e.message); }
  };
  return (
    <div className="stack">
      {err && <p className="msg"><Tag tone="err" /> {err}</p>}
      <Panel title="Your voiceprint" index="§aud.1" meta={enroll?.enrolled || enroll?.result ? "enrolled" : "not enrolled"}
        actions={<Button size="sm" variant="primary" disabled={enroll?.active} onClick={start}>{enroll?.enrolled ? "Re-enroll" : "Enroll my voice"}</Button>}>
        {enroll?.active ? (
          <p className="msg" aria-live="polite"><Tag tone="run">{`${enroll.index + 1}/${enroll.total}`}</Tag> Say: <strong>“{enroll.phrase}”</strong></p>
        ) : enroll?.result ? (
          <p className="msg"><Tag tone="ok" /> Enrolled from {enroll.result.phrases} phrases (similarity {enroll.result.mean_similarity}).</p>
        ) : null}
        <p className="iw-body-sm hint-line">Read ten short phrases at your normal distance from the mic. Then {name} answers your voice
          and ignores the TV, games and other people unless guests are allowed (Behaviour → speaker).</p>
      </Panel>
      <Panel title="Echo test" index="§aud.2" meta={echo?.echo_below_playback_db != null ? `${echo.echo_below_playback_db} dB` : "speakers"}
        actions={<Button size="sm" disabled={echo?.running} onClick={test}>{echo?.running ? "Listening" : "Run echo test"}</Button>}>
        {echo?.echo_below_playback_db != null && (
          <p className="msg"><Tag tone={echo.pass ? "ok" : "warn"} /> What reaches the mic is {echo.echo_below_playback_db} dB below what {name} plays
            {echo.pass ? " (target: 25 dB or more)." : ". Under 25 dB: lower the speaker volume or use a headset (Audio → headset mode)."}</p>)}
        <p className="iw-body-sm hint-line">Plays a short sweep through {name}'s voice; stay quiet for two seconds.</p>
      </Panel>
    </div>
  );
}

// --- Integrations: connection status and the calendar sign-in ------------------------------------

type Msg = { tone: Tone; text: string } | null;
const ago = (ts: number) => { const m = Math.round((Date.now() / 1000 - ts) / 60); return m < 1 ? "just now" : m < 90 ? `${m} min ago` : `${Math.round(m / 60)} h ago`; };
const link = (href: string, text: string) => <a href={href} target="_blank" rel="noreferrer">{text}</a>;

/** One integration, always the same shape: name and state, one status line, its keys and action, then feedback
 * right where the action happened (not at the top of a long page), then how to set it up. */
function Card({ title, tone, status, msg, help, steps, children, guide = "Docs\\INTEGRATIONS.md", wide }: {
  title: string; tone: Tone; status: ReactNode; msg?: Msg; help?: ReactNode; steps?: ReactNode[]; children?: ReactNode;
  guide?: string; wide?: boolean;
}) {
  return (
    <article className={`card${wide ? " card--wide" : ""}`}>
      <header className="card__head"><h3 className="card__title">{title}</h3><Tag tone={tone} /></header>
      <p className="card__status">{status}</p>
      {children && <div className="card__ctl">{children}</div>}
      <p className="card__msg" role="status" aria-atomic="true">{msg && <><Tag tone={msg.tone} /> {msg.text}</>}</p>
      {help && <p className="card__help">{help}</p>}
      {steps && (  // same place in every card; open until it's set up, then out of the way (React only sets it once)
        <details className="card__setup" open={tone === "idle" || tone === "warn" || tone === "err" || undefined}>
          <summary>How to set it up</summary>
          <ol>{steps.map((s, i) => <li key={i}>{s}</li>)}</ol>
          <p className="card__guide">The same steps, with troubleshooting: <span className="iw-mono">{guide}</span></p>
        </details>)}
    </article>
  );
}

const code = (t: string) => <span className="iw-mono">{t}</span>;
/** Setup steps per integration: the in-app copy of Docs/INTEGRATIONS.md (keep the two in step). */
const STEPS: Record<string, ReactNode[]> = {
  tg: [<>In Telegram, open {link("https://t.me/BotFather", "@BotFather")}, send {code("/newbot")} and pick a name. Copy the token.</>,
    <>Paste it in <b>Bot token</b> and restart ah-core.</>,
    <>Message your bot: it replies with your user id. Put it in <b>Options → Telegram → Your Telegram user id</b>.</>,
    <>Optional: send it your location at home and say "this is home".</>],
  ub: [<>Get a second number with Telegram (a cheap SIM or eSIM; it only receives the login code).</>,
    <>On {link("https://my.telegram.org", "my.telegram.org")}, log in with <b>that</b> number → API development tools → create an app. Copy api_id and api_hash.</>,
    <>Paste both here, then the account's number, the code Telegram sends it, and its two-step password if it has one.</>,
    <>On <b>your</b> phone: Telegram → Settings → Privacy and Security → Calls → Always allow → add the account. Otherwise its calls are refused.</>],
  dc: [<>{link("https://discord.com/developers/applications", "Developer portal")} → New Application → Bot → Reset Token; copy it.</>,
    <>Same page: turn on Server Members and Message Content intents.</>,
    <>OAuth2 → URL Generator: scopes {code("bot")} + {code("applications.commands")}; Send Messages, Read Message History, Connect, Speak, Change Nickname. Add it to your server.</>,
    <>Paste the token here and restart ah-core. Your Discord user id (Developer Mode → right-click yourself → Copy User ID) goes in <b>Options → Discord</b>.</>],
  phone: [<>Run a Cloudflare Tunnel to {code("127.0.0.1:4621")} ({code("deploy\\cloudflared")}); only /phone and /webhook answer there.</>,
    <>OwnTracks on the phone: mode HTTP, URL {code("https://<your tunnel>/phone")}, password = the {code("WEBHOOK_TOKEN")} line in .env.</>,
    <>Optional, watch data: HC Webhook to the same URL with header {code("X-Webhook-Token")}.</>,
    <>At home, send your location to the Telegram bot and say "this is home".</>,
    <>Optional, phone status (calls, Do Not Disturb, earbuds, car, alarm): small flows in {link("https://llamalab.com/automate/", "Automate")} (free)
      posting to the same /phone URL. The flows and their JSON: {code("Docs\\INTEGRATIONS.md")} → Phone status.</>],
  cal: [<>{link("https://console.cloud.google.com", "Google Cloud console")} → new project → APIs & Services → enable <b>Google Calendar API</b> and <b>Gmail API</b>.</>,
    <>OAuth consent screen: External; add <b>every</b> Google account you'll connect as a test user.</>,
    <>Credentials → Create OAuth client ID → <b>Desktop app</b> (or Web application, adding the redirect URI above). Paste its client ID and secret here.</>,
    <>Press <b>Connect a Google account</b>; then <b>Add another Google account</b> for each email. All of them are read.</>],
  al: [<>{link("https://anilist.co/settings/developer", "anilist.co/settings/developer")} → Create new client, redirect {code("http://127.0.0.1:8774/anilist/callback")}.</>,
    <>Its id in <b>Options → AniList → Client ID</b>, its secret here, then <b>Connect AniList</b>.</>],
  claude: [<>In a terminal, run {code("claude setup-token")} and sign in with your Claude account.</>,
    <>Paste the token it prints in <b>Claude Code token</b>. It uses your subscription, not API credits.</>],
  money: [<>On {link("https://meu.pluggy.ai", "meu.pluggy.ai")}, sign in and connect your banks (each asks for consent in its app).</>,
    <>On {link("https://dashboard.pluggy.ai", "dashboard.pluggy.ai")}, create an application with the MeuPluggy connector; its Client ID and Secret go here.</>,
    <>Press <b>Find my banks</b>: each bank shows up in the dropdown at its next daily sync (within 24 h). Pick the ones to use. Or add one by its Item ID right away.</>],
  companion: [<>Have the tunnel working first (the <b>Phone location</b> card): the app reaches this hub through it, over {code("wss://")}. Sharing the app with a friend? Their own hub fills in its own address here.</>,
    <>No adb yet? Press <b>Get adb</b> (Google's platform-tools, about 7 MB).</>,
    <><b>Phone:</b> Settings → About phone → Software information → tap Build number 7 times. Then Developer options → <b>Wireless debugging</b> on (same Wi-Fi as this PC).</>,
    <><b>Watch:</b> Settings → About watch → Software → tap Software version 5 times. Then Developer options → <b>ADB debugging</b> and <b>Wireless debugging</b> on.</>,
    <>On the device, Wireless debugging → <b>Pair new device</b> (on the watch: Pair new device): type the ip:port and 6-digit code it shows under <b>Pair</b>, then the ip:port on the Wireless debugging screen itself under <b>Connect</b>.</>,
    <>The device appears in the list: <b>Install</b>, then <b>Configure</b>. That sends the address, token and intervals below, and opens the app.</>,
    <>On the device, tap <b>Connect</b> and allow everything it asks: location <b>all the time</b> and Health Connect (steps, sleep, HRV) on the phone, heart rate on the watch, and no battery optimisation. It shows <b>Connected</b>; here it shows up as live.</>,
    <>Change an interval below, then <b>Configure</b> again: the app restarts with it.</>],
  routes: [<>In {link("https://console.cloud.google.com/apis/library/routes.googleapis.com", "Google Cloud")}, enable the <b>Routes API</b> (billing must be on; the monthly free tier covers personal use).</>,
    <>APIs &amp; Services → Credentials → Create credentials → <b>API key</b>; restrict it to the Routes API.</>,
    <>Paste it here. Your start point and destination go to Google for each route.</>],
  steam: [<>Your profile in <b>Options → Steam</b>: the 17-digit SteamID64, the profile URL or your custom profile name.</>,
    <>Steam → Edit Profile → Privacy Settings: Game details and Friends list Public.</>,
    <>For friends online, a {link("https://steamcommunity.com/dev/apikey", "Web API key")} (any domain name) here.</>],
};


function Connections({ health, onChanged }: { health: any; onChanged: () => void }) {
  const [msgs, setMsgs] = useState<Record<string, Msg>>({});
  const say = (card: string, tone: Tone, text: string) => setMsgs((m) => ({ ...m, [card]: { tone, text } }));
  const tg = health?.telegram, cal = health?.calendar, dc = health?.discord, ph = health?.phone, al = health?.anilist;
  const ub = health?.userbot, has = (k: string) => !!health?.secrets?.[k], senses = health?.senses ?? {};
  const act = async (card: string, path: string, init: RequestInit, ok: string) => {
    say(card, "run", "Working…");
    try { await api(path, init); say(card, "ok", ok); onChanged(); }
    catch (e: any) { say(card, "err", e.message); }
  };
  // One field per key, the same everywhere: a visible label, saved to .env on Enter or leaving the field, never shown again.
  const secret = (card: string, key: string, label: string) => (
    <Field key={key} label={label} type="password" mono placeholder={has(key) ? "saved · paste to replace" : "paste here"}
      autoComplete="off" onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
      onBlur={async (e) => {
        const value = e.target.value.trim(); if (!value) return; e.target.value = "";
        say(card, "run", `Saving ${label}…`);
        try { const r = await api("/api/secret", { method: "PUT", body: JSON.stringify({ key, value }) });
          say(card, "ok", `${label} saved to .env.${r.restart ? " Restart ah-core to use it." : ""}`); onChanged(); }
        catch (err: any) { say(card, "err", err.message); }
      }} />);
  // A setting from config/ah.toml typed right in its card (not secret): saved on Enter or leaving the field.
  const setting = (card: string, patch: (v: string) => object, label: string, value: string, placeholder = "") => (
    <Field key={label} label={label} mono defaultValue={value} placeholder={placeholder} autoComplete="off"
      onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
      onBlur={async (e) => {
        const v = e.target.value.trim(); if (v === value) return;
        say(card, "run", `Saving ${label}…`);
        try { await api("/api/settings", { method: "PATCH", body: JSON.stringify(patch(v)) }); say(card, "ok", `${label} saved.`); onChanged(); }
        catch (err: any) { say(card, "err", err.message); }
      }} />);
  const step = (card: string, path: string, field: string, label: string, type = "text") => (
    <Field label={label} type={type} mono autoComplete="off" placeholder="then press Enter"
      onKeyDown={(e) => { if (e.key === "Enter") { const v = e.currentTarget.value.trim(); e.currentTarget.value = "";
        if (v) act(card, path, { method: "POST", body: JSON.stringify({ [field]: v }) }, `${label}: sent.`); } }} />);
  // A sense refreshed in the background (money, Steam): what it last found, or why it failed.
  const sensed = (names: string[]): [Tone, ReactNode] | null => {
    const s = names.map((n) => senses[n]).filter(Boolean);
    if (!s.length) return null;
    const bad = s.find((x: any) => !x.ok);
    return [bad ? "err" : "ok", `${bad ? bad.said : s.map((x: any) => x.said).join(" · ")} · ${ago(Math.max(...s.map((x: any) => x.at)))}`];
  };
  const money = sensed(["money"]), steam = sensed(["friends", "wishlist"]);

  return (<>
    <h2 className="group-h iw-eyebrow">Messages and calls</h2>
    <div className="cards">
      <Card title="Telegram bot" tone={tg?.status === "ready" ? (tg.owner_set ? "ok" : "warn") : tg ? "err" : "idle"} msg={msgs.tg}
        status={tg ? `${tg.bot} · ${tg.status}${tg.status === "ready" && !tg.owner_set ? ": message the bot for your user id, then set it below" : ""}` : "Off"}
        help="Messages and voice notes with you, and approval buttons." steps={STEPS.tg}>
        {!tg && secret("tg", "TELEGRAM_BOT_TOKEN", "Bot token")}
      </Card>
      <Card title="Telegram account" tone={ub?.status === "ready" ? "ok" : ub ? "warn" : "idle"} msg={msgs.ub}
        status={ub ? <>{ub.me}{ub.name && <> · shown as <b>{ub.name}</b></>} · {ub.status}{ub.in_call && " · in a call"}</> : "Off"}
        help={ub?.status === "ready" ? "Its name, bio and photo follow the active persona. If your phone shows another name, you saved it as a contact: Telegram shows your contact name instead."
          : "The agent's own account on a second number: its own profile, and real phone calls both ways."} steps={STEPS.ub}>
        {!ub && <>{secret("ub", "TELEGRAM_API_ID", "api_id")}{secret("ub", "TELEGRAM_API_HASH", "api_hash")}</>}
        {ub?.status === "login needed" && step("ub", "/api/userbot/code", "phone", "Account's number (+55…)")}
        {ub?.status === "code sent" && step("ub", "/api/userbot/login", "code", "Code Telegram sent")}
        {ub?.status === "password needed" && step("ub", "/api/userbot/login", "password", "Two-step password", "password")}
      </Card>
      <Card title="Discord" tone={dc?.status === "ready" ? "ok" : dc ? "err" : "idle"} msg={msgs.dc}
        status={dc ? `${dc.user} · ${dc.status}${dc.voice ? ` · in ${dc.voice}` : ""}` : "Off"}
        help="Server chat and voice calls with your friends; calls with you only when you ask for Discord." steps={STEPS.dc}>
        {!dc && secret("dc", "DISCORD_BOT_TOKEN", "Bot token")}
      </Card>
    </div>

    <h2 className="group-h iw-eyebrow">Where you are and what's next</h2>
    <div className="cards">
      <Card title="Phone location" tone={ph && ph.place !== "unknown" ? "ok" : "idle"}
        status={ph && ph.place !== "unknown"
          ? `${ph.place}${ph.activity ? ` · ${ph.activity}` : ""}${ph.battery != null ? ` · battery ${ph.battery}%` : ""} · ${ph.age_min} min ago`
          : "No recent location"}
        help="Where you are, and from a watch: steps, heart rate, sleep, workouts." steps={STEPS.phone} />
      <Companion msg={msgs.companion} say={(tone, text) => say("companion", tone, text)} setting={setting} />
      <GoogleCard cal={cal} msg={msgs.cal} say={(tone, text) => say("cal", tone, text)} onChanged={onChanged}
        clientId={setting("cal", (v) => ({ calendar: { client_id: v, ...(cal?.provider ? {} : { provider: "google" }) } }),
          "OAuth client ID", cal?.client_id ?? "", "….apps.googleusercontent.com")}
        clientSecret={secret("cal", "GOOGLE_CLIENT_SECRET", "OAuth client secret")} />
      <Card title="Routes" tone={has("GOOGLE_MAPS_API_KEY") ? "ok" : "idle"} msg={msgs.routes}
        status={has("GOOGLE_MAPS_API_KEY") ? "Google Routes: live traffic" : "No key: routes from Valhalla (OpenStreetMap), without traffic"}
        help="Directions and how long to get somewhere with live traffic, and when to leave for your next event." steps={STEPS.routes}>
        {secret("routes", "GOOGLE_MAPS_API_KEY", "Google Maps API key")}
      </Card>
      <Card title="AniList" tone={al?.connected ? "ok" : al?.client_set ? "warn" : "idle"} msg={msgs.al}
        status={al?.connected ? "Connected: notifications, lists, recommendations" : al?.client_set ? "Ready to connect" : "Off"}
        help="New episodes of what you watch, your lists, recommendations." steps={STEPS.al}>
        {!al?.connected && secret("al", "ANILIST_CLIENT_SECRET", "Client secret")}
        {al?.client_set && !al?.connected && <Button size="sm" variant="primary" onClick={() => act("al", "/api/anilist/connect",
          { method: "POST" }, "Approve in the browser tab that opened; this updates when it's done.")}>Connect AniList</Button>}
        {al?.connected && <Button size="sm" onClick={() => act("al", "/api/anilist/disconnect", { method: "POST" }, "Disconnected.")}>Disconnect</Button>}
      </Card>
    </div>

    <h2 className="group-h iw-eyebrow">A stronger model</h2>
    <div className="cards">
      <Card title="Claude" tone={has("CLAUDE_CODE_OAUTH_TOKEN") ? "ok" : "idle"} msg={msgs.claude}
        status={has("CLAUDE_CODE_OAUTH_TOKEN") ? "Connected: asks you before every use" : "Off"}
        help="For hard tasks. Your subscription, not API credits; every task asks you first, and it can't run commands."
        steps={STEPS.claude}>
        {secret("claude", "CLAUDE_CODE_OAUTH_TOKEN", "Claude Code token")}
      </Card>
    </div>

    <h2 className="group-h iw-eyebrow">Money and games</h2>
    <div className="cards">
      <Card title="Bank accounts" tone={money ? money[0] : has("PLUGGY_CLIENT_ID") ? "warn" : "idle"} msg={msgs.money}
        status={money ? money[1] : has("PLUGGY_CLIENT_ID") ? "Keys saved; add your banks below" : "Off"}
        help="Open Finance, free for your own CPF. Read only: nothing here can move money." steps={STEPS.money}>
        {secret("money", "PLUGGY_CLIENT_ID", "Client ID")}{secret("money", "PLUGGY_CLIENT_SECRET", "Client secret")}
        {has("PLUGGY_CLIENT_ID") && has("PLUGGY_CLIENT_SECRET") &&
          <PluggyItems say={(tone, text) => say("money", tone, text)} onChanged={onChanged}
            publicUrl={setting("money", (v) => ({ hub: { public_url: v } }), "Tunnel address", "", "https://your-tunnel.example.com")} />}
      </Card>
      <Card title="Steam" tone={steam ? steam[0] : "idle"} msg={msgs.steam}
        status={steam ? steam[1] : "Off: add your Steam profile in Steam below"}
        help="Friends online and what they play, wishlist games on sale." steps={STEPS.steam}>
        {secret("steam", "STEAM_API_KEY", "Web API key")}
      </Card>
    </div>
  </>);
}

type Say = (tone: Tone, text: string) => void;

/** One Google Cloud OAuth client, any number of Google accounts through it: Calendar and Gmail read them all, new
 * events go to the one marked. The redirect URI is fixed, so it can be registered once on the client. */
function GoogleCard({ cal, msg, say, onChanged, clientId, clientSecret }: {
  cal: any; msg?: Msg; say: Say; onChanged: () => void; clientId: ReactNode; clientSecret: ReactNode;
}) {
  const accounts: string[] = cal?.accounts ?? [];
  const google = !cal?.provider || cal.provider === "google";
  const connect = async () => {
    say("run", "Pick the account in the browser window that opened; this updates when it's done.");
    try { await api("/api/calendar/connect", { method: "POST" }); setTimeout(onChanged, 15000); }
    catch (e: any) { say("err", e.message); }
  };
  const remove = async (a: string) => {
    try { await api(`/api/calendar/accounts/${encodeURIComponent(a)}`, { method: "DELETE" }); say("ok", `${a} removed.`); onChanged(); }
    catch (e: any) { say("err", e.message); }
  };
  const copy = async () => { try { await navigator.clipboard.writeText(cal?.redirect ?? ""); say("ok", "Redirect URI copied."); } catch { say("warn", "Select the URI and copy it."); } };

  if (!google) return (
    <Card title="Microsoft calendar" tone={cal.connected ? "ok" : "warn"} msg={msg}
      status={cal.connected ? "Connected" : "Not connected"} help="Your agenda and time to leave for events.">
      <Button size="sm" variant={cal.connected ? "secondary" : "primary"} onClick={connect}>{cal.connected ? "Reconnect" : "Connect"}</Button>
    </Card>);
  return (
    <Card title="Google (Cloud Console OAuth)" tone={accounts.length ? "ok" : cal?.client_id ? "warn" : "idle"} msg={msg}
      status={accounts.length ? `${accounts.length} account${accounts.length > 1 ? "s" : ""} connected` : cal?.client_id ? "Client set; connect an account" : "Off: the agent says it can't see your calendar"}
      help="One OAuth client for every Google account you add. All of them are always read: Calendar (agenda, new events, time to leave) and important Gmail. When it creates an event, it uses the account you name (“…in my work calendar”), else the first one."
      steps={STEPS.cal}>
      {clientId}
      {clientSecret}
      <div className="iw-field">
        <span className="iw-eyebrow">Authorized redirect URI</span>
        <span className="copy-row"><span className="iw-mono copy-row__v">{cal?.redirect ?? "http://127.0.0.1:8773/oauth/callback"}</span>
          <Button size="sm" onClick={copy}>Copy</Button></span>
        <span className="iw-field__hint">Add it to the client in Google Cloud (needed for a Web client; a Desktop client accepts it as is).</span>
      </div>
      {accounts.length > 0 && <ul className="acct-list" aria-label="Connected Google accounts">{accounts.map((a) => (
        <li key={a} className="acct">
          <span className="iw-mono acct__name">{a}</span>
          <Tag tone="ok">READ</Tag>
          <Button size="sm" variant="ghost" onClick={() => remove(a)} aria-label={`Remove ${a}`}>Remove</Button>
        </li>))}</ul>}
      {cal?.client_id && <Button size="sm" variant={accounts.length ? "secondary" : "primary"} onClick={connect}>
        {accounts.length ? "Add another Google account" : "Connect a Google account"}</Button>}
    </Card>);
}

/** The banks Pluggy reads. The personal plan can't list them (GET /items is refused), so they're added by Item ID
 * and each is shown by its bank's name once Pluggy confirms it. */
/** The phone and watch app (android/): live connections, its settings, and adb to pair, install and configure. */
function Companion({ msg, say, setting }: {
  msg?: Msg; say: Say; setting: (card: string, patch: (v: string) => object, label: string, value: string, placeholder?: string) => ReactNode;
}) {
  type Dev = { serial: string; state: string; model: string; kind: string };
  const [st, setSt] = useState<{ adb: string | null; apk: boolean; devices: Dev[]; live: Record<string, any>; url: string; token_set: boolean } | null>(null);
  const [ph, setPh] = useState<any>(null);
  const [pairAddr, setPairAddr] = useState(""), [pin, setPin] = useState(""), [addr, setAddr] = useState("");
  const [busy, setBusy] = useState("");
  const load = () => { api("/api/companion").then(setSt, (e) => say("err", e.message)); api("/api/settings").then((c) => setPh(c.phone)); };
  useEffect(() => { load(); const t = setInterval(load, 10000); return () => clearInterval(t); }, []);
  const run = async (action: string, extra: object, working: string) => {
    setBusy(action); say("run", working);
    try { const r = await api("/api/companion", { method: "POST", body: JSON.stringify({ action, ...extra }) }); say("ok", r.said); load(); }
    catch (e: any) { say("err", e.message); }
    finally { setBusy(""); }
  };
  const live = Object.entries(st?.live ?? {}).filter(([, v]: any) => v.connected);
  const num = (key: string, label: string, min: number) => ph && setting("companion",
    (v) => ({ phone: { [key]: Math.max(min, parseInt(v, 10) || min) } }), label, String(ph[key] ?? ""));
  const tone: Tone = live.length ? "ok" : st?.devices.length ? "warn" : "idle";

  return (
    <Card title="Companion app (phone and watch)" wide tone={tone} msg={msg} guide="Docs\COMPANION_APP.md" steps={STEPS.companion}
      status={!st ? "Checking…" : live.length
        ? live.map(([k, v]: any) => `${k.replace("ws-", "")} live · ${ago(v.last)}`).join(" · ")
        : "No device connected"}
      help={<>Sends in real time: from the phone, place, battery, screen, calls, Do Not Disturb, earbuds, next alarm, and steps, sleep and HRV
        from Health Connect; from the watch, heart rate, arm movement and whether it's worn. The agent reads them in its Now note and with phone_health;
        the pattern models compare each number with your own usual (Docs\COMPANION_APP.md → How it's used).</>}>
      <div className="comp__grid">
        <div className="comp__col">
          <span className="iw-eyebrow">What the app sends</span>
          {ph && setting("companion", (v) => ({ phone: { app_url: v } }), "Hub address (empty: the tunnel's)", ph.app_url ?? "",
            st?.url || "wss://your-tunnel.example.com/phone/ws")}
          {st && <span className="iw-body-sm">Devices connect to {code(st.url || "— set the tunnel address first")}{!st.token_set && " · no WEBHOOK_TOKEN in .env yet"}</span>}
          {num("hr_every_s", "Watch: heart rate every (s)", 1)}
          {ph && <div className="comp__switch"><span className="iw-eyebrow">Watch: arm movement</span>
            <Switch label="Watch: arm movement" checked={!!ph.motion} onChange={async (v) => {
              await api("/api/settings", { method: "PATCH", body: JSON.stringify({ phone: { motion: v } }) }); load();
              say("ok", "Saved. Configure each watch to send it.");
            }} /></div>}
          {num("location_every_s", "Phone: location every (s)", 10)}
          {num("health_every_min", "Phone: Health Connect every (min)", 1)}
          {ph && <div className="comp__switch"><span className="iw-eyebrow">Phone: foreground app (name only)</span>
            <Switch label="Phone: foreground app" checked={!!ph.apps} onChange={async (v) => {
              await api("/api/settings", { method: "PATCH", body: JSON.stringify({ phone: { apps: v } }) }); load();
              say("ok", v ? "Saved. Configure the phone, then allow Usage access for AH Senses in Android's settings → Apps → Special access."
                : "Saved. Configure the phone to stop sending it.");
            }} /></div>}
        </div>
        <div className="comp__col">
          <span className="iw-eyebrow">Install over adb</span>
          {!st ? null : !st.adb
            ? <Button size="sm" variant="primary" disabled={!!busy} onClick={() => run("get_adb", {}, "Downloading Google's platform-tools…")}>Get adb (about 7 MB from Google)</Button>
            : <>
              <div className="comp__row">
                <Field label="Pair: ip:port" mono value={pairAddr} onChange={(e) => setPairAddr(e.target.value)} placeholder="192.168.0.20:37251" />
                <Field label="Code" mono value={pin} onChange={(e) => setPin(e.target.value)} placeholder="123456" inputMode="numeric" maxLength={6} />
                <Button size="sm" disabled={!!busy || !pairAddr || pin.length !== 6}
                  onClick={() => run("pair", { address: pairAddr.trim(), code: pin.trim() }, "Pairing…").then(() => setPin(""))}>Pair</Button>
              </div>
              <div className="comp__row">
                <Field label="Connect: ip:port" mono value={addr} onChange={(e) => setAddr(e.target.value)} placeholder="192.168.0.20:41023" />
                <Button size="sm" disabled={!!busy || !addr} onClick={() => run("connect", { address: addr.trim() }, "Connecting…")}>Connect</Button>
              </div>
              {!st.apk && <span className="iw-body-sm"><Tag tone="warn" /> The app isn't in this install: build it with {code("deploy\\build-installer.ps1")}.</span>}
              {st.devices.length === 0 ? <span className="iw-body-sm">No device yet: pair and connect one (or plug it in by USB).</span>
                : <ul className="acct-list" aria-label="Devices adb sees">{st.devices.map((d) => (
                  <li key={d.serial} className="acct">
                    <span className="acct__name"><b>{d.model || d.serial}</b> <span className="iw-mono cell-sub">{d.kind} · {d.state === "device" ? d.serial : d.state}</span></span>
                    <Button size="sm" disabled={!!busy || d.state !== "device" || !st.apk} onClick={() => run("install", { serial: d.serial }, `Installing on ${d.model}…`)}>Install</Button>
                    <Button size="sm" variant="primary" disabled={!!busy || d.state !== "device"} onClick={() => run("configure", { serial: d.serial }, `Configuring ${d.model}…`)}>Configure</Button>
                  </li>))}</ul>}
            </>}
        </div>
      </div>
    </Card>
  );
}

function PluggyItems({ say, onChanged, publicUrl }: { say: Say; onChanged: () => void; publicUrl: ReactNode }) {
  type St = { using: any[]; found: any[]; public_url: string };
  const [st, setSt] = useState<St | null>(null);
  // An older ah-core answers a bare list: shown as the banks in use rather than breaking the whole page.
  const norm = (d: any): St => Array.isArray(d) ? { using: d, found: [], public_url: "" }
    : { using: d?.using ?? [], found: d?.found ?? [], public_url: d?.public_url ?? "" };
  useEffect(() => { api("/api/money/items").then((d) => setSt(norm(d)), (e) => say("err", e.message)); }, []);
  const change = async (p: Promise<any>, ok: string) => {
    say("run", "Checking with Pluggy…");
    try { setSt(norm(await p)); say("ok", ok); onChanged(); } catch (e: any) { say("err", e.message); }
  };
  const add = (id: string) => change(api("/api/money/items", { method: "POST", body: JSON.stringify({ id }) }), "Bank added.");
  if (!st) return <span className="iw-body-sm">Loading banks…</span>;
  const label = (it: any) => `${it.name ?? "?"} · ${it.error ?? it.status} · ${it.id.slice(0, 8)}…`;
  return (<>
    <div className="iw-field">
      <span className="iw-eyebrow">Banks in use</span>
      {st.using.length === 0 ? <span className="iw-body-sm">None yet: pick one below.</span>
        : <ul className="acct-list" aria-label="Banks read through Pluggy">{st.using.map((it) => (
          <li key={it.id} className="acct">
            <span className="acct__name"><b>{it.name ?? "?"}</b> <span className="iw-mono cell-sub">{it.id.slice(0, 8)}… · {it.error ?? it.status}</span></span>
            <Tag tone={it.error ? "err" : it.status === "UPDATED" || it.status === "UPDATING" ? "ok" : "warn"} />
            <Button size="sm" variant="ghost" aria-label={`Stop using ${it.name ?? it.id}`}
              onClick={() => change(api(`/api/money/items/${it.id}`, { method: "DELETE" }), "Removed.")}>Remove</Button>
          </li>))}</ul>}
    </div>
    {st.found.length > 0
      ? <Select label="Add a bank Pluggy found" value="" ariaLabel="Add a bank Pluggy found"
          options={[["", `${st.found.length} found: choose one`], ...st.found.map((it) => [it.id, label(it)] as [string, string])]}
          onChange={(id) => id && add(id)} hint="Banks Pluggy announced through its webhook; each appears after its daily sync." />
      : <div className="iw-field">
          <span className="iw-eyebrow">Find my banks</span>
          {!st.public_url && publicUrl}
          <span className="find-row"><Button size="sm" variant="primary"
            onClick={() => change(api("/api/money/watch", { method: "POST" }),
              "Watching: each bank appears here at its next daily sync (within 24 h).")}>Find my banks</Button></span>
          <span className="iw-field__hint">Pluggy's free plan won't list your banks (GET /items is refused), but it announces each one
            through a webhook when it syncs. This registers that webhook on your Pluggy app, pointing at your tunnel.</span>
        </div>}
    <details className="card__setup">
      <summary>Add by Item ID instead</summary>
      <Field mono aria-label="Add a bank by Item ID" placeholder="Item ID (UUID), then Enter" autoComplete="off"
        onKeyDown={(e) => { if (e.key !== "Enter") return; const v = e.currentTarget.value.trim(); if (!v) return; e.currentTarget.value = ""; add(v); }} />
    </details>
  </>);
}

// --- Schedule: the scheduled jobs (yours and the agent's), created, edited, switched off, deleted ------------

const JOB_KINDS: [string, string][] = [["at", "Once"], ["interval", "Every few minutes"], ["daily", "Every day"],
  ["weekdays", "Weekdays"], ["weekly", "Some days of the week"], ["monthly", "Once a month"],
  ["watch", "Until something happens"]];
const WEEK = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
type JobForm = { id?: string; prompt: string; kind: string; at: string; time: string; days: string[]; day: string; every_minutes: string; until: string };
const EMPTY_JOB: JobForm = { prompt: "", kind: "at", at: "", time: "09:00", days: [], day: "1", every_minutes: "60", until: "" };

function when(j: any): string {
  const s = j.spec ?? {};
  const t = s.time ?? "";
  return j.kind === "at" ? `Once, ${new Date(s.at).toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}`
    : j.kind === "interval" ? `Every ${s.every_minutes} min`
    : j.kind === "daily" ? `Every day at ${t}` : j.kind === "weekdays" ? `Weekdays at ${t}`
    : j.kind === "weekly" ? `${(s.days ?? []).map((d: string) => d[0].toUpperCase() + d.slice(1, 3)).join(", ")} at ${t}`
    : j.kind === "monthly" ? `Day ${s.day} of each month at ${t}`
    : j.kind === "watch" ? `Checks every ${s.every_minutes} min until it happens (gives up ${new Date(s.until).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })})`
    : j.kind;
}

function Schedule() {
  const name = useContext(PersonaName);
  const [jobs, setJobs] = useState<any[] | null>(null);
  const [form, setForm] = useState<JobForm | null>(null);
  const [msg, setMsg] = useState<Msg>(null);
  const [confirm, setConfirm] = useState("");  // the job whose Delete was pressed once
  const load = () => api("/api/jobs").then(setJobs, (e) => setMsg({ tone: "err", text: e.message }));
  useEffect(() => { load(); }, []);
  const call = async (p: Promise<any>, ok: string) => {
    try { setJobs(await p); setMsg({ tone: "ok", text: ok }); return true; } catch (e: any) { setMsg({ tone: "err", text: e.message }); return false; }
  };
  const set = (patch: Partial<JobForm>) => setForm((f) => ({ ...(f ?? EMPTY_JOB), ...patch }));
  const edit = (j: any) => setForm({ id: j.id, prompt: j.prompt, kind: j.kind, at: (j.spec.at ?? "").slice(0, 16),
    time: j.spec.time ?? "09:00", days: j.spec.days ?? [], day: String(j.spec.day ?? 1), every_minutes: String(j.spec.every_minutes ?? 60),
    until: (j.spec.until ?? "").slice(0, 16) });
  const save = async () => {
    if (!form) return;
    const f = form, body: any = { prompt: f.prompt.trim(), kind: f.kind };
    if (f.kind === "at") body.at = f.at;
    else if (f.kind === "interval") body.every_minutes = Number(f.every_minutes);
    else if (f.kind === "watch") { body.every_minutes = Number(f.every_minutes); if (f.until) body.until = f.until; }
    else { body.time = f.time; if (f.kind === "weekly") body.days = f.days; if (f.kind === "monthly") body.day = Number(f.day); }
    const ok = await call(f.id ? api(`/api/jobs/${f.id}`, { method: "PATCH", body: JSON.stringify(body) })
      : api("/api/jobs", { method: "POST", body: JSON.stringify(body) }), f.id ? "Job saved." : "Job scheduled.");
    if (ok) setForm(null);
  };
  if (!jobs) return msg ? <p className="iw-mono">{msg.text}</p> : <Shard compact label="Loading the schedule" />;
  const builtinName: Record<string, string> = { "morning-brief": "Morning brief", "daily-wrapup": "Daily wrap-up", "memory-tidy": "Memory tidy-up" };

  return (
    <div className="stack">
      {msg && <p className="msg" role="status"><Tag tone={msg.tone} /> {msg.text}</p>}
      {form ? (
        <Panel title={form.id ? "Edit job" : "New job"} index="§sch.1"
          actions={<><Button size="sm" variant="ghost" onClick={() => setForm(null)}>Cancel</Button>
            <Button size="sm" variant="primary" disabled={!form.prompt.trim() || (form.kind === "weekly" && !form.days.length)} onClick={save}>
              {form.id ? "Save" : "Schedule"}</Button></>}>
          <div className="job-form">
            <label className="iw-field job-form__what">
              <span className="iw-eyebrow">What {name} should do when it's due</span>
              <textarea className="iw-textarea job-form__text" value={form.prompt} onChange={(e) => set({ prompt: e.target.value })}
                placeholder={form.kind === "watch" ? "e.g. When my phone is at home, remind me to take the trash out"
                  : "e.g. Call me with call_user: the vote count starts at 17:00"} />
              <span className="iw-field__hint">{name} runs this itself when it's due, with its tools: a message, a call, a check, a summary.</span>
            </label>
            <Select label="How often" value={form.kind} onChange={(v) => set({ kind: v })} options={JOB_KINDS} />
            {form.kind === "at" && <Field label="When" type="datetime-local" value={form.at} onChange={(e) => set({ at: e.target.value })} />}
            {(form.kind === "interval" || form.kind === "watch") && <Field label={form.kind === "watch" ? "Check every" : "Every"}
              type="number" min={1} suffix="min" value={form.every_minutes} onChange={(e) => set({ every_minutes: e.target.value })} />}
            {form.kind === "watch" && <Field label="Give up after" type="datetime-local" value={form.until}
              hint="Empty: 7 days. It acts once when it happens, then switches itself off." onChange={(e) => set({ until: e.target.value })} />}
            {["daily", "weekdays", "weekly", "monthly"].includes(form.kind) &&
              <Field label="At" type="time" value={form.time} onChange={(e) => set({ time: e.target.value })} />}
            {form.kind === "monthly" && <Field label="Day of the month" type="number" min={1} max={31} value={form.day}
              onChange={(e) => set({ day: e.target.value })} />}
            {form.kind === "weekly" && (
              <fieldset className="iw-field days">
                <legend className="iw-eyebrow">On</legend>
                <span className="days__row">{WEEK.map((d) => (
                  <label key={d} className={`day ${form.days.includes(d) ? "day--on" : ""}`}>
                    <input type="checkbox" checked={form.days.includes(d)}
                      onChange={(e) => set({ days: e.target.checked ? [...form.days, d] : form.days.filter((x) => x !== d) })} />
                    {d[0].toUpperCase() + d.slice(1)}
                  </label>))}</span>
              </fieldset>)}
          </div>
        </Panel>
      ) : (
        <div className="tools-bar"><p className="iw-body-sm">{jobs.filter((j) => j.enabled).length} active, {jobs.filter((j) => !j.enabled).length} off or done.
          You can also just ask {name}: "remind me at 6", "call me 15 min before the meeting".</p>
          <Button size="sm" variant="primary" onClick={() => setForm({ ...EMPTY_JOB })}>New job</Button></div>
      )}
      <Panel title="Scheduled jobs" index="§sch.2" meta={`${jobs.length}`}>
        {jobs.length ? <Table rows={jobs} rowKey={(j: any) => j.id} columns={[
          { key: "what", label: "What", render: (j: any) => <>
            <span className="cell-strong">{j.skill ? builtinName[j.skill] ?? j.skill : j.prompt.slice(0, 120)}</span>
            {j.builtin && <> <Tag tone="plain">BUILT IN</Tag></>}
            <p className="cell-sub">{when(j)}{j.missed ? ` · missed ${j.missed}× while the PC was off` : ""}</p></> },
          { key: "next", label: "Next", render: (j: any) => <span className="cell-sub">{j.enabled && j.next_run
            ? new Date(j.next_run * 1000).toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })
            : j.kind === "at" && j.last_run ? "done" : "off"}</span> },
          { key: "on", label: "On", render: (j: any) => <Switch checked={j.enabled} label={`${j.enabled ? "Switch off" : "Switch on"} this job`}
            onChange={(v) => call(api(`/api/jobs/${j.id}`, { method: "PATCH", body: JSON.stringify({ enabled: v }) }), v ? "Switched on." : "Switched off.")} /> },
          { key: "actions", label: "", render: (j: any) => <span className="row-actions">
            {!j.skill && <Button size="sm" variant="ghost" onClick={() => edit(j)}>Edit</Button>}
            {!j.builtin && (confirm === j.id
              ? <Button size="sm" variant="danger" onClick={() => { setConfirm(""); call(api(`/api/jobs/${j.id}`, { method: "DELETE" }), "Deleted."); }}>Confirm delete</Button>
              : <Button size="sm" variant="ghost" onClick={() => setConfirm(j.id)}>Delete</Button>)}</span> },
        ]} /> : <p className="iw-body-sm">Nothing scheduled yet.</p>}
      </Panel>
    </div>
  );
}

// --- Self-tuning (6.23): the nightly tune's proposals, accepted or rejected here --------------------

function Tuning() {
  const name = useContext(PersonaName);
  const [data, setData] = useState<any>(null);
  const [msg, setMsg] = useState<{ tone: Tone; text: string } | null>(null);
  const load = () => api("/api/harness").then(setData, (e) => setMsg({ tone: "err", text: e.message }));
  useEffect(() => { load(); }, []);
  useEffect(() => {  // follow a tune started from here
    if (!data?.running) return;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [data?.running]);
  const run = async () => { await api("/api/harness/run", { method: "POST" }); setMsg({ tone: "run", text: "Reviewing the last 24 hours" }); load(); };
  const decide = async (id: string, accept: boolean) => {
    try {
      const r = await api(`/api/harness/${id}`, { method: "POST", body: JSON.stringify({ accept }) });
      setMsg({ tone: "ok", text: r.message });
    } catch (e: any) { setMsg({ tone: "err", text: e.message }); }
    load();
  };
  useEffect(() => {
    if (msg?.tone === "run" && data && !data.running) setMsg({ tone: "ok", text: `Review done: ${data.proposals.length} proposal(s).` });
  }, [data]);
  if (!data) return msg ? <p className="iw-mono">{msg.text}</p> : <Shard compact label="Loading" />;
  return (
    <div className="stack">
      <Panel title="Proposals" index="§tune.1" meta={`last review ${data.last_run || "never"} · ${data.missed_24h} of ${data.traces_24h} replies missed in 24 h`}
        actions={<Button size="sm" onClick={run} disabled={data.running}>{data.running ? "Reviewing" : "Review now"}</Button>}>
        {msg && <p className="msg" aria-live="polite"><Tag tone={data.running ? "run" : msg.tone} /> {msg.text}</p>}
        {data.proposals.length === 0 ? (
          <p className="iw-body-sm">No proposals. A review needs at least two replies that missed on the same channel:
            a correction or a repeat right after, an interruption, a failed tool, an action claimed but not done, or a
            spoken reply that ran long.</p>
        ) : (
          <div className="rows">{data.proposals.map((p: any) => (
            <div key={p.id} className="row">
              <div className="row__label">
                <span className="row__name">{p.channel} rules</span>
                {p.add.map((l: string) => <span key={l} className="row__hint">+ {l}</span>)}
                {p.remove.map((l: string) => <span key={l} className="row__hint">− {l}</span>)}
                <span className="row__hint">{p.why}</span>
              </div>
              <div className="row__ctl row-actions">
                <Button size="sm" variant="primary" onClick={() => decide(p.id, true)}>Accept</Button>
                <Button size="sm" onClick={() => decide(p.id, false)}>Reject</Button>
              </div>
              <div className="row__state"><Tag tone="ok">{`${p.score.wins} WINS`}</Tag> <span>{p.score.losses} losses · {p.score.replayed} replayed</span></div>
            </div>))}
          </div>)}
        <p className="iw-body-sm hint-line">Accepted rules go under “## Learned” in data\rules\&lt;channel&gt;.md; the previous file is
          kept, and “undo the last rule change” to {name} rolls it back.</p>
      </Panel>
      <Panel title="Lessons" index="§tune.2" meta="for background tasks">
        {data.lessons ? <pre className="iw-console">{data.lessons}</pre>
          : <p className="iw-body-sm">None yet. Tools that fail repeatedly turn into lessons here.</p>}
      </Panel>
    </div>
  );
}

// --- Speak: text in the persona's voice, saved as WAV (/api/speak) ----------------------------------

const EMOTIONS = ["neutral", "warm", "happy", "amused", "curious", "concerned", "serious", "sad"];
type Spoken = { text: string; url: string; blob: Blob; saved: string; emotion: string };
const SAVE_KEY = "ah.speak.save";

function Speak() {
  const name = useContext(PersonaName);
  const [text, setText] = useState("");
  const [emotion, setEmotion] = useState("neutral");
  const [autosave, setAutosave] = useState(() => { try { return localStorage.getItem(SAVE_KEY) !== "0"; } catch { return true; } });
  const keep = (v: boolean) => { setAutosave(v); try { localStorage.setItem(SAVE_KEY, v ? "1" : "0"); } catch {} };
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [done, setDone] = useState<Spoken[]>([]);
  useEffect(() => () => done.forEach((d) => URL.revokeObjectURL(d.url)), []);
  const go = async () => {
    const t = text.trim();
    if (!t || busy) return;
    setBusy(true); setErr("");
    try {
      const { api: base, token } = await coreInfo();
      const res = await fetch(`${base}/api/speak`, { method: "POST", body: JSON.stringify({ text: t, emotion, save: autosave }),
        headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" } });
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error ?? res.statusText);
      const blob = await res.blob();
      setDone((d) => [{ text: t, url: URL.createObjectURL(blob), blob, saved: res.headers.get("X-Saved-To") ?? "", emotion }, ...d]);
    } catch (e: any) { setErr(e.message); }
    setBusy(false);
  };
  const save = async (s: Spoken) => {
    try {
      const { api: base, token } = await coreInfo();
      const res = await fetch(`${base}/api/speak/save?text=${encodeURIComponent(s.text.slice(0, 200))}`,
        { method: "POST", body: s.blob, headers: { Authorization: `Bearer ${token}`, "Content-Type": "audio/wav" } });
      if (!res.ok) throw new Error(res.statusText);
      const { saved } = await res.json();
      setDone((d) => d.map((x) => (x === s ? { ...x, saved } : x)));
    } catch (e: any) { setErr(`Couldn't save: ${e.message}`); }
  };
  const reveal = (path: string) => invoke("reveal", { path }).catch((e) => setErr(String(e)));
  return (
    <div className="stack">
      <Panel title="Text" index="§tts.1" meta={busy ? `${name} is speaking it` : `${text.length} characters`}
        actions={<Button size="sm" variant="primary" disabled={busy || !text.trim()} onClick={go} kbd="Ctrl+⏎">
          {busy ? "Generating" : "Generate"}</Button>}>
        <textarea className="iw-textarea speak-text" value={text} onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && e.ctrlKey && go()} placeholder={`What should ${name} say?`}
          aria-label="Text to speak" maxLength={5000} />
        <div className="speak-opts">
          <Select label="Emotion" value={emotion} onChange={setEmotion} options={EMOTIONS.map((e) => [e, e])}
            hint="Shapes the delivery on engines with emotion control (IndexTTS-2), over the persona's own manner." />
          <Switch label="Save each one to the folder" checked={autosave} onChange={keep} />
        </div>
        {err && <p className="msg hint-line"><Tag tone="err" /> {err}</p>}
      </Panel>
      {done.length > 0 && (
        <Panel title="Generated" index="§tts.2" meta={`${done.length} this session`}>
          <div className="rows">{done.map((d) => (
            <div key={d.url} className="row">
              <div className="row__label"><span className="row__name">{d.text.length > 90 ? d.text.slice(0, 90) + "…" : d.text}</span>
                <span className="row__hint iw-mono">{d.emotion} · {d.saved || "not saved"}</span></div>
              <div className="row__ctl"><audio controls src={d.url} className="speak-audio" /></div>
              <div className="row__state">{d.saved
                ? inTauri && <Button size="sm" onClick={() => reveal(d.saved)}>Show in folder</Button>
                : <Button size="sm" onClick={() => save(d)}>Save</Button>}</div>
            </div>))}
          </div>
        </Panel>)}
    </div>
  );
}

// --- Logs: live tail of every file in the logs folder (/api/logs) ----------------------------------

const MAX_LOG_LINES = 4000;

function Logs() {
  const [files, setFiles] = useState<string[]>([]);
  const [file, setFile] = useState("");
  const [lines, setLines] = useState<string[]>([]);
  const [filter, setFilter] = useState("");
  const [paused, setPaused] = useState(false);
  const [follow, setFollow] = useState(true);
  const offset = useRef(0);
  const box = useRef<HTMLPreElement>(null);
  useEffect(() => {
    offset.current = 0;
    setLines([]);
    let alive = true;
    const poll = async () => {
      try {
        const r = await api(`/api/logs?file=${encodeURIComponent(file)}&offset=${offset.current}`);
        if (!alive) return;
        setFiles(r.files);
        if (!file && r.file) { setFile(r.file); return; }  // first visit: the most recently written log
        offset.current = r.offset;
        if (r.text) setLines((l) => [...l, ...r.text.split(/\r?\n/).filter(Boolean)].slice(-MAX_LOG_LINES));
      } catch { /* ah-core restarting: keep polling */ }
    };
    poll();
    const t = setInterval(() => !paused && poll(), 1000);
    return () => { alive = false; clearInterval(t); };
  }, [file, paused]);
  useEffect(() => { if (follow && box.current) box.current.scrollTop = box.current.scrollHeight; }, [lines, follow]);
  const f = filter.toLowerCase();
  const shown = f ? lines.filter((l) => l.toLowerCase().includes(f)) : lines;
  const level = (l: string) => /\b(ERROR|CRITICAL)\b|Traceback|Exception/.test(l) ? "iw-console__lv--err"
    : /\bWARNING\b/.test(l) ? "iw-console__lv--warn" : "";
  return (
    <Panel title={file || "logs"} index="§log" meta={`${shown.length} lines${paused ? " · paused" : " · live"}`}
      actions={<>
        <Select ariaLabel="Log file" value={file} onChange={setFile} options={files.map((n) => [n, n])} />
        <Field aria-label="Filter" placeholder="filter" value={filter} onChange={(e) => setFilter(e.target.value)} />
        <Switch label="Follow the end" checked={follow} onChange={setFollow} />
        <Button size="sm" onClick={() => setPaused(!paused)}>{paused ? "Resume" : "Pause"}</Button>
        <Button size="sm" variant="ghost" onClick={() => setLines([])}>Clear</Button>
      </>}>
      <pre ref={box} className="iw-console logview" aria-live="off">
        {shown.length === 0 ? <span className="iw-body-sm">Nothing yet.</span>
          : shown.map((l, i) => <div key={i} className={level(l)}>{l}</div>)}
      </pre>
    </Panel>
  );
}

// --- §03 Tools (MCP) -----------------------------------------------------------------------------

const RISK_TONE: Record<string, Tone> = { read: "plain", write: "plain", outbound: "warn", destructive: "err" };
const AREA_NAMES: Record<string, string> = { desk: "Reaching you and the desk", phone: "Phone", jobs: "Jobs, reminders and scheduling",
  calendar: "Calendar", discord_bot: "Discord", harness: "Self-tuning", memory: "Memory", skills: "Skills", core: "Agent" };
const CHANNEL_NAMES: Record<string, string> = { voice: "voice", text: "chat", telegram: "Telegram", background: "background",
  discord: "Discord chat", discord_voice: "Discord call", webhook: "webhooks" };

function Tools() {
  const [data, setData] = useState<any>(null);
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const [find, setFind] = useState("");
  const load = () => api("/api/mcp").then(setData, (e) => setErr(e.message));
  const run = async (what: string, path: string) => {
    setBusy(what); setErr("");
    try { await api(path, { method: "POST" }); await load(); } catch (e: any) { setErr(e.message); }
    setBusy("");
  };
  const validate = () => run("Checking", "/api/mcp/validate");  // ping each server, reconnect the silent ones
  useEffect(() => { load().then(validate); }, []);
  if (!data) return err ? <p className="iw-mono">{err}</p> : <Shard compact label="Loading" />;
  const builtin: any[] = data.builtin ?? [];
  const mcpCount = data.servers.reduce((n: number, s: any) => n + s.tools.length, 0);
  const shown = (t: any) => !find || `${t.name} ${t.description}`.toLowerCase().includes(find.toLowerCase());
  const areas = [...new Set(builtin.map((t) => t.area))].sort();

  return (
    <div className="stack">
      <div className="tools-bar">
        <p className="iw-body-sm">{builtin.length + mcpCount} tools: {builtin.length} built in, {mcpCount} from {data.servers.length} MCP servers.</p>
        <Field prefix="/" value={find} onChange={(e) => setFind(e.target.value)} placeholder="Filter tools" aria-label="Filter tools" />
      </div>
      <Panel title="Built in" index="§03.0" meta={`${builtin.length} tools`}>
        {areas.map((area) => {
          const rows = builtin.filter((t) => t.area === area && shown(t));
          return rows.length ? <div key={area} className="tool-area">
            <h3 className="iw-eyebrow tool-area__h">{AREA_NAMES[area] ?? area}</h3>
            <Table rows={rows} rowKey={(t: any) => t.name} columns={[
              { key: "name", label: "Tool", render: (t: any) => <><span className="iw-mono cell-strong">{t.name}</span><p className="cell-sub">{t.description}</p></> },
              { key: "risk", label: "Risk", render: (t: any) => <Tag tone={RISK_TONE[t.risk] ?? "plain"}>{t.risk.toUpperCase()}</Tag> },
              { key: "channels", label: "Where", render: (t: any) => <span className="cell-sub">{t.channels.map((c: string) => CHANNEL_NAMES[c] ?? c).join(", ")}</span> },
            ]} />
          </div> : null;
        })}
      </Panel>
      <Panel title="Configuration" index="§03.1" meta={data.exists ? "found" : "missing"}
        actions={<>
          <Button size="sm" onClick={validate} disabled={!!busy}>{busy === "Checking" ? "Checking" : "Validate"}</Button>
          <Button size="sm" onClick={() => run("Reloading", "/api/mcp/reload")} disabled={!!busy}>{busy === "Reloading" ? "Reloading" : "Reload servers"}</Button>
        </>}>
        <p className="iw-mono cell-sub">{data.config}</p>
        {!data.exists && <p className="msg"><Tag tone="warn" /> No config yet. Copy config\mcp.example.json to config\mcp.json and reload.</p>}
        {err && <p className="msg"><Tag tone="err" /> {err}</p>}
        <p className="iw-body-sm hint-line">Outbound and destructive tools ask first: out loud, in Chat, or on Telegram. Discord only gets read tools.</p>
      </Panel>
      {data.servers.map((s: any, i: number) => (
        <Panel key={s.name} title={s.name} index={`§03.${i + 2}`} meta={`${s.tools.length} tools`}
          actions={<Tag tone={s.status === "ok" ? "ok" : s.status === "error" ? "err" : "idle"} />}>
          {s.error && <p className="msg"><Tag tone="err" /> {s.error}</p>}
          {s.tools.filter(shown).length > 0 && (
            <Table rows={s.tools.filter(shown)} rowKey={(t: any) => t.name} columns={[
              { key: "name", label: "Tool", mono: true },
              { key: "risk", label: "Risk", render: (t: any) => <Tag tone={RISK_TONE[t.risk]}>{t.risk.toUpperCase()}</Tag> },
              { key: "voice", label: "Voice", render: (t: any) => (t.voice && t.risk === "read" ? <Tag tone="ok">YES</Tag> : <Tag tone="idle">NO</Tag>) },
            ]} />)}
        </Panel>))}
    </div>
  );
}

// --- settings sections ---------------------------------------------------------------------------

const REPLY_MODES: [string, string, string][] = [
  ["natural", "When I say the name", "Answers when you start with its name, even roughly pronounced, then keeps listening for a while after each reply."],
  ["always", "Always", "Answers everything you say. Enroll your voice (Audio) so the TV and other people don't count as you."],
  ["wake_word", "After the wake phrase", "Outside a conversation, you must start with the wake phrase (Advanced below)."],
  ["ptt", "Push-to-talk only", "Only while you hold the push-to-talk hotkey (Hotkeys)."],
  ["muted", "Never (muted)", "Not listening at all until you change this or unmute."],
];

type RowState = { tone: Tone; text: string };

/** Settings from config/ah.toml, section by section: labelled controls, dropdowns for fixed choices, each saved
 * on change with its own confirmation next to it. Rarely-touched keys fold under "Advanced". */
function SectionEditor({ sections, withTheme, withLanguage, filter, onOpen }: {
  sections: string[]; withTheme?: boolean; withLanguage?: boolean; filter?: string; onOpen?: (section: string) => void;
}) {
  const [cfg, setCfg] = useState<any>(null);
  const [err, setErr] = useState("");
  const [rows, setRows] = useState<Record<string, RowState>>({});
  const [avatars, setAvatars] = useState<string[]>([]);
  const [defaults, setDefaults] = useState<any>(null);
  const [restarting, setRestarting] = useState(false);
  useEffect(() => {
    api("/api/settings").then(setCfg, (e) => setErr(e.message));
    api("/api/settings?defaults=1").then(setDefaults, () => {});
    if (sections.includes("avatar")) api("/api/avatars").then(setAvatars, () => {});
  }, []);
  if (!cfg) return err ? <p className="iw-mono">[ERR] {err}</p> : <Shard compact label="Loading the settings" />;

  const save = async (section: string, key: string, value: unknown) => {
    const id = `${section}.${key}`;
    setRows((r) => ({ ...r, [id]: { tone: "run", text: "Saving" } }));
    try {
      const next = await api("/api/settings", { method: "PATCH", body: JSON.stringify({ [section]: { [key]: value } }) });
      setCfg(next);
      if (section === "ui") applyTheme(next.ui.theme);
      setRows((r) => ({ ...r, [id]: { tone: "ok", text: needsRestart(section, key) ? "Saved · applies after restart" : "Saved" } }));
    } catch (e: any) { setRows((r) => ({ ...r, [id]: { tone: "err", text: e.message } })); }
  };

  const f = filter?.toLowerCase();
  const matches = (s: string, k: string) => {
    if (!f) return true;
    const m = meta(s, k);
    return !m.hidden && [m.label, m.hint ?? "", k, SECTION_TITLES[s] ?? s].some((t) => t.toLowerCase().includes(f));
  };
  const visible = sections.map((s) => [s, Object.keys(cfg[s] ?? {}).filter((k) => !meta(s, k).hidden && matches(s, k))] as const)
    .filter(([, keys]) => keys.length);
  const row = (s: string, k: string) => {
    const m = meta(s, k), id = `${s}.${k}`, st = rows[id];
    const def = defaults?.[s]?.[k];
    const changed = defaults && def !== undefined && JSON.stringify(def) !== JSON.stringify(cfg[s][k]);
    return (
      <div key={k} className="row">
        <div className="row__label">
          <span id={`lbl-${id}`} className="row__name">{m.label}</span>
          {m.hint && <span className="row__hint">{m.hint}</span>}
        </div>
        <div className="row__ctl">
          <Value value={cfg[s][k]} m={m} label={m.label} avatars={avatars} onChange={(v) => save(s, k, v)} />
        </div>
        <div className="row__state" aria-live="polite">{st ? <><Tag tone={st.tone} /> <span>{st.text}</span></>
          : changed && <button className="row__reset" onClick={() => save(s, k, def)}
              title={`Back to the default: ${typeof def === "object" ? JSON.stringify(def) : String(def) || "empty"}`}>Reset</button>}</div>
      </div>);
  };
  // Saved, but only read at start: one place to restart instead of hunting for the tray.
  const pending = Object.values(rows).some((r) => r.text.includes("after restart"));
  const restart = async () => {
    setRestarting(true);
    try { await invoke("core_restart"); } catch { setRestarting(false); }
  };

  return (
    <div className="stack">
      {pending && (
        <p className="msg restart-bar" role="status"><Tag tone={restarting ? "run" : "warn"} />{" "}
          {restarting ? "Restarting ah-core: it's back in about 30 seconds, and the model reloads." : "Some changes apply after ah-core restarts."}
          {inTauri && !restarting && <Button size="sm" variant="primary" onClick={restart}>Restart now</Button>}
        </p>)}
      {withLanguage && (
        <Panel title="How you talk to it" index="§lang">
          <div className="form-grid">
            <label className="iw-field">
              <span className="iw-eyebrow">Language you speak</span>
              <Segmented label="Language you speak" value={cfg.general?.language ?? "en-US"} onChange={(v) => save("general", "language", v)}
                options={[{ value: "en-US", label: "English" }, { value: "pt-BR", label: "Português" }, { value: "auto", label: "Auto" }]} />
              <span className="iw-field__hint">Fixing it makes recognition more accurate. Replies are always in English.</span>
            </label>
            <Select label="When to reply" value={cfg.addressing?.mode ?? "natural"} onChange={(v) => save("addressing", "mode", v)}
              options={REPLY_MODES.map(([v, l]) => [v, l])}
              hint={REPLY_MODES.find(([v]) => v === (cfg.addressing?.mode ?? "natural"))?.[2]} />
          </div>
          {(rows["general.language"] || rows["addressing.mode"]) && (
            <p className="msg hint-line" aria-live="polite"><Tag tone={(rows["addressing.mode"] ?? rows["general.language"]).tone} />{" "}
              {(rows["addressing.mode"] ?? rows["general.language"]).text}: applies to the next thing you say.</p>)}
        </Panel>)}
      {withTheme && (
        <Panel title="Look" index="§ui">
          <div className="rows">
            <div className="row">
              <div className="row__label"><span className="row__name">Theme</span></div>
              <div className="row__ctl"><Segmented label="Theme" value={cfg.ui?.theme ?? "dark"} onChange={(v) => save("ui", "theme", v)}
                options={[{ value: "dark", label: "Night shift" }, { value: "light", label: "Newsprint" }]} /></div>
              <div className="row__state" />
            </div>
            {inTauri && !import.meta.env.DEV && <Autostart />}{/* a dev build at login can't load its UI */}
          </div>
        </Panel>)}
      {withTheme && <OrbStates cfg={cfg} save={save} />}
      {f && visible.length === 0 && <p className="iw-body-sm">No setting matches “{filter}”. Try another word, like “voice”, “Discord” or “quiet”.</p>}
      {visible.map(([s, keys], i) => {
        const basic = keys.filter((k) => f || !meta(s, k).advanced), adv = keys.filter((k) => !f && meta(s, k).advanced);
        return (
          <Panel key={s} title={SECTION_TITLES[s] ?? s} index={`§${String(i + 1).padStart(2, "0")}`}
            meta={f ? tabOf(s).title : RESTART_SECTIONS.has(s) ? "applies after restart" : "applies now"}
            actions={f && onOpen ? <Button size="sm" variant="ghost" onClick={() => onOpen(s)}>Open {tabOf(s).title}</Button> : undefined}>
            <div className="rows">{basic.map((k) => row(s, k))}</div>
            {adv.length > 0 && (
              <details className="advanced">
                <summary className="iw-eyebrow">Advanced · {adv.length}</summary>
                <div className="rows">{adv.map((k) => row(s, k))}</div>
              </details>)}
          </Panel>);
      })}
    </div>
  );
}

const STATE_HINTS: Record<string, string> = {
  idle: "Nothing happening", listening: "You're talking", thinking: "Working out a reply", speaking: "Talking",
  working: "Using a tool", approval: "Waiting for your yes/no", muted: "Mic off", error: "Can't reach ah-core",
  discord: "In a Discord call", away: "You're away from the PC", gaming: "Game profile", quiet: "Quiet hours",
};

/** Settings → Appearance → Orb states: animation, speed, color and opacity per state (avatar.orb). */
function OrbStates({ cfg, save }: { cfg: any; save: (section: string, key: string, value: unknown) => void }) {
  const overrides: Record<string, OrbLook> = cfg.avatar?.orb ?? {};
  const looks = mergeLooks(overrides);
  const set = (state: string, patch: Partial<OrbLook>) =>
    save("avatar", "orb", { ...overrides, [state]: { ...overrides[state], ...patch } });
  const hex = (c?: { r: number; g: number; b: number }) =>
    c ? "#" + [c.r, c.g, c.b].map((n) => n.toString(16).padStart(2, "0")).join("") : "";
  return (
    <Panel title="Orb states" index="§ui.2" meta="applies within 5 s"
      actions={<Button size="sm" variant="ghost" onClick={() => save("avatar", "orb", {})}>Reset all</Button>}>
      <div className="iw-table-wrap">
        <table className="iw-table orb-states">
          <thead><tr><th>State</th><th>Animation</th><th className="iw-num">Speed</th><th>Color</th><th className="iw-num">Opacity</th></tr></thead>
          <tbody>{(Object.keys(DEFAULT_LOOK) as AgentState[]).map((s) => {
            const l = looks[s], persona = !l.tint;
            return (
              <tr key={s}>
                <td><div className="cell-strong">{s}</div><div className="cell-sub">{STATE_HINTS[s]}</div></td>
                <td><Select ariaLabel={`${s} animation`} value={l.orb} options={ORB_ANIMATIONS.map((a) => [a, a])}
                  onChange={(v) => set(s, { animation: v as OrbLook["animation"] })} /></td>
                <td><Field type="number" mono step="0.05" min="0" max="3" aria-label={`${s} speed`} defaultValue={l.speed}
                  onBlur={(e) => Number(e.target.value) !== l.speed && set(s, { speed: Number(e.target.value) })} /></td>
                <td className="orb-color">
                  <Switch label={`${s} uses the persona's color`} checked={persona}
                    onChange={(v) => set(s, { color: v ? "" : hex(DEFAULT_LOOK[s].tint) || "#ffffff" })} />
                  {!persona && <input type="color" aria-label={`${s} color`} value={hex(l.tint)}
                    onChange={(e) => set(s, { color: e.target.value })} />}
                </td>
                <td><Field type="number" mono step="0.05" min="0.05" max="1" aria-label={`${s} opacity`} defaultValue={l.alpha}
                  onBlur={(e) => Number(e.target.value) !== l.alpha && set(s, { opacity: Number(e.target.value) })} /></td>
              </tr>);
          })}</tbody>
        </table>
      </div>
      <p className="iw-body-sm hint-line">The switch means the persona's own color (and its mood's tint while idle or speaking).
        Preview a state in the avatar window with <span className="iw-mono">?state=gaming</span>.</p>
    </Panel>);
}

/** Start with Windows: a Task Scheduler logon task (deploy\autostart.ps1), 30 s after sign-in, restarted on a crash. */
function Autostart() {
  const [on, setOn] = useState<boolean | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => { invoke<boolean>("autostart_get").then(setOn); }, []);
  const set = async (v: boolean) => {
    setErr("");
    try { setOn(await invoke<boolean>("autostart_set", { on: v })); } catch (e: any) { setErr(String(e)); }
  };
  if (on === null) return null;
  return (
    <div className="row">
      <div className="row__label"><span className="row__name">Start with Windows</span>
        <span className="row__hint">Starts everything 30 s after you sign in, and restarts it if it crashes.</span></div>
      <div className="row__ctl"><Switch label="Start with Windows" checked={on} onChange={set} /></div>
      <div className="row__state" aria-live="polite">{err && <><Tag tone="err" /> <span>{err}</span></>}</div>
    </div>);
}

function Value({ value, m, label, avatars, onChange }: {
  value: unknown; m: Meta; label: string; avatars: string[]; onChange: (v: unknown) => void;
}) {
  if (m.kind === "hours") return <QuietHours value={String(value ?? "")} onChange={onChange} />;
  if (m.kind === "engine" && Array.isArray(m.options)) return <EngineGlide value={String(value ?? "")} options={m.options} onChange={onChange} />;
  if (m.kind === "pairs") {
    const shown = Object.entries((value ?? {}) as Record<string, string>).map(([k, v]) => `${k} = ${v}`).join("; ");
    const parse = (s: string) => Object.fromEntries(s.split(";").map((p) => p.split("=").map((x) => x.trim()))
      .filter((kv) => kv.length === 2 && kv[0] && kv[1]));
    return <Field mono aria-label={label} defaultValue={shown} placeholder="none"
      onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
      onBlur={(e) => { const v = parse(e.target.value); if (JSON.stringify(v) !== JSON.stringify(value ?? {})) onChange(v); }} />;
  }
  if (m.options) {
    const opts: [string, string][] = m.options === "avatars"
      ? [["", "First one found"], ...avatars.map((a): [string, string] => [a, a.replace(/\.vrm$/i, "")])]
      : m.options.map((o) => [String(o.value), o.label]);
    return <Select ariaLabel={label} value={String(value ?? "")} options={opts}
      onChange={(v) => onChange(typeof value === "number" ? Number(v) : v)} />;
  }
  if (typeof value === "boolean") return <Switch label={label} checked={value} onChange={onChange} />;
  const commit = (e: { key: string; currentTarget: HTMLInputElement }) => e.key === "Enter" && e.currentTarget.blur();
  if (typeof value === "number")
    return <Field mono type="number" aria-label={label} step={m.step ?? "any"} min={m.min} max={m.max} suffix={m.unit}
      defaultValue={value} onKeyDown={commit}
      onBlur={(e) => { const n = Number(e.target.value); if (e.target.value !== "" && Number.isFinite(n) && n !== value) onChange(n); }} />;
  if (Array.isArray(value))
    return <Field mono aria-label={label} defaultValue={value.join(", ")} placeholder="none" onKeyDown={commit}
      onBlur={(e) => { const v = e.target.value.split(",").map((x) => x.trim()).filter(Boolean); if (v.join() !== value.join()) onChange(v); }} />;
  return <Field mono aria-label={label} defaultValue={String(value ?? "")} placeholder="empty" onKeyDown={commit}
    onBlur={(e) => e.target.value !== String(value ?? "") && onChange(e.target.value)} />;
}

/** An engine picker (speech, hearing): the blur-glide menu, engines grouped by where they run (Local · CPU, Local ·
 *  GPU, Hosted), each with a one-line note. A new hosted or recognition engine is one more option in its group. */
function EngineGlide({ value, options, onChange }: { value: string; options: Opt[]; onChange: (v: unknown) => void }) {
  const cur = options.find((o) => String(o.value) === value);
  const groups = [...new Set(options.map((o) => o.group ?? ""))].filter(Boolean);
  const item = (o: Opt): GItem => ({ key: String(o.value) || "same", label: o.label, value: o.note, checked: String(o.value) === value, close: true,
    on: () => onChange(o.value) });
  const steps: Record<string, GStep> = { root: { title: "", items: [
    ...options.filter((o) => !o.group).map(item),
    ...groups.map((g): GItem => { const inG = options.filter((o) => o.group === g), here = inG.find((o) => String(o.value) === value);
      return { key: g, label: g, value: here ? here.label : `${inG.length} engine${inG.length === 1 ? "" : "s"}`, to: g }; })] } };
  for (const g of groups) steps[g] = { title: g, items: options.filter((o) => o.group === g).map(item) };
  return <div className="engine-glide"><GlideMenu label={cur ? `${cur.label}${cur.group ? ` · ${cur.group}` : ""}` : value || "Choose an engine"} steps={steps} /></div>;
}

const HOUR_OPTS: [string, string][] = Array.from({ length: 24 }, (_, h) => [String(h), `${String(h).padStart(2, "0")}:00`]);

/** "23-08" as two hour dropdowns, or off (""). */
function QuietHours({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const [from, to] = value.includes("-") ? value.split("-").map((x) => String(Number(x))) : ["", ""];
  const on = from !== "";
  return (
    <div className="hours">
      <Switch label="Quiet hours" checked={on} onChange={(v) => onChange(v ? "23-08" : "")} />
      {on && <>
        <Select ariaLabel="Quiet from" value={from} options={HOUR_OPTS} onChange={(v) => onChange(`${v}-${to}`)} />
        <span className="iw-body-sm">to</span>
        <Select ariaLabel="Quiet until" value={to} options={HOUR_OPTS} onChange={(v) => onChange(`${from}-${v}`)} />
      </>}
    </div>);
}
