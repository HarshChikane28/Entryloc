import { useCallback, useEffect, useRef, useState } from "react";
import { api, type JtValidation, type ReconDoc, type ReconItem, type ReconRun as Run } from "../api";
import { useApp } from "../context";
import { Badge, ErrorBox, Modal, fmtDate } from "../components/ui";
import { downloadFile } from "../desktop";
import { BOX_STATUS, GST_BUCKETS, aiState, differingHeads, explainLabel, flagText, itcAtRiskTone, modelWentDown, signed } from "../recon";

const HEADS: Array<[string, string]> = [["taxable", "Taxable"], ["igst", "IGST"], ["cgst", "CGST"], ["sgst", "SGST"], ["cess", "Cess"]];

export function ReconRun({ runId }: { runId: number }) {
  const { health, go, toast } = useApp();
  const [run, setRun] = useState<Run | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    try { setRun(await api.reconRun(runId)); setError(null); } catch (e) { setError(e); }
  }, [runId]);
  useEffect(() => { load(); }, [load]);
  const polling = run?.status === "loading" || run?.explain.status === "running";
  useEffect(() => {
    if (!polling) return;
    const t = setInterval(load, 1500);
    return () => clearInterval(t);
  }, [polling, load]);

  if (!run) return <div className="stack"><ErrorBox error={error} /><div className="card empty">{error ? "" : "Loading…"}</div></div>;
  const modelUp = health ? (health.model_running ?? health.ollama_running) : undefined;
  const gst = run.kind === "gst_2b";
  const filename = `entryloc-${gst ? "gst" : "vat"}-reconciliation-${run.client_label.replace(/[^A-Za-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 40) || "client"}-run${run.id}.xlsx`;

  const explain = async () => {
    setBusy(true); setError(null);
    try { await api.reconExplain(run.id); await load(); } catch (e) { setError(e); } finally { setBusy(false); }
  };

  return (
    <div className="stack">
      <div className="row"><button className="btn ghost small" onClick={() => go({ name: "reconcile" })}>← All reconciliations</button></div>
      <div className="card">
        <div className="row wrap" style={{ gap: 10 }}>
          <h2 style={{ margin: 0 }}>{run.client_label}</h2>
          {run.is_sample && <Badge tone="grey" title="Fictitious data made for this demonstration">Synthetic sample</Badge>}
          <Badge tone={run.status === "done" ? "green" : run.status === "failed" ? "red" : "indigo"}>{run.status}</Badge>
          <span className="spacer" />
          <span className="small muted">{gst ? "GSTR-2B" : "UK VAT"} · {run.period_label} · run {run.id} · {fmtDate(run.created_at)}</span>
        </div>
        {run.input_fingerprint && (
          <div className="row small muted" style={{ gap: 6, marginTop: 6 }}>
            Results fingerprint <span className="mono" title={run.results_fingerprint ?? ""}>{(run.results_fingerprint ?? "").slice(0, 16)}…</span>
            <button className="btn ghost small" onClick={() => navigator.clipboard?.writeText(run.results_fingerprint ?? "")}>Copy</button>
          </div>
        )}
        <ErrorBox error={error} onClose={() => setError(null)} />
      </div>

      {run.status === "loading" && <div className="card"><p>{run.progress.label || "Matching"}…</p></div>}
      {run.status === "failed" && <div className="warn-box"><b>This reconciliation failed.</b> {run.error} Start a new one from the Reconciliation screen.</div>}

      {run.status === "done" && (
        <>
          {run.problems.length > 0 && (
            <div className="note-box"><b>Please read</b><ul style={{ margin: "6px 0 0" }}>{run.problems.map((p, i) => <li key={i}>{p}</li>)}</ul></div>
          )}
          <div className="card">
            <div className="row wrap" style={{ gap: 8 }}>
              <button className="btn primary" disabled={busy || run.explain.status === "running" || !run.explain.model_configured || modelUp === false}
                onClick={explain}>{explainLabel(run)}</button>
              <button className="btn secondary" onClick={async () => {
                try { await downloadFile(api.reconReportPath(run.id), filename); toast("Report saved to your downloads."); } catch (e) { setError(e); }
              }}>Download the report (.xlsx)</button>
              <span className="small muted">AI text explains differences and never changes a result. Draft supplier notes are never sent.</span>
            </div>
            {(modelWentDown(run) || modelUp === false || !run.explain.model_configured) && (
              <p className="small" style={{ marginTop: 8 }}>
                <b>The AI model isn't reachable.</b> The results and the report are complete without explanations; the rest stay pending.
              </p>
            )}
          </div>
          {gst ? <GstResults run={run} reload={load} /> : <VatResults run={run} reload={load} />}
          {run.is_sample && <Validation run={run} />}
        </>
      )}
    </div>
  );
}

function GstResults({ run, reload }: { run: Run; reload: () => Promise<void> }) {
  const s = run.summary;
  const [bucket, setBucket] = useState("AMOUNT_DIFFERS");
  const [rows, setRows] = useState<ReconItem[] | null>(null);
  const [open, setOpen] = useState<ReconItem | null>(null);
  const [error, setError] = useState<unknown>(null);
  const first = useRef(true);
  useEffect(() => {
    if (first.current) { first.current = false; const b = GST_BUCKETS.find((x) => (run.bucket_counts[x.id] ?? 0) > 0 && x.id !== "MATCHED"); if (b) setBucket(b.id); }
  }, [run.bucket_counts]);
  const latestRows = useRef(0);  // an answer for a bucket the user has already left is ignored
  const loadRows = useCallback(async () => {
    const mine = ++latestRows.current;
    try {
      const r = await api.reconItems(run.id, bucket);
      if (mine === latestRows.current) { setRows(r.rows); setError(null); }
    } catch (e) { if (mine === latestRows.current) setError(e); }
  }, [run.id, bucket]);
  useEffect(() => { setRows(null); loadRows(); }, [loadRows, run.results_fingerprint, run.explain.status]);

  return (
    <>
      <div className="card">
        <div className="row wrap" style={{ gap: 14 }}>
          <div><div className="small muted">ITC at risk</div><div style={{ fontSize: 22 }}><Badge tone={itcAtRiskTone(s.itc_at_risk)}>{s.itc_at_risk}</Badge></div></div>
          <div><div className="small muted">ITC per GSTR-2B</div><div>{s.itc_per_2b}</div></div>
          <div><div className="small muted">ITC per books</div><div>{s.itc_per_books}</div></div>
          <div><div className="small muted">Difference (books less 2B)</div><div>{s.itc_difference}</div></div>
          {Number(s.itc_pending_review) > 0 && <div><div className="small muted">On probable matches awaiting review</div><div>{s.itc_pending_review}</div></div>}
        </div>
        <div className="row wrap" style={{ gap: 8, marginTop: 12 }}>
          {GST_BUCKETS.map((b) => (
            <button key={b.id} className={`btn small ${bucket === b.id ? "primary" : "secondary"}`} onClick={() => setBucket(b.id)}>
              {b.label} <Badge tone={b.tone}>{s.buckets?.[b.id]?.count ?? 0}</Badge>
            </button>
          ))}
        </div>
        {s.not_reconciled && Object.keys(s.not_reconciled).length > 0 && (
          <p className="small muted" style={{ marginTop: 8 }}>Not reconciled in this version: {Object.entries(s.not_reconciled).map(([k, n]) => `${k} (${n})`).join(", ")}.</p>
        )}
      </div>
      <div className="card flush">
        <ErrorBox error={error} onClose={() => setError(null)} />
        {rows === null ? <div className="empty">Loading…</div> : rows.length === 0 ? <div className="empty">Nothing in this group.</div> : (
          <table className="grid">
            <thead><tr><th>Supplier</th><th>Invoice (books | 2B)</th><th>Taxable (books | 2B)</th><th>Tax (books | 2B)</th><th className="num">ITC at risk</th><th>Flags</th><th /></tr></thead>
            <tbody>
              {rows.map((r) => {
                const d = r.books ?? r.other!;
                const diff = differingHeads(r);
                const tax = (x: ReconDoc | null) => x ? (Number(x.igst) + Number(x.cgst) + Number(x.sgst) + Number(x.cess)).toFixed(2) : "–";
                return (
                  <tr key={r.item_no}>
                    <td>{d.supplier_name || "(no name)"}<div className="small muted mono">{d.supplier_gstin || "no GSTIN"}</div></td>
                    <td>{r.books?.number ?? "–"} | {r.other?.number ?? "–"}<div className="small muted">{r.books?.date ?? "–"} | {r.other?.date ?? "–"}</div></td>
                    <td className={diff.has("taxable") ? "bad" : ""}>{r.books?.taxable ?? "–"} | {r.other?.taxable ?? "–"}</td>
                    <td className={["igst", "cgst", "sgst", "cess"].some((h) => diff.has(h)) ? "bad" : ""}>{tax(r.books)} | {tax(r.other)}</td>
                    <td className="num">{Number(r.itc_at_risk) > 0 ? <Badge tone="red">{r.itc_at_risk}</Badge> : r.itc_at_risk}</td>
                    <td>{r.flags.map((f) => <Badge key={f} tone="grey">{flagText(f)}</Badge>)} {r.decision && <Badge tone="blue">{r.decision}</Badge>}</td>
                    <td className="num"><button className="btn secondary small" onClick={() => setOpen(r)}>Details</button></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
      {open && <Drawer run={run} item={open} onClose={() => setOpen(null)} onDecided={async () => { setOpen(null); await reload(); await loadRows(); }} />}
    </>
  );
}

function Drawer({ run, item, onClose, onDecided }: { run: Run; item: ReconItem; onClose: () => void; onDecided: () => Promise<void> }) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const ai = aiState(item);
  const decide = async (d: "confirm" | "reject") => {
    setBusy(true); setError(null);
    try { await api.reconDecide(run.id, item.item_no, d, note); await onDecided(); } catch (e) { setError(e); } finally { setBusy(false); }
  };
  const diff = differingHeads(item);
  return (
    <Modal title={`${(item.books ?? item.other)!.supplier_name || "Invoice"} · ${(item.books ?? item.other)!.number}`} onClose={onClose}
      actions={<button className="btn secondary" onClick={onClose}>Close</button>}>
      <p className="small muted">{item.meaning}</p>
      <table className="grid">
        <thead><tr><th /><th>Books</th><th>GSTR-2B</th></tr></thead>
        <tbody>
          {[["Number", item.books?.number, item.other?.number], ["Date", item.books?.date, item.other?.date], ["GSTIN", item.books?.supplier_gstin, item.other?.supplier_gstin]].map(([k, a, b]) => (
            <tr key={k as string}><td>{k}</td><td>{a ?? "–"}</td><td>{b ?? "–"}</td></tr>
          ))}
          {HEADS.map(([h, label]) => (
            <tr key={h} className={diff.has(h) ? "bad" : ""}><td>{label}</td><td>{item.books ? (item.books as unknown as Record<string, string>)[h] : "–"}</td>
              <td>{item.other ? (item.other as unknown as Record<string, string>)[h] : "–"}</td></tr>
          ))}
          {item.other && <tr><td>ITC availability</td><td /><td>{item.other.itc_available ?? "–"} {item.other.itc_reason}</td></tr>}
        </tbody>
      </table>
      <div style={{ margin: "8px 0" }}>{item.flags.map((f) => <Badge key={f} tone="grey">{flagText(f)}</Badge>)}</div>
      <div className="card" style={{ marginTop: 8 }}>
        <div className="row"><Badge tone={ai.tone}>{ai.label}</Badge></div>
        {ai.text && <p>{ai.text}</p>}
        {ai.note && <p className="small muted">{ai.note}</p>}
      </div>
      {item.supplier_note && (
        <div className="card" style={{ marginTop: 8 }}>
          <div className="row"><b>Draft note to the supplier</b><span className="spacer" />
            <button className="btn secondary small" onClick={() => navigator.clipboard?.writeText(item.supplier_note ?? "")}>Copy</button></div>
          <pre className="small" style={{ whiteSpace: "pre-wrap" }}>{item.supplier_note}</pre>
          <p className="small muted">Draft only. Entryloc never sends this.</p>
        </div>
      )}
      {item.bucket === "PROBABLE_MATCH" && (
        <div style={{ marginTop: 8 }}>
          <label className="field"><span>Note (optional)</span><input className="text" value={note} onChange={(e) => setNote(e.target.value)} /></label>
          <div className="row" style={{ gap: 8 }}>
            <button className="btn primary" disabled={busy} onClick={() => decide("confirm")}>Confirm: same invoice</button>
            <button className="btn secondary" disabled={busy} onClick={() => decide("reject")}>Reject: different invoices</button>
          </div>
        </div>
      )}
      {item.decision && <p className="small">Decision: <b>{item.decision}</b> by {item.decided_by}{item.decision_note ? `: ${item.decision_note}` : ""}</p>}
      <ErrorBox error={error} onClose={() => setError(null)} />
    </Modal>
  );
}

function VatResults({ run, reload }: { run: Run; reload: () => Promise<void> }) {
  const s = run.summary;
  const [items, setItems] = useState<ReconItem[] | null>(null);
  const [others, setOthers] = useState<ReconItem[]>([]);
  const [picking, setPicking] = useState<{ selected: string[]; accounts: Array<{ key: string; name: string; code: string; cls: string }> } | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const latestVat = useRef(0);
  useEffect(() => {
    const mine = ++latestVat.current;
    const fresh = () => mine === latestVat.current;
    api.reconItems(run.id, "BOX").then((r) => { if (fresh()) setItems(r.rows); }).catch((e) => { if (fresh()) setError(e); });
    Promise.all(["SETTLEMENT", "UNCLASSIFIED", "NO_VAT"].map((b) => api.reconItems(run.id, b, 0, 1000))).then((x) => { if (fresh()) setOthers(x.flatMap((y) => y.rows)); }).catch((e) => { if (fresh()) setError(e); });
  }, [run.id, run.results_fingerprint, run.explain.status]);
  const group = (b: string) => others.filter((o) => o.bucket === b);
  const save = async () => {
    setBusy(true);
    try { await api.reconSetVatAccounts(run.id, picking!.selected); setPicking(null); await reload(); } catch (e) { setError(e); } finally { setBusy(false); }
  };

  return (
    <>
      <div className="card">
        <div className="row wrap" style={{ gap: 10 }}>
          <Badge tone={s.arithmetic_ok ? "green" : "red"}>{s.arithmetic_ok ? "Return arithmetic ok" : "Return arithmetic fails"}</Badge>
          <span className="small muted">VAT accounts: {(s.vat_account_names ?? []).join(", ") || "none chosen"}</span>
          <button className="btn secondary small" onClick={async () => { try { setPicking(await api.reconVatAccounts(run.id)); } catch (e) { setError(e); } }}>Change VAT accounts</button>
        </div>
        {(s.arithmetic ?? []).filter((c) => !c.ok || c.check.startsWith("Negative adjustment")).map((c, i) => <p key={i} className="small"><b>{c.check}:</b> {c.message}</p>)}
        <p className="small muted">{s.scheme_note ?? "This check is for the standard (invoice-basis) VAT scheme only; a cash accounting or flat rate return is not worked out the same way."}</p>
        <ErrorBox error={error} onClose={() => setError(null)} />
      </div>
      <div className="card flush">
        {items === null ? <div className="empty">Loading…</div> : (
          <table className="grid">
            <thead><tr><th>Box</th><th>Description</th><th className="num">Return</th><th className="num">Ledger</th><th className="num">Difference</th><th>Status</th><th>AI explanation</th></tr></thead>
            <tbody>
              {items.map((it) => {
                const b = it.books!;
                const st = BOX_STATUS[b.status as string] ?? { tone: "grey", label: String(b.status) };
                const ai = aiState(it);
                return (
                  <tr key={it.item_no} title={String(b.how)}>
                    <td>{b.box}</td><td>{b.description}</td><td className="num">{b.return}</td><td className="num">{b.ledger ?? "–"}{b.box === 5 && b.ledger && Number(b.ledger) < 0 ? " (repayment)" : ""}</td>
                    <td className="num">{signed(b.difference)}</td><td><Badge tone={st.tone}>{st.label}</Badge></td>
                    <td>{ai.text ? <span>{ai.text}</span> : ai.note ? <span className="small muted">{ai.note}</span> : ""}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
      {([["SETTLEMENT", "VAT payments to or from HMRC, left out of every box"], ["UNCLASSIFIED", "Journals that are both a sale and a purchase, or that touch the VAT account in some other way; not counted in any box"],
        ["NO_VAT", "Income or expense journals with no VAT line"]] as const).map(([b, title]) => (
        <details key={b} className="card" open={b === "UNCLASSIFIED" && group(b).length > 0}>
          <summary><b>{title}</b> <Badge tone="grey">{group(b).length}</Badge></summary>
          {group(b).length === 0 ? <p className="small muted">None.</p> : (
            <table className="grid"><thead><tr><th>Journal</th><th>Date</th><th>Narration</th><th className="num">Value</th></tr></thead>
              <tbody>{group(b).map((o) => <tr key={o.item_no}><td>{o.books!.number}</td><td>{o.books!.date}</td><td>{o.books!.narration}</td><td className="num">{o.books!.value}</td></tr>)}</tbody></table>
          )}
        </details>
      ))}
      {picking && (
        <Modal title="Which accounts are the VAT control account?" onClose={() => setPicking(null)}
          actions={<><button className="btn secondary" onClick={() => setPicking(null)}>Cancel</button>
            <button className="btn primary" disabled={busy} onClick={save}>Recalculate</button></>}>
          <p className="small muted">The ledger figures are worked out again from the accounts you tick.</p>
          <div style={{ maxHeight: 280, overflow: "auto" }}>
            {picking.accounts.map((a) => (
              <label key={a.key} className="row small" style={{ gap: 6 }}>
                <input type="checkbox" checked={picking.selected.includes(a.key)}
                  onChange={(e) => setPicking({ ...picking, selected: e.target.checked ? [...picking.selected, a.key] : picking.selected.filter((x) => x !== a.key) })} />
                {a.code ? `${a.code} ` : ""}{a.name} <span className="muted">({a.cls})</span>
              </label>
            ))}
          </div>
        </Modal>
      )}
    </>
  );
}

function Validation({ run }: { run: Run }) {
  const [v, setV] = useState<JtValidation | null>(null);
  const [error, setError] = useState<unknown>(null);
  useEffect(() => { setV(null); api.reconValidation(run.id).then(setV).catch(setError); }, [run.id, run.results_fingerprint]);
  return (
    <div className="card">
      <h3>Check against expected results</h3>
      <ErrorBox error={error} />
      {v && (
        <>
          <p><b>{v.matched} of {v.total} checks match</b> <Badge tone={v.passed ? "green" : "red"}>{v.passed ? "Passed" : "Differences"}</Badge></p>
          {!v.passed && run.kind === "gst_2b" && <p className="small muted">Deciding a probable match changes the results, so the sample no longer matches the answers known in advance.</p>}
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
