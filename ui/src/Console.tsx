// The console (index.html#console): the persona's sphere at the centre of the whole system, live.
// - Trace: every run on every channel, step by step: what it reasoned, each tool with its arguments and result.
// - Approvals: inline gates that pause the run: Approve, Reject, or Edit & Override (approve with edited arguments).
// - Tools: what it can use right now, built-in and MCP, each switchable on the fly (agent.disabled_tools).
// - Canvas: the work it produced (workspace/projects), apart from the conversation, with copy and download.
// - Pipeline: senses → initiative → the persona → background worker / Claude → tools → delivery, lit as work moves.
// - HUD: model, throughput, tokens, GPU, memory, queue.
// Modes: true fullscreen (the window itself, F) and theater (only the sphere, T; Esc leaves).
import { useEffect, useRef, useState, type ReactNode } from "react";
import { invoke } from "@tauri-apps/api/core";
import { api, inTauri, listen, sse } from "./api";
import { Button, Tag } from "./ds";
import { createOrb, type AgentState, type AvatarRenderer } from "./orb";
import { applyTheme } from "./Settings";
import FlowRing from "./FlowRing";
import "./console.css";

type Step = { k: "think" | "tool" | "ask" | "error"; text?: string; tool?: string; args?: string; out?: string;
  ok?: boolean; ms?: number; id?: string; summary?: string; argsObj?: any; done?: boolean };
type Run = { id: string; channel: string; persona: string; text: string; steps: Step[]; reply: string;
  status: "running" | "done" | "ended"; t0: number; ms?: number; usage?: any };
type Approval = { id: string; summary: string; tool: string; channel: string; args: any };
type Tel = { model: string; backend: string; ctx: number; runs: any[]; tokens_today: { in: number; out: number }; runs_today: number;
  pc: any; ram: { used_pct: number; core_mb: number }; cpu_pct: number; queue: number; approvals: number };

const STAGES = [["senses", "Senses"], ["initiative", "Initiative"], ["agent", "Persona"], ["worker", "Worker"],
  ["claude", "Claude"], ["tools", "Tools"], ["out", "Delivery"]] as const;
const CHANNEL: Record<string, string> = { voice: "Voice", text: "Console", telegram: "Telegram", background: "Background",
  discord: "Discord", discord_voice: "Discord voice", webhook: "Webhook" };
const MAX_RUNS = 30;

export default function Console() {
  const [runs, setRuns] = useState<Run[]>([]);
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [pulse, setPulse] = useState<Record<string, number>>({});
  const [handoff, setHandoff] = useState("");
  const [theater, setTheater] = useState(false);
  const [fs, setFs] = useState(false);
  const [panel, setPanel] = useState<"" | "tools" | "hud">("");
  const [mobileTab, setMobileTab] = useState<"stream" | "stage" | "canvas">("stage");
  // Stream and Canvas can each be put away; the stage takes the room. Remembered per viewer.
  const [shown, setShown] = useState<{ stream: boolean; canvas: boolean }>(() => {
    try { return { stream: true, canvas: true, ...JSON.parse(localStorage.getItem("console.shown") ?? "{}") }; }
    catch { return { stream: true, canvas: true }; }
  });
  const toggle = (k: "stream" | "canvas") => setShown((s) => {
    const next = { ...s, [k]: !s[k] };
    try { localStorage.setItem("console.shown", JSON.stringify(next)); } catch { /* private window */ }
    if (!next[k]) setMobileTab((t) => (t === k ? "stage" : t));
    return next;
  });
  const [persona, setPersona] = useState({ id: "", name: "…", color: "#7c6cff" });
  const [user, setUser] = useState("");
  const [canvasTick, setCanvasTick] = useState(0);
  const [selected, setSelected] = useState("");
  // The voice session's own state (listening, speaking, muted, away…), the same the floating sphere shows.
  const [voice, setVoice] = useState<string | null>(null);
  const [voiceCaption, setVoiceCaption] = useState("");
  const [emotion, setEmotion] = useState<{ name: string; n: number }>({ name: "neutral", n: 0 });
  const level = useRef(0);

  // --- the live bus: runs, flow, board ------------------------------------------------------------------------
  useEffect(() => {
    api("/health").then((h) => { if (h.persona) setPersona(h.persona); setVoice(h.voice_state ?? null); }, () => {});
    api("/api/settings").then((c) => { setUser(c.general?.user_name ?? ""); applyTheme(c.ui?.theme); }, () => {});
    const syncApprovals = () => api<Approval[]>("/api/approvals").then(setApprovals, () => {});
    syncApprovals();
    const t = setInterval(syncApprovals, 5000);  // decided elsewhere (Telegram, voice): drop them here too
    const stop = new AbortController();
    listen((ev) => {
      if (ev.type === "run") onRun(ev);
      else if (ev.type === "flow") onFlow(ev);
      else if (ev.type === "persona") setPersona((p) => ({ ...p, id: ev.id, name: ev.name }));
      else if (ev.type === "voice_state") setVoice(ev.state);
      else if (ev.type === "voice_event") {
        if (ev.event === "emotion") setEmotion((e) => ({ name: ev.name, n: e.n + 1 }));
        else if (ev.event === "caption") setVoiceCaption(ev.text ?? "");
      }
      else if (ev.type === "settings_changed") api("/api/settings").then((c) => applyTheme(c.ui?.theme), () => {});
    }, stop.signal);
    return () => { stop.abort(); clearInterval(t); };
  }, []);

  const light = (stage: string, what = "") => {
    setPulse((p) => ({ ...p, [stage]: Date.now() }));
    if (what) setHandoff(what);
  };
  const onFlow = (ev: any) => {
    const s = `${ev.src}>${ev.dst}`;
    if (ev.src.startsWith("sense:") || ev.dst === "context") light("senses", `${ev.src.replace("sense:", "")}: ${ev.what}`);
    if (s.includes("initiative")) light("initiative", ev.what);
    if (ev.src === "agent" || ev.dst === "agent") light("agent");
    if (s.includes("background") || s.includes("scheduler")) light("worker", ev.what);
    if (ev.dst === "tools" || ev.src === "tools") light("tools");
    if (ev.dst.startsWith("out:") || ev.dst === "notify" || ev.src === "notify") light("out", ev.what);
    if (ev.dst === "board") setCanvasTick((n) => n + 1);
  };

  const patchRun = (id: string, f: (r: Run) => Run) => setRuns((rs) => rs.map((r) => (r.id === id ? f(r) : r)));
  const onRun = (ev: any) => {
    const id = ev.run;
    switch (ev.phase) {
      case "start":
        setRuns((rs) => [...rs.filter((r) => r.id !== id), { id, channel: ev.channel, persona: ev.persona, text: ev.text,
          steps: [], reply: "", status: "running", t0: Date.now() } as Run].slice(-MAX_RUNS));
        light(ev.channel === "background" ? "worker" : "agent", `${CHANNEL[ev.channel] ?? ev.channel}: ${ev.text}`);
        return;
      case "thinking":
        patchRun(id, (r) => {
          const last = r.steps[r.steps.length - 1];
          return last?.k === "think" && !last.done ? { ...r, steps: [...r.steps.slice(0, -1), { ...last, text: last.text + ev.text }] }
            : { ...r, steps: [...r.steps, { k: "think", text: ev.text }] };
        });
        return;
      case "text_delta":
        level.current = Math.min(1, level.current + 0.18);
        patchRun(id, (r) => ({ ...r, reply: r.reply + ev.text, steps: r.steps.map((s) => (s.k === "think" ? { ...s, done: true } : s)) }));
        return;
      case "retract":
        patchRun(id, (r) => ({ ...r, reply: r.reply.endsWith(ev.text) ? r.reply.slice(0, -ev.text.length) : r.reply }));
        return;
      case "tool_started":
        light(ev.tool === "ask_claude" ? "claude" : "tools", ev.tool);
        patchRun(id, (r) => ({ ...r, steps: [...r.steps.map((s) => (s.k === "think" ? { ...s, done: true } : s)),
          { k: "tool", tool: ev.tool, args: ev.args_preview }] }));
        return;
      case "tool_completed":
        patchRun(id, (r) => {
          const i = r.steps.map((s) => s.k === "tool" && s.tool === ev.tool && !s.done).lastIndexOf(true);
          const steps = [...r.steps];
          if (i >= 0) steps[i] = { ...steps[i], done: true, ok: ev.ok, ms: ev.ms, out: ev.out };
          return { ...r, steps };
        });
        if (String(ev.tool).startsWith("workspace__") || ev.tool === "task_done") setCanvasTick((n) => n + 1);
        return;
      case "approval_request":
        setApprovals((as) => [...as.filter((a) => a.id !== ev.id), { id: ev.id, summary: ev.summary, tool: ev.tool,
          channel: ev.channel, args: ev.args }]);
        patchRun(id, (r) => ({ ...r, steps: [...r.steps, { k: "ask", id: ev.id, tool: ev.tool, summary: ev.summary, argsObj: ev.args }] }));
        return;
      case "error":
        patchRun(id, (r) => ({ ...r, steps: [...r.steps, { k: "error", text: ev.message ?? "failed" }] }));
        return;
      case "done": case "end":
        patchRun(id, (r) => ({ ...r, status: ev.phase === "done" ? "done" : "ended", ms: ev.usage?.ms ?? Date.now() - r.t0,
          usage: ev.usage, steps: r.steps.map((s) => ({ ...s, done: true })) }));
        return;
    }
  };

  // --- what the sphere shows ------------------------------------------------------------------------------------
  // Live voice wins (it's what you hear: listening, talking, muted, in a Discord call); then a run on another
  // channel (Telegram, background, this console); then the voice session's resting kind (idle, away, gaming, quiet).
  const active = [...runs].reverse().find((r) => r.status === "running");
  const LIVE_VOICE = ["speaking", "listening", "muted", "discord", "thinking", "working"];
  const state: AgentState = (approvals.length ? "approval"
    : voice && LIVE_VOICE.includes(voice) ? voice
    : active ? (active.steps.some((s) => s.k === "tool" && !s.done) ? "working" : active.reply ? "speaking" : "thinking")
    : voice ?? "idle") as AgentState;
  const caption = active ? (active.reply.slice(-140) || lastThought(active)) : voice === "speaking" ? voiceCaption : "";

  // --- modes ----------------------------------------------------------------------------------------------------
  const toggleFs = async () => {
    if (inTauri) {
      const { getCurrentWindow } = await import("@tauri-apps/api/window");
      const w = getCurrentWindow();
      const on = !(await w.isFullscreen());
      await w.setFullscreen(on);
      setFs(on);
    } else if (document.fullscreenElement) { await document.exitFullscreen(); setFs(false); }
    else { await document.documentElement.requestFullscreen(); setFs(true); }
  };
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.closest("input, textarea")) return;
      if (e.key === "f" || e.key === "F") toggleFs();
      else if (e.key === "t" || e.key === "T") setTheater((v) => !v);
      else if (e.key === "m" || e.key === "M") muteRef.current();
      else if (e.key === "x" || e.key === "X") control("stop");
      else if (e.key === "s" || e.key === "S") toggle("stream");
      else if (e.key === "c" || e.key === "C") toggle("canvas");
      else if (e.key === "Escape") { setTheater(false); setPanel(""); }
    };
    const fsChange = () => !inTauri && setFs(!!document.fullscreenElement);
    addEventListener("keydown", key);
    document.addEventListener("fullscreenchange", fsChange);
    return () => { removeEventListener("keydown", key); document.removeEventListener("fullscreenchange", fsChange); };
  }, []);

  // Mute and stop go to ah-core like the tray and hotkeys do; the voice state on the bus updates the sphere.
  const control = (cmd: string) => api("/api/control", { method: "POST", body: JSON.stringify({ cmd }) }).catch(() => {});
  const muteRef = useRef(() => {});  // the key handler is set once; this always mutes or unmutes per the latest state
  muteRef.current = () => control(voice === "muted" ? "unmute" : "mute");
  const openSettings = () => inTauri ? invoke("settings_open").catch(() => {}) : window.open("#settings", "_blank");
  const send = async (text: string) => {
    for await (const _ of sse("/api/chat", { text })) { /* the reply arrives on the live bus with its trace */ }
  };
  const decide = async (a: Approval, yes: boolean, args?: any) => {
    await api(`/api/approvals/${a.id}`, { method: "POST", body: JSON.stringify(args ? { yes, args } : { yes }) }).catch(() => {});
    setApprovals((as) => as.filter((x) => x.id !== a.id));
  };

  const sphere = <Sphere state={state} tint={persona.color} level={level} big={theater} emotion={emotion} />;
  if (theater) {
    return (
      <div className="cx cx--theater iw-root" onDoubleClick={() => setTheater(false)}>
        {sphere}
        <p className="cx-theater__state iw-eyebrow">{persona.name} · {STATE_WORD[state] ?? state}</p>
        {caption && <p className="cx-theater__caption" aria-live="polite">{caption}</p>}
        <div className="cx-theater__bar">
          <Button size="sm" variant="ghost" kbd="Esc" onClick={() => setTheater(false)}>Leave theater</Button>
          <Button size="sm" variant="ghost" kbd="F" onClick={toggleFs}>{fs ? "Exit fullscreen" : "Fullscreen"}</Button>
        </div>
      </div>
    );
  }

  return (
    <div className={`cx iw-root cx--tab-${mobileTab}`}>
      <header className="cx-top">
        <div className="cx-brand"><span className="swatch" style={{ background: persona.color }} />
          <span className="cx-brand__name iw-slab">{persona.name}</span><span className="iw-eyebrow cx-brand__sub">console</span><Clock />
          <div className="cx-views" role="group" aria-label="Show panels">
            {(["stream", "canvas"] as const).map((k) => (
              <button key={k} className={`cx-chip ${shown[k] ? "on" : ""}`} aria-pressed={shown[k]}
                title={`${shown[k] ? "Hide" : "Show"} ${k} (${k[0].toUpperCase()})`} onClick={() => toggle(k)}>
                {k === "stream" ? "Stream" : "Canvas"}</button>))}
          </div></div>
        <Pipeline pulse={pulse} persona={persona.name} handoff={handoff} />
        <div className="cx-top__actions">
          <ToolsSummary onOpen={() => setPanel(panel === "tools" ? "" : "tools")} open={panel === "tools"} />
          <button className={`cx-icon ${voice === "muted" ? "on" : ""}`} aria-pressed={voice === "muted"}
            aria-label={voice === "muted" ? "Unmute (M)" : "Mute (M)"} title={voice === "muted" ? "Unmute (M)" : "Mute (M)"}
            onClick={() => control(voice === "muted" ? "unmute" : "mute")}>{voice === "muted" ? <IconMicOff /> : <IconMic />}</button>
          <button className="cx-icon" aria-label="Stop speaking (X)" title="Stop speaking (X)" onClick={() => control("stop")}><IconStop /></button>
          <button className="cx-icon" aria-label="Open settings" title="Open settings" onClick={openSettings}><IconGear /></button>
          <button className="cx-icon" aria-label="Theater mode (T)" title="Theater mode (T)" onClick={() => setTheater(true)}><IconTheater /></button>
          <button className="cx-icon" aria-label={fs ? "Exit fullscreen (F)" : "Fullscreen (F)"} title={fs ? "Exit fullscreen (F)" : "Fullscreen (F)"}
            onClick={toggleFs}>{fs ? <IconShrink /> : <IconExpand />}</button>
        </div>
      </header>

      <nav className="cx-tabs" aria-label="Console sections">
        {(["stream", "stage", "canvas"] as const).filter((t) => t === "stage" || shown[t]).map((t) => (
          <button key={t} className={mobileTab === t ? "on" : ""} aria-pressed={mobileTab === t} onClick={() => setMobileTab(t)}>
            {{ stream: "Stream", stage: persona.name, canvas: "Canvas" }[t]}</button>))}
      </nav>

      <main className={`cx-main ${shown.stream ? "" : "cx-main--no-stream"} ${shown.canvas ? "" : "cx-main--no-canvas"}`}>
        {shown.stream && <section className="cx-stream cx-glass" aria-label="Activity stream">
          <h2 className="cx-h"><b className="cx-h__i">01</b>Stream <span>{runs.length ? `${runs.length} runs` : "waiting"}</span></h2>
          <Stream runs={runs} approvals={approvals} onDecide={decide} />
        </section>}

        <section className="cx-stage" aria-label={persona.name}><FlowRing>
          {sphere}
          {!active && !runs.length ? (<>
            {state !== "idle" && <p className="cx-now__state" aria-live="polite">{STATE_WORD[state] ?? state}</p>}
            <h1 className="cx-hello">Hey{user ? ` ${user}` : ""}<br /><span>How can I assist you?</span></h1></>
          ) : (
            <div className="cx-now">
              <p className="cx-now__state">{STATE_WORD[state]}{active ? ` · ${CHANNEL[active.channel] ?? active.channel}` : ""}</p>
              {active && <Trace run={active} />}
              {!active && runs.length > 0 && <div className="cx-now__last">
                <p><b>You</b>{runs[runs.length - 1].text}</p>
                {runs[runs.length - 1].reply && <p><b>{persona.name}</b>{runs[runs.length - 1].reply}</p>}
              </div>}
            </div>
          )}
          {approvals.filter((a) => !runs.some((r) => r.steps.some((s) => s.id === a.id))).map((a) => (
            <Gate key={a.id} a={a} onDecide={decide} />))}
          <Composer onSend={send} />
          <PersonaDock active={persona.id} onSwitch={(p) => setPersona(p)} />
        </FlowRing></section>

        {shown.canvas && <section className="cx-canvas cx-glass" aria-label="Canvas">
          <Canvas tick={canvasTick} selected={selected} onSelect={setSelected} />
        </section>}
      </main>

      <Hud open={panel === "hud"} onToggle={() => setPanel(panel === "hud" ? "" : "hud")} />
      {panel === "tools" && <ToolsDrawer onClose={() => setPanel("")} />}
    </div>
  );
}

const STATE_WORD: Record<string, string> = { idle: "Idle", thinking: "Thinking", working: "Working", speaking: "Talking",
  approval: "Waiting for your approval", listening: "Listening", muted: "Muted", error: "Error", discord: "In a Discord call",
  away: "You're away", gaming: "You're gaming", quiet: "Quiet hours" };
const lastThought = (r: Run) => [...r.steps].reverse().find((s) => s.k === "think")?.text?.slice(-140) ?? "";

// --- the sphere -------------------------------------------------------------------------------------------------
/** The same orb as the floating avatar, the same states and looks (avatar.orb). Without its audio track, talking and
 * listening move it with a speech-like level instead of the measured one. */
function Sphere({ state, tint, level, big, emotion }: { state: AgentState; tint: string; level: React.MutableRefObject<number>;
  big?: boolean; emotion: { name: string; n: number } }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const orb = useRef<AvatarRenderer | null>(null);
  const live = useRef(false);
  useEffect(() => {
    orb.current = createOrb(canvas.current!, () => {});
    api("/api/settings").then((c) => orb.current?.configure(c.avatar?.orb ?? {}), () => {});
    const tick = setInterval(() => {
      const t = performance.now() / 1000;
      const voiced = live.current ? 0.28 + 0.22 * Math.abs(Math.sin(t * 7.3) * Math.sin(t * 2.1)) : 0;
      level.current *= 0.82;
      orb.current?.setLevel(Math.max(level.current, voiced));
    }, 60);
    return () => { clearInterval(tick); orb.current?.dispose(); };
  }, []);
  useEffect(() => { orb.current?.setTint(tint); }, [tint]);
  useEffect(() => { orb.current?.setState(state); live.current = state === "speaking" || state === "listening"; }, [state]);
  useEffect(() => { if (emotion.n) orb.current?.setEmotion(emotion.name, 1); }, [emotion]);
  return (
    <div className={`cx-sphere ${big ? "cx-sphere--big" : ""}`}
      onMouseMove={(e) => { const b = e.currentTarget.getBoundingClientRect();
        orb.current?.lookAt(((e.clientX - b.left) / b.width) * 2 - 1, ((e.clientY - b.top) / b.height) * 2 - 1); }}>
      <canvas ref={canvas} aria-label={`${STATE_WORD[state] ?? state}`} role="img" />
      <Reticle state={state} />
    </div>
  );
}

/** The ruled targeting ring around the orb: bearings and ticks, and a sweep in the state's ink (live, tool, waiting). */
const TICKS = Array.from({ length: 72 }, (_, i) => i * 5);
function Reticle({ state }: { state: AgentState }) {
  return (
    <svg className={`cx-reticle is-${state}`} viewBox="0 0 200 200" aria-hidden="true">
      <g className="cx-ret__ticks">{TICKS.map((a) =>
        <line key={a} x1="100" y1="3" x2="100" y2={a % 30 ? 7 : 11} transform={`rotate(${a} 100 100)`} />)}</g>
      <circle className="cx-ret__ring" cx="100" cy="100" r="95" />
      <circle className="cx-ret__dash" cx="100" cy="100" r="90" />
      <circle className="cx-ret__arc" cx="100" cy="100" r="90" />
      <path className="cx-ret__cross" d="M100 -14V-2M100 202V214M-14 100H-2M202 100H214" />
      {(["000", "090", "180", "270"] as const).map((b, i) =>
        <text key={b} x="100" y="20" transform={`rotate(${i * 90} 100 100)`}>{b}</text>)}
    </svg>
  );
}

function Clock() {
  const [now, setNow] = useState(new Date());
  useEffect(() => { const t = setInterval(() => setNow(new Date()), 1000); return () => clearInterval(t); }, []);
  return <time className="cx-clock">{now.toLocaleTimeString([], { hour12: false })}</time>;
}

// --- pipeline ---------------------------------------------------------------------------------------------------
function Pipeline({ pulse, persona, handoff }: { pulse: Record<string, number>; persona: string; handoff: string }) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 250); return () => clearInterval(t); }, []);
  return (
    <div className="cx-pipe" aria-label="Pipeline">
      <ol>
        {STAGES.map(([id, label], i) => {
          const hot = now - (pulse[id] ?? 0) < 1600;
          return <li key={id} className={hot ? "hot" : ""}>{i > 0 && <span className="cx-pipe__wire" aria-hidden />}
            <span className="cx-pipe__node">{id === "agent" ? persona : label}</span></li>;
        })}
      </ol>
      <p className="cx-pipe__what" title={handoff}>{handoff || "Quiet"}</p>
    </div>
  );
}

// --- stream: every run, its trace, its approvals ----------------------------------------------------------------
function Stream({ runs, approvals, onDecide }: { runs: Run[]; approvals: Approval[]; onDecide: (a: Approval, yes: boolean, args?: any) => void }) {
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => { end.current?.scrollIntoView({ block: "end", behavior: "smooth" }); }, [runs.length]);
  if (!runs.length) return <p className="cx-empty">Every turn from voice, Telegram, background work and this console shows up here, step by step.</p>;
  return (
    <div className="cx-runs">
      {runs.map((r) => (
        <article key={r.id} className={`cx-run cx-run--${r.status}`}>
          <header><Tag tone="plain">{CHANNEL[r.channel] ?? r.channel}</Tag>
            <time className="iw-mono">{new Date(r.t0).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</time>
            {r.status === "running" ? <Tag tone="run">LIVE</Tag> : r.ms ? <span className="cx-ms">{(r.ms / 1000).toFixed(1)} s</span> : null}
          </header>
          <p className="cx-run__ask">{r.text}</p>
          <details className="cx-run__trace" open={r.status === "running"}>
            <summary>{r.steps.filter((s) => s.k === "tool").length} tools · {r.steps.some((s) => s.k === "think") ? "reasoned" : "no reasoning"}</summary>
            <Trace run={r} compact />
          </details>
          {r.steps.filter((s) => s.k === "ask").map((s) => {
            const a = approvals.find((x) => x.id === s.id);
            return a ? <Gate key={s.id} a={a} onDecide={onDecide} /> : <p key={s.id} className="cx-gate-done">Decided: {s.summary}</p>;
          })}
          {r.reply && <p className="cx-run__reply">{r.reply}</p>}
        </article>))}
      <div ref={end} />
    </div>
  );
}

function Trace({ run, compact }: { run: Run; compact?: boolean }) {
  return (
    <ol className={`cx-trace ${compact ? "cx-trace--compact" : ""}`} aria-label="Execution trace">
      {run.steps.map((s, i) => (
        <li key={i} className={`cx-step cx-step--${s.k} ${s.done ? "" : "is-live"} ${s.ok === false ? "is-bad" : ""}`}>
          {s.k === "think" && <><span className="cx-step__k">Thinking</span><p className="cx-step__think">{(s.text ?? "").slice(compact ? -240 : -600)}</p></>}
          {s.k === "tool" && <><span className="cx-step__k">{s.done ? (s.ok ? "Done" : "Failed") : "Running"}</span>
            <code className="cx-step__tool">{s.tool}</code>{s.ms != null && <span className="cx-ms">{s.ms} ms</span>}
            {s.args && s.args !== "{}" && <pre className="cx-step__args">{s.args}</pre>}
            {s.out && <p className="cx-step__out">{s.out}</p>}</>}
          {s.k === "ask" && <><span className="cx-step__k">Gate</span><span>{s.summary}</span></>}
          {s.k === "error" && <><span className="cx-step__k">Error</span><span>{s.text}</span></>}
        </li>))}
      {!run.steps.length && run.status === "running" && <li className="cx-step is-live"><span className="cx-step__k">Starting</span></li>}
    </ol>
  );
}

function Gate({ a, onDecide }: { a: Approval; onDecide: (a: Approval, yes: boolean, args?: any) => void }) {
  const [edit, setEdit] = useState(false);
  const [draft, setDraft] = useState(() => JSON.stringify(a.args ?? {}, null, 2));
  const [err, setErr] = useState("");
  const approveEdited = () => {
    try { onDecide(a, true, JSON.parse(draft)); } catch (e: any) { setErr(`Not valid JSON: ${e.message}`); }
  };
  return (
    <div className="cx-gate" role="group" aria-label="Approval needed">
      <p className="cx-gate__k"><Tag tone="warn">APPROVE?</Tag> <span className="iw-eyebrow">{CHANNEL[a.channel] ?? a.channel}</span></p>
      <p className="cx-gate__what">{a.summary}</p>
      <code className="cx-step__tool">{a.tool}</code>
      {edit ? (
        <label className="cx-gate__edit"><span>Arguments it will run with</span>
          <textarea value={draft} onChange={(e) => { setDraft(e.target.value); setErr(""); }} rows={Math.min(12, draft.split("\n").length + 1)} spellCheck={false} />
          {err && <span className="cx-err" role="alert">{err}</span>}
        </label>
      ) : a.args && Object.keys(a.args).length > 0 && <pre className="cx-step__args">{JSON.stringify(a.args, null, 2)}</pre>}
      <div className="cx-gate__actions">
        {edit ? <><Button size="sm" variant="primary" onClick={approveEdited}>Approve edited</Button>
          <Button size="sm" variant="ghost" onClick={() => setEdit(false)}>Cancel edit</Button></>
          : <><Button size="sm" variant="primary" onClick={() => onDecide(a, true)}>Approve</Button>
            <Button size="sm" variant="danger" onClick={() => onDecide(a, false)}>Reject</Button>
            <Button size="sm" onClick={() => setEdit(true)}>Edit &amp; override</Button></>}
      </div>
    </div>
  );
}

// --- composer and suggestions -----------------------------------------------------------------------------------
function Composer({ onSend }: { onSend: (t: string) => Promise<void> }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const go = async (t: string) => {
    if (!t.trim() || busy) return;
    setBusy(true); setText("");
    try { await onSend(t.trim()); } finally { setBusy(false); }
  };
  return (
    <div className="cx-compose">
      <form className="cx-input" onSubmit={(e) => { e.preventDefault(); go(text); }}>
        <input aria-label="Message" placeholder="Ask, or give it something to do" value={text} onChange={(e) => setText(e.target.value)} />
        <button className="cx-send" type="submit" aria-label="Send" disabled={!text.trim() || busy}><IconArrow /></button>
      </form>
    </div>
  );
}

function PersonaDock({ active, onSwitch }: { active: string; onSwitch: (p: { id: string; name: string; color: string }) => void }) {
  const [list, setList] = useState<any[]>([]);
  useEffect(() => { api("/api/personas").then((r) => setList(r.personas), () => {}); }, []);
  if (list.length < 2) return null;
  const i = Math.max(0, list.findIndex((p) => p.id === active));
  const pick = async (p: any) => {
    await api(`/api/personas/${p.id}/activate`, { method: "POST" }).catch(() => {});
    onSwitch({ id: p.id, name: p.name, color: p.color });
  };
  return (
    <div className="cx-dock" aria-label="Personas">
      <button className="cx-dock__nav" aria-label="Previous persona" onClick={() => pick(list[(i - 1 + list.length) % list.length])}>‹</button>
      <div className="cx-dock__row">
        {list.map((p) => <button key={p.id} className={`cx-dock__p ${p.id === active ? "on" : ""}`} aria-pressed={p.id === active}
          title={p.description || p.name} onClick={() => pick(p)} style={{ ["--c" as any]: p.color }}>
          <span className="cx-dock__orb" aria-hidden /><span className="cx-dock__name">{p.name}</span></button>)}
      </div>
      <button className="cx-dock__nav" aria-label="Next persona" onClick={() => pick(list[(i + 1) % list.length])}>›</button>
    </div>
  );
}

// --- canvas: the work product -----------------------------------------------------------------------------------
function Canvas({ tick, selected, onSelect }: { tick: number; selected: string; onSelect: (p: string) => void }) {
  const [files, setFiles] = useState<{ path: string; size: number; mtime: number }[]>([]);
  const [doc, setDoc] = useState<{ path: string; text: string; mtime: number } | null>(null);
  const [copied, setCopied] = useState(false);
  useEffect(() => { api("/api/workspace").then(setFiles, () => setFiles([])); }, [tick]);
  useEffect(() => {
    const p = selected || files[0]?.path;
    if (p) api(`/api/workspace/file?path=${encodeURIComponent(p)}`).then(setDoc, () => setDoc(null));
  }, [selected, files]);
  const folder = (p: string) => p.split("/").slice(0, -1).join("/") || "workspace";
  const history = doc ? files.filter((f) => folder(f.path) === folder(doc.path)) : [];
  const download = () => {
    if (!doc) return;
    const a = Object.assign(document.createElement("a"), { href: URL.createObjectURL(new Blob([doc.text], { type: "text/plain" })),
      download: doc.path.split("/").pop() });
    a.click(); URL.revokeObjectURL(a.href);
  };
  if (!files.length) return <><h2 className="cx-h"><b className="cx-h__i">02</b>Canvas</h2>
    <p className="cx-empty">The agent's work lands here: research, comparisons, drafts and plans it saves to workspace/projects.
      Ask it to work on a goal and watch it appear.</p></>;
  return (
    <>
      <h2 className="cx-h"><b className="cx-h__i">02</b>Canvas <span>{files.length} {files.length === 1 ? "file" : "files"}</span></h2>
      <select className="cx-select" aria-label="File" value={doc?.path ?? ""} onChange={(e) => onSelect(e.target.value)}>
        {files.map((f) => <option key={f.path} value={f.path}>{f.path}</option>)}
      </select>
      {doc && <>
        <div className="cx-canvas__bar">
          <span className="cx-ms">{new Date(doc.mtime * 1000).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}</span>
          <Button size="sm" variant="ghost" onClick={() => navigator.clipboard.writeText(doc.text).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1200); })}>
            {copied ? "Copied" : "Copy"}</Button>
          <Button size="sm" variant="ghost" onClick={download}>Download</Button>
        </div>
        <article className="cx-doc">{markdown(doc.text)}</article>
        {history.length > 1 && <details className="cx-history"><summary>{history.length} versions in {folder(doc.path)}</summary>
          <ul>{history.map((f) => <li key={f.path}><button onClick={() => onSelect(f.path)} aria-current={f.path === doc.path}>
            {f.path.split("/").pop()}</button></li>)}</ul></details>}
      </>}
    </>
  );
}

/** Enough Markdown for the agent's notes: headings, lists, tables, code blocks, bold, inline code, paragraphs. */
function markdown(src: string): ReactNode[] {
  const out: ReactNode[] = [];
  const inline = (s: string) => s.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).map((p, i) =>
    p.startsWith("**") ? <strong key={i}>{p.slice(2, -2)}</strong> : p.startsWith("`") ? <code key={i}>{p.slice(1, -1)}</code> : p);
  const lines = src.split("\n");
  for (let i = 0; i < lines.length; i++) {
    const l = lines[i];
    if (l.startsWith("```")) {
      const code: string[] = [];
      while (++i < lines.length && !lines[i].startsWith("```")) code.push(lines[i]);
      out.push(<pre key={i}>{code.join("\n")}</pre>);
    } else if (/^#{1,3} /.test(l)) {
      const n = l.indexOf(" ");
      out.push(n === 1 ? <h3 key={i}>{inline(l.slice(2))}</h3> : <h4 key={i}>{inline(l.slice(n + 1))}</h4>);
    } else if (l.trim().startsWith("|")) {
      const rows: string[][] = [];
      for (; i < lines.length && lines[i].trim().startsWith("|"); i++) {
        if (!/^\s*\|[\s:|-]+\|\s*$/.test(lines[i])) rows.push(lines[i].trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim()));
      }
      i--;
      const [head, ...body] = rows;
      out.push(<div key={i} className="cx-table"><table><thead><tr>{head.map((c, j) => <th key={j}>{inline(c)}</th>)}</tr></thead>
        <tbody>{body.map((r, k) => <tr key={k}>{r.map((c, j) => <td key={j}>{inline(c)}</td>)}</tr>)}</tbody></table></div>);
    } else if (/^\s*[-*] /.test(l)) {
      const items: string[] = [];
      for (; i < lines.length && /^\s*[-*] /.test(lines[i]); i++) items.push(lines[i].replace(/^\s*[-*] /, ""));
      i--;
      out.push(<ul key={i}>{items.map((t, j) => <li key={j}>{inline(t)}</li>)}</ul>);
    } else if (l.trim()) out.push(<p key={i}>{inline(l)}</p>);
  }
  return out;
}

// --- tools ------------------------------------------------------------------------------------------------------
function useTools() {
  const [data, setData] = useState<any>(null);
  const load = () => api("/api/mcp").then(setData, () => {});
  useEffect(() => { load(); }, []);
  return [data, load] as const;
}

function ToolsSummary({ onOpen, open }: { onOpen: () => void; open: boolean }) {
  const [data] = useTools();
  const total = (data?.builtin?.length ?? 0) + (data?.servers ?? []).reduce((n: number, s: any) => n + s.tools.length, 0);
  const off = data?.disabled?.length ?? 0;
  const down = (data?.servers ?? []).filter((s: any) => s.status === "error").length;
  return (
    <button className={`cx-chip ${open ? "on" : ""}`} aria-expanded={open} onClick={onOpen}>
      <IconTools /> {total} tools{off ? ` · ${off} off` : ""}{down ? <span className="cx-chip__bad"> · {down} down</span> : ""}</button>
  );
}

function ToolsDrawer({ onClose }: { onClose: () => void }) {
  const [data, load] = useTools();
  const [q, setQ] = useState("");
  if (!data) return null;
  const off = new Set<string>(data.disabled ?? []);
  const toggle = async (name: string, on: boolean) => {
    const next = on ? [...off].filter((n) => n !== name) : [...off, name];
    await api("/api/settings", { method: "PATCH", body: JSON.stringify({ agent: { disabled_tools: next } }) }).catch(() => {});
    load();
  };
  const areas: Record<string, any[]> = {};
  for (const t of data.builtin) (areas[t.area] ??= []).push({ name: t.name, desc: t.description, risk: t.risk });
  const match = (t: any) => !q || `${t.name} ${t.desc ?? ""}`.toLowerCase().includes(q.toLowerCase());
  const Row = ({ t }: { t: any }) => (
    <label className={`cx-tool ${off.has(t.name) ? "is-off" : ""}`}>
      <input type="checkbox" checked={!off.has(t.name)} onChange={(e) => toggle(t.name, e.target.checked)} />
      <span className="cx-switch" aria-hidden />
      <span className="cx-tool__name">{t.name.replace("__", " · ")}</span>
      {t.risk && t.risk !== "read" && <span className={`cx-risk cx-risk--${t.risk}`}>{t.risk}</span>}
    </label>
  );
  return (
    <aside className="cx-drawer cx-glass" aria-label="Tools and skills">
      <header><h2 className="cx-h">Tools <span>switch any off: it's no longer offered to the model</span></h2>
        <button className="cx-icon" aria-label="Close tools" onClick={onClose}>×</button></header>
      <input className="cx-search" placeholder="Filter tools" aria-label="Filter tools" value={q} onChange={(e) => setQ(e.target.value)} />
      {(data.servers ?? []).map((s: any) => (
        <section key={s.name} className="cx-toolgroup">
          <h3>{s.name} <Tag tone={s.status === "error" ? "err" : "ok"}>{s.status}</Tag></h3>
          {s.error && <p className="cx-err">{s.error}</p>}
          {s.tools.map((t: any) => ({ name: `${s.name}__${t.name}`, risk: t.risk })).filter(match).map((t: any) => <Row key={t.name} t={t} />)}
        </section>))}
      {Object.entries(areas).sort().map(([area, ts]) => {
        const shown = ts.filter(match);
        return shown.length ? <section key={area} className="cx-toolgroup"><h3>{area}</h3>{shown.map((t) => <Row key={t.name} t={t} />)}</section> : null;
      })}
    </aside>
  );
}

// --- HUD --------------------------------------------------------------------------------------------------------
function Hud({ open, onToggle }: { open: boolean; onToggle: () => void }) {
  const [t, setT] = useState<Tel | null>(null);
  useEffect(() => {
    const load = () => api<Tel>("/api/telemetry").then(setT, () => {});
    load();
    const id = setInterval(load, 4000);
    return () => clearInterval(id);
  }, []);
  if (!t) return <footer className="cx-hud"><span>telemetry…</span></footer>;
  // Generation time only (gen_ms): a run that waited 30 s for an approval isn't a slow model.
  const last = [...t.runs].reverse().find((r) => r.output_tokens && (r.gen_ms || r.ms));
  const tps = last ? last.output_tokens / ((last.gen_ms || last.ms) / 1000) : 0;
  const max = Math.max(1, ...t.runs.map((r) => r.ms ?? 0));
  // Context: the last prompt's size (system + tools + history + message) against the model's context window.
  const ctxUsed = [...t.runs].reverse().find((r) => r.context)?.context ?? 0;
  const ctxPct = t.ctx ? (ctxUsed / t.ctx) * 100 : 0;
  return (
    <footer className={`cx-hud ${open ? "open" : ""}`}>
      <button className="cx-hud__bar" aria-expanded={open} onClick={onToggle}>
        <Metric k="model" v={t.model.split("/").pop() ?? t.model} />
        <Metric k="speed" v={tps ? `${last?.estimated ? "~" : ""}${tps.toFixed(1)} tok/s` : "—"} />
        {ctxUsed > 0 && <Metric k="context" v={`${ctxPct.toFixed(0)}% · ${fmt(ctxUsed)} / ${fmt(t.ctx)}`} warn={ctxPct > 80} />}
        <Metric k="tokens today"v={`${fmt(t.tokens_today.in)} in · ${fmt(t.tokens_today.out)} out`} />
        <Metric k="runs" v={String(t.runs_today)} />
        {t.pc?.gpu_c != null && <Metric k="GPU" v={`${t.pc.gpu_c}°C`} warn={t.pc.gpu_c >= 85} />}
        <Metric k="RAM" v={`${t.ram.used_pct.toFixed(0)}%`} warn={t.ram.used_pct > 90} />
        <Metric k="core" v={`${t.ram.core_mb} MB`} />
        <Metric k="queue" v={String(t.queue)} />
        {t.approvals > 0 && <Metric k="approvals" v={String(t.approvals)} warn />}
      </button>
      {open && (
        <div className="cx-hud__drawer">
          <p className="cx-h">Last {t.runs.length} runs · time per run</p>
          <svg className="cx-bars" viewBox={`0 0 ${t.runs.length * 12} 60`} preserveAspectRatio="none" role="img"
            aria-label="Duration of the latest runs">
            {t.runs.map((r, i) => { const h = Math.max(2, ((r.ms ?? 0) / max) * 56);
              return <rect key={i} x={i * 12 + 2} y={60 - h} width={8} height={h} className={`ch-${r.channel}`}><title>{`${r.channel}: ${(r.ms / 1000).toFixed(1)} s, ${r.output_tokens ?? "?"} tokens`}</title></rect>; })}
          </svg>
          <p className="cx-legend">{Object.keys(CHANNEL).filter((c) => t.runs.some((r) => r.channel === c)).map((c) =>
            <span key={c} className={`ch-${c}`}>{CHANNEL[c]}</span>)}</p>
          <p className="cx-ms">Backend {t.backend} · CPU {t.cpu_pct.toFixed(0)}% · token counts marked ~ are estimated from the stream.</p>
        </div>
      )}
    </footer>
  );
}
const fmt = (n: number) => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));
const Metric = ({ k, v, warn }: { k: string; v: string; warn?: boolean }) =>
  <span className={`cx-metric ${warn ? "warn" : ""}`}><span>{k}</span>{v}</span>;

/** Settings → open the console window (or a tab, in a plain browser). */
export function openConsole() {
  if (inTauri) invoke("console_open").catch(() => {});
  else window.open(`${location.pathname}#console`, "_blank");
}

// --- icons (inline SVG, 1.6 stroke) -----------------------------------------------------------------------------
const I = ({ d, children }: { d?: string; children?: ReactNode }) => (
  <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round"
    strokeLinejoin="round" aria-hidden>{d ? <path d={d} /> : children}</svg>);
const IconExpand = () => <I d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" />;
const IconShrink = () => <I d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5" />;
const IconTheater = () => <I><rect x="3" y="5" width="18" height="14" rx="3" /><circle cx="12" cy="12" r="3.2" /></I>;
const IconTools = () => <I d="M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.5 2.5-2.4-.6-.6-2.4z" />;
const IconArrow = () => <I d="M12 19V5M5 12l7-7 7 7" />;
const IconMic = () => <I><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3" /></I>;
const IconMicOff = () => <I><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3M3 3l18 18" /></I>;
const IconStop = () => <I><rect x="6" y="6" width="12" height="12" /></I>;
const IconGear = () => <I><circle cx="12" cy="12" r="3" /><path d="M12 2v3M12 19v3M4.2 4.2l2.1 2.1M17.7 17.7l2.1 2.1M2 12h3M19 12h3M4.2 19.8l2.1-2.1M17.7 6.3l2.1-2.1" /></I>;
