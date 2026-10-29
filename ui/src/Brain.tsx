// Settings → Brain: everything happening behind the scenes, live. What's arriving (senses, signals, channels), what
// initiative decided and why, what's waiting (held back by the gate, approvals, background work, the schedule), what
// it has learned of your habits, and what it remembers. Replaces Awareness, which showed the 24 h part only.
import { useEffect, useState } from "react";
import { api } from "./api";
import { Panel, Table, Tag, type Tone } from "./ds";
import { ago, useFlowFeed } from "./Flow";

const KIND_NAMES: Record<string, string> = { pc: "At the PC", app: "App", game: "Game", place: "Phone place",
  activity: "Moving", media: "Music", call: "Discord call", sleep: "Sleep" };
const ABSENT = new Set(["none", "unknown", "away", "still"]);  // drawn as gaps: nothing going on
const kindName = (k: string) => KIND_NAMES[k] ?? (k.startsWith("friend:") ? `${k.slice(7)} (Steam)` : k);
const hhmm = (ts: number) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

// Where a flow event comes from, for the feed's filter chips.
const CATS = [["sense", "Senses"], ["signal", "Signals"], ["channel", "Messages"], ["initiative", "Initiative"],
  ["schedule", "Schedule"], ["tools", "Tools"], ["out", "Delivery"]] as const;
type Cat = typeof CATS[number][0];
function cat(e: { src: string; dst: string }): Cat {
  if (e.src.startsWith("sense:")) return "sense";
  if (e.src.startsWith("signal:")) return "signal";
  if (e.src.startsWith("ch:")) return "channel";
  if (e.src === "initiative" || e.dst === "initiative" || e.dst === "gate") return "initiative";
  if (e.src === "scheduler") return "schedule";
  if (e.dst.startsWith("out:") || e.dst === "notify" || e.dst === "call") return "out";
  return "tools";
}

/** How a round of the initiative loop ended, in words and a tone. */
const ROUND: Record<string, [string, Tone]> = { nothing: ["nothing new", "idle"], none: ["not worth saying", "idle"],
  told: ["spoke up", "ok"], doing: ["started work", "run"], cooldown: ["held: cooldown", "warn"],
  "daily max": ["held: daily max", "warn"], "daily max (work)": ["held: work cap", "warn"], gaming: ["held: gaming", "warn"],
  "quiet hours": ["held: quiet hours", "warn"], "in a conversation": ["held: talking", "warn"], paused: ["held: paused", "warn"],
  off: ["off", "err"], "do not disturb": ["held: do not disturb", "warn"], "on a phone call": ["held: on a call", "warn"] };
const round = (r: string): [string, Tone] => ROUND[r] ?? (r.startsWith("error") ? [r, "err"] : [r, "idle"]);
const OUTCOME: Record<string, Tone> = { answered: "ok", ignored: "warn", delegated: "run", none: "idle" };

export default function Brain({ name }: { name: string }) {
  const [b, setB] = useState<any>(null);
  const [err, setErr] = useState("");
  const [off, setOff] = useState<Set<Cat>>(new Set());
  const { events } = useFlowFeed();
  useEffect(() => {
    const load = () => api("/api/brain").then((d) => { setB(d); setErr(""); }, (e) => setErr(e.message));
    load();
    const t = setInterval(load, 10000);
    return () => clearInterval(t);
  }, []);
  if (err && !b) return <p className="msg"><Tag tone="err" /> Couldn't read the brain: {err}</p>;
  if (!b) return <p className="msg"><Tag tone="run" /> Loading</p>;

  const g = b.gate, open = g.state === "";
  const feed = [...events].reverse().filter((e) => !off.has(cat(e))).slice(0, 60);
  const flip = (c: Cat) => setOff((s) => { const n = new Set(s); n.has(c) ? n.delete(c) : n.add(c); return n; });
  const heldCount = (b.recent_rounds as any[]).filter((r) => round(r.result)[1] === "warn").length;

  return (
    <div className="stack brain">
      <p className="brain-gate" role="status" aria-atomic="true">
        <Tag tone={g.state === "off" ? "err" : open ? "ok" : "warn"} />
        <strong>Initiative {g.state === "off" ? "is off" : open ? "may speak up now" : `is holding back: ${g.state}`}</strong>
        {g.cooldown_left_s > 0 && <span>· next possible in {Math.ceil(g.cooldown_left_s / 60)} min</span>}
        <span>· spoke {g.spoke_today}/{g.daily_max} today · started work {g.work_today}/{g.daily_max}</span>
        <span>· checks every {g.check_every_min} min</span>
        {g.urgent && <span className="brain-gate__urgent">· something urgent is pending</span>}
      </p>

      <div className="tiles">
        {[["Signal changes, 24 h", Object.values(b.counts).reduce((s: number, n: any) => s + n, 0)],
          ["Checks since start", Object.values(b.rounds ?? {}).reduce((s: number, n: any) => s + n, 0)],
          ["Held back (last 60)", heldCount], ["Spoke up, 24 h", Object.values(b.told ?? {}).reduce((s: number, n: any) => s + n, 0)],
          ["Approvals waiting", b.approvals.length], ["Background tasks", b.tasks.filter((t: any) => t.state !== "done").length]]
          .map(([label, n]) => (
            <div key={label as string} className="tile"><span className="tile__n">{n as number}</span><span className="iw-eyebrow">{label}</span></div>))}
      </div>

      <div className="brain-cols">
        <Panel title="Arriving" index="§br.1" meta="live">
          <div className="brain-chips" role="group" aria-label="Show in the feed">
            {CATS.map(([c, label]) => (
              <button key={c} className={`cx-chip ${off.has(c) ? "" : "on"}`} aria-pressed={!off.has(c)} onClick={() => flip(c)}>{label}</button>))}
          </div>
          {feed.length ? <ol className="feed">{feed.map((e, i) => (
            <li key={`${e.ts}-${i}`} className="feed__row">
              <span className="feed__t">{hhmm(e.ts)}</span>
              <Tag tone={e.ok === false ? "err" : "ok"} />
              <span><span className="feed__src">{e.src.replace(/^(sense|signal|ch):/, "")} → {e.dst.replace(/^(out|ch):/, "")}</span> {e.what}</span>
            </li>))}</ol>
            : <p className="iw-body-sm">Nothing yet: events appear here as senses report, signals change and messages arrive.</p>}
        </Panel>

        <Panel title="Deciding" index="§br.2" meta="initiative">
          <ol className="feed">{(b.decisions as any[]).slice(0, 14).map((d, i) => {
            const kinds = String(d.trigger).split(":")[0].split(",").filter(Boolean);
            const work = String(d.said).startsWith("DO:");
            return (
              <li key={i} className="feed__row feed__row--block">
                <span className="feed__t">{hhmm(d.ts)}</span>
                <Tag tone={d.said ? (work ? "run" : OUTCOME[d.outcome] ?? "ok") : "idle"}>{d.said ? (work ? "work" : d.outcome ?? "waiting") : "skipped"}</Tag>
                <span className="feed__body">
                  <span className="brain-kinds">{kinds.map((k) => <span key={k} className="brain-kind">{k}</span>)}</span>
                  <span className="feed__what">{d.said ? String(d.said).replace(/^DO:\s*/, "") : String(d.trigger).split(": ").slice(1).join(": ")}</span>
                </span>
              </li>);
          })}</ol>
          {b.recent_rounds.length > 0 && <p className="hint-line iw-body-sm">Last checks: {(b.recent_rounds as any[]).slice(0, 12).map((r, i) => {
            const [label, tone] = round(r.result);
            return <span key={i} className="brain-round" title={`${hhmm(r.ts)}: ${r.result}`}><Tag tone={tone} />{label}</span>;
          })}</p>}
        </Panel>

        <Panel title="Waiting" index="§br.3">
          <h3 className="brain-h">Held back by the gate</h3>
          {b.held.length ? <ol className="feed">{(b.held as any[]).slice(0, 6).map((h, i) => (
            <li key={i} className="feed__row feed__row--block"><span className="feed__t">{hhmm(h.ts)}</span><Tag tone="warn">{h.why}</Tag>
              <span className="feed__what">{h.what.join("; ")}</span></li>))}</ol>
            : <p className="iw-body-sm">Nothing held back since ah-core started.</p>}
          {b.pending.length > 0 && <p className="iw-body-sm">{b.pending.length} change(s) queued for the next check:
            {" "}{(b.pending as any[]).slice(0, 6).map((p) => `${kindName(p.kind)} → ${p.value}`).join(", ")}</p>}
          <h3 className="brain-h">Approvals</h3>
          {b.approvals.length ? <ul className="why">{(b.approvals as any[]).map((a) => (
            <li key={a.id} className="why__item"><Tag tone="warn" /><span>{a.summary}</span><span className="why__kind">{a.channel}</span></li>))}</ul>
            : <p className="iw-body-sm">None waiting on you.</p>}
          <h3 className="brain-h">Background work</h3>
          {b.tasks.length ? <ul className="why">{(b.tasks as any[]).slice(0, 6).map((t) => (
            <li key={t.id} className="why__item"><Tag tone={t.state === "done" ? "ok" : "run"} />
              <span title={t.result}>{t.task}</span><span className="why__kind">{t.state}</span></li>))}</ul>
            : <p className="iw-body-sm">Nothing queued or running.</p>}
          <h3 className="brain-h">Scheduled next</h3>
          <ul className="why">{(b.schedule as any[]).slice(0, 5).map((j) => (
            <li key={j.id} className="why__item"><Tag tone="idle">next</Tag><span>{j.skill || j.prompt.slice(0, 90)}</span>
              <span className="why__kind">{j.next_run ? new Date(j.next_run * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" }) : "—"}</span></li>))}</ul>
        </Panel>
      </div>

      <Panel title="What it has learned of your habits" index="§br.4"
        meta={`a habit: the same at the same hour on ${b.habit_rule.min_seen}+ days (${Math.round(b.habit_rule.min_share * 100)}% of the time)`}>
        <Table rows={b.habits} rowKey={(h: any) => h.kind} columns={[
          { key: "kind", label: "Signal", render: (h: any) => kindName(h.kind) },
          { key: "now", label: "Now", mono: true, render: (h: any) => h.now ?? "—" },
          { key: "days", label: "Days logged", align: "num", render: (h: any) => (
            <span title={`since ${new Date(h.since * 1000).toLocaleDateString()}`}>{h.days}{h.days < b.habit_rule.min_seen ? ` of ${b.habit_rule.min_seen}` : ""}</span>) },
          { key: "changes_24h", label: "Changes, 24 h", align: "num" },
          { key: "next", label: "Usually next", render: (h: any) => h.next.length
            ? h.next.map((p: any) => `${p.value} in ${p.in_h} h (${p.when}, ${p.times}/${p.seen})`).join(" · ")
            : <span className="cell-sub">{h.days < b.habit_rule.min_seen ? "learning" : "no pattern yet"}</span> },
        ]} />
      </Panel>

      <Timeline b={b} />

      <div className="grid2">
        <Panel title="Follow-ups and goals" index="§br.6" meta={`${b.followups.length} follow-ups · ${b.goals.length} goals`}>
          <ul className="why">{(b.followups as any[]).map((f, i) => (
            <li key={i} className="why__item"><Tag tone={f.status === "due" ? "warn" : "idle"}>{f.status === "due" ? "due" : "later"}</Tag><span>{f.text}</span>
              <span className="why__kind">{f.status === "later" ? f.due : f.status}</span></li>))}
            {(b.goals as string[]).map((gl, i) => (
              <li key={`g${i}`} className="why__item"><Tag tone="run" /><span>{gl}</span><span className="why__kind">goal</span></li>))}
          </ul>
          {!b.followups.length && !b.goals.length && <p className="iw-body-sm">Nothing to follow up on, and no goals written down.</p>}
        </Panel>
        <Panel title={`How ${name} feels, and why it isn't acting more`} index="§br.7">
          {b.mood && <p className="brain-mood">“{b.mood}”</p>}
          <ul className="why">{(b.why as any[]).map((w, i) => (
            <li key={i} className="why__item"><Tag tone={w.tone} /><span>{w.text}</span>
              <span className={`why__kind ${w.expected ? "" : "why__kind--fix"}`}>{w.expected ? "expected" : "was a problem"}</span></li>))}
          </ul>
        </Panel>
      </div>
    </div>
  );
}

/** The last 24 hours, one lane per signal (moved from Awareness). */
function Timeline({ b }: { b: any }) {
  const start = b.now - 86400, pct = (ts: number) => `${Math.max(0, (ts - start) / 864)}%`;
  const lanes = [...new Set<string>(b.timeline.map((e: any) => e.kind))].map((k) => {
    const ev = b.timeline.filter((e: any) => e.kind === k);
    const values = [...new Set<string>(ev.map((e: any) => e.value).filter((v: string) => !ABSENT.has(v)))];
    return { k, segs: ev.map((e: any, i: number) => ({ ...e, end: ev[i + 1]?.ts ?? b.now, style: values.indexOf(e.value) % 4 })) };
  });
  return (
    <Panel title="The last 24 hours" index="§br.5" meta={b.since ? `log started ${new Date(b.since * 1000).toLocaleString()} · ${ago(b.since)} ago` : "no events yet"}>
      {lanes.length ? <div className="tl" role="img" aria-label={`Activity over the last 24 hours: ${lanes.map((l) => kindName(l.k)).join(", ")}`}>
        {lanes.map(({ k, segs }) => (
          <div key={k} className="tl__lane">
            <span className="tl__name">{kindName(k)}</span>
            <div className="tl__track">{segs.filter((s: any) => !ABSENT.has(s.value)).map((s: any, i: number) => (
              <span key={i} className={`tl__seg tl__seg--${s.style}`} style={{ left: pct(s.ts), width: `calc(${pct(s.end)} - ${pct(s.ts)})` }}
                title={`${s.value} · ${hhmm(Math.max(s.ts, start))}–${hhmm(s.end)}`}>{s.value}</span>))}
            </div>
          </div>))}
        <div className="tl__lane tl__axis"><span />
          <div className="tl__track">{[0, 6, 12, 18, 24].map((h) => (
            <span key={h} className="tl__tick" style={{ left: `${h / 24 * 100}%` }}>{h === 24 ? "now" : `${24 - h} h ago`}</span>))}</div>
        </div>
      </div> : <p className="iw-body-sm">Nothing logged yet.</p>}
    </Panel>
  );
}
