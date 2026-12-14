"""Demo login (demo / demo): only the demo workspace, the owner's LLM, no settings, a daily analysis allowance."""

import os
import tempfile

import pytest

if "DATABASE_URL" not in os.environ:  # running this module alone: same isolated setup as test_api.py
    _tmp = tempfile.mkdtemp()
    os.environ.update({"DATABASE_URL": f"sqlite:///{_tmp}/test.db", "SPECTRACT_DATA_DIR": _tmp,
                       "SPECTRACT_LLM_PROVIDER": "none", "SPECTRACT_GITHUB_POLL_SECONDS": "0",
                       "SPECTRACT_ENV_FILE": "/dev/null", "SPECTRACT_SIGNUP_CODE": "invite-123"})

from fastapi.testclient import TestClient

from spectract import auth, jobs, workspace
from spectract.api import app
from spectract.config import settings
from spectract.db import MergeRequestRow, RepoRow, SettingRow, init_db, session
from spectract.llm import base as llm_base
from spectract.llm.base import LLMClient

OWNER_KEY = "sk-or-v1-owner-secret-key-QZXW"
PROJECT_KEY = "sk-or-v1-project-secret-key-WXZQ"


class StubLLM(LLMClient):
    name = "stub-env"
    check_model = link_model = "stub-model"

    def _complete_json(self, system, user, schema, model):
        return {}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    init_db()
    auth._attempts.clear()
    queued: list[tuple[str, int | None]] = []
    monkeypatch.setattr(jobs, "enqueue", lambda mr_id, user_id=None: queued.append((mr_id, user_id)))
    object.__setattr__(settings, "demo_login", True)
    object.__setattr__(settings, "demo_daily_analyses", 30)
    with session() as db:
        db.query(SettingRow).filter(SettingRow.key == workspace.DEMO_USAGE_KEY).delete()
        db.commit()
    yield queued
    object.__setattr__(settings, "demo_login", True)
    object.__setattr__(settings, "demo_daily_analyses", 30)


def _demo(client: TestClient):
    r = client.post("/api/auth/login", json={"email": "demo", "password": "demo"})
    assert r.status_code == 200, r.text
    return r.json()


def _owner(client: TestClient) -> int:
    """The administrator (the first real account, or the one an earlier test module created)."""
    uid = workspace.owner_user_id()
    if uid is None:
        r = client.post("/api/auth/signup", json={"email": "owner@example.org", "password": "correct horse battery",
                                                  "name": "Owner", "invite_code": "invite-123"})
        assert r.status_code == 200, r.text
        uid = r.json()["id"]
    return uid


def _shared_mr(mr_id: str, status: str = "done") -> None:
    with session() as db:
        if db.get(MergeRequestRow, mr_id) is None:
            db.add(MergeRequestRow(id=mr_id, title=mr_id, bundle_path="/x", owner_id=None, status=status))
        else:
            db.get(MergeRequestRow, mr_id).status = status
        db.commit()


def test_demo_login_and_reserved_name():
    with TestClient(app) as c:
        assert c.get("/api/auth/config").json()["demo"] is True
        user = _demo(c)
        assert user["is_demo"] is True and user["is_admin"] is False and user["email"] == "demo"
        me = c.get("/api/auth/me").json()
        assert me["is_demo"] and me["demo_usage"]["limit"] == 30
        assert c.post("/api/auth/login", json={"email": "demo", "password": "wrong"}).status_code == 401
        # nobody can register the demo name
        for name in ("demo", "Demo "):
            r = c.post("/api/auth/signup", json={"email": name, "password": "correct horse battery", "invite_code": "invite-123"})
            assert r.status_code == 409
        # switched off: no new demo sessions, and existing ones stop working
        object.__setattr__(settings, "demo_login", False)
        assert c.get("/api/auth/me").status_code == 401
        assert TestClient(app).post("/api/auth/login", json={"email": "demo", "password": "demo"}).status_code == 401
        assert c.get("/api/auth/config").json()["demo"] is False


def test_demo_never_becomes_administrator():
    with session() as db:
        demo = db.query(auth.UserRow).filter(auth.UserRow.email == "demo").first()
    if demo is not None:
        assert demo.is_admin is False
    assert workspace.owner_user_id() != (demo.id if demo else None)


def test_demo_sees_only_the_demo_workspace():
    with TestClient(app) as owner, TestClient(app) as d:
        oid = _owner(owner)
        with session() as db:
            if db.get(MergeRequestRow, "private-pr-demo-test") is None:
                db.add(RepoRow(full_name="acme/private-demo-test", owner_id=oid))
                db.add(MergeRequestRow(id="private-pr-demo-test", title="private", bundle_path="/x", source="github",
                                       repo="acme/private-demo-test", owner_id=oid, pr_state="open", status="done"))
                db.add(MergeRequestRow(id="private-local-demo-test", title="private local", bundle_path="/x",
                                       owner_id=oid, status="done"))
                db.commit()
        _shared_mr("shared-demo-test")
        _demo(d)
        ids = {m["id"] for m in d.get("/api/mrs").json()}
        assert "shared-demo-test" in ids
        assert "private-pr-demo-test" not in ids and "private-local-demo-test" not in ids
        assert "private-pr-demo-test" not in {m["id"] for m in d.get("/api/mrs?project=acme/private-demo-test").json()}
        assert d.get("/api/mrs/private-pr-demo-test").status_code == 404
        assert d.get("/api/mrs/private-local-demo-test").status_code == 404
        assert [p["id"] for p in d.get("/api/projects").json()] == ["local"]
        assert d.get("/api/repos").json() == []


@pytest.mark.skipif(not settings.dataset_dir.is_dir(), reason="dataset not built")
def test_demo_login_imports_the_dataset_when_missing(_isolated):
    with session() as db:
        db.query(MergeRequestRow).filter(MergeRequestRow.owner_id.is_(None)).delete()
        db.commit()
    bundles = [p for p in settings.dataset_dir.iterdir() if (p / "mr.yaml").exists()]
    with TestClient(app) as d:
        demo_id = _demo(d)["id"]
        mrs = d.get("/api/mrs").json()
        assert len(mrs) == len(bundles) > 0
        # every imported merge request is queued for analysis with the owner's LLM (resolved for the demo account)
        assert {m for m, _ in _isolated} == {m["id"] for m in mrs} and {u for _, u in _isolated} == {demo_id}
        _isolated.clear()
        with session() as db:
            for row in db.query(MergeRequestRow).filter(MergeRequestRow.owner_id.is_(None)):
                row.status = "done"
            db.commit()
        _demo(d)  # second login: nothing missing, nothing re-analysed
        assert _isolated == []


def test_demo_cannot_change_settings_or_see_secrets():
    with TestClient(app) as owner, TestClient(app) as d:
        oid = _owner(owner)
        workspace.save_llm_settings(oid, True, "openrouter", None, None, OWNER_KEY)
        with session() as db:
            admin = db.get(auth.UserRow, oid)
        workspace.save_project_llm(workspace.LOCAL_PROJECT, admin, "openrouter", None, None, PROJECT_KEY)
        try:
            _shared_mr("shared-demo-test")
            _demo(d)
            forbidden = [
                ("put", "/api/settings/llm", {"provider": "openrouter", "api_key": "sk-or-v1-x"}),
                ("post", "/api/settings/llm/test", {"provider": "openrouter"}),
                ("put", "/api/project-llm?project=local", {"provider": "openrouter", "api_key": "sk-or-v1-x"}),
                ("delete", "/api/project-llm?project=local", None),
                ("post", "/api/llm/qualify", {"project": "local"}),
                ("put", "/api/settings/github", {"token": "ghp_x"}),
                ("post", "/api/repos", {"full_name": "acme/x"}),
                ("patch", "/api/repos/1", {"enabled": False}),
                ("delete", "/api/repos/1", None),
                ("post", "/api/repos/1/sync", None),
                ("get", "/api/github/suggest?q=acme", None),
                ("post", "/api/account/reset", {"confirm": "RESET"}),
                ("post", "/api/dataset/import", None),
                ("post", "/api/mrs/import", {"path": "/etc"}),
                ("post", "/api/queue/pause", {}),
                ("post", "/api/mrs/shared-demo-test/answer-key/propose", None),
                ("get", "/api/reviews/export", None),
            ]
            for method, path, body in forbidden:
                kwargs = {"json": body} if body is not None else {}
                r = getattr(d, method)(path, **kwargs)
                assert r.status_code == 403, (method, path, r.status_code)
            # the shared demo data survived the reset attempt
            assert any(m["id"] == "shared-demo-test" for m in d.get("/api/mrs").json())
            # no secret (not even a masked hint) in anything the demo account can read
            for path in ("/api/settings", "/api/project-llm?project=local", "/api/auth/me", "/api/projects", "/api/mrs"):
                r = d.get(path)
                assert r.status_code == 200, path
                text = r.text
                assert OWNER_KEY not in text and PROJECT_KEY not in text and OWNER_KEY[-4:] not in text \
                    and PROJECT_KEY[-4:] not in text, path
            state = d.get("/api/project-llm?project=local").json()
            assert state["can_manage"] is False and state["effective"]["scope"] == "project"
            # allowed: reviews and analyses
            review = {"mode": "with_spectract", "merge_decision": "approve", "decisions": {}, "seconds": 3}
            assert d.post("/api/mrs/shared-demo-test/reviews", json=review).status_code == 200
            assert d.post("/api/mrs/shared-demo-test/analyze").status_code == 200
        finally:
            workspace.delete_project_llm(workspace.LOCAL_PROJECT)
            with session() as db:
                db.query(SettingRow).filter(SettingRow.key == workspace.user_llm_key(oid)).delete()
                db.commit()


def test_demo_analysis_uses_the_owners_llm(monkeypatch):
    from spectract import pipeline

    with TestClient(app) as owner, TestClient(app) as d:
        oid = _owner(owner)
        demo_id = _demo(d)["id"]
        _shared_mr("shared-demo-llm")
        local = workspace.LOCAL_PROJECT
        try:
            # nothing configured anywhere, server .env provider "none": no LLM, the merge request waits
            assert llm_base.get_llm_for_project(local, demo_id)[0] is None
            # the server's env-configured provider is the last resort
            monkeypatch.setattr(llm_base, "get_llm", lambda provider=None: StubLLM())
            llm, source = llm_base.get_llm_for_project(local, demo_id)
            assert llm.name == "stub-env" and source["scope"] == "server"
            # ... a normal user does not get the server's key
            assert llm_base.get_llm_for_project(local, oid)[0] is None
            # the administrator's own LLM wins over the server's
            workspace.save_llm_settings(oid, True, "openrouter", None, None, OWNER_KEY)
            llm, source = llm_base.get_llm_for_project(local, demo_id)
            assert source["scope"] == "owner" and llm.name == "openrouter"
            # and the demo workspace's project LLM wins over both
            with session() as db:
                admin = db.get(auth.UserRow, oid)
            workspace.save_project_llm(local, admin, "anthropic", "claude-x", None, PROJECT_KEY)
            llm, source = llm_base.get_llm_for_project(local, demo_id)
            assert source["scope"] == "project" and llm.name == "anthropic"
            assert d.get("/api/project-llm?project=local").json()["effective"]["scope"] == "project"

            # the analysis job runs with exactly that client
            used = []
            sentinel = StubLLM()
            monkeypatch.setattr(llm_base, "get_llm_for_project",
                                lambda key, uid: (sentinel, {"scope": "owner"}) if uid == demo_id else (None, {}))

            def fake_analyze(path, llm=None, execute_code=False):
                used.append(llm)
                raise RuntimeError("stop after resolving the LLM")

            monkeypatch.setattr(pipeline, "analyze", fake_analyze)
            jobs.run_analysis("shared-demo-llm", demo_id)
            assert used == [sentinel]
        finally:
            workspace.delete_project_llm(local)
            with session() as db:
                db.query(SettingRow).filter(SettingRow.key == workspace.user_llm_key(oid)).delete()
                db.commit()
            _shared_mr("shared-demo-llm", "done")


def test_demo_daily_analysis_cap(_isolated):
    object.__setattr__(settings, "demo_daily_analyses", 2)
    for i in range(3):
        _shared_mr(f"shared-cap-{i}")
    with TestClient(app) as d, TestClient(app) as real:
        r = real.post("/api/auth/signup", json={"email": "cap-user@example.org", "password": "correct horse battery",
                                                "invite_code": "invite-123"})
        assert r.status_code == 200, r.text
        _demo(d)
        _isolated.clear()
        assert d.post("/api/mrs/shared-cap-0/analyze").status_code == 200
        assert d.post("/api/mrs/shared-cap-1/analyze").status_code == 200
        r = d.post("/api/mrs/shared-cap-2/analyze")
        assert r.status_code == 429 and "analyses for today" in r.json()["detail"]
        assert d.post("/api/mrs/reanalyze", json={"project": "local"}).status_code == 429
        assert [m for m, _ in _isolated] == ["shared-cap-0", "shared-cap-1"]
        assert d.get("/api/auth/me").json()["demo_usage"]["remaining"] == 0
        # real accounts are not limited
        assert real.post("/api/mrs/shared-cap-2/analyze").status_code == 200
        # a new day, a new allowance
        with session() as db:
            row = db.get(SettingRow, workspace.DEMO_USAGE_KEY)
            row.value = {"date": "2000-01-01", "count": 2}
            db.commit()
        _isolated.clear()
        r = d.post("/api/mrs/reanalyze", json={"project": "local"})
        assert r.status_code == 200 and r.json()["requeued"] == 2 and len(_isolated) == 2
    with session() as db:
        for i in range(3):
            db.query(MergeRequestRow).filter(MergeRequestRow.id == f"shared-cap-{i}").delete()
        db.commit()
