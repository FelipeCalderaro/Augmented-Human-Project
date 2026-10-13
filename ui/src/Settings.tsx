// Settings window (6.21, UI-01) in the Inkwright design system. Every change goes through ah-core (UI-02).
import { createContext, useContext, useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { api, inTauri, sse } from "./api";
import { Button, Field, Meter, Panel, Segmented, Table, Tag, type Tone } from "./ds";
import Hotkeys from "./Hotkeys";
import PersonaTab from "./Persona";

/** The active persona's name: the system is generic, the persona is who it talks as. */
const PersonaName = createContext("the persona");

type Tab = { id: string; sections?: string[]; title: string; lede: string };
const TABS: Tab[] = [
  { id: "Persona", title: "Persona", lede: "Who the system is: character, voice and color. Switch any time; each persona keeps its own conversations." },
  { id: "Models", title: "Models", lede: "GGUF files in models\\llm. The active model serves voice and text." },
  { id: "Chat", title: "Chat", lede: "Type to {name}. Same persona and memory as voice, its own session." },
  { id: "Tools", title: "Tools", lede: "MCP servers from config\\mcp.json. {name} calls their tools when a request needs them." },
  { id: "Hotkeys", title: "Hotkeys", lede: "Global shortcuts. They work while a game has focus." },
  { id: "Voices", sections: ["tts"], title: "Voices", lede: "Text-to-speech engines. Which voice they speak in belongs to the persona." },
  { id: "Audio", sections: ["audio", "vad", "bargein"], title: "Audio", lede: "Voice activity and interruptions." },
  { id: "Behaviour", sections: ["addressing", "turn", "asr", "speculation", "speaker", "general"], title: "Behaviour", lede: "When {name} listens and how fast the reply starts." },
  { id: "Profiles", sections: ["games", "presence"], title: "Profiles", lede: "Desk and Game profile switching." },
  { id: "Integrations", sections: ["discord", "scheduler"], title: "Integrations", lede: "Discord and scheduled jobs." },
  { id: "Privacy", sections: ["privacy"], title: "Privacy", lede: "What is kept, and for how long." },
  { id: "Appearance", sections: ["avatar"], title: "Appearance", lede: "Theme and avatar." },
];

export function applyTheme(theme?: string) {
  document.documentElement.dataset.theme = theme === "light" ? "light" : "dark";
}

export default function Settings() {
  const [tab, setTab] = useState("Persona");
  const [health, setHealth] = useState<any>(null);
  const poll = () => api("/health").then(setHealth, () => setHealth(null));
  useEffect(() => {
    api("/api/settings").then((c) => applyTheme(c.ui?.theme), () => {});
    poll();
    const t = setInterval(poll, 5000);
    return () => clearInterval(t);
  }, []);
  const current = TABS.find((t) => t.id === tab)!;
  const name = health?.persona?.name ?? "the persona";

  return (
    <PersonaName.Provider value={name}>
    <div className="iw-root shell">
      <aside className="rail">
        <div className="brand">
          <div className="iw-eyebrow">Augmented Human</div>
          <div className="brand__name iw-slab">
            <span className="swatch swatch--brand" style={{ background: health?.persona?.color ?? "var(--ink-3)" }} />
            {health?.persona?.name ?? "—"}
          </div>
          <div className="iw-eyebrow">active persona · local</div>
        </div>
        <div className="rail__status">
          <StatusLine label="core" tone={health ? "ok" : "err"} text={health ? "up" : "down"} />
          <StatusLine label="llm" tone={health?.llm === "loaded" ? "ok" : health ? "warn" : "idle"}
            text={health?.model ?? "—"} />
          <StatusLine label="voice" tone={health?.voice ? "ok" : health ? "warn" : "idle"} text={health?.voice ? "in room" : "not joined"} />
          {health?.tts && Object.entries(health.tts as Record<string, string>).map(([lang, desc]) => (
            <StatusLine key={lang} label={`tts ${lang}`} tone={desc.includes("stock") ? "warn" : "ok"} text={desc} />))}
        </div>
        <nav className="rail__nav">
          {TABS.map((t, i) => (
            <button key={t.id} className={`navitem ${t.id === tab ? "navitem--on" : ""}`} onClick={() => setTab(t.id)}>
              <span className="navitem__n">§{String(i + 1).padStart(2, "0")}</span>{t.title}
            </button>))}
        </nav>
      </aside>
      <main className="view">
        <header className="view__head">
          <h1 className="iw-headline">{current.title}</h1>
          <p className="iw-body-sm">{current.lede.replaceAll("{name}", name)}</p>
        </header>
        {tab === "Persona" ? <PersonaTab onChanged={poll} /> : tab === "Models" ? <Models /> : tab === "Chat" ? <Chat />
          : tab === "Tools" ? <Tools /> : tab === "Hotkeys" ? <Hotkeys />
          : <SectionEditor key={tab} sections={current.sections!} withTheme={tab === "Appearance"} withLanguage={tab === "Behaviour"} />}
      </main>
    </div>
    </PersonaName.Provider>
  );
}

function StatusLine({ label, tone, text }: { label: string; tone: Tone; text: string }) {
  return <div className="statusline"><span className="iw-eyebrow">{label}</span><Tag tone={tone} /><span className="iw-mono statusline__v">{text}</span></div>;
}

// --- §01 Models ----------------------------------------------------------------------------------

const FIT_TONE: Record<string, Tone> = { "Fits Game": "ok", "Fits Desk": "warn", "Too large": "err" };

function Models() {
  const [data, setData] = useState<any>(null);
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState<{ tone: Tone; text: string } | null>(null);
  const load = () => api("/api/models").then(setData, (e) => setMsg({ tone: "err", text: e.message }));
  useEffect(() => { load(); }, []);

  const assign = async (id: string, override = false) => {
    setBusy(id);
    setMsg({ tone: "run", text: `Loading ${id}.` });
    try {
      await api("/api/profiles/desk", { method: "PUT", body: JSON.stringify({ model: id, override }) });
      setMsg({ tone: "ok", text: `${id} is active.` });
    } catch (e: any) { setMsg({ tone: "err", text: e.message }); }
    setBusy(""); load();
  };

  if (!data) return <p className="iw-mono">{msg?.text ?? "loading_"}</p>;
  const active = data.models.find((m: any) => m.id === data.profiles.desk);
  const lmstudio = data.backend === "lmstudio";
  return (
    <div className="stack">
      <Runtime data={data} busy={!!busy} onSwitched={(t) => { setMsg(t); load(); }} setBusy={setBusy} />
      {data.error && <p className="msg"><Tag tone="err" /> {data.error}</p>}
      {active && (
        <Panel title="Active model" index="§01.1" meta={active.id}>
          <div className="grid2">
            <Meter label="VRAM vs Game budget · 10 GB" value={active.vram_gb / 10} warnAt={0.9}
              detail={`${active.vram_gb} GB estimated · ctx ${data.ctx ?? ""}`.replace(" · ctx ", "")} />
            <Meter label="VRAM vs Desk budget · 22 GB" value={active.vram_gb / 22} warnAt={0.9}
              detail={`${active.quant} · ${active.arch} · ${active.size_gb} GB weights`} />
          </div>
        </Panel>
      )}
      <Panel title="Language models" index="§01.2" meta={`${data.models.length} found`}
        actions={<Button size="sm" onClick={load}>Rescan</Button>}>
        {msg && <p className="msg"><Tag tone={msg.tone} /> {msg.text}</p>}
        <Table rows={data.models} rowKey={(m: any) => m.id} activeRow={(m: any) => m.id === data.profiles.desk}
          columns={[
            { key: "name", label: "Model", render: (m: any) => <><div className="cell-strong">{m.name}</div>
              <div className="iw-mono cell-sub">{m.id}{m.label ? ` · ${m.label}` : ""}{!m.supported ? " · not supported by the installed runtime" : ""}</div></> },
            { key: "arch", label: "Arch", mono: true },
            { key: "quant", label: "Quant", mono: true },
            { key: "size_gb", label: "Size", align: "num", render: (m: any) => `${m.size_gb.toFixed(2)} GB` },
            { key: "vram_gb", label: "VRAM", align: "num", render: (m: any) => `${m.vram_gb.toFixed(2)} GB` },
            { key: "fit", label: "Fit", render: (m: any) => <Tag tone={FIT_TONE[m.fit] ?? "idle"}>{m.fit.toUpperCase()}</Tag> },
            { key: "act", label: "", render: (m: any) => m.id === data.profiles.desk
              ? <Tag tone="ok">{m.resident ? "ACTIVE" : "ASSIGNED"}</Tag>
              : <Button size="sm" disabled={!!busy || !m.supported || m.fit === "Too large"}
                  onClick={() => assign(m.id, !m.tools_ok && confirm("Chat only, not for tools. Assign anyway?"))}>
                  {busy === m.id ? "Loading" : "Use model"}</Button> },
          ]} />
        <p className="iw-body-sm hint-line">{lmstudio
          ? <>Models come from LM Studio. Download them there; using one loads it in LM Studio.</>
          : <>Drop .gguf files into <span className="iw-mono">models\llm</span>, then Rescan.</>}</p>
      </Panel>
    </div>
  );
}

function Runtime({ data, busy, setBusy, onSwitched }: {
  data: any; busy: boolean; setBusy: (b: string) => void; onSwitched: (m: { tone: Tone; text: string }) => void;
}) {
  const [backend, setBackend] = useState<string>(data.backend);
  const [url, setUrl] = useState<string>(data.lmstudio_url);
  const apply = async () => {
    setBusy("backend");
    onSwitched({ tone: "run", text: backend === "lmstudio" ? `Connecting to LM Studio at ${url}.` : "Starting llama-server." });
    try {
      await api("/api/llm/backend", { method: "PUT", body: JSON.stringify({ backend, lmstudio_url: url }) });
      onSwitched({ tone: "ok", text: `Now using ${backend === "lmstudio" ? "LM Studio" : "llama.cpp"}.` });
    } catch (e: any) { onSwitched({ tone: "err", text: `${e.message} The previous runtime is still in use.` }); }
    setBusy("");
  };
  const changed = backend !== data.backend || (backend === "lmstudio" && url !== data.lmstudio_url);
  return (
    <Panel title="Runtime" index="§01.0" meta={data.backend === "lmstudio" ? "LM Studio" : "llama.cpp (llama-server, run by ah-core)"}
      actions={<Button size="sm" variant="primary" disabled={busy || !changed} onClick={apply}>Apply</Button>}>
      <div className="form-grid">
        <label className="iw-field">
          <span className="iw-eyebrow">Backend</span>
          <Segmented label="Backend" value={backend} onChange={setBackend}
            options={[{ value: "llama", label: "llama.cpp" }, { value: "lmstudio", label: "LM Studio" }]} />
        </label>
        {backend === "lmstudio" && (
          <Field label="LM Studio server" mono value={url} onChange={(e) => setUrl(e.target.value)}
            hint="Its server must be running. If it requires a token, put LMSTUDIO_API_KEY=… in .env." />)}
      </div>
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
        else if (ev.type === "error") append(`[ERR] ${ev.message}`);
      }
    } finally { setBusy(false); }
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
      <form className="chatform" onSubmit={(e) => { e.preventDefault(); send(); }}>
        <Field prefix=">" mono value={text} onChange={(e) => setText(e.target.value)} placeholder={`Ask ${name} something`} autoFocus />
        <Button variant="primary" type="submit" disabled={busy || !text.trim()} kbd="⏎">Send</Button>
      </form>
    </Panel>
  );
}

// --- §03 Tools (MCP) -----------------------------------------------------------------------------

const RISK_TONE: Record<string, Tone> = { read: "plain", write: "plain", outbound: "warn", destructive: "err" };

function Tools() {
  const [data, setData] = useState<any>(null);
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const load = () => api("/api/mcp").then(setData, (e) => setErr(e.message));
  const run = async (what: string, path: string) => {
    setBusy(what); setErr("");
    try { await api(path, { method: "POST" }); await load(); } catch (e: any) { setErr(e.message); }
    setBusy("");
  };
  const validate = () => run("Checking", "/api/mcp/validate");  // ping each server, reconnect the silent ones
  useEffect(() => { load().then(validate); }, []);
  if (!data) return <p className="iw-mono">{err || "loading_"}</p>;

  return (
    <div className="stack">
      <Panel title="Configuration" index="§03.1" meta={data.exists ? "found" : "missing"}
        actions={<>
          <Button size="sm" onClick={validate} disabled={!!busy}>{busy === "Checking" ? "Checking" : "Validate"}</Button>
          <Button size="sm" onClick={() => run("Reloading", "/api/mcp/reload")} disabled={!!busy}>{busy === "Reloading" ? "Reloading" : "Reload servers"}</Button>
        </>}>
        <p className="iw-mono cell-sub">{data.config}</p>
        {!data.exists && <p className="msg"><Tag tone="warn" /> No config yet. Copy config\mcp.example.json to config\mcp.json and reload.</p>}
        {err && <p className="msg"><Tag tone="err" /> {err}</p>}
        <p className="iw-body-sm hint-line">Outbound and destructive tools are refused until approvals exist. Voice only gets read tools.</p>
      </Panel>
      {data.servers.map((s: any, i: number) => (
        <Panel key={s.name} title={s.name} index={`§03.${i + 2}`} meta={`${s.tools.length} tools`}
          actions={<Tag tone={s.status === "ok" ? "ok" : s.status === "error" ? "err" : "idle"} />}>
          {s.error && <p className="msg"><Tag tone="err" /> {s.error}</p>}
          {s.tools.length > 0 && (
            <Table rows={s.tools} rowKey={(t: any) => t.name} columns={[
              { key: "name", label: "Tool", mono: true },
              { key: "risk", label: "Risk", render: (t: any) => <Tag tone={RISK_TONE[t.risk]}>{t.risk.toUpperCase()}</Tag> },
              { key: "voice", label: "Voice", render: (t: any) => (t.voice && t.risk === "read" ? <Tag tone="ok">YES</Tag> : <Tag tone="idle">NO</Tag>) },
            ]} />)}
        </Panel>))}
    </div>
  );
}

// --- settings sections ---------------------------------------------------------------------------

function SectionEditor({ sections, withTheme, withLanguage }: { sections: string[]; withTheme?: boolean; withLanguage?: boolean }) {
  const [cfg, setCfg] = useState<any>(null);
  const [msg, setMsg] = useState<{ tone: Tone; text: string } | null>(null);
  useEffect(() => { api("/api/settings").then(setCfg); }, []);
  if (!cfg) return <p className="iw-mono">loading_</p>;

  const save = async (section: string, key: string, value: unknown) => {
    try {
      const next = await api("/api/settings", { method: "PATCH", body: JSON.stringify({ [section]: { [key]: value } }) });
      setCfg(next);
      if (section === "ui") applyTheme(next.ui.theme);
      setMsg({ tone: "ok", text: `${section}.${key} saved. Some settings apply at the next ah-core restart.` });
    } catch (e: any) { setMsg({ tone: "err", text: e.message }); }
  };

  return (
    <div className="stack">
      {msg && <p className="msg"><Tag tone={msg.tone} /> {msg.text}</p>}
      {withLanguage && (
        <Panel title="Language" index="§lang" meta="applies from the next sentence">
          <Segmented label="Language" value={cfg.general?.language ?? "en-US"} onChange={(v) => save("general", "language", v)}
            options={[{ value: "en-US", label: "English" }, { value: "pt-BR", label: "Português" }, { value: "auto", label: "Auto-detect" }]} />
          <p className="iw-body-sm hint-line">A fixed language makes recognition more accurate and the persona always answers in it.
            Auto-detect follows whichever language you speak.</p>
        </Panel>)}
      {withTheme && inTauri && <Autostart />}
      {withTheme && (
        <Panel title="Theme" index="§ui">
          <Segmented label="Theme" value={cfg.ui?.theme ?? "dark"} onChange={(v) => save("ui", "theme", v)}
            options={[{ value: "dark", label: "Night shift" }, { value: "light", label: "Newsprint" }]} />
        </Panel>)}
      {sections.map((s, i) => (
        <Panel key={s} title={s.replace("_", " ")} index={`§${String(i + 1).padStart(2, "0")}`}>
          <div className="rows">
            {Object.entries(cfg[s] ?? {}).map(([k, v]) => (
              <div key={k} className="row">
                <span className="iw-eyebrow row__k">{k.replaceAll("_", " ")}</span>
                <Value value={v} onChange={(nv) => save(s, k, nv)} />
              </div>))}
          </div>
        </Panel>))}
    </div>
  );
}

/** Start with Windows: tauri-plugin-autostart (a Run key for this exe). */
function Autostart() {
  const [on, setOn] = useState<boolean | null>(null);
  useEffect(() => { invoke<boolean>("plugin:autostart|is_enabled").then(setOn); }, []);
  const set = async (v: string) => {
    await invoke(`plugin:autostart|${v === "on" ? "enable" : "disable"}`);
    setOn(await invoke<boolean>("plugin:autostart|is_enabled"));
  };
  if (on === null) return null;
  return (
    <Panel title="Start with Windows" index="§boot">
      <Segmented label="Start with Windows" value={on ? "on" : "off"} onChange={set}
        options={[{ value: "on", label: "On" }, { value: "off", label: "Off" }]} />
    </Panel>);
}

function Value({ value, onChange }: { value: unknown; onChange: (v: unknown) => void }) {
  if (typeof value === "boolean")
    return <Segmented label="toggle" value={value ? "on" : "off"} onChange={(v) => onChange(v === "on")}
      options={[{ value: "on", label: "On" }, { value: "off", label: "Off" }]} />;
  if (typeof value === "number")
    return <Field mono type="number" step="any" defaultValue={value} onBlur={(e) => onChange(Number(e.target.value))} />;
  if (Array.isArray(value))
    return <Field mono defaultValue={value.join(", ")}
      onBlur={(e) => onChange(e.target.value.split(",").map((x) => x.trim()).filter(Boolean))} />;
  if (value && typeof value === "object")
    return <Field mono defaultValue={JSON.stringify(value)} onBlur={(e) => { try { onChange(JSON.parse(e.target.value)); } catch {} }} />;
  return <Field mono defaultValue={String(value ?? "")} onBlur={(e) => onChange(e.target.value)} />;
}
