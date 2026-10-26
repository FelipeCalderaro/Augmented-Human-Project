// Inkwright components (index.d.ts of the design system), as plain React over inkwright.css.
import type { ButtonHTMLAttributes, InputHTMLAttributes, ReactNode } from "react";

type BtnProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "secondary" | "ghost" | "danger"; size?: "sm" | "md"; kbd?: string;
};
export function Button({ variant = "secondary", size = "md", kbd, className = "", children, ...rest }: BtnProps) {
  const cls = ["iw-btn", variant !== "secondary" && `iw-btn--${variant}`, size === "sm" && "iw-btn--sm", className]
    .filter(Boolean).join(" ");
  return <button className={cls} {...rest}>{children}{kbd && <span className="iw-kbd">{kbd}</span>}</button>;
}

export type Tone = "ok" | "run" | "idle" | "warn" | "err" | "plain";
const TONE_WORD: Record<Tone, string> = { ok: "OK", run: "RUN", idle: "SKIP", warn: "WARN", err: "ERR", plain: "" };
/** Status is a bracketed word; color only reinforces it. */
export function Tag({ tone = "plain", children }: { tone?: Tone; children?: string }) {
  return <span className={`iw-tag ${tone === "plain" ? "" : `iw-tag--${tone}`}`}>[{children ?? TONE_WORD[tone]}]</span>;
}

export function Panel({ title, index, meta, actions, children }:
  { title: string; index?: string; meta?: ReactNode; actions?: ReactNode; children: ReactNode }) {
  return (
    <section className="iw-panel">
      <header className="iw-panel__head">
        <div className="iw-panel__title">
          {index && <span className="iw-panel__index">{index}</span>}
          <span className="iw-panel__name">{title}</span>
          {meta && <span className="iw-panel__meta">{meta}</span>}
        </div>
        {actions && <div className="iw-panel__actions">{actions}</div>}
      </header>
      <div className="iw-panel__body">{children}</div>
    </section>
  );
}

type FieldProps = InputHTMLAttributes<HTMLInputElement> & { label?: string; hint?: string; error?: string; prefix?: string; suffix?: string; mono?: boolean };
export function Field({ label, hint, error, prefix, suffix, mono, className = "", ...rest }: FieldProps) {
  return (
    <label className={`iw-field ${error ? "iw-field--error" : ""} ${className}`}>
      {label && <span className="iw-eyebrow">{label}</span>}
      <span className="iw-field__box">
        {prefix && <span className="iw-field__prefix">{prefix}</span>}
        <input className={`iw-field__input ${mono ? "iw-field__input--mono" : ""}`} {...rest} />
        {suffix && <span className="iw-field__prefix iw-field__suffix">{suffix}</span>}
      </span>
      {(error || hint) && <span className="iw-field__hint">{error ?? hint}</span>}
    </label>
  );
}

/** Native <select> (keyboard, screen readers and type-to-find for free) in the field box, with a chevron. */
export function Select({ label, value, onChange, options, hint, ariaLabel }: {
  label?: string; value: string; onChange: (v: string) => void; options: [string, string][]; hint?: string; ariaLabel?: string;
}) {
  const known = options.some(([v]) => v === value);
  return (
    <label className="iw-field">
      {label && <span className="iw-eyebrow">{label}</span>}
      <span className="iw-field__box iw-select-box">
        <select className="iw-field__input iw-select" value={value} aria-label={ariaLabel ?? label}
          onChange={(e) => onChange(e.target.value)}>
          {!known && <option value={value}>{value || "—"}</option>}
          {options.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      </span>
      {hint && <span className="iw-field__hint">{hint}</span>}
    </label>
  );
}

/** On/off, as a switch: one control, its state readable at a glance and by screen readers. */
export function Switch({ checked, onChange, label }: { checked: boolean; onChange: (v: boolean) => void; label: string }) {
  return (
    <button type="button" role="switch" aria-checked={checked} aria-label={label} className="iw-switch" onClick={() => onChange(!checked)}>
      <span className="iw-switch__track"><span className="iw-switch__knob" /></span>
      <span className="iw-switch__text">{checked ? "On" : "Off"}</span>
    </button>
  );
}

export function Segmented<T extends string>({ options, value, onChange, label }:
  { options: { value: T; label?: string }[]; value: T; onChange: (v: T) => void; label: string }) {
  return (
    <div className="iw-seg" role="radiogroup" aria-label={label}>
      {options.map((o) => (
        <button key={o.value} className="iw-seg__opt" role="radio" aria-checked={o.value === value}
          onClick={() => onChange(o.value)}>{o.label ?? o.value}</button>))}
    </div>
  );
}

/** 24 cells. Cells past `warnAt` go yellow, past 1.0 red: for budgets (VRAM against Game and Desk). */
export function Meter({ label, value, detail, warnAt = 1 }: { label: string; value: number; detail?: string; warnAt?: number }) {
  const on = Math.min(24, Math.round(value * 24));
  return (
    <div className="iw-meter">
      <div className="iw-meter__head"><span className="iw-eyebrow">{label}</span>
        <span className="iw-meter__pct">{Math.round(value * 100)}%</span></div>
      <div className="iw-meter__cells">{Array.from({ length: 24 }, (_, i) => (
        <span key={i} className={`iw-meter__cell ${i < on ? (value > 1 ? "iw-meter__cell--over" : value > warnAt ? "iw-meter__cell--warn" : "iw-meter__cell--on") : ""}`} />))}
      </div>
      {detail && <span className="iw-field__hint">{detail}</span>}
    </div>
  );
}

export function Table<R>({ columns, rows, rowKey, activeRow }: {
  columns: { key: string; label: string; align?: "num"; mono?: boolean; render?: (row: R) => ReactNode }[];
  rows: R[]; rowKey: (r: R) => string; activeRow?: (r: R) => boolean;
}) {
  return (
    <div className="iw-table-wrap">
      <table className="iw-table">
        <thead><tr>{columns.map((c) => <th key={c.key} className={c.align === "num" ? "iw-num" : ""}>{c.label}</th>)}</tr></thead>
        <tbody>{rows.map((r) => (
          <tr key={rowKey(r)} className={activeRow?.(r) ? "iw-row--active" : ""}>
            {columns.map((c) => (
              <td key={c.key} className={c.align === "num" ? "iw-num" : c.mono ? "iw-code" : ""}>
                {c.render ? c.render(r) : String((r as any)[c.key] ?? "")}
              </td>))}
          </tr>))}
        </tbody>
      </table>
    </div>
  );
}
