import { useEffect, useState } from "react";
import { api, type Company, type Health, type Software, type User } from "../api";

/** Page 2: which books to work on. The main page then shows that software's clients only. */
export function ChooseBooks({ user, health, onChoose, onSignOut }: {
  user: User; health: Health | null; onChoose: (s: Software) => void; onSignOut: () => void;
}) {
  const [clients, setClients] = useState<Company[] | null>(null);
  const [qbConnected, setQbConnected] = useState<number | null>(null);

  useEffect(() => {
    api.companies().then(setClients).catch(() => setClients([]));
    api.quickbooksConnections().then((q) => setQbConnected(q.connected.length)).catch(() => setQbConnected(null));
  }, []);

  const count = (s: Software) => clients === null ? "…" : String(clients.filter((c) => c.software === s).length);
  const tallyUp = health?.tally_running;

  return (
    <div className="gate">
      <div className="gate-wide">
        <div className="row" style={{ marginBottom: 8 }}>
          <div className="gate-brand" style={{ padding: 0 }}>Entry<span>loc</span></div>
          <span className="spacer" />
          <span className="small" style={{ color: "#c6d0e0" }}>Signed in as <b style={{ color: "#fff" }}>{user.display_name}</b></span>
          <button className="btn ghost small gate-link" onClick={onSignOut}>Sign out</button>
        </div>
        <h1 className="gate-title">Which books are you working on?</h1>
        <div className="books">
          <button className="book" onClick={() => onChoose("tally")}>
            <div className="book-name">TallyPrime</div>
            <div className="book-line"><i className={`dot ${tallyUp ? "ok" : tallyUp === false ? "bad" : ""}`} />
              {tallyUp ? "Running on this PC" : tallyUp === false ? "Not open right now" : "Checking…"}</div>
            <div className="book-line">{count("tally")} client{count("tally") === "1" ? "" : "s"} in Entryloc</div>
            <div className="book-go">Open →</div>
          </button>
          <button className="book" onClick={() => onChoose("quickbooks")}>
            <div className="book-name">QuickBooks</div>
            <div className="book-line"><i className={`dot ${qbConnected ? "ok" : qbConnected === 0 ? "bad" : ""}`} />
              {qbConnected === null ? "Checking…" : qbConnected === 0 ? "No company connected yet" : `${qbConnected} compan${qbConnected === 1 ? "y" : "ies"} connected`}</div>
            <div className="book-line">{count("quickbooks")} client{count("quickbooks") === "1" ? "" : "s"} in Entryloc</div>
            <div className="book-go">Open →</div>
          </button>
        </div>
        <p className="small gate-note">You can switch between them any time from the side bar.</p>
      </div>
    </div>
  );
}
