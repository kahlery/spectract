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


def test_open_signup_never_hands_old_data_to_a_stranger(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from spectract import auth, config, workspace
    from spectract import db as dbmod
    from spectract.secrets_store import encrypt

    engine = create_engine(f"sqlite:///{tmp_path}/fresh.db")
    dbmod.Base.metadata.create_all(engine)
    monkeypatch.setattr(dbmod, "SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.delenv("SPECTRACT_SIGNUP_CODE", raising=False)
    object.__setattr__(config.settings, "access_token", "old-access-token")
    with dbmod.session() as db:
        db.add(dbmod.RepoRow(full_name="owner/private"))
        db.add(dbmod.SettingRow(key="github", value={}, secret=encrypt("ghp_owner_token_1234567")))
        db.commit()
    try:
        assert auth.signup_code() == ""  # open sign-up, no invite code even for the first account
        stranger = auth.signup("eve@example.org", "a long password", "Eve", "")
        assert workspace.github_token(stranger.id) is None
        with dbmod.session() as db:
            assert db.query(dbmod.RepoRow).first().owner_id is None  # nothing adopted
        object.__setattr__(config.settings, "admin_email", "owner@example.org")
        owner = auth.signup("owner@example.org", "a long password", "Owner", "")
        assert owner.is_admin and workspace.github_token(owner.id) == "ghp_owner_token_1234567"
    finally:
        object.__setattr__(config.settings, "access_token", "")
        object.__setattr__(config.settings, "admin_email", "")


def test_repository_suggestions(monkeypatch):
    from spectract import github, workspace

    monkeypatch.setattr(github.GitHub, "user_repos", lambda self: [
        {"full_name": "acme/shop-demo", "private": True}, {"full_name": "acme/website", "private": False}])
    monkeypatch.setattr(github.GitHub, "search_repos", lambda self, q: [{"full_name": "github/spec-kit", "private": False}])
    with TestClient(app) as a:
        a.post("/api/auth/login", json={"email": "alice@example.org", "password": "correct horse battery"})
        uid = a.get("/api/auth/me").json()["id"]
        workspace.save_github_token(uid, "ghp_test_token_123456")
        items = a.get("/api/github/suggest?q=shop").json()["items"]
        assert items[0] == {"full_name": "acme/shop-demo", "private": True, "description": "", "pushed_at": None,
                            "connected": False, "source": "yours"}
        assert "github/spec-kit" in [i["full_name"] for i in items]  # search fills up the list
        assert a.get("/api/github/suggest?q=").json()["items"][1]["full_name"] == "acme/website"


def test_reset_workspace_deletes_only_my_data():
    from spectract import auth, workspace
    from spectract.config import settings as cfg

    auth._attempts.clear()  # earlier tests used up the sign-up rate limit of the test client
    with TestClient(app) as a, TestClient(app) as b:
        _signup(a, "reset-me@example.org")
        _signup(b, "keep-me@example.org")
        me_id = a.get("/api/auth/me").json()["id"]
        other_id = b.get("/api/auth/me").json()["id"]
        a.put("/api/settings/llm", json={"enabled": True, "provider": "openrouter", "api_key": "sk-or-v1-reset-test-1234"})
        workspace.save_github_token(me_id, "ghp_reset_token_123456")
        bundle = cfg.data_dir / "bundles" / f"reset-test-{me_id}"
        bundle.mkdir(parents=True)
        (bundle / "mr.yaml").write_text("id: x\n")
        with session() as db:
            db.add(RepoRow(full_name="acme/mine", owner_id=me_id))
            db.add(RepoRow(full_name="acme/theirs", owner_id=other_id))
            db.add(MergeRequestRow(id=f"gh-mine-{me_id}", title="mine", bundle_path=str(bundle), owner_id=me_id, source="github"))
            db.add(MergeRequestRow(id=f"gh-theirs-{other_id}", title="theirs", bundle_path="/nowhere", owner_id=other_id))
            db.commit()

        assert a.post("/api/account/reset", json={"confirm": "please"}).status_code == 400
        r = a.post("/api/account/reset", json={"confirm": "RESET"})
        assert r.status_code == 200 and r.json()["merge_requests"] == 1 and r.json()["repositories"] == 1

        s = a.get("/api/settings").json()
        assert not s["llm"]["has_key"] and not s["github"]["has_token"]
        assert a.get("/api/repos").json() == []
        assert not bundle.exists()
        assert a.get("/api/auth/me").status_code == 200  # the account stays
        with session() as db:  # the other user's data is untouched
            assert db.get(MergeRequestRow, f"gh-theirs-{other_id}") is not None
            assert db.query(RepoRow).filter(RepoRow.owner_id == other_id).count() == 1


def test_openai_compatible_providers(monkeypatch):
    """Every listed provider builds a client; a model that rejects temperature or JSON mode still answers."""
    import httpx

    from spectract.llm.base import build_client
    from spectract.llm.openrouter_client import ENDPOINTS, OpenAICompatibleClient
    from spectract.workspace import LLM_PROVIDERS

    for provider, info in LLM_PROVIDERS.items():
        if provider == "custom":
            continue  # needs a base URL; covered in test_byom.py
        client = build_client(provider, "test-key", info["check_model"], info["link_model"])
        assert client.check_model == info["check_model"]
        if provider != "anthropic":
            assert client.url == ENDPOINTS[provider]

    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = __import__("json").loads(request.content)
        seen.append(sorted(body))
        if "temperature" in body:
            return httpx.Response(400, json={"error": {"message": "Unsupported value: 'temperature'"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

    c = OpenAICompatibleClient("openai", "sk-test", "gpt-5", "gpt-5-mini")
    c.http = httpx.Client(transport=httpx.MockTransport(handler), headers=c.http.headers)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    assert c._complete_json("Reply with ok=true.", "check", schema, "gpt-5") == {"ok": True}
    assert "temperature" in seen[0] and "temperature" not in seen[1]


def test_pr_opened_date_is_parsed():
    from spectract.github import _parse_time

    t = _parse_time("2026-11-20T09:12:44Z")
    assert t is not None and t.year == 2026 and t.hour == 9 and t.utcoffset().total_seconds() == 0
    assert _parse_time(None) is None and _parse_time("not a date") is None


def test_saving_a_key_requeues_shared_demo_and_queue_controls(monkeypatch):
    from spectract import auth, jobs

    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda mr_id, user_id=None: queued.append((mr_id, user_id)))
    auth._attempts.clear()
    with TestClient(app) as a:
        _signup(a, "queue-user@example.org")
        uid = a.get("/api/auth/me").json()["id"]
        with session() as db:
            db.add(MergeRequestRow(id="demo-waiting-1", title="demo", bundle_path="/x", owner_id=None, status="needs_llm"))
            db.add(MergeRequestRow(id=f"mine-waiting-{uid}", title="mine", bundle_path="/x", owner_id=uid, status="needs_llm"))
            db.commit()
        a.put("/api/settings/llm", json={"enabled": True, "provider": "openrouter", "api_key": "sk-or-v1-queue-test-1"})
        ids = {m for m, _ in queued}
        assert "demo-waiting-1" in ids and f"mine-waiting-{uid}" in ids  # the shared demo set too

        with session() as db:
            db.get(MergeRequestRow, "demo-waiting-1").status = "queued"
            db.commit()
        assert a.post("/api/queue/pause", json={}).json()["paused"] is True
        with session() as db:
            assert db.get(MergeRequestRow, "demo-waiting-1").status == "paused"
        queued.clear()
        state = a.post("/api/queue/resume", json={}).json()
        assert state["paused"] is False and ("demo-waiting-1", uid) in queued

        queued.clear()
        r = a.post("/api/mrs/reanalyze", json={}).json()
        assert r["requeued"] >= 1 and all(u == uid for _, u in queued)
        with session() as db:
            db.query(MergeRequestRow).filter(MergeRequestRow.id.in_(["demo-waiting-1", f"mine-waiting-{uid}"])).delete()
            db.commit()


def test_recommendation_from_planted_scores():
    from spectract.recommend import recommend

    def sc(missed, fa, defective=31, clean=165, k4=1.0):
        return {"missed_defects": missed, "false_alarms": fa, "defective_artifacts": defective, "clean_artifacts": clean,
                "miss_rate": missed / defective, "trust_rate": (missed + clean - fa) / (defective + clean),
                "kpi4_detection_rate": k4}

    scores = {"0": sc(18, 1), "20": sc(2, 4), "40": sc(2, 5), "60": sc(1, 8), "80": sc(0, 50), "100": sc(0, 82),
              "trust_if_tests_pass": sc(31, 0, k4=0.0)}
    r = recommend(scores, ["0", "20", "40", "60", "80", "100"])
    assert r["profile"] == "60" and r["costs"] == {"0": 181, "20": 24, "40": 25, "60": 18, "80": 50, "100": 82}
    t = {x["kpi"]: x for x in r["targets"]}
    assert t["kpi1"]["suggested"].startswith("≤ 10 %") and t["kpi1"]["met"]
    assert t["kpi2"]["suggested"] == "≥ 60 %" and t["kpi2"]["met"]
    assert t["kpi4"]["suggested"] == "≥ 90 %"


def test_old_evaluation_results_are_renamed_to_levels():
    from spectract.evaluation import normalize_result

    old = {"profiles": ["strict", "balanced", "lean"], "scores": {"strict": 1, "balanced": 2, "lean": 3, "trust_if_tests_pass": 4},
           "rows": [{"methods": {"lean": {}, "trust_if_tests_pass": {}}}],
           "kpis": {"kpi1_missed_defects_vs_tests_pass_baseline": {"strict": 0}, "kpi3_tradeoff_measured": {"lean": 0}}}
    new = normalize_result(old)
    assert new["profiles"] == ["100", "60", "20"] and new["scores"] == {"100": 1, "60": 2, "20": 3, "trust_if_tests_pass": 4}
    assert set(new["rows"][0]["methods"]) == {"20", "trust_if_tests_pass"}
    assert new["kpis"]["kpi1_missed_defects_vs_tests_pass_baseline"] == {"100": 0}


def test_answer_key_propose_confirm_and_live_evaluation(monkeypatch, tmp_path):
    from spectract import auth
    from spectract.bundle import load_bundle
    from spectract.config import settings as cfg
    from spectract.labeling import propose_answer_key
    from spectract.pipeline import analyze

    demo = Path(__file__).resolve().parents[2] / "dataset" / "generated" / "T1-loyalty-discount__business_rule"

    class FakeLLM:
        name, check_model = "fake", "fake-model"

        def structured(self, system, user, schema, model=None, purpose=""):
            return {"defect_type": "business_rule", "description": "Silver discount misread.",
                    "defects": [{"artifact": "code", "quote": "def loyalty_discount", "reason": "wrong rate"},
                                {"artifact": "tests", "quote": "this text is not in the merge request", "reason": "x"}]}

    key = propose_answer_key(load_bundle(demo), FakeLLM())
    assert key["defective"] == ["code"] and key["dropped_without_quote"] == 1  # unquotable defect dropped

    import shutil
    bundle = cfg.data_dir / "bundles" / "answer-key-test"
    if bundle.exists():
        shutil.rmtree(bundle)
    shutil.copytree(demo, bundle)
    auth._attempts.clear()
    with TestClient(app) as a:
        _signup(a, "labeller@example.org")
        uid = a.get("/api/auth/me").json()["id"]
        report = analyze(bundle, llm=None, use_cache=False)
        with session() as db:
            db.add(MergeRequestRow(id=f"gh-label-{uid}", title="label me", bundle_path=str(bundle), owner_id=uid,
                                   source="github", status="done", report_json=report.model_dump_json()))
            db.commit()
        from spectract.llm import base as llm_base
        monkeypatch.setattr(llm_base, "get_llm_for_user", lambda user_id: FakeLLM())
        proposed = a.post(f"/api/mrs/gh-label-{uid}/answer-key/propose").json()
        assert proposed["status"] == "proposed" and proposed["defective"] == ["code"]
        assert a.get("/api/eval/live").json()["bundles"] == 0  # a proposal alone does not count

        confirmed = a.put(f"/api/mrs/gh-label-{uid}/answer-key",
                          json={"defective": ["code", "tests"], "defect_type": "business_rule", "description": "ok"}).json()
        assert confirmed["status"] == "confirmed" and confirmed["defective"] == ["code", "tests"]
        live = a.get("/api/eval/live").json()
        assert live["bundles"] == 1 and live["recommendation"]["profile"] in ("0", "20", "40", "60", "80", "100")
        assert set(live["scores"]) >= {"0", "20", "40", "60", "80", "100"}
        assert a.get(f"/api/mrs/T1-loyalty-discount__business_rule").json().get("answer_key", {}).get("status") in (None, "test_set")
        # strictness levels: ?level=, the older ?profile= with names, and bad values
        for query, level in (("level=40", 40), ("profile=strict", 100), ("profile=lean", 20), ("", 60)):
            got = a.get(f"/api/mrs/gh-label-{uid}?{query}").json()["analysis"]
            assert got["level"] == level and got["profile"] == str(level)
        assert a.get(f"/api/mrs/gh-label-{uid}?level=50").status_code == 400
        assert list(a.get("/api/profiles").json()) == ["0", "20", "40", "60", "80", "100"]
        listed = next(m for m in a.get("/api/mrs").json() if m["id"] == f"gh-label-{uid}")
        assert {"0", "20", "40", "60", "80", "100"} <= set(listed["counts"])
        # the MR list's per-level verdict strip (counts["60"]) must agree with the detail page at ?level=60
        for level in ("0", "20", "40", "60", "80", "100"):
            detail = a.get(f"/api/mrs/gh-label-{uid}?level={level}").json()["analysis"]["verdicts"]
            row = listed["counts"][level]
            assert row["verdicts"] == {v["artifact"]: v["decision"] for v in detail}
            assert row["judge"] + row["trust"] == len(detail) == 7
        review = {"mode": "with_spectract", "profile": "balanced", "merge_decision": "approve", "decisions": {}, "seconds": 1}
        assert a.post(f"/api/mrs/gh-label-{uid}/reviews", json=review).status_code == 200
        assert a.post(f"/api/mrs/gh-label-{uid}/reviews", json={**review, "profile": 80}).status_code == 200
        assert [r["level"] for r in a.get(f"/api/mrs/gh-label-{uid}/reviews").json()][-2:] == [60, 80]
        with session() as db:
            db.query(MergeRequestRow).filter(MergeRequestRow.id == f"gh-label-{uid}").delete()
            db.commit()
