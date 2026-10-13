// Client for ah-core's local API (7.2). Inside Tauri the API URL and token come from the shell;
// in a plain browser (dev) they come from ?api=&token= query parameters.
import { invoke } from "@tauri-apps/api/core";

export const inTauri = "__TAURI_INTERNALS__" in window;

type CoreInfo = { api: string; token: string };
let info: Promise<CoreInfo> | null = null;

export function coreInfo(): Promise<CoreInfo> {
  if (!info) {
    const q = new URLSearchParams(location.search);
    info = inTauri
      ? invoke<CoreInfo>("core_info")
      : Promise.resolve({ api: q.get("api") ?? "http://127.0.0.1:8766", token: q.get("token") ?? "" });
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
