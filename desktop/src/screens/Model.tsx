import { useEffect, useState } from "react";
import { api, type ModelCheck, type ModelInfo } from "../api";
import { useApp } from "../context";
import { Badge, ErrorBox } from "../components/ui";

/** Bring your own model: pick the model server and model the engine uses, check it works, then save. */
export function ModelScreen() {
  const { reviewer, toast } = useApp();
  const [info, setInfo] = useState<ModelInfo | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [provider, setProvider] = useState("ollama");
  const [url, setUrl] = useState("");
  const [model, setModel] = useState("");
  const [models, setModels] = useState<string[] | null>(null);
  const [modelsNote, setModelsNote] = useState("");
  const [check, setCheck] = useState<ModelCheck | null>(null);
  const [busy, setBusy] = useState<"" | "list" | "check" | "save" | "reset">("");

  const load = () => api.model().then((m) => {
    setInfo(m); setProvider(m.provider); setUrl(m.url); setModel(m.model);
    setModels(m.running ? m.models : null);
  }).catch(setError);
  useEffect(() => { load(); }, []);

  const providerInfo = info?.providers.find((p) => p.id === provider);
  const changed = !!info && (provider !== info.provider || url.replace(/\/+$/, "") !== info.url || model.trim() !== info.model);

  const pickProvider = (p: string) => {
    setProvider(p);
    setUrl(info?.providers.find((x) => x.id === p)?.default_url ?? "");
    setModels(null); setModelsNote(""); setCheck(null);
  };

  const listModels = async () => {
    setBusy("list"); setError(null); setModelsNote("");
    try {
      const r = await api.serverModels(provider, url);
      setModels(r.running ? r.models : []);
      setModelsNote(r.running ? (r.models.length ? `${r.models.length} models on this server` : "The server lists no models.") :
        `No answer from ${r.url}. ${r.error ?? ""}`);
    } catch (e) { setError(e); } finally { setBusy(""); }
  };

  const runCheck = async () => {
    setBusy("check"); setError(null); setCheck(null);
    try { setCheck(await api.checkModel({ provider, url, model: model.trim() })); }
    catch (e) { setError(e); } finally { setBusy(""); }
  };

  const save = async () => {
    setBusy("save"); setError(null);
    try {
      const m = await api.setModel({ provider, url, model: model.trim(), reviewer });
      setInfo(m); toast(`The engine now uses ${m.model}.`);
    } catch (e) { setError(e); } finally { setBusy(""); }
  };

  const reset = async () => {
    setBusy("reset"); setError(null); setCheck(null);
    try { await api.resetModel(reviewer); await load(); toast("Back to the default model."); }
    catch (e) { setError(e); } finally { setBusy(""); }
  };

  return (
    <div className="stack">
      <div className="card">
        <div className="row wrap">
          <div>
            <h2 style={{ margin: 0 }}>The AI model the engine uses</h2>
            <div className="small muted">Entryloc ships with Ministral 3 8B on Ollama. You can use your own model instead, on any model server on this PC.</div>
          </div>
          <span className="spacer" />
          {info && <Badge tone={info.running ? "green" : "amber"}>{info.running ? "Answering" : "Not answering"}</Badge>}
        </div>
        {info && (
          <div className="form-grid" style={{ marginTop: 12 }}>
            <div><div className="small muted">In use now</div><div><b>{info.model}</b></div></div>
            <div><div className="small muted">Server</div><div className="mono small">{info.provider} · {info.url}</div></div>
            <div><div className="small muted">Chosen by</div><div className="small">{info.source === "app" ? "this screen (saved on this PC)" : "the engine's settings (default)"}</div></div>
          </div>
        )}
      </div>

      <ErrorBox error={error} onClose={() => setError(null)} />

      <div className="card">
        <h3 style={{ marginTop: 0 }}>Use a different model</h3>
        <div className="form-grid">
          <label className="field"><span>Model server</span>
            <select className="text" value={provider} onChange={(e) => pickProvider(e.target.value)}>
              {(info?.providers ?? []).map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
            </select>
          </label>
          <label className="field"><span>Address on this PC</span>
            <input className="text mono" value={url} onChange={(e) => { setUrl(e.target.value); setModels(null); setCheck(null); }} />
          </label>
        </div>
        {providerInfo && <div className="small muted" style={{ marginTop: 6 }}>{providerInfo.hint}</div>}

        <div className="row wrap" style={{ marginTop: 12, alignItems: "flex-end" }}>
          <label className="field" style={{ flex: "1 1 320px" }}><span>Model</span>
            <input className="text mono" list="model-options" value={model} placeholder="e.g. ministral-3:8b"
              onChange={(e) => { setModel(e.target.value); setCheck(null); }} />
            <datalist id="model-options">{(models ?? []).map((m) => <option key={m} value={m} />)}</datalist>
          </label>
          <button className="btn secondary" disabled={!!busy || !url.trim()} onClick={listModels}>
            {busy === "list" ? "Asking the server…" : "List the server's models"}
          </button>
        </div>
        {modelsNote && <div className="small muted" style={{ marginTop: 6 }}>{modelsNote}</div>}

        <div className="row wrap" style={{ marginTop: 14 }}>
          <button className="btn secondary" disabled={!!busy || !model.trim()} onClick={runCheck}>
            {busy === "check" ? "Checking… (a few minutes on a CPU)" : "Check this model"}
          </button>
          <button className="btn primary" disabled={!!busy || !model.trim() || !changed || !reviewer}
            title={!reviewer ? "Type your name in “Reviewing as” first" : !changed ? "This is already the model in use" : undefined}
            onClick={save}>{busy === "save" ? "Saving…" : "Use this model"}</button>
          <span className="spacer" />
          {info?.source === "app" && (
            <button className="btn ghost" disabled={!!busy || !reviewer} onClick={reset}>Back to the default model</button>
          )}
        </div>
        {!reviewer && <div className="small" style={{ marginTop: 6, color: "var(--amber)" }}>Type your name in “Reviewing as” to change the model. The change is written to the activity log.</div>}

        {check && (
          <div className={check.ok ? "ok-box" : "warn-box"} style={{ marginTop: 14 }}>
            <b>{check.ok ? `Entryloc can use ${check.model}.` : `${check.model} isn't fully usable yet.`}</b>
            <table className="grid" style={{ marginTop: 8 }}>
              <thead><tr><th>Check</th><th>Result</th><th>Seconds</th><th>Detail</th></tr></thead>
              <tbody>
                {check.checks.map((c) => (
                  <tr key={c.name}>
                    <td>{CHECK_LABELS[c.name] ?? c.name}</td>
                    <td><Badge tone={c.ok ? "green" : "amber"}>{c.ok ? "Pass" : "Fail"}</Badge></td>
                    <td>{c.seconds}</td>
                    <td className="small">{c.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!check.ok && <div className="small" style={{ marginTop: 6 }}>Mapping needs the JSON check; the tool-using agent (import jobs) needs the tools check.</div>}
          </div>
        )}
      </div>

      <div className="card small muted">
        The model only suggests. Code checks every suggestion, entries go to the copy company first, and nothing reaches the real books until you approve.
        The address must be on this PC. To score a model on your own test statements, developers can run <span className="mono">python -m ca_ai report-card</span> (see docs/BRING_YOUR_OWN_MODEL.md).
      </div>
    </div>
  );
}

const CHECK_LABELS: Record<string, string> = {
  answers: "Answers a message",
  mapping: "Maps a statement line (JSON)",
  tools: "Calls a tool",
};
