// Settings → Hotkeys (SUP-04): pick a combo by pressing it. Saved to config/ah.toml via ah-core (UI-02),
// then applied live by the shell, which reports combos another app already owns.
import { useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { api, inTauri } from "./api";
import { Button, Panel, Table, Tag } from "./ds";
import Shard from "./Shard";

type Keys = Record<string, string>;
type Status = Record<string, string | null>;

const ACTIONS: [string, string, string][] = [
  ["mute", "Mute / unmute", "Closes the microphone itself, not just the pipeline."],
  ["stop", "Stop speaking", "Cuts the persona off mid-sentence."],
  ["ptt", "Push to talk (hold)", "The persona listens while the keys are held."],
];
const MODIFIER_CODES = /^(Control|Alt|Shift|Meta|OS)(Left|Right)?$/;
// Keys that are safe as a global hotkey without a modifier.
const STANDALONE = /^(F\d{1,2}|Pause|ScrollLock|Insert)$/;

/** KeyboardEvent -> Tauri accelerator ("Ctrl+Alt+KeyM"); null while only modifiers are down. */
export function toAccelerator(e: Pick<KeyboardEvent, "ctrlKey" | "altKey" | "shiftKey" | "metaKey" | "code">): string | null {
  if (MODIFIER_CODES.test(e.code)) return null;
  const mods = [e.ctrlKey && "Ctrl", e.altKey && "Alt", e.shiftKey && "Shift", e.metaKey && "Super"].filter(Boolean);
  return [...mods, e.code].join("+");
}

const KEY_LABEL: Record<string, string> = {
  Period: ".", Comma: ",", Slash: "/", Backslash: "\\", Semicolon: ";", Quote: "'", Backquote: "`",
  BracketLeft: "[", BracketRight: "]", Minus: "-", Equal: "=", Space: "Space",
};
export function label(accel: string): string {
  if (!accel) return "none";
  return accel.split("+").map((t) => KEY_LABEL[t] ?? t.replace(/^Key|^Digit/, "")).join(" + ");
}

export default function Hotkeys() {
  const [keys, setKeys] = useState<Keys | null>(null);
  const [status, setStatus] = useState<Status>({});
  const [recording, setRecording] = useState<string | null>(null);
  const [msg, setMsg] = useState("");

  const apply = async (k: Keys) => {
    if (inTauri) setStatus(await invoke<Status>("apply_hotkeys", { hotkeys: k }));
  };

  useEffect(() => {
    api("/api/settings").then((cfg) => { setKeys(cfg.hotkeys); apply(cfg.hotkeys); }, (e) => setMsg(e.message));
  }, []);

  const save = async (action: string, accel: string) => {
    const next = { ...keys!, [action]: accel };
    const clash = Object.entries(next).find(([a, k]) => a !== action && k && k === accel);
    if (clash) { setMsg(`${label(accel)} is already used for "${clash[0]}"`); await apply(keys!); return; }
    try {
      const cfg = await api("/api/settings", { method: "PATCH", body: JSON.stringify({ hotkeys: { [action]: accel } }) });
      setKeys(cfg.hotkeys);
      await apply(cfg.hotkeys);
      setMsg(`${action} saved`);
    } catch (e: any) { setMsg(`error: ${e.message}`); await apply(keys!); }
  };

  // While recording, every global hotkey is released, or Windows would swallow the very combo we want.
  useEffect(() => {
    if (!recording) return;
    if (inTauri) invoke("apply_hotkeys", { hotkeys: {} });
    const onKey = (e: KeyboardEvent) => {
      e.preventDefault();
      e.stopPropagation();
      if (e.code === "Escape") { setRecording(null); apply(keys!); return; }
      if ((e.code === "Backspace" || e.code === "Delete") && !(e.ctrlKey || e.altKey || e.shiftKey || e.metaKey)) {
        setRecording(null); save(recording, ""); return;
      }
      const accel = toAccelerator(e);
      if (!accel) return; // only modifiers so far
      if (!accel.includes("+") && !STANDALONE.test(e.code)) {
        setMsg("Use at least one modifier (Ctrl, Alt, Shift, Win), or an F-key.");
        return;
      }
      setRecording(null);
      save(recording, accel);
    };
    addEventListener("keydown", onKey, true);
    return () => removeEventListener("keydown", onKey, true);
  }, [recording]);

  if (!keys) return msg ? <p className="iw-mono">{msg}</p> : <Shard compact label="Loading the hotkeys" />;
  return (
    <div className="stack">
      <Panel title="Shortcuts" index="§04.1" meta="click, then press the combination · esc cancels · backspace clears">
        {msg && <p className="msg"><Tag tone={msg.startsWith("error") || msg.includes("already used") ? "err"
          : msg.startsWith("Use at least") ? "warn" : "ok"} /> {msg}</p>}
        <Table rows={ACTIONS} rowKey={(a) => a[0]} columns={[
          { key: "title", label: "Action", render: ([, title, hint]) => <><div className="cell-strong">{title}</div>
            <div className="iw-body-sm">{hint}</div></> },
          { key: "keys", label: "Shortcut", render: ([action]) => (
            <Button size="sm" className={`keycap ${recording === action ? "keycap--rec" : ""}`}
              onClick={() => setRecording(recording === action ? null : action)}>
              {recording === action ? "press keys" : label(keys[action])}
            </Button>) },
          { key: "status", label: "Status", render: ([action]) => status[action]
            ? <><Tag tone="err" /> <span className="iw-body-sm">{status[action]}</span></>
            : !keys[action] ? <Tag tone="idle">NONE</Tag>
            : inTauri ? <Tag tone="ok">ACTIVE</Tag> : <Tag tone="idle">SAVED</Tag> },
        ]} />
        {!inTauri && <p className="iw-body-sm hint-line">The desktop app applies hotkeys; this page only saves them.</p>}
      </Panel>
    </div>
  );
}
