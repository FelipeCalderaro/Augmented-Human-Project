// The console's flow ring: the Flow view's nodes (Flow.tsx) set around the stage, with the sphere standing in for the
// "Agent (LLM)" node. The same live flow events light the rows and run dots along the wires into and out of the
// sphere. Wires are measured from the real layout (the core stays ordinary, full-size DOM: the sphere and the chat),
// and the ring only shows when the stage is wide enough for it; narrower, the stage is as before.
import { type ReactNode, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ago, BASE, BY_ID, endpoint, type Ev, flowStats, rowTone, useFlowFeed, useModules } from "./Flow";

const LEFT = [["senses", "signals", "inputs"], ["context", "initiative", "gate"]];
const RIGHT = [["tools", "commitments", "scheduler", "notify", "builder"], ["outputs", "modules", "call", "doctor"]];
const MIN_W = 960;  // below this the ring would crowd the chat: the stage shows alone

export default function FlowRing({ children }: { children: ReactNode }) {
  const box = useRef<HTMLDivElement>(null);
  const ports = useRef(new Map<string, HTMLElement>());
  const [wide, setWide] = useState(false);
  const [wires, setWires] = useState<string[]>([]);
  const [dots, setDots] = useState<{ key: number; d: string; ok: boolean }[]>([]);
  const [tick, setTick] = useState(0);
  const seq = useRef(0);

  /** An endpoint's element: its row if it has one, else its node; the agent is the sphere. */
  const el = (id: string, side: "out" | "in") => {
    const e = endpoint(id, side);
    if (!e) return null;
    if (e[0] === "agent") return box.current?.querySelector<HTMLElement>(".cx-sphere") ?? null;
    return ports.current.get(`${e[0]}/${e[1]}`) ?? ports.current.get(e[0]) ?? null;
  };
  /** A wire between two endpoints as they sit now: from the facing edges, into the sphere's rim. */
  const path = (src: string, dst: string): string | null => {
    const a = el(src, "out"), b = el(dst, "in"), root = box.current;
    if (!a || !b || a === b || !root) return null;
    const o = root.getBoundingClientRect(), ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
    const mid = (r: DOMRect) => [r.left + r.width / 2 - o.left, r.top + r.height / 2 - o.top];
    const [ax, ay] = mid(ra), [bx, by] = mid(rb);
    const edge = (r: DOMRect, c: number[], toward: number[], round: boolean) => {
      if (round) {  // the sphere: the outer ring's equator, on the side the other end is (ring r=95 of 200)
        return [c[0] + (toward[0] < c[0] ? -1 : 1) * r.width * 0.475, c[1]];
      }
      return [toward[0] > c[0] ? c[0] + r.width / 2 : c[0] - r.width / 2, c[1]];
    };
    const [x1, y1] = edge(ra, [ax, ay], [bx, by], a.classList.contains("cx-sphere"));
    const [x2, y2] = edge(rb, [bx, by], [ax, ay], b.classList.contains("cx-sphere"));
    const k = Math.max(40, Math.abs(x2 - x1) / 2) * (x2 >= x1 ? 1 : -1);
    return `M ${x1} ${y1} C ${x1 + k} ${y1}, ${x2 - k} ${y2}, ${x2} ${y2}`;
  };

  const { events, senses } = useFlowFeed((ev: Ev) => {
    const d = wide ? path(ev.src, ev.dst) : null;
    if (!d) return;
    const key = ++seq.current;
    setDots((ds) => [...ds.slice(-40), { key, d, ok: ev.ok }]);
    setTimeout(() => setDots((ds) => ds.filter((x) => x.key !== key)), 1200);
  });
  const stats = useMemo(() => flowStats(events), [events]);
  const modules = useModules();  // a module plugged in: a new row and wire, no reload
  const pairs = useMemo(() => {
    const m = new Map(BASE.map(([s, d]) => [`${s}>${d}`, [s, d] as [string, string]]));
    for (const e of events) m.set(`${e.src}>${e.dst}`, [e.src, e.dst]);
    for (const x of modules) m.set(`tools>mod:${x.name}`, ["tools", `mod:${x.name}`]);
    return [...m.values()];
  }, [events, modules]);

  useEffect(() => {  // the stage resizes (panels shown or hidden, the window) and the core grows (a trace, a gate)
    const stage = box.current?.parentElement;  // the stage, not the ring: off, the ring has no box of its own
    if (!stage) return;
    const ro = new ResizeObserver(() => { setWide(stage.clientWidth >= MIN_W); setTick((t) => t + 1); });
    ro.observe(stage);
    const t = setInterval(() => setTick((n) => n + 1), 2000);  // ponytail: a slow re-measure; observe the core if it lags
    return () => { ro.disconnect(); clearInterval(t); };
  }, []);
  useLayoutEffect(() => {
    setWires(wide ? pairs.map(([s, d]) => path(s, d)).filter(Boolean) as string[] : []);
  }, [wide, pairs, tick]);

  const reg = (key: string) => (n: HTMLElement | null) => { if (n) ports.current.set(key, n); else ports.current.delete(key); };
  const node = (id: string) => {
    const n = BY_ID[id], s = stats[id];
    const bad = s?.last && !s.last.ok && Date.now() / 1000 - s.last.ts < 3600;
    const live = s?.last && Date.now() / 1000 - s.last.ts < 20;
    return (
      <div key={id} ref={reg(id)} className={`cxr-node ${bad ? "is-bad" : ""} ${live ? "is-live" : ""}`}
        title={`${n.hint}${s?.last ? `\nLast: ${s.last.what} (${ago(s.last.ts)} ago)` : ""}`}>
        <div className="cxr-node__head"><span>{n.title}</span>{s?.n ? <b>{s.n}</b> : null}</div>
        {n.rows ? n.rows.map((r) => (
          <div key={r} ref={reg(`${id}/${r}`)} className="cxr-node__row"
            title={id === "senses" && senses[r] ? senses[r].said : undefined}>
            <span className={`fnode__led fnode__led--${rowTone(id, r, events, senses)}`} />{r.replace("_", " ")}</div>))
          : <div className="cxr-node__body">{s?.last ? s.last.what : n.hint}</div>}
      </div>);
  };

  return (
    <div ref={box} className={`cxr ${wide ? "" : "cxr--off"}`}>
      {wide && <svg className="cxr__wires" aria-hidden="true">{wires.map((d, i) => <path key={i} d={d} className="flow__wire" />)}</svg>}
      {wide && dots.map((x) => <span key={x.key} className={x.ok ? "flow__dot" : "flow__dot flow__dot--err"} style={{ offsetPath: `path("${x.d}")` }} />)}
      {wide && LEFT.map((col, i) => <div key={`l${i}`} className="cxr__col" aria-hidden="true">{col.map(node)}</div>)}
      <div className="cxr__core">{children}</div>
      {wide && RIGHT.map((col, i) => <div key={`r${i}`} className="cxr__col" aria-hidden="true">{col.map(node)}</div>)}
    </div>
  );
}
