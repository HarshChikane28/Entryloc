import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, TALLY_GROUPS, type Batch, type Check, type Ledger, type Line, type NewLedger } from "../api";
import { useApp } from "../context";
import { downloadTallyXml } from "../desktop";
import { formatINR } from "../money";
import { Badge, ErrorBox, LedgerPicker, Modal, SourceBadge, StatusBadge, fmtDate } from "../components/ui";

type Filter = "review" | "noledger" | "newledger" | "all";
const LOCKED = new Set(["approved", "posted", "post_failed", "mapping"]);

/** Booked to a ledger that isn't in Tally yet (proposed, or approved and waiting to be created). */
const isNewLedger = (l: Line) => l.new_ledger !== null && l.new_ledger.status !== "created" && l.new_ledger.status !== "rejected";
const isToReview = (l: Line) => l.ledger === null || (l.needs_review && !l.reviewed_by) || l.new_ledger?.status === "proposed";

export function Review({ batchId }: { batchId: number }) {
  const { company, reviewer, toast, go } = useApp();
  const [batch, setBatch] = useState<Batch | null>(null);
  const [ledgers, setLedgers] = useState<Ledger[]>([]);
  const [filter, setFilter] = useState<Filter>("review");
  const [sel, setSel] = useState<number | null>(null);
  const [picking, setPicking] = useState<number | null>(null);
  const [newFor, setNewFor] = useState<Line | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [alsoMapped, setAlsoMapped] = useState<string>("");
  const [warnedEdit, setWarnedEdit] = useState(false);
  const [askEdit, setAskEdit] = useState<null | (() => void)>(null);
  const [busy, setBusy] = useState(false);
  const rowRefs = useRef(new Map<number, HTMLTableRowElement>());

  const load = useCallback(async () => {
    try { setBatch(await api.batch(batchId)); } catch (e) { setError(e); }
  }, [batchId]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { if (batch?.status === "mapping") { const t = setInterval(load, 3000); return () => clearInterval(t); } }, [batch?.status, load]);
  // The picker offers what the backend accepts: the client's ledgers plus its open new ledgers (proposed or approved),
  // never the statement's own bank account.
  useEffect(() => {
    if (!company) return;
    Promise.all([api.ledgers(company.id), api.newLedgers(company.id, "approved"), api.newLedgers(company.id, "proposed")])
      .then(([known, approved, proposed]) => {
        const names = new Set(known.map((l) => l.name));
        const extra = [...approved, ...proposed].filter((n) => !names.has(n.name))
          .map((n) => ({ name: n.name, group: `${n.group} · new, ${n.status}`, is_cash_or_bank: false }));
        setLedgers([...known, ...extra]);
      }).catch(setError);
  }, [company, batch?.new_ledgers?.length]);
  const pickable = useMemo(() => ledgers.filter((l) => l.name !== batch?.bank_ledger), [ledgers, batch?.bank_ledger]);

  const lines = useMemo(() => {
    const all = batch?.lines ?? [];
    return filter === "all" ? all : all.filter((l) =>
      filter === "review" ? isToReview(l) : filter === "noledger" ? l.ledger === null : isNewLedger(l));
  }, [batch, filter]);
  const hasBalance = useMemo(() => (batch?.lines ?? []).some((l) => l.balance != null && l.balance !== ""), [batch]);
  const counts = useMemo(() => {
    const all = batch?.lines ?? [];
    return { review: all.filter(isToReview).length, noledger: all.filter((l) => l.ledger === null).length,
      newledger: all.filter(isNewLedger).length, all: all.length };
  }, [batch]);

  useEffect(() => { if (sel === null || !lines.some((l) => l.line_no === sel)) setSel(lines[0]?.line_no ?? null); }, [lines, sel]);
  useEffect(() => { if (sel !== null) rowRefs.current.get(sel)?.scrollIntoView({ block: "nearest" }); }, [sel]);

  const locked = !batch || LOCKED.has(batch.status);
  const needName = () => false; // every decision is signed by the signed-in user

  /** Changing a line after the copy post sends the batch back to "proposed": say so once before the first edit. */
  const guardEdit = (fn: () => void) => {
    if (batch?.status === "shadow_posted" && !warnedEdit) setAskEdit(() => fn);
    else fn();
  };

  const decide = (line: Line, ledger: string) => guardEdit(async () => {
    if (needName()) return;
    setBusy(true); setError(null); setPicking(null);
    try {
      const r = await api.setLine(batchId, line.line_no, ledger, reviewer);
      const n = Array.isArray(r.also_mapped) ? r.also_mapped.length : Number(r.also_mapped) || 0;
      setAlsoMapped(n > 0 ? `Line ${line.line_no} → ${ledger}. Also mapped ${n} line${n === 1 ? "" : "s"} with the same pattern.` : "");
      const idx = lines.findIndex((l) => l.line_no === line.line_no);
      await load();
      const next = lines.slice(idx + 1).find((l) => l.line_no !== line.line_no);
      if (next) setSel(next.line_no);
    } catch (e) { setError(e); } finally { setBusy(false); }
  });

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (picking !== null || newFor || askEdit || (e.target as HTMLElement)?.closest("input,select,textarea,.modal")) return;
      const i = lines.findIndex((l) => l.line_no === sel);
      if (e.key === "ArrowDown" || e.key === "j") { e.preventDefault(); setSel(lines[Math.min(i + 1, lines.length - 1)]?.line_no ?? sel); }
      else if (e.key === "ArrowUp" || e.key === "k") { e.preventDefault(); setSel(lines[Math.max(i - 1, 0)]?.line_no ?? sel); }
      else if (locked || i < 0) return;
      else if (e.key === "Enter" && lines[i].ledger) { e.preventDefault(); decide(lines[i], lines[i].ledger!); }
      else if (e.key === "l" || e.key === "/") { e.preventDefault(); setPicking(lines[i].line_no); }
      else if (e.key === "n") { e.preventDefault(); setNewFor(lines[i]); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  if (!batch) return error ? <ErrorBox error={error} /> : <div className="empty">Loading…</div>;
  const s = batch.summary;

  return (
    <div className="stack">
      <div className="row wrap">
        <button className="btn ghost" onClick={() => go({ name: "statements" })}>← Statements</button>
        <b>{batch.source_file}</b><span className="muted">· {batch.bank_ledger} · uploaded {fmtDate(batch.created_at)}</span>
        <StatusBadge status={batch.status} />
        <span className="spacer" />
        <Steps status={batch.status} qb={company?.software === "quickbooks"} />
      </div>

      <div className="card flush summary-bar">
        <span><b>{s.lines}</b> lines</span>
        <span style={{ color: "var(--amber)" }}><b>{counts.review}</b> to review</span>
        <span><b>{s.by_rule}</b> by rule</span>
        <span><b>{s.by_name}</b> by name</span>
        <span style={{ color: "var(--indigo)" }}><b>{s.by_model}</b> by AI</span>
        <span style={{ color: s.without_ledger ? "var(--red)" : undefined }}><b>{s.without_ledger}</b> without ledger</span>
        <span><b>{s.new_ledgers_pending ?? 0}</b> new ledgers pending</span>
        <span style={{ color: s.errors ? "var(--red)" : undefined }}><b>{s.errors}</b> errors</span>
        {s.pending > 0 && <span style={{ color: "var(--indigo)" }}><b>{s.pending}</b> still mapping</span>}
      </div>

      <ErrorBox error={error} onClose={() => setError(null)} />
      {alsoMapped && <div className="ok-box row">✓ {alsoMapped}<span className="spacer" /><button className="btn ghost small" onClick={() => setAlsoMapped("")}>✕</button></div>}
      {batch.status === "post_failed" && (company?.software === "quickbooks" ? (
        <div className="error-box"><b>Some entries didn't go to QuickBooks.</b>
          <div style={{ color: "var(--navy)" }}>The ones that did are kept and won't be sent again. Fix the problem shown under Next step, then post the rest.</div></div>
      ) : (
        <div className="error-box"><b>Posting to the real books failed. This statement is locked.</b>
          <div style={{ color: "var(--navy)" }}>Check {company?.tally_company ?? "the real company"} in TallyPrime before doing anything else.</div></div>))}

      <div className="review">
        <div className="card flush">
          <div className="tabs" role="tablist">
            {([["review", "To review"], ["noledger", "No ledger"], ["newledger", "New ledger"], ["all", "All"]] as const).map(([f, label]) => (
              <button key={f} role="tab" aria-selected={filter === f} className={filter === f ? "active" : ""} onClick={() => setFilter(f)}>
                {label}<span className="n">{counts[f]}</span></button>))}
          </div>
          <div className="small muted kbd-hint">
            <span className="kbd">↑</span> <span className="kbd">↓</span> move · <span className="kbd">Enter</span> confirm · <span className="kbd">L</span> change ledger · <span className="kbd">N</span> new ledger
          </div>
          <div className="review-table-wrap">
            <table className="grid">
              <thead><tr><th>#</th><th>Date</th><th>Narration</th><th>Dr/Cr</th><th className="num">Amount</th>{hasBalance && <th className="num">Balance</th>}
                <th style={{ minWidth: 240 }}>Ledger</th><th>Source</th><th>Voucher</th></tr></thead>
              <tbody>
                {lines.length === 0 && <tr><td colSpan={9} className="empty">{filter === "review" ? "Nothing left to review here. 🎉" : "No lines."}</td></tr>}
                {lines.map((l) => (
                  <tr key={l.line_no} ref={(el) => { if (el) rowRefs.current.set(l.line_no, el); else rowRefs.current.delete(l.line_no); }}
                    className={[sel === l.line_no && "sel", l.ledger === null ? "noledger" : l.new_ledger?.status === "proposed" ? "newled" : isToReview(l) && "needs"].filter(Boolean).join(" ")}
                    onClick={() => setSel(l.line_no)}>
                    <td className="muted">{l.line_no}</td>
                    <td style={{ whiteSpace: "nowrap" }}>{fmtDate(l.date)}</td>
                    <td className="narr">{l.narration}{l.reference && <div className="small muted">Ref {l.reference}</div>}</td>
                    <td><Badge tone={l.drcr === "Dr" ? "amber" : "green"}>{l.drcr}</Badge></td>
                    <td className="num">{formatINR(l.amount)}</td>
                    {hasBalance && <td className="num muted">{formatINR(l.balance)}</td>}
                    <td>
                      {picking === l.line_no ? (
                        <LedgerPicker autoFocus ledgers={pickable} value={l.ledger} onPick={(name) => decide(l, name)} onCancel={() => setPicking(null)} />
                      ) : (
                        <div>
                          {l.ledger ? <b>{l.ledger}</b> : <span style={{ color: l.source === "pending" ? "var(--indigo)" : "var(--red)", fontWeight: 600 }}>
                            {l.source === "pending" ? "Mapping…" : l.source === "none" ? "No ledger: the model wasn't available" : "No ledger: AI asked you"}</span>}
                          {l.new_ledger && <> <Badge tone={l.new_ledger.status === "proposed" ? "indigo" : "grey"} title={`${l.new_ledger.group}: ${l.new_ledger.status}`}>
                            {l.new_ledger.status === "proposed" ? "New: needs approval" : "new ledger"}</Badge></>}
                          {l.reason && <div className="reason">{l.reason}</div>}
                          {l.reviewed_by && <div className="small" style={{ color: "var(--green)" }}>✓ {l.reviewed_by}</div>}
                          {!locked && sel === l.line_no && <div className="row" style={{ marginTop: 6 }}>
                            {l.ledger && !l.reviewed_by && <button className="btn primary small" disabled={busy} onClick={(e) => { e.stopPropagation(); decide(l, l.ledger!); }}>Confirm</button>}
                            <button className="btn secondary small" disabled={busy} onClick={(e) => { e.stopPropagation(); setPicking(l.line_no); }}>Change ledger</button>
                            <button className="btn ghost small" title="Create a new ledger for this line" onClick={(e) => { e.stopPropagation(); setNewFor(l); }}>+ New ledger</button>
                          </div>}
                        </div>)}
                    </td>
                    <td><SourceBadge source={l.source} /></td>
                    <td className="small" style={{ whiteSpace: "nowrap" }}>{l.voucher_type ?? ""}{l.voucher_number ? ` ${l.voucher_number}` : ""}</td>
                  </tr>))}
              </tbody>
            </table>
          </div>
        </div>

        <div className="side">
          <Actions batch={batch} onChange={setBatch} setError={setError} reload={load} />
          <Checks checks={batch.checks} onJump={(n) => { setFilter("all"); setSel(n); }} />
          <NewLedgers batch={batch} reload={load} setError={setError} locked={locked} />
        </div>
      </div>

      {newFor && <NewLedgerForm line={newFor} onClose={() => setNewFor(null)} onSave={async (name, group, details) => {
        if (needName()) return;
        try {
          await api.newLedgerFromLine(batchId, newFor.line_no, name, group, reviewer, details);
          setNewFor(null); toast(`New ledger “${name}” approved and booked on line ${newFor.line_no}.`); await load();
        } catch (e) { setError(e); setNewFor(null); }
      }} />}

      {askEdit && <Modal title="Change a line already written to the copy?" onClose={() => setAskEdit(null)} actions={<>
        <button className="btn secondary" onClick={() => setAskEdit(null)}>Cancel</button>
        <button className="btn primary" onClick={() => { const f = askEdit; setWarnedEdit(true); setAskEdit(null); f(); }}>Change it</button></>}>
        <p>{company?.software === "quickbooks"
          ? <>This statement has been checked with QuickBooks. Changing a line sends it back to <b>To review</b>, and you'll need to check it again before approving.</>
          : <>This statement is already in the copy company. Changing a line sends it back to <b>To review</b>, and you'll need to write it to the copy again before approving.</>}</p>
      </Modal>}
    </div>
  );
}

function Steps({ status, qb }: { status: Batch["status"]; qb?: boolean }) {
  const order = ["proposed", "shadow_posted", "approved", "posted"];
  const at = status === "post_failed" ? 3 : Math.max(order.indexOf(status), 0);
  const names = qb ? ["Review", "Check with QuickBooks", "Approve", "Post to QuickBooks"]
    : ["Review", "Write to copy · check in Tally", "Approve", "Post to real books"];
  return (
    <div className="steps">
      {names.map((n, i) => (
        <span key={n} className={`s ${status === "post_failed" && i === 3 ? "fail" : i < at || status === "posted" ? "done" : i === at ? "now" : ""}`}>{i + 1}. {n}</span>
      ))}
    </div>
  );
}

function Checks({ checks, onJump }: { checks: Check[]; onJump: (line: number) => void }) {
  const order = { error: 0, review: 1, warning: 2 } as const;
  // The same check on many lines (e.g. 139 educational-mode dates) is shown once, with its line numbers.
  const groups = new Map<string, { c: Check; lines: number[]; general: number }>();
  for (const c of checks) {
    const key = `${c.severity}|${c.code}`;
    const g = groups.get(key) ?? { c, lines: [], general: 0 };
    if (c.line_no) g.lines.push(c.line_no); else g.general++;
    groups.set(key, g);
  }
  const sorted = [...groups.values()].sort((a, b) => order[a.c.severity] - order[b.c.severity]);
  const [open, setOpen] = useState<string | null>(null);
  return (
    <div className="card">
      <h3>Checks</h3>
      {sorted.length === 0 ? <div className="small" style={{ color: "var(--green)" }}>✓ No problems found.</div> :
        <div style={{ maxHeight: 260, overflow: "auto" }}>
          {sorted.map(({ c, lines }) => {
            const key = `${c.severity}|${c.code}`, many = lines.length > 1;
            const shown = open === key ? lines : lines.slice(0, 8);
            return (
              <div key={key} className="check" style={{ cursor: many || !c.line_no ? "default" : "pointer" }}
                onClick={() => !many && c.line_no && onJump(c.line_no)}>
                <Badge tone={c.severity === "error" ? "red" : c.severity === "review" ? "amber" : "grey"}>{c.severity}</Badge>
                <span>
                  {!many && c.line_no ? <b>Line {c.line_no}: </b> : many ? <b>{lines.length} lines: </b> : null}{c.message}
                  {many && <div className="small">
                    {shown.map((n) => <button key={n} className="linkish" onClick={() => onJump(n)}>{n}</button>)}
                    {lines.length > shown.length && <button className="linkish" onClick={() => setOpen(key)}>+{lines.length - shown.length} more</button>}
                  </div>}
                </span>
              </div>);
          })}
        </div>}
      <div className="small muted" style={{ marginTop: 8 }}>Errors block everything; “review” blocks approval; warnings are for information.</div>
    </div>
  );
}

function Actions({ batch, onChange, setError, reload }: { batch: Batch; onChange: (b: Batch) => void; setError: (e: unknown) => void; reload: () => Promise<void> }) {
  const { company, reviewer, toast, health } = useApp();
  const tallyDown = health?.tally_running === false ? "TallyPrime isn't reachable: open it first" : "";
  const [busy, setBusy] = useState("");
  const [confirmLive, setConfirmLive] = useState(false);
  const errors = batch.checks.filter((c) => c.severity === "error").length;
  const reviews = batch.checks.filter((c) => c.severity === "review").length;
  const vouchers = batch.lines.length;
  const unmapped = batch.lines.filter((l) => l.source === "none" && !l.ledger).length;

  const run = async (what: string, fn: () => Promise<Batch>, done: string) => {
    setBusy(what); setError(null);
    try { const b = await fn(); onChange(b); toast(done); } catch (e) { setError(e); } finally { setBusy(""); }
  };

  const qb = company?.software === "quickbooks";
  const qbName = batch.live_result?.company || batch.shadow_result?.company || company?.name || "QuickBooks";
  const copyWhy = batch.status !== "proposed" ? "" : errors ? `${errors} error${errors > 1 ? "s" : ""} to fix first (see Checks)` : qb ? "" : tallyDown;
  const approveWhy = batch.status !== "shadow_posted" ? (qb ? "Check it with QuickBooks first" : "Write it to the copy and check it in Tally first")
    : errors + reviews ? `${errors + reviews} check${errors + reviews > 1 ? "s" : ""} still open` : "";

  return (
    <div className="card">
      <h3>Next step</h3>
      {batch.status === "mapping" && <p className="muted">The AI is still mapping lines. You can review what's done.</p>}
      {batch.status === "proposed" && unmapped > 0 && (
        <div className="warn-box small" style={{ marginBottom: 12 }}>
          <b>{unmapped} line{unmapped > 1 ? "s" : ""} not mapped</b>: the model wasn't available. Choose ledgers yourself, or map them again.
          <div style={{ marginTop: 6 }}>
            <button className="btn secondary small" disabled={!!busy || health?.ollama_running === false} title={health?.ollama_running === false ? "The model isn't reachable" : undefined}
              onClick={async () => { setBusy("map"); setError(null); try { await api.remap(batch.id); await reload(); } catch (e) { setError(e); } finally { setBusy(""); } }}>
              {busy === "map" ? "Starting…" : "Map again"}</button>
            {health?.ollama_running === false && <span className="muted"> The model isn't reachable right now.</span>}
          </div>
        </div>)}

      {qb && (batch.status === "proposed" || batch.status === "shadow_posted") && (
        <div className="stack">
          <div className="row"><span className="tag-copy">QUICKBOOKS</span><span className="small">{qbName}</span></div>
          <button className="btn copy" style={{ width: "100%" }} disabled={batch.status !== "proposed" || !!copyWhy || !!busy}
            title="Builds every entry against the client's QuickBooks accounts. Sends nothing to QuickBooks."
            onClick={() => run("copy", () => api.postShadow(batch.id), "Checked with QuickBooks.")}>
            {busy === "copy" ? "Checking with QuickBooks…" : batch.status === "shadow_posted" ? "✓ Checked with QuickBooks" : "Check with QuickBooks"}</button>
          {copyWhy && <div className="small" style={{ color: "var(--amber)" }}>{copyWhy}</div>}
        </div>)}
      {company?.software !== "quickbooks" && (batch.status === "proposed" || batch.status === "shadow_posted") && (
        <div className="stack">
          <div className="row"><span className="tag-copy">COPY</span><span className="small">{company?.shadow_company}</span></div>
          <button className="btn copy" style={{ width: "100%" }} disabled={batch.status !== "proposed" || !!copyWhy || !!busy}
            onClick={() => run("copy", () => api.postShadow(batch.id), "Written to the copy company. Check it in TallyPrime.")}>
            {busy === "copy" ? "Writing to the copy…" : batch.status === "shadow_posted" ? "✓ Written to the copy" : "Write to copy company"}</button>
          {copyWhy && <div className="small" style={{ color: "var(--amber)" }}>{copyWhy}</div>}
        </div>)}

      {batch.shadow_result && <ResultBox label={qb ? "Check" : "Copy"} r={batch.shadow_result} />}
      {qb && batch.status === "shadow_posted" && (
        <div className="note-box small" style={{ marginTop: 10 }}>
          Every entry fits the accounts in <b>{qbName}</b>. Nothing has been sent to QuickBooks yet. Approve, then post.
        </div>)}
      {!qb && batch.status === "shadow_posted" && (
        <div className="note-box small" style={{ marginTop: 10 }}>
          Open <b>{company?.shadow_company}</b> in TallyPrime and check the entries. Then approve.
          <div style={{ marginTop: 6 }}><button className="linkish" onClick={() => downloadTallyXml(batch.id, "shadow").catch(setError)}>Download the Tally XML sent</button></div>
        </div>)}

      {(batch.status === "shadow_posted" || batch.status === "proposed") && (
        <div style={{ marginTop: 12 }}>
          <button className="btn primary" style={{ width: "100%" }} disabled={!!approveWhy || !!busy}
            onClick={() => run("approve", () => api.approve(batch.id, reviewer), `Approved by ${reviewer}.`)}>
            {busy === "approve" ? "Approving…" : `Approve as ${reviewer || "…"}`}</button>
          {approveWhy && <div className="small muted" style={{ marginTop: 4 }}>{approveWhy}</div>}
        </div>)}

      {qb && (batch.status === "approved" || batch.status === "post_failed") && (
        <div className="stack">
          <div className="small">Approved by <b>{batch.approved_by}</b> {fmtDate(batch.approved_at)}</div>
          <div className="row"><span className="tag-real">QUICKBOOKS</span><span className="small">{qbName}</span></div>
          <button className="btn danger" style={{ width: "100%" }} disabled={!!busy} onClick={() => setConfirmLive(true)}>
            {busy === "live" ? "Posting…" : batch.status === "post_failed" ? "Post the rest to QuickBooks" : "Post to QuickBooks"}</button>
        </div>)}
      {!qb && batch.status === "approved" && (
        <div className="stack">
          <div className="small">Approved by <b>{batch.approved_by}</b> {fmtDate(batch.approved_at)}</div>
          <div className="row"><span className="tag-real">REAL BOOKS</span><span className="small">{company?.tally_company}</span></div>
          <button className="btn danger" style={{ width: "100%" }} disabled={!!busy || !!tallyDown} title={tallyDown} onClick={() => setConfirmLive(true)}>
            {busy === "live" ? "Posting…" : "Post to real books"}</button>
        </div>)}

      {batch.live_result && <ResultBox label={qb ? "QuickBooks" : "Real books"} r={batch.live_result} />}
      {batch.status === "posted" && <div className="ok-box small" style={{ marginTop: 10 }}>✓ Posted to <b>{qb ? qbName : company?.tally_company}</b>. Nothing more to do for this statement.</div>}

      {confirmLive && qb && (
        <Modal title={<><span className="tag-real">QUICKBOOKS</span> Post to {qbName}?</>} onClose={() => setConfirmLive(false)} actions={<>
          <button className="btn secondary" onClick={() => setConfirmLive(false)}>Cancel</button>
          <button className="btn danger" onClick={() => { setConfirmLive(false); run("live", () => api.postLive(batch.id, reviewer), "Posted to QuickBooks."); }}>
            Yes, post to QuickBooks</button></>}>
          <p>This creates one <b>journal entry per line</b> ({vouchers} in all) in QuickBooks: <b>{qbName}</b>, each with its own Entryloc number (EL…). Each is read back from QuickBooks to confirm it.</p>
          <p className="muted">Approved by {batch.approved_by}. Posting as <b>{reviewer}</b>. A line that's already in QuickBooks is never sent twice.</p>
        </Modal>)}
      {confirmLive && !qb && (
        <Modal title={<><span className="tag-real">REAL BOOKS</span> Post to {company?.tally_company}?</>} onClose={() => setConfirmLive(false)} actions={<>
          <button className="btn secondary" onClick={() => setConfirmLive(false)}>Cancel</button>
          <button className="btn danger" onClick={() => { setConfirmLive(false); run("live", () => api.postLive(batch.id, reviewer), "Posted to the real books."); }}>
            Yes, post {vouchers} vouchers</button></>}>
          <p>This writes <b>{vouchers} vouchers</b> to the client's <b>real books</b> in TallyPrime: <b>{company?.tally_company}</b>.</p>
          <p className="muted">They were checked in the copy and approved by {batch.approved_by}. Posting as <b>{reviewer}</b>.</p>
        </Modal>)}
    </div>
  );
}

function ResultBox({ label, r }: { label: string; r: NonNullable<Batch["shadow_result"]> }) {
  const lineErrors = Array.isArray(r.line_errors) ? r.line_errors.map(String) : Object.entries(r.line_errors ?? {}).map(([k, v]) => `Line ${k}: ${v}`);
  if (r.software === "quickbooks") {
    const posted = r.posted ? Object.values(r.posted) : null;
    return (
      <div className={r.ok ? "ok-box small" : "error-box small"} style={{ marginTop: 10 }}>
        <b>{label}: {posted ? (r.ok ? "every entry is in QuickBooks" : "not every entry went in") : (r.ok ? "every entry fits QuickBooks" : "QuickBooks would refuse something")}</b>
        <div style={{ color: "var(--navy)" }}>{posted
          ? <>{posted.length} of {r.vouchers} entries in QuickBooks · read back: {posted.every((p) => p.read_back_ok) ? "OK" : "NOT OK"}</>
          : <>{r.vouchers} entries checked · nothing sent</>}</div>
        {lineErrors.length > 0 && <ul>{lineErrors.map((e, i) => <li key={i}>{e}</li>)}</ul>}
      </div>);
  }
  return (
    <div className={r.ok ? "ok-box small" : "error-box small"} style={{ marginTop: 10 }}>
      <b>{label}: {r.ok ? "accepted by Tally" : "Tally refused something"}</b>
      <div style={{ color: "var(--navy)" }}>{r.created} created · {r.altered} altered · {r.errors} errors
        {r.verified !== undefined && <> · read back from Tally: {r.verified ? "OK" : "NOT OK"}</>}</div>
      {lineErrors.length > 0 && <ul>{lineErrors.map((e, i) => <li key={i}>{e}</li>)}</ul>}
    </div>
  );
}

function NewLedgers({ batch, reload, setError, locked }: { batch: Batch; reload: () => Promise<void>; setError: (e: unknown) => void; locked: boolean }) {
  const { reviewer, toast } = useApp();
  const [editing, setEditing] = useState<NewLedger | null>(null);
  const [rejecting, setRejecting] = useState<NewLedger | null>(null);
  const list = batch.new_ledgers ?? [];
  if (list.length === 0) return null;
  return (
    <div className="card">
      <h3>New ledgers</h3>
      {list.map((n) => (
        <div key={n.id} className="check" style={{ cursor: "default", display: "block" }}>
          <div className="row"><b>{n.name}</b><span className="spacer" />
            <Badge tone={n.status === "proposed" ? "indigo" : n.status === "rejected" ? "grey" : "green"}>{n.status}</Badge></div>
          <div className="small muted">{n.group} · by {n.source === "model" ? "AI" : n.proposed_by}{n.line_no ? ` · line ${n.line_no}` : ""}</div>
          {n.reason && <div className="small muted">{n.reason}</div>}
          {n.status === "proposed" && !locked && <div className="row" style={{ marginTop: 6 }}>
            <button className="btn primary small" onClick={() => setEditing(n)}>Check & approve</button>
            <button className="btn ghost small" onClick={() => setRejecting(n)}>Reject</button></div>}
        </div>))}
      {editing && <NewLedgerForm existing={editing} onClose={() => setEditing(null)} onSave={async (name, group, details) => {
        if (!reviewer) { setError(new Error("Type your name in “Reviewing as” first.")); return; }
        try { await api.approveNewLedger(editing.id, reviewer, { name, group, details }); toast(`Ledger “${name}” approved.`); setEditing(null); await reload(); }
        catch (e) { setError(e); setEditing(null); }
      }} />}
      {rejecting && <Modal title={`Reject “${rejecting.name}”?`} onClose={() => setRejecting(null)} actions={<>
        <button className="btn secondary" onClick={() => setRejecting(null)}>Cancel</button>
        <button className="btn danger" onClick={async () => {
          const n = rejecting; setRejecting(null);
          if (!reviewer) { setError(new Error("Type your name in “Reviewing as” first.")); return; }
          try { await api.rejectNewLedger(n.id, reviewer); toast(`Ledger “${n.name}” rejected.`); await reload(); } catch (e) { setError(e); }
        }}>Reject and clear its lines</button></>}>
        <p>The lines booked to <b>{rejecting.name}</b> will lose their ledger, and you'll need to choose one for each.</p>
      </Modal>}
    </div>
  );
}

const DETAIL_FIELDS: Array<[string, string]> = [["gstin", "GSTIN"], ["pan", "PAN"], ["state", "State"], ["pincode", "Pincode"],
  ["bank_account", "Bank account no."], ["bank_ifsc", "IFSC"], ["bank_name", "Bank name"]];

function NewLedgerForm({ line, existing, onClose, onSave }: {
  line?: Line; existing?: NewLedger; onClose: () => void;
  onSave: (name: string, group: string, details?: Record<string, unknown>) => Promise<void>;
}) {
  const d0 = (existing?.details ?? {}) as Record<string, unknown>;
  const [name, setName] = useState(existing?.name ?? "");
  const [group, setGroup] = useState(existing?.group ?? (line?.drcr === "Cr" ? "Indirect Incomes" : "Indirect Expenses"));
  const [details, setDetails] = useState<Record<string, string>>(
    Object.fromEntries(DETAIL_FIELDS.map(([k]) => [k, String(d0[k] ?? "")])));
  const [address, setAddress] = useState(Array.isArray(d0.address) ? (d0.address as string[]).join("\n") : "");
  const [saving, setSaving] = useState(false);
  const save = async () => {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(details)) if (v.trim()) out[k] = v.trim();
    const addr = address.split("\n").map((s) => s.trim()).filter(Boolean);
    if (addr.length) out.address = addr;
    setSaving(true);
    try { await onSave(name.trim(), group, Object.keys(out).length ? out : undefined); } finally { setSaving(false); }
  };
  const directRisk = /rent|stationer|printing|salar|electric|telephone|internet|office|audit|bank charge/i.test(name) && group === "Direct Expenses";
  return (
    <Modal title={existing ? "Check and approve the new ledger" : `New ledger for line ${line?.line_no}`} onClose={onClose} actions={<>
      <button className="btn secondary" onClick={onClose}>Cancel</button>
      <button className="btn primary" disabled={!name.trim() || saving} onClick={save}>{saving ? "Saving…" : existing ? "Approve" : "Create and use it"}</button></>}>
      {line && <p className="small muted">{line.narration} · {line.drcr} {formatINR(line.amount)}</p>}
      {existing?.reason && <p className="small muted">AI's reason: {existing.reason}</p>}
      <div className="form-grid">
        <label className="field" style={{ gridColumn: "1 / -1" }}><span>Ledger name</span>
          <input className="text" value={name} autoFocus onChange={(e) => setName(e.target.value)} /></label>
        <label className="field" style={{ gridColumn: "1 / -1" }}><span>Group (Tally)</span>
          <select className="text" value={group} onChange={(e) => setGroup(e.target.value)}>{TALLY_GROUPS.map((g) => <option key={g}>{g}</option>)}</select></label>
        {directRisk && <div className="warn-box small" style={{ gridColumn: "1 / -1" }}>Office running costs usually go under <b>Indirect Expenses</b>. Check the group.</div>}
        {DETAIL_FIELDS.map(([k, label]) => (
          <label key={k} className="field"><span>{label} (optional)</span>
            <input className="text" value={details[k]} onChange={(e) => setDetails({ ...details, [k]: e.target.value })} /></label>))}
        <label className="field" style={{ gridColumn: "1 / -1" }}><span>Address (optional, one line each)</span>
          <textarea className="text" rows={2} value={address} onChange={(e) => setAddress(e.target.value)} /></label>
      </div>
    </Modal>
  );
}
