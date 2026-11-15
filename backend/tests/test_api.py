import os
import sqlite3
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
os.environ["SPECTRACT_DATA_DIR"] = _tmp
os.environ["SPECTRACT_LLM_PROVIDER"] = "none"
os.environ["SPECTRACT_GITHUB_POLL_SECONDS"] = "0"
os.environ["SPECTRACT_ENV_FILE"] = "/dev/null"
os.environ["SPECTRACT_SIGNUP_CODE"] = "invite-123"
os.environ.pop("OPENROUTER_API_KEY", None)

from fastapi.testclient import TestClient  # noqa: E402

from spectract.api import app  # noqa: E402
from spectract.db import MergeRequestRow, RepoRow, session  # noqa: E402
from spectract.github import _feature_dir  # noqa: E402
from spectract.llm.base import get_llm_for_user  # noqa: E402


def _signup(client: TestClient, email: str, invite: str = "invite-123"):
    return client.post("/api/auth/signup", json={"email": email, "password": "correct horse battery", "name": email.split("@")[0],
                                                 "invite_code": invite})


def test_everything_needs_a_session():
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/mrs").status_code == 401
        assert client.get("/api/settings").status_code == 401
        assert client.get("/api/auth/config").json()["invite_required"] is True


def test_signup_login_logout_and_invite():
    with TestClient(app) as client:
        assert _signup(client, "x@example.org", invite="wrong").status_code == 403
        r = _signup(client, "alice@example.org")
        assert r.status_code == 200 and r.json()["is_admin"] is True  # first account
        assert "spectract_session" in r.cookies
        assert client.get("/api/auth/me").json()["email"] == "alice@example.org"
        assert _signup(client, "alice@example.org").status_code == 409
        client.post("/api/auth/logout")
        assert client.get("/api/mrs").status_code == 401
        bad = client.post("/api/auth/login", json={"email": "alice@example.org", "password": "nope nope nope"})
        assert bad.status_code == 401
        ok = client.post("/api/auth/login", json={"email": "ALICE@example.org", "password": "correct horse battery"})
        assert ok.status_code == 200 and client.get("/api/auth/me").status_code == 200


def test_workspaces_are_isolated():
    with TestClient(app) as a, TestClient(app) as b:
        a.post("/api/auth/login", json={"email": "alice@example.org", "password": "correct horse battery"})
        assert _signup(b, "bob@example.org").json()["is_admin"] is False
        alice_id = a.get("/api/auth/me").json()["id"]
        # Alice's repository and pull request, created directly (no network)
        with session() as db:
            repo = RepoRow(full_name="acme/secret", owner_id=alice_id)
            db.add(repo)
            db.add(MergeRequestRow(id="gh__u1__acme__secret__pr1", title="#1 secret", bundle_path="/nowhere", source="github",
                                   repo="acme/secret", owner_id=alice_id, pr_state="open", status="done"))
            db.commit()
            repo_id = repo.id
        assert any(p["id"] == "acme/secret" for p in a.get("/api/projects").json())
        assert not any(p["id"] == "acme/secret" for p in b.get("/api/projects").json())
        assert [m["id"] for m in a.get("/api/mrs?project=acme/secret").json()] == ["gh__u1__acme__secret__pr1"]
        assert b.get("/api/mrs?project=acme/secret").json() == []
        assert b.get("/api/mrs/gh__u1__acme__secret__pr1").status_code == 404
        assert b.post(f"/api/repos/{repo_id}/sync").status_code == 404
        assert b.delete(f"/api/repos/{repo_id}").status_code == 404
        assert b.post("/api/mrs/import", json={"path": "/etc"}).status_code == 403  # not admin

        # keys are per user, encrypted, never echoed
        key = "sk-or-v1-abcdefabcdef0123456789"
        r = a.put("/api/settings/llm", json={"enabled": True, "provider": "openrouter", "api_key": key}).json()
        assert r["has_key"] and key not in str(r)
        assert b.get("/api/settings").json()["llm"]["has_key"] is False
        assert get_llm_for_user(alice_id).name == "openrouter"
        raw = sqlite3.connect(f"{_tmp}/test.db").execute("select secret from settings where key=?", (f"llm:{alice_id}",)).fetchone()[0]
        assert key not in raw
        # the LLM cannot be switched off or left without a key
        assert a.put("/api/settings/llm", json={"enabled": True, "provider": "openrouter", "api_key": ""}).status_code == 400
        a.put("/api/settings/llm", json={"enabled": False, "provider": "openrouter"})
        assert get_llm_for_user(alice_id) is not None
        r = a.put("/api/settings/llm", json={"enabled": True, "provider": "anthropic"}).json()
        assert not r["has_key"]  # an OpenRouter key is never sent to another provider
        assert get_llm_for_user(alice_id) is None


def test_feature_dir_prefers_changed_spec(tmp_path: Path):
    (tmp_path / "specs" / "001-a").mkdir(parents=True)
    (tmp_path / "specs" / "001-a" / "spec.md").write_text("x")
    changed = ["src/app.py", "specs/002-b/spec.md", "specs/002-b/tasks.md"]
    assert _feature_dir(changed, "specs", tmp_path) == "specs/002-b"
    assert _feature_dir(["src/app.py"], "specs", tmp_path) == "specs/001-a"


def test_google_sign_in(monkeypatch):
    from spectract import config, google_auth

    object.__setattr__(config.settings, "google_client_id", "cid.apps.googleusercontent.com")
    object.__setattr__(config.settings, "google_client_secret", "secret")
    try:
        with TestClient(app) as c:
            assert c.get("/api/auth/config").json()["google"] is True
            r = c.get("/api/auth/google/start?mode=signup&invite=wrong", follow_redirects=False)
            assert "/#/signin?error=" in r.headers["location"]  # bad invite fails before going to Google
            r = c.get("/api/auth/google/start?mode=signup&invite=invite-123", follow_redirects=False)
            loc = r.headers["location"]
            assert loc.startswith(google_auth.AUTHORIZE_URL) and "code_challenge_method=S256" in loc and "state=" in loc

            def fake_finish(profile):
                def _f(state, code):
                    return profile, {"invite": google_auth._pending.pop(state)["invite"] if state in google_auth._pending else None}
                return _f

            state = loc.split("state=")[1].split("&")[0]
            monkeypatch.setattr(google_auth, "finish", fake_finish({"sub": "g-1", "email": "carol@example.org", "email_verified": True, "name": "Carol"}))
            r = c.get(f"/api/auth/google/callback?state={state}&code=abc", follow_redirects=False)
            assert r.headers["location"] == "/#/mrs" and "spectract_session" in r.cookies
            assert c.get("/api/auth/me").json()["email"] == "carol@example.org"
            c.post("/api/auth/logout")
            # an unknown Google identity in login mode does not create an account
            monkeypatch.setattr(google_auth, "finish", fake_finish({"sub": "g-2", "email": "dave@example.org", "email_verified": True}))
            r = c.get("/api/auth/google/callback?state=x&code=abc", follow_redirects=False)
            assert "/#/signin?error=" in r.headers["location"]
            assert c.get("/api/auth/me").status_code == 401
            # a verified Google address links to the existing password account
            monkeypatch.setattr(google_auth, "finish", fake_finish({"sub": "g-3", "email": "Bob@example.org", "email_verified": True}))
            r = c.get("/api/auth/google/callback?state=y&code=abc", follow_redirects=False)
            assert r.headers["location"] == "/#/mrs" and c.get("/api/auth/me").json()["email"] == "bob@example.org"
    finally:
        object.__setattr__(config.settings, "google_client_id", "")
        object.__setattr__(config.settings, "google_client_secret", "")


def test_no_analysis_without_llm_key():
    from spectract.jobs import run_analysis

    with TestClient(app) as b:
        b.post("/api/auth/login", json={"email": "bob@example.org", "password": "correct horse battery"})
        bob_id = b.get("/api/auth/me").json()["id"]
        with session() as db:
            db.add(MergeRequestRow(id="gh__u2__bob__repo__pr1", title="#1", bundle_path="/nowhere", source="github",
                                   repo="bob/repo", owner_id=bob_id, pr_state="open", status="queued"))
            db.commit()
        run_analysis("gh__u2__bob__repo__pr1", bob_id)
        with session() as db:
            row = db.get(MergeRequestRow, "gh__u2__bob__repo__pr1")
            assert row.status == "needs_llm" and "API key" in row.error


def test_first_account_needs_the_bootstrap_code_then_signup_is_open(tmp_path, monkeypatch):
    from spectract import auth, config, db as dbmod
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(f"sqlite:///{tmp_path}/fresh.db")
    dbmod.Base.metadata.create_all(engine)
    monkeypatch.setattr(dbmod, "SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.delenv("SPECTRACT_SIGNUP_CODE", raising=False)
    object.__setattr__(config.settings, "access_token", "bootstrap-token")
    try:
        assert auth.signup_code() == "bootstrap-token"  # no account yet: only the token holder can become admin
        try:
            auth.signup("eve@example.org", "a long password", "Eve", "")
            raise AssertionError("stranger must not claim the first account")
        except auth.AuthError as exc:
            assert exc.status == 403
        admin = auth.signup("owner@example.org", "a long password", "Owner", "bootstrap-token")
        assert admin.is_admin
        assert auth.signup_code() == ""  # afterwards anyone can sign up
        assert not auth.signup("guest@example.org", "a long password", "Guest", "").is_admin
    finally:
        object.__setattr__(config.settings, "access_token", "")
