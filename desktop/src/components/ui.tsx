import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ApiError, type BatchStatus, type Ledger, type Source } from "../api";

export function Badge({ tone, children, title }: { tone: string; children: ReactNode; title?: string }) {
  return <span className={`badge ${tone}`} title={title}>{children}</span>;
}

const SOURCE: Record<Source, { tone: string; label: string; help: string }> = {
  rule: { tone: "green", label: "Rule", help: "Learned from the CA's earlier decision; no review needed" },
  name: { tone: "blue", label: "Name", help: "Code found the ledger the narration names; review" },
  model: { tone: "indigo", label: "AI", help: "Ministral chose this ledger; always review" },
  none: { tone: "grey", label: "None", help: "The model wasn't available; map it again or choose a ledger" },
  pending: { tone: "grey", label: "Pending", help: "Not mapped yet" },
};
export function SourceBadge({ source }: { source: Source }) {
  const s = SOURCE[source] ?? SOURCE.pending;
  return <Badge tone={s.tone} title={s.help}>{s.label}</Badge>;
}

export const STATUS: Record<BatchStatus, { tone: string; label: string }> = {
  mapping: { tone: "indigo", label: "Mapping" },
  proposed: { tone: "amber", label: "To review" },
  shadow_posted: { tone: "blue", label: "In copy: check Tally" },
  approved: { tone: "amber", label: "Approved: post live" },
  posted: { tone: "green", label: "Posted" },
  post_failed: { tone: "red", label: "Post failed: locked" },
};
export function StatusBadge({ status }: { status: BatchStatus }) {
  const s = STATUS[status] ?? { tone: "grey", label: status };
  return <Badge tone={s.tone}>{s.label}</Badge>;
}

/** Shows {detail, problems[]}: detail as the title, problems as a list. */
export function ErrorBox({ error, onClose }: { error: unknown; onClose?: () => void }) {
  if (!error) return null;
  const e = error instanceof ApiError ? error : new ApiError(-1, String((error as Error)?.message ?? error));
  return (
    <div className="error-box" role="alert">
      <div className="row">
        <b>{e.detail}</b>
        {e.status === 409 && <span className="small">(not allowed in this state)</span>}
        <span className="spacer" />
        {onClose && <button className="btn ghost small" onClick={onClose} aria-label="Dismiss">✕</button>}
      </div>
      {e.problems.length > 0 && <ul>{e.problems.map((p, i) => <li key={i}>{p}</li>)}</ul>}
    </div>
  );
}

export function Modal({ title, children, onClose, actions }: {
  title: ReactNode; children: ReactNode; onClose: () => void; actions?: ReactNode;
}) {
  useEffect(() => {
    const k = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  return (
    <div className="modal-back" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal" role="dialog" aria-modal="true">
        <h2>{title}</h2>
        {children}
        {actions && <div className="actions">{actions}</div>}
      </div>
    </div>
  );
}

/** Searchable ledger list. Enter picks the highlighted ledger, Escape closes. */
export function LedgerPicker({ ledgers, value, onPick, onCancel, autoFocus }: {
  ledgers: Ledger[]; value: string | null; onPick: (name: string) => void; onCancel?: () => void; autoFocus?: boolean;
}) {
  const [q, setQ] = useState("");
  const [hi, setHi] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => { if (autoFocus) input.current?.focus(); }, [autoFocus]);
  const list = useMemo(() => {
    const words = q.toLowerCase().split(/\s+/).filter(Boolean);
    return ledgers.filter((l) => words.every((w) => `${l.name} ${l.group}`.toLowerCase().includes(w))).slice(0, 60);
  }, [q, ledgers]);
  useEffect(() => setHi(0), [q]);
  return (
    <div className="picker">
      <input ref={input} className="text" placeholder={value ? `Search… (now: ${value})` : "Search ledgers…"} value={q}
        onChange={(e) => setQ(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown") { e.preventDefault(); setHi((h) => Math.min(h + 1, list.length - 1)); }
          else if (e.key === "ArrowUp") { e.preventDefault(); setHi((h) => Math.max(h - 1, 0)); }
          else if (e.key === "Enter" && list[hi]) { e.preventDefault(); onPick(list[hi].name); }
          else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); onCancel?.(); }
        }} />
      <div className="picker-list">
        {list.length === 0 && <div className="small muted" style={{ padding: 10 }}>No ledger matches. Create a new one instead.</div>}
        {list.map((l, i) => (
          <button key={l.name} className={i === hi ? "hi" : ""} onMouseDown={(e) => { e.preventDefault(); onPick(l.name); }}>
            <span>{l.name}</span><span className="small muted">{l.group}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

export function Toast({ text, onDone }: { text: string; onDone: () => void }) {
  useEffect(() => { const t = setTimeout(onDone, 5000); return () => clearTimeout(t); }, [text, onDone]);
  return <div className="toast" role="status">{text}</div>;
}

export function fmtDate(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso.length === 10 ? `${iso}T00:00:00` : iso);
  if (Number.isNaN(d.getTime())) return iso;
  return iso.length === 10
    ? d.toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" })
    : d.toLocaleString("en-IN", { day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
}
