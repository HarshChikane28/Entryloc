import { useEffect, useMemo, useState } from "react";
import { api, type Ledger, type NumberingChoice, type QuickBooksConnection, type QuickBooksSignIn } from "../api";
import { BOOKS, useApp } from "../context";
import { Badge, ErrorBox, Modal } from "../components/ui";

export function Clients() {
  const { companies, company, selectCompany, reloadCompanies, toast, go, software } = useApp();
  const [adding, setAdding] = useState(false);
  const qb = software === "quickbooks";
  return (
    <div className="stack">
      <div className="card flush">
        <div className="row" style={{ padding: "14px 16px 4px" }}><h2 style={{ margin: 0 }}>{BOOKS[software]} clients</h2><span className="spacer" />
          <button className="btn primary" onClick={() => setAdding(true)}>+ Add client</button></div>
        {companies.length === 0 ? <div className="empty">No {BOOKS[software]} clients yet.</div> : (
          <table className="grid">
            <thead><tr><th>Client</th>{qb ? <th>QuickBooks company</th> : <>
              <th><span className="tag-real">REAL BOOKS</span> Tally company</th><th><span className="tag-copy">COPY</span> company</th></>}
              <th>Voucher numbers</th><th /></tr></thead>
            <tbody>{companies.map((c) => (
              <tr key={c.id} className={company?.id === c.id ? "sel" : ""}>
                <td><b>{c.name}</b></td>{qb ? <td className="mono small">{c.quickbooks_realm}</td> : <><td>{c.tally_company}</td><td>{c.shadow_company}</td></>}
                <td className="small">{c.voucher_numbering === "batch_pattern" ? "Batch pattern EL/12/3" : "Next free number"}</td>
                <td className="num">{company?.id === c.id ? <Badge tone="green">Selected</Badge> :
                  <button className="btn secondary small" onClick={() => { selectCompany(c.id); go({ name: "clients" }); }}>Select</button>}</td>
              </tr>))}</tbody>
          </table>)}
      </div>
      {company && <ClientDetail key={company.id} />}
      {adding && (qb ? <AddQuickBooksClient onClose={() => setAdding(false)} onAdded={async (id, name) => {
        setAdding(false); await reloadCompanies(); selectCompany(id); go({ name: "clients" }); toast(`Client “${name}” added. Now upload its ledger list.`);
      }} /> : <AddClient onClose={() => setAdding(false)} onAdded={async (id, name) => {
        setAdding(false); await reloadCompanies(); selectCompany(id); go({ name: "clients" }); toast(`Client “${name}” added. Now read its ledgers from Tally.`);
      }} />)}
    </div>
  );
}

function ClientDetail() {
  const { company, reviewer, reloadCompanies, toast, software } = useApp();
  const qb = software === "quickbooks";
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
        {!qb && <button className="btn secondary" disabled={!!busy} title={`Reads the ledger list from ${company!.tally_company} in TallyPrime. Changes nothing in Tally.`}
          onClick={() => act("sync", () => api.syncLedgers(id), "Ledger list read from Tally.")}>{busy === "sync" ? "Reading…" : "Read from Tally"}</button>}
        {qb && <button className="btn secondary" disabled={!!busy} title="Reads the client's chart of accounts from QuickBooks. Changes nothing in QuickBooks."
          onClick={() => act("sync", () => api.syncLedgers(id), "Accounts read from QuickBooks.")}>{busy === "sync" ? "Reading…" : "Read from QuickBooks"}</button>}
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
        <div className="empty">{qb ? "No ledgers yet. Press “Read from QuickBooks” to use the client's chart of accounts."
          : "No ledgers yet. Open the client's company in TallyPrime and press “Read from Tally”."}</div>) : (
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
  // Companies open in TallyPrime right now: null while loading, "down" if TallyPrime can't be reached.
  const [open, setOpen] = useState<string[] | null | "down">(null);
  useEffect(() => {
    api.tallyCompanies().then((l) => setOpen(l.map((c) => c.name))).catch(() => setOpen("down"));
  }, []);
  const norm = (s: string) => s.split(/\s+/).filter(Boolean).join(" ").toLowerCase();
  const isOpen = (n: string) => Array.isArray(open) && open.some((o) => norm(o) === norm(n));
  const notOpen = (n: string) => Array.isArray(open) && !!n.trim() && !isOpen(n);
  const copyName = copy.trim() || (real ? `${real} (Shadow)` : "");
  return (
    <Modal title="Add a client" onClose={onClose} actions={<>
      <button className="btn secondary" onClick={onClose}>Cancel</button>
      <button className="btn primary" disabled={!name.trim() || saving} onClick={async () => {
        setSaving(true);
        try { const c = await api.createCompany(name.trim(), tally.trim(), copy.trim()); onAdded(c.id, c.name); }
        catch (e) { setError(e); } finally { setSaving(false); }
      }}>{saving ? "Adding…" : "Add client"}</button></>}>
      <div className="stack">
        <label className="field"><span>Client name</span><input className="text" autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Northgate Trading Ltd" /></label>
        <label className="field"><span><span className="tag-real">REAL BOOKS</span> Company name in TallyPrime</span>
          <input className="text" list="tally-open-companies" value={tally} onChange={(e) => setTally(e.target.value)} placeholder={name || "Exactly as Tally shows it"} />
          {notOpen(real) && <span className="small" style={{ color: "var(--warn, #b45309)" }}>Not open in TallyPrime right now</span>}</label>
        <label className="field"><span><span className="tag-copy">COPY</span> Copy company in TallyPrime (where entries are tested first)</span>
          <input className="text" list="tally-open-companies" value={copy} onChange={(e) => setCopy(e.target.value)} placeholder={real ? `${real} (Shadow)` : "Copy of the real company"} />
          {notOpen(copyName) && <span className="small" style={{ color: "var(--warn, #b45309)" }}>Not open in TallyPrime right now</span>}</label>
        <datalist id="tally-open-companies">{Array.isArray(open) && open.map((n) => <option key={n} value={n} />)}</datalist>
        {open === "down" && <p className="small muted">Can't reach TallyPrime, so the open companies can't be listed. You can still type the names; Entryloc checks again before it sends anything.</p>}
        {Array.isArray(open) && open.length === 0 && <p className="small muted">No company is open in TallyPrime right now. Open the client's company and its copy there, then pick them here.</p>}
        <p className="small muted">Make the copy in TallyPrime first (back up the real company and restore it under the new name). Entryloc writes there before anything reaches the real books.</p>
        <ErrorBox error={error} />
      </div>
    </Modal>
  );
}

/** A QuickBooks client: pick one of the QuickBooks companies connected on this PC. */
function AddQuickBooksClient({ onClose, onAdded }: { onClose: () => void; onAdded: (id: number, name: string) => void }) {
  const [name, setName] = useState("");
  const [realm, setRealm] = useState("");
  const [conns, setConns] = useState<QuickBooksConnection[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);
  const [signIn, setSignIn] = useState<QuickBooksSignIn | null>(null);
  const [address, setAddress] = useState("");
  const loadConns = (pick?: string) => api.quickbooksConnections().then((q) => {
    setConns(q.connected);
    const free = q.connected.filter((c) => c.client_id === null);
    const chosen = free.find((c) => c.realm_id === pick) ?? free[0]; if (chosen) setRealm(chosen.realm_id);
  }).catch((e) => { setConns([]); setError(e); });
  useEffect(() => { loadConns(); }, []);
  // While Intuit's page is open in the browser, ask the engine every 2 s whether the sign-in has come back.
  useEffect(() => {
    if (signIn?.status !== "waiting" || signIn.mode !== "local") return;
    const t = setInterval(async () => {
      try {
        const s = await api.quickbooksConnectStatus(); setSignIn(s);
        if (s.status === "connected") { await loadConns(s.realm_id); }
      } catch (e) { setError(e); }
    }, 2000);
    return () => clearInterval(t);
  }, [signIn?.status, signIn?.mode]);
  const connect = async () => {
    setError(null); setAddress("");
    try { setSignIn(await api.quickbooksConnect()); } catch (e) { setError(e); }
  };
  const free = (conns ?? []).filter((c) => c.client_id === null);
  return (
    <Modal title="Add a QuickBooks client" onClose={onClose} actions={<>
      <button className="btn secondary" onClick={onClose}>Cancel</button>
      <button className="btn primary" disabled={!name.trim() || !realm || saving} onClick={async () => {
        setSaving(true);
        try { const c = await api.createQuickBooksClient(name.trim(), realm); onAdded(c.id, c.name); }
        catch (e) { setError(e); } finally { setSaving(false); }
      }}>{saving ? "Adding…" : "Add client"}</button></>}>
      <div className="stack">
        <label className="field"><span>Client name</span><input className="text" autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Riverside Bakery Ltd" /></label>
        {conns === null ? <p className="muted small">Looking for connected QuickBooks companies…</p> : free.length === 0 ? (
          <div className="warn-box small">
            <b>{conns.length ? "Every connected QuickBooks company is already a client." : "No QuickBooks company is connected on this PC yet."}</b>
            <div style={{ marginTop: 6 }}>Connect one first: you sign in on Intuit's own page, and Entryloc never sees your QuickBooks password.</div>
          </div>) : (
          <label className="field"><span>QuickBooks company</span>
            <select className="text" value={realm} onChange={(e) => setRealm(e.target.value)}>
              {free.map((c) => <option key={c.realm_id} value={c.realm_id}>Company {c.realm_id} ({c.environment})</option>)}
            </select></label>)}
        {signIn?.status === "waiting" && signIn.mode === "local" && (
          <div className="note-box small">Intuit's sign-in page is open in your browser. Sign in, choose the company and click <b>Connect</b>.
            This window updates by itself. <span className="muted">(Waiting up to 5 minutes.)</span></div>)}
        {signIn?.status === "waiting" && signIn.mode === "paste" && (
          <div className="note-box small stack">
            <div>Intuit's sign-in page is open in your browser. Sign in, choose the company and click <b>Connect</b>. Then copy the whole address from the browser's address bar and paste it here:</div>
            <input className="text mono" value={address} onChange={(e) => setAddress(e.target.value)} placeholder="https://…?code=…&state=…&realmId=…" />
            <button className="btn primary small" disabled={!address.trim()} onClick={async () => {
              setError(null);
              try { const s = await api.quickbooksConnectFinish(address.trim()); setSignIn(s); await loadConns(s.realm_id); } catch (e) { setError(e); }
            }}>Finish connecting</button>
          </div>)}
        {signIn?.status === "connected" && <div className="ok-box small">✓ Connected: <b>{signIn.company}</b> (company {signIn.realm_id}). It's chosen above.</div>}
        {signIn?.status === "failed" && <div className="error-box small"><b>QuickBooks didn't connect.</b> {signIn.error}</div>}
        {signIn?.status !== "waiting" && (
          <button className="btn secondary small" onClick={connect}>Connect a QuickBooks company</button>)}
        <p className="small muted">Statements for this client are imported and reviewed here like a Tally client's. Instead of a copy company, Entryloc checks every entry with QuickBooks first; after you approve, it posts them as journal entries.</p>
        <ErrorBox error={error} />
      </div>
    </Modal>
  );
}
