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

  // Opening a statement with nothing left to review shows every line, not an empty table.
  const firstLoad = useRef(true);
  useEffect(() => {
    if (!batch || !firstLoad.current) return;
    firstLoad.current = false;
    if (batch.status !== "mapping" && !batch.lines.some(isToReview)) setFilter("all");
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
  const qb = company?.software === "quickbooks";
  const g = guide(batch, counts.review, qb, company?.shadow_company ?? "the copy company", company?.tally_company ?? "the real books", reviewer);
  const showLine = (n: number) => { setFilter("all"); setSel(n); };
  const doGuide = (a: GuideAction) => {
    if (a.kind === "filter") { setFilter("review"); setSel(null); }
    else if (a.kind === "line") showLine(a.line);
    else flash(a.target);
  };

  return (
    <div className="stack">
      <div className="review-head">
        <button className="btn secondary small" onClick={() => go({ name: "statements" })}>← All statements</button>
        <div className="review-title">
          <div className="row wrap"><b className="file">{batch.source_file}</b><StatusBadge status={batch.status} /></div>
          <div className="small muted">Bank ledger <b>{batch.bank_ledger}</b> · uploaded {fmtDate(batch.created_at)}</div>
        </div>
      </div>

      <div className="card progress-card">
        <Steps at={g.step} state={g.state} qb={qb} />
        <div className={`guide ${g.state}`} role="status">
          <div className="guide-text">
            <div className="guide-step">{g.state === "done" ? "All steps done" : `Step ${g.step + 1} of 4 · what to do now`}</div>
            <div className="guide-title">{g.title}</div>
            <div className="guide-detail">{g.detail}</div>
          </div>
          {g.actions.length > 0 && <div className="guide-actions">
            {g.actions.map((a) => <button key={a.label} className="btn secondary" onClick={() => doGuide(a)}>{a.label}</button>)}
          </div>}
        </div>
      </div>

      <div className="stat-strip" aria-label="Statement summary">
        <Stat n={s.lines} label={s.lines === 1 ? "line" : "lines"} />
        <Stat n={counts.review} label="to review" tone={counts.review ? "amber" : undefined} />
        <Stat n={s.by_rule} label="by rule" />
        <Stat n={s.by_name} label="by name" />
        <Stat n={s.by_model} label="by AI" tone="indigo" />
        <Stat n={s.without_ledger} label="without ledger" tone={s.without_ledger ? "red" : undefined} />
        <Stat n={s.new_ledgers_pending ?? 0} label={s.new_ledgers_pending === 1 ? "new ledger to approve" : "new ledgers to approve"} tone={s.new_ledgers_pending ? "indigo" : undefined} />
        <Stat n={s.errors} label={s.errors === 1 ? "error" : "errors"} tone={s.errors ? "red" : undefined} />
        {s.pending > 0 && <Stat n={s.pending} label="still mapping" tone="indigo" />}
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
          <div className="table-tools">
            <span className="small muted">Show</span>
            <div className="seg" role="tablist" aria-label="Which lines to show">
              {([["review", "To review"], ["noledger", "No ledger"], ["newledger", "New ledger"], ["all", "All lines"]] as const).map(([f, label]) => (
                <button key={f} role="tab" aria-selected={filter === f} className={filter === f ? "active" : ""} onClick={() => setFilter(f)}>
                  {label}<span className="n">{counts[f]}</span></button>))}
            </div>
            <span className="spacer" />
            <span className="small muted kbd-hint" title="Keyboard shortcuts on the selected line">
              Keys: <span className="kbd">↑</span><span className="kbd">↓</span> move · <span className="kbd">Enter</span> confirm · <span className="kbd">L</span> change · <span className="kbd">N</span> new ledger
            </span>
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
          {/* Ledgers waiting for approval block the copy: they go first so they can't be missed. */}
          {(batch.new_ledgers ?? []).some((n) => n.status === "proposed") && !locked &&
            <NewLedgers batch={batch} reload={load} setError={setError} locked={locked} onLine={showLine} />}
          <Actions batch={batch} onChange={setBatch} setError={setError} reload={load} />
          <Checks checks={batch.checks} onJump={showLine} />
          {!((batch.new_ledgers ?? []).some((n) => n.status === "proposed") && !locked) &&
            <NewLedgers batch={batch} reload={load} setError={setError} locked={locked} onLine={showLine} />}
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

type GuideAction = { label: string } & ({ kind: "filter" } | { kind: "line"; line: number } | { kind: "flash"; target: string });
type Guide = { step: number; state: "now" | "fail" | "done"; title: string; detail: string; actions: GuideAction[] };

/** Scrolls a panel on the right into view and makes it blink once, so "on the right" is never a hunt. */
function flash(id: string) {
  const el = document.getElementById(id);
  if (!el) return;
  el.scrollIntoView({ behavior: "smooth", block: "center" });
  el.classList.remove("flash"); void el.offsetWidth; el.classList.add("flash");
  window.setTimeout(() => el.classList.remove("flash"), 1800);
}

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** Where the statement stands and the one thing to do next. The steps follow the work, not only the status:
 *  a statement whose lines are all reviewed is on step 2 even though its status is still "proposed". */
export function guide(batch: Batch, toReview: number, qb: boolean, copy: string, real: string, reviewer: string): Guide {
  const proposedNew = (batch.new_ledgers ?? []).filter((n) => n.status === "proposed").length;
  const errors = batch.checks.filter((c) => c.severity === "error").length;
  const reviews = batch.checks.filter((c) => c.severity === "review").length;
  const showButton: GuideAction = { label: "Show me the button", kind: "flash", target: "next-step" };
  switch (batch.status) {
    case "mapping":
      return { step: 0, state: "now", title: "The AI is mapping the lines", detail: "You can start on the lines that are done. The rest appear as they're mapped.", actions: [] };
    case "proposed": {
      if (toReview > 0) return { step: 0, state: "now", title: `Review ${plural(toReview, "line")}`,
        detail: "Each highlighted line needs your decision: confirm the ledger shown, change it, or create a new ledger.",
        actions: [{ label: "Show lines to review", kind: "filter" }] };
      if (proposedNew > 0) return { step: 0, state: "now", title: `Approve ${plural(proposedNew, "new ledger")}`,
        detail: "The AI suggested ledgers that aren't in Tally yet. Check each name and group, then approve or reject it.",
        actions: [{ label: "Show new ledgers", kind: "flash", target: "new-ledgers" }] };
      if (errors > 0) return { step: 0, state: "fail", title: `Fix ${plural(errors, "error")} first`,
        detail: "Errors block writing anywhere. Each one is listed under Checks with the line it's on.",
        actions: [{ label: "Show checks", kind: "flash", target: "checks" }] };
      const r = batch.shadow_result;
      if (!qb && r && !r.ok) {
        const msgs = Array.isArray(r.line_errors) ? r.line_errors.map(String) : Object.values(r.line_errors ?? {}).map(String);
        const missing = [...new Set(msgs.map((m) => /Ledger '(.+?)' does not exist/i.exec(m)?.[1]).filter(Boolean) as string[])];
        const using = batch.lines.filter((l) => l.ledger && missing.includes(l.ledger));
        if (using.length > 0) return { step: 1, state: "fail", title: `${copy} doesn't have ${missing.length === 1 ? `the ledger “${missing[0]}”` : `${missing.length} of the ledgers used`}`,
          detail: `Tally refused the entries. ${using.length === 1 ? `Line ${using[0].line_no} is` : `Lines ${using.map((l) => l.line_no).join(", ")} are`} booked to ${missing.length === 1 ? "it" : "them"}. ` +
            `Change the ledger on ${using.length === 1 ? "that line" : "those lines"}, or create it in ${copy} too, then write to the copy again.`,
          actions: using.slice(0, 3).map((l) => ({ label: `Show line ${l.line_no}`, kind: "line" as const, line: l.line_no })) };
        return { step: 1, state: "fail", title: "Tally refused something in the copy",
          detail: `Read the reason under Next step, fix it, then write to ${copy} again.`, actions: [{ label: "Show the reason", kind: "flash", target: "next-step" }] };
      }
      return qb
        ? { step: 1, state: "now", title: "Check the entries with QuickBooks", detail: "Every line is decided. Entryloc builds each entry against the client's QuickBooks accounts. Nothing is sent yet.", actions: [showButton] }
        : { step: 1, state: "now", title: `Write to the copy company (${copy})`, detail: `Every line is decided. Write the entries to ${copy}, then open it in TallyPrime and look at them.`, actions: [showButton] };
    }
    case "shadow_posted":
      if (errors + reviews > 0) return { step: 2, state: "now", title: `Clear ${plural(errors + reviews, "check")} before approving`,
        detail: "Checks marked “review” need a look before you can approve.", actions: [{ label: "Show checks", kind: "flash", target: "checks" }] };
      return { step: 2, state: "now", title: qb ? `Approve as ${reviewer || "yourself"}` : `Check ${copy} in TallyPrime, then approve`,
        detail: qb ? "Every entry fits the client's QuickBooks accounts. Approve to allow posting." : `Open ${copy} in TallyPrime and look at the entries. If they're right, approve as ${reviewer || "yourself"}.`,
        actions: [showButton] };
    case "approved":
      return { step: 3, state: "now", title: qb ? "Post to QuickBooks" : `Post to the real books (${real})`,
        detail: `Approved by ${batch.approved_by}. Posting writes ${plural(batch.lines.length, "entry", "entries")} ${qb ? "to QuickBooks" : `to ${real}`}.`, actions: [showButton] };
    case "post_failed":
      return { step: 3, state: "fail", title: qb ? "Some entries didn't go to QuickBooks" : "Posting to the real books failed",
        detail: qb ? "The ones that went in are kept. Fix the problem shown, then post the rest." : `Check ${real} in TallyPrime before doing anything else.`,
        actions: [{ label: "Show the result", kind: "flash", target: "next-step" }] };
    case "posted":
      return { step: 3, state: "done", title: `Posted to ${qb ? "QuickBooks" : real}`, detail: "Nothing more to do for this statement.", actions: [] };
    default:
      return { step: 0, state: "now", title: "Review the lines", detail: "", actions: [] };
  }
}

function Steps({ at, state, qb }: { at: number; state: Guide["state"]; qb?: boolean }) {
  const names = qb ? ["Review lines", "Check with QuickBooks", "Approve", "Post to QuickBooks"]
    : ["Review lines", "Write to copy · check in Tally", "Approve", "Post to real books"];
  return (
    <ol className="stepper" aria-label="Progress">
      {names.map((n, i) => {
        const cls = state === "done" || i < at ? "done" : i === at ? (state === "fail" ? "fail" : "now") : "later";
        return (
          <li key={n} className={cls} aria-current={i === at && state !== "done" ? "step" : undefined}>
            <span className="dot-n">{cls === "done" ? "✓" : cls === "fail" ? "!" : i + 1}</span>
            <span className="lbl">{n}{i === at && state !== "done" && <span className="here">{state === "fail" ? "needs attention" : "you are here"}</span>}</span>
          </li>);
      })}
    </ol>
  );
}

function Stat({ n, label, tone }: { n: number; label: string; tone?: "amber" | "indigo" | "red" }) {
  return <div className={`stat ${tone ?? ""}`}><b>{n}</b><span>{label}</span></div>;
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
    <div className="card" id="checks">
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
    <div className="card" id="next-step">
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

function NewLedgers({ batch, reload, setError, locked, onLine }: {
  batch: Batch; reload: () => Promise<void>; setError: (e: unknown) => void; locked: boolean; onLine: (line: number) => void;
}) {
  const { reviewer, toast, company } = useApp();
  const [editing, setEditing] = useState<NewLedger | null>(null);
  const [rejecting, setRejecting] = useState<NewLedger | null>(null);
  const [showDone, setShowDone] = useState(false);
  const list = batch.new_ledgers ?? [];
  if (list.length === 0) return null;
  const waiting = list.filter((n) => n.status === "proposed");
  const decided = list.filter((n) => n.status !== "proposed");
  const count = (st: NewLedger["status"]) => decided.filter((n) => n.status === st).length;
  const qb = company?.software === "quickbooks";
  const urgent = waiting.length > 0 && !locked;
  const lineLink = (n: NewLedger) => n.line_no ? <button className="linkish" onClick={() => onLine(n.line_no!)}>line {n.line_no}</button> : null;
  return (
    <div className={`card${urgent ? " attention" : ""}`} id="new-ledgers">
      {urgent ? <>
        <div className="attention-head"><span className="pill">Needs you</span>
          <h3>{plural(waiting.length, "new ledger")} to approve</h3></div>
        <p className="small muted">The AI suggested {waiting.length === 1 ? "this ledger" : "these ledgers"}. {waiting.length === 1 ? "It isn't" : "They aren't"} in Tally yet.
          Check the name and group, then approve or reject. Writing to the copy waits until each one is decided.</p>
      </> : <h3>New ledgers</h3>}

      {waiting.map((n) => (
        <div key={n.id} className="nl-item">
          <div className="row"><b className="nl-name">{n.name}</b><span className="spacer" /><Badge tone="indigo">waiting</Badge></div>
          <div className="small muted">{n.group} · suggested by {n.source === "model" ? "AI" : n.proposed_by}{n.line_no ? " · " : ""}{lineLink(n)}</div>
          {n.reason && <div className="small muted">“{n.reason}”</div>}
          {!locked && <div className="row nl-actions">
            <button className="btn primary" onClick={() => setEditing(n)}>Check & approve</button>
            <button className="btn secondary" onClick={() => setRejecting(n)}>Reject</button></div>}
        </div>))}

      {decided.length > 0 && <div className="nl-done">
        <div className="row">
          <span className="small">{[count("approved") && `${count("approved")} approved`, count("created") && `${count("created")} created in Tally`,
            count("rejected") && `${count("rejected")} rejected`].filter(Boolean).join(" · ")}</span>
          <span className="spacer" />
          <button className="linkish" onClick={() => setShowDone(!showDone)}>{showDone ? "Hide list" : "Show list"}</button>
        </div>
        {count("approved") > 0 && !qb && <div className="small muted">Approved ledgers are created in {company?.shadow_company ?? "the copy"} when you write to the copy, and in {company?.tally_company ?? "the real books"} when you post.</div>}
        {showDone && decided.map((n) => (
          <div key={n.id} className="nl-row small">
            <span><b>{n.name}</b> <span className="muted">· {n.group}{n.line_no ? " · " : ""}</span>{lineLink(n)}</span>
            <Badge tone={n.status === "rejected" ? "grey" : "green"}>{n.status === "created" ? "created" : n.status}</Badge>
          </div>))}
      </div>}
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
