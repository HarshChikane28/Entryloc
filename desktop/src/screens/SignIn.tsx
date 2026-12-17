import { useState } from "react";
import { api, session, type User } from "../api";
import { ErrorBox } from "../components/ui";

/** Page 1: sign in. On a new PC (no users yet) it creates the first user instead. */
export function SignIn({ hasUsers, onSignedIn, engineDown, notice }: {
  hasUsers: boolean; onSignedIn: (u: User) => void; engineDown: boolean; notice?: string;
}) {
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const mismatch = !hasUsers && again.length > 0 && again !== password;
  const ready = hasUsers ? username.trim() && password : username.trim() && displayName.trim() && password.length >= 8 && again === password;

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!ready || busy) return;
    setBusy(true); setError(null);
    try {
      const r = hasUsers ? await api.login(username.trim(), password) : await api.setup(username.trim(), displayName.trim(), password);
      session.set(r.token);
      setPassword(""); setAgain("");
      onSignedIn(r.user);
    } catch (x) { setError(x); setPassword(""); setAgain(""); } finally { setBusy(false); }
  };

  return (
    <div className="gate">
      <form className="gate-card" onSubmit={submit}>
        <div className="gate-brand">Entry<span>loc</span></div>
        <h1>{hasUsers ? "Sign in" : "Set up Entryloc"}</h1>
        <p className="muted small">{hasUsers ? "Client data opens only after you sign in." :
          "Create the first user. Everyone who uses Entryloc on this PC signs in with their own user."}</p>
        {notice && <div className="ok-box small">{notice}</div>}
        {engineDown && <div className="warn-box small">Entryloc's engine is starting. This takes a few seconds; if it stays,
          close Entryloc and open it again.</div>}
        {!hasUsers && (
          <label className="field"><span>Your name (shown on reviews and approvals)</span>
            <input className="text" value={displayName} onChange={(e) => setDisplayName(e.target.value)} placeholder="e.g. Jane Smith" autoFocus /></label>)}
        <label className="field"><span>User name</span>
          <input className="text" value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username"
            placeholder={hasUsers ? "" : "e.g. jsmith (no spaces)"} autoFocus={hasUsers} /></label>
        <label className="field"><span>Password</span>
          <input className="text" type="password" value={password} onChange={(e) => setPassword(e.target.value)}
            autoComplete={hasUsers ? "current-password" : "new-password"} placeholder={hasUsers ? "" : "At least 8 characters"} /></label>
        {!hasUsers && (
          <label className="field"><span>Password again</span>
            <input className="text" type="password" value={again} onChange={(e) => setAgain(e.target.value)} autoComplete="new-password"
              style={mismatch ? { borderColor: "var(--red)" } : undefined} />
            {mismatch && <span className="small" style={{ color: "var(--red)" }}>The two passwords don't match.</span>}</label>)}
        <ErrorBox error={error} onClose={() => setError(null)} />
        <button className="btn primary gate-btn" type="submit" disabled={!ready || busy || engineDown}>
          {busy ? (hasUsers ? "Signing in…" : "Creating…") : hasUsers ? "Sign in" : "Create user and sign in"}</button>
        <p className="small muted gate-foot">
          {hasUsers ? "Forgot your password? Ask a colleague to sign in and set a new one for you (their name → Users on this PC)."
            : "Users and passwords are kept on this PC only. Nothing is sent anywhere."}</p>
      </form>
    </div>
  );
}
