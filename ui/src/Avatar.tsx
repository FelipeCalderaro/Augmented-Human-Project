// Avatar window (6.21): joins the room as the desk participant, plays the persona's audio, drives the orb.
import { useEffect, useRef, useState } from "react";
import {
  LiveKitRoom, RoomAudioRenderer, useLocalParticipant, useParticipantAttributes, useRoomContext,
  useTrackVolume, useVoiceAssistant,
} from "@livekit/components-react";
import { api, inTauri } from "./api";
import { createOrb, type AvatarRenderer, type AgentState } from "./orb";
import { Button, Tag } from "./ds";
import { applyTheme } from "./Settings";

type Conn = { url: string; token: string };

export default function Avatar() {
  const [conn, setConn] = useState<Conn | null>(null);
  const [err, setErr] = useState("");

  const fetchToken = () =>
    api<Conn>("/api/livekit/token", { method: "POST" }).then(setConn, (e) => {
      setErr(String(e.message ?? e));
      setTimeout(fetchToken, 2000); // ah-core may still be starting
    });
  useEffect(() => {
    fetchToken();
    api("/api/settings").then((c) => applyTheme(c.ui?.theme), () => {});
  }, []);

  if (!conn) return <div className="avatar-status">{err ? `waiting for ah-core: ${err}` : "connecting…"}</div>;
  return (
    <LiveKitRoom
      serverUrl={conn.url}
      token={conn.token}
      connect
      // CAP-09: Chromium's echo canceller needs the agent's audio played in this same page (6.2).
      audio={{ echoCancellation: true, noiseSuppression: true, autoGainControl: false }}
      options={{ adaptiveStream: false, dynacast: false }}
      onDisconnected={() => { setConn(null); setTimeout(fetchToken, 1000); }} // AVT-02: reconnect
    >
      <RoomAudioRenderer />
      <AgentView />
    </LiveKitRoom>
  );
}

/** Press and move more than 4 px: the OS drags the whole frameless window. Press and release in place:
 * a click (AVT-06, opens a conversation window). The window remembers where it was left (AVT-01). */
function dragOrClick(onClick: () => void) {
  let start: { x: number; y: number } | null = null;
  return {
    onPointerDown: (e: React.PointerEvent) => { if (e.button === 0) start = { x: e.screenX, y: e.screenY }; },
    onPointerMove: (e: React.PointerEvent) => {
      if (!start || Math.hypot(e.screenX - start.x, e.screenY - start.y) < 4) return;
      start = null;
      if (inTauri) import("@tauri-apps/api/window").then(({ getCurrentWindow }) => getCurrentWindow().startDragging());
    },
    onPointerUp: () => { if (start) onClick(); start = null; },
  };
}

function AgentView() {
  const room = useRoomContext();
  const canvas = useRef<HTMLCanvasElement>(null);
  const sphere = useRef<AvatarRenderer | null>(null);
  const [caption, setCaption] = useState<string | undefined>();
  const [muted, setMuted] = useState(false);
  const { agent, audioTrack, state: lkState } = useVoiceAssistant();
  const { attributes } = useParticipantAttributes({ participant: agent });
  const { microphoneTrack } = useLocalParticipant();
  const agentLevel = useTrackVolume(audioTrack); // AVT-05: analyser on what is actually heard
  const micLevel = useTrackVolume(microphoneTrack?.track as any);

  useEffect(() => {
    sphere.current = createOrb(canvas.current!, setCaption);
    // The orb wears the active persona's color; a persona switch re-tints it within a few seconds.
    const tint = () => api("/health").then((h) => h.persona?.color && sphere.current?.setTint(h.persona.color), () => {});
    tint();
    const t = setInterval(tint, 5000);
    return () => { clearInterval(t); sphere.current?.dispose(); };
  }, []);

  const forced = new URLSearchParams(location.search).get("state"); // dev: preview a state
  const state = (forced ?? (muted ? "muted" : attributes?.["ah.state"] ?? (lkState === "speaking" ? "speaking" : "idle"))) as AgentState;
  useEffect(() => { sphere.current?.setState(agent || forced ? state : "error"); }, [state, agent]);
  useEffect(() => { sphere.current?.setLevel(state === "speaking" ? agentLevel : state === "listening" ? micLevel : 0); },
    [agentLevel, micLevel, state]);

  // ah.events text stream (7.1); unknown types are ignored.
  useEffect(() => {
    const handler = async (reader: any) => {
      const ev = JSON.parse(await reader.readAll());
      if (ev.type === "emotion") sphere.current?.setEmotion(ev.name, ev.intensity ?? 1);
      else if (ev.type === "caption") setCaption(ev.text);
      else if (ev.type === "tool") setCaption(ev.phase === "start" ? ev.label : undefined);
    };
    room.registerTextStreamHandler("ah.events", handler);
    return () => room.unregisterTextStreamHandler("ah.events");
  }, [room]);

  const rpc = (method: string, payload: unknown) =>
    agent && room.localParticipant.performRpc({ destinationIdentity: agent.identity, method,
      payload: typeof payload === "string" ? payload : JSON.stringify(payload) }).catch(() => {});

  const setMute = async (m: boolean) => {
    await room.localParticipant.setMicrophoneEnabled(!m); // DM-04: the mic track itself
    setMuted(m);
    rpc("ah.control", m ? "mute" : "unmute");
  };

  // AVT-06: focus and push-to-talk feed the addressing policy.
  useEffect(() => {
    const f = () => rpc("ah.focus", { focused: document.hasFocus() });
    addEventListener("focus", f);
    addEventListener("blur", f);
    return () => { removeEventListener("focus", f); removeEventListener("blur", f); };
  }, [agent]);

  // Global hotkeys and tray items arrive from the shell (SUP-03, SUP-04).
  useEffect(() => {
    if (!inTauri) return;
    let un: (() => void) | undefined;
    import("@tauri-apps/api/event").then(({ listen }) =>
      listen<{ action: string; down?: boolean }>("shell", ({ payload }) => {
        if (payload.action === "mute_toggle") setMute(!muted);
        else if (payload.action === "stop") rpc("ah.control", "stop");
        else if (payload.action === "new_conversation") rpc("ah.control", "new_conversation");
        else if (payload.action === "ptt") rpc("ah.ptt", { down: payload.down });
      }).then((u) => (un = u)));
    return () => un?.();
  }, [agent, muted]);

  return (
    <div className="avatar iw-root"
      onMouseMove={(e) => sphere.current?.lookAt((e.clientX / innerWidth) * 2 - 1, (e.clientY / innerHeight) * 2 - 1)}>
      <canvas ref={canvas} className="sphere" {...dragOrClick(() => rpc("ah.click", {}))} />
      {state === "muted" && <div className="slash" />}
      {caption && <div className="caption">{caption}</div>}
      <div className="controls">
        <Button size="sm" variant="ghost" onClick={() => setMute(!muted)} title="Mute (Ctrl+Alt+M)">{muted ? "Unmute" : "Mute"}</Button>
        <Button size="sm" variant="ghost" onClick={() => rpc("ah.control", "stop")} title="Stop speaking (Ctrl+Alt+.)">Stop</Button>
        <Tag tone={state === "error" ? "err" : state === "speaking" || state === "listening" ? "ok" : state === "working" || state === "thinking" ? "run" : "idle"}>
          {state.toUpperCase()}</Tag>
      </div>
    </div>
  );
}
