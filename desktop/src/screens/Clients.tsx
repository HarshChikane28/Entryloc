import { useEffect, useMemo, useState } from "react";
import { api, type Ledger, type NumberingChoice } from "../api";
import { useApp } from "../context";
import { Badge, ErrorBox, Modal } from "../components/ui";

export function Clients() {
  const { companies, company, selectCompany, reloadCompanies, toast, go } = useApp();
  const [adding, setAdding] = useState(false);
  return (
    <div className="stack">
      <div className="card flush">
        <div className="row" style={{ padding: "14px 16px 4px" }}><h2 style={{ margin: 0 }}>Clients</h2><span className="spacer" />
          <button className="btn primary" onClick={() => setAdding(true)}>+ Add client</button></div>
        {companies.length === 0 ? <div className="empty">No clients yet.</div> : (
          <table className="grid">
            <thead><tr><th>Client</th><th><span className="tag-real">REAL BOOKS</span> Tally company</th><th><span className="tag-copy">COPY</span> company</th><th>Voucher numbers</th><th /></tr></thead>
            <tbody>{companies.map((c) => (
              <tr key={c.id} className={company?.id === c.id ? "sel" : ""}>
                <td><b>{c.name}</b></td><td>{c.tally_company}</td><td>{c.shadow_company}</td>
                <td className="small">{c.voucher_numbering === "batch_pattern" ? "Batch pattern EL/12/3" : "Next free number"}</td>
                <td className="num">{company?.id === c.id ? <Badge tone="green">Selected</Badge> :
                  <button className="btn secondary small" onClick={() => { selectCompany(c.id); go({ name: "clients" }); }}>Select</button>}</td>
              </tr>))}</tbody>
          </table>)}
      </div>
      {company && <ClientDetail key={company.id} />}
      {adding && <AddClient onClose={() => setAdding(false)} onAdded={async (id, name) => {
        setAdding(false); await reloadCompanies(); selectCompany(id); go({ name: "clients" }); toast(`Client “${name}” added. Now read its ledgers from Tally.`);
      }} />}
    </div>
  );
}

function ClientDetail() {
  const { company, reviewer, reloadCompanies, toast } = useApp();
  const [ledgers, setLedgers] = useState<Ledger[] | null>(null);
  const [choices, setChoices] = useState<NumberingChoice[]>([]);
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState<unknown>(null);
  const id = company!.id;

  const load = () => api.ledgers(id).then(setLedgers).catch(setError);
  useEffect(() => { load(); api.numberingChoices().then(setChoices).catch(() => {}); }, [id]); // eslint-disable-line react-hooks/exhaustive-deps

  const shown = useMemo(() => {
    const w = q.toLowerCase().split(/\s+/).filter(Boolean);
    return (ledgers ?? []).filter((l) => w.every((x) => `${l.name} ${l.group}`.toLowerCase().includes(x)));
  }, [ledgers, q]);

  const act = async (what: string, fn: () => Promise<unknown>, done: string) => {
    setBusy(what); setError(null);
    try { await fn(); toast(done); await load(); } catch (e) { setError(e); } finally { setBusy(""); }
  };

  return (
    <div className="card">
      <div className="row wrap"><h2 style={{ margin: 0 }}>{company!.name}: ledgers</h2><span className="spacer" />
        <button className="btn secondary" disabled={!!busy} title={`Reads the ledger list from ${company!.tally_company} in TallyPrime. Changes nothing in Tally.`}
          onClick={() => act("sync", () => api.syncLedgers(id), "Ledger list read from Tally.")}>{busy === "sync" ? "Reading…" : "Read from Tally"}</button>
        <label className="btn secondary" style={{ cursor: "pointer" }} title="CSV or Excel with columns: ledger, group">
          Upload CSV/Excel<input type="file" accept=".csv,.xlsx" hidden onChange={(e) => {
            const f = e.target.files?.[0]; e.target.value = "";
            if (f) act("upload", () => api.uploadLedgers(id, f), `Ledger list replaced from ${f.name}.`);
          }} /></label>
      </div>
      <ErrorBox error={error} onClose={() => setError(null)} />
      <div className="row wrap" style={{ margin: "12px 0" }}>
        <label className="field" style={{ width: 460 }}><span>Voucher numbers for Entryloc's entries</span>
          <select className="text" value={company!.voucher_numbering} disabled={!!busy} onChange={async (e) => {
            if (!reviewer) { setError(new Error("Type your name in “Reviewing as” first.")); return; }
            const v = e.target.value; setBusy("num");
            try { await api.setNumbering(id, v, reviewer); await reloadCompanies(); toast("Voucher numbering saved."); } catch (x) { setError(x); } finally { setBusy(""); }
          }}>
            {(choices.length ? choices : [{ choice: company!.voucher_numbering, label: company!.voucher_numbering, available: true }]).map((c) =>
              <option key={c.choice} value={c.choice} disabled={!c.available}>{c.label}</option>)}
          </select></label>
        <span className="spacer" />
        <input className="text" style={{ width: 260 }} placeholder="Search ledgers…" value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      {ledgers === null ? <div className="empty">Loading…</div> : ledgers.length === 0 ? (
        <div className="empty">No ledgers yet. Open the client's company in TallyPrime and press “Read from Tally”.</div>) : (
        <div style={{ maxHeight: 420, overflow: "auto" }}>
          <table className="grid">
            <thead><tr><th>Ledger ({shown.length} of {ledgers.length})</th><th>Group</th><th>Cash / bank</th></tr></thead>
            <tbody>{shown.map((l) => <tr key={l.name}><td>{l.name}</td><td className="muted">{l.group}</td>
              <td>{l.is_cash_or_bank && <Badge tone="blue">Bank / cash</Badge>}</td></tr>)}</tbody>
          </table>
        </div>)}
    </div>
  );
}

function AddClient({ onClose, onAdded }: { onClose: () => void; onAdded: (id: number, name: string) => void }) {
  const [name, setName] = useState("");
  const [tally, setTally] = useState("");
  const [copy, setCopy] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);
  const real = tally.trim() || name.trim();
  return (
    <Modal title="Add a client" onClose={onClose} actions={<>
      <button className="btn secondary" onClick={onClose}>Cancel</button>
      <button className="btn primary" disabled={!name.trim() || saving} onClick={async () => {
        setSaving(true);
        try { const c = await api.createCompany(name.trim(), tally.trim(), copy.trim()); onAdded(c.id, c.name); }
        catch (e) { setError(e); } finally { setSaving(false); }
      }}>{saving ? "Adding…" : "Add client"}</button></>}>
      <div className="stack">
        <label className="field"><span>Client name</span><input className="text" autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Mehta & Co. Traders" /></label>
        <label className="field"><span><span className="tag-real">REAL BOOKS</span> Company name in TallyPrime</span>
          <input className="text" value={tally} onChange={(e) => setTally(e.target.value)} placeholder={name || "Exactly as Tally shows it"} /></label>
        <label className="field"><span><span className="tag-copy">COPY</span> Copy company in TallyPrime (where entries are tested first)</span>
          <input className="text" value={copy} onChange={(e) => setCopy(e.target.value)} placeholder={real ? `${real} (Shadow)` : "Copy of the real company"} /></label>
        <p className="small muted">Make the copy in TallyPrime first (back up the real company and restore it under the new name). Entryloc writes there before anything reaches the real books.</p>
        <ErrorBox error={error} />
      </div>
    </Modal>
  );
}
