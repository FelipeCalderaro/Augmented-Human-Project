// Settings → Board: the agent's and the user's tasks per project, in kanban columns (src/ah/agent/board.py).
// The agent moves the same cards with its task_* tools; changes arrive live ("board" events). Drag a card to another
// column or use its buttons. Approvals waiting on the user sit at the top of "Waiting", with Yes/No.
import { useEffect, useMemo, useState } from "react";
import { api, listen } from "./api";
import { Button, Field, Panel, Select, Tag } from "./ds";
import Shard from "./Shard";

type Card = { id: number; title: string; project: string; notes: string; status: string; owner: string; due: string;
  priority: number; parent: number | null; blocked_by: number | null; artifact: string; updated: number; done_at: number | null };
type Approval = { id: string; summary: string; tool: string; channel: string };

const COLUMNS: [string, string][] = [["backlog", "Backlog"], ["todo", "To do"], ["doing", "Doing"],
  ["waiting", "Waiting"], ["done", "Done"]];
const DONE_SHOWN = 12;

export default function Board({ name }: { name: string }) {
  const [cards, setCards] = useState<Card[] | null>(null);
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [project, setProject] = useState("");
  const [draft, setDraft] = useState({ title: "", project: "", owner: "user" });
  const [msg, setMsg] = useState("");
  const [drag, setDrag] = useState<number | null>(null);

  const take = (r: { cards: Card[]; approvals: Approval[] }) => { setCards(r.cards); setApprovals(r.approvals); };
  const load = () => api("/api/board").then(take, (e) => setMsg(e.message));
  useEffect(() => {
    load();
    const stop = new AbortController();
    listen((ev) => { if (ev.type === "board") load(); }, stop.signal);
    const t = setInterval(load, 15000);  // approvals don't send board events
    return () => { stop.abort(); clearInterval(t); };
  }, []);

  const move = async (c: Card, status: string) => {
    try { take(await api(`/api/board/${c.id}`, { method: "PATCH", body: JSON.stringify({ status }) })); setMsg(""); }
    catch (e: any) { setMsg(e.message); }
  };
  const add = async () => {
    try {
      take(await api("/api/board", { method: "POST", body: JSON.stringify({ ...draft, project: draft.project || project }) }));
      setDraft({ ...draft, title: "" });
    } catch (e: any) { setMsg(e.message); }
  };
  const decide = async (a: Approval, yes: boolean) => {
    try { await api(`/api/approvals/${a.id}`, { method: "POST", body: JSON.stringify({ yes }) }); } catch (e: any) { setMsg(e.message); }
    load();
  };

  const projects = useMemo(() => [...new Set((cards ?? []).map((c) => c.project).filter(Boolean))].sort(), [cards]);
  if (!cards) return msg ? <p className="iw-mono">{msg}</p> : <Shard compact label="Loading the board" />;
  const shown = cards.filter((c) => !project || c.project === project);
  const col = (s: string) => {
    const cs = shown.filter((c) => c.status === s);
    return s === "done" ? cs.sort((a, b) => (b.done_at ?? 0) - (a.done_at ?? 0)).slice(0, DONE_SHOWN) : cs;
  };
  const open = shown.filter((c) => !["done", "dropped"].includes(c.status));

  return (
    <div className="stack">
      {msg && <p className="msg" role="status"><Tag tone="err" /> {msg}</p>}
      <div className="board-bar">
        <Select label="Project" value={project} onChange={setProject}
          options={[["", "All projects"], ...projects.map((p) => [p, p] as [string, string])]} />
        <Field label="New card" value={draft.title} placeholder={`e.g. Pick a VPS plan`}
          onChange={(e) => setDraft({ ...draft, title: e.target.value })}
          onKeyDown={(e) => { if (e.key === "Enter" && draft.title.trim()) add(); }} />
        {!project && <Field label="Project" value={draft.project} placeholder="e.g. AHP"
          onChange={(e) => setDraft({ ...draft, project: e.target.value })} />}
        <Select label="Who" value={draft.owner} onChange={(v) => setDraft({ ...draft, owner: v })}
          options={[["user", "Me"], ["agent", name]]} />
        <Button size="sm" variant="primary" disabled={!draft.title.trim()} onClick={add}>Add</Button>
      </div>
      <p className="iw-body-sm">{open.length} open · {open.filter((c) => c.owner === "agent").length} with {name} ·{" "}
        {open.filter((c) => c.status === "waiting").length + approvals.length} waiting on you. You can also just ask {name}:
        "split the VPS card", "what's left on AHP?".</p>
      <div className="board">
        {COLUMNS.map(([s, label]) => (
          <section key={s} className={`board__col ${drag !== null ? "board__col--drop" : ""}`} aria-label={label}
            onDragOver={(e) => e.preventDefault()}
            onDrop={() => { const c = cards.find((x) => x.id === drag); setDrag(null); if (c && c.status !== s) move(c, s); }}>
            <header className="board__head"><span className="iw-eyebrow">{label}</span>
              <span className="iw-mono">{col(s).length + (s === "waiting" ? approvals.length : 0)}</span></header>
            {s === "waiting" && approvals.map((a) => (
              <article key={a.id} className="card card--ask">
                <p className="card__title">{a.summary}</p>
                <p className="card__meta"><Tag tone="warn">APPROVE?</Tag> {a.tool} · {a.channel}</p>
                <span className="row-actions"><Button size="sm" variant="primary" onClick={() => decide(a, true)}>Yes</Button>
                  <Button size="sm" variant="ghost" onClick={() => decide(a, false)}>No</Button></span>
              </article>))}
            {col(s).map((c) => <CardView key={c.id} c={c} name={name} onMove={move} onDrag={setDrag} />)}
          </section>))}
      </div>
    </div>
  );
}

function CardView({ c, name, onMove, onDrag }: { c: Card; name: string; onMove: (c: Card, s: string) => void;
  onDrag: (id: number | null) => void }) {
  const i = COLUMNS.findIndex(([s]) => s === c.status);
  const prev = COLUMNS[i - 1]?.[0], next = COLUMNS[i + 1]?.[0];
  const late = c.due && c.status !== "done" && c.due < new Date().toISOString().slice(0, 10);
  return (
    <article className={`card card--p${c.priority} ${c.owner === "user" ? "card--mine" : ""}`} draggable
      onDragStart={() => onDrag(c.id)} onDragEnd={() => onDrag(null)}>
      <p className="card__title"><span className="iw-mono">T{c.id}</span> {c.title}</p>
      <p className="card__meta">
        {c.project && <span className="chip">{c.project}</span>}
        <span className="chip">{c.owner === "user" ? "you" : name}</span>
        {c.priority === 1 && <span className="chip chip--hot">P1</span>}
        {c.due && <span className={`chip ${late ? "chip--hot" : ""}`}>due {c.due}</span>}
        {c.parent && <span className="chip">part of T{c.parent}</span>}
        {c.blocked_by && <span className="chip chip--hot">blocked by T{c.blocked_by}</span>}
      </p>
      {(c.notes || c.artifact) && <details className="card__notes"><summary>Notes</summary>
        {c.artifact && <p className="iw-mono">{c.artifact}</p>}
        <p className="card__text">{c.notes.slice(-1200)}</p></details>}
      <span className="row-actions">
        {prev && <Button size="sm" variant="ghost" aria-label={`Move T${c.id} back`} onClick={() => onMove(c, prev)}>←</Button>}
        {next && <Button size="sm" variant="ghost" aria-label={`Move T${c.id} forward`} onClick={() => onMove(c, next)}>→</Button>}
        {c.status !== "done" && <Button size="sm" variant="ghost" onClick={() => onMove(c, "done")}>Done</Button>}
        {c.status !== "done" && <Button size="sm" variant="ghost" onClick={() => onMove(c, "dropped")}>Drop</Button>}
      </span>
    </article>
  );
}
