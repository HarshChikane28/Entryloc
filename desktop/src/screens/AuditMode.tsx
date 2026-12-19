import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api, type JtPreview, type JtRunItem } from "../api";
import { useApp } from "../context";
import { Badge, ErrorBox, Modal, fmtDate } from "../components/ui";
import { COMPLETENESS, sourceLabel } from "../jt";

const STATUS_TONE: Record<string, string> = { loading: "indigo", loaded: "blue", tested: "green", failed: "red" };

const lastFinancialYear = () => {
  const now = new Date();
  const endYear = now.getMonth() >= 3 ? now.getFullYear() : now.getFullYear() - 1; // the 31 March just gone
  return { start: `${endYear - 1}-04-01`, end: `${endYear}-03-31` };
};

export function AuditMode() {
  const { company, go } = useApp();
  const [runs, setRuns] = useState<JtRunItem[] | null>(null);
  const [error, setError] = useState<unknown>(null);

  const load = useCallback(async () => {
    try { setRuns(await api.jtRuns(company?.id ?? null)); setError(null); } catch (e) { setError(e); }
  }, [company]);
  useEffect(() => { setRuns(null); load(); }, [load]);

  return (
    <div className="stack">
      <div className="note-box">
        <b>Read-only.</b> Entryloc never writes to the books in audit mode. Tests run in code; the AI only explains.
      </div>
      <ErrorBox error={error} onClose={() => setError(null)} />
      <StartRun onStarted={(id) => go({ name: "auditRun", runId: id })} />
      <div className="card flush">
        <div style={{ padding: "14px 16px 4px" }}><h2>Audit runs{company ? ` for ${company.name}` : ""}</h2></div>
        {runs === null ? <div className="empty">Loading…</div> : runs.length === 0 ? (
          <div className="empty">No audit runs for this client yet.</div>
        ) : (
          <table className="grid">
            <thead><tr><th>#</th><th>Client</th><th>Source</th><th>Period</th><th>Started</th><th>Books</th><th>Status</th><th /></tr></thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id}>
                  <td>{r.id}</td>
                  <td>{r.client_label}{r.is_sample && <> <Badge tone="grey">Synthetic</Badge></>}</td>
                  <td>{sourceLabel(r.source)}</td>
                  <td>{r.period_start} to {r.period_end}</td>
                  <td>{fmtDate(r.created_at)}</td>
                  <td><Badge tone={COMPLETENESS[r.completeness_status].tone}>{COMPLETENESS[r.completeness_status].label}</Badge></td>
                  <td><Badge tone={STATUS_TONE[r.status] ?? "grey"}>{r.status}</Badge></td>
                  <td className="num"><button className="btn secondary small" onClick={() => go({ name: "auditRun", runId: r.id })}>Open</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

type Mode = "files" | "books" | "sample";

function StartRun({ onStarted }: { onStarted: (id: number) => void }) {
  const { company, software } = useApp();
  const fy = lastFinancialYear();
  const [mode, setMode] = useState<Mode>("files");
  const [sources, setSources] = useState<{ file: boolean; tally: boolean; quickbooks: boolean } | null>(null);
  const [gl, setGl] = useState<File | null>(null);
  const [tb, setTb] = useState<File | null>(null);
  const [clientLabel, setClientLabel] = useState("");
  const [start, setStart] = useState(fy.start);
  const [end, setEnd] = useState(fy.end);
  const [jurisdiction, setJurisdiction] = useState("uk");
  const [dateOrder, setDateOrder] = useState("");
  const [columnMap, setColumnMap] = useState<Record<string, string>>({});
  const [askDuplicate, setAskDuplicate] = useState<string | null>(null);
  const [preview, setPreview] = useState<JtPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const glInput = useRef<HTMLInputElement>(null);
  const tbInput = useRef<HTMLInputElement>(null);

  useEffect(() => { api.jtSources().then(setSources).catch(() => setSources(null)); }, []);
  useEffect(() => { setPreview(null); setColumnMap({}); }, [gl]);
  useEffect(() => { setPreview(null); }, [dateOrder, jurisdiction]);

  const liveOn = sources ? sources[software] : false;
  const wrap = async (fn: () => Promise<void>) => { setBusy(true); setError(null); try { await fn(); } catch (e) { setError(e); } finally { setBusy(false); } };
  const period = start && end && start <= end;
  const label = company?.name ?? clientLabel.trim();
  const mapped = Object.fromEntries(Object.entries(columnMap).filter(([, v]) => v));
  const upload = async (allowDuplicate: boolean) => {
    setBusy(true); setError(null);
    try {
      const run = await api.jtStartFiles({ gl: gl!, tb, companyId: company?.id ?? null, clientLabel: label, periodStart: start, periodEnd: end,
        jurisdiction, dateOrder, columnMap: Object.keys(mapped).length ? mapped : null, allowDuplicate });
      setAskDuplicate(null);
      onStarted(run.id);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && /already loaded/i.test(e.detail)) { setAskDuplicate(e.detail); } else { setError(e); }
    } finally { setBusy(false); }
  };

  return (
    <div className="card">
      <h2>Start an audit run</h2>
      <div className="tabs" style={{ marginBottom: 12 }}>
        <button className={mode === "files" ? "active" : ""} onClick={() => setMode("files")}>Upload the ledger</button>
        <button className={mode === "books" ? "active" : ""} onClick={() => setMode("books")}>Read the books</button>
        <button className={mode === "sample" ? "active" : ""} onClick={() => setMode("sample")}>Try the sample</button>
      </div>

      {mode !== "sample" && (
        <div className="form-grid" style={{ marginBottom: 12 }}>
          <label className="field"><span>Period starts</span><input className="text" type="date" value={start} onChange={(e) => setStart(e.target.value)} /></label>
          <label className="field"><span>Period ends</span><input className="text" type="date" value={end} onChange={(e) => setEnd(e.target.value)} /></label>
          <label className="field"><span>Country (weekends, holidays, time zone)</span>
            <select className="text" value={jurisdiction} onChange={(e) => setJurisdiction(e.target.value)}>
              <option value="uk">United Kingdom</option><option value="india">India</option><option value="other">Other (UTC, Saturday and Sunday)</option>
            </select></label>
          {mode === "files" && (
            <label className="field"><span>Dates in the file</span>
              <select className="text" value={dateOrder} onChange={(e) => setDateOrder(e.target.value)}>
                <option value="">Work it out from the file</option><option value="dmy">Day first (31/12/2026)</option>
                <option value="mdy">Month first (12/31/2026)</option><option value="ymd">Year first (2026-12-31)</option>
              </select></label>
          )}
        </div>
      )}

      {mode === "files" && (
        <>
          <div className="form-grid">
            <label className="field"><span>General ledger or journal listing (CSV or Excel)</span>
              <input ref={glInput} className="text" type="file" accept=".csv,.txt,.xlsx,.xlsm" onChange={(e) => setGl(e.target.files?.[0] ?? null)} /></label>
            <label className="field"><span>Trial balance with opening and closing balances (recommended)</span>
              <input ref={tbInput} className="text" type="file" accept=".csv,.txt,.xlsx,.xlsm" onChange={(e) => setTb(e.target.files?.[0] ?? null)} /></label>
            {!company && <label className="field"><span>Client name</span>
              <input className="text" value={clientLabel} onChange={(e) => setClientLabel(e.target.value)} placeholder="Northgate Trading Ltd" /></label>}
          </div>
          <p className="small muted" style={{ marginTop: 8 }}>
            Without a trial balance Entryloc can't show the ledger is complete, so the tests stay blocked until you give a reason.
          </p>
          <div className="row" style={{ gap: 8 }}>
            <button className="btn secondary" disabled={!gl || busy}
              onClick={() => wrap(async () => setPreview(await api.jtPreview(gl!, dateOrder, jurisdiction, mapped)))}>Check the columns</button>
            <button className="btn primary" disabled={!gl || !period || !label || busy || (preview?.needs_mapping && !requiredMapped(preview, mapped))}
              onClick={() => upload(false)}>{busy ? "Starting…" : "Load and check completeness"}</button>
          </div>
          {preview && <PreviewBox p={preview} map={columnMap} onMap={setColumnMap} onCheck={() => wrap(async () => setPreview(await api.jtPreview(gl!, dateOrder, jurisdiction, mapped)))} />}
          {askDuplicate && (
            <Modal title="Load again as a new run?" onClose={() => setAskDuplicate(null)}
              actions={<><button className="btn secondary" onClick={() => setAskDuplicate(null)}>Cancel</button>
                <button className="btn primary" disabled={busy} onClick={() => upload(true)}>Load again as a new run</button></>}>
              <p>{askDuplicate}.</p>
              <p className="small muted">Loading them again creates a separate run; the earlier one stays as it is.</p>
            </Modal>
          )}
        </>
      )}

      {mode === "books" && (
        <>
          {!liveOn ? (
            <div className="note-box">
              <b>Reading {software === "tally" ? "TallyPrime" : "QuickBooks"} directly: coming soon.</b> It is switched on after its read-only
              check passes on a test company. For now, export the general ledger and trial balance and upload them.
            </div>
          ) : !company ? <div className="empty">Choose or add a client first.</div> : (
            <button className="btn primary" disabled={!period || busy} onClick={() => wrap(async () => {
              const run = await api.jtStartBooks(company.id, software, start, end, jurisdiction);
              onStarted(run.id);
            })}>{busy ? "Starting…" : `Read ${company.name} from ${software === "tally" ? "TallyPrime" : "QuickBooks"}`}</button>
          )}
        </>
      )}

      {mode === "sample" && (
        <>
          <p>Three synthetic data sets for a fictitious company (Northgate Trading Ltd), with the answers known in advance. Use them to see how audit mode works.</p>
          <div className="row wrap" style={{ gap: 8 }}>
            {[["main", "Complete books (all tests run)"], ["incomplete", "A journal missing (tests blocked)"], ["unbalanced", "An unbalanced journal"]].map(([v, text]) => (
              <button key={v} className="btn secondary" disabled={busy} onClick={() => wrap(async () => onStarted((await api.jtSample(v)).id))}>{text}</button>
            ))}
          </div>
        </>
      )}
      <ErrorBox error={error} onClose={() => setError(null)} />
    </div>
  );
}

/** Roles the tests can't do without; the user picks a column for each one the reader couldn't find. */
function requiredMapped(p: JtPreview, map: Record<string, string>): boolean {
  const need = (p.required_roles ?? []).filter((r) => !(r in p.columns));
  const has = (r: string) => !!map[r] || r in p.columns;
  return need.every((r) => has(r) || (r === "account_name" && has("account_code")));
}

function PreviewBox({ p, map, onMap, onCheck }: { p: JtPreview; map: Record<string, string>; onMap: (m: Record<string, string>) => void; onCheck: () => void }) {
  const missing = (p.required_roles ?? []).filter((r) => !(r in p.columns));
  return (
    <div className="note-box" style={{ marginTop: 10 }}>
      <b>Columns Entryloc found</b>
      {Object.keys(p.columns).length > 0 && (
        <table className="grid" style={{ marginTop: 6 }}>
          <tbody>{Object.entries(p.columns).map(([role, header]) => <tr key={role}><td>{role.replace(/_/g, " ")}</td><td>{header}</td></tr>)}</tbody>
        </table>
      )}
      {p.needs_mapping && missing.length > 0 && (
        <div style={{ marginTop: 8 }}>
          <p className="small">Entryloc couldn't tell which column is which. Choose the column for each item below, then check again.</p>
          <div className="form-grid">
            {missing.map((role) => (
              <label key={role} className="field"><span>{role.replace(/_/g, " ")}</span>
                <select className="text" value={map[role] ?? ""} onChange={(e) => onMap({ ...map, [role]: e.target.value })}>
                  <option value="">Choose a column…</option>
                  {(p.header ?? []).filter((h) => h).map((h) => <option key={h} value={h}>{h}</option>)}
                </select></label>
            ))}
          </div>
          <button className="btn secondary small" style={{ marginTop: 6 }} onClick={onCheck}>Check with these columns</button>
          {p.sample_rows.length > 0 && (
            <table className="grid small" style={{ marginTop: 8 }}>
              <thead><tr>{(p.header ?? []).map((h, i) => <th key={i}>{h}</th>)}</tr></thead>
              <tbody>{p.sample_rows.slice(0, 3).map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>)}</tbody>
            </table>
          )}
        </div>
      )}
      {p.unmapped.length > 0 && <p className="small muted">Not used: {p.unmapped.join(", ")}</p>}
      {p.date_order && <p className="small">Dates read as {({ dmy: "day first", mdy: "month first", ymd: "year first" } as Record<string, string>)[p.date_order] ?? p.date_order}
        {p.date_order_assumed && " (assumed: choose the order above if that is wrong)"}.</p>}
      {p.problems.length > 0 && !p.needs_mapping && <ul className="small">{p.problems.map((x, i) => <li key={i}>{x}</li>)}</ul>}
    </div>
  );
}
