// Console → Brain: everything happening behind the scenes, live. What's arriving (senses, signals, channels), what
// initiative decided and why, what's waiting (held back by the gate, approvals, background work, the schedule), what
// it has learned of your habits, and what it remembers. Replaces Awareness, which showed the 24 h part only.
import { useEffect, useState } from "react";
import { api } from "./api";
import { Meter, Panel, Table, Tag, type Tone } from "./ds";
import { Gauge, Heatmap, Sparkline } from "./charts";
import { ago, useFlowFeed } from "./Flow";
import Shard from "./Shard";

const KIND_NAMES: Record<string, string> = { pc: "At the PC", app: "App", game: "Game", place: "Phone place",
  activity: "Moving", media: "Music", call: "Discord call", sleep: "Sleep" };
const ABSENT = new Set(["none", "unknown", "away", "still"]);  // drawn as gaps: nothing going on
const kindName = (k: string) => KIND_NAMES[k] ?? k;
// Signals worth a heatmap. Not "activity" (logged only on change: a walk with no "still" after it reads as hours of
// moving) nor "app" (the same picture as At the PC).
const HEAT_WHAT: Record<string, string> = { pc: "at the PC", game: "gaming", place: "away from home", sleep: "asleep",
  call: "in a call", media: "playing music" };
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
  if (!b) return <Shard compact label="Reading the brain: signals, decisions, habits" />;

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
                <Tag tone={d.said ? (work ? "run" : OUTCOME[d.outcome] ?? "ok") : String(d.outcome).startsWith("dropped") ? "warn" : "idle"}>
                  {d.said ? (work ? "work" : d.outcome ?? "waiting") : String(d.outcome).startsWith("dropped") ? d.outcome : "skipped"}</Tag>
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
            ? h.next.map((p: any) => `${p.value} in ${p.in_h} h (${p.when === "learned" ? `model, ${p.times}%` : `${p.when}, ${p.times}/${p.seen}`})`).join(" · ")
            : <span className="cell-sub">{h.days < b.habit_rule.min_seen ? "learning" : "no pattern yet"}</span> },
        ]} />
        <div className="habit-grid">{(b.habits as any[]).filter((h) => h.heat && HEAT_WHAT[h.kind]).map((h) => {
          const m = b.models?.[h.kind];
          return (
            <section key={h.kind} className="habit-card">
              <h3 className="brain-h">{kindName(h.kind)}</h3>
              <Heatmap cells={h.heat} label={kindName(h.kind)} what={HEAT_WHAT[h.kind] ?? "active"} />
              {m && Number.isFinite(m.acc) && <Gauge value={m.acc} mark={Math.max(m.stay, m.usual)} markLabel="best simple guess" label="Model, last week"
                detail={m.kept ? "in use: beats the simple guesses" : "not better than a simple guess yet"} />}
            </section>);
        })}</div>
        <p className="hint-line iw-body-sm">Heatmaps: the last 6 weeks by hour, darker is more often. Gauges: how often the
          habit model guessed right last week; the mark is the better of "stays as it is" and "the usual value", the bar it has to beat.</p>
        {!!b.places?.length && <p className="cell-sub">Places it learned: {(b.places as any[]).map((p) =>
          `${p.name}${p.named ? "" : ` (${p.days} days, around ${p.hour}:00)`}`).join(" · ")}</p>}
      </Panel>

      <Inside b={b} name={name} />

      <Ranked b={b} />

      <Insights b={b} />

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

/** Its inner life (inner.py, dreams.py): mood and drives as numbers, the journal and dreams it writes each night,
 * the nightly identity probes, and every change to its long-term memory with what it replaced. */
function Inside({ b, name }: { b: any; name: string }) {
  const s = b.inner;
  const opName: Record<string, string> = { add: "added", update: "updated", replace: "corrected", delete: "removed", tidy: "tidied away" };
  return (
    <Panel title={`Inside ${name}`} index="§br.8" meta="mood decays to calm · drives build while you're apart">
      {s && <div className="tiles">
        <Meter label={`Mood: ${s.valence > 0.25 ? "glad" : s.valence < -0.25 ? "low" : "even"}`} value={(s.valence + 1) / 2}
          detail={`valence ${s.valence.toFixed(2)} (−1 low … +1 glad)`} />
        <Meter label="Stirred" value={s.arousal} detail={`arousal ${s.arousal.toFixed(2)}`} />
        <Meter label="Missing you" value={s.longing} warnAt={0.75} detail={`${s.hours_apart} h since you talked · speaks up past 75%`} />
        <Meter label="Curious" value={s.curiosity} warnAt={0.75} detail="since it last brought you something" />
      </div>}
      {(b.mood_line ?? []).length > 1 && <div className="spark-row">
        <Sparkline label="Mood, last 3 days" values={(b.mood_line as any[]).map((p) => p.valence)} min={-1} max={1} base={0}
          format={(v) => (v > 0.25 ? "glad " : v < -0.25 ? "low " : "even ") + (v >= 0 ? "+" : "") + v.toFixed(2)} />
        <Sparkline label="Stirred, last 3 days" values={(b.mood_line as any[]).map((p) => p.arousal)} min={0} max={1} base={0.3}
          tone="yellow" format={(v) => v.toFixed(2)} />
      </div>}
      {s?.residue && <p className="brain-mood">Dreamt: “{s.residue}”</p>}
      <div className="grid2">
        <div><h3 className="brain-h">Journal</h3>
          {(b.journal ?? []).length ? (b.journal as any[]).map((j) => (
            <details key={j.day} className="sense-row"><summary><b>{j.day}</b></summary>
              <pre className="iw-body-sm journal">{j.text.replace(/^# .*\n+/, "")}</pre></details>))
            : <p className="iw-body-sm">One entry is written each night after a day together.</p>}
          <h3 className="brain-h">Identity probes</h3>
          {(b.identity ?? []).length ? <ul className="why">{(b.identity as any[]).map((r, i) => (
            <li key={i} className="why__item"><Tag tone={Object.values(r.probes).every(Boolean) ? "ok" : "warn"} />
              <span>{Object.entries(r.probes).map(([k, ok]) => `${k} ${ok ? "✓" : "✗"}`).join(" · ")}</span>
              <span className="why__kind">{r.day}</span></li>))}</ul>
            : <p className="iw-body-sm">Run each night: does it know you, say who it is, sound like itself, remember your history.</p>}
        </div>
        <div><h3 className="brain-h">Memory changes</h3>
          {(b.memory_changes ?? []).length ? <ol className="feed">{(b.memory_changes as any[]).map((c, i) => (
            <li key={i} className="feed__row feed__row--block"><span className="feed__t">{hhmm(c.ts)}</span>
              <Tag tone={c.op === "delete" || c.op === "tidy" ? "warn" : "ok"}>{opName[c.op] ?? c.op}</Tag>
              <span className="feed__what">{c.text || <s>{c.old}</s>}{c.text && c.old ? <span className="cell-sub"> (was: {c.old})</span> : null}
                <span className="cell-sub"> · {c.file}</span></span></li>))}</ol>
            : <p className="iw-body-sm">Nothing changed yet. Every fact it adds, corrects or drops shows here.</p>}
        </div>
      </div>
    </Panel>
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


/** What the nightly models found (insights.py, money.py, learn.style). Each line says its source; "—" until there's
 * enough data for it. */
function Insights({ b }: { b: any }) {
  const i = b.insights ?? {}, m = b.money ?? {};
  const rm = (v: number) => `R$ ${v.toLocaleString("pt-BR", { maximumFractionDigits: 0 })}`;
  const rows: [string, string, string][] = [
    ["Strain this week", i.strain ? `${i.strain.level} (score ${i.strain.score})` : "—", "last 7 days vs the 28 before, robust z"],
    ["Wake time", i.wake_drift ? `${i.wake_drift > 0 ? "later" : "earlier"} by ${(Math.abs(i.wake_drift) / 60).toFixed(1)} h` : "steady", "CUSUM on wake times"],
    ["Workouts", i.dropoff ? `${i.dropoff.days} days since the last (usually ${i.dropoff.usual})` : "on their usual rhythm", "gaps vs their 90th percentile"],
    ["Odd days", (i.anomalies ?? []).join("; ") || "none yesterday", "robust z ≥ 3.5 vs the last 4 weeks"],
    ["Game sessions", Object.entries(i.sessions ?? {}).map(([g, s]: any) => `${g} ~${s.median_h} h`).join(" · ") || "—", "Kaplan–Meier median"],
    ["Next program", Object.entries(i.next_app ?? {}).slice(0, 4).map(([a, n]: any) => `${a} → ${n.next} ${Math.round(n.p * 100)}%`).join(" · ") || "—", "Markov chain over the app signal"],
    ["Disks", Object.entries(i.disks ?? {}).map(([d, e]: any) => `${d}: full in ${e.days} days`).join(" · ") || "no drive filling up", "Theil–Sen slope of free space"],
    ["Month's spending", m.forecast_month ? `on pace for ${rm(m.forecast_month)} (${rm(m.spent_month ?? 0)} so far)` : "—", "60-day pace, top 5% of days trimmed"],
    ["Regular charges", (m.recurring ?? []).map((r: any) => `${r.what} ${rm(r.amount)} next ${r.next}`).join(" · ") || "—", "same merchant monthly, steady amount"],
    ["Interrupting", i.moment ? `${Math.round(i.moment.base * 100)}% answered; the model weighs the moment (${i.moment.n} outcomes)` : "learning (needs 40 outcomes)", "logistic regression × the per-kind bandit"],
    ["Reply length", (b.styles ?? []).map((s: any) => `${s.channel} ${s.arm} ${s.won}/${s.n}`).join(" · ") || "learning", "Thompson sampling, answered within 15 min"],
  ];
  return (
    <Panel title="What the logs say" index="§br.5" meta="worked out nightly, on this PC">
      <Table rows={rows} rowKey={(r: any) => r[0]} columns={[
        { key: "0", label: "About", render: (r: any) => r[0] },
        { key: "1", label: "Now", render: (r: any) => r[1] },
        { key: "2", label: "How", mono: true, render: (r: any) => <span className="cell-sub">{r[2]}</span> }]} />
    </Panel>
  );
}


/** The ranked stream (rank.py): every finding with the parts of its score, the ones that went through marked; and
 * what the graph measures: goals with a metric, people's cadence, skills fading, deadlines at risk. */
function Ranked({ b }: { b: any }) {
  const pct = (x: number | null) => (x == null ? "—" : `${Math.round(x * 100)}`);
  return (
    <Panel title="What it's weighing" index="§br.7" meta={`${b.metrics_tracked ?? 0} metrics tracked · matching by ${b.embeddings ?? "—"}`}>
      {(b.ranked ?? []).length ? <Table rows={b.ranked} rowKey={(r: any) => `${r.ts}${r.text}`} columns={[
        { key: "sent", label: "", render: (r: any) => <Tag tone={r.sent ? "ok" : "idle"}>{r.sent ? "raised" : "below"}</Tag> },
        { key: "kind", label: "Kind", mono: true },
        { key: "text", label: "Finding", render: (r: any) => <span className="cell-sub">{r.text}</span> },
        { key: "score", label: "Score", align: "num", render: (r: any) => pct(r.score) },
        { key: "parts", label: "Impact · urgency · fit · confidence · new", mono: true,
          render: (r: any) => [r.impact, r.urgency, r.alignment, r.confidence, r.novelty].map(pct).join(" · ") }]} />
        : <p className="iw-body-sm">Nothing weighed in the last day yet: it fills as metrics build history and feeds or goals are added.</p>}
      <div className="grid2 ranked-side">
        <div><h3 className="iw-eyebrow">Measured goals</h3>{(b.goals_measured ?? []).length ? (b.goals_measured as any[]).map((g) =>
          <p key={g.name} className="cell-sub">{g.name}: {g.known ? `${g.now} of ${g.target}, ${g.behind ? "behind pace" : "on pace"} (${g.days_left} days left)` : g.why}</p>)
          : <p className="cell-sub">None yet. Ask it to make a goal measurable (goal_set).</p>}</div>
        <div><h3 className="iw-eyebrow">People</h3>{(b.people ?? []).length ? (b.people as any[]).map((p) =>
          <p key={p.person} className="cell-sub">{p.person}: every ~{p.usual_days} days, last {p.since_days} days ago{p.overdue ? " · overdue" : ""}</p>)
          : <p className="cell-sub">Learning who you talk to (email senders, Discord).</p>}</div>
        <div><h3 className="iw-eyebrow">Skills</h3>{(b.skills ?? []).length ? (b.skills as any[]).map((s) =>
          <p key={s.skill} className="cell-sub">{s.skill}: recall {Math.round(s.recall * 100)}% ({s.days_since} days since practice)</p>)
          : <p className="cell-sub">Tell it when you practise something.</p>}</div>
        <div><h3 className="iw-eyebrow">Deadlines</h3>{(b.deadlines ?? []).length ? (b.deadlines as any[]).map((d) =>
          <p key={d.project} className="cell-sub">{d.project}: {Math.round(d.risk * 100)}% risk of missing ({d.due_in_days} days)</p>)
          : <p className="cell-sub">No board cards with due dates, or too few finished ones to learn from.</p>}</div>
      </div>
    </Panel>
  );
}
