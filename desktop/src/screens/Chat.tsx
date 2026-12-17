import { useEffect, useRef, useState } from "react";
import { api, type ChatAnswer } from "../api";
import { useApp } from "../context";
import { Badge, ErrorBox } from "../components/ui";

type Turn = { role: "user" | "assistant"; content: string; meta?: ChatAnswer };

// Kept per client while the app is open, so switching screens doesn't lose the conversation. Not saved to disk.
const conversations = new Map<number, Turn[]>();
// When each client's chat last asked the model to read its fixed prompt (warm-up), to do it at most every 10 minutes.
const warmedAt = new Map<number, number>();

const STARTERS = [
  "Which statements do we have for this client, and how far is the review?",
  "Show the lines left for the CA.",
  "How much was paid for electricity?",
  "What has Entryloc learned for this client?",
  "What is the copy company?",
  "Which AI model is in use, and does client data leave this PC?",
];

const TOOL_WORDS: Record<string, string> = {
  list_statements: "Listed the statements", find_entries: "Searched the statement lines", ledger_totals: "Added up ledgers",
  statement_summary: "Summarised a statement", search_activity: "Searched the activity log", learned_rules: "Read the learned rules",
  model_status: "Checked the AI model", app_help: "Read Entryloc's help", calculate: "Calculated",
  find_ledger: "Searched the ledger list", gst_split_inclusive: "Split GST", gst_tax: "Worked out GST", validate_gstin: "Checked a GSTIN",
};

/** Ask Entryloc: questions about this client's data and about the app. Read-only: it can't change anything. */
export function Chat() {
  const { company, go, health } = useApp();
  const [turns, setTurns] = useState<Turn[]>(() => (company && conversations.get(company.id)) || []);
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [elapsed, setElapsed] = useState(0);
  const end = useRef<HTMLDivElement>(null);
  const modelUp = health ? (health.model_running ?? health.ollama_running) : undefined;

  useEffect(() => { setTurns((company && conversations.get(company.id)) || []); setError(null); }, [company?.id]);
  useEffect(() => {
    // Let the model read the chat's fixed instructions now, so the first question doesn't wait for them.
    if (!company || !modelUp || Date.now() - (warmedAt.get(company.id) ?? 0) < 10 * 60_000) return;
    warmedAt.set(company.id, Date.now());
    api.chatWarmUp(company.id).catch(() => warmedAt.delete(company.id));
  }, [company?.id, modelUp]);
  useEffect(() => { if (company) conversations.set(company.id, turns); }, [turns, company]);
  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [turns.length, busy]);
  useEffect(() => {
    if (!busy) return;
    const start = Date.now();
    const t = setInterval(() => setElapsed(Math.round((Date.now() - start) / 1000)), 1000);
    return () => clearInterval(t);
  }, [busy]);

  if (!company) return <div className="card empty">Add a client first (Clients &amp; ledgers), then ask about their books here.</div>;

  const ask = async (text: string) => {
    const q = text.trim();
    if (!q || busy) return;
    const history = turns.map(({ role, content }) => ({ role, content }));
    setTurns((t) => [...t, { role: "user", content: q }]);
    setQuestion(""); setBusy(true); setError(null); setElapsed(0);
    try {
      const a = await api.chat(company.id, q, history);
      setTurns((t) => [...t, { role: "assistant", content: a.answer, meta: a }]);
    } catch (e) {
      setError(e);
      setTurns((t) => t.slice(0, -1));
      setQuestion(q);
    } finally { setBusy(false); }
  };

  return (
    <div className="chat">
      <div className="card small muted chat-note">
        Ask about <b>{company.name}</b>'s statements, entries, ledger totals, learned rules and activity, or about how Entryloc works.
        Answers come from the data on this PC through read-only tools: the chat can't post, approve or change anything.
        {modelUp === false && <span style={{ color: "var(--red)" }}> The AI model isn't answering right now (see AI model).</span>}
      </div>

      <div className="chat-log">
        {turns.length === 0 && (
          <div className="card">
            <div className="small muted" style={{ marginBottom: 8 }}>Try one of these:</div>
            <div className="row wrap">
              {STARTERS.map((s) => <button key={s} className="btn secondary small" onClick={() => ask(s)} disabled={busy}>{s}</button>)}
            </div>
          </div>
        )}
        {turns.map((t, i) => t.role === "user" ? (
          <div key={i} className="bubble user">{t.content}</div>
        ) : (
          <div key={i} className="bubble bot">
            <div className="answer"><PlainText text={t.content} /></div>
            {t.meta && <AnswerMeta a={t.meta} open={(id) => go({ name: "review", batchId: id })} />}
          </div>
        ))}
        {busy && <div className="bubble bot muted">Working it out… {elapsed}s <span className="small">(on a PC without a graphics card this can take a minute)</span></div>}
        <div ref={end} />
      </div>

      <ErrorBox error={error} onClose={() => setError(null)} />

      <form className="chat-input" onSubmit={(e) => { e.preventDefault(); ask(question); }}>
        <textarea className="text" rows={2} value={question} placeholder="Ask about this client's books, e.g. “How much did we pay suppliers in October?”"
          onChange={(e) => setQuestion(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); ask(question); } }} />
        <div className="stack" style={{ minWidth: 120 }}>
          <button className="btn primary" type="submit" disabled={busy || !question.trim()}>{busy ? "Asking…" : "Ask"}</button>
          {turns.length > 0 && <button className="btn ghost small" type="button" disabled={busy} onClick={() => setTurns([])}>New conversation</button>}
        </div>
      </form>
    </div>
  );
}

/** Shows the model's text safely: **bold** becomes bold, other Markdown marks are dropped. */
function PlainText({ text }: { text: string }) {
  const clean = text.replace(/^#+\s*/gm, "").replace(/^\s*\*\s+/gm, "- ");
  return <>{clean.split(/\*\*(.+?)\*\*/g).map((part, i) => i % 2 ? <b key={i}>{part}</b> : part.replace(/\*/g, ""))}</>;
}

function AnswerMeta({ a, open }: { a: ChatAnswer; open: (statementId: number) => void }) {
  return (
    <div className="answer-meta">
      {a.unverified_figures.length > 0 && (
        <div className="warn-box small">
          Check these figures yourself: <b>{a.unverified_figures.join(", ")}</b>. They aren't in the data the tools returned.
        </div>
      )}
      {!a.finished && <Badge tone="amber">Not finished</Badge>}
      {a.sources.length > 0 && (
        <div className="row wrap small">
          <span className="muted">From:</span>
          {a.sources.map((s) => (
            <button key={s.statement_id} className="btn secondary small" title="Open its review sheet" onClick={() => open(s.statement_id)}>
              Statement {s.statement_id} · {s.file}
            </button>
          ))}
        </div>
      )}
      {a.steps.length > 0 && (
        <details className="small">
          <summary className="muted">How I got this ({a.steps.length} step{a.steps.length === 1 ? "" : "s"}, {a.seconds}s, {a.model})</summary>
          <ol className="steps">
            {a.steps.map((s, i) => (
              <li key={i}>
                {TOOL_WORDS[s.tool] ?? s.tool} <span className="mono muted">{JSON.stringify(s.args)}</span>
                {"error" in (s.result ?? {}) && <span style={{ color: "var(--amber)" }}> → {String((s.result as { error: unknown }).error)}</span>}
              </li>
            ))}
          </ol>
        </details>
      )}
    </div>
  );
}
