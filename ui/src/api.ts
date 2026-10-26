// Client for ah-core's local API (7.2). Inside Tauri the API URL and token come from the shell; in a plain
// browser (dev) the Vite server proxies /core to ah-core and adds the token itself (vite.config.ts).
import { invoke } from "@tauri-apps/api/core";

export const inTauri = "__TAURI_INTERNALS__" in window;

type CoreInfo = { api: string; token: string };
let info: Promise<CoreInfo> | null = null;

export function coreInfo(): Promise<CoreInfo> {
  if (!info) {
    info = inTauri ? invoke<CoreInfo>("core_info") : Promise.resolve({ api: "/core", token: "" });
  }
  return info;
}

export async function api<T = any>(path: string, init: RequestInit = {}): Promise<T> {
  const { api, token } = await coreInfo();
  const res = await fetch(api + path, {
    ...init,
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", ...(init.headers ?? {}) },
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error ?? res.statusText);
  return body as T;
}

/** GET /api/events (the live bus) until `signal` aborts: each event to `on`. Reconnects after a drop. */
export async function listen(on: (ev: any) => void, signal: AbortSignal): Promise<void> {
  while (!signal.aborted) {
    try {
      const { api, token } = await coreInfo();
      const res = await fetch(api + "/api/events", { headers: { Authorization: `Bearer ${token}` }, signal });
      const reader = res.body!.pipeThrough(new TextDecoderStream()).getReader();
      let buf = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += value;
        let i;
        while ((i = buf.indexOf("\n\n")) >= 0) {
          const ev = buf.slice(0, i);
          buf = buf.slice(i + 2);
          if (ev.startsWith("data:")) { try { on(JSON.parse(ev.slice(5))); } catch { /* keep-alive or partial */ } }
        }
      }
    } catch { /* aborted, or ah-core restarting */ }
    if (!signal.aborted) await new Promise((r) => setTimeout(r, 2000));
  }
}

/** POSTs and yields each SSE `data:` JSON object (used by /api/chat). */
export async function* sse(path: string, payload: unknown): AsyncGenerator<any> {
  const { api, token } = await coreInfo();
  const res = await fetch(api + path, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok || !res.body) throw new Error(`${res.status}`);
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buf += value;
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const ev = buf.slice(0, i);
      buf = buf.slice(i + 2);
      if (ev.startsWith("data:")) yield JSON.parse(ev.slice(5));
    }
  }
}
