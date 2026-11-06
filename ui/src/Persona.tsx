// Settings → Persona: the system is generic; a persona is who it is. Create, edit, pick the voice, activate.
import { useEffect, useState } from "react";
import { api, coreInfo } from "./api";
import { Button, Field, Panel, Select, Table, Tag, type Tone } from "./ds";
import Shard from "./Shard";

type PersonaT = {
  id: string; name: string; description: string; voice: string; pocket_stock_voice: string;
  kokoro_voices: Record<string, string>; name_aliases: string[]; color: string; soul?: string; model?: string;
  bond?: string;
};
type Voices = { dir: string; clips: { name: string; seconds: number; cloned: string[] }[]; stock: { pocket: string[]; kokoro: string[] } };
type Msg = { tone: Tone; text: string } | null;

export default function PersonaTab({ onChanged }: { onChanged: () => void }) {
  const [list, setList] = useState<{ active: string; personas: PersonaT[] } | null>(null);
  const [voices, setVoices] = useState<Voices | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [newName, setNewName] = useState("");
  const [msg, setMsg] = useState<Msg>(null);
  const [busy, setBusy] = useState("");

  const load = async () => {
    const l = await api("/api/personas");
    setList(l);
    setEditing((e) => e ?? l.active);
    setVoices(await api("/api/voices"));
  };
  useEffect(() => { load().catch((e) => setMsg({ tone: "err", text: e.message })); }, []);

  const run = async (label: string, f: () => Promise<unknown>, done: string) => {
    setBusy(label); setMsg({ tone: "run", text: `${label}.` });
    try { await f(); setMsg({ tone: "ok", text: done }); await load(); onChanged(); }
    catch (e: any) { setMsg({ tone: "err", text: e.message }); }
    setBusy("");
  };

  if (!list) return msg ? <p className="iw-mono">{msg.text}</p> : <Shard compact label="Loading the personas" />;
  return (
    <div className="stack">
      {msg && <p className="msg"><Tag tone={msg.tone} /> {msg.text}</p>}
      <Panel title="Personas" index="§01.1" meta={`${list.personas.length} on this PC`}>
        <Table rows={list.personas} rowKey={(p) => p.id} activeRow={(p) => p.id === list.active} columns={[
          { key: "name", label: "Persona", render: (p) => <div className="persona-cell">
            <span className="swatch" style={{ background: p.color }} />
            <div><div className="cell-strong">{p.name}</div><div className="iw-body-sm">{p.description || "—"}</div></div></div> },
          { key: "voice", label: "Voice", mono: true, render: (p) => p.voice || `stock · ${p.pocket_stock_voice}` },
          { key: "state", label: "", render: (p) => (
            <div className="row-actions">
              {p.id === list.active ? <Tag tone="ok">ACTIVE</Tag>
                : <Button size="sm" disabled={!!busy} onClick={() => run(`Switching to ${p.name}`,
                    () => api(`/api/personas/${p.id}/activate`, { method: "POST" }), `${p.name} is active. The voice may take a moment the first time.`)}>Activate</Button>}
              <Button size="sm" variant="ghost" onClick={() => setEditing(p.id)}>{editing === p.id ? "Editing" : "Edit"}</Button>
            </div>) },
        ]} />
        <form className="inline-form" onSubmit={(e) => {
          e.preventDefault();
          const name = newName.trim();
          if (!name) return;
          run(`Creating ${name}`, async () => {
            const p = await api("/api/personas", { method: "POST", body: JSON.stringify({ name }) });
            setEditing(p.id); setNewName("");
          }, `${name} created from the template. Write who they are below, then activate.`);
        }}>
          <Field value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="Name of a new persona" />
          <Button type="submit" disabled={!newName.trim() || !!busy}>New persona</Button>
        </form>
      </Panel>
      {editing && voices && (
        <Editor key={editing} id={editing} active={editing === list.active} voices={voices} busy={!!busy} msg={msg}
          onSave={(p) => run(`Saving ${p.name}`, () => api(`/api/personas/${p.id}`, { method: "PUT", body: JSON.stringify(p) }),
            editing === list.active ? `${p.name} saved and applied.` : `${p.name} saved.`)}
          onDelete={(p) => confirm(`Delete ${p.name}? Their folder in data\\personas goes too.`) &&
            run(`Deleting ${p.name}`, async () => { await api(`/api/personas/${p.id}`, { method: "DELETE" }); setEditing(list.active); }, `${p.name} deleted.`)}
          onUploaded={load} setMsg={setMsg} />)}
    </div>
  );
}

function Editor({ id, active, voices, busy, msg, onSave, onDelete, onUploaded, setMsg }: {
  id: string; active: boolean; voices: Voices; busy: boolean; msg: Msg; onSave: (p: PersonaT) => void; onDelete: (p: PersonaT) => void;
  onUploaded: () => Promise<void>; setMsg: (m: Msg) => void;
}) {
  const [p, setP] = useState<PersonaT | null>(null);
  const [pic, setPic] = useState("");  // object URL of the persona's picture: <img> can't send the API token
  const loadPic = async () => {
    const { api: base, token } = await coreInfo();
    const res = await fetch(`${base}/api/personas/${id}/avatar`, { headers: { Authorization: `Bearer ${token}` } });
    setPic((old) => { if (old) URL.revokeObjectURL(old); return ""; });
    if (res.ok) setPic(URL.createObjectURL(await res.blob()));
  };
  const [models, setModels] = useState<[string, string][]>([]);
  useEffect(() => { api(`/api/personas/${id}`).then(setP); loadPic(); }, [id]);
  useEffect(() => {
    api("/api/models").then((r) => setModels(r.models.filter((m: any) => m.supported)
      .map((m: any) => [m.id, `${m.name} · ${m.vram_gb.toFixed(1)} GB`] as [string, string])), () => {});
  }, []);
  if (!p) return null;
  const set = (patch: Partial<PersonaT>) => setP({ ...p, ...patch });
  const clip = voices.clips.find((c) => c.name === p.voice);

  const upload = async (file: File) => {
    setMsg({ tone: "run", text: `Uploading ${file.name}.` });
    const { api: base, token } = await coreInfo();
    const res = await fetch(`${base}/api/voices?name=${encodeURIComponent(p.id)}`, {
      method: "POST", headers: { Authorization: `Bearer ${token}` }, body: file });
    const body = await res.json();
    if (!res.ok) { setMsg({ tone: "err", text: body.error }); return; }
    set({ voice: body.name });
    await onUploaded();
    setMsg({ tone: "ok", text: `${body.seconds} s clip saved as ${body.name}.wav. Save the persona to use it.` });
  };

  const uploadPic = async (file: File) => {
    const { api: base, token } = await coreInfo();
    const res = await fetch(`${base}/api/personas/${p.id}/avatar`, {
      method: "PUT", headers: { Authorization: `Bearer ${token}` }, body: file });
    if (!res.ok) { setMsg({ tone: "err", text: (await res.json().catch(() => ({}))).error ?? res.statusText }); return; }
    await loadPic();
    setMsg({ tone: "ok", text: active ? "Picture saved; Discord and Telegram update now (they allow a few changes an hour)." : "Picture saved." });
  };

  return (
    <Panel title={`Edit · ${p.name}`} index="§01.2" meta={`data\\personas\\${p.id}`}
      actions={<>{msg && <span className="iw-body-sm"><Tag tone={msg.tone} /> {msg.text}</span>}{/* the page-top message is off-screen here */}
        {!active &&<Button size="sm" variant="danger" disabled={busy} onClick={() => onDelete(p)}>Delete</Button>}
        <Button size="sm" variant="primary" disabled={busy || !p.name.trim()} onClick={() => onSave(p)}>Save persona</Button></>}>
      <div className="form-grid">
        <Field label="Name" value={p.name} onChange={(e) => set({ name: e.target.value })} />
        <Field label="Description" value={p.description} onChange={(e) => set({ description: e.target.value })} />
        <label className="iw-field">
          <span className="iw-eyebrow">Color</span>
          <span className="iw-field__box color-box">
            <input type="color" value={p.color} onChange={(e) => set({ color: e.target.value })} />
            <input className="iw-field__input iw-field__input--mono" value={p.color} onChange={(e) => set({ color: e.target.value })} />
          </span>
        </label>
        <label className="iw-field">
          <span className="iw-eyebrow">Picture</span>
          <span className="pic-row">
            {pic && <img className="persona-pic" src={pic} alt={`${p.name}'s picture`} />}
            <input className="file" type="file" accept="image/png,image/jpeg,.png,.jpg,.jpeg"
              onChange={(e) => e.target.files?.[0] && uploadPic(e.target.files[0])} />
          </span>
          <span className="iw-field__hint">PNG or JPEG, square, up to 8 MB: the profile picture on Discord and on its Telegram account.</span>
        </label>
        {/* Uncontrolled: rebuilding the text from the parsed list on every keystroke ate typed commas and spaces. */}
        <Field label="Name aliases" mono hint="How speech recognition mishears the name, comma separated."
          defaultValue={p.name_aliases.join(", ")}
          onBlur={(e) => set({ name_aliases: e.target.value.split(",").map((s) => s.trim()).filter(Boolean) })} />
        <Select label="Relationship" value={p.bond ?? "friend"} onChange={(v) => set({ bond: v })}
          options={[["assistant", "Assistant: helpful, in character, no closeness"], ["friend", "Friend: close, remembers your life, honest"],
            ["partner", "Partner: affectionate and romantic, never clingy"]]}
          hint="How close it is with you. It grows with the days you've talked; the wellbeing rules hold in every mode." />
        <Select label="Preferred model" value={p.model ?? ""} onChange={(v) => set({ model: v })}
          options={[["", "The desk model (Settings → Models)"], ...models]}
          hint="Swapped in while this persona is active at the desk; a game still gets the game model." />
      </div>

      <h3 className="iw-eyebrow sub">Voice</h3>
      <div className="form-grid">
        <Select label="Reference clip (cloned)" value={p.voice} onChange={(v) => set({ voice: v })}
          options={[["", "None: stock voices only"], ...voices.clips.map((c) => [c.name, `${c.name} · ${c.seconds} s${c.cloned.length ? ` · cloned ${c.cloned.join(", ")}` : ""}`] as [string, string])]}
          hint={clip ? (clip.cloned.length ? "[OK] cloned states exported; no Hugging Face access needed." : "[WARN] not cloned yet: cloned on activation (needs Hugging Face access once).") : "Pick a clip, or upload 10-30 s of clean speech."} />
        <label className="iw-field">
          <span className="iw-eyebrow">Upload clip</span>
          <input className="file" type="file" accept="audio/wav,audio/x-wav,audio/flac,audio/ogg,.wav,.flac,.ogg"
            onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
          <span className="iw-field__hint">WAV, FLAC or OGG; only voices you have the owner's consent to clone.</span>
        </label>
        <Select label="Stock voice · Pocket TTS" value={p.pocket_stock_voice} onChange={(v) => set({ pocket_stock_voice: v })}
          options={voices.stock.pocket.map((v) => [v, v])} hint="Used when there is no clip or it can't be cloned." />
        {Object.entries(p.kokoro_voices).map(([lang, v]) => (
          <Select key={lang} label={`Stock voice · Kokoro ${lang}`} value={v}
            onChange={(nv) => set({ kokoro_voices: { ...p.kokoro_voices, [lang]: nv } })}
            options={(voices.stock.kokoro.length ? voices.stock.kokoro : [v]).map((x) => [x, x])} hint="The always-available fallback engine." />))}
      </div>

      <h3 className="iw-eyebrow sub">Character · SOUL.md</h3>
      <textarea className="iw-textarea" spellCheck={false} value={p.soul ?? ""} onChange={(e) => set({ soul: e.target.value })} />
      <p className="iw-body-sm hint-line">
        <span className="iw-mono">{"{name}"}</span> and <span className="iw-mono">{"{user_name}"}</span> are filled in. This is the first block of
        every prompt on every channel; describe the character in your own words.</p>
    </Panel>
  );
}

