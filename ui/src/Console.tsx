// The console (index.html#console): the persona's sphere at the centre of the whole system, live.
// - Trace: every run on every channel, step by step: what it reasoned, each tool with its arguments and result.
// - Approvals: inline gates that pause the run: Approve, Reject, or Edit & Override (approve with edited arguments).
// - Tools: what it can use right now, built-in and MCP, each switchable on the fly (agent.disabled_tools).
// - Canvas: the work it produced (workspace/projects), apart from the conversation, with copy and download.
// - Pipeline: senses → initiative → the persona → background worker / Claude → tools → delivery, lit as work moves.
// - HUD: model, throughput, tokens, GPU, memory, queue.
// Modes: true fullscreen (the window itself, F) and theater (only the sphere, T; Esc leaves).
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { invoke } from "@tauri-apps/api/core";
import { api, inTauri, listen, sse } from "./api";
import { Button, Field, Tag } from "./ds";
import { createOrb, type AgentState, type AvatarRenderer } from "./orb";
import { applyTheme, GROUPS as SETTINGS_GROUPS, SettingsPage, SystemStatus, TABS as SETTINGS_TABS } from "./Settings";
import FlowRing from "./FlowRing";
import "./console.css";
import Shard from "./Shard";
import Intel, { TheaterIntel } from "./Intel";
import Brain from "./Brain";
import Memory from "./Memory";
import Shader from "./Shader";
import { D, Flip, gsap, quadIn, reduced, riseLines } from "./motion";
import { Briefing, type BriefStep, CaptionWords, Cursor, floodHue, PersonaSelect, Recall, RECALL_TOOLS, StateWord, Txt, useCoreMotion, useLenis, useTicker } from "./Scenes";
import Mind from "./Mind";
import { ApprovalGate, type Approval, bus, ContextGauge, Debrief, Handoff, MoodChip, MoodPanel, Telemetry, transmit, Transmissions,
  useMood, WakeSleep, type Who } from "./Presence";
import { TranscriptRun } from "./Transcript";

// t0/t1: when a step started and ended, ms after its run started (the ReasoningTrace's real timings); tReply: the
// first word of the reply
type Step = { k: "think" | "tool" | "ask" | "error"; text?: string; tool?: string; args?: string; out?: string;
  ok?: boolean; ms?: number; id?: string; summary?: string; argsObj?: any; done?: boolean; t0?: number; t1?: number };
type Run = { id: string; channel: string; persona: string; text: string; steps: Step[]; reply: string;
  status: "running" | "done" | "ended"; t0: number; ms?: number; usage?: any; tReply?: number };
type Tel = { model: string; backend: string; ctx: number; runs: any[]; tokens_today: { in: number; out: number }; runs_today: number;
  pc: any; ram: { used_pct: number; core_mb: number }; cpu_pct: number; queue: number; approvals: number };

const STAGES = [["senses", "Senses"], ["initiative", "Initiative"], ["agent", "Persona"], ["worker", "Worker"],
  ["claude", "Claude"], ["tools", "Tools"], ["out", "Delivery"]] as const;
const CHANNEL: Record<string, string> = { voice: "Voice", text: "Console", telegram: "Telegram", background: "Background",
  discord: "Discord", discord_voice: "Discord voice", webhook: "Webhook" };
const MAX_RUNS = 30;

export default function Console() {
  const [runs, setRuns] = useState<Run[]>([]);
  const runsRef = useRef<Run[]>([]);
  runsRef.current = runs;
  const mood = useMood(), mode = mood.effective;
  const [badges, setBadges] = useState<Record<string, number>>({});
  // WakeSleep: the boot after the models load (and the power-down while they're unloaded); Handoff: a persona switch
  const [wake, setWake] = useState(false);
  const [hand, setHand] = useState<{ from: Who; to: Who; items: string[] } | null>(null);
  const personas = useRef<Record<string, Who>>({});
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [pulse, setPulse] = useState<Record<string, number>>({});
  const [handoff, setHandoff] = useState("");
  const [theater, setTheater] = useState(false);
  const [fs, setFs] = useState(false);
  const [panel, setPanel] = useState<"" | "tools" | "hud">("");
  // One view at a time, as tabs. On Auto the tab follows what the agent is doing (a tool running: Intel; the board
  // changing: Canvas; a background run: Stream; a conversation or an approval: the stage) and returns to the stage
  // when things go quiet. Clicking a tab pins it; Auto (A) lets it follow again. Both remembered per viewer.
  const [view, setViewState] = useState<View>(() => { try { return (localStorage.getItem("console.view") as View) || "stage"; } catch { return "stage"; } });
  const [auto, setAutoState] = useState(() => { try { return localStorage.getItem("console.auto") !== "off"; } catch { return true; } });
  const [why, setWhy] = useState("");
  const switched = useRef(0);
  // Transitions: four quadrants cover the view and a crosshair draws through the centre, the views swap behind them,
  // and they retract to the corners. One at a time: a switch asked for mid-transition is ignored.
  const trq = useRef<HTMLDivElement>(null), moving = useRef(false), viewRef = useRef(view);
  viewRef.current = view;
  const setView = (v: View, reason = "") => {
    const commit = () => {
      setViewState(v); setWhy(reason); switched.current = Date.now();
      setBadges((b) => (b[v] ? { ...b, [v]: 0 } : b));  // seeing the view reads its transmissions
      try { localStorage.setItem("console.view", v); } catch { /* private window */ }
    };
    const el = trq.current;
    if (moving.current) return;
    if (!el || reduced() || v === viewRef.current) { commit(); return; }
    moving.current = true;
    const q = el.querySelectorAll(".pc-trq"), x = el.querySelectorAll(".pc-trx, .pc-try");
    const OUT = ["0 0", "100% 0", "0 100%", "100% 100%"], IN = ["100% 100%", "0 100%", "100% 0", "0 0"];
    gsap.timeline({ onComplete: () => { moving.current = false; } })
      .set(q, { transformOrigin: (i: number) => OUT[i] }).to(q, { scale: 1, duration: 0.45, ease: "snap", stagger: 0.05 })
      .fromTo(x, { scale: 0 }, { scale: 1, duration: 0.4, ease: "snap" }, 0.12)
      .add(commit, 0.55)
      .set(q, { transformOrigin: (i: number) => IN[i] }, 0.6).to(q, { scale: 0, duration: 0.5, ease: "snap", stagger: 0.05 }, 0.65)
      .to(x, { scale: 0, duration: 0.3, ease: "in-quint" }, 0.75);
  };
  const setAuto = (on: boolean) => { setAutoState(on); try { localStorage.setItem("console.auto", on ? "" : "off"); } catch { /* */ } };
  // Settings live in this window too: a settings page replaces the console view in the main area (null: a view).
  const savedTab = () => { try { return localStorage.getItem("settings.tab") ?? "Chat"; } catch { return "Chat"; } };
  const [settingsTab, setSettingsTab] = useState<string | null>(() => location.hash.startsWith("#settings") ? savedTab() : null);
  const [query, setQuery] = useState("");
  const openTab = (id: string) => {
    setSettingsTab(id); setQuery("");
    try { localStorage.setItem("settings.tab", id); } catch { /* */ }
  };
  const pin = (v: View) => { setAuto(false); setSettingsTab(null); setQuery(""); setView(v); };
  // The rail collapses to a slim strip of view keys ([ or the top-left button); remembered per viewer.
  const [rail, setRailState] = useState(() => { try { return localStorage.getItem("console.rail") !== "collapsed"; } catch { return true; } });
  const setRail = (open: boolean) => { setRailState(open); try { localStorage.setItem("console.rail", open ? "" : "collapsed"); } catch { /* */ } };
  const railRef = useRef(() => {});
  railRef.current = () => setRail(!rail);
  const [health, setHealth] = useState<any>(null);
  useEffect(() => {  // the rail's telemetry, and the shell's "Open settings" (tray, avatar) landing in this window
    const poll = () => api("/health").then(setHealth, () => setHealth(null));
    poll();
    const t = setInterval(poll, 5000);
    const open = (e: Event) => openTab((e as CustomEvent).detail || savedTab());
    addEventListener("ah-open-settings", open);
    return () => { clearInterval(t); removeEventListener("ah-open-settings", open); };
  }, []);
  useEffect(() => { if (health?.persona) setPersona(health.persona); }, [health?.persona?.id, health?.persona?.color]);
  // The boot: when the models finish loading (at start, after a reload, or a swap), the senses check in and it greets.
  const booting = useRef(false);
  useEffect(() => {
    const llm = health?.llm;
    if (!llm) return;
    if (!String(llm).startsWith("loaded")) booting.current = true;
    else if (booting.current) { booting.current = false; setWake(true); }
  }, [health?.llm]);
  const seen = useRef({ board: 0, intel: 0, any: 0 });  // when each kind of activity last happened
  const [models, setModels] = useState("");  // "unloaded" while a heavy game has the GPU (or by hand)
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
    api("/health").then((h) => { if (h.persona) setPersona(h.persona); setVoice(h.voice_state ?? null); setModels(h.llm === "unloaded" ? "unloaded" : ""); }, () => {});
    api("/api/settings").then((c) => { setUser(c.general?.user_name ?? ""); applyTheme(c.ui?.theme); }, () => {});
    api("/api/personas").then((r) => { for (const p of r.personas ?? []) personas.current[p.id] = { id: p.id, name: p.name, color: p.color }; }, () => {});
    const syncApprovals = () => api<Approval[]>("/api/approvals").then(setApprovals, () => {});
    syncApprovals();
    const t = setInterval(syncApprovals, 5000);  // decided elsewhere (Telegram, voice): drop them here too
    const stop = new AbortController();
    listen((ev) => {
      bus(ev);  // components follow the bus too (ContextGauge, Handoff…)
      // Transmissions: what arrives from outside, a background report, a fault: a band that folds into its view
      if (ev.type === "run" && ev.phase === "start" && ["telegram", "discord", "webhook"].includes(ev.channel))
        transmit({ node: "stream", label: `INBOUND // ${(CHANNEL[ev.channel] ?? ev.channel).toUpperCase()}`, text: ev.text ?? "", token: "var(--signal)" });
      else if (ev.type === "error")
        transmit({ node: "intel", label: `FAULT // ${String(ev.component ?? "system").toUpperCase()}`, text: ev.message ?? "", token: "var(--fault)" });
      if (ev.type === "run") onRun(ev);
      else if (ev.type === "flow") onFlow(ev);
      else if (ev.type === "persona") setPersona((p) => {
        const to = personas.current[ev.id] ?? { id: ev.id, name: ev.name, color: p.color };
        if (p.id && p.id !== ev.id)  // a switch: the old persona hands over to the new one, with what it carries
          setHand({ from: { id: p.id, name: p.name, color: p.color }, to: { ...to, name: ev.name }, items: [
            `CONTEXT · ${runsRef.current.length} RUNS`, "MEMORY · SHARED",
            ...(runsRef.current.length ? [`TASK · ${runsRef.current[runsRef.current.length - 1].text.slice(0, 28).toUpperCase()}`] : [])] });
        return { ...p, id: ev.id, name: ev.name, color: to.color };
      });
      else if (ev.type === "voice_state") setVoice(ev.state);
      else if (ev.type === "voice_event") {
        if (ev.event === "emotion") setEmotion((e) => ({ name: ev.name, n: e.n + 1 }));
        else if (ev.event === "caption") setVoiceCaption(ev.text ?? "");
      }
      else if (ev.type === "models") setModels(ev.state === "unloaded" ? "unloaded" : ev.state === "loading" ? "loading" : "")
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
    seen.current.any = Date.now();
    // senses and signals only: a tool's activity belongs to its Briefing on the stage
    if (/^(sense|signal):|initiative/.test(s)) seen.current.intel = Date.now();
    if (ev.dst === "board") seen.current.board = Date.now();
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
            : { ...r, steps: [...r.steps, { k: "think", text: ev.text, t0: Date.now() - r.t0 }] };
        });
        return;
      case "text_delta":
        level.current = Math.min(1, level.current + 0.18);
        patchRun(id, (r) => ({ ...r, reply: r.reply + ev.text, tReply: r.tReply ?? Date.now() - r.t0,
          steps: r.steps.map((s) => (s.k === "think" && !s.done ? { ...s, done: true, t1: Date.now() - r.t0 } : s)) }));
        return;
      case "retract":
        patchRun(id, (r) => ({ ...r, reply: r.reply.endsWith(ev.text) ? r.reply.slice(0, -ev.text.length) : r.reply }));
        return;
      case "tool_started":
        light(ev.tool === "ask_claude" ? "claude" : "tools", ev.tool);
        patchRun(id, (r) => ({ ...r, steps: [...r.steps.map((s) => (s.k === "think" && !s.done ? { ...s, done: true, t1: Date.now() - r.t0 } : s)),
          { k: "tool", tool: ev.tool, args: ev.args_preview, t0: Date.now() - r.t0 }] }));
        return;
      case "tool_completed":
        patchRun(id, (r) => {
          const i = r.steps.map((s) => s.k === "tool" && s.tool === ev.tool && !s.done).lastIndexOf(true);
          const steps = [...r.steps];
          if (i >= 0) steps[i] = { ...steps[i], done: true, ok: ev.ok, ms: ev.ms, out: ev.out, t1: Date.now() - r.t0 };
          return { ...r, steps };
        });
        if (/^(workspace|files)__/.test(String(ev.tool)) || ev.tool === "task_done") setCanvasTick((n) => n + 1);
        return;
      case "approval_request":
        setApprovals((as) => [...as.filter((a) => a.id !== ev.id), { id: ev.id, summary: ev.summary, tool: ev.tool,
          channel: ev.channel, args: ev.args, risk: ev.risk, doing: ev.doing }]);
        patchRun(id, (r) => ({ ...r, steps: [...r.steps, { k: "ask", id: ev.id, tool: ev.tool, summary: ev.summary, argsObj: ev.args }] }));
        return;
      case "error":
        patchRun(id, (r) => ({ ...r, steps: [...r.steps, { k: "error", text: ev.message ?? "failed" }] }));
        return;
      case "done": case "end":
        {
          const r = runsRef.current.find((x) => x.id === id);  // its report folds into the Stream
          if (r && r.channel === "background" && r.reply.trim() && !/^\(Watch job/.test(r.text))
            transmit({ node: "stream", label: "REPORT // BACKGROUND", text: r.reply.replace(/\[\[\w+\]\]\s*/g, "").replace(/\s+/g, " "), token: "var(--data)" });
        }
        patchRun(id, (r) => ({ ...r, status: ev.phase === "done" ? "done" : "ended", ms: ev.usage?.ms ?? Date.now() - r.t0,
          usage: ev.usage, steps: r.steps.map((s) => ({ ...s, done: true, t1: s.t1 ?? Date.now() - r.t0 })) }));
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
  // The last conversation stays on screen until the next one: what you asked and what it answered (a background
  // run's report isn't a conversation). Voice replies arrive as runs too.
  const lastTalk = [...runs].reverse().find((r) => r.channel !== "background" && r.reply);
  const caption = active ? (active.reply.slice(-140) || lastThought(active)) : voice === "speaking" ? voiceCaption
    : lastTalk ? lastTalk.reply.replace(/\s+/g, " ").slice(-200) : "";

  // --- scenes: a tool in use takes the stage as a Briefing (a memory search as the Recall timeline) --------------
  // The latest tool call of a running run; held 3.5 s after it's done so you can see where the answer came from.
  const [toolScene, setToolScene] = useState<BriefStep | null>(null);
  const sceneTimer = useRef(0);
  useEffect(() => {
    const r = [...runs].reverse().find((x) => x.steps.some((s) => s.k === "tool") || JOB.test(x.text ?? ""));
    if (!r) return;
    let idx = r.steps.map((s) => s.k).lastIndexOf("tool"), s: any = r.steps[idx];
    // A scheduled job firing (a reminder) is its own Briefing, its telling tool (notify, call_user) a node beside it;
    // a job that does real work (a weather check, a search) shows that tool's Briefing instead.
    const job = JOB.test(r.text ?? "") && (idx < 0 || TELLS.test(s.tool ?? ""));
    if (job) {
      idx = r.steps.length;
      s = { tool: "reminder", args: JSON.stringify({ task: (r.text ?? "").replace(JOB, ""), at: new Date(r.t0).toTimeString().slice(0, 5) }),
        out: r.reply, ok: true, done: r.status !== "running", ms: r.ms };
    }
    const key = job ? `${r.id}:job` : `${r.id}:${idx}`;
    if (r.status !== "running" && toolScene?.key !== key) return;  // an old run's tool: not news
    // the run's earlier tool calls ride along as a chain of nodes beside the Briefing
    const chain = r.steps.slice(0, idx).flatMap((x, i) => x.k === "tool"
      ? [{ key: `${r.id}:${i}`, tool: x.tool ?? "", args: x.args, out: x.out, ok: x.ok, done: x.done, ms: x.ms }] : []);
    setToolScene((prev) => prev && prev.key === key && prev.done === s.done && prev.out === s.out && prev.chain?.length === chain.length ? prev
      : { key, tool: s.tool ?? "", args: s.args, out: s.out, ok: s.ok, done: s.done, ms: s.ms, chain });
    clearTimeout(sceneTimer.current);
    if (s.done) sceneTimer.current = window.setTimeout(() => setToolScene(null), BRIEF_HOLD_MS);
  }, [runs]);
  // dev only: play a scene by hand (window.__pcScene({ tool, args, out, done })) to tune the choreography
  if (import.meta.env.DEV) (window as any).__pcScene = (s: Partial<BriefStep> | null) =>
    setToolScene(s ? { key: String(Date.now()), tool: "weather_forecast", ...s } as BriefStep : null);
  const recallScene = toolScene && RECALL_TOOLS.test(toolScene.tool) ? toolScene : null;
  const briefScene = toolScene && !recallScene ? toolScene : null;
  const working = !!active && (state === "thinking" || state === "working");

  // The Core flies (Flip) to a corner while a scene holds the stage, and back when it ends.
  const core = useRef<HTMLDivElement>(null);
  const pip = !!toolScene && view === "stage" && !settingsTab;
  const flip = useRef<ReturnType<typeof Flip.getState> | null>(null);
  const wasPip = useRef(pip);
  if (wasPip.current !== pip && core.current) flip.current = Flip.getState(core.current);
  useLayoutEffect(() => {
    if (wasPip.current === pip) return;
    wasPip.current = pip;
    if (flip.current && !reduced()) Flip.from(flip.current, { duration: D.scene, ease: "in-out-sine", absolute: false });
    flip.current = null;
  }, [pip]);
  useCoreMotion(core, state, level);

  const streamRef = useRef<HTMLElement>(null);
  useLenis(streamRef, view === "stream" && !settingsTab);
  // The chrome's hairlines draw across the window once, on arrival.
  useLayoutEffect(() => {
    if (reduced()) return;
    const t = gsap.timeline();
    t.fromTo(".cx .pc-hair", { scaleX: 0 }, { scaleX: 1, transformOrigin: "0 50%", duration: D.hero, ease: "snap", stagger: 0.15 });
    return () => { t.kill(); };
  }, []);

  // A settings page expands from the centre as four quarters; a view is revealed by the cover (setView), its title
  // rising and its content settling after. (The title moves whole: splitting React-managed text broke updates.)
  const mainRef = useRef<HTMLElement>(null);
  const firstView = useRef(true), lastSettings = useRef(settingsTab);
  useLayoutEffect(() => {
    if (firstView.current) { firstView.current = false; return; }
    const main = mainRef.current, scene = main?.firstElementChild as HTMLElement | null;
    if (!main || !scene || reduced()) return;
    const t = gsap.timeline();
    if (lastSettings.current !== settingsTab || settingsTab) quadIn(scene, t, 0, D.part);
    else {
      const h = main.querySelector("h2");
      if (h) t.from(h, { yPercent: 70, opacity: 0, duration: 0.8, ease: "out-expo" }, 0.05);
      t.from([...scene.children].slice(0, 6), { y: 18, opacity: 0, duration: 0.5, stagger: 0.035, ease: "out-expo" }, 0.12);
    }
    lastSettings.current = settingsTab;
    return () => { t.progress(1).kill(); scene.style.clipPath = ""; };
  }, [view, settingsTab]);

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
      else if (e.key === "a" || e.key === "A") setAutoState((on) => { try { localStorage.setItem("console.auto", on ? "off" : ""); } catch { /* */ } return !on; });
      else if (e.key === "u" || e.key === "U") unloadRef.current();
      else if (e.key === "[") railRef.current();
      else if (KEY_VIEW[e.key.toLowerCase()]) pinRef.current(KEY_VIEW[e.key.toLowerCase()]);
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
  const pinRef = useRef(pin);
  pinRef.current = pin;
  const unloadRef = useRef(() => {});
  unloadRef.current = () => { setModels(models ? "loading" : "unloaded"); control(models ? "reload" : "unload"); };

  // Auto: every second, which view shows what's happening. A switch holds for DWELL_MS (an approval at once),
  // and after QUIET_MS with nothing going on it goes back to the stage.
  useEffect(() => {
    if (!auto || settingsTab) return;  // never pulled away from a settings page you're on
    const t = setInterval(() => {
      const now = Date.now(), s = seen.current;
      const tool = active?.steps.find((x) => x.k === "tool" && !x.done);
      const [want, reason]: [View, string] = approvals.length ? ["stage", "approval waiting"]
        // a tool running plays its Briefing on the stage (it used to switch to Intel, so the Briefing never showed)
        : tool ? ["stage", `running ${String(tool.tool).split("__").pop()}`]
        : toolScene ? ["stage", `result of ${toolScene.tool.split("__").pop()}`]  // its Briefing still holding
        : now - s.board < 8000 ? ["canvas", "board changed"]
        : active ? (active.channel === "background" ? ["stream", "background work"] : ["stage", `${CHANNEL[active.channel] ?? active.channel} conversation`])
        : now - s.intel < 6000 ? ["intel", "senses and signals"]
        : now - Math.max(s.any, switched.current) > QUIET_MS ? ["stage", ""] : [view, why];
      if (want !== view && (approvals.length || now - switched.current > DWELL_MS)) setView(want, reason);
    }, 1000);
    return () => clearInterval(t);
  }, [auto, view, why, active, approvals.length, settingsTab, toolScene]);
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
      <div className={`cx cx--theater iw-root ${briefScene ? "has-brief" : ""}`} onDoubleClick={() => setTheater(false)} style={{ "--persona": persona.color } as React.CSSProperties}>
        <Shader state={state} tint={persona.color} level={level} />
        <header className="pc-th__top">
          <i className="pc-hair pc-hair--bottom" aria-hidden="true" />
          <span className="iw-eyebrow">Augmented Human</span>
          <span className="cx-brand__name" style={{ color: "var(--persona)" }}>{persona.name}</span>
          <span className="pc-th__mode iw-mono">Theater</span>
          <Clock />
        </header>
        <TheaterIntel tools={runs.slice(-6).flatMap((r) => r.steps.filter((s) => s.k === "tool").map((s, i) => ({
          key: `${r.id}-${i}`, tool: s.tool ?? "", args: s.args, done: s.done, ok: s.ok, ms: s.ms, bg: r.channel === "background" })))
          .filter((t) => !t.done || runs.find((r) => t.key.startsWith(r.id))!.t0 > Date.now() - 120000).slice(-6)}
          jobs={runs.filter((r) => r.channel === "background" && (r.status === "running" || r.t0 > Date.now() - 300000)).slice(-4).map((r) => ({
            key: r.id, text: r.text, status: r.status,
            step: r.status === "running" ? String([...r.steps].reverse().find((s) => s.k === "tool")?.tool ?? "thinking").split("__").pop()!.replaceAll("_", " ") : "done" }))} />
        <div ref={core} className="cx-core pc-th__core">
          {sphere}
          <StateWord className="cx-core__state iw-eyebrow" text={(STATE_WORD[state] ?? state).toUpperCase()} />
        </div>
        <p className="pc-th__say" aria-live="polite">
          <CaptionWords text={caption || (STATE_WORD[state] ? `${STATE_WORD[state].toLowerCase()}…` : "")}
            live={state === "speaking" || (!!active && !!active.reply)} /></p>
        <Briefing step={briefScene} />
        <div className="cx-theater__bar">
          <Button size="sm" variant="ghost" kbd="Esc" onClick={() => setTheater(false)}>Leave theater</Button>
          <Button size="sm" variant="ghost" kbd="F" onClick={toggleFs}>{fs ? "Exit fullscreen" : "Fullscreen"}</Button>
        </div>
      </div>
    );
  }

  return (
    <div className={`cx iw-root cx--tab-${settingsTab ? "settings" : view} ${rail ? "" : "cx--rail-collapsed"} cx--mood-${mode}`} style={{ "--persona": persona.color } as React.CSSProperties}>
      <header className="cx-top">
        <i className="pc-hair pc-hair--bottom" aria-hidden="true" />
        <div className="cx-brand">
          <button className="cx-icon cx-rail-toggle" aria-controls="pc-rail" aria-expanded={rail} onClick={() => setRail(!rail)}
            aria-label={rail ? "Collapse the side panel ([)" : "Expand the side panel ([)"} title={rail ? "Collapse the side panel ([)" : "Expand the side panel ([)"}>
            <IconRail open={rail} /></button>
          <span className="iw-eyebrow">Augmented Human</span>
          <span className="cx-brand__name" style={{ color: "var(--persona)" }}>{persona.name}</span>
        </div>
        <span aria-hidden="true" />
        <div className="cx-top__actions">
          <span className={`iw-tag ${models === "unloaded" ? "iw-tag--idle" : active ? "iw-tag--run" : "iw-tag--ok"}`}>
            {models === "unloaded" ? "Models unloaded" : active ? STATE_WORD[state] ?? "Live" : "Session live"}</span>
          <MoodChip mood={mood} />
          <ToolsSummary onOpen={() => setPanel(panel === "tools" ? "" : "tools")} open={panel === "tools"} />
          <Button size="sm" variant={models === "unloaded" ? "danger" : "ghost"} kbd="U" disabled={models === "loading"}
            title={models === "unloaded" ? "The language model and speech recognition are unloaded. Reload them (U)"
              : "Unload the language model and speech recognition to free the GPU for a game (U)"}
            onClick={() => unloadRef.current()}>{models === "unloaded" ? "Reload" : models === "loading" ? "Loading" : "Unload"}</Button>
          <button className={`cx-icon ${voice === "muted" ? "on" : ""}`} aria-pressed={voice === "muted"}
            aria-label={voice === "muted" ? "Unmute (M)" : "Mute (M)"} title={voice === "muted" ? "Unmute (M)" : "Mute (M)"}
            onClick={() => control(voice === "muted" ? "unmute" : "mute")}>{voice === "muted" ? <IconMicOff /> : <IconMic />}</button>
          <button className="cx-icon" aria-label="Stop speaking (X)" title="Stop speaking (X)" onClick={() => control("stop")}><IconStop /></button>
          <button className="cx-icon" aria-label="Theater mode (T)" title="Theater mode (T)" onClick={() => setTheater(true)}><IconTheater /></button>
          <button className="cx-icon" aria-label={fs ? "Exit fullscreen (F)" : "Fullscreen (F)"} title={fs ? "Exit fullscreen (F)" : "Fullscreen (F)"}
            onClick={toggleFs}>{fs ? <IconShrink /> : <IconExpand />}</button>
          <Clock />
        </div>
      </header>

      <aside className="pc-rail" id="pc-rail">
        <nav className="pc-rail__nav" aria-label="Console and settings">
          <div className="pc-rail__group">
            <div className="pc-rail__h">
              <span className="iw-eyebrow">Console</span>
              <button className={`pc-rail__auto ${auto ? "on" : ""}`} aria-pressed={auto} onClick={() => setAuto(!auto)}
                title={auto ? "Auto: the view follows what the agent is doing. Pick a view to pin it (A)" : "Pinned. Let the view follow the action again (A)"}>
                <i aria-hidden="true" />{auto ? "Auto" : "Pinned"}</button>
            </div>
            {VIEWS.map(([v, label, key]) => (
              <button key={v} className={`pc-rail__item ${!settingsTab && view === v ? "on" : ""}`} data-node={v}
                aria-current={!settingsTab && view === v ? "page" : undefined} onClick={() => pin(v)} title={`${label} (${key})`}>
                <span className="pc-rail__label">{v === "stage" ? persona.name : label}</span>
                {badges[v] ? <span className="pc-rail__badge" aria-label={`${badges[v]} new`}>{badges[v]}</span>
                  : <span className="pc-rail__n iw-mono">{v === "stream" ? runs.length || "" : v === "stage" && approvals.length ? `${approvals.length}!` : ""}</span>}
                <span className="pc-kbd" aria-hidden="true">{key}</span>
              </button>))}
            {auto && why && !settingsTab && <p className="pc-rail__why iw-mono" aria-live="polite">→ {why}</p>}
            {/* collapsed, the settings pages fold into one button (the last one you had open) */}
            <button className={`pc-rail__item pc-rail__settings ${settingsTab ? "on" : ""}`} onClick={() => openTab(savedTab())}
              title="Settings" aria-label="Settings"><span className="pc-rail__label">Settings</span><span className="pc-kbd" aria-hidden="true">⚙</span></button>
          </div>
          <div className="pc-rail__search">
            <Field prefix="/" value={query} placeholder="Find a setting" aria-label="Find a setting"
              onChange={(e) => { setQuery(e.target.value); if (!settingsTab) setSettingsTab(savedTab()); }}
              onKeyDown={(e) => e.key === "Escape" && setQuery("")} />
          </div>
          {SETTINGS_GROUPS.map((g) => (
            <div key={g} className="pc-rail__group">
              <div className="pc-rail__h"><span className="iw-eyebrow">{g}</span></div>
              {SETTINGS_TABS.filter((t) => t.group === g).map((t) => (
                <button key={t.id} className={`pc-rail__item ${!query && settingsTab === t.id ? "on" : ""}`}
                  aria-current={!query && settingsTab === t.id ? "page" : undefined} onClick={() => openTab(t.id)}>
                  <span className="pc-rail__label">{t.title}</span>
                </button>))}
            </div>))}
        </nav>
        <div className="pc-rail__status"><SystemStatus health={health} /></div>
      </aside>

      <footer className="pc-cap" aria-live="polite">
        <i className="pc-hair pc-hair--top" aria-hidden="true" />
        <span className="iw-eyebrow" style={{ color: "var(--persona)" }}>{persona.name}</span>
        <span className={`pc-cap__say ${caption ? "pc-voice" : "pc-voice--sm"}`}>
          <CaptionWords text={caption || (STATE_WORD[state] ? `${STATE_WORD[state].toLowerCase()}…` : "")}
            live={state === "speaking" || (!!active && !!active.reply)} /></span>
        <span className="pc-cap__keys iw-mono"><span className="pc-kbd">M</span> mute <span className="pc-kbd">X</span> stop <span className="pc-kbd">T</span> theater</span>
      </footer>

      <main ref={mainRef} className={`cx-main cx-main--one ${settingsTab ? "cx-main--settings" : ""}`}>
        {settingsTab && <SettingsPage key={settingsTab} tab={settingsTab} query={query} onOpen={openTab} />}
        {!settingsTab && <>
        {view === "stream" && <section ref={streamRef} className="cx-stream cx-glass" aria-label="Activity stream"><div>
          <h2 className="cx-h"><b className="cx-h__i">01</b>Stream <span>{runs.length ? `${runs.length} runs` : "waiting"}</span></h2>
          <Stream runs={runs} approvals={approvals} persona={persona.name} />
        </div></section>}

        {view === "intel" && <div className="cx-main--intel"><Intel visual={<>
          {sphere}
          {active && (state === "thinking" || state === "working") && <Shard compact kind={state === "working" ? "work" : "think"} label={liveStep(active)} />}
          <Composer onSend={send} />
        </>} /></div>}

        {view === "stage" && <section className={`cx-stage ${pip ? "cx-stage--scene" : ""}`} aria-label={persona.name}>
          <Shader state={state} tint={persona.color} level={level} />
          <FlowRing open={working && !pip}>
            <div ref={core} className={`cx-core ${pip ? "is-pip" : ""}`}>
              {sphere}
              <StateWord className="cx-core__state iw-eyebrow" text={(STATE_WORD[state] ?? state).toUpperCase()} />
            </div>
            {!pip && (!active ? (lastTalk ? <LastReply run={lastTalk} who={persona.name} key={lastTalk.id} /> : <Hello user={user} key={persona.id} />)
              : working && <p className="cx-now__live iw-mono" aria-live="polite">{liveStep(active)}</p>)}
            {!pip && <Composer onSend={send} />}
          </FlowRing>
          <Briefing step={briefScene} />
          <Recall step={recallScene} say={recallScene ? runs.find((r) => recallScene.key.startsWith(r.id))?.reply : undefined} />
          {models === "unloaded" ? <WakeSleep key="sleep" phase="sleep" checks={[]} greeting="" glyph={persona.name[0] ?? "·"} why={health?.unloaded_for || ""} />
            : wake && <WakeSleep key="wake" phase="wake" glyph={persona.name[0] ?? "·"} onDone={() => setWake(false)}
              greeting={`${user ? `${user}, ` : ""}I'm back.`}
              checks={[{ name: "Model", ok: true, detail: String(health?.model ?? "loaded").slice(0, 28) },
                { name: "Voice", ok: !!voice && voice !== "error", detail: voice ?? "off" },
                ...Object.entries((health?.senses ?? {}) as Record<string, any>).slice(0, 5).map(([n, s]) => ({ name: n, ok: !!s.ok, detail: String(s.said ?? "").slice(0, 40) }))]} />}
          {hand && <Handoff key={`${hand.from.id}>${hand.to.id}`} from={hand.from} to={hand.to} items={hand.items} onDone={() => setHand(null)} />}
        </section>}
        {view === "personas" && <section className="cx-personas" aria-label="Personas">
          <PersonaSelect active={persona.id} onChose={async (p, at) => {
            floodHue(p.color, at);
            await api(`/api/personas/${p.id}/activate`, { method: "POST" }).catch(() => {});
            setPersona({ id: p.id, name: p.name, color: p.color });
          }} />
        </section>}

        {view === "canvas" && <section className="cx-canvas cx-glass" aria-label="Canvas">
          <Canvas tick={canvasTick} selected={selected} onSelect={setSelected} />
        </section>}
        {view === "mind" && <section className="cx-mind" aria-label="Mind">
          <div className="cx-mind__readouts">
            <ContextGauge />
            <div className="cx-mind__row"><MoodPanel name={persona.name} glyph={persona.name[0] ?? "·"} mood={mood} /><Telemetry /></div>
          </div>
          <Mind live={active ? liveStep(active) : ""} thinking={active ? <Trace run={active} /> : null} />
        </section>}
        {view === "debrief" && <section className="cx-debrief" aria-label="Debrief"><Debrief key={runs.length > 0 ? runs[0].id : "d"} /></section>}
        {view === "memory" && <section className="cx-memory" aria-label="Memory"><Memory /></section>}
        {view === "brain" && <section className="cx-brain" aria-label="Brain"><Brain name={persona.name} /></section>}
        </>}
        {approvals[0] && <ApprovalGate key={approvals[0].id} a={approvals[0]} more={approvals.length - 1} onDecide={decide}
          persona={persona.name} channelName={CHANNEL[approvals[0].channel] ?? approvals[0].channel} />}
        <div ref={trq} className="pc-trq-wrap" aria-hidden="true">
          <i className="pc-trq pc-trq--1" /><i className="pc-trq pc-trq--2" /><i className="pc-trq pc-trq--3" /><i className="pc-trq pc-trq--4" />
          <i className="pc-trx" /><i className="pc-try" /></div>
      </main>
      <Transmissions quiet={mode === "quiet"} onLand={(node) => setBadges((b) => (node === viewRef.current && !settingsTab ? b : { ...b, [node]: (b[node] ?? 0) + 1 }))} />

      <Hud open={panel === "hud"} busy={working} onToggle={() => setPanel(panel === "hud" ? "" : "hud")} />
      {panel === "tools" && <ToolsDrawer onClose={() => setPanel("")} />}
      <Cursor on={!settingsTab} />
    </div>
  );
}

type View = "stage" | "stream" | "intel" | "canvas" | "mind" | "memory" | "brain" | "debrief" | "personas";
const VIEWS: [View, string, string][] = [["stage", "Stage", "1"], ["stream", "Stream", "2"], ["intel", "Intel", "3"], ["canvas", "Canvas", "4"], ["mind", "Mind", "5"], ["memory", "Memory", "6"], ["brain", "Brain", "7"], ["debrief", "Debrief", "8"], ["personas", "Personas", "P"]];
const KEY_VIEW: Record<string, View> = { "1": "stage", "2": "stream", "3": "intel", "4": "canvas", "5": "mind", "6": "memory", "7": "brain", "8": "debrief", s: "stream", i: "intel", c: "canvas", h: "stage", g: "memory", b: "brain", d: "debrief", p: "personas" };

/** The last exchange, kept under the Core until the next one: your words (sans, small) and its answer in its own
 *  voice (serif), its lines rising in once. Long answers scroll in place. */
function LastReply({ run, who }: { run: Run; who: string }) {
  const el = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const say = el.current?.querySelector(".cx-last__say");
    if (!say || reduced()) return;
    const t = gsap.timeline();
    const split = riseLines(say, t, 0.1, { duration: D.scene });
    t.from(el.current!.querySelector(".cx-last__ask"), { opacity: 0, y: 8, duration: D.part, ease: "out-expo" }, 0);
    return () => { t.kill(); split.revert(); };
  }, []);
  const when = new Date(run.t0).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return (
    <div ref={el} className="cx-last" aria-label="Last conversation">
      <p className="cx-last__ask"><span className="iw-eyebrow">You · {CHANNEL[run.channel] ?? run.channel} · {when}</span>
        <span className="cx-last__q">{run.text}</span></p>
      <span className="iw-eyebrow cx-last__who">{who}</span>
      <Txt as="p" className="cx-last__say" text={run.reply.replace(/\[\[\w+\]\]\s*/g, "").trim()} />
    </div>
  );
}

/** The greeting, in the persona's voice: its lines rise out of their masks. */
function Hello({ user }: { user: string }) {
  const el = useRef<HTMLHeadingElement>(null);
  useLayoutEffect(() => {
    if (!el.current) return;
    const t = gsap.timeline({ delay: 0.2 });
    const splits = [...el.current.querySelectorAll(".pc-txt, .cx-hello, .cx-hello__sub")].map((x, i) => riseLines(x, t, i * 0.15, { duration: D.scene }));
    if (reduced()) t.progress(1);
    return () => { t.kill(); splits.forEach((s) => s.revert()); };
  }, [user]);
  return <div ref={el as any} className="cx-hello-wrap"><Txt as="h1" className="cx-hello" text={`Hey${user ? ` ${user}` : ""}`} />
    <Txt as="p" className="cx-hello__sub" text="How can I assist you?" /></div>;
}
const JOB = /^\(Scheduled job, due now\.\)\s*/;  // how jobs.py frames a job that fired
const TELLS = /^(notify|send_to_me|speak|call_user)$/;  // jobs.TELLS: the tools that reach the user
const BRIEF_HOLD_MS = 7000;  // a finished tool's Briefing stays this long, so you can read where the answer came from
const DWELL_MS = 4000;  // an auto switch holds this long before the next (an approval cuts in at once)
const QUIET_MS = 20000;  // nothing happening this long: back to the stage

const STATE_WORD: Record<string, string> = { idle: "Idle", thinking: "Thinking", working: "Working", speaking: "Talking",
  approval: "Waiting for your approval", listening: "Listening", muted: "Muted", error: "Error", discord: "In a Discord call",
  away: "You're away", gaming: "You're gaming", quiet: "Quiet hours" };
const lastThought = (r: Run) => [...r.steps].reverse().find((s) => s.k === "think")?.text?.slice(-140) ?? "";
/** What the shard decodes: the tool running now, else the latest thought, else that the reply is being written. */
const liveStep = (r: Run) => {
  const s = [...r.steps].reverse().find((x) => !x.done);
  if (s?.k === "tool") return `Running ${s.tool ?? "a tool"}${s.args ? ` · ${s.args.slice(0, 60)}` : ""}`;
  // The last whole sentence of the reasoning: it streams token by token, and a label changing every token would
  // restart the decoding all the time.
  const thought = [...r.steps].reverse().find((x) => x.k === "think")?.text?.replace(/\s+/g, " ") ?? "";
  const sentence = (thought.match(/[^.!?]+[.!?]/g) ?? []).pop()?.trim();
  return sentence ? sentence.slice(0, 120) : r.reply ? "Composing the reply" : thought ? "Thinking it through" : "Reading the request";
};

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
      <div className="cx-core__body">
        <span className="pc-core__heart" aria-hidden="true" />
        <canvas ref={canvas} aria-label={`${STATE_WORD[state] ?? state}`} role="img" />
        <Reticle state={state} />
      </div>
    </div>
  );
}

/** The Core's rings (the design system's Core): a dotted tick ring that turns, a hairline ring, the persona's arc,
 *  a blue dashed arc that appears while it thinks, ripples that leave on each syllable, and orbit dots. The orb is
 *  its heart. State classes follow the Core's vocabulary: listen, think, act (a tool: blue), speak. */
const RING_STATE: Record<string, string> = { listening: "listen", thinking: "think", working: "act", speaking: "speak" };
function Reticle({ state }: { state: AgentState }) {
  return (
    <svg className={`cx-reticle pc-rings is-${RING_STATE[state] ?? "idle"}`} viewBox="0 0 280 280" aria-hidden="true">
      <g className="cx-ret__ticks"><circle cx="140" cy="140" r="136" strokeDasharray="1 7.5" strokeWidth="6" /></g>
      <circle className="pc-rings__ring" cx="140" cy="140" r="118" />
      <circle className="pc-rings__arc" cx="140" cy="140" r="104" />
      <circle className="pc-rings__arc2" cx="140" cy="140" r="90" />
      {[0, 1, 2].map((i) => <circle key={i} className="cx-ret__ripple" cx="140" cy="140" r="110" />)}
      <g className="cx-ret__orbit"><circle cx="140" cy="36" r="3" /><circle cx="244" cy="140" r="2" /></g>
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
/** Every run as a transcript (you in sans, the persona in serif, the system in mono), each with its reasoning trace. */
function Stream({ runs, approvals, persona }: { runs: Run[]; approvals: Approval[]; persona: string }) {
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => { end.current?.scrollIntoView({ block: "end", behavior: "smooth" }); }, [runs.length]);
  if (!runs.length) return <p className="cx-empty">Every turn from voice, Telegram, background work and this console shows up here, step by step.</p>;
  return (
    <div className="cx-runs">
      {runs.map((r) => (
        <TranscriptRun key={r.id} r={r} persona={persona} channelName={CHANNEL[r.channel] ?? r.channel}>
          {r.steps.filter((s) => s.k === "ask").map((s) => {
            const a = approvals.find((x) => x.id === s.id);
            return <div key={s.id} className="pc-msg pc-msg--system"><span className="pc-msg__text">{a ? "WAITING FOR YOUR APPROVAL" : "DECIDED"} · {s.summary}</span></div>;
          })}
          {r.steps.filter((s) => s.k === "error").map((s, i) => <div key={`e${i}`} className="pc-msg pc-msg--system"><span className="pc-msg__text" style={{ color: "var(--fault)" }}>FAULT · {s.text}</span></div>)}
        </TranscriptRun>))}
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
        <button className="cx-send" type="submit" aria-label="Send" disabled={!text.trim() || busy} data-cursor="Send">
          {busy ? "Sending" : "Send"}<span className="pc-kbd" aria-hidden="true">↵</span></button>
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
function Hud({ open, busy, onToggle }: { open: boolean; busy: boolean; onToggle: () => void }) {
  const [t, setT] = useState<Tel | null>(null);
  const track = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const load = () => api<Tel>("/api/telemetry").then(setT, () => {});
    load();
    const id = setInterval(load, 4000);
    return () => clearInterval(id);
  }, []);
  useTicker(track, busy, !!t);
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
      {/* the telemetry ticker: marches along the edge, three times faster while the AI thinks; click for the runs */}
      <button className="cx-hud__bar pc-ticker" aria-expanded={open} onClick={onToggle}
        aria-label={`Telemetry: ${t.model.split("/").pop()}, ${tps ? tps.toFixed(1) + " tokens per second" : "no speed yet"}, ${t.runs_today} runs today. Show the latest runs`}>
        <span ref={track} className="pc-ticker__track" aria-hidden="true">{[0, 1].map((copy) => <span key={copy} className="pc-ticker__set">
          <Metric k="model" v={t.model.split("/").pop() ?? t.model} />
          <Metric k="speed" v={tps ? `${last?.estimated ? "~" : ""}${tps.toFixed(1)} tok/s` : "—"} />
          {ctxUsed > 0 && <Metric k="context" v={`${ctxPct.toFixed(0)}% · ${fmt(ctxUsed)} / ${fmt(t.ctx)}`} warn={ctxPct > 80} />}
          <Metric k="tokens today" v={`${fmt(t.tokens_today.in)} in · ${fmt(t.tokens_today.out)} out`} />
          <Metric k="runs" v={String(t.runs_today)} />
          {t.pc?.gpu_c != null && <Metric k="GPU" v={`${t.pc.gpu_c}°C`} warn={t.pc.gpu_c >= 85} />}
          <Metric k="RAM" v={`${t.ram.used_pct.toFixed(0)}%`} warn={t.ram.used_pct > 90} />
          <Metric k="core" v={`${t.ram.core_mb} MB`} />
          <Metric k="queue" v={String(t.queue)} />
          {t.approvals > 0 && <Metric k="approvals" v={String(t.approvals)} warn />}
          <span className="pc-ticker__sep">//</span>
        </span>)}</span>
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
const IconRail = ({ open }: { open: boolean }) => <I><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M9 4v16" />
  <path d={open ? "M15.5 10 13.5 12l2 2" : "M13.5 10l2 2-2 2"} /></I>;
const IconTheater = () => <I><rect x="3" y="5" width="18" height="14" rx="3" /><circle cx="12" cy="12" r="3.2" /></I>;
const IconTools = () => <I d="M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.5 2.5-2.4-.6-.6-2.4z" />;
const IconArrow = () => <I d="M12 19V5M5 12l7-7 7 7" />;
const IconMic = () => <I><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3" /></I>;
const IconMicOff = () => <I><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3M3 3l18 18" /></I>;
const IconStop = () => <I><rect x="6" y="6" width="12" height="12" /></I>;
const IconGear = () => <I><circle cx="12" cy="12" r="3" /><path d="M12 2v3M12 19v3M4.2 4.2l2.1 2.1M17.7 17.7l2.1 2.1M2 12h3M19 12h3M4.2 19.8l2.1-2.1M17.7 6.3l2.1-2.1" /></I>;
