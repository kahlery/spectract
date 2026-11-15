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
        a.put("/api/settings/llm", json={"enabled": False, "provider": "openrouter"})
        assert get_llm_for_user(alice_id) is None  # switched off wins over a stored key
        r = a.put("/api/settings/llm", json={"enabled": True, "provider": "anthropic"}).json()
        assert not r["has_key"]  # an OpenRouter key is never sent to another provider


def test_feature_dir_prefers_changed_spec(tmp_path: Path):
    (tmp_path / "specs" / "001-a").mkdir(parents=True)
    (tmp_path / "specs" / "001-a" / "spec.md").write_text("x")
    changed = ["src/app.py", "specs/002-b/spec.md", "specs/002-b/tasks.md"]
    assert _feature_dir(changed, "specs", tmp_path) == "specs/002-b"
    assert _feature_dir(["src/app.py"], "specs", tmp_path) == "specs/001-a"
