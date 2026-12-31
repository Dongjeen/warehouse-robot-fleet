import { useState } from "react";
import { login } from "./auth";

/** Shown until someone logs in. The three demo users come from .env (FLEET_*_PASSWORD). */
export function LoginPage() {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(username.trim(), password);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Login failed");
      setPassword("");
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="login">
      <form className="panel login-card" onSubmit={submit}>
        <div className="brand">
          <img src="/robot.svg" alt="" width={32} height={32} />
          <div>
            <h1>Fleet Control</h1>
            <p>Warehouse AMR fleet</p>
          </div>
        </div>
        <label className="field">
          User name
          <input autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} autoFocus required />
        </label>
        <label className="field">
          Password
          <input type="password" autoComplete="current-password" value={password}
            onChange={(e) => setPassword(e.target.value)} required />
        </label>
        {error && <p className="login-error" role="alert">{error}</p>}
        <button className="btn primary" type="submit" disabled={busy || !username || !password}>
          {busy ? "Logging in…" : "Log in"}
        </button>
        <p className="muted login-hint">
          Demo users <code>admin</code>, <code>operator</code> and <code>viewer</code>; their passwords are in your <code>.env</code>.
        </p>
      </form>
    </main>
  );
}
