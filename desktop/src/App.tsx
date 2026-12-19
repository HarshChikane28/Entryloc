import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, session, SIGNED_OUT_EVENT, type Company, type Health, type Software, type User } from "./api";
import { App as Ctx, BOOKS, type Screen } from "./context";
import { Toast } from "./components/ui";
import { Account } from "./components/Account";
import { SignIn } from "./screens/SignIn";
import { ChooseBooks } from "./screens/ChooseBooks";
import { Statements } from "./screens/Statements";
import { Review } from "./screens/Review";
import { Clients } from "./screens/Clients";
import { Activity } from "./screens/Activity";
import { ModelScreen } from "./screens/Model";
import { Chat } from "./screens/Chat";
import { AuditMode } from "./screens/AuditMode";
import { AuditRun } from "./screens/AuditRun";
import { Reconcile } from "./screens/Reconcile";
import { ReconRun } from "./screens/ReconRun";

// Signed out after this long without a key press or mouse use, so an unattended PC doesn't show client data.
const LOCK_AFTER_MINUTES = 15;

const savedCompany = (s: Software) => Number(localStorage.getItem(`entryloc.company.${s}`)) || null;
const saveCompany = (s: Software, id: number) => localStorage.setItem(`entryloc.company.${s}`, String(id));
const savedBooks = () => (sessionStorage.getItem("entryloc.software") as Software | null);

export default function App() {
  const [checked, setChecked] = useState(false);
  const [hasUsers, setHasUsers] = useState(true);
  const [user, setUser] = useState<User | null>(null);
  const [software, setSoftware] = useState<Software | null>(savedBooks());
  const [signedOutWhy, setSignedOutWhy] = useState("");
  const [health, setHealth] = useState<Health | null>(null);
  const [engineDown, setEngineDown] = useState(false);

  // Who is signed in (a reload keeps the session; closing the app ends it).
  const checkAuth = useCallback(async () => {
    try {
      const s = await api.authStatus();
      setHasUsers(s.has_users);
      setUser(s.user);
      if (!s.user) session.clear();
      setEngineDown(false);
    } catch (e) {
      if (e instanceof ApiError && e.status === 0) setEngineDown(true);
    } finally { setChecked(true); }
  }, []);

  useEffect(() => { checkAuth(); }, [checkAuth]);

  // What's running, every 10 seconds (open without signing in: it has no client data).
  const wasDown = useRef(false);
  useEffect(() => {
    let alive = true;
    const tick = async () => {
      try {
        const h = await api.health();
        if (!alive) return;
        setHealth(h);
        setEngineDown(false);
        if (wasDown.current) { wasDown.current = false; checkAuth(); }
      } catch (e) {
        if (alive && e instanceof ApiError && e.status === 0) { setEngineDown(true); wasDown.current = true; }
      }
    };
    tick();
    const t = setInterval(tick, 10_000);
    return () => { alive = false; clearInterval(t); };
  }, [checkAuth]);

  const signOut = useCallback(async (why = "") => {
    try { if (session.get()) await api.logout(); } catch { /* already signed out */ }
    session.clear();
    sessionStorage.removeItem("entryloc.software");
    setUser(null); setSoftware(null); setSignedOutWhy(why);
  }, []);

  // The engine ended the session (timed out, password changed): back to the sign-in page.
  useEffect(() => {
    const ended = () => { setUser(null); setSoftware(null); setSignedOutWhy("Your session ended. Sign in again."); };
    window.addEventListener(SIGNED_OUT_EVENT, ended);
    return () => window.removeEventListener(SIGNED_OUT_EVENT, ended);
  }, []);

  // Sign out after a while without use.
  const lastUse = useRef(Date.now());
  useEffect(() => {
    if (!user) return;
    const used = () => { lastUse.current = Date.now(); };
    const events = ["mousedown", "keydown", "wheel", "touchstart", "mousemove"] as const;
    events.forEach((e) => window.addEventListener(e, used, { passive: true }));
    lastUse.current = Date.now();
    const t = setInterval(() => {
      if (Date.now() - lastUse.current > LOCK_AFTER_MINUTES * 60_000)
        signOut(`Signed out after ${LOCK_AFTER_MINUTES} minutes without use, so nobody else can see client data.`);
    }, 20_000);
    return () => { events.forEach((e) => window.removeEventListener(e, used)); clearInterval(t); };
  }, [user, signOut]);

  const choose = (s: Software) => { sessionStorage.setItem("entryloc.software", s); setSoftware(s); };

  if (!checked) return <div className="gate"><div className="gate-card"><div className="gate-brand">Entry<span>loc</span></div><p className="muted">Starting…</p></div></div>;
  if (!user) return <SignIn hasUsers={hasUsers} engineDown={engineDown} key={String(hasUsers)} notice={signedOutWhy}
    onSignedIn={(u) => { setUser(u); setHasUsers(true); setSignedOutWhy(""); }} />;
  if (!software) return <ChooseBooks user={user} health={health} onChoose={choose} onSignOut={() => signOut()} />;
  return <Main user={user} software={software} health={health} engineDown={engineDown}
    onSwitchBooks={() => { sessionStorage.removeItem("entryloc.software"); setSoftware(null); }}
    onSignOut={signOut} key={`${user.id}-${software}`} />;
}

/** Page 3: the main page, for one software's clients. */
function Main({ user, software, health, engineDown, onSwitchBooks, onSignOut }: {
  user: User; software: Software; health: Health | null; engineDown: boolean;
  onSwitchBooks: () => void; onSignOut: (why?: string) => void;
}) {
  const [screen, setScreen] = useState<Screen>({ name: "statements" });
  const [companies, setCompanies] = useState<Company[]>([]);
  const [companyId, setCompanyId] = useState<number | null>(savedCompany(software));
  const [logOk, setLogOk] = useState<boolean | null>(null);
  const [toast, setToast] = useState("");
  const [account, setAccount] = useState(false);

  const reloadCompanies = useCallback(async () => {
    try {
      const list = await api.companies(software);
      setCompanies(list);
      setCompanyId((id) => (list.some((c) => c.id === id) ? id : list[0]?.id ?? null));
    } catch { /* the status bar shows the engine is down */ }
  }, [software]);

  useEffect(() => {
    let alive = true;
    const verify = () => api.auditVerify().then((v) => alive && setLogOk(v.ok)).catch(() => alive && setLogOk(null));
    verify(); reloadCompanies();
    const t = setInterval(verify, 60_000);
    return () => { alive = false; clearInterval(t); };
  }, [reloadCompanies]);

  useEffect(() => { if (!engineDown) reloadCompanies(); }, [engineDown, reloadCompanies]);

  const company = companies.find((c) => c.id === companyId) ?? null;
  const selectCompany = (id: number) => { setCompanyId(id); saveCompany(software, id); setScreen({ name: "statements" }); };
  const go = (s: Screen) => setScreen(s);

  const nav: Array<[Screen["name"], string]> = [["statements", "Statements"], ["audit", "Audit mode"], ["reconcile", "Reconciliation"], ["chat", "Ask Entryloc"], ["clients", "Clients & ledgers"], ["activity", "Activity log"], ["model", "AI model"]];
  const title = screen.name === "auditRun" ? `Audit run #${screen.runId}` : screen.name === "reconRun" ? `Reconciliation #${screen.runId}` : {
    statements: "Statements", review: "Review sheet", clients: "Clients & ledgers", activity: "Activity log", model: "AI model",
    chat: "Ask Entryloc", audit: "Audit mode: journal testing", reconcile: "GST/VAT reconciliation",
  }[screen.name];
  const modelUp = health ? (health.model_running ?? health.ollama_running) : undefined;
  const tally = software === "tally";

  return (
    <Ctx.Provider value={{ reviewer: user.display_name, user, software, company, companies, health, go, toast: setToast, reloadCompanies, selectCompany }}>
      <div className="shell">
        <aside className="sidebar">
          <div className="brand">Entry<span>loc</span></div>
          <div className="books-pill">
            <span>{BOOKS[software]}</span>
            <button className="linkish" onClick={onSwitchBooks} title="Choose TallyPrime or QuickBooks">Switch</button>
          </div>
          <div className="nav-label">Client</div>
          <div className="client-pick">
            <select aria-label="Client" value={companyId ?? ""} onChange={(e) => selectCompany(Number(e.target.value))}>
              {companies.length === 0 && <option value="">No clients yet</option>}
              {companies.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </div>
          <nav className="nav">
            {nav.map(([name, label]) => (
              <button key={name} className={screen.name === name || (name === "statements" && screen.name === "review") || (name === "audit" && screen.name === "auditRun") || (name === "reconcile" && screen.name === "reconRun") ? "active" : ""}
                onClick={() => go({ name } as Screen)}>{label}</button>
            ))}
          </nav>
          <div className="spacer" />
          <div className="small" style={{ color: "#8a9ab3", padding: "0 8px" }}>Runs on this PC. Client data stays in the office.</div>
        </aside>

        <main className="main">
          <header className="header">
            <h1>{title}</h1>
            {company && <span className="muted">{company.name}</span>}
            <span className="spacer" />
            <button className="user-chip" onClick={() => setAccount(true)} title="Your account: password and users">
              <span className="avatar">{user.display_name.replace(/^CA\s+/i, "").slice(0, 1).toUpperCase()}</span>{user.display_name}
            </button>
            <button className="btn ghost small" onClick={() => onSignOut()}>Sign out</button>
          </header>
          <div className="content">
            {engineDown ? <EngineDown /> :
              screen.name === "statements" ? <Statements /> :
              screen.name === "review" ? <Review batchId={screen.batchId} key={screen.batchId} /> :
              screen.name === "clients" ? <Clients /> :
              screen.name === "model" ? <ModelScreen /> :
              screen.name === "chat" ? <Chat /> :
              screen.name === "audit" ? <AuditMode /> :
              screen.name === "auditRun" ? <AuditRun runId={screen.runId} key={screen.runId} /> :
              screen.name === "reconcile" ? <Reconcile /> :
              screen.name === "reconRun" ? <ReconRun runId={screen.runId} key={screen.runId} /> : <Activity />}
          </div>
        </main>

        <footer className="statusbar">
          <span><i className={`dot ${engineDown ? "bad" : health ? "ok" : "wait"}`} />Engine {engineDown ? "not running" : "running"}</span>
          <button className="linkish" title={`${health?.model ?? ""}: change it on the AI model screen`} onClick={() => go({ name: "model" })}>
            <i className={`dot ${modelUp ? "ok" : health ? "bad" : ""}`} />Model {health ? (modelUp ? health.model : "not reachable") : "…"}
          </button>
          {tally ? <span><i className={`dot ${health?.tally_running ? "ok" : health ? "bad" : ""}`} />TallyPrime {health ? (health.tally_running ? "running" : "not reachable") : "…"}</span>
            : <span><i className="dot ok" />QuickBooks (sandbox)</span>}
          <span><i className={`dot ${logOk ? "ok" : logOk === false ? "bad" : ""}`} />Activity log {logOk ? "intact" : logOk === false ? "BROKEN: check it" : "…"}</span>
          <span className="spacer" />
          {tally && health && !health.tally_running && <span className="alert">Tally isn't reachable: open TallyPrime before writing entries.</span>}
          {(!tally || health?.tally_running) && health && !modelUp && <span className="alert">The model isn't reachable: mapping waits until it is.</span>}
        </footer>
      </div>
      {account && <Account user={user} toast={setToast} onClose={() => setAccount(false)}
        onPasswordChanged={() => { setAccount(false); onSignOut("Password changed. Sign in with the new password."); }} />}
      {toast && <Toast text={toast} onDone={() => setToast("")} />}
    </Ctx.Provider>
  );
}

function EngineDown() {
  return (
    <div className="card empty">
      <h2>Entryloc's engine isn't answering</h2>
      <p>The app starts it by itself; it can take a few seconds. This screen reconnects within 10 seconds.</p>
      <p className="small muted">If this stays, close Entryloc and open it again. Running from source? Start it with:
        <span className="mono"> .venv\Scripts\python -m ca_ai serve</span></p>
    </div>
  );
}
