// The console's flow ring: the Flow view's nodes (Flow.tsx) set around the stage, with the sphere standing in for the
// "Agent (LLM)" node. The same live flow events light the rows and run dots along the wires into and out of the
// sphere. Wires are measured from the real layout (the core stays ordinary, full-size DOM: the sphere and the chat),
// and the ring only shows when the stage is wide enough for it; narrower, the stage is as before.
import { type ReactNode, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ago, BASE, BY_ID, endpoint, type Ev, flowStats, rowTone, useFlowFeed, useModules } from "./Flow";
import { D, gsap, reduced, scramble, STAGGER } from "./motion";

const LEFT = [["senses", "signals", "inputs"], ["context", "initiative", "gate"]];
const RIGHT = [["tools", "commitments", "scheduler", "notify", "builder"], ["outputs", "modules", "call", "doctor"]];
const MIN_W = 960;  // below this the ring would crowd the chat: the stage shows alone
// Each node's category (design system Node): its diamond, ports and wires take the category's colour.
const CAT: Record<string, string> = { senses: "sense", signals: "sense", inputs: "sense", context: "think", initiative: "think",
  gate: "think", doctor: "think", commitments: "recall", tools: "act", scheduler: "act", builder: "act", modules: "act",
  notify: "speak", outputs: "speak", call: "speak" };
const CAT_COLOR: Record<string, string> = { sense: "--sense", think: "--ink", recall: "--recall", act: "--data", speak: "--signal" };
const LEFT_IDS = new Set(LEFT.flat());
const FLASH_MS = 4500;
const TONE_WORD: Record<string, string> = { idle: "idle", ok: "ok", live: "live", err: "✕ fault" };  // never colour alone
/** A wire's colour: its source node's category (an endpoint like "signal:pc" belongs to the node before the colon). */
const wireColor = (src: string) => `var(${CAT_COLOR[CAT[endpoint(src, "out")?.[0] ?? src] ?? "think"]})`;
const ORDER = [...LEFT.flat(), ...RIGHT.flat()];

/** `open`: the graph unfolds out of the Core while the AI works and folds back in when it's done (hidden at rest:
 *  one idea at a time). */
export default function FlowRing({ children, open = true }: { children: ReactNode; open?: boolean }) {
  const box = useRef<HTMLDivElement>(null);
  const ports = useRef(new Map<string, HTMLElement>());
  const [wide, setWide] = useState(false);
  const [wires, setWires] = useState<{ d: string; c: string }[]>([]);
  const [dots, setDots] = useState<{ key: number; d: string; ok: boolean; c: string }[]>([]);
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

  // A signal while the graph is folded: its node shows in its slot for a few seconds (a sense, a signal, an ML
  // model's decision), so nothing the AI notices goes unseen.
  const [flash, setFlash] = useState<Record<string, number>>({});
  const { events, senses } = useFlowFeed((ev: Ev) => {
    const src = endpoint(ev.src, "out")?.[0];
    if (src && src !== "agent" && BY_ID[src]) {
      const until = Date.now() + FLASH_MS;
      setFlash((f) => ({ ...f, [src]: until }));
      setTimeout(() => setFlash((f) => (f[src] === until ? (({ [src]: _, ...rest }) => rest)(f) : f)), FLASH_MS);
    }
    const d = wide ? path(ev.src, ev.dst) : null;
    if (!d) return;
    const key = ++seq.current;
    setDots((ds) => [...ds.slice(-40), { key, d, ok: ev.ok, c: wireColor(ev.src) }]);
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
    setWires(wide ? pairs.flatMap(([s, d]) => { const p = path(s, d); return p ? [{ d: p, c: wireColor(s) }] : []; }) : []);
  }, [wide, pairs, tick]);

  // Unfold: nodes start at the Core's centre (scale 0) and spring out to their slots along curved paths (x and y on
  // different eases), their titles resolving as they land, then each wire draws. Fold: back into the Core, last first.
  const shownOnce = useRef(false);
  useLayoutEffect(() => {
    const root = box.current;
    if (!root || !wide) return;
    const nodes = [...root.querySelectorAll<HTMLElement>(".cxr-node")];
    const core = root.querySelector(".cx-sphere")?.getBoundingClientRect();
    if (!nodes.length || !core) return;
    const cx = core.left + core.width / 2, cy = core.top + core.height / 2;
    const delta = (n: HTMLElement) => { const r = n.getBoundingClientRect(); return { x: cx - (r.left + r.width / 2), y: cy - (r.top + r.height / 2) }; };
    const wiresEl = root.querySelectorAll(".cxr__wires path");
    if (reduced()) { gsap.set(nodes, { opacity: open ? 1 : 0, x: 0, y: 0, scale: 1 }); gsap.set(wiresEl, { opacity: open ? 1 : 0 }); return; }
    const t = gsap.timeline();
    if (open) {
      t.addLabel("unfold");
      nodes.forEach((n, i) => {
        const d = delta(n), at = `unfold+=${i * STAGGER.item * 0.6}`;
        t.fromTo(n, { x: d.x, scale: 0, opacity: 0 }, { x: 0, scale: 1, opacity: 1, duration: D.scene, ease: "out-expo" }, at)
          .fromTo(n, { y: d.y }, { y: 0, duration: D.scene, ease: "in-out-sine" }, at)
          .add(() => { const h = n.querySelector(".pc-node__label"); if (h) scramble(h, h.getAttribute("data-t") ?? h.textContent ?? "", 0.5); }, `${at}+=0.5`);
      });
      t.fromTo(wiresEl, { strokeDasharray: 1, strokeDashoffset: 1, opacity: 1 }, { strokeDashoffset: 0, duration: D.part, ease: "snap", stagger: 0.02 }, "unfold+=0.6");
      shownOnce.current = true;
    } else if (shownOnce.current) {
      t.to(wiresEl, { opacity: 0, duration: D.exit * 0.5, ease: "in-quint" }, 0);
      [...nodes].reverse().forEach((n, i) => {
        const d = delta(n);
        t.to(n, { x: d.x, y: d.y, scale: 0, opacity: 0, duration: D.exit, ease: "in-quint" }, i * 0.04);
      });
    } else gsap.set([...nodes, ...wiresEl], { opacity: 0 });
    return () => { t.kill(); };
  }, [open, wide]);

  const reg = (key: string) => (n: HTMLElement | null) => { if (n) ports.current.set(key, n); else ports.current.delete(key); };
  const node = (id: string) => {
    const n = BY_ID[id], s = stats[id];
    const bad = s?.last && !s.last.ok && Date.now() / 1000 - s.last.ts < 3600;
    const live = s?.last && Date.now() / 1000 - s.last.ts < 20;
    const cat = CAT[id] ?? "think", side = LEFT_IDS.has(id) ? "out" : "in";  // ports face the Core
    const port = (hot: boolean) => <i className={`pc-port pc-port--${side} ${hot ? "is-hot" : ""}`} data-type={cat} />;
    return (
      <div key={id} ref={reg(id)} data-id={id} data-cat={cat} data-state={bad ? "fault" : live ? "running" : "idle"}
        className={`cxr-node pc-node ${bad ? "is-bad" : ""} ${live ? "is-live" : ""} ${flash[id] ? "is-flash" : ""}`}
        title={`${n.hint}${s?.n ? `\n${s.n} events` : ""}${s?.last ? `\nLast: ${s.last.what} (${ago(s.last.ts)} ago)` : ""}`}>
        <div className="pc-node__head"><i className="pc-node__cat" />
          <span className="pc-node__label" data-t={n.title}>{n.title}</span>
          <span className="pc-node__id">#{String(ORDER.indexOf(id) + 1).padStart(2, "0")}</span></div>
        <div className="pc-node__body">
          {n.rows ? n.rows.map((r) => {
            const tone = rowTone(id, r, events, senses);
            return (
              <div key={r} ref={reg(`${id}/${r}`)} className="pc-node__row"
                title={id === "senses" && senses[r] ? senses[r].said : undefined}>
                {r.replace("_", " ")}<b className={`pc-node__v pc-node__v--${tone}`}>{TONE_WORD[tone] ?? tone}</b>{port(tone === "ok" || tone === "live")}</div>);
          }) : <div className="pc-node__row pc-node__row--text"><span>{s?.last ? s.last.what : n.hint}</span>{port(!!live)}</div>}
        </div>
        <div className="pc-node__progress" />
      </div>);
  };

  return (
    <div ref={box} className={`cxr ${wide ? "" : "cxr--off"} ${open ? "is-open" : "is-folded"}`}>
      {wide && <svg className="cxr__wires" aria-hidden="true">{wires.map((w, i) =>
        <path key={i} d={w.d} className="pc-wire" style={{ "--wire": w.c } as React.CSSProperties} />)}</svg>}
      {wide && dots.map((x) => <span key={x.key} className={x.ok ? "flow__dot pc-pulse" : "flow__dot flow__dot--err"}
        style={{ offsetPath: `path("${x.d}")`, "--wire": x.c } as React.CSSProperties} />)}
      {wide && LEFT.map((col, i) => <div key={`l${i}`} className="cxr__col" aria-hidden="true">{col.map(node)}</div>)}
      <div className="cxr__core">{children}</div>
      {wide && RIGHT.map((col, i) => <div key={`r${i}`} className="cxr__col" aria-hidden="true">{col.map(node)}</div>)}
    </div>
  );
}
