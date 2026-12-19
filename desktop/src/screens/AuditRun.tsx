import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type JtAccount, type JtException, type JtJournal, type JtParamSpec, type JtRun, type JtTestDef, type JtTieRow, type JtValidation } from "../api";
import { useApp } from "../context";
import { Badge, ErrorBox, Modal, fmtDate } from "../components/ui";
import { downloadFile } from "../desktop";
import { formatMoney } from "../money";
import {
  CLASSES, COMPLETENESS, WEEKDAYS, explainButton, explanationState, factsLine, holidayLines, modelDown, progressPercent, runStep, sourceLabel, testStatus,
} from "../jt";

type Tab = "completeness" | "accounts" | "parameters" | "results" | "paper";

export function AuditRun({ runId }: { runId: number }) {
  const { health, go } = useApp();
  const [run, setRun] = useState<JtRun | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [tab, setTab] = useState<Tab>("completeness");
  const tabChosen = useRef(false);

  const load = useCallback(async () => {
    try { setRun(await api.jtRun(runId)); setError(null); } catch (e) { setError(e); }
  }, [runId]);
  useEffect(() => { load(); }, [load]);

  // Poll while the books are loading or the AI is explaining.
  const busy = run?.status === "loading" || run?.explain.status === "running";
  useEffect(() => {
    if (!busy) return;
    const t = setInterval(load, 1500);
    return () => clearInterval(t);
  }, [busy, load]);

  // Open on the tab that matches where the run is (until the user picks one).
  useEffect(() => {
    if (!run || tabChosen.current) return;
    setTab(run.status === "tested" ? "results" : "completeness");
  }, [run?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  const pick = (t: Tab) => { tabChosen.current = true; setTab(t); };

  if (!run) return <div className="stack"><ErrorBox error={error} /><div className="card empty">{error ? "" : "Loading…"}</div></div>;
  const modelUp = health ? (health.model_running ?? health.ollama_running) : undefined;
  const currency = run.currency; // from the books themselves; blank shows plain numbers

  return (
    <div className="stack">
      <div className="row"><button className="btn ghost small" onClick={() => go({ name: "audit" })}>← All audit runs</button></div>
      <div className="card">
        <div className="row wrap" style={{ gap: 10 }}>
          <h2 style={{ margin: 0 }}>{run.client_label}</h2>
          {run.is_sample && <Badge tone="grey" title="Fictitious data made for this demonstration">Synthetic sample</Badge>}
          <Badge tone={COMPLETENESS[run.completeness.status].tone}>{COMPLETENESS[run.completeness.status].label}</Badge>
          <span className="spacer" />
          <span className="small muted">{sourceLabel(run.source)} · {run.period_start} to {run.period_end} · run {run.id}</span>
        </div>
        {run.input_fingerprint && (
          <div className="row small muted" style={{ gap: 6, marginTop: 6 }}>
            Input fingerprint <span className="mono" title={run.input_fingerprint}>{run.input_fingerprint.slice(0, 16)}…</span>
            <button className="btn ghost small" onClick={() => navigator.clipboard?.writeText(run.input_fingerprint ?? "")}>Copy</button>
          </div>
        )}
        <Stepper run={run} />
        {run.status === "loading" && (
          <div style={{ marginTop: 10 }}>
            <div className="progress"><div style={{ width: `${progressPercent(run.progress)}%` }} /></div>
            <p className="small muted" style={{ marginTop: 4 }}>{run.progress.label || "Reading the books…"}</p>
          </div>
        )}
        {run.status === "failed" && (
          <div className="error-box" role="alert" style={{ marginTop: 10 }}>
            <b>This run couldn't load.</b><div>{run.error}</div>
            <div className="row" style={{ gap: 8, marginTop: 8 }}>
              <button className="btn primary small" onClick={() => go({ name: "audit" })}>Start a new run</button>
              <button className="btn secondary small" onClick={() => go({ name: "audit" })}>Fix the data and load again</button>
            </div>
          </div>
        )}
        <ErrorBox error={error} onClose={() => setError(null)} />
      </div>

      {(run.status === "loaded" || run.status === "tested") && (
        <>
          <div className="tabs">
            {([["completeness", "Completeness"], ["accounts", "Accounts"], ["parameters", "Parameters"], ["results", "Results"], ["paper", "Working paper"]] as const)
              .map(([t, label]) => <button key={t} className={tab === t ? "active" : ""} onClick={() => pick(t)}>{label}</button>)}
          </div>
          {tab === "completeness" && <CompletenessTab run={run} currency={currency} onChanged={(r) => { setRun(r); if (r.status === "tested") pick("results"); }} />}
          {tab === "accounts" && <AccountsTab run={run} onSaved={load} />}
          {tab === "parameters" && <ParametersTab run={run} onSaved={setRun} />}
          {tab === "results" && <ResultsTab run={run} currency={currency} modelUp={modelUp} reload={load} />}
          {tab === "paper" && <PaperTab run={run} />}
          {run.is_sample && <ValidationPanel run={run} />}
        </>
      )}
    </div>
  );
}

function Stepper({ run }: { run: JtRun }) {
  const now = runStep(run);
  const steps = ["Load the books", "Check completeness", "Set up the tests", "Results"];
  return (
    <div className="steps" style={{ marginTop: 10 }}>
      {steps.map((s, i) => <span key={s} className={`s ${run.status === "failed" && i === 0 ? "fail" : i + 1 < now ? "done" : i + 1 === now ? "now" : ""}`}>{i + 1}. {s}</span>)}
    </div>
  );
}

// ---- completeness
function CompletenessTab({ run, currency, onChanged }: { run: JtRun; currency: string; onChanged: (r: JtRun) => void }) {
  const [rows, setRows] = useState<JtTieRow[] | null>(null);
  const [reason, setReason] = useState("");
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const c = run.completeness;
  useEffect(() => { api.jtCompleteness(run.id).then((x) => setRows(x.accounts)).catch(setError); }, [run.id]);

  const go = async (override?: string) => {
    setWorking(true); setError(null);
    try { onChanged(await api.jtRunTests(run.id, override)); } catch (e) { setError(e); } finally { setWorking(false); }
  };
  const gated = c.status !== "complete";
  const bad = (rows ?? []).filter((r) => !r.ties);
  const m = (v: string | null) => formatMoney(v, currency, false);

  return (
    <div className="stack">
      <div className="card">
        <div className="row"><h3 style={{ margin: 0 }}>Are the journals the whole ledger?</h3><span className="spacer" />
          <Badge tone={COMPLETENESS[c.status].tone}>{COMPLETENESS[c.status].label}</Badge></div>
        <p className="small muted" style={{ marginTop: 6 }}>
          Entryloc rebuilds each account's closing balance from the opening balance and the journals, and compares it with the client's trial balance.
        </p>
        {c.reasons.length > 0 && <ul>{c.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>}
        {c.status === "complete" && <p>Every account ties. {run.counts.journals.toLocaleString("en-GB")} journals, {run.counts.lines.toLocaleString("en-GB")} lines.</p>}
        <div className="row wrap small muted" style={{ gap: 14 }}>
          <span>Outside the period: {run.counts.outside_period}</span><span>Cancelled or optional left out: {run.counts.excluded_flagged}</span>
          <span>Rows rejected: {run.counts.rejected_rows}</span><span>Unbalanced journals: {c.journals_unbalanced}</span>
        </div>
        {run.override && <div className="note-box" style={{ marginTop: 8 }}><b>Tests were run without completeness</b> on {fmtDate(run.override.at)} by {run.override.by}: {run.override.reason}</div>}
      </div>

      {run.load_problems.length > 0 && (
        <details className="card"><summary><b>{run.load_problems.length} things to know about this load</b></summary>
          <ul>{run.load_problems.map((p, i) => <li key={i}>{p}</li>)}</ul></details>
      )}
      {run.rejected_rows.length > 0 && (
        <details className="card"><summary><b>{run.counts.rejected_rows} rows couldn't be read</b>{run.counts.rejected_rows > run.rejected_rows.length && ` (first ${run.rejected_rows.length} shown)`}</summary>
          <ul className="small">{run.rejected_rows.map((p, i) => <li key={i}>{p}</li>)}</ul></details>
      )}

      {bad.length > 0 && (
        <div className="card flush">
          <div style={{ padding: "14px 16px 4px" }}><h3>Accounts that don't tie</h3></div>
          <table className="grid">
            <thead><tr><th>Account</th><th className="num">Opening</th><th className="num">Movement Dr</th><th className="num">Movement Cr</th>
              <th className="num">Rebuilt closing</th><th className="num">Client's closing</th><th className="num">Difference</th></tr></thead>
            <tbody>{bad.map((r) => (
              <tr key={r.account}><td>{r.name}</td><td className="num">{m(r.opening)}</td><td className="num">{m(r.movement_dr)}</td><td className="num">{m(r.movement_cr)}</td>
                <td className="num">{m(r.rebuilt)}</td><td className="num">{r.in_tb ? m(r.tb_closing) : "not in TB"}</td><td className="num"><b>{m(r.diff)}</b></td></tr>
            ))}</tbody>
          </table>
        </div>
      )}

      <div className="card">
        <h3>Run the tests</h3>
        {gated && (
          <>
            <p>The tests are blocked until the books are shown complete. If you must run them anyway (for example the client's ledger is known to
              be partial), say why. The reason is kept in the activity log and printed on the working paper.</p>
            <textarea className="text" rows={2} style={{ width: "100%" }} value={reason} placeholder="Reason (at least 10 characters)"
              onChange={(e) => setReason(e.target.value)} />
          </>
        )}
        <div className="row" style={{ marginTop: 8 }}>
          {gated
            ? <button className="btn danger" disabled={working || reason.trim().length < 10} onClick={() => go(reason.trim())}>{working ? "Running…" : "Run the tests anyway"}</button>
            : <button className="btn primary" disabled={working} onClick={() => go()}>{working ? "Running…" : run.status === "tested" ? "Run the tests again" : "Run the tests"}</button>}
          <span className="small muted">Account classes and parameters can be set first (see the other tabs).</span>
        </div>
        <ErrorBox error={error} onClose={() => setError(null)} />
      </div>
    </div>
  );
}

// ---- account classes
function AccountsTab({ run, onSaved }: { run: JtRun; onSaved: () => void }) {
  const [accounts, setAccounts] = useState<JtAccount[] | null>(null);
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [error, setError] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);
  const load = useCallback(() => api.jtAccounts(run.id).then(setAccounts).catch(setError), [run.id]);
  useEffect(() => { load(); }, [load]);
  const guessed = (accounts ?? []).some((a) => a.cls_source === "guessed" && !(a.key in edits));

  const save = async () => {
    setSaving(true); setError(null);
    try { setAccounts(await api.jtSetClasses(run.id, edits)); setEdits({}); onSaved(); } catch (e) { setError(e); } finally { setSaving(false); }
  };
  return (
    <div className="stack">
      {guessed && <div className="note-box">Some classes were guessed from account names. Check the ones marked before running the tests.</div>}
      <div className="card flush">
        {accounts === null ? <div className="empty">Loading…</div> : (
          <table className="grid">
            <thead><tr><th>Code</th><th>Account</th><th>Group</th><th className="num">Lines</th><th>Class</th></tr></thead>
            <tbody>{accounts.map((a) => {
              const val = edits[a.key] ?? a.cls;
              return (
                <tr key={a.key} style={a.cls_source === "guessed" && !(a.key in edits) ? { background: "var(--amber-tint)" } : undefined}>
                  <td>{a.code}</td><td>{a.name}</td><td>{a.group}</td><td className="num">{a.lines}</td>
                  <td><select className="text" value={val} aria-label={`Class of ${a.name}`}
                    onChange={(e) => setEdits((x) => (e.target.value === a.cls ? Object.fromEntries(Object.entries(x).filter(([k]) => k !== a.key)) : { ...x, [a.key]: e.target.value }))}>
                    {CLASSES.map((c) => <option key={c}>{c}</option>)}</select>
                    {a.cls_source === "guessed" && !(a.key in edits) && <span className="small"> guessed</span>}
                    {a.cls_source === "user" && !(a.key in edits) && <span className="small muted"> set by you</span>}</td>
                </tr>
              );
            })}</tbody>
          </table>
        )}
      </div>
      <div className="row"><button className="btn primary" disabled={saving || Object.keys(edits).length === 0} onClick={save}>{saving ? "Saving…" : `Save ${Object.keys(edits).length || ""} change${Object.keys(edits).length === 1 ? "" : "s"}`}</button>
        <span className="small muted">Saving doesn't re-run the tests: run them again from the Completeness tab.</span></div>
      <ErrorBox error={error} onClose={() => setError(null)} />
    </div>
  );
}

// ---- parameters
function ParametersTab({ run, onSaved }: { run: JtRun; onSaved: (r: JtRun) => void }) {
  const [defs, setDefs] = useState<JtTestDef[] | null>(null);
  const [edits, setEdits] = useState<Record<string, unknown>>({});
  const [holidayText, setHolidayText] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);
  useEffect(() => { api.jtTests().then(setDefs).catch(setError); }, []);

  const specs = useMemo(() => {
    const seen = new Map<string, { spec: JtParamSpec; tests: string[] }>();
    for (const t of defs ?? []) for (const p of t.parameters) {
      const x = seen.get(p.name); if (x) x.tests.push(t.id); else seen.set(p.name, { spec: p, tests: [t.id] });
    }
    return Array.from(seen.values());
  }, [defs]);
  const value = (name: string) => (name in edits ? edits[name] : run.params[name]);
  const set = (name: string, v: unknown) => setEdits((e) => ({ ...e, [name]: v }));
  const holidays = holidayText ?? ((value("holidays") as string[] | undefined) ?? []).join("\n");

  const save = async () => {
    setSaving(true); setError(null);
    try {
      const send = { ...edits };
      if (holidayText !== null) {
        const h = holidayLines(holidayText);
        if (h.bad.length) throw new Error(`These holidays aren't dates (use YYYY-MM-DD): ${h.bad.join(", ")}`);
        send.holidays = h.dates;
      }
      onSaved(await api.jtSetParams(run.id, send)); setEdits({}); setHolidayText(null);
    } catch (e) { setError(e); } finally { setSaving(false); }
  };

  if (!defs) return <div className="card empty">Loading…</div>;
  const dirty = Object.keys(edits).length > 0 || holidayText !== null;
  return (
    <div className="stack">
      <div className="card">
        <h3>Test parameters</h3>
        <p className="small muted">Defaults are shown; change what suits this client. Each change is recorded in the activity log. Run the tests again afterwards.</p>
        <div className="form-grid">
          {specs.map(({ spec, tests }) => {
            const v = value(spec.name);
            const hint = spec.name === "large_amount" ? "Your performance materiality or another threshold. Required for JT17." : spec.description;
            return (
              <label className="field" key={spec.name} style={spec.type === "dates" || spec.type === "words" ? { gridColumn: "1 / -1" } : undefined}>
                <span>{spec.name.replace(/_/g, " ")} <span className="small muted">({tests.join(", ")})</span></span>
                {spec.type === "weekdays" ? (
                  <div className="row wrap">{WEEKDAYS.map((d, i) => {
                    const days = (v as number[] | undefined) ?? [];
                    return <label key={d} className="small row" style={{ gap: 3 }}><input type="checkbox" checked={days.includes(i + 1)}
                      onChange={(e) => set(spec.name, e.target.checked ? [...days, i + 1].sort() : days.filter((x) => x !== i + 1))} />{d.slice(0, 3)}</label>;
                  })}</div>
                ) : spec.type === "dates" ? (
                  <textarea className="text" rows={4} value={holidays} onChange={(e) => setHolidayText(e.target.value)} placeholder="One date per line, 2026-12-25" />
                ) : spec.type === "words" ? (
                  <textarea className="text" rows={2} value={((v as string[] | undefined) ?? []).join("\n")} placeholder="One per line"
                    onChange={(e) => set(spec.name, e.target.value.split("\n").map((x) => x.trim()).filter(Boolean))} />
                ) : spec.type === "choice" ? (
                  <select className="text" value={String(v ?? spec.default)} onChange={(e) => set(spec.name, e.target.value)}>{spec.choices.map((c) => <option key={c}>{c}</option>)}</select>
                ) : (
                  <input className="text" inputMode="decimal" value={v == null ? "" : String(v)} onChange={(e) => set(spec.name, e.target.value)} />
                )}
                <span className="small muted">{hint}</span>
              </label>
            );
          })}
        </div>
        <div className="row" style={{ marginTop: 10 }}>
          <button className="btn primary" disabled={!dirty || saving} onClick={save}>{saving ? "Saving…" : "Save parameters"}</button>
        </div>
        <ErrorBox error={error} onClose={() => setError(null)} />
      </div>
    </div>
  );
}

// ---- results
function ResultsTab({ run, currency, modelUp, reload }: { run: JtRun; currency: string; modelUp: boolean | undefined; reload: () => void }) {
  const [open, setOpen] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const btn = explainButton(run, modelUp);
  const down = modelDown(run, modelUp);
  if (run.status !== "tested" && !run.results_stale) return <div className="card empty">The tests haven't been run yet. Run them from the Completeness tab.</div>;

  const explain = async () => {
    setError(null);
    try { await api.jtExplain(run.id); reload(); } catch (e) { setError(e); }
  };
  const x = run.explain;
  return (
    <div className="stack">
      {run.results_stale && (
        <div className="error-box" role="alert">
          <b>These results are stale.</b> The parameters or account classes were changed after the tests ran, so these results come from the earlier
          settings. Run the tests again (Completeness tab) before relying on them.
        </div>
      )}
      {x.status === "failed" && (
        <div className="error-box" role="alert">
          <b>Explaining the exceptions failed.</b> {x.message || "The AI step stopped before it finished."}
          <div style={{ marginTop: 6 }}><button className="btn secondary small" disabled={run.status !== "tested"} onClick={explain}>Try again</button></div>
        </div>
      )}
      {down && <div className="note-box">The AI model isn't reachable. Results and the working paper are complete without explanations; they show as pending.</div>}
      <div className="row wrap" style={{ gap: 10 }}>
        <button className="btn secondary" disabled={btn.disabled} title={btn.title} onClick={explain}>{btn.label}</button>
        <span className="small muted">Explained {x.done} · withheld {x.withheld} · pending {x.pending}{x.stale > 0 && ` (${x.stale} stale)`}</span>
        <span className="spacer" />
        <span className="small muted">Results fingerprint <span className="mono">{(run.results_fingerprint ?? "").slice(0, 12)}</span> · rules {run.rules_version}</span>
      </div>
      <ErrorBox error={error} onClose={() => setError(null)} />
      <div className="form-grid" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(300px, 1fr))" }}>
        {run.tests.map((t) => {
          const st = testStatus(t);
          return (
            <button key={t.id} className="card" style={{ textAlign: "left", cursor: t.status === "run" ? "pointer" : "default", outline: open === t.id ? "2px solid var(--green)" : undefined }}
              onClick={() => t.status === "run" && setOpen(open === t.id ? null : t.id)}>
              <div className="row"><b>{t.id}</b> {t.name}</div>
              <div style={{ margin: "6px 0" }}><Badge tone={st.tone}>{st.label}</Badge></div>
              {t.status === "run" && (
                <div className="small">
                  Population {t.population_count} · {formatMoney(t.population_value, currency)}<br />
                  <b>Exceptions {t.exception_count}</b> · {formatMoney(t.exception_value, currency)}
                </div>
              )}
            </button>
          );
        })}
      </div>
      {open && <ExceptionTable run={run} testId={open} currency={currency} key={`${open}-${run.results_fingerprint}-${x.done}-${x.withheld}`} />}
    </div>
  );
}

const PAGE = 200;
function ExceptionTable({ run, testId, currency }: { run: JtRun; testId: string; currency: string }) {
  const [page, setPage] = useState(0);
  const [data, setData] = useState<{ total: number; rows: JtException[] } | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [view, setView] = useState<string | null>(null);
  useEffect(() => { api.jtExceptions(run.id, testId, page * PAGE, PAGE).then(setData).catch(setError); }, [run.id, testId, page]);
  const t = run.tests.find((x) => x.id === testId);
  return (
    <div className="card flush">
      <div style={{ padding: "14px 16px 4px" }}><h3>{testId} {t?.name}</h3></div>
      <ErrorBox error={error} />
      {data === null ? <div className="empty">Loading…</div> : data.total === 0 ? (
        <div className="empty">No exceptions: {t?.population_count ?? 0} journals tested.</div>
      ) : (
        <>
          <table className="grid">
            <thead><tr><th>Journal</th><th>Dates</th><th>User</th><th>Narration</th><th className="num">Value</th><th>Why flagged</th><th>Explanation</th></tr></thead>
            <tbody>{data.rows.map((r, i) => {
              const ex = explanationState(r.explanation);
              return (
                <tr key={`${r.journal_key ?? r.subject}-${i}`}>
                  <td>{r.journal_key ? <button className="linkish" onClick={() => setView(r.journal_key)}>{r.number || r.journal_key}</button> : r.subject}
                    {r.jtype && <div className="small muted">{r.jtype}</div>}</td>
                  <td className="small">{r.posting_date}{r.entry_date && r.entry_date !== r.posting_date && <div className="muted">entered {r.entry_date}</div>}</td>
                  <td>{r.entered_by}</td>
                  <td style={{ maxWidth: 220 }}>{r.narration}</td>
                  <td className="num">{r.journal_key ? formatMoney(r.value, currency, false) : ""}</td>
                  <td className="small" style={{ maxWidth: 260 }}>{factsLine(r.facts)}</td>
                  <td style={{ maxWidth: 320 }}>
                    <Badge tone={ex.tone}>{ex.label}</Badge>
                    {ex.text && <div className="small" style={{ background: "var(--indigo-tint)", borderRadius: 6, padding: "4px 8px", marginTop: 4 }}>
                      {ex.text}{ex.note && <div className="muted"><i>Evidence to check:</i> {ex.note}</div>}
                      {ex.tone === "indigo" && <div className="muted">AI explanation: does not change the result</div>}</div>}
                    {!ex.text && ex.note && <div className="small muted">{ex.note}</div>}
                  </td>
                </tr>
              );
            })}</tbody>
          </table>
          {data.total > PAGE && (
            <div className="row" style={{ padding: 12 }}>
              <button className="btn secondary small" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</button>
              <span className="small muted">{page * PAGE + 1} to {Math.min(data.total, (page + 1) * PAGE)} of {data.total}</span>
              <button className="btn secondary small" disabled={(page + 1) * PAGE >= data.total} onClick={() => setPage(page + 1)}>Next</button>
            </div>
          )}
        </>
      )}
      {view && <JournalModal runId={run.id} jkey={view} currency={currency} onClose={() => setView(null)} />}
    </div>
  );
}

function JournalModal({ runId, jkey, currency, onClose }: { runId: number; jkey: string; currency: string; onClose: () => void }) {
  const [j, setJ] = useState<JtJournal | null>(null);
  const [error, setError] = useState<unknown>(null);
  useEffect(() => { api.jtJournal(runId, jkey).then(setJ).catch(setError); }, [runId, jkey]);
  return (
    <Modal title={j ? `Journal ${j.number}` : "Journal"} onClose={onClose} actions={<button className="btn secondary" onClick={onClose}>Close</button>}>
      <ErrorBox error={error} />
      {j && (
        <>
          <p className="small">{j.jtype} · posted {j.posting_date}{j.entry_date && ` · entered ${j.entry_date}`}{j.entered_by && ` by ${j.entered_by}`}</p>
          <p>{j.narration}</p>
          <table className="grid"><thead><tr><th>Account</th><th>Class</th><th className="num">Debit</th><th className="num">Credit</th><th>Description</th></tr></thead>
            <tbody>{j.lines.map((l) => (
              <tr key={l.line_no}><td>{l.account_name ?? l.account}</td><td>{l.class}</td>
                <td className="num">{Number(l.debit) ? formatMoney(l.debit, currency, false) : ""}</td>
                <td className="num">{Number(l.credit) ? formatMoney(l.credit, currency, false) : ""}</td><td>{l.description}</td></tr>
            ))}</tbody></table>
          <p className="small muted" style={{ marginTop: 8 }}>Flagged by: {j.flagged_by.map((f) => `${f.test_id} ${f.name}`).join("; ")}</p>
        </>
      )}
    </Modal>
  );
}

// ---- working paper
function PaperTab({ run }: { run: JtRun }) {
  const { toast } = useApp();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const filename = `entryloc-journal-testing-${run.client_label.replace(/[^A-Za-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 40) || "client"}-${run.period_end}-run${run.id}.xlsx`;
  return (
    <div className="card">
      <h3>Excel working paper</h3>
      <p>Cover, summary, completeness, parameters, one sheet per test with the exceptions and explanations, the full population, and this run's activity log.
        {run.status !== "tested" && !run.results_stale && " The tests haven't been run, so the test sheets will be empty."}</p>
      {run.results_stale && <div className="warn-box small"><b>Results are stale.</b> Parameters or account classes changed after the tests ran. The paper holds the old results and is marked stale on every sheet; run the tests again for a current one.</div>}
      <p className="small muted">Tests are run by deterministic code. AI text explains exceptions and never changes a result. The audit firm remains responsible for the procedures and conclusions.</p>
      <p className="small muted">Input fingerprint <span className="mono">{run.input_fingerprint}</span></p>
      <button className="btn primary" disabled={busy} onClick={async () => {
        setBusy(true); setError(null);
        try { await downloadFile(api.jtWorkpaperPath(run.id), filename); toast("Working paper saved to your downloads."); } catch (e) { setError(e); } finally { setBusy(false); }
      }}>{busy ? "Preparing…" : "Download the working paper (.xlsx)"}</button>
      <ErrorBox error={error} onClose={() => setError(null)} />
    </div>
  );
}

// ---- sample runs: compare with the answers known in advance
function ValidationPanel({ run }: { run: JtRun }) {
  const [v, setV] = useState<JtValidation | null>(null);
  const [error, setError] = useState<unknown>(null);
  useEffect(() => { setV(null); api.jtValidation(run.id).then(setV).catch(setError); }, [run.id, run.status, run.results_fingerprint]);
  return (
    <div className="card">
      <h3>Check against expected results</h3>
      <ErrorBox error={error} />
      {v && (
        <>
          <p><b>{v.matched} of {v.total} checks match</b> <Badge tone={v.passed ? "green" : "red"}>{v.passed ? "Passed" : "Differences"}</Badge></p>
          <ul className="small" style={{ listStyle: "none", paddingLeft: 0 }}>
            {v.items.map((i, k) => (
              <li key={k}>{i.ok ? "✓" : "✗"} {i.what}{!i.ok && <span className="muted"> (expected {JSON.stringify(i.expected)}, got {JSON.stringify(i.actual)})</span>}</li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
