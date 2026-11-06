// Settings → Budget: what the agent spends in tokens (src/ah/agent/budget.py, from the per-run log): totals, per day
// and hour, per source, channel and model, the heaviest runs, tool calls, speed, the GPU's time and energy, and what
// the same traffic would cost on paid Claude models, to judge whether a bigger hosted model is worth it.
import { useEffect, useState } from "react";
import { api } from "./api";
import { Field, Panel, Segmented, Table, Tag } from "./ds";

type Sum = { input: number; output: number; cached: number; requests: number; runs: number; lines: number; gen_s: number;
  tok_s: number; estimated_pct: number; cost_usd: number };
type OR = { spent: { day: number; month: number }; limit_day: number; limit_month: number; fell_back: string; wanted: string;
  over: string; account: { usage?: number; limit?: number | null; is_free_tier?: boolean; limit_remaining?: number | null } | null };
type Run = { ts: number; session: string; channel: string; prompt_tokens: number; output_tokens: number; requests: number;
  ms: number; model: string };
type Paid = { model: string; period: number; period_cached: number; month: number; month_cached: number;
  price: { input: number; output: number; cache_read: number } };
type B = { days: number; active_days: number; totals: Sum; today: Sum; week: Sum; daily: (Sum & { day: string })[];
  hours: number[]; per_request: { input: number; output: number; steps_per_run: number };
  latency_ms: { p50: number; p95: number; mean: number }; by_source: Record<string, Sum>; by_channel: Record<string, Sum>;
  by_model: Record<string, Sum>; by_runtime: Record<string, Sum>; cache_hit_pct: number; top_runs: Run[]; tools: { tool: string; calls: number; failed: number }[];
  local: { gen_hours: number; kwh: number }; paid: Paid[]; cached_share: number; prices_as_of: string; openrouter: OR };

const PERIODS = [{ value: "1", label: "Today" }, { value: "7", label: "7 days" }, { value: "30", label: "30 days" },
  { value: "90", label: "90 days" }];
const n = (v: number) => v >= 1e6 ? `${(v / 1e6).toFixed(2)}M` : v >= 1e3 ? `${(v / 1e3).toFixed(1)}k` : String(v);
const usd = (v: number) => v < 0.01 && v > 0 ? "<$0.01" : `$${v.toFixed(2)}`;
const KWH_KEY = "budget.kwh_price";

export default function Budget({ name }: { name: string }) {
  const [days, setDays] = useState(() => { try { return localStorage.getItem("budget.days") ?? "30"; } catch { return "30"; } });
  const [b, setB] = useState<B | null>(null);
  const [err, setErr] = useState("");
  const [kwh, setKwh] = useState(() => { try { return localStorage.getItem(KWH_KEY) ?? ""; } catch { return ""; } });
  useEffect(() => {
    try { localStorage.setItem("budget.days", days); } catch { /* private window */ }
    api<B>(`/api/budget?days=${days}`).then((r) => { setB(r); setErr(""); }, (e) => setErr(e.message));
  }, [days]);
  if (err) return <p className="iw-body-sm">Couldn't read the budget: {err}</p>;
  if (!b) return <p className="iw-body-sm">Reading the logs…</p>;
  const t = b.totals, total = t.input + t.output;
  const local = kwh && !isNaN(+kwh) ? b.local.kwh * +kwh : null;
  const cheapest = b.paid.find((p) => p.model.includes("Sonnet")) ?? b.paid[0];
  const groups = (o: Record<string, Sum>) => Object.entries(o).map(([k, s]) => ({ k, ...s }))
    .sort((x, y) => y.input + y.output - x.input - x.output);
  const groupCols = [
    { key: "k", label: "" },
    { key: "input", label: "Input", align: "num" as const, render: (r: Sum) => n(r.input) },
    { key: "output", label: "Output", align: "num" as const, render: (r: Sum) => n(r.output) },
    { key: "requests", label: "Requests", align: "num" as const },
    { key: "share", label: "Share", align: "num" as const, render: (r: Sum) => total ? `${Math.round(100 * (r.input + r.output) / total)}%` : "—" },
  ];
  const costCols = [...groupCols, { key: "cost_usd", label: "Spent", align: "num" as const, render: (r: Sum) => r.cost_usd ? usd(r.cost_usd) : "—" }];
  const o = b.openrouter, acct = o.account;
  const pct = (v: number, lim: number) => lim ? ` of $${lim} (${Math.min(100, Math.round(100 * v / lim))}%)` : " · no limit";
  return (
    <div className="bd">
      <div className="bd-bar">
        <Segmented label="Period" options={PERIODS} value={days} onChange={setDays} />
        <span className="iw-body-sm">{b.active_days} day{b.active_days === 1 ? "" : "s"} with activity
          {t.estimated_pct > 0 && <> · {t.estimated_pct}% of counts estimated from the stream</>}</span>
      </div>

      <div className="bd-stats">
        <Stat k="Input tokens" v={n(t.input)} d={`${n(b.per_request.input)} per request · ${b.cache_hit_pct}% from cache`} />
        <Stat k="Output tokens" v={n(t.output)} d={`${n(b.per_request.output)} per request`} />
        <Stat k="Model requests" v={n(t.requests)} d={`${t.runs} runs · ${t.lines} one-line · ${b.per_request.steps_per_run} steps/run`} />
        <Stat k="Speed" v={`${t.tok_s} tok/s`} d="output over generation time" />
        <Stat k="Latency" v={`${(b.latency_ms.p50 / 1000).toFixed(1)} s`} d={`p95 ${(b.latency_ms.p95 / 1000).toFixed(1)} s · mean ${(b.latency_ms.mean / 1000).toFixed(1)} s`} />
        <Stat k="GPU time" v={`${b.local.gen_hours} h`} d={`≈ ${b.local.kwh} kWh${local != null ? ` · ${local.toFixed(2)} in power` : ""}`} />
      </div>

      <Panel title="OpenRouter spending" index="00" meta={o.wanted === "openrouter" ? "in use" : "not the chosen engine"}>
        <div className="bd-stats">
          <Stat k="Today" v={usd(o.spent.day)} d={`charged by OpenRouter${pct(o.spent.day, o.limit_day)}`} />
          <Stat k="This month" v={usd(o.spent.month)} d={pct(o.spent.month, o.limit_month).replace(/^ · /, "")} />
          {acct && <Stat k="Key credit" v={acct.limit != null ? usd(acct.limit_remaining ?? 0) : usd(acct.usage ?? 0)}
            d={acct.limit != null ? `left of $${acct.limit}` : `used on this key${acct.is_free_tier ? " · free tier" : ""}`} />}
        </div>
        {(o.over || o.fell_back) && <p className="iw-body-sm"><Tag tone="warn" /> {o.over || o.fell_back}: answering with the local
          model until it's back under the limit. Limits are in Settings → Models.</p>}
        <p className="iw-body-sm hint-line">Every request's real charge, as OpenRouter reports it (free models count $0). The limits move {name} to the
          local model when they're reached.</p>
      </Panel>

      <Panel title="If it ran on a paid model" index="01" meta={`same traffic, prices of ${b.prices_as_of}`}>
        <p className="iw-body-sm bd-verdict">At this period's pace, {name} on <b>{cheapest.model}</b> would cost about
          {" "}<b>{usd(cheapest.month)}/month</b>, or {usd(cheapest.month_cached)} with prompt caching
          (assuming {Math.round(b.cached_share * 100)}% of each prompt is a cached prefix).
          {local != null && <> Locally it's about {(local / Math.max(1, b.active_days) * 30).toFixed(2)} a month in power.</>}</p>
        <Table rowKey={(r: Paid) => r.model} rows={b.paid} columns={[
          { key: "model", label: "Model" },
          { key: "price", label: "$/M in · out", align: "num", render: (r) => `${r.price.input} · ${r.price.output}` },
          { key: "period", label: "This period", align: "num", render: (r) => usd(r.period) },
          { key: "period_cached", label: "…cached", align: "num", render: (r) => usd(r.period_cached) },
          { key: "month", label: "Per month", align: "num", render: (r) => usd(r.month) },
          { key: "month_cached", label: "…cached", align: "num", render: (r) => usd(r.month_cached) },
        ]} />
        <div className="bd-kwh"><Field label="Your power price per kWh" value={kwh} inputMode="decimal" placeholder="e.g. 0.85" mono
          onChange={(e) => { setKwh(e.target.value); try { localStorage.setItem(KWH_KEY, e.target.value); } catch { /* */ } }}
          hint="Optional: to compare with the local GPU's energy." /></div>
      </Panel>

      <Panel title="Per day" index="02" meta="input bars, output in red">
        <Bars values={b.daily.map((d) => d.input)} over={b.daily.map((d) => d.output)} labels={b.daily.map((d) => d.day.slice(5))} />
      </Panel>
      <Panel title="By hour of day" index="03" meta="tokens, all days in the period">
        <Bars values={b.hours} labels={b.hours.map((_, h) => String(h).padStart(2, "0"))} />
      </Panel>

      <div className="bd-cols">
        <Panel title="Where it goes" index="04"><Table rowKey={(r) => r.k} rows={groups(b.by_source)} columns={groupCols} /></Panel>
        <Panel title="By channel" index="05"><Table rowKey={(r) => r.k} rows={groups(b.by_channel)} columns={groupCols} /></Panel>
      </div>
      <div className="bd-cols">
        <Panel title="By runtime" index="06" meta="embedded llama-server, LM Studio or OpenRouter">
          <Table rowKey={(r) => r.k} rows={groups(b.by_runtime)} columns={costCols} /></Panel>
        <Panel title="By model" index="06b"><Table rowKey={(r) => r.k} rows={groups(b.by_model)} columns={costCols} /></Panel>
      </div>

      <Panel title="Heaviest runs" index="07" meta="most tokens in one run">
        <Table rowKey={(r: Run) => `${r.ts}`} rows={b.top_runs} columns={[
          { key: "ts", label: "When", mono: true, render: (r) => new Date(r.ts * 1000).toLocaleString([], { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) },
          { key: "channel", label: "Channel", render: (r) => <Tag>{r.channel}</Tag> },
          { key: "prompt_tokens", label: "Input", align: "num", render: (r) => n(r.prompt_tokens ?? 0) },
          { key: "output_tokens", label: "Output", align: "num", render: (r) => n(r.output_tokens ?? 0) },
          { key: "requests", label: "Steps", align: "num", render: (r) => String(r.requests ?? 1) },
          { key: "ms", label: "Time", align: "num", render: (r) => `${(r.ms / 1000).toFixed(1)} s` },
        ]} />
      </Panel>
      <Panel title="Tool calls" index="08">
        <Table rowKey={(r) => r.tool} rows={b.tools} columns={[
          { key: "tool", label: "Tool", mono: true },
          { key: "calls", label: "Calls", align: "num" },
          { key: "failed", label: "Failed", align: "num", render: (r) => r.failed ? <Tag tone="warn">{String(r.failed)}</Tag> : "0" },
        ]} />
      </Panel>
    </div>
  );
}

const Stat = ({ k, v, d }: { k: string; v: string; d: string }) =>
  <div className="bd-stat"><span className="iw-eyebrow">{k}</span><b>{v}</b><span className="iw-field__hint">{d}</span></div>;

function Bars({ values, over, labels }: { values: number[]; over?: number[]; labels: string[] }) {
  const max = Math.max(1, ...values), w = 12, h = 80;
  if (!values.length) return <p className="iw-body-sm">Nothing logged in this period.</p>;
  return (<>
    <svg className="bd-bars" viewBox={`0 0 ${values.length * w} ${h}`} preserveAspectRatio="none" role="img"
      aria-label="Tokens per period">
      {values.map((v, i) => { const bh = Math.max(1, (v / max) * h), oh = over ? Math.max(over[i] ? 1 : 0, (over[i] / max) * h) : 0;
        return <g key={i}><rect x={i * w + 2} y={h - bh} width={w - 4} height={bh} className="bd-in"><title>{`${labels[i]}: ${n(v)}${over ? ` in, ${n(over[i])} out` : ""}`}</title></rect>
          {oh > 0 && <rect x={i * w + 2} y={h - oh} width={w - 4} height={oh} className="bd-out" />}</g>; })}
    </svg>
    <div className="bd-labels">{labels.map((l, i) => <span key={i}>{values.length <= 31 || i % 4 === 0 ? l : ""}</span>)}</div>
  </>);
}
