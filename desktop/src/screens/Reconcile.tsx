import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api, type ReconRunItem } from "../api";
import { useApp } from "../context";
import { validTolerance } from "../tolerance";
import { Badge, ErrorBox, Modal, fmtDate } from "../components/ui";

type Tab = "gst" | "vat";
const STATUS_TONE: Record<string, string> = { loading: "indigo", done: "green", failed: "red" };
const BOXES: Array<[number, string]> = [
  [1, "VAT due on sales and other outputs"], [2, "VAT due on acquisitions from the EU (Northern Ireland)"],
  [3, "Total VAT due (box 1 + box 2)"], [4, "VAT reclaimed on purchases and other inputs"], [5, "Net VAT to pay or reclaim"],
  [6, "Total value of sales, excluding VAT (whole pounds)"], [7, "Total value of purchases, excluding VAT (whole pounds)"],
  [8, "Total value of supplies to the EU, excluding VAT"], [9, "Total value of acquisitions from the EU, excluding VAT"],
];

const lastQuarter = () => {
  const now = new Date();
  const q = Math.floor(now.getMonth() / 3);
  const y = q === 0 ? now.getFullYear() - 1 : now.getFullYear();
  const sm = q === 0 ? 9 : (q - 1) * 3;
  const pad = (n: number) => String(n).padStart(2, "0");
  const last = new Date(y, sm + 3, 0).getDate();
  return { start: `${y}-${pad(sm + 1)}-01`, end: `${y}-${pad(sm + 3)}-${last}` };
};

export function Reconcile() {
  const { company, software, go } = useApp();
  const [tab, setTab] = useState<Tab>(software === "quickbooks" ? "vat" : "gst");
  const [runs, setRuns] = useState<ReconRunItem[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const latest = useRef(0);  // an answer for a tab or client the user has already left is ignored
  const load = useCallback(async () => {
    const mine = ++latest.current;
    try {
      const rows = await api.reconRuns(company?.id ?? null, tab === "gst" ? "gst_2b" : "uk_vat");
      if (mine === latest.current) { setRuns(rows); setError(null); }
    } catch (e) { if (mine === latest.current) setError(e); }
  }, [company, tab]);
  useEffect(() => { setRuns(null); load(); }, [load]);

  const sample = async () => {
    setBusy(true); setError(null);
    try { go({ name: "reconRun", runId: (await api.reconSample(tab)).id }); } catch (e) { setError(e); } finally { setBusy(false); }
  };

  return (
    <div className="stack">
      <div className="note-box">
        <b>Report only.</b> Reconciliation never changes the client's books, never sends anything to a supplier, the GST portal or HMRC.
        Matching is done in code; the AI only explains the differences, and a person decides what to do about them.
      </div>
      <div className="tabs">
        <button className={tab === "gst" ? "active" : ""} onClick={() => setTab("gst")}>India GST (GSTR-2B)</button>
        <button className={tab === "vat" ? "active" : ""} onClick={() => setTab("vat")}>UK VAT return</button>
      </div>
      <ErrorBox error={error} onClose={() => setError(null)} />
      {tab === "gst" ? <GstForm onStarted={(id) => go({ name: "reconRun", runId: id })} /> : <VatForm onStarted={(id) => go({ name: "reconRun", runId: id })} />}
      <div className="row"><button className="btn secondary" disabled={busy} onClick={sample}>Try with sample data</button>
        <span className="small muted">{tab === "gst" ? "Riverside Components Pvt Ltd, a fictitious company, with thirteen planted cases." : "Northgate Trading Ltd, a fictitious company, with a 60.00 difference planted in box 4."}</span></div>
      <div className="card flush">
        <div style={{ padding: "14px 16px 4px" }}><h2>Earlier reconciliations{company ? ` for ${company.name}` : ""}</h2></div>
        {runs === null ? <div className="empty">Loading…</div> : runs.length === 0 ? <div className="empty">None yet.</div> : (
          <table className="grid">
            <thead><tr><th>#</th><th>Client</th><th>Period</th><th>Started</th><th>Result</th><th>Status</th><th /></tr></thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id}>
                  <td>{r.id}</td>
                  <td>{r.client_label}{r.is_sample && <> <Badge tone="grey">Synthetic</Badge></>}</td>
                  <td>{r.period_label}</td>
                  <td>{fmtDate(r.created_at)}</td>
                  <td>{r.kind === "gst_2b" ? (r.summary.itc_at_risk != null ? `ITC at risk ${r.summary.itc_at_risk}` : "")
                    : r.summary.differing_boxes ? (r.summary.differing_boxes.length ? `Boxes ${r.summary.differing_boxes.join(", ")} differ` : "All compared boxes tie") : ""}</td>
                  <td><Badge tone={STATUS_TONE[r.status] ?? "grey"}>{r.status}</Badge></td>
                  <td className="num"><button className="btn secondary small" onClick={() => go({ name: "reconRun", runId: r.id })}>Open</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

function useStarter(onStarted: (id: number) => void) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [duplicate, setDuplicate] = useState<string | null>(null);
  const run = async (start: (allowDuplicate: boolean) => Promise<{ id: number }>, allowDuplicate: boolean) => {
    setBusy(true); setError(null);
    try { const r = await start(allowDuplicate); setDuplicate(null); onStarted(r.id); } catch (e) {
      if (e instanceof ApiError && e.status === 409 && /already reconciled/i.test(e.detail)) setDuplicate(e.detail); else setError(e);
    } finally { setBusy(false); }
  };
  return { busy, error, setError, duplicate, setDuplicate, run };
}

function GstForm({ onStarted }: { onStarted: (id: number) => void }) {
  const { company, software } = useApp();
  const [sources, setSources] = useState<{ tally: boolean } | null>(null);
  const [twob, setTwob] = useState<File | null>(null);
  const [books, setBooks] = useState<File | null>(null);
  const [booksSource, setBooksSource] = useState<"file" | "tally">("file");
  const [clientLabel, setClientLabel] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [tolerance, setTolerance] = useState("1.00");
  const s = useStarter(onStarted);
  useEffect(() => { api.reconSources().then(setSources).catch(() => setSources(null)); }, []);
  const label = company?.name ?? clientLabel.trim();
  const tallyOk = !!(software === "tally" && company && sources?.tally);
  const go = (allow: boolean) => s.run(() => api.reconStartGst({ gstr2b: twob!, books, booksSource, companyId: company?.id ?? null, clientLabel: label,
    booksFrom: from, booksTo: to, tolerance, allowDuplicate: allow }), allow);
  const ready = !!twob && validTolerance(tolerance) && !!label && (booksSource === "tally" ? tallyOk : !!books);

  return (
    <div className="card">
      <h2>Reconcile GSTR-2B with the purchase register</h2>
      <div className="form-grid">
        <label className="field"><span>GSTR-2B (JSON from the GST portal, or Excel)</span>
          <input className="text" type="file" accept=".json,.xlsx,.xlsm" onChange={(e) => setTwob(e.target.files?.[0] ?? null)} /></label>
        <label className="field"><span>Books</span>
          <select className="text" value={booksSource} onChange={(e) => setBooksSource(e.target.value as "file" | "tally")}>
            <option value="file">Upload a purchase register</option>
            <option value="tally" disabled={!tallyOk}>This client's TallyPrime company{tallyOk ? "" : " (coming soon)"}</option>
          </select></label>
        {booksSource === "file" && (
          <label className="field"><span>Purchase register (CSV or Excel)</span>
            <input className="text" type="file" accept=".csv,.txt,.xlsx,.xlsm" onChange={(e) => setBooks(e.target.files?.[0] ?? null)} /></label>
        )}
        {!company && <label className="field"><span>Client name</span>
          <input className="text" value={clientLabel} onChange={(e) => setClientLabel(e.target.value)} placeholder="Riverside Components Pvt Ltd" /></label>}
        <label className="field"><span>Books from (default: the 2B month)</span><input className="text" type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
        <label className="field"><span>Books to</span><input className="text" type="date" value={to} onChange={(e) => setTo(e.target.value)} /></label>
        <label className="field"><span>Amount tolerance (0 to 10)</span>
          <input className="text" inputMode="decimal" value={tolerance} onChange={(e) => setTolerance(e.target.value)} />
          {!validTolerance(tolerance) && <span className="small" style={{ color: "var(--red, #b00020)" }}>Use a number from 0 to 10, such as 1.00.</span>}</label>
      </div>
      <p className="small muted" style={{ marginTop: 8 }}>
        GSTR-2B Excel is read in beta; the JSON is exact. Only the B2B and credit/debit note sections are reconciled in this version; others are counted and listed.
      </p>
      <button className="btn primary" disabled={!ready || s.busy} onClick={() => go(false)}>{s.busy ? "Starting…" : "Match"}</button>
      <ErrorBox error={s.error} onClose={() => s.setError(null)} />
      {s.duplicate && (
        <Modal title="Reconcile again as a new run?" onClose={() => s.setDuplicate(null)}
          actions={<><button className="btn secondary" onClick={() => s.setDuplicate(null)}>Cancel</button>
            <button className="btn primary" disabled={s.busy} onClick={() => go(true)}>Reconcile again</button></>}>
          <p>{s.duplicate}.</p>
          <p className="small muted">A new run is separate; the earlier one stays as it is.</p>
        </Modal>
      )}
    </div>
  );
}

function VatForm({ onStarted }: { onStarted: (id: number) => void }) {
  const { company, software } = useApp();
  const q = lastQuarter();
  const [sources, setSources] = useState<{ quickbooks: boolean } | null>(null);
  const [start, setStart] = useState(q.start);
  const [end, setEnd] = useState(q.end);
  const [typed, setTyped] = useState<Record<string, string>>({});
  const [boxesFile, setBoxesFile] = useState<File | null>(null);
  const [useFile, setUseFile] = useState(false);
  const [ledgerSource, setLedgerSource] = useState<"file" | "quickbooks">("file");
  const [gl, setGl] = useState<File | null>(null);
  const [clientLabel, setClientLabel] = useState("");
  const [tolerance, setTolerance] = useState("1.00");
  const s = useStarter(onStarted);
  useEffect(() => { api.reconSources().then(setSources).catch(() => setSources(null)); }, []);
  const label = company?.name ?? clientLabel.trim();
  const qbOk = !!(software === "quickbooks" && company && sources?.quickbooks);
  const boxesOk = useFile ? !!boxesFile : BOXES.some(([n]) => (typed[`box${n}`] ?? "").trim() !== "");
  const tolBad = !validTolerance(tolerance);
  const ready = start <= end && !tolBad && !!label && boxesOk && (ledgerSource === "quickbooks" ? qbOk : !!gl);
  const given = Object.fromEntries(Object.entries(typed).filter(([, v]) => v.trim() !== ""));  // a box typed then cleared is not sent
  const go = (allow: boolean) => s.run(() => api.reconStartVat({ periodStart: start, periodEnd: end, boxes: useFile ? null : given, boxesFile: useFile ? boxesFile : null,
    ledgerSource, gl: ledgerSource === "file" ? gl : null, companyId: company?.id ?? null, clientLabel: label, tolerance, allowDuplicate: allow }), allow);

  return (
    <div className="card">
      <h2>Check a VAT return against the ledger</h2>
      <div className="form-grid">
        <label className="field"><span>Period starts</span><input className="text" type="date" value={start} onChange={(e) => setStart(e.target.value)} /></label>
        <label className="field"><span>Period ends</span><input className="text" type="date" value={end} onChange={(e) => setEnd(e.target.value)} /></label>
        <label className="field"><span>Ledger</span>
          <select className="text" value={ledgerSource} onChange={(e) => setLedgerSource(e.target.value as "file" | "quickbooks")}>
            <option value="file">Upload a general ledger</option>
            <option value="quickbooks" disabled={!qbOk}>This client's QuickBooks company{qbOk ? "" : " (QuickBooks sessions only)"}</option>
          </select></label>
        {ledgerSource === "file" && (
          <label className="field"><span>General ledger (CSV or Excel)</span>
            <input className="text" type="file" accept=".csv,.txt,.xlsx,.xlsm" onChange={(e) => setGl(e.target.files?.[0] ?? null)} /></label>
        )}
        {!company && <label className="field"><span>Client name</span>
          <input className="text" value={clientLabel} onChange={(e) => setClientLabel(e.target.value)} placeholder="Northgate Trading Ltd" /></label>}
        <label className="field"><span>Amount tolerance (0 to 10)</span>
          <input className="text" inputMode="decimal" value={tolerance} onChange={(e) => setTolerance(e.target.value)} />
          {!validTolerance(tolerance) && <span className="small" style={{ color: "var(--red, #b00020)" }}>Use a number from 0 to 10, such as 1.00.</span>}</label>
      </div>
      <h3 style={{ marginTop: 14 }}>The nine boxes of the return</h3>
      <label className="row small" style={{ gap: 6 }}><input type="checkbox" checked={useFile} onChange={(e) => setUseFile(e.target.checked)} /> Upload them instead (CSV of box,value or HMRC MTD JSON)</label>
      {useFile ? (
        <input className="text" type="file" accept=".csv,.json" onChange={(e) => setBoxesFile(e.target.files?.[0] ?? null)} />
      ) : (
        <div className="form-grid">
          {BOXES.map(([n, text]) => (
            <label className="field" key={n}><span>Box {n}: {text}</span>
              <input className="text" inputMode="decimal" value={typed[`box${n}`] ?? ""} onChange={(e) => setTyped({ ...typed, [`box${n}`]: e.target.value })} /></label>
          ))}
        </div>
      )}
      <div style={{ marginTop: 10 }}>
        <button className="btn primary" disabled={!ready || s.busy} onClick={() => go(false)}>{s.busy ? "Starting…" : "Check"}</button>
      </div>
      <ErrorBox error={s.error} onClose={() => s.setError(null)} />
      {s.duplicate && (
        <Modal title="Check again as a new run?" onClose={() => s.setDuplicate(null)}
          actions={<><button className="btn secondary" onClick={() => s.setDuplicate(null)}>Cancel</button>
            <button className="btn primary" disabled={s.busy} onClick={() => go(true)}>Check again</button></>}>
          <p>{s.duplicate}.</p>
        </Modal>
      )}
    </div>
  );
}
