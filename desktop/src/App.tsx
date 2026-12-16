import { useCallback, useEffect, useState } from "react";
import { api, ApiError, type Company, type Health } from "./api";
import { App as Ctx, type Screen } from "./context";
import { Toast } from "./components/ui";
import { Statements } from "./screens/Statements";
import { Review } from "./screens/Review";
import { Clients } from "./screens/Clients";
import { Activity } from "./screens/Activity";
import { ModelScreen } from "./screens/Model";
import { Chat } from "./screens/Chat";

const saved = (k: string) => localStorage.getItem(`entryloc.${k}`) ?? "";
const save = (k: string, v: string) => localStorage.setItem(`entryloc.${k}`, v);

export default function App() {
  const [screen, setScreen] = useState<Screen>({ name: "statements" });
  const [reviewer, setReviewer] = useState(saved("reviewer"));
  const [companies, setCompanies] = useState<Company[]>([]);
  const [companyId, setCompanyId] = useState<number | null>(Number(saved("company")) || null);
  const [health, setHealth] = useState<Health | null>(null);
  const [engineDown, setEngineDown] = useState(false);
  const [logOk, setLogOk] = useState<boolean | null>(null);
  const [toast, setToast] = useState("");

  const reloadCompanies = useCallback(async () => {
    try {
      const list = await api.companies();
      setCompanies(list);
      setCompanyId((id) => (list.some((c) => c.id === id) ? id : list[0]?.id ?? null));
    } catch { /* the status bar shows the engine is down */ }
  }, []);

  useEffect(() => {
    let alive = true;
    const tick = async () => {
      try {
        const h = await api.health();
        if (!alive) return;
        setHealth(h);
        setEngineDown(false);
      } catch (e) {
        if (alive && e instanceof ApiError && e.status === 0) setEngineDown(true);
      }
    };
    const verify = () => api.auditVerify().then((v) => alive && setLogOk(v.ok)).catch(() => alive && setLogOk(null));
    tick(); verify(); reloadCompanies();
    const t1 = setInterval(tick, 10_000), t2 = setInterval(verify, 60_000);
    return () => { alive = false; clearInterval(t1); clearInterval(t2); };
  }, [reloadCompanies]);

  useEffect(() => { if (!engineDown) reloadCompanies(); }, [engineDown, reloadCompanies]);

  const company = companies.find((c) => c.id === companyId) ?? null;
  const selectCompany = (id: number) => { setCompanyId(id); save("company", String(id)); setScreen({ name: "statements" }); };
  const go = (s: Screen) => setScreen(s);

  const nav: Array<[Screen["name"], string]> = [["statements", "Statements"], ["chat", "Ask Entryloc"], ["clients", "Clients & ledgers"], ["activity", "Activity log"], ["model", "AI model"]];
  const title = { statements: "Statements", review: "Review sheet", clients: "Clients & ledgers", activity: "Activity log", model: "AI model", chat: "Ask Entryloc" }[screen.name];
  const modelUp = health ? (health.model_running ?? health.ollama_running) : undefined;

  return (
    <Ctx.Provider value={{ reviewer: reviewer.trim(), company, companies, health, go, toast: setToast, reloadCompanies, selectCompany }}>
      <div className="shell">
        <aside className="sidebar">
          <div className="brand">Entry<span>loc</span></div>
          <div className="nav-label">Client</div>
          <div className="client-pick">
            <select aria-label="Client" value={companyId ?? ""} onChange={(e) => selectCompany(Number(e.target.value))}>
              {companies.length === 0 && <option value="">No clients yet</option>}
              {companies.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </div>
          <nav className="nav">
            {nav.map(([name, label]) => (
              <button key={name} className={screen.name === name || (name === "statements" && screen.name === "review") ? "active" : ""}
                onClick={() => go({ name } as Screen)}>{label}</button>
            ))}
            <div className="nav-label">Coming next</div>
            <button className="later" disabled title="Backend ready; screen not built yet">Import jobs</button>
            <button className="later" disabled title="Backend ready; screen not built yet">What it has learned</button>
          </nav>
          <div className="spacer" />
          <div className="small" style={{ color: "#8a9ab3", padding: "0 8px" }}>Runs on this PC only. Client data never leaves the office.</div>
        </aside>

        <main className="main">
          <header className="header">
            <h1>{title}</h1>
            {company && <span className="muted">{company.name}</span>}
            <span className="spacer" />
            <label className="who">
              Reviewing as
              <input value={reviewer} placeholder="Your name, e.g. CA Mehta" aria-label="Reviewing as"
                onChange={(e) => { setReviewer(e.target.value); save("reviewer", e.target.value); }}
                style={!reviewer.trim() ? { borderColor: "var(--amber)" } : undefined} />
            </label>
          </header>
          <div className="content">
            {engineDown ? <EngineDown /> :
              screen.name === "statements" ? <Statements /> :
              screen.name === "review" ? <Review batchId={screen.batchId} key={screen.batchId} /> :
              screen.name === "clients" ? <Clients /> :
              screen.name === "model" ? <ModelScreen /> :
              screen.name === "chat" ? <Chat /> : <Activity />}
          </div>
        </main>

        <footer className="statusbar">
          <span><i className={`dot ${engineDown ? "bad" : health ? "ok" : "wait"}`} />Engine {engineDown ? "not running" : "running"}</span>
          <button className="linkish" title={`${health?.model ?? ""}: change it on the AI model screen`} onClick={() => go({ name: "model" })}>
            <i className={`dot ${modelUp ? "ok" : health ? "bad" : ""}`} />Model {health ? (modelUp ? health.model : "not reachable") : "…"}
          </button>
          <span><i className={`dot ${health?.tally_running ? "ok" : health ? "bad" : ""}`} />TallyPrime {health ? (health.tally_running ? "running" : "not reachable") : "…"}</span>
          <span><i className={`dot ${logOk ? "ok" : logOk === false ? "bad" : ""}`} />Activity log {logOk ? "intact" : logOk === false ? "BROKEN: check it" : "…"}</span>
          <span className="spacer" />
          {health && !health.tally_running && <span className="alert">Tally isn't reachable: open TallyPrime before writing entries.</span>}
          {health && health.tally_running && !modelUp && <span className="alert">The model isn't reachable: mapping waits until it is.</span>}
        </footer>
      </div>
      {toast && <Toast text={toast} onDone={() => setToast("")} />}
    </Ctx.Provider>
  );
}

function EngineDown() {
  return (
    <div className="card empty">
      <h2>Entryloc's engine isn't running on this PC</h2>
      <p>Start it, then this screen reconnects by itself within 10 seconds:</p>
      <p className="mono">cd D:\ca-ai\repo; .venv\Scripts\python -m ca_ai serve</p>
    </div>
  );
}
