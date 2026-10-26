// v1 avatar (6.21): the persona as a thinking orb (thinking-orbs, MIT, Jakub Antalik) in the persona's color.
// Uses the library's portable geometry (MODE_FRAMES) and painter, drawn at its tuned 64 px design and
// scaled by the canvas transform, so the dots stay crisp at avatar size. Implements AVT-03.
import { MODE_FRAMES, paintFrame, resolvePreset, type OrbState } from "thinking-orbs/engine";

export type AgentState = "idle" | "listening" | "thinking" | "speaking" | "working" | "approval" | "muted" | "error"
  | "discord" | "away" | "gaming" | "quiet";
export const ORB_ANIMATIONS: OrbState[] = ["breathing", "listening", "weaving", "composing", "working", "shaping",
  "solving", "searching", "connecting"];
/** avatar.orb in config: per state, any of these; color "" (or missing) = the persona's color. */
export type OrbLook = { animation?: OrbState; speed?: number; color?: string; opacity?: number };

export interface AvatarRenderer {
  setState(state: AgentState): void;
  configure(overrides: Record<string, OrbLook>): void;
  setLevel(rms: number): void;
  setViseme(viseme: string, weight: number): void;
  setEmotion(name: string, intensity: number): void;
  setCaption(text?: string): void;
  lookAt(x: number, y: number): void;
  setTint(hex: string): void;
  dispose(): void;
}

type RGB = { r: number; g: number; b: number };
const AMBER: RGB = { r: 255, g: 176, b: 32 };
const MUTED: RGB = { r: 140, g: 136, b: 130 };
const ERROR: RGB = { r: 255, g: 40, b: 40 };

const DISCORD: RGB = { r: 88, g: 101, b: 242 };

type Look = { orb: OrbState; speed: number; tint?: RGB; alpha: number };
// The agent's states (6.8) -> orb animation, speed, and whether it wears the persona's color. The last four are
// kinds of idle the backend reports (session._resting_state) or the Discord call. Overridable: avatar.orb.
export const DEFAULT_LOOK: Record<AgentState, Look> = {
  idle: { orb: "breathing", speed: 0.6, alpha: 0.85 },
  listening: { orb: "listening", speed: 1, alpha: 1 },
  thinking: { orb: "weaving", speed: 1, alpha: 1 },
  speaking: { orb: "composing", speed: 1, alpha: 1 },
  working: { orb: "working", speed: 1, alpha: 1 },
  approval: { orb: "shaping", speed: 0.8, tint: AMBER, alpha: 1 },
  muted: { orb: "breathing", speed: 0.25, tint: MUTED, alpha: 0.45 },
  error: { orb: "solving", speed: 1.6, tint: ERROR, alpha: 1 },
  discord: { orb: "connecting", speed: 0.7, tint: DISCORD, alpha: 0.9 },
  away: { orb: "breathing", speed: 0.35, alpha: 0.55 },
  gaming: { orb: "breathing", speed: 0.3, alpha: 0.35 },
  quiet: { orb: "breathing", speed: 0.15, alpha: 0.3 },
};
let LOOK: Record<AgentState, Look> = { ...DEFAULT_LOOK };

/** Defaults with the user's overrides on top; a bad value is ignored, never fatal. */
export function mergeLooks(overrides: Record<string, OrbLook>): Record<AgentState, Look> {
  const out = { ...DEFAULT_LOOK };
  for (const [state, o] of Object.entries(overrides ?? {})) {
    const d = out[state as AgentState];
    if (!d || !o) continue;
    out[state as AgentState] = {
      orb: o.animation && ORB_ANIMATIONS.includes(o.animation) ? o.animation : d.orb,
      speed: typeof o.speed === "number" && o.speed >= 0 ? o.speed : d.speed,
      alpha: typeof o.opacity === "number" ? Math.min(1, Math.max(0.05, o.opacity)) : d.alpha,
      tint: o.color === "" ? undefined : o.color && /^#[0-9a-f]{6}$/i.test(o.color) ? hexToRgb(o.color) : d.tint,
    };
  }
  return out;
}
// Emotion tags (6.11) nudge the persona's color: [hue degrees, lightness points].
const EMOTION_NUDGE: Record<string, [number, number]> = {
  warm: [6, 4], happy: [10, 8], amused: [12, 6], curious: [-8, 4], concerned: [-14, -4],
  serious: [-4, -10], sad: [-24, -8], neutral: [0, 0],
};

const DESIGN = 64; // the library's tuned size; we scale up from it

export function hexToRgb(hex: string): RGB {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex.trim());
  const n = m ? parseInt(m[1], 16) : 0xff4f3a;
  return { r: n >> 16, g: (n >> 8) & 255, b: n & 255 };
}

function nudge({ r, g, b }: RGB, dh: number, dl: number): RGB {
  // RGB -> HSL, shift, back. Small and good enough for a tint.
  const [R, G, B] = [r / 255, g / 255, b / 255];
  const max = Math.max(R, G, B), min = Math.min(R, G, B), l = (max + min) / 2, d = max - min;
  let h = 0, s = 0;
  if (d) {
    s = d / (1 - Math.abs(2 * l - 1));
    h = max === R ? ((G - B) / d) % 6 : max === G ? (B - R) / d + 2 : (R - G) / d + 4;
    h *= 60;
  }
  h = (h + dh + 360) % 360;
  const L = Math.min(1, Math.max(0, l + dl / 100)), C = (1 - Math.abs(2 * L - 1)) * s, X = C * (1 - Math.abs(((h / 60) % 2) - 1));
  const [r1, g1, b1] = h < 60 ? [C, X, 0] : h < 120 ? [X, C, 0] : h < 180 ? [0, C, X] : h < 240 ? [0, X, C] : h < 300 ? [X, 0, C] : [C, 0, X];
  const m = L - C / 2;
  return { r: Math.round((r1 + m) * 255), g: Math.round((g1 + m) * 255), b: Math.round((b1 + m) * 255) };
}

export function createOrb(canvas: HTMLCanvasElement, onCaption: (t?: string) => void): AvatarRenderer {
  const ctx = canvas.getContext("2d")!;
  let state: AgentState = "idle";
  let level = 0, smooth = 0, t = 0, last = performance.now(), drawn = 0, raf = 0;
  let base = hexToRgb("#ff4f3a"), emotion = base, emotionName = "neutral";
  let look = { x: 0, y: 0 };

  const frame = (now: number) => {
    raf = requestAnimationFrame(frame);
    // AVT-04: 60 fps while speaking, 30 otherwise, nothing while hidden.
    const minDt = state === "speaking" || state === "listening" ? 1000 / 60 : 1000 / 30;
    if (document.hidden || now - drawn < minDt - 1) { last = now; return; }
    drawn = now;
    const L = LOOK[state];
    const { mode, speed, opts } = resolvePreset(L.orb, DESIGN);
    smooth += (level - smooth) * 0.3;
    // Audio drives the animation: louder speech/mic -> faster motion and a slight swell.
    t += ((now - last) / 1000) * speed * L.speed * (1 + smooth * 2.5);
    last = now;

    const dpr = devicePixelRatio || 1;
    const css = Math.min(canvas.clientWidth, canvas.clientHeight);
    if (canvas.width !== Math.round(canvas.clientWidth * dpr) || canvas.height !== Math.round(canvas.clientHeight * dpr)) {
      canvas.width = Math.round(canvas.clientWidth * dpr);
      canvas.height = Math.round(canvas.clientHeight * dpr);
    }
    const k = ((css * 0.8) / DESIGN) * (1 + smooth * 0.12) * dpr;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.setTransform(k, 0, 0, k,
      canvas.width / 2 - (DESIGN / 2) * k + look.x * 6 * dpr,
      canvas.height / 2 - (DESIGN / 2) * k + look.y * 6 * dpr);
    const flicker = state === "error" && Math.sin(now / 25) > 0 ? 0.4 : 1;
    ctx.globalAlpha = L.alpha * flicker;
    const tint = L.tint ?? (state === "speaking" || state === "idle" ? emotion : base);
    paintFrame(ctx, MODE_FRAMES[mode](DESIGN, t, opts), true, tint);
  };
  raf = requestAnimationFrame(frame);

  const applyEmotion = () => {
    const [dh, dl] = EMOTION_NUDGE[emotionName] ?? [0, 0];
    emotion = nudge(base, dh, dl);
  };
  return {
    setState: (s) => { state = LOOK[s] ? s : "idle"; },
    configure: (overrides) => { LOOK = mergeLooks(overrides); },
    setLevel: (rms) => { level = Math.min(1, rms * 3); },
    setViseme: () => {}, // no mouth on the orb; VRM uses visemes (6.21 v2)
    setEmotion: (name) => { emotionName = name; applyEmotion(); },
    setCaption: onCaption,
    lookAt: (x, y) => { look = { x, y }; },
    setTint: (hex) => { base = hexToRgb(hex); applyEmotion(); },
    dispose: () => cancelAnimationFrame(raf),
  };
}
