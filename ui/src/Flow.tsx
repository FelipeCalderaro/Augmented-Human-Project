// Settings → Flow: the system as nodes and wires (after ComfyUI), with information travelling between them live.
// Each part reports when something moves to another part (src/ah/flow.py); a dot runs along that wire, the node
// shows what it last did, and a failure turns it red. Click a node for its recent traffic.
import { useEffect, useMemo, useRef, useState } from "react";
// Pan: drag the background. Zoom: wheel (around the cursor), the +/− buttons, or the + − keys. Fit: 0, the Fit
// button, or a double-click on the background.
import { api, listen } from "./api";
import { Panel, Tag } from "./ds";

export type Ev = { src: string; dst: string; what: string; ok: boolean; ts: number };
export type Node = { id: string; title: string; x: number; y: number; w: number; rows?: string[]; hint: string };

const W = 1460, H = 790, HEAD = 28, ROW = 21;
export const SENSES = ["phone", "agenda", "new_events", "mail", "travel", "weather", "pc", "friends", "wishlist", "money", "anime"];
export const SIGNALS = ["pc", "app", "game", "place", "activity", "media", "call", "sleep"];
export const CHANNELS = ["voice", "text", "telegram", "discord", "discord_voice", "background", "webhook"];
export const OUTS = ["voice", "text", "telegram", "userbot", "discord", "discord_voice", "background", "call"];

export const NODES: Node[] = [
  { id: "senses", title: "Senses", x: 20, y: 20, w: 200, rows: SENSES, hint: "Slower senses, each on its own clock" },
  { id: "signals", title: "Signals", x: 20, y: 310, w: 200, rows: SIGNALS, hint: "What changed: PC, app, game, phone…" },
  { id: "inputs", title: "You, talking", x: 20, y: 520, w: 200, rows: CHANNELS, hint: "Turns from each channel" },
  { id: "context", title: "Now note", x: 320, y: 70, w: 200, hint: "What's going on, in every prompt" },
  { id: "initiative", title: "Initiative", x: 320, y: 320, w: 200, hint: "Decides what's worth bringing up" },
  { id: "gate", title: "Held back", x: 320, y: 460, w: 200, hint: "Cooldown, quiet hours, gaming…" },
  { id: "agent", title: "Agent (LLM)", x: 610, y: 200, w: 230, hint: "Every turn and decision" },
  { id: "commitments", title: "Commitments", x: 610, y: 420, w: 230, hint: "Promises caught as you say them" },
  { id: "scheduler", title: "Scheduler", x: 610, y: 560, w: 230, hint: "Jobs and watches when due" },
  { id: "tools", title: "Tools", x: 930, y: 60, w: 220, hint: "Every tool call" },
  { id: "notify", title: "Notify", x: 930, y: 300, w: 220, hint: "Picks where to reach you" },
  { id: "call", title: "Phone call", x: 930, y: 470, w: 220, hint: "Telegram calls, both ways" },
  { id: "doctor", title: "Doctor", x: 930, y: 620, w: 220, hint: "Notices what's broken" },
  { id: "outputs", title: "Reaching you", x: 1230, y: 160, w: 210, rows: OUTS, hint: "Replies and messages, by channel" },
  // Plug-in modules: MCP servers, the ones it built itself included. Rows come live from /api/mcp (useModules).
  { id: "builder", title: "Builder", x: 1230, y: 470, w: 210, hint: "Builds new capabilities in a sandbox, when you approve" },
  { id: "modules", title: "Modules", x: 1230, y: 590, w: 210, rows: [], hint: "Plug-in modules (MCP), its own builds included" },
];
export const BY_ID = Object.fromEntries(NODES.map((n) => [n.id, n]));
// The designed wiring, drawn even when idle; flows on other pairs add their own wire.
export const BASE: [string, string][] = [
  ...SENSES.map((s) => [`sense:${s}`, "context"] as [string, string]),
  ...SIGNALS.map((s) => [`signal:${s}`, "initiative"] as [string, string]),
  ...CHANNELS.map((c) => [`ch:${c}`, "agent"] as [string, string]),
  ...OUTS.filter((o) => o !== "userbot").map((o) => ["agent", `out:${o}`] as [string, string]),
  ...["voice", "telegram", "userbot", "discord", "call"].map((o) => ["notify", `out:${o}`] as [string, string]),
  ["context", "agent"], ["initiative", "agent"], ["initiative", "gate"], ["initiative", "notify"], ["initiative", "call"],
  ["agent", "tools"], ["agent", "commitments"], ["tools", "scheduler"], ["tools", "call"], ["scheduler", "ch:background"],
  ["call", "ch:voice"], ["doctor", "notify"], ["webhook", "ch:webhook"], ["agent", "builder"],
];

/** A flow endpoint → [node id, row name] ("" for the node's single port). Shared with the console's flow ring. */
export function endpoint(id: string, side: "out" | "in"): [string, string] | null {
  const [kind, name] = id.includes(":") ? id.split(":") as [string, string] : [id, ""];
  if (kind === "sense") return ["senses", SENSES.includes(name) ? name : SENSES[0]];
  if (kind === "signal") return ["signals", SIGNALS.includes(name) ? name : SIGNALS[0]];
  if (kind === "out") return ["outputs", OUTS.includes(name) ? name : OUTS[0]];
  if (kind === "mod") return ["modules", name];
  if (kind === "ch") return side === "out" ? ["inputs", name] : ["agent", ""];  // a turn arrives at the agent
  if (id === "webhook") return ["inputs", "webhook"];
  return BY_ID[id] ? [id, ""] : null;
}
/** A flow endpoint → [node, row] (row = the port's index, -1 for the node's single port). */
function where(id: string, side: "out" | "in"): [Node, number] | null {
  const e = endpoint(id, side);
  if (!e) return null;
  const n = BY_ID[e[0]];
  return [n, n.rows && e[1] ? Math.max(0, n.rows.indexOf(e[1])) : -1];
}

/** The live flow: recent events and each sense's last report, kept current from the bus; `onFlow` sees each one. */
export function useFlowFeed(onFlow?: (ev: Ev) => void) {
  const [events, setEvents] = useState<Ev[]>([]);
  const [senses, setSenses] = useState<Record<string, any>>({});
  const cb = useRef(onFlow);
  cb.current = onFlow;
  useEffect(() => {
    api("/api/flow").then((r) => { setEvents(r.recent); setSenses(r.senses ?? {}); }, () => {});
    const stop = new AbortController();
    listen((ev) => {
      if (ev.type !== "flow") return;
      setEvents((es) => [...es.slice(-299), ev]);
      if (ev.src.startsWith("sense:")) setSenses((s) => ({ ...s, [ev.src.slice(6)]: { ok: ev.ok, said: ev.what, at: ev.ts } }));
      cb.current?.(ev);
    }, stop.signal);
    return () => stop.abort();
  }, []);
  return { events, senses };
}

/** The plug-in modules (MCP servers) as the Modules node's rows, refreshed when one is plugged in. The rows live on
 * the shared node so ports and heights see them. ponytail: a module-level mutation; props if a third view needs it. */
export function useModules() {
  const [mods, setMods] = useState<{ name: string; status: string }[]>([]);
  useEffect(() => {
    const load = () => api("/api/mcp").then((r) => {
      const list = (r.servers ?? []).filter((s: any) => s.status !== "disabled");
      BY_ID.modules.rows = list.map((s: any) => s.name);
      setMods(list);
    }, () => {});
    load();
    const stop = new AbortController();
    listen((ev) => { if (ev.type === "mcp" || (ev.type === "flow" && ev.src === "builder" && String(ev.dst).startsWith("mod:"))) load(); },
      stop.signal);
    return () => stop.abort();
  }, []);
  return mods;
}

/** Per node: its latest event and how much went through it in 10 min. */
export function flowStats(events: Ev[]) {
  const nodeOf = (id: string) => endpoint(id, "out")?.[0] ?? id;
  const out: Record<string, { last?: Ev; n: number }> = {};
  const now = Date.now() / 1000;
  for (const e of events) for (const id of new Set([nodeOf(e.src), e.dst.startsWith("ch:") ? "agent" : nodeOf(e.dst)])) {
    const s = (out[id] ??= { n: 0 });
    s.last = e;
    if (now - e.ts < 600) s.n++;
  }
  return out;
}

/** A row's light: idle, ok, live (in the last 30 s) or err. */
export function rowTone(node: string, r: string, events: Ev[], senses: Record<string, any>) {
  if (node === "senses") { const s = senses[r]; return !s ? "idle" : s.ok ? "ok" : "err"; }
  const prefix = node === "signals" ? "signal:" : node === "inputs" ? "ch:" : node === "modules" ? "mod:" : "out:";
  const e = [...events].reverse().find((x) => x.src === prefix + r || x.dst === prefix + r);
  return !e ? "idle" : !e.ok ? "err" : Date.now() / 1000 - e.ts < 30 ? "live" : "ok";
}
export const height = (n: Node) => HEAD + (n.rows ? n.rows.length * ROW : 2 * ROW) + 8;
export { W as FLOW_W, H as FLOW_H };
const port = (n: Node, row: number, side: "out" | "in") =>
  [side === "out" ? n.x + n.w : n.x, n.y + HEAD + (row >= 0 ? row * ROW + ROW / 2 : ROW)] as const;

export function wire(src: string, dst: string): string | null {
  const a = where(src, "out"), b = where(dst, "in");
  if (!a || !b || (a[0] === b[0] && a[1] === b[1])) return null;
  const [x1, y1] = port(a[0], a[1], "out"), [x2, y2] = port(b[0], b[1], "in");
  const k = Math.max(60, Math.abs(x2 - x1) / 2);
  return `M ${x1} ${y1} C ${x1 + k} ${y1}, ${x2 - k} ${y2}, ${x2} ${y2}`;
}
export const ago = (ts: number) => { const s = Math.round(Date.now() / 1000 - ts); return s < 60 ? `${s} s` : s < 3600 ? `${Math.round(s / 60)} min` : `${Math.round(s / 3600)} h`; };

/** The pannable, zoomable canvas both diagrams use (Flow, the model map): drag the background, wheel or + − to zoom,
 * 0 or a double-click to fit, arrows to move. `nodeSel` marks what stays clickable instead of starting a drag. */
export function usePanZoom(W: number, H: number, nodeSel: string) {
  const [view, setView] = useState({ k: 1, x: 0, y: 0 });  // zoom and pan of the canvas
  const box = useRef<HTMLDivElement>(null);
  const drag = useRef<{ px: number; py: number; x: number; y: number } | null>(null);
  const fit = () => {
    const el = box.current;
    if (!el) return;
    const k = Math.min(el.clientWidth / W, el.clientHeight / H, 1.5);
    setView({ k, x: (el.clientWidth - W * k) / 2, y: (el.clientHeight - H * k) / 2 });
  };
  /** Zoom by `f` keeping the point (cx, cy) of the box still: under the cursor, or the middle. */
  const zoom = (f: number, cx?: number, cy?: number) => setView((v) => {
    const el = box.current!, k = Math.min(3, Math.max(0.25, v.k * f));
    const px = cx ?? el.clientWidth / 2, py = cy ?? el.clientHeight / 2;
    return { k, x: px - (px - v.x) * (k / v.k), y: py - (py - v.y) * (k / v.k) };
  });
  const pan = (dx: number, dy: number) => setView((v) => ({ ...v, x: v.x + dx, y: v.y + dy }));
  useEffect(() => {  // the wheel needs a non-passive listener to stop the page scrolling while zooming
    const el = box.current;
    if (!el) return;
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      const r = el.getBoundingClientRect();
      zoom(Math.exp(-e.deltaY * 0.0015), e.clientX - r.left, e.clientY - r.top);
    };
    el.addEventListener("wheel", wheel, { passive: false });
    fit();
    const ro = new ResizeObserver(() => fit());  // the window or pane resized: fit again
    ro.observe(el);
    return () => { el.removeEventListener("wheel", wheel); ro.disconnect(); };
  }, []);
  const bind = {
    ref: box, tabIndex: 0,
    onPointerDown: (e: React.PointerEvent) => {
      if ((e.target as HTMLElement).closest(`${nodeSel}, .flow__tools`)) return;  // nodes and buttons stay clickable
      drag.current = { px: e.clientX, py: e.clientY, x: view.x, y: view.y };
      (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    },
    onPointerMove: (e: React.PointerEvent) => { const d = drag.current; if (d) setView((v) => ({ ...v, x: d.x + e.clientX - d.px, y: d.y + e.clientY - d.py })); },
    onPointerUp: () => { drag.current = null; }, onPointerCancel: () => { drag.current = null; },
    onDoubleClick: (e: React.MouseEvent) => { if (!(e.target as HTMLElement).closest(nodeSel)) fit(); },
    onKeyDown: (e: React.KeyboardEvent) => {
      const step = 60, keys: Record<string, () => void> = {
        "+": () => zoom(1.2), "=": () => zoom(1.2), "-": () => zoom(1 / 1.2), "0": fit,
        ArrowLeft: () => pan(step, 0), ArrowRight: () => pan(-step, 0), ArrowUp: () => pan(0, step), ArrowDown: () => pan(0, -step) };
      if (keys[e.key]) { e.preventDefault(); keys[e.key](); }
    },
  };
  const tools = (
    <div className="flow__tools" role="toolbar" aria-label="Zoom">
      <button type="button" onClick={() => zoom(1.2)} aria-label="Zoom in">+</button>
      <button type="button" onClick={() => zoom(1 / 1.2)} aria-label="Zoom out">−</button>
      <button type="button" onClick={fit} aria-label="Fit to view">Fit</button>
      <button type="button" onClick={() => { const el = box.current!; setView({ k: 1, x: (el.clientWidth - W) / 2, y: 0 }); }}
        aria-label="Actual size">100%</button>
      <span className="flow__zoom" aria-live="polite">{Math.round(view.k * 100)}%</span>
    </div>);
  const canvasStyle = { width: W, height: H, transform: `translate(${view.x}px, ${view.y}px) scale(${view.k})` };
  return { bind, tools, canvasStyle };
}

export default function Flow() {
  const modules = useModules();
  const [dots, setDots] = useState<{ key: number; d: string; ok: boolean }[]>([]);
  const [pick, setPick] = useState<string>("agent");
  const seq = useRef(0);
  const { bind, tools, canvasStyle } = usePanZoom(W, H, ".fnode");
  const { events, senses } = useFlowFeed((ev) => {
    const d = wire(ev.src, ev.dst);
    if (!d) return;
    const key = ++seq.current;
    setDots((ds) => [...ds.slice(-40), { key, d, ok: ev.ok }]);
    setTimeout(() => setDots((ds) => ds.filter((x) => x.key !== key)), 1200);
  });

  const wires = useMemo(() => {
    const pairs = new Map(BASE.map(([s, d]) => [`${s}>${d}`, [s, d]]));
    for (const e of events) pairs.set(`${e.src}>${e.dst}`, [e.src, e.dst]);
    for (const m of modules) pairs.set(`tools>mod:${m.name}`, ["tools", `mod:${m.name}`]);  // each module, wired
    return [...pairs.values()].map(([s, d]) => wire(s, d)).filter(Boolean) as string[];
  }, [events, modules]);

  // Per node: its latest event, how much went through it lately, and whether the last thing failed.
  const nodeOf = (id: string) => endpoint(id, "out")?.[0] ?? id;
  const stats = useMemo(() => flowStats(events), [events]);
  const picked = events.filter((e) => nodeOf(e.src) === pick || nodeOf(e.dst) === pick || (pick === "agent" && e.dst.startsWith("ch:"))).slice(-30).reverse();

  return (
    <div className="stack">
      <p className="iw-body-sm">Each dot is something moving between two parts right now. A node shows the last thing it did and how
        much went through it in 10 min; red means its last step failed. Click a node for its traffic.</p>
      <div className="flow" {...bind} aria-label="Flow graph: drag to pan, wheel or + and − to zoom, 0 to fit, arrows to move">
        {tools}
        <div className="flow__canvas" style={canvasStyle}>
          <svg className="flow__wires" width={W} height={H} aria-hidden="true">
            {wires.map((d, i) => <path key={i} d={d} className="flow__wire" />)}
          </svg>
          {dots.map((x) => (  // CSS offset-path: starts when it appears (SVG animateMotion runs on the page's clock)
            <span key={x.key} className={x.ok ? "flow__dot" : "flow__dot flow__dot--err"} style={{ offsetPath: `path("${x.d}")` }} />))}
          {NODES.map((n) => {
            const s = stats[n.id];
            const bad = s?.last && !s.last.ok && Date.now() / 1000 - s.last.ts < 3600;
            return (
              <button key={n.id} className={`fnode ${pick === n.id ? "fnode--on" : ""} ${bad ? "fnode--err" : ""}`}
                style={{ left: n.x, top: n.y, width: n.w, height: height(n) }} onClick={() => setPick(n.id)}
                title={n.hint} aria-label={`${n.title}: ${s?.last?.what ?? "no activity yet"}`}>
                <span className="fnode__head"><span>{n.title}</span>{s?.n ? <span className="fnode__n">{s.n}</span> : null}</span>
                {n.rows ? n.rows.map((r) => (
                  <span key={r} className="fnode__row"><span className={`fnode__led fnode__led--${rowTone(n.id, r, events, senses)}`} />
                    <span className="fnode__k">{r.replace("_", " ")}</span>
                    {n.id === "senses" && senses[r] && <span className="fnode__v">{senses[r].said}</span>}</span>))
                  : <span className="fnode__body">{s?.last ? <>{s.last.what}<span className="fnode__ago"> · {ago(s.last.ts)}</span></> : <i>{n.hint}</i>}</span>}
              </button>);
          })}
        </div>
      </div>
      <Panel title={BY_ID[pick]?.title ?? pick} index="§flow" meta={`${picked.length} recent`}>
        {picked.length ? <ul className="flow-log">{picked.map((e, i) => (
          <li key={i}><Tag tone={e.ok ? "ok" : "err"} /> <span className="iw-mono flow-log__t">{new Date(e.ts * 1000).toLocaleTimeString()}</span>
            <span className="iw-mono flow-log__p">{e.src} → {e.dst}</span> <span>{e.what}</span></li>))}</ul>
          : <p className="iw-body-sm">Nothing yet. Talk to it, or wait for the next sense refresh.</p>}
      </Panel>
    </div>
  );
}
