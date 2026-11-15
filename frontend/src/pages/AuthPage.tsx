import { useEffect, useState } from "react";
import { api, type User } from "../api";

export default function AuthPage({ onSignedIn }: { onSignedIn: (u: User) => void }) {
  const [mode, setMode] = useState<"login" | "signup">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [invite, setInvite] = useState("");
  const [inviteRequired, setInviteRequired] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api
      .authConfig()
      .then((c) => {
        setInviteRequired(c.invite_required);
        if (!c.has_users) setMode("signup");
      })
      .catch(() => undefined);
  }, []);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const user = mode === "login" ? await api.login(email, password) : await api.signup({ email, password, name, invite_code: invite });
      onSignedIn(user);
    } catch (err) {
      setError(String(err).replace(/^Error: \d+: /, ""));
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="landing">
      <div className="auth-card">
        <img src="/icon.svg" alt="" width={48} height={48} />
        <div>
          <h1>{mode === "login" ? "Sign in to Spectract" : "Create your account"}</h1>
          <p className="soft title-sub">
            {mode === "login"
              ? "Your workspace: your projects, your keys, your reviews."
              : "Each account has its own workspace. Projects and keys you add are visible only to you."}
          </p>
        </div>
        <form className="stack-sm" onSubmit={submit}>
          {mode === "signup" && (
            <label className="field">
              <span className="small muted">Name</span>
              <input value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" placeholder="How we greet you" />
            </label>
          )}
          <label className="field">
            <span className="small muted">Email</span>
            <input type="email" required value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" />
          </label>
          <label className="field">
            <span className="small muted">Password{mode === "signup" ? " (at least 10 characters)" : ""}</span>
            <input
              type="password"
              required
              minLength={mode === "signup" ? 10 : undefined}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete={mode === "login" ? "current-password" : "new-password"}
            />
          </label>
          {mode === "signup" && inviteRequired && (
            <label className="field">
              <span className="small muted">Invite code</span>
              <input value={invite} onChange={(e) => setInvite(e.target.value)} autoComplete="off" required />
              <span className="small muted">
                Spectract runs the code of the pull requests you connect on this server, so new accounts need an invite from the administrator.
              </span>
            </label>
          )}
          {error && <div className="small error">{error}</div>}
          <button className="primary" type="submit" disabled={busy} style={{ justifyContent: "center", marginTop: 6 }}>
            {busy ? "One moment…" : mode === "login" ? "Sign in" : "Create account"}
          </button>
        </form>
        <div className="small soft" style={{ textAlign: "center" }}>
          {mode === "login" ? (
            <>
              New here?{" "}
              <button className="linklike" onClick={() => setMode("signup")}>
                Create an account
              </button>
            </>
          ) : (
            <>
              Already have an account?{" "}
              <button className="linklike" onClick={() => setMode("login")}>
                Sign in
              </button>
            </>
          )}
        </div>
      </div>
    </main>
  );
}
