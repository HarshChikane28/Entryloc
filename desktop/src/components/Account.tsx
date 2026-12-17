import { useEffect, useState } from "react";
import { api, type AccessKey, type NewAccessKey, type User, type UserRow } from "../api";
import { ErrorBox, Modal, fmtDate } from "./ui";

/** The signed-in user's account: change the password, see who can sign in on this PC, add a user. */
export function Account({ user, onClose, onPasswordChanged, toast }: {
  user: User; onClose: () => void; onPasswordChanged: () => void; toast: (t: string) => void;
}) {
  const [users, setUsers] = useState<UserRow[]>([]);
  const [tab, setTab] = useState<"password" | "users" | "tools">("password");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const [oldPw, setOldPw] = useState("");
  const [newPw, setNewPw] = useState("");
  const [newPw2, setNewPw2] = useState("");
  const [nu, setNu] = useState({ username: "", display_name: "", password: "" });
  const [resetFor, setResetFor] = useState("");
  const [resetPw, setResetPw] = useState("");

  const [keys, setKeys] = useState<AccessKey[]>([]);
  const [keyName, setKeyName] = useState("");
  const [shown, setShown] = useState<NewAccessKey | null>(null);
  const [copied, setCopied] = useState(false);

  const loadKeys = () => api.accessKeys().then(setKeys).catch(setError);
  useEffect(() => { if (tab === "tools") loadKeys(); }, [tab]);

  const connectPlugin = async () => {
    setBusy(true); setError(null);
    try {
      const k = await api.createAccessKey("Claude plugin", true);
      toast(`The Claude plugin is connected on this PC (key saved in ${k.saved_to}).`);
      await loadKeys();
    } catch (e) { setError(e); } finally { setBusy(false); }
  };
  const makeKey = async () => {
    setBusy(true); setError(null); setCopied(false);
    try { setShown(await api.createAccessKey(keyName.trim(), false)); setKeyName(""); await loadKeys(); }
    catch (e) { setError(e); } finally { setBusy(false); }
  };
  const revoke = async (k: AccessKey) => {
    if (!window.confirm(`Revoke the key “${k.name}”? Anything using it stops working straight away.`)) return;
    setError(null);
    try { await api.revokeAccessKey(k.id); if (shown?.id === k.id) setShown(null); await loadKeys(); toast(`Key “${k.name}” revoked.`); }
    catch (e) { setError(e); }
  };
  const copyKey = async () => {
    if (!shown) return;
    try { await navigator.clipboard.writeText(shown.key); setCopied(true); } catch { setCopied(false); }
  };

  const loadUsers = () => api.users().then(setUsers).catch(setError);
  useEffect(() => { loadUsers(); }, []);

  const changePw = async () => {
    setBusy(true); setError(null);
    try { await api.changePassword(oldPw, newPw); onPasswordChanged(); }
    catch (e) { setError(e); } finally { setBusy(false); }
  };
  const addUser = async () => {
    setBusy(true); setError(null);
    try {
      const u = await api.addUser(nu.username.trim(), nu.display_name.trim(), nu.password);
      toast(`User “${u.display_name}” added. They sign in with the user name ${u.username}.`);
      setNu({ username: "", display_name: "", password: "" }); await loadUsers();
    } catch (e) { setError(e); } finally { setBusy(false); }
  };

  return (
    <Modal title={`Your account: ${user.display_name}`} onClose={onClose} actions={<button className="btn secondary" onClick={onClose}>Close</button>}>
      <div className="row" style={{ marginBottom: 12 }}>
        <button className={`btn small ${tab === "password" ? "primary" : "secondary"}`} onClick={() => setTab("password")}>Change password</button>
        <button className={`btn small ${tab === "users" ? "primary" : "secondary"}`} onClick={() => setTab("users")}>Users on this PC</button>
        <button className={`btn small ${tab === "tools" ? "primary" : "secondary"}`} onClick={() => setTab("tools")}>Connected tools</button>
      </div>
      <ErrorBox error={error} onClose={() => setError(null)} />
      {tab === "password" ? (
        <div className="stack">
          <label className="field"><span>Current password</span>
            <input className="text" type="password" value={oldPw} onChange={(e) => setOldPw(e.target.value)} autoComplete="current-password" /></label>
          <label className="field"><span>New password (at least 8 characters)</span>
            <input className="text" type="password" value={newPw} onChange={(e) => setNewPw(e.target.value)} autoComplete="new-password" /></label>
          <label className="field"><span>New password again</span>
            <input className="text" type="password" value={newPw2} onChange={(e) => setNewPw2(e.target.value)} autoComplete="new-password" /></label>
          {newPw2 && newPw2 !== newPw && <div className="small" style={{ color: "var(--red)" }}>The two new passwords don't match.</div>}
          <button className="btn primary" disabled={busy || !oldPw || newPw.length < 8 || newPw !== newPw2} onClick={changePw}>
            {busy ? "Saving…" : "Change password"}</button>
          <p className="small muted">You'll sign in again with the new password.</p>
        </div>
      ) : tab === "tools" ? (
        <div className="stack">
          <p className="small muted">Connected tools can read your clients and statements but can never change anything. Keys only work on this PC.</p>
          <button className="btn primary" disabled={busy} onClick={connectPlugin}>Connect the Claude plugin on this PC</button>
          <h3 style={{ margin: "8px 0 0" }}>Make a key with your own name</h3>
          <label className="field"><span>Name (so you can tell your keys apart)</span>
            <input className="text" value={keyName} onChange={(e) => setKeyName(e.target.value)} placeholder="e.g. Office laptop" maxLength={60} /></label>
          <button className="btn secondary" disabled={busy || !keyName.trim()} onClick={makeKey}>Create key</button>
          {shown && (
            <div className="card" style={{ padding: 12 }}>
              <div className="small"><b>{shown.name}</b>: copy this key now. It won't be shown again.</div>
              <div className="row" style={{ marginTop: 6 }}>
                <input className="text mono" readOnly value={shown.key} onFocus={(e) => e.currentTarget.select()} style={{ flex: 1 }} />
                <button className="btn small primary" onClick={copyKey}>{copied ? "Copied" : "Copy"}</button>
              </div>
            </div>
          )}
          <h3 style={{ margin: "8px 0 0" }}>Your keys</h3>
          {keys.length === 0 ? <p className="small muted">No keys yet.</p> : (
            <table className="grid">
              <thead><tr><th>Name</th><th>Created</th><th>Last used</th><th></th></tr></thead>
              <tbody>{keys.map((k) => <tr key={k.id}><td>{k.name}</td>
                <td className="small muted">{fmtDate(k.created_at)}</td>
                <td className="small muted">{k.last_used ? fmtDate(k.last_used) : "Never"}</td>
                <td><button className="btn small secondary" onClick={() => revoke(k)}>Revoke</button></td></tr>)}</tbody>
            </table>
          )}
        </div>
      ) : (
        <div className="stack">
          <table className="grid">
            <thead><tr><th>Name</th><th>User name</th><th>Added</th><th /></tr></thead>
            <tbody>{users.map((u) => <tr key={u.id}><td>{u.display_name}{u.id === user.id && <span className="muted"> (you)</span>}</td>
              <td className="mono">{u.username}</td><td className="small muted">{fmtDate(u.created_at)}{u.created_by ? ` by ${u.created_by}` : ""}</td>
              <td className="num">{u.id !== user.id && <button className="btn secondary small" onClick={() => { setResetFor(u.username); setResetPw(""); }}>New password</button>}</td></tr>)}</tbody>
          </table>
          {resetFor && (
            <div className="warn-box small stack">
              <b>Set a new password for {resetFor}</b>
              <div>Use this when a colleague forgot theirs. They sign in with it and can then change it. It's recorded in the activity log.</div>
              <input className="text" type="password" value={resetPw} onChange={(e) => setResetPw(e.target.value)} placeholder="At least 8 characters" autoComplete="new-password" />
              <div className="row">
                <button className="btn primary small" disabled={busy || resetPw.length < 8} onClick={async () => {
                  setBusy(true); setError(null);
                  try { await api.resetPassword(resetFor, resetPw); toast(`New password set for ${resetFor}.`); setResetFor(""); setResetPw(""); }
                  catch (e) { setError(e); } finally { setBusy(false); }
                }}>Set password</button>
                <button className="btn secondary small" onClick={() => setResetFor("")}>Cancel</button>
              </div>
            </div>)}
          <h3 style={{ margin: "8px 0 0" }}>Add a user</h3>
          <label className="field"><span>Name (shown on reviews and approvals)</span>
            <input className="text" value={nu.display_name} onChange={(e) => setNu({ ...nu, display_name: e.target.value })} placeholder="e.g. Tom Clarke" /></label>
          <label className="field"><span>User name (no spaces)</span>
            <input className="text" value={nu.username} onChange={(e) => setNu({ ...nu, username: e.target.value })} placeholder="e.g. tclarke" /></label>
          <label className="field"><span>First password (they can change it)</span>
            <input className="text" type="password" value={nu.password} onChange={(e) => setNu({ ...nu, password: e.target.value })} autoComplete="new-password" /></label>
          <button className="btn primary" disabled={busy || !nu.username.trim() || !nu.display_name.trim() || nu.password.length < 8} onClick={addUser}>
            {busy ? "Adding…" : "Add user"}</button>
        </div>
      )}
    </Modal>
  );
}
