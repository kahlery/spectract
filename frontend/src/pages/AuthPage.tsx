import { useEffect, useState } from "react";
import { api, type User } from "../api";

export default function AuthPage({ onSignedIn }: { onSignedIn: (u: User) => void }) {
  const [mode, setMode] = useState<"login" | "signup">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [name, setName] = useState("");
  const [invite, setInvite] = useState("");
  const [inviteRequired, setInviteRequired] = useState(true);
  const [google, setGoogle] = useState(false);
  const [demo, setDemo] = useState(false);
  const [error, setError] = useState(() => {
    // Errors from the Google round trip come back as #/signin?error=...
    const q = window.location.hash.split("?")[1];
    return q ? new URLSearchParams(q).get("error") ?? "" : "";
  });
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api
      .authConfig()
      .then((c) => {
        setInviteRequired(c.invite_required);
        setGoogle(c.google);
        setDemo(!!c.demo);
        if (!c.has_users) setMode("signup");
      })
      .catch(() => undefined);
  }, []);

  const continueWithGoogle = () => {
    const q = new URLSearchParams({ mode });
    if (mode === "signup") q.set("invite", invite);
    window.location.href = `/api/auth/google/start?${q.toString()}`;
  };
  const googleBlocked = mode === "signup" && inviteRequired && !invite.trim();

  const signIn = async (login: string, secret: string) => {
    setBusy(true);
    setError("");
    try {
      const user = mode === "login" ? await api.login(login, secret) : await api.signup({ email: login, password: secret, name, invite_code: invite });
      onSignedIn(user);
    } catch (err) {
      setError(String(err).replace(/^Error: \d+: /, ""));
    } finally {
      setBusy(false);
    }
  };
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    signIn(email, password);
  };
  const tryDemo = () => {
    setEmail("demo");
    setPassword("demo");
    signIn("demo", "demo");
  };

  return (
    <main className="landing auth-landing">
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
        {mode === "signup" && inviteRequired && (
          <label className="field">
            <span className="small muted">Invite code</span>
            <input value={invite} onChange={(e) => setInvite(e.target.value)} autoComplete="off" />
            <span className="small muted">
              Spectract runs the code of the pull requests you connect on this server, so new accounts need an invite from the administrator.
            </span>
          </label>
        )}
        {google && (
          <div className="stack-sm">
            <button type="button" className="google-button" onClick={continueWithGoogle} disabled={googleBlocked}>
              <GoogleG />
              Continue with Google
            </button>
            {googleBlocked && <div className="small muted">Enter the invite code above to continue with Google.</div>}
            <div className="or small muted">or with email</div>
          </div>
        )}
        <form className="stack-sm" onSubmit={submit}>
          {mode === "signup" && (
            <label className="field">
              <span className="small muted">Name</span>
              <input value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" placeholder="How we greet you" />
            </label>
          )}
          <label className="field">
            <span className="small muted">{mode === "login" && demo ? "Email or username" : "Email"}</span>
            {/* sign-in takes "demo" too, which is not an email address */}
            <input
              type={mode === "login" ? "text" : "email"}
              inputMode="email"
              autoCapitalize="none"
              spellCheck={false}
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              autoComplete={mode === "login" ? "username" : "email"}
            />
          </label>
          <label className="field">
            <span className="small muted">Password{mode === "signup" ? " (at least 10 characters)" : ""}</span>
            <span className="password-field">
              <input
                type={showPassword ? "text" : "password"}
                required
                minLength={mode === "signup" ? 10 : undefined}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete={mode === "login" ? "current-password" : "new-password"}
              />
              <button
                type="button"
                className="password-toggle"
                onClick={(e) => {
                  e.preventDefault();
                  setShowPassword((v) => !v);
                }}
                aria-label={showPassword ? "Hide password" : "Show password"}
                aria-pressed={showPassword}
                title={showPassword ? "Hide password" : "Show password"}
              >
                <EyeIcon off={showPassword} />
              </button>
            </span>
          </label>
          {error && <div className="small error">{error}</div>}
          <button
            className="primary"
            type="submit"
            disabled={busy || (mode === "signup" && inviteRequired && !invite.trim())}
            style={{ justifyContent: "center", marginTop: 20, width: "100%" }}
          >
            {busy ? "One moment…" : mode === "login" ? "Sign in" : "Create account"}
          </button>
        </form>
        {mode === "login" && demo && (
          <div className="stack-sm">
            <div className="or small muted">or just look around</div>
            <button type="button" onClick={tryDemo} disabled={busy} style={{ justifyContent: "center", width: "100%" }}>
              Try the demo
            </button>
            <div className="small muted" style={{ textAlign: "center" }}>
              Username <b>demo</b>, password <b>demo</b>: the demo merge requests, already analysed. Nothing to set up.
            </div>
          </div>
        )}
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

function GoogleG() {
  return (
    <svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true">
      <path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34.1 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z" />
      <path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34.1 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z" />
      <path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z" />
      <path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z" />
    </svg>
  );
}

function EyeIcon({ off }: { off: boolean }) {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z" />
      <circle cx="12" cy="12" r="3" />
      {off && <path d="M4 4l16 16" />}
    </svg>
  );
}
