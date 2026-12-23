import { useCallback, useEffect, useRef, useState } from "react";
import { api, type Batch, type BatchListItem, type Ledger } from "../api";
import { useApp } from "../context";
import { ErrorBox, StatusBadge, fmtDate } from "../components/ui";
import { notify } from "../desktop";

export function Statements() {
  const { company, go } = useApp();
  const [batches, setBatches] = useState<BatchListItem[] | null>(null);
  const [error, setError] = useState<unknown>(null);

  const load = useCallback(async () => {
    if (!company) return;
    try { setBatches((await api.batches(company.id)).slice().sort((a, b) => b.id - a.id)); setError(null); }
    catch (e) { setError(e); }
  }, [company]);
  useEffect(() => { setBatches(null); load(); }, [load]);

  if (!company) return <NoClient />;
  const mapping = (batches ?? []).filter((b) => b.status === "mapping");

  return (
    <div className="stack">
      <ErrorBox error={error} />
      <Upload companyId={company.id} onUploaded={(b) => { load(); go({ name: "review", batchId: b.id }); }} />
      {mapping.map((b) => <MappingProgress key={b.id} batchId={b.id} onDone={load} />)}
      <div className="card flush">
        <div style={{ padding: "14px 16px 4px" }}><h2>Statements for {company.name}</h2></div>
        {batches === null ? <div className="empty">Loading…</div> : batches.length === 0 ? (
          <div className="empty">No statements yet. Upload the first one above.</div>
        ) : (
          <table className="grid">
            <thead><tr><th>#</th><th>File</th><th>Bank ledger</th><th>Uploaded</th><th>Status</th><th /></tr></thead>
            <tbody>
              {batches.map((b) => (
                <tr key={b.id}>
                  <td>{b.id}</td>
                  <td>{b.source_file}</td>
                  <td>{b.bank_ledger}</td>
                  <td>{fmtDate(b.created_at)}</td>
                  <td><StatusBadge status={b.status} /></td>
                  <td className="num"><button className="btn secondary small" onClick={() => go({ name: "review", batchId: b.id })}>
                    {b.status === "proposed" ? "Review" : "Open"}</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

function Upload({ companyId, onUploaded }: { companyId: number; onUploaded: (b: Batch) => void }) {
  const { software } = useApp();
  const [ledgers, setLedgers] = useState<Ledger[]>([]);
  const [bank, setBank] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    api.ledgers(companyId).then((l) => {
      // Bank accounts first, cash after. Nothing is picked for you: a statement booked against the wrong bank ledger
      // (e.g. Cash, which used to be picked because it came first) posts every line to the wrong account.
      const banks = l.filter((x) => x.is_cash_or_bank)
        .sort((a, b) => Number(/cash/i.test(a.group)) - Number(/cash/i.test(b.group)) || a.name.localeCompare(b.name));
      setLedgers(banks);
      setBank((b) => (banks.some((x) => x.name === b) ? b : banks.length === 1 ? banks[0].name : ""));
    }).catch(setError);
  }, [companyId]);

  const submit = async () => {
    if (!file || !bank) return;
    setBusy(true); setError(null);
    try {
      const b = await api.uploadStatement(companyId, file, bank);
      setFile(null);
      if (fileInput.current) fileInput.current.value = "";
      onUploaded(b);
    } catch (e) { setError(e); } finally { setBusy(false); }
  };

  return (
    <div className="card">
      <h2>Upload a bank statement</h2>
      <div className="row wrap" style={{ alignItems: "end", gap: 12 }}>
        <label className="field" style={{ flex: "1 1 280px" }}>
          <span>Statement file (CSV or Excel)</span>
          <input ref={fileInput} className="text" type="file" accept=".csv,.xlsx,.xls" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        </label>
        <label className="field" style={{ flex: "1 1 220px" }}>
          <span>{software === "quickbooks" ? "Bank account in QuickBooks" : "Bank ledger in Tally"}</span>
          <select className="text" value={bank} onChange={(e) => setBank(e.target.value)}>
            {ledgers.length === 0 ? <option value="">No cash or bank ledgers: read them from Tally first</option>
              : <option value="" disabled>Choose the account this statement is for…</option>}
            {ledgers.map((l) => <option key={l.name} value={l.name}>{l.name} ({l.group})</option>)}
          </select>
        </label>
        <button className="btn primary" disabled={!file || !bank || busy} onClick={submit}>{busy ? "Uploading…" : "Upload and map"}</button>
      </div>
      <p className="small muted" style={{ marginTop: 10 }}>
        The AI maps each line to a ledger on this PC. It takes about 15–30 seconds a line, so you can leave this screen and come back.
      </p>
      <ErrorBox error={error} onClose={() => setError(null)} />
    </div>
  );
}

function MappingProgress({ batchId, onDone }: { batchId: number; onDone: () => void }) {
  const { go } = useApp();
  const [b, setB] = useState<Batch | null>(null);
  useEffect(() => {
    let alive = true;
    const tick = async () => {
      try {
        const v = await api.batch(batchId);
        if (!alive) return;
        setB(v);
        if (v.status !== "mapping") {
          notify(`Statement ${v.source_file} is mapped`, `${v.summary.to_review} lines to review`);
          onDone();
        }
      } catch { /* keep polling */ }
    };
    tick();
    const t = setInterval(tick, 2500);
    return () => { alive = false; clearInterval(t); };
  }, [batchId, onDone]);
  if (!b) return null;
  const total = b.summary.lines || 1, done = total - b.summary.pending;
  return (
    <div className="card">
      <div className="row"><h3 style={{ margin: 0 }}>Mapping {b.source_file}</h3><span className="spacer" />
        <span className="small muted">Lines mapped {done} of {b.summary.lines}</span></div>
      <div className="progress" style={{ margin: "10px 0" }}><div style={{ width: `${(100 * done) / total}%` }} /></div>
      <div className="row small muted">You'll get a notification when it's done.<span className="spacer" />
        <button className="btn ghost small" onClick={() => go({ name: "review", batchId })}>Open what's mapped so far</button></div>
    </div>
  );
}

export function NoClient() {
  const { go } = useApp();
  return (
    <div className="card empty">
      <h2>No client yet</h2>
      <p>Add a client first.</p>
      <button className="btn primary" onClick={() => go({ name: "clients" })}>Add a client</button>
    </div>
  );
}
