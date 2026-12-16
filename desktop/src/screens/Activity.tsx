import { useEffect, useMemo, useState } from "react";
import { api, type AuditEntry } from "../api";
import { Badge, ErrorBox, fmtDate } from "../components/ui";

function who(actor: string) {
  if (actor.startsWith("ca:")) return { tone: "green", label: actor.slice(3) || "CA" };
  if (/model|ministral|agent|ai/i.test(actor)) return { tone: "indigo", label: "AI" };
  return { tone: "grey", label: actor };
}

function describe(e: AuditEntry): string {
  const d = e.details ?? {};
  if (e.action === "model_changed") {
    const to = (d.to ?? {}) as { model?: string; provider?: string; url?: string };
    return `${d.reset ? "back to the default: " : ""}${to.model ?? "?"} (${to.provider ?? "?"} at ${to.url ?? "?"})`;
  }
  const bits: string[] = [];
  for (const k of ["batch_id", "line_no", "chosen", "ledger", "name", "group", "status", "company", "source_file", "count", "reviewer"]) {
    if (d[k] !== undefined && d[k] !== null && d[k] !== "") bits.push(`${k.replace(/_/g, " ")}: ${typeof d[k] === "object" ? JSON.stringify(d[k]) : d[k]}`);
  }
  if (bits.length === 0) {  // fall back to the entry's first simple fields
    for (const [k, v] of Object.entries(d)) {
      if (bits.length >= 4) break;
      if (v !== null && typeof v !== "object" && String(v).length < 80) bits.push(`${k.replace(/_/g, " ")}: ${v}`);
    }
  }
  return bits.join(" · ");
}

export function Activity() {
  const [entries, setEntries] = useState<AuditEntry[] | null>(null);
  const [verify, setVerify] = useState<{ ok: boolean; problems: string[] } | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<number | null>(null);

  useEffect(() => { api.audit(1000).then((e) => setEntries(e.slice().reverse())).catch(setError); }, []);
  const shown = useMemo(() => {
    const w = q.toLowerCase();
    return (entries ?? []).filter((e) => !w || `${e.actor} ${e.action} ${JSON.stringify(e.details)}`.toLowerCase().includes(w));
  }, [entries, q]);

  return (
    <div className="stack">
      <div className="card">
        <div className="row wrap">
          <div><h2 style={{ margin: 0 }}>Who did what, and when</h2>
            <div className="small muted">Every action by the AI and by the office is written here. Each entry is chained to the one before, so any change shows up.</div></div>
          <span className="spacer" />
          <button className="btn secondary" onClick={() => api.auditVerify().then(setVerify).catch(setError)}>Check log intact</button>
        </div>
        {verify && (verify.ok ? <div className="ok-box small" style={{ marginTop: 10 }}>✓ The log is intact: no entry was changed or removed.</div> :
          <div className="error-box" style={{ marginTop: 10 }}><b>The log has been changed.</b><ul>{verify.problems.map((p, i) => <li key={i}>{p}</li>)}</ul></div>)}
      </div>
      <ErrorBox error={error} />
      <div className="card flush">
        <div className="row" style={{ padding: "12px 16px" }}>
          <span className="small muted">{entries ? `${shown.length} of ${entries.length} entries, newest first` : "Loading…"}</span><span className="spacer" />
          <input className="text" style={{ width: 280 }} placeholder="Search (ledger, line, person…)" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        <table className="grid">
          <thead><tr><th>#</th><th>When</th><th>Who</th><th>What</th><th>Details</th></tr></thead>
          <tbody>{shown.slice(0, 500).map((e) => {
            const w = who(e.actor);
            return (
              <tr key={e.seq} onClick={() => setOpen(open === e.seq ? null : e.seq)} style={{ cursor: "pointer" }}>
                <td className="muted">{e.seq}</td>
                <td style={{ whiteSpace: "nowrap" }}>{fmtDate(e.ts)}</td>
                <td><Badge tone={w.tone}>{w.label}</Badge></td>
                <td>{e.action.replace(/_/g, " ")}</td>
                <td className="small">{open === e.seq ? <pre className="mono" style={{ whiteSpace: "pre-wrap", margin: 0 }}>{JSON.stringify(e.details, null, 2)}</pre> : describe(e)}</td>
              </tr>);
          })}</tbody>
        </table>
      </div>
    </div>
  );
}
